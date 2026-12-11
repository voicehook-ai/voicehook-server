"""Lautheit der eigenen Qwen-Stimme je Satz angleichen (laufende Verstärkung + Peak-Limiter).

Qwen3-TTS liefert roh ca. -24 LUFS und schwankt je Satz. Das Streaming bleibt erhalten, darum
kein Normalisieren am Satzende, sondern je Stream ein Leveler (PCM s16le mono, beliebige
Chunk-Grenzen, auch ungerade Bytezahl):

- Schätzung: laufender Mittelwert der Quadrate über aktive 10-ms-Blöcke (Stille zählt nicht),
  mit kurzem Vorwert, damit der erste Chunk schon sinnvoll verstärkt wird.
- Ziel: TARGET_RMS_DBFS = -17 dBFS RMS (ca. -16 LUFS für Sprache), Gain zwischen MIN_GAIN_DB und
  MAX_GAIN_DB, Änderung höchstens MAX_SLEW_DB_S je Sekunde, linear über den Chunk geglättet
  (Gain stetig über Chunk-Grenzen, kein Knacken).
- Limiter: 4 ms Vorausschau, Spitzen nie über CEIL_DBFS = -1 dBFS, ohne hartes Clipping.
  Kostet 4 ms Verzögerung; der Rest kommt mit flush() am Satzende.

Abschalter: VOICEHOOK_SELFHOST_TTS_LOUDNESS=0 (Standard an). Nur Rechnen auf Zahlen, keine Logs.
"""

from __future__ import annotations

import os

ENV_LOUDNESS = "VOICEHOOK_SELFHOST_TTS_LOUDNESS"
SAMPLE_RATE = 24000
TARGET_RMS_DBFS = -17.0
MIN_GAIN_DB, MAX_GAIN_DB = -6.0, 12.0
MAX_SLEW_DB_S = 6.0
CEIL_DBFS = -1.0
LOOKAHEAD = 96                 # 4 ms bei 24 kHz
GATE_DBFS = -50.0              # Blöcke darunter zählen als Stille
BLOCK = 240                    # 10 ms
PRIOR_RMS_DBFS, PRIOR_SAMPLES = -26.0, 7200   # Vorwert: roher Pegel, Gewicht 0,3 s
_FULL = 32768.0


def enabled() -> bool:
    return os.environ.get(ENV_LOUDNESS, "").strip().lower() not in ("0", "false", "off", "no")


class Leveler:
    def __init__(self) -> None:
        import numpy as np

        self._np = np
        self._odd = b""
        self._sum_sq = PRIOR_SAMPLES * ((10 ** (PRIOR_RMS_DBFS / 20)) * _FULL) ** 2
        self._n = float(PRIOR_SAMPLES)
        self._gain_db: float | None = None
        self._gate = ((10 ** (GATE_DBFS / 20)) * _FULL) ** 2
        self._ceil = 10 ** (CEIL_DBFS / 20) * _FULL
        self._hold = np.zeros(0)           # verstärkte Samples, noch nicht ausgegeben
        self._m_hist = np.ones(LOOKAHEAD)  # Fenster-Minimum der letzten LOOKAHEAD Samples

    def _estimate(self, x) -> None:  # noqa: ANN001
        full = len(x) // BLOCK * BLOCK
        parts = [x[:full].reshape(-1, BLOCK)] if full else []
        if len(x) > full:
            parts.append(x[full:].reshape(1, -1))
        for b in parts:
            ms = (b * b).mean(axis=1)
            keep = ms > self._gate
            if keep.any():
                self._sum_sq += float((ms[keep] * b.shape[1]).sum())
                self._n += float(keep.sum() * b.shape[1])

    def _gain_ramp(self, x):  # noqa: ANN001, ANN202
        np = self._np
        self._estimate(x)
        est_db = 10 * np.log10(self._sum_sq / self._n + 1e-12) - 20 * np.log10(_FULL)
        tgt = float(min(MAX_GAIN_DB, max(MIN_GAIN_DB, TARGET_RMS_DBFS - est_db)))
        if self._gain_db is None:
            g0 = g1 = tgt                       # Satzanfang: gleich richtig, nichts zu glätten
        else:
            step = MAX_SLEW_DB_S * len(x) / SAMPLE_RATE
            g0 = self._gain_db
            g1 = g0 + max(-step, min(step, tgt - g0))
        self._gain_db = g1
        lin0, lin1 = 10 ** (g0 / 20), 10 ** (g1 / 20)
        return lin0 + (lin1 - lin0) * (np.arange(1, len(x) + 1) / len(x))

    def _limit(self, y, *, final: bool = False):  # noqa: ANN001, ANN202
        """Gibt len(neu) - LOOKAHEAD Samples aus (final: alle zurückgehaltenen)."""
        np = self._np
        L = LOOKAHEAD
        if final:
            y = np.concatenate([y, np.zeros(L)])
        b = np.concatenate([self._hold, y])
        if len(b) <= L:
            self._hold = b
            return np.zeros(0)
        r = np.minimum(1.0, self._ceil / np.maximum(np.abs(b), 1e-9))
        m = np.lib.stride_tricks.sliding_window_view(r, L + 1).min(axis=1)  # min(r[j..j+L])
        mm = np.concatenate([self._m_hist, m])
        cs = np.concatenate([[0.0], np.cumsum(mm)])
        s = (cs[L + 1:] - cs[:-L - 1]) / (L + 1)   # s[i] = mean(m[i-L..i]) <= r[i]
        out = b[:len(m)] * s
        self._hold = b[len(m):]
        self._m_hist = mm[-L:]
        return np.clip(out, -self._ceil, self._ceil)

    def process(self, data: bytes, *, final: bool = False) -> bytes:
        np = self._np
        data = self._odd + data
        self._odd = data[len(data) // 2 * 2:]
        data = data[:len(data) // 2 * 2]
        if data:
            x = np.frombuffer(data, dtype="<i2").astype(np.float64)
            y = x * self._gain_ramp(x)
        else:
            y = np.zeros(0)
        if final:
            self._odd = b""
        return np.rint(self._limit(y, final=final)).astype("<i2").tobytes()

    def flush(self) -> bytes:
        return self.process(b"", final=True)
