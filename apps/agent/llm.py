"""LLM factory — Gemini (Default 2.5 Flash, per VOICEHOOK_LLM_MODEL umstellbar).

Single provider, no fallback chain (every fallback path is a silent failure
mode — see voicehook-v3 demo-agent post-mortem, PLAN-v4.md inventory).

Denk-Budget (Produktentscheidung 02.10.2026): gemini-2.5-flash denkt ohne thinking_config bei
jeder Antwort mit. Gemessen 02.10. mit echtem Call (Delta-Prompt, 3 typische Fragen):
ohne Konfiguration 247 bis 326 Denk-Tokens und 1,95 s Median, mit thinking_budget=0
0 Denk-Tokens und 0,57 s. Default war deshalb 0.
Seit fix/delta-core-rule3 (02.10.): Default 128. -1 (dynamisch) dachte 880 bis 1380 Tokens,
4,4 bis 6,7 s; im Prod-Call brach das nächste Nutzer-Fragment jede Generierung ab, Delta
blieb stumm. Repro (je 100 Läufe, Fix): 0 = 0,48 s Median, aber 14/30 nur "Moment" bei
vollem Status; 128 = 0,98 s, 1/30, Status 6/6 vollständig vorgelesen; 256 = 1,32 s, 0/30.
Per VOICEHOOK_LLM_THINKING_BUDGET überschreibbar (0 = aus, -1 = dynamisch, leer/"off" =
Modell-Default). Der Verlaufs-Zusammenfasser (history.py) denkt weiter nicht.

Modellfamilien (23.10.2026, Abrechnung über das eigene Google-Projekt voicehook-ai): mit dem neuen
Schlüssel liefern gemini-2.5-flash und -flash-lite 404 "no longer available to new users", die
Gemini-3-Modelle antworten. Gemini 3 denkt mit thinking_level statt thinking_budget (Doku
https://ai.google.dev/gemini-api/docs/thinking und /gemini-3, live geprüft 23.10.): beide Felder
zusammen sind ein 400. Das livekit-Google-Plugin ersetzt ein thinking_budget bei Gemini-3-Modellen
still durch "minimal"; gemini-3.8-flash kennt aber nur low/medium/high und antwortet auf minimal
mit 400 (gemessen 23.10.). Deshalb bekommt jedes Gemini-3-Modell hier immer ein gültiges Level:
VOICEHOOK_LLM_THINKING_LEVEL oder das kleinste, das das Modell kennt (schnellstes; ohne Level
denkt 3.8-flash "medium": 187 bis 2124 Denk-Tokens, 3 bis 16 s bis zum ersten Token).
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from livekit.plugins.google import LLM as GoogleLLM

DEFAULT_MODEL = "gemini-2.5-flash"
DEFAULT_THINKING_BUDGET = 128  # kleinstes Budget mit sauberer Regeltreue
THINKING_LEVELS = ("minimal", "low", "medium", "high")


def is_gemini3(model: str | None) -> bool:
    """Gemini-3-Familie (3, 3.5, 3.8, ...): Denken über thinking_level."""
    return "gemini-3" in (model or "").lower()


def lowest_thinking_level(model: str | None) -> str:
    """Kleinstes Level des Modells (Tabelle der Thinking-Doku, 23.10.2026): Flash-Lite und die
    älteren Flash-Modelle kennen "minimal", gemini-3.8-flash und Pro erst "low"."""
    m = (model or "").lower()
    if "lite" in m:
        return "minimal"
    if "pro" in m or m.startswith("gemini-3.8-flash"):
        return "low"
    return "minimal"


def thinking_level(model: str | None) -> str:
    """VOICEHOOK_LLM_THINKING_LEVEL (minimal/low/medium/high), sonst/ungültig das kleinste Level.
    "minimal" bei einem Modell ohne minimal wird zum kleinsten gültigen (sonst 400)."""
    raw = (os.environ.get("VOICEHOOK_LLM_THINKING_LEVEL") or "").strip().lower()
    lowest = lowest_thinking_level(model)
    if raw not in THINKING_LEVELS or (raw == "minimal" and lowest != "minimal"):
        return lowest
    return raw


def thinking_off_kwargs(model: str | None) -> dict:
    """So wenig Denken wie das Modell zulässt (Zusammenfasser, Fragen-Check): Gemini 2.5
    thinking_budget=0, Gemini 3 das kleinste Level (abschalten lässt es sich dort nicht)."""
    if is_gemini3(model):
        return {"thinking_config": {"thinking_level": lowest_thinking_level(model)}}
    return {"thinking_config": {"thinking_budget": 0}}


def model_name() -> str:
    """Delta-Modell: VOICEHOOK_LLM_MODEL, sonst DEFAULT_MODEL."""
    return (os.environ.get("VOICEHOOK_LLM_MODEL") or DEFAULT_MODEL).strip()


def thinking_budget() -> int | None:
    """VOICEHOOK_LLM_THINKING_BUDGET: Zahl -> Budget, leer/"off" -> None (Modell-Default)."""
    raw = os.environ.get("VOICEHOOK_LLM_THINKING_BUDGET")
    if raw is None:
        return DEFAULT_THINKING_BUDGET
    raw = raw.strip().lower()
    if raw in ("", "off", "default", "none"):
        return None
    try:
        return int(raw)
    except ValueError:
        return DEFAULT_THINKING_BUDGET


def thinking_kwargs(model: str | None = None) -> dict:
    if is_gemini3(model):
        return {"thinking_config": {"thinking_level": thinking_level(model)}}
    budget = thinking_budget()
    return {} if budget is None else {"thinking_config": {"thinking_budget": budget}}


def build_llm(*, model: str | None = None) -> GoogleLLM:
    """Delta-LLM (Default Gemini 2.5 Flash). Requires GOOGLE_API_KEY in the env."""
    from livekit.plugins.google import LLM

    name = model or model_name()
    return LLM(model=name, **thinking_kwargs(name))
