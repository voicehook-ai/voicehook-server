"""Deepgram smart_format an (Live 27.10.2026 drift-swift-ivory-9B93: "a einhundert Chip")."""
from __future__ import annotations

from agent import voice


def test_build_stt_smart_format_default_on(monkeypatch):
    monkeypatch.setenv("DEEPGRAM_API_KEY", "x")
    monkeypatch.delenv("VOICEHOOK_STT_SMART_FORMAT", raising=False)
    assert voice.build_stt()._opts.smart_format is True


def test_build_stt_smart_format_off_switch(monkeypatch):   # Positivkontrolle: Schalter wirkt
    monkeypatch.setenv("DEEPGRAM_API_KEY", "x")
    monkeypatch.setenv("VOICEHOOK_STT_SMART_FORMAT", "0")
    assert voice.build_stt()._opts.smart_format is False
