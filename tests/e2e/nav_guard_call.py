"""E2E Wisch-Rauswurf (Produktentscheidung 04.12.2026): "Zurück" im Call verlässt die Seite nicht mehr.

Am Bildschirmrand ist waagrechtes Wischen in iOS-Safari und Android-Chrome "eine Seite zurück". Die Seite
lädt selbst zum Wischen ein (Style wechseln); so flog Inhaber aus dem Call.

  back_in_call   Seite davor im Verlauf, Call läuft, history.back(): Seite bleibt, Call verbunden, Adresse
                 wieder die des Calls, Hinweis "Call läuft weiter"
  twice          zweimal zurück: weiter verbunden
  before_call    ohne Call führt "Zurück" wie immer auf die Seite davor (Gegenprobe)
  errors         0 Console-Errors

Fake-LiveKit und /api-Attrappen wie founder_bonus_card.py. Lauf: python3 tests/e2e/nav_guard_call.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from founder_bonus_card import IPHONE_UA, _route, _serve, _start  # noqa: E402

CONNECTED = "() => !!(window.lkRoom && window.lkRoom.state === 'connected')"


def _case(browser, base, width, lang, results):
    phone = width < 500
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE" if lang == "de" else "en-US",
                              viewport={"width": width, "height": 812 if phone else 800},
                              **({"user_agent": IPHONE_UA, "is_mobile": True, "has_touch": True} if phone else {}))
    page = ctx.new_page()
    errors, calls = [], []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    _route(page, logged_in=False, calls=calls)
    name = f"{lang}_{width}"
    try:
        page.goto(base + "/setup.html")                                  # Seite davor im Verlauf
        _start(page, base, en=(lang == "en"))
        assert page.evaluate(CONNECTED)
        url = page.url
        marker = page.evaluate("() => (window.__vhSame = Math.random())")
        for n in (1, 2):
            page.evaluate("() => history.back()")
            time.sleep(0.6)
            assert page.evaluate("() => window.__vhSame") == marker, f"Seite neu geladen (zurück {n})"
            assert page.evaluate(CONNECTED), f"Call weg nach zurück {n}"
            assert page.url == url, (page.url, url)
        txt = page.evaluate("() => { const t = document.querySelector('#vh-tuo-toast'); return t && !t.hidden ? t.innerText : ''; }")
        want = "Call läuft weiter" if lang == "de" else "Call keeps running"
        assert want in txt, f"Hinweis fehlt: {txt!r}"
        assert not errors, f"Console-Errors: {errors}"
        results.append((name, True, "zweimal zurück: Seite bleibt, Call verbunden, Adresse unverändert, Hinweis da"))
    except Exception as e:  # noqa: BLE001
        results.append((name, False, f"{e} | console={errors}"))
    finally:
        ctx.close()


def _before_call(browser, base, results):
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    _route(page, logged_in=False, calls=[])
    try:
        page.goto(base + "/setup.html")
        page.goto(base + "/")
        page.wait_for_selector("#btn-vh-call", timeout=15000)
        page.go_back()
        assert page.url.rstrip("/").endswith("/setup.html"), page.url
        results.append(("before_call", True, "ohne Call führt Zurück auf die Seite davor"))
    except Exception as e:  # noqa: BLE001
        results.append(("before_call", False, str(e)))
    finally:
        ctx.close()


def main() -> int:
    srv, base = _serve()
    results: list = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for width, lang in ((320, "de"), (390, "en"), (1280, "de")):
            _case(browser, base, width, lang, results)
        _before_call(browser, base, results)
        browser.close()
    srv.shutdown()
    for name, ok, detail in results:
        print("PASS" if ok else "FAIL", name + ":", detail)
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
