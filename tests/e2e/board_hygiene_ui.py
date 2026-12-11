"""E2E (headless Chromium, gemockter LiveKit-Raum wie decision_undo_ui.py): Board-Hygiene (Produktentscheidung 26.10.2026,
"das Board ist voll mit altem Zeug"), nur Anzeige, keine Server-Daten werden gelöscht.

Bei 1280 und 390 Breite:
  done     6 erledigte Einträge eines Agenten: 3 sichtbar (die letzten), Link "ältere anzeigen" klappt den Rest auf
  doing    altes doing (Stand 10 Min. alt, kein Zustand arbeitet): ausgegraut + Hinweis "älter"; frisches nicht
  answered beantwortete Karte nicht in der Hauptliste, Block "Beantwortet (2)" zugeklappt, aufklappbar
  orphan   veraltete Karte (Server: orphan) markiert "veraltet", X blendet sie lokal aus, nach Reload weiter weg
Je Lauf 0 Console-Errors. Lauf: flock /tmp/vh-browser.lock python tests/e2e/board_hygiene_ui.py [shot_dir]
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402

SEC = f"#vh-opp-board .vh-opp-sec[data-op='{OP}']"
IT = "#vh-opp-dec .vh-dec-it[data-id='{}']"


def _feed(page) -> None:
    page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
    _data(page, "operator.alive", {"alive": True, "idle_s": 1})
    # Wiederholung vom Worker (replay): Stand liegt 10 Min. zurück, kein Zustand -> weder arbeitend noch wartend
    _data(page, "operator.status", {"op": OP, "replay": True, "age_s": 600, "chg_age_s": 600, "doing": "Alter Auftrag von gestern",
                                    "open": ["Offen A"], "done": [f"Erledigt {i}" for i in range(1, 7)]}, sender="agent-AJ_test1")
    now = time.time()
    base = {"op": OP, "agent": "Claude Code", "options": [], "state": "open"}
    # offene Fragen gehören einem Helfer: der Agent selbst wartet auf nichts, sein doing darf also als alt gelten
    hp = {**base, "sender": "laptop-01: Docs"}
    _dec(page, {**hp, "id": "a1", "n": 1, "q": "Frische Frage?", "created": now - 60})
    _dec(page, {**base, "id": "a2", "n": 2, "q": "Schon beantwortet?", "state": "decided", "verdict": "yes", "by": "Inhaber",
                "by_id": "host-x", "at": now - 30, "locked": True, "created": now - 120})
    _dec(page, {**hp, "id": "a3", "n": 3, "q": "Alte Frage ohne Anleger?", "orphan": True, "created": now - 4000})


def _open(page, *keys: str) -> None:
    """Panels öffnen; am Handy ist nur ein Tab offen (Sheet), dort schaltet das zweite Argument um."""
    for k in ("board", "log", "dec"):
        page.evaluate(f"() => window.vhOppSet('{k}', {'true' if k in keys else 'false'})")
    page.mouse.move(2, 2)
    page.wait_for_timeout(900)


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h in ((1280, 900), (390, 844)):
            tag = str(w)
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-du')) { sessionStorage.setItem('vhx-du', '1'); localStorage.clear(); }"
                                " localStorage.setItem('vh-mode-v1', 'speech'); } catch (_) {}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text + " " + str(m.location.get("url"))) if m.type == "error" and "/api/funnel/event" not in str(m.location.get("url")) else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            try:
                _start_call(page, base)
                _feed(page)
                phone = w < 600
                _open(page, "board") if phone else _open(page, "board", "log", "dec")
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"board-hygiene-{tag}-board.png"))

                # 1 done: nur die letzten 3
                vis = page.evaluate("""(s) => [...document.querySelectorAll(s + ' li.done')].filter(e => e.offsetParent).map(e => e.textContent)""", SEC)
                ck(f"{tag} done: 3 sichtbar", len(vis) == 3 and "Erledigt 6" in vis[-1] and "Erledigt 1" not in " ".join(vis), str(vis))
                more = page.locator(SEC + " .vh-opp-more")
                ck(f"{tag} done: Link 'ältere anzeigen'", more.count() == 1, str(more.count()))
                if more.count():
                    more.click()
                    page.wait_for_timeout(200)
                    n = page.evaluate("(s) => [...document.querySelectorAll(s + ' li.done')].filter(e => e.offsetParent).length", SEC)
                    ck(f"{tag} done: aufgeklappt alle 6", n == 6, str(n))

                # 2 doing: ausgegraut + Hinweis
                d = page.evaluate("""(s) => { const e = document.querySelector(s + ' .vh-opp-doing');
                  return e ? { cls: e.className, hint: (document.querySelector(s + ' .vh-opp-old') || {}).textContent || null } : null; }""", SEC)
                ck(f"{tag} doing: ausgegraut + 'älter'", bool(d) and "old" in d["cls"].split() and d["hint"] == "älter", str(d))

                _open(page, "dec") if phone else None
                # 3 beantwortet: nicht in der Hauptliste, Block zu mit Zähler
                inmain = page.evaluate("() => !!document.querySelector(\"#vh-opp-dec .vh-dec-it[data-id='a2']\")")
                # beantwortet während der Zeiger im Panel steht: verschwindet trotzdem sofort aus der Hauptliste
                page.mouse.move(*page.evaluate("() => { const r = document.querySelector(\"#vh-opp-dec .vh-dec-it[data-id='a1']\").getBoundingClientRect(); return [r.left + 10, r.top + 6]; }"))
                page.wait_for_timeout(300)
                _dec(page, {"op": OP, "agent": "Claude Code", "options": [], "id": "a1", "n": 1, "q": "Frische Frage?", "state": "decided",
                            "verdict": "no", "by": "Inhaber", "by_id": "host-x", "at": time.time(), "locked": True, "created": time.time() - 60})
                page.wait_for_timeout(600)
                held_in = page.locator(IT.format("a1")).count()
                ck(f"{tag} answered: auch bei Zeiger im Panel sofort weg", held_in == 0, str(held_in))
                page.mouse.move(2, 2)
                page.wait_for_timeout(300)
                hd = page.locator("#vh-opp-dec .vh-dec-done-hd")
                ck(f"{tag} answered: zugeklappt mit Zähler, nicht sichtbar",
                   not inmain and hd.count() == 1 and "Beantwortet (2)" in (hd.text_content() or "") and hd.get_attribute("aria-expanded") == "false",
                   f"inmain={inmain} hd={hd.count()}")
                hd.click()
                page.wait_for_timeout(200)
                ck(f"{tag} answered: aufklappbar", page.locator(IT.format("a2")).count() == 1)

                # 4 veraltet: markiert, X blendet aus, bleibt nach Reload weg
                mark = page.evaluate("""() => { const b = document.querySelector("#vh-opp-dec .vh-dec-it[data-id='a3']");
                  return b ? { stale: !!b.querySelector('.vh-dec-stale'), x: !!b.querySelector('.vh-dec-x'), txt: (b.querySelector('.vh-dec-stale') || {}).textContent } : null; }""")
                ck(f"{tag} orphan: markiert 'veraltet' + X", bool(mark) and mark["stale"] and mark["x"] and mark["txt"] == "veraltet", str(mark))
                if mark and mark["x"]:
                    page.click(IT.format("a3") + " .vh-dec-x")
                    page.wait_for_timeout(300)
                    ck(f"{tag} orphan: per X weg", page.locator(IT.format("a3")).count() == 0)
                    ck(f"{tag} orphan: Rest bleibt", page.locator(IT.format("a2")).count() == 1)
                    page.reload()
                    page.wait_for_selector("#vh-join-gate", timeout=15000)
                    _start_call(page, base)
                    _feed(page)
                    _open(page, "dec") if phone else _open(page, "board", "log", "dec")
                    ck(f"{tag} orphan: nach Reload weiter weg", page.locator(IT.format("a3")).count() == 0 and page.locator(IT.format("a1")).count() == 1)
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"board-hygiene-{tag}-nachher.png"))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"board-hygiene-{tag}-FAIL.png"))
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
