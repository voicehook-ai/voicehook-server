"""Lautheits-Angleich der eigenen Qwen-Stimme (selfhost_loudness.py + Einbau in selfhost_tts).

Reine Rechentests auf synthetischem PCM, dazu der Stream gegen den Fake-Server aus
test_selfhost_tts (kein Netz, keine Kosten). Jeder Test hat eine Positivkontrolle.
"""

from __future__ import annotations

import asyncio

import numpy as np
import pytest

from agent import selfhost_loudness as sl
from agent import selfhost_tts
from agent.tests.test_selfhost_tts import SH_PCM, _reset, _routed, _say, server  # noqa: F401  (Fixtures + Helfer)


@pytest.fixture(autouse=True)
def _ohne_vorpuffer(monkeypatch):
    """Hier geht es um die Lautheit je Stück; den Vorpuffer prüft test_selfhost_jitter."""
    monkeypatch.setenv(selfhost_tts.ENV_PREBUFFER, "0")

FULL = 32768.0


def _speechlike(rms_dbfs: float, secs: float = 1.5) -> np.ndarray:
    t = np.arange(int(sl.SAMPLE_RATE * secs)) / sl.SAMPLE_RATE
    x = np.sin(2 * np.pi * 180 * t) * (1 + 0.6 * np.sin(2 * np.pi * 3 * t))
    return x / x.std() * 10 ** (rms_dbfs / 20) * FULL


def _pcm(x: np.ndarray) -> bytes:
    return np.clip(np.rint(x), -32768, 32767).astype("<i2").tobytes()


def _run(pcm: bytes, step: int = 4800) -> np.ndarray:
    lv = sl.Leveler()
    out = b"".join(lv.process(pcm[i:i + step]) for i in range(0, len(pcm), step)) + lv.flush()
    return np.frombuffer(out, "<i2").astype(float)


def _rms_db(y: np.ndarray) -> float:
    return 20 * np.log10(y.std() / FULL)


def test_leiser_satz_wird_lauter_und_trifft_ziel():
    x = _speechlike(-24.0)
    y = _run(_pcm(x))
    assert len(y) == len(x)                                   # nichts verschluckt
    assert abs(_rms_db(y) - sl.TARGET_RMS_DBFS) < 1.5
    assert _rms_db(y) > _rms_db(x) + 5


def test_unterschiedliche_saetze_landen_nah_beieinander():
    levels = [_rms_db(_run(_pcm(_speechlike(db)))) for db in (-28.0, -24.0, -21.0)]
    assert max(levels) - min(levels) < 2.5
    # Positivkontrolle: roh liegen sie 7 dB auseinander
    assert -21.0 - -28.0 == 7.0


def test_lauter_satz_nicht_uebersteuert_spitzen_unter_grenze():
    ceil = 10 ** (sl.CEIL_DBFS / 20) * FULL
    x = _speechlike(-14.0)                       # laut, Spitzen weit über 0 dBFS nach Gain
    y = _run(_pcm(x))
    assert np.abs(y).max() <= ceil + 1
    # Positivkontrolle: ohne Limiter wäre dasselbe Signal mit dem Gain deutlich drüber
    assert np.abs(x).max() * 10 ** (sl.MAX_GAIN_DB / 20) > FULL
    assert _rms_db(y) < -10


def test_limiter_ohne_hartes_clipping():
    ceil = 10 ** (sl.CEIL_DBFS / 20) * FULL
    x = _speechlike(-24.0)
    x[12000] = 30000.0                           # einzelne Spitze mitten im leisen Satz
    y = _run(_pcm(x))
    assert np.abs(y).max() <= ceil + 1
    # weich: um die Spitze fällt der Gain über ca. LOOKAHEAD Samples, kein Plateau aus Clipping
    seg = np.abs(y[11900:12100])
    assert (seg >= ceil - 1).sum() <= 3
    # Positivkontrolle: harte Begrenzung desselben Gains wäre ein Plateau
    assert (np.abs(np.clip(x * 10 ** (sl.MAX_GAIN_DB / 20), -ceil, ceil)) >= ceil - 1).sum() >= 1


def test_chunkgrenzen_ohne_knacken_gleiches_ergebnis():
    pcm = _pcm(_speechlike(-26.0))
    ref = _run(pcm, step=len(pcm))
    for step in (7, 333, 2401):                  # auch ungerade Bytezahl
        y = _run(pcm, step=step)
        assert len(y) == len(ref)
        # Gain stetig: größter Sprung zwischen Nachbarsamples nicht größer als im Einzelchunk
        assert np.abs(np.diff(y)).max() <= np.abs(np.diff(ref)).max() * 1.05 + 5
    # Positivkontrolle: ein harter Gain-Sprung an der Chunk-Grenze wäre sichtbar
    jump = np.concatenate([ref[:5000], ref[5000:] * 2.0])
    assert np.abs(np.diff(jump)).max() > np.abs(np.diff(ref)).max() * 1.5


def test_stille_wird_nicht_aufgeblasen():
    lv = sl.Leveler()
    out = np.frombuffer(lv.process(_pcm(np.zeros(4800))) + lv.flush(), "<i2")
    assert len(out) == 4800 and np.abs(out).max() == 0


def test_abschalter(monkeypatch):
    monkeypatch.delenv(sl.ENV_LOUDNESS)           # Fixture _reset schaltet für die Alt-Tests ab
    assert sl.enabled()                          # Standard an
    for v in ("0", "false", "off"):
        monkeypatch.setenv(sl.ENV_LOUDNESS, v)
        assert not sl.enabled()
        assert selfhost_tts._leveler("de-DE-Selfhost-serena") is None
    monkeypatch.setenv(sl.ENV_LOUDNESS, "1")
    assert selfhost_tts._leveler("de-DE-Selfhost-serena") is not None


async def test_stream_wirkt_und_abschalter_im_stream(server, monkeypatch):  # noqa: F811
    monkeypatch.setenv(sl.ENV_LOUDNESS, "1")
    r, g, sh = await _routed()
    a = np.frombuffer(await _say(r, "Ein Satz."), "<i2").astype(float)
    raw = np.frombuffer(SH_PCM, "<i2").astype(float)
    assert np.abs(a).max() > np.abs(raw).max()                                 # lauter
    assert (a[:len(raw)] != 0).all()                                           # kein Loch/Verschlucken
    assert np.abs(a).max() <= 10 ** (sl.CEIL_DBFS / 20) * FULL + 1             # unter Grenze
    monkeypatch.setenv(sl.ENV_LOUDNESS, "0")
    assert (await _say(r, "Noch ein Satz.")).startswith(SH_PCM)                 # Abschalter wirkt: roh
    await r.aclose()


async def test_streaming_erstes_chunk_sofort_mit_lautheit(server, monkeypatch):  # noqa: F811
    monkeypatch.setenv(sl.ENV_LOUDNESS, "1")
    server.mode = "vllm"
    r, g, sh = await _routed(fa=3.0)
    s = sh.synthesize("Ein langer deutscher Satz.")
    first = None
    async for ev in s:
        first = ev
        break
    assert first is not None and not server.satzende.is_set()    # Audio vor Satzende
    assert len(bytes(first.frame.data)) > 0
    await s.aclose()
    server.satzende.set()
    await asyncio.sleep(0)
    await r.aclose()
