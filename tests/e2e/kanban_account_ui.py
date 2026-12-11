#!/usr/bin/env python3
"""Offline E2E: Kontoseite, Tab "Kanban" (K5, Plan docs/design/kanban-konto.md Abschnitt 18). Zero cost.

Gemockte API: der Browser lädt web/ von einem lokalen Server, jede /api/*-Anfrage beantwortet ein
zustandsbehafteter Mock in diesem Skript (Format apps/agent/kanban_routes.py bzw.
docs/design/kanban-schnittstellen.md). Nichts erreicht voicehook.ai. Fantasie-Daten.

Je Breite (320, 390, 1280), frischer Mock:
  * /account#kanban: Tab Kanban aktiv, Kontobereich versteckt, kein horizontales Scrollen,
    Kartentitel nie abgeschnitten
  * Spalten aus `states`: Offene Entscheidungen, Beauftragt, In Arbeit, Fertig; "Fertig" grün (--vh-ok);
    Handy: Spaltenwahl + Hinweis auf wartende Entscheidungen, genau eine Spalte sichtbar
  * Thema als Gruppe: zwei Karten mit gleichem topic_key und Zuständigem stehen in einer Gruppe
  * Entscheidung beantworten (Option) -> POST .../answer {verdict option, option 0}, Karte geht weiter;
    Abschluss-Karte "Gesehen" -> verdict seen; Entscheidung im laufenden Call: Knöpfe aus
  * verwaiste Karte: "Neu zuweisen" -> Auswahl -> PATCH assignee
  * Details: Wortlaut, Liste, Verlauf; Punkt abhaken -> POST points
  * "Als Auftrag kopieren" -> Zwischenablage "Mach weiter mit Karte 17: ..."
  * "In neuem Call aufgreifen" -> neuer Tab auf / und Auftrag in der Zwischenablage
  * verworfene Karte erst über den Filter, "Wieder öffnen" -> PATCH ohne verworfen
  * Löschen zweistufig -> DELETE; "Alle Karten löschen" zweistufig -> DELETE ?all=1, Board leer
  * Agenten-Schlüssel: erzeugen (Klartext genau einmal), Liste mit Ende, löschen zweistufig
  * Datenschutz-Zeile mit Link; Tab-Wechsel zurück zu "Konto & Anrufe"
  * 0 Console-Fehler
Screenshot 1280 nach ~/shots/karten/kanban-konto-live.png (--live-shot), weitere mit --shots.

Positivkontrolle: --sabotage blockiert /konto-board.js; dann MUSS der Lauf rot sein (Exit 1).

  flock /tmp/vh-browser.lock timeout 300 nice -n 19 python3 tests/e2e/kanban_account_ui.py --shots /tmp/shots
  flock /tmp/vh-browser.lock timeout 300 nice -n 19 python3 tests/e2e/kanban_account_ui.py --sabotage   # Exit 1
Exit: 0 alles grün, 1 ein Check rot, 2 Setup-Fehler.
"""
import argparse
import contextlib
import copy
import functools
import http.server
import json
import os
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
WEB = os.path.join(ROOT, "web")
WIDTHS = (320, 390, 1280)
LIVE_SHOT = os.path.expanduser("~/shots/karten/kanban-konto-live.png")

fails: list[str] = []


def check(ok, msg):
    print(f"  {'PASS' if ok else 'FAIL'}  {msg}", flush=True)
    if not ok:
        fails.append(msg)


NOW = time.time()
STATES = [
    {"key": "beauftragt", "order": 10, "group": "work", "label": "Beauftragt", "label_en": "Assigned", "needs": ""},
    {"key": "in_arbeit", "order": 20, "group": "work", "label": "In Arbeit", "label_en": "In progress", "needs": "picked"},
    {"key": "wartet", "order": 30, "group": "decision", "label": "Wartet auf deine Entscheidung",
     "label_en": "Waiting for your decision", "needs": "decision"},
    {"key": "beendet", "order": 40, "group": "final", "label": "Fertig", "label_en": "Done", "needs": "proof"},
]


def who(key, label=None, kind="agent"):
    return {"key": key, "label": label or key, "kind": kind}


def card(nr, title, state, assignee=None, **kw):
    c = {"nr": nr, "title": title, "state": state, "marks": [], "open_decisions": 0, "assignee": assignee,
         "picked": None, "eta": None, "last": None, "points": [], "source": None, "decisions": [], "proof": None,
         "closed": None, "done_card": None, "topic_key": f"t{nr}", "version": 3, "updated_at": NOW - nr * 60}
    c.update(kw)
    return c


