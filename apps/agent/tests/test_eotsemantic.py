"""Satzende rein am Inhalt (eotsemantic.py, Produktentscheidung 22.10. Decision Board #7).

Fertiger Satz -> keine Wartezeit (min 0); unfertiger Satz -> warten bis max (Notbremse);
ohne Vorhersage -> technische Rückfallzeit. Gegen die echte Library (livekit-agents 1.8.3):
Endpointing-Fabrik, Detektor-Klasse und der Ablauf in audio_recognition._bounce_eou_task."""

from __future__ import annotations

import asyncio
import inspect

import pytest
from livekit.agents.voice import agent_activity, audio_recognition

from agent import eotsemantic
from agent import worker as w


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("VOICEHOOK_EOT_MODE", "VOICEHOOK_EOT_MIN_S", "VOICEHOOK_EOT_MAX_S",
              "VOICEHOOK_EOT_NOPRED_S", "VOICEHOOK_EOT_DE_THRESHOLD"):
        monkeypatch.delenv(k, raising=False)
    eotsemantic.HINT.requested = False
    eotsemantic.HINT.last_p = None
    eotsemantic.HINT.reset_turn()
    w.install_capped_dynamic_endpointing()


def _event(p: float):
    from livekit.agents.inference.eot.base import TurnDetectionEvent

    return TurnDetectionEvent(type="eot_prediction", last_speaking_time=0.0, end_of_turn_probability=p)


def _livekit_delay(ep, p: float | None, threshold: float = 0.35) -> float:
    """Nachbau der Entscheidung in _bounce_eou_task (1.8.3): erst min, bei p < Schwelle max.
    test_library_flow_unchanged hält den Nachbau an der echten Quelle fest."""
    delay = ep.min_delay
    if p is not None and p < threshold:
        delay = ep.max_delay
    return delay


def test_default_is_semantic_min_zero_max_safety_net():
    assert eotsemantic.semantic_on()
    assert w.endpointing_options() == {"mode": "fixed", "min_delay": 0.0, "max_delay": 3.0}


