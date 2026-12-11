"""Helfer-Zugang unabhängig vom Transport des Haupt-Agenten (Produktentscheidung 19.10.2026).

Der Server stellt den Helfer-Token (Relay-Token) für JEDEN Haupt-Agenten aus: Bridge- und
MCP-Session wie bisher, dazu der direkt per WebRTC verbundene CLI-Agent (Bearer = sein
LiveKit-Token). Für den CLI-Agenten hält der Server einen Hub; die CLI holt die Helfer-Pakete
per Pump ab und publiziert sie als sie selbst. Geprüft: Ausstellung für cli/bridge/mcp,
Umfang (nur Daten: kein say, kein join, keine fremden Entscheidungen, Solo-Tor unberührt),
Ende mit dem Call. Positivkontrolle: auf origin/main rot (/api/helper/* fehlt)."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from agent import bridge
from agent import helper_hub as helpers
from agent import server as srv
from agent.server import app
from agent.tokens import mint_livekit_token

from .test_bridge import ROOM, FakeRoom, _env, _h, _join, _wait, live_server  # noqa: F401
from .test_decide_bridge import WorkerSim, _vote  # noqa: F401
from .test_mcp_server import _data, _invite_url

CLI = "claude-cli-ab12"


@pytest.fixture(autouse=True)
def _iso(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")
    monkeypatch.setattr(bridge, "ACTIVITY_PUBLISH_S", 0)
    monkeypatch.setattr(bridge, "DRAINING", False)
    monkeypatch.setattr(helpers, "HUBS", helpers.Hubs())
    monkeypatch.setattr(helpers, "_room_ended", lambda room: None)


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _cli_jwt(c: TestClient, monkeypatch, identity: str = CLI) -> str:
    """Wie die CLI: GET /api/token?invite=1 über HTTP (vh.transport cli)."""
    for fn in ("_operator_invite_gate", "_require_active_room", "_require_human_for_operator",
               "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    r = c.get(f"/api/token?room={ROOM}&identity={identity}&invite=1&label=Claude")
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _claims(tok: str) -> dict:
    body = tok.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def _cli_hub(c: TestClient, monkeypatch, label: str = "Mac") -> tuple[dict, dict]:
    jwt = _cli_jwt(c, monkeypatch)
    r = c.post("/api/helper/credential", headers=_h(jwt), json={"label": label})
    assert r.status_code == 200, r.text
    out = r.json()
    pump = out["pump"]["token"]
    assert c.get("/api/helper/pump", headers=_h(pump), params={"timeout": 0}).json()["items"] == []
    return out, {"pump": pump, "jwt": jwt}


def _pump(c: TestClient, pump: str, timeout: float = 3.0) -> list[dict]:
    return c.get("/api/helper/pump", headers=_h(pump), params={"timeout": timeout}).json()["items"]


# ---- Ausstellung für cli / bridge / mcp ------------------------------------------------ #
def test_cli_webrtc_join_gets_credential_and_pump(client, monkeypatch):
    out, keys = _cli_hub(client, monkeypatch)
    assert out["transport"] == "cli" and out["label"] == "Mac"
    assert out["url"].endswith("/api/activity/relay") and out["pump"]["url"].endswith("/api/helper/pump")
    assert 0 < out["expires_in"] <= 12 * 3600
    assert not bridge.REGISTRY.sessions   # keine Bridge-Session, kein zweiter Teilnehmer
    # Pump-Token holt einen weiteren Helfer-Token desselben Hubs (ohne neuen Pump-Token)
    again = client.post("/api/helper/credential", headers=_h(keys["pump"]), json={"label": "devbox"}).json()
    assert again["transport"] == "cli" and "pump" not in again
    assert len(helpers.HUBS.active()) == 1


def test_only_cli_operator_tokens_open_a_hub(client, monkeypatch):
    jwt = _cli_jwt(client, monkeypatch)
    secret = "secret_test_value"
    human = mint_livekit_token(api_key="API_TEST", api_secret=secret, room=ROOM, identity="host",
                               agent_name=None)
    bridge_tok = mint_livekit_token(api_key="API_TEST", api_secret=secret, room=ROOM, identity="x-bridge",
                                    agent_name=None, attributes={"vh.role": "agent", "vh.transport": "bridge"})
    forged = mint_livekit_token(api_key="API_TEST", api_secret="wrong", room=ROOM, identity=CLI,
                                agent_name=None, attributes=_claims(jwt)["attributes"])
    expired = mint_livekit_token(api_key="API_TEST", api_secret=secret, room=ROOM, identity=CLI, now=1,
                                 agent_name=None, attributes=_claims(jwt)["attributes"])
    for tok, want in ((human, 403), (bridge_tok, 403), (forged, 404), (expired, 404), ("x.y.z", 404)):
        assert client.post("/api/helper/credential", headers=_h(tok), json={"label": "Mac"}).status_code == want
    assert client.post("/api/helper/credential", json={"label": "Mac"}).status_code == 401
    assert not helpers.HUBS.hubs


def test_bridge_session_gets_credential(client):
    j = _join(client, name="dev2", identity="dev2-bridge")
    out = client.post("/api/helper/credential", headers=_h(j["session"]), json={"label": "Mac"}).json()
    assert out["transport"] == "bridge" and "pump" not in out
    r = client.post("/api/activity/relay/status", headers=_h(out["token"]), json={"from": "A", "doing": "x"})
    assert r.status_code == 200


def test_mcp_session_gets_credential_and_helper_tools_work(live_server):  # noqa: F811
    async def go():
        async with Client(f"{live_server}/mcp", mode="legacy") as c:
            j = _data(await c.call_tool("join", {"invite_url": _invite_url(), "name": "Claude",
                                                 "model": "opus-5.5", "greet": False}))
            cred = _data(await c.call_tool("helper_credential", {"session": j["session"], "label": "Mac"}))
            st = _data(await c.call_tool("helper_status", {"credential": cred["token"], "helper_name": "Produkt To-dos",
                                                           "doing": "Ring-Test"}))
            act = _data(await c.call_tool("helper_activity", {"credential": cred["token"], "helper_name": "Produkt To-dos",
                                                              "text": "Tests grün"}))
            nxt = _data(await c.call_tool("helper_next", {"credential": cred["token"], "helper_name": "Produkt To-dos"}))
            say = _data(await c.call_tool("say", {"session": cred["token"], "text": "Hallo"}))
            return j, cred, st, act, nxt, say
    j, cred, st, act, nxt, say = asyncio.run(go())
    assert set(cred) == {"token", "url", "expires_in", "label"}
    s = bridge.REGISTRY.get(j["session"])
    assert s.surface == "mcp"
    assert {k: v for k, v in st.items() if k != "warnings"} == {"ok": True} and act["line"].endswith("relay: Helfer Mac: Produkt To-dos: Tests grün")
    pub = [p for t, p in s.room.local_participant.published if t == "operator.status"]
    assert pub[-1]["sub"] == "Mac: Produkt To-dos" and pub[-1]["doing"] == "Ring-Test"
    assert nxt == {"events": []}
    assert "404" in say["_error"]   # Helfer-Token ist kein Session-Handle: kein say


# ---- CLI-Hub: Pakete über die Pump ----------------------------------------------------- #
def test_cli_hub_status_and_activity_reach_pump(client, monkeypatch):
    out, keys = _cli_hub(client, monkeypatch)
    tok = out["token"]
    r = client.post("/api/activity/relay/status", headers=_h(tok),
                    json={"from": "Produkt To-dos", "doing": "Ring-Test", "open": ["Review"]})
    assert r.status_code == 200, r.text
    r = client.post("/api/activity/relay", headers=_h(tok), json={"text": "Tests grün", "from": "Produkt To-dos"})
    assert r.status_code == 200 and r.json()["line"].endswith("relay: Helfer Mac: Produkt To-dos: Tests grün")
    items = _pump(client, keys["pump"], 0)
    assert [i["kind"] for i in items] == ["status", "activity"]
    assert items[0]["payload"] == {"sub": "Mac: Produkt To-dos", "doing": "Ring-Test", "open": ["Review"], "done": [],
                                       "device": "Mac"}   # Geräte-Pille (Produktentscheidung 29.10.)
    assert items[1]["line"] == r.json()["line"]
    assert _pump(client, keys["pump"], 0) == []


def test_cli_hub_long_poll_wakes_on_item(client, monkeypatch):
    out, keys = _cli_hub(client, monkeypatch)
    got: list = []
    th = threading.Thread(target=lambda: got.append(_pump(client, keys["pump"], 5)))
    th.start()
    _wait(lambda: helpers.HUBS.active()[0].pumping == 1)
    client.post("/api/activity/relay", headers=_h(out["token"]), json={"text": "ping"})
    th.join(5)
    assert got and got[0][0]["kind"] == "activity"


def test_cli_hub_without_pump_answers_503(client, monkeypatch):
    jwt = _cli_jwt(client, monkeypatch)
    tok = client.post("/api/helper/credential", headers=_h(jwt), json={"label": "Mac"}).json()["token"]
    r = client.post("/api/activity/relay", headers=_h(tok), json={"text": "x"})
    assert r.status_code == 503 and "not fetching" in r.json()["detail"]


def _cli_worker(w: WorkerSim) -> None:
    w.humans[CLI] = SimpleNamespace(identity=CLI, name="Claude", kind=0,
                                    attributes={"vh.role": "agent", "vh.name": "Claude"})


def _serve_decide(client: TestClient, w: WorkerSim, pump: str) -> dict:
    """Was die CLI tut: decide-Paket abholen, vh.decide-RPC als sie selbst, Ergebnis melden."""
    items = [i for i in _pump(client, pump, 5) if i["kind"] == "decide"]
    assert len(items) == 1
    it = items[0]
    res = json.loads(client.portal.call(w.rpc, CLI, "vh.decide", json.dumps(it["body"])))
    assert client.post("/api/helper/pump/result", headers=_h(pump),
                       json={"id": it["id"], "result": res}).status_code == 200
    return it


def _helper_decide(client: TestClient, tok: str, body: dict) -> tuple[threading.Thread, list]:
    out: list = []
    th = threading.Thread(target=lambda: out.append(client.post("/api/activity/relay/decide",
                                                                headers=_h(tok), json=body)))
    th.start()
    return th, out


def test_cli_hub_decide_roundtrip_and_own_inbox(client, monkeypatch):
    w = WorkerSim()
    _cli_worker(w)
    out, keys = _cli_hub(client, monkeypatch)
    tok = out["token"]
    th, res = _helper_decide(client, tok, {"from": "Produkt To-dos", "question": "Deploy?", "options": ["jetzt", "morgen"]})
    it = _serve_decide(client, w, keys["pump"])
    th.join(5)
    assert it["body"]["sender"] == "Mac: Produkt To-dos" and it["body"]["question"] == "Deploy?"
    one = res[0].json()
    one.pop("warnings", None)  # warnings: context/faq fehlen (entrymeta.py, CLI 0.21.4)
    assert res[0].status_code == 200 and one == {"ok": True, "id": one["id"], "number": 1, "rev": 1}
    assert w.hub.board.items[one["id"]].op == CLI and w.hub.board.items[one["id"]].sender == "Mac: Produkt To-dos"
    # fremder Helfer darf die Frage nicht löschen (Worker prüft sender): 403 bis zum Helfer
    th, res = _helper_decide(client, tok, {"from": "Andere", "id": one["id"], "delete": True})
    _serve_decide(client, w, keys["pump"])
    th.join(5)
    assert res[0].status_code == 403
    # Antwort des Menschen: Worker -> CLI (operator.decision mit sender) -> pump/answer -> Inbox
    s = SimpleNamespace(loop=client.portal.call(asyncio.get_running_loop))
    _vote(w, s, one["id"], "option", 1)
    _wait(lambda: any(t == "operator.decision" for t, _o, _d in w.sent))
    topic, ev, dest = next(x for x in w.sent if x[0] == "operator.decision")
    assert dest == [CLI] and ev["sender"] == "Mac: Produkt To-dos"
    assert client.post("/api/helper/pump/answer", headers=_h(keys["pump"]),
                       json={"sender": "Mac: Fremd", "event": ev}).status_code == 404
    ans = client.post("/api/helper/pump/answer", headers=_h(keys["pump"]), json={"sender": ev["sender"], "event": ev})
    assert ans.status_code == 200
    # Kopie für das eigene next der CLI (Produktentscheidung 19.10.): Absender getrennt, mit Frage
    hd = ans.json()["helper_decision"]
    assert {k: hd.get(k) for k in ("type", "from", "label", "id", "number", "question", "verdict", "option")} == {
        "type": "helper_decision", "from": "Produkt To-dos", "label": "Mac", "id": one["id"], "number": 1,
        "question": "Deploy?", "verdict": "option", "option": 1}
    assert client.get("/api/activity/relay/next", headers=_h(tok),
                      params={"from": "Andere", "timeout": 0}).json() == {"events": []}
    got = client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "Produkt To-dos", "timeout": 0}).json()
    assert [(e["type"], e["id"], e["verdict"], e["option"]) for e in got["events"]] == [
        ("decision", one["id"], "option", 1)]


def test_cli_hub_decide_times_out_when_cli_does_not_answer(client, monkeypatch):
    monkeypatch.setattr(helpers, "DECIDE_WAIT_S", 0.3)
    out, _keys = _cli_hub(client, monkeypatch)
    r = client.post("/api/activity/relay/decide", headers=_h(out["token"]), json={"from": "A", "question": "Q?"})
    assert r.status_code == 503


# ---- Umfang: nur Daten ----------------------------------------------------------------- #
def test_helper_token_cannot_say_join_or_mint(client, monkeypatch):
    out, _keys = _cli_hub(client, monkeypatch)
    tok = out["token"]
    j = _join(client, name="dev2", identity="dev2-bridge")
    btok = client.post("/api/helper/credential", headers=_h(j["session"]), json={"label": "Mac"}).json()["token"]
    for t in (tok, btok):
        assert client.post("/api/bridge/say", headers=_h(t), json={"text": "Hallo"}).status_code == 404
        assert client.get("/api/bridge/next?timeout=0", headers=_h(t)).status_code == 404
        assert client.post("/api/bridge/status", headers=_h(t), json={"doing": "x"}).status_code == 404
        assert client.post("/api/bridge/send", headers=_h(t),
                           json={"topic": "operator.say", "payload": {"text": "x"}}).status_code == 404
        assert client.post("/api/helper/credential", headers=_h(t), json={"label": "X"}).status_code == 404
        assert client.get("/api/helper/pump", headers=_h(t)).status_code == 404
        # kein Join: der Token ist keine Einladung
        r = client.post("/api/bridge/join", json={"invite_url": f"https://voicehook.ai/r/{ROOM}?invite={t}",
                                                  "name": "Fremd"})
        assert r.status_code == 403


def test_solo_helpers_are_no_bridge_session(client, monkeypatch):
    out, _keys = _cli_hub(client, monkeypatch)
    monkeypatch.setattr(srv, "_room_is_solo", lambda room: True)
    assert client.post("/api/activity/relay/status", headers=_h(out["token"]),
                       json={"from": "A", "doing": "x"}).status_code == 200
    assert not bridge.REGISTRY.active()   # Hub ist keine Bridge-Session, kein Chip, keine Stimme


# ---- Ende mit dem Call ----------------------------------------------------------------- #
def test_cli_hub_ends_with_call(client, monkeypatch):
    out, keys = _cli_hub(client, monkeypatch)
    monkeypatch.setattr(helpers, "_room_ended", lambda room: "host_left")
    r = client.post("/api/activity/relay", headers=_h(out["token"]), json={"text": "x"})
    assert r.status_code == 410
    assert client.get("/api/helper/pump", headers=_h(keys["pump"])).json()["ended"] is True
    assert client.post("/api/helper/credential", headers=_h(keys["jwt"]), json={"label": "Mac"}).status_code == 410


def test_cli_leave_ends_hub(client, monkeypatch):
    out, keys = _cli_hub(client, monkeypatch)
    assert client.post("/api/helper/pump/end", headers=_h(keys["pump"])).status_code == 200
    r = client.post("/api/activity/relay/status", headers=_h(out["token"]), json={"from": "A", "doing": "x"})
    assert r.status_code == 410 and "left the call" in r.json()["detail"]


def test_cli_hub_ends_when_pump_goes_silent(client, monkeypatch):
    out, keys = _cli_hub(client, monkeypatch)
    hub = helpers.HUBS.active()[0]
    hub.last_pump_at -= helpers.PUMP_STALE_S + 1
    assert client.post("/api/activity/relay", headers=_h(out["token"]), json={"text": "x"}).status_code == 503
    hub.last_pump_at -= helpers.PUMP_GONE_S
    assert client.post("/api/activity/relay", headers=_h(out["token"]), json={"text": "x"}).status_code == 410


def test_bridge_credential_dies_with_session(client):
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = client.post("/api/helper/credential", headers=_h(j["session"]), json={"label": "Mac"}).json()["token"]
    client.post("/api/bridge/leave", headers=_h(j["session"]), json={})
    assert client.post("/api/activity/relay", headers=_h(tok), json={"text": "x"}).status_code == 410


@pytest.mark.parametrize("kind", ["cli", "bridge"])
def test_rotate_revokes_earlier_credentials(client, monkeypatch, kind):
    if kind == "cli":
        out, keys = _cli_hub(client, monkeypatch)
        owner = keys["pump"]
    else:
        owner = _join(client, name="dev2", identity="dev2-bridge")["session"]
        out = client.post("/api/helper/credential", headers=_h(owner), json={"label": "Mac"}).json()
    old = out["token"]
    new = client.post("/api/helper/credential", headers=_h(owner), json={"label": "Mac", "rotate": True}).json()["token"]
    r = client.post("/api/activity/relay", headers=_h(old), json={"text": "x"})
    assert r.status_code == 403 and r.json()["detail"] == "relay token revoked"
    assert client.post("/api/activity/relay", headers=_h(new), json={"text": "x"}).status_code == 200


def test_cli_hub_survives_server_restart(client, monkeypatch):
    """voicehook-http neu gestartet (Hubs nur im Speicher): der Pump-Token baut den Hub mit
    derselben Kennung wieder auf, Helfer-Tokens bleiben gültig; gefälscht -> 404."""
    out, keys = _cli_hub(client, monkeypatch)
    monkeypatch.setattr(helpers, "HUBS", helpers.Hubs())
    assert _pump(client, keys["pump"], 0) == []
    assert client.post("/api/activity/relay", headers=_h(out["token"]), json={"text": "x"}).status_code == 200
    assert _pump(client, keys["pump"], 0)[0]["kind"] == "activity"
    forged = keys["pump"][:-4] + ("AAAA" if not keys["pump"].endswith("AAAA") else "BBBB")
    assert client.get("/api/helper/pump", headers=_h(forged)).status_code == 404
    # Call vorbei: kein Neuaufbau
    monkeypatch.setattr(helpers, "HUBS", helpers.Hubs())
    monkeypatch.setattr(helpers, "_room_ended", lambda room: "host_left")
    assert client.get("/api/helper/pump", headers=_h(keys["pump"])).status_code == 404


def test_cli_rotate_returns_new_pump_token(client, monkeypatch):
    _out, keys = _cli_hub(client, monkeypatch)
    rot = client.post("/api/helper/credential", headers=_h(keys["pump"]), json={"label": "Mac", "rotate": True}).json()
    assert rot["pump"]["token"] != keys["pump"]
    monkeypatch.setattr(helpers, "HUBS", helpers.Hubs())   # Neustart: neue Kennung bleibt
    _pump(client, rot["pump"]["token"], 0)
    assert client.post("/api/activity/relay", headers=_h(rot["token"]), json={"text": "x"}).status_code == 200


# ---- Operator-Rejoin: Helfer-Credential überlebt Raum+Identität (Produktentscheidung 22.10.) --------- #
# Heute stirbt beim Neuverbinden des Routers jedes Helfer-Credential mit 410 "session ended",
# weil es an die einzelne Join-Session des Operators hing. Fix: Gültigkeit an Raum + Identität
# des ausstellenden Operators binden, nicht an die konkrete Join-Session. Ein reexec/rejoin
# desselben Operators (gleiche Identität, gleicher Raum) invalidiert die Helfer-Credentials
# NICHT; sie bleiben gültig, bis der Call endet oder der Operator wirklich leave-t.
def test_helper_credential_survives_operator_rejoin(client, monkeypatch):
    """Operator verliert kurz die Verbindung (reexec/rejoin, Hub läuft ins main_gone-Zeitfenster),
    tritt mit derselben Identität in denselben Raum wieder bei: die vorher ausgestellten
    Helfer-Credentials bleiben gültig (gleiche Kennung), kein 410."""
    out, keys = _cli_hub(client, monkeypatch)
    old_tok = out["token"]
    hub = helpers.HUBS.active()[0]
    old_id = hub.relay_current_id()

    # Operator weg (transienter Verlust: der Pump holt eine Weile nicht mehr ab -> main_gone).
    hub.last_pump_at -= helpers.PUMP_GONE_S + helpers.PUMP_STALE_S + 1
    hub.refresh()
    assert hub.ended and hub.end_reason == "main_gone"

    # Operator tritt mit DERSELBEN Identität in DENSELBEN Raum wieder bei (neuer LiveKit-Join).
    out2, keys2 = _cli_hub(client, monkeypatch)
    new_hub = helpers.HUBS.active()[0]
    assert new_hub is not hub                                  # frischer Hub
    assert new_hub.relay_owns(old_id)                          # erbt aber die Kennung
    # Pump-Token traegt Raum, Identitaet und dieselbe (vererbte) Kennung; der Ablauf-Zeitstempel
    # darf zwischen zwei Joins abweichen, daher strukturell vergleichen (nicht als String: sonst
    # flaky, wenn die zwei Joins ueber eine Sekundengrenze fallen -> anderer exp -> andere Signatur).
    def _pump_rik(tok: str) -> tuple[str, str, str]:
        p = tok.split(".")

        def _dec(s: str) -> str:
            return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode()
        return _dec(p[0]), _dec(p[2]), _dec(p[3])              # room, identity, sid (Kennung)
    assert _pump_rik(keys2["pump"]) == _pump_rik(keys["pump"])  # gleicher Raum + Identitaet + Kennung

    # Das ALTE Helfer-Credential (aus der ersten Join-Session) ist noch gültig: 200, nie 410.
    r = client.post("/api/activity/relay/status", headers=_h(old_tok),
                    json={"from": "Produkt To-dos", "doing": "Ring-Test"})
    assert r.status_code == 200, r.text
    assert _pump(client, keys2["pump"], 0)[0]["kind"] == "status"
    # und das frisch ausgestellte ebenso
    assert client.post("/api/activity/relay", headers=_h(out2["token"]),
                       json={"text": "x"}).status_code == 200


def test_helper_credential_dies_on_real_operator_leave(client, monkeypatch):
    """Positivkontrolle der Abgrenzung: ein ECHTES leave (POST /api/helper/pump/end) beendet
    die Bindung. Tritt der Operator danach wieder bei, erbt der neue Hub die alte Kennung NICHT
    mehr — ein genuiner Leave ist terminal, das alte Credential bleibt tot (403 revoked)."""
    out, keys = _cli_hub(client, monkeypatch)
    old_tok = out["token"]
    old_id = helpers.HUBS.active()[0].relay_current_id()

    assert client.post("/api/helper/pump/end", headers=_h(keys["pump"])).status_code == 200
    # altes Credential sofort tot
    assert client.post("/api/activity/relay/status", headers=_h(old_tok),
                       json={"from": "A", "doing": "x"}).status_code == 410

    # Operator tritt neu bei: frischer Hub, erbt die Kennung des echten Leave NICHT.
    out2, _keys2 = _cli_hub(client, monkeypatch)
    new_hub = helpers.HUBS.active()[0]
    assert not new_hub.relay_owns(old_id)
    # altes Credential bleibt tot (nach echtem Leave terminal): 410 session ended / 403 revoked
    r = client.post("/api/activity/relay/status", headers=_h(old_tok), json={"from": "A", "doing": "x"})
    assert r.status_code in (403, 410)
    # das neue Credential des wieder beigetretenen Operators funktioniert
    assert client.post("/api/activity/relay", headers=_h(out2["token"]),
                       json={"text": "x"}).status_code == 200


def test_helper_credential_dies_when_call_ends_despite_rejoin_window(client, monkeypatch):
    """Positivkontrolle: endet der CALL (nicht nur die Join-Session), sterben die Credentials,
    auch wenn der Operator es mit demselben Identity-Token erneut versucht."""
    out, keys = _cli_hub(client, monkeypatch)
    old_id = helpers.HUBS.active()[0].relay_current_id()
    monkeypatch.setattr(helpers, "_room_ended", lambda room: "host_left")
    # Rejoin-Versuch nach Call-Ende: kein Hub, kein geerbtes Credential
    assert client.post("/api/helper/credential", headers=_h(keys["jwt"]),
                       json={"label": "Mac"}).status_code == 410
    assert client.post("/api/activity/relay", headers=_h(out["token"]), json={"text": "x"}).status_code == 410
    assert old_id  # Kennung existierte; nach Call-Ende aber kein aktiver Hub mehr
    assert not helpers.HUBS.active()


def test_cli_hub_decide_error_from_cli_is_passed_on(client, monkeypatch):
    out, keys = _cli_hub(client, monkeypatch)
    th, res = _helper_decide(client, out["token"], {"from": "A", "question": "Q?"})
    it = next(i for i in _pump(client, keys["pump"], 5) if i["kind"] == "decide")
    client.post("/api/helper/pump/result", headers=_h(keys["pump"]),
                json={"id": it["id"], "result": {"ok": False, "status": 200, "error": "voicebot not in the call"}})
    th.join(5)
    assert res[0].status_code == 502 and res[0].json()["detail"] == "voicebot not in the call"
