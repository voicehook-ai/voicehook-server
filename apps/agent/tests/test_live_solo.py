"""Solo gilt auch im Live-Modus (Befund Inhaber, Live-Call 20.10., Raum Live-Modus + solo).

Delta sagte im Live-Solo-Call "Claude Code testet gerade den Live-Modus mit dir. Aktuell ist er
außerdem am Delta-Hotfix ..." statt "Ich teste gerade ...". Ursache: der Worker schaltete Solo im
Live-Modus nie an (worker.py set_current(not live_mode and ...), solo_metadata_changed ignorierte
live) und core_live hatte keinen Solo-Zweig. Geprüft wird jetzt für BEIDE Modi: Normal-Solo
bleibt Ich-Form, Live-Solo spricht ab dem Agent-Beitritt als der Agent in der Ich-Form
(Join-Turn, Kern, Status-/Protokoll-Turns, say-Turns, Takt), Live ohne Solo bleibt dritte Person
(Positivkontrolle), DE und EN.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import llm

from agent import lang as call_lang
from agent import solo, worker
from agent.core import core_live, core_normal
from agent.live import (
    live_activity_user,
    live_agent_joined_user,
    live_agent_left_user,
    live_say_context_user,
    live_say_user_input,
    live_status_user,
)
from agent.relay import build_relay_handlers
from agent.statustakt import say_instruction
from agent.tests.test_status_takt import Clock, TaktSession

NAME = "Claude Code"
OP = "claudecode-bridge-a1b2"
BOARD = {"doing": "testet den Live-Modus", "open": ["Delta-Hotfix"], "done": []}
# Dritte-Person-Formeln über den Agenten, die im Live-Solo nie vorkommen dürfen
THIRD_DE = (f"Aussagen von {NAME}", f"erledigt {NAME}", f"{NAME} schaut", f"mit {NAME} als Agent",
            f"Stand von {NAME}", f"Protokoll von {NAME}", f"Zuletzt hat {NAME}")
THIRD_EN = (f"statements from {NAME}", f"handled by {NAME}", f"{NAME} is checking",
            f"with {NAME} as the agent", f"status from {NAME}", f"log from {NAME}",
            f"Recently {NAME} did")


def _solo_present() -> None:
    solo.set_current(True)
    solo.set_present(True)


# ----- Normal-Modus: Solo bleibt Ich-Form (Regression) --------------------------------

def test_normal_solo_core_stays_first_person():
    _solo_present()
    out = core_normal(NAME, visual=False)
    assert "Ich-Form" in out and f"Du bist {NAME}" in out
    call_lang.set_current("en")
    out = core_normal(NAME, visual=False)
    assert "first person" in out and f"You are {NAME}" in out


# ----- Worker: Solo wird auch im Live-Modus angeschaltet -------------------------------

def test_worker_start_sets_solo_in_live_and_normal():
    assert worker.solo_at_start('{"vh.solo":1}') is True and solo.is_solo() is True
    assert worker.solo_at_start('{"vh.solo":0}') is False and solo.is_solo() is False


def test_worker_metadata_change_applies_in_live():
    assert worker.solo_metadata_changed('{"vh.solo":1}', live=True, present=True) is True
    assert solo.first_person() is True


# ----- Live-Kern ------------------------------------------------------------------------

@pytest.mark.parametrize("en", [False, True])
def test_live_core_solo_is_first_person(en):
    if en:
        call_lang.set_current("en")
    _solo_present()
    out = core_live(NAME, "Inhaber")
    third = THIRD_EN if en else THIRD_DE
    if en:
        assert f"You are {NAME}" in out and "first person" in out and "Inhaber" in out
        assert "[Agent] are your own sentences" in out
    else:
        assert f"Du bist {NAME}" in out and "Ich-Form" in out and "Inhaber" in out
        assert "[Agent] sind deine eigenen Sätze" in out
    assert "Delta" not in out
    assert not [t for t in third if t in out]
    # Budget: Live-Kern ohne Solo bleibt <= 2330 (test_delta_core). Der Solo-Kern trägt wie
    # der Normal-Solo-Kern die Ich-Form-Einleitung (rund 200 Zeichen mehr), deshalb 2650.
    assert len(out) <= 4100   # +280 Weitergabe-Regel (#826, 05.11.); +190 Anrede-Regel neutral (05.11.); +125 Regel 2 ohne Gesprächsfragen (Telefon 27.10.); +320 Zahlen-Regel (P1 22.10.); +170: Rohmeldungen nie vorlesen; +60 Sofort-Bestätigung (20.10.); +40 kein Echo (21.10.); +230 kein Bruchstück-Echo, Schweigen statt Füllsatz (23.10.)


def test_live_core_without_solo_stays_third_person():
    """Positivkontrolle: Live ohne Solo (oder Solo ohne Agent) bleibt Delta, dritte Person."""
    out = core_live(NAME)
    assert "Du bist Delta" in out and f"Aussagen von {NAME}" in out
    solo.set_current(True)   # Solo-Raum, Agent noch nicht da
    assert core_live(NAME) == out


def test_live_core_solo_without_name():
    _solo_present()
    out = core_live(None)
    assert "Du bist der Agent des Nutzers" in out and "Ich-Form" in out and "Delta" not in out


# ----- Join-/Left-Turn ------------------------------------------------------------------

@pytest.mark.parametrize("en", [False, True])
def test_live_join_turn_solo_switches_to_first_person(en):
    if en:
        call_lang.set_current("en")
    _solo_present()
    out = live_agent_joined_user(NAME, "Inhaber")
    assert out.startswith("[System]")
    if en:
        assert f"From now on you are {NAME}, no longer Delta" in out and "first person" in out
    else:
        assert f"Ab sofort bist du {NAME}, nicht mehr Delta" in out and "Ich-Form" in out
    assert not [t for t in (THIRD_EN if en else THIRD_DE) if t in out]


def test_live_join_turn_without_solo_unchanged():
    out = live_agent_joined_user(NAME, "Inhaber")
    assert f"mit {NAME} als Agent" in out and "Ab sofort bist du" not in out


def test_live_left_turn_solo_back_to_delta():
    solo.set_current(True)   # Agent weg: first_person False, Raum bleibt solo
    out = live_agent_left_user()
    assert "Du bist wieder Delta" in out and "dritten Person" in out
    call_lang.set_current("en")
    assert "You are Delta again" in live_agent_left_user()


def test_live_left_turn_without_solo_unchanged():
    assert "wieder Delta" not in live_agent_left_user()


# ----- Kontext-Turns (Status, Protokoll, say, Info) -------------------------------------

@pytest.mark.parametrize("en", [False, True])
def test_live_context_turns_solo_first_person(en):
    if en:
        call_lang.set_current("en")
    _solo_present()
    third = THIRD_EN if en else THIRD_DE
    status = live_status_user(BOARD, NAME)
    empty = live_status_user(None, NAME)
    act = live_activity_user(["07:29 Bash: Tests laufen"], NAME)
    noact = live_activity_user(None, NAME)
    say = live_say_user_input("Ich teste gerade den Live-Modus mit dir.")
    info = live_say_context_user("Ich bin am Delta-Hotfix.", NAME)
    for t in (status, empty, act, noact, say, info):
        assert not [x for x in third if x in t], t
    if en:
        assert "Your status" in status and "from you" in empty and "Your work log" in act
        assert "your own words" in say and "first person" in say and "first person" in info
    else:
        assert "Dein Status" in status and "von dir" in empty and "Dein Arbeitsprotokoll" in act
        assert "deine eigenen Worte" in say and "Ich-Form" in say and "Ich-Form" in info


def test_live_context_turns_without_solo_third_person():
    """Positivkontrolle: ohne Solo bleibt alles wie bisher (dritte Person / Agent-Name)."""
    assert f"Stand von {NAME}" in live_status_user(None, NAME)
    assert "deine eigenen Worte" not in live_say_user_input("Ich teste gerade.")
    assert f"[{NAME}-Info" in live_say_context_user("x", NAME)
    assert "dritten Person" in say_instruction("activity", "Tests laufen", NAME)


def test_live_takt_solo_first_person():
    _solo_present()
    out = say_instruction("activity", "Tests laufen", NAME)
    assert "Ich-Form" in out and NAME not in out


# ----- Relay im Live-Modus: Join-Turn und Status-Turn im Chat-Kontext --------------------

def _room() -> MagicMock:
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {
        OP: SimpleNamespace(identity=OP, name="", attributes={"vh.role": "agent", "vh.name": NAME}),
        "gast-x": SimpleNamespace(identity="gast-x", name="Inhaber", attributes={}),
    }
    return room


def _live_agent() -> MagicMock:
    agent = MagicMock()
    agent.chat_ctx = llm.ChatContext.empty()

    async def _upd(ctx):  # noqa: ANN001, ANN202
        agent.chat_ctx = ctx

    agent.update_chat_ctx = AsyncMock(side_effect=_upd)
    agent.update_instructions = AsyncMock()
    return agent


def _texts(agent) -> list[str]:  # noqa: ANN001
    return [i.text_content for i in agent.chat_ctx.items if getattr(i, "role", "") == "user"]


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False])
async def test_relay_live_join_and_status_follow_solo(on):
    solo.set_current(on)
    agent = _live_agent()
    h = build_relay_handlers(TaktSession(), agent, room=_room(), live=True, clock=Clock(),
                             say_quiet=0.01, activity_interval=0.0)
    await h.on_agent_presence(True, NAME, "Inhaber", operators=[OP])
    joined = _texts(agent)[-1]
    await h.on_status(SimpleNamespace(data=json.dumps(BOARD).encode(),
                                      participant=SimpleNamespace(identity=OP)))
    status = [i.text_content for i in agent.chat_ctx.items if str(i.id).startswith("vh-status-")][-1]
    if on:
        assert f"Ab sofort bist du {NAME}" in joined and "Ich-Form" in joined
        assert "Dein Status" in status and f"{NAME} macht gerade" not in status
    else:   # Positivkontrolle: Live ohne Solo bleibt dritte Person
        assert f"mit {NAME} als Agent" in joined and "Ab sofort bist du" not in joined
        assert "Dein Status" not in status and NAME in status
    await h.on_agent_presence(False)
    left = _texts(agent)[-1]
    assert ("Du bist wieder Delta" in left) is on


@pytest.mark.asyncio
async def test_relay_live_solo_switch_mid_call_resends_join_turn():
    """vh.solo kommt mitten im Call (Agent schon da): der Join-Turn kommt in der Ich-Form neu,
    die System-Instruktion lässt sich nicht neu setzen."""
    agent = _live_agent()
    h = build_relay_handlers(TaktSession(), agent, room=_room(), live=True, clock=Clock(),
                             say_quiet=0.01, activity_interval=0.0)
    await h.on_agent_presence(True, NAME, operators=[OP])
    n = len(_texts(agent))
    assert worker.solo_metadata_changed('{"vh.solo":1}', live=True, present=True) is True
    await h.on_agent_presence(True, NAME, operators=[OP])
    assert len(_texts(agent)) == n + 1 and f"Ab sofort bist du {NAME}" in _texts(agent)[-1]
    await h.on_agent_presence(True, NAME, operators=[OP])   # unverändert: kein weiterer Turn
    assert len(_texts(agent)) == n + 1
    assert worker.solo_metadata_changed('{"vh.solo":0}', live=True, present=True) is True
    await h.on_agent_presence(True, NAME, operators=[OP])
    last = _texts(agent)[-1]
    assert "Du bist wieder Delta" in last and f"mit {NAME} als Agent" in last


@pytest.mark.asyncio
async def test_relay_live_solo_switch_mid_call_rerenders_status_and_log():
    """Wechsel mitten im Call: der schon gesetzte Status- und Protokoll-Turn steht danach in der
    neuen Form (Ich-Form bzw. wieder dritte Person), nie bleibt der alte bis zum nächsten Update."""
    agent = _live_agent()
    h = build_relay_handlers(TaktSession(), agent, room=_room(), live=True, clock=Clock(),
                             say_quiet=0.01, activity_interval=0.0)
    op = SimpleNamespace(identity=OP)
    await h.on_agent_presence(True, NAME, operators=[OP])
    await h.on_status(SimpleNamespace(data=json.dumps(BOARD).encode(), participant=op))
    await h.on_activity(SimpleNamespace(data=json.dumps({"lines": ["Tests laufen"]}).encode(), participant=op))

    def _turn(prefix: str) -> list[str]:
        return [i.text_content for i in agent.chat_ctx.items if str(i.id).startswith(prefix)]

    assert "Dein Status" not in _turn("vh-status-")[-1]
    assert worker.solo_metadata_changed('{"vh.solo":1}', live=True, present=True) is True
    await h.on_agent_presence(True, NAME, operators=[OP])
    assert len(_turn("vh-status-")) == 1 and "Dein Status" in _turn("vh-status-")[0]
    assert len(_turn("vh-activity-")) == 1 and "Dein Arbeitsprotokoll" in _turn("vh-activity-")[0]
    assert worker.solo_metadata_changed('{"vh.solo":0}', live=True, present=True) is True
    await h.on_agent_presence(True, NAME, operators=[OP])
    assert "Dein Status" not in _turn("vh-status-")[0] and NAME in _turn("vh-status-")[0]
    assert "Dein Arbeitsprotokoll" not in _turn("vh-activity-")[0]
