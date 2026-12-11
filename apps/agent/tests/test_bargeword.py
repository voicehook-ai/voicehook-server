"""Barge-in nur bei echter Sprache (bargeword.py), mit der echten Silero-VAD.

Aufnahmen (16 kHz mono, fixtures/audio/): claps.wav synthetisch, 8 resonante Klatscher/Klopfer
(Grundton 120 Hz, Abklingzeit 0,3 s, alle 0,12 s, leises Rauschen), Silero meldet daraus 1,15 s
zusammenhängende Sprache; speech.wav und stopp.wav per Piper (de_DE-thorsten-high):
"Moment mal, ich habe da eine Frage dazu." und "Stopp.". Deepgram läuft im Test nicht: das
Transkript kommt als Interim zur angegebenen Sprechzeit der Phase (VAD speech_duration).
"""

from __future__ import annotations

import asyncio
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from agent import bargeword
from agent import deltastream as dstream

AUDIO = Path(__file__).parent / "fixtures" / "audio"
MIN_S = 1.0   # relay.barge_min_s() Default


def _vad_events(name: str) -> list:
    from livekit import rtc
    from livekit.plugins import silero

    with wave.open(str(AUDIO / name)) as w:
        assert w.getframerate() == 16000
        pcm = np.frombuffer(w.readframes(w.getnframes()), "<i2")
    pcm = np.r_[pcm, np.zeros(16000, "<i2")]   # 1 s Stille dahinter: Sprachende

    async def run() -> list:
        st = silero.VAD.load().stream()
        for i in range(0, len(pcm) - 160, 160):
            st.push_frame(rtc.AudioFrame(pcm[i:i + 160].tobytes(), 16000, 1, 160))
        st.end_input()
        return [ev async for ev in st]

    return asyncio.run(run())


class _Act:
    """Attrappe der AgentActivity: dieselben Hooks, Abbruch nur mitschreiben."""

    def __init__(self, turn_detection: str) -> None:
        self._turn_detection = turn_detection
        self._interruption_by_audio_activity_enabled = True
        self._stt_eos_received = False
        self._session = SimpleNamespace(options=SimpleNamespace(interruption={"min_duration": MIN_S}),
                                        agent_state="speaking")
        self._current_speech = SimpleNamespace(allow_interruptions=True, interrupted=False)
        self.min_endpointing_delay = 0.5
        self._user_silence_event = asyncio.Event()
        self.hits: list[float] = []
        self.at = 0.0   # Sprechzeit der Phase (VAD)

    def _interrupt_by_audio_activity(self) -> None:
        if not self._current_speech.interrupted:
            self._current_speech.interrupted = True
            self.hits.append(self.at)

    def on_start_of_speech(self, ev, speech_start_time) -> None:  # noqa: ANN001
        pass

    def on_interim_transcript(self, ev, *, speaking=None) -> None:  # noqa: ANN001
        pass

    def on_final_transcript(self, ev, *, speaking=None) -> None:  # noqa: ANN001
        pass


def _cls(gated: bool) -> type:
    from livekit.agents.voice import agent_activity

    dstream.install()
    cls = type("Act", (_Act,), {"on_vad_inference_done": agent_activity.AgentActivity.on_vad_inference_done})
    if gated:
        bargeword.install(cls)
    return cls


def _play(name: str, words: list[tuple[float, str]], *, gated: bool = True, mode: str = "manual") -> list[float]:
    """Aufnahme durch die echte VAD, Transkripte zur Sprechzeit -> Abbruch-Zeitpunkte (Sprechzeit)."""
    from livekit.agents.vad import VADEventType

    act = _cls(gated)(mode)
    pending = sorted(words)
    for ev in _vad_events(name):
        if ev.type == VADEventType.START_OF_SPEECH:
            act.on_start_of_speech(ev, 0.0)
        elif ev.type == VADEventType.INFERENCE_DONE:
            act.at = ev.speech_duration if ev.speaking else act.at
            while pending and ev.speaking and ev.speech_duration >= pending[0][0]:
                _t, text = pending.pop(0)
                act.on_interim_transcript(SimpleNamespace(alternatives=[SimpleNamespace(text=text)]))
            act.on_vad_inference_done(ev)
    return act.hits


