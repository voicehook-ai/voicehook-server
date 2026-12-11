"""E2E (headless Chromium): Im Musikmodus springt Zen nie automatisch ein.

Produktentscheidung 19.10.: "Zen springt rein, das musst du hinbekommen". Ursache: Im Call gibt es Musik nur über "Musik" im
Look-Panel, das war bloß eine Vorschau der Werte (Lab ohne Beat-Erkennung), und offene Panels (im Call immer da)
schalteten sie auf Zen.

Geprüft (voice.html?exp=1, gespeichert Zen dauerhaft wie beim Inhaber):
  - "Musik" im Look-Panel: Lab im Musikmodus (uMusic → 1), Bewegung voll (focusK 1)
  - Board, Log, Entscheidungen, Karten öffnen (einzeln und zusammen): Modus bleibt music, Bewegung voll
  - im Musikmodus Zen per Klick → zen; Musik per Klick → wieder music
  - Musikmodus der Seite (vh-mode-music) + gespeichertes Zen + Board → music
  - ohne Musik: gewähltes Normal bleibt bei offenem Panel (Produktentscheidung 20.10., kein Auto-Zen mehr)
  - 0 Console-Errors (404 /api ausgenommen)

Lauf: python3 tests/e2e/exp_music_no_autozen.py      (Exit 0 = grün)
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exp_styles_check as E  # noqa: E402

CHECK_JS = r"""
async () => {
  const W = ms => new Promise(r => setTimeout(r, ms));
  const L = document.getElementById('vh-exp-ring').contentWindow.__lab;
  const btn = m => document.querySelector('.vh-dpx-modes button[data-m=' + m + ']');
  const on = () => [...document.querySelectorAll('.vh-dpx-modes button.on')].map(b => b.dataset.m).join();
  const IDS = ['vh-opp-board', 'vh-opp-log', 'vh-opp-dec', 'vh-cards'];
  const show = (id, v) => { const e = document.getElementById(id); e.hidden = !v; e.style.display = v ? 'block' : ''; };
  const o = { bad: [], steps: [] };
  const expect = (what, m, full) => {
    const got = on(), k = L.focusK, mu = L.U.uMusic.value; o.steps.push(what + ': ' + got + ' focusK ' + k.toFixed(2) + ' uMusic ' + mu.toFixed(2));
    if (got !== m) o.bad.push(what + ': ' + got + ' statt ' + m);
    if (full && k < 0.99) o.bad.push(what + ': Bewegung gedämpft (focusK ' + k.toFixed(2) + ')');
    if (m === 'music' && mu < 0.95) o.bad.push(what + ': Lab nicht im Musikmodus (uMusic ' + mu.toFixed(2) + ')');
  };
  expect('Start (gespeichert Zen)', 'zen');
  btn('music').click(); await W(2000); expect('Musik im Look-Panel', 'music', true);
  for (const id of IDS) { show(id, true); await W(700); expect('Musik + ' + id, 'music', true); show(id, false); await W(300); }
  IDS.forEach(id => show(id, true)); await W(700); expect('Musik + alle Panels', 'music', true);
  btn('zen').click(); await W(800); expect('Zen-Klick in Musik', 'zen');
  btn('music').click(); await W(1500); expect('wieder Musik', 'music', true);
  IDS.forEach(id => show(id, false)); await W(500); expect('Panels zu', 'music', true);
  // Musikmodus der Seite + gespeichertes Zen
  btn('zen').click(); await W(300); btn('normal').click(); await W(300);
  localStorage.setItem('vh-exp-p-v1', JSON.stringify(Object.assign(JSON.parse(localStorage.getItem('vh-exp-p-v1') || '{}'), { work: true })));
  document.body.classList.add('vh-mode-music'); show('vh-opp-board', true); await W(2000);
  expect('Seiten-Musik + gespeichertes Zen + Board', 'music', true);
  document.body.classList.remove('vh-mode-music'); show('vh-opp-board', false); await W(500);
  // Ohne Musik: gewähltes Normal bleibt
  btn('normal').click(); await W(600); show('vh-opp-log', true); await W(700); expect('ohne Musik: Log auf', 'normal');
  show('vh-opp-log', false); await W(400);
  return o;
}
"""


def main() -> int:
    srv, base = E._serve()
    errs: list[str] = []
    with sync_playwright() as pw:
        b = pw.chromium.launch(
            args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
        )
        ctx = b.new_context(locale="de-DE", viewport={"width": 1280, "height": 800})
        ctx.add_init_script(
            "if (!sessionStorage.getItem('vh-t')) { sessionStorage.setItem('vh-t', '1'); localStorage.setItem('vh-exp-p-v1', JSON.stringify({ pm: 2, work: true, per: {} })); }"
        )
        p = ctx.new_page()
        p.on(
            "console",
            lambda m: errs.append(m.text) if m.type == "error" and "404" not in m.text else None,
        )
        p.on("pageerror", lambda e: errs.append(str(e)))
        E._route(p)
        p.goto(f"{base}/voice.html?exp=1", wait_until="load")
        p.wait_for_function(
            "() => { const f = document.getElementById('vh-exp-ring'); return !!(f && f.contentWindow.__lab && document.querySelector('.vh-dpx-modes')); }",
            timeout=30000,
        )
        time.sleep(1.5)
        o = p.evaluate(CHECK_JS)
        b.close()
    srv.shutdown()
    bad = o["bad"] + ([f"Console-Errors: {errs[:5]}"] if errs else [])
    print("\n".join(o["steps"]))
    if bad:
        print("ROT:")
        for x in bad:
            print("  -", x)
        return 1
    print("GRÜN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
