"""E2E (headless Chromium, gemockter LiveKit-Raum): Seite erkennt eine neue Version nach dem Deploy.

Produktentscheidung 10.10.: nach einem Deploy lief bei Nutzern die alte Seite weiter, neue Funktionen erst nach
Neuladen. Kennung = Last-Modified der ausgelieferten HTML; der Testserver simuliert den Deploy,
indem er für voice.html einen neueren Last-Modified liefert.

Szenarien (je frische Seite, 1280 DE und 390 EN):
  same      gleiche Version, Wiederkehren in den Tab: HEAD-Abfrage läuft, nichts passiert (Positivkontrolle)
  idle      Startscreen, neue Version, Wiederkehren in den Tab: Seite lädt neu, danach aktuell, kein zweites Laden
  call      im Call neue Version: nur Hinweis "Neue Version verfügbar. Neu laden" mit Knopf, kein Reload,
            Call läuft weiter; nach dem Auflegen KEIN Reload (Mitschrift bleibt), Hinweis bleibt stehen
            (1280: auch nach 11 s); erst beim Wiederkehren in den Tab lädt sie neu
  music     Musik-Modus wie ein Call: nur Hinweis; Musik aus: kein Reload, Hinweis bleibt; Wiederkehren: neu
  panel     Aussehen-Panel offen (Eingabe): wartet, nach dem Schließen lädt sie neu
  hidden    neue Version bei verstecktem Tab: kein Reload; erst beim Wiederkehren
Jeweils 0 Console-Errors. Lauf: python3 tests/e2e/stale_page_ui.py   (Exit 0 = grün)
"""

from __future__ import annotations

import email.utils
import http.server
import os
import sys
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_end_ui as h  # noqa: E402  (Fake-LiveKit, /api-Stubs, Call-Start)

SHOTS = os.environ.get("SHOTS")
T0 = 1_791_000_000  # Okt. 2026
STATE = {"lm": T0, "heads": 0}
TOAST = {"de": ("Neue Version verfügbar.", "Neu laden"), "en": ("New version available.", "Reload")}


class _V(h._H):
    """voice.html mit simuliertem Deploy-Stand (Last-Modified), nie 304."""

    def do_HEAD(self):
        if self.path.split("?")[0] == "/voice.html":
            STATE["heads"] += 1
        self._fix()
        return super().do_HEAD()

    def do_GET(self):
        self._fix()
        return super().do_GET()

    def _fix(self):
        if "If-Modified-Since" in self.headers:
            del self.headers["If-Modified-Since"]

    def send_header(self, k, v):
        if k == "Last-Modified" and self.path.split("?")[0] in ("/", "/voice.html", "/r/calm-ember-tide-XTWQ"):
            v = email.utils.formatdate(STATE["lm"], usegmt=True)
        return super().send_header(k, v)


def _serve():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _V)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


VISIBLE = "() => document.dispatchEvent(new Event('visibilitychange'))"
MARK = "() => { window.__vhMark = 1; }"
MARKED = "() => window.__vhMark === 1"
TOAST_JS = """() => { const t = document.getElementById('vh-tuo-toast'); const b = t && t.querySelector('.vh-toast-act');
  return { on: !!t && !t.hidden, txt: t ? t.firstChild && t.firstChild.textContent : '', btn: b ? b.textContent : '' }; }"""


def _wait(page, fn, limit: float, what: str):
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit:
        v = fn()
        if v:
            return v
        page.wait_for_timeout(100)   # pumpt Playwright-Events (framenavigated), time.sleep täte es nicht
    raise AssertionError(f"Timeout: {what}")


def _ready(page):
    page.wait_for_function("() => typeof window.vhVersion === 'function' && window.vhMeReady === true", timeout=20000)
    time.sleep(0.3)


def _return(page):
    """Tab weg und wieder da (hidden -> visible)."""
    page.evaluate("""() => { Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
      document.dispatchEvent(new Event('visibilitychange')); }""")
    page.wait_for_timeout(300)
    page.evaluate("() => { delete document.visibilityState; document.dispatchEvent(new Event('visibilitychange')); }")


def _deploy():
    STATE["lm"] += 120


