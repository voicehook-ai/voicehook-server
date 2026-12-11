"""Bridge-Sessions überleben einen Neustart von voicehook-http (bridge_store/bridge_restore)
und die Invariante "höchstens EIN Delta pro Raum" (Vorfall 06.10. cobalt-lumen-brisk-49JW).

Neustart = neuer TestClient (Startup-Hook) mit leerer Registry, gleiches State-Verzeichnis."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import time

from fastapi.testclient import TestClient

from agent import bridge, bridge_store, freetier
from agent import server as srv
from agent.server import app
from agent.tests.test_bridge import ROOM, FakeRoom, _env, _h, _join  # noqa: F401  (_env: autouse)

_REAL_ENSURE = srv._ensure_agent_dispatched  # _env ersetzt ihn durch einen No-op


def _restart(monkeypatch) -> TestClient:
    monkeypatch.setattr(bridge, "REGISTRY", bridge.Registry())
    monkeypatch.setattr(bridge, "DRAINING", False)
    return TestClient(app)


def _rows() -> list[dict]:
    conn = sqlite3.connect(str(bridge_store.db_path()))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM bridge_sessions")]
    finally:
        conn.close()


def _jwt_identity(token: str) -> str:
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["sub"]


# ----- Persistenz --------------------------------------------------------------------------

def test_join_stores_hash_never_the_token(monkeypatch):
    with TestClient(app) as c:
        j = _join(c, username="Inhaber")
        tok = j["session"]
        rows = _rows()
        assert len(rows) == 1
        r = rows[0]
        assert r["token_hash"] == hashlib.sha256(tok.encode()).hexdigest()
        assert r["room"] == ROOM and r["identity"] == j["identity"]
        assert (r["name"], r["model"], r["username"]) == ("Claude", "opus-5.5", "Inhaber")
        assert r["ended_at"] is None
        raw = bridge_store.db_path().read_bytes()
        assert tok.encode() not in raw  # Klartext-Token nirgends in der Datei
        assert bridge_store.db_path().stat().st_mode & 0o077 == 0


def test_session_survives_restart_same_token_same_identity(monkeypatch):
    with TestClient(app) as c:
        j = _join(c)
        tok, ident = j["session"], j["identity"]
        assert c.post("/api/bridge/say", json={"text": "eins"}, headers=_h(tok)).json()["seq"] == 1
    n_rooms = len(FakeRoom.instances)
    with _restart(monkeypatch) as c2:
        r = c2.get("/api/bridge/next?timeout=0", headers=_h(tok))
        assert r.status_code == 200, r.text
        assert r.json()["type"] == "timeout"
        room = FakeRoom.instances[-1]
        assert len(FakeRoom.instances) == n_rooms + 1 and room.connected_with is not None
        assert _jwt_identity(room.connected_with[1]) == ident  # gleiche Identität
        st = c2.get("/api/bridge/status", headers=_h(tok)).json()
        assert st["identity"] == ident and st["connected"] is True
        seq = c2.post("/api/bridge/say", json={"text": "zwei"}, headers=_h(tok)).json()["seq"]
        assert seq > 1  # say-seq läuft nach dem Neustart weiter nach oben, nie zurück auf 1


def test_restore_does_not_dispatch(monkeypatch):
    calls = []
    with TestClient(app) as c:
        tok = _join(c)["session"]
    monkeypatch.setattr(srv, "_dispatch_now", lambda room, name: calls.append((room, name)))
    monkeypatch.setattr(srv, "_ensure_agent_dispatched", lambda *a, **k: calls.append(a))
    with _restart(monkeypatch) as c2:
        assert c2.get("/api/bridge/next?timeout=0", headers=_h(tok)).status_code == 200
    assert calls == []


def test_ended_room_is_never_revived(monkeypatch):
    with TestClient(app) as c:
        tok = _join(c)["session"]
    freetier.mark_room_ended(ROOM, "session_close:user_initiated")
    n_rooms = len(FakeRoom.instances)
    with _restart(monkeypatch) as c2:
        r = c2.get("/api/bridge/next?timeout=0", headers=_h(tok))
        assert r.status_code == 200 and r.json()["type"] == "ended"
        assert c2.post("/api/bridge/say", json={"text": "x"}, headers=_h(tok)).status_code == 410
    assert all(rm.connected_with is None for rm in FakeRoom.instances[n_rooms:])  # nie verbunden
    assert _rows()[0]["end_reason"] == "call_ended"


def test_left_session_stays_ended_after_restart(monkeypatch):
    with TestClient(app) as c:
        tok = _join(c)["session"]
        assert c.post("/api/bridge/leave", json={}, headers=_h(tok)).json()["type"] == "leaving"
    n_rooms = len(FakeRoom.instances)
    with _restart(monkeypatch) as c2:
        assert c2.get("/api/bridge/next?timeout=0", headers=_h(tok)).json()["type"] == "ended"
        assert c2.post("/api/bridge/say", json={"text": "x"}, headers=_h(tok)).status_code == 410
    assert len(FakeRoom.instances) == n_rooms + 1 and FakeRoom.instances[-1].connected_with is None


def test_no_human_room_not_revived(monkeypatch):
    with TestClient(app) as c:
        tok = _join(c)["session"]
    monkeypatch.setattr(srv, "_room_has_human", lambda room: False)
    monkeypatch.setattr(srv, "_lk_participants", lambda room: None)  # Raum weg, kein Delta
    srv._HUMAN_TOKEN_AT.clear()
    with _restart(monkeypatch) as c2:
        assert c2.get("/api/bridge/next?timeout=0", headers=_h(tok)).json()["type"] == "ended"


def test_unknown_token_still_404_after_restart(monkeypatch):
    with TestClient(app) as c:
        _join(c)
    with _restart(monkeypatch) as c2:
        r = c2.get("/api/bridge/next?timeout=0", headers=_h("not-a-session"))
        assert r.status_code == 404


def test_drain_wakes_pending_next_and_keeps_session(monkeypatch):
    import threading

    # Vor begin_drain() registrieren: monkeypatch merkt sich den Wert beim ersten setattr und stellt ihn
    # beim Teardown wieder her. Erst danach gesetzt hieße das DRAINING=True für alle Folgetests im Worker
    # (kippte test_leitsterne::test_join_context_goals_und_next_ereignis_nach_put je nach xdist-Verteilung).
    monkeypatch.setattr(bridge, "DRAINING", False)
    with TestClient(app) as c:
        tok = _join(c)["session"]
        out = {}
        t = threading.Thread(target=lambda: out.update(
            r=c.get("/api/bridge/next?timeout=30", headers=_h(tok)).json()))
        t.start()
        s = next(iter(bridge.REGISTRY.sessions.values()))
        end = time.monotonic() + 3
        while not s.busy and time.monotonic() < end:
            time.sleep(0.02)
        t0 = time.monotonic()
        bridge.begin_drain()
        t.join(5)
        assert out["r"]["type"] == "timeout" and out["r"]["reconnect"] is True
        assert time.monotonic() - t0 < 2  # nicht erst nach dem Long-Poll-Timeout
        # LiveKit-Disconnect beim Herunterfahren beendet die gespeicherte Session NICHT
        c.portal.call(lambda: s.end("CLIENT_INITIATED", disconnect=False))
    monkeypatch.setattr(bridge, "DRAINING", False)
    assert _rows()[0]["ended_at"] is None


def test_prune_drops_expired_idle_and_old_ended():
    now = time.time()
    base = dict(room=ROOM, identity="a", ip="", name="", model="", username="", seq=0)
    bridge_store.save(token_hash="live", idle_timeout_s=600, expires_at=None, now=now, **base)
    bridge_store.save(token_hash="capped", idle_timeout_s=600, expires_at=now - 1, now=now - 100, **base)
    bridge_store.save(token_hash="idle", idle_timeout_s=60, expires_at=None, now=now - 120, **base)
    bridge_store.save(token_hash="ended", idle_timeout_s=600, expires_at=None, now=now, **base)
    bridge_store.mark_ended("ended", "left", now=now - bridge_store.KEEP_ENDED_S - 1)
    assert [r["token_hash"] for r in bridge_store.load(now)] == ["live"]


# ----- höchstens EIN Delta pro Raum -------------------------------------------------------

class _Resp:
    def __init__(self, b: bytes) -> None:
        self._b = b

    def read(self) -> bytes:
        return self._b


def _lk(monkeypatch, *, participants: list[dict], dispatches: list[dict]) -> list[str]:
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    monkeypatch.setenv("LIVEKIT_URL", "http://127.0.0.1:7880")
    calls: list[str] = []

    def fake(req, timeout=None):  # noqa: ANN001
        calls.append(req.full_url.rsplit("/", 1)[-1])
        if req.full_url.endswith("ListParticipants"):
            return _Resp(json.dumps({"participants": participants}).encode())
        if req.full_url.endswith("ListDispatch"):
            return _Resp(json.dumps({"agent_dispatches": dispatches}).encode())
        return _Resp(b"{}")

    monkeypatch.setattr(srv.urllib.request, "urlopen", fake)
    return calls


def test_dispatch_skipped_when_any_voice_agent_in_room(monkeypatch):
    # draining live-blue Delta sitzt im Raum, Dispatch-Liste kennt nur voice-ai-live
    calls = _lk(monkeypatch, participants=[{"identity": "agent-AJ_old", "kind": "AGENT"},
                                           {"identity": "host", "kind": "STANDARD"}], dispatches=[])
    srv._dispatch_now("cobalt-lumen-brisk-49JW", "voice-ai")
    assert "CreateDispatch" not in calls


def test_dispatch_skipped_when_other_worker_name_has_live_job(monkeypatch):
    now_ns = time.time_ns()
    d = {"agent_name": "voice-ai-live", "state": {"created_at": now_ns - 900 * 10**9,
                                                  "jobs": [{"state": {"status": "JS_RUNNING"}}]}}
    calls = _lk(monkeypatch, participants=[{"identity": "host", "kind": "STANDARD"}], dispatches=[d])
    srv._dispatch_now("r-live", "voice-ai")
    assert "CreateDispatch" not in calls


def test_dispatch_still_created_when_room_has_no_agent(monkeypatch):
    calls = _lk(monkeypatch, participants=[{"identity": "host", "kind": "STANDARD"}], dispatches=[])
    srv._dispatch_now("r-empty", "voice-ai")
    assert "CreateDispatch" in calls  # Positivkontrolle


def test_agent_for_uses_stored_live_mode_after_restart(monkeypatch):
    freetier.register_room("live-room-x", "live", [], exempt=True)
    srv._ROOM_AGENT.pop("live-room-x", None)  # = Prozessspeicher nach Neustart leer
    assert srv._agent_for("live-room-x") == srv.LIVE_AGENT_NAME
    assert srv._agent_for("unknown-room-y") == "voice-ai"


def test_bridge_join_after_restart_in_live_room_never_dispatches_voice_ai(monkeypatch):
    """Vorfall-Pfad: Bridge-Join (issue_token_get invite=1) nach HTTP-Neustart in einem
    Live-Raum. Vorher: CreateDispatch voice-ai. Jetzt: Delta im Raum -> kein Dispatch."""
    freetier.register_room(ROOM, "live", [], exempt=True)
    srv._ROOM_AGENT.pop(ROOM, None)
    calls = _lk(monkeypatch, participants=[{"identity": "agent-AJ_live", "kind": "AGENT"},
                                           {"identity": "host", "kind": "STANDARD"}], dispatches=[])
    monkeypatch.setattr(srv, "_ensure_agent_dispatched", _REAL_ENSURE)
    with TestClient(app) as c:
        _join(c)
    for _ in range(50):
        if "ListParticipants" in calls:
            break
        time.sleep(0.05)
    time.sleep(0.2)
    assert "CreateDispatch" not in calls


def test_redispatcher_fresh_state_does_not_dispatch_into_room_with_delta():
    from agent.redispatch import Redispatcher

    sent = []
    rd = Redispatcher(list_rooms=lambda: ["r"], list_participants=lambda room: [
        {"identity": "host", "kind": 0}, {"identity": "agent-AJ_blue", "kind": "AGENT"}],
        dispatch=lambda room, agent: sent.append(agent), mode_of=lambda room: "live")
    for _ in range(5):
        rd.scan()
    assert sent == []


def test_worker_newer_duplicate_detects_existing_agent():
    from livekit import rtc

    from agent.worker import other_voice_agent

    class P:
        def __init__(self, identity, kind):
            self.identity, self.kind = identity, kind

    class R:
        local_participant = P("agent-AJ_new", rtc.ParticipantKind.PARTICIPANT_KIND_AGENT)
        remote_participants = {"h": P("host", rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD),
                               "a": P("agent-AJ_old", rtc.ParticipantKind.PARTICIPANT_KIND_AGENT)}

    assert other_voice_agent(R()) == "agent-AJ_old"
    R.remote_participants = {"h": P("host", rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD)}
    assert other_voice_agent(R()) is None


# ----- #157 x #158: Restore behält Name/Modell/Stimme und Lebenszeichen ---------------------

def _jwt_claims(token: str) -> dict:
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def test_restore_keeps_name_model_voice_and_sends_alive(monkeypatch):
    """Integration #157/#158: die wiederhergestellte Session tritt mit denselben
    vh.name (inkl. Umbenennung "Claude" bei fremdem Modell), vh.model und vh.voice bei
    und sendet weiter operator.alive unter ihrer Identität (Alive pro Operator)."""
    with TestClient(app) as c:
        j = _join(c, name="Claude", model="deepseek-v3", voice="Puck", username="Inhaber")
        tok, ident = j["session"], j["identity"]
        first = _jwt_claims(FakeRoom.instances[-1].connected_with[1])["attributes"]
    assert _rows()[0]["voice"] == "Puck"
    monkeypatch.setattr(bridge, "ALIVE_EVERY_S", 0.05)
    with _restart(monkeypatch) as c2:
        assert c2.get("/api/bridge/next?timeout=0", headers=_h(tok)).status_code == 200
        room = FakeRoom.instances[-1]
        claims = _jwt_claims(room.connected_with[1])
        assert claims["sub"] == ident
        attrs = claims["attributes"]
        assert attrs == first  # identisch zum ursprünglichen Join
        assert attrs["vh.name"] == "DeepSeek" and attrs["vh.model"] == "deepseek-v3"
        assert attrs["vh.voice"] and "Puck" in attrs["vh.voice"]
        assert attrs["vh.user"] == "Inhaber" and attrs["vh.role"] == "agent"
        end = time.monotonic() + 3
        while time.monotonic() < end and not any(
                t == "operator.alive" for t, _ in room.local_participant.published):
            time.sleep(0.02)
        alives = [p for t, p in room.local_participant.published if t == "operator.alive"]
        assert alives and alives[0]["alive"] is True


def test_store_migrates_table_without_voice_column():
    """Ein bridge.sqlite aus #158 ohne voice-Spalte wird beim Öffnen ergänzt, Zeilen bleiben."""
    path = bridge_store.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.executescript(
        "DROP TABLE IF EXISTS bridge_sessions;"
        "CREATE TABLE bridge_sessions (token_hash TEXT PRIMARY KEY, room TEXT NOT NULL, "
        "identity TEXT NOT NULL, ip TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '', "
        "model TEXT NOT NULL DEFAULT '', username TEXT NOT NULL DEFAULT '', "
        "idle_timeout_s REAL NOT NULL, created_at REAL NOT NULL, expires_at REAL, "
        "last_active REAL NOT NULL, seq INTEGER NOT NULL DEFAULT 0, ended_at REAL, end_reason TEXT);"
    )
    now = time.time()
    conn.execute("INSERT INTO bridge_sessions (token_hash, room, identity, idle_timeout_s, created_at, "
                 "last_active) VALUES ('h1','r','i',600,?,?)", (now, now))
    conn.commit()
    conn.close()
    rows = bridge_store.load(now)
    assert len(rows) == 1 and rows[0]["voice"] == ""
    bridge_store.save(token_hash="h2", room="r", identity="i2", ip="", name="n", model="m",
                      username="", idle_timeout_s=600, expires_at=None, seq=0, voice="Puck")
    assert {r["token_hash"]: r["voice"] for r in bridge_store.load()} == {"h1": "", "h2": "Puck"}
