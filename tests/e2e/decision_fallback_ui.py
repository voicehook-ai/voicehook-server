"""E2E (headless Chromium, gemockter LiveKit-Raum): Entscheidungen werden für den Inhaber NIE versteckt (live 06.11.2026,
Call keen-solar-vector-TWAA: "ich seh keine einzige Entscheidung auf meinem Entscheidungsboard", 17 offen auf dem Server).

Ursache (#868): Für den Inhaber (Kanban-Paket da) blieb das Panel Entscheidungen immer zu, die Karten standen nur im
Kanban-Abschnitt; war das Kanban zu (Reload mit bekannten Fragen: kein Auto-Öffnen) bzw. unsichtbar (Kachel verdeckt,
minimiert), sah der Inhaber keine einzige Entscheidung. Regel jetzt: Das Board steht nur dann im Kanban, wenn der
Abschnitt sichtbar ist; sonst gilt das bisherige Panel wie für Gäste.

1280 x 800 dunkel, je Fall 5 offene Fragen, der Seite schon bekannt (sessionStorage wie nach einem Reload: kein Auto-Öffnen):
  reload    Panel Entscheidungen gemerkt offen, Kanban zu, Kanban-Paket da -> 5 sichtbar (altes Panel)
  slow      Kanban-Paket kommt erst 3 s später (bzw. nie) -> vorher und nachher 5 sichtbar
  empty     Kanban-Paket ohne Karten -> 5 sichtbar
  hidden    Kanban offen, aber unsichtbar (Kachel verdeckt) bzw. minimiert, Knopf Entscheidungen -> 5 sichtbar
  positive  Kanban sichtbar, Knopf Entscheidungen -> 5 im Kanban-Abschnitt, altes Panel zu (nichts doppelt)
  errors    0 Page-/Console-Errors (404 der Attrappe ignoriert)
Sichtbar = Behälter (#vh-opp-dec bzw. #vh-kb-dech) gerendert, nicht visibility:hidden, im Bild, Karte mit Höhe.
Lauf: cd tests/e2e && uv run -q --with playwright python decision_fallback_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from kanban_decisions_ui import _kcards  # noqa: E402
from kanban_panel_ui import STATES, _kb  # noqa: E402
from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402

VIS = """() => {
  const seen = (e) => { if (!e || e.hidden || !e.getClientRects().length) return false;
    const cs = getComputedStyle(e); if (cs.visibility === 'hidden' || cs.display === 'none') return false;
    const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth; };
  const box = (sel) => { const c = document.querySelector(sel); if (!seen(c)) return { vis: false, n: 0 };
    return { vis: true, n: [...c.querySelectorAll('.vh-dec-it:not(.done)')].filter(e => e.getBoundingClientRect().height > 0
      && getComputedStyle(e).visibility !== 'hidden').length }; };
  const bn = document.querySelector('#btn-vh-dec .vh-dec-n');
  return { pan: box('#vh-opp-dec'), kb: box('#vh-kb-dech'), btnN: bn && !bn.hidden ? bn.textContent : '',
    kbHas: !!(window.vhKbHas && window.vhKbHas()) }; }"""


def _items(now: float) -> list[dict]:
    base = {"op": OP, "agent": "Claude Code", "options": [], "state": "open", "created": now - 900}
    return [{**base, "id": f"o{i}", "n": i, "q": f"Offene Frage {i}?"} for i in range(1, 6)]


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:900]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for case in ("reload", "slow", "empty", "hidden", "minimized", "positive"):
            opp = {"dec": True, "kanban": False} if case in ("reload", "slow", "empty") else {"dec": False, "kanban": True}
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-fb')) { sessionStorage.setItem('vhx-fb', '1'); localStorage.clear();"
                                f" localStorage.setItem('vh-opp-v1', {json.dumps(json.dumps(opp))}); }}"
                                " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark');"
                                # Reload: die Fragen kennt die Seite schon (vhDecFresh), also kein Auto-Öffnen
                                " sessionStorage.setItem('vh-dec-seen:' + location.pathname, JSON.stringify(['o1','o2','o3','o4','o5'])); } catch (_) {}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
            page.on("pageerror", lambda e, errors=errors: errors.append("pageerror " + str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

            def shot(name, page=page, case=case):
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"fallback-{case}-{name}.png"))
            try:
                _start_call(page, base)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                page.mouse.move(2, 2)
                now = time.time()
                if case in ("reload", "hidden", "minimized", "positive"):
                    _kb(page, {"op": "reset", "cards": _kcards(now), "states": STATES})
                elif case == "empty":
                    _kb(page, {"op": "reset", "cards": [], "states": STATES})
                page.wait_for_timeout(300)
                for it in _items(now):
                    _dec(page, it)
                page.wait_for_timeout(1300)
                v = page.evaluate(VIS)
                shot("1")
                total = v["pan"]["n"] + v["kb"]["n"]
                if case in ("reload", "empty"):
                    ck(f"{case}: 5 offene sichtbar, nichts doppelt", total == 5 and not (v["pan"]["vis"] and v["kb"]["vis"]) and v["kbHas"], json.dumps(v))
                elif case == "slow":
                    ck("slow: vor dem Kanban-Paket 5 sichtbar", total == 5 and not v["kbHas"], json.dumps(v))
                    page.wait_for_timeout(2000)
                    _kb(page, {"op": "reset", "cards": _kcards(time.time()), "states": STATES})
                    page.wait_for_timeout(1300)
                    v = page.evaluate(VIS)
                    shot("2")
                    ck("slow: nach dem Kanban-Paket weiter 5 sichtbar", v["pan"]["n"] + v["kb"]["n"] == 5 and v["kbHas"], json.dumps(v))
                elif case in ("hidden", "minimized"):
                    if case == "hidden":   # Kachel verdeckt das Kanban (tiles.js), Panel bleibt "offen"
                        page.evaluate("() => { document.documentElement.classList.add('vh-tiles'); document.getElementById('vh-opp-kanban').classList.add('vh-tile-hidden'); }")
                    else:
                        page.evaluate("() => window.vhPanSet('kanban', 'min')")
                    page.wait_for_timeout(400)
                    page.locator("#btn-vh-dec").click()
                    page.wait_for_timeout(1300)
                    if case == "minimized":   # Knopf holt das minimierte Kanban zurück: dann im Abschnitt; sonst Panel
                        page.wait_for_timeout(100)
                    v = page.evaluate(VIS)
                    shot("2")
                    ck(f"{case}: Knopf Entscheidungen -> 5 sichtbar, nichts doppelt", v["pan"]["n"] + v["kb"]["n"] == 5
                       and not (v["pan"]["vis"] and v["kb"]["vis"]), json.dumps(v))
                else:
                    page.locator("#btn-vh-dec").click()
                    page.wait_for_timeout(1300)
                    v = page.evaluate(VIS)
                    shot("2")
                    ck("positive: Kanban sichtbar -> 5 im Abschnitt, altes Panel zu", v["kb"]["n"] == 5 and not v["pan"]["vis"], json.dumps(v))
                    page.evaluate("() => window.vhOppSet('kanban', false)")
                    page.wait_for_timeout(1300)
                    v = page.evaluate(VIS)
                    ck("positive: Kanban vom Nutzer geschlossen -> kein zweites Fenster, Zahl am Knopf", not v["pan"]["vis"] and not v["kb"]["vis"]
                       and v["btnN"] == "5", json.dumps(v))
                errs = [e for e in errors if "favicon" not in e]
                ck(f"{case}: 0 Page-/Console-Errors", not errs, json.dumps(errs))
            except Exception as e:  # noqa: BLE001
                ck(f"{case} Ablauf", False, f"{type(e).__name__}: {e} | {errors[:3]}")
                shot("error")
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    bad = [r for r in rows if not r[1]]
    for name, ok, detail in rows:
        print(("OK   " if ok else "FAIL ") + name + ("" if ok else "  " + detail))
    print(f"\n{len(rows) - len(bad)}/{len(rows)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
