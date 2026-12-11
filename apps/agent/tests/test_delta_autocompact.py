"""Auto-Compact für Deltas Verlauf (history.py, Produktentscheidung 23.10.2026): verdichtet an der gemessenen
Schwelle und bei abgeschlossenem Thema, strukturiert, nie blockierend (Doppelpuffer), Fehler
ändern nichts, das Original bleibt über load_history abrufbar, Andockpunkt fürs Kanban."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest
from livekit.agents import llm

from agent import history
from agent.history import (
    DEFAULT_CONTEXT_TOKENS,
    SUMMARY_MODEL,
    SUMMARY_PROMPT,
    SUMMARY_PROMPT_EN,
    HistoryKeeper,
    parse_sections,
    summary_model,
)

STRUCT = ("ENTSCHEIDUNGEN\n* #179 A: RTX 4090 mieten\nOFFEN\n* Selfhost: Hörproben\n"
          "FAKTEN\n* GEX45 214 € Miete, 209 € Einrichtung\nZUSTÄNDIG\n* dev-3: Namen beim Sprachwechsel")


def _ctx(n: int, words: int = 60) -> llm.ChatContext:
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="system", content="KERN")
    for k in range(n):
        ctx.add_message(role="user", content=f"u{k} " + "wort " * words)
        ctx.add_message(role="assistant", content=f"a{k} " + "antwort " * 40)
    return ctx


def _texts(k: HistoryKeeper, ctx: llm.ChatContext) -> list[str]:
    return [i.text_content or "" for i in k.context(list(ctx.items))]


def test_threshold_is_the_measured_constant():
    assert DEFAULT_CONTEXT_TOKENS == 16000
    src = Path(history.__file__).read_text(encoding="utf-8")
    assert "delta-verlauf-messung.md" in src and "1808 ms" in src          # Quelle steht im Code


def test_prompts_ask_for_the_four_sections_without_char_cap():
    for head in ("ENTSCHEIDUNGEN", "OFFEN", "FAKTEN", "ZUSTÄNDIG", "Kartennummer"):
        assert head in SUMMARY_PROMPT
    for head in ("DECISIONS", "OPEN", "FACTS", "OWNERS", "card number"):
        assert head in SUMMARY_PROMPT_EN
    assert "1500" not in SUMMARY_PROMPT and "1500" not in SUMMARY_PROMPT_EN


def test_summary_model_is_own_cheap_model(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_SUMMARY_MODEL", raising=False)
    monkeypatch.setenv("VOICEHOOK_LLM_MODEL", "gemini-3.8-flash")         # Deltas Modell zählt nicht
    assert summary_model() == SUMMARY_MODEL == "gemini-3.5-flash-lite"
    monkeypatch.setenv("VOICEHOOK_SUMMARY_MODEL", "gemini-flash-lite-latest")
    assert summary_model() == "gemini-flash-lite-latest"


def test_parse_sections_both_layouts():
    a = parse_sections(STRUCT)
    assert a["decisions"] == ["#179 A: RTX 4090 mieten"] and a["owners"] == ["dev-3: Namen beim Sprachwechsel"]
    b = parse_sections("* ENTSCHEIDUNGEN: #180 A weiter\n* FAKTEN: 8 $ Guthaben\nfreier Satz")
    assert b["decisions"] == ["#180 A weiter"] and b["facts"] == ["8 $ Guthaben", "freier Satz"]
    assert parse_sections("nur Fließtext") == {"decisions": [], "open": [], "facts": ["nur Fließtext"],
                                               "owners": []}


@pytest.mark.asyncio
async def test_structured_summary_kept_line_by_line_and_uncapped():
    long = STRUCT + "\n" + "\n".join(f"* Fakt {n}: {n * 7} Euro" for n in range(300))  # > 1500 Zeichen

    async def fake(_p: str) -> str:
        return long

    k = HistoryKeeper(summarize=fake, budget_tokens=2000)
    ctx = _ctx(20)
    k.end(list(ctx.items))
    await k.task
    assert k.summary == long and len(k.summary) > 1500                   # kein Zeichen-Deckel, Zeilen bleiben
    head = _texts(k, ctx)[1]
    assert "load_history" in head and "* Fakt 299: 2093 Euro" in head


@pytest.mark.asyncio
async def test_summary_counts_into_threshold():
    runs: list[str] = []

    async def fake(p: str) -> str:
        runs.append(p)
        return "FAKTEN\n* " + "x" * 3000

    k = HistoryKeeper(summarize=fake, budget_tokens=2000)                # 8000 Zeichen
    ctx = _ctx(20)
    k.end(list(ctx.items))
    await k.task
    convo = sum(len(t) for t in _texts(k, ctx)[2:])
    assert convo <= 8000 < convo + len(k.summary)                        # wörtlich allein passt, mit Zusammenfassung nicht
    k.end(list(ctx.items))                                               # deshalb: nächster Lauf
    await k.task
    convo = sum(len(t) for t in _texts(k, ctx)[2:])
    assert len(runs) == 2 and convo + len(k.summary) <= 8000              # danach beides zusammen unter der Schwelle


@pytest.mark.asyncio
async def test_topic_closed_compacts_below_threshold():
    prompts: list[str] = []

    async def fake(p: str) -> str:
        prompts.append(p)
        return STRUCT

    k = HistoryKeeper(summarize=fake, budget_tokens=16000)
    ctx = _ctx(4, words=5)                                               # weit unter der Schwelle
    k.end(list(ctx.items))
    assert k.task is None                                                # Positivkontrolle: ohne Anlass kein Lauf
    k.topic_closed()
    k.end(list(ctx.items))
    await k.task
    assert len(prompts) == 1 and "u0 " in prompts[0] and "u3 " not in prompts[0]
    texts = _texts(k, ctx)
    assert texts[-2].startswith("u3 ") and texts[-1].startswith("a3 ")   # letzte Nutzeräußerung bleibt wörtlich
    assert not any(t.startswith("u0 ") for t in texts) and k.close_pending is False


@pytest.mark.asyncio
async def test_never_blocks_double_buffer_swaps_between_turns():
    gate = asyncio.Event()

    async def slow(_p: str) -> str:
        await gate.wait()
        return STRUCT

    k = HistoryKeeper(summarize=slow, budget_tokens=2000)
    ctx = _ctx(20)
    before = _texts(k, ctx)
    k.end(list(ctx.items))                                               # startet im Hintergrund, kehrt sofort zurück
    assert not k.task.done() and _texts(k, ctx) == before                 # Delta antwortet mit dem alten Verlauf
    k.begin()                                                            # neue Antwort läuft
    gate.set()
    await k.task
    assert k.result is not None and k.summary == "" and _texts(k, ctx) == before  # nie mitten in einer Antwort
    k.end(list(ctx.items))                                               # zwischen zwei Turns: eingesetzt
    assert k.result is None and k.summary == STRUCT and k.runs == 1
    assert _texts(k, ctx) != before


@pytest.mark.asyncio
async def test_failure_changes_nothing():
    async def boom(_p: str) -> str:
        raise RuntimeError("503")

    k = HistoryKeeper(summarize=boom, budget_tokens=2000, timeout_s=0.05)
    ctx = _ctx(20)
    before = _texts(k, ctx)
    k.end(list(ctx.items))
    await k.task
    assert _texts(k, ctx) == before and k.summary == "" and k.archive == [] and k.failures == 1


@pytest.mark.asyncio
async def test_load_history_returns_originals_and_logs_no_content(caplog):
    async def fake(_p: str) -> str:
        return STRUCT

    k = HistoryKeeper(summarize=fake, budget_tokens=2000)
    ctx = _ctx(20)
    ctx.items[1].content = ["u0 GEX45 kostet 214 Euro im Monat"]
    k.end(list(ctx.items))
    await k.task
    assert k.lookup("").count("\n") >= 1
    caplog.set_level(logging.INFO, logger="voicehook.history")
    out = k.lookup("GEX45 Monat")
    assert "Nutzer: u0 GEX45 kostet 214 Euro im Monat" in out
    assert "214" not in caplog.text and "GEX45" not in caplog.text       # nur Zähler im Log
    assert "Kein Treffer" in k.lookup("Zebrastreifen")
    assert "Noch nichts verdichtet" in HistoryKeeper(budget_tokens=2000).lookup("x")


@pytest.mark.asyncio
async def test_on_compacted_gets_sections_and_errors_stay_inside():
    got: list[dict] = []

    async def fake(_p: str) -> str:
        return STRUCT

    k = HistoryKeeper(summarize=fake, budget_tokens=2000)
    k.on_compacted = got.append
    ctx = _ctx(20)
    k.end(list(ctx.items))
    await k.task
    assert got and got[0]["facts"] == ["GEX45 214 € Miete, 209 € Einrichtung"]

    def bad(_s: dict) -> None:
        raise RuntimeError("kanban down")

    k2 = HistoryKeeper(summarize=fake, budget_tokens=2000)
    k2.on_compacted = bad
    k2.end(list(ctx.items))
    await k2.task
    assert k2.summary == STRUCT                                          # Kanban-Fehler stört den Call nie


@pytest.mark.asyncio
async def test_load_history_tool_registered_and_reads_keeper():
    from types import SimpleNamespace

    from agent import delta_tools

    k = HistoryKeeper(budget_tokens=2000)
    k.archive = ["Nutzer: Scaleway-Konto gibt es keins"]
    tools = delta_tools.make_tools({"agent": SimpleNamespace(history=k)})
    tool = next(t for t in tools if getattr(getattr(t, "info", None), "name", None) == "load_history"
                or getattr(t, "name", None) == "load_history")
    out = await tool("Scaleway")
    assert "Scaleway-Konto gibt es keins" in out


def test_worker_marks_new_decision_as_topic_closed():
    import inspect

    from agent import worker

    src = inspect.getsource(worker)
    assert "dec_hub.on_change = _decisions_changed" in src and '"topic_closed"' in src


async def test_verdichter_tot_verwirft_aelteste_nach_n_fehlern():
    """Marathon-Call flux-onyx 29.10.: Verdichter tot (z. B. 429), Verlauf wuchs unbegrenzt, Ton
    riss ab. Nach FORGET_AFTER Fehlern fallen die aeltesten Eintraege aus der Sicht, Archiv behaelt."""
    async def boom(_p: str) -> str:
        raise RuntimeError("429")

    k = HistoryKeeper(summarize=boom, budget_tokens=2000, timeout_s=0.05)
    for _ in range(history.FORGET_AFTER):
        ctx = _ctx(20)
        k.end(list(ctx.items))
        await k.task
    assert k.failures >= history.FORGET_AFTER
    assert k.summarized and k.archive              # aelteste verworfen, aber im Archiv
    assert k.summary == ""                          # Summary NICHT ueberschrieben
    seen = _texts(k, _ctx(20))
    assert any("KERN" in t for t in seen)           # Kern + juengste bleiben sichtbar


async def test_wenige_fehler_verwerfen_noch_nichts():
    async def boom(_p: str) -> str:
        raise RuntimeError("503")

    k = HistoryKeeper(summarize=boom, budget_tokens=2000, timeout_s=0.05)
    ctx = _ctx(20)
    k.end(list(ctx.items))
    await k.task
    assert k.failures == 1 and not k.summarized and k.archive == []   # Positivkontrolle
