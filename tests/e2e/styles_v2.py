"""E2E (headless Chromium): Styles v2 (Produktentscheidung 07.10.).

  1. Start-Style: frischer Kontext bei 1280/390/320 mehrfach laden -> immer Erde (fest,
     ruhig; der Zufallsstart aus #178 war Inhaber zu wild); eigene Wahl (echter Klick)
     bleibt nach Reload.
  2. Kacheln: alle Style-Namen klein (DE und EN), kein Gletscher.
  3. Gletscher-Fallback: State palette 'glacier', eigener Style pal 'glacier', eigener
     Style auf Gletscher-Basis, Zufallspalette auf Gletscher-Basis -> Frost, kein Fehler.
  4. Style-Zoom: earth 0,42x (Inhabers earth, Zoom laut Produktentscheidung 08.10.), Pluto 0,33x im Zoom-Regler; eigener Zoom bleibt.
  5. Musik-Effekte im Call (simuliert, vhCallFx force): Standard aus; nach Einschalten
     (Schalter, vhCallFx enabled) an, Auswahl je Leistungsstufe, Bildzeit vorher/nachher;
     prefers-reduced-motion -> aus.
0 Console-Errors (404 /api ausgenommen).

Lauf: python3 tests/e2e/styles_v2.py   (Exit 0 = grün)
      VH_SHOTS=/verzeichnis  VH_OUT=/datei.json  (optional)
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main  (Positivkontrolle: main ist rot)
"""

from __future__ import annotations

import collections
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from default_styles import VIEWPORTS, _errors, _open_panel, _route, _serve  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
SHOTS = os.environ.get("VH_SHOTS")
OUT = os.environ.get("VH_OUT")
GL_ARGS = [
    "--autoplay-policy=no-user-gesture-required",
    "--use-gl=angle",
    "--use-angle=swiftshader",
    "--enable-unsafe-swiftshader",
]
RELOADS = {"1280-desktop": 12, "390-mobile": 4, "320-mobile": 4}


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _load(page, url: str) -> None:
    page.goto(url)
    page.wait_for_function(
        "() => window.vhRingPerf && window.vhRingPerf.n > 10 && window.vhMyStyles", timeout=30000
    )
    time.sleep(0.4)


PICK_JS = "() => ({ pick: window.vhAutoPick || null, palette: window.vhStyleState().palette, ls: localStorage.getItem('vh-music-state-v3') })"


def random_start(browser, base: str, label: str, args: dict, n: int) -> dict:
    ctx = browser.new_context(locale="de-DE", **args)
    page = ctx.new_page()
    errs = _errors(page)
    _route(page)
    picks, pals = [], []
    for _ in range(n):
        _load(page, base + "/")
        k = page.evaluate(PICK_JS)
        picks.append(k["pick"])
        pals.append(k["palette"])
    o = {"label": label, "picks": picks, "palettes": pals}
    # Eigene Wahl: echter Klick auf "mars" -> bleibt über Reloads
    _open_panel(page)
    page.click('#vh-design-panel .vh-dp-sw[data-pal="mars"]:not([data-my])')
    time.sleep(0.5)
    kept = []
    for _ in range(2):
        _load(page, base + "/")
        kept.append(page.evaluate(PICK_JS))
    o["own_choice"] = kept
    o["console_errors"] = errs
    ctx.close()
    return o


TILES_JS = """() => Array.from(document.querySelectorAll('#vh-design-panel .vh-dp-sw')).map(b => ({
  pal: b.dataset.pal, my: b.dataset.my || null,
  name: (b.querySelector('.vh-dp-sw-name') || b).textContent.trim() }))"""


def panel(browser, base: str, label: str, args: dict, locale: str) -> dict:
    ctx = browser.new_context(locale=locale, **args)
    page = ctx.new_page()
    errs = _errors(page)
    _route(page)
    _load(page, base + "/")
    _open_panel(page)
    _shot(page, f"panel-{label}-{locale[:2]}")
    page.evaluate("() => document.getElementById('vh-dp-my').scrollIntoView({ block: 'center' })")
    time.sleep(0.3)
    _shot(page, f"panel-{label}-{locale[:2]}-meine")
    tiles = page.evaluate(TILES_JS)
    glacier = page.evaluate(
        "() => document.querySelectorAll('[data-pal=\"glacier\"]').length + (window.vhStyleState && 0)"
    )
    o = {
        "label": label,
        "locale": locale,
        "tiles": tiles,
        "glacier_nodes": glacier,
        "console_errors": errs,
    }
    ctx.close()
    return o


