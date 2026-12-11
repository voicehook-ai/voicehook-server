#!/usr/bin/env python3
"""Offline E2E: Aufladen nur mit Login (Produktentscheidung 05.10.2026), web/aufladen.html. Zero cost.

Serves web/ from a local http.server on a free port; /api/* is answered in the
browser (login mocked: X-Wallet-Token "vhw_e2e" + /api/me email_verified true).
Nothing reaches voicehook.ai or Stripe.

Per width (default 390, 1280) and mode (normal, ?embed=1, ?embed=1 inside a
same-origin iframe like the overlay in voice.html):
  logged out:
    * hint "Melde dich an, um aufzuladen" + login button visible, inside the viewport
    * dial, chips, invoice, checkout button, fineprint hidden; no /api/checkout request
    * login button -> /login?next=<aufladen>?amount=20 (iframe: new tab, next=/aufladen)
  logged in:
    * dial + checkout visible, hint hidden; checkout sends X-Wallet-Token
  plus:
    * return from login with ?amount=50 keeps the amount (full round trip via /login)
    * server 401 on checkout (token no longer logged in) -> hint instead of error
    * return from Stripe (?session_id=) -> GET /api/checkout/status -> done view,
      no recovery link anywhere; an old #r= link is ignored
    * open redirect: /login?next=<foreign> and /aufladen?amount=<junk> stay on this origin
    * mail link with next (Team 06.11.): /login?next=/oauth/authorize… sends next with
      POST /api/login; the link /login?next=…#login=<token> lands on next after redeeming
    * EN locale: English hint
  * 0 console errors, no horizontal scroll, screenshots with --shots

Exit: 0 all checks pass, 1 a check failed.

Usage:
  timeout 180 python3 tests/e2e/topup_login.py --shots /tmp/shots
"""
import argparse
import contextlib
import functools
import http.server
import json
import os
import re
import sys
import threading
import urllib.parse

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.abspath(os.path.join(HERE, "..", "..", "web"))
STRIPE = "https://checkout.stripe.test/cs_e2e"
TOKEN = "vhw_e2e_logged_in"
GATE_DE = "Melde dich an, um aufzuladen. Dein Guthaben gehört dann zu deinem Konto."
GATE_EN = "Log in to top up. Your credit then belongs to your account."
CONFIG = {"currency": "EUR", "amounts_eur": [10, 20, 50], "min_eur": 10, "max_eur": 200,
          "checkout_available": True, "approx_eur_per_hour": {"normal": 1, "live": 2}}
GATED = ["#dial", "#chips", "#invoice-opt", "#cta", "#t-fine"]

BOX_JS = """sel => { const e = document.querySelector(sel); if (!e) return null;
  const b = e.getBoundingClientRect(); return b.width ? [b.x, b.y, b.width, b.height] : null; }"""

fails = []
EVIL_HITS = []


def check(ok, msg):
    print(f"  {'PASS' if ok else 'FAIL'}  {msg}", flush=True)
    if not ok:
        fails.append(msg)


@contextlib.contextmanager
def serve(web):
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    handler = functools.partial(Quiet, directory=web)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()


