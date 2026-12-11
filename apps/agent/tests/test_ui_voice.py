"""Statusboard und Aktivitätslog per Sprache öffnen/schließen (Produktentscheidung 10.10.2026):
deterministische Muster (uivoice.parse_ui), Datenpaket delta.ui an die Menschen, fester
Bestätigungssatz statt LLM-Antwort, Agent bekommt den Turn nicht als Auftrag."""

from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import StopResponse

from agent import lang as call_lang
from agent.relay import RelayAgent, build_relay_handlers
from agent.tests.test_status_takt import CL, Clock, TaktSession
from agent.uivoice import TOPIC_UI, confirm_ui, parse_ui

HUMAN = "user-abc"
B, L = ("board", True), ("log", True)


# ── 1. Muster ─────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(("text", "want"), [
    ("Zeig mir das Statusboard.", [B]), ("Zeig mal das Board.", [B]),
    ("Kannst du mir das Statusboard zeigen?", [B]), ("Status-Board anzeigen.", [B]),
    ("Mach das Board auf.", [B]), ("Board auf.", [B]),
    ("Öffne das Aktivitätslog.", [L]), ("Blende das Log ein.", [L]),
    ("Log ausblenden.", [("log", False)]), ("Blende das Log aus.", [("log", False)]),
    ("Versteck das Log, bitte.", [("log", False)]), ("Log weg.", [("log", False)]),
    ("Mach das Board zu.", [("board", False)]), ("Statusboard schließen.", [("board", False)]),
    ("Zeig Board und Log.", [B, L]), ("Schließ beide.", [("board", False), ("log", False)]),
    ("Show me the status board.", [B]), ("Open the log please.", [L]),
    ("Hide the activity log.", [("log", False)]), ("Close the board.", [("board", False)]),
    ("Show board and log.", [B, L]), ("Close both.", [("board", False), ("log", False)]),
])
def test_parse_positive(text: str, want: list) -> None:
    assert parse_ui(text) == want


@pytest.mark.parametrize("text", [
    "Das Statusboard ist gut.", "Was steht im Log?", "Das Board zeigt nichts an.",
    "Im Log steht ein Fehler, zeig mal.", "Zeig mir, was Claude gerade macht.",
    "Zeig mir das Board und mach es dann zu.", "Log mich aus.", "Ich schließe das Fenster.",
    "Updates aus.", "Mach weiter.", "Zeig mir den Stand.",
    "The board looks fine.", "What is on the board?", "Show me what you did.", "Log in.",
    "Can you close the deal and update the board with the numbers from today?", "", None,
])
def test_parse_negative(text) -> None:  # noqa: ANN001
    assert parse_ui(text) is None


def test_confirm_texts_de_en(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(call_lang, "is_en", lambda: False)
    assert confirm_ui([B]) == "Statusboard ist offen."
    assert confirm_ui([("log", False)]) == "Aktivitätslog ist zu."
    assert confirm_ui([B, L]) == "Ich öffne Board und Log."   # Handy: nur ein Panel sichtbar
    assert confirm_ui([("board", False), ("log", False)]) == "Statusboard und Aktivitätslog sind zu."
    monkeypatch.setattr(call_lang, "is_en", lambda: True)
    assert confirm_ui([B]) == "Status board is open."
    assert confirm_ui([("log", False)]) == "Activity log is closed."
    assert confirm_ui([("board", False), ("log", False)]) == "Status board and activity log are closed."
    assert confirm_ui([B, L]) == "Opening the board and the log."


# ── 2. Relay: Paket an Menschen, fester Satz, keine LLM-Antwort ───────────────────────
async def _setup(present: bool = True, live: bool = False):  # noqa: ANN202
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {
        CL: SimpleNamespace(identity=CL, name=CL, attributes={"vh.role": "agent", "vh.name": "Claude"}),
        HUMAN: SimpleNamespace(identity=HUMAN, name="Inhaber", attributes={}),
    }
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=room, live=live, say_quiet=0.01, hold_s=30, clock=Clock())
    if present:
        await h.on_agent_presence(True, "Claude", operators=[CL])
    return agent, session, h, room


