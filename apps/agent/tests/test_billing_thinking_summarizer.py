"""Abrechnungs-Fixes aus dem Billing-Audit (08.10.2026).

1. Denk-Tokens: Gemini meldet sie nur in total_tokens (livekit-google: completion_tokens
   = candidates_token_count, output_tokens = response_token_count). Abgerechnet wird
   total - input statt nur des gemeldeten Outputs; ohne total wie bisher.
2. Verlaufs-Zusammenfasser (history.py) hat eine eigene Gemini-Instanz: ihre Usage
   landet im selben Kostenpfad wie die Session (meter, Gratis-Topf/Wallet, cost-Payload).
3. cost-Payload trägt `secs` (Sekunden seit Job-Start) für die ct/min-Anzeige nach Reload.
"""

from __future__ import annotations

import asyncio
import json
import time as _time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents.metrics import LLMMetrics, RealtimeModelMetrics

from agent import freetier, live
from agent.billing import db, pricing

from .billing_helpers import paid_account
from .test_worker import _Emitter


def _llm(prompt: int, completion: int, total: int) -> LLMMetrics:
    return LLMMetrics(label="g", request_id="r", timestamp=0.0, duration=1.0, ttft=0.1,
                      cancelled=False, completion_tokens=completion, prompt_tokens=prompt,
                      prompt_cached_tokens=0, total_tokens=total, tokens_per_second=0.0)


def _rt(audio_in: int, audio_out: int, total: int) -> RealtimeModelMetrics:
    return RealtimeModelMetrics(
        label="g", request_id="r", timestamp=0.0, input_tokens=audio_in, output_tokens=audio_out,
        total_tokens=total,
        input_token_details=RealtimeModelMetrics.InputTokenDetails(audio_tokens=audio_in),
        output_token_details=RealtimeModelMetrics.OutputTokenDetails(audio_tokens=audio_out))


# ---- 1. Denk-Tokens --------------------------------------------------------

def test_llm_thinking_tokens_are_billed_as_output():
    # 1000 Prompt, 100 sichtbare Antwort, 500 Denk-Tokens -> total 1600
    m = _llm(1000, 100, 1600)
    expected = (1000 * 0.30 + 600 * 2.50) / 1e6
    assert live.metric_cost_usd(m) == pytest.approx(expected)
    assert live.metric_cost_usd(m) > live.metric_cost_usd(_llm(1000, 100, 0))   # höher als vorher
    assert live.metric_basis(m) == {"llm_in_tokens": 1000, "llm_out_tokens": 600}


def test_llm_without_total_keeps_old_behaviour():
    assert live.metric_cost_usd(_llm(1000, 100, 0)) == pytest.approx((1000 * 0.30 + 100 * 2.50) / 1e6)
    bare = type("LLMMetrics", (), {"prompt_tokens": 1000, "completion_tokens": 100})()  # kein total
    assert live.metric_cost_usd(bare) == pytest.approx((1000 * 0.30 + 100 * 2.50) / 1e6)
    assert live.metric_basis(bare)["llm_out_tokens"] == 100


def test_llm_total_equal_or_below_parts_adds_nothing():
    assert live.llm_out_tokens(_llm(1000, 100, 1100)) == 100   # ohne Denken
    assert live.llm_out_tokens(_llm(1000, 100, 900)) == 100    # nie negativ


def test_live_thinking_tokens_are_billed_as_text_output():
    m = _rt(audio_in=1000, audio_out=500, total=1800)          # 300 Denk-Tokens
    expected = (1000 * 3.00 + 500 * 12.00 + 300 * 4.50) / 1e6
    assert live.live_cost_usd(m) == pytest.approx(expected)
    assert live.live_cost_usd(m) > live.live_cost_usd(_rt(1000, 500, 0))
    b = live.metric_basis(m)
    assert b == {"rt_audio_in_tokens": 1000, "rt_audio_out_tokens": 500,
                 "rt_text_in_tokens": 0, "rt_text_out_tokens": 300}


def test_live_without_total_keeps_old_behaviour():
    assert live.live_cost_usd(_rt(1000, 500, 0)) == pytest.approx((1000 * 3.00 + 500 * 12.00) / 1e6)
    assert live.metric_basis(_rt(1000, 500, 0))["rt_text_out_tokens"] == 0


def test_meter_basis_still_recomputes_sum_with_thinking():
    meter = live.CostMeter("pipeline")
    meter.add(_llm(2000, 100, 2900))
    p = meter.payload()
    b = p["basis"]
    assert b == {"llm_in_tokens": 2000, "llm_out_tokens": 900}
    assert p["usd"] == pytest.approx(b["llm_in_tokens"] * live.PRICE_LLM_IN
                                     + b["llm_out_tokens"] * live.PRICE_LLM_OUT, abs=1e-5)


# ---- 2. Zusammenfasser im Kostenpfad + 3. secs ------------------------------

def test_gemini_summarizer_exposes_its_llm(monkeypatch):
    import livekit.plugins.google as g

    from agent import history

    made = []

    class _FakeLLM:
        def __init__(self, **kw):
            made.append(kw)

    monkeypatch.setattr(g, "LLM", _FakeLLM)
    run = history.gemini_summarizer()
    assert isinstance(run.llm, _FakeLLM)
    # eigenes Modell (Auto-Compact 23.10.): gemini-3.5-flash-lite, kleinstes Denk-Level
    assert made[0]["model"] == "gemini-3.5-flash-lite"
    assert made[0]["thinking_config"] == {"thinking_level": "minimal"}
    history.gemini_summarizer("gemini-2.5-flash")
    assert made[1]["thinking_config"] == {"thinking_budget": 0}