def test_rollback_env_dynamic_keeps_old_defaults(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_EOT_MODE", "dynamic")
    assert w.endpointing_options() == {"mode": "dynamic", "min_delay": 0.5, "max_delay": 4.0}
    ep = agent_activity.create_endpointing({"mode": "dynamic", "min_delay": 0.5, "max_delay": 4.0, "alpha": 0.9})
    assert type(ep).__name__ == "CappedDynamicEndpointing"


def test_semantic_never_learns_seconds():
    """Falle im Bestand: dynamic mit min 0 lernt Inhabers Pausen und landet wieder bei Sekunden."""
    opts = {"mode": "fixed", "min_delay": 0.0, "max_delay": 3.0, "alpha": 0.9}
    ep = agent_activity.create_endpointing(opts)
    assert type(ep).__name__ == "SemanticEndpointing"
    t = 0.0
    for gap in (0.8, 1.6, 1.2, 0.9):           # Fragmente mit Pausen wie in Prod (p50 0,75 s)
        t += gap
        ep.on_start_of_speech(t)
        eotsemantic.HINT.on_predict(object())  # Detektor angefragt
        t += 2.0
        ep.on_end_of_speech(t)
    assert ep.min_delay == 0.0
    # Gegenprobe: livekits dynamic mit min 0 kriecht hoch
    from livekit.agents.voice.endpointing import DynamicEndpointing

    d = DynamicEndpointing(0.0, 3.0, 0.9)
    t = 0.0
    for gap in (0.8, 1.6, 1.2, 0.9):
        t += gap
        d.on_start_of_speech(t)
        t += 2.0
        d.on_end_of_speech(t)
    assert d.min_delay > 0.1


class _Stream:
    """Stellvertreter für livekits Detektor-Stream: predict() liefert eine Future."""

    def __init__(self, p: float) -> None:
        self.p = p

    def predict(self):
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        loop.call_soon(fut.set_result, _event(self.p))
        return fut


async def _turn(ep, p: float | None) -> float:
    ep.on_start_of_speech(0.0)
    if p is not None:
        fut = eotsemantic.wrap_stream(_Stream(p)).predict()   # VAD-Stille 200 ms: Anfrage
        await fut
        await asyncio.sleep(0)
    ep.on_end_of_speech(1.0)
    return _livekit_delay(ep, eotsemantic.last_probability() if p is not None else None)


async def test_positive_control_finished_sentence_no_wait():
    ep = agent_activity.create_endpointing({"mode": "fixed", "min_delay": 0.0, "max_delay": 3.0, "alpha": 0.9})
    assert await _turn(ep, 0.92) == 0.0               # Satz fertig -> sofort


async def test_unfinished_sentence_waits_until_safety_net():
    ep = agent_activity.create_endpointing({"mode": "fixed", "min_delay": 0.0, "max_delay": 3.0, "alpha": 0.9})
    assert await _turn(ep, 0.05) == 3.0               # Satz unfertig -> Notbremse


async def test_without_prediction_fallback_not_zero(monkeypatch):
    ep = agent_activity.create_endpointing({"mode": "fixed", "min_delay": 0.0, "max_delay": 3.0, "alpha": 0.9})
    assert await _turn(ep, None) == 0.5
    monkeypatch.setenv("VOICEHOOK_EOT_NOPRED_S", "0.3")
    assert await _turn(ep, None) == 0.3


async def test_new_speech_resets_prediction():
    ep = agent_activity.create_endpointing({"mode": "fixed", "min_delay": 0.0, "max_delay": 3.0, "alpha": 0.9})
    await _turn(ep, 0.92)
    ep.on_start_of_speech(5.0)                        # weitergesprochen: alte Vorhersage gilt nicht
    assert ep.min_delay == 0.5


def test_max_env_and_nopred_capped_by_max(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_EOT_MAX_S", "0.2")
    assert w.endpointing_options()["max_delay"] == 0.2
    ep = agent_activity.create_endpointing({"mode": "fixed", "min_delay": 0.0, "max_delay": 0.2, "alpha": 0.9})
    assert ep.min_delay == 0.2


def test_detector_is_livekit_detector_and_stream_is_wrapped(monkeypatch):
    from livekit.agents.inference import TurnDetector

    td = w.build_turn_detector()
    assert isinstance(td, TurnDetector) and td.model == "turn-detector-v1-mini"
    s = _Stream(0.7)
    monkeypatch.setattr(TurnDetector, "stream", lambda self, *a, **k: s)
    assert td.stream() is s
    assert s.predict.__name__ == "predict" and "orig" in s.predict.__code__.co_freevars


def test_library_flow_unchanged():
    """Der Nachbau oben folgt _bounce_eou_task in livekit-agents 1.8.3: min zuerst, max nur
    bei p < Schwelle, Vorhersage wird vor dem Warten abgewartet. Ändert sich das
    (Versionssprung), muss eotsemantic neu geprüft werden."""
    src = inspect.getsource(audio_recognition.AudioRecognition._run_eou_detection)
    i_min = src.index("endpointing_delay = self._endpointing.min_delay")
    i_wait = src.index("await asyncio.wait([fut], timeout=prediction_timeout)")
    i_max = src.index("endpointing_delay = self._endpointing.max_delay")
    i_sleep = src.index("extra_sleep = endpointing_delay")
    assert i_min < i_wait < i_max < i_sleep
    assert "end_of_turn_probability < unlikely_threshold" in src
    # das Original der Library, auch wenn deltastream._install_reopen_on_speech (#974) schon gepatcht hat (hängt von
    # der Testreihenfolge ab: ein anderer Test importiert den Worker vorher, CI #981)
    vad = audio_recognition.AudioRecognition._on_vad_event
    src_vad = inspect.getsource(getattr(vad, "_vh_orig", vad))
    assert "self._turn_detector_stream.predict()" in src_vad


def test_timing_line_has_eotp():
    from agent.turntiming import format_line

    assert format_line("s", 0.0, {}, "vad", 0.873).endswith(" eotp=0.87 model=-")
    assert format_line("s", 0.0, {}, "vad").endswith(" eotp=- model=-")


# ----- Kurze vollständige Antworten (P1 23.10.: "Ja," hing) -----------------------------
def _ep():
    return agent_activity.create_endpointing({"mode": "fixed", "min_delay": 0.0, "max_delay": 3.0, "alpha": 0.9})


@pytest.mark.parametrize("text", ["Ja,", "ja", "Nein.", "Okay", "ok,", "Stopp!", "Genau.", "passt",
                                  "Mach weiter.", "Danke", "Ja, genau.", "Yes.", "no", "OK", "stop"])
def test_short_answer_words(text):
    assert eotsemantic.is_short_answer(text)


@pytest.mark.parametrize("text", ["", "Ja, aber", "Ja, aber ich", "Dem", "Nein, das nicht",
                                  "Okay, dann machen wir", "ja 3", "Weiterleiten"])
def test_not_short_answer(text):
    assert not eotsemantic.is_short_answer(text)


async def test_short_answer_ja_comma_commits_although_detector_says_unlikely():
    ep = _ep()
    eotsemantic.HINT.on_final("Ja,")
    assert await _turn(ep, 0.05) == 0.0               # "Ja," fertig, trotz p < Schwelle


async def test_ja_aber_with_continuation_keeps_waiting():
    ep = _ep()
    eotsemantic.HINT.on_final("Ja,")
    eotsemantic.HINT.on_final("aber")                 # Fortsetzung im selben Turn
    assert await _turn(ep, 0.05) == 3.0


async def test_positive_control_unfinished_without_short_answer_waits():
    ep = _ep()
    eotsemantic.HINT.on_final("Dem")
    assert await _turn(ep, 0.05) == 3.0


def test_turn_text_resets_on_detector_flush():
    class _S(_Stream):
        def flush(self, reason=None):
            self.flushed = reason

    eotsemantic.HINT.on_final("Ja,")
    s = eotsemantic.wrap_stream(_S(0.5))
    s.flush(reason="turn committed")
    assert s.flushed == "turn committed" and eotsemantic.HINT.turn_text == ""
    ep = _ep()
    eotsemantic.HINT.on_final("aber")                 # nächster Turn ohne altes "Ja,"
    assert not eotsemantic.HINT.short_answer() and ep.max_delay == 3.0
