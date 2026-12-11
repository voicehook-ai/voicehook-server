#!/usr/bin/env python3
"""Offline E2E for the first screen (#vh-purpose: headline, clip, points; Paket B 22.10.)
in web/voice.html. Zero cost.

Serves web/ from a local http.server on a free port; /api/* is answered with {}
in the browser, nothing reaches voicehook.ai or LiveKit.

Checks per width (default 320, 375, 390, 1280; plus a touch phone at 390 for the
html.vh-phone layout; short touch phones 375x667, 360x640, 320x568):
  * phones up to 900 px high (Karte 130: 375x812, 390x844): ring top (measured from the pixels, card made
    invisible) not covered by the card; subline folded behind "More", toggles
  * visible on first load, DE text from the i18n table
  * no bounding-box overlap with the header (logo, top buttons, #vhm-head)
    and header boxes unchanged by the hint (nothing pushed)
  * hidden while a call runs (#vh-presence.vh-in-call), back after it
  * hidden in music mode (body.vh-music-on), back in Normal
  * X hides it, stays hidden after reload, back after the localStorage key is removed
  * localStorage throwing: still visible and dismissable
  * board image (variant C, 01.12.2026): loaded, the file for the UI language, alt text set
  * no overlap with the bottom buttons / dock; no horizontal scroll
  * "Add your AI" before "Talk to Delta" (primary, for every visitor); on a real phone
    (html.vh-handheld, Paket A) "Email me the link" instead (tests/e2e/mobile_gate.py)
  * 0 console errors

Exit: 0 all checks pass, 1 a check failed.

Usage:
  timeout 90 python3 tests/e2e/purpose_banner.py
  timeout 60 python3 tests/e2e/purpose_banner.py --width 390 --shots /tmp/shots
"""
import argparse
import contextlib
import functools
import http.server
import os
import sys
import threading

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.abspath(os.path.join(HERE, "..", "..", "web"))
KEY = "vh-purpose-dismissed-v2"
COMPACT_H = 900   # Handys bis zu dieser Höhe: kompakte Karte ("Mehr"), wie @media in voice.html
HEAD = ["label", "btn-info", "btn-theme", "btn-vh-design", "btn-vh-account", "vhm-head"]
DE_START = "5 Tage Arbeit in 2."  # Positionierung Produktentscheidung 22.10. (Paket B)
EN_START = "5 days of work in 2."
DE_LINES = ["5 Tage Arbeit in 2.", "Aus meinem Alltag als Entwickler",
            "Ein Board für alle deine Coding-Agenten: wer arbeitet, wer hängt, welche Entscheidung auf dich wartet. Du antwortest per Stimme, sie arbeiten weiter.",
            "Status und Aufgaben jeder Session an einem Ort", "Offene Entscheidungen gesammelt, in Sekunden beantwortet",
            "Ein Koordinator, mit dem du sprichst, statt fünf Terminals",
            "funktioniert mit Claude Code, Codex, Cursor, jedem Agent mit MCP"]
EN_LINES = ["5 days of work in 2.", "From my day-to-day as a developer",
            "One board for all your coding agents: who is working, who is stuck, which decision is waiting on you. You answer by voice, they keep working.",
            "Status and tasks of every session in one place", "Open decisions collected, answered in seconds",
            "A coordinator you talk to instead of five terminals",
            "works with Claude Code, Codex, Cursor, any agent with MCP"]
LOW = ["vh-bottom-bar", "vh-transcript-wrap"]
IMG_JS = """() => { const v = document.getElementById('vh-hero-img'); if (!v) return null;
  return { src: new URL(v.currentSrc || v.src).pathname, ok: v.complete && v.naturalWidth === 1440, alt: v.alt,
           video: document.querySelectorAll('#vh-purpose video').length }; }"""
