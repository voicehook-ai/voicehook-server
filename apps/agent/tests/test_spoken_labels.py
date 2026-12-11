"""Gesprochener Text nennt Agenten beim Label (Produktentscheidung 10.10.2026): Sobald irgendein Name
verfügbar ist, sagt Delta nie "your agent", "dein Agent", "deine KI" oder "your AI".

Erzeugt mit 1 und 2 Agenten, DE und EN, über die echten Relay-Handler: Takt-Frage,
Takt-Bestätigung, Takt-Ansage (Turn-Instruktion), Antwort auf die Nachfrage nach dem Stand,
Satz bei nicht erreichbarem Agenten. Prompt-intern darf generische Grammatik bleiben.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import StopResponse

from agent import lang as call_lang
from agent.relay import RelayAgent, build_relay_handlers
from agent.statustakt import TAKT_MARK
from agent.tests.test_status_takt import Clock, TaktSession

GENERIC = ("your agent", "your ai", "dein agent", "deinen agenten", "deinem agenten", "deine ki", "deiner ki")
OPS = [("dev2-bridge-0ad4", "dev2"), ("promo-cli-77aa", "Promo-Agent")]


def _generic(t: str) -> list[str]:
    return [g for g in GENERIC if g in (t or "").lower()]


async def _setup(n: int, en: bool, monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "en" if en else "de")
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {i: SimpleNamespace(identity=i, name="", attributes={"vh.role": "agent", "vh.name": lab})
                                for i, lab in OPS[:n]}
    room.remote_participants["user-x"] = SimpleNamespace(identity="user-x", name="Inhaber", attributes={})
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    clock = Clock()
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30, clock=clock, status_interval_s=0.0)
    await h.on_agent_presence(True, OPS[n - 1][1], operators=[i for i, _ in OPS[:n]])
    h.status_takt_tick()
    return agent, session, h, clock


def _pkt(who: str, payload: dict):  # noqa: ANN202
    return SimpleNamespace(data=json.dumps(payload).encode(), participant=SimpleNamespace(identity=who))


@pytest.mark.asyncio
@pytest.mark.parametrize("n", [1, 2])
@pytest.mark.parametrize("en", [False, True])
async def test_spoken_text_never_generic_when_a_name_is_known(monkeypatch, n: int, en: bool) -> None:  # noqa: ANN001
    agent, session, h, clock = await _setup(n, en, monkeypatch)
    # Takt-Frage (einmal, nach der Begrüßung in einer Pause)
    clock.t += 10
    h.status_takt_tick()
    # Takt-Bestätigung per Sprache
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(
            text_content="Every five minutes." if en else "Alle fünf Minuten."))
    for hd in session.handles:
        hd.finish()
    await h.on_takt(_pkt("user-x", {"stage": "live"}))
    # Takt-Ansage je Agent (Turn-Instruktion nennt den Absender)
    for ident, _lab in OPS[:n]:
        clock.t += 61
        await h.on_status(_pkt(ident, {"doing": "builds the login fix", "open": [], "done": []}))
        clock.t += 3
        h.status_takt_tick()
        for hd in session.handles:
            hd.finish()
    # Nachfrage nach dem Stand: fester Satz aus dem Board des Absenders
    clock.t += 3
    await h.on_user_text("What is dev2 doing right now?" if en else "Was macht dev2 gerade?")
    await h.on_status(_pkt(OPS[0][0], {"doing": "runs the tests", "open": [], "done": []}))
    # Agent nicht erreichbar
    await h.on_alive(_pkt(OPS[n - 1][0], {"alive": False, "ts": 0}))
    await h.on_user_text("What is the status?" if en else "Wie ist der Stand?")
    spoken = list(session.said)
    takt_turns = [r.instructions for r in session.replies if (r.instructions or "").startswith(TAKT_MARK)]
    assert spoken, "nichts gesprochen"
    assert len(takt_turns) >= n, takt_turns
    for t in spoken + takt_turns:
        assert not _generic(t), (t[:160], _generic(t))
    for (_i, lab), turn in zip(OPS[:n], takt_turns[-n:], strict=True):
        assert lab in turn, (lab, turn[:160])
