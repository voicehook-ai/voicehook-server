"""Delta wiederholt nicht, was ein Operator schon gesagt hat (Produktentscheidung 08.10.2026).

Prod blue, Raum keen-pulse-clear-AE2J (Normal, gemini-2.5-flash, Orchestrator über die
Bridge): Delta antwortete auf Nutzer-Turns 3 bis 8 s nach einer Operator-Aussage selbst
und lange (4,8 s, 6,4 s, 14,4 s), aus seinem Kontext, der die Operator-Aussagen enthält
(Regel 3, f53806d). Der Nutzer hörte dasselbe zweimal. Der Status-Takt sprach 0 Mal.

Code entscheidet, kein Modellurteil:
- Seit 22.10.2026 (Inhaber, Raum orbit-prime-brisk-57DM: "Was habt ihr dem für einen Maulkorb
  verpasst?") schweigt Delta nie mehr pauschal nach einer Operator-Aussage (altes 20-s-Fenster
  OPERATOR_RECENT_S entfernt). Spricht ein Operator GERADE (oder wartet seine say in der Queue),
  wartet Delta nur das Ende ab und antwortet dann selbst.
- Dedupe: ein Satz Deltas, dessen Kernbegriffe zu >= 60 % in Operator-Aussagen der letzten
  Minuten stehen, fällt weg ([outfilter] dedupe verworfen).
- Ausnahmen: der Nutzer bittet ausdrücklich darum ("nochmal", "was hat Claude gesagt"),
  Status-Nachfrage; Operator unerreichbar; Status-Takt (eigene Abdeckung TAKT_COVERED).
Synthetische Texte, keine Transkript-Inhalte.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import Agent, llm

from agent import relay
from agent.core import core_normal
from agent.outfilter import SpeechFilter, WaitThrottle, asks_repeat, repeats_operator
from agent.relay import RelayAgent, build_relay_handlers
from agent.tests.test_say_queue import FakeSession

CL = "claude-x"
WAIT = "Moment, Claude schaut."
SAID = "Der Export läuft über Google Drive, die Videos landen im Ordner Rohschnitt."
REPEAT = "Die Videos landen im Ordner Rohschnitt, der Export läuft über Google Drive."
NEW = "Die Vorschau dauert noch zwei Minuten."


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _pkt(payload: dict, who: str = CL):  # noqa: ANN202
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=who))


async def _setup():  # noqa: ANN202
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {CL: SimpleNamespace(
        identity=CL, name=CL, attributes={"vh.role": "agent", "vh.name": "Claude"})}
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    agent.wait_throttle = WaitThrottle(clock=Clock())
    session = FakeSession()
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30)
    await h.on_agent_presence(True, "Claude", operators=[CL])
    return agent, session, h


async def _operator_says(h, session, text: str) -> None:  # noqa: ANN001
    """Operator-Aussage sprechen lassen und abschließen (Nutzer hat sie gehört)."""
    n = len(session.handles)
    await h.on_say(_pkt({"text": text, "seq": n + 1}))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if len(session.handles) > n:
            break
    assert len(session.handles) > n, "say nicht gestartet"
    session.handles[-1].finish()
    await asyncio.sleep(0.02)


async def _reply(agent, monkeypatch, user: str, *chunks: str) -> str:  # noqa: ANN001
    calls = {"n": 0}

    async def fake_llm_node(_agent, ctx, _tools, _ms):
        calls["n"] += 1
        for c in chunks:
            yield c

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content=user)
    out = [c async for c in agent.llm_node(ctx, [], None)]
    return "".join(c if isinstance(c, str) else (c.delta.content or "") for c in out)


async def _new_turn(h, agent) -> None:  # noqa: ANN001
    h.on_user_state("speaking")
    await asyncio.sleep(0.002)
    h.on_user_state("listening")
    agent.operator_turn_done()


# ===== Einheit: Dedupe und Wiederholungswunsch =========================================
def test_repeats_operator_overlap():
    assert repeats_operator(REPEAT, [SAID])
    assert repeats_operator("Der Export läuft über Google Drive.", [SAID])
    assert not repeats_operator(NEW, [SAID])
    assert not repeats_operator("Ja, genau.", [SAID])       # zu kurz zum Urteilen
    assert not repeats_operator(REPEAT, [])


def test_repeats_operator_threshold_env(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_DELTA_DEDUPE", "2")       # > 1: aus
    assert not repeats_operator(REPEAT, [SAID])


@pytest.mark.parametrize("text", [
    "Kannst du das nochmal sagen?", "Wie bitte?", "Was hat Claude gesagt?",
    "Wiederhol das bitte.", "Das hab ich nicht verstanden.", "Fass das mal zusammen.",
    "Sag das noch mal.", "What did Claude say?", "Can you repeat that?",
])
def test_asks_repeat(text):
    assert asks_repeat(text), text


@pytest.mark.parametrize("text", [
    "Und wie lange dauert das?", "Wo landen die Videos?", "Ist der Fix live?", "", None,
])
def test_not_asks_repeat(text):
    assert not asks_repeat(text), text


def test_filter_drops_repeated_sentence_keeps_new(caplog):
    t = WaitThrottle(clock=Clock())
    f = SpeechFilter(allow_wait=lambda: True, on_wait=t.waited, on_content=t.content,
                     repeats=lambda s: repeats_operator(s, [SAID]))
    with caplog.at_level(logging.INFO, logger="voicehook.outfilter"):
        out = f.feed(REPEAT + " " + NEW) + f.flush()
    assert out == NEW
    assert any("[outfilter] dedupe verworfen" in r.getMessage() for r in caplog.records)


# ===== Prompt ==========================================================================
def test_core_says_operator_lines_already_heard():
    t = core_normal("Claude", "Inhaber")
    rule = t.split("Sätze mit [Claude] davor", 1)[1].split("\n", 1)[0]
    assert "schon gehört" in rule and "nie wiederholen oder zusammenfassen" in rule


# ===== End-to-end über RelayAgent + Handler ============================================
async def test_e2e_operator_spoke_recently_delta_answers_without_repeat(monkeypatch):
    """Operator hat X gesagt -> Nutzer fragt -> Delta antwortet selbst, nur ohne X
    (auf main: "" wegen say_vor_Ns, Delta schwieg)."""
    agent, session, h = await _setup()
    await _operator_says(h, session, SAID)
    await h.on_alive(_pkt({"alive": True, "idle_s": 0.0}))   # Operator wartet in next
    await _new_turn(h, agent)
    assert agent.operator_active() is None                    # kein Zeitfenster-Schweigen mehr
    out = await _reply(agent, monkeypatch, "Und wie geht es weiter?", REPEAT + " " + NEW)
    # Karte #9 A (Produktentscheidung 11.11.): der unscharfe Agenten-Abgleich verwirft Antworten nicht mehr, nur gezählt
    assert out == REPEAT + " " + NEW


async def test_e2e_operator_spoke_recently_operator_not_polling_delta_answers(monkeypatch):
    agent, session, h = await _setup()
    await _operator_says(h, session, SAID)
    await _new_turn(h, agent)          # Operator nicht in next, nichts seit dem Turn
    out = await _reply(agent, monkeypatch, "Und wie geht es weiter?", NEW)
    assert out == NEW


async def test_e2e_operator_speaking_delta_waits_then_answers(monkeypatch, caplog):
    """Spricht der Operator GERADE, wartet Delta das Ende ab (keine Überlappung) und antwortet
    dann selbst (auf main: "" , Delta schwieg)."""
    agent, session, h = await _setup()
    n = len(session.handles)
    await h.on_say(_pkt({"text": SAID, "seq": n + 1}))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if len(session.handles) > n:
            break
    assert agent.operator_active() == "say_spricht"
    await _new_turn(h, agent)
    calls = {"n": 0}

    async def fake_llm_node(_agent, ctx, _tools, _ms):
        calls["n"] += 1
        yield NEW

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content="Wie lange noch?")

    async def collect() -> str:
        out = [c async for c in agent.llm_node(ctx, [], None)]
        return "".join(c if isinstance(c, str) else (c.delta.content or "") for c in out)

    with caplog.at_level(logging.INFO, logger="voicehook.relay"):
        task = asyncio.ensure_future(collect())
        await asyncio.sleep(0.3)
        assert not task.done() and calls["n"] == 0             # wartet, LLM noch nicht gestartet
        session.handles[-1].finish()                            # Operator fertig
        out = await asyncio.wait_for(task, 2.0)
    assert out == NEW and calls["n"] == 1
    assert any("Delta wartet, dann eigene Antwort" in r.getMessage() for r in caplog.records)
    assert not any("Delta schweigt" in r.getMessage() for r in caplog.records)


async def test_e2e_operator_never_finishes_wait_is_capped(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_DELTA_OPERATOR_WAIT_S", "0.2")
    agent, session, h = await _setup()
    await h.on_say(_pkt({"text": SAID, "seq": 1}))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if session.handles:
            break
    await _new_turn(h, agent)
    assert agent.operator_active() == "say_spricht"
    out = await asyncio.wait_for(_reply(agent, monkeypatch, "Wie lange noch?", NEW), 2.0)
    assert out == NEW


def test_delta_operator_wait_env(monkeypatch):
    assert relay.delta_operator_wait_s() == relay.DELTA_OPERATOR_WAIT_S_DEFAULT
    monkeypatch.setenv("VOICEHOOK_DELTA_OPERATOR_WAIT_S", "3")
    assert relay.delta_operator_wait_s() == 3.0
    monkeypatch.setenv("VOICEHOOK_DELTA_OPERATOR_WAIT_S", "kaputt")
    assert relay.delta_operator_wait_s() == relay.DELTA_OPERATOR_WAIT_S_DEFAULT


async def test_e2e_operator_inactive_delta_answers_normally(monkeypatch):
    agent, session, h = await _setup()
    await _operator_says(h, session, SAID)
    await _new_turn(h, agent)
    out = await _reply(agent, monkeypatch, "Wie lange noch?", NEW)
    assert out == NEW


async def test_e2e_no_operator_ever_delta_answers(monkeypatch):
    agent, _s, h = await _setup()
    await _new_turn(h, agent)
    assert await _reply(agent, monkeypatch, "Wie lange noch?", NEW) == NEW


async def test_e2e_dedupe_after_window_drops_repeat_keeps_new(monkeypatch, caplog):
    """Delta antwortet, Wiederholtes fällt trotzdem weg."""
    agent, session, h = await _setup()
    await _operator_says(h, session, SAID)
    await _new_turn(h, agent)
    with caplog.at_level(logging.INFO):
        out = await _reply(agent, monkeypatch, "Wie lange noch?", REPEAT + " " + NEW)
    # Karte #9 A: nicht verworfen, aber sichtbar gezählt (Messung im nächsten Call)
    assert out == REPEAT + " " + NEW
    assert not any(re.search(r"\[outfilter\] dedupe(:\w+)? verworfen", r.getMessage()) for r in caplog.records)
    assert any("alter abgleich nur gezählt regel=operator saetze=1" in r.getMessage() for r in caplog.records)


async def test_e2e_user_asks_repeat_is_allowed(monkeypatch):
    agent, session, h = await _setup()
    await _operator_says(h, session, SAID)
    await _new_turn(h, agent)
    out = await _reply(agent, monkeypatch, "Kannst du das nochmal sagen?", REPEAT)
    assert out == REPEAT


async def test_e2e_status_question_still_answered(monkeypatch):
    agent, session, h = await _setup()
    await _operator_says(h, session, SAID)
    await _new_turn(h, agent)
    out = await _reply(agent, monkeypatch, "Was macht Claude gerade?", NEW)
    assert out == NEW


async def test_e2e_unreachable_operator_no_gate(monkeypatch):
    """Operator hängt/ist weg: Delta schweigt nicht, der Code-Gate greift nur bei
    erreichbarem Operator."""
    agent, session, h = await _setup()
    await _operator_says(h, session, SAID)
    await h.on_alive(_pkt({"alive": False}))
    await _new_turn(h, agent)
    assert await _reply(agent, monkeypatch, "Hallo?", NEW) == NEW


# ===== Vorlese-Bitte (Live-Beleg 21.10. onyx-calm-lumen-G3AW) ==========================
# Inhaber bat ums Vorlesen, Delta erzeugte fünf Sätze, alle "[outfilter] dedupe verworfen",
# danach "Delta stumm, Ersatzsatz". Ausdrückliche Bitte: Dedupe für diese eine Antwort aus.
@pytest.mark.parametrize("text", ["Kannst du mir die trotzdem vorlesen, auch wenn die inaktiv war?",
                                  "Lies mir das Board vor.", "Was steht auf dem Board?",
                                  "Can you read it out to me?", "What's on the board?"])
def test_asks_readout(text):
    from agent.outfilter import asks_readout

    assert asks_readout(text)


def test_asks_readout_positive_control():
    from agent.outfilter import asks_readout

    for text in ("Wie lange noch?", "Okay, danke.", "Mach weiter.", "What is the plan?"):
        assert not asks_readout(text), text


async def test_e2e_readout_request_passes_dedupe(monkeypatch, caplog):
    """Repro (rot auf main): dieselbe Board-Zeile schon einmal gesagt, dann Vorlese-Bitte."""
    agent, session, h = await _setup()
    await _operator_says(h, session, SAID)
    await _new_turn(h, agent)
    with caplog.at_level(logging.INFO, logger="voicehook.outfilter"):
        out = await _reply(agent, monkeypatch, "Kannst du mir die trotzdem vorlesen, auch wenn die inaktiv war?",
                           REPEAT)
    assert out == REPEAT
    assert not any(re.search(r"dedupe(:\w+)? verworfen", r.getMessage()) for r in caplog.records)


async def test_e2e_delta_addressed_from_status_passes_dedupe(monkeypatch):
    agent, session, h = await _setup()
    await _operator_says(h, session, SAID)
    await _new_turn(h, agent)
    out = await _reply(agent, monkeypatch, "Delta, wo landen die Videos?", REPEAT)
    assert out == REPEAT


def test_proactive_takt_keeps_dedupe():
    """Positivkontrolle: proaktive Ansage (Takt) wiederholt nie einen schon gesagten Stand-Satz."""
    agent = RelayAgent(instructions="x", speakers=None)
    agent._note_own_status(SAID)
    items = [llm.ChatMessage(role="user", content=["Kannst du mir das vorlesen?"])]
    f = agent._speech_filter(items, takt=True)
    assert (f.feed(SAID + " ") + f.flush()).strip() == ""          # exakt derselbe Stand-Satz: weg
    assert f.dropped == [SAID]
    f2 = agent._speech_filter(items, takt=True)                    # umgestellt: neu formuliert, geht durch
    assert (f2.feed(REPEAT + " ") + f2.flush()).strip() == REPEAT   # (AGT-R36 Punkt 4: nur exakt gleich)