def _run_with_summarizer(monkeypatch, *, session_metrics=(), summary_metrics=(), clock=None):
    """entrypoint (Normal) mit Fake-Zusammenfasser; liefert cost-Payloads."""
    import agent.history as history
    import agent.worker as w

    monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
    monkeypatch.setenv("VOICEHOOK_STT_GATE", "0")
    monkeypatch.setenv("VOICEHOOK_DELTA_SUMMARY", "1")
    sum_llm = _Emitter()

    async def _summ(_p: str) -> str:
        return ""

    _summ.llm = sum_llm  # type: ignore[attr-defined]
    monkeypatch.setattr(history, "gemini_summarizer", lambda *a, **k: _summ)
    if clock is not None:
        fake_time = SimpleNamespace(**{k: getattr(_time, k) for k in dir(_time) if not k.startswith("_")})
        fake_time.monotonic = lambda: clock[0]
        monkeypatch.setattr(w, "time", fake_time)
    session = _Emitter()
    session.start = AsyncMock()
    session.aclose = AsyncMock()
    monkeypatch.setattr(w, "build_session", lambda **_: session)
    room = _Emitter()
    room.name = "r1"
    room.remote_participants = {}
    room.local_participant = SimpleNamespace(identity="voice-ai", publish_data=AsyncMock())
    ctx = SimpleNamespace(connect=AsyncMock(), room=room, job=SimpleNamespace(id="j1"),
                          shutdown=MagicMock(), delete_room=AsyncMock())

    async def _go():
        await w.entrypoint(ctx)
        if clock is not None:
            clock[0] += 90.4
        for m in session_metrics:
            session.emit("metrics_collected", SimpleNamespace(metrics=m))
            await asyncio.sleep(0)
        for m in summary_metrics:
            sum_llm.emit("metrics_collected", m)   # LLM.emit liefert die Metrik direkt
            await asyncio.sleep(0)
        for _ in range(5):
            await asyncio.sleep(0)

    asyncio.run(_go())
    return [json.loads(c.kwargs["payload"]) for c in room.local_participant.publish_data.call_args_list
            if c.kwargs.get("topic") == "cost"]


def test_summarizer_usage_lands_in_meter_and_cost_payload(monkeypatch):
    freetier.register_room("r1", "normal", [], exempt=True)
    sent = _run_with_summarizer(monkeypatch, summary_metrics=[_llm(4000, 200, 4200)])
    usd = (4000 * 0.30 + 200 * 2.50) / 1e6
    assert len(sent) == 1
    assert sent[0]["usd"] == round(usd, 5)
    assert sent[0]["basis"] == {"llm_in_tokens": 4000, "llm_out_tokens": 200}
    assert sent[0]["eur"] == round(pricing.charge_ueur(usd, "normal") / 1e6, 4)


def test_summarizer_usage_charged_to_same_wallet(monkeypatch):
    acc = paid_account(1000, session_id="cs_summ")[0]
    db.bind_room("r1", acc, "normal")
    _run_with_summarizer(monkeypatch, summary_metrics=[_llm(4000, 200, 4200)])
    usd = (4000 * 0.30 + 200 * 2.50) / 1e6
    assert db.balance_ueur(acc) == 10_000_000 - pricing.charge_ueur(usd, "normal")


def test_cost_payload_carries_secs_since_job_start(monkeypatch):
    freetier.register_room("r1", "normal", [], exempt=True)
    clock = [1000.0]
    stt = type("STTMetrics", (), {"audio_duration": 60.0})()
    sent = _run_with_summarizer(monkeypatch, session_metrics=[stt], clock=clock)
    assert len(sent) == 1 and sent[0]["secs"] == 90


# ---- Kosten-Hebel 2c: gecachte Tokens (22.10.2026) --------------------------

def _cached(prompt: int, cached: int, completion: int) -> LLMMetrics:
    return LLMMetrics(label="g", request_id="r", timestamp=0.0, duration=1.0, ttft=0.1,
                      cancelled=False, completion_tokens=completion, prompt_tokens=prompt,
                      prompt_cached_tokens=cached, total_tokens=prompt + completion, tokens_per_second=0.0)


def test_cached_tokens_full_price_by_default(monkeypatch):
    """Rabatt fürs implizite Caching ist für gemini-2.5-flash nicht belegt: Default voller Preis."""
    monkeypatch.delenv("VOICEHOOK_LLM_CACHE_DISCOUNT", raising=False)
    m = _cached(10_000, 8_500, 100)
    assert live.metric_cost_usd(m) == pytest.approx((10_000 * 0.30 + 100 * 2.50) / 1e6)
    assert live.cached_in_tokens(m) == 8_500                       # gemessen wird trotzdem


def test_cached_tokens_cache_price_when_switched_on(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_LLM_CACHE_DISCOUNT", "1")
    m = _cached(10_000, 8_500, 100)
    assert live.metric_cost_usd(m) == pytest.approx((1_500 * 0.30 + 8_500 * 0.03 + 100 * 2.50) / 1e6)
    # Positivkontrolle: ohne gecachte Tokens unverändert
    assert live.metric_cost_usd(_cached(10_000, 0, 100)) == pytest.approx((10_000 * 0.30 + 100 * 2.50) / 1e6)
