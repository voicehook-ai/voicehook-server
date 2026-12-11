#!/usr/bin/env python3
"""Offline E2E: Kontoseite, Abschnitt "Delta-Regeln" mit Takt-Regler (Trello XXXXXXXX). Zero cost.

Echte API wie tests/e2e/account_page.py: startet apps/agent (uvicorn agent.server:app) mit frischem
VOICEHOOK_STATE_DIR, legt je Lauf ein angemeldetes Konto an, dazu zwei Agenten-Vorschläge (Regel, Takt) direkt
über agent.delta_profile.propose, serviert web/ lokal und leitet /api/* an den lokalen Server um.
Nichts erreicht voicehook.ai, kein LiveKit.

Je Lauf (1280 dunkel, 1280 hell, 390 dunkel, 390 hell):
  * Laden: #sec-delta sichtbar, im Panel, kein horizontales Scrollen, Takt "noch nicht gewählt", 7 Stufen
    mit den Texten aus voice.html, Vorschläge oben mit Übernehmen/Ablehnen
  * Regel anlegen -> aktiv in der Liste, Pill "1 aktiv"; leere Eingabe -> Hinweis, kein Request
  * gleiche Regel nochmal -> "Schon in der Liste."
  * Vorschlag Regel übernehmen -> aktiv; Vorschlag Takt ablehnen -> weg, Takt bleibt ungewählt
  * Takt "2 Min" -> aria-pressed, Server hat 2min; nach Reload weiter gewählt
  * Regel deaktivieren -> ausgegraut unter "Deaktiviert", ohne Knopf
  * 409: Server-Version ändert sich nebenher -> Deaktivieren meldet "Inzwischen geändert, neu geladen",
    die neue Regel steht danach in der Liste
  * Texte kommen nie als HTML an (Regel mit <b>-Tag bleibt Text)
  * 0 Console-Fehler
EN, 390 px, vh.lang=en: Überschrift/Knöpfe/Takt englisch, keine deutschen Reste im Abschnitt.

Positivkontrolle: --sabotage blockiert /konto-delta.js; dann MUSS der Lauf rot sein (Exit 1).

  flock /tmp/vh-browser.lock timeout 300 nice -n 19 python3 tests/e2e/konto_delta_ui.py --shots /tmp/shots
  flock /tmp/vh-browser.lock timeout 300 nice -n 19 python3 tests/e2e/konto_delta_ui.py --sabotage   # Exit 1
Exit: 0 alles grün, 1 ein Check rot, 2 Setup-Fehler.
"""
import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile

from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from account_page import APPS, WEB, backend, static  # noqa: E402

RUNS = ((1280, "dark"), (1280, "light"), (390, "dark"), (390, "light"))
TAKT_DE = ["Aus", "Nur auf Frage", "30 s", "1 Min", "2 Min", "5 Min", "Laufend"]

fails: list[str] = []


def check(ok, msg):
    print(f"  {'PASS' if ok else 'FAIL'}  {msg}", flush=True)
    if not ok:
        fails.append(msg)


SEED = r"""
import json, sys
from agent.billing import db
from agent import delta_profile as dp
out = {}
for tag in sys.argv[1:]:
    acc, tok = db.login_verified_email(f"delta-{tag}@example.com")
    dp.propose(acc, "rule", "Fass dich kurz, höchstens zwei Sätze.", by="laptop: doku")
    dp.propose(acc, "takt", "live", by="werkbank: tests")
    out[tag] = [acc, tok]
print(json.dumps(out))
"""

BUMP = r"""
import sys
from agent import delta_profile as dp
dp.add(sys.argv[1], "rule", "Nebenher angelegt", by="owner")
"""

SERVER = r"""
import json, sys
from agent import delta_profile as dp
print(json.dumps(dp.view(sys.argv[1])))
"""


def py(env, code, *args) -> str:
    return subprocess.run([sys.executable, "-c", code, *args], cwd=APPS, env=env,
                          capture_output=True, text=True, check=True).stdout


def texts(page, sel):
    return page.eval_on_selector_all(sel, "els => els.map(e => e.textContent.trim())")


def open_page(browser, site, api, width, theme, tok, lang, sabotage):
    ctx = browser.new_context(viewport={"width": width, "height": 900}, locale="de-DE", timezone_id="Europe/Berlin")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/**", lambda r: r.continue_(url=api + r.request.url[r.request.url.index("/api/"):]))
    if sabotage:
        page.route("**/konto-delta.js", lambda r: r.abort())
    page.goto(site + "/account.html")
    page.evaluate("""([t, th, l]) => { localStorage.setItem('vh-wallet-v1', t); localStorage.setItem('vh-theme-v1', th);
                      if (l) localStorage.setItem('vh.lang', l); }""", [tok, theme, lang])
    page.goto(site + "/account.html?lang=#delta-regeln")   # andere URL als oben: echter Neuladen, nicht nur Anker
    with contextlib.suppress(Exception):
        page.wait_for_selector("#sec-delta #delta-takt button", timeout=8000)
    return ctx, page, errors


