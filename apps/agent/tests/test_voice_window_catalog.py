"""Stimmen-Fenster (Inhaber-Entscheidung #22): /api/voices liefert Gruppen je Anbieter mit Preis je
Minute (voiceprices.py). Alle Preise sind Endkundenpreise in Euro-Cent brutto, gerechnet wie die
Abrechnung (billing/pricing: USD x 0,8924 x Faktor 3 x 1,19), Produktentscheidung 28.10."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from agent import selfhost_tts, voiceprices
from agent.server import app

ENVS = (selfhost_tts.ENV_URL, selfhost_tts.ENV_KEY, "VOICEHOOK_PRICE_FACTOR_NORMAL",
        voiceprices.ENV_QWEN_USD_H, "VOICEHOOK_RUNPOD_API_KEY",
        *(voiceprices.ENV_OVERRIDE + p.upper() for p in voiceprices.PROVIDERS))


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for e in ENVS:
        monkeypatch.delenv(e, raising=False)


def _get() -> dict:
    return TestClient(app).get("/api/voices").json()


def test_nur_google_ohne_eigene_server() -> None:
    j = _get()
    assert [g["id"] for g in j["groups"]] == ["google"]
    g = j["groups"][0]
    assert g["price_ct_min"] == 8.0 and len(g["voices"]) == 26   # 0,0252 $ x 0,8924 x 3 x 1,19 and g["voices"][0]["voice"] == "Charon"
    assert {v["gender"] for v in g["voices"]} == {"m", "f"} and j["default"] == {"de": "Charon", "en": "Charon"}


def test_alle_gruppen_reihenfolge_und_preis_mit_aufschlag(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv(selfhost_tts.ENV_URL, "http://q")
    monkeypatch.setenv(selfhost_tts.ENV_KEY, "q")
    j = _get()
    assert [g["id"] for g in j["groups"]] == ["google", "qwen"]
    q = j["groups"][1]
    assert q["self_hosted"] and len(q["voices"]) == len(selfhost_tts.VOICES)
    assert q["price_ct_min"] is None   # Qwen ohne Stundenpreis: keiner
    monkeypatch.setenv(voiceprices.ENV_QWEN_USD_H, "0.69")
    q = _get()["groups"][1]
    assert q["price_ct_min"] == 3.7   # 0,69 $/h / 60 x 0,8924 x 3 x 1,19
    assert q["price_ct_min"] < _get()["groups"][0]["price_ct_min"]   # eigene Stimme billiger als Google
    monkeypatch.setenv("VOICEHOOK_PRICE_FACTOR_NORMAL", "1")   # Positivkontrolle: Faktor der Abrechnung wirkt
    assert _get()["groups"][1]["price_ct_min"] == 1.2   # 0,69 / 60 x 0,8924 x 1 x 1,19


def test_override_und_kaputte_werte(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv(voiceprices.ENV_OVERRIDE + "GOOGLE", "3")
    assert voiceprices.ct_per_min("google") == 3.0
    monkeypatch.setenv(voiceprices.ENV_OVERRIDE + "GOOGLE", "quatsch")
    assert voiceprices.ct_per_min("google") is None
    monkeypatch.setenv("VOICEHOOK_PRICE_FACTOR_NORMAL", "-2")   # kaputt: Standard 3
    monkeypatch.setenv(voiceprices.ENV_QWEN_USD_H, "1.2")
    assert voiceprices.ct_per_min("qwen") == 6.4
