"""VOICEHOOK_DISPATCH_AGENT: Abnahme-Instanz dispatcht einen eigenen Worker (Karte XXXXXXXX)."""

from __future__ import annotations

import pathlib
import re

from agent import redispatch

AGENT_DIR = pathlib.Path(__file__).resolve().parents[1]


def test_default_is_voice_ai(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_DISPATCH_AGENT", raising=False)
    assert redispatch.agent_for_mode("normal", "voice-ai-live") == "voice-ai"
    assert redispatch.agent_for_mode("live", "voice-ai-live") == "voice-ai-live"


def test_env_overrides_normal_agent_only(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_DISPATCH_AGENT", "voice-ai-abnahme")
    assert redispatch.agent_for_mode("normal", "voice-ai-live") == "voice-ai-abnahme"
    assert redispatch.agent_for_mode("live", "voice-ai-live") == "voice-ai-live"


def test_no_hardcoded_dispatch_name_left():
    # Jeder feste "voice-ai" auf der HTTP-Seite würde die Abnahme-Instanz am Abnahme-Worker
    # vorbei an den Prod-Worker dispatchen. Erlaubt: nur der Standardwert der Env.
    for name in ("server.py", "redispatch.py", "handover.py", "tokens.py"):
        src = (AGENT_DIR / name).read_text(encoding="utf-8")
        hits = [m.start() for m in re.finditer(r'"voice-ai"', src)]
        allowed = len(re.findall(r'os\.environ\.get\("VOICEHOOK_DISPATCH_AGENT", "voice-ai"\)', src))
        assert len(hits) == allowed, f"{name}: fester \"voice-ai\" ausserhalb der Env"
