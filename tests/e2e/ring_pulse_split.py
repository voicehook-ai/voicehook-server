"""E2E (headless Chromium): Regler "Leuchten" und "Puls" getrennt (Produktentscheidung 11.10.).

Vorher skalierte "Leuchten" (ring-fx) den Ring mit (Tube-Inflate, Beat-Welle). Seit 11.10.
gibt es zwei Regler: "Leuchten" (ring-fx, nur Glow/Helligkeit) und "Puls" (ring-pulse, nur
Ausdehnen). Geprüft je Breite (1280, 390 Handy-Emulation) und je Style (Verlauf, Muster, Fell,
eingebauter Style):

  still    Leuchten max, Puls 0, Bewegung 0, lose Punkte 0: Leuchten wird über die ganze
           Messung immer wieder auf max gezogen (Vorschau-Ausschlag, wie ein Nutzer am Regler).
           Ring-Bounding-Box (Vordergrund-Pixel des Ring-Canvas, Breite und Höhe) ändert sich
           über die Zeit nicht (höchstens BOX_TOL px gegen das Bild vor dem ersten Ziehen).
  kontrolle  dasselbe mit Puls > 0 (Positivkontrolle): die Box ändert sich deutlich
           (mindestens BOX_MIN px), der Vergleich sieht also ein Ausdehnen.
  Gemessen wird auf der ganzen Seite, nur der Ring-Canvas sichtbar, Vordergrund = Abstand zur
  Hintergrundfarbe; Box = 0,2 %- und 99,8 %-Quantil der Vordergrund-Pixel je Achse (robust gegen Streupunkte).
  migration Alter State (vh-music-state-v3 ohne rp) und alter eigener Style (vals ohne
           ring-pulse): Puls = max(Leuchten, 0,375) = bisher wirksamer Wert, Leuchten unverändert.

Determinismus: performance.now eingefroren, requestAnimationFrame nur auf Kommando (feste
16,7 ms je Bild), Math.random mit festem Startwert. Nur der Ring-Canvas ist sichtbar.
0 Console-Errors (lokale /api-404 ausgenommen).

Lauf: python3 tests/e2e/ring_pulse_split.py           (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main  (Positivkontrolle: main ist rot, dort skaliert
      Leuchten den Ring)   VH_SHOTS=/verzeichnis  Bildserie je Fall (optional)
"""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from default_styles import VIEWPORTS, _errors, _route  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from style_freeze import FREEZE_JS, _serve  # noqa: E402
from style_isolation import GL_ARGS, PICK_JS, SEED_JS  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
WEB = Path(os.environ.get("VH_WEB") or ROOT / "web")
EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
SHOTS = os.environ.get("VH_SHOTS")
STYLES = [s for s in (os.environ.get("VH_STYLES") or "ice,lagoon,zebra,my:earth,my:fire").split(",") if s]
WIDTHS = {"1280-desktop", "390-mobile"}
FRAMES = 40          # gemessene Bilder je Fall
EVERY = 4            # Leuchten alle EVERY Bilder erneut auf max (Ausschlag hält an)
BOX_TOL = 2          # CSS-px: Rauschen der Punktverteilung an der Kante (Drehung), gemessen <= 2 px
BOX_MIN = 4          # CSS-px: Positivkontrolle muss mindestens so viel ausdehnen
PULSE_ON = 2.5

SET_JS = """(o) => { for (const [id, v] of Object.entries(o)) { const el = document.getElementById(id);
  el.value = String(v); el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true })); }
  return Object.fromEntries(Object.keys(o).map(id => [id, parseFloat(document.getElementById(id).value)])); }"""
# nur der Ring-Canvas (erster Canvas) sichtbar, ganze Seite gemessen
CANVAS_ONLY_JS = """() => { const ring = document.querySelector('canvas');
  document.querySelectorAll('body *').forEach(e => { if (e === ring) { e.style.visibility = 'visible'; return; }
    e.style.setProperty('visibility', 'hidden', 'important');
    if (!e.contains(ring)) e.style.setProperty('opacity', '0', 'important'); }); }"""


