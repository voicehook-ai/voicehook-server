"""Produktentscheidung 28.10.: die Stimmenwahl des Menschen gilt für ALLE Sprecher im Call (Delta + Agenten).
Ohne VOICEHOOK_OPERATOR_OWN_VOICES sprechen Agenten über Deltas Session-TTS."""

from __future__ import annotations

import pytest

from agent import opvoice
from agent import solo as solo_mode


class _TTS:
    def __init__(self, voice: str) -> None:
        self.voice = voice


@pytest.mark.parametrize("solo", [True, False])
def test_agenten_sprechen_mit_der_stimme_des_calls(monkeypatch, solo):
    monkeypatch.delenv(opvoice.ENV_OWN_VOICES, raising=False)
    monkeypatch.setattr(solo_mode, "is_solo", lambda: solo)
    v = opvoice.OperatorVoices(tts_factory=_TTS, warm=False, delta="de-DE-Chirp3-HD-Charon")
    session_tts = _TTS("de-DE-Selfhost-aiden")
    v.default_tts = session_tts
    v.sync({"router-1": "Charon", "dev-2": None})
    assert v.tts_for("router-1") is session_tts   # Wunsch --voice des Agenten zählt nicht
    assert v.tts_for("dev-2") is session_tts
    assert v.voice_for("dev-2") is not None        # Vergabe bleibt (Anrede, Rejoin)


def test_schalter_holt_eigene_stimmen_zurueck(monkeypatch):
    monkeypatch.setenv(opvoice.ENV_OWN_VOICES, "1")
    monkeypatch.setattr(solo_mode, "is_solo", lambda: False)
    v = opvoice.OperatorVoices(tts_factory=_TTS, warm=False, delta="de-DE-Chirp3-HD-Charon")
    v.default_tts = _TTS("x")
    v.sync({"router-1": None})
    assert v.tts_for("router-1").voice == "de-DE-Chirp3-HD-Leda"


def test_solo_lead_wunsch_ueberschreibt_nicht_deltas_stimme(monkeypatch):
    monkeypatch.delenv(opvoice.ENV_OWN_VOICES, raising=False)
    own = "de-DE-Selfhost-eric"
    assert solo_mode.call_voice("de-DE-Chirp3-HD-Charon", None, own) == own
    assert solo_mode.call_voice("de-DE-Chirp3-HD-Charon", None, own, pick="de-DE-Chirp3-HD-Kore") == "de-DE-Chirp3-HD-Kore"
    monkeypatch.setenv(opvoice.ENV_OWN_VOICES, "1")
    assert solo_mode.call_voice("de-DE-Chirp3-HD-Charon", None, own) == "de-DE-Chirp3-HD-Charon"