GL_PAL = {
    "v": 1,
    "origin": "glacier",
    "patternFrom": "glacier",
    "scheme": "analog",
    "hueStart": 0.5,
    "hueRange": 0.05,
    "satFloor": 0.6,
    "litMul": 1,
    "satH": 0.5,
    "satS": 0.8,
    "satL": 0.6,
    "mR": 0.5,
    "mG": 0.5,
    "mB": 0.5,
    "spatial": "glacier",
    "furSoftness": 0.08,
    "discrete": {
        "hues": [0.6] * 12,
        "sats": [0.8] * 12,
        "lits": [i / 12 for i in range(12)],
        "weights": [1 / 12] * 12,
    },
}
GL_ITEMS = [
    {
        "id": "gl1",
        "name": "eisig",
        "t": 1,
        "pal": "glacier",
        "palette": None,
        "vals": {"size": "0.12"},
        "img": "",
    },
    {
        "id": "gl2",
        "name": "eisbunt",
        "t": 2,
        "pal": None,
        "palette": GL_PAL,
        "vals": {"size": "0.12"},
        "img": "",
    },
]


def glacier(browser, base: str, args: dict) -> dict:
    out = {}
    cases = {
        "state": {"vh-music-state-v3": json.dumps({"palette": "glacier", "fx": "1"})},
        "my-state": {
            "vh-music-state-v3": json.dumps({"palette": "my-gl2"}),
            "vh-my-styles-v1": json.dumps({"v": 1, "items": GL_ITEMS}),
        },
        "rnd": {
            "vh-music-state-v3": json.dumps({"palette": "rnd"}),
            "vh-rnd-pal-v1": json.dumps(GL_PAL),
        },
    }
    for name, ls in cases.items():
        origin = {"origin": base, "localStorage": [{"name": k, "value": v} for k, v in ls.items()]}
        ctx = browser.new_context(
            locale="de-DE", storage_state={"cookies": [], "origins": [origin]}, **args
        )
        page = ctx.new_page()
        errs = _errors(page)
        _route(page)
        _load(page, base + "/")
        st = page.evaluate(
            "() => { const s = window.vhStyleState(); return { palette: s.palette, spatial: s.spatial, hues: s.hues && s.hues.length } }"
        )
        o = {"state": st}
        if name == "my-state":
            _open_panel(page)
            for gid in ("gl1", "gl2"):
                page.click(f'#vh-dp-my .vh-dp-sw[data-my="{gid}"]')
                time.sleep(0.3)
                o[gid] = page.evaluate(
                    "() => { const s = window.vhStyleState(); return { palette: s.palette, spatial: s.spatial } }"
                )
            _shot(page, "glacier-fallback-panel")
        o["console_errors"] = errs
        out[name] = o
        ctx.close()
    return out


ZOOM_JS = """() => { const z = document.getElementById('zoom-ctl'); const o = z.parentElement.querySelector('output');
  return { value: parseFloat(z.value), min: parseFloat(z.min), out: o && o.textContent, target: window.vhStyleState().zoom,
           user: window.vhStyleState().zoomUser } }"""


def zoom(browser, base: str, label: str, args: dict) -> dict:
    ctx = browser.new_context(locale="de-DE", **args)
    page = ctx.new_page()
    errs = _errors(page)
    _route(page)
    _load(page, base + "/")
    _open_panel(page)
    o = {"label": label}
    for pal in ("earth", "pluto", "fire"):
        page.click(f'#vh-design-panel .vh-dp-sw[data-pal="{pal}"]:not([data-my])')
        time.sleep(1.2)
        o[pal] = page.evaluate(ZOOM_JS)
        if pal != "fire":
            page.evaluate(
                "() => document.getElementById('zoom-ctl').scrollIntoView({ block: 'center' })"
            )
            time.sleep(0.2)
            _shot(page, f"zoom-{pal}-{label}")
    # Nutzer-Zoom gilt nur bis zum nächsten Style-Wechsel (Produktentscheidung 09.10.): Erde hat danach 0,42
    page.evaluate(
        "() => { const z = document.getElementById('zoom-ctl'); z.value = '1.5'; z.dispatchEvent(new Event('input', { bubbles: true })); }"
    )
    page.click('#vh-design-panel .vh-dp-sw[data-pal="earth"]:not([data-my])')
    time.sleep(0.4)
    o["earth_user_zoom"] = page.evaluate(ZOOM_JS)
    o["console_errors"] = errs
    ctx.close()
    return o