LINES_JS = """() => [...document.querySelectorAll('#vh-purpose .vh-hero-h, #vh-purpose .vh-hero-fine, #vh-purpose .vh-hero-sub,'
  + ' #vh-purpose .vh-hero-pts li, #vh-purpose .vh-hero-works')].map(e => e.textContent.trim())"""
ORDER_JS = """() => { const hh = document.documentElement.classList.contains('vh-handheld');
  const a = document.getElementById(hh ? 'btn-vh-mail' : 'btn-vh-call'), b = document.getElementById('btn-vh-delta');
  if (!a || !b || b.hidden || !a.getClientRects().length) return null; const x = a.getBoundingClientRect(), y = b.getBoundingClientRect();
  return x.bottom <= y.top + 0.5 || x.right <= y.left + 0.5; }"""

BOX_JS = """id => { const e = document.getElementById(id); if (!e || e.hidden) return null;
  if (getComputedStyle(e).display === 'none') return null;
  const b = e.getBoundingClientRect(); return b.width ? [b.x, b.y, b.width, b.height] : null; }"""

# Ring-Oberkante sichtbar gemessen (Produktentscheidung 22.10.: auf kurzen Handys darf die Karte die obere
# Ringhälfte nicht verdecken). Karte unsichtbar (Layout bleibt), Screenshot, oberste Zeile
# unter dem Kopf mit hellen Ring-Partikeln (max(r,g,b) > 140, >= 3 Pixel) = Ring-Oberkante.
RING_TOP_JS = """async (b64) => {
  const img = new Image(); img.src = 'data:image/png;base64,' + b64; await img.decode();
  const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
  const g = c.getContext('2d'); g.drawImage(img, 0, 0);
  const k = img.width / innerWidth, head = document.getElementById('vhm-head');
  const y0 = Math.ceil(((head && head.getBoundingClientRect().bottom) || 56) * k);
  const bar = document.getElementById('vh-transcript-wrap') || document.getElementById('vh-bottom-bar');
  const y1 = Math.floor(((bar && bar.getBoundingClientRect().top) || innerHeight) * k);
  const d = g.getImageData(0, 0, img.width, img.height).data;
  for (let y = y0; y < y1; y++) {
    let n = 0;
    for (let x = 0; x < img.width; x++) { const i = (y * img.width + x) * 4; if (Math.max(d[i], d[i + 1], d[i + 2]) > 140) n++; }
    if (n >= 3) return y / k;
  }
  return null; }"""


def ring_top(page):
    import base64
    page.evaluate("document.getElementById('vh-purpose').style.visibility = 'hidden'")
    page.wait_for_timeout(150)
    y = page.evaluate(RING_TOP_JS, base64.b64encode(page.screenshot()).decode())
    page.evaluate("document.getElementById('vh-purpose').style.visibility = ''")
    return y


fails = []


def check(ok, msg):
    print(f"  {'PASS' if ok else 'FAIL'}  {msg}", flush=True)
    if not ok:
        fails.append(msg)


def text(page):
    loc = page.locator("#vh-purpose .vh-hero-h")
    return loc.inner_text() if loc.count() else ""


def overlap(a, b):
    return bool(a and b and a[0] < b[0] + b[2] and b[0] < a[0] + a[2]
                and a[1] < b[1] + b[3] and b[1] < a[1] + a[3])


@contextlib.contextmanager
def serve(web):
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    handler = functools.partial(Quiet, directory=web)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/voice.html"
    finally:
        srv.shutdown()


def new_page(browser, url, kw, locale="de-DE", init=None):
    ctx = browser.new_context(locale=locale, **kw)
    if init:
        ctx.add_init_script(init)
    ctx.route("**/api/**", lambda r: r.fulfill(status=200, content_type="application/json", body="{}"))
    page = ctx.new_page()
    errs = []
    page.on("console", lambda m: m.type == "error" and errs.append(m.text))
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.goto(url)
    page.wait_for_timeout(1200)
    return ctx, page, errs


