"""E2E (headless Chromium, gemockter LiveKit-Raum wie kanban_panel_ui.py): Delta steuert das Kanban-Fenster
(delta.ui v2 window kanban, uicmd.py; Produktentscheidung 06.11.2026: "Delta muss die Oberfläche steuern können") und eine
Kanban-Karte öffnet sich per Klick groß ("angeklickt, sodass es gemaxed wird").

1280 x 800 dunkel:
  guest   ohne delta.kanban (Gastseite): window kanban large -> kein Panel, nichts groß, keine Großansicht
  owner   nach dem reset vom Worker: window kanban large -> Panel offen und groß; close -> zu; open -> offen
  card    window kanban max card 17 -> Großansicht (#vh-lb) mit Karte 17, Wortlaut und Verlauf offen; Esc -> zu,
          Kanban bleibt offen; unbekannte Karte -> keine Großansicht
  click   Klick auf Karte 24 -> Großansicht; Klick auf einen Aufklapp-Knopf öffnet sie nicht; Änderung der Karte
          (upsert) zeichnet die offene Großansicht nach; Esc -> zu
  layout  0 Page-/Console-Errors
Lauf: cd tests/e2e && uv run -q --with playwright python kanban_ui_control_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from kanban_panel_ui import STATES, WORKER, _cards, _kb  # noqa: E402
from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import _data  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

ST = """() => { const p = document.getElementById('vh-opp-kanban'), lb = document.getElementById('vh-lb');
  const vis = (e) => !!e && !e.hidden && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().width > 0;
  const full = lb && lb.querySelector('.vh-kb-full');
  return { pan: vis(p), max: !!p && p.classList.contains('vh-pan-max'), bodyMax: document.body.classList.contains('vh-pan-max'),
    lb: vis(lb), lbNr: full ? full.dataset.nr : null, lbT: lb ? (lb.querySelector('.vh-lb-t') || {}).textContent : '', lbTxt: full ? (full.querySelector('.vh-kb-t') || {}).textContent : '',
    icon: lb ? getComputedStyle(lb.querySelector('.vh-lb-k')).display : '',
    quote: full ? !!full.querySelector('.vh-kb-src .vh-kb-qt') : false, hist: full ? full.querySelectorAll('.vh-kb-hist li').length : 0,
    tg: full ? full.querySelectorAll('.vh-kb-tg').length : -1, nav: lb ? [...lb.querySelectorAll('.vh-lb-nav')].some(b => !b.hidden) : false }; }"""


def _ui(page, obj: dict) -> None:
    _data(page, "delta.ui", {"v": 2, "cmd": "window", "win": "kanban", **obj, "via": "voice"}, sender=WORKER)
    page.wait_for_timeout(500)


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800})
        ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-kbui')) { sessionStorage.setItem('vhx-kbui', '1'); localStorage.clear(); }"
                            " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark'); } catch (_) {}")
        page = ctx.new_page()
        errors: list[str] = []
        # Mock-Server kennt nicht jede /api/-Route (watch-interval, voices): deren 404 ist kein Seitenfehler
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
        page.on("pageerror", lambda e: errors.append("pageerror " + str(e)))
        _route(page)
        page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

        def shot(name: str) -> None:
            if shot_dir:
                page.screenshot(path=str(Path(shot_dir) / f"kbui-{name}.png"))
        try:
            _setup(page, base)
            page.evaluate("() => { window.vhPanUnmax(); ['dec', 'board', 'log'].forEach(k => window.vhOppSet(k, false)); }")
            page.mouse.move(2, 2)
            page.wait_for_timeout(600)
            # guest: Gastseite ohne delta.kanban
            s0 = page.evaluate(ST)
            _ui(page, {"state": "large"})
            _ui(page, {"state": "max", "card": 17})
            s1 = page.evaluate(ST)
            ck("guest: kein Kanban, nichts groß, keine Großansicht", not s1["pan"] and not s1["lb"] and s1["bodyMax"] == s0["bodyMax"],
               json.dumps([s0, s1]))
            shot("1-guest")
            # owner
            now = time.time()
            _kb(page, {"op": "reset", "cards": _cards(now), "states": STATES})
            page.wait_for_timeout(900)
            ck("owner: reset öffnet nichts von selbst", not page.evaluate(ST)["pan"], "")
            _ui(page, {"state": "large"})
            s = page.evaluate(ST)
            ck("owner: window kanban large -> offen und groß", s["pan"] and s["max"] and s["bodyMax"] and not s["lb"], json.dumps(s))
            shot("2-large")
            _ui(page, {"state": "close"})
            ck("owner: window kanban close -> zu", not page.evaluate(ST)["pan"], "")
            _ui(page, {"state": "open"})
            ck("owner: window kanban open -> offen", page.evaluate(ST)["pan"], "")
            # card: Delta öffnet Karte 17 groß
            _ui(page, {"state": "max", "card": 17})
            s = page.evaluate(ST)
            ck("card: max card 17 -> Großansicht mit Karte 17, alles offen", s["lb"] and s["lbNr"] == "17" and s["quote"] and s["hist"] == 4
               and s["tg"] == 0 and not s["nav"] and s["lbT"] == "Karte #17" and s["icon"] == "none", json.dumps(s))
            shot("3-card17")
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            s = page.evaluate(ST)
            ck("card: Esc schließt die Großansicht, Kanban bleibt offen", not s["lb"] and s["pan"], json.dumps(s))
            _ui(page, {"state": "max", "card": 999})
            ck("card: unbekannte Karte -> keine Großansicht", not page.evaluate(ST)["lb"], "")
            # click: Karte anklicken
            page.locator("#vh-opp-kanban .vh-kb-card[data-nr='17'] .vh-kb-tg[data-kbf='17:h']").click()
            page.wait_for_timeout(300)
            ck("click: Aufklapp-Knopf öffnet keine Großansicht", not page.evaluate(ST)["lb"], "")
            page.locator("#vh-opp-kanban .vh-kb-card[data-nr='24'] .vh-kb-t").click()
            page.wait_for_timeout(300)
            s = page.evaluate(ST)
            ck("click: Klick auf Karte 24 -> Großansicht", s["lb"] and s["lbNr"] == "24" and s["quote"], json.dumps(s))
            cd = [c for c in _cards(now) if c["nr"] == 24][0]
            _kb(page, {"op": "upsert", "card": {**cd, "title": "Neuer Titel für Karte 24.", "version": 2}})
            page.wait_for_timeout(300)
            s = page.evaluate(ST)
            ck("click: Änderung der Karte erscheint in der offenen Großansicht", s["lb"] and "Neuer Titel" in s["lbTxt"], json.dumps(s))
            shot("4-click24")
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            s = page.evaluate(ST)
            ck("click: Esc schließt, Kanban bleibt offen", not s["lb"] and s["pan"], json.dumps(s))
            errs = [e for e in errors if "favicon" not in e]
            ck("layout: 0 Page-/Console-Errors", not errs, json.dumps(errs))
        except Exception as e:  # noqa: BLE001
            ck("Ablauf", False, f"{type(e).__name__}: {e}")
            shot("error")
        ctx.close()
        browser.close()
    srv.shutdown()
    bad = [r for r in rows if not r[1]]
    for name, ok, detail in rows:
        print(("OK   " if ok else "FAIL ") + name + ("" if ok else "  " + detail))
    print(f"\n{len(rows) - len(bad)}/{len(rows)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
