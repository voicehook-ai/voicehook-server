"""E2E (headless Chromium, gemockter LiveKit-Raum wie window_layout_ui.py): Ring an/aus (Produktentscheidung 19.10.2026).

Desktop 1280 x 800 dunkel und hell, Handy 390 x 844:
  button    Knopf links neben dem Layout-Knopf, Titel "Ring an/aus", überlappt keinen Nachbarn; an = aria-pressed true
  off       Klick: Ring wird nicht gerendert (Canvas display none, Render-Loop aus), gemerkt in vh-ring-off-v1
  persist   zweiter Tab im selben Profil: Ring bleibt aus
  ui        delta.ui {panel: "ring", open: true} vom Worker schaltet ihn wieder an
  labels    keine Slot-Etiketten neben den Panel-Titeln
  phone     kein Knopf am Handy
Je Lauf 0 Console-Errors. Lauf: uv run --with playwright python tests/e2e/ring_toggle_ui.py [shot_dir]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import _data  # noqa: E402
from window_layout_ui import BOX, _setup  # noqa: E402

STATE = """() => { const b = document.getElementById('btn-vh-ring'), cv = document.querySelector('body > canvas');
  return { vis: !!b && b.getClientRects().length > 0, pressed: b && b.getAttribute('aria-pressed'), title: b && b.title,
    off: document.documentElement.classList.contains('vh-ring-off'), cv: cv ? getComputedStyle(cv).display : null,
    on: window.vhRingIsOn(), loop: window.vhRingCoverState().loopOn, store: localStorage.getItem('vh-ring-off-v1') }; }"""


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:500]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme in ((1280, 800, "dark"), (1280, 800, "light"), (390, 844, "dark")):
            tag = f"{w}-{theme}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-rt')) {{ sessionStorage.setItem('vhx-rt', '1');"
                                f" if (!localStorage.getItem('vhx-keep')) localStorage.clear(); }} localStorage.setItem('vh-mode-v1', 'speech');"
                                f" localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []

            def watch(pg, errors=errors):
                pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                pg.on("pageerror", lambda e: errors.append(str(e)))
                _route(pg)
                pg.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

            watch(page)
            try:
                _setup(page, base)
                if w < 500:
                    page.wait_for_timeout(800)
                    st = page.evaluate(STATE)
                    ck(f"{tag} no button on phone", not st["vis"], json.dumps(st))
                else:
                    for k in ("board", "log", "dec"):
                        page.evaluate(f"() => window.vhOppSet('{k}', true)")
                    page.wait_for_timeout(1000)
                    st = page.evaluate(STATE)
                    rb, lb, db = page.evaluate(BOX, "#btn-vh-ring"), page.evaluate(BOX, "#btn-vh-layout"), page.evaluate(BOX, "#btn-vh-dec")
                    ck(f"{tag} button", st["vis"] and st["pressed"] == "true" and st["title"] == "Ring an/aus" and st["cv"] != "none"
                       and bool(rb and lb and rb["r"] <= lb["l"] - 2 and abs(rb["t"] - lb["t"]) < 1 and db["l"] >= lb["r"] + 2),
                       json.dumps([st, rb, lb]))
                    chips = page.evaluate("() => document.querySelectorAll('.vh-tile-chip').length")
                    ck(f"{tag} no slot labels", chips == 0, str(chips))
                    page.click("#btn-vh-ring")
                    page.wait_for_timeout(300)
                    f0 = page.evaluate("() => window.vhRingCoverState().frames")
                    page.wait_for_timeout(700)
                    f1 = page.evaluate("() => window.vhRingCoverState().frames")
                    st = page.evaluate(STATE)
                    ck(f"{tag} off", st["off"] and st["cv"] == "none" and st["pressed"] == "false" and st["store"] == "1" and not st["on"]
                       and f1 == f0 and st["loop"] is False, json.dumps([st, f0, f1]))
                    if shot_dir:
                        page.mouse.move(2, 2)
                        page.screenshot(path=str(Path(shot_dir) / f"ring-off-{tag}.png"))
                    page.evaluate("() => localStorage.setItem('vhx-keep', '1')")
                    p2 = ctx.new_page()
                    watch(p2)
                    _setup(p2, base)
                    p2.wait_for_timeout(800)
                    s2 = p2.evaluate(STATE)
                    ck(f"{tag} persist", s2["off"] and s2["cv"] == "none" and s2["pressed"] == "false", json.dumps(s2))
                    _data(p2, "delta.ui", {"panel": "ring", "open": True}, sender="agent-AJ_test1")
                    p2.wait_for_timeout(400)
                    s3 = p2.evaluate(STATE)
                    ck(f"{tag} ui command on", not s3["off"] and s3["cv"] != "none" and s3["pressed"] == "true" and s3["store"] == "0", json.dumps(s3))
                    p2.close()
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"ring-FAIL-{tag}.png"))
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
