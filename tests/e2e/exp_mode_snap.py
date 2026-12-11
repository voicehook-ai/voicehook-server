"""E2E (headless Chromium): Moduswechsel im Experimental-Ring sofort, Zen-Übergang 0,5 s.

Produktentscheidung 18.10.: "wechseln sofort durchführen bei zen mode ganz kurze transition 0,5 sek".
Vorher: Takt 400 ms + weiches Abbremsen (~1,2 s bis fast fertig).

Geprüft (voice.html?exp=1):
  - Klick Zen/Normal/Musik: Knopf-Markierung und Lab-Fokus sofort (≤ 60 ms)
  - Zen-Übergang: nach 0,25 s mittendrin, nach 0,6 s fertig (focusK 0,125 bzw. zurück 1)
  - Panel öffnen ändert den gewählten Modus nicht (Produktentscheidung 20.10., kein Auto-Zen mehr)
  - 0 Console-Errors (404 /api ausgenommen)

Lauf: python3 tests/e2e/exp_mode_snap.py      (Exit 0 = grün)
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
  const o = { bad: [] };
  btn('normal').click(); await W(1200);
  btn('zen').click(); await W(50);
  o.zen50 = { on: on(), k: +L.focusK.toFixed(3) };
  if (o.zen50.on !== 'zen') o.bad.push('Zen-Knopf nicht sofort: ' + o.zen50.on);
  await W(200); o.zen250 = +L.focusK.toFixed(3);
  if (!(o.zen250 < 0.9 && o.zen250 > 0.2)) o.bad.push('Zen nach 0,25 s nicht mittendrin: ' + o.zen250);
  await W(350); o.zen600 = +L.focusK.toFixed(3);
  if (Math.abs(o.zen600 - 0.125) > 0.002) o.bad.push('Zen nach 0,6 s nicht fertig: ' + o.zen600);
  btn('normal').click(); await W(50);
  if (on() !== 'normal') o.bad.push('Normal-Knopf nicht sofort: ' + on());
  await W(550); o.norm600 = +L.focusK.toFixed(3);
  if (Math.abs(o.norm600 - 1) > 0.002) o.bad.push('Normal nach 0,6 s nicht fertig: ' + o.norm600);
  btn('music').click(); await W(50);
  if (on() !== 'music') o.bad.push('Musik-Knopf nicht sofort: ' + on());
  btn('normal').click(); await W(800);
  const bd = document.getElementById('vh-opp-board'); bd.hidden = false; bd.style.display = 'block'; await W(250);
  o.panel = on(); if (o.panel !== 'normal') o.bad.push('Panel ändert gewählten Modus: ' + o.panel);
  bd.hidden = true; bd.style.display = ''; await W(300);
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
        p = b.new_context(locale="de-DE", viewport={"width": 1280, "height": 800}).new_page()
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
    print({k: v for k, v in o.items() if k != "bad"})
    if bad:
        print("ROT:")
        for x in bad:
            print("  -", x)
        return 1
    print("GRÜN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
