"""Live-Bug 27.10.2026 (bold-pulse-onyx-YD5F): Delta mischte sich ein, während Inhaber mit dem Router
sprach bzw. auf ihn wartete. Code entscheidet:
  * Folge-Turn im Gespräch mit dem Agenten (addressing by=context, kein Name): Delta schweigt wie
    bei by=name/mention, solange der Agent erreichbar ist; ohne Faden antwortet Delta weiter.
  * "warte, bis der Router antwortet" / "Delta, halt die Klappe": keine eigenen Ansagen.
  * #714 bleibt: Delta wartet nie im eigenen Sprech-Slot auf eine Operator-say.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from types import SimpleNamespace

import pytest
from livekit.agents import StopResponse

from agent import addressing as adr
from agent import relay as rl
from agent.conversation import hold_intent, mute_intent
from agent.tests.test_address_priority import CL, _Msg, _part, _world
from agent.tests.test_multi_operator import _pkt


@pytest.fixture(autouse=True)
def _ctx():
    adr.CONTEXT.reset()
    yield
    adr.CONTEXT.reset()


def _one_agent():
    session, agent, room, h = _world()
    room.remote_participants = {CL: _part(CL, "VH-Promo"), "gast-1": _part("gast-1", human_name="Inhaber")}
    return session, agent, room, h


async def test_live_sequence_mention_then_context_delta_silent(caplog) -> None:
    session, agent, _r, _h = _one_agent()
    caplog.set_level("INFO")
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Router, kannst du die Selfhost-STT prüfen?"))
    assert "Agent angesprochen (by=role)" in caplog.text or "Agent angesprochen (by=name)" in caplog.text
    adr.CONTEXT.note([CL], time.monotonic())            # worker.resolve hat den Faden notiert
    caplog.clear()
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("und dann sag mir bitte, was du gefunden hast"))
    assert "Agent angesprochen (by=context): Delta schweigt" in caplog.text
    assert session.said == []


async def test_context_agent_unreachable_delta_answers(caplog) -> None:   # Positivkontrolle
    _s, agent, _r, h = _one_agent()
    caplog.set_level("INFO")
    adr.CONTEXT.note([CL], time.monotonic())
    a = agent.operator_address_turn("und dann sag mir was du gefunden hast")
    assert a["agent"] and a["agent_by"] == "context"        # erreichbar: Faden
    await h.on_agent_presence(True, "VH-Promo", None, operators=[CL])
    await h.on_alive(_pkt(CL, {"alive": False}))
    await h.check_reach()
    b = agent.operator_address_turn("und dann sag mir was du gefunden hast")
    assert not b["agent"]                                    # unerreichbar: Delta antwortet
    agent.on_delta_addressed = lambda text: False
    with contextlib.suppress(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("und dann sag mir was du gefunden hast"))
    assert "Delta schweigt" not in caplog.text


async def test_no_thread_delta_answers_every_turn(caplog) -> None:   # Positivkontrolle (22.10.)
    _s, agent, _r, _h = _one_agent()
    caplog.set_level("INFO")
    a = agent.operator_address_turn("und dann sag mir bitte, was du gefunden hast")
    assert not a["agent"]
    agent.on_delta_addressed = lambda text: False
    with contextlib.suppress(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("und dann sag mir bitte, was du gefunden hast"))
    assert "Delta schweigt" not in caplog.text


async def test_delta_addressed_in_thread_answers(caplog) -> None:   # Positivkontrolle
    _s, agent, _r, _h = _one_agent()
    caplog.set_level("INFO")
    adr.CONTEXT.note([CL], time.monotonic())
    agent.on_delta_addressed = lambda text: False
    a = agent.operator_address_turn("Delta, was ist offen?")
    assert a["delta"] and not a["agent"]
    with contextlib.suppress(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Delta, was ist offen?"))
    assert "Delta schweigt" not in caplog.text


async def test_stop_in_thread_not_swallowed(caplog) -> None:
    _s, agent, _r, _h = _one_agent()
    caplog.set_level("INFO")
    adr.CONTEXT.note([CL], time.monotonic())
    agent.operator_user_stop = lambda ack=True: True
    with contextlib.suppress(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("erledigt"))
    assert "Agent angesprochen (by=context)" not in caplog.text


async def test_mute_delta_silent(caplog) -> None:
    session, agent, _r, _h = _one_agent()
    caplog.set_level("INFO")
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Delta, halt einfach die Klappe"))
    assert "Delta soll still sein" in caplog.text
    assert session.said == []


@pytest.mark.parametrize("text", [
    "warte, bis Router antwortet", "Warte bis der Router antwortet.", "lass den Router erst antworten",
    "wait until the router answers", "warte mal", "Moment",
])
def test_hold_intent_waiting_for_agent(text: str) -> None:
    assert hold_intent(text)


@pytest.mark.parametrize("text", ["Wie ist der Stand?", "Der Router antwortet gleich nicht", "Warum antwortet er nicht?"])
def test_hold_intent_negative(text: str) -> None:   # Positivkontrolle
    assert not hold_intent(text)


@pytest.mark.parametrize("text", [
    "Delta halt einfach die Klappe", "Delta, sei still", "still jetzt", "shut up", "halt die Klappe",
])
def test_mute_intent(text: str) -> None:
    assert mute_intent(text)


@pytest.mark.parametrize("text", ["Halt, das stimmt nicht", "Das ist still gelegt", "Wie ist der Stand?"])
def test_mute_intent_negative(text: str) -> None:
    assert not mute_intent(text)


async def _setup_working(monkeypatch):
    from agent.tests.test_address_priority import _setup_working as base
    return await base(monkeypatch)


async def test_no_stand_sentences_while_waiting_for_router(monkeypatch) -> None:
    session, agent, _room, h, replies = await _setup_working(monkeypatch)
    agent.delta_fresh_update = lambda op: "[Status-Takt] Sag: Claude baut gerade den Fix."
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    await h.on_user_text("warte, bis Claude antwortet")
    agent.operator_address_turn("warte, bis Claude antwortet")
    await asyncio.sleep(0.25)
    assert replies == [] and "Claude arbeitet dran." not in session.said      # still bis zur Antwort
    await h.on_say(_pkt(CL, {"text": "Fertig.", "seq": 1}))                   # Router hat geantwortet
    await h.on_user_text("danke")
    agent.operator_address_turn("Claude, noch eine Sache")
    await asyncio.sleep(0.25)
    assert replies == ["[Status-Takt] Sag: Claude baut gerade den Fix."]       # Positivkontrolle


async def test_no_stand_sentences_without_hold_positive_control(monkeypatch) -> None:
    session, agent, _room, h, replies = await _setup_working(monkeypatch)
    agent.delta_fresh_update = lambda op: "[Status-Takt] Sag: Claude baut gerade den Fix."
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    agent.operator_address_turn("Claude, wie weit?")
    await asyncio.sleep(0.25)
    assert replies == ["[Status-Takt] Sag: Claude baut gerade den Fix."]


async def test_mute_blocks_stand_sentences_until_next_sentence(monkeypatch) -> None:
    session, agent, _room, h, replies = await _setup_working(monkeypatch)
    agent.delta_fresh_update = lambda op: "[Status-Takt] Sag: Claude baut gerade den Fix."
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    await h.on_user_text("Delta halt einfach die Klappe")
    agent.operator_address_turn("Claude, wie weit?")
    await h.on_say(_pkt(CL, {"text": "Bin dran.", "seq": 1}))                 # Agent-say löst mute nicht
    await asyncio.sleep(0.25)
    assert replies == []


async def test_llm_node_agent_turn_discards_delta_reply(monkeypatch) -> None:
    """#714-Korrektur: Turn im Agenten-Faden + Operator spricht -> Deltas Antwort wird verworfen."""
    from agent.relay import RelayAgent

    agent = RelayAgent(instructions="x", speakers=None)
    agent.operator_active = lambda: "say_spricht"
    agent._agent_turn_text = "und weiter"
    items = [SimpleNamespace(role="user", text_content="und weiter", content=["und weiter"], id="u1",
                             type="message")]
    assert agent._operator_gate(items) == "say_spricht"
    async for _c in rl._nothing():
        pytest.fail("leerer Strom")