PRE = who("werkbank-preisseite", "werkbank: preisseite")
TST = who("werkbank-tests", "werkbank: tests")
DOC = who("laptop-doku", "laptop: doku")
EXP = who("werkbank-export", "werkbank: export")
HLP = who("h\nnachtschicht", "nachtschicht (Helfer)", "helper")


def seed():
    picked = lambda w, ago: {"by_key": w["key"], "by_label": w["label"], "at": NOW - ago, "ack_via": "cli"}  # noqa: E731
    cards = [
        card(24, "Im Handymenü den Abstand unter dem letzten Punkt an die anderen Punkte angleichen.", "beauftragt", PRE,
             marks=["neu"], source={"wording": "Mach den Abstand im Handymenü unter dem letzten Punkt wie bei den anderen.",
                                    "at": NOW - 600}),
        card(21, "Das Glossar um Fachbegriffe der Seefahrt ergänzen, jeweils mit Aussprache.", "beauftragt", DOC),
        card(20, "Ein dunkles Logo in der Fußzeile testen.", "beauftragt", PRE, marks=["verworfen"]),
        card(17, "Tests für den Rückruf-Plan schreiben und die Lücken beim Wochenende schließen.", "in_arbeit", TST,
             picked=picked(TST, 2400), eta="heute 15:10", topic_key="rueckruf tests",
             last={"text": "14 von 18 Tests grün, Wochenende fehlt noch", "at": NOW - 300, "by_key": TST["key"],
                   "by_label": TST["label"]},
             source={"wording": "Und schreib mir die Tests für den Rückruf, vor allem das Wochenende.", "at": NOW - 2500},
             points=[{"idx": 0, "text": "Rückruf an Werktagen", "done": True, "at": NOW - 1200, "by": TST["label"],
                      "proof": {"kind": "pr", "value": "631", "at": NOW - 1200, "by": TST["label"]}},
                     {"idx": 1, "text": "Ruhezeit ab 21 Uhr", "done": True, "at": NOW - 1200, "by": TST["label"]},
                     {"idx": 2, "text": "Wochenende und Feiertage", "done": False, "at": NOW - 2500, "by": TST["label"]}]),
        card(18, "Rückruf-Tests: Feiertage aus dem Kalender des Kontos lesen.", "in_arbeit", TST,
             picked=picked(TST, 1800), topic_key="rueckruf tests"),
        card(22, "Rechnungen als CSV exportieren, Spalten wie im Kostenlog.", "in_arbeit", EXP, marks=["verwaist"],
             picked=picked(EXP, 9000), last={"text": "Spalten stehen, Summenzeile fehlt", "at": NOW - 5000,
                                              "by_key": EXP["key"], "by_label": EXP["label"]}),
        card(25, "Den Begrüßungstext ins Englische übertragen.", "in_arbeit", HLP, picked=picked(HLP, 900), eta="heute 14:50"),
        card(19, "Preisstufen auf der Preisseite zuerst monatlich oder jährlich zeigen.", "wartet", PRE,
             picked=picked(PRE, 3000), open_decisions=1,
             decisions=[{"id": "d41", "number": 41, "card_type": "decision", "state": "open",
                         "question": "Preisstufen zuerst monatlich oder jährlich zeigen?"}]),
        card(16, "Der Theme-Schalter merkt sich die Wahl je Gerät.", "beendet", PRE,
             proof={"kind": "live", "value": "https://voicehook.ai/account", "at": NOW - 7000, "by": PRE["label"]},
             done_card={"decision_id": "d44", "number": 44, "state": "unseen"}),
        card(15, "Die Anleitung für die CLI auf Deutsch schreiben.", "beendet", DOC,
             proof={"kind": "pr", "value": "612", "at": NOW - 90000, "by": DOC["label"]}),
        card(13, "Ruhezeit ab 21 Uhr für alle Rückrufe übernehmen, entschieden: Ja.", "beendet", PRE,
             marks=["aus_entscheidung"], proof={"kind": "decision", "value": "#36 yes", "at": NOW - 80000, "by": "Inhaber"}),
    ]
    decs = [
        {"id": "d41", "number": 41, "card_type": "decision", "state": "open",
         "question": "Preisstufen auf der Preisseite zuerst monatlich oder jährlich zeigen?",
         "options": ["Monatlich", "Jährlich"], "card": 19, "created": NOW - 3000, "asked_by": PRE["label"],
         "summary": "", "evidence": [], "live": False, "in_call": False},
        {"id": "d43", "number": 43, "card_type": "decision", "state": "open",
         "question": "Darf die neue Begrüßungsmail an die drei Testkonten raus?", "options": [], "card": None,
         "created": NOW - 2000, "asked_by": HLP["label"], "summary": "", "evidence": [], "live": False, "in_call": True},
        {"id": "d44", "number": 44, "card_type": "done", "state": "unseen",
         "question": "Der Theme-Schalter merkt sich die Wahl je Gerät und ist live.", "options": ["Gesehen"], "card": 16,
         "created": NOW - 6900, "asked_by": PRE["label"], "summary": "Wahl liegt im Gerät. Getestet bei 320, 390 und 1280 Pixel.",
         "evidence": [{"label": "live: voicehook.ai/account", "url": "https://voicehook.ai/account"}, {"label": "PR gemergt"}],
         "live": True, "in_call": False},
    ]
    agents = [dict(w, last_seen=NOW - 60, last_room="r") for w in (PRE, TST, DOC, EXP, HLP)] + \
        [dict(who("laptop-review", "laptop: review"), last_seen=NOW - 30, last_room="r")]
    keys = [{"id": "k1", "label": "werkbank", "hint": "x9Qa", "created_at": NOW - 86400, "last_used": NOW - 120}]
    # developer: Entwickler-Konto (Server: freetier.account_exempt); Kunden sehen den Abschnitt nie
    return {"cards": cards, "decs": decs, "agents": agents, "keys": keys, "developer": True, "log": [], "unknown": []}


