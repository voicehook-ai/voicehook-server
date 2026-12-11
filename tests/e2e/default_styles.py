"""E2E (headless Chromium): Inhabers Looks als Standard für neue Besucher.

Produktentscheidung 06.10.: seine im Browser gespeicherten Bildeinstellungen sollen Standard für alle
sein (web/default-styles.js).

Seit 08.10. sind Inhabers 12 Styles eingebaute Kacheln im Abschnitt "styles" (data-def), keine
Vorbelegung mehr unter "my styles" (tests/e2e/builtin_default_styles.py prüft Wischen/Namen).
Frischer Kontext (leerer localStorage), je 1280x800, 390x844 und 320x568 (Handy-Emulation):
  - eingebaute Kacheln = Inhabers 12 Styles in seiner Reihenfolge, mit Vorschaubild; kein Style
    trägt akku/akkuCustom/hd/n; zoom ist erlaubt und entspricht Inhabers Export (EXPORT_ZOOM)
  - "my styles" leer, vh-my-styles-v1 nicht geschrieben (auch nach Klick + Reload)
  - Akku-Stufe/HD/Zoom unberührt: keine gespeicherte Stufe, kein "Eigene", kein Nutzer-Zoom
  - Klick auf einen eingebauten Ultra-Style ("life") ändert Akku-Stufe und HD nicht
Bestehender Nutzer (eigener State + eigene Styles) und Nutzer mit leerer Liste
(bewusst alles gelöscht): unverändert. 0 Console-Errors (404 /api ausgenommen).

Lauf: python3 tests/e2e/default_styles.py            (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main python3 tests/e2e/default_styles.py
      (Positivkontrolle: main hat keine Vorbelegung, Exit 0 heißt "wie erwartet rot")
Screenshots: VH_SHOTS=/verzeichnis (optional). Messwerte: VH_OUT=/datei.json (optional).
"""

from __future__ import annotations

import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

WEB = Path(os.environ.get("VH_WEB") or Path(__file__).resolve().parents[2] / "web")
EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
SHOTS = os.environ.get("VH_SHOTS")
OUT = os.environ.get("VH_OUT")

# Export vh-styles-v2 (Produktentscheidung 07.10.), Namen klein. Start-Style ist seit dem Hotfix 07.10.
# fest Erde (tests/e2e/styles_v2.py prüft Start und eigene Wahl).
NAMES = [
    "life",
    "fire",
    "67",
    "earth",
    "crockodile",
    "fur",
    "garden",
    "watermelon",
    "ultron",
    "wild",
    "stars",
    "eye",
]
# Zoom je Style aus Inhabers Export vh-styles-v2 (Style-Zoom, kein Nutzer-Zoom)
EXPORT_ZOOM = {
    "mux6v0xy9m": 0.5,
    "muxa5muryq": 0.5,
    "muxaeqe7gl": 0.67,
    "muxafwvlg5": 0.42,
    "muxagkfnet": 1.23,
    "muxasnc9mu": 0.5,
    "muxaxr0jde": 0.65,
    "muxb03s6j": 0.5,
    "muxbisoiw3": 2.12,
    "muxbl5p2kn": 0.5,
    "muxbmzud6": 2.95,
    "muxbw68rpo": 0.58,
}
ULTRA_ID = "mux6v0xy9m"  # "life" (vorher "live"), beim Inhaber auf Ultra/HD
SLIDERS = ["size", "brightness", "fx-intensity", "ring-fx", "sat-amount", "cluster"]

API = {
    "/api/me": {
        "free": {"eur_left": 0.67, "eur_per_day": 0.3},
        "balance_eur": None,
        "email_masked": None,
    },
    "/api/free/remaining": {"enabled": True, "eur_left": 0.67, "eur_per_day": 0.3},
    "/api/live/status": {"available": False},
    "/api/billing/config": {"normal": 1.0, "live": 2.0},
}

PHONE_CTX = {"is_mobile": True, "has_touch": True, "device_scale_factor": 3}
VIEWPORTS = [
    ("1280-desktop", {"viewport": {"width": 1280, "height": 800}}),
    (
        "390-mobile",
        {
            "viewport": {"width": 390, "height": 844},
            "screen": {"width": 390, "height": 844},
            **PHONE_CTX,
        },
    ),
    (
        "320-mobile",
        {
            "viewport": {"width": 320, "height": 568},
            "screen": {"width": 320, "height": 568},
            **PHONE_CTX,
        },
    ),
]


class _H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(WEB), **k)

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.split("?")[0] == "/":
            self.path = "/voice.html"
        return super().do_GET()


def _serve():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _route(page) -> None:
    def api(route):
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        body = API.get(path)
        if body is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")

    page.route("**/api/**", api)


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


