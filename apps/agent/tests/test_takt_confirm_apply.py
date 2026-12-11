"""Update-Frequenz bestätigen und sofort anwenden (Produktentscheidung 20.10.2026, Bug): er stellte im
Regler 30 Sekunden ein, Delta sagte nichts, und ob 30 s wirklich als Takt wirken, war unklar.

Repro auf main: on_takt (relay.py) wendet die Stufe an, spricht aber nie (Docstring "Delta
sagt nichts dazu, der Browser bestätigt selbst"), und die Sprach-Bestätigung war ein fester
Satz, zweimal hintereinander wortgleich.
Soll: jede Wahl im Regler (Browser schickt via=click) bestätigt Delta sofort kurz per
Stimme, Variante aus einem Pool, nie zweimal derselbe Satz hintereinander; die gemerkte
Stufe beim Call-Start (ohne via) bleibt still. 30 s wirken im Worker als Takt: mit
laufend neuer Info genau eine Ansage je 30 s, nicht seltener, nicht öfter.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from livekit.agents import StopResponse

from agent import lang as call_lang
from agent.statustakt import StatusTakt, confirm, confirm_pool
from agent.tests.test_status_takt import Clock, _board, _raw_said, _updates
from agent.tests.test_status_takt_regler import _human_pkt, _with_human


@pytest.fixture(autouse=True)
def _de():
    call_lang.set_current("de")
    yield
    call_lang.set_current("de")


# ── 1. Pool (reine Logik) ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("key", ["sec:30", "minute", "min:2", "5min", "min:10", "ereignis", "aus", "ask"])
def test_pool_has_variants_first_is_the_old_sentence(key: str) -> None:
    pool = confirm_pool(key)
    assert len(pool) >= 3 and len(set(pool)) == len(pool)
    if key != "ask":
        assert pool[0] == confirm(key)        # bisheriger Satz bleibt die erste Variante


def test_pool_30s_wording_and_english() -> None:
    assert "Okay, Updates jetzt alle 30 Sekunden." in confirm_pool("sec:30")
    call_lang.set_current("en")
    assert all("30 seconds" in s for s in confirm_pool("sec:30"))
    assert "Okay, updates now every 30 seconds." in confirm_pool("sec:30")


def test_confirm_line_never_same_twice_in_a_row() -> None:
    t = StatusTakt(Clock())
    seen = [t.confirm_line("sec:30") for _ in range(9)]
    assert all(a != b for a, b in zip(seen, seen[1:], strict=False))
    assert len(set(seen)) == len(confirm_pool("sec:30"))   # alle Varianten kommen dran
    assert t.confirm_line("aus") != t.confirm_line("aus")


# ── 2. Regler: Delta bestätigt per Stimme, Takt gilt sofort ──────────────────────────
@pytest.mark.asyncio
async def test_slider_click_confirms_by_voice() -> None:
    _a, session, h, _c, _room = await _with_human()
    await h.on_takt(_human_pkt({"stage": "30s", "via": "click"}))
    said = _raw_said(session)
    assert len(said) == 1 and "30 Sekunden" in said[0]
    _finish_all(session)
    await h.on_takt(_human_pkt({"stage": "5min", "via": "click"}))
    assert len(_raw_said(session)) == 2 and "fünf Minuten" in _raw_said(session)[-1]


@pytest.mark.asyncio
async def test_slider_same_value_twice_says_different_sentence() -> None:
    _a, session, h, _c, _room = await _with_human()
    await h.on_takt(_human_pkt({"stage": "30s", "via": "click"}))
    await h.on_takt(_human_pkt({"stage": "1min", "via": "click"}))
    await h.on_takt(_human_pkt({"stage": "30s", "via": "click"}))
    said = _raw_said(session)
    assert len(said) == 3 and said[0] != said[2]


@pytest.mark.asyncio
async def test_slider_extra_pill_values_confirm() -> None:
    _a, session, h, _c, _room = await _with_human()
    await h.on_takt(_human_pkt({"every_min": 10, "via": "click"}))
    await h.on_takt(_human_pkt({"every_sec": 15, "via": "click"}))
    said = _raw_said(session)
    assert "10 Minuten" in said[0] and "15 Sekunden" in said[1]


@pytest.mark.asyncio
async def test_slider_off_and_ask_confirm_differently() -> None:
    _a, session, h, _c, _room = await _with_human()
    await h.on_takt(_human_pkt({"stage": "off", "via": "click"}))
    await h.on_takt(_human_pkt({"stage": "ask", "via": "click"}))
    off, ask = _raw_said(session)
    assert off in confirm_pool("aus") and ask in confirm_pool("ask")


@pytest.mark.asyncio
async def test_restore_at_call_start_stays_silent() -> None:
    """Browser schickt den gemerkten Wert beim Join ohne via: kein Satz bei jedem Call-Start."""
    _a, session, h, _c, _room = await _with_human()
    await h.on_takt(_human_pkt({"stage": "30s"}))
    await h.on_takt(_human_pkt({"every_min": 10}))
    assert _raw_said(session) == []


@pytest.mark.asyncio
async def test_click_on_current_value_is_no_change_no_sentence() -> None:
    _a, session, h, _c, _room = await _with_human()
    await h.on_takt(_human_pkt({"stage": "30s", "via": "click"}))
    await h.on_takt(_human_pkt({"stage": "30s", "via": "click"}))
    assert len(_raw_said(session)) == 1


@pytest.mark.asyncio
async def test_no_voice_confirm_in_strict_mode() -> None:
    agent, session, h, _c, _room = await _with_human()
    agent.strict = True
    await h.on_takt(_human_pkt({"stage": "30s", "via": "click"}))
    assert _raw_said(session) == []


@pytest.mark.asyncio
async def test_voice_switch_twice_never_same_sentence() -> None:
    agent, session, _h, _c, _room = await _with_human()
    for text in ("Alle 30 Sekunden.", "Jede Minute.", "Alle 30 Sekunden."):
        with pytest.raises(StopResponse):
            await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(text_content=text))
        session.handles[-1].finish()
    said = _raw_said(session)
    assert len(said) == 3 and said[0] != said[2] and "30 Sekunden" in said[2]


# ── 3. 30 s wirken im Worker als Takt (Fake-Uhr) ──────────────────────────────────────
def _finish_all(session) -> None:  # noqa: ANN001
    for hd in session.handles:
        hd.finish()


async def _run(session, h, clock, seconds: int, every: int = 4) -> list[float]:  # noqa: ANN001
    """Worker-Schleife: je Sekunde ein Tick, alle `every` s neue Info vom Agenten; jede
    Ansage ist nach 2 s fertig gesprochen. Liefert die Zeitpunkte der Ansagen."""
    times: list[float] = []
    n0 = len(_updates(session))
    for s in range(seconds):
        if s % every == 0:
            await _board(h, f"Schritt {s}")
        clock.t += 1
        h.status_takt_tick()
        if len(_updates(session)) > n0 + len(times):
            times.append(clock.t)
        for hd in session.replies:
            if not hd.done() and clock.t - getattr(hd, "_t0", clock.t) >= 2:
                hd.finish()
            if not hasattr(hd, "_t0"):
                hd._t0 = clock.t
    return times


@pytest.mark.asyncio
async def test_30s_from_slider_announces_every_30_seconds() -> None:
    _a, session, h, clock, _room = await _with_human()
    await h.on_takt(_human_pkt({"stage": "30s", "via": "click"}))
    _finish_all(session)                           # Bestätigung gesprochen
    t0 = clock.t
    times = await _run(session, h, clock, 185)
    assert len(times) == 6, times                  # 30, 60, ... 180 s
    gaps = [b - a for a, b in zip([t0, *times], times, strict=False)]
    assert all(g == 30 for g in gaps), gaps


@pytest.mark.asyncio
async def test_switch_from_1min_to_30s_applies_now_not_after_old_tick() -> None:
    _a, session, h, clock, _room = await _with_human()
    await h.on_takt(_human_pkt({"stage": "1min"}))
    t_set = clock.t + 20
    await _run(session, h, clock, 20)              # 20 s im Minuten-Takt
    await h.on_takt(_human_pkt({"stage": "30s", "via": "click"}))
    _finish_all(session)
    times = await _run(session, h, clock, 65)
    assert times[:2] == [t_set + 30, t_set + 60], times


@pytest.mark.asyncio
async def test_30s_by_voice_announces_every_30_seconds() -> None:
    agent, session, h, clock, _room = await _with_human()
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(
            text_content="Alle 30 Sekunden."))
    _finish_all(session)
    await asyncio.sleep(0)
    t0 = clock.t
    times = await _run(session, h, clock, 95)
    assert [t - t0 for t in times] == [30, 60, 90], times

