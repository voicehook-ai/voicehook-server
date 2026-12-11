"""E2E (headless Chromium): Zen-Regler im Experimental-Ring mit engem Rahmen.

Produktentscheidung 18.10.: im Zen alle Regler bedienbar, "aber in einem maximal eingeschränkten Rahmen, sodass es nie so
wild wird wie im Normal-Modus"; Basis = heutige Zen-Werte (VH_EXP_STYLE_DEF, Stand 17.10. 15:30), keine Migration.

Geprüft (voice.html?exp=1, mehrere Styles):
  - Zen: jeder Regler hat einen engeren Bereich als in Normal (oder gleich, wenn schon am Rand), der Bereich
    umschließt die Zen-Basis; Regler ganz nach rechts → Wert = enges Maximum (wirkt, speichert in zen)
  - Zen: Musik-Ausschlag-Zeile ausgeblendet, Wert 0
  - zurück zu Normal: volle Bereiche, Musik-Ausschlag sichtbar
  - gespeicherte Zen-Werte außerhalb des Rahmens bleiben im Speicher unverändert
  - 0 Console-Errors (404 /api ausgenommen)

Lauf: python3 tests/e2e/exp_zen_sliders.py      (Exit 0 = grün)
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
  const L = document.getElementById('vh-exp-ring').contentWindow.__lab, a = L.api;
  const btn = m => document.querySelector('.vh-dpx-modes button[data-m=' + m + ']');
  const rows = () => [...document.querySelectorAll('.vh-dpx-box input[data-exp]')];
  const o = { bad: [], seen: 0 };
  const full = {}; btn('normal').click(); await W(900);
  for (const r of rows()) full[r.dataset.exp] = [+r.min, +r.max];
  for (const id of ['p:jarvis', 'style:fire', 'p:aurora']) {
    const tile = document.querySelector('.vh-dpx-sw[data-exp="' + id + '"]'); if (!tile) { o.bad.push('Kachel fehlt ' + id); continue; }
    btn('normal').click(); await W(700); tile.click(); await W(300);
    btn('zen').click(); await W(1500);
    for (const r of rows()) {
      const k = r.dataset.exp, [fmin, fmax] = full[k], mn = +r.min, mx = +r.max;
      if (k === 'musicPush') { if (!r.closest('.vh-dp-row').hidden) o.bad.push(id + ': Musik-Ausschlag im Zen sichtbar'); if (a.get(k) !== 0) o.bad.push(id + ': musicPush ' + a.get(k)); continue; }
      o.seen++;
      if (!(mn >= fmin && mx <= fmax && (mx - mn) <= (fmax - fmin) * 0.75)) o.bad.push(id + ' ' + k + ': Zen-Bereich nicht eng ' + [mn, mx] + ' von ' + [fmin, fmax]);
      if (!(a.get(k) >= mn - 1e-9 && a.get(k) <= mx + 1e-9) && k !== 'haloShare') o.bad.push(id + ' ' + k + ': Wert ' + a.get(k) + ' außerhalb ' + [mn, mx]);
    }
    const g = rows().find(r => r.dataset.exp === 'glow');
    g.value = g.max; g.dispatchEvent(new Event('input')); await W(200);
    if (Math.abs(a.get('glow') - +g.max) > 1e-6) o.bad.push(id + ': Leuchten am Anschlag ' + a.get('glow') + ' statt ' + g.max);
    const st = JSON.parse(localStorage.getItem('vh-exp-p-v1'));
    if (!(st.per[id] && st.per[id].zen && Math.abs(st.per[id].zen.glow - +g.max) < 1e-6)) o.bad.push(id + ': Zen-Wert nicht gespeichert');
    btn('normal').click(); await W(1200);
    for (const r of rows()) { const [fmin, fmax] = full[r.dataset.exp]; if (+r.min !== fmin || +r.max !== fmax) o.bad.push(id + ' ' + r.dataset.exp + ': Normal-Bereich nicht voll ' + [r.min, r.max]); }
    const mp = rows().find(r => r.dataset.exp === 'musicPush');
    if (mp && mp.closest('.vh-dp-row').hidden) o.bad.push(id + ': Musik-Ausschlag in Normal ausgeblendet');
  }
  o.kept = JSON.parse(localStorage.getItem('vh-exp-p-v1')).per['style:lava'];
  if (!o.kept || o.kept.zen.size !== 55) o.bad.push('gespeicherter Zen-Wert verändert: ' + JSON.stringify(o.kept));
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
            "if (!sessionStorage.getItem('vh-t')) { sessionStorage.setItem('vh-t', '1'); localStorage.setItem('vh-exp-p-v1', "
            "JSON.stringify({ pm: 2, per: { 'style:lava': { zen: { size: 55 } } } })); }"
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
            "() => { const f = document.getElementById('vh-exp-ring'); return !!(f && f.contentWindow.__lab && document.querySelector('.vh-dpx-box input[data-exp]')); }",
            timeout=30000,
        )
        time.sleep(1.5)
        o = p.evaluate(CHECK_JS)
        b.close()
    srv.shutdown()
    bad = o["bad"] + ([f"Console-Errors: {errs[:5]}"] if errs else [])
    print({"geprüfte Regler": o["seen"], "lava zen": o.get("kept")})
    if bad:
        print("ROT:")
        for x in bad:
            print("  -", x)
        return 1
    print("GRÜN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