def shot(page, shots, name):
    if not shots:
        return
    page.locator("#sec-delta").scroll_into_view_if_needed()
    page.locator("#sec-delta").screenshot(path=os.path.join(shots, name))


def wait_msg(page, text):
    with contextlib.suppress(Exception):
        page.wait_for_function("t => (document.getElementById('delta-msg') || {}).textContent === t", arg=text,
                               timeout=4000)
    return (page.text_content("#delta-msg") or "") if page.locator("#delta-msg").count() else ""


def run_one(browser, site, api, env, width, theme, acc, tok, shots, sabotage):
    tag = f"{width}px {theme}"
    ctx, page, errors = open_page(browser, site, api, width, theme, tok, "", sabotage)
    try:
        sec = page.locator("#sec-delta")
        check(sec.count() == 1 and sec.is_visible(), f"{tag}: section visible")
        if not sec.count():
            return
        check(page.evaluate("document.body.classList.contains('theme-light')") == (theme == "light"), f"{tag}: theme {theme}")
        check(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{tag}: no horizontal scroll")
        spill = page.evaluate("""() => { const sec = document.getElementById('sec-delta'), p = sec.getBoundingClientRect();
            return [...sec.querySelectorAll('button, input')].filter(e => { const b = e.getBoundingClientRect();
              return b.width && (b.left < p.left - 0.5 || b.right > p.right + 0.5); }).map(e => e.id || e.textContent); }""")
        check(spill == [], f"{tag}: controls inside panel {spill[:4]}")
        check(texts(page, "#delta-takt button") == TAKT_DE, f"{tag}: 7 Takt-Stufen mit voice.html-Texten")
        check(page.locator("#delta-takt button[aria-pressed=true]").count() == 0, f"{tag}: no stage pressed (null)")
        check("Noch nicht gewählt" in (page.text_content("#delta-takt-note") or ""), f"{tag}: note 'noch nicht gewählt'")
        check(page.locator("#delta-sug").is_visible() and page.locator("#delta-pending .item").count() == 2,
              f"{tag}: 2 Vorschläge oben")
        sug_txt = " ".join(texts(page, "#delta-pending .item"))
        check("Fass dich kurz" in sug_txt and "von laptop: doku" in sug_txt and "Laufend" in sug_txt,
              f"{tag}: Vorschlag-Text, Absender, Takt-Label ({sug_txt[:80]!r})")
        check(page.locator("#delta-empty").is_visible(), f"{tag}: empty state")
        shot(page, shots, f"delta-{width}-{theme}-start.png")

        # leer -> Hinweis
        page.click("#delta-add")
        check(wait_msg(page, "Bitte eine Regel eingeben.") == "Bitte eine Regel eingeben.", f"{tag}: empty input hint")

        # anlegen (mit HTML-Zeichen: muss Text bleiben)
        rule = "Sag mir zuerst, was <b>fertig</b> ist."
        page.fill("#delta-in", rule)
        page.click("#delta-add")
        check(wait_msg(page, "Hinzugefügt.") == "Hinzugefügt.", f"{tag}: add -> Hinzugefügt.")
        check(texts(page, "#delta-rules .dl-txt") == [rule], f"{tag}: rule listed as plain text")
        check(page.locator("#delta-rules b").count() == 0, f"{tag}: no HTML injected")
        check((page.text_content("#delta-pill") or "") == "1 aktiv", f"{tag}: pill 1 aktiv")
        check(page.input_value("#delta-in") == "", f"{tag}: input cleared")
        page.fill("#delta-in", rule)
        page.click("#delta-add")
        check(wait_msg(page, "Schon in der Liste.") == "Schon in der Liste.", f"{tag}: duplicate message")
        page.fill("#delta-in", "")

        # Vorschläge
        page.click("#delta-pending .item:has-text('Fass dich kurz') button[data-act=confirm]")
        check(wait_msg(page, "Übernommen.") == "Übernommen.", f"{tag}: confirm -> Übernommen.")
        check(any("Fass dich kurz" in t for t in texts(page, "#delta-rules .dl-txt")), f"{tag}: suggestion now active")
        page.click("#delta-pending .item button[data-act=reject]")
        check(wait_msg(page, "Abgelehnt.") == "Abgelehnt.", f"{tag}: reject -> Abgelehnt.")
        check(not page.locator("#delta-sug").is_visible(), f"{tag}: no suggestions left, block hidden")
        check(page.locator("#delta-takt button[aria-pressed=true]").count() == 0, f"{tag}: rejected takt not applied")

        # Takt
        page.click("#delta-takt button:text-is('2 Min')")
        okt = "Gemerkt: Delta gibt jetzt alle 2 Min Statusupdates."
        check(wait_msg(page, okt) == okt, f"{tag}: takt saved message")
        check(texts(page, "#delta-takt button[aria-pressed=true]") == ["2 Min"], f"{tag}: 2 Min pressed")
        srv = json.loads(py(env, SERVER, acc))
        check(srv["takt"]["stage"] == "2min", f"{tag}: server takt=2min ({srv['takt']['stage']})")

        # deaktivieren
        page.click("#delta-rules .item:has-text('fertig') button.x")
        check(wait_msg(page, "Deaktiviert.") == "Deaktiviert.", f"{tag}: deactivate -> Deaktiviert.")
        check(texts(page, "#delta-off .dl-txt") == [rule] and page.locator("#delta-off-h").is_visible(),
              f"{tag}: deactivated rule greyed below")
        check(page.locator("#delta-off button").count() == 0, f"{tag}: deactivated row without button")
        deco = page.eval_on_selector("#delta-off .dl-txt", "e => getComputedStyle(e).textDecorationLine")
        check("line-through" in deco, f"{tag}: deactivated struck through")
        check((page.text_content("#delta-pill") or "") == "1 aktiv", f"{tag}: pill back to 1 aktiv")
        shot(page, shots, f"delta-{width}-{theme}.png")

        # 409: Version ändert sich nebenher
        py(env, BUMP, acc)
        page.click("#delta-rules .item:has-text('Fass dich kurz') button.x")
        c409 = "Inzwischen geändert, neu geladen. Bitte noch einmal."
        check(wait_msg(page, c409) == c409, f"{tag}: 409 -> reload message")
        page.wait_for_timeout(300)
        rows = texts(page, "#delta-rules .dl-txt")
        check("Nebenher angelegt" in rows and any("Fass dich kurz" in t for t in rows),
              f"{tag}: after 409 reloaded, nothing deactivated ({rows})")
        page.click("#delta-rules .item:has-text('Fass dich kurz') button.x")
        check(wait_msg(page, "Deaktiviert.") == "Deaktiviert.", f"{tag}: second try works")

        # Reload: Takt bleibt
        page.reload()
        page.wait_for_selector("#delta-takt button[aria-pressed=true]", timeout=6000)
        check(texts(page, "#delta-takt button[aria-pressed=true]") == ["2 Min"], f"{tag}: takt survives reload")
        real = [e for e in errors if "status of 409" not in e]   # 409 duplicate/version_conflict sind hier gewollt
        check(real == [] and len(errors) - len(real) == 2, f"{tag}: 0 page errors, genau 2 gewollte 409 {errors[:3]}")
    finally:
        ctx.close()


def run_en(browser, site, api, tok, shots, sabotage):
    ctx, page, errors = open_page(browser, site, api, 390, "dark", tok, "en", sabotage)
    try:
        check(page.locator("#sec-delta").count() == 1, "en: section visible")
        if not page.locator("#sec-delta").count():
            return
        check((page.text_content("#h-delta") or "") == "Delta rules", "en: heading")
        check(texts(page, "#delta-takt button")[:2] == ["Off", "On question"], "en: takt labels")
        check(texts(page, "#delta-pending .item button") == ["Accept", "Decline", "Accept", "Decline"], "en: buttons")
        txt = page.text_content("#sec-delta") or ""
        de = [w for w in ("Vorschläge", "Übernehmen", "Ablehnen", "Aktive Regeln", "Hinzufügen", "Noch ", "Gilt ab")
              if w in txt]
        check(de == [], f"en: no German leftovers {de}")
        shot(page, shots, "delta-390-dark-en.png")
        check(errors == [], f"en: 0 page errors {errors[:3]}")
    finally:
        ctx.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="")
    ap.add_argument("--sabotage", action="store_true", help="Positivkontrolle: /konto-delta.js blockieren")
    a = ap.parse_args()
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
    with tempfile.TemporaryDirectory() as state:
        env = dict(os.environ, VOICEHOOK_STATE_DIR=state, PYTHONPATH=APPS)
        tags = [f"{w}{t}" for w, t in RUNS] + ["en"]
        try:
            seeded = json.loads(py(env, SEED, *tags).strip().splitlines()[-1])
        except subprocess.CalledProcessError as e:
            print("seed failed:", e.stderr[-800:])
            return 2
        with backend(state) as api, static(WEB) as site, sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                for w, t in RUNS:
                    print(f"== {w}px {t}{' (sabotage)' if a.sabotage else ''}")
                    acc, tok = seeded[f"{w}{t}"]
                    try:
                        run_one(browser, site, api, env, w, t, acc, tok, a.shots, a.sabotage)
                    except Exception as e:  # noqa: BLE001
                        check(False, f"{w}px {t}: exception {type(e).__name__}: {str(e)[:160]}")
                print(f"== en 390px{' (sabotage)' if a.sabotage else ''}")
                try:
                    run_en(browser, site, api, seeded["en"][1], a.shots, a.sabotage)
                except Exception as e:  # noqa: BLE001
                    check(False, f"en: exception {type(e).__name__}: {str(e)[:160]}")
            finally:
                browser.close()
    print(f"\n{len(fails)} failed" if fails else "\nall checks passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
