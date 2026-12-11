"""Operator-Selbstauskunft (06.10.): "Claude" bei fremdem Modell wird umbenannt, nicht
abgelehnt; Wunschstimme `voice` -> vh.voice (normalisiert, ungültig still weg).
Gilt für GET /api/token?invite=1 und POST /api/bridge/join (gleicher Pfad)."""

from __future__ import annotations

import pytest

from agent import server as srv
from agent.server import operator_display_name


@pytest.mark.parametrize("name,model,want", [
    ("Claude", "deepseek-v3", "DeepSeek"),
    ("Claude", "DeepSeek-Chat", "DeepSeek"),
    ("Claude", "deepseek/deepseek-v3.1", "DeepSeek"),
    ("Claude Code", "gpt-5", "GPT"),
    ("claude", "o3-mini", "GPT"),
    ("Claude", "gemini-3.8-pro", "Gemini"),
    ("Claude", "llama-4", "Llama"),
    ("Claude", "mixtral-8x7b", "Mistral"),
    ("Claude", "qwen3-coder", "Qwen"),
    ("Claude", "grok-4", "Grok"),
    ("Claude", "kimi-k2", "Kimi"),
    # bleibt
    ("Claude", "opus-5-5", "Claude"),
    ("Claude", "claude-opus-5-5", "Claude"),
    ("Claude", "", "Claude"),
    ("Claude", "unbekannt", "Claude"),
    ("DeepSeek", "deepseek-v3", "DeepSeek"),
    ("Hermes", "gpt-5", "Hermes"),
    ("", "deepseek-v3", ""),
])
def test_operator_display_name(name, model, want):
    assert operator_display_name(name, model) == want


@pytest.fixture
def minted(monkeypatch):
    seen: dict = {}
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s" * 32)
    for fn in ("_operator_invite_gate", "_require_active_room", "_require_human_for_operator",
               "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)

    def _mint(**kw):
        seen.update(kw)
        return "tok"
    monkeypatch.setattr(srv, "mint_livekit_token", _mint)
    return seen


def _get(**kw):
    return srv.issue_token_get(room="r1", identity="op-1", invite="1", **kw)


def test_token_renames_claude_on_foreign_model(minted):
    _get(name="Claude", model="deepseek-v3")
    assert minted["name"] == "DeepSeek"
    assert minted["attributes"]["vh.name"] == "DeepSeek"
    assert minted["attributes"]["vh.model"] == "deepseek-v3"


def test_token_keeps_claude_on_claude_model(minted):
    _get(name="Claude", model="opus-5-5")
    assert minted["attributes"]["vh.name"] == "Claude"


@pytest.mark.parametrize("voice,want", [
    ("Puck", "de-DE-Chirp3-HD-Puck"),
    ("puck", "de-DE-Chirp3-HD-Puck"),
    ("de-DE-Chirp3-HD-Kore", "de-DE-Chirp3-HD-Kore"),
])
def test_token_voice_attribute(minted, voice, want, monkeypatch):
    monkeypatch.delenv("VOICEHOOK_TTS_VOICE", raising=False)
    _get(name="Claude", model="opus-5-5", voice=voice)
    assert minted["attributes"]["vh.voice"] == want


@pytest.mark.parametrize("voice", ["", "Hans", "en-US-Chirp3-HD-Puck", "x" * 300])
def test_token_invalid_voice_omitted(minted, voice, monkeypatch):
    monkeypatch.delenv("VOICEHOOK_TTS_VOICE", raising=False)
    _get(name="Claude", model="opus-5-5", voice=voice)
    assert "vh.voice" not in minted["attributes"]


def test_bridge_join_passes_voice_and_name(monkeypatch):
    """Bridge-Join ruft denselben Token-Pfad mit voice auf."""
    import inspect

    from agent import bridge_routes

    src = inspect.getsource(bridge_routes.join_session)  # REST und MCP (bridge_join ruft es)
    assert "voice=req.voice" in src
    assert "voice" in bridge_routes.JoinRequest.model_fields
