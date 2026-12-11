"""Preis je Minute für die Stimmen-Ansicht (Inhaber-Entscheidung #22, 28.10.2026: "Preis aus
Konfiguration"; Produktentscheidung 28.10.: alle Preise gleich gerechnet, Endkundenpreis). Angezeigt wird der
Endkundenpreis in Euro-Cent brutto, mit derselben Formel wie die Abrechnung
(billing/pricing.charge: Anbieterkosten USD x USD_EUR x Faktor Normal x (1 + MwSt)).

Anbieterkosten je Minute (USD):
- google: Chirp3-HD-Preis je Zeichen (live.PRICE_TTS_PER_CHAR) x Sprechtempo
  (relay.SAY_CHARS_PER_S) x 60, also je Minute, in der Delta spricht.
- qwen: GPU-Stundenpreis (VOICEHOOK_SELFHOST_TTS_COST_USD_PER_H, selfhost_cost.py) / 60, je
  Minute, in der die Karte für den Call läuft (Produktentscheidung 28.10.).

Endkundenpreis direkt überschreibbar: VOICEHOOK_VOICE_PRICE_CT_MIN_<ANBIETER> (Euro-Cent brutto,
z. B. ..._GOOGLE=8). Kaputt oder <= 0: kein Preis (die Seite zeigt dann keinen).
"""

from __future__ import annotations

import os

ENV_OVERRIDE = "VOICEHOOK_VOICE_PRICE_CT_MIN_"
ENV_QWEN_USD_H = "VOICEHOOK_SELFHOST_TTS_COST_USD_PER_H"
PROVIDERS = ("google", "qwen")


def _num(raw: str | None) -> float | None:
    try:
        v = float((raw or "").strip())
    except ValueError:
        return None
    return v if v > 0 else None


def usd_per_min(provider: str) -> float | None:
    """Anbieterkosten je Minute in USD, None = unbekannt."""
    if provider == "google":
        from .live import PRICE_TTS_PER_CHAR
        from .relay import SAY_CHARS_PER_S

        return PRICE_TTS_PER_CHAR * SAY_CHARS_PER_S * 60
    usd_h = _num(os.environ.get(ENV_QWEN_USD_H))
    return usd_h / 60 if usd_h is not None else None


def ct_per_min(provider: str) -> float | None:
    """Endkundenpreis je Minute in Euro-Cent brutto (wie billing/pricing.charge_ueur), None =
    unbekannt."""
    raw = os.environ.get(ENV_OVERRIDE + provider.upper())
    if raw is not None and raw.strip():
        v = _num(raw)
    else:
        from .billing import pricing

        usd = usd_per_min(provider)
        v = usd * pricing.usd_eur() * pricing.factor("normal") * (1 + pricing.vat_rate()) * 100 if usd else None
    return round(v + 1e-9, 1) if v is not None else None   # 3,45 -> 3,5 (kaufmännisch)
