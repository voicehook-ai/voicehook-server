"""E2E (headless Chromium): Musik-Modus auf dem Handy (Produktentscheidung 07.10.: "fehlt ein i, Text ist leer").

  1. Das "i" der Musik-Leiste (#vh-music-src .vh-i) öffnet per echtem Tap/Klick einen sichtbaren,
     nicht leeren Erklärtext: "Der Kringel tanzt zu deiner Musik." plus Quellen-Satz passend zu den
     verfügbaren Quellen (nur Mikrofon / Mikrofon + Tab / Mikrofon + Tab + Systemton). Vorher war der
     Text bei Quelle Mikrofon auf dem Handy leer (kein Systemton-, kein Chrome-Hinweis).
  2. Im Musik-Modus keine Zeile "+ Füge deine KI dem Call hinzu" (es gibt keinen Call).
  3. Zurück auf Normal: Musik-Leiste weg, KI-Zeile vor dem Call weiter aus (Regel aus chips_add_ai.py).

Viewports: 390 und 320 mit Handy-Emulation (iPhone und Android: nur Mikrofon) und als schmales
Desktop-Fenster mit Touch (Layout A, Chromium Linux: Mikrofon + Tab, so sah es live aus), 1280 Desktop
Linux (Mikrofon + Tab) und Windows (Mikrofon + Tab + Systemton), DE und EN. /api/* gemockt, livekit-client gefakt, Fake-Mikrofon.
0 Console-Errors überall.

Lauf: python3 tests/e2e/music_mode_mobile.py            (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web python3 tests/e2e/music_mode_mobile.py   (Positivkontrolle: main ROT)
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delta_button as base  # noqa: E402  (gleicher Server, gleiche Fake-LiveKit-Schicht)

SHOTS = os.environ.get("VH_SHOTS")
IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
          "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
ANDROID = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/129.0.0.0 Mobile Safari/537.36")
# Windows-Chromium 141 vortäuschen, damit Systemton als dritte Quelle erscheint
WIN_UAD = ("Object.defineProperty(Navigator.prototype, 'userAgentData', { get: () => ({ platform: 'Windows',"
           " brands: [{ brand: 'Chromium', version: '141' }], mobile: false }) });")
ABOUT = {"de": "Der Kringel tanzt zu deiner Musik.", "en": "The ring dances to your music."}
PICK = {
    ("de", 1): "Er hört über dein Mikrofon zu.",
    ("de", 2): "Wähle Mikrofon oder einen Browser-Tab als Quelle.",
    ("de", 3): "Wähle Mikrofon, einen Browser-Tab oder den Systemton als Quelle.",
    ("en", 1): "It listens through your microphone.",
    ("en", 2): "Choose the microphone or a browser tab as the source.",
    ("en", 3): "Choose the microphone, a browser tab or system audio as the source.",
}

STATE_JS = """() => {
  const box = document.getElementById('vh-music-src'); const i = box.querySelector('.vh-i');
  const info = document.getElementById('vh-msrc-info'); const add = document.getElementById('vh-pres-add');
  const r = i.getBoundingClientRect(), ir = info.getBoundingClientRect(), st = getComputedStyle(info);
  const top = document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2);
  return { music: document.body.classList.contains('vh-music-on'),
           boxShown: !box.hidden && box.getClientRects().length > 0,
           iShown: !i.hidden && r.width > 0, iTop: !!top && i.contains(top), iW: r.width, iH: r.height,
           exp: i.getAttribute('aria-expanded'), infoShown: !info.hidden && st.display !== 'none' && ir.height > 0,
           text: info.innerText.trim(), il: ir.left, ir: ir.right, it: ir.top, ib: ir.bottom,
           opacity: parseFloat(st.opacity), vw: innerWidth, vh: innerHeight,
           opts: [...box.querySelectorAll('.vh-msrc')].filter(b => !b.hidden).length,
           add: !add.hidden && getComputedStyle(add).display !== 'none' && add.getClientRects().length > 0,
           plus: (() => { const p = document.getElementById('vh-pres-plus');
                          return !!p && !p.hidden && p.getClientRects().length > 0 && p.getBoundingClientRect().width > 0; })(),
           presShown: document.getElementById('vh-presence').getClientRects().length > 0 };
}"""


def _shot(page, name: str) -> str:
    if not SHOTS:
        return ""
    Path(SHOTS).mkdir(parents=True, exist_ok=True)
    p = Path(SHOTS) / f"{name}.png"
    page.screenshot(path=str(p))
    return str(p)


def _wait(page, fn, limit_s: float = 4.0, what: str = "") -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit_s:
        if fn():
            return
        time.sleep(0.05)
    raise AssertionError(f"Timeout: {what}")


def run(browser, srv_base: str, label: str, ctx_args: dict, lang: str, phone: bool, n_src: int,
        init: str = "") -> tuple[str, bool, str]:
    tag = f"{label}/{lang}" + ("/handy" if phone else "") + f"/{n_src}-quellen"
    ctx = browser.new_context(locale="de-DE" if lang == "de" else "en-US", permissions=["microphone"], **ctx_args)
    if init:
        ctx.add_init_script(init)
    ctx.add_init_script("try { localStorage.setItem('vh-theme-v1', 'dark'); localStorage.setItem('vh-seen-v1', '1');"
                        " localStorage.removeItem('vh-hints-v1'); } catch (_) {}")
    base._route(ctx, {"logged_in": True})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    name = f"music-{label}-{lang}" + ("-handy" if phone else "") + f"-{n_src}q"
    try:
        page.goto(srv_base + "/")
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        time.sleep(0.6)
        seg = '#vh-mode-row .vh-seg[data-mode="music"]'
        page.tap(seg) if phone else page.click(seg)
        _wait(page, lambda: page.evaluate(STATE_JS)["music"], what="Musik-Modus startet nicht")
        time.sleep(0.8)
        s = page.evaluate(STATE_JS)
        assert s["boxShown"] and s["iShown"], f"{tag}: Musik-Leiste/i fehlt {s}"
        assert s["opts"] == n_src, f"{tag}: {s['opts']} Quellen statt {n_src}"
        assert s["iTop"], f"{tag}: i verdeckt {s}"
        isz = f"{s['iW']:.0f}x{s['iH']:.0f}"
        if phone:
            assert s["iW"] >= 44 - 0.5 and s["iH"] >= 44 - 0.5, f"{tag}: Touch-Ziel i {s['iW']}x{s['iH']}"
        assert s["exp"] == "false" and not s["infoShown"], f"{tag}: Hinweis schon offen {s}"
        assert not s["add"], f"{tag}: KI-Zeile im Musik-Modus sichtbar"
        assert not s["plus"], f"{tag}: Pill + im Musik-Modus sichtbar"
        # echter Tap/Klick auf das i (Playwright prüft Sichtbarkeit, Stabilität, Treffer)
        page.tap("#vh-music-src .vh-i") if phone else page.click("#vh-music-src .vh-i")
        _wait(page, lambda: page.evaluate(STATE_JS)["infoShown"], what="Hinweis nach Tap auf i nicht sichtbar")
        time.sleep(0.3)
        s = page.evaluate(STATE_JS)
        want = ABOUT[lang] + " " + PICK[(lang, n_src)]
        assert s["exp"] == "true", f"{tag}: aria-expanded {s['exp']}"
        assert s["text"], f"{tag}: Hinweistext leer"
        assert s["text"].startswith(want), f"{tag}: Hinweis {s['text']!r} beginnt nicht mit {want!r}"
        assert s["opacity"] > 0.5, f"{tag}: Hinweis fast unsichtbar (opacity {s['opacity']})"
        assert s["il"] >= -0.5 and s["ir"] <= s["vw"] + 0.5 and s["it"] >= 0 and s["ib"] <= s["vh"] + 0.5, \
            f"{tag}: Hinweis außerhalb Viewport {s}"
        assert not s["add"], f"{tag}: KI-Zeile im Musik-Modus sichtbar (nach i)"
        shot = _shot(page, f"{name}-i-offen")
        # zweiter Tap klappt wieder zu
        page.tap("#vh-music-src .vh-i") if phone else page.click("#vh-music-src .vh-i")
        _wait(page, lambda: not page.evaluate(STATE_JS)["infoShown"], what="zweiter Tap klappt nicht zu")
        # zurück auf Normal: Leiste weg, KI-Zeile vor dem Call weiter aus
        if phone:
            page.tap("#vhm-mend")
        else:
            page.click('#vh-mode-row .vh-seg[data-mode="normal"]')
        _wait(page, lambda: not page.evaluate(STATE_JS)["music"], what="Musik endet nicht")
        time.sleep(0.4)
        s = page.evaluate(STATE_JS)
        assert not s["boxShown"], f"{tag}: Musik-Leiste bleibt nach Normal"
        assert not s["add"], f"{tag}: KI-Zeile vor dem Call nach Musik-Ende sichtbar"
        # Pill + (Desktop-Chip-Reihe): nach Musik-Ende wieder da, wo die Chip-Reihe sichtbar ist
        assert s["plus"] == s["presShown"], f"{tag}: Pill + nach Musik-Ende {s['plus']} (Chip-Reihe {s['presShown']})"
        assert not errors, f"Console-Errors: {errors}"
        return (tag, True, f"i {isz} px, Tap -> {want!r}; keine KI-Zeile; Normal ok"
                + (f"; {shot}" if shot else ""))
    except Exception as e:  # noqa: BLE001
        return (tag, False, f"{e} | console={errors}")
    finally:
        ctx.close()


def main() -> int:
    srv, srv_base = base._serve()
    ph = {"device_scale_factor": 3, "is_mobile": True, "has_touch": True}
    narrow = {"device_scale_factor": 2, "has_touch": True}   # schmales Desktop-Fenster, Layout A
    desk = {"viewport": {"width": 1280, "height": 800}, "device_scale_factor": 2}
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for lang in ("de", "en"):
            for w, h in ((390, 844), (320, 640)):
                vp = {"viewport": {"width": w, "height": h}}
                results.append(run(browser, srv_base, f"{w}-iphone", {**vp, **ph, "user_agent": IPHONE}, lang, True, 1))
                results.append(run(browser, srv_base, f"{w}-android", {**vp, **ph, "user_agent": ANDROID}, lang, True, 1))
                results.append(run(browser, srv_base, f"{w}-fenster", {**vp, **narrow}, lang, True, 2))
            results.append(run(browser, srv_base, "1280", desk, lang, False, 2))
            results.append(run(browser, srv_base, "1280-win", desk, lang, False, 3, WIN_UAD))
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for n, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {n}: {detail}")
    print("GRUEN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