class Mock:
    def __init__(self):
        self.s = seed()

    def find(self, nr):
        return next((c for c in self.s["cards"] if c["nr"] == nr), None)

    def handle(self, route):
        req = route.request
        u = urlparse(req.url)
        path, q, m = u.path, parse_qs(u.query), req.method
        body = {}
        if req.post_data:
            with contextlib.suppress(ValueError):
                body = json.loads(req.post_data)
        self.s["log"].append((m, path + (("?" + u.query) if u.query else ""), body))
        status, data = self.dispatch(m, path, q, body)
        route.fulfill(status=status, content_type="application/json", body=json.dumps(data))

    def dispatch(self, m, path, q, body):  # noqa: C901 (eine Tabelle)
        s = self.s
        if path == "/api/me":
            return 200, {"email_verified": True, "email_masked": "k***@example.com", "balance_eur": 12.5}
        if path == "/api/account/phone":
            return 200, {"has_phone": False, "verify_available": False}
        if path == "/api/account/call-prefs":
            return 200, {"enabled": False, "mode": "always", "max_calls_per_day": 3, "max_calls_cap": 10, "reasons": [],
                         "quiet_from": "21:00", "quiet_to": "08:00", "daily_budget_eur": 0}
        if path == "/api/account/scheduled-calls":
            return 200, {"items": []}
        if path == "/api/account/costs":
            return 200, {"calls": [], "phone_calls": [], "next_offset": None}
        if path == "/api/me/vocab":
            return 200, {"terms": [], "fixes": []}
        if path == "/api/account/kanban" and m == "GET":
            return 200, {"ok": True, "states": STATES, "cards": copy.deepcopy(s["cards"]),
                         "decisions_open": copy.deepcopy(s["decs"]), "agents": s["agents"], "granularity": "order"}
        if path == "/api/account/kanban" and m == "DELETE":
            if q.get("all") == ["1"]:
                nrs = [c["nr"] for c in s["cards"]]
                s["cards"], s["decs"] = [], []
                return 200, {"ok": True, "deleted": nrs}
            if q.get("agent"):
                k = q["agent"][0]
                nrs = [c["nr"] for c in s["cards"] if (c["assignee"] or {}).get("key") == k]
                s["cards"] = [c for c in s["cards"] if c["nr"] not in nrs]
                return 200, {"ok": True, "deleted": nrs}
            return 400, {"ok": False, "code": 400, "error": "bad_request"}
        if path.startswith("/api/account/kanban/decisions/") and path.endswith("/answer"):
            did = path.split("/")[5]
            d = next((x for x in s["decs"] if x["id"] == did), None)
            if d is None:
                return 404, {"ok": False, "code": 404, "error": "unknown_decision"}
            if d["in_call"]:
                return 409, {"ok": False, "code": 409, "error": "invalid_transition", "detail": "in_call"}
            s["decs"].remove(d)
            out = []
            c = self.find(d["card"]) if d["card"] else None
            if c and d["card_type"] == "done":
                c["closed"] = {"at": NOW, "decision_id": did, "number": d["number"], "answered_by": "owner",
                               "answered_via": "click", "answered_by_label": "Inhaber"}
                c["done_card"] = None
            elif c:
                c["state"], c["open_decisions"], c["decisions"] = "in_arbeit", 0, []
            if c:
                c["version"] += 1
                out.append(copy.deepcopy(c))
            return 200, {"ok": True, "decision": {"id": did, "number": d["number"], "state": "decided"}, "cards": out}
        if path.startswith("/api/account/kanban/"):
            parts = path.split("/")
            nr = int(parts[4]) if parts[4].isdigit() else -1
            c = self.find(nr)
            if c is None:
                return 404, {"ok": False, "code": 404, "error": "unknown_card"}
            if len(parts) == 7 and parts[5] == "points" and m == "POST":
                c["points"][int(parts[6])]["done"] = bool(body.get("done"))
                c["version"] += 1
                return 200, {"ok": True, "card": copy.deepcopy(c)}
            if m == "GET":
                evs = [{"at": NOW - 2500, "actor_kind": "delta_voice", "actor_label": "Delta", "action": "created",
                        "from_state": None, "to_state": "beauftragt", "note": None},
                       {"at": NOW - 2400, "actor_kind": "agent", "actor_label": "werkbank: tests", "action": "picked",
                        "from_state": "beauftragt", "to_state": "in_arbeit", "note": None}]
                return 200, {"ok": True, "card": copy.deepcopy(c), "events": evs, "decisions": []}
            if m == "DELETE":
                s["cards"].remove(c)
                return 200, {"ok": True, "deleted": [nr]}
            if m == "PATCH":
                if body.get("version") is not None and body["version"] != c["version"]:
                    return 409, {"ok": False, "code": 409, "error": "version_conflict", "card": copy.deepcopy(c)}
                if "assignee" in body:
                    c["assignee"], c["picked"] = body["assignee"], None
                    c["marks"] = [x for x in c["marks"] if x != "verwaist"]
                    c["state"] = "beauftragt"
                if "marks" in body:
                    c["marks"] = [x for x in c["marks"] if x != "verworfen"] + (["verworfen"] if "verworfen" in body["marks"] else [])
                if "state" in body:
                    c["state"] = body["state"]
                c["version"] += 1
                c["updated_at"] = time.time()
                return 200, {"ok": True, "card": copy.deepcopy(c)}
        if path == "/api/account/agent-keys" and m == "GET":
            return 200, {"ok": True, "keys": s["keys"], "developer": s["developer"]}
        if path == "/api/account/agent-keys" and m == "POST":
            k = {"id": "k2", "label": body.get("label", ""), "hint": "Zz42", "created_at": time.time(), "last_used": None}
            s["keys"].append(k)
            return 201, {"ok": True, "key": k, "token": "vhak_FANTASIE_nur_einmal_sichtbar_Zz42"}
        if path.startswith("/api/account/agent-keys/") and m == "DELETE":
            kid = path.rsplit("/", 1)[1]
            s["keys"] = [k for k in s["keys"] if k["id"] != kid]
            return 200, {"ok": True, "deleted": kid}
        s["unknown"].append((m, path))
        return 200, {}

    def calls(self, method, prefix):
        return [b for (m, p, b) in self.s["log"] if m == method and p.startswith(prefix)]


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