@pytest.fixture(autouse=True)
def _stream_on(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.delenv(dstream.ENV, raising=False)


def test_positive_control_claps_interrupt_without_fix() -> None:
    """Ohne Gate: die Klatschserie bricht ab (so war es live), Silero hält sie für Sprache."""
    assert _play("claps.wav", [], gated=False)


@pytest.mark.parametrize("noise_text", ["", "Hm.", "Ja."])
def test_claps_no_interrupt(noise_text) -> None:  # noqa: ANN001
    assert _play("claps.wav", [(0.5, noise_text)]) == []


def test_speech_interrupts_at_vad_threshold() -> None:
    hits = _play("speech.wav", [(0.5, "Moment mal")])
    assert len(hits) == 1 and MIN_S <= hits[0] < MIN_S + 0.1   # Latenz wie vorher: VAD-Mindestdauer


def test_speech_word_after_threshold_interrupts_on_word() -> None:
    hits = _play("speech.wav", [(0.3, "ähm"), (1.5, "Moment mal")])
    assert len(hits) == 1 and 1.5 <= hits[0] < 1.6               # Füllwort zählt nicht, das Wort bricht ab


def test_stop_word_interrupts() -> None:
    assert len(_play("speech.wav", [(0.4, "Stopp")])) == 1


def test_short_stop_below_vad_threshold_left_to_relay() -> None:
    """"Stopp." allein ist kürzer als die VAD-Schwelle (0,9 s): wie vorher kein VAD-Abbruch,
    das Stoppwort schneidet über die Relay (relay._cut_now, test_barge_background)."""
    assert _play("stopp.wav", [(0.3, "Stopp.")]) == []
    assert bargeword.is_real_speech("Stopp.")


def test_old_path_same_rule() -> None:
    """Alter Pfad (livekits on_vad_inference_done, nicht manual): gleiche Regel."""
    assert _play("claps.wav", [], gated=False, mode="vad")              # Positivkontrolle
    assert _play("claps.wav", [(0.5, "Hm.")], mode="vad") == []
    assert len(_play("speech.wav", [(0.5, "Moment mal")], mode="vad")) == 1


@pytest.mark.parametrize(("text", "real"), [("", False), ("  ", False), ("Hm.", False), ("ja okay", False),
                                            ("ähm", False), ("Moment", True), ("warte", True), ("halt", True),
                                            ("Stopp", True)])
def test_is_real_speech(text, real) -> None:  # noqa: ANN001
    assert bargeword.is_real_speech(text) is real


def test_install_idempotent_and_on_library() -> None:
    from livekit.agents.voice import agent_activity

    bargeword.install()
    bargeword.install()
    cls = agent_activity.AgentActivity
    assert cls._interrupt_by_audio_activity._vh_word is True
    for name in ("on_start_of_speech", "on_interim_transcript", "on_final_transcript"):
        assert callable(getattr(cls, name))


def test_vad_only_im_power_modus_bricht_ohne_wort_ab():
    from agent import bargeword as bw

    calls = []

    class Act:
        def _interrupt_by_audio_activity(self):
            calls.append("cut")

        def on_start_of_speech(self, ev, t):
            pass

        def on_interim_transcript(self, ev, *, speaking=None):
            pass

        def on_final_transcript(self, ev, *, speaking=None):
            pass

    bw.install(Act)
    a = Act()
    a._current_speech = type("S", (), {"allow_interruptions": True, "interrupted": False})()
    a.on_start_of_speech(None, 0.0)
    a._interrupt_by_audio_activity()
    assert calls == []          # Standard: ohne Wort kein Abbruch
    bw.set_vad_only(True)
    try:
        a._interrupt_by_audio_activity()
        assert calls == ["cut"]  # Power mit Gateway-STT: VAD reicht
    finally:
        bw.set_vad_only(False)
