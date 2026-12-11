"""E2E (headless Chromium, gemockter LiveKit-Raum wie board_state_pill_ui.py): Statusboard nach Zustand und letzter
echter Aktivität (Produktentscheidung 20.10.2026).

Zustand je Session kommt aus dem Feld `state` (CLI-Hooks: arbeitet|wartet|frage|leerlauf|problem) bzw. einer offenen
Entscheidung; ohne `state` zählt, was die Pille schätzt (vhStOf), Pille und Rang zeigen immer dasselbe (Produktentscheidung 20.10.).
Seit wait_state (10.11.): alte "wartet"/"leerlauf" ohne offene Entscheidung = Pille "bereit" (data-st ready), gleicher Rang.
Reihenfolge: Frage/Problem/offene Entscheidung, arbeitet, hört zu, dann bereit bzw.
ohne Zustand; innerhalb einer Stufe letzte inhaltliche Änderung (Board oder Zustand) zuerst.

  order      Produkt Review (frage + Entscheidung), Build (arbeitet, 8 Min.), Trello (wartet), Docs (Leerlauf 2 Min.),
             Claude Code (Agent ohne Zustand, 5 Min.), Alt (Leerlauf 40 Min.)
  fade       Alt gedämpft + zugeklappt; Build trotz 8 Min. weder gedämpft noch zu (arbeitet)
  heartbeat  Alt erneut mit gleichem Inhalt (age_s 0, wie die 10-Min.-Wiederholung der CLI): Reihenfolge, Dämpfen,
             Zuklappen und Alter im Kopf bleiben
  replay     Wiederholung beim Beitritt mit chg_age_s (Server, boardcache.py): zählt ab der letzten Änderung
  change     Positivkontrolle: Alt wechselt auf arbeitet (gleiches Board) -> nach dem 5-s-Takt hinter der Frage oben, offen
  activity   Helfer "Logger" und Agent "Claude Code" (beide ohne Zustand) schreiben 20 Min. lang alle 2 Min. eine neue
             Activity-Zeile bei gleichem Board: weder gedämpft noch zugeklappt, Pille arbeitet und damit in der Gruppe
             arbeitet vor Trello (state wartet), vor Docs und Reload
  act ctrl   Positivkontrolle: 4 Min. ohne neue Zeile, nur Wiederholungen (gleicher Schnappschuss, gleicher Text mit
             neuer Uhrzeit): beide gedämpft, Pille Leerlauf, Logger und Claude Code hinter Trello (wartet) und Docs
  hide       61 Min. alt: Leerlauf verschwindet, arbeitet bleibt
Je 1280 x 800 dunkel und hell, 390 x 844 und 320 x 640 (html.vh-phone, Tab Status im Sheet): 0 Console-Errors,
kein horizontaler Scroll, Screenshot.
Lauf: python tests/e2e/board_idle_sort_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402

H = "laptop-01: "
SECS = """() => [...document.querySelectorAll('#vh-opp-board .vh-opp-sec')].map(s => ({
  n: ((s.querySelector('.vh-opp-nm') || {}).textContent || '').replace(/^[▾▸]/, '').split(' · ')[0],
  old: s.classList.contains('vh-sec-old'), shut: s.classList.contains('vh-sec-shut'),
  age: ((s.querySelector('.vh-opp-age') || {}).textContent || ''),
  st: ((s.querySelector('.vh-st-pill') || { dataset: {} }).dataset.st || null) }))"""


def _board(doing: str) -> dict:
    return {"doing": doing, "open": [], "done": []}


def _rep(page, obj: dict, age: float, chg: float | None = None) -> None:
    """Wiederholung vom Worker (boardcache.replay): nur so trägt ein Paket ein Alter."""
    x = {**obj, "op": OP, "age_s": age, "replay": True}
    if chg is not None:
        x["chg_age_s"] = chg
    _data(page, "operator.status", x, sender="agent-AJ_test1")


def _scene(page) -> None:
    _start_call(page, page.vh_base)
    page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
    _data(page, "operator.alive", {"alive": True, "idle_s": 1})
    _rep(page, _board("Koordiniert"), 300)
    _rep(page, {"sub": H + "Alt", **_board("Altes Thema"), "state": "leerlauf"}, 2400)
    _rep(page, {"sub": H + "Docs", **_board("Changelog"), "state": "leerlauf"}, 120)
    _rep(page, {"sub": H + "Trello", **_board("Pollt Karten"), "state": "wartet"}, 60)
    _rep(page, {"sub": H + "Build", **_board("Baut und testet"), "state": "arbeitet"}, 480)
    _rep(page, {"sub": H + "Produkt Review", **_board("PR 458"), "state": "frage"}, 30)
    _dec(page, {"op": OP, "agent": "Claude Code", "options": ["Ja", "Nach CI"], "state": "open", "id": "d1", "n": 1,
                "sender": H + "Produkt Review", "q": "PR 458 mergen?", "created": time.time() - 30})


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme in ((1280, 800, "dark"), (1280, 800, "light"), (390, 844, "dark"), (320, 640, "light")):
            tag, phone = f"{w}-{theme}", w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-is')) {{ sessionStorage.setItem('vhx-is', '1'); localStorage.clear(); }}"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            page.vh_base = base
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

            def secs(page=page):
                return page.evaluate(SECS)

            def names():
                return [s["n"] for s in secs()]

            def by(n):
                return next((s for s in secs() if s["n"] == n), None)

            def settle(ok, page=page):
                """5-s-Sortiertakt abwarten; trifft ein Takt das Halte-Fenster, höchstens 6 s länger."""
                page.wait_for_timeout(5600)
                t0 = time.time()
                while not ok() and time.time() - t0 < 6:
                    page.wait_for_timeout(500)

            def shot(name, page=page, tag=tag):
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"boardsort-{tag}-{name}.png"))
            try:
                _scene(page)
                page.wait_for_timeout(600)
                page.evaluate("() => window.vhOppSet('board', true)")
                if not phone:
                    page.mouse.move(2, 2)
                page.wait_for_timeout(5600)   # Sortier-Takt 5 s
                want = ["Produkt Review", "Build", "Trello", "Docs", "Claude Code", "Alt"]
                s0 = secs()
                ck(f"{tag} order", names() == want, json.dumps(s0, ensure_ascii=False))
                a, b = by("Alt") or {}, by("Build") or {}
                ck(f"{tag} fade", a.get("old") and a.get("shut") and not b.get("old") and not b.get("shut"),
                   json.dumps([a, b], ensure_ascii=False))
                shot("1-sorted")
                # Herzschlag: gleicher Inhalt, frisch angekommen
                _data(page, "operator.status", {"sub": H + "Alt", **_board("Altes Thema"), "state": "leerlauf"})
                page.wait_for_timeout(5600)
                a2 = by("Alt") or {}
                ck(f"{tag} heartbeat", names() == want and a2.get("old") and a2.get("shut") and "40 min" in a2.get("age", ""),
                   json.dumps(secs(), ensure_ascii=False))
                # Wiederholung beim Beitritt: Ankunft 5 s, letzte Änderung 45 Min.
                _rep(page, {"sub": H + "Reload", **_board("Nach Reload"), "state": "leerlauf"}, 5, 2700)
                page.wait_for_timeout(5600)
                r = by("Reload") or {}
                ck(f"{tag} replay chg_age_s", names()[-2:] == ["Alt", "Reload"] and r.get("old") and r.get("shut")
                   and "45 min" in r.get("age", ""), json.dumps(secs(), ensure_ascii=False))
                # Positivkontrolle: echter Zustandswechsel
                _data(page, "operator.status", {"sub": H + "Alt", **_board("Altes Thema"), "state": "arbeitet"})
                settle(lambda: names()[:3] == ["Produkt Review", "Alt", "Build"])
                a3 = by("Alt") or {}
                ck(f"{tag} change moves up", names()[:3] == ["Produkt Review", "Alt", "Build"] and not a3.get("old")
                   and not a3.get("shut") and a3.get("st") == "work", json.dumps(secs(), ensure_ascii=False))
                shot("2-change")
                # Session ohne Zustand, die nur Activity-Zeilen schreibt (Board bleibt gleich): zählt als Aktivität
                lg, lines = H + "Logger", []
                _data(page, "operator.status", {"sub": lg, **_board("Sammelt Logs")})
                for i in range(10):
                    page.evaluate(f"() => {{ for (const p of ['board', 'log']) {{ window.vhSecAgeShift(p, '{lg}', 120000);"
                                  f" window.vhSecAgeShift(p, '{OP}', 120000); }} }}")
                    t = f"11:{2 * i:02d}:00"
                    lines += [f"{t} relay: Helfer {lg}: Schritt {i}", f"{t} Bash: Lauf {i}"]
                    _data(page, "operator.status", {"sub": lg, **_board("Sammelt Logs")})   # gleiches Board
                    _data(page, "operator.activity", {"lines": lines[-15:], "op": OP})
                settle(lambda: (lambda n: n.index("Logger") < n.index("Trello"))(names()))
                n5, lo, cc = names(), by("Logger") or {}, by("Claude Code") or {}
                ck(f"{tag} activity counts", not lo.get("old") and not lo.get("shut") and not cc.get("old") and not cc.get("shut")
                   and n5.index("Logger") < n5.index("Docs") and n5.index("Claude Code") < n5.index("Docs")
                   and n5.index("Logger") < n5.index("Reload"), json.dumps(secs(), ensure_ascii=False))
                ck(f"{tag} rank follows pill", lo.get("st") == "work" and cc.get("st") == "work"
                   and n5.index("Logger") < n5.index("Trello") and n5.index("Claude Code") < n5.index("Trello"),
                   json.dumps(secs(), ensure_ascii=False))
                shot("3-activity")
                # Positivkontrolle: 4 Min. nur Wiederholungen -> gedämpft
                page.evaluate(f"() => {{ window.vhSecAgeShift('log', '{lg}', 240000); window.vhSecAgeShift('log', '{OP}', 240000); }}")
                _data(page, "operator.activity", {"lines": lines[-15:], "op": OP})
                lines += [f"11:24:00 relay: Helfer {lg}: Schritt 9", "11:24:00 Bash: Lauf 9"]
                _data(page, "operator.activity", {"lines": lines[-15:], "op": OP})
                settle(lambda: (lambda n: n.index("Logger") > n.index("Docs"))(names()))
                n6, lo, cc = names(), by("Logger") or {}, by("Claude Code") or {}
                ck(f"{tag} activity ctrl fades", lo.get("old") and cc.get("old") and n6.index("Logger") > n6.index("Docs")
                   and n6.index("Logger") > n6.index("Trello") and n6.index("Claude Code") > n6.index("Trello")
                   and lo.get("st") == "ready" and cc.get("st") == "ready",
                   json.dumps(secs(), ensure_ascii=False))
                shot("4-act-ctrl")
                page.evaluate(f"() => {{ window.vhSecAgeShift('board', '{H}Docs', 61 * 60000); window.vhSecAgeShift('board', '{H}Build', 61 * 60000); }}")
                page.wait_for_timeout(400)
                n4 = names()
                ck(f"{tag} hide idle only", "Docs" not in n4 and "Build" in n4, json.dumps(n4, ensure_ascii=False))
                sx = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
                ck(f"{tag} no h-scroll", sx[0] <= sx[1], str(sx))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                shot("FAIL")
                ck(f"{tag} run", False, f"{e} | console={errors[:3]}")
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    for name, good, detail in rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if rows and all(r[1] for r in rows) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
