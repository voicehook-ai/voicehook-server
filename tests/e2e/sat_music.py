"""E2E (headless Chromium): Satelliten im Musikmodus des Experimental-Rings (Kick-Wurf mit Feder).

Produktentscheidung 18.10.: "die satelliten sind im music mode nicht mehr smart wie früher im alten modus" und
"auf den kick dieses schwingen gefällt mir gar nicht". Wie der klassische Ring (Chaos-Kick): jeder Kick stößt jeden
Satelliten in eine eigene Zufallsrichtung, gedämpft zurück ohne Nachschwingen, Aufblitzen.

Geprüft (voice.html?exp=1, Beat über __lab.beat):
  - Musik: Beat → Stoß > 0,4 binnen 0,1 s, kein Überschwingen (nie < 0), nach 1,5 s fast zurück (< 20 % der Spitze),
    Kick-Zähler (Richtung) springt je Beat weiter
  - Normal (Sprache): Beat ohne Wirkung (Ausschlag 0, Uniform 0)
  - Zen: Uniform uSatKick bleibt 0 (Fokus dämpft)
  - alle Styles: Musik-Parallaxe = 0,6 (Reglermaximum), Satellitentempo ≤ 0,3 in Normal/Musik/Zen
    (Produktentscheidung 18.10.), auch für eigene gespeicherte Werte (einmalige Migration r1810)
  - 0 Console-Errors (404 /api ausgenommen)

Lauf: python3 tests/e2e/sat_music.py      (Exit 0 = grün)
Normal/Zen bitgleich zu main: tests/e2e/ring_pixel_compare.py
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
  const o = { bad: [] };
  const track = async (ms) => { let mx = -9, mn = 9; const t0 = performance.now(); while (performance.now() - t0 < ms) { mx = Math.max(mx, L.satK); mn = Math.min(mn, L.satK); await W(16); } return { mx, mn }; };
  // Normal (Sprache)
  document.body.classList.remove('vh-mode-music'); await W(600);
  L.beat(1); o.normal = await track(400); o.normalU = L.U.uSatKick.value;
  if (o.normal.mx > 0.001 || o.normalU !== 0) o.bad.push('Normal reagiert: ' + JSON.stringify(o.normal) + ' U ' + o.normalU);
  // Musik
  document.body.classList.add('vh-mode-music'); await W(900);
  const n0 = L.U.uSatN.value; L.beat(1); const up = await track(100); const rest = await track(700); await W(800); o.after = L.satK; o.dn = L.U.uSatN.value - n0;
  o.music = { peak: +up.mx.toFixed(3), under: +rest.mn.toFixed(3), after: +o.after.toFixed(4) };
  if (!(up.mx > 0.4)) o.bad.push('Kick-Wurf zu schwach: ' + up.mx);
  if (rest.mn < 0) o.bad.push('schwingt über: ' + rest.mn);
  if (!(o.after < up.mx * 0.2)) o.bad.push('fällt nicht zurück: ' + o.after + ' (Spitze ' + up.mx + ')');
  if (o.dn !== 1) o.bad.push('Kick-Zähler nicht weiter: ' + o.dn);
  // Zen
  document.querySelector('.vh-dpx-modes button[data-m=zen]').click(); document.body.classList.remove('vh-mode-music'); await W(2500);
  L.beat(1); await W(100); o.zenU = L.U.uSatKick.value;
  if (Math.abs(o.zenU) > 1e-6) o.bad.push('Zen: uSatKick ' + o.zenU);
  document.querySelector('.vh-dpx-modes button[data-m=normal]').click(); await W(500);
  // Defaults je Style und Modus
  const a = L.api, btn = m => document.querySelector('.vh-dpx-modes button[data-m=' + m + ']');
  o.checked = 0;
  for (const m of ['normal', 'music', 'zen']) {
    if (m === 'music') document.body.classList.add('vh-mode-music'); else document.body.classList.remove('vh-mode-music');
    btn(m === 'music' ? 'normal' : m).click(); await W(900);
    for (const s of a.styles()) {
      const tile = document.querySelector('.vh-dpx-sw[data-exp="' + s.id + '"]'); if (!tile) continue;
      tile.click(); await W(60); o.checked++;
      if (a.get('satSpeed') > 0.3) o.bad.push(m + ' ' + s.id + ': satSpeed ' + a.get('satSpeed'));
      if (m === 'music' && a.get('parallax') !== 0.6) o.bad.push('music ' + s.id + ': parallax ' + a.get('parallax'));
    }
  }
  document.body.classList.remove('vh-mode-music'); btn('normal').click(); await W(500);
  o.store = JSON.parse(localStorage.getItem('vh-exp-p-v1')).per['style:fire'];
  if (!o.store || o.store.normal.satSpeed !== 0.1 || o.store.music.parallax !== 0.6 || o.store.music.satSpeed !== 0.2) o.bad.push('Migration eigener Werte: ' + JSON.stringify(o.store));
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
        # eigene Werte im Altstand (pm 2): müssen einmalig nach der Regel vom 18.10. wandern
        ctx.add_init_script(
            "if (!sessionStorage.getItem('vh-t')) { sessionStorage.setItem('vh-t', '1'); localStorage.setItem('vh-exp-p-v1', "
            "JSON.stringify({ pm: 2, per: { 'style:fire': { normal: { satSpeed: 0.8 }, music: { satSpeed: 0.2, parallax: 0.1 } } } })); }"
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
            "() => { const f = document.getElementById('vh-exp-ring'); return !!(f && f.contentWindow.__lab && f.contentWindow.__lab.beat && document.querySelector('.vh-dpx-modes')); }",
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
