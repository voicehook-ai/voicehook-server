"""Merge-Logik "Meine Styles am Konto" (web/style-sync.js) über node --test.

Die Fälle stehen in tests/js/style_sync.test.cjs: Vereinigung nach ID, neuer gewinnt,
Konflikt -> beide behalten (Regel 2), Tombstone nur auf Abgeglichenes (Regel 3),
Lesefehler überschreibt nichts, Vorbelegung wird nie hochgeladen, Übernehmen geteilter
Styles mit Namenszusatz.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

JS_TEST = Path(__file__).parent / "js" / "style_sync.test.cjs"


def test_style_sync_merge_js():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    r = subprocess.run([node, "--test", "--test-reporter=tap", str(JS_TEST)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    assert "# fail 0" in r.stdout
