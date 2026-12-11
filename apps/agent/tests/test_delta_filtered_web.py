"""Gefiltert im Aktivitätslog (stille Caps, Produktentscheidung 10.11.; Topic delta.filtered von Remo #924).

Logik in tests/js/delta_filtered.test.cjs (node --test): Besitzer sieht Eintrag mit Grund, Nicht-Besitzer
sieht nichts, unbekannter Grund bleibt sichtbar. Hier zusätzlich die Verdrahtung in voice.html/en.html und
dass jeder Grund aus outfilter.py ein deutsches und englisches Label hat.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / "web"
JS_TEST = Path(__file__).parent / "js" / "delta_filtered.test.cjs"


def _src(name: str = "voice.html") -> str:
    return (WEB / name).read_text()


def test_delta_filtered_js():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    r = subprocess.run([node, "--test", str(JS_TEST)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    assert "# fail 0" in r.stdout or "ℹ fail 0" in r.stdout


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_script_loaded(page):
    assert '<script src="/delta-filtered.js"></script>' in _src(page)


def test_topic_only_from_worker_and_owner():
    src = _src()
    i = src.index("if (topic === 'delta.filtered') {")
    body = src[i:src.index("return;", i)]
    assert "vhPresenceSlotForP(participant) === 'voice-ai'" in body
    assert "owner: vhFiltOwner(room)" in body
    own = src[src.index("function vhFiltOwner("):src.index("function vhFiltInto(")]
    assert "a['vh.owner'] === '1'" in own


def test_section_in_activity_log_folded():
    src = _src()
    log = src[src.index("if (!pl.hidden) {"):src.index("function vhOppSet(")]
    assert "vhFiltInto(body);" in log
    into = src[src.index("function vhFiltInto("):src.index("function vhOppShown(")]
    assert "vhSecFold(sec, who, 'log', '\\tfilt', true)" in into   # Standard zu, 1 Klick auf
    assert "vhT('filt.title', { n: v.n })" in into and "filt.more" in into


def test_every_outfilter_reason_has_labels():
    of = (ROOT / "apps" / "agent" / "outfilter.py").read_text()
    reasons = set(re.findall(r'self\._(?:drop|report)\("([a-z_]+)', of))
    reasons |= {m.split(":")[0] for m in re.findall(r'self\._drop\("([a-z_]+):', of)}
    reasons |= set(re.findall(r'self\._drop\("([a-z_]+)" if', of)) | set(re.findall(r'else "([a-z_]+)", core\)', of))
    assert {"dedupe", "leak", "invented", "cannot", "no_info"} <= reasons
    js = (WEB / "delta-filtered.js").read_text()
    src = _src()
    for r in reasons:
        assert f"'{r}'" in js, r
        assert src.count(f"'filt.r.{r}':") == 2, r   # DE und EN


def test_texts_without_dashes():
    src = _src()
    for blk in re.findall(r"'filt\.[\w.]+': '([^']*)'", src):
        assert "–" not in blk and "—" not in blk