STATE_JS = """(ids) => {
  const st = window.vhStyleState();
  const my = window.VH_DEFAULT_STYLES.items, mine = window.vhMyStyles.load().items;
  const vals = {}; ids.forEach(id => { vals[id] = parseFloat(document.getElementById(id).value); });
  const ls = (k) => localStorage.getItem(k);
  return { palette: st.palette, akku: st.akku, akkuCustom: st.akkuCustom, hd: st.hd, zoomUser: st.zoomUser,
    n: st.n, phone: !!window.vhPhone, vals,
    names: my.map(i => i.name), ids: my.map(i => i.id),
    imgs: my.map(i => (i.img || '').startsWith('data:image/webp;base64,')),
    extra: my.filter(i => ['akku', 'akkuCustom', 'hd', 'n'].some(k => k in i) || 'particle-count' in i.vals).map(i => i.id),
    zooms: Object.fromEntries(my.map(i => [i.id, i.zoom ?? null])),
    tiles: Array.from(document.querySelectorAll('#vh-design-panel .vh-dp-sw[data-def]')).map(b => b.title),
    activeTile: (document.querySelector('#vh-design-panel .vh-dp-sw.on') || {}).title || null,
    mine: mine.map(i => i.name), lsMy: ls('vh-my-styles-v1'),
    lsAkku: ls('vh-akku-v1'), lsAkkuCustom: ls('vh-akku-custom-v1'), lsHd: ls('vh-hd-v1') };
}"""


def _load(page, base: str) -> None:
    page.goto(base + "/")
    page.wait_for_function(
        "() => window.vhRingPerf && window.vhRingPerf.n > 10 && window.vhMyStyles", timeout=20000
    )
    time.sleep(0.8)


def _open_panel(page) -> None:
    if page.evaluate("() => document.getElementById('vh-design-panel').hidden"):
        page.evaluate("() => document.getElementById('btn-vh-design').click()")
    time.sleep(0.4)


def _click(page, sel: str) -> None:
    page.evaluate("(s) => document.querySelector(s).click()", sel)


def _errors(page) -> list[str]:
    errs: list[str] = []
    page.on(
        "console",
        lambda m: errs.append(m.text) if m.type == "error" and "404" not in m.text else None,
    )
    page.on("pageerror", lambda e: errs.append(str(e)))
    return errs


def fresh(browser, base: str, label: str, args: dict) -> dict:
    ctx = browser.new_context(locale="de-DE", **args)
    page = ctx.new_page()
    errs = _errors(page)
    _route(page)
    _load(page, base)
    _shot(page, f"{label}-ring")
    _open_panel(page)
    page.evaluate("() => document.getElementById('vh-dp-my').scrollIntoView({ block: 'center' })")
    time.sleep(0.3)
    _shot(page, f"{label}-panel")
    o: dict = {"label": label, "fresh": page.evaluate(STATE_JS, SLIDERS)}
    # Klick auf einen eingebauten Style, der beim Inhaber auf Ultra/HD stand ("life"), dann Reload
    if not EXPECT_MAIN:
        _click(page, f'#vh-design-panel .vh-dp-sw[data-def="{ULTRA_ID}"]')
        time.sleep(0.5)
        o["after_click"] = page.evaluate(STATE_JS, SLIDERS)
        _load(page, base)
        o["after_reload"] = page.evaluate(STATE_JS, SLIDERS)
    o["console_errors"] = errs
    ctx.close()
    return o


def existing(browser, base: str, label: str, args: dict, ls: dict) -> dict:
    origin = {"origin": base, "localStorage": [{"name": k, "value": v} for k, v in ls.items()]}
    ctx = browser.new_context(
        locale="de-DE", storage_state={"cookies": [], "origins": [origin]}, **args
    )
    page = ctx.new_page()
    errs = _errors(page)
    _route(page)
    _load(page, base)
    o = {
        "label": label,
        "state": page.evaluate(STATE_JS, SLIDERS),
        "ls_state": json.loads(
            page.evaluate("() => localStorage.getItem('vh-music-state-v3')") or "null"
        ),
        "console_errors": errs,
    }
    ctx.close()
    return o


OWN_ITEM = {
    "id": "abc123",
    "name": "Eigener",
    "t": 1,
    "pal": "zebra",
    "palette": None,
    "vals": {
        "size": "0.1",
        "brightness": "1",
        "fx-intensity": "1",
        "ring-fx": "1",
        "sat-amount": "0.05",
        "cluster": "0.2",
        "particle-count": "0.2",
    },
    "n": 8000,
    "zoom": None,
    "hd": True,
    "akku": "normal",
    "akkuCustom": False,
    "img": "",
}
OWN_STATE = {
    "fx": "0.5",
    "ring": "0.8",
    "sat": "0.1",
    "pc": "0.2",
    "hue": "0",
    "bright": "0.9",
    "size": "0.1",
    "cl": "0.2",
    "zoom": "",
    "palette": "zebra",
    "pcv": 1,
    "pcp": None,
}
MARKS = {"vh-look-v1": "8", "vh-phone-look-v1": "1"}


