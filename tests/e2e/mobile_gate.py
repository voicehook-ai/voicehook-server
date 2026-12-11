#!/usr/bin/env python3
"""Offline E2E for the phone gate (Paket A, Conversion 22.10.) in web/voice.html. Zero cost.

Serves web/ from a local http.server on a free port; /api/* is answered with {} in the
browser (POST /api/login is captured, never sent), nothing reaches voicehook.ai or LiveKit.

Phone (iPhone UA, touch, 375x812 and short 375x667), DE and EN:
  * "Add your AI" hidden; hint, "Email me the link" (full width, first), then
    "Open on computer" and "Try the voice" side by side; labels not cut off
  * buttons inside the viewport, no overlap with the first screen card, no horizontal scroll
  * "Email me the link": sheet with the explanation, invalid address warns, valid address
    POSTs /api/login {email, lang, desk: true} and says "open it on your computer";
    Escape and X close it
  * "Open on computer": navigator.share gets <origin>/go/desk; without share the short
    link is copied and shown
  * Positive controls: logged in (/api/me email_verified) and in a call the gate is off and
    "Add your AI" is back
Desktop 1280 and a narrow desktop window (375, no touch, desktop UA): unchanged from
Paket B ("Add your AI" visible, gate buttons hidden).
0 console errors everywhere.

Exit: 0 all checks pass, 1 a check failed.

Usage:
  timeout 120 python3 tests/e2e/mobile_gate.py
  timeout 120 python3 tests/e2e/mobile_gate.py --shots ~/shots/conversion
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
WEB = os.path.abspath(os.path.join(HERE, "..", "..", "web"))
IPHONE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1")
DESK_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
           "Chrome/130.0.0.0 Safari/537.36")
TXT = {
    "de": {"hint": "Deine KI fügst du am Rechner hinzu.", "mail": "Link an mich schicken",
           "open": "Am Rechner öffnen", "try": "Probier die Stimme", "sent": "Gesendet. Öffne die Mail am Rechner.",
           "sheet": "Öffne ihn am Rechner"},
    "en": {"hint": "You add your AI on your computer.", "mail": "Email me the link",
           "open": "Open on computer", "try": "Try the voice", "sent": "Sent. Open the email on your computer.",
           "sheet": "Open it on your computer"},
}
BOX_JS = """id => { const e = document.getElementById(id); if (!e || e.hidden) return null;
  if (getComputedStyle(e).display === 'none') return null;
  const b = e.getBoundingClientRect(); return b.width ? [b.x, b.y, b.width, b.height] : null; }"""
LBL_JS = """id => { const e = document.getElementById(id); if (!e) return null;
  const l = [...e.querySelectorAll('.lbl, .lbl-try')].find(x => getComputedStyle(x).display !== 'none');
  return l ? { t: l.textContent.trim(), cut: l.scrollWidth > l.clientWidth + 1 || e.scrollWidth > e.clientWidth + 1 } : null; }"""
SHARE_STUB = """window.__shared = []; Object.defineProperty(navigator, 'share', { configurable: true,
  value: d => { window.__shared.push(d); return Promise.resolve(); } });"""

fails = []


def check(ok, msg):
    print(f"  {'PASS' if ok else 'FAIL'}  {msg}", flush=True)
    if not ok:
        fails.append(msg)


def overlap(a, b):
    return bool(a and b and a[0] < b[0] + b[2] - 0.5 and b[0] < a[0] + a[2] - 0.5
                and a[1] < b[1] + b[3] - 0.5 and b[1] < a[1] + a[3] - 0.5)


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


def phone_kw(h=812, ua=IPHONE_UA):
    return {"viewport": {"width": 375, "height": h}, "screen": {"width": 375, "height": h},
            "is_mobile": True, "has_touch": True, "user_agent": ua, "device_scale_factor": 2}


def open_page(browser, url, kw, lang, me=None, init=None, login_status=200):
    ctx = browser.new_context(locale="de-DE" if lang == "de" else "en-US", **kw)
    if init:
        ctx.add_init_script(init)
    posts = []
    ctx.route("**/api/**", lambda r: r.fulfill(status=200, content_type="application/json", body="{}"))
    if me is not None:
        ctx.route("**/api/me", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(me)))

    def login(r):
        if r.request.method != "POST":
            return r.fallback()
        posts.append(json.loads(r.request.post_data or "{}"))
        body = {"sent": True, "expires_in": 900, "login_nonce": "n"} if login_status == 200 else {"detail": "x"}
        r.fulfill(status=login_status, content_type="application/json", body=json.dumps(body))
    ctx.route("**/api/login", login)
    page = ctx.new_page()
    errs = []
    page.on("console", lambda m: m.type == "error" and errs.append(m.text))
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(url + ("/voice.html" if lang == "de" else "/en.html"))
    page.wait_for_timeout(1500)
    return ctx, page, errs, posts


def gate_on(page):
    return page.evaluate("""() => document.documentElement.classList.contains('vh-handheld')
      && document.body.classList.contains('vh-first-visit')""")


def phone_case(browser, url, lang, h, shots):
    t = TXT[lang]
    name = f"{lang}-375x{h}"
    print(f"[phone {name}]")
    ctx, page, errs, posts = open_page(browser, url, phone_kw(h), lang, init=SHARE_STUB)
    check(gate_on(page), "html.vh-handheld + first visit")
    check(page.evaluate(BOX_JS, "btn-vh-call") is None, "'Add your AI' hidden on the phone")
    check(page.evaluate(BOX_JS, "vh-pres-add") is None, "'+ Add your AI to the call' line hidden on the phone")
    hint, mail, desk, delta = (page.evaluate(BOX_JS, i) for i in ("vh-desk-hint", "btn-vh-mail", "btn-vh-desk", "btn-vh-delta"))
    check(all([hint, mail, desk, delta]), "hint and three buttons visible")
    check(page.inner_text("#vh-desk-hint").strip() == t["hint"], f"hint text {page.inner_text('#vh-desk-hint')!r}")
    for bid, want in (("btn-vh-mail", t["mail"]), ("btn-vh-desk", t["open"]), ("btn-vh-delta", t["try"])):
        lb = page.evaluate(LBL_JS, bid)
        check(bool(lb) and lb["t"] == want and not lb["cut"], f"{bid} label {lb}")
    if all([hint, mail, desk, delta]):
        check(hint[1] + hint[3] <= mail[1] + 0.5 and mail[1] + mail[3] <= desk[1] + 0.5, "order: hint, mail, then row")
        check(abs(desk[1] - delta[1]) < 1 and desk[0] + desk[2] <= delta[0] + 0.5, "'Open on computer' left of 'Try the voice', one row")
        check(mail[2] >= 375 - 2 * 12 - 2 and mail[3] >= 52, f"mail button full width, >= 52 px high {[round(v) for v in mail]}")
        vw, vh = page.evaluate("[innerWidth, innerHeight]")
        check(all(b[0] >= 0 and b[0] + b[2] <= vw + 0.5 and b[1] + b[3] <= vh + 0.5 for b in (mail, desk, delta)), "buttons inside viewport")
        card = page.evaluate(BOX_JS, "vh-purpose")
        bar = page.evaluate(BOX_JS, "vh-bottom-bar")
        check(not overlap(card, bar), f"no overlap first screen card / buttons card={card and [round(v) for v in card]} bar={bar and [round(v) for v in bar]}")
    check(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "no horizontal scroll")
    if shots and h == 812:
        page.screenshot(path=os.path.join(shots, f"A-{lang}-375.png"))

    # Link an mich schicken
    page.click("#btn-vh-mail")
    page.wait_for_timeout(150)
    check(page.is_visible("#vh-desk-sheet"), "mail sheet opens")
    check(t["sheet"] in page.inner_text("#vh-desk-sheet"), "sheet explains: open the link on the computer")
    sb = page.evaluate(BOX_JS, "vh-desk-sheet")
    check(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "sheet: no horizontal scroll")
    page.fill("#vh-desk-email", "kein-at")
    page.click("#vh-desk-send")
    page.wait_for_timeout(100)
    check(page.evaluate("document.getElementById('vh-desk-msg').classList.contains('warn')") and not posts, "invalid address warns, nothing sent")
    page.fill("#vh-desk-email", "test@example.com")
    check(page.is_hidden("#vh-desk-msg"), "warning clears while typing")
    if shots and h == 812:
        page.screenshot(path=os.path.join(shots, f"A-{lang}-375-mail.png"))
    page.click("#vh-desk-send")
    page.wait_for_timeout(300)
    check(len(posts) == 1 and posts[0].get("desk") is True and posts[0].get("email") == "test@example.com"
          and posts[0].get("lang") == lang, f"POST /api/login with desk:true {posts}")
    check(page.inner_text("#vh-desk-msg").strip() == t["sent"], f"sent message {page.inner_text('#vh-desk-msg')!r}")
    page.keyboard.press("Escape")
    page.wait_for_timeout(100)
    check(not page.is_visible("#vh-desk-sheet"), "Escape closes the sheet")
    check(bool(sb), "sheet had a box")

    # Am Rechner öffnen: navigator.share
    page.click("#btn-vh-desk")
    page.wait_for_timeout(200)
    shared = page.evaluate("window.__shared")
    check(len(shared) == 1 and shared[0].get("url") == url + "/go/desk", f"share gets /go/desk {shared}")

    # Positivkontrolle: im Call (vh-first-visit fällt weg) ist "Add your AI" wieder da
    page.evaluate("document.body.classList.remove('vh-first-visit')")
    page.wait_for_timeout(50)
    check(page.evaluate(BOX_JS, "btn-vh-call") is not None and page.evaluate(BOX_JS, "btn-vh-mail") is None,
          "without first-visit state: 'Add your AI' back, gate off")
    check(not errs, f"0 console errors {errs or ''}")
    ctx.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", help="directory for screenshots (A-<lang>-375.png, A-<lang>-1280.png)")
    a = ap.parse_args()
    shots = os.path.expanduser(a.shots) if a.shots else None
    if shots:
        os.makedirs(shots, exist_ok=True)
    with serve(WEB) as url, sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            for lang in ("de", "en"):
                for h in (812, 667):
                    phone_case(browser, url, lang, h, shots)

            print("[phone de, no navigator.share: copy]")
            ctx, page, errs, _ = open_page(browser, url, phone_kw(), "de",
                                           init="Object.defineProperty(navigator, 'share', { configurable: true, value: undefined });")
            ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=url)
            page.click("#btn-vh-desk")
            page.wait_for_timeout(300)
            clip = page.evaluate("navigator.clipboard.readText()")
            check(clip == url + "/go/desk", f"short link copied {clip!r}")
            check("/go/desk" in page.inner_text("body"), "short link shown in the toast")
            check(not errs, f"0 console errors {errs or ''}")
            ctx.close()

            print("[phone de, mail fails 429]")
            ctx, page, errs, posts = open_page(browser, url, phone_kw(), "de", login_status=429)
            page.click("#btn-vh-mail")
            page.fill("#vh-desk-email", "test@example.com")
            page.click("#vh-desk-send")
            page.wait_for_timeout(300)
            check(page.evaluate("document.getElementById('vh-desk-msg').classList.contains('warn')")
                  and not page.is_disabled("#vh-desk-send"), "429: warning, can retry")
            ctx.close()

            print("[phone de, logged in: positive control]")
            ctx, page, errs, _ = open_page(browser, url, phone_kw(), "de", me={"email_verified": True, "email_masked": "t***@e***"})
            check(not page.evaluate("document.body.classList.contains('vh-first-visit')"), "logged in: no first-visit state")
            check(page.evaluate(BOX_JS, "btn-vh-call") is not None, "logged in: 'Add your AI' visible")
            check(page.evaluate(BOX_JS, "btn-vh-mail") is None and page.evaluate(BOX_JS, "btn-vh-desk") is None, "logged in: gate off")
            ctx.close()

            for lang in ("de", "en"):
                print(f"[desktop 1280 {lang}: unchanged]")
                ctx, page, errs, _ = open_page(browser, url, {"viewport": {"width": 1280, "height": 800}}, lang)
                check(not page.evaluate("document.documentElement.classList.contains('vh-handheld')"), "no vh-handheld")
                check(page.evaluate(BOX_JS, "btn-vh-call") is not None, "'Add your AI' visible")
                check(all(page.evaluate(BOX_JS, i) is None for i in ("vh-desk-hint", "btn-vh-mail", "btn-vh-desk")), "gate hidden")
                lb = page.evaluate(LBL_JS, "btn-vh-delta")
                check(bool(lb) and lb["t"] == ("Mit Delta sprechen" if lang == "de" else "Talk to Delta"), f"delta label unchanged {lb}")
                if shots:
                    page.screenshot(path=os.path.join(shots, f"A-{lang}-1280.png"))
                check(not errs, f"0 console errors {errs or ''}")
                ctx.close()

            print("[narrow desktop window 375, no touch: unchanged]")
            ctx, page, errs, _ = open_page(browser, url, {"viewport": {"width": 375, "height": 812}, "user_agent": DESK_UA}, "de")
            check(page.evaluate("document.documentElement.classList.contains('vh-phone')"), "phone layout (narrow)")
            check(not page.evaluate("document.documentElement.classList.contains('vh-handheld')"), "but not handheld")
            check(page.evaluate(BOX_JS, "btn-vh-call") is not None and page.evaluate(BOX_JS, "btn-vh-mail") is None,
                  "'Add your AI' visible, gate hidden")
            check(not errs, f"0 console errors {errs or ''}")
            ctx.close()
        finally:
            browser.close()
    print(f"{'OK' if not fails else 'FAILED'}: {len(fails)} failed check(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
