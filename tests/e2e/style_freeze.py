"""E2E (headless Chromium): Design-Freeze, Muster und kuratierte Styles rendern wie auf main.

Produktentscheidung 09.10. (#246): Weiche Verläufe gelten nur für Zufallsfarben. Bei Mustern und
kuratierten Styles darf sich NICHTS ändern. Dieser Test rendert jeden Style (alle
Grund-Kacheln und alle eingebauten Styles aus default-styles.js) auf einem Referenzstand
(Standard: origin/main) und auf dem Arbeitsstand und vergleicht:

  - Renderparameter (vhStyleState: Palette, Töne, Sättigung, Helligkeit, Muster, Punktgröße,
    Bewegung, Cluster, Zoom, ...) identisch
  - Farbpuffer aller Partikel (vhRingBuffers().c) nach 120 Simulationsschritten: größte
    Abweichung 0 (Toleranz FARB_TOL = 0, bitgleich)
  - Canvas-Bild (nur Canvas sichtbar): Anteil abweichender Pixel höchstens PIX_TOL

Determinismus: Math.random mit festem Startwert, performance.now eingefroren, und
requestAnimationFrame läuft nur, wenn der Test einen Schritt auslöst (feste 16,7 ms je
Bild). Damit sind zwei Läufe desselben Stands bitgleich (Kontrolle: Referenz gegen sich
selbst, VH_SELF=1).

Toleranz: Farbpuffer und Renderwerte exakt. Für das Bild PIX_TOL = 0: gleicher Farbpuffer
und gleiche Positionen ergeben in SwiftShader dasselbe Bild. Ein Zufallsstil (Würfel, fester
Seed) dient als Positivkontrolle: er darf abweichen (dort wirkt der Fix), das zeigt, dass
der Vergleich Unterschiede sieht.

Lauf: python3 tests/e2e/style_freeze.py               (Referenz = origin/main per git archive)
      VH_REF_WEB=/pfad/zu/main/web python3 tests/e2e/style_freeze.py
      VH_SELF=1  Referenz gegen sich selbst (Determinismus-Kontrolle)
"""

from __future__ import annotations

import functools
import http.server
import io
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from default_styles import VIEWPORTS, _errors, _route  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from style_isolation import GL_ARGS, PICK_JS, SEED_JS  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
WEB = Path(os.environ.get("VH_WEB") or ROOT / "web")
FARB_TOL = 0.0
# Bewusste Korrekturen gegenüber dem Referenzstand (Produktentscheidung 09.10.): diese Styles DÜRFEN abweichen
# und werden als Korrektur ausgewiesen; sie müssen gleich bleiben, sobald die Referenz sie enthält
# (dann zeigt der Test "gleich (Korrektur schon in Referenz)").
KORREKTUR = {"my:earth": "Cluster 0,06 -> 0,5: grobe Kontinente wie bis 08.10. (Grund-Kachel), Zoom 0,42 bleibt"}
# Bewusste Korrektur für ALLE Styles (Produktentscheidung 11.10.): Bewegung je vorgefertigtem Style
# max(vorher, 17 %) (17 % ist Reglerwert 0,30); ruhigere werden angehoben, bewegtere behalten
# ihren Wert. Die Referenz bekommt genau diesen einen Wert nach dem Kachel-Klick gesetzt (wie ein
# Ziehen am Regler, vor dem ersten Simulationsschritt), nur wenn er unter 0,30 liegt; alles andere
# bleibt bitgleich zu prüfen. Sobald die Referenz den Wert selbst trägt, ist das ein No-op.
# Puls (ring-pulse, neu 11.10.) gibt es in der Referenz nicht: Renderwert ringPulse wird nur auf
# dem Arbeitsstand gelesen und muss dem wirksamen Leuchten der Referenz entsprechen
# (max(ringFx, 0,375), vorher skalierte Leuchten den Ring); der Bildvergleich bleibt exakt.
KORR_FX = 0.30
SELF = bool(os.environ.get("VH_SELF"))
# Dieselbe Korrektur für die eingebauten Styles der Referenz schon beim Laden (Start-Style earth
# läuft vor dem Kachel-Klick, seine Bewegung prägt die Ausgangspositionen):
# fx-intensity -> max(vorher, 0,3).
KORR_DEF_JS = """(() => { let D;
  Object.defineProperty(window, 'VH_DEFAULT_STYLES', { configurable: true,
    get: () => D,
    set: (v) => { try { (v.items || []).forEach(it => { if (it.vals && it.vals['fx-intensity'] !== undefined) { const f = parseFloat(it.vals['fx-intensity']); if (!(f >= 0.3)) it.vals['fx-intensity'] = '0.3'; } }); } catch (_) {} D = v; } });
})();"""
KORR_FX_JS = """(v) => { const el = document.getElementById('fx-intensity');
  if (parseFloat(el.value) < v) { el.value = String(v); el.dispatchEvent(new Event('input', { bubbles: true })); }
  return parseFloat(el.value); }"""
