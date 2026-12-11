"""Live: Delta fordert nie zum Einladen auf, wenn ein Agent im Raum ist (Produktentscheidung 07.10.2026).

Raum solid-quiet-vivid-T24P: Claude war per CLI im Raum und arbeitete, Delta sagte trotzdem
mehrfach "Hol jetzt mal deine KI dazu ... über den Einladungslink". Gemini Live kann den
Werksrollen-Text vom Start nicht löschen ("does not support removing messages"). Fix:
(1) Join-Turn sagt ausdrücklich "<Name> ist im Call und arbeitet, fordere NIE zum Einladen
auf", Guide-Anteile sind bedingt formuliert; (2) Code-Schutz: Delta-Transkript mit
Einlade-Aufforderung bei anwesendem Agenten -> sofort unterbrechen, loggen.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from agent import live
from agent.guide import VOICEHOOK_GUIDE
from agent.outfilter import is_invite_pitch
from agent.relay import RelayAgent, build_relay_handlers
from agent.tests.test_say_queue import FakeHandle, FakeSession, _room


@pytest.mark.parametrize("text", [
    "Hol jetzt mal deine KI dazu.",
    "Holst du deine KI dazu? Dann geht es los.",
    "Das geht ganz einfach über den Einladungslink.",
    "Lade doch deine KI ein, dann kann sie mithören.",
    "Lad Claude Code ein.",
    "Drück unten auf den Knopf Deine KI hinzufügen.",
    "Why not invite your AI into the call?",
    "Just bring your agent in with the invite link.",
    "Add your AI agent to the call.",
])
def test_invite_pitch_detected(text):
    assert is_invite_pitch(text)


@pytest.mark.parametrize("text", [
    "Claude baut gerade den Fix.",
    "Moment, Claude schaut.",
    "Die Hauptstadt von Frankreich ist Paris.",
    "Ich lade die Seite neu.",
    "Claude ist dran und meldet sich gleich mit dem Ergebnis.",
    "Your agent is working on it.",
    "",
])
def test_normal_speech_not_invite_pitch(text):
    assert not is_invite_pitch(text)


def test_joined_turn_forbids_invite_pitch():
    t = live.live_agent_joined_user("Claude")
    assert "Claude ist im Call und arbeitet." in t
    assert "Fordere NIE dazu auf, eine KI einzuladen oder dazuzuholen" in t
    assert "Dein Agent ist im Call und arbeitet." in live.live_agent_joined_user(None)


def test_guide_invite_parts_are_conditional():
    assert "Dein Ziel, nur solange keine KI im Raum ist:" in VOICEHOOK_GUIDE
    assert "nur solange noch keine KI im Raum ist" in VOICEHOOK_GUIDE


async def _stream(chunks):  # noqa: ANN001, ANN202
    for c in chunks:
        yield c


def _live(present: bool):  # noqa: ANN202
    session, room = FakeSession(), _room()
    agent = RelayAgent(instructions="x")
    agent.update_chat_ctx = AsyncMock()
    agent.update_instructions = AsyncMock()
    h = build_relay_handlers(session, agent, room=room, live=True)
    return session, agent, h


async def _run_tr(agent, chunks):  # noqa: ANN001, ANN202
    return [c async for c in agent.transcription_node(_stream(chunks), None)]


@pytest.mark.asyncio
async def test_live_guard_interrupts_delta_invite_pitch_when_agent_present(caplog):
    session, agent, h = _live(True)
    await h.on_agent_presence(True, "Claude")
    delta = FakeHandle("...")
    session.agent_state, session.current_speech = "speaking", delta
    caplog.set_level("INFO")
    out = await _run_tr(agent, ["Gern. Hol jetzt mal ", "deine KI dazu, über den ", "Einladungslink."])
    await asyncio.sleep(0)
    assert delta.interrupted is True
    assert "[invite-guard]" in caplog.text
    assert "".join(out).startswith("Gern.")


@pytest.mark.asyncio
async def test_live_guard_quiet_without_agent():
    session, agent, _h = _live(False)
    delta = FakeHandle("...")
    session.agent_state, session.current_speech = "speaking", delta
    await _run_tr(agent, ["Hol jetzt mal deine KI dazu."])
    assert delta.interrupted is False                      # Werksrolle: Einladen ist das Ziel


@pytest.mark.asyncio
async def test_live_guard_leaves_operator_say_alone():
    """Sagt der Agent selbst etwas über Einladungen (operator.say), wird nicht geschnitten."""
    session, agent, h = _live(True)
    await h.on_agent_presence(True, "Claude")
    from agent.tests.test_say_queue import _pkt

    await h.on_say(_pkt({"text": "Lade bitte auch Codex über den Einladungslink ein.", "seq": 1}))
    await asyncio.sleep(0.05)
    assert len(session.handles) == 1
    op = session.handles[0]
    session.agent_state, session.current_speech = "speaking", op
    await _run_tr(agent, ["Lade bitte auch Codex über den Einladungslink ein."])
    assert op.interrupted is False


@pytest.mark.asyncio
async def test_live_guard_normal_speech_passes():
    session, agent, h = _live(True)
    await h.on_agent_presence(True, "Claude")
    delta = FakeHandle("...")
    session.agent_state, session.current_speech = "speaking", delta
    out = await _run_tr(agent, ["Claude baut ", "gerade den Fix."])
    assert delta.interrupted is False
    assert "".join(out) == "Claude baut gerade den Fix."
