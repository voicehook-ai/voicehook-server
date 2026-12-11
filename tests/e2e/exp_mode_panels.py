"""E2E (headless Chromium): Modus-Regel bei Panels im Experimental-Ring + Musik-Effekte-Schalter.

Produktentscheidung 20.10. (ersetzt das Auto-Zen vom 18.10.): Jeder frisch geöffnete Call startet in Zen. Panels (Board,
Aktivität/Log, Entscheidungen, Karten) ändern den Modus nicht; die Wahl des Nutzers bleibt für den Call.

Geprüft (voice.html?exp=1):
  - Start: zen
  - je Panel: Klick Normal · öffnen → normal (auch mit zweitem Panel) · alle zu → normal · wieder öffnen → normal ·
    Klick Musik → music bleibt (auch mit zweitem Panel) · Klick Zen · alle zu → zen · öffnen → zen
  - Musik-Effekte im Call (#vh-dp-callfx-row) im Experimental-Modus ausgeblendet, klassisch sichtbar
  - 0 Console-Errors (404 /api ausgenommen)

Lauf: python3 tests/e2e/exp_mode_panels.py      (Exit 0 = grün)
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
  const btn = m => document.querySelector('.vh-dpx-modes button[data-m=' + m + ']');
  const on = () => [...document.querySelectorAll('.vh-dpx-modes button.on')].map(b => b.dataset.m).join();
  const IDS = ['vh-opp-board', 'vh-opp-log', 'vh-opp-dec', 'vh-cards'];
  const show = (id, v) => { const e = document.getElementById(id); if (!e) return false; e.hidden = !v; e.style.display = v ? 'block' : ''; return true; };
  const o = { bad: [], steps: [] };
  const expect = (what, m) => { const got = on(); o.steps.push(what + ': ' + got); if (got !== m) o.bad.push(what + ': ' + got + ' statt ' + m); };
  expect('Start', 'zen');
  for (const id of IDS) {
    const other = IDS.find(x => x !== id);
    btn('normal').click(); await W(600);
    if (!show(id, true)) { o.bad.push('Panel fehlt: ' + id); continue; }
    await W(900); expect(id + ' auf (Normal gewählt)', 'normal');
    show(other, true); await W(900); expect(id + ' + ' + other + ' auf', 'normal');
    show(other, false); show(id, false); await W(900); expect(id + ' alle zu', 'normal');
    show(id, true); await W(900); expect(id + ' wieder auf', 'normal');
    btn('music').click(); await W(900); expect(id + ' Klick Musik', 'music');
    show(other, true); await W(900); expect(id + ' Musik + ' + other, 'music');
    btn('zen').click(); await W(900); expect(id + ' Klick Zen', 'zen');
    show(other, false); show(id, false); await W(900); expect(id + ' Zen alle zu', 'zen');
    show(id, true); await W(900); expect(id + ' Zen wieder auf', 'zen');
    show(id, false); await W(700);
  }
  const row = document.getElementById('vh-dp-callfx-row');
  o.callfxExp = row ? getComputedStyle(row).display : 'fehlt';
  if (o.callfxExp !== 'none') o.bad.push('Musik-Effekte-Zeile im Experimental-Modus sichtbar: ' + o.callfxExp);
  return o;
}
"""


def main() -> int:
    srv, base = E._serve()
    errs: list[str] = []
    bad: list[str] = []
    with sync_playwright() as pw:
        b = pw.chromium.launch(
            args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
        )
        ctx = b.new_context(locale="de-DE", viewport={"width": 1280, "height": 800})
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
        bad += o["bad"]
        p.evaluate("() => window.vhSetExp(false)")
        time.sleep(0.5)
        d = p.evaluate(
            "() => { const r = document.getElementById('vh-dp-callfx-row'); return r ? getComputedStyle(r).display : 'fehlt'; }"
        )
        if d == "none":
            bad.append("Musik-Effekte-Zeile im klassischen Modus ausgeblendet")
        p.evaluate("() => window.vhSetExp(true)")
        b.close()
    srv.shutdown()
    if errs:
        bad.append(f"Console-Errors: {errs[:5]}")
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
