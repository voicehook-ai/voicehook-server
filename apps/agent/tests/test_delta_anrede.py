"""Der Mensch spricht Delta direkt an (Produktentscheidung 10.10.2026, Raum FHQL, EN, 2 Agenten):
"Data, keep me updated on board and activity" -> Delta stellt den Takt um, statt still zu
bleiben; Panels per Anrede; Fragen zum Stand beantwortet Delta ohne einen Agenten zu wecken;
Aufträge lehnt er nie ab: "Ich prüfe das gerade.", der Agent übernimmt (Produktentscheidung 19.10.)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from livekit.agents import StopResponse

from agent import lang as call_lang
from agent.delta_turn import is_question, is_task, route_line, strip_address
from agent.statustakt import TOPIC_TAKT, parse_takt
from agent.tests.test_takt_labels import _two_agents
from agent.uivoice import TOPIC_UI


@pytest.mark.parametrize(("text", "rest"), [
    ("Data, keep me updated on board and activity.", "keep me updated on board and activity."),
    ("Hey Delta, zeig mir das Statusboard.", "zeig mir das Statusboard."),
    ("Delta: was macht dev2 gerade?", "was macht dev2 gerade?"),
    ("Was macht dev2 gerade, Delta?", "Was macht dev2 gerade"),
    ("Della, every five minutes please", "every five minutes please"),
    ("I need the data from the board.", "I need the data from the board."),
])
def test_strip_address(text: str, rest: str) -> None:
    assert strip_address(text) == rest


@pytest.mark.parametrize(("text", "mode"), [
    ("Data, keep me updated on board and activity.", "ereignis"),
    ("Delta, keep me posted.", "ereignis"),
    ("Delta, halt mich auf dem Laufenden.", "ereignis"),
    ("Data, give me updates every five minutes.", "5min"),
    ("Delta, update me.", "ereignis"),
])
def test_takt_after_address(text: str, mode: str) -> None:
    assert parse_takt(strip_address(text)) == mode


@pytest.mark.parametrize("text", ["I will keep you updated.", "Keep me updated on the deploy plan please.",
                                  "Wir halten das auf dem Laufenden im Wiki."])
def test_takt_negative(text: str) -> None:
    assert parse_takt(text) is None


def test_task_and_question() -> None:
    assert is_task("deploy die App") and is_task("schreib den Test") and is_task("build the login page")
    assert not is_task("was macht dev2 gerade") and not is_task("danke")
    assert is_question("was macht dev2 gerade") and is_question("what is the status")
    assert is_question("Läuft der Build?") and not is_question("kannst du die App deployen?")


def test_route_line(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")
    assert route_line() == "Ich prüfe das gerade."
    monkeypatch.setattr(call_lang, "_current", "en")
    assert route_line() == "I'm checking that right now."


# ── Relay mit 2 Agenten ──────────────────────────────────────────────────────────────
def _sent(h_room, topic: str) -> list[dict]:  # noqa: ANN001
    return [json.loads(c.kwargs["payload"]) for c in h_room.local_participant.publish_data.await_args_list
            if c.kwargs.get("topic") == topic]


async def _setup(monkeypatch, en: bool):  # noqa: ANN001, ANN202
    agent, session, h, clock = await _two_agents(en, monkeypatch)
    room = None
    for cell in h.takt_publish.__closure__ or ():
        if isinstance(cell.cell_contents, MagicMock):
            room = cell.cell_contents
    return agent, session, h, clock, room


async def _turn(agent, text: str) -> bool:  # noqa: ANN001
    try:
        await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(text_content=text))
    except StopResponse:
        return True
    return False


@pytest.mark.asyncio
async def test_fhql_data_keep_me_updated_en(monkeypatch) -> None:  # noqa: ANN001
    agent, session, h, clock, room = await _setup(monkeypatch, True)
    assert await _turn(agent, "Data, keep me updated on board and activity.")
    await asyncio.sleep(0)
    st = _sent(room, TOPIC_TAKT)[-1]
    assert st["stage"] == "live" and st["via"] == "voice"
    assert session.said[-1] == "Alright, I'll only speak up when something happens."
    assert h.is_takt_command("Data, keep me updated on board and activity.")   # nicht an die Agenten


@pytest.mark.asyncio
async def test_panels_by_address(monkeypatch) -> None:  # noqa: ANN001
    agent, _s, _h, _c, room = await _setup(monkeypatch, False)
    assert await _turn(agent, "Delta, zeig mir das Statusboard.")
    await asyncio.sleep(0)
    assert _sent(room, TOPIC_UI)[-1]["panel"] == "board"


@pytest.mark.asyncio
async def test_status_question_to_delta_wakes_no_agent(monkeypatch) -> None:  # noqa: ANN001
    agent, session, h, _c, room = await _setup(monkeypatch, False)
    assert not await _turn(agent, "Delta, was macht dev2 gerade?")       # Delta antwortet (LLM)
    await h.on_user_text("Delta, was macht dev2 gerade?")
    assert _sent(room, "operator.status_request") == []
    await h.on_user_text("Was macht dev2 gerade?")                        # ohne Anrede: wie bisher
    assert len(_sent(room, "operator.status_request")) == 1


@pytest.mark.asyncio
async def test_task_to_delta_never_refused(monkeypatch) -> None:  # noqa: ANN001
    agent, session, _h, _c, _room = await _setup(monkeypatch, False)
    assert await _turn(agent, "Delta, deploy die App bitte.")
    assert session.said[-1] == "Ich prüfe das gerade."
    assert "kann ich nicht" not in " ".join(session.said).lower()


@pytest.mark.asyncio
async def test_data_mid_sentence_is_no_address(monkeypatch) -> None:  # noqa: ANN001
    agent, session, h, _c, room = await _setup(monkeypatch, True)
    assert not await _turn(agent, "I need the data from the board.")
    assert session.said == [] and _sent(room, TOPIC_TAKT) == []

