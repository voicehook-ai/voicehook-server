"""Live-Bug 21.10. (Inhaber, Solo-Call): Delta sagte "keine Frage Nummer 31", obwohl Nummer 31
offen auf dem Board stand. Ursache: Solo filterte jede einmal vorgelesene Entscheidung (ReadOnce)
aus Deltas Kontext, der Hintergrund-Block (explain_block) brach bei vollem Budget ab, Live sah gar
keine Entscheidungen. Regel jetzt: alle Entscheidungen (offen und beantwortet) still im Kontext,
ReadOnce markiert nur "neu" gegenüber "schon angesagt"."""

from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent import awareness, solo
from agent import decisions as dm
from agent import lang as call_lang
from agent.relay import DEFAULT_PERSONA, RelayAgent, build_relay_handlers

CTX = "Hintergrund " + "sehr ausführlich " * 85          # ~1500 Zeichen je Entscheidung
SNAP = "Session dev2; Projekt Voicehook; macht gerade: " + "baut " * 160


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")
    yield
    solo.reset()


def _pkt(payload, ident="claude-1"):
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=ident, attributes={}))


def _board() -> dm.Board:
    b = dm.Board()
    b.counter = 30
    for q in ("Soll ich den Relay neu starten?", "Release jetzt?", "Lang oder kurz?", "Heute deployen?"):
        it, _o, _ = b.apply("claude-1", "Claude", {"question": q, "context": CTX[:1500]})
        it.snapshot = SNAP[:900]
    return b


class _Agent(RelayAgent):
    chat_ctx = None   # Live-Test: eigener Chat-Kontext statt des livekit-Property


def _handlers(board: dm.Board, *, live: bool = False, state: str = "listening"):
    session = MagicMock()
    session.agent_state, session.user_state = state, "listening"
    agent = _Agent(instructions=DEFAULT_PERSONA, speakers=None)
    agent.update_instructions = AsyncMock()
    h = build_relay_handlers(session, agent, clock=lambda: 1000.0, status_interval_s=0.0,
                             activity_interval=0.0, live=live)
    h.set_decisions(lambda: [(i.id, i.number, i.question, list(i.options), i.sender)
                             for i in board.open_items()])
    h.set_decision_board(lambda: board.ordered())
    return session, agent, h


def _last(agent) -> str:
    return agent.update_instructions.await_args.args[0]


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


def test_repro_nummer_31_stays_in_context_after_reading_solo():
    """Rot auf main: nach dem Vorlesen fehlte Nummer 31 in Deltas Instruktionen."""
    async def go():
        solo.set_current(True)
        b = _board()
        session, agent, h = _handlers(b)
        await h.on_agent_presence(True, "Claude")
        await h.decisions_changed()
        before = _last(agent)
        agent.solo_read()                         # Delta hat die Fragen angesagt
        await _settle()
        after = _last(agent)
        return session, before, after

    session, before, after = asyncio.run(go())
    assert "Nummer 31 (von Claude): Soll ich den Relay neu starten?" in before   # Positivkontrolle
    assert "Offen, neu, noch nicht angesagt: Nummer 34" in before
    assert "Nummer 31 (von Claude): Soll ich den Relay neu starten?" in after
    assert "Offen, schon angesagt, weiter offen: Nummer 34" in after
    assert "noch nicht angesagt" not in after
    session.generate_reply.assert_not_called()       # still: kein Turn, kein Sprechen


def test_repro_nummer_31_in_context_normal_mode_with_full_background_budget():
    async def go():
        b = _board()
        _s, agent, h = _handlers(b)
        await h.on_agent_presence(True, "Claude")
        await h.decisions_changed()
        return _last(agent)

    t = asyncio.run(go())
    assert "Nummer 31 (von Claude): Soll ich den Relay neu starten?" in t
    assert "Nummer 34" in t