def no_hscroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def clipped_titles(page):
    return page.evaluate("""[...document.querySelectorAll('#view-kanban .kc-t')].filter(e => e.offsetParent && e.scrollWidth > e.clientWidth + 1).length""")


def clip(page):
    return page.evaluate("navigator.clipboard.readText()")


def run_width(browser, site, width, shots, sabotage, live_shot):  # noqa: C901, PLR0915
    tag = f"{width}px"
    mobile = width < 768
    mock = Mock()
    ctx = browser.new_context(viewport={"width": width, "height": 900}, locale="de-DE", timezone_id="Europe/Berlin")
    ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=site)
    ctx.add_init_script("try { localStorage.setItem('vh-wallet-v1', 'tok-e2e'); localStorage.setItem('vh.lang', 'de'); } catch (e) {}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/**", mock.handle)
    if sabotage:
        page.route("**/konto-board.js", lambda r: r.abort())
    page.goto(site + "/account.html#kanban", wait_until="domcontentloaded")
    try:
        page.wait_for_selector("#kb-board .col", timeout=8000)
    except Exception:  # noqa: BLE001
        check(False, f"{tag}: Kanban-Board erscheint")
        ctx.close()
        return
    page.wait_for_timeout(200)

    check(page.locator("#konto-tabs").is_visible(), f"{tag}: Tabs sichtbar")
    check(page.get_attribute("#tab-kanban", "aria-pressed") == "true", f"{tag}: Tab Kanban aktiv")
    check(page.locator("#view-kanban").is_visible() and not page.locator("#view-main").is_visible(),
          f"{tag}: Kanban sichtbar, Kontobereich versteckt")
    check(no_hscroll(page), f"{tag}: kein horizontales Scrollen")
    heads = page.locator("#kb-board .col h2").all_inner_texts()
    check([h.strip().lower() for h in heads] == ["offene entscheidungen", "beauftragt", "in arbeit", "fertig"],
          f"{tag}: Spalten {heads}")
    green = page.evaluate("getComputedStyle(document.querySelector('#kb-board .col.fin h2')).color")
    check(green == "rgb(95, 211, 154)", f"{tag}: Fertig grün aus dem Theme ({green})")
    check(page.locator("#kb-board .grp").count() == 1 and page.locator("#kb-board .grp .kc").count() == 2,
          f"{tag}: Thema als Gruppe (2 Karten)")
    check(page.locator("#kc-20").count() == 0, f"{tag}: verworfene Karte in der Standardansicht ausgeblendet")
    check("Datenschutz" in page.inner_text("#kb-privacy") and page.locator("#kb-privacy a[href='/datenschutz']").count() == 1
          and "endgültig" in page.inner_text("#kb-privacy"), f"{tag}: Datenschutz-Zeile mit Link")

    def col(key):
        if mobile:
            page.click(f"#kb-seg button[data-col='{key}']")
            page.wait_for_timeout(80)

    if mobile:
        check(page.locator("#kb-seg").is_visible(), f"{tag}: Spaltenwahl sichtbar")
        vis = page.evaluate("[...document.querySelectorAll('#kb-board .col')].filter(e => e.offsetParent).map(e => e.dataset.col)")
        check(vis == ["dec"], f"{tag}: Start in den Entscheidungen, eine Spalte sichtbar ({vis})")
        col("in_arbeit")
        vis = page.evaluate("[...document.querySelectorAll('#kb-board .col')].filter(e => e.offsetParent).map(e => e.dataset.col)")
        check(vis == ["in_arbeit"], f"{tag}: Spalte In Arbeit gewählt ({vis})")
        check(page.locator("#kb-banner").is_visible() and "2 Entscheidungen" in page.inner_text("#kb-banner"),
              f"{tag}: Hinweis auf wartende Entscheidungen")
        check(no_hscroll(page), f"{tag}: kein horizontales Scrollen (In Arbeit)")
        if shots:
            page.screenshot(path=os.path.join(shots, f"kanban-{width}-in-arbeit.png"), full_page=True)
        page.click("#kb-banner button")
        page.wait_for_timeout(80)
        check(page.get_attribute("#kb-seg button[data-col='dec']", "aria-pressed") == "true", f"{tag}: Ansehen springt zu Entscheidungen")
    else:
        vis = page.evaluate("[...document.querySelectorAll('#kb-board .col')].filter(e => e.offsetParent).length")
        check(vis == 4 and not page.locator("#kb-seg").is_visible(), f"{tag}: alle 4 Spalten nebeneinander")
    check(clipped_titles(page) == 0, f"{tag}: kein Kartentitel abgeschnitten")
    if shots or (live_shot and width == 1280):
        if width == 1280 and live_shot:
            os.makedirs(os.path.dirname(live_shot), exist_ok=True)
            page.screenshot(path=live_shot, full_page=True)
        if shots:
            page.screenshot(path=os.path.join(shots, f"kanban-{width}-start.png"), full_page=True)

    # Entscheidung im laufenden Call: nicht hier beantwortbar
    d43 = page.locator("[data-did='d43'] button[data-act=answer]")
    check(d43.count() == 2 and all(d43.nth(i).is_disabled() for i in range(2)) and
          "Läuft gerade im Call" in page.inner_text("[data-did='d43']"), f"{tag}: Entscheidung im Call gesperrt")
    # Entscheidung beantworten
    page.click("[data-did='d41'] button:has-text('Monatlich')")
    page.wait_for_selector("[data-did='d41']", state="detached", timeout=4000)
    ans = mock.calls("POST", "/api/account/kanban/decisions/d41/answer")
    check(ans == [{"verdict": "option", "option": 0}], f"{tag}: Antwort Option 0 gesendet ({ans})")
    check(page.locator("#kb-board .col[data-col=in_arbeit] #kc-19").count() == 1, f"{tag}: Karte 19 geht weiter in Arbeit")
    # Abschluss-Karte abhaken
    page.click("[data-did='d44'] button:has-text('Gesehen')")
    page.wait_for_selector("[data-did='d44']", state="detached", timeout=4000)
    check(mock.calls("POST", "/api/account/kanban/decisions/d44/answer") == [{"verdict": "seen"}], f"{tag}: Gesehen gesendet")
    col("beendet")
    check("abgehakt vom Inhaber" in page.inner_text("#kc-16"), f"{tag}: Karte 16 abgehakt")
    check(page.locator("#kc-16 .prf a[href='https://voicehook.ai/account']").count() == 1, f"{tag}: Beleg-Link an Fertig-Karte")

    # verwaist -> Neu zuweisen
    col("in_arbeit")
    page.click("#kc-22 button[data-act=reassign-open]")
    page.wait_for_selector("#kc-22 select[data-act=assign]", timeout=4000)
    page.select_option("#kc-22 select[data-act=assign]", "a:laptop-review")
    page.wait_for_timeout(300)
    pa = [b for b in mock.calls("PATCH", "/api/account/kanban/22")]
    check(pa and pa[-1].get("assignee") == {"key": "laptop-review", "label": "laptop: review", "kind": "agent"}
          and pa[-1].get("version") == 3, f"{tag}: Neu zuweisen sendet assignee + version ({pa[-1:] if pa else pa})")
    col("beauftragt")
    check("verwaist" not in page.inner_text("#kc-22").lower(), f"{tag}: Karte 22 nicht mehr verwaist, Beauftragt")

    # Details, Punkt abhaken, Kopieren, neuer Call
    col("in_arbeit")
    page.click("#kc-17 button[data-act=toggle]")
    page.wait_for_selector("#kc-17 .hist b", timeout=4000)
    txt = page.inner_text("#kc-17")
    check("Und schreib mir die Tests" in txt and "Rückruf an Werktagen" in txt and "Gepickt" in txt,
          f"{tag}: Details mit Wortlaut, Liste, Verlauf")
    page.click("#kc-17 input[data-idx='2']")
    page.wait_for_timeout(300)
    check(mock.calls("POST", "/api/account/kanban/17/points/2") == [{"done": True, "version": 3}], f"{tag}: Punkt abgehakt")
    page.click("#kc-17 button[data-act=copy]")
    page.wait_for_timeout(200)
    c1 = clip(page)
    check(c1.startswith("Mach weiter mit Karte 17: Tests für den Rückruf-Plan"), f"{tag}: Als Auftrag kopiert ({c1[:40]})")
    page.evaluate("navigator.clipboard.writeText('')")
    with ctx.expect_page(timeout=4000) as pi:
        page.click("#kc-17 button[data-act=call]")
    pop = pi.value
    check(urlparse(pop.url).path == "/", f"{tag}: neuer Call-Tab auf / ({pop.url})")
    pop.close()
    page.wait_for_timeout(200)
    check(clip(page).startswith("Mach weiter mit Karte 17"), f"{tag}: Auftrag beim neuen Call in der Zwischenablage")
    check(no_hscroll(page), f"{tag}: kein horizontales Scrollen mit offenen Details")
    if shots:
        page.screenshot(path=os.path.join(shots, f"kanban-{width}-details.png"), full_page=True)

    # Verworfene über den Filter, Wieder öffnen
    page.click("#kb-chips [data-f=':verworfen']")
    col("beauftragt")
    check(page.locator("#kc-20").count() == 1, f"{tag}: Filter zeigt verworfene Karte")
    page.click("#kc-20 button[data-act=undiscard]")
    page.wait_for_timeout(300)
    pa = mock.calls("PATCH", "/api/account/kanban/20")
    check(pa and "verworfen" not in pa[-1].get("marks", ["verworfen"]), f"{tag}: Wieder öffnen entfernt verworfen")
    page.click("#kb-chips [data-f='all']")

    # Löschen zweistufig
    col("beauftragt")
    page.click("#kc-21 button[data-act=toggle]")
    page.click("#kc-21 button[data-act=delete]")
    check(not mock.calls("DELETE", "/api/account/kanban/21"), f"{tag}: erster Klick löscht nicht")
    check("Wirklich löschen?" in page.inner_text("#kc-21"), f"{tag}: Rückfrage an der Karte")
    page.click("#kc-21 button[data-act=delete]")
    page.wait_for_selector("#kc-21", state="detached", timeout=4000)
    check(len(mock.calls("DELETE", "/api/account/kanban/21")) == 1, f"{tag}: Karte 21 gelöscht")

    # Agenten-Schlüssel (nur Entwickler-Konto, Positivkontrolle zum Kundenkonto in run_variants)
    check(page.locator("#sec-keys").is_visible(), f"{tag}: Entwickler-Konto sieht Agenten-Schlüssel")
    page.fill("#key-label", "laptop: doku")
    page.click("#key-create")
    page.wait_for_selector("#key-token", timeout=4000)
    check(page.inner_text("#key-token") == "vhak_FANTASIE_nur_einmal_sichtbar_Zz42" and "Nur jetzt sichtbar" in page.inner_text("#key-new"),
          f"{tag}: Schlüssel einmal im Klartext")
    check(mock.calls("POST", "/api/account/agent-keys") == [{"label": "laptop: doku"}], f"{tag}: Schlüssel mit Namen erzeugt")
    page.click("#key-copy")
    page.wait_for_timeout(150)
    check(clip(page) == "vhak_FANTASIE_nur_einmal_sichtbar_Zz42", f"{tag}: Schlüssel kopiert")
    page.click("#key-done")
    check(not page.locator("#key-new").is_visible() and "vhak_…Zz42" in page.inner_text("#key-list")
          and "vhak_FANTASIE" not in page.inner_text("#view-kanban"), f"{tag}: danach nur noch das Ende")
    page.click("#key-list [data-kid='k1']")
    page.click("#key-list [data-kid='k1']")
    page.wait_for_timeout(300)
    check(len(mock.calls("DELETE", "/api/account/agent-keys/k1")) == 1 and "werkbank" not in page.inner_text("#key-list"),
          f"{tag}: Schlüssel gelöscht")

    # Alle Karten löschen
    page.click("#kb-del-all")
    check(not mock.calls("DELETE", "/api/account/kanban?all=1"), f"{tag}: erster Klick auf Alle löschen löscht nicht")
    page.click("#kb-del-all")
    page.wait_for_timeout(400)
    check(len(mock.calls("DELETE", "/api/account/kanban?all=1")) == 1 and page.locator("#kb-board article.kc").count() == 0,
          f"{tag}: Alle Karten gelöscht, Board leer")
    check(no_hscroll(page), f"{tag}: kein horizontales Scrollen am Ende")

    # Zurück zum Kontobereich
    page.click("#tab-konto")
    check(page.locator("#view-main").is_visible() and not page.locator("#view-kanban").is_visible()
          and "#kanban" not in page.url, f"{tag}: Tab Konto & Anrufe")
    check(not mock.s["unknown"], f"{tag}: keine unbekannten API-Aufrufe ({mock.s['unknown']})")
    check(not errors, f"{tag}: 0 Console-Fehler ({errors[:3]})")
    ctx.close()