async def test_after_operator_own_handle_still_breaks(monkeypatch) -> None:   # #714-Regression
    own = object()
    monkeypatch.setattr(rl, "_speech_handle_ctx", lambda agent: own)
    agent = rl.RelayAgent(instructions="x", speakers=None)
    agent.operator_active = lambda: "say_spricht"
    monkeypatch.setattr(rl.RelayAgent, "session", property(lambda self: SimpleNamespace(current_speech=own)))
    monkeypatch.setenv("VOICEHOOK_DELTA_OPERATOR_WAIT_S", "1.0")

    async def _c():
        yield "Hallo."
    t0 = time.monotonic()
    assert [c async for c in agent._after_operator(_c())] == ["Hallo."]
    assert time.monotonic() - t0 < 0.3


async def test_user_utterance_has_priority_over_own_announcements(monkeypatch) -> None:
    """Bug 29.10.: Inhaber fragte "Wen betrifft das?", Delta las sofort Systemhinweise/Board-Punkte
    vor. Delta-Strom: nach einer Nutzeräußerung keine eigenen Ansagen, bis Delta reagiert hat."""
    import time as _t

    session, agent, _room, h, replies = await _setup_working(monkeypatch)
    agent.delta_fresh_update = lambda op: "[Status-Takt] Sag: Claude baut gerade den Fix."

    class _DS:
        reacted_at = 0.0

    agent.delta_stream = _DS()
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    await h.on_user_text("Wen betrifft das?")
    agent.operator_address_turn("Claude, wie weit?")
    await asyncio.sleep(0.25)
    assert replies == []                                   # Frage offen: keine eigene Ansage
    agent.delta_stream.reacted_at = _t.monotonic() + 1.0   # Delta hat geantwortet
    agent.operator_address_turn("Claude, wie weit?")
    await asyncio.sleep(0.25)
    assert replies == ["[Status-Takt] Sag: Claude baut gerade den Fix."]   # Positivkontrolle
