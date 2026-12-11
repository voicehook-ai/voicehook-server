#!/usr/bin/env python3
"""Offline E2E: Mindestaufladung 10 EUR (Produktentscheidung 09.10.2026), web/aufladen.html. Zero cost.

Serves web/ locally; /api/* is answered in the browser. /api/billing/config comes from the
REAL server code (agent.billing.pricing: min_topup_eur, topup_amounts_eur), so a server-side
change shows up here. Logged in via mocked X-Wallet-Token. Nothing reaches voicehook.ai or Stripe.

Per width (390, 1280) and locale (de-DE, en-US):
  * config from code: min 10, chips exactly 10 / 20 / 50 EUR (no 5), dial aria-valuemin 10
  * keyboard: ArrowDown from 20 stops at 10, never 5; chip 10 -> checkout body amount_eur 10
  * ?amount=5 (return from login) is ignored -> default 20, never below the minimum
  * server 400 on checkout -> range message "ab 10 € bis 200 €" (de) / "from €10 to €200" (en)
  * 0 console errors, no horizontal scroll, chips row inside the viewport, screenshots with --shots
  * --static-only: skip the code config and use the page's built-in fallback (MIN/AMOUNTS in
    aufladen.html), so the page alone also says 10

Exit: 0 all checks pass, 1 a check failed.

Usage:
  timeout 180 python3 tests/e2e/topup_minimum.py --shots /tmp/shots
"""
import argparse
import contextlib
import functools
import http.server
import json
import os
import sys
import threading

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
WEB = os.path.join(ROOT, "web")
sys.path.insert(0, os.path.join(ROOT, "apps"))
TOKEN = "vhw_e2e_min"
STRIPE = "https://checkout.stripe.test/cs_min"

fails = []


def check(ok, msg):
    print(f"  {'PASS' if ok else 'FAIL'}  {msg}", flush=True)
    if not ok:
        fails.append(msg)


def code_config():
    for k in ("VOICEHOOK_TOPUP_MIN_EUR", "VOICEHOOK_TOPUP_MAX_EUR", "VOICEHOOK_TOPUP_AMOUNTS_EUR"):
        os.environ.pop(k, None)
    from agent.billing import pricing

    return {"currency": "EUR", "amounts_eur": pricing.topup_amounts_eur(), "min_eur": pricing.min_topup_eur(),
            "max_eur": pricing.max_topup_eur(), "checkout_available": True,
            "approx_eur_per_hour": {"normal": 1.83, "live": 11.89}}


@contextlib.contextmanager
def serve(web):
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=web))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()


def new_ctx(browser, base, width, locale, cfg, sent, *, checkout_status):
    ctx = browser.new_context(locale=locale, viewport={"width": width, "height": 860})
    ctx.add_init_script(f"try {{ localStorage.setItem('vh-wallet-v1', '{TOKEN}'); }} catch (e) {{}}")

    def api(route):
        req = route.request
        url = req.url.split("?", 1)[0]
        if url.endswith("/api/billing/config"):
            if cfg is None:
                return route.fulfill(status=503, json={})
            return route.fulfill(json=cfg)
        if url.endswith("/api/me"):
            return route.fulfill(json={"free": None, "balance_eur": 3.5, "email_masked": "o***@e***.com",
                                       "email_verified": True, "topup_url": "/aufladen"})
        if url.endswith("/api/wallet"):
            return route.fulfill(json={"balance_eur": 3.5, "currency": "EUR", "can_call": True})
        if url.endswith("/api/auth/providers"):
            return route.fulfill(json={"google": True, "github": True, "email": True})
        if url.endswith("/api/checkout"):
            body = json.loads(req.post_data or "{}")
            sent.append(body)
            if checkout_status == 400:
                return route.fulfill(status=400, json={"detail": "amount must be a whole number between 10 and 200 EUR"})
            return route.fulfill(json={"url": STRIPE, "session_id": "cs_min"})
        return route.fulfill(status=404, json={})

    ctx.route(f"{base}/api/**", api)
    ctx.route("https://checkout.stripe.test/**", lambda r: r.fulfill(content_type="text/html", body="<title>s</title>"))
    return ctx


def open_page(ctx, base, errors, extra=""):
    page = ctx.new_page()
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/aufladen.html" + extra)
    page.wait_for_function("() => document.querySelectorAll('#chips .chip').length > 0 && !document.getElementById('dial').closest('[hidden]')")
    page.wait_for_timeout(150)
    return page


