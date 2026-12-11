"""Delta wartet nie im eigenen Sprech-Slot auf eine Operator-say (Live 27.10.2026,
drift-swift-ivory-9B93, seq 49/58/63: Delta in "thinking" wartete 12 s auf die say, die say stand
in livekit hinter Deltas Ausgabe, der Start-Wächter verwarf sie als no_audio)."""
from __future__ import annotations

import time
from types import SimpleNamespace

from agent import relay as rl
from agent.relay import RelayAgent


async def _chunks(*parts):
    for p in parts:
        yield p


def _agent(monkeypatch, current):  # noqa: ANN001
    agent = RelayAgent(instructions="x", speakers=None)
    agent.operator_active = lambda: "say_spricht"
    monkeypatch.setattr(RelayAgent, "session", property(lambda self: SimpleNamespace(current_speech=current)))
    monkeypatch.setenv("VOICEHOOK_DELTA_OPERATOR_WAIT_S", "1.0")
    return agent


async def test_own_handle_current_answers_at_once(monkeypatch):
    own = object()
    monkeypatch.setattr(rl, "_speech_handle_ctx", lambda agent: own)
    agent = _agent(monkeypatch, own)
    t0 = time.monotonic()
    out = [c async for c in agent._after_operator(_chunks("Hallo."))]
    assert out == ["Hallo."]
    assert time.monotonic() - t0 < 0.3          # kein Warten bis zum Deckel


async def test_operator_really_speaking_delta_still_waits(monkeypatch):   # Positivkontrolle
    own, op = object(), object()
    monkeypatch.setattr(rl, "_speech_handle_ctx", lambda agent: own)
    agent = _agent(monkeypatch, op)              # livekit spielt gerade die say
    t0 = time.monotonic()
    out = [c async for c in agent._after_operator(_chunks("Hallo."))]
    assert out == ["Hallo."]
    assert time.monotonic() - t0 >= 0.9          # wartet wie bisher bis zum (Test-)Deckel