def _box(png: bytes) -> tuple[tuple[int, int, int, int], float]:
    im = np.asarray(Image.open(io.BytesIO(png)).convert("RGB"), dtype=np.int16)
    bg = np.median(np.concatenate([im[0], im[-1], im[:, 0], im[:, -1]]), axis=0)
    fg = np.abs(im - bg).sum(-1) > 60
    ys, xs = np.nonzero(fg)
    if len(xs) < 50:
        return (0, 0, 0, 0), 0.0
    lum = float(im[fg].mean())
    # robuste Box: 0,2 %- und 99,8 %-Quantil der Vordergrund-Pixel (einzelne Streupunkte zählen nicht)
    q = lambda a, t: int(round(float(np.percentile(a, t))))  # noqa: E731
    return (q(xs, 0.2), q(xs, 99.8), q(ys, 0.2), q(ys, 99.8)), lum


def _open(browser, url: str, args: dict, ls: dict | None = None):
    ctx = browser.new_context(locale="de-DE", **args)
    if ls:
        ctx.add_init_script("try {" + "".join(f"localStorage.setItem({json.dumps(k)}, {json.dumps(v)});" for k, v in ls.items()) + "} catch (_) {}")
    ctx.add_init_script(SEED_JS)
    ctx.add_init_script(FREEZE_JS)
    page = ctx.new_page()
    errs = _errors(page)
    _route(page)
    page.goto(url)
    for _ in range(200):
        page.evaluate("() => window.__vhStep(5)")
        if page.evaluate("() => !!(window.vhRingPerf && window.vhRingPerf.n > 10 && window.vhMyStyles)"):
            break
    return ctx, page, errs