def run_case(browser, base: str, case: str, w: int, hgt: int, lang: str) -> tuple[str, bool, str]:
    tag = f"{case}/{w}/{lang}"
    STATE["lm"], STATE["heads"] = T0, 0
    mobile = w <= 640
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE" if lang == "de" else "en-US",
                              viewport={"width": w, "height": hgt}, is_mobile=mobile, has_touch=mobile)
    ctx.add_init_script(f"try{{localStorage.setItem('vh.lang','{lang}');localStorage.setItem('vh-seen-v1','1');}}catch(_){{}}")
    page = ctx.new_page()
    errors: list[str] = []
    navs: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("framenavigated", lambda f: navs.append(f.url) if f == page.main_frame else None)
    h._route(page)
    try:
        if case == "call":
            h._start_call(page, base)
        else:
            page.goto(base + "/")
        _ready(page)
        page.evaluate(MARK)
        n0 = len(navs)
        if case == "same":
            page.evaluate(VISIBLE)
            _wait(page, lambda: STATE["heads"] >= 1, 3, "HEAD-Abfrage beim Wiederkehren")
            page.wait_for_timeout(2000)
            assert page.evaluate(MARKED) and len(navs) == n0, "gleiche Version: neu geladen"
            assert not page.evaluate(TOAST_JS)["on"], "gleiche Version: Hinweis"
            detail = f"HEAD {STATE['heads']}x, kein Reload, kein Hinweis"
        elif case == "idle":
            _deploy()
            page.evaluate(VISIBLE)
            _wait(page, lambda: len(navs) > n0, 4, "Reload am Startscreen")
            _ready(page)
            v = page.evaluate("() => window.vhVersion()")
            assert v["base"] == STATE["lm"] * 1000 and not v["newer"], f"nach Reload nicht aktuell {v}"
            page.evaluate(MARK)
            page.evaluate(VISIBLE)
            page.wait_for_timeout(1500)
            assert page.evaluate(MARKED), "nach Reload erneut geladen"
            detail = "neue Version -> Reload, danach aktuell"
        elif case in ("call", "music"):
            if case == "music":
                page.click('#vh-mode-row .vh-seg[data-mode="music"]')
                page.wait_for_function("() => document.body.classList.contains('vh-music-on')", timeout=5000)
                time.sleep(0.3)
            _deploy()
            page.evaluate(VISIBLE)
            t = _wait(page, lambda: (lambda x: x if x["on"] else None)(page.evaluate(TOAST_JS)), 4, "Hinweis")
            assert (t["txt"], t["btn"]) == TOAST[lang], f"Hinweistext {t}"
            if SHOTS:
                Path(SHOTS).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(SHOTS) / f"ver-{case}-{w}-{lang}.png"))
            page.wait_for_timeout(2000)
            assert page.evaluate(MARKED) and len(navs) == n0, f"{case}: automatisch neu geladen"
            if case == "call":
                assert page.evaluate("() => window.lkRoom && window.lkRoom.state === 'connected'"), "Call beendet"
                page.click("#btn-vh-call")  # Auflegen
            else:
                # Handy: Modus-Leiste liegt im Musikmodus unter dem Musik-Panel, Klick per DOM
                page.evaluate("""() => document.querySelector('#vh-mode-row .vh-seg[data-mode="normal"]').click()""")
            page.wait_for_timeout(3000)
            assert page.evaluate(MARKED) and len(navs) == n0, f"{case}: nach dem Ende automatisch neu geladen"
            assert page.evaluate(TOAST_JS)["on"], f"{case}: Hinweis nach dem Ende weg"
            if case == "call":
                assert page.evaluate("() => !!document.querySelector('#vh-transcript .vh-tr-row')"), "Mitschrift weg"
                if w > 640:
                    page.wait_for_timeout(8500)   # über die 10 s eines normalen Toasts hinaus
                    assert page.evaluate(TOAST_JS)["on"], "Hinweis nach 11 s weg"
            _return(page)
            _wait(page, lambda: len(navs) > n0, 5, "Reload beim Wiederkehren nach dem Ende")
            _ready(page)
            detail = f"Hinweis '{t['txt']} {t['btn']}', im Call und nach Ende kein Reload, Hinweis bleibt, Wiederkehren lädt"
        elif case == "panel":
            page.evaluate("() => document.getElementById('btn-vh-design').click()")   # Aussehen offen = Eingabe offen
            page.wait_for_function("() => !document.getElementById('vh-design-panel').hidden", timeout=3000)
            _deploy()
            page.evaluate(VISIBLE)
            page.wait_for_timeout(2500)
            assert page.evaluate(MARKED) and len(navs) == n0, "bei offenem Panel neu geladen"
            assert not page.evaluate(TOAST_JS)["on"], "bei offenem Panel Hinweis statt Warten"
            page.evaluate("() => document.getElementById('btn-vh-design').click()")
            _wait(page, lambda: len(navs) > n0, 5, "Reload nach Schließen des Panels")
            detail = "Panel offen: wartet, nach Schließen neu geladen"
        elif case == "hidden":
            page.evaluate("() => { Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' }); }")
            _deploy()
            page.evaluate("() => window.vhVersion && document.dispatchEvent(new Event('visibilitychange'))")
            page.wait_for_timeout(1500)
            assert page.evaluate(MARKED) and len(navs) == n0, "versteckt neu geladen"
            page.evaluate("() => { delete document.visibilityState; }")
            page.evaluate(VISIBLE)
            _wait(page, lambda: len(navs) > n0, 4, "Reload beim Wiederkehren")
            detail = "versteckt kein Reload, beim Wiederkehren neu geladen"
        else:
            raise AssertionError(case)
        assert not errors, f"Console-Errors {errors[:5]}"
        return (tag, True, detail)
    except Exception as e:  # noqa: BLE001
        return (tag, False, f"{e!r}"[:500] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def run() -> int:
    srv, base = _serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, hgt, lang in [(1280, 800, "de"), (390, 844, "en")]:
            for case in ("same", "idle", "call", "music", "panel", "hidden"):
                results.append(run_case(browser, base, case, w, hgt, lang))
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(f"{'OK  ' if good else 'FAIL'} {name}: {detail}")
    print("GRÜN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
