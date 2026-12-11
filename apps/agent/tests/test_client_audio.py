"""Client-Audio-Telemetrie (clientaudio.py): Paket -> geprüfte Zahlen -> eine Logzeile ohne Inhalte.
Jeder Test hat eine Positivkontrolle (gültiges Paket geht durch)."""

from __future__ import annotations

import json

from agent import clientaudio

GOOD = {"owner": "agent-AJ_x1", "dt_s": 5, "recv": 240000, "concealed": 4800, "silent_concealed": 0, "events": 2,
        "insert": 9600, "remove": 480, "pkts": 250, "lost": 3, "jb_ms": 62.4, "jitter_ms": 7.2, "rate": 48000}


def _raw(d) -> bytes:
    return json.dumps(d).encode()


def test_good_packet_and_line():
    s = clientaudio.parse(_raw(GOOD))
    assert s is not None
    line = clientaudio.log_line("calm-ember-tide-XTWQ", "host-abcdefghijklmnop", s)
    assert line == ("[client-audio] room=calm-ember-tide-XTWQ from=host-abcdefg track=agent-AJ_x1 recv_s=5.0 "
                    "concealed_ms=100 decel_ms=200 accel_ms=10 jb_ms=62 jitter_ms=7 lost=3")


def test_other_rate_converts_samples():
    s = clientaudio.parse(_raw(dict(GOOD, rate=16000, recv=80000, insert=1600)))
    line = clientaudio.log_line("r", "h", s)
    assert "recv_s=5.0" in line and "decel_ms=100" in line


def test_rejects_bad_input():
    assert clientaudio.parse(_raw(GOOD)) is not None   # Positivkontrolle
    assert clientaudio.parse(b"nope") is None
    assert clientaudio.parse(_raw([1, 2])) is None
    assert clientaudio.parse(_raw(dict(GOOD, recv=0))) is None   # nichts bewegt
    assert clientaudio.parse(_raw(dict(GOOD, concealed="x"))) is None
    assert clientaudio.parse(_raw(dict(GOOD, insert=-5))) is None
    assert clientaudio.parse(_raw(dict(GOOD, jb_ms=1e99))) is None
    assert clientaudio.parse(_raw(dict(GOOD, lost=True))) is None
    assert clientaudio.parse(_raw(dict(GOOD, rate=5))) is None
    assert clientaudio.parse(_raw(dict(GOOD, owner="x" * 5000))) is None   # Größe begrenzt


def test_playing_and_blocked_fields():
    # alte Seite ohne Felder: Zeile unverändert (Positivkontrolle)
    assert clientaudio.log_line("r", "h", clientaudio.parse(_raw(GOOD))).endswith("lost=3")
    s = clientaudio.parse(_raw(dict(GOOD, playing=False, blocked="autoplay")))
    assert s is not None and s["playing"] is False and s["blocked"] == "autoplay"
    assert clientaudio.log_line("r", "h", s).endswith("lost=3 playing=0 blocked=autoplay")
    s = clientaudio.parse(_raw(dict(GOOD, playing=True)))
    assert clientaudio.log_line("r", "h", s).endswith("lost=3 playing=1")
    # Unsinn wird verworfen, nie in die Logzeile geschrieben
    s = clientaudio.parse(_raw(dict(GOOD, playing="yes", blocked="x\nfake=1")))
    assert s is not None and s["playing"] is None and s["blocked"] is None
    assert clientaudio.log_line("r", "h", s).endswith("lost=3")


def test_owner_is_sanitized_and_missing_counters_default():
    s = clientaudio.parse(_raw({"recv": 48000, "owner": "a b\nc<script>"}))
    assert s is not None and s["owner"] == "abcscript"
    line = clientaudio.log_line("r", "h", s)
    assert "\n" not in line and "concealed_ms=0" in line and "jb_ms=0" in line
