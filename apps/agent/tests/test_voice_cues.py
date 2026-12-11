"""Sprach-Hinweise der Call-Seite (web/voice-cues.js) über node --test, plus Clip-Dateien.

Die Fälle stehen in tests/js/voice_cues.test.cjs: feste Clips je Ereignis, nie Browser-Stimme,
Delta-Übergabe beim Deploy still, kurzer Agent-Reconnect still, echte Joins/Leaves mit Clip,
fehlender Clip / Autoplay blockiert = still mit einem console.debug.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
JS_TEST = Path(__file__).parent / "js" / "voice_cues.test.cjs"
KEYS = ("delta-left", "delta-back", "agent-left", "agent-joined")


def test_voice_cues_js():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    r = subprocess.run([node, "--test", str(JS_TEST)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    assert "# fail 0" in r.stdout or "ℹ fail 0" in r.stdout


def test_voice_cue_clips_exist_small_mp3():
    for key in KEYS:
        f = ROOT / "web" / "audio" / "cues" / f"{key}.mp3"
        assert f.is_file(), f
        data = f.read_bytes()
        assert 1000 < len(data) < 40_000, (f, len(data))
        assert data[:3] == b"ID3" or (data[0] == 0xFF and data[1] & 0xE0 == 0xE0), f"kein MP3: {f}"


def test_voice_cues_no_browser_tts():
    src = (ROOT / "web" / "voice-cues.js").read_text()
    code = "\n".join(line for line in src.splitlines() if not line.lstrip().startswith("//"))
    assert "speechSynthesis" not in code and "SpeechSynthesisUtterance" not in code
