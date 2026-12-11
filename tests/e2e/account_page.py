#!/usr/bin/env python3
"""Offline E2E: Kontoseite /konto (Agent ruft mich an, Teil 1, Produktentscheidung 18.10.2026). Zero cost.

Echte API statt Browser-Attrappe: startet apps/agent (uvicorn agent.server:app) mit einem
frischen VOICEHOOK_STATE_DIR, legt dort je Breite ein angemeldetes Konto mit Guthaben,
einer Ledger-Zeile (Gespräch + Telefon) und einem Anrufversuch an, serviert web/ lokal
und leitet /api/* im Browser an den lokalen Server um. Nichts erreicht voicehook.ai,
keinen Zahlungs- oder Telefonanbieter, kein LiveKit.

Je Breite (320, 390, 1280):
  * ausgeloggt: Anmelde-Hinweis + Link /login?next=/konto, keine Abschnitte
  * angemeldet: alle 5 Abschnitte sichtbar, im Viewport-Breite, kein horizontales Scrollen
  * E-Mail maskiert, "Anzeigen" -> volle Adresse (GET /api/me/email), "Verbergen" -> maskiert
  * Nummer speichern -> "nicht bestätigt", "Code senden" + Rückruf-Knopf aus, Hinweis Telefonie
  * Anrufregeln ändern + speichern -> nach Reload dieselben Werte
  * Termin anlegen -> in der Liste, absagen -> weg
  * Kostenlog zeigt die Ledger-Zeile (Gespräch, Telefon, Summe) und den Anrufversuch
  * 0 Console-Fehler; Screenshots mit --shots
EN (Produktentscheidung 19.10.), 390 px, vh.lang=en: html lang=en, Titel/Überschriften/Knöpfe/Tabellen englisch,
  keine deutschen Reste, Fehlermeldung bei 0180-Nummer englisch, 0 Console-Fehler

Positivkontrolle: --sabotage blockiert /konto.js; dann MUSS der Lauf rot sein (Exit 1).

  timeout 300 nice -n 19 python3 tests/e2e/account_page.py --shots /tmp/shots
  timeout 300 nice -n 19 python3 tests/e2e/account_page.py --sabotage   # erwartet Exit 1
Exit: 0 alles grün, 1 ein Check rot, 2 Setup-Fehler.
"""
import argparse
import contextlib
import functools
import http.server
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
WEB = os.path.join(ROOT, "web")
APPS = os.path.join(ROOT, "apps")
WIDTHS = (320, 390, 1280)
SECTIONS = ["#sec-account", "#sec-phone", "#sec-prefs", "#sec-sched", "#sec-costs"]

fails: list[str] = []


def check(ok, msg):
    print(f"  {'PASS' if ok else 'FAIL'}  {msg}", flush=True)
    if not ok:
        fails.append(msg)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


SEED = r"""
import json, sys
from agent.billing import db, phone
out = {}
for w in sys.argv[1:]:
    acc, tok = db.login_verified_email(f"konto{w}@example.com")
    sid = f"cs_e2e_{w}"
    db.register_checkout(sid, acc, 2000)
    db.record_stripe_session(sid, 2000, payment_intent="pi_" + sid)
    with db._Tx() as c:
        c.execute("INSERT INTO call_ledger (room, job, mode, payer_category, account_id, started_at, ended_at,"
                  " duration_s, usd_cost, billed_ueur, charged_wallet_ueur, end_reason)"
                  " VALUES (?, 'j', 'normal', 'wallet', ?, '2026-10-17T09:00:00+00:00',"
                  " '2026-10-17T09:04:10+00:00', 250, 0.05, 160000, 160000, 'hangup')", (f"r-e2e-{w}", acc))
    phone.book_phone_minutes(acc, room=f"r-e2e-{w}", job="j", reason="blocked", ring_s=6, talk_s=95, usd_est=0.02)
    out[w] = tok
    if w == "en":   # SMS-Einmal-Link (notify_me) für den Link-Lauf
        import time
        from agent.billing import notify_me
        db.bind_room("r-e2e-link", acc, "normal")
        for k in ("a", "b"):
            _, t, pin = notify_me._new_link(acc, "r-e2e-link", time.time())
            out["link_" + k] = [t, pin]
print(json.dumps(out))
"""