def check_fresh(o: dict) -> list[str]:
    bad: list[str] = []
    f = o["fresh"]
    if f["names"] != NAMES:
        bad.append(f"default-styles.js: {f['names']}")
    # fire/earth ersetzen seit 08.10. die Grund-Kacheln an deren Platz (vorne), die übrigen 10 am Ende
    if f["tiles"] != ["fire", "earth"] + [n for n in NAMES if n not in ("fire", "earth")]:
        bad.append(f"eingebaute Kacheln: {f['tiles']}")
    if f["mine"] or f["lsMy"] is not None:
        bad.append(f"Meine Styles vorbelegt: {f['mine']} {f['lsMy'] and f['lsMy'][:60]}")
    if not f["imgs"] or not all(f["imgs"]):
        bad.append(f"Vorschaubilder fehlen: {f['imgs']}")
    if f["extra"]:
        bad.append(f"Styles mit akku/hd/n/particle-count: {f['extra']}")
    if f["zooms"] != EXPORT_ZOOM:
        bad.append(f"Zoom je Style weicht vom Export ab: {f['zooms']}")
    if not f["palette"]:
        bad.append(f"kein aktiver Look: {f['palette']}")
    # applyHd schreibt vh-hd-v1 immer (auch main); Standard bleibt HD an
    if f["lsAkku"] or f["lsAkkuCustom"] or f["hd"] is not True or f["akkuCustom"] or f["zoomUser"]:
        bad.append(
            f"Akku/HD/Zoom angefasst: {f['lsAkku']} {f['lsAkkuCustom']} hd={f['hd']} custom={f['akkuCustom']} zoom={f['zoomUser']}"
        )
    if f["phone"] and f["akku"] != "normal":
        bad.append(f"Handy-Akku: {f['akku']}")
    if "after_click" in o:
        c = o["after_click"]
        if c["akku"] != f["akku"] or c["hd"] != f["hd"] or c["akkuCustom"] or c["lsAkku"]:
            bad.append(
                f"Klick auf life: akku {f['akku']}->{c['akku']} hd {f['hd']}->{c['hd']} custom={c['akkuCustom']}"
            )
        r = o["after_reload"]
        if c["activeTile"] != "life" or r["activeTile"] != "life":
            bad.append(f"aktive Kachel nach Klick/Reload: {c['activeTile']} / {r['activeTile']}")
        if r["mine"] or r["lsMy"] is not None:
            bad.append(f"nach Klick + Reload Meine Styles geschrieben: {r['mine']}")
    if o["console_errors"]:
        bad.append(f"Console-Errors: {o['console_errors']}")
    return bad


def check_existing(own: dict, empty: dict) -> list[str]:
    bad: list[str] = []
    s = own["state"]
    if s["mine"] != ["Eigener"]:
        bad.append(f"bestehender Nutzer, Styles: {s['mine']}")
    if (
        s["palette"] != "zebra"
        or abs(s["vals"]["size"] - 0.1) > 1e-6
        or abs(s["vals"]["cluster"] - 0.2) > 1e-6
    ):
        bad.append(f"bestehender Nutzer, Look: {s['palette']} {s['vals']}")
    if empty["state"]["mine"] != []:
        bad.append(f"leere Liste wurde befüllt: {empty['state']['mine']}")
    for o in (own, empty):
        if o["console_errors"]:
            bad.append(f"Console-Errors ({o['label']}): {o['console_errors']}")
    return bad


def run() -> int:
    srv, base = _serve()
    results: list[dict] = []
    bad_all: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            args=[
                "--autoplay-policy=no-user-gesture-required",
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
            ]
        )
        for label, args in VIEWPORTS:
            o = fresh(browser, base, label, args)
            bad = check_fresh(o)
            results.append(o)
            bad_all += [f"{label}: {b}" for b in bad]
            print(
                ("PASS " if not bad else "FAIL ")
                + label
                + " "
                + json.dumps(o["fresh"], ensure_ascii=False)
            )
        desk = VIEWPORTS[0][1]
        own = existing(
            browser,
            base,
            "own",
            desk,
            {
                **MARKS,
                "vh-music-state-v3": json.dumps(OWN_STATE),
                "vh-my-styles-v1": json.dumps({"v": 1, "items": [OWN_ITEM]}),
            },
        )
        empty = existing(
            browser,
            base,
            "empty",
            desk,
            {**MARKS, "vh-my-styles-v1": json.dumps({"v": 1, "items": []})},
        )
        results += [own, empty]
        bad = check_existing(own, empty)
        bad_all += bad
        print(
            ("PASS " if not bad else "FAIL ")
            + "bestehend "
            + json.dumps(own["state"], ensure_ascii=False)
        )
        browser.close()
    srv.shutdown()
    if OUT:
        Path(OUT).write_text(json.dumps(results, ensure_ascii=False, indent=1))
    for b in bad_all:
        print("  - " + b)
    if EXPECT_MAIN:
        red = any("eingebaute Kacheln" in b or "vorbelegt" in b for b in bad_all)
        print("Positivkontrolle: main " + ("rot wie erwartet" if red else "NICHT rot"))
        return 0 if red else 1
    return 0 if not bad_all else 1


if __name__ == "__main__":
    sys.exit(run())
