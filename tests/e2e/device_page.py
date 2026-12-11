#!/usr/bin/env python3
"""Offline E2E: Rechner verbinden (/device) und Kontoseite "Verbundene Rechner" (Hausmeister,
Produktentscheidung 28.10.2026). Zero cost: echte API (uvicorn agent.server:app, frisches
VOICEHOOK_STATE_DIR), web/ lokal serviert, /api/* im Browser an den lokalen Server. Nichts
erreicht voicehook.ai, kein LiveKit.

Je Breite (320, 390, 1280):
  * ausgeloggt mit ?code=: nur "Anmelden", Link /login?next=/device?code=<code>
  * angemeldet: Rechnername + Code (ABCD-EFGH), Frage, "Erlauben"/"Ablehnen"
  * Erlauben -> "Verbunden."; die CLI-Abfrage (poll) bekommt danach den Rechner-Schlüssel
  * zweiter Code: Ablehnen -> "Abgelehnt.", poll 403
  * ohne Code: Eingabefeld; falscher Code -> Hinweis
  * Kontoseite: "Verbundene Rechner" mit dem Rechner, Trennen (Rückfrage) -> leer, Schlüssel 401
  * kein horizontales Scrollen, Knöpfe im Panel, 0 Console-Fehler; Screenshots mit --shots
EN (390 px, vh.lang=en): /device englisch.

Positivkontrolle: --sabotage blockiert die Pairing-API; dann MUSS der Lauf rot sein (Exit 1).

  flock /tmp/vh-browser.lock timeout 300 nice -n 19 python3 tests/e2e/device_page.py --shots /tmp/shots
"""
import argparse
import contextlib
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request

from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from account_page import WEB, backend, static  # noqa: E402

WIDTHS = (320, 390, 1280)
fails: list[str] = []


def check(ok, msg):
    print(f"  {'PASS' if ok else 'FAIL'}  {msg}", flush=True)
    if not ok:
        fails.append(msg)


