"""Gemini-Modelle per Env (23.10.2026): Delta- und Fragen-Check-Modell umstellbar, Denken je
Modellfamilie (2.5: thinking_budget, 3: thinking_level), Preis je Modell in der Kostenrechnung.
Defaults bleiben gemini-2.5-flash / -flash-lite: der Merge allein ändert nichts."""

from __future__ import annotations

import pytest
from livekit.agents.metrics import LLMMetrics
from livekit.agents.metrics.base import Metadata

from agent import history, live, llm
from agent import question_check as qc


async def _sent_thinking(g) -> dict:
    """thinking_config, das das Plugin wirklich an generate_content schicken würde: echter
    LLM.chat()-Pfad (inkl. Plugin-Mapping), Stream sofort geschlossen, kein Netz."""
    from livekit.agents import llm as lk_llm

    stream = g.chat(chat_ctx=lk_llm.ChatContext.empty())
    try:
        cfg = stream._extra_kwargs.get("thinking_config")
    finally:
        await stream.aclose()
    if cfg is None:
        return {}
    if isinstance(cfg, dict):
        return {k: v for k, v in cfg.items() if v is not None}
    out = {k: v for k, v in cfg.model_dump().items() if v is not None}
    if "thinking_level" in out:
        out["thinking_level"] = str(getattr(out["thinking_level"], "value", out["thinking_level"])).lower()
    return out


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for k in ("VOICEHOOK_LLM_MODEL", "VOICEHOOK_LLM_THINKING_LEVEL", "VOICEHOOK_LLM_THINKING_BUDGET",
              "VOICEHOOK_QC_MODEL", "VOICEHOOK_QCHECK_MODEL", "VOICEHOOK_LLM_CACHE_DISCOUNT"):
        monkeypatch.delenv(k, raising=False)


# ---- Defaults unverändert -------------------------------------------------------------------
async def test_defaults_unchanged():
    g = llm.build_llm()
    assert g._opts.model == "gemini-2.5-flash"
    assert await _sent_thinking(g) == {"thinking_budget": 128}
    assert qc.model_name() == "gemini-2.5-flash-lite"
    c = qc.gemini_classifier()
    assert c.llm._opts.model == "gemini-2.5-flash-lite"
    assert await _sent_thinking(c.llm) == {"thinking_budget": 0}
    assert c.llm._opts.max_output_tokens == 4


# ---- Delta-Modell ---------------------------------------------------------------------------
async def test_gemini38_flash_gets_valid_level_not_minimal(monkeypatch):
    """Ohne Fix machte das Plugin aus thinking_budget=128 "minimal" -> 400 bei 3.8-flash."""
    monkeypatch.setenv("VOICEHOOK_LLM_MODEL", "gemini-3.8-flash")
    g = llm.build_llm()
    assert g._opts.model == "gemini-3.8-flash"
    assert await _sent_thinking(g) == {"thinking_level": "low"}
    assert "thinking_budget" not in g._opts.thinking_config   # nie beide (400)