@contextlib.contextmanager
def backend(state):
    env = dict(os.environ, VOICEHOOK_STATE_DIR=state, PYTHONPATH=APPS, INVITE_SECRET="e2e-invite-secret")
    env.pop("STRIPE_SECRET_KEY", None)
    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "agent.server:app", "--port", str(port),
                             "--log-level", "warning"], cwd=APPS, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/billing/config", timeout=1)
                break
            except Exception:  # noqa: BLE001
                if proc.poll() is not None:
                    raise RuntimeError("backend exited: " + proc.stderr.read().decode()[-800:]) from None
                time.sleep(0.2)
        else:
            raise RuntimeError("backend did not start")
        yield base
    finally:
        os.killpg(proc.pid, 15)
        proc.wait(timeout=10)


@contextlib.contextmanager
def static(web):
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=web))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()


def visible(page, sel) -> bool:
    return page.locator(sel).first.is_visible()


def run_width(browser, site, api, width, tok, shots, sabotage):
    tag = f"{width}px"
    ctx = browser.new_context(viewport={"width": width, "height": 900}, locale="de-DE", timezone_id="Europe/Berlin")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))

    def to_api(route):
        url = route.request.url
        path = url[url.index("/api/"):]
        route.continue_(url=api + path)

    page.route("**/api/**", to_api)
    if sabotage:
        page.route("**/konto.js", lambda r: r.abort())

    # ausgeloggt
    page.goto(site + "/account.html")
    page.wait_for_timeout(300)
    check(visible(page, "#view-gate") and not visible(page, "#view-main"), f"{tag}: logged out -> login hint only")
    check(page.get_attribute("#gate-login", "href") == "/login?next=%2Faccount", f"{tag}: login link next=/account")

    # angemeldet
    page.evaluate("t => localStorage.setItem('vh-wallet-v1', t)", tok)
    page.goto(site + "/account.html")
    with contextlib.suppress(Exception):   # Sabotage: Tabelle kommt nie, Checks unten werden rot
        page.wait_for_selector("#costs-body tr", timeout=8000)
    for s in SECTIONS:
        check(visible(page, s), f"{tag}: section {s} visible")
    check(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{tag}: no horizontal scroll")
    over = page.evaluate("""() => [...document.querySelectorAll('section.panel')].filter(e => {
        const b = e.getBoundingClientRect(); return b.left < 0 || b.right > innerWidth + 0.5; }).map(e => e.id)""")
    check(over == [], f"{tag}: sections inside viewport {over}")
    spill = page.evaluate("""() => [...document.querySelectorAll('section.panel')].flatMap(sec => {
        const p = sec.getBoundingClientRect();
        return [...sec.querySelectorAll('button, input, a, .tel, .seg, .stepper')].filter(e => {
          const b = e.getBoundingClientRect(); return b.width && (b.left < p.left - 0.5 || b.right > p.right + 0.5);
        }).map(e => e.id || e.className || e.tagName); })""")
    check(spill == [], f"{tag}: controls inside their panel {spill[:4]}")

    # E-Mail
    masked = page.text_content("#acct-email") or ""
    check("***" in masked and "@" in masked, f"{tag}: email masked ({masked!r})")
    page.click("#email-toggle")
    page.wait_for_function("() => document.getElementById('acct-email').textContent.includes('example.com')", timeout=4000) \
        if not sabotage else None
    check((page.text_content("#acct-email") or "") == f"konto{width}@example.com", f"{tag}: Anzeigen reveals email")
    page.click("#email-toggle")
    check((page.text_content("#acct-email") or "") == masked, f"{tag}: Verbergen masks again")
    check("€" in (page.text_content("#acct-bal") or ""), f"{tag}: balance shown")
    if shots:
        page.screenshot(path=os.path.join(shots, f"konto-{width}-top.png"), full_page=False)

    # Telefonnummer
    page.fill("#phone-in", "151 2345 6789")
    page.click("#phone-save")
    page.wait_for_timeout(500)
    check((page.text_content("#phone-pill") or "") == "nicht bestätigt", f"{tag}: number saved -> nicht bestätigt")
    check(visible(page, "#verify-box") and page.is_disabled("#code-send") and page.is_disabled("#code-call"),
          f"{tag}: Code senden + Rückruf disabled")
    check("kommt mit der Telefonie" in (page.text_content("#verify-note") or ""), f"{tag}: note 'kommt mit der Telefonie'")
    check("6789" not in (page.content() or ""), f"{tag}: full number not in page")

    # Anrufregeln
    check(not page.is_checked("#calls-enabled"), f"{tag}: calls opt-in off by default")
    page.check("#calls-enabled")
    page.click(".seg button[data-mode=daily_budget]")
    page.fill("#budget-in", "3.5")
    page.click("#max-inc")
    page.click("#max-inc")
    page.uncheck("#reasons input[value=scheduled]")
    page.fill("#quiet-from", "22:30")
    page.fill("#quiet-to", "07:00")
    page.click("#prefs-save")
    page.wait_for_timeout(500)
    check((page.text_content("#prefs-msg") or "") == "Gespeichert.", f"{tag}: prefs saved")
    check((page.text_content("#quiet-sum") or "") == "Ruhe 22:30–07:00 Uhr: keine Anrufe, keine SMS",
          f"{tag}: quiet hours summary {page.text_content('#quiet-sum')!r}")
    page.reload()
    page.wait_for_timeout(900)
    got = page.evaluate("""() => ({
        enabled: document.getElementById('calls-enabled').checked,
        mode: document.querySelector('#prefs-form .seg button[aria-pressed=true]')?.dataset.mode,
        budget: document.getElementById('budget-in').value, max: document.getElementById('max-out').textContent,
        reasons: [...document.querySelectorAll('#reasons input:checked')].map(i => i.value),
        qf: document.getElementById('quiet-from').value, qt: document.getElementById('quiet-to').value })""")
    check(got == {"enabled": True, "mode": "daily_budget", "budget": "3.5", "max": "5", "reasons": ["done", "blocked", "decision"],
                  "qf": "22:30", "qt": "07:00"}, f"{tag}: prefs persist after reload {got}")

    # Termine
    check((page.text_content("#sched-preview") or "").startswith("Anruf: Heute, "), f"{tag}: picker defaults to today")
    page.click("#sched-quick [data-in='60']")
    check("Heute, " in (page.text_content("#sched-preview") or "") or "Morgen, " in (page.text_content("#sched-preview") or ""),
          f"{tag}: quick pick +1 h {page.text_content('#sched-preview')!r}")
    page.fill("#sched-in", "2027-03-01T09:30")
    page.dispatch_event("#sched-in", "input")
    check((page.text_content("#sched-preview") or "") == "Anruf: Mo., 01.03., 09:30 Uhr", f"{tag}: preview {page.text_content('#sched-preview')!r}")
    page.click("#sched-form button[type=submit]")
    page.wait_for_timeout(600)
    items = page.locator("#sched-list .item").count()
    check(items == 1 and "01.03." in (page.text_content("#sched-list") or ""), f"{tag}: scheduled call listed")
    if shots:
        page.screenshot(path=os.path.join(shots, f"konto-{width}-full.png"), full_page=True)
    page.click("#sched-list [data-cancel]") if items else None
    page.wait_for_timeout(600)
    check(page.locator("#sched-list .item").count() == 0, f"{tag}: scheduled call cancelled")

    # Kostenlog
    rows = page.locator("#costs-body tr").count()
    txt = page.text_content("#costs-body") or ""
    check(rows == 1 and "4 min 10 s" in txt and "0,16" in txt, f"{tag}: cost log row (agent cost) {txt[:80]!r}")
    check(visible(page, "#phone-log") and "Agent hängt fest" in (page.text_content("#phone-body") or ""),
          f"{tag}: phone attempt listed")
    sums = page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#cost-sums .sum')].map(e =>
        [e.dataset.k, [e.querySelector('.would').textContent, e.querySelector('.paid').textContent]]))""")
    check(visible(page, "#cost-sums") and sums.get("30d") == ["0,22\xa0€", "bezahlt 0,22\xa0€"]
          and sums.get("today", [""])[0] == "0,06\xa0€" and not visible(page, "#cost-exempt"),
          f"{tag}: cost tiles would-cost vs paid {sums}")
    check(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{tag}: no horizontal scroll (end)")
    check(errors == [], f"{tag}: 0 console errors {errors[:3]}")
    ctx.close()


DE_LEFTOVERS = ("Konto & Anrufe", "Telefonnummer", "Anrufregeln", "Termine", "Kostenlog", "Speichern",
                "Anzeigen", "Guthaben", "Gespräch", "Aufgabe fertig", "Agent hängt fest", "Ruhezeit", "Mehr laden")


def run_en(browser, site, api, tok, shots, sabotage):
    tag = "en 390px"
    ctx = browser.new_context(viewport={"width": 390, "height": 900}, locale="de-DE", timezone_id="Europe/Berlin")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/**", lambda r: r.continue_(url=api + r.request.url[r.request.url.index("/api/"):]))
    if sabotage:
        page.route("**/konto.js", lambda r: r.abort())
    page.goto(site + "/account.html")
    page.evaluate("t => { localStorage.setItem('vh-wallet-v1', t); localStorage.setItem('vh.lang', 'en'); }", tok)
    page.goto(site + "/account.html")   # Browser deutsch, eigene Wahl en schlägt ihn
    with contextlib.suppress(Exception):
        page.wait_for_selector("#costs-body tr", timeout=8000)
    check(page.evaluate("document.documentElement.lang") == "en", f"{tag}: html lang=en")
    check(page.title() == "voicehook · Account & calls", f"{tag}: title {page.title()!r}")
    check((page.text_content("#view-main h1") or "").strip() == "Account & calls", f"{tag}: h1 english")
    check((page.text_content("#h-prefs") or "") == "Call rules" and (page.text_content("#prefs-save") or "") == "Save rules",
          f"{tag}: prefs english")
    check((page.text_content("#email-toggle") or "") == "Show" and (page.text_content("#phone-pill") or "") == "no number",
          f"{tag}: dynamic texts english")
    check(page.get_attribute("#code-in", "placeholder") == "6-digit code", f"{tag}: placeholder english")
    check((page.text_content("#quiet-box .q-h") or "") == "Quiet hours" and "Do not call between" in (page.text_content("#quiet-box") or ""),
          f"{tag}: quiet hours english")
    check("Agent is stuck" in (page.text_content("#phone-body") or ""), f"{tag}: cost log english")
    page.fill("#phone-in", "180 6123456")
    page.click("#phone-save")
    page.wait_for_timeout(500)
    check((page.text_content("#phone-msg") or "") == "Premium-rate, service and directory numbers are not allowed.",
          f"{tag}: 0180 rejected, english message {page.text_content('#phone-msg')!r}")
    page.goto(site + "/account.html#phone")   # Menü "Phone & notifications" (neuer Tab = frisch geladen)
    page.reload()
    page.wait_for_timeout(900)
    check(page.evaluate("Math.abs(document.getElementById('sec-phone').getBoundingClientRect().top) < 40")
          and page.evaluate("document.activeElement && document.activeElement.id") == "phone-in",
          f"{tag}: #phone scrolls to phone section + focus")
    body = page.evaluate("document.body.innerText")
    left = [w for w in DE_LEFTOVERS if w in body]
    check(left == [], f"{tag}: no german leftovers {left}")
    check(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{tag}: no horizontal scroll")
    if shots:
        page.screenshot(path=os.path.join(shots, "konto-en-390-full.png"), full_page=True)
    errors = [e for e in errors if "status of 422" not in e]   # die gewollt abgelehnte 0180-Nummer
    check(errors == [], f"{tag}: 0 console errors {errors[:3]}")
    ctx.close()


def run_link(browser, site, api, link_a, link_b, sabotage):
    """SMS-Link /konto?l=: abgemeldet PIN-Feld, falsche PIN -> Meldung, richtige -> Call-URL;
    zweiter Link angemeldet als Konto -> ohne PIN direkt in den Call. Token verschwindet aus der URL."""
    tag = "link 390px"
    ctx = browser.new_context(viewport={"width": 390, "height": 900}, locale="de-DE")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/**", lambda r: r.continue_(url=api + r.request.url[r.request.url.index("/api/"):]))
    page.route("**/r/**", lambda r: r.fulfill(status=200, body="call"))
    if sabotage:
        page.route("**/konto.js", lambda r: r.abort())
    tok, pin = link_a
    page.goto(site + "/account.html?l=" + tok)
    page.wait_for_timeout(400)
    check(visible(page, "#view-link") and not visible(page, "#view-main") and not visible(page, "#view-gate"),
          f"{tag}: link view only")
    check("l=" not in page.url, f"{tag}: token removed from address bar")
    page.fill("#link-pin", "0000" if pin != "0000" else "1111")
    page.click("#link-go")
    page.wait_for_timeout(500)
    check((page.text_content("#link-msg") or "") == "Die PIN stimmt nicht.", f"{tag}: wrong PIN message")
    page.fill("#link-pin", pin)
    page.click("#link-go")
    with contextlib.suppress(Exception):
        page.wait_for_url("**/r/r-e2e-link?invite=*", timeout=4000)
    check("/r/r-e2e-link?invite=" in page.url, f"{tag}: PIN opens the call {page.url[:60]!r}")
    page.goto(site + "/account.html")
    page.evaluate("t => localStorage.setItem('vh-wallet-v1', t)", link_b[2])
    page.goto(site + "/account.html?l=" + link_b[0])
    with contextlib.suppress(Exception):
        page.wait_for_url("**/r/r-e2e-link?invite=*", timeout=4000)
    check("/r/r-e2e-link?invite=" in page.url, f"{tag}: logged in as owner opens without PIN")
    page.goto(site + "/account.html?l=" + tok)   # angemeldet, Link schon benutzt: Meldung, kein PIN-Feld
    page.wait_for_timeout(700)
    check("abgelaufen oder schon benutzt" in (page.text_content("#link-msg") or "") and not visible(page, "#link-form"),
          f"{tag}: used link refused")
    check(errors == [], f"{tag}: 0 page errors {errors[:3]}")
    ctx.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="")
    ap.add_argument("--sabotage", action="store_true", help="Positivkontrolle: /konto.js blockieren")
    a = ap.parse_args()
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
    with tempfile.TemporaryDirectory() as state:
        env = dict(os.environ, VOICEHOOK_STATE_DIR=state, PYTHONPATH=APPS)
        try:
            out = subprocess.run([sys.executable, "-c", SEED, *map(str, WIDTHS), "en"], cwd=APPS, env=env,
                                 capture_output=True, text=True, check=True).stdout
        except subprocess.CalledProcessError as e:
            print("seed failed:", e.stderr[-800:])
            return 2
        import json
        toks = json.loads(out.strip().splitlines()[-1])
        with backend(state) as api, static(WEB) as site, sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                for w in WIDTHS:
                    print(f"== {w}px{' (sabotage)' if a.sabotage else ''}")
                    try:
                        run_width(browser, site, api, w, toks[str(w)], a.shots, a.sabotage)
                    except Exception as e:  # noqa: BLE001
                        check(False, f"{w}px: exception {type(e).__name__}: {str(e)[:160]}")
                print(f"== en 390px{' (sabotage)' if a.sabotage else ''}")
                try:
                    run_en(browser, site, api, toks["en"], a.shots, a.sabotage)
                except Exception as e:  # noqa: BLE001
                    check(False, f"en: exception {type(e).__name__}: {str(e)[:160]}")
                print(f"== link 390px{' (sabotage)' if a.sabotage else ''}")
                try:
                    run_link(browser, site, api, toks["link_a"], toks["link_b"] + [toks["en"]], a.sabotage)
                except Exception as e:  # noqa: BLE001
                    check(False, f"link: exception {type(e).__name__}: {str(e)[:160]}")
            finally:
                browser.close()
    print(f"\n{len(fails)} failed" if fails else "\nall checks passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