def run_variants(browser, site, width, shots):  # noqa: C901
    """Abgemeldet (kein Token bzw. 401), leeres Board dunkel + hell, volles Board hell."""
    base = f"{width}px"
    # 1) Abgemeldet: ohne Token und mit abgelaufenem Token (401): kein Board, Hinweis zum Anmelden
    for label, token in (("ohne Token", None), ("Token abgelehnt (401)", "tok-tot")):
        tag = f"{base} abgemeldet {label}"
        mock = Mock()
        ctx = browser.new_context(viewport={"width": width, "height": 900}, locale="de-DE")
        init = "try { localStorage.setItem('vh.lang', 'de'); " + (f"localStorage.setItem('vh-wallet-v1', '{token}'); " if token else "") + "} catch (e) {}"
        ctx.add_init_script(init)
        page = ctx.new_page()
        errors: list[str] = []
        page.on("console", lambda m, e=errors: m.type == "error" and ("401" in m.text or e.append(m.text)))
        page.on("pageerror", lambda e, errs=errors: errs.append(str(e)))
        def deny(route, _req=None, _m=mock):
            u = route.request.url
            if u.endswith("/api/me") or "/api/account/kanban" in u:
                _m.s["log"].append((route.request.method, u.split("//", 1)[1].split("/", 1)[1], {}))
                route.fulfill(status=401, content_type="application/json", body='{"detail":"unauthorized"}')
            else:
                _m.handle(route)

        page.route("**/api/**", deny)
        page.goto(site + "/account.html#kanban", wait_until="domcontentloaded")
        page.wait_for_selector("#view-gate:not([hidden])", timeout=8000)
        check(page.locator("#gate-login").is_visible() and "Melde dich an" in page.inner_text("#view-gate"), f"{tag}: Hinweis zum Anmelden")
        check(not page.locator("#view-kanban").is_visible() and not page.locator("#konto-tabs").is_visible()
              and page.locator("#kb-board article.kc").count() == 0, f"{tag}: kein Board, keine Tabs, keine Karten")
        check(not [x for x in mock.s["log"] if "/api/account/kanban" in x[1]],
              f"{tag}: kein Kanban-Abruf")
        check(no_hscroll(page), f"{tag}: kein horizontales Scrollen")
        check(not errors, f"{tag}: 0 Console-Fehler ({errors[:3]})")
        if shots and token is None:
            page.screenshot(path=os.path.join(shots, f"kanban-{width}-abgemeldet.png"))
        ctx.close()
    # 2) Leeres Board und volles Board, dunkel + hell
    for theme, empty in (("dunkel", True), ("hell", True), ("hell", False)):
        tag = f"{base} {theme} {'leeres Board' if empty else 'volles Board'}"
        mock = Mock()
        mock.s["developer"] = False   # normales Kundenkonto (Produktentscheidung 28.10.: kein Schlüssel nötig)
        if empty:
            mock.s["cards"], mock.s["decs"] = [], []
        ctx = browser.new_context(viewport={"width": width, "height": 900}, locale="de-DE")
        ctx.add_init_script("try { localStorage.setItem('vh-wallet-v1', 'tok-e2e'); localStorage.setItem('vh.lang', 'de'); "
                            f"localStorage.setItem('vh-theme-v1', '{'light' if theme == 'hell' else 'dark'}'); }} catch (e) {{}}")
        page = ctx.new_page()
        errors = []
        page.on("console", lambda m, e=errors: m.type == "error" and e.append(m.text))
        page.on("pageerror", lambda e, errs=errors: errs.append(str(e)))
        page.route("**/api/**", mock.handle)
        page.goto(site + "/account.html#kanban", wait_until="domcontentloaded")
        page.wait_for_selector("#kb-board .col.on", timeout=8000)
        page.wait_for_timeout(200)
        is_light = page.evaluate("document.body.classList.contains('theme-light')")
        check(is_light == (theme == "hell"), f"{tag}: Theme {theme} aktiv")
        if empty:
            check(page.locator("#kb-board article.kc").count() == 0 and page.locator("#kb-board .empty").count() >= 4
                  and "Keine offenen Entscheidungen." in page.text_content("#kb-board"), f"{tag}: leere Spalten mit Hinweis")
            check(page.locator("#kb-banner").is_hidden(), f"{tag}: kein Warte-Banner")
        else:
            check(page.locator("#kb-board article.kc").count() >= 5, f"{tag}: Karten sichtbar")
            check(clipped_titles(page) == 0, f"{tag}: kein Kartentitel abgeschnitten")
        # Lesbarkeit: Kartentext hebt sich vom Kartenhintergrund ab (heller Text auf dunkel, dunkler auf hell)
        lum = page.evaluate("""() => {
          const el = document.querySelector('#kb-board .kc .kc-t') || document.querySelector('#kb-board .col h2');
          const bg = getComputedStyle(document.body).backgroundColor, fg = getComputedStyle(el).color;
          const L = c => { const m = c.match(/[\\d.]+/g).map(Number); return (0.2126*m[0] + 0.7152*m[1] + 0.0722*m[2]) / 255; };
          return [L(bg), L(fg)]; }""")
        check(abs(lum[0] - lum[1]) > 0.4, f"{tag}: Text/Hintergrund-Kontrast ({lum[0]:.2f} / {lum[1]:.2f})")
        for _ in range(40):   # Abschnitt erst nach der Antwort von /api/account/agent-keys entschieden
            if mock.calls("GET", "/api/account/agent-keys"):
                break
            page.wait_for_timeout(50)
        page.wait_for_timeout(100)
        check(bool(mock.calls("GET", "/api/account/agent-keys")) and page.locator("#sec-keys").is_hidden()
              and page.locator("#key-form").is_hidden() and page.locator("#sec-kb-privacy").is_visible(),
              f"{tag}: Kundenkonto ohne Abschnitt Agenten-Schlüssel")
        check(no_hscroll(page), f"{tag}: kein horizontales Scrollen")
        check(not errors, f"{tag}: 0 Console-Fehler ({errors[:3]})")
        if shots:
            page.screenshot(path=os.path.join(shots, f"kanban-{width}-{theme}-{'leer' if empty else 'voll'}.png"), full_page=True)
        ctx.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="")
    ap.add_argument("--live-shot", default=LIVE_SHOT, help="Screenshot 1280 (leer = keiner)")
    ap.add_argument("--sabotage", action="store_true", help="Positivkontrolle: /konto-board.js blockieren")
    a = ap.parse_args()
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
    try:
        with static(WEB) as site, sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                for w in WIDTHS:
                    print(f"== {w}px{' (sabotage)' if a.sabotage else ''}")
                    run_width(browser, site, w, a.shots, a.sabotage, "" if a.sabotage else a.live_shot)
                    if not a.sabotage:
                        run_variants(browser, site, w, a.shots)
            finally:
                browser.close()
    except Exception as e:  # noqa: BLE001
        print("SETUP:", type(e).__name__, e)
        return 2
    print(f"\n{'GRÜN' if not fails else 'ROT'}: {len(fails)} Fehler")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