def amount_text(page):
    return page.locator("#amt").inner_text().replace(" ", " ").replace("\xa0", " ").replace("\n", "").strip()


def case(browser, base, width, locale, cfg, shots, static_only):
    de = locale.startswith("de")
    tag = f"{width}px {locale}{' static' if static_only else ''}"
    print(f"\n== {tag}", flush=True)
    sent, errors = [], []
    ctx = new_ctx(browser, base, width, locale, cfg, sent, checkout_status=200)
    page = open_page(ctx, base, errors)
    chips = [c.replace("\xa0", " ").replace(" ", " ") for c in page.locator("#chips .chip").all_inner_texts()]
    want = ["10 €", "20 €", "50 €"] if de else ["€10", "€20", "€50"]
    check(chips == want, f"{tag}: chips {chips} == {want}")
    check(page.get_attribute("#dial", "aria-valuemin") == "10", f"{tag}: aria-valuemin 10")
    page.locator("#dial").focus()
    for _ in range(6):
        page.keyboard.press("ArrowDown")
    got = amount_text(page)
    check(got in ("10€", "€10"), f"{tag}: ArrowDown stops at 10 ({got!r})")
    if shots:
        page.screenshot(path=os.path.join(shots, f"min-{width}-{locale}{'-static' if static_only else ''}.png"), full_page=True)
    vw = page.evaluate("innerWidth")
    b = page.evaluate("() => { const r = document.getElementById('chips').getBoundingClientRect(); return [r.x, r.width]; }")
    check(b[0] >= 0 and b[0] + b[1] <= vw, f"{tag}: chips row inside viewport {b} vw={vw}")
    check(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{tag}: no horizontal scroll")
    if static_only:  # ohne Config kein Checkout (checkout_available unbekannt)
        check([e for e in errors if "503" not in e] == [], f"{tag}: 0 console errors {errors}")
        ctx.close()
        return
    page.locator("#chips .chip").first.click()
    page.locator("#cta").click()
    page.wait_for_timeout(400)
    check(sent and sent[-1].get("amount_eur") == 10, f"{tag}: checkout body amount_eur 10 ({sent[-1:]})")
    ctx.close()

    # Rückweg vom Login mit ?amount=5: unter dem Minimum -> Default 20
    sent2, errors2 = [], []
    ctx = new_ctx(browser, base, width, locale, cfg, sent2, checkout_status=200)
    page = open_page(ctx, base, errors2, "?amount=5")
    got = amount_text(page)
    check(got in ("20€", "€20"), f"{tag}: ?amount=5 ignored -> 20 ({got!r})")
    ctx.close()

    # Server lehnt ab (400) -> Spannen-Hinweis statt "Das hat nicht geklappt"
    sent3, errors3 = [], []
    ctx = new_ctx(browser, base, width, locale, cfg, sent3, checkout_status=400)
    page = open_page(ctx, base, errors3)
    page.locator("#cta").click()
    page.wait_for_function("() => !document.getElementById('msg').hidden")
    msg = page.locator("#msg").inner_text().replace("\xa0", " ").replace(" ", " ")
    want_msg = ("ab 10 € bis 200 €" if de else "from €10 to €200")
    check(want_msg in msg, f"{tag}: 400 -> range message {msg!r}")
    if shots:
        page.screenshot(path=os.path.join(shots, f"min-400-{width}-{locale}{'-static' if static_only else ''}.png"), full_page=True)
    ctx.close()
    errs = errors + errors2 + [e for e in errors3 if "400" not in e]
    check(errs == [], f"{tag}: 0 console errors {errs}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots")
    ap.add_argument("--widths", default="390,1280")
    args = ap.parse_args()
    if args.shots:
        os.makedirs(args.shots, exist_ok=True)
    cfg = code_config()
    check(cfg["min_eur"] == 10 and cfg["amounts_eur"] == [10, 20, 50], f"server config from code {cfg['min_eur']} {cfg['amounts_eur']}")
    with serve(WEB) as base, sync_playwright() as p:
        browser = p.chromium.launch()
        for w in (int(x) for x in args.widths.split(",")):
            for loc in ("de-DE", "en-US"):
                case(browser, base, w, loc, cfg, args.shots, False)
        case(browser, base, 390, "de-DE", None, args.shots, True)   # ohne Config: Seiten-Fallback
        browser.close()
    print(f"\n{'OK' if not fails else 'FAILED'}: {len(fails)} failed", flush=True)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
