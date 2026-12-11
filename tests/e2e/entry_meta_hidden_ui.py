"""E2E (headless Chromium, gemockter LiveKit-Raum wie board_idle_sort_ui.py): Kontext und Folgefragen je Eintrag
(CLI voicehook-agent 0.21.4, apps/agent/entrymeta.py) bleiben für den Menschen unsichtbar (Produktentscheidung 20.10.2026).

Die CLI schickt `meta` {context, faq[{q, a}]} an Board-Einträgen (operator.status, auch Helfer-Boards mit sub) und an
Aktivitätszeilen (operator.activity meta[] parallel zu lines). Die Seite rendert davon nichts: Board und Log zeigen nur
doing/offen/erledigt bzw. die Zeilen, nie Kontext, Fragen oder Antworten.

  board      Haupt-Board und Helfer-Board mit meta: Einträge sichtbar, kein Text aus context/faq im DOM-Text
  log        Activity mit meta: Zeile sichtbar, kein Text aus context/faq
  ctrl       Positivkontrolle: derselbe Satz als normaler Board-Eintrag erscheint (der Suchtest kann anschlagen)
Je 1280 x 800 dunkel und hell, 390 x 844 und 320 x 640 (html.vh-phone): 0 Console-Errors, kein horizontaler
Scroll, Screenshot.
Lauf: python tests/e2e/entry_meta_hidden_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data  # noqa: E402

H = "laptop-01: "
SECRET = ["Geheimer Hintergrund Nordlicht", "Wann ist Nordlicht fertig", "In Arbeit bei Konrad, Ergebnis ca. 10 Min",
          "Kontext der Zeile Polarstern", "Frage zur Zeile Polarstern", "Helfer-Kontext Sternbild"]
FAQ = [{"q": SECRET[1] + "?", "a": SECRET[2]}, {"q": "Risiko Nordlicht?", "a": "Gering Nordlicht"},
       {"q": "Wer reviewt Nordlicht?", "a": "Inhaber Nordlicht"}]
TEXT = "() => document.body.innerText"


def _scene(page) -> None:
    _start_call(page, page.vh_base)
    page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
    _data(page, "operator.alive", {"alive": True, "idle_s": 1})
    _data(page, "operator.status", {"doing": "Baut den Login", "open": ["Review abwarten"], "done": ["Tests gruen"],
                                    "meta": {"doing": {"context": SECRET[0], "faq": FAQ},
                                             "open": [{"context": SECRET[0] + " offen", "faq": FAQ[:1]}],
                                             "done": [{"faq": FAQ[1:]}]}})
    _data(page, "operator.status", {"sub": H + "Ring", "doing": "Prueft den Ring", "open": [], "done": [],
                                    "state": "arbeitet", "meta": {"doing": {"context": SECRET[5], "faq": FAQ}}})
    _data(page, "operator.activity", {"lines": ["10:00:01 Edit: Login-Formular umgebaut", "10:00:05 Bash: Tests laufen"],
                                      "meta": [{}, {"context": SECRET[3], "faq": [{"q": SECRET[4] + "?", "a": "bald"}]}]})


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

            def shot(name, page=page, tag=tag):
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"entrymeta-{tag}-{name}.png"))

            def leaks(page=page) -> list[str]:
                html = page.evaluate("() => document.body.innerText + ' ' + [...document.querySelectorAll('[title],[aria-label]')]"
                                     ".map(e => (e.title || '') + ' ' + (e.getAttribute('aria-label') || '')).join(' ')")
                return [s for s in SECRET if s in html]
            try:
                _scene(page)
                page.wait_for_timeout(600)
                page.evaluate("() => window.vhOppSet('board', true)")
                if not phone:
                    page.mouse.move(2, 2)
                page.wait_for_timeout(1200)
                txt = page.evaluate(TEXT)
                ck(f"{tag} board items visible", all(s in txt for s in ("Baut den Login", "Review abwarten", "Prueft den Ring")),
                   txt[:300])
                ck(f"{tag} board hides context/faq", not leaks(), json.dumps(leaks(), ensure_ascii=False))
                shot("1-board")
                page.evaluate("() => window.vhOppSet('log', true)")
                page.wait_for_timeout(1200)
                txt = page.evaluate(TEXT)
                ck(f"{tag} log line visible", "Tests laufen" in txt, txt[:300])
                ck(f"{tag} log hides context/faq", not leaks(), json.dumps(leaks(), ensure_ascii=False))
                shot("2-log")
                # Positivkontrolle: derselbe Text als sichtbarer Eintrag schlägt im Suchtest an
                page.evaluate("() => window.vhOppSet('board', true)")
                _data(page, "operator.status", {"doing": SECRET[0], "open": [], "done": []})
                page.wait_for_timeout(1200)
                ck(f"{tag} ctrl search detects", SECRET[0] in leaks(), json.dumps(leaks(), ensure_ascii=False))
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
