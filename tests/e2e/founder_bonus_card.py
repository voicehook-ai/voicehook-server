"""E2E (headless Chromium, gemockter LiveKit-Raum): Gründer-Bonus-Karte nach dem ersten Agent-Call.

Produktentscheidung 21.10.2026: +50 % auf die erste Aufladung bis 31.10. Karte direkt nach dem ersten
erfolgreichen Agent-Call (nicht vorher), genutzte Minuten, Restminuten gratis, Preisbeispiel,
ein Klick zu Stripe (bestehender Checkout POST /api/checkout).

Szenarien (je frische Seite, web/voice.html lokal ausgeliefert, /api/* gemockt, die
Antwort von /api/bonus/offer hat die Form des echten Endpunkts, Zahlen aus billing/pricing.py):
  no_agent      Call nur mit Delta, Auflegen -> keine Karte, kein Abruf /api/bonus/offer
  agent_de_375  Agent tritt bei, Auflegen -> Karte (Deutsch, 375 px), Screenshot
  agent_de_1280 dasselbe bei 1280 px, Screenshot; Klick "Später" schließt
  agent_en_375  Englisch (/en), 375 px, Screenshot
  agent_en_1280 Englisch, 1280 px, Screenshot
  checkout      angemeldet: Klick auf den Knopf -> POST /api/checkout {amount_eur: 20} -> Stripe-URL
  guest_once    Gast: Karte höchstens einmal je Browser (zweiter Agent-Call ohne Karte)
  low_balance   operator.notice low_balance mit bonus_pct -> Zeile zeigt das Angebot
Jeweils 0 Console-Errors, Karte ohne horizontalen Überlauf.
Lauf: python3 tests/e2e/founder_bonus_card.py [ausgabe-ordner]   (Exit 0 = grün)
"""

from __future__ import annotations

import functools
import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from call_end_ui import API as BASE_API  # noqa: E402
from call_end_ui import (  # noqa: E402
    FAKE_LK,  # noqa: E402
    _serve,
    _start_call,
)

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/shots/conversion"))
OFFER = {"show": True, "pct": 50, "last_day": "2026-10-31", "free_min_left": 6,
         "example": {"pay_eur": 20, "credit_eur": 30.0, "approx_hours": 16.4, "approx_eur_per_hour": 1.83},
         "logged_in": True, "checkout_available": True, "topup_url": "/aufladen"}
# Karte ohne Rabatt (07.12.2026): Form von billing_routes._plain_offer, wenn der Gründer-Bonus abgelaufen ist
PLAIN = {"show": True, "bonus": False, "free_min_left": 6, "min_topup_eur": 10,
         "logged_in": True, "checkout_available": True, "topup_url": "/aufladen"}
STRIPE = "https://checkout.stripe.test/c/pay/cs_test_bonus"
IPHONE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1")


def _route(page, *, logged_in: bool, calls: list, offer: dict | None = None):
    api = dict(BASE_API)
    if logged_in:
        api["/api/me"] = {**api["/api/me"], "balance_eur": 0.0, "email_masked": "k***@e***.de",
                          "email_verified": True}
    api["/api/bonus/offer"] = {**(offer or OFFER), "logged_in": logged_in}
    api["/api/me/voice"] = {"voice": ""}
    api["/api/me/styles"] = {"items": [], "version": 0}
    api["/api/invite-room"] = {**api["/api/host-call"], "invite_url": "http://x/r/calm-ember-tide-XTWQ", "expires_in": 3600}
    api["/api/checkout"] = {"url": STRIPE, "session_id": "cs_test_bonus"}
    # 07.12.: seit #1011 und dem Stimmen-Fenster rufen die Seiten diese drei ab; ohne Attrappe 404 als Console-Error
    api.setdefault("/api/voices", {"groups": [], "default": {}})
    api.setdefault("/api/besuch/config", {"stage": "off"})
    api.setdefault("/api/room/watch-sessions", {"owner": True, "machines": []})

    def handler(route):
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        calls.append((route.request.method, path, route.request.post_data))
        body = api.get(path)
        if body is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    page.route("**/api/**", handler)
    page.route("**/livekit-client*", lambda r: r.fulfill(status=200, body=FAKE_LK,
                                                          content_type="application/javascript"))
    page.route(STRIPE + "*", lambda r: r.fulfill(status=200, body="<html><title>stripe</title></html>",
                                                 content_type="text/html"))


def _start(page, base, en=False):
    if not en:
        return _start_call(page, base)
    page.goto(base + "/r/calm-ember-tide-XTWQ?go=1&lang=en")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_test1')")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.micOn", timeout=5000)


