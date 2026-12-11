"""E2E (headless Chromium, gemockter Raum wie kanban_panel_ui.py): Kanban-Panel, Trackpad/Wheel scrollt IMMER das Board.

Ursache (Produktentscheidung 28.10.2026): .vh-kb-list hatte overscroll-behavior: contain. Ein waagerechter Wheel-/Touch-Zug
über einer Karte (= innerhalb einer Spaltenliste) kann die Liste nicht scrollen, wurde wegen contain aber auch nicht
ans Board weitergereicht; nur über dem Spaltenkopf (kein Scroller) scrollte das Board.

  desk   1280: wheel deltaX / shift+wheel (deltaY) über einer Karte und über dem Spaltenkopf: Board scrollLeft wächst,
         Karte bleibt in ihrer Spalte (Positivkontrolle: senkrechtes Wheel scrollt weiter die Liste, nicht das Board)
  phone  390 Touch: waagerechter Wisch auf einer Karte scrollt das Board; Karte bleibt in ihrer Spalte
  layout keine waagerechte Seiten-Scrollleiste, 0 Console-Errors
Hinweis: Karten werden in diesem Panel nicht gezogen (kein Drag-Code in kanban.js); der Test prüft, dass kein
Drag/Verschieben durch Wheel/Wisch entsteht (Spalte der Karte unverändert).
Lauf: flock /tmp/vh-browser.lock python tests/e2e/kanban_wheel_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from kanban_panel_ui import STATES, _cards, _kb  # noqa: E402
from operator_alive_ui import _route, _serve  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

COLOF = """(nr) => { const c = document.querySelector('#vh-opp-kanban .vh-kb-card[data-nr="' + nr + '"]');
  return c ? c.closest('.vh-kb-col').dataset.col : null; }"""
SX = "() => document.querySelector('#vh-opp-kanban .vh-kb').scrollLeft"
RESET_SX = "() => { document.querySelector('#vh-opp-kanban .vh-kb').scrollLeft = 0; }"
LIST_ST = "() => document.querySelector('#vh-opp-kanban .vh-kb-col[data-col=\"beauftragt\"] .vh-kb-list').scrollTop"
RECT = """(sel) => { const e = document.querySelector(sel); e.scrollIntoView({block: 'nearest', inline: 'nearest'});
  const r = e.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + Math.min(r.height / 2, 12) }; }"""


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h in ((1280, 800), (390, 844)):
            touch = w < 500
            tag = str(w)
            vdir = str(Path(shot_dir) / f"video-{tag}") if shot_dir else None
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                      has_touch=touch, is_mobile=touch,
                                      **({"record_video_dir": vdir, "record_video_size": {"width": w, "height": h}} if vdir else {}))
            ctx.add_init_script("try { localStorage.clear(); localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark'); } catch (_) {}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text + " " + (m.location.get("url") or "")) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/voices", lambda r: r.fulfill(json={"voices": []}))   # neue Endpunkte, im gemeinsamen _route noch nicht gemockt
            page.route("**/api/room/watch-interval**", lambda r: r.fulfill(json={"minutes": 5}))
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

            def shot(name, page=page, tag=tag):
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"kanbanwheel-{tag}-{name}.png"))
            try:
                _setup(page, base)
                now = time.time()
                _kb(page, {"op": "reset", "cards": [], "states": STATES})
                for cd in _cards(now):
                    _kb(page, {"op": "upsert", "card": cd})
                page.wait_for_timeout(1300)
                if touch:
                    page.evaluate("() => window.vhmSetOpen(true, 'tr')")
                    page.wait_for_timeout(400)
                    page.locator("#vhm-tab-kanban").tap()
                else:
                    page.locator("#btn-vh-kanban").click()
                    page.mouse.move(2, 2)
                page.wait_for_timeout(900)
                if not touch:
                    # schmaler Slot erzwingt waagerechtes Scrollen (wie Inhabers Mitte-Ansicht mit vielen Spalten)
                    page.evaluate("""() => { document.querySelectorAll('#vh-opp-kanban .vh-kb-col').forEach(c => { c.style.minWidth = '420px'; c.style.flexBasis = '420px'; }); }""")
                    page.wait_for_timeout(200)
                geo = page.evaluate("() => { const r = document.querySelector('#vh-opp-kanban .vh-kb'); return { sw: r.scrollWidth, cw: r.clientWidth }; }")
                ck(f"{tag} setup: Board scrollt waagerecht", geo["sw"] > geo["cw"] + 40, json.dumps(geo))
                card_sel = "#vh-opp-kanban .vh-kb-col[data-col='beauftragt'] .vh-kb-card[data-nr='24']"
                head_sel = "#vh-opp-kanban .vh-kb-col[data-col='beauftragt'] > header"
                col0 = page.evaluate(COLOF, 24)
                shot("1-before")
                if not touch:
                    for label, dx, dy, mods, sel in (
                            ("deltaX über Karte", 240, 0, [], card_sel),
                            ("shift+wheel über Karte", 0, 240, ["Shift"], card_sel),
                            ("deltaX über Spaltenkopf", 240, 0, [], head_sel)):
                        page.evaluate(RESET_SX)
                        p = page.evaluate(RECT, sel)
                        page.mouse.move(p["x"], p["y"])
                        for m in mods:
                            page.keyboard.down(m)
                        page.mouse.wheel(dx, dy)
                        for m in mods:
                            page.keyboard.up(m)
                        page.wait_for_timeout(500)
                        sx = page.evaluate(SX)
                        ck(f"{tag} desk: {label} scrollt das Board", sx > 20, f"scrollLeft={sx}")
                        ck(f"{tag} desk: {label} Karte bleibt in Spalte", page.evaluate(COLOF, 24) == col0 == "beauftragt", "")
                    # Positivkontrolle: senkrechtes Wheel scrollt die Liste, nicht das Board
                    page.evaluate(RESET_SX)
                    p = page.evaluate(RECT, card_sel)
                    page.mouse.move(p["x"], p["y"])
                    page.mouse.wheel(0, 200)
                    page.wait_for_timeout(400)
                    st, sx = page.evaluate(LIST_ST), page.evaluate(SX)
                    ck(f"{tag} desk: senkrechtes Wheel scrollt Liste, nicht Board (Positivkontrolle)", st > 0 and sx == 0, f"top={st} left={sx}")
                    shot("2-after")
                else:
                    cdp = ctx.new_cdp_session(page)
                    p = page.evaluate(RECT, card_sel)
                    page.evaluate(RESET_SX)
                    x, y = p["x"] + 100, p["y"]   # echter Touch-Wisch nach links (synthesizeScrollGesture scrollt hier nicht)
                    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
                    for i in range(1, 16):
                        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x - i * 14, "y": y}]})
                        page.wait_for_timeout(16)
                    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
                    page.wait_for_timeout(600)
                    sx = page.evaluate(SX)
                    ck(f"{tag} phone: Wisch auf Karte scrollt das Board", sx > 20, f"scrollLeft={sx}")
                    ck(f"{tag} phone: Karte bleibt in Spalte", page.evaluate(COLOF, 24) == col0 == "beauftragt", "")
                    shot("2-after")
                doc = page.evaluate("() => document.documentElement.scrollWidth - innerWidth")
                ck(f"{tag} layout: keine waagerechte Seiten-Scrollleiste", doc <= 0, str(doc))
                errs = [e for e in errors if "favicon" not in e]
                ck(f"{tag} layout: 0 Console-Errors", not errs, json.dumps(errs)[:300])
            except Exception as e:  # noqa: BLE001
                ck(f"{tag} Ablauf", False, f"{type(e).__name__}: {e}")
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
