"""E2E (headless Chromium): Style per Wischen über den Ring (Produktentscheidung 07.10.).

Echte Touch-Ereignisse über CDP (Input.dispatchTouchEvent: touchstart/move/end, isTrusted).
Handy 390 und 320, je iPhone- und Android-Kennung:
  1. Erstbesuch: Hinweis "Wische über den Kringel, ..." erscheint einmal (nach Reload nicht mehr).
  2. Wischen links = nächster, rechts = vorheriger Style (Panel-Reihenfolge, "Meine Styles" danach),
     Rückmeldung "name · i/n" unter dem Ring (aria-live), Hinweis weg nach dem ersten Wischen.
  3. Langes Wischen = genau 1 Wechsel; Umlauf am Ende (letzter -> erster, erster -> letzter).
  4. Senkrecht, zu kurz (30 px) und zu schräg (> 30°): kein Wechsel, kein preventDefault (Seite/
     Browser behalten die Geste). Tippen: kein Wechsel, click kommt an.
  5. Pinch mit zwei Fingern: Zoom ändert sich, Style nicht.
  6. Style-Zoom über Wischen: earth 0,42x (Inhabers earth, Zoom laut Produktentscheidung 08.10.), Pluto 0,33x.
  7. Bildzeit: Dauer des Wechsels und längstes Bild während 6 Wechseln (rAF), Basis ohne Wechsel.
Musik-Modus und Call (Fake-LiveKit) auf dem Handy: Wischen wechselt ebenfalls.
1280 Desktop: Pfeiltasten (Body-Fokus, Ring-Fokus), nicht im Zoom-Regler und nicht in der
Modus-Radiogruppe; Esc schließt das Panel weiter; kein Hinweis.
prefers-reduced-motion: Hinweis ohne Animation, Namensanzeige ohne Bewegung.
0 Console-Errors (404 /api ausgenommen).

Lauf: python3 tests/e2e/ring_swipe.py   (Exit 0 = grün)
      VH_SHOTS=/verzeichnis  VH_OUT=/datei.json  (optional)
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main  (Positivkontrolle: main ist rot)
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delta_button as base  # noqa: E402  (Server, /api-Mocks, Fake-LiveKit)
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
IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
ANDROID = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/129.0.0.0 Mobile Safari/537.36"
)
PHONE = {"is_mobile": True, "has_touch": True, "device_scale_factor": 3}


def phone(w: int, h: int, ua: str) -> dict:
    return {"viewport": {"width": w, "height": h}, "screen": {"width": w, "height": h}, "user_agent": ua, **PHONE}


PHONES = [
    ("390-iphone", phone(390, 844, IPHONE)),
    ("390-android", phone(390, 844, ANDROID)),
    ("320-iphone", phone(320, 568, IPHONE)),
    ("320-android", phone(320, 568, ANDROID)),
]
HINT = {"de": "Wische über den Kringel, um den Look zu wechseln", "en": "Swipe the ring to change its look"}

STATE_JS = """() => {
  const t = [...document.querySelectorAll('#vh-design-panel .vh-dp-sw')].filter(b => !b.hidden && b.dataset.pal);
  const i = t.findIndex(b => b.classList.contains('on'));
  const nm = document.getElementById('vh-swipe-name'), hi = document.getElementById('vh-swipe-hint');
  const st = window.vhStyleState();
  return { i, n: t.length, pal: st.palette, zoom: st.zoom, auto: (localStorage.getItem('vh-music-state-v3') || '').includes('"auto":true'),
    name: nm ? nm.textContent : null, nameOn: !!(nm && nm.classList.contains('on')), live: nm && nm.getAttribute('aria-live'),
    hint: !!(hi && !hi.hidden && hi.classList.contains('on')), hintText: hi ? hi.innerText.trim() : null,
    scrollH: document.scrollingElement.scrollHeight, clientH: document.scrollingElement.clientHeight };
}"""

RING_JS = """() => { const cv = document.querySelector('body > canvas'), cb = cv.getBoundingClientRect(), r = vhRingScreen();
  const W = innerWidth, H = innerHeight;
  const q = { l: cb.left + r.left / W * cb.width, r: cb.left + r.right / W * cb.width, t: cb.top + r.top / H * cb.height, b: cb.top + r.bottom / H * cb.height };
    // linke Ringseite auf halber Höhe: nicht im Loch, nicht unter Hinweis oben (320 px) oder Rückmeldung unten
  const x = q.l + (q.r - q.l) * 0.13, y = q.t + (q.b - q.t) * 0.5;
  const top = document.elementFromPoint(x, y);
  return { x, y, q, hitCanvas: top === cv, top: top ? (top.id || top.tagName) : null }; }"""

PROBE_JS = """() => { window.__vhProbe = { prevented: [], clicks: 0 };
  window.addEventListener('touchmove', (e) => window.__vhProbe.prevented.push(e.defaultPrevented), { passive: true });
  document.querySelector('body > canvas').addEventListener('click', () => window.__vhProbe.clicks++); }"""

FRAMES_JS = """(ms) => new Promise((res) => { const d = []; let last = performance.now(); const t0 = last;
  const f = (now) => { d.push(now - last); last = now; if (now - t0 < ms) requestAnimationFrame(f); else res(d); };
  requestAnimationFrame(f); })"""


def _shot(page, name: str) -> str | None:
    if not SHOTS:
        return None
    Path(SHOTS).mkdir(parents=True, exist_ok=True)
    p = str(Path(SHOTS) / f"{name}.png")
    page.screenshot(path=p)
    return p


class Touch:
    """Echte Touch-Folgen über CDP (Chromium erzeugt touchstart/move/end mit isTrusted)."""

    def __init__(self, ctx, page):
        self.cdp = ctx.new_cdp_session(page)

    def _ev(self, typ: str, pts: list[tuple[float, float]]) -> None:
        tps = [{"x": x, "y": y, "id": k, "radiusX": 4, "radiusY": 4, "force": 1} for k, (x, y) in enumerate(pts)]
        self.cdp.send("Input.dispatchTouchEvent", {"type": typ, "touchPoints": tps})

    def swipe(self, x: float, y: float, dx: float, dy: float, steps: int = 10, ms: float = 12) -> None:
        self._ev("touchStart", [(x, y)])
        for k in range(1, steps + 1):
            time.sleep(ms / 1000)
            self._ev("touchMove", [(x + dx * k / steps, y + dy * k / steps)])
        self._ev("touchEnd", [])
        time.sleep(0.15)

    def tap(self, x: float, y: float) -> None:
        self._ev("touchStart", [(x, y)])
        time.sleep(0.05)
        self._ev("touchEnd", [])
        time.sleep(0.4)

    def pinch(self, x: float, y: float, d0: float, d1: float, steps: int = 10) -> None:
        self._ev("touchStart", [(x - d0 / 2, y), (x + d0 / 2, y)])
        for k in range(1, steps + 1):
            d = d0 + (d1 - d0) * k / steps
            time.sleep(0.012)
            self._ev("touchMove", [(x - d / 2, y), (x + d / 2, y)])
        self._ev("touchEnd", [])
        time.sleep(0.3)


def _ctx(browser, args: dict, lang: str = "de", **extra):
    ctx = browser.new_context(locale="de-DE" if lang == "de" else "en-US", permissions=["microphone"], **args, **extra)
    base._route(ctx, {"logged_in": False})
    ctx.add_init_script("try { localStorage.setItem('vh-seen-v1', '1'); } catch (_) {}")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" and "404" not in m.text else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    return ctx, page, errs


def _load(page, url: str) -> None:
    page.goto(url)
    page.wait_for_function("() => window.vhRingPerf && window.vhRingPerf.n > 10 && window.vhMeReady", timeout=30000)
    time.sleep(0.5)


def _st(page) -> dict:
    return page.evaluate(STATE_JS)


def _goto_index(page, i: int) -> None:
    page.evaluate(
        "(i) => [...document.querySelectorAll('#vh-design-panel .vh-dp-sw')].filter(b => !b.hidden && b.dataset.pal)[i].click()",
        i,
    )
    time.sleep(0.2)


def _tile_index(page, pal: str) -> int:
    return page.evaluate(
        "(p) => [...document.querySelectorAll('#vh-design-panel .vh-dp-sw')].filter(b => !b.hidden && b.dataset.pal)"
        ".findIndex(b => !b.dataset.my && b.dataset.pal === p)",
        pal,
    )


def run_phone(browser, srv: str, label: str, args: dict) -> dict:
    o: dict = {"label": label}
    ctx, page, errs = _ctx(browser, args)
    _load(page, srv + "/")
    t = Touch(ctx, page)
    page.evaluate(PROBE_JS)
    # 1. Hinweis beim Erstbesuch
    page.wait_for_function("() => window.vhSwipe && window.vhSwipe.hint()", timeout=4000)
    time.sleep(0.4)
    s = _st(page)
    assert s["hintText"] == HINT["de"], f"Hinweistext {s['hintText']!r}"
    o["hint_shot"] = _shot(page, f"hint-{label}")
    ring = page.evaluate(RING_JS)
    assert ring["hitCanvas"], f"Ringpunkt trifft nicht die Canvas: {ring}"
    x, y = ring["x"], ring["y"]
    # 2. links = nächster
    s0 = _st(page)
    n = s0["n"]
    assert n >= 30, f"nur {n} Styles"
    t.swipe(x, y, -120, 6)
    s1 = _st(page)
    exp = (s0["i"] + 1) % n if s0["i"] >= 0 else 0
    assert s1["i"] == exp, f"links: {s0['i']} -> {s1['i']}, erwartet {exp}"
    assert s1["nameOn"] and s1["name"].endswith(f" · {exp + 1}/{n}"), f"Rückmeldung {s1['name']!r}"
    assert s1["name"] == s1["name"].lower() and s1["live"] == "polite", s1
    assert not s1["hint"], "Hinweis nach dem ersten Wischen noch sichtbar"
    assert not s1["auto"], "Wischen zählt nicht als eigene Wahl (auto-Marker gespeichert)"
    o["name_shot"] = _shot(page, f"name-{label}")
    o["name"] = s1["name"]
    # rechts = vorheriger
    t.swipe(x, y, 120, -6)
    s2 = _st(page)
    assert s2["i"] == s0["i"] if s0["i"] >= 0 else s2["i"] == n - 1 or s2["i"] == (exp - 1) % n, f"rechts: s0={s0["i"]} s1={s1["i"]} s2={s2["i"]}"
    # 3. langes Wischen = 1 Wechsel
    i0 = _st(page)["i"]
    t.swipe(x, y, -260, 10, steps=24)
    assert _st(page)["i"] == (i0 + 1) % n, "langes Wischen: mehr als 1 Wechsel"
    # Umlauf
    _goto_index(page, n - 1)
    t.swipe(x, y, -100, 0)
    assert _st(page)["i"] == 0, f"Umlauf letzter->erster: {_st(page)['i']}"
    t.swipe(x, y, 100, 0)
    assert _st(page)["i"] == n - 1, f"Umlauf erster->letzter: {_st(page)['i']}"
    # 4. senkrecht / zu kurz / zu schräg / Tippen
    i0 = _st(page)["i"]
    page.evaluate("() => { window.__vhProbe.prevented = []; }")
    t.swipe(x, y, 4, -160)
    t.swipe(x, y, -6, 160)
    prevented = page.evaluate("() => window.__vhProbe.prevented")
    assert _st(page)["i"] == i0, "senkrechtes Wischen hat gewechselt"
    assert prevented and not any(prevented), f"senkrecht: preventDefault {prevented}"
    t.swipe(x, y, -30, 0)
    assert _st(page)["i"] == i0, "30 px haben gewechselt"
    t.swipe(x, y, -80, 60)  # ~37°
    assert _st(page)["i"] == i0, "schräg (37°) hat gewechselt"
    c0 = page.evaluate("() => window.__vhProbe.clicks")
    t.tap(x, y)
    assert _st(page)["i"] == i0, "Tippen hat gewechselt"
    assert page.evaluate("() => window.__vhProbe.clicks") == c0 + 1, "Tippen: click kam nicht an"
    s = _st(page)
    o["page_scroll"] = {"scrollH": s["scrollH"], "clientH": s["clientH"]}
    # 5. Style-Zoom über Wischen (Erde, Pluto)
    zooms = {}
    for pal, want in (("earth", 0.42), ("pluto", 0.33)):
        k = _tile_index(page, pal)
        _goto_index(page, k - 1)
        ring = page.evaluate(RING_JS)
        t.swipe(ring["x"], ring["y"], -110, 0)
        s = _st(page)
        assert s["pal"] == pal, f"Wischen auf {pal}: {s['pal']}"
        zooms[pal] = round(s["zoom"], 3)
        assert abs(s["zoom"] - want) < 0.01, f"Zoom {pal}: {s['zoom']}, erwartet {want}"
    o["style_zoom"] = zooms
    # 6. Pinch
    i0 = _st(page)["i"]
    z0 = _st(page)["zoom"]
    ring = page.evaluate(RING_JS)
    t.pinch(ring["x"], (ring["q"]["t"] + ring["q"]["b"]) / 2, 60, 180)
    s = _st(page)
    assert s["i"] == i0, "Pinch hat den Style gewechselt"
    assert s["zoom"] > z0 * 1.2, f"Pinch zoomt nicht: {z0} -> {s['zoom']}"
    o["pinch_zoom"] = [round(z0, 3), round(s["zoom"], 3)]
    # 7. Bildzeit
    base_fr = page.evaluate(FRAMES_JS, 1500)
    cost = page.evaluate(
        "() => { const r = []; for (let k = 0; k < 6; k++) { const a = performance.now(); window.vhSwipe.step(1); r.push(performance.now() - a); } return r; }"
    )
    ring = page.evaluate(RING_JS)
    rec = page.evaluate_handle(FRAMES_JS, 2500)
    for _ in range(6):
        t.swipe(ring["x"], ring["y"], -100, 0, steps=6, ms=16)
        time.sleep(0.15)
    sw_fr = rec.json_value()
    o["frames"] = _frames(base_fr, sw_fr, cost)
    # Reload: Hinweis kommt nicht wieder
    _load(page, srv + "/")
    time.sleep(1.8)
    assert not _st(page)["hint"], "Hinweis nach Reload erneut"
    o["console_errors"] = errs
    ctx.close()
    return o


def _frames(base_fr: list, sw_fr: list, cost: list) -> dict:
    def p95(v: list) -> float:
        v = sorted(v)
        return round(v[int(len(v) * 0.95) - 1], 1) if v else 0.0

    return {
        "base_ms_p95": p95(base_fr),
        "base_ms_max": round(max(base_fr), 1),
        "swipe_ms_p95": p95(sw_fr),
        "swipe_ms_max": round(max(sw_fr), 1),
        "switch_cost_ms": [round(c, 1) for c in cost],
    }


def run_mode(browser, srv: str, label: str, args: dict, mode: str) -> dict:
    o: dict = {"label": f"{label}/{mode}"}
    ctx, page, errs = _ctx(browser, args)
    ctx.add_init_script("try { localStorage.setItem('vh-swipe-hint-v1', '1'); } catch (_) {}")
    _load(page, srv + "/")
    t = Touch(ctx, page)
    if mode == "music":
        page.tap('#vh-mode-row .vh-seg[data-mode="music"]')
        page.wait_for_function("() => document.body.classList.contains('vh-music-on')", timeout=5000)
    else:
        page.tap("#btn-vh-delta")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_test1')")
    time.sleep(1.0)
    assert not _st(page)["hint"], "Hinweis trotz gespeichertem Merker"
    ring = page.evaluate(RING_JS)
    assert ring["hitCanvas"], f"{mode}: Ringpunkt trifft {ring['top']}"
    i0, n = _st(page)["i"], _st(page)["n"]
    t.swipe(ring["x"], ring["y"], -110, 0)
    s = _st(page)
    assert s["i"] == ((i0 + 1) % n if i0 >= 0 else 0), f"{mode}: {i0} -> {s['i']}"
    o["shot"] = _shot(page, f"name-{label}-{mode}")
    t.swipe(ring["x"], ring["y"], 110, 0)
    o["i"] = [i0, s["i"], _st(page)["i"]]
    if mode == "call":
        page.evaluate("() => window.lkRoom.disconnect()")
        time.sleep(0.3)
    o["console_errors"] = errs
    ctx.close()
    return o


def run_desktop(browser, srv: str) -> dict:
    o: dict = {"label": "1280"}
    ctx, page, errs = _ctx(browser, {"viewport": {"width": 1280, "height": 800}})
    _load(page, srv + "/")
    time.sleep(1.5)
    assert not _st(page)["hint"], "Hinweis auf dem Desktop"
    page.evaluate("() => document.activeElement && document.activeElement.blur()")
    s0 = _st(page)
    n = s0["n"]
    page.keyboard.press("ArrowRight")
    s1 = _st(page)
    assert s1["i"] == ((s0["i"] + 1) % n if s0["i"] >= 0 else 0), f"ArrowRight {s0['i']} -> {s1['i']}"
    assert s1["nameOn"], "keine Rückmeldung auf dem Desktop"
    o["name_shot"] = _shot(page, "name-1280")
    o["name"] = s1["name"]
    page.keyboard.press("ArrowLeft")
    assert _st(page)["i"] == (s1["i"] - 1) % n, "ArrowLeft"
    # Umlauf per Taste
    _goto_index(page, n - 1)
    page.evaluate("() => document.activeElement && document.activeElement.blur()")
    page.keyboard.press("ArrowRight")
    assert _st(page)["i"] == 0, "Umlauf per Pfeiltaste"
    # Ring fokussiert (Tab-Ziel mit Namen)
    page.focus("body > canvas")
    aria = page.evaluate("() => document.activeElement.getAttribute('aria-label')")
    assert aria and "Pfeiltasten" in aria, f"Ring-Fokus/aria: {aria!r}"
    page.keyboard.press("ArrowRight")
    assert _st(page)["i"] == 1, "ArrowRight bei Ring-Fokus"
    # Modus-Radiogruppe behält ihre Pfeile
    i0 = _st(page)["i"]
    page.focus('#vh-mode-row .vh-seg[data-mode="normal"]')
    page.keyboard.press("ArrowRight")
    time.sleep(0.4)
    music = page.evaluate("() => document.body.classList.contains('vh-music-on')")
    assert _st(page)["i"] == i0, "Pfeil in der Modus-Gruppe hat den Style gewechselt"
    if music:
        page.keyboard.press("ArrowLeft")
        time.sleep(0.4)
    # Zoom-Regler im offenen Panel: Pfeil bewegt den Regler, nicht den Style; Esc schließt Panel
    page.click("#btn-vh-design")
    page.wait_for_selector("#vh-design-panel:not([hidden])", timeout=3000)
    page.focus("#zoom-ctl")
    v0 = page.evaluate("() => document.getElementById('zoom-ctl').value")
    page.keyboard.press("ArrowRight")
    assert _st(page)["i"] == i0, "Pfeil im Zoom-Regler hat den Style gewechselt"
    assert page.evaluate("() => document.getElementById('zoom-ctl').value") != v0, "Zoom-Regler reagiert nicht"
    page.keyboard.press("Escape")
    time.sleep(0.3)
    assert page.evaluate("() => document.getElementById('vh-design-panel').hidden"), "Esc schließt das Panel nicht"
    o["mode_music_toggled_by_arrow"] = music
    o["console_errors"] = errs
    ctx.close()
    return o


def run_reduced(browser, srv: str) -> dict:
    o: dict = {"label": "390-reduced-motion"}
    ctx, page, errs = _ctx(browser, PHONES[0][1], reduced_motion="reduce")
    _load(page, srv + "/")
    page.wait_for_function("() => window.vhSwipe && window.vhSwipe.hint()", timeout=4000)
    time.sleep(0.4)
    o["hint_anim"] = page.evaluate("() => getComputedStyle(document.querySelector('.vh-sw-track i')).animationName")
    o["hint_transform"] = page.evaluate("() => getComputedStyle(document.getElementById('vh-swipe-hint')).transitionProperty")
    assert o["hint_anim"] == "none", f"Hinweis animiert: {o['hint_anim']}"
    o["shot"] = _shot(page, "hint-390-reduced")
    t = Touch(ctx, page)
    ring = page.evaluate(RING_JS)
    t.swipe(ring["x"], ring["y"], -110, 0)
    tp = page.evaluate("() => getComputedStyle(document.getElementById('vh-swipe-name')).transitionProperty")
    assert "transform" not in tp, f"Namensanzeige bewegt sich: {tp}"
    o["name_transition"] = tp
    o["console_errors"] = errs
    ctx.close()
    return o


def run_en(browser, srv: str) -> dict:
    ctx, page, errs = _ctx(browser, PHONES[2][1], lang="en")
    _load(page, srv + "/")
    page.wait_for_function("() => window.vhSwipe && window.vhSwipe.hint()", timeout=4000)
    txt = _st(page)["hintText"]
    assert txt == HINT["en"], f"EN-Hinweis {txt!r}"
    shot = _shot(page, "hint-320-en")
    ctx.close()
    return {"label": "320-en", "hint": txt, "shot": shot, "console_errors": errs}


def main() -> int:
    srv, url = base._serve()
    res: dict = {"phones": [], "modes": [], "other": []}
    bad: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=GL_ARGS)

        def safe(fn, *a):
            try:
                r = fn(*a)
            except Exception as e:  # noqa: BLE001
                r = {"label": "/".join(str(x) for x in a[2:4] if isinstance(x, str)) or fn.__name__, "fail": str(e)}
            if r.get("fail"):
                bad.append(f"{r['label']}: {r['fail']}")
            elif r.get("console_errors"):
                bad.append(f"{r['label']}: Console-Errors {r['console_errors']}")
            return r

        for label, args in PHONES:
            res["phones"].append(safe(run_phone, browser, url, label, args))
        for mode in ("music", "call"):
            for label, args in (PHONES[0], PHONES[3]):
                res["modes"].append(safe(run_mode, browser, url, label, args, mode))
        res["other"].append(safe(run_desktop, browser, url))
        res["other"].append(safe(run_reduced, browser, url))
        res["other"].append(safe(run_en, browser, url))
        browser.close()
    srv.shutdown()
    for o in res["phones"]:
        if "fail" in o:
            continue
        z = o["style_zoom"]
        if abs(z["earth"] - 0.42) > 0.005 or abs(z["pluto"] - 0.33) > 0.005:
            bad.append(f"{o['label']}: Style-Zoom {z}")
        print(o["label"], "name", repr(o["name"]), "zoom", z, "pinch", o["pinch_zoom"], "frames", o["frames"])
    if OUT:
        Path(OUT).write_text(json.dumps(res, indent=1, ensure_ascii=False))
    for b in bad:
        print("FAIL", b)
    if EXPECT_MAIN:
        print("Positivkontrolle main:", "rot wie erwartet" if bad else "UNERWARTET GRÜN")
        return 0 if bad else 1
    print("GRÜN" if not bad else f"ROT ({len(bad)})")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
