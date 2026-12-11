"""linkify.js: eigene Links nur mit Origin als Referer (Funnel PR B, Prüfung #1010), über node --test."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

JS_TEST = Path(__file__).parent / "js" / "linkify_origin.test.cjs"


def test_linkify_origin_node():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    r = subprocess.run([node, "--test", str(JS_TEST)], capture_output=True, text=True, timeout=120, check=False)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
