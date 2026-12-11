"""Geräusch-Turns (Tischklopfen) brechen keine laufende Ausgabe ab (Produktentscheidung 28.10.2026)."""

from __future__ import annotations

from types import SimpleNamespace

from livekit.agents.voice import agent_activity

from agent import noiseturn


def test_regel() -> None:
    n = noiseturn.is_noise_turn
    assert n("Ja.", 0.5, 1.0) and n("Oh", 0.3, 1.0) and n("", 0.4, 1.0) and n("ähm hm", 0.6, 1.0)
    # Positivkontrollen: echte Äußerung, Stoppwort, Frage, lang genug, Dauer unbekannt
    assert not n("Stopp", 0.4, 1.0) and not n("warte mal", 0.5, 1.0) and not n("Was?", 0.4, 1.0)
    assert not n("Mach weiter mit dem Build", 0.6, 1.0) and not n("Ja.", 1.2, 1.0) and not n("Ja.", None, 1.0)
    assert not n("Elias", 0.5, 1.0)   # ein echtes Wort länger als 3 Zeichen


def _info(text: str, dur: float) -> SimpleNamespace:
    return SimpleNamespace(new_transcript=text, metrics=SimpleNamespace(started_speaking_at=10.0,
                                                                        stopped_speaking_at=10.0 + dur))


def test_hook_verwirft_geraeusch_waehrend_ausgabe(monkeypatch) -> None:  # noqa: ANN001
    calls: list[str] = []

    def orig(self, info):  # noqa: ANN001, ANN202
        calls.append(info.new_transcript)
        return True

    monkeypatch.setattr(agent_activity.AgentActivity, "on_end_of_turn", orig)
    noiseturn.install()
    hook = agent_activity.AgentActivity.on_end_of_turn
    cancelled: list[bool] = []
    speaking = SimpleNamespace(_current_speech=SimpleNamespace(allow_interruptions=True, interrupted=False),
                               _cancel_preemptive_generation=lambda: cancelled.append(True))
    assert hook(speaking, _info("Ja.", 0.5)) is False and calls == [] and cancelled == [True]
    # Positivkontrollen: echte Äußerung geht durch, und ohne laufende Ausgabe zählt jeder Turn
    assert hook(speaking, _info("Stopp", 0.4)) is True and calls == ["Stopp"]
    idle = SimpleNamespace(_current_speech=None, _cancel_preemptive_generation=lambda: None)
    assert hook(idle, _info("Ja.", 0.5)) is True and calls == ["Stopp", "Ja."]
    noiseturn.install()   # idempotent
    assert agent_activity.AgentActivity.on_end_of_turn is hook


def test_echte_livekit_signatur() -> None:
    import inspect

    from livekit.agents.voice.audio_recognition import _EndOfTurnInfo, _EndOfTurnMetrics

    assert {"new_transcript", "metrics"} <= set(_EndOfTurnInfo.__dataclass_fields__)
    assert {"started_speaking_at", "stopped_speaking_at"} <= set(_EndOfTurnMetrics.__dataclass_fields__)
    assert list(inspect.signature(agent_activity.AgentActivity.on_end_of_turn).parameters)[:2] == ["self", "info"]