def test_decided_leaves_open_list_and_shows_answer_who_when():
    async def go():
        b = _board()
        _s, agent, h = _handlers(b)
        await h.on_agent_presence(True, "Claude")
        it = b.by_number(31)
        b.decide(it.id, "yes", None, "u1", "Inhaber", "click")
        await h.decisions_changed()
        return _last(agent)

    t = asyncio.run(go())
    head, _sep, answered = t.partition("Beantwortet, neueste zuerst:")
    assert "Nummer 31" not in head.split("Alle Entscheidungen dieses Calls")[1]   # nicht mehr offen
    assert "Nummer 31 (von Claude): Soll ich den Relay neu starten? Antwort: ja von Inhaber per Klick um" in answered
    assert "Nummer 32" in head                                                    # Positivkontrolle


def test_deleted_decision_disappears():
    b = _board()
    it = b.by_number(32)
    b.apply("claude-1", "Claude", {"id": it.id, "delete": True})
    t = awareness.decisions_overview(b.ordered(), lambda i: False, en=False)
    assert "Nummer 32" not in t and "Nummer 31" in t


def test_overview_budget_and_counters():
    b = dm.Board()
    for k in range(14):
        b.apply(f"op{k % 5}", "Claude", {"question": f"Frage {k} " + "x" * 140})
    t = awareness.decisions_overview(b.ordered(), lambda i: False, en=False)
    full, _sep, short = t.partition("Weitere offene, kurz:")
    assert len(re.findall(r"Nummer \d+", full)) == awareness.OPEN_MAX     # ausführlich: neueste zuerst
    assert "Nummer 14" in full and "Nummer 1 " not in full
    # der Rest kompakt statt nur als Zähler (Live-Bug 21.10.: "Was ist Frage neun?")
    assert [int(n) for n in re.findall(r"Nummer (\d+)", short)] == [1, 2, 3, 4]
    assert len(t) < awareness.BUDGET + awareness.DIGEST_BUDGET + 1200
    assert awareness.decisions_overview([], lambda i: False, en=False) == ""


def test_no_generation_interrupt_update_waits_until_generation_ends():
    async def go():
        b = _board()
        session, agent, h = _handlers(b, state="speaking")
        await h.on_agent_presence(True, "Claude")
        n = agent.update_instructions.await_count
        await h.decisions_changed()                    # Delta spricht gerade: nur vormerken
        waiting = agent.update_instructions.await_count
        h.context_tick()
        await _settle()
        still = agent.update_instructions.await_count
        session.agent_state = "listening"              # Generation vorbei
        h.context_tick()
        await _settle()
        return session, n, waiting, still, agent

    session, n, waiting, still, agent = asyncio.run(go())
    assert waiting == n and still == n
    assert agent.update_instructions.await_count == n + 1
    assert "Nummer 31" in _last(agent)
    session.generate_reply.assert_not_called()
    session.interrupt.assert_not_called()


def test_live_decisions_as_silent_turn_without_reply():
    turns = []

    class _Ctx:
        items: list = []

        def copy(self):
            return self

        def add_message(self, role, content, id=None):  # noqa: A002
            assert role == "user"
            turns.append((id, content))

    async def go():
        b = _board()
        session, agent, h = _handlers(b, live=True)
        agent.chat_ctx = _Ctx()
        agent.update_chat_ctx = AsyncMock()
        await h.on_agent_presence(True, "Claude")
        await h.decisions_changed()
        return session

    session = asyncio.run(go())
    dec = [c for i, c in turns if i and i.startswith("vh-decisions-")]
    assert dec and "Nummer 31" in dec[-1] and "Nicht vorlesen, nicht darauf antworten." in dec[-1]
    session.generate_reply.assert_not_called()