def new_ctx(browser, base, width, locale, sent, *, logged_in, checkout_status=200):
    ctx = browser.new_context(locale=locale, viewport={"width": width, "height": 860})
    if logged_in:
        ctx.add_init_script(f"try {{ localStorage.setItem('vh-wallet-v1', '{TOKEN}'); }} catch (e) {{}}")

    def api(route):
        req = route.request
        url = req.url.split("?", 1)[0]
        tok = req.headers.get("x-wallet-token", "")
        if url.endswith("/api/billing/config"):
            return route.fulfill(json=CONFIG)
        if url.endswith("/api/me"):
            ok = tok == TOKEN
            return route.fulfill(json={"free": None, "balance_eur": 3.5 if ok else None,
                                       "email_masked": "o***@e***.com" if ok else None,
                                       "email_verified": True if ok else None, "topup_url": "/aufladen"})
        if url.endswith("/api/wallet"):
            if tok != TOKEN:
                return route.fulfill(status=401, json={"detail": "wallet token required"})
            return route.fulfill(json={"balance_eur": 3.5, "currency": "EUR", "can_call": True})
        if url.endswith("/api/auth/providers"):
            return route.fulfill(json={"google": True, "github": True, "email": True})
        if url.endswith("/api/login/verify"):
            return route.fulfill(json={"wallet_token": TOKEN, "email_verified": True,
                                       "email_masked": "o***@e***.com",
                                       "balance_eur": 3.5, "currency": "EUR", "can_call": True})
        if url.endswith("/api/checkout/status"):
            if tok != TOKEN:
                return route.fulfill(status=401, json={"detail": "login required"})
            return route.fulfill(json={"credited": True, "balance_eur": 23.5, "currency": "EUR",
                                       "can_call": True})
        if url.endswith("/api/checkout"):
            sent.append({"body": json.loads(req.post_data or "{}"), "token": tok})
            if checkout_status != 200 or tok != TOKEN:
                return route.fulfill(status=401, json={"detail": "login required"})
            return route.fulfill(json={"url": STRIPE, "session_id": "cs_e2e"})
        return route.fulfill(status=404, json={})

    ctx.route(f"{base}/api/**", api)
    ctx.route("https://checkout.stripe.test/**",
              lambda r: r.fulfill(content_type="text/html", body="<title>stripe</title>"))
    # Caddy schreibt /login auf login.html um (infra/caddy/Caddyfile.tmpl); hier nachgestellt.
    with open(os.path.join(WEB, "login.html"), encoding="utf-8") as f:
        login_html = f.read()
    ctx.route(re.compile(re.escape(base) + r"/login(\?.*)?$"),
              lambda r: r.fulfill(content_type="text/html; charset=utf-8", body=login_html))
    with open(os.path.join(WEB, "aufladen.html"), encoding="utf-8") as f:
        topup_html = f.read()
    ctx.route(re.compile(re.escape(base) + r"/aufladen(\?.*)?$"),
              lambda r: r.fulfill(content_type="text/html; charset=utf-8", body=topup_html))
    ctx.route(re.compile(r"https?://([^/]*\.)?evil\.example/.*"),
              lambda r: (EVIL_HITS.append(r.request.url), r.fulfill(body="evil"))[1])
    ctx.route(f"{base}/host.html", lambda r: r.fulfill(
        content_type="text/html",
        body='<!doctype html><body style="margin:0"><iframe id="f" src="/aufladen.html?embed=1" '
             'style="border:0;width:100vw;height:100vh;display:block"></iframe></body>'))
    return ctx


def open_page(ctx, base, mode, errors, path_extra=""):
    page = ctx.new_page()
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))
    url = {"normal": "/aufladen.html", "embed": "/aufladen.html?embed=1", "iframe": "/host.html"}[mode]
    if path_extra:
        url += ("&" if "?" in url else "?") + path_extra
    page.goto(base + url)
    if mode == "iframe":
        page.wait_for_selector("#f")
        frame = page.frame(url=lambda u: "aufladen.html" in u)
        frame.wait_for_load_state()
        return page, frame, page.frame_locator("#f")
    return page, page, page


def visible(root, sel):
    return root.evaluate("s => { const e = document.querySelector(s); if (!e) return false;"
                         " const b = e.getBoundingClientRect(); return !e.closest('[hidden]') && b.width > 0 && b.height > 0; }", sel)