PIX_TOL = 0.0
STEPS = 120

# Animation einfrieren: rAF nur auf Kommando, feste Uhr
FREEZE_JS = """(() => { let T = 1000, q = [], id = 0;
  performance.now = () => T;
  window.requestAnimationFrame = (cb) => { q.push(cb); return ++id; };
  window.cancelAnimationFrame = () => {};
  window.__vhStep = (n) => { for (let k = 0; k < n; k++) { T += 1000 / 60; const c = q; q = []; c.forEach(f => { try { f(T); } catch (e) { console.error(String(e)); } }); } };
})();"""

STYLES_JS = """() => [...document.querySelectorAll('#vh-design-panel .vh-dp-styles:not(.vh-dp-mine) .vh-dp-sw')]
  .filter(b => !b.hasAttribute('data-my'))
  .map(b => b.hasAttribute('data-def') ? 'my:' + (b.textContent || '').trim() : b.dataset.pal)"""

STATE_JS = """() => { const st = window.vhStyleState(); const o = {};
  for (const k of Object.keys(st)) if (k !== 'pal') o[k] = st[k];
  o.palJson = JSON.stringify(st.pal); return o; }"""

BUF_JS = """() => { const B = window.vhRingBuffers(); return { c: Array.from(B.c.subarray(0, B.n * 3)), n: B.n }; }"""