def _agent_and_hangup(page):
    page.evaluate("() => window.lkRoom._agentJoin('claude-mbp-ab12')")
    time.sleep(0.4)
    page.click("#btn-vh-call")


def _card_visible(page) -> bool:
    return page.evaluate("() => { const m = document.getElementById('vh-bonus'); return !!m && !m.hidden; }")


def _wait_card(page, limit_s=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit_s:
        if _card_visible(page):
            return
        time.sleep(0.05)
    raise AssertionError("Bonus-Karte nicht sichtbar")


def _check_layout(page, width):
    box = page.evaluate("""() => { const c = document.querySelector('#vh-bonus .vh-bonus-card').getBoundingClientRect();
        return {l: c.left, r: c.right, w: c.width, sw: document.documentElement.scrollWidth, vw: innerWidth}; }""")
    assert box["l"] >= 0 and box["r"] <= box["vw"] + 0.5, box
    assert box["sw"] <= box["vw"], f"horizontaler Überlauf {box}"
    over = page.evaluate("""() => [...document.querySelectorAll('#vh-bonus .vh-bonus-card *')]
        .filter(e => e.offsetParent && e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).overflow !== 'visible').length""")
    assert over == 0, f"{over} Elemente laufen über"
    return box


def run() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    srv, base = _serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])

        def scenario(name, *, width=1280, logged_in=True, locale="de-DE", offer=None):
            def deco(fn):
                @functools.wraps(fn)
                def wrapped():
                    phone = width < 500  # Handy: iPhone-UA + Touch, damit die Handy-Weiche (#602) mitläuft
                    ctx = browser.new_context(permissions=["microphone"], locale=locale,
                                              viewport={"width": width, "height": 812 if phone else 800},
                                              device_scale_factor=2,
                                              **({"user_agent": IPHONE_UA, "is_mobile": True, "has_touch": True}
                                                 if phone else {}))
                    if logged_in:
                        ctx.add_init_script("try { localStorage.setItem('vh-wallet-v1', 'vhw_test'); } catch (_) {}")
                    page = ctx.new_page()
                    errors, calls = [], []
                    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on("response", lambda r: errors.append("404 " + r.url) if r.status == 404 else None)
                    _route(page, logged_in=logged_in, calls=calls, offer=offer)
                    try:
                        detail = fn(page, calls)
                        assert not errors, f"Console-Errors: {errors}"
                        results.append((name, True, detail))
                    except Exception as e:  # noqa: BLE001
                        results.append((name, False, f"{e} | console={errors}"))
                    finally:
                        ctx.close()
                return wrapped
            return deco

        @scenario("no_agent")
        def _no_agent(page, calls):
            _start_call(page, base)
            page.click("#btn-vh-call")
            time.sleep(2.0)
            assert not _card_visible(page), "Karte ohne Agent-Call"
            assert not [c for c in calls if c[1] == "/api/bonus/offer"], "Abruf ohne Agent"
            return "keine Karte, kein Abruf"

        def shot(lang, width):
            def fn(page, calls):
                _start(page, base, en=(lang == "en"))
                assert not _card_visible(page), "Karte schon vor dem Call-Ende"
                _agent_and_hangup(page)
                _wait_card(page)
                time.sleep(0.3)
                box = _check_layout(page, width)
                txt = page.inner_text("#vh-bonus .vh-bonus-card").replace("\xa0", " ")
                if lang == "de":
                    for want in ("1\nMinute genutzt", "6\nMinuten heute noch gratis",  # Einzahl/Mehrzahl (22.10.)
                                 "6", "Minuten heute noch gratis", "+50 %", "bis 31.10.",
                                 "20 € aufladen, 30 € bekommen", "rund 16 Stunden"):
                        assert want in txt, (want, txt)
                else:
                    for want in ("1\nminute used", "6\nfree minutes left today",  # singular/plural (22.10.) "+50 %", "until 31 Oct",
                                 "Top up €20, get €30", "about 16 hours"):
                        assert want in txt, (want, txt)
                assert "\u2014" not in txt and "\u2013" not in txt
                p = OUT / f"bonus-{lang}-{width}.png"
                page.screenshot(path=str(p))
                if width == 1280 and lang == "de":
                    page.click("#vh-bonus .vh-bonus-later")
                    assert not _card_visible(page), "Später schließt nicht"
                return f"{p} card={box['w']:.0f}px"
            return fn

        scenario("agent_de_375", width=375)(shot("de", 375))()
        scenario("agent_de_1280", width=1280)(shot("de", 1280))()
        scenario("agent_en_375", width=375, locale="en-US")(shot("en", 375))()
        scenario("agent_en_1280", width=1280, locale="en-US")(shot("en", 1280))()

        def plain(lang, width, guest=False):
            def fn(page, calls):
                _start(page, base, en=(lang == "en"))
                _agent_and_hangup(page)
                _wait_card(page)
                time.sleep(0.3)
                box = _check_layout(page, width)
                txt = page.inner_text("#vh-bonus .vh-bonus-card").replace("\xa0", " ")
                assert not page.is_visible("#vh-bonus .vh-bonus-deal"), "Rabatt-Zeile sichtbar ohne Bonus"
                assert "%" not in txt and "31.10" not in txt and "undefined" not in txt and "NaN" not in txt, txt
                cta = page.inner_text("#vh-bonus .vh-bonus-cta")
                if lang == "de":
                    for want in ("1\nMinute genutzt", "6\nMinuten heute noch gratis", "Aufladen ab 10 €."):
                        assert want in txt, (want, txt)
                    assert cta == ("Anmelden und aufladen" if guest else "Guthaben aufladen"), cta
                else:
                    for want in ("1\nminute used", "6\nfree minutes left today", "Top up from €10."):
                        assert want in txt, (want, txt)
                    assert cta == "Top up credit", cta
                p = OUT / f"plain-{lang}-{width}{'-gast' if guest else ''}.png"
                page.screenshot(path=str(p))
                page.click("#vh-bonus .vh-bonus-cta")          # kein Checkout-POST: Aufladen-Overlay
                time.sleep(0.4)
                assert not _card_visible(page), "Karte bleibt nach Klick offen"
                assert not [c for c in calls if c[1] == "/api/checkout"], "Checkout ohne Betragswahl"
                return f"{p} card={box['w']:.0f}px cta={cta!r}"
            return fn

        scenario("plain_de_320", width=320, offer=PLAIN)(plain("de", 320))()
        scenario("plain_de_390", width=390, offer=PLAIN)(plain("de", 390))()
        scenario("plain_de_1280", width=1280, offer=PLAIN)(plain("de", 1280))()
        scenario("plain_en_390", width=390, locale="en-US", offer=PLAIN)(plain("en", 390))()
        scenario("plain_gast_de_1280", width=1280, logged_in=False, offer=PLAIN)(plain("de", 1280, guest=True))()

        @scenario("checkout")
        def _checkout(page, calls):
            _start_call(page, base)
            _agent_and_hangup(page)
            _wait_card(page)
            with page.expect_navigation(url=STRIPE + "*", timeout=5000):
                page.click("#vh-bonus .vh-bonus-cta")
            post = [c for c in calls if c[1] == "/api/checkout"]
            assert post and post[0][0] == "POST" and json.loads(post[0][2])["amount_eur"] == 20, post
            return "ein Klick -> POST /api/checkout 20 EUR -> Stripe"

        @scenario("guest_once", logged_in=False)
        def _guest_once(page, calls):
            _start_call(page, base)
            _agent_and_hangup(page)
            _wait_card(page)
            txt = page.inner_text("#vh-bonus .vh-bonus-cta")
            assert txt == "Anmelden und aufladen", txt
            page.click("#vh-bonus .vh-bonus-later")
            page.click("#btn-vh-call")                                 # zweiter Call
            page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
            n = len([c for c in calls if c[1] == "/api/bonus/offer"])
            _agent_and_hangup(page)
            time.sleep(2.0)
            assert not _card_visible(page), "Gast sieht die Karte zweimal"
            assert len([c for c in calls if c[1] == "/api/bonus/offer"]) == n
            return "Gast: einmal, Knopf Anmelden"

        @scenario("low_balance")
        def _low(page, calls):
            _start_call(page, base)
            page.evaluate("""() => window.lkRoom._data('agent-AJ_test1', 'operator.notice',
                {kind: 'low_balance', reason: 'free', minutes_left: 2, bonus_pct: 50})""")
            time.sleep(0.4)
            t = page.inner_text("#vh-low-bal")
            assert "+50 % auf die erste Aufladung bis 31.10." in t, t
            return t.strip()[:90]

        _no_agent()
        _checkout()
        _guest_once()
        _low()
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(("PASS " if good else "FAIL ") + name + ": " + str(detail))
    return 0 if ok and len(results) == 8 else 1


if __name__ == "__main__":
    sys.exit(run())
