"""E2E (headless Chromium, gemockter LiveKit-Raum wie panel_stale_ui.py): Zustand je Session im Statusboard
(Produktentscheidung 19.10.2026, wait_state Trello XXXXXXXX 10.11.2026): Pill neben dem Namen, nur im Statusboard.

1280 x 800, dunkel und hell:
  derived   Absender mit offener Entscheidung: "wartet auf dich" (Wartefarbe --vh-pan-acc); ohne Frage, Stand jünger
            als 3 Min.: "arbeitet"; älter: "bereit" (nie mehr "Leerlauf"/"wartet" aus bloßem Leerlauf)
  field     Feld `state`: problem -> "Problem" (--vh-pan-stale), arbeitet schlägt die Frage (ohne wait_state)
  old wait  alte CLI, state "wartet" ohne wait_state und ohne offene Entscheidung -> "bereit" (kein falsches Warten)
  ws        wait_state waiting (ohne bekannte Frage, z. B. PermissionRequest) -> "wartet auf dich" in Wartefarbe, kein Knopf;
            ready -> "bereit" gedämpft, auch bei offener Entscheidung (Feld entscheidet allein); listening -> "hört zu"
            neutral ohne Puls; wait_state im Activity-Paket des Agenten wirkt genauso; Chip-Tooltip folgt
  jump      Klick auf "wartet auf dich" mit offener Frage öffnet Entscheidungen, Fokus in die erste offene Frage
  scope     keine Pill in Aktivität und Entscheidungen; 0 Console-Errors
Screenshots: wait-<theme>-<fall>.png
Lauf: python tests/e2e/board_state_pill_ui.py [shot_dir]  (Exit 0 = grün; Browser nur unter flock /tmp/vh-browser.lock)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import _data  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

PILLS = """() => Object.fromEntries([...document.querySelectorAll('#vh-opp-board .vh-opp-sec')].map(s => [
  ((s.querySelector('.vh-opp-nm') || {}).textContent || '').replace(/^[▾▸]/, ''),
  (() => { const p = s.querySelector('.vh-opp-who > .vh-st-pill'); return p ? p.dataset.st + '|' + p.tagName + '|' + p.lastChild.textContent
    + '|' + getComputedStyle(p).color + '|' + getComputedStyle(p).borderColor + '|' + getComputedStyle(p).opacity : null; })()]))"""
COLOR = """(v) => { const t = document.createElement('i'); t.style.color = 'var(' + v + ')'; document.getElementById('vh-opp-board').appendChild(t);
  const c = getComputedStyle(t).color; t.remove(); return c; }"""
H = "laptop-01: "


def _p(pills: dict, name: str) -> list[str]:
    return (pills.get(name) or "|||||").split("|")


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for theme in ("dark", "light"):
            tag = f"1280-{theme}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800})
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-sp')) {{ sessionStorage.setItem('vhx-sp', '1'); localStorage.clear(); }}"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            page.route("**/api/room/watch-interval*", lambda r: r.fulfill(json={"owner": True, "interval_min": None}))
            page.route("**/api/room/watch-sessions*", lambda r: r.fulfill(json={"owner": True, "machines": []}))
            page.route("**/api/voices*", lambda r: r.fulfill(json={"voices": []}))
            page.on("response", lambda r, errors=errors: errors.append("404 " + r.url) if r.status == 404 else None)

            def shot(name: str, page=page, theme=theme) -> None:
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"wait-{theme}-{name}.png"))
            try:
                _setup(page, base)
                _data(page, "operator.status", {"sub": H + "Board-Test", "doing": "Testet", "open": [], "done": []})
                for k in ("board", "log", "dec"):
                    page.evaluate(f"() => window.vhOppSet('{k}', true)")
                page.mouse.move(200, 30)
                page.wait_for_timeout(1300)
                acc, stale, fg = (page.evaluate(COLOR, v) for v in ("--vh-pan-acc", "--vh-pan-stale", "--vh-btn-fg"))
                p0 = page.evaluate(PILLS)
                cc, se, bt = _p(p0, "Claude Code"), _p(p0, "Produkt Review"), _p(p0, "Board-Test")
                ck(f"{tag} derived", cc[0] == "you" and cc[1] == "BUTTON" and cc[2] == "wartet auf dich" and cc[3] == acc
                   and se[0] == "you" and bt[0] == "work" and "arbeitet" in bt[2], json.dumps([p0, acc], ensure_ascii=False))
                page.evaluate(f"() => window.vhSecAgeShift('board', '{H}Board-Test', 4 * 60000)")
                page.wait_for_timeout(300)
                p1 = _p(page.evaluate(PILLS), "Board-Test")
                ck(f"{tag} ready after 3 min (no field)", p1[0] == "ready" and p1[2] == "bereit", json.dumps(p1, ensure_ascii=False))
                _data(page, "operator.status", {"sub": H + "Board-Test", "doing": "Build rot", "open": [], "done": [], "state": "problem"})
                _data(page, "operator.status", {"doing": "Koordiniert", "open": [], "done": [], "state": "arbeitet"})
                page.wait_for_timeout(6200)
                p2 = page.evaluate(PILLS)
                ck(f"{tag} field wins", _p(p2, "Board-Test")[0] == "err" and _p(p2, "Board-Test")[3] == stale
                   and _p(p2, "Claude Code")[0] == "work", json.dumps([p2, stale], ensure_ascii=False))
                # alte CLI: "wartet" ohne wait_state und ohne offene Entscheidung -> bereit
                _data(page, "operator.status", {"sub": H + "Trello", "doing": "Pollt Karten", "open": [], "done": [], "state": "wartet"})
                _data(page, "operator.status", {"sub": H + "Frager", "doing": "Wartet am Prompt", "open": [], "done": [], "state": "frage"})
                page.wait_for_timeout(6200)
                p3 = page.evaluate(PILLS)
                tr, fr = _p(p3, "Trello"), _p(p3, "Frager")
                ck(f"{tag} old cli no field = bereit", tr[0] == "ready" and tr[2] == "bereit" and tr[3] == fg and fr[0] == "ready",
                   json.dumps([p3, fg], ensure_ascii=False))
                shot("ohne-feld-bereit")
                # wait_state: allein entscheidend
                _data(page, "operator.status", {"sub": H + "Trello", "doing": "Pollt Karten", "open": [], "done": [], "state": "wartet",
                                                "wait_state": "listening"})
                _data(page, "operator.status", {"sub": H + "Frager", "doing": "Wartet am Prompt", "open": [], "done": [], "state": "frage",
                                                "wait_state": "waiting"})
                _data(page, "operator.status", {"sub": H + "Produkt Review", "doing": "PR 458", "open": [], "done": [], "wait_state": "ready"})
                page.wait_for_timeout(6200)
                p4 = page.evaluate(PILLS)
                tr, fr, se = _p(p4, "Trello"), _p(p4, "Frager"), _p(p4, "Produkt Review")
                anim = page.evaluate("() => { const i = document.querySelector('#vh-opp-board .vh-st-pill[data-st=\"listen\"] i'); return i ? getComputedStyle(i).animationName : null; }")
                ck(f"{tag} ws listening", tr[0] == "listen" and tr[2] == "hört zu" and tr[3] == fg and anim == "none" and float(tr[5]) > 0.8,
                   json.dumps([tr, anim], ensure_ascii=False))
                ck(f"{tag} ws waiting", fr[0] == "you" and fr[1] == "SPAN" and fr[2] == "wartet auf dich" and fr[3] == acc and fr[4] == acc,
                   json.dumps([fr, acc], ensure_ascii=False))
                ck(f"{tag} ws ready beats open decision", se[0] == "ready" and se[2] == "bereit" and float(se[5]) < 0.7,
                   json.dumps(se, ensure_ascii=False))
                shot("drei-zustaende")
                # wait_state im Activity-Paket des Agenten (Hauptsession, state arbeitet bleibt ohne waiting)
                _data(page, "operator.status", {"doing": "Koordiniert", "open": [], "done": [], "state": "leerlauf"})
                _data(page, "operator.activity", {"lines": ["10:01:00 Bash: listen"], "op": "agent-AJ_test1", "wait_state": "listening"})
                page.wait_for_timeout(6200)
                cc = _p(page.evaluate(PILLS), "Claude Code")
                ck(f"{tag} ws via activity (beats open decision)", cc[0] == "listen" and cc[2] == "hört zu", json.dumps(cc, ensure_ascii=False))
                scope = page.evaluate("() => document.querySelectorAll('#vh-opp-log .vh-st-pill, #vh-opp-dec .vh-st-pill').length")
                ck(f"{tag} only in status board", scope == 0, str(scope))
                # Sprung: Ring-Lab hat eine offene Frage (d5), kein wait_state -> Knopf
                page.evaluate("() => window.vhPanSet('dec', 'min')")
                page.wait_for_timeout(300)
                page.click(f"#vh-opp-board .vh-opp-sec[data-helper='{H}Ring-Lab'] .vh-st-pill")
                page.wait_for_timeout(500)
                j = page.evaluate("""() => { const a = document.activeElement, it = a && a.closest('.vh-dec-it');
                  return [window.vhPanMode('dec'), !document.getElementById('vh-opp-dec').hidden, it ? it.dataset.id : null]; }""")
                ck(f"{tag} jump to question", j == ["bottom", True, "d5"], json.dumps(j))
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