def _serve(web: Path):
    class H(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.split("?")[0] == "/":
                self.path = "/voice.html"
            return super().do_GET()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(H, directory=str(web)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _ref_web() -> tuple[Path, tempfile.TemporaryDirectory | None]:
    if os.environ.get("VH_REF_WEB"):
        return Path(os.environ["VH_REF_WEB"]), None
    tmp = tempfile.TemporaryDirectory()
    arch = subprocess.run(["git", "-C", str(ROOT), "archive", "origin/main", "web"], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", tmp.name], input=arch, check=True)
    return Path(tmp.name) / "web", tmp


def _render(browser, url: str, style: str, args: dict, rnd: bool = False, ref: bool = False) -> dict:
    ctx = browser.new_context(locale="de-DE", **args)
    ctx.add_init_script(SEED_JS)
    ctx.add_init_script(FREEZE_JS)
    if ref:
        ctx.add_init_script(KORR_DEF_JS)
    page = ctx.new_page()
    errs = _errors(page)
    _route(page)
    page.goto(url)
    for _ in range(200):
        page.evaluate("() => window.__vhStep(5)")
        if page.evaluate("() => !!(window.vhRingPerf && window.vhRingPerf.n > 10 && window.vhMyStyles)"):
            break
    if page.evaluate(PICK_JS, style) is None:
        raise AssertionError(f"Kachel {style} fehlt")
    if ref:   # Korrektur Bewegung max(vorher, 17 %) (KORR_FX) auf die Referenz
        page.evaluate(KORR_FX_JS, KORR_FX)
    if rnd:   # Positivkontrolle: Zufall mit festem Seed auf diesem Style
        page.evaluate("() => { let a = 7; window.vhApplyRandom(() => { a = (a * 16807) % 2147483647; return a / 2147483647; }, 'islands'); }")
    page.evaluate(f"() => window.__vhStep({STEPS})")
    st = page.evaluate(STATE_JS)
    buf = page.evaluate(BUF_JS)
    # nur der Ring-Canvas (CSS-Animationen der Oberfläche laufen in Echtzeit weiter)
    page.evaluate("() => document.querySelectorAll('body *').forEach(e => { e.style.visibility = e.tagName === 'CANVAS' ? 'visible' : 'hidden'; })")
    png = page.screenshot()
    ctx.close()
    return {"st": st, "c": np.asarray(buf["c"], dtype=np.float32), "png": png, "errs": errs}


def _cmp(a: dict, b: dict) -> tuple[list[str], float, float]:
    d = [f"{k}: {a['st'].get(k)} statt {v}" for k, v in b["st"].items() if a["st"].get(k) != v]
    dc = float(np.abs(a["c"] - b["c"]).max()) if a["c"].shape == b["c"].shape else float("inf")
    ia = np.asarray(Image.open(io.BytesIO(a["png"])).convert("RGB"), dtype=np.int16)
    ib = np.asarray(Image.open(io.BytesIO(b["png"])).convert("RGB"), dtype=np.int16)
    dp = float((np.abs(ia - ib).max(-1) > 0).mean()) if ia.shape == ib.shape else 1.0
    return d, dc, dp


def main() -> int:
    ref, tmp = _ref_web()
    cur = ref if os.environ.get("VH_SELF") else WEB
    s_ref, u_ref = _serve(ref)
    s_cur, u_cur = _serve(cur)
    args = VIEWPORTS[0][1]
    bad: list[str] = []
    rows: list[tuple[str, bool, str]] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=GL_ARGS)
        try:
            ctx = browser.new_context(**args)
            page = ctx.new_page()
            _route(page)
            page.goto(u_cur)
            page.wait_for_function("() => window.vhMyStyles", timeout=30000)
            styles = page.evaluate(STYLES_JS)
            ctx.close()
            for sty in styles:
                a, b = _render(browser, u_cur, sty, args), _render(browser, u_ref, sty, args, ref=not SELF)
                d, dc, dp = _cmp(a, b)
                # Puls (neu): muss dem wirksamen Leuchten der Referenz entsprechen (Ausdehnen gleich)
                rp_soll = max(float(b["st"].get("ringFx") or 0), 0.375)
                if not SELF and abs(float(a["st"].get("ringPulse", -1)) - rp_soll) > 1e-6:
                    d.append(f"ringPulse: {a['st'].get('ringPulse')} statt {rp_soll}")
                same = not d and dc <= FARB_TOL and dp <= PIX_TOL
                ok = (same or sty in KORREKTUR) and not a["errs"]
                mark = "ja" if same else ("Korrektur" if sty in KORREKTUR else "NEIN")
                rows.append((sty, ok, mark))
                print(f"  {sty:16s} main == Fix: {mark:9s}  Renderwerte {len(d)}  Farbe max {dc:.4g}  Pixel {dp:.4%}"
                      + (f"  ({KORREKTUR[sty]})" if sty in KORREKTUR and not same else ""))
                for x in d[:4]:
                    print("       ", x)
                if not ok:
                    bad.append(f"{sty}: {d[:3]} Farbe {dc} Pixel {dp} Fehler {a['errs'][:2]}")
            # Positivkontrolle: Zufall darf (auf dem Fix) abweichen, der Vergleich muss es sehen
            a, b = _render(browser, u_cur, "ice", args, rnd=True), _render(browser, u_ref, "ice", args, rnd=True, ref=not SELF)
            d, dc, dp = _cmp(a, b)
            print(f"  Kontrolle Zufall (Seed 7): Renderwerte {len(d)}  Farbe max {dc:.4g}  Pixel {dp:.4%}"
                  f"  -> {'abweichend' if dc > 0 else 'gleich'}")
        finally:
            browser.close()
            s_ref.shutdown()
            s_cur.shutdown()
            if tmp:
                tmp.cleanup()
    print("\n| Style | main == Fix |\n|---|---|")
    for sty, _ok, mark in rows:
        print(f"| {sty.replace('my:', '')} | {mark}{' (' + KORREKTUR[sty] + ')' if mark == 'Korrektur' else ''} |")
    for x in bad:
        print("FAIL", x)
    print("GRÜN" if not bad else f"ROT ({len(bad)})")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
