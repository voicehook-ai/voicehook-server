"""Jitter-Puffer für eigene Stimmen (Produktentscheidung 28.10.: die eigene Stimme knisterte, brach mitten im Wort ab)."""

from __future__ import annotations

from agent import selfhost_tts
from agent.selfhost_tts import SampleAligner, prebuffer_bytes


def test_nur_ganze_samples() -> None:
    a = SampleAligner()
    assert a.feed(b"\x01\x02\x03") == b"\x01\x02"     # ungerades Byte wartet
    assert a.feed(b"\x04\x05") == b"\x03\x04"
    assert a.feed(b"\x06") == b"\x05\x06"
    assert a.feed(b"") == b""                          # Positivkontrolle: nichts verloren, nichts doppelt


def test_vorpuffer_standard_und_env(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.delenv(selfhost_tts.ENV_PREBUFFER, raising=False)
    assert prebuffer_bytes() == int(0.6 * 24000) * 2   # 600 ms
    monkeypatch.setenv(selfhost_tts.ENV_PREBUFFER, "0")
    assert prebuffer_bytes() == 0
    monkeypatch.setenv(selfhost_tts.ENV_PREBUFFER, "quatsch")
    assert prebuffer_bytes() == int(0.6 * 24000) * 2


def test_stream_stats_zaehlt_unterlauf_und_rtf():
    """Metadaten je Satz: langsamer als Echtzeit -> Unterlauf sichtbar, rtf > 1."""
    from agent.selfhost_tts import SAMPLE_RATE, StreamStats

    now = [0.0]
    st = StreamStats(clock=lambda: now[0])
    sec = 2 * SAMPLE_RATE   # Bytes je Sekunde Audio
    for _ in range(3):      # je 1 s Audio braucht 1,5 s Erzeugung
        now[0] += 1.5
        st.received(sec)
        st.emitted(sec)
    assert st.underruns == 2 and abs(st.underrun_s - 1.0) < 1e-6
    assert "rtf=1.50" in st.line() and "max_gap_ms=1500" in st.line()


def test_stream_stats_schnell_genug_kein_unterlauf():
    from agent.selfhost_tts import SAMPLE_RATE, StreamStats

    now = [0.0]
    st = StreamStats(clock=lambda: now[0])
    for _ in range(4):
        now[0] += 0.5
        st.received(2 * SAMPLE_RATE)
        st.emitted(2 * SAMPLE_RATE)
    assert st.underruns == 0
