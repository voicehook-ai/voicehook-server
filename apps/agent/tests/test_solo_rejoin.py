"""Solo-Raum: Rejoin desselben Agenten (Vorfall 19.10.: Joins klappten kaum noch).

Die frühere Solo-Sperre im Token-Pfad las die LiveKit-Teilnehmerliste. Ersetzt ein Join die alte Bridge-/MCP-Session desselben Agenten (bridge_routes: end
"replaced"), steht deren Teilnehmer (zufällige Identität "<label>-bridge-xxxx") dort noch
kurz, bis LiveKit den Abgang verarbeitet hat. Ohne Ausnahme zählte dieser Geist als zweiter
Agent: der Rejoin bekam 409 SOLO_TAKEN. Hier simuliert die Teilnehmerliste genau diese
Verzögerung (jede je verbundene Session bleibt gelistet).

Seit 20.10. (Inhaber) gibt es keine Solo-Sperre mehr: ein anderer Agent tritt ebenfalls bei
(eigene Stimme, test_solo_multi_agent.py); der Rejoin desselben Agenten ersetzt weiter die
alte Session statt einen zweiten Chip anzulegen."""

from __future__ import annotations

import pytest

from agent import bridge
from agent import server as srv

from .test_bridge import ROOM, _env, _h, _join, client  # noqa: F401


@pytest.fixture(autouse=True)
def _solo_on(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "1")
    srv._ROOM_SOLO.pop(ROOM, None)


@pytest.fixture
def lk_lag(monkeypatch):
    """LiveKit-Liste mit Verzögerung: voice-ai (kind 4), der Mensch und JEDE Bridge-Session,
    die je verbunden war, auch beendete (LiveKit hat ihren Abgang noch nicht verarbeitet)."""
    def parts(room):
        return ([{"identity": "voice-ai-1", "kind": 4, "attributes": {}},
                 {"identity": "host-user", "kind": 0, "attributes": {}}]
                + [{"identity": s.identity, "kind": 0, "attributes": {"vh.role": "agent"}}
                   for s in bridge.REGISTRY.sessions.values() if s.room_name == room])
    monkeypatch.setattr(srv, "_lk_participants", parts)


def _active() -> list[bridge.Session]:
    return [s for s in bridge.REGISTRY.active() if s.room_name == ROOM]


def test_same_agent_rejoin_within_seconds_succeeds(client, lk_lag):  # noqa: F811
    first = _join(client, label="Claude")
    second = _join(client, label="Claude")          # sofort danach: alter Teilnehmer noch gelistet
    act = _active()
    assert len(act) == 1 and act[0].label == "Claude"
    assert client.post("/api/bridge/say", headers=_h(first["session"]), json={"text": "x"}).status_code == 410
    assert client.post("/api/bridge/say", headers=_h(second["session"]), json={"text": "x"}).status_code == 200


def test_same_explicit_identity_rejoin_succeeds(client, lk_lag):  # noqa: F811
    _join(client, identity="mac-claude", label="A")
    _join(client, identity="mac-claude", label="B")
    act = _active()
    assert len(act) == 1 and act[0].label == "B"


def test_join_after_own_session_left_succeeds(client, lk_lag):  # noqa: F811
    j = _join(client, label="Claude")
    assert client.post("/api/bridge/leave", headers=_h(j["session"])).status_code == 200
    _join(client, label="Claude Code")              # neuer Chat, anderes Label: Geist zählt nicht
    assert len(_active()) == 1


def test_foreign_second_agent_joins_too(client, lk_lag):  # noqa: F811
    """Produktentscheidung 20.10.: ein anderer Agent tritt dem Solo-Call bei (eigene Stimme), kein 409."""
    _join(client, label="Claude")
    r = client.post("/api/bridge/join", json={"invite_url": f"https://voicehook.ai/r/{ROOM}",
                                              "label": "Codex", "model": "m"})
    assert r.status_code == 200, r.text
    assert sorted(s.label for s in _active()) == ["Claude", "Codex"]