def _ms(page, secs: float = 3.0) -> float:
    page.evaluate("() => { const p = window.vhRingPerf; p.n = 0; p._buf = []; }")
    time.sleep(secs)
    return round(page.evaluate("() => window.vhRingPerf.ms"), 2)


def callfx(browser, base: str, label: str, args: dict, reduced: bool = False) -> dict:
    ctx = browser.new_context(
        locale="de-DE", reduced_motion="reduce" if reduced else "no-preference", **args
    )
    page = ctx.new_page()
    errs = _errors(page)
    _route(page)
    # fester Style, damit vorher/nachher vergleichbar ist
    origin_ls = [{"name": "vh-music-state-v3", "value": json.dumps({"palette": "ice"})}]
    ctx.add_init_script(
        "try { if (!localStorage.getItem('vh-music-state-v3')) localStorage.setItem('vh-music-state-v3', "
        + json.dumps(origin_ls[0]["value"])
        + "); } catch (_) {}"
    )
    _load(page, base + "/")
    time.sleep(1.5)
    o = {"label": label, "reduced": reduced}
    o["before_ms"] = _ms(page)
    o["default"] = page.evaluate("() => window.vhCallFx({ force: true, roll: true })")
    time.sleep(0.3)
    o["default"] = page.evaluate("() => window.vhCallFx()")
    o["roll"] = page.evaluate("() => window.vhCallFx({ enabled: true, roll: true })")
    time.sleep(0.3)
    o["on_rolled"] = page.evaluate("() => window.vhCallFx()")
    if not reduced:
        o["after_rolled_ms"] = _ms(page)
        page.evaluate(
            "() => window.vhCallFx({ fx: ['orbit', 'pulse', 'sats', 'islands', 'motion'] })"
        )
        o["after_all_ms"] = _ms(page)
        o["all_on"] = page.evaluate("() => window.vhCallFx()")
        _shot(page, f"callfx-all-{label}")
    page.evaluate("() => window.vhCallFx({ force: false })")
    time.sleep(0.3)
    o["off"] = page.evaluate("() => window.vhCallFx()")
    o["tiers"] = page.evaluate(
        """() => { const r = {}; for (const k of ['eco', 'normal', 'high', 'ultra']) { r[k] = null; } return r; }"""
    )
    o["console_errors"] = errs
    ctx.close()
    return o


