"""Mikrofon im Call mit Echounterdrückung (P1 23.10.2026, Echo eigener Ansagen): die
Capture-Defaults der Raum-Optionen setzen echoCancellation/noiseSuppression/autoGainControl
ausdrücklich, mit und ohne gewähltes Gerät (Gerätewechsel und Entmuten behalten sie)."""

from __future__ import annotations

import re
from pathlib import Path

HTML = (Path(__file__).resolve().parents[3] / "web" / "voice.html").read_text(encoding="utf-8")


def test_capture_defaults_setzen_echounterdrueckung():
    voice = re.search(r"const VH_MIC_VOICE = \{([^}]*)\}", HTML)
    assert voice, "VH_MIC_VOICE fehlt"
    for k in ("echoCancellation", "noiseSuppression", "autoGainControl"):
        assert re.search(rf"\b{k}:\s*true\b", voice.group(1)), k
    fn = re.search(r"function vhMicCaptureDefaults\(\) \{([^\n]*)\}", HTML)
    assert fn and fn.group(1).count("...VH_MIC_VOICE") == 2   # mit und ohne Geräte-ID
    assert "audioCaptureDefaults: vhMicCaptureDefaults()" in HTML