def _ui_sent(room) -> list[tuple[dict, list]]:  # noqa: ANN001
    return [(json.loads(c.kwargs["payload"]), c.kwargs.get("destination_identities"))
            for c in room.local_participant.publish_data.await_args_list
            if c.kwargs.get("topic") == TOPIC_UI]


async def _turn(agent, text: str) -> None:  # noqa: ANN001
    await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(text_content=text))


@pytest.mark.asyncio
async def test_voice_opens_board_packet_to_humans_and_fixed_sentence(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(call_lang, "is_en", lambda: False)
    agent, session, h, room = await _setup()
    with pytest.raises(StopResponse):
        await _turn(agent, "Zeig mir das Statusboard.")
    await asyncio.sleep(0)
    assert _ui_sent(room) == [({"panel": "board", "open": True, "via": "voice"}, [HUMAN])]
    assert session.said == ["Statusboard ist offen."]
    assert h.is_ui_command("Log ausblenden.") is True
    assert h.is_ui_command("Das Statusboard ist gut.") is False


@pytest.mark.asyncio
async def test_voice_both_panels_two_packets() -> None:
    agent, _s, _h, room = await _setup()
    with pytest.raises(StopResponse):
        await _turn(agent, "Schließ Board und Log.")
    await asyncio.sleep(0)
    assert [p for p, _d in _ui_sent(room)] == [
        {"panel": "board", "open": False, "via": "voice"}, {"panel": "log", "open": False, "via": "voice"}]


@pytest.mark.asyncio
async def test_no_panels_without_agent_or_in_live() -> None:
    agent, session, h, room = await _setup(present=False)
    await _turn(agent, "Zeig mir das Statusboard.")      # normaler Turn, keine StopResponse
    assert _ui_sent(room) == [] and session.said == [] and h.is_ui_command("Zeig das Board.") is False
    _a, _s, h2, _r = await _setup(live=True)
    assert h2.is_ui_command("Zeig das Board.") is False


@pytest.mark.asyncio
async def test_normal_sentence_about_board_is_a_normal_turn() -> None:
    agent, session, _h, room = await _setup()
    with contextlib.suppress(StopResponse):
        await _turn(agent, "Das Statusboard ist gut.")
    assert _ui_sent(room) == [] and session.said == []


def test_worker_ui_phrase_only_to_humans(monkeypatch):  # noqa: ANN001
    from types import SimpleNamespace as N

    from agent.tests.test_worker import _entrypoint_transcripts

    ev = [("user_input_transcribed", N(transcript="Zeig mir das Statusboard.", is_final=True, item_id=None)),
          ("user_input_transcribed", N(transcript="Das Statusboard ist gut.", is_final=True, item_id=None)),
          ("_turn_end", None)]
    out, _seen = _entrypoint_transcripts(monkeypatch, False, ev)
    # Mitschrift: eine Zeile je Turn (Produktentscheidung 17.10.); Operator am Turn-Ende nur den normalen
    # Satz, den Befehl nie
    assert [(m["text"], d) for m, d in out] == [("Zeig mir das Statusboard.", ["inhaber-laptop-web"]),
                                                ("Zeig mir das Statusboard. Das Statusboard ist gut.", ["inhaber-laptop-web"]),
                                                ("Das Statusboard ist gut.", ["claude-cli"])]


def test_ring_on_off_by_voice():
    """Ring an/aus per Sprache (Produktentscheidung 19.10.): Panel "ring", open = an; "ring me up" ist kein Befehl."""
    assert parse_ui("Ring aus") == [("ring", False)]
    assert parse_ui("bitte Kringel an") == [("ring", True)]
    assert parse_ui("turn the ring off") == [("ring", False)]
    assert parse_ui("Delta, mach den Ring wieder an") == [("ring", True)]
    assert parse_ui("ring me up") is None
    assert parse_ui("der Ring ist schön") is None
    assert confirm_ui([("ring", False)]) == "Der Ring ist aus."
    assert confirm_ui([("ring", True)]) == "Der Ring ist an."
