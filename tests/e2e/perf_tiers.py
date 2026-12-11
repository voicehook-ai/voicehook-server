"""E2E (headless Chromium): Leistungsstufen des Experimental-Rings (Qualitätsleiste → Lab).

Geprüft (voice.html?exp=1, 1280x800, Pixeldichte 2):
  - ohne Klick: ultra (volle Partikelzahl, Pixeldichte 1,5, kein Deckel) = heutiger Look
  - Klick Normal → mid (73 % Partikel, Pixeldichte 1,25, 60-fps-Deckel), Eco → eco (40 %, 1,0, 30 fps),
    Ultra → wieder ultra; Hoch → ultra
  - gewählte Stufe gespeichert (vh-akku-v1) und nach Neuladen wieder aktiv
  - klassischer Canvas im Experimental-Modus: Zeichenpuffer winzig (≤ 2 px), CSS-Größe bleibt
  - Zen: höchstens 30 Bilder/s in jeder Stufe (Produktentscheidung 18.10. Entscheidung #16), Partikelzahl bleibt voll
  - Lab misst die Last selbst (api.perf: CPU-ms, GPU-ms, fps) für die Akku-Anzeige
  - 0 Console-Errors (404 /api ausgenommen)

Lauf: python3 tests/e2e/perf_tiers.py      (Exit 0 = grün)
Ultra pixelgleich zu main: tests/e2e/ring_pixel_compare.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exp_styles_check as E  # noqa: E402

STATE = """() => { const f = document.getElementById('vh-exp-ring'); const a = f && f.contentWindow.__lab && f.contentWindow.__lab.api;
  const cv = document.querySelector('canvas'); const r = cv.getBoundingClientRect();
  return a && a.tier ? Object.assign(a.tier(), { cvW: cv.width, cvH: cv.height, cssW: Math.round(r.width), count: f.contentWindow.__lab.P.count }) : null; }"""


def _wait(p):
    p.wait_for_function(
        "() => { const f = document.getElementById('vh-exp-ring'); const a = f && f.contentWindow.__lab && f.contentWindow.__lab.api; return !!(a && a.tier && document.querySelector('[data-akku=eco]')); }",
        timeout=30000,
    )
    time.sleep(1.0)


def main() -> int:
    srv, base = E._serve()
    errs: list[str] = []
    bad: list[str] = []
    with sync_playwright() as pw:
        b = pw.chromium.launch(
            args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
        )
        ctx = b.new_context(
            locale="de-DE", viewport={"width": 1280, "height": 800}, device_scale_factor=2
        )
        p = ctx.new_page()
        p.on(
            "console",
            lambda m: errs.append(m.text) if m.type == "error" and "404" not in m.text else None,
        )
        p.on("pageerror", lambda e: errs.append(str(e)))
        E._route(p)
        p.goto(f"{base}/voice.html?exp=1", wait_until="load")
        _wait(p)
        p.evaluate(
            "() => document.getElementById('vh-exp-ring').contentWindow.__lab.api.tierAuto(false)"
        )
        s = p.evaluate(STATE)
        if not (
            s["tier"] == "ultra"
            and s["drawN"] == s["count"]
            and s["dpr"] == 1.5
            and s["capMs"] == 0
        ):
            bad.append(f"Start nicht ultra: {s}")
        if not (s["cvW"] <= 2 and s["cvH"] <= 2 and s["cssW"] == 1280):
            bad.append(f"klassischer Canvas nicht 1x1 / CSS-Größe verändert: {s}")
        want = {
            "normal": ("mid", 0.73, 1.25, 1000 / 60 - 4),
            "eco": ("eco", 0.4, 1.0, 1000 / 30 - 4),
            "ultra": ("ultra", 1, 1.5, 0),
            "high": ("ultra", 1, 1.5, 0),
        }
        for k, (t, n, dpr, cap) in want.items():
            p.evaluate("(k) => document.querySelector('[data-akku=' + k + ']').click()", k)
            time.sleep(0.4)
            s = p.evaluate(STATE)
            if not (
                s["tier"] == t
                and s["max"] == int(s["count"] * n)
                and abs(s["dpr"] - dpr) < 1e-9
                and abs(s["capMs"] - cap) < 1e-6
            ):
                bad.append(f"{k} → {s}, erwartet {t}/{n}/{dpr}/{cap:.2f}")
        p.evaluate("() => document.querySelector('[data-akku=eco]').click()")
        p.reload(wait_until="load")
        _wait(p)
        s = p.evaluate(STATE)
        if s["tier"] != "eco":
            bad.append(f"Wahl nicht gespeichert: nach Neuladen {s['tier']} statt eco")
        p.evaluate("() => document.querySelector('[data-akku=ultra]').click()")
        time.sleep(2)
        p.evaluate("() => document.querySelector('.vh-dpx-modes button[data-m=zen]').click()")
        time.sleep(3)
        z = p.evaluate(
            "() => { const L = document.getElementById('vh-exp-ring').contentWindow.__lab; return { cap: L.zenCapMs, t: L.api.tier() }; }"
        )
        if not (
            z["cap"] and abs(z["cap"] - (1000 / 30 - 4)) < 1e-6 and z["t"]["drawN"] == z["t"]["max"]
        ):
            bad.append(f"Zen-Deckel/Partikel: {z}")
        p.evaluate("() => document.querySelector('.vh-dpx-modes button[data-m=normal]').click()")
        pf = p.evaluate(
            "() => document.getElementById('vh-exp-ring').contentWindow.__lab.api.perf()"
        )
        if not (pf["n"] > 30 and pf["fps"] > 0 and pf["cpuMs"] > 0):
            bad.append(f"Lab-Lastmessung fehlt: {pf}")
        b.close()
    srv.shutdown()
    if errs:
        bad.append(f"Console-Errors: {errs[:5]}")
    if bad:
        print("ROT:")
        for x in bad:
            print("  -", x)
        return 1
    print("GRÜN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