def _series(browser, url: str, args: dict, style: str, pulse: float | None, ring: float, tag: str) -> dict:
    ctx, page, errs = _open(browser, url, args)
    if page.evaluate(PICK_JS, style) is None:
        raise AssertionError(f"Kachel {style} fehlt")
    base = {"fx-intensity": 0, "sat-amount": 0}
    has_pulse = page.evaluate("() => !!document.getElementById('ring-pulse')")
    if pulse is not None and has_pulse:
        base["ring-pulse"] = pulse
    page.evaluate(SET_JS, base)
    page.evaluate("() => window.__vhStep(240)")   # Ausschläge vom Stilwechsel abklingen lassen
    page.evaluate(CANVAS_ONLY_JS)
    b0, l0 = _box(page.screenshot())
    boxes, lums, shots = [], [], []
    for k in range(FRAMES):
        if k % EVERY == 0:
            page.evaluate(SET_JS, {"ring-fx": ring})   # Leuchten (erneut) ziehen: Vorschau-Ausschlag
        page.evaluate("() => window.__vhStep(1)")
        page.evaluate(CANVAS_ONLY_JS)   # auch später eingeblendete Elemente (Hinweise) ausblenden
        png = page.screenshot()
        bx, lm = _box(png)
        boxes.append(bx)
        lums.append(lm)
        if SHOTS and k < 8:
            shots.append(png)
    if SHOTS and shots:
        d = Path(SHOTS)
        d.mkdir(parents=True, exist_ok=True)
        ims = [Image.open(io.BytesIO(p)).convert("RGB") for p in shots]
        w, h = ims[0].size
        sheet = Image.new("RGB", (w * len(ims) // 2, h // 2))
        for i, im in enumerate(ims):
            sheet.paste(im.resize((w // 2, h // 2)), (i * w // 2, 0))
        sheet.save(d / f"pulse-{tag}.png")
    dpr = float(page.evaluate("() => devicePixelRatio"))
    ctx.close()
    # Größe der Box (Breite, Höhe): auf dem Handy verschiebt das Layout den Ring-Canvas während
    # der Messung senkrecht (vhRingLayout), das ist kein Ausdehnen und zählt nicht
    wh = lambda b: (b[1] - b[0], b[3] - b[2])  # noqa: E731
    dev = max(max(abs(a - b) for a, b in zip(wh(bx), wh(b0), strict=True)) for bx in boxes)
    return {"dev": dev / dpr, "b0": b0, "lum0": l0, "lum": float(np.mean(lums)), "errs": errs, "has_pulse": has_pulse}


MIG_STATE = '{"fx":"1","ring":"0.15","sat":"0.05","pc":"0.6","island":"0.6","hue":"0","bright":"1","size":"0.155","cl":"0.5","zoom":"","zv":2,"myz":"","palette":"ice","pcv":1,"pcp":null}'
MIG_MY = ('{"v":1,"items":[{"id":"mig1","name":"alt","t":1,"pal":"ice","palette":null,'
          '"vals":{"size":"0.12","brightness":"1","fx-intensity":"1","ring-fx":"1.5","sat-amount":"0.05","cluster":"0.5"},'
          '"n":8000,"zoom":null,"hd":true,"akku":"normal","akkuCustom":false,"img":""}]}')


def _migration(browser, url: str, args: dict) -> list[str]:
    bad = []
    ctx, page, errs = _open(browser, url, args, {"vh-look-v1": "8", "vh-music-state-v3": MIG_STATE, "vh-my-styles-v1": MIG_MY})
    st = page.evaluate("() => ({ ring: document.getElementById('ring-fx').value, rp: (document.getElementById('ring-pulse') || {}).value, s: window.vhStyleState() })")
    if st["ring"] != "0.15" or st["rp"] != "0.375" or st["s"].get("ringPulse") != 0.375:
        bad.append(f"Migration State: Leuchten {st['ring']} Puls {st['rp']} (erwartet 0.15 / 0.375)")
    page.evaluate("() => document.querySelector('#vh-dp-my .vh-dp-sw[data-my=\"mig1\"]').click()")
    st = page.evaluate("() => ({ ring: document.getElementById('ring-fx').value, rp: (document.getElementById('ring-pulse') || {}).value, s: window.vhStyleState(), it: localStorage.getItem('vh-my-styles-v1') })")
    if st["ring"] != "1.5" or st["rp"] != "1.5" or st["s"].get("ringPulse") != 1.5:
        bad.append(f"Migration eigener Style: Leuchten {st['ring']} Puls {st['rp']} (erwartet 1.5 / 1.5)")
    if '"ring-pulse"' in (st["it"] or ""):
        bad.append("Migration eigener Style: gespeichertes Item verändert (Sync-Format)")
    if errs:
        bad.append(f"Migration: Console-Errors {errs[:2]}")
    ctx.close()
    print(f"  Migration: {'grün' if not bad else 'ROT'}")
    return bad


def main() -> int:
    srv, url = _serve(WEB)
    bad: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=GL_ARGS)
        try:
            for label, args in VIEWPORTS:
                if label not in WIDTHS:
                    continue
                for sty in STYLES:
                    tag = f"{label.split('-')[0]}-{sty.replace('my:', 'my-')}"
                    still = _series(browser, url, args, sty, 0.0, 2.5, tag + "-puls0")
                    ctrl = _series(browser, url, args, sty, PULSE_ON, 2.5, tag + "-puls-an")
                    ok_still = still["dev"] <= BOX_TOL
                    ok_ctrl = ctrl["dev"] >= BOX_MIN
                    errs = still["errs"] + ctrl["errs"]
                    print(f"  {label:13s} {sty:10s} Puls 0: Box {still['dev']:4.1f} px  Puls {PULSE_ON}: Box {ctrl['dev']:4.1f} px"
                          f"  Box vorher {still['b0']}"
                          f"  -> {'grün' if ok_still and ok_ctrl and not errs else 'ROT'}")
                    if not ok_still:
                        bad.append(f"{label} {sty}: Leuchten max bei Puls 0 ändert die Box um {still['dev']} px")
                    if not ok_ctrl:
                        bad.append(f"{label} {sty}: Positivkontrolle Puls {PULSE_ON} ändert die Box nur um {ctrl['dev']} px")
                    if errs:
                        bad.append(f"{label} {sty}: Console-Errors {errs[:2]}")
                if label == "1280-desktop":
                    bad += _migration(browser, url, args)
        finally:
            browser.close()
            srv.shutdown()
    for x in bad:
        print("FAIL", x)
    if EXPECT_MAIN:
        print("wie erwartet rot (main)" if bad else "UNERWARTET grün auf main")
        return 0 if bad else 1
    print("GRÜN" if not bad else f"ROT ({len(bad)})")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
