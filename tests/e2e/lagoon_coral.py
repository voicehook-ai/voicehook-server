"""E2E (headless Chromium): Lagoon als Korallenwelt im Experimental-Ring.

Produktentscheidung 18.10. (Variante C): "lagoon noch magenta pixel reinmischen ... wie eine unterwasser korallenwelt".
Palette-Option sprinkle: einzelne Körner unabhängig vom Muster einfärben.

Geprüft (lab/, Partikelfarben aColB):
  - lagoon: 6–8 % Magenta-Körner, 1–3 % Koralle, Blau/Türkis bleibt Hauptfarbe
  - ohne sprinkle (earth, zebra): keine Magenta-Körner
  - 0 Console-Errors

Lauf: python3 tests/e2e/lagoon_coral.py      (Exit 0 = grün)
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exp_styles_check as E  # noqa: E402

SHARE_JS = r"""
async (id) => {
  window.__lab.api.style(id); await new Promise(r => setTimeout(r, 600));
  const a = window.__lab.aColB.array, n = a.length / 3; let mag = 0, cor = 0, blue = 0;
  for (let i = 0; i < n; i++) {
    const r = a[i*3], g = a[i*3+1], b = a[i*3+2], mx = Math.max(r, g, b) || 1;
    if (r / mx > 0.9 && r > g * 1.8 && b > r * 0.5) mag++;
    else if (r / mx > 0.9 && r > g * 1.5 && b <= r * 0.5) cor++;
    else if (b / mx > 0.9) blue++;
  }
  return { mag: mag / n, cor: cor / n, blue: blue / n };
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
        p = b.new_context(viewport={"width": 1280, "height": 800}).new_page()
        p.on("pageerror", lambda e: errs.append(str(e)))
        p.on(
            "console",
            lambda m: errs.append(m.text) if m.type == "error" and "404" not in m.text else None,
        )
        E._route(p)
        p.goto(f"{base}/lab/", wait_until="load")
        p.wait_for_function(
            "() => !!(window.__lab && window.__lab.api && window.__lab.aColB)", timeout=30000
        )
        time.sleep(1)
        res = {k: p.evaluate(SHARE_JS, k) for k in ["lagoon", "earth", "zebra"]}
        b.close()
    srv.shutdown()
    lg = res["lagoon"]
    if not (0.06 <= lg["mag"] <= 0.08 and 0.01 <= lg["cor"] <= 0.03 and lg["blue"] > 0.5):
        bad.append(f"lagoon Anteile: {lg}")
    for k in ["earth", "zebra"]:
        if res[k]["mag"] > 0.001:
            bad.append(f"{k} hat Magenta-Körner: {res[k]}")
    if errs:
        bad.append(f"Console-Errors: {errs[:5]}")
    print({k: {q: round(v, 3) for q, v in r.items()} for k, r in res.items()})
    if bad:
        print("ROT:")
        for x in bad:
            print("  -", x)
        return 1
    print("GRÜN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
