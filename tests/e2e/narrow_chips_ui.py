"""E2E: schmales Layout (html.vh-narrow), 12 Agenten mit 40-Zeichen-Namen, 640 px, Zoom 125 %.

Produktentscheidung 23.10.2026: Spalte der Agenten-Chips lief im schmalen Modus über. Erwartet: Chips umbrechen oder kürzen
(Ellipse, voller Name im title), kein horizontaler Scroll, kein Chip ragt aus der Chip-Leiste (#vh-presence).
Lauf: uv run --with playwright python tests/e2e/narrow_chips_ui.py [shot_dir]   (Exit 0 = grün; auf origin/main ROT)
"""
from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from chip_row_axis import _join  # noqa: E402
from operator_alive_ui import _route, _serve, _start_call  # noqa: E402

N = 12
NAMES = [f"Agent{i:02d}-" + "x" * 32 for i in range(N)]   # je genau 40 Zeichen
assert all(len(n) == 40 for n in NAMES)

KEEP = """(ids) => { setInterval(() => { const r = window.lkRoom; ids.forEach(id => { const p = r.remoteParticipants.get(id);
  if (p) r.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ alive: true, idle_s: 1 })), p, 0, 'operator.alive'); }); }, 5000); }"""

GEO = """() => {
  const P = document.getElementById('vh-transcript-wrap').getBoundingClientRect();  // das Panel (Karte), in dem die Leiste steht
  const R = document.querySelector('#vh-presence > .vh-pres-r').getBoundingClientRect();
  const chips = [...document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot="agent"]')]
    .filter(e => getComputedStyle(e).display !== 'none');
  const bad = [];
  document.querySelectorAll('#vh-presence .vh-pres-chip, #vh-pres-plus').forEach(e => {
    if (getComputedStyle(e).display === 'none') return; const r = e.getBoundingClientRect();
    const rr = e.closest('.vh-pres-r'); let b = r;  // Chips im scrollenden Agenten-Bereich zählen mit dem sichtbaren Teil
    if (rr && e !== rr) { const q = rr.getBoundingClientRect(); if (r.top >= q.bottom || r.bottom <= q.top) return; }
    if (r.left < P.left - 0.5 || r.right > P.right + 0.5 || (!rr && r.bottom > P.bottom + 0.5)) bad.push([(e.textContent || '').trim().slice(0, 12), Math.round(r.left), Math.round(r.right), Math.round(r.bottom)]);
  });
  const colBad = (R.bottom > P.bottom + 0.5) ? [Math.round(R.bottom), Math.round(P.bottom)] : null;
  return { colBad, n: chips.length, sw: document.documentElement.scrollWidth, bsw: document.body.scrollWidth, iw: innerWidth,
           narrow: document.documentElement.classList.contains('vh-narrow'), P: [P.left, P.right].map(Math.round), bad,
           titled: chips.every(c => (c.title || c.querySelector('.vh-pres-label').title || '').includes('Agent')) }; }"""


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    fails: list[str] = []
    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w in (640, 700):
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": 800},
                                      device_scale_factor=1.25)
            page = ctx.new_page()
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            _start_call(page, base)
            ids = []
            for i, n in enumerate(NAMES):
                _join(page, f"ag-{i}-x{i}", n, "m")
                ids.append(f"ag-{i}-x{i}")
            page.evaluate(KEEP, ids)
            page.wait_for_timeout(500)
            g = page.evaluate(GEO)
            if not g["narrow"]:
                fails.append(f"{w}: html.vh-narrow fehlt")
            if g["n"] != N:
                fails.append(f"{w}: {g['n']} statt {N} Agenten-Chips sichtbar")
            if max(g["sw"], g["bsw"]) > g["iw"]:
                fails.append(f"{w}: horizontaler Scroll scrollWidth={g['sw']}/{g['bsw']} > innerWidth={g['iw']}")
            if g["bad"]:
                fails.append(f"{w}: Chips ausserhalb des Panels {g['P']}: {g['bad']}")
            if g["colBad"]:
                fails.append(f"{w}: Agenten-Spalte ragt unten aus dem Panel (Spalte, Panel) {g['colBad']}")
            print(w, g)
            if shot_dir and w == 640:
                page.screenshot(path=str(Path(shot_dir) / "schmal-chips-nachher.png"))
            ctx.close()
        if errors:
            fails.append(f"Console-Errors: {errors}")
        browser.close()
    srv.shutdown()
    for f in fails:
        print("FAIL", f)
    print("PASS" if not fails else "FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