def test_solo_already_told_board_and_log_stay_known():
    async def go():
        solo.set_current(True)
        _s, agent, h = _handlers(dm.Board())
        await h.on_agent_presence(True, "Claude")
        await h.on_status(_pkt({"doing": "baue den Login", "open": ["Tests schreiben"]}))
        await h.on_activity(_pkt({"lines": ["12:00 Edit: Fix im Router"]}))
        agent.solo_read()
        await _settle()
        return _last(agent)

    t = asyncio.run(go())
    assert "Dein Status (neu" not in t
    assert "Schon erzählt, gilt weiter" in t and "baue den Login" in t and "Fix im Router" in t


def test_solo_other_agent_status_visible_in_third_person():
    async def go():
        solo.set_current(True)
        _s, agent, h = _handlers(dm.Board())
        await h.on_agent_presence(True, "Claude", operators=["claude-1", "codex-1"])
        await h.on_status(_pkt({"doing": "prüft die Migration"}, ident="codex-1"))
        await h.on_status(_pkt({"doing": "baue den Login"}, ident="claude-1"))
        return _last(agent)

    t = asyncio.run(go())
    assert "baue den Login" in t and "prüft die Migration" in t
    assert "einem weiteren Agenten im Call" in t


def test_raw_loop_lines_stay_out_of_known_block_536():
    """#536 greift weiter: Rohmeldungen der Agenten-Schleife erreichen auch das schon Erzählte nie."""
    async def go():
        solo.set_current(True)
        _s, agent, h = _handlers(dm.Board())
        await h.on_agent_presence(True, "Claude")
        await h.on_activity(_pkt({"lines": ["12:00 Wait for next call event", "12:01 Edit: Fix im Router"]}))
        agent.solo_read()
        await _settle()
        return _last(agent)

    t = asyncio.run(go())
    assert "Fix im Router" in t                                   # Positivkontrolle
    assert "call event" not in t


def test_prompt_leak_guard_covers_overview_rules():
    from agent.promptleak import leaks_prompt, prompt_corpus

    corpus = prompt_corpus()
    assert leaks_prompt("Alle Entscheidungen dieses Calls, Wissen, immer aktuell, ersetzt jede frühere "
                        "Liste, offene bleiben hier", corpus)
    assert leaks_prompt("Schon erzählt, gilt weiter, Wissen, nur auf Nachfrage wiederholen, in der Ich-Form",
                        corpus)
    # Inhalte darf Delta sagen (Positivkontrolle)
    assert not leaks_prompt("Nummer 31 ist offen: Soll ich den Relay neu starten? Ja oder nein.", corpus)


def test_repro_stale_helper_board_stays_in_context_with_age():
    """Produktentscheidung 21.10.: "Kannst du mir die trotzdem vorlesen, auch wenn die inaktiv war?" Delta lehnte
    ab, weil der Helfer nach HELPER_STALE_S aus dem Kontext fiel (rot auf main)."""
    from agent.helpers import HELPER_STALE_S

    clock = {"t": 1000.0}

    async def go():
        session = MagicMock()
        session.agent_state, session.user_state = "listening", "listening"
        agent = _Agent(instructions=DEFAULT_PERSONA, speakers=None)
        agent.update_instructions = AsyncMock()
        h = build_relay_handlers(session, agent, clock=lambda: clock["t"], status_interval_s=0.0,
                                 activity_interval=0.0)
        await h.on_agent_presence(True, "Claude")
        await h.on_status(_pkt({"sub": "devbox: SE", "doing": "prüft die Kampagne", "open": ["Mail an Kunde"]}))
        fresh = _last(agent)
        clock["t"] += HELPER_STALE_S + 600                 # 25 Min. still
        await h.on_status(_pkt({"doing": "baue den Login"}))
        return session, fresh, _last(agent)

    session, fresh, later = asyncio.run(go())
    assert "Helfer SE (gerade eben): macht gerade: prüft die Kampagne" in fresh    # Positivkontrolle
    assert "Helfer SE (zuletzt aktualisiert vor 25 Min., seitdem still): machte zuletzt: prüft die Kampagne" in later
    assert "Mail an Kunde" in later
    session.generate_reply.assert_not_called()
