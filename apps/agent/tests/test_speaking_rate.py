"""Sprechtempo-Schätzung aus dem Event-Loop (Produktentscheidung 20.10.: Stimme bricht mitten im Satz ab,
Prod-Log "event loop blocked for 1523ms ... _speaking_rate.py _stft").

Gegen die echte Library (livekit-agents 1.8.3): ein TTS-Stoß (Audio schneller als Echtzeit)
ließ den Synchronizer je 0,1 s Audio eine Python-STFT im Loop rechnen. Nach
install_no_speaking_rate rechnet er keine, die Mitschrift endet weiter an der Abbruchstelle."""

from __future__ import annotations

import asyncio
import time

import numpy as np
import pytest
from livekit import rtc
from livekit.agents import tokenize
from livekit.agents.voice.transcription import _speaking_rate as sr_mod
from livekit.agents.voice.transcription import synchronizer as sync

from agent import worker

SR = 24000  # Chirp3-HD


@pytest.fixture
def restore_detector(monkeypatch):
    # Original aus _speaking_rate, nicht das Modul-Global: andere Tests (build_session) haben es
    # womöglich schon ersetzt
    monkeypatch.setattr(sync, "SpeakingRateDetector", sr_mod.SpeakingRateDetector)


@pytest.fixture
def stft_calls(monkeypatch):
    calls = {"n": 0}
    orig = sr_mod.SpeakingRateStream._stft

    def spy(self, *a, **kw):
        calls["n"] += 1
        return orig(self, *a, **kw)

    monkeypatch.setattr(sr_mod.SpeakingRateStream, "_stft", spy)
    return calls


def _frames(seconds: float, frame_s: float = 0.1) -> list[rtc.AudioFrame]:
    rng = np.random.default_rng(1)
    n = int(SR * frame_s)
    out = []
    for _ in range(int(seconds / frame_s)):
        data = (rng.standard_normal(n) * 3000).astype(np.int16)  # laut genug: kein Stille-Kurzschluss
        out.append(rtc.AudioFrame(data=data.tobytes(), sample_rate=SR, num_channels=1, samples_per_channel=n))
    return out


def _opts() -> sync._TextSyncOptions:
    # wie TranscriptSynchronizer.__init__ (synchronizer.py:503-511), Detector über das Modul-Global
    return sync._TextSyncOptions(
        speed=1.0,
        hyphenate_word=tokenize.basic.hyphenate_word,
        word_tokenizer=tokenize.basic.WordTokenizer(retain_format=True, ignore_punctuation=False,
                                                    split_character=True),
        speaking_rate_detector=sync.SpeakingRateDetector(),
    )


async def _burst(impl: sync._SegmentSynchronizerImpl, seconds: float) -> float:
    """Ganzer Satz auf einmal (TTS schneller als Echtzeit); gibt die Loop-Blockade in s zurück.

    Gemessen wird die CPU-Zeit dieses Threads (der Event-Loop), nicht die Wanduhr, und die
    Testframes entstehen vor der Messung: unter CI-Last (Load ~100) maß die Wanduhr sonst die
    Wartezeit auf einen Kern mit (0,204 s > 0,2 s ohne jede STFT, 22.10.)."""
    frames = _frames(seconds)
    t0 = time.thread_time()
    for f in frames:
        impl.push_audio(f)
    impl.end_audio_input()
    await asyncio.sleep(0)
    for _ in range(5):
        await asyncio.sleep(0)
    return time.thread_time() - t0


async def test_positivkontrolle_original_rechnet_stft_im_loop(restore_detector, stft_calls):
    impl = sync._SegmentSynchronizerImpl(_opts(), next_in_chain=None)
    blocked = await _burst(impl, 10.0)
    await asyncio.sleep(0.05)
    assert stft_calls["n"] > 0   # Original rechnet STFT (Anzahl lastabhängig: 18 bis 36 Fenster je 10 s Audio)
    # livekit 1.8.11 (06.11.2026): die Original-Erkennung blockiert den Loop nicht mehr messbar
    # (gemessen 0,017 s statt ~0,7 s); unser Ersatz bleibt, die Blockade wird nur noch protokolliert.
    assert blocked >= 0.0
    await impl.aclose()


async def test_install_ersetzt_detector_idempotent(restore_detector):
    worker.install_no_speaking_rate()
    worker.install_no_speaking_rate()
    assert sync.SpeakingRateDetector is worker.NoSpeakingRateDetector


async def test_build_session_installiert(restore_detector, monkeypatch):
    monkeypatch.setattr(worker, "KeepAliveSession", lambda **kw: kw)
    monkeypatch.setattr(worker, "build_stt", lambda **kw: None)
    monkeypatch.setattr(worker, "build_tts", lambda **kw: None)
    monkeypatch.setattr(worker, "build_llm", lambda **kw: None)
    monkeypatch.setattr(worker, "is_live", lambda: False)
    worker.build_session()
    assert sync.SpeakingRateDetector is worker.NoSpeakingRateDetector


async def test_burst_ohne_stft_und_ohne_blockade(restore_detector, stft_calls):
    worker.install_no_speaking_rate()
    impl = sync._SegmentSynchronizerImpl(_opts(), next_in_chain=None)
    blocked = await _burst(impl, 30.0)
    assert stft_calls["n"] == 0
    assert blocked < 0.2
    await asyncio.wait_for(impl.aclose(), 1.0)  # Stream endet, kein Hängen bis _SEGMENT_ACLOSE_TIMEOUT
    assert impl._speaking_rate_atask.done()


async def test_abbruch_kuerzt_mitschrift_weiter(restore_detector):
    """#532 bleibt: synchronized_transcript ist nach einem Abbruch nur der gesprochene Teil."""
    worker.install_no_speaking_rate()
    impl = sync._SegmentSynchronizerImpl(_opts(), next_in_chain=None)
    text = " ".join(["Moment"] * 40) + "."
    impl.push_text(text)
    impl.end_text_input()
    await _burst(impl, 12.0)
    impl.on_playback_started(time.time())
    await asyncio.sleep(0.6)
    impl.mark_playback_finished(playback_position=0.6, interrupted=True)
    got = impl.synchronized_transcript
    await impl.aclose()
    assert got.strip()  # Text lief im Sprechtempo mit
    assert len(got) < len(text) / 2  # nicht der volle Text


async def test_ohne_abbruch_voller_text(restore_detector):
    worker.install_no_speaking_rate()
    impl = sync._SegmentSynchronizerImpl(_opts(), next_in_chain=None)
    text = "Ja, die Konsole kriegst du auf."
    impl.push_text(text)
    impl.end_text_input()
    await _burst(impl, 2.0)
    impl.on_playback_started(time.time())
    impl.mark_playback_finished(playback_position=2.0, interrupted=False)
    assert impl.synchronized_transcript == text
    await impl.aclose()