async def test_gemini35_lite_minimal(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_LLM_MODEL", "gemini-3.5-flash-lite")
    assert await _sent_thinking(llm.build_llm()) == {"thinking_level": "minimal"}


async def test_thinking_level_env(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_LLM_MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("VOICEHOOK_LLM_THINKING_LEVEL", "medium")
    assert await _sent_thinking(llm.build_llm()) == {"thinking_level": "medium"}
    monkeypatch.setenv("VOICEHOOK_LLM_THINKING_LEVEL", "minimal")    # gibt es bei 3.8-flash nicht
    assert await _sent_thinking(llm.build_llm()) == {"thinking_level": "low"}
    monkeypatch.setenv("VOICEHOOK_LLM_THINKING_LEVEL", "quatsch")
    assert await _sent_thinking(llm.build_llm()) == {"thinking_level": "low"}


async def test_budget_env_still_rules_gemini25(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_LLM_THINKING_BUDGET", "256")
    monkeypatch.setenv("VOICEHOOK_LLM_THINKING_LEVEL", "high")         # gilt nur für Gemini 3
    assert await _sent_thinking(llm.build_llm()) == {"thinking_budget": 256}


@pytest.mark.parametrize("model,lowest", [
    ("gemini-3.8-flash", "low"), ("gemini-3.5-flash-lite", "minimal"), ("gemini-3.6-flash", "minimal"),
    ("gemini-3.1-pro-preview", "low"), ("gemini-3-flash-preview", "minimal")])
def test_lowest_level_table(model, lowest):
    assert llm.lowest_thinking_level(model) == lowest


async def test_summarizer_own_model_not_delta(monkeypatch):
    # Auto-Compact (#675): eigenes Verdichter-Modell, Deltas Modell ändert es nicht
    s = history.gemini_summarizer()
    assert s.llm._opts.model == history.SUMMARY_MODEL
    assert await _sent_thinking(s.llm) == {"thinking_level": "minimal"}
    monkeypatch.setenv("VOICEHOOK_LLM_MODEL", "gemini-3.8-flash")
    assert history.gemini_summarizer().llm._opts.model == history.SUMMARY_MODEL
    monkeypatch.setenv("VOICEHOOK_SUMMARY_MODEL", "gemini-3.8-flash")
    s = history.gemini_summarizer()
    assert s.llm._opts.model == "gemini-3.8-flash"
    assert await _sent_thinking(s.llm) == {"thinking_level": "low"}


# ---- Fragen-Check ---------------------------------------------------------------------------
async def test_qc_model_env(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_QCHECK_MODEL", "gemini-3.1-flash-lite")
    assert qc.model_name() == "gemini-3.1-flash-lite"              # alter Name gilt weiter
    monkeypatch.setenv("VOICEHOOK_QC_MODEL", "gemini-3.5-flash-lite")
    assert qc.model_name() == "gemini-3.5-flash-lite"              # neuer Name hat Vorrang
    c = qc.gemini_classifier()
    assert c.llm._opts.model == "gemini-3.5-flash-lite"
    assert await _sent_thinking(c.llm) == {"thinking_level": "minimal"}
    assert c.llm._opts.max_output_tokens == 16                     # 4 gab leeren Text (gemessen)


# ---- Kostenrechnung -------------------------------------------------------------------------
def _m(model: str | None, prompt: int = 10_000, out: int = 100, cached: int = 0) -> LLMMetrics:
    return LLMMetrics(label="g", request_id="r", timestamp=0.0, duration=1.0, ttft=0.1, cancelled=False,
                      completion_tokens=out, prompt_tokens=prompt, prompt_cached_tokens=cached,
                      total_tokens=prompt + out, tokens_per_second=0.0,
                      metadata=Metadata(model_name=model, model_provider="google") if model else None)


def test_price_per_model(monkeypatch):
    monkeypatch.setattr(live, "_today", lambda: "2026-10-23")
    assert live.metric_cost_usd(_m("gemini-2.5-flash")) == pytest.approx((10_000 * 0.30 + 100 * 2.50) / 1e6)
    assert live.metric_cost_usd(_m("gemini-2.5-flash-lite")) == pytest.approx((10_000 * 0.10 + 100 * 0.40) / 1e6)
    assert live.metric_cost_usd(_m("gemini-3.5-flash-lite")) == pytest.approx((10_000 * 0.30 + 100 * 2.50) / 1e6)
    assert live.metric_cost_usd(_m("gemini-3.8-flash")) == pytest.approx((10_000 * 0.75 + 100 * 3.75) / 1e6)


def test_price_38_flash_doubles_2027():
    assert live.llm_prices("gemini-3.8-flash", "2026-12-31") == pytest.approx((0.75e-6, 3.75e-6, 0.075e-6))
    assert live.llm_prices("gemini-3.8-flash", "2027-01-01") == pytest.approx((1.50e-6, 7.50e-6, 0.15e-6))


def test_price_36_flash_is_listed_and_doubles_2027():
    """Prod-Delta seit 23.10.2026; ohne Eintrag liefe es nur zufällig über den Teuerst-Fallback."""
    assert "gemini-3.6-flash" in live.LLM_PRICES
    assert live.llm_prices("gemini-3.6-flash", "2026-12-31") == pytest.approx((0.75e-6, 3.75e-6, 0.075e-6))
    assert live.llm_prices("gemini-3.6-flash", "2027-01-01") == pytest.approx((1.50e-6, 7.50e-6, 0.15e-6))
    assert live.llm_prices("models/gemini-3.6-flash", "2026-12-31") == live.llm_prices("gemini-3.6-flash", "2026-12-31")


def test_price_without_metadata_uses_configured_model(monkeypatch):
    monkeypatch.setattr(live, "_today", lambda: "2026-10-23")
    assert live.metric_cost_usd(_m(None)) == pytest.approx((10_000 * 0.30 + 100 * 2.50) / 1e6)   # Default
    monkeypatch.setenv("VOICEHOOK_LLM_MODEL", "gemini-3.8-flash")
    assert live.metric_cost_usd(_m(None)) == pytest.approx((10_000 * 0.75 + 100 * 3.75) / 1e6)


def test_unknown_model_is_priced_conservatively(monkeypatch):
    monkeypatch.setattr(live, "_today", lambda: "2026-10-23")
    assert live.llm_prices("gemini-9-ultra") == live.llm_prices("gemini-3.8-flash")
    assert live.llm_prices("gemini-2.5-flash-lite") != live.llm_prices("gemini-2.5-flash")  # Präfix-Kontrolle


def test_cache_price_per_model(monkeypatch):
    monkeypatch.setattr(live, "_today", lambda: "2026-10-23")
    monkeypatch.setenv("VOICEHOOK_LLM_CACHE_DISCOUNT", "1")
    m = _m("gemini-3.8-flash", cached=8_000)
    assert live.metric_cost_usd(m) == pytest.approx((2_000 * 0.75 + 8_000 * 0.075 + 100 * 3.75) / 1e6)
