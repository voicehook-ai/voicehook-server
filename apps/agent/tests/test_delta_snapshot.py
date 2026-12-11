"""Delta hat den Board-Stand immer sichtbar (Produktentscheidung 21.10.2026, Abnahme Call-Gedächtnis).

1. Schnappschuss von Board, Protokoll, Helfern und Entscheidungen steht am PROMPT-ENDE (vor dem
   letzten Nutzer-Turn), nicht vorn bei Kern und Rolle; vorn bleibt ein fester Präfix.
2. Das Alter ist sichtbar ("Stand von vor X Minuten"); älter als 5 Minuten wird neu geladen, sonst
   bleibt er stehen (nicht in jedem Turn neu). Änderungen an den Entscheidungen laden sofort neu.
3. Gedächtnis über den Call: der ganze Verlauf wörtlich bis zum Token-Budget
   (VOICEHOOK_DELTA_CONTEXT_TOKENS), darüber wird das Älteste zusammengefasst.

Positivkontrolle: auf main (03b2d5a) stand der Status vorn in der ersten Instruktion, es gab
keinen Block hinten und kein Alter; der Verlauf war auf 80 Wechsel gekappt.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import Agent, llm

from agent import decisions as dm
from agent import lang as call_lang
from agent import promptleak
from agent.core import CORE_ANCHOR, compose, core_normal
from agent.history import DEFAULT_CONTEXT_TOKENS, HistoryKeeper, context_tokens
from agent.relay import (
    DEFAULT_PERSONA,
    DYNAMIC_MARK,
    SNAPSHOT_HEAD,
    SNAPSHOT_HEAD_EN,
    TAIL_ID,
    RelayAgent,
    build_relay_handlers,
    snapshot_max_age_s,
)

T0 = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")
    monkeypatch.delenv("VOICEHOOK_DELTA_CONTEXT_TOKENS", raising=False)
    monkeypatch.delenv("VOICEHOOK_DELTA_SNAPSHOT_S", raising=False)
    # Diese Datei prüft den Voll-Schnappschuss hinten (Rückfall VOICEHOOK_DELTA_SNAPSHOT_DIFF=0);
    # der Board-Diff (Default seit 22.10.) steht in test_snapshot_diff.py
    monkeypatch.setenv("VOICEHOOK_DELTA_SNAPSHOT_DIFF", "0")


def _instr(status: str) -> str:
    return compose(core_normal("Claude"), "ROLLE", f"VORN\n\n{DYNAMIC_MARK} {status}")


def _ctx(instructions: str, n: int = 2) -> llm.ChatContext:
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="system", content=instructions)
    for k in range(n):
        ctx.add_message(role="user", content=f"u{k}")
        ctx.add_message(role="assistant", content=f"a{k}")
    ctx.add_message(role="user", content="Was ist der Stand?")
    return ctx


def _spy(monkeypatch) -> list[list]:  # noqa: ANN001
    seen: list[list] = []

    async def fake_llm_node(_agent, c, _tools, _ms):
        seen.append(list(c.items))
        yield "ok"

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    return seen


async def _turn(agent: RelayAgent, ctx: llm.ChatContext, seen: list) -> list:
    [c async for c in agent.llm_node(ctx, [], None)]
    return seen[-1]


def _tail(items: list) -> str:
    return next(i.text_content for i in items if i.id == TAIL_ID)


# ----- 1. Ende statt vorn ------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_snapshot_at_prompt_end_not_front(monkeypatch):
    seen = _spy(monkeypatch)
    t = {"now": T0}
    agent = RelayAgent(instructions="x", speakers=None, now=lambda: t["now"])
    items = await _turn(agent, _ctx(_instr("Claude macht gerade: baut Ring-Fix.")), seen)
    ids = [i.id for i in items]
    k = ids.index(TAIL_ID)
    assert k == len(items) - 2 and items[-1].role == "user"           # direkt vor dem Nutzer-Turn
    assert "baut Ring-Fix" in items[k].text_content                    # Positivkontrolle: Inhalt da
    assert "baut Ring-Fix" not in items[0].text_content                # nicht vorn
    assert DYNAMIC_MARK not in items[0].text_content and DYNAMIC_MARK not in items[k].text_content
    assert "VORN" in items[0].text_content                             # Mikro/Teilnehmer bleiben vorn
    assert items[0].text_content.endswith(CORE_ANCHOR)                 # Anker genau einmal, am Ende
    assert items[0].text_content.count(CORE_ANCHOR) == 1 and CORE_ANCHOR not in items[k].text_content
    assert "Stand von gerade eben" in items[k].text_content
    assert "Uhr" in items[k].text_content                              # Uhrzeit im selben Block


@pytest.mark.asyncio
async def test_front_prefix_identical_between_turns(monkeypatch):
    """Fester Präfix fürs Caching: Status ändert sich, die erste Instruktion bleibt gleich."""
    seen = _spy(monkeypatch)
    t = {"now": T0}
    agent = RelayAgent(instructions="x", speakers=None, now=lambda: t["now"])
    a = await _turn(agent, _ctx(_instr("Stand A.")), seen)
    t["now"] = T0 + timedelta(minutes=6)
    b = await _turn(agent, _ctx(_instr("Stand B.")), seen)
    assert a[0].text_content == b[0].text_content
    assert "Stand A." in _tail(a) and "Stand B." in _tail(b)


# ----- 2. Alter und Neuladen ---------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_snapshot_age_visible_and_reload_after_5_minutes(monkeypatch):
    seen = _spy(monkeypatch)
    t = {"now": T0}
    agent = RelayAgent(instructions="x", speakers=None, now=lambda: t["now"])
    await _turn(agent, _ctx(_instr("Claude macht gerade: alt.")), seen)
    # 2 Minuten später, Board hat sich geändert: Schnappschuss bleibt stehen, Alter sichtbar
    t["now"] = T0 + timedelta(minutes=2)
    tail = _tail(await _turn(agent, _ctx(_instr("Claude macht gerade: neu.")), seen))
    assert "alt." in tail and "neu." not in tail and "Stand von vor 2 Minuten" in tail
    t["now"] = T0 + timedelta(minutes=4, seconds=59)                   # knapp unter 5 Minuten
    tail = _tail(await _turn(agent, _ctx(_instr("Claude macht gerade: neu.")), seen))
    assert "alt." in tail and "Stand von vor 4 Minuten" in tail
    t["now"] = T0 + timedelta(minutes=5)                               # 5 Minuten: neu laden
    tail = _tail(await _turn(agent, _ctx(_instr("Claude macht gerade: neu.")), seen))
    assert "neu." in tail and "alt." not in tail and "Stand von gerade eben" in tail
    t["now"] = T0 + timedelta(minutes=6)
    tail = _tail(await _turn(agent, _ctx(_instr("Claude macht gerade: neu.")), seen))
    assert "Stand von vor 1 Minute:" in tail


@pytest.mark.asyncio
async def test_snapshot_age_english(monkeypatch):
    monkeypatch.setattr(call_lang, "_current", "en")
    seen = _spy(monkeypatch)
    t = {"now": T0}
    agent = RelayAgent(instructions="x", speakers=None, now=lambda: t["now"])
    await _turn(agent, _ctx(_instr("Claude is doing: old.")), seen)
    t["now"] = T0 + timedelta(minutes=3)
    tail = _tail(await _turn(agent, _ctx(_instr("Claude is doing: new.")), seen))
    assert "as of 3 minutes ago" in tail and "old." in tail


def test_snapshot_max_age_env(monkeypatch):
    assert snapshot_max_age_s() == 300.0
    monkeypatch.setenv("VOICEHOOK_DELTA_SNAPSHOT_S", "120")
    assert snapshot_max_age_s() == 120.0
    for bad in ("0", "-5", "abc"):
        monkeypatch.setenv("VOICEHOOK_DELTA_SNAPSHOT_S", bad)
        assert snapshot_max_age_s() == 300.0


@pytest.mark.asyncio
async def test_first_status_and_cleared_status_load_at_once(monkeypatch):
    seen = _spy(monkeypatch)
    t = {"now": T0}
    agent = RelayAgent(instructions="x", speakers=None, now=lambda: t["now"])
    base = compose(core_normal("Claude"), "ROLLE")
    await _turn(agent, _ctx(base), seen)                               # noch kein Status
    t["now"] = T0 + timedelta(seconds=30)
    assert "erster Stand" in _tail(await _turn(agent, _ctx(_instr("erster Stand.")), seen))
    t["now"] = T0 + timedelta(seconds=60)
    assert "erster Stand" not in _tail(await _turn(agent, _ctx(base), seen))   # Agent weg


# ----- Ende zu Ende: Board, Helfer, Entscheidungen über die Handler -------------------------- #
def _pkt(payload, ident="claude-1"):
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=ident, attributes={}))


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_handlers_board_and_decisions_reach_tail_and_decision_reloads_at_once(monkeypatch):
    seen = _spy(monkeypatch)
    session = MagicMock()
    session.agent_state, session.user_state = "listening", "listening"
    t = {"now": T0}
    agent = RelayAgent(instructions=DEFAULT_PERSONA, speakers=None, now=lambda: t["now"])
    agent.update_instructions = AsyncMock()
    h = build_relay_handlers(session, agent, clock=lambda: 1000.0, status_interval_s=0.0,
                             activity_interval=0.0)
    board = dm.Board()
    h.set_decision_board(lambda: board.ordered())
    await h.on_agent_presence(True, "Claude")
    await h.on_status(_pkt({"doing": "baut den Ring-Fix", "open": ["Release vorbereiten"]}))
    await _settle()

    def instr() -> str:
        return agent.update_instructions.await_args.args[0]

    assert DYNAMIC_MARK in instr()
    tail = _tail(await _turn(agent, _ctx(instr()), seen))
    assert "baut den Ring-Fix" in tail and "Release vorbereiten" in tail
    assert "baut den Ring-Fix" not in seen[-1][0].text_content
    # neue Entscheidung eine Minute später: sofort im Schnappschuss, nicht erst nach 5 Minuten
    t["now"] = T0 + timedelta(minutes=1)
    board.apply("claude-1", "Claude", {"question": "Soll ich heute deployen?"})
    await h.decisions_changed()
    await _settle()
    tail = _tail(await _turn(agent, _ctx(instr()), seen))
    assert "Soll ich heute deployen?" in tail and "Stand von gerade eben" in tail
    # Positivkontrolle: reine Board-Änderung ohne Entscheidung bleibt bis 5 Minuten stehen
    t["now"] = T0 + timedelta(minutes=2)
    await h.on_status(_pkt({"doing": "testet den Ring-Fix"}))
    await _settle()
    assert "testet den Ring-Fix" in instr()
    tail = _tail(await _turn(agent, _ctx(instr()), seen))
    assert "testet den Ring-Fix" not in tail and "Stand von vor 1 Minute" in tail
    t["now"] = T0 + timedelta(minutes=6, seconds=1)
    tail = _tail(await _turn(agent, _ctx(instr()), seen))
    assert "testet den Ring-Fix" in tail


# ----- 3. Verlauf bis zum Token-Budget ------------------------------------------------------ #
def _big(n: int, words: int = 60) -> llm.ChatContext:
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="system", content="KERN")
    for k in range(n):
        ctx.add_message(role="user", content=f"u{k} " + "wort " * words)
        ctx.add_message(role="assistant", content=f"a{k} " + "antwort " * 40)
    return ctx


def test_context_tokens_env(monkeypatch):
    assert context_tokens() == DEFAULT_CONTEXT_TOKENS == 16000
    monkeypatch.setenv("VOICEHOOK_DELTA_CONTEXT_TOKENS", "24000")
    assert context_tokens() == 24000
    monkeypatch.setenv("VOICEHOOK_DELTA_CONTEXT_TOKENS", "100")
    assert context_tokens() == 2000                                    # Untergrenze
    monkeypatch.setenv("VOICEHOOK_DELTA_CONTEXT_TOKENS", "0")
    assert context_tokens() == 0                                       # Notbremse: altes Fenster
    monkeypatch.setenv("VOICEHOOK_DELTA_CONTEXT_TOKENS", "x")
    assert context_tokens() == DEFAULT_CONTEXT_TOKENS


def test_whole_call_verbatim_under_budget():
    """Mehr als 80 Wechsel (alter Default) und alles unter dem Budget: nichts gekappt."""
    ctx = _big(120, words=5)
    out = HistoryKeeper().context(list(ctx.items))
    assert len(out) == len(ctx.items) == 241
    assert out[1].text_content.startswith("u0 ")                       # erster Satz noch da
    # Positivkontrolle: Notbremse (Budget 0) kappt wie bisher auf 80 Wechsel
    legacy = HistoryKeeper(budget_tokens=0).context(list(ctx.items))
    assert len(legacy) == 161


@pytest.mark.asyncio
async def test_over_budget_oldest_summarized_newest_verbatim():
    prompts: list[str] = []

    async def fake(p: str) -> str:
        prompts.append(p)
        return "Nutzer will den Ring-Fix."

    k = HistoryKeeper(summarize=fake, budget_tokens=2000)              # 8000 Zeichen
    ctx = _big(20)                                                     # ca. 13000 Zeichen
    assert len(k.context(list(ctx.items))) == len(ctx.items)           # vor dem Schub: alles wörtlich
    k.end(list(ctx.items))
    await k.task
    assert "u0 " in prompts[0] and "u19 " not in prompts[0]            # Ältestes zuerst
    out = k.context(list(ctx.items))
    texts = [i.text_content or "" for i in out]
    assert any("Nutzer will den Ring-Fix." in t for t in texts)
    assert texts[-1].startswith("a19 ") and not any(t.startswith("u0 ") for t in texts)
    convo = sum(len(t) for t in texts[2:])
    assert convo <= 8000                                               # unter dem Budget
    # danach unter dem Budget: kein weiterer Lauf
    k.end(list(ctx.items))
    assert k.task.done() and len(prompts) == 1


@pytest.mark.asyncio
async def test_failed_summary_loses_nothing_until_hard_cap():
    async def boom(_p: str) -> str:
        raise RuntimeError("503")

    k = HistoryKeeper(summarize=boom, budget_tokens=2000, timeout_s=0.05)
    ctx = _big(20)                                                     # über Budget, unter 2 x Budget
    k.end(list(ctx.items))
    await k.task
    texts = [i.text_content for i in k.context(list(ctx.items))]
    assert any(t.startswith("u0 ") for t in texts) and k.summarized == set()
    big = _big(60)                                                     # weit über 2 x Budget
    out = k.context(list(big.items))
    assert k.hidden > 0 and out[-1].text_content.startswith("a59 ")
    assert sum(len(i.text_content or "") for i in out[1:]) <= 2 * 8000


# ----- Texte -------------------------------------------------------------------------------- #
def test_snapshot_head_in_prompt_leak_corpus_and_no_dashes():
    corpus = " ".join(promptleak.prompt_corpus())
    assert "Schnappschuss von Board, Protokoll" in corpus and "Snapshot of board, work log" in corpus
    for t in (SNAPSHOT_HEAD, SNAPSHOT_HEAD_EN):
        assert not re.search("[–—]", t)