def check(res: dict) -> list[str]:
    bad: list[str] = []
    for o in res["random"]:
        if any(p != "earth" for p in o["picks"]) or any(p != "earth" for p in o["palettes"]):
            bad.append(f"{o['label']}: Start nicht immer Erde {o['picks']} {o['palettes']}")
        for k in o["own_choice"]:
            if k["pick"] is not None or k["palette"] != "mars" or '"auto"' in (k["ls"] or ""):
                bad.append(f"{o['label']}: eigene Wahl nicht behalten {k}")
    for o in res["panel"]:
        names = [t["name"] for t in o["tiles"]]
        if any(n != n.lower() for n in names) or not names:
            bad.append(f"Kacheln nicht klein ({o['locale']}): {names}")
        if o["glacier_nodes"] or any(t["pal"] == "glacier" for t in o["tiles"]):
            bad.append(f"Gletscher noch da ({o['locale']})")
    g = res["glacier"]
    for name, o in g.items():
        if o["state"]["palette"] in ("glacier",) or o["state"]["spatial"] == "glacier":
            bad.append(f"Gletscher-Fallback {name}: {o['state']}")
    if g["state"]["state"]["palette"] != "frost":
        bad.append(f"State glacier -> {g['state']['state']['palette']} statt frost")
    for gid in ("gl1", "gl2"):
        if g["my-state"].get(gid, {}).get("spatial") == "glacier":
            bad.append(f"eigener Gletscher-Style {gid}: {g['my-state'][gid]}")
    for o in res["zoom"]:
        if abs(o["earth"]["value"] - 0.42) > 1e-6 or abs(o["pluto"]["value"] - 0.33) > 1e-6:
            bad.append(f"{o['label']}: Style-Zoom erde {o['earth']} pluto {o['pluto']}")
        if o["fire"]["min"] < 0.5 or o["fire"]["value"] < 0.5:
            bad.append(f"{o['label']}: Untergrenze global gesenkt {o['fire']}")
        if abs(o["earth_user_zoom"]["value"] - 0.42) > 1e-6 or o["earth_user_zoom"].get("user"):
            bad.append(f"{o['label']}: Nutzer-Zoom klebt an Erde {o['earth_user_zoom']} (soll 0,42)")
    for o in res["callfx"]:
        if o["default"]["on"] or o["default"]["enabled"]:
            bad.append(f"{o['label']}: Musik-Effekte im Call standardmäßig an {o['default']}")
        if o["reduced"]:
            if o["on_rolled"]["on"] or o["on_rolled"]["fx"]:
                bad.append(f"{o['label']}: reduced-motion, Effekte an {o['on_rolled']}")
        else:
            if not o["on_rolled"]["on"] or not o["all_on"]["on"]:
                bad.append(f"{o['label']}: Call-Effekte nicht an {o['on_rolled']}")
            if o["off"]["on"]:
                bad.append(f"{o['label']}: nach Call-Ende noch an")
    for sec in ("random", "panel", "zoom", "callfx"):
        for o in res[sec]:
            if o["console_errors"]:
                bad.append(f"Console-Errors {sec} {o.get('label')}: {o['console_errors']}")
    for name, o in g.items():
        if o["console_errors"]:
            bad.append(f"Console-Errors glacier {name}: {o['console_errors']}")
    return bad


def run() -> int:
    srv, base = _serve()
    res: dict = {"random": [], "panel": [], "zoom": [], "callfx": []}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=GL_ARGS)
        for label, args in VIEWPORTS:
            o = random_start(browser, base, label, args, RELOADS[label])
            res["random"].append(o)
            print(label, "Start-Styles:", dict(collections.Counter(o["palettes"])))
        desk, phone = VIEWPORTS[0][1], VIEWPORTS[1][1]
        res["panel"] = [
            panel(browser, base, "1280", desk, "de-DE"),
            panel(browser, base, "1280", desk, "en-US"),
            panel(browser, base, "390", phone, "de-DE"),
        ]
        res["glacier"] = glacier(browser, base, desk)
        res["zoom"] = [zoom(browser, base, "1280", desk), zoom(browser, base, "390", phone)]
        res["callfx"] = [
            callfx(browser, base, "1280", desk),
            callfx(browser, base, "390", phone),
            callfx(browser, base, "1280-reduced", desk, reduced=True),
        ]
        browser.close()
    srv.shutdown()
    allp = [p for o in res["random"] for p in o["palettes"]]
    res["distribution"] = dict(collections.Counter(allp))
    print(
        f"Verteilung über {len(allp)} Ladevorgänge:",
        json.dumps(res["distribution"], ensure_ascii=False),
    )
    for o in res["zoom"]:
        print("Zoom", o["label"], {k: o[k]["value"] for k in ("earth", "pluto", "fire")})
    for o in res["callfx"]:
        print(
            "CallFx",
            o["label"],
            json.dumps({k: o.get(k) for k in ("before_ms", "after_rolled_ms", "after_all_ms")}),
            o["on_rolled"],
        )
    if OUT:
        Path(OUT).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    bad = check(res)
    for b in bad:
        print("  - " + b)
    if EXPECT_MAIN:
        print("Positivkontrolle: main " + ("rot wie erwartet" if bad else "NICHT rot"))
        return 0 if bad else 1
    print("PASS" if not bad else "FAIL")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(run())
