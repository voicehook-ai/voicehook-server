"""E2E (headless Chromium, gemockter LiveKit-Raum wie card_lightbox_ui.py): Zoom in der Großansicht (Produktentscheidung 23.10.2026).

Große Bildkarten (z. B. eine Ursache-Absturz-Karte) waren selbst in der Lightbox unlesbar, weil nichts zoomte.
Karten: großes SVG 3000 x 2000 mit kleinem Text (BIG), eine Textkarte (TXT), ein Swimlane-SVG ohne width/height
(SW, nur viewBox). Lightbox-Reihenfolge = neueste oben: BIG, TXT, SW. Je 1280 x 900 hell und dunkel, 390 x 844 (Touch):
  preview   kleine Vorschau (Karten-Ansicht, eine Karte): Rad OHNE Taste zoomt zum Zeiger (+-5 px), Ziehen verschiebt,
            Klick nach dem Ziehen öffnet keine Lightbox, Doppelklick setzt zurück, eingepasst läuft das Rad zurück
            durch (kein preventDefault, kein Scroll-Fang); 390 px: Pinch zoomt, Doppeltipp setzt zurück ohne Lightbox
  fit       beim Öffnen eingepasst: Bild ganz in der Bühne, Skala == Einpassen, Knopfleiste 1:1 / Einpassen / Original
  wheel0    Rad ohne Taste zoomt zum Zeiger, zurück bis Einpassen, dann läuft es durch
  wheel     Strg + Rad zoomt zum Zeiger (Skala > 1x Einpassen, Bildpunkt unter dem Zeiger bleibt +-5 px),
            Seite zoomt nie mit (visualViewport.scale == 1), Bild bleibt scharf (Größe im Layout, kein scale())
  drag      Ziehen verschiebt das Bild um die Mausstrecke; Pfeiltaste beim Ziehen blättert nicht; nie ins Leere
  dblclick  Doppelklick: Einpassen -> 1:1 an der Klickstelle, nochmal -> Einpassen
  one       Knopf 1:1: gerenderte Breite == naturalWidth; Knopf Einpassen: passt ins Fenster
  keys      + zoomt, - zoomt zurück, 0 passt ein
  orig      "Original in neuem Tab" öffnet genau eine neue Seite mit der Bild-URL; Klick aufs Bild öffnet keine
  step      Pfeiltasten blättern weiter, Zoom wird beim Blättern und beim Schließen (Esc) zurückgesetzt
  svg       viewBox-SVG ohne Maße: 1:1 hat eine sinnvolle Größe (viewBox-Breite, nicht 300 px Notbehelf)
  pinch     390 px: Zwei-Finger-Pinch (CDP Input.dispatchTouchEvent) zoomt zum Mittelpunkt (+-5 px), ein Finger
            verschiebt dann das Bild statt zu blättern; eingepasst blättert Wischen wie vorher; Doppeltipp wechselt
Je Lauf 0 Console-Errors, kein horizontaler Scroll. Screenshots lbzoom-*.png in shot_dir.
Lauf: uv run --with playwright python tests/e2e/lightbox_zoom_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from cards_large_ui import swimlane_svg  # noqa: E402
from operator_alive_ui import _route, _serve, _start_call  # noqa: E402

OP = "claude-qwpnb35local-eb67"
ROOM = "calm-ember-tide-XTWQ"
SW, TXT, BIG = "00000000000000d1", "00000000000000d2", "00000000000000d3"
BIG_URL = f"/api/card/{ROOM}/{BIG}?e=9999999999&s=x"
SW_URL = f"/api/card/{ROOM}/{SW}?e=9999999999&s=x"


def big_svg() -> str:
    """3000 x 2000, Raster mit kleinem Text: eingepasst unlesbar, erst gezoomt lesbar."""
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="3000" height="2000" viewBox="0 0 3000 2000" '
           'font-family="system-ui, sans-serif">', '<rect width="3000" height="2000" fill="#ffffff"/>']
    for gy in range(0, 2000, 200):
        for gx in range(0, 3000, 300):
            fill = "#e3f2f7" if (gx // 300 + gy // 200) % 2 else "#fdeedd"
            out.append(f'<rect x="{gx}" y="{gy}" width="300" height="200" fill="{fill}" stroke="#1a1a1a" stroke-width="2"/>')
            out.append(f'<text x="{gx + 14}" y="{gy + 30}" font-size="14">Ursache {gx // 300}.{gy // 200}: '
                       'Speicher voll, Prozess beendet</text>')
    out.append('<text x="1500" y="1000" font-size="16" text-anchor="middle" font-weight="700">Absturz-Kette Mitte</text></svg>')
    return "".join(out)


def _data(page, topic: str, obj: dict, sender: str = OP) -> None:
    page.evaluate(f"() => window.lkRoom._data({json.dumps(sender)}, {json.dumps(topic)}, {json.dumps(obj)})")


Z_JS = """() => { const lb = document.getElementById('vh-lb'), q = (s) => lb && lb.querySelector(s);
  const R = (e) => { if (!e || !e.getClientRects().length) return null; const r = e.getBoundingClientRect();
                     return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; };
  const st = q('.vh-lb-zoom'), im = q('.vh-lb-zoom .vh-card-img'), card = q('.vh-lb-card'), bar = q('.vh-lb-zbar');
  const vis = (e) => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  return { open: !!lb && !lb.hidden, id: card ? card.dataset.id : null, n: (q('.vh-lb-n') || {}).textContent || '',
           zoom: !!st, ready: !!st && st.classList.contains('vh-lb-zready'),
           s: st ? parseFloat(st.dataset.scale || '0') : 0, fit: st ? parseFloat(st.dataset.fit || '0') : 0,
           stage: R(st), img: R(im), nw: st ? parseFloat(st.dataset.nw || '0') : 0, nh: st ? parseFloat(st.dataset.nh || '0') : 0,
           inw: im ? im.naturalWidth : 0, inh: im ? im.naturalHeight : 0,
           tf: im ? getComputedStyle(im).transform : '', src: im ? im.getAttribute('src') : '',
           bar: vis(bar) ? R(bar) : null, b1: vis(q('.vh-lb-z1')), bfit: vis(q('.vh-lb-zfit')), borig: vis(q('.vh-lb-zorig')),
           origHref: (q('.vh-lb-zorig') || {}).href || '', origTarget: (q('.vh-lb-zorig') || {}).target || '',
           origRel: (q('.vh-lb-zorig') || { rel: '' }).rel,
           pct: (q('.vh-lb-zpct') || {}).textContent || '',
           vv: window.visualViewport ? window.visualViewport.scale : 1,
           vw: innerWidth, vh: innerHeight, sx: document.documentElement.scrollWidth > innerWidth + 1 }; }"""


PV_JS = """() => { const st = document.querySelector('#vh-cards .vh-card-big .vh-cz'), im = st && st.querySelector('.vh-card-img');
  const R = (e) => { if (!e || !e.getClientRects().length) return null; const r = e.getBoundingClientRect();
                     return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; };
  const lb = document.getElementById('vh-lb');
  return { zoom: !!st, ready: !!st && st.classList.contains('vh-lb-zready'), s: st ? parseFloat(st.dataset.scale || '0') : 0,
           fit: st ? parseFloat(st.dataset.fit || '0') : 0, stage: R(st), img: R(im),
           nw: st ? parseFloat(st.dataset.nw || '0') : 0, nh: st ? parseFloat(st.dataset.nh || '0') : 0,
           ta: st ? st.style.touchAction : '', lb: !!lb && !lb.hidden, wp: (window.__wp || []).slice(-1)[0],
           vv: window.visualViewport ? window.visualViewport.scale : 1, sx: document.documentElement.scrollWidth > innerWidth + 1 }; }"""


def _pv_fits(st: dict) -> bool:
    s, i = st["stage"], st["img"]
    return bool(st["ready"] and s and i and abs(st["s"] - st["fit"]) < 1e-3 and i["l"] >= s["l"] - 1 and i["r"] <= s["r"] + 1
                and (abs(i["w"] - s["w"]) < 2 or abs(i["h"] - s["h"]) < 2))


def _u(st: dict, x: float, y: float) -> tuple[float, float]:
    """Bildpunkt (Originalpixel) unter dem Bildschirmpunkt x, y."""
    im = st["img"]
    return (x - im["l"]) / im["w"] * st["nw"], (y - im["t"]) / im["h"] * st["nh"]


def _xy(st: dict, u: float, v: float) -> tuple[float, float]:
    im = st["img"]
    return im["l"] + u / st["nw"] * im["w"], im["t"] + v / st["nh"] * im["h"]


def _fits(st: dict) -> bool:
    s, i = st["stage"], st["img"]
    return bool(s and i and i["l"] >= s["l"] - 1 and i["r"] <= s["r"] + 1 and i["t"] >= s["t"] - 1 and i["b"] <= s["b"] + 1
                and (abs(i["w"] - s["w"]) < 2 or abs(i["h"] - s["h"]) < 2) and abs(st["s"] - st["fit"]) < 1e-3)


def _covers(st: dict) -> bool:
    """Gezoomt nie ins Leere: wo das Bild größer ist als die Bühne, deckt es sie ganz."""
    s, i = st["stage"], st["img"]
    okx = i["w"] <= s["w"] + 1 or (i["l"] <= s["l"] + 1 and i["r"] >= s["r"] - 1)
    oky = i["h"] <= s["h"] + 1 or (i["t"] <= s["t"] + 1 and i["b"] >= s["b"] - 1)
    return okx and oky


def _wait_ready(page) -> None:
    page.wait_for_function("() => { const s = document.querySelector('#vh-lb .vh-lb-zoom');"
                           " return s && s.classList.contains('vh-lb-zready') && parseFloat(s.dataset.fit || '0') > 0; }",
                           timeout=5000)
    page.wait_for_timeout(80)


def _touch(cdp, typ: str, pts: list[tuple[float, float]]) -> None:
    cdp.send("Input.dispatchTouchEvent", {"type": typ, "touchPoints": [
        {"x": x, "y": y, "id": i, "radiusX": 2, "radiusY": 2, "force": 1} for i, (x, y) in enumerate(pts)]})


def run_view(browser, base: str, big: str, sw: str, w: int, h: int, theme: str, ck, shot_dir: str | None) -> None:
    tag = f"{w}-{theme}"
    phone = w < 500
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                              has_touch=phone, is_mobile=phone)
    ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-lz')) {{ sessionStorage.setItem('vhx-lz', '1');"
                        f" localStorage.clear(); }} localStorage.setItem('vh-mode-v1', 'speech');"
                        f" localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
    ctx.route("**/api/card/**", lambda r: r.fulfill(status=200, body=big if BIG in r.request.url else sw,
                                                    content_type="image/svg+xml"))
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    _route(page)
    page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
    page.route("**/api/voice/experimental", lambda r: r.fulfill(json={"voices": []}))
    page.route("**/api/card/**", lambda r: r.fulfill(status=200, body=big if BIG in r.request.url else sw,
                                                     content_type="image/svg+xml"))
    st: dict = {}

    def shot(name: str) -> None:
        if shot_dir:
            page.screenshot(path=str(Path(shot_dir) / f"lbzoom-{name}-{tag}.png"))

    try:
        _start_call(page, base)
        page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
        _data(page, "operator.card", {"id": SW, "seq": 1, "kind": "image", "title": "Swimlane", "text": "",
                                      "url": SW_URL, "mime": "image/svg+xml"})
        _data(page, "operator.card", {"id": TXT, "seq": 2, "kind": "text", "title": "Notiz", "text": "Kurze Notiz."})
        _data(page, "operator.card", {"id": BIG, "seq": 3, "kind": "image", "title": "Ursache Absturz", "text": "",
                                      "url": BIG_URL, "mime": "image/svg+xml"})
        # wie der Mensch: Karten-Ansicht, Karte, Klick aufs Bild öffnet die Lightbox
        page.click("#vh-cards-pv")
        page.click(f'#vh-cards .vh-card-row[data-id="{BIG}"]')
        page.wait_for_function("() => { const s = document.querySelector('#vh-cards .vh-card-big .vh-cz');"
                               " return s && s.classList.contains('vh-lb-zready') && parseFloat(s.dataset.fit || '0') > 0; }",
                               timeout=5000)
        page.evaluate("() => { window.__wp = []; window.addEventListener('wheel', (e) => window.__wp.push(e.defaultPrevented),"
                      " { passive: true }); }")
        pv = page.evaluate(PV_JS)
        ck(f"{tag} preview: framed, fitted", _pv_fits(pv) and pv["nw"] == 3000 and pv["fit"] < 1 and not pv["lb"]
           and pv["ta"] == "pan-y", json.dumps(pv))
        ps = pv["stage"]
        if not phone:
            px, py = ps["l"] + ps["w"] * 0.3, ps["t"] + ps["h"] * 0.4
            u0 = _u(pv, px, py)
            page.mouse.move(px, py)
            for _ in range(3):
                page.mouse.wheel(0, -100)
                page.wait_for_timeout(60)
            page.wait_for_timeout(100)
            pv = page.evaluate(PV_JS)
            x1, y1 = _xy(pv, *u0)
            ck(f"{tag} preview: wheel without key zooms to pointer", pv["s"] > pv["fit"] * 1.5 and abs(x1 - px) <= 5
               and abs(y1 - py) <= 5 and pv["wp"] is True and not pv["lb"] and abs(pv["vv"] - 1) < 1e-6,
               json.dumps({"s": pv["s"], "fit": pv["fit"], "dx": x1 - px, "dy": y1 - py, "wp": pv["wp"]}))
            ck(f"{tag} preview: zoomed covers frame", _covers(pv), json.dumps(pv))
            l0, t0 = pv["img"]["l"], pv["img"]["t"]
            cx, cy = ps["l"] + ps["w"] * 0.5, ps["t"] + ps["h"] * 0.5
            page.mouse.move(cx, cy)
            page.mouse.down()
            page.mouse.move(cx - 40, cy - 20, steps=4)
            page.mouse.up()
            page.wait_for_timeout(150)
            pv = page.evaluate(PV_JS)
            ck(f"{tag} preview: drag pans, click after drag opens nothing", abs((pv["img"]["l"] - l0) + 40) <= 2
               and abs((pv["img"]["t"] - t0) + 20) <= 2 and not pv["lb"],
               json.dumps({"dl": pv["img"]["l"] - l0, "dt": pv["img"]["t"] - t0, "lb": pv["lb"]}))
            page.mouse.dblclick(cx, cy)
            page.wait_for_timeout(150)
            pv = page.evaluate(PV_JS)
            ck(f"{tag} preview: dblclick resets, no lightbox", _pv_fits(pv) and not pv["lb"], json.dumps(pv))
            page.mouse.move(cx, cy)
            page.mouse.wheel(0, 100)
            page.wait_for_timeout(100)
            pv = page.evaluate(PV_JS)
            ck(f"{tag} preview: fitted wheel back passes through (no scroll trap)", _pv_fits(pv) and pv["wp"] is False,
               json.dumps({"s": pv["s"], "wp": pv["wp"]}))
            page.mouse.move(5, 5)
            page.mouse.wheel(0, -100)
            page.wait_for_timeout(60)
            ck(f"{tag} wheel outside image untouched", page.evaluate(PV_JS)["wp"] is False and _pv_fits(page.evaluate(PV_JS)))
        else:
            cdp0 = ctx.new_cdp_session(page)
            cx, cy = ps["l"] + ps["w"] * 0.5, ps["t"] + ps["h"] * 0.5
            u0 = _u(pv, cx, cy)
            _touch(cdp0, "touchStart", [(cx - 20, cy), (cx + 20, cy)])
            for k in range(1, 7):
                _touch(cdp0, "touchMove", [(cx - 20 - 12 * k, cy), (cx + 20 + 12 * k, cy)])
            _touch(cdp0, "touchEnd", [])
            page.wait_for_timeout(150)
            pv = page.evaluate(PV_JS)
            x1, y1 = _xy(pv, *u0)
            ck(f"{tag} preview: pinch zooms to midpoint", pv["s"] > pv["fit"] * 2 and abs(x1 - cx) <= 5 and abs(y1 - cy) <= 5
               and not pv["lb"] and pv["ta"] == "none" and abs(pv["vv"] - 1) < 1e-6,
               json.dumps({"s": pv["s"], "fit": pv["fit"], "dx": x1 - cx, "dy": y1 - cy, "ta": pv["ta"], "vv": pv["vv"]}))
            l0 = pv["img"]["l"]
            _touch(cdp0, "touchStart", [(cx, cy)])
            for k in range(1, 5):
                _touch(cdp0, "touchMove", [(cx - 10 * k, cy)])
            _touch(cdp0, "touchEnd", [])
            page.wait_for_timeout(150)
            pv = page.evaluate(PV_JS)
            ck(f"{tag} preview: one finger pans when zoomed", abs((pv["img"]["l"] - l0) + 40) <= 3 and not pv["lb"],
               json.dumps({"dl": pv["img"]["l"] - l0, "lb": pv["lb"]}))
            for _ in range(2):
                _touch(cdp0, "touchStart", [(cx, cy)])
                _touch(cdp0, "touchEnd", [])
                page.wait_for_timeout(70)
            page.wait_for_timeout(450)
            pv = page.evaluate(PV_JS)
            ck(f"{tag} preview: double tap resets, no lightbox", _pv_fits(pv) and not pv["lb"] and pv["ta"] == "pan-y",
               json.dumps(pv))
            cdp0.detach()
        page.click("#vh-cards .vh-card-big .vh-card-img")
        _wait_ready(page)
        st = page.evaluate(Z_JS)
        ck(f"{tag} fit: open, fitted, buttons", st["open"] and st["id"] == BIG and st["zoom"] and st["nw"] == 3000
           and st["nh"] == 2000 and st["inw"] == 3000 and _fits(st) and st["fit"] < 1 and st["b1"] and st["bfit"] and st["borig"]
           and st["bar"] and st["bar"]["r"] <= w + 0.5 and st["bar"]["b"] <= h + 0.5 and not st["sx"], json.dumps(st))
        ck(f"{tag} orig link attrs", st["origHref"].endswith(BIG_URL) and st["origTarget"] == "_blank"
           and "noopener" in st["origRel"], json.dumps(st))
        stage = st["stage"]
        # Klick aufs Bild bleibt in der Lightbox
        page.mouse.click(stage["l"] + stage["w"] * 0.5, stage["t"] + stage["h"] * 0.5) if not phone else \
            page.touchscreen.tap(stage["l"] + stage["w"] * 0.5, stage["t"] + stage["h"] * 0.5)
        page.wait_for_timeout(400)
        st = page.evaluate(Z_JS)
        ck(f"{tag} click on image: no new tab, still open", len(ctx.pages) == 1 and st["open"] and st["id"] == BIG,
           json.dumps({**st, "pages": len(ctx.pages)}))
        page.evaluate("() => window.vhLbZ && window.vhLbZ.fitNow()")
        st = page.evaluate(Z_JS)

        if not phone:
            # Rad ohne Taste zum Zeiger, zurück bis Einpassen, dann läuft es durch
            px, py = stage["l"] + stage["w"] * 0.6, stage["t"] + stage["h"] * 0.55
            u0 = _u(st, px, py)
            page.mouse.move(px, py)
            for _ in range(3):
                page.mouse.wheel(0, -100)
                page.wait_for_timeout(60)
            page.wait_for_timeout(100)
            st = page.evaluate(Z_JS)
            x1, y1 = _xy(st, *u0)
            ck(f"{tag} wheel without key zooms to pointer", st["s"] > st["fit"] * 1.5 and abs(x1 - px) <= 5 and abs(y1 - py) <= 5
               and abs(st["vv"] - 1) < 1e-6, json.dumps({"s": st["s"], "fit": st["fit"], "dx": x1 - px, "dy": y1 - py}))
            for _ in range(8):
                page.mouse.wheel(0, 100)
                page.wait_for_timeout(40)
            page.wait_for_timeout(100)
            ck(f"{tag} wheel back stops at fit", _fits(page.evaluate(Z_JS)))
            st = page.evaluate(Z_JS)
            # Trackpad-Pinch: viele kleine Events, Bildpunkt unter dem Zeiger driftet nicht (mit und ohne Taste)
            wh = ("([x, y, d, n, ctrl]) => { const el = document.elementFromPoint(x, y);"
                  " for (let i = 0; i < n; i++) el.dispatchEvent(new WheelEvent('wheel', {clientX: x, clientY: y, deltaY: d,"
                  " ctrlKey: ctrl, bubbles: true, cancelable: true})); }")
            fitb = "() => { const b = document.querySelector('#vh-lb .vh-lb-zfit'); b.disabled || b.click(); }"
            for ctrl in (True, False):
                page.evaluate(fitb)
                st = page.evaluate(Z_JS)
                px, py = stage["l"] + stage["w"] * 0.7, stage["t"] + stage["h"] * 0.3
                u0 = _u(st, px, py)
                page.evaluate(wh, [px, py, -3, 25, ctrl])
                page.wait_for_timeout(100)
                st = page.evaluate(Z_JS)
                x1, y1 = _xy(st, *u0)
                ck(f"{tag} pinch 25x dy=-3 ({'ctrl' if ctrl else 'plain'}) keeps point under pointer",
                   st["s"] > st["fit"] * 1.03 and abs(x1 - px) <= 5 and abs(y1 - py) <= 5,
                   json.dumps({"s": st["s"], "fit": st["fit"], "dx": x1 - px, "dy": y1 - py}))
            # Faktor je Event: stetig, monoton, begrenzt (kein Sprung an 50 px)
            fac = []
            for d in (3, 10, 30, 40, 48, 50, 100, 300):
                page.evaluate(fitb)
                page.evaluate(wh, [stage["l"] + stage["w"] * 0.5, stage["t"] + stage["h"] * 0.5, -d, 1, True])
                st = page.evaluate(Z_JS)
                fac.append(st["s"] / st["fit"])
            ck(f"{tag} wheel factor monotone, continuous, capped at the 100 px step",
               all(b >= a for a, b in zip(fac, fac[1:], strict=False)) and all(f <= fac[6] + 1e-9 for f in fac) and fac[0] > 1
               and fac[5] / fac[4] < 1.02 and fac[6] <= 1.26, json.dumps([round(f, 4) for f in fac]))
            page.evaluate(fitb)
            st = page.evaluate(Z_JS)
            # Strg + Rad zum Zeiger
            px, py = stage["l"] + stage["w"] * 0.3, stage["t"] + stage["h"] * 0.35
            u0 = _u(st, px, py)
            page.mouse.move(px, py)
            page.keyboard.down("Control")
            for _ in range(3):
                page.mouse.wheel(0, -100)
                page.wait_for_timeout(60)
            page.keyboard.up("Control")
            page.wait_for_timeout(120)
            st = page.evaluate(Z_JS)
            x1, y1 = _xy(st, *u0)
            ck(f"{tag} ctrl+wheel zooms to pointer", st["s"] > st["fit"] * 1.5 and abs(x1 - px) <= 5 and abs(y1 - py) <= 5,
               json.dumps({"s": st["s"], "fit": st["fit"], "dx": x1 - px, "dy": y1 - py}))
            ck(f"{tag} page not zoomed (visualViewport 1)", abs(st["vv"] - 1) < 1e-6 and not st["sx"], json.dumps(st))
            ck(f"{tag} sharp: size via layout, no scale()", abs(st["img"]["w"] - st["nw"] * st["s"]) < 1.5
               and (st["tf"] in ("none", "") or st["tf"].startswith("matrix(1, 0, 0, 1,")), json.dumps(st))
            ck(f"{tag} zoomed covers stage", _covers(st), json.dumps(st))
            # Ziehen verschiebt; Pfeiltaste beim Ziehen blättert nicht
            l0, t0 = st["img"]["l"], st["img"]["t"]
            sx0, sy0 = stage["l"] + stage["w"] * 0.5, stage["t"] + stage["h"] * 0.5
            page.mouse.move(sx0, sy0)
            page.mouse.down()
            page.mouse.move(sx0 - 60, sy0 - 40, steps=4)
            page.keyboard.press("ArrowRight")
            mid = page.evaluate(Z_JS)
            page.mouse.up()
            st = page.evaluate(Z_JS)
            ck(f"{tag} drag pans by mouse delta", abs((st["img"]["l"] - l0) + 60) <= 2 and abs((st["img"]["t"] - t0) + 40) <= 2,
               json.dumps({"dl": st["img"]["l"] - l0, "dt": st["img"]["t"] - t0}))
            ck(f"{tag} arrow while dragging: no step", mid["id"] == BIG and st["id"] == BIG, json.dumps(mid))
            # weit ziehen: nie über den Rand ins Leere
            page.mouse.move(sx0, sy0)
            page.mouse.down()
            page.mouse.move(sx0 + 3000, sy0 + 3000, steps=6)
            page.mouse.up()
            st = page.evaluate(Z_JS)
            ck(f"{tag} drag clamps at edge", _covers(st) and abs(st["img"]["l"] - stage["l"]) < 1.5
               and abs(st["img"]["t"] - stage["t"]) < 1.5, json.dumps(st))
            shot("zoomed")
            # Knopf Einpassen, dann 1:1
            page.click("#vh-lb .vh-lb-zfit")
            st = page.evaluate(Z_JS)
            ck(f"{tag} button fit", _fits(st), json.dumps(st))
            page.click("#vh-lb .vh-lb-z1")
            st = page.evaluate(Z_JS)
            ck(f"{tag} button 1:1 = original pixels", abs(st["img"]["w"] - st["inw"]) < 1 and abs(st["img"]["h"] - st["inh"]) < 1
               and abs(st["s"] - 1) < 1e-3 and "100" in st["pct"] and _covers(st), json.dumps(st))
            page.click("#vh-lb .vh-lb-zfit")
            # Doppelklick: Einpassen -> 1:1 an der Klickstelle -> Einpassen
            st = page.evaluate(Z_JS)
            px, py = stage["l"] + stage["w"] * 0.5, stage["t"] + stage["h"] * 0.5
            u0 = _u(st, px, py)
            page.mouse.dblclick(px, py)
            page.wait_for_timeout(100)
            st = page.evaluate(Z_JS)
            x1, y1 = _xy(st, *u0)
            ck(f"{tag} dblclick -> 1:1 at point", abs(st["s"] - 1) < 1e-3 and abs(x1 - px) <= 5 and abs(y1 - py) <= 5,
               json.dumps({"s": st["s"], "dx": x1 - px, "dy": y1 - py}))
            page.mouse.dblclick(px, py)
            page.wait_for_timeout(100)
            ck(f"{tag} dblclick again -> fit", _fits(page.evaluate(Z_JS)))
            # Tastatur + - 0
            page.keyboard.press("+")
            s1 = page.evaluate(Z_JS)["s"]
            page.keyboard.press("+")
            s2 = page.evaluate(Z_JS)["s"]
            page.keyboard.press("-")
            s3 = page.evaluate(Z_JS)["s"]
            page.keyboard.press("0")
            st = page.evaluate(Z_JS)
            ck(f"{tag} keys + - 0", s1 > st["fit"] and s2 > s1 and s3 < s2 and _fits(st) and st["id"] == BIG,
               json.dumps({"s1": s1, "s2": s2, "s3": s3, "fit": st["fit"]}))
            # Original in neuem Tab: genau eine neue Seite
            with ctx.expect_page() as pi:
                page.click("#vh-lb .vh-lb-zorig")
            np = pi.value
            np.wait_for_load_state()
            ck(f"{tag} original opens exactly one new tab", len(ctx.pages) == 2 and np.url.endswith(BIG_URL)
               and page.evaluate(Z_JS)["open"], json.dumps({"pages": len(ctx.pages), "url": np.url}))
            np.close()
        else:
            cdp = ctx.new_cdp_session(page)
            cx, cy = stage["l"] + stage["w"] * 0.5, stage["t"] + stage["h"] * 0.5
            u0 = _u(st, cx, cy)
            _touch(cdp, "touchStart", [(cx - 30, cy), (cx + 30, cy)])
            for k in range(1, 7):
                _touch(cdp, "touchMove", [(cx - 30 - 15 * k, cy), (cx + 30 + 15 * k, cy)])
            _touch(cdp, "touchEnd", [])
            page.wait_for_timeout(120)
            st = page.evaluate(Z_JS)
            x1, y1 = _xy(st, *u0)
            ck(f"{tag} pinch zooms to midpoint", st["s"] > st["fit"] * 2 and abs(x1 - cx) <= 5 and abs(y1 - cy) <= 5
               and st["id"] == BIG, json.dumps({"s": st["s"], "fit": st["fit"], "dx": x1 - cx, "dy": y1 - cy}))
            ck(f"{tag} page not zoomed (visualViewport 1)", abs(st["vv"] - 1) < 1e-6 and not st["sx"], json.dumps(st))
            # ein Finger: verschiebt, blättert nicht
            l0 = st["img"]["l"]
            _touch(cdp, "touchStart", [(cx, cy)])
            for k in range(1, 6):
                _touch(cdp, "touchMove", [(cx - 24 * k, cy)])
            _touch(cdp, "touchEnd", [])
            page.wait_for_timeout(150)
            st = page.evaluate(Z_JS)
            ck(f"{tag} one finger pans when zoomed, no step", st["id"] == BIG and abs((st["img"]["l"] - l0) + 120) <= 3
               and _covers(st), json.dumps({"id": st["id"], "dl": st["img"]["l"] - l0}))
            ck(f"{tag} visible buttons on phone", st["bar"] and st["bar"]["l"] >= 0 and st["bar"]["r"] <= w + 0.5
               and st["bar"]["b"] <= h + 0.5, json.dumps(st["bar"]))
            shot("zoomed")
            page.tap("#vh-lb .vh-lb-z1")
            st = page.evaluate(Z_JS)
            ck(f"{tag} button 1:1 = original pixels", abs(st["img"]["w"] - st["inw"]) < 1 and abs(st["s"] - 1) < 1e-3,
               json.dumps(st))
            page.tap("#vh-lb .vh-lb-zfit")
            st = page.evaluate(Z_JS)
            ck(f"{tag} button fit", _fits(st), json.dumps(st))
            # Doppeltipp: Einpassen -> 1:1, nochmal -> Einpassen
            # Zeitstempel der Zeiger-Ereignisse mitschreiben: unter Last (devbox) zeigt die Meldung, ob das Fenster riss
            page.evaluate("() => { window.__pt = []; ['pointerdown', 'pointerup'].forEach((t) => window.addEventListener(t,"
                          " (e) => window.__pt.push(t[7] + Math.round(e.timeStamp)), true)); }")
            def dtap() -> bool:
                """Doppeltipp; False, wenn die Eingabe selbst zu langsam kam (Abstand der pointerup >= 450 ms, Last)."""
                page.evaluate("() => { window.__pt = []; }")
                for _ in range(2):
                    _touch(cdp, "touchStart", [(cx, cy)])
                    _touch(cdp, "touchEnd", [])
                    page.wait_for_timeout(30)
                page.wait_for_timeout(500)
                ups = [int(x[1:]) for x in page.evaluate("() => window.__pt") if x[0] == "u"]
                return len(ups) >= 2 and ups[-1] - ups[-2] < 450

            for rep in range(2):
                for _ in range(3):   # nur wiederholen, wenn der Abstand nachweislich zu groß war (devbox unter Last)
                    if dtap():
                        break
                    print(f"note {tag} double tap: input too slow under load, retry", flush=True)
                    if abs(page.evaluate(Z_JS)["s"] - (1 if rep == 0 else page.evaluate(Z_JS)["fit"])) < 1e-3:
                        break
                if rep == 0:
                    st = page.evaluate(Z_JS)
                    ck(f"{tag} double tap -> 1:1", abs(st["s"] - 1) < 1e-3,
                       json.dumps({"s": st["s"], "pt": page.evaluate("() => window.__pt")}))
            ck(f"{tag} double tap again -> fit", _fits(page.evaluate(Z_JS)))
            # eingepasst: Wischen blättert wie vorher
            _touch(cdp, "touchStart", [(cx + 60, cy)])
            for k in range(1, 6):
                _touch(cdp, "touchMove", [(cx + 60 - 30 * k, cy)])
            _touch(cdp, "touchEnd", [])
            page.wait_for_timeout(150)
            st = page.evaluate(Z_JS)
            ck(f"{tag} fitted: swipe steps", st["id"] == TXT and st["n"] == "2 / 3", json.dumps(st))
            page.keyboard.press("ArrowLeft")
            _wait_ready(page)
            with ctx.expect_page() as pi:
                page.tap("#vh-lb .vh-lb-zorig")
            np = pi.value
            np.wait_for_load_state()
            ck(f"{tag} original opens exactly one new tab", len(ctx.pages) == 2 and np.url.endswith(BIG_URL),
               json.dumps({"pages": len(ctx.pages), "url": np.url}))
            np.close()
        # Blättern setzt den Zoom zurück
        page.bring_to_front()
        page.keyboard.press("+")
        page.keyboard.press("+")
        page.keyboard.press("ArrowRight")
        st = page.evaluate(Z_JS)
        ck(f"{tag} arrow right steps to text", st["id"] == TXT and st["n"] == "2 / 3" and not st["zoom"], json.dumps(st))
        page.keyboard.press("ArrowRight")
        _wait_ready(page)
        st = page.evaluate(Z_JS)
        # SVG nur mit viewBox: 1:1 = viewBox-Breite (1800), nicht der 300-px-Notbehelf
        ck(f"{tag} viewBox svg: fitted, natural from viewBox", st["id"] == SW and _fits(st) and st["nw"] == 1800
           and st["nh"] == 800, json.dumps(st))
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("ArrowLeft")
        _wait_ready(page)
        st = page.evaluate(Z_JS)
        ck(f"{tag} back on big: zoom reset", st["id"] == BIG and _fits(st), json.dumps(st))
        page.keyboard.press("+")
        page.keyboard.press("Escape")
        page.wait_for_timeout(100)
        st = page.evaluate(Z_JS)
        ck(f"{tag} esc closes", not st["open"], json.dumps(st))
        page.evaluate(f"() => window.vhLightboxOpen('{BIG}')")
        _wait_ready(page)
        st = page.evaluate(Z_JS)
        ck(f"{tag} reopen: zoom reset", st["open"] and _fits(st), json.dumps(st))
        ck(f"{tag} final: page zoom 1, no h-scroll", abs(st["vv"] - 1) < 1e-6 and not st["sx"])
        bad = [e for e in errors if "favicon" not in e]
        ck(f"{tag} console errors", not bad, "; ".join(bad))
    except Exception as e:  # noqa: BLE001
        ck(f"{tag} run", False, repr(e) + " " + json.dumps(st)[:300])
    finally:
        ctx.close()


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []
    big, sw = big_svg(), swimlane_svg()

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme in ((1280, 900, "dark"), (1280, 900, "light"), (390, 844, "dark"), (390, 844, "light")):
            run_view(browser, base, big, sw, w, h, theme, ck, shot_dir)
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in rows)
    for name, good, detail in rows:
        print(("PASS " if good else "FAIL ") + name + ("" if good else f"  {detail}"))
    print("GREEN" if ok else "RED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
