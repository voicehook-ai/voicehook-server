"""E2E (headless Chromium): vh.visual im Experimental-Ring (PR 177 → Lab).

Prüft über window.vhVisual (gleicher Weg wie ein Paket auf dem Datenkanal vh.visual):
  - Emotion tönt den Lab-Ring (uEmoK > 0,3 bei joy/arousal 0,8), neutral nimmt sie zurück
  - alle 13 Preset-Formen, Polygon, Pfad (M L Q C Z) und multi zeichnen (uShapeK > 0,9)
  - Label-Pille unter der Form: wer und wofür ("Delta · Ja oder nein", ohne label "Delta · Ablauf")
  - Schalter "Formen im Ring" aus → keine Form, Emotion tönt weiter
  - prefers-reduced-motion: keine Formen
  - nach 5 s Ruhe zurück zur Grundfarbe
  - 0 Console-Errors (404 /api ausgenommen)

Lauf: python3 tests/e2e/visual_lab.py      (Exit 0 = grün)
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exp_styles_check as E  # noqa: E402  (Server + API-Stubs teilen)

SHOTS = os.environ.get("VH_SHOTS")

CHECK_JS = r"""
async () => {
  const W = ms => new Promise(r => setTimeout(r, ms));
  const st = () => window.vhEmotion.state();
  const o = { bad: [] };
  // Emotion
  vhVisual({ v: 1, speaker: 'delta', emotion: { label: 'joy', arousal: 0.8 } }); await W(1200);
  o.joy = st(); if (!(o.joy.emoK > 0.3)) o.bad.push('joy tönt nicht: emoK ' + o.joy.emoK);
  vhVisual({ v: 1, speaker: 'delta', emotion: { label: 'neutral' } }); await W(1200);
  o.neutral = st(); if (o.neutral.emoK > 0.01) o.bad.push('neutral nimmt Tönung nicht zurück: ' + o.neutral.emoK);
  // Formen
  const shapes = window.vhEmotion.shapes.map(n => ({ type: 'preset', name: n }));
  shapes.push({ type: 'polygon', points: [[0.2, 0.8], [0.5, 0.2], [0.8, 0.8]], closed: true });
  shapes.push({ type: 'path', d: 'M0.1 0.5 Q0.5 0.1 0.9 0.5 C0.7 0.9 0.3 0.9 0.1 0.5 Z' });
  shapes.push({ type: 'multi', items: [{ type: 'preset', name: 'check' }, { type: 'preset', name: 'cross' }], label: 'Ja oder nein' });
  o.shapes = {};
  for (const sh of shapes) {
    vhVisual({ v: 1, speaker: 'delta', shape: Object.assign({ hold_ms: 900 }, sh) }); await W(700);
    const k = st().shapeK; o.shapes[sh.name || sh.type] = k;
    if (!(k > 0.9)) o.bad.push('Form ' + (sh.name || sh.type) + ' zeichnet nicht (shapeK ' + k + ')');
    if (sh.label) {
      const el = document.getElementById('vh-shape-label');
      o.label = el && { text: el.textContent, op: +el.style.opacity, hidden: el.hidden };
      if (!el || el.textContent !== 'Delta · ' + sh.label || el.hidden || !(+el.style.opacity > 0.5)) o.bad.push('Label fehlt: ' + JSON.stringify(o.label));
    }
    await W(2300);
  }
  // Ohne label: Herkunft + Art
  vhVisual({ v: 1, speaker: 'delta', shape: { type: 'preset', name: 'arrow_right', hold_ms: 900 } }); await W(700);
  o.arrowLabel = document.getElementById('vh-shape-label').textContent;
  if (o.arrowLabel !== 'Delta · Ablauf') o.bad.push('Pfeil-Label: ' + o.arrowLabel);
  await W(2300);
  // Schalter aus: keine Form
  document.getElementById('btn-shapes').click(); await W(100);
  vhVisual({ v: 1, speaker: 'delta', shape: { type: 'preset', name: 'heart', hold_ms: 900 } }); await W(700);
  o.offK = st().shapeK; if (o.offK > 0.01) o.bad.push('Schalter aus, Form trotzdem: ' + o.offK);
  document.getElementById('btn-shapes').click(); await W(100);
  if (localStorage.getItem('vh-shapes-v1') !== null) o.bad.push('Schalter an nicht gespeichert');
  return o;
}
"""

REST_JS = r"""
async () => {
  const W = ms => new Promise(r => setTimeout(r, ms));
  vhVisual({ v: 1, speaker: 'user', emotion: { label: 'sad', arousal: 0.5 } }); await W(1200);
  const a = window.vhEmotion.state().emoK; await W(6000);
  return { before: a, after: window.vhEmotion.state().emoK };
}
"""


def _page(browser, base, errs, reduced=False):
    ctx = browser.new_context(locale="de-DE", viewport={"width": 1280, "height": 800},
                              reduced_motion="reduce" if reduced else "no-preference")
    p = ctx.new_page()
    p.on("console", lambda m: errs.append(m.text) if m.type == "error" and "404" not in m.text else None)
    p.on("pageerror", lambda e: errs.append(str(e)))
    E._route(p)
    p.goto(f"{base}/voice.html?exp=1", wait_until="load")
    p.wait_for_function("() => { const f = document.getElementById('vh-exp-ring'); return !!(f && f.contentWindow.__lab && window.vhEmotion && window.vhEmotion.state().enabled); }", timeout=30000)
    time.sleep(1.5)
    return p


def main() -> int:
    srv, base = E._serve()
    errs: list[str] = []
    bad: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        p = _page(browser, base, errs)
        o = p.evaluate(CHECK_JS)
        bad += o["bad"]
        if SHOTS:
            p.evaluate("() => vhVisual({ v: 1, speaker: 'delta', emotion: { label: 'calm', arousal: 0.8 }, shape: { type: 'preset', name: 'heart', hold_ms: 4000, label: 'Danke' } })")
            time.sleep(1.2)
            p.screenshot(path=str(Path(SHOTS) / "visual-lab-heart.png"))
        r = p.evaluate(REST_JS)
        if not (r["before"] > 0.2 and r["after"] < 0.01):
            bad.append(f"Ruhe-Rückkehr fehlt: {r}")
        p2 = _page(browser, base, errs, reduced=True)
        k = p2.evaluate("async () => { vhVisual({ v: 1, speaker: 'delta', shape: { type: 'preset', name: 'heart' } }); await new Promise(r => setTimeout(r, 700)); return window.vhEmotion.state().shapeK; }")
        if k > 0.01:
            bad.append(f"reduced-motion zeichnet trotzdem (shapeK {k})")
        browser.close()
    srv.shutdown()
    if errs:
        bad.append(f"Console-Errors: {errs[:5]}")
    print(json.dumps({"shapes": o.get("shapes"), "joy": o.get("joy"), "label": o.get("label"), "rest": r}, ensure_ascii=False))
    if bad:
        print("ROT:")
        for b in bad:
            print("  -", b)
        return 1
    print("GRÜN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
