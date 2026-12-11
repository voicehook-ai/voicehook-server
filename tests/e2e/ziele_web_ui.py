"""E2E (headless Chromium, gemockter LiveKit-Raum wie operator_alive_ui.py): NEUE-UI Increment 2, Variante B
"Ziel-Leiste" (Web-Teil zu PR #813), alles hinter dem Beta-Schalter und nur für den Inhaber.

Je 1280x900 und 390x844, hell und dunkel:
  guest    Beta an, aber kein delta.goals (Gast bekommt nie eins): keine Leiste, keine Ziel-Überschrift, Elemente normal
  off      Beta aus, delta.goals da: keine Leiste, keine Überschrift, Entscheidungs-Panel unverändert (gleicher Text wie vorher)
  rail     Beta an + Paket: Leiste (Chips am Handy) mit "Alle Ziele", je Ziel, "Ohne Ziel"; Reihenfolge nach kleinster
           Entscheidungsnummer, erreichte zuletzt; Überschriften in Entscheidungen, Status, Aktivität, Karten, Aufgaben
  order    Entscheidungen im Ziel strikt aufsteigend nach Nummer, beantwortete bleibt stehen
  filter   Klick auf ein Ziel zeigt in ALLEN Panels nur dessen Elemente, "Ohne Ziel" nur die ohne, "Alle Ziele" alles
  assign   "Ziel zuordnen" in "Ohne Ziel": ein Klick im Menü sendet delta.goals assign, die Frage wandert ins Ziel
  create   "+ Neues Ziel": Titel, Enter sendet delta.goals create (mit optionalem "fertig wenn")
  delete   gelöschtes Ziel: Elemente stehen unter "Ohne Ziel"
  console  0 Console-Errors
Lauf: uv run --with playwright python tests/e2e/ziele_web_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import contextlib
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from per_session_sections_ui import _data as _data0  # noqa: E402

OP = "claude-devbox-eb67"
HELPER = "devbox: Docs"
WORKER = "agent-AJ_test1"


def _data(page, topic: str, obj: dict, sender: str = OP) -> None:
    _data0(page, topic, obj, sender=sender)


def _dec(page, item: dict) -> None:
    _data(page, "delta.decisions", {"op": "upsert", "item": item}, sender=WORKER)
STATES = [{"key": "beauftragt", "label": "Beauftragt", "group": "work"},
          {"key": "in_arbeit", "label": "In Arbeit", "group": "work"},
          {"key": "wartet", "label": "Wartet auf deine Entscheidung", "group": "decision"},
          {"key": "beendet", "label": "Fertig", "group": "final"}]
GOALS = [
    {"nr": 1, "title": "Release Projekt A live", "done_when": "Version 2 läuft live, 10 min ohne Fehler im Log", "project": "voicehook", "state": "offen"},
    {"nr": 2, "title": "Onboarding Projekt B einfacher", "done_when": "Startseite in 3 Schritten statt 7", "project": "voicehook", "state": "offen"},
    {"nr": 3, "title": "Kosten je Call senken", "done_when": "unter 1 Cent je Minute", "project": "voicehook", "state": "erreicht"},
    {"nr": 4, "title": "Doku aufräumen", "done_when": "", "project": "voicehook", "state": "offen"},
]


def _dec_items() -> list[dict]:
    now = time.time()
    b = {"op": OP, "agent": "Claude Code", "options": [], "created": now - 60}
    return [
        {**b, "id": "d1", "n": 1, "goal": 2, "q": "Welche Startseite fürs Onboarding?", "state": "open"},
        {**b, "id": "d2", "n": 2, "goal": 1, "q": "Version 2 heute noch live schalten?", "state": "open"},
        {**b, "id": "d3", "n": 3, "goal": 3, "q": "Günstigere Stimme testen?", "state": "open"},
        {**b, "id": "d4", "n": 4, "goal": 1, "q": "PR 12 vor dem Release mergen?", "state": "decided", "verdict": "yes", "locked": True, "at": now - 30, "by": "Inhaber"},
        {**b, "id": "d5", "n": 5, "q": "Morgen Rückblick ansetzen?", "state": "open"},
    ]


def _kcards(now: float) -> list[dict]:
    def c(nr, title, state, goal):
        return {"nr": nr, "title": title, "state": state, "marks": [], "open_decisions": 0, "assignee": None, "picked": None,
                "eta": None, "last": None, "points": [], "source": None, "decisions": [], "proof": None, "closed": None,
                "done_card": None, "topic_key": f"t{nr}", "version": 1, "updated_at": now - nr * 10, "goal": goal,
                "history": [], "history_more": 0}
    return [c(14, "Texte der Startseite kürzen", "in_arbeit", 2), c(15, "Preise je Stimme vergleichen", "beauftragt", 3),
            c(16, "Changelog schreiben", "beauftragt", 1), c(17, "Alte Notizen sortieren", "beauftragt", None)]


OVERLAP_JS = """() => { const r = document.getElementById('vh-goal-rail').getBoundingClientRect(); const bad = [];
  for (const id of ['vh-opp-board', 'vh-opp-log', 'vh-opp-dec', 'vh-opp-kanban']) { const p = document.getElementById(id);
    if (!p || p.hidden || p.classList.contains('vh-tile-hidden')) continue; const b = p.getBoundingClientRect(); if (b.width < 2) continue;
    if (b.left < r.right - 1 && b.right > r.left + 1 && b.top < r.bottom - 1 && b.bottom > r.top + 1) bad.push([id, b.left, b.top, b.right, b.bottom]); }
  return bad; }"""


def _heads(page, pid: str) -> list[str]:
    return page.evaluate("(pid) => [...document.querySelectorAll('#' + pid + ' .vh-gh')].map(h => h.textContent)", pid)


def _decnums(page) -> list[str]:
    return page.evaluate("() => [...document.querySelectorAll('#vh-opp-dec .vh-dec-it .vh-dec-no')].map(e => e.textContent)")


def _pick(page, sel: str, nr: str) -> None:
    page.evaluate("([s, n]) => document.querySelector(s + \"[data-goal='\" + n + \"']\").click()", [sel, nr])
    page.wait_for_timeout(350)


def _sent(page) -> list[dict]:
    return page.evaluate("() => (window.__sent || []).filter(x => x.t === 'delta.goals').map(x => JSON.parse(x.b))")


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:300]))
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{detail[:300]}]"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme in ((1280, 900, "dark"), (1280, 900, "light"), (390, 844, "dark"), (390, 844, "light")):
            tag = f"{w}-{theme}"
            phone = w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                      has_touch=phone, is_mobile=phone)
            ctx.add_init_script(f"try {{ localStorage.setItem('vh-theme-v1', '{theme}'); "
                                f"localStorage.setItem('vh-beta-ui-v1', '1'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" and "404" not in m.text else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps({"server_commit": "e2e"})))
            try:
                _start_call(page, base)
                want_light = theme == "light"
                if page.evaluate("() => document.body.classList.contains('theme-light')") != want_light:   # Handy: Theme-Schalter im Menü
                    page.evaluate("() => document.getElementById('btn-theme').click()")
                ck(f"{tag} theme: {theme}", page.evaluate("() => document.body.classList.contains('theme-light')") == want_light, "")
                page.evaluate("""() => { window.__sent = []; window.lkRoom.localParticipant.publishData = (data, opts) => {
                    try { window.__sent.push({ t: opts && opts.topic, b: new TextDecoder().decode(data) }); } catch (e) {} }; }""")
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                page.wait_for_timeout(800)   # der Agent-Chip muss stehen, sonst verwirft das Board den ersten Stand
                # Status: Agent arbeitet an Ziel 1, Helfer an Ziel 2
                _data(page, "operator.status", {"doing": "Lässt die Tests für Version 2 laufen", "open": ["Changelog schreiben"], "done": ["Build grün"], "goal": 1})
                page.wait_for_timeout(5)
                _data(page, "operator.status", {"sub": HELPER, "doing": "Baut zwei Entwürfe der Startseite", "open": ["Texte kürzen"], "done": [], "goal": 2})
                # Aktivität: Zeilen mit goals[] parallel; die letzte ohne Ziel (0)
                lines = ["10:41:02 Bash: Changelog ergänzt", "10:41:30 Read: Preise je Stimme",
                         f"10:41:40 relay: Helfer {HELPER}: Entwurf A fertig", "10:42:10 Bash: Tests Lauf 3 grün", "10:42:20 Bash: Aufgeräumt"]
                _data(page, "operator.activity", {"lines": lines, "goals": [1, 3, 2, 1, 0], "op": OP})
                _data(page, "operator.activity", {"lines": lines + ["10:43:00 Bash: Erbt das Ziel"], "op": OP})   # CLI-Direktweg: kein goals[]
                for it in _dec_items():
                    _dec(page, it)
                _data(page, "operator.card", {"id": "0123456789abcdef", "seq": 1, "kind": "text", "title": "Release-Plan", "text": "1. Tests 2. mergen 3. live", "goal": 1}, sender=OP)
                _data(page, "operator.card", {"id": "fedcba9876543210", "seq": 2, "kind": "text", "title": "Entwurf Startseite", "text": "Drei Schritte", "goal": 2}, sender=OP)
                _data(page, "operator.card", {"id": "00000000000000ff", "seq": 3, "kind": "text", "title": "Notiz", "text": "Morgen 9 Uhr Rückblick", "goal": 0}, sender=OP)
                _data(page, "operator.card", {"id": "00000000000000aa", "seq": 4, "kind": "text", "title": "Erbt Ziel", "text": "CLI-Direktweg ohne goal"}, sender=OP)
                _data(page, "delta.kanban", {"op": "reset", "cards": [], "states": STATES}, sender=WORKER)
                for cd in _kcards(time.time()):
                    _data(page, "delta.kanban", {"op": "upsert", "card": cd}, sender=WORKER)
                if not phone:
                    for which in ("board", "log", "dec", "kanban"):
                        page.evaluate(f"() => window.vhOppSet('{which}', true)")
                page.wait_for_timeout(1200)

                # guest: Beta an, aber kein delta.goals
                g0 = page.evaluate("() => ({ rail: !!document.getElementById('vh-goal-rail'), chips: !!document.getElementById('vh-goal-chips'), heads: document.querySelectorAll('.vh-gh').length, assign: document.querySelectorAll('.vh-gassign').length })")
                ck(f"{tag} guest: ohne Paket keine Leiste, keine Überschrift", not g0["rail"] and not g0["chips"] and g0["heads"] == 0 and g0["assign"] == 0, json.dumps(g0))
                before = page.evaluate("() => document.querySelector('#vh-opp-dec .vh-opp-body').textContent.replace(/vor \\d+ \\w+/g, '')") if not phone else ""
                ck(f"{tag} guest: Elemente normal sichtbar", bool(not before or "Version 2 heute noch live" in before), before[:120])

                # off: Beta aus, Paket da
                page.evaluate("() => { localStorage.setItem('vh-beta-ui-v1', '0'); window.vhGoals.sync(); }")
                _data(page, "delta.goals", {"op": "reset", "goals": GOALS}, sender=WORKER)
                page.wait_for_timeout(300)
                g1 = page.evaluate("() => ({ rail: !!document.getElementById('vh-goal-rail'), chips: !!document.getElementById('vh-goal-chips'), heads: document.querySelectorAll('.vh-gh').length, assign: document.querySelectorAll('.vh-gassign').length })")
                after = page.evaluate("() => document.querySelector('#vh-opp-dec .vh-opp-body').textContent.replace(/vor \\d+ \\w+/g, '')") if not phone else ""
                ck(f"{tag} off: Beta aus = alte Ansicht (keine Leiste, keine Überschriften)", not g1["rail"] and not g1["chips"] and g1["heads"] == 0 and g1["assign"] == 0, json.dumps(g1))
                ck(f"{tag} off: Entscheidungen unverändert", before == after, after[:120])

                # rail: Beta an
                page.evaluate("() => { localStorage.setItem('vh-beta-ui-v1', '1'); window.vhGoals.sync(); }")
                if phone:
                    page.evaluate("() => window.vhmSetOpen(true, 'dec')")
                page.wait_for_timeout(500)
                sel = "#vh-goal-chips .vh-gchip:not(.vh-gchip-new)" if phone else "#vh-goal-rail .vh-gi"
                items = page.evaluate("(s) => [...document.querySelectorAll(s)].map(e => e.dataset.goal)", sel)
                # Reihenfolge: Z2 (Frage 1), Z1 (Frage 2), Z4 (keine Frage, offen), Z3 (erreicht, ans Ende); Ohne Ziel zuletzt
                ck(f"{tag} rail: Alle, Ziele nach kleinster Entscheidungsnummer, erreichte zuletzt, Ohne Ziel", items == ["all", "2", "1", "4", "3", "0"], json.dumps(items))
                geo = page.evaluate("() => { const r = document.getElementById('vh-goal-rail') || document.getElementById('vh-goal-chips'); const b = r.getBoundingClientRect(); return [b.left, b.top, b.width, b.height, r.hidden]; }")
                ck(f"{tag} rail: sichtbar", geo[2] > 100 and geo[3] > 20 and not geo[4], json.dumps(geo))
                if not phone:
                    ov = ["?"]
                    for _ in range(10):   # Raster legt nach dem Einblenden der Leiste neu (animiert): bis zu 4 s abwarten
                        page.wait_for_timeout(400)
                        ov = page.evaluate(OVERLAP_JS)
                        if not ov:
                            break
                    ck(f"{tag} rail: kein Panel überlappt die Leiste", not ov, json.dumps(ov) + (json.dumps(page.evaluate("() => [document.documentElement.className, window.vhTiles && window.vhTiles.on(), window.vhTiles && window.vhTiles.info()]")) if ov else ""))
                    # Ziel-Überschriften in jedem Panel
                    hs = {pid: _heads(page, pid) for pid in ("vh-opp-dec", "vh-opp-board", "vh-opp-log", "vh-opp-kanban")}
                    ck(f"{tag} heads: Entscheidungen Z2, Z1, Z4?, Ohne", hs["vh-opp-dec"] == ["Z2Onboarding Projekt B einfacher", "Z1Release Projekt A live", "Z3Kosten je Call senken", "Ohne Ziel"], json.dumps(hs["vh-opp-dec"], ensure_ascii=False))
                    ck(f"{tag} heads: Status nach Ziel", hs["vh-opp-board"] == ["Z2Onboarding Projekt B einfacher", "Z1Release Projekt A live"] or hs["vh-opp-board"] == ["Z1Release Projekt A live", "Z2Onboarding Projekt B einfacher"], json.dumps(hs["vh-opp-board"], ensure_ascii=False))
                    ck(f"{tag} heads: Aktivität nach Ziel inkl. Ohne Ziel", {"Z1Release Projekt A live", "Z2Onboarding Projekt B einfacher", "Z3Kosten je Call senken", "Ohne Ziel"} == set(hs["vh-opp-log"]), json.dumps(hs["vh-opp-log"], ensure_ascii=False))
                    lg = page.evaluate("""() => { const b = document.querySelector('#vh-opp-log .vh-opp-body'); const out = {}; let cur = '';
                        for (const e of b.children) { if (e.classList.contains('vh-gh')) cur = e.textContent; else out[cur] = (out[cur] || '') + e.textContent; } return out; }""")
                    ck(f"{tag} heads: Zeile ohne goals erbt Ziel 1", "Erbt das Ziel" in lg.get("Z1Release Projekt A live", ""), json.dumps(lg, ensure_ascii=False))
                    ck(f"{tag} heads: Aufgaben nach Ziel", len([x for x in hs["vh-opp-kanban"] if x.startswith("Z")]) >= 3, json.dumps(hs["vh-opp-kanban"], ensure_ascii=False))
                # order: strikt aufsteigend im Ziel, beantwortete bleibt stehen
                nums = _decnums(page)
                ck(f"{tag} order: Entscheidungen Z2(#1), Z1(#2, #4 beantwortet bleibt), Z3(#3), Ohne(#5)", nums == ["#1", "#2", "#4", "#3", "#5"], json.dumps(nums))
                ans = page.evaluate("() => !!document.querySelector('#vh-opp-dec .vh-dec-it.done .vh-dec-no')")
                ck(f"{tag} order: beantwortete Karte steht inline", ans, "")

                # filter: Ziel 1
                _pick(page, sel, "1")
                if phone:
                    tabs = {}
                    for t, pid in (("dec", "vh-opp-dec"), ("board", "vh-opp-board"), ("log", "vh-opp-log"), ("kanban", "vh-opp-kanban")):
                        page.evaluate(f"() => window.vhmSetOpen(true, '{t}')")
                        page.wait_for_timeout(250)
                        tabs[t] = _heads(page, pid)
                    ok = all(v in ([], ["Z1Release Projekt A live"]) for v in tabs.values()) and tabs["dec"] == ["Z1Release Projekt A live"]
                    ck(f"{tag} filter: Ziel 1 filtert alle Tabs", ok, json.dumps(tabs, ensure_ascii=False))
                    page.evaluate("() => window.vhmSetOpen(true, 'dec')")
                else:
                    f = {pid: _heads(page, pid) for pid in ("vh-opp-dec", "vh-opp-board", "vh-opp-log", "vh-opp-kanban")}
                    ck(f"{tag} filter: Ziel 1 in allen Panels", all(v == ["Z1Release Projekt A live"] for v in f.values()), json.dumps(f, ensure_ascii=False))
                    ck(f"{tag} filter: Entscheidungen nur #2, #4", _decnums(page) == ["#2", "#4"], json.dumps(_decnums(page)))
                    tasks = page.evaluate("() => [...document.querySelectorAll('#vh-opp-kanban .vh-kb-card .vh-kb-t')].map(e => e.textContent)")
                    ck(f"{tag} filter: Aufgaben nur Ziel 1", tasks == ["Changelog schreiben"], json.dumps(tasks, ensure_ascii=False))
                    page.evaluate("() => document.getElementById('vh-cards-pv').click()")
                    page.wait_for_timeout(300)
                    cards = page.evaluate("() => [...document.querySelectorAll('#vh-cards .vh-card-row .vh-card-t')].map(e => e.textContent)")
                    ck(f"{tag} filter: Karten nur Ziel 1 (Karte ohne goal erbt vom status)", cards == ["Erbt Ziel", "Release-Plan"], json.dumps(cards, ensure_ascii=False))
                    page.evaluate("() => document.getElementById('vh-cards-x').click()")
                _pick(page, sel, "0")
                if not phone:
                    ck(f"{tag} filter: Ohne Ziel nur #5", _decnums(page) == ["#5"], json.dumps(_decnums(page)))
                else:
                    ck(f"{tag} filter: Ohne Ziel nur #5", _decnums(page) == ["#5"], json.dumps(_decnums(page)))
                _pick(page, sel, "0")   # zweiter Klick auf dasselbe hebt den Filter auf
                ck(f"{tag} filter: zweiter Klick hebt auf", len(_decnums(page)) == 5, json.dumps(_decnums(page)))
                page.evaluate("() => window.vhGoals.setFocus(null)")
                page.wait_for_timeout(250)

                # assign: Frage #5 (Ohne Ziel) -> Ziel 1
                page.evaluate("() => { window.__sent = []; }")
                page.evaluate("() => document.querySelector('#vh-opp-dec .vh-gassign').click()")
                page.wait_for_timeout(150)
                mi = page.evaluate("() => [...document.querySelectorAll('.vh-gmenu .vh-gmenu-i')].map(e => e.textContent)")
                ck(f"{tag} assign: Menü mit offenen Zielen", len(mi) == 3 and mi[0].startswith("Z2"), json.dumps(mi, ensure_ascii=False))
                page.evaluate("() => [...document.querySelectorAll('.vh-gmenu .vh-gmenu-i')].find(e => e.textContent.startsWith('Z1')).click()")
                page.wait_for_timeout(150)
                s = _sent(page)
                ck(f"{tag} assign: ein Klick sendet delta.goals assign", any(x.get("op") == "assign" and x.get("kind") == "decision" and x.get("ref") == "d5" and x.get("goal") == 1 for x in s), json.dumps(s))
                _dec(page, {**_dec_items()[4], "goal": 1})   # Server: Frage jetzt im Ziel 1
                page.wait_for_timeout(250)
                ck(f"{tag} assign: Frage steht im Ziel, aufsteigend", _decnums(page) == ["#1", "#2", "#4", "#5", "#3"], json.dumps(_decnums(page)))

                # create: + Neues Ziel
                page.evaluate("() => { window.__sent = []; }")
                page.evaluate("() => (document.querySelector('.vh-gnew') || document.querySelector('.vh-gchip-new')).click()")
                page.wait_for_timeout(150)
                page.fill(".vh-gnewf .vh-gin:not(.vh-gin-dw)", "Rückblick vorbereiten")
                page.fill(".vh-gnewf .vh-gin-dw", "Notizen liegen im Wiki")
                page.press(".vh-gnewf .vh-gin:not(.vh-gin-dw)", "Enter")
                page.wait_for_timeout(200)
                s = _sent(page)
                ck(f"{tag} create: Enter sendet delta.goals create", any(x.get("op") == "create" and x.get("title") == "Rückblick vorbereiten" and x.get("done_when") == "Notizen liegen im Wiki" for x in s), json.dumps(s, ensure_ascii=False))
                ck(f"{tag} create: Formular zu", page.evaluate("() => !document.querySelector('.vh-gnewf')"), "")
                _data(page, "delta.goals", {"op": "upsert", "goal": {"nr": 5, "title": "Rückblick vorbereiten", "done_when": "Notizen liegen im Wiki", "state": "offen", "min_n": None}}, sender=WORKER)
                page.wait_for_timeout(250)
                its = page.evaluate("(s) => [...document.querySelectorAll(s)].map(e => e.dataset.goal)", sel)
                ck(f"{tag} create: neues Ziel in der Leiste", "5" in its, json.dumps(its))

                # delete: Ziel 2 weg -> Frage #1 unter Ohne Ziel
                _data(page, "delta.goals", {"op": "delete", "nr": 2}, sender=WORKER)
                page.wait_for_timeout(300)
                ck(f"{tag} delete: Elemente unter Ohne Ziel", _decnums(page)[-1] == "#1" and "2" not in page.evaluate("(s) => [...document.querySelectorAll(s)].map(e => e.dataset.goal)", sel), json.dumps(_decnums(page)))
                # Ack-Fehler: Hinweis, kein Absturz
                _data(page, "delta.goals", {"op": "ack", "cmd": "assign", "ok": False, "code": 403, "error": "owner_only"}, sender=WORKER)
                page.wait_for_timeout(100)
                ck(f"{tag} ack: Fehler-Rahmen", page.evaluate("() => !!document.querySelector('.vh-gfail')"), "")
                # zurück in den Ausgangszustand für das Bild
                _data(page, "delta.goals", {"op": "upsert", "goal": GOALS[1]}, sender=WORKER)
                _data(page, "delta.goals", {"op": "delete", "nr": 5}, sender=WORKER)
                _dec(page, {**_dec_items()[4], "goal": 0})
                page.wait_for_timeout(2800)
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"ziele-web-{w}-{theme}.png"))
                ck(f"{tag} console: 0 Errors", not errors, "; ".join(errors[:3]))
            except Exception as e:   # noqa: BLE001
                ck(f"{tag} Lauf", False, repr(e))
                if shot_dir:
                    with contextlib.suppress(Exception):
                        page.screenshot(path=str(Path(shot_dir) / f"ziele-web-FAIL-{w}-{theme}.png"))
            ctx.close()
        browser.close()
    srv.shutdown()
    bad = [r for r in rows if not r[1]]
    print(f"{'OK' if not bad else 'FAILED'}: {len(bad)} failed of {len(rows)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