def common(root, tag):
    check(root.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{tag}: no horizontal scroll")


def case_logged_out(browser, base, width, mode, locale, shots):
    tag = f"{width}px {mode} {locale} logged-out"
    print(f"\n== {tag}", flush=True)
    sent, errors = [], []
    ctx = new_ctx(browser, base, width, locale, sent, logged_in=False)
    page, root, scope = open_page(ctx, base, mode, errors)
    root.wait_for_function("() => !document.getElementById('login-box').hidden")
    root.wait_for_function("() => document.querySelectorAll('#chips .chip').length > 0")
    want = GATE_DE if locale.startswith("de") else GATE_EN
    got = scope.locator("#t-gate").inner_text()
    check(got.startswith(want), f"{tag}: hint text {got!r}")
    check(visible(root, "#t-gate") and visible(root, "#login-open"), f"{tag}: hint + login button visible")
    lbl = scope.locator("#login-open").inner_text()
    check(lbl == ("Anmelden" if locale.startswith("de") else "Log in"), f"{tag}: login label {lbl!r}")
    for sel in GATED:
        check(not visible(root, sel), f"{tag}: {sel} hidden")
    vw = root.evaluate("innerWidth")
    b = root.evaluate(BOX_JS, "#login-open")
    check(b is not None and b[0] >= 0 and b[0] + b[2] <= vw and b[3] >= 44, f"{tag}: login button in viewport, >=44px {b}")
    href = root.evaluate("document.getElementById('login-open').getAttribute('href')")
    nxt = urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("next", [""])[0]
    if mode == "iframe":
        check(nxt == "/aufladen?amount=20", f"{tag}: next {nxt!r}")
        check(root.evaluate("document.getElementById('login-open').target") == "_blank", f"{tag}: new tab")
    else:
        check(href.startswith("/login?next=") and nxt == "/aufladen.html?amount=20", f"{tag}: next {nxt!r}")
    common(root, tag)
    if shots:
        page.screenshot(path=os.path.join(shots, f"login-{width}-{mode}-{locale}-out.png"), full_page=True)
    if mode == "normal":
        scope.locator("#login-open").click()
        page.wait_for_url("**/login?next=*")
        page.wait_for_function("() => !document.getElementById('btn-google').disabled")
        check(page.locator("#btn-google").is_visible() and page.locator("#btn-github").is_visible()
              and page.locator("#login-email").is_visible(), f"{tag}: /login shows Google, GitHub, E-Mail")
    check(sent == [], f"{tag}: no /api/checkout request")
    check(not errors, f"{tag}: 0 console errors {errors}")
    ctx.close()


def case_logged_in(browser, base, width, mode, locale, shots):
    tag = f"{width}px {mode} {locale} logged-in"
    print(f"\n== {tag}", flush=True)
    sent, errors = [], []
    ctx = new_ctx(browser, base, width, locale, sent, logged_in=True)
    page, root, scope = open_page(ctx, base, mode, errors)
    root.wait_for_function("() => !document.getElementById('cta').disabled")
    root.wait_for_function("() => !document.getElementById('acct-line').hidden")
    for sel in GATED:
        check(visible(root, sel), f"{tag}: {sel} visible")
    check(not visible(root, "#login-box"), f"{tag}: hint hidden")
    common(root, tag)
    if shots:
        page.screenshot(path=os.path.join(shots, f"login-{width}-{mode}-{locale}-in.png"), full_page=True)
    if mode == "iframe":
        with ctx.expect_page() as pop:
            scope.locator("#cta").click()
        pop.value.close()
    else:
        scope.locator("#cta").click()
        page.wait_for_url(STRIPE)
    check(len(sent) == 1 and sent[0]["token"] == TOKEN and sent[0]["body"].get("amount_eur") == 20,
          f"{tag}: checkout with wallet token {sent}")
    check(not errors, f"{tag}: 0 console errors {errors}")
    ctx.close()


def case_roundtrip(browser, base, width, shots):
    """Ausgeloggt 50 EUR gewählt (per ?amount=50) -> /login -> Link einlösen -> zurück mit 50."""
    tag = f"{width}px roundtrip"
    print(f"\n== {tag}", flush=True)
    sent, errors = [], []
    ctx = new_ctx(browser, base, width, "de-DE", sent, logged_in=False)
    page, root, scope = open_page(ctx, base, "normal", errors, "amount=50")
    root.wait_for_function("() => !document.getElementById('login-box').hidden")
    root.wait_for_function("() => document.querySelectorAll('#chips .chip').length > 0")
    href = page.locator("#login-open").get_attribute("href")
    check("amount%3D50" in href, f"{tag}: login next keeps amount {href}")
    page.locator("#login-open").click()
    page.wait_for_url("**/login?next=*")
    # Rückkehr aus Mail/OAuth: /login?next=...#login=<token>, Klick löst ein (gemockt)
    page.goto(page.url + "#login=vhl_e2e")
    page.reload()
    page.locator("#link-go").click()
    page.wait_for_url("**/aufladen.html*")
    page.wait_for_function("() => !document.getElementById('cta').disabled && !document.getElementById('dial').hidden")
    amt = page.locator("#amt").inner_text().replace("\n", "")
    check("50" in amt, f"{tag}: amount after login {amt!r}")
    check(not visible(page, "#login-box"), f"{tag}: hint gone after login")
    check("amount=" not in page.url, f"{tag}: URL cleaned {page.url}")
    if shots:
        page.screenshot(path=os.path.join(shots, f"login-{width}-roundtrip-after.png"), full_page=True)
    page.locator("#cta").click()
    page.wait_for_url(STRIPE)
    check(sent and sent[-1]["body"].get("amount_eur") == 50, f"{tag}: checkout 50 EUR {sent}")
    check(not errors, f"{tag}: 0 console errors {errors}")
    ctx.close()


def case_server_401(browser, base, width, shots):
    tag = f"{width}px server-401"
    print(f"\n== {tag}", flush=True)
    sent, errors = [], []
    ctx = new_ctx(browser, base, width, "de-DE", sent, logged_in=True, checkout_status=401)
    page, root, scope = open_page(ctx, base, "normal", errors)
    root.wait_for_function("() => !document.getElementById('cta').disabled")
    page.locator("#cta").click()
    page.wait_for_function("() => !document.getElementById('login-box').hidden")
    check(not visible(page, "#cta") and visible(page, "#login-open"), f"{tag}: hint replaces checkout")
    check(page.locator("#msg").is_hidden(), f"{tag}: no error message")
    # 401 auf /api/checkout ist eine erwartete Antwort; der Browser loggt sie als Ressourcenfehler.
    errs = [e for e in errors if "401" not in e]
    check(not errs, f"{tag}: 0 console errors {errs}")
    if shots:
        page.screenshot(path=os.path.join(shots, f"login-{width}-server401.png"), full_page=True)
    ctx.close()


def case_stripe_return(browser, base, width, shots):
    tag = f"{width}px stripe-return"
    print(f"\n== {tag}", flush=True)
    sent, errors = [], []
    ctx = new_ctx(browser, base, width, "de-DE", sent, logged_in=True)
    page = ctx.new_page()
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/aufladen.html?session_id=cs_e2e#r=vhr_old_link")
    page.wait_for_function("() => !document.getElementById('view-done').hidden")
    bal = page.locator("#done-bal").inner_text()
    check("23,50" in bal, f"{tag}: balance after payment {bal!r}")
    check(page.locator("#recovery-box").count() == 0 and "Wiederherstellungs" not in page.locator("body").inner_text(),
          f"{tag}: no recovery link anywhere")
    check(page.url == base + "/aufladen.html", f"{tag}: URL cleaned (no session_id, no #r=) {page.url}")
    common(page, tag)
    if shots:
        page.screenshot(path=os.path.join(shots, f"login-{width}-stripe-return.png"), full_page=True)
    check(not errors, f"{tag}: 0 console errors {errors}")
    ctx.close()


def case_mail_next(browser, base, width):
    """/login?next=/oauth/authorize…: Mail-Anforderung schickt next mit, der Link
    (Format wie billing_routes.login_link) landet nach dem Einlösen auf next."""
    tag = f"{width}px mail-next"
    print(f"\n== {tag}", flush=True)
    nxt = "/oauth/authorize?response_type=code&client_id=agents&state=s1"
    sent, errors, posts = [], [], []
    ctx = new_ctx(browser, base, width, "de-DE", sent, logged_in=False)
    ctx.route(f"{base}/api/login", lambda r: (posts.append(json.loads(r.request.post_data or "{}")),
                                              r.fulfill(json={"sent": True, "expires_in": 900,
                                                              "login_nonce": "n"}))[1])
    ctx.route(f"{base}/oauth/authorize*",
              lambda r: r.fulfill(content_type="text/html", body="<title>authorize</title>"))
    page = ctx.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    login = base + "/login?next=" + urllib.parse.quote(nxt, safe="/")
    page.goto(login)
    page.wait_for_function("() => !document.getElementById('login-go').disabled")
    page.fill("#login-email", "agents@example.org")
    page.locator("#login-go").click()
    page.wait_for_function("() => document.getElementById('login-email').disabled")
    check(len(posts) == 1 and posts[0].get("next") == nxt, f"{tag}: POST /api/login with next {posts}")
    page.goto(login + "#login=vhl_e2e")
    page.reload()
    page.locator("#link-go").click()
    page.wait_for_url(base + "/oauth/authorize*")
    check(page.url == base + nxt, f"{tag}: lands on next {page.url}")
    check(not errors, f"{tag}: no page errors {errors}")
    ctx.close()


def case_open_redirect(browser, base, width):
    tag = f"{width}px open-redirect"
    print(f"\n== {tag}", flush=True)
    for nxt in ("https://evil.example/", "//evil.example/", "/\\evil.example/", "javascript:alert(1)"):
        sent, errors = [], []
        ctx = new_ctx(browser, base, width, "de-DE", sent, logged_in=False)
        page = ctx.new_page()
        page.on("pageerror", lambda e, errs=errors: errs.append(str(e)))
        page.goto(base + "/login?next=" + urllib.parse.quote(nxt, safe="") + "#login=vhl_e2e")
        page.locator("#link-go").click()
        page.wait_for_url(base + "/aufladen*")
        page.wait_for_timeout(300)
        check(page.url.startswith(base + "/aufladen") and not EVIL_HITS,
              f"{tag}: next={nxt!r} -> {page.url} (evil hits {EVIL_HITS})")
        check(not errors, f"{tag}: no page errors {errors}")
        ctx.close()
    sent = []
    ctx = new_ctx(browser, base, width, "de-DE", sent, logged_in=False)
    page = ctx.new_page()
    page.goto(base + "/aufladen.html?amount=" + urllib.parse.quote("//evil.example/", safe=""))
    page.wait_for_function("() => !document.getElementById('login-box').hidden")
    page.wait_for_function("() => document.querySelectorAll('#chips .chip').length > 0")
    href = page.locator("#login-open").get_attribute("href")
    nxt = urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("next", [""])[0]
    check(nxt == "/aufladen.html?amount=20", f"{tag}: junk amount ignored, next {nxt!r}")
    ctx.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--width", type=int, action="append")
    ap.add_argument("--shots")
    a = ap.parse_args()
    widths = a.width or [390, 1280]
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
    with serve(WEB) as base, sync_playwright() as p:
        browser = p.chromium.launch()
        for w in widths:
            for mode in ("normal", "embed", "iframe"):
                case_logged_out(browser, base, w, mode, "de-DE", a.shots)
                case_logged_in(browser, base, w, mode, "de-DE", a.shots)
            case_roundtrip(browser, base, w, a.shots)
            case_server_401(browser, base, w, a.shots)
            case_stripe_return(browser, base, w, a.shots)
        case_open_redirect(browser, base, widths[0])
        case_mail_next(browser, base, widths[0])
        case_logged_out(browser, base, widths[0], "normal", "en-US", a.shots)
        browser.close()
    print(f"\n{'ALL PASS' if not fails else f'{len(fails)} FAIL'}", flush=True)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
