"""E2E (headless Chromium): Fellmuster folgt dem Cluster-Wert auch ohne Ziehen.

Zusammenspiel #190 (vhStyleBaseReset setzt Cluster ohne Events) und #191 (Cluster baut
Fellmuster erst beim Loslassen, change): eigene Styles (loadMy) und "Zurücksetzen" setzen
den Regler per input-Event. Ohne change blieb das Fellmuster des Grundwerts stehen (integ/s2
vor dem Fix: crockodile, fur, garden je ~61 % der Partikel mit anderer Farbe als nach einem
Neubau).

Messung: Farbpuffer der Partikel (vhRingBuffers) 1,5 s nach der Aktion gegen den Puffer nach
einem erzwungenen Neubau (change am Cluster-Regler, wie Loslassen). Anteil der Partikel mit
Farbabweichung > 0,05 muss <= TOL sein. Negativkontrolle: Neubau gegen Neubau = 0.
0 Console-Errors (404 /api ausgenommen).

Lauf: python3 tests/e2e/fur_cluster_load.py   (Exit 0 = grün)
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from default_styles import _errors, _load, _open_panel, _route, _serve  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

GL_ARGS = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
TOL = 0.02
COLORS = "() => { const r = window.vhRingBuffers(); return Array.from(r.c.slice(0, r.n * 3)); }"
REBUILD = "() => document.getElementById('cluster').dispatchEvent(new Event('change', { bubbles: true }))"
MY = (
    "(nm) => [...document.querySelectorAll('#vh-design-panel .vh-dp-sw[data-def]')]"
    ".find(x => (x.textContent || '').trim() === nm).click()"
)
# eingebauter Fell-Style, Cluster gezogen und losgelassen, dann "Zurücksetzen"
RESET = """() => {
  document.querySelector('#vh-design-panel .vh-dp-sw[data-pal="tiger"]:not([data-my]):not([data-def])').click();
  const el = document.getElementById('cluster'); el.value = '1';
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
  document.getElementById('vh-dp-reset').click();
}"""


def _diff(a: list, b: list) -> float:
    x, y = np.array(a).reshape(-1, 3), np.array(b).reshape(-1, 3)
    n = min(len(x), len(y))
    return float((np.abs(x[:n] - y[:n]).max(1) > 0.05).mean())


def run() -> int:
    srv, base = _serve()
    bad: list[str] = []
    cases = [("my:crockodile", MY, "crockodile"), ("my:fur", MY, "fur"),
             ("my:garden", MY, "garden"), ("reset:tiger", RESET, None)]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=GL_ARGS)
        for label, js, arg in cases:
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            errs = _errors(page)
            _route(page)
            _load(page, base)
            _open_panel(page)
            page.evaluate(js, arg) if arg else page.evaluate(js)
            time.sleep(1.5)
            a = page.evaluate(COLORS)
            page.evaluate(REBUILD)
            time.sleep(1.5)
            b = page.evaluate(COLORS)
            page.evaluate(REBUILD)
            time.sleep(1.5)
            c = page.evaluate(COLORS)
            st = page.evaluate("() => { const s = vhStyleState(); return [s.cluster, s.spatial]; }")
            d1, d0 = _diff(a, b), _diff(b, c)
            print(f"  {label:14s} cluster={st[0]} spatial={st[1]} aktion->neubau={d1:.3f} neubau->neubau={d0:.3f}")
            if not st[1]:
                bad.append(f"{label}: kein Fell-Style")
            if d1 > TOL:
                bad.append(f"{label}: Fellmuster veraltet ({d1:.3f} > {TOL})")
            if d0 > TOL:
                bad.append(f"{label}: Negativkontrolle instabil ({d0:.3f})")
            bad += [f"{label}: console {e}" for e in errs]
            ctx.close()
        browser.close()
    srv.shutdown()
    for b in bad:
        print("FAIL", b)
    print("OK" if not bad else f"{len(bad)} Fehler")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(run())