def post(api, path, body, headers=None):
    req = urllib.request.Request(api + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def get(api, path, headers=None):
    req = urllib.request.Request(api + path, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def seed(state):
    import subprocess

    env = dict(os.environ, VOICEHOOK_STATE_DIR=state, PYTHONPATH=os.path.join(os.path.dirname(WEB), "apps"))
    out = subprocess.run([sys.executable, "-c", "import json\nfrom agent.billing import db\n"
                          "print(json.dumps({w: db.login_verified_email(f'dev{w}@example.com')[1] for w in "
                          "['320','390','1280','en']}))"], env=env, capture_output=True, text=True, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def layout(page, tag, sel):
    check(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{tag}: no horizontal scroll")
    spill = page.evaluate("""(sel) => [...document.querySelectorAll(sel)].flatMap(p => {
        const r = p.getBoundingClientRect();
        if (r.left < 0 || r.right > innerWidth + 0.5) return ['panel'];
        return [...p.querySelectorAll('button, input, a')].filter(e => {
          const b = e.getBoundingClientRect(); return b.width && (b.left < r.left - 0.5 || b.right > r.right + 0.5);
        }).map(e => e.id || e.tagName); })""", sel)
    check(spill == [], f"{tag}: controls inside panel {spill[:4]}")


def new_page(browser, width, api, sabotage, locale="de-DE"):
    ctx = browser.new_context(viewport={"width": width, "height": 860}, locale=locale, timezone_id="Europe/Berlin")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))

    def to_api(route):
        url = route.request.url
        if sabotage and "/api/device/pairing" in url:
            route.abort()
            return
        route.continue_(url=api + url[url.index("/api/"):])

    page.route("**/api/**", to_api)
    return ctx, page, errors


def run_width(browser, site, api, width, tok, shots, sabotage):
    tag = f"{width}px"
    ctx, page, errors = new_page(browser, width, api, sabotage)
    _s, j = post(api, "/api/device/start", {"name": "MacBook Inhaber"})
    code = j["user_code"]

    page.goto(f"{site}/device.html?code={code}")
    page.wait_for_timeout(300)
    check(page.is_visible("#v-login") and not page.is_visible("#v-ask"), f"{tag}: logged out -> login only")
    href = page.get_attribute("#login-go", "href") or ""
    check(href == "/login?next=" + urllib.request.quote(f"/device?code={code}", safe=""), f"{tag}: login next ({href})")
    if shots:
        page.screenshot(path=os.path.join(shots, f"device-{width}-login.png"))

    page.evaluate("t => localStorage.setItem('vh-wallet-v1', t)", tok)
    page.goto(f"{site}/device.html?code={code}")
    with contextlib.suppress(Exception):
        page.wait_for_selector("#v-ask:not([hidden])", timeout=5000)
    check(page.is_visible("#v-ask"), f"{tag}: ask view")
    check((page.text_content("#dev-name") or "") == "MacBook Inhaber", f"{tag}: machine name shown")
    check((page.text_content("#dev-code") or "") == f"{code[:4]}-{code[4:]}", f"{tag}: code shown formatted")
    check("Diesen Rechner mit deinem Konto verbinden?" in (page.text_content("#v-ask") or ""), f"{tag}: question")
    check(page.is_visible("#btn-allow") and page.is_visible("#btn-deny"), f"{tag}: Erlauben + Ablehnen")
    layout(page, tag, ".panel:not([hidden])")
    if shots:
        page.screenshot(path=os.path.join(shots, f"device-{width}-ask.png"))
    page.click("#btn-allow")
    page.wait_for_timeout(500)
    check("Verbunden." in (page.text_content("#v-done") or ""), f"{tag}: approved -> Verbunden.")
    if shots:
        page.screenshot(path=os.path.join(shots, f"device-{width}-done.png"))
    st, pj = post(api, "/api/device/poll", {"device_code": j["device_code"]})
    check(st == 200 and str(pj.get("device_token", "")).startswith("vhdv_"), f"{tag}: poll -> device token")
    dtok = pj.get("device_token", "")

    # Ablehnen
    _s, j2 = post(api, "/api/device/start", {"name": "Fremder Laptop"})
    page.goto(f"{site}/device.html?code={j2['user_code']}")
    with_ask = True
    try:
        page.wait_for_selector("#v-ask:not([hidden])", timeout=5000)
    except Exception:  # noqa: BLE001
        with_ask = False
    if with_ask:
        page.click("#btn-deny")
        page.wait_for_timeout(500)
    check("Abgelehnt." in (page.text_content("#v-done") or ""), f"{tag}: denied -> Abgelehnt.")
    check(post(api, "/api/device/poll", {"device_code": j2["device_code"]})[0] == 403, f"{tag}: poll after deny 403")

    # ohne Code, falscher Code
    page.goto(f"{site}/device.html")
    page.wait_for_timeout(300)
    check(page.is_visible("#v-enter"), f"{tag}: no code -> input")
    page.fill("#code-in", "AAAA-AAAA")
    page.click("#code-go")
    page.wait_for_timeout(500)
    check("nicht gefunden" in (page.text_content("#enter-msg") or ""), f"{tag}: unknown code hint")
    layout(page, tag, ".panel:not([hidden])")
    if shots:
        page.screenshot(path=os.path.join(shots, f"device-{width}-enter.png"))

    # Kontoseite
    page.goto(f"{site}/account.html")
    with contextlib.suppress(Exception):
        page.wait_for_selector("#sec-devices .item", timeout=6000)
    check(page.is_visible("#sec-devices"), f"{tag}: Verbundene Rechner visible")
    txt = page.text_content("#sec-devices") or ""
    check("Verbundene Rechner" in txt and "MacBook Inhaber" in txt and "Fremder Laptop" not in txt, f"{tag}: list shows machine")
    layout(page, tag, "#sec-devices")
    if shots:
        page.locator("#sec-devices").screenshot(path=os.path.join(shots, f"account-devices-{width}.png"))
    page.click("#sec-devices [data-did]")
    check("Wirklich trennen?" in (page.text_content("#sec-devices") or ""), f"{tag}: Trennen asks first")
    page.click("#sec-devices [data-did]")
    page.wait_for_timeout(600)
    check("Noch keine Rechner verbunden." in (page.text_content("#sec-devices") or ""), f"{tag}: Trennen -> empty")
    check(get(api, "/api/device/calls", {"Authorization": f"Bearer {dtok}"}) == 401, f"{tag}: revoked token 401")
    check(errors == [], f"{tag}: 0 console errors {errors[:3]}")
    ctx.close()


def run_en(browser, site, api, tok, shots, sabotage):
    tag = "en 390px"
    ctx, page, errors = new_page(browser, 390, api, sabotage, locale="en-US")
    _s, j = post(api, "/api/device/start", {"name": "Work laptop"})
    page.add_init_script("try { localStorage.setItem('vh.lang', 'en'); } catch (e) {}")
    page.goto(f"{site}/device.html?code={j['user_code']}")
    page.evaluate("t => localStorage.setItem('vh-wallet-v1', t)", tok)
    page.goto(f"{site}/device.html?code={j['user_code']}")
    with contextlib.suppress(Exception):
        page.wait_for_selector("#v-ask:not([hidden])", timeout=5000)
    t = page.inner_text("body") or ""   # ohne Skript-Text (Wörterbuch)
    check(page.evaluate("document.documentElement.lang") == "en", f"{tag}: html lang en")
    check("Connect this computer to your account?" in t and "Allow" in t and "Deny" in t, f"{tag}: english texts")
    left = [w for w in ("Erlauben", "Ablehnen", "Diesen Rechner", "Rechner verbinden") if w in t]
    check(not left, f"{tag}: no german left {left}")
    if shots:
        page.screenshot(path=os.path.join(shots, "device-en-390-ask.png"))
    check(errors == [], f"{tag}: 0 console errors {errors[:3]}")
    ctx.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots")
    ap.add_argument("--sabotage", action="store_true")
    a = ap.parse_args()
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
    with tempfile.TemporaryDirectory() as state:
        try:
            toks = seed(state)
        except Exception as e:  # noqa: BLE001
            print("setup:", e)
            return 2
        with backend(state) as api, static(WEB) as site, sync_playwright() as pw:
            browser = pw.chromium.launch()
            for w in WIDTHS:
                print(f"== {w}px")
                run_width(browser, site, api, w, toks[str(w)], a.shots, a.sabotage)
            print("== en")
            run_en(browser, site, api, toks["en"], a.shots, a.sabotage)
            browser.close()
    print(f"\n{'RED' if fails else 'GREEN'}: {len(fails)} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