def run_case(browser, url, name, kw, shots):
    print(f"[{name}]")
    ctx, page, errs = new_page(browser, url, kw)
    vis = page.is_visible("#vh-purpose")
    check(vis, "visible on first load")
    check(text(page).startswith(DE_START), "DE text via i18n")
    check(page.evaluate(LINES_JS) == DE_LINES, "DE headline, small print, subline, 3 points, agents line exact")
    page.wait_for_timeout(1500)
    v = page.evaluate(IMG_JS)
    check(bool(v) and v["ok"] and v["src"] == "/img/landing/board-de.png" and v["alt"].startswith("Schaubild") and not v["video"], f"DE board image {v}")
    low = {h: page.evaluate(BOX_JS, h) for h in LOW}
    bb = page.evaluate(BOX_JS, "vh-purpose")
    heads = {h: page.evaluate(BOX_JS, h) for h in HEAD}
    hit = [h for h in HEAD if overlap(bb, heads[h])]
    check(not hit, f"no overlap with header {hit or ''} box={bb and [round(v) for v in bb]}")
    hit = [h for h in LOW if overlap(bb, low[h])]
    check(not hit, f"no overlap with bottom buttons / dock {hit or ''}")
    check(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "no horizontal scroll")
    check(page.evaluate(ORDER_JS) is True, "'Add your AI' (phone: 'Email me the link') before 'Talk to Delta'")
    if kw.get("is_mobile"):
        # Handys (Touch): Ring ganz unter der Karte, kurze (Produktentscheidung 22.10.) und normale Höhen
        # (Karte 130: 375x812, 390x844). Positivkontrolle: alter Stand -> FAIL.
        # Schmale Desktop-Fenster zeigen den Ring seit jeher übergroß, daher nur Handys.
        page.wait_for_timeout(1500)   # Lab-Ring eingeschwungen
        rt = ring_top(page)
        check(rt is not None and bb is not None and bb[1] + bb[3] <= rt,
              f"ring top not covered by the card (card bottom {bb and round(bb[1] + bb[3])}, ring top {rt and round(rt)})")
        check(bb is not None and bb[0] >= 0 and bb[0] + bb[2] <= kw["viewport"]["width"], "card within the viewport width")
    if kw["viewport"]["height"] <= COMPACT_H and kw["viewport"]["width"] <= 640:
        sub, more = page.is_visible("#vh-purpose .vh-hero-sub"), page.is_visible("#vh-hero-more")
        check(not sub and more, f"short: subline folded, 'More' shown (sub {sub}, more {more})")
        if more:
            page.click("#vh-hero-more")
            page.wait_for_timeout(100)
            check(page.is_visible("#vh-purpose .vh-hero-sub") and page.is_visible("#vh-purpose .vh-hero-works"), "'More' unfolds subline and agents line")
            page.click("#vh-hero-more")
            page.wait_for_timeout(100)
            check(not page.is_visible("#vh-purpose .vh-hero-sub"), "'Less' folds again")
    else:
        check(not page.is_visible("#vh-hero-more"), "tall: no 'More' toggle, all lines visible")
    if shots:
        page.screenshot(path=os.path.join(shots, f"purpose-{name}.png"))
    page.evaluate("(document.getElementById('vh-purpose') || {}).hidden = true")
    page.wait_for_timeout(50)
    check(heads == {h: page.evaluate(BOX_JS, h) for h in HEAD}, "header not moved by the hint")
    page.reload()
    page.wait_for_timeout(800)
    page.evaluate("document.getElementById('vh-presence').classList.add('vh-in-call')")
    page.wait_for_timeout(50)
    check(not page.is_visible("#vh-purpose"), "hidden during a call")
    page.evaluate("document.getElementById('vh-presence').classList.remove('vh-in-call')")
    page.wait_for_timeout(50)
    check(page.is_visible("#vh-purpose"), "back after the call")
    # Musik-Modus (Produktentscheidung 07.10.): Hinweis aus, zurück in Normal wieder da
    page.evaluate("document.querySelector('.vh-seg[data-mode=music]').click()")
    page.wait_for_timeout(600)
    check(page.evaluate("document.body.classList.contains('vh-music-on')"), "music mode on")
    check(not page.is_visible("#vh-purpose"), "hidden in music mode")
    page.evaluate("""() => { const n = document.querySelector('.vh-seg[data-mode=normal]');
      if (n && n.getClientRects().length) n.click(); else { const s = document.getElementById('vhm-mend'); (s || n).click(); } }""")
    page.wait_for_timeout(600)
    check(not page.evaluate("document.body.classList.contains('vh-music-on')"), "back to normal mode")
    check(page.is_visible("#vh-purpose"), "back after music mode")
    if page.locator("#vh-purpose-x").count():
        page.click("#vh-purpose-x")
    check(not page.is_visible("#vh-purpose"), "hidden after X")
    page.reload()
    page.wait_for_timeout(800)
    check(not page.is_visible("#vh-purpose"), "still hidden after reload")
    page.evaluate(f"localStorage.removeItem('{KEY}')")
    page.reload()
    page.wait_for_timeout(800)
    check(page.is_visible("#vh-purpose"), "visible again after removing the key")
    check(not errs, f"0 console errors {errs or ''}")
    ctx.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--width", type=int, action="append", help="default: 320 390 1280 + phone 390")
    ap.add_argument("--shots", help="directory for screenshots")
    ap.add_argument("--only", help="run only the case with this name (e.g. 375x667-phone)")
    ap.add_argument("--web", default=WEB, help="web root to serve (negative control: an old checkout)")
    a = ap.parse_args()
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
    heights = {320: 640, 375: 812, 390: 844, 1280: 800}
    cases = [(str(w), {"viewport": {"width": w, "height": heights.get(w, 800)}}) for w in (a.width or [320, 375, 390, 1280])]
    if not a.width:
        phone = lambda w, h: {"viewport": {"width": w, "height": h}, "screen": {"width": w, "height": h},  # noqa: E731
                              "is_mobile": True, "has_touch": True}
        cases.append(("390-phone", phone(390, 844)))
        cases.append(("375x812-phone", phone(375, 812)))   # Karte 130: normale Handys kompakt
        # Kurze Handys (Produktentscheidung 22.10.): Ring vollständig unter der Karte
        cases += [(f"{w}x{h}-phone", phone(w, h)) for w, h in ((375, 667), (360, 640), (320, 568))]
    with serve(a.web) as url, sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            for name, kw in cases:
                if not a.only or name == a.only:
                    run_case(browser, url, name, kw, a.shots)
            print("[no-localStorage, en]")
            ctx, page, errs = new_page(browser, url, {"viewport": {"width": 390, "height": 844}}, locale="en-US",
                                       init="Object.defineProperty(window,'localStorage',{get(){throw new Error('blocked')}})")
            check(page.is_visible("#vh-purpose"), "visible without localStorage")
            check(text(page).startswith(EN_START), "EN text via i18n")
            check(page.evaluate(LINES_JS) == EN_LINES, "EN lines exact")
            page.wait_for_timeout(1500)
            ve = page.evaluate(IMG_JS)
            check(bool(ve) and ve["ok"] and ve["src"] == "/img/landing/board-en.png" and ve["alt"].startswith("Illustration"), f"EN board image {ve}")
            if page.locator("#vh-purpose-x").count():
                page.click("#vh-purpose-x")
            check(not page.is_visible("#vh-purpose"), "dismissable without localStorage")
            check(not [e for e in errs if "purpose" in e.lower()], "no purpose-related errors")
            ctx.close()
        finally:
            browser.close()
    print(f"{'OK' if not fails else 'FAILED'}: {len(fails)} failed check(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
