#!/usr/bin/env python3
"""Offline E2E: Gratis-Zeile in Minuten statt Euro (Produktentscheidung 09.10.2026), web/voice.html. Zero cost.

/api/me kommt aus dem ECHTEN Servercode (agent.freetier.free_state in einem Temp-State-Dir):
  * unangetastet  -> "Jeden Tag rund 10 Minuten gratis testen" / "Try it free for about 10 minutes every day"
  * 0,07 von 0,25 EUR echt verbraucht -> "Gratis heute: noch rund 7 Min." / "Free today: about 7 min left"
  * aufgebraucht  -> "Gratis heute aufgebraucht" / "Free for today is used up"
  * nie ein Euro-Betrag in der Gratis-Zeile
Je 390 und 1280 px, de-DE und en-US: Zeile sichtbar und im Viewport, kein H-Scroll, 0 Console-Errors.

Usage: timeout 300 python3 tests/e2e/free_minutes_ui.py --shots /tmp/shots
"""
import argparse
import contextlib
import http.server
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "web"
sys.path.insert(0, str(ROOT / "apps"))
fails = []


def check(ok, msg):
    print(f"  {'PASS' if ok else 'FAIL'}  {msg}", flush=True)
    if not ok:
        fails.append(msg)


def free_states() -> dict:
    os.environ["VOICEHOOK_STATE_DIR"] = tempfile.mkdtemp(prefix="vh-free-e2e-")
    for k in ("VH_FREE_EUR_PER_DAY", "VH_FREE_POT_EUR_MONTH", "VH_FREE_EXEMPT_KEYS", "VH_FREE_EXEMPT_ACCOUNTS",
              "VH_FREE_IP_SALT_SECRET"):
        os.environ.pop(k, None)
    from agent import freetier

    def me(keys):
        st = freetier.free_state(keys)
        return {"eur_left": st["eur_left"], "eur_per_day": st["eur_per_day"],
                "min_left": st["min_left"], "min_per_day": st["min_per_day"]}

    full = me(freetier.identity_keys("anon-e2e-full-0001", "1.1.1.1"))
    k = freetier.identity_keys("anon-e2e-part-0002", "2.2.2.2")
    freetier.add_ueur(k, 70_000)
    part = me(k)
    k = freetier.identity_keys("anon-e2e-gone-0003", "3.3.3.3")
    freetier.add_ueur(k, 250_000)
    gone = me(k)
    return {"full": full, "part": part, "gone": gone}


WANT = {
    ("full", "de"): "Jeden Tag rund 10 Minuten gratis testen",
    ("part", "de"): "Gratis heute: noch rund 7 Min.",
    ("gone", "de"): "Gratis heute aufgebraucht",
    ("full", "en"): "Try it free for about 10 minutes every day",
    ("part", "en"): "Free today: about 7 min left",
    ("gone", "en"): "Free for today is used up",
}


def _router(api: dict):
    """Ein Argument (Playwright reicht sonst die Request als zweites herein)."""
    def route(r):
        path = "/" + r.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        body = api.get(path)
        if body is None:
            return r.fulfill(status=404, body="{}", content_type="application/json")
        return r.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    return route


class _H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(WEB), **k)

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.split("?")[0] == "/":
            self.path = "/voice.html"
        return super().do_GET()


def run(shots):
    states = free_states()
    check(states["full"]["min_left"] == {"normal": 10, "live": 3}, f"server full {states['full']}")
    check(states["part"]["min_left"]["normal"] == 7, f"server part {states['part']}")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width in (320, 390, 1280):
            for loc in ("de-DE", "en-US"):
                lang = loc[:2]
                for name, free in states.items():
                    tag = f"{width}px {loc} {name}"
                    ctx = browser.new_context(locale=loc, viewport={"width": width, "height": 860})
                    page = ctx.new_page()
                    errors = []
                    page.on("console", lambda m, e=errors: m.type == "error" and e.append(m.text))
                    page.on("pageerror", lambda x, e=errors: e.append(str(x)))
                    api = {"/api/me": {"free": free, "balance_eur": None, "email_masked": None},
                           "/api/free/remaining": {"enabled": True, **free},
                           "/api/live/status": {"available": False},
                           "/api/billing/config": {"currency": "EUR", "amounts_eur": [10, 20, 50], "min_eur": 10,
                                                   "max_eur": 200, "checkout_available": True,
                                                   "approx_eur_per_hour": {"normal": 1.83, "live": 11.89}}}

                    page.route("**/api/**", _router(api))
                    page.goto(base + "/")
                    with contextlib.suppress(Exception):  # Text fehlt -> Check unten wird rot
                        page.wait_for_function("() => { const e = document.querySelector('.vh-free-left .vh-me-txt');"
                                               " return e && e.textContent.trim().length > 0; }", timeout=10000)
                    txt = page.evaluate("() => { const e = document.querySelector('.vh-free-left .vh-me-txt');"
                                        " return e ? e.textContent.trim() : ''; }")
                    want = WANT[(name, lang)]
                    check(txt == want, f"{tag}: {txt!r} == {want!r}")
                    check("€" not in txt and "EUR" not in txt, f"{tag}: kein Euro-Betrag")
                    box = page.evaluate("() => { const e = document.querySelector('.vh-free-left');"
                                        " if (!e) return null; const b = e.getBoundingClientRect();"
                                        " return [b.x, b.y, b.width, b.height]; }")
                    vw = page.evaluate("innerWidth")
                    check(box is not None and box[2] > 0 and box[0] >= 0 and box[0] + box[2] <= vw + 0.5,
                          f"{tag}: Zeile sichtbar im Viewport {box}")
                    check(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{tag}: kein H-Scroll")
                    # Kein hängender Trenner: Text endet nie mit "·" in einer eigenen Zeile
                    dangling = page.evaluate("""() => { const t = document.querySelector('.vh-free-left .vh-me-txt');
                      const s = t && t.nextElementSibling; if (!t || !s || !s.classList.contains('vh-sep')) return false;
                      const a = t.getBoundingClientRect(), b = s.getBoundingClientRect();
                      const nxt = s.nextElementSibling ? s.nextElementSibling.getBoundingClientRect() : null;
                      return b.width > 0 && nxt && nxt.top > b.top + 2; }""")
                    check(not dangling, f"{tag}: kein hängender Trenner am Zeilenende")
                    check(errors == [], f"{tag}: 0 Console-Errors {errors[:2]}")
                    if shots:
                        page.screenshot(path=os.path.join(shots, f"free-{width}-{loc}-{name}.png"))
                    ctx.close()
        browser.close()
    srv.shutdown()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots")
    a = ap.parse_args()
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
    run(a.shots)
    print(f"\n{'ALL PASS' if not fails else 'FAILED'}: {len(fails)} failed", flush=True)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
