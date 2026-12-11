"""Zustand je Helfer-Session (Produktentscheidung 19.10.2026): die CLI liest arbeitet|frage|leerlauf|problem
direkt aus den Claude-Code-Hooks (voicehook-agent 0.19.0) und schickt ihn per
POST /api/activity/relay/state. Der Server legt ihn ins Helfer-Board (operator.status mit sub
und state), ohne dessen Inhalt zu ändern; Seite (Pille) und Delta (Helfer-Übersicht) sehen ihn."""

from __future__ import annotations

import pytest

from agent import board as board_mod
from agent import bridge_routes
from agent import helpers as helpers_mod
from agent.boardcache import BoardCache

from .test_bridge import FakeRoom, _env, _h, _join, client  # noqa: F401  (Fixtures)
from .test_relay_decide_status import _mint


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)
    bridge_routes._HELPER_LAST.clear()


def _last():
    return FakeRoom.instances[-1].local_participant.published[-1]


def test_state_keeps_board_and_status_keeps_state(client):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    before = _last()
    r = client.post("/api/activity/relay/state", headers=_h(tok), json={"from": "SE Gate", "state": "arbeitet"})
    # Team 06.11. ("devbox: Session"): ohne gesetztes Board kein leeres Board, nur der Zustand wird gemerkt
    assert r.status_code == 200 and r.json() == {"ok": True, "published": False}
    assert _last() == before
    client.post("/api/activity/relay/status", headers=_h(tok),
                json={"from": "SE Gate", "doing": "Tests, ETA 5 Min", "open": ["PR"]})
    _, payload = _last()
    assert payload["doing"] == "Tests, ETA 5 Min" and payload["state"] == "arbeitet"
    client.post("/api/activity/relay/state", headers=_h(tok), json={"from": "SE Gate", "state": "frage"})
    _, payload = _last()
    assert payload == {"sub": "Mac: SE Gate", "device": "Mac", "doing": "Tests, ETA 5 Min", "open": ["PR"], "done": [],
                       "state": "frage"}
    # anderer Helfer ohne Board: nichts veröffentlicht; "Session" (Fallback-Name der CLI) = 422
    before = _last()
    assert client.post("/api/activity/relay/state", headers=_h(tok),
                       json={"from": "B", "state": "leerlauf"}).json()["published"] is False
    assert _last() == before
    assert client.post("/api/activity/relay/state", headers=_h(tok),
                       json={"from": "Session", "state": "arbeitet"}).status_code == 422


def test_state_validated_and_auth(client):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    assert client.post("/api/activity/relay/state", headers=_h(tok),
                       json={"from": "A", "state": "kaputt"}).status_code == 422
    assert client.post("/api/activity/relay/state", headers=_h(tok), json={"from": "A"}).status_code == 422
    assert client.post("/api/activity/relay/state", headers=_h(tok), json={"state": "frage"}).status_code == 422
    assert client.post("/api/activity/relay/state", json={"from": "A", "state": "frage"}).status_code == 401
    assert client.post("/api/activity/relay/status", headers=_h(tok),
                       json={"from": "A", "doing": "x", "state": "nope"}).status_code == 422


def test_board_state_and_cache_keep_state_only_packet():
    assert board_mod.board_state({"state": "problem"}) == "problem"
    assert board_mod.board_state({"state": "x"}) is None and board_mod.board_state(None) is None
    c = BoardCache()
    c.note("operator.status", "op1", b'{"sub": "Mac: A", "doing": "", "open": [], "done": [], "state": "leerlauf"}')
    assert any(b'"leerlauf"' in p for _t, p in c.replay())
    c.note("operator.status", "op1", b'{"sub": "Mac: A", "doing": "", "open": [], "done": []}')
    assert not any(b'"Mac: A"' in p for _t, p in c.replay())


def test_delta_helper_summary_names_state():
    e = {"key": "Mac: SE Gate", "board": {"doing": "Tests", "open": [], "done": [], "state": "frage"},
         "lines": [], "at": 100.0}
    de = helpers_mod.helpers_block([e], now=130.0, en=False, solo=False)
    en = helpers_mod.helpers_block([e], now=130.0, en=True, solo=False)
    assert "Zustand: wartet auf eine Antwort von dir" in de and "state: waiting for your answer" in en


def test_wartet_is_a_state_of_its_own(client):  # noqa: F811
    """CLI 0.21.2: eine Session, die nur eine Warteschleife fährt (vh-helper next, sleep), meldet
    "wartet" statt "arbeitet"; Seite zeigt eine neutrale Pille, Delta sagt es in der Übersicht."""
    assert "wartet" in board_mod.HELPER_STATES and board_mod.board_state({"state": "wartet"}) == "wartet"
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    client.post("/api/activity/relay/status", headers=_h(tok), json={"from": "Trello", "doing": "Karten sortieren"})
    r = client.post("/api/activity/relay/state", headers=_h(tok), json={"from": "Trello", "state": "wartet"})
    assert r.status_code == 200
    _, payload = _last()
    assert payload["sub"] == "Mac: Trello" and payload["state"] == "wartet"
    e = {"key": "Mac: Trello", "board": {"doing": "", "open": [], "done": [], "state": "wartet"},
         "lines": [], "at": 100.0}
    assert "Zustand: wartet (nur Warteschleife" in helpers_mod.helpers_block([e], now=130.0, en=False, solo=False)
    assert "state: waiting (poll loop" in helpers_mod.helpers_block([e], now=130.0, en=True, solo=False)
