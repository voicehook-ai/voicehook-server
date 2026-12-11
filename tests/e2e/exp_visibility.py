"""E2E (headless Chromium): Inhabers Design als Standard + experimentelle Animation rendert nur sichtbar.

Produktentscheidung 17.10.:
  1. Frischer Browser (leerer localStorage) = Inhabers Design: Sprechmodus, dark, experimentelle
     Animation an (Stil/Regler/Zoom = Code-Standard p:jarvis, #367); Laptop zusätzlich Akku ultra + HD,
     Handy behält die Geräte-Automatik (Akku). Bestandsnutzer bleiben unberührt.
  2. Delta-Chip (--vh-delta-color) in der Farbe des gewählten Stils, auch bei Exp (jarvis = #29d8ff)
     und nach dem Blättern.
  3. Sprechmodus: body.vh-mode-speech und JS-Zustand speech ohne gespeicherten Modus.
  4. Nur sichtbare Pixel rendern: Lab-iframe zeichnet nicht bei Overlay, Transkript-Vollbild,
     unsichtbarer Seite; klassischer Canvas zeichnet bei Exp nie. Handy: Lab auf ~30 fps gedeckelt.

Gezählt werden WebGL-Draw-Calls je Fenster (Init-Script in Hauptseite und Lab-iframe) und
CPU (CDP TaskDuration).

Lauf: python3 tests/e2e/exp_visibility.py                  (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main python3 tests/e2e/exp_visibility.py
      (nur Messung/Bericht, keine Prüfung: Vorher-Werte)
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(__file__))
from ring_visibility import SET_HIDDEN, _route, _serve, _task_ms  # noqa: E402

EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
WINDOW_S = 1.5
JARVIS_DELTA = "#29d8ff"   # p:jarvis: Delta = zweiter Farbstopp der Lab-Kachel
# Sollwert der Größe: Inhabers Jarvis-Normalwert aus VH_EXP_STYLE_DEF (pflegt das Lab, #403), nicht fest im Test
_SD = re.search(r"^const VH_EXP_STYLE_DEF = (\{.*\});$", Path(__file__).resolve().parents[2].joinpath("web", "voice.html").read_text(encoding="utf-8"), re.M)
JARVIS_SIZE = json.loads(_SD.group(1))["p:jarvis"]["normal"]["size"]
# Inhabers localStorage vom 17.10. (Vorher-Messung auf main: gleicher Zustand wie nachher)
INHABER = {
    "vh-mode-v1": "speech", "vh-theme-v1": "dark", "vh-hd-v1": "1", "vh-akku-v1": "ultra", "vh-akku-custom-v1": "1",
    "vh-exp-ring-v1": "1", "vh-look-v1": "8", "vh-phone-look-v1": "1",
    "vh-exp-p-v1": json.dumps({"style": "style:garden", "size": 12, "calm": 0.29, "twist": 0.102, "freqColor": 0.24,
                               "satSpeed": 0.54, "fxPunchAmt": 1.4, "haloShare": 0.15, "glow": 0.45, "musicPush": 0.36,
                               "zoomK": 4, "exposure": 1.15}),
    "vh-music-state-v3": json.dumps({"fx": "1", "ring": "1", "rp": "1", "sat": "0.05", "pc": "0.2", "island": "1", "hue": "0",
                                     "bright": "1", "size": "0.155", "cl": "1", "zoom": "", "zv": 2, "myz": 2.95,
                                     "palette": "ice", "pcv": 1, "pcp": None, "ub": [0.155, 0.55, 0.55]}),
}

COUNTER = """(() => {
  const K = window.__perfK = { draw: 0 };
  for (const C of [window.WebGLRenderingContext, window.WebGL2RenderingContext]) {
    if (!C) continue;
    for (const m of ['drawArrays', 'drawElements']) {
      const o = C.prototype[m];
      C.prototype[m] = function () { K.draw++; return o.apply(this, arguments); };
    }
  }
})();"""

OVERLAY_OPEN = """() => { const o = document.getElementById('vh-tuo');
    document.getElementById('vh-tuo-frame').src = '/aufladen?embed=1';
    o.hidden = false; void o.offsetWidth; o.classList.add('on'); }"""
OVERLAY_CLOSE = """() => { const o = document.getElementById('vh-tuo'); o.classList.remove('on'); o.hidden = true;
    document.getElementById('vh-tuo-frame').src = 'about:blank'; }"""


def _lab(page):
    for f in page.frames:
        if re.search(r"/lab/", f.url):
            return f
    return None


def _draws(page, secs: float = WINDOW_S) -> dict:
    lab = _lab(page)
    m0 = page.evaluate("() => window.__perfK.draw")
    l0 = lab.evaluate("() => window.__perfK.draw") if lab else 0
    time.sleep(secs)
    m1 = page.evaluate("() => window.__perfK.draw")
    l1 = lab.evaluate("() => window.__perfK.draw") if lab else 0
    return {"main": m1 - m0, "lab": l1 - l0}


def _lab_fps(page, secs: float = 3.0) -> float:
    lab = _lab(page)
    return lab.evaluate("""(s) => new Promise(res => { const U = window.__lab.U.uTime; let n = 0, last = U.value;
        const iv = setInterval(() => { if (U.value !== last) { n++; last = U.value; } }, 2);
        setTimeout(() => { clearInterval(iv); res(n / s); }, s * 1000); })""", secs)


def _open(browser, base, ctx_args, seed=None):
    ctx = browser.new_context(locale="de-DE", **ctx_args)
    ctx.add_init_script(COUNTER)
    if seed is not None:
        ctx.add_init_script("((s) => { if (location.pathname === '/' && !sessionStorage.__seeded) { sessionStorage.__seeded = 1;"
                            " for (const k in s) localStorage.setItem(k, s[k]); } })(" + json.dumps(seed) + ");")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    _route(page)
    page.goto(base + "/")
    page.wait_for_function("() => window.vhRingPerf", timeout=20000)
    return ctx, page, errors


def run_viewport(browser, base: str, label: str, ctx_args: dict) -> dict:
    ctx, page, errors = _open(browser, base, ctx_args, seed=INHABER if EXPECT_MAIN else None)
    cdp = ctx.new_cdp_session(page)
    cdp.send("Performance.enable")
    out: dict = {"label": label, "phone": page.evaluate("() => !!window.vhPhone")}
    try:
        page.wait_for_function("() => { const f = document.getElementById('vh-exp-ring'); return f && f.contentWindow.__lab && f.contentWindow.__lab.api; }", timeout=20000)
        out["exp"] = True
    except Exception:
        out["exp"] = False
    time.sleep(2.5)

    # 1+3: Defaults
    out["ls"] = page.evaluate("""() => Object.fromEntries(['vh-mode-v1','vh-theme-v1','vh-hd-v1','vh-akku-v1','vh-akku-custom-v1',
        'vh-exp-ring-v1','vh-exp-p-v1','vh-music-state-v3'].map(k => [k, localStorage.getItem(k)]))""")
    out["body"] = page.evaluate("() => document.body.className")
    out["theme_light"] = page.evaluate("() => document.documentElement.classList.contains('light') || document.body.classList.contains('light')")
    if out["exp"]:
        lab = _lab(page)
        out["lab_style"] = lab.evaluate("() => window.__lab.P.style")
        out["lab_p"] = lab.evaluate("() => { const P = window.__lab.P; return {size: P.size, calm: P.calm, glow: P.glow, exposure: P.exposure, fxPunchAmt: P.fxPunchAmt}; }")
        out["lab_px"] = lab.evaluate("() => { const c = document.querySelector('canvas'); return [c.width, c.height, +(c.width / innerWidth).toFixed(2)]; }")
        out["lab_fps_cap_ms"] = lab.evaluate("() => window.__lab.fpsCapMs || 0")

    # 2: Delta-Farbe
    out["delta"] = page.evaluate("() => getComputedStyle(document.documentElement).getPropertyValue('--vh-delta-color').trim().toLowerCase()")
    if out["exp"]:
        page.evaluate("() => window.vhExpStep(1)")
        time.sleep(0.3)
        out["spk_step"] = page.evaluate("() => ['user','delta','senior'].map(k => getComputedStyle(document.documentElement).getPropertyValue('--vh-' + k + '-color').trim().toLowerCase()).join(' ')")
        out["style_step"] = _lab(page).evaluate("() => window.__lab.P.style")
        page.evaluate("() => window.vhExpStep(-1)")
        time.sleep(0.3)
        out["delta_back"] = page.evaluate("() => getComputedStyle(document.documentElement).getPropertyValue('--vh-delta-color').trim().toLowerCase()")
        out["spk_back"] = page.evaluate("() => ['user','delta','senior'].map(k => getComputedStyle(document.documentElement).getPropertyValue('--vh-' + k + '-color').trim().toLowerCase()).join(' ')")

    # 4: Render nur sichtbar
    out["visible"] = _draws(page)
    out["cpu_visible_ms_3s"] = round(_task_ms(cdp), 1)
    if out["exp"]:
        out["lab_fps"] = round(_lab_fps(page), 1)
    page.evaluate("() => { const p = document.getElementById('vh-design-panel'); if (p) p.hidden = false; }")
    time.sleep(0.5)
    out["design"] = _draws(page)
    page.evaluate("() => { const p = document.getElementById('vh-design-panel'); if (p) p.hidden = true; }")
    time.sleep(0.5)

    if not out["phone"]:
        page.evaluate("() => window.vhTranscriptSet('expanded')")
        time.sleep(0.6)
        out["expanded"] = _draws(page)
        page.evaluate("() => window.vhTranscriptSet('bottom')")
        time.sleep(0.6)

    page.evaluate(OVERLAY_OPEN)
    page.frame_locator('#vh-tuo-frame').locator('body.embed').wait_for(timeout=5000)
    time.sleep(0.8)
    out["overlay"] = _draws(page)
    out["cpu_overlay_ms_3s"] = round(_task_ms(cdp), 1)
    page.evaluate(OVERLAY_CLOSE)
    time.sleep(0.8)
    out["after_overlay"] = _draws(page, 1.0)

    page.evaluate(SET_HIDDEN, True)
    time.sleep(0.6)
    out["hidden"] = _draws(page)
    out["cpu_hidden_ms_3s"] = round(_task_ms(cdp), 1)
    page.evaluate(SET_HIDDEN, False)
    time.sleep(0.8)
    out["after_hidden"] = _draws(page, 1.0)

    out["console_errors"] = errors
    ctx.close()
    return out


def run_existing(browser, base: str, ctx_args: dict) -> dict:
    """Bestandsnutzer (vh-look-v1 vorhanden, Exp nie angefasst): keine Vorbelegung."""
    ctx, page, errors = _open(browser, base, ctx_args, seed={"vh-look-v1": "8", "vh-phone-look-v1": "1"})
    time.sleep(2.0)
    o = {"exp_ring": page.evaluate("() => localStorage.getItem('vh-exp-ring-v1')"),
         "exp_frame": page.evaluate("() => !!document.getElementById('vh-exp-ring')"),
         "mode": page.evaluate("() => localStorage.getItem('vh-mode-v1')"),
         "body": page.evaluate("() => document.body.className"),
         "console_errors": errors}
    ctx.close()
    return o


def check(o: dict) -> list[str]:
    bad = []
    ls = o["ls"]
    if not o["exp"]:
        return ["experimentelle Animation startet im frischen Browser nicht"]
    want = {"vh-mode-v1": "speech", "vh-theme-v1": "dark", "vh-exp-ring-v1": "1"}
    if not o["phone"]:
        want.update({"vh-hd-v1": "1", "vh-akku-v1": "ultra", "vh-akku-custom-v1": "1"})
    for k, v in want.items():
        if ls.get(k) != v:
            bad.append(f"{k}={ls.get(k)!r}, erwartet {v!r}")
    xp = json.loads(ls.get("vh-exp-p-v1") or "{}")   # leerer Migrations-Store {per:{}, pm:1} ist ok
    if xp.get("style") or xp.get("zoomK") or xp.get("per"):   # Stil/Regler/Zoom kommen aus dem Code-Standard (#367), nicht aus der Vorbelegung
        bad.append(f"vh-exp-p-v1 vorbelegt: {ls.get('vh-exp-p-v1')}")
    if o["phone"] and ls.get("vh-akku-v1") == "ultra":
        bad.append("Handy: Akku ultra vorbelegt")
    if not o["phone"]:
        s = json.loads(ls.get("vh-music-state-v3") or "{}")
        if s.get("palette") != "ice" or str(s.get("island")) != "1":
            bad.append(f"vh-music-state-v3={s}")
    if "vh-mode-speech" not in o["body"] or "vh-mode-music" in o["body"]:
        bad.append(f"body-Klassen: {o['body']}")
    if o["theme_light"]:
        bad.append("Theme hell statt dunkel")
    if o.get("lab_style") != "p:jarvis":
        bad.append(f"Lab-Stil {o.get('lab_style')}")
    if abs((o.get("lab_p") or {}).get("size", 0) - JARVIS_SIZE) > 1e-6:
        bad.append(f"Lab-Regler {o.get('lab_p')}")
    if o["delta"] != JARVIS_DELTA:
        bad.append(f"Delta-Farbe {o['delta']}, erwartet {JARVIS_DELTA} (jarvis)")
    if o.get("spk_step") == o.get("spk_back"):
        bad.append(f"Sprecherfarben folgen dem Blättern nicht ({o.get('style_step')}: {o.get('spk_step')})")
    if o.get("delta_back") != JARVIS_DELTA:
        bad.append(f"Delta nach Zurückblättern {o.get('delta_back')}")
    if o["visible"]["lab"] <= 10:
        bad.append(f"visible: Lab zeichnet nur {o['visible']['lab']}")
    if o["design"]["lab"] <= 10:
        bad.append(f"design: Lab zeichnet nur {o['design']['lab']} (Fehlalarm)")
    for st in ("visible", "design", "overlay", "hidden", "expanded"):
        if st in o and o[st]["main"] != 0:
            bad.append(f"{st}: klassischer Canvas zeichnet {o[st]['main']} trotz Exp")
    for st in ("overlay", "hidden", "expanded"):
        if st in o and o[st]["lab"] != 0:
            bad.append(f"{st}: Lab zeichnet {o[st]['lab']}")
    if o["after_overlay"]["lab"] <= 3 or o["after_hidden"]["lab"] <= 3:
        bad.append("Lab: kein Wiederanlauf")
    if o["phone"] and o.get("lab_fps", 0) > 33:
        bad.append(f"Handy: Lab {o['lab_fps']} fps, Deckel 30")
    if o["phone"] and not (25 < o.get("lab_fps_cap_ms", 0) < 34):
        bad.append(f"Handy: kein 30-fps-Deckel im Lab ({o.get('lab_fps_cap_ms')})")
    if o["phone"] and o.get("lab_px", [0, 0, 9])[2] > 1.5:
        bad.append(f"Handy: Lab-Pixeldichte {o.get('lab_px')}")
    if o["console_errors"]:
        bad.append(f"Console-Errors: {o['console_errors']}")
    return bad


def check_existing(o: dict) -> list[str]:
    bad = []
    if o["exp_ring"] is not None or o["exp_frame"]:
        bad.append(f"Bestandsnutzer: Exp eingeschaltet ({o['exp_ring']})")
    if o["mode"] not in (None, "speech"):
        bad.append(f"Bestandsnutzer: Modus {o['mode']}")
    if o["console_errors"]:
        bad.append(f"Bestandsnutzer Console-Errors: {o['console_errors']}")
    return bad


def run() -> int:
    srv, base = _serve()
    ok = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required", "--use-gl=angle",
                                           "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        vps = [
            ("390-mobile", {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 3,
                            "is_mobile": True, "has_touch": True,
                            "screen": {"width": 390, "height": 844}}),
            ("1280-desktop", {"viewport": {"width": 1280, "height": 800}}),
        ]
        for label, args in vps:
            o = run_viewport(browser, base, label, args)
            print(json.dumps(o, ensure_ascii=False))
            if not EXPECT_MAIN:
                bad = check(o)
                print(f"{label}: {'OK' if not bad else 'FAIL'}")
                for b in bad:
                    print("  -", b)
                ok = ok and not bad
            e = run_existing(browser, base, args)
            print(json.dumps({"label": label + "-existing", **e}, ensure_ascii=False))
            if not EXPECT_MAIN:
                bad = check_existing(e)
                for b in bad:
                    print("  -", b)
                ok = ok and not bad
        browser.close()
    srv.shutdown()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
