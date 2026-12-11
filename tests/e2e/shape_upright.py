"""E2E (headless Chromium): Formen im Ring stehen immer aufrecht, auch nach langer Ringdrehung.

Produktentscheidung 19.10. (Live-Call): Haus per Pfad gezeichnet, "oben und unten sind nicht korrekt, es zeigt seitlich".
Ursache: Formen lagen in Ring-Koordinaten und drehten mit der langsamen Ringdrehung (rig.rotation.z = t·0,006,
nach ~4,4 min 90°) mit. Jetzt dreht der Shader (uRigRot) und die Etikett-Position dagegen.

Geprüft (voice.html?exp=1):
  - Shader bekommt die Ringdrehung (uRigRot = rig.rotation.z), auch nach 262 s Vorspulen (~90°)
  - Pfeil nach oben: Etikett bleibt mittig unter der Form (x wie bei 0°, ± 2 % der Breite), auch nach 90°
  - Haus aus 2 Pfaden (CLI-Beispiel) wird gezeichnet
  - Diagramm aus 5 Pfaden (Achsen, 3 Balken, Trendlinie) wird gezeichnet (vorher max 4)
  - Bilder: VH_SHOTS=/verzeichnis (optional, Sichtprüfung)

Lauf: python3 tests/e2e/shape_upright.py      (Exit 0 = grün)
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exp_styles_check as E  # noqa: E402

SHOTS = os.environ.get("VH_SHOTS")
HOUSE = "{type:'multi',items:[{type:'path',d:'M0.2,0.8 L0.2,0.45 L0.5,0.2 L0.8,0.45 L0.8,0.8 Z'},{type:'path',d:'M0.42,0.8 L0.42,0.6 L0.58,0.6 L0.58,0.8'}],hold_ms:2000}"
CHART = (
    "{type:'multi',label:'Umsatz',hold_ms:2000,items:[{type:'path',d:'M0.1 0.1 L0.1 0.9 L0.9 0.9'},"
    "{type:'path',d:'M0.2 0.9 L0.2 0.6 L0.3 0.6 L0.3 0.9'},{type:'path',d:'M0.45 0.9 L0.45 0.45 L0.55 0.45 L0.55 0.9'},"
    "{type:'path',d:'M0.7 0.9 L0.7 0.3 L0.8 0.3 L0.8 0.9'},{type:'path',d:'M0.15 0.7 L0.5 0.5 L0.85 0.25'}]}"
)
LABEL = "() => { const e = document.getElementById('vh-shape-label'); const r = e.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top, op: +e.style.opacity, t: e.textContent }; }"


def main() -> int:
    srv, base = E._serve()
    errs: list[str] = []
    bad: list[str] = []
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
            "() => { const f = document.getElementById('vh-exp-ring'); return !!(f && f.contentWindow.__lab && window.vhVisual); }",
            timeout=30000,
        )
        time.sleep(1.5)
        lab = "document.getElementById('vh-exp-ring').contentWindow.__lab"
        labels = {}
        for adv in (0, 262):
            if adv:
                p.evaluate(f"() => {lab}.advance({adv})")
                time.sleep(0.5)
            rot = p.evaluate(f"() => {lab}.U.uRigRot.value")
            if adv and not (1.4 < rot < 1.8):
                bad.append(f"uRigRot nach {adv} s: {rot:.3f} (erwartet ~1,57)")
            p.evaluate(
                "() => vhVisual({ v: 1, speaker: 'delta', shape: { type: 'preset', name: 'arrow_up', hold_ms: 2000 } })"
            )
            time.sleep(1.2)
            labels[adv] = p.evaluate(LABEL)
            if SHOTS:
                p.screenshot(path=str(Path(SHOTS) / f"shape-upright-{adv}.png"))
            time.sleep(2.5)
        l0, l1 = labels[0], labels[262]
        if abs(l1["x"] - l0["x"]) > 1280 * 0.02 or l1["op"] < 0.5:
            bad.append(f"Etikett nach 90° nicht mittig unter der Form: {l0} → {l1}")
        for name, sh in (("Haus", HOUSE), ("Diagramm", CHART)):
            ok = p.evaluate(f"() => vhVisual({{ v: 1, speaker: 'delta', shape: {sh} }})")
            time.sleep(0.9)
            k = p.evaluate("() => window.vhEmotion.state().shapeK")
            if not ok or k < 0.9:
                bad.append(f"{name} nicht gezeichnet (shapeK {k})")
            if SHOTS:
                p.screenshot(path=str(Path(SHOTS) / f"shape-{name.lower()}.png"))
            time.sleep(3.5)
        b.close()
    srv.shutdown()
    if errs:
        bad.append(f"Console-Errors: {errs[:5]}")
    print({"label_0": labels.get(0), "label_90": labels.get(262)})
    if bad:
        print("ROT:")
        for x in bad:
            print("  -", x)
        return 1
    print("GRÜN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
