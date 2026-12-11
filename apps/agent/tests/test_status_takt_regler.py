"""Regler "Delta gibt Statusupdates:" im Call-Panel (Produktentscheidung 09.10.2026): vier Stufen
(Aus, Nur auf Frage, Alle 5 Min, Laufend) kommen über das Datenthema delta.takt vom
Browser, gelten sofort und für den Rest des Calls; der Worker meldet den Stand an die
Menschen zurück. Ohne Wahl bleibt alles wie bisher (Stufe ask + einmalige Frage)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent.relay import RelayAgent, build_relay_handlers, topic_dispatch
from agent.statustakt import STAGES, TOPIC_TAKT, StatusTakt, stage_of
from agent.tests.test_status_takt import (
    CL,
    Clock,
    TaktSession,
    _board,
    _poll,
    _raw_said,
    _takt,
    _updates,
)

HUMAN = "user-abc"

@pytest.fixture(autouse=True)
def _takt_frage_alt(monkeypatch):
    """Alte Takt-Frage (Default aus + einmalige Frage) bleibt per Env schaltbar und getestet;
    der neue Default (1 Min, keine Frage) steht in test_takt_minute_default.py."""
    monkeypatch.setenv("VOICEHOOK_STATUS_TAKT_ASK", "1")



def _human_pkt(payload: dict, who: str = HUMAN):  # noqa: ANN202
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=who, attributes={}))


def _sent(room) -> list[tuple[dict, list]]:  # noqa: ANN001
    """Alle delta.takt-Pakete des Workers: (Stand, Empfänger)."""
    out = []
    for c in room.local_participant.publish_data.await_args_list:
        if c.kwargs.get("topic") == TOPIC_TAKT:
            out.append((json.loads(c.kwargs["payload"]), c.kwargs.get("destination_identities")))
    return out


# ── 1. Stufen-Logik (reine Logik) ────────────────────────────────────────────────────
def test_stages_are_exactly_seven() -> None:
    # Produktentscheidung 19.10.: 30 s, 1 Min (Default), 2 Min dazu
    assert STAGES == ("off", "ask", "30s", "1min", "2min", "5min", "live")


def test_default_is_todays_behaviour_ask_with_question() -> None:
    t = StatusTakt(Clock())
    assert (t.mode, t.pull, t.user_set, t.stage()) == ("aus", True, False, "ask")
    assert t.state() == {"stage": "ask", "every_min": None, "every_sec": None, "user_set": False, "active": True}


@pytest.mark.parametrize(("stage", "mode", "pull"), [
    ("off", "aus", False), ("ask", "aus", True), ("30s", "sec:30", True), ("1min", "minute", True),
    ("2min", "min:2", True), ("5min", "5min", True), ("live", "ereignis", True),
])
def test_set_stage_maps_to_mode_and_pull(stage: str, mode: str, pull: bool) -> None:
    t = StatusTakt(Clock())
    assert t.set_stage(stage) is True
    assert (t.mode, t.pull, t.user_set, t.stage()) == (mode, pull, True, stage)


def test_unknown_stage_rejected_and_minute_has_no_stage() -> None:
    t = StatusTakt(Clock())
    assert t.set_stage("minute") is False and t.set_stage("") is False
    assert t.user_set is False and t.stage() == "ask"
    assert stage_of("minute", True) == "1min" and stage_of("min:10", True) is None


def test_stage_choice_counts_as_answer_no_question() -> None:
    t, c = _takt()
    t.set_stage("ask")
    c.t += 30
    assert _poll(t) is None and t.asked is False  # Delta fragt nicht mehr


def test_voice_switch_to_updates_turns_pull_back_on() -> None:
    t = StatusTakt(Clock())
    t.set_stage("off")
    t.set_mode("5min")
    assert t.stage() == "5min" and t.pull is True
    t.set_mode("aus")                    # "Updates aus" per Sprache
    assert t.stage() == "off" and t.pull is False


def test_same_stage_again_does_not_restart_interval() -> None:
    t, c = _takt()
    t.set_stage("5min")
    first = t.next_tick
    c.t += 100
    t.set_stage("5min")   # Reload schickt die gemerkte Stufe erneut
    assert t.next_tick == first


def test_live_stage_speaks_on_board_change_5min_on_tick() -> None:
    t, c = _takt()
    t.set_stage("live")
    t.on_board({"doing": "baut den Login-Fix", "done": []})
    assert _poll(t) == ("update", ("doing", "baut den Login-Fix"))
    t2, c2 = _takt()
    t2.set_stage("5min")
    c2.t += 299
    t2.on_board({"doing": "baut A", "done": []})
    assert _poll(t2) is None
    c2.t += 1
    assert _poll(t2) == ("update", ("doing", "baut A"))


def test_off_and_ask_never_speak_on_their_own() -> None:
    for stage in ("off", "ask"):
        t, c = _takt()
        t.set_stage(stage)
        t.on_board({"doing": "baut A", "done": []})
        c.t += 400
        assert _poll(t) is None


# ── 2. Relay: delta.takt vom Browser wirkt sofort, Stand geht zurück ─────────────────
async def _with_human(mode=None):  # noqa: ANN001, ANN202
    """Wie test_status_takt._setup, aber der Raum hat zusätzlich einen Menschen und wird
    zurückgegeben (Pakete des Workers prüfen)."""
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {
        CL: SimpleNamespace(identity=CL, name=CL, attributes={"vh.role": "agent", "vh.name": "Claude"}),
        HUMAN: SimpleNamespace(identity=HUMAN, name="Inhaber", attributes={}),
    }
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    clock = Clock()
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30, clock=clock)
    await h.on_agent_presence(True, "Claude", operators=[CL])
    h.status_takt_tick()
    return agent, session, h, clock, room


@pytest.mark.asyncio
async def test_topic_registered_for_worker() -> None:
    _a, _s, h, _c, _r = await _with_human()
    assert topic_dispatch(h)[TOPIC_TAKT] is h.on_takt


@pytest.mark.asyncio
async def test_browser_stage_applies_immediately_and_echoes_state() -> None:
    _a, session, h, clock, room = await _with_human()
    await h.on_takt(_human_pkt({"stage": "live"}))
    assert _sent(room)[-1] == ({"stage": "live", "every_min": None, "every_sec": None, "user_set": True, "active": True}, [HUMAN])
    await _board(h, "baut den Login-Fix")
    clock.t += 3
    h.status_takt_tick()
    assert len(_updates(session)) == 1              # Laufend: Board-Wechsel wird angesagt
    assert _raw_said(session) == []                 # Regler: kein gesprochener Bestätigungssatz


@pytest.mark.asyncio
async def test_operator_cannot_set_stage() -> None:
    _a, _s, h, _c, room = await _with_human()
    await h.on_takt(_human_pkt({"stage": "off"}, who=CL))
    assert _sent(room) == []


@pytest.mark.asyncio
async def test_unknown_stage_ignored() -> None:
    _a, _s, h, _c, room = await _with_human()
    await h.on_takt(_human_pkt({"stage": "minute"}))
    await h.on_takt(SimpleNamespace(data=b"kaputt", participant=SimpleNamespace(identity=HUMAN)))
    assert _sent(room) == []


@pytest.mark.asyncio
async def test_off_stops_status_request_ask_keeps_it() -> None:
    _a, _s, h, clock, room = await _with_human()

    def requests() -> int:
        return sum(1 for c in room.local_participant.publish_data.await_args_list
                   if c.kwargs.get("topic") == "operator.status_request")

    await h.on_takt(_human_pkt({"stage": "off"}))
    await h.on_user_text("Was macht Claude gerade?")
    assert requests() == 0
    await h.on_takt(_human_pkt({"stage": "ask"}))
    await h.on_user_text("Was macht Claude gerade?")
    assert requests() == 1


@pytest.mark.asyncio
async def test_default_keeps_status_request() -> None:
    _a, _s, h, _c, room = await _with_human()
    await h.on_user_text("Was macht Claude gerade?")
    assert any(c.kwargs.get("topic") == "operator.status_request"
               for c in room.local_participant.publish_data.await_args_list)


@pytest.mark.asyncio
async def test_hello_state_only_to_humans_without_choice() -> None:
    _a, _s, h, _c, room = await _with_human()
    await h.takt_publish()
    assert _sent(room) == [({"stage": "ask", "every_min": None, "every_sec": None, "user_set": False, "active": True}, [HUMAN])]


@pytest.mark.asyncio
async def test_voice_switch_publishes_state_for_the_panel() -> None:
    import asyncio

    from livekit.agents import StopResponse

    agent, _s, h, _c, room = await _with_human()
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(
            text_content="Alle fünf Minuten."))
    await asyncio.sleep(0)
    assert _sent(room)[-1][0] == {"stage": "5min", "every_min": 5, "every_sec": None, "user_set": True, "active": True,
                                  "via": "voice"}


@pytest.mark.asyncio
async def test_state_inactive_in_live_mode() -> None:
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {HUMAN: SimpleNamespace(identity=HUMAN, attributes={})}
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h = build_relay_handlers(TaktSession(), agent, room=room, live=True, clock=Clock())
    await h.takt_publish()
    assert _sent(room)[-1][0]["active"] is False


@pytest.mark.asyncio
async def test_browser_get_returns_state_only_to_sender() -> None:
    """Browser sieht den Worker erst nach dessen Start-Meldung: {get:true} holt den Stand."""
    _a, _s, h, _c, room = await _with_human()
    await h.on_takt(_human_pkt({"get": True}))
    assert _sent(room) == [({"stage": "ask", "every_min": None, "every_sec": None, "user_set": False, "active": True}, [HUMAN])]
    await h.on_takt(_human_pkt({"get": True}, who=CL))   # Operator: nichts
    await h.on_takt(SimpleNamespace(data=b"[1]", participant=SimpleNamespace(identity=HUMAN)))
    assert len(_sent(room)) == 1


# ── 3. Sprache <-> Regler, Werte ohne Stufe (Produktentscheidung 09.10.2026) ───────────────────────
@pytest.mark.parametrize(("text", "mode"), [
    ("Sag mir alle 5 Minuten Bescheid.", "5min"), ("Hör auf mit Updates.", "aus"),
    ("Hör auf mit den Updates, danke.", "aus"), ("Alle 10 Minuten.", "min:10"),
    ("Alle zehn Minuten, bitte.", "min:10"), ("Every two minutes.", "min:2"),
    ("every 15 minutes please", "min:15"), ("Jede halbe Stunde.", "min:30"),
    ("Stündlich.", "min:60"), ("Jede Minute.", "minute"),
])
def test_parse_voice_values(text: str, mode: str) -> None:
    from agent.statustakt import parse_takt
    assert parse_takt(text) == mode


def test_parse_bare_minutes_only_after_question() -> None:
    from agent.statustakt import parse_takt
    assert parse_takt("Zehn Minuten.") is None          # Zeitangabe, keine Umstellung
    assert parse_takt("Zehn Minuten.", answer=True) == "min:10"
    assert parse_takt("In zehn Minuten bin ich zurück.") is None
    assert parse_takt("Alle 99 Minuten.") is None


def test_free_interval_ticks_and_state() -> None:
    from agent.statustakt import confirm, every_min, every_mode, interval_s
    assert (every_mode(1), every_mode(5), every_mode(10), every_mode(0), every_mode(61)) == (
        "minute", "5min", "min:10", None, None)
    assert every_min("min:10") == 10 and every_min("ereignis") is None
    assert interval_s("min:10") == 600.0
    assert confirm("min:10") == "Alles klar, ab jetzt alle 10 Minuten ein kurzes Update."
    t, c = _takt()
    t.set_mode("min:2")   # seit 19.10. eine Stufe (2 Min)
    assert t.state() == {"stage": "2min", "every_min": 2, "every_sec": None, "user_set": True, "active": True}
    t.on_board({"doing": "baut A", "done": []})
    c.t += 119
    assert _poll(t) is None
    c.t += 1
    t.on_board({"doing": "baut B", "done": []})
    assert _poll(t) == ("update", ("doing", "baut B"))


def test_set_every_from_browser() -> None:
    t = StatusTakt(Clock())
    assert t.set_every(10) is True and t.mode == "min:10" and t.user_set
    assert t.set_every(1.0) is True and t.mode == "minute"
    assert t.set_every(0) is False and t.set_every("10") is False and t.set_every(True) is False
    assert t.mode == "minute"


@pytest.mark.asyncio
async def test_voice_value_without_stage_reaches_panel() -> None:
    import asyncio

    from livekit.agents import StopResponse

    agent, _s, h, _c, room = await _with_human()
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(
            text_content="Alle 10 Minuten."))
    await asyncio.sleep(0)
    assert _sent(room)[-1][0] == {"stage": None, "every_min": 10, "every_sec": None, "user_set": True,
                                  "active": True, "via": "voice"}
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(
            text_content="Hör auf mit Updates."))
    await asyncio.sleep(0)
    assert _sent(room)[-1][0]["stage"] == "off"   # "Updates aus" per Sprache = Stufe Aus


@pytest.mark.asyncio
async def test_browser_sends_remembered_value_without_stage() -> None:
    _a, _s, h, _c, room = await _with_human()
    await h.on_takt(_human_pkt({"every_min": 10}))
    assert _sent(room)[-1][0] == {"stage": None, "every_min": 10, "every_sec": None, "user_set": True, "active": True}
    await h.on_takt(_human_pkt({"every_min": 0}))
    assert len(_sent(room)) == 1
