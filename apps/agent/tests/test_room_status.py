"""Alter Tab, beendeter Raum (Produktentscheidung 23.10.: morgens alten Tab, "Beitreten" -> nichts).

Server-Seite:
  - Leerer Raum (kein Mensch) wird nach 120 s beendet (VH-R27): danach 410 auf /api/token
    und GET /api/room/status meldet "ended".
  - Positivkontrolle VH-R25: ein Raum MIT Mensch läuft beliebig lange (hier 30 h Scans),
    wird nie beendet, Status bleibt "active".
  - /api/room/status verrät ohne Einladung nur den Zustand: keinen Grund, keine
    Teilnehmer, keine Kosten (VH-R26). Ungültiger Slug -> 422, eigenes Rate-Limit.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import agent.server as srv
from agent import freetier
from agent.billing import db as billing_db
from agent.redispatch import Redispatcher
from agent.server import app
from agent.tokens import mint_invite

SECRET = "test-secret-do-not-use"
ROOM = "calm-ember-tide-XTWQ"
HUMAN = {"identity": "host-ut46y7", "kind": "STANDARD"}
DELTA = {"identity": "agent-AJ_x", "kind": "AGENT"}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("INVITE_SECRET", SECRET)
    monkeypatch.setenv("LIVEKIT_API_KEY", "API_TEST")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "secret_test_value")
    monkeypatch.setenv("LIVEKIT_URL", "wss://rtc.test")
    monkeypatch.setattr(srv, "_ensure_agent_dispatched", lambda *a, **k: None)
    monkeypatch.setattr(srv, "_ensure_room", lambda room: None)
    monkeypatch.setattr(srv, "_STATUS_HITS", {})
    freetier.register_room(ROOM, "normal", [], exempt=True)


def _status(room: str = ROOM):
    return TestClient(app).get("/api/room/status", params={"room": room})


def _human_token():
    return TestClient(app).post("/api/token", json={
        "room": ROOM, "identity": "host-ut46y7", "invite": mint_invite(ROOM, 600, secret=SECRET)})


def _janitor(rooms, t):
    deleted: list[str] = []
    rd = Redispatcher(list_rooms=lambda: list(rooms), list_participants=lambda r: rooms[r],
                      dispatch=lambda r, a: None, mode_of=lambda r: "normal", clock=lambda: t[0],
                      delete_room=deleted.append, mark_ended=freetier.mark_room_ended)
    return rd, deleted


def test_fresh_room_is_active():
    r = _status()
    assert r.status_code == 200, r.text
    assert r.json() == {"room": ROOM, "state": "active"}
    assert r.headers.get("cache-control") == "no-store"


def test_empty_room_ends_after_120s_then_token_410_and_status_ended():
    t = [0.0]
    rooms = {ROOM: [DELTA]}                     # nur Delta, kein Mensch mehr
    rd, deleted = _janitor(rooms, t)
    rd.scan()
    t[0] = 119.0
    rd.scan()
    assert deleted == [] and _status().json()["state"] == "active"   # Frist läuft noch
    t[0] = 120.0
    rd.scan()
    assert deleted == [ROOM]
    assert freetier.room_ended(ROOM) == "no_human"
    assert _human_token().status_code == 410
    assert _status().json() == {"room": ROOM, "state": "ended"}


def test_room_with_human_runs_for_hours_and_stays_active():
    """VH-R25: keine Maximaldauer für laufende Calls, in keinem Modus."""
    t = [0.0]
    rooms = {ROOM: [HUMAN, DELTA]}
    rd, deleted = _janitor(rooms, t)
    for _ in range(30 * 60):                    # 30 h, ein Scan je Minute
        rd.scan()
        t[0] += 60.0
    assert deleted == []
    assert freetier.room_ended(ROOM) is None
    assert _status().json()["state"] == "active"
    assert _human_token().status_code == 200


def test_closed_wallet_binding_is_ended():
    with billing_db._Tx() as conn:
        acc = billing_db._new_account(conn, "status@example.invalid")
    billing_db.bind_room(ROOM, acc, "normal", 600)
    assert _status().json()["state"] == "active"
    billing_db.close_room(ROOM)
    assert _status().json()["state"] == "ended"


def test_status_leaks_no_reason_participants_or_costs():
    freetier.mark_room_ended(ROOM, "wallet_empty")
    body = _status().json()
    assert set(body) == {"room", "state"}
    assert "wallet" not in str(body)


@pytest.mark.parametrize("room", ["", "x", "../etc", "calm-ember-tide", "CALM-ember-tide-XTWQ"])
def test_invalid_slug_is_422(room):
    assert _status(room).status_code == 422


def test_status_has_its_own_rate_limit():
    codes = [_status().status_code for _ in range(srv._STATUS_LIMIT + 1)]
    assert codes[:-1] == [200] * srv._STATUS_LIMIT
    assert codes[-1] == 429


# Abgelaufene Einladung (Gegenprüfung 23.10.): Host-Einladungen gelten 24 h. Ein Tab vom
# Vortag auf einen beendeten Raum bekam 403 "invalid invite: expired" statt 410, die Seite
# zeigte dann keinen Knopf "Neuen Call starten". Beendet schlägt abgelaufen; ein aktiver
# Raum bleibt mit abgelaufener Einladung zu (403).

def _expired_token():
    old = int(__import__("time").time()) - 2 * 86400
    return TestClient(app).post("/api/token", json={
        "room": ROOM, "identity": "host-ut46y7", "invite": mint_invite(ROOM, 86400, secret=SECRET, now=old)})


def test_expired_invite_on_ended_room_is_410():
    freetier.mark_room_ended(ROOM, "no_human")
    r = _expired_token()
    assert r.status_code == 410, r.text
    assert "call has ended" in r.json()["detail"]


def test_expired_invite_on_closed_binding_is_410():
    with billing_db._Tx() as conn:
        acc = billing_db._new_account(conn, "expired@example.invalid")
    billing_db.bind_room(ROOM, acc, "normal", 600)
    billing_db.close_room(ROOM)
    assert _expired_token().status_code == 410


def test_expired_invite_on_active_room_stays_403():
    """Positivkontrolle Sicherheit: aktiver Raum, abgelaufene Einladung -> kein Zugang."""
    r = _expired_token()
    assert r.status_code == 403, r.text
    assert r.json()["detail"] == "invalid invite: expired"
    assert _human_token().status_code == 200        # gültige Einladung kommt weiter rein


def test_bad_signature_on_ended_room_stays_403():
    """Nur eine echte (signierte) Einladung für genau diesen Raum erfährt 'beendet'."""
    freetier.mark_room_ended(ROOM, "no_human")
    r = TestClient(app).post("/api/token", json={
        "room": ROOM, "identity": "host-ut46y7", "invite": mint_invite(ROOM, 600, secret="wrong")})
    assert r.status_code == 403
