"""E2E (headless Chromium, gemockter LiveKit-Raum wie transcript_tiles_ui.py): Rückfälle im Fenster-Raster
(Produktentscheidung 19.10.2026 live).

  drag      Mitschrift (normal) per Ziehen in die Mitte, zurück in den Streifen unten, dann Statusboard auf: alle Panels
            sichtbar und hoch (>= 60 % der Fensterhöhe), minimierte Mitschrift <= 96 px, kein leerer Glas-Kasten
            ("ziehe das Transkript unten mittig, mache Statusboard auf, wird dahintergelegt"); 1440x900 und 1024x768
  silent    minimierte Mitschrift: Satz nur beim Sprechen und 8 s danach, dann aus (Opazität 0, Leiste kleiner,
            Boards größer); neuer Satz: wieder da, gleiche Höhe wie vorher
  scroll    Scrollbars in Panels und Mitschrift schmal (1-6 px), eigene Spalte (Text nie darunter), sichtbar nur
            beim Scrollen (.vh-scrolling, nach ~1 s wieder weg); dunkel und hell
Je Lauf 0 Console-Errors. Screenshots regress-*.png. Lauf: uv run --with playwright python tests/e2e/tiles_regress_ui.py [shot_dir]
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

PANS = ["vh-opp-log", "vh-opp-dec", "vh-opp-board"]
H_OF = "(ids) => ids.map(id => { const e = document.getElementById(id), r = e.getBoundingClientRect(); return [id, Math.round(r.height), getComputedStyle(e).visibility]; })"
SBW = """(sel) => { const e = document.querySelector(sel), cs = getComputedStyle(e);
  return [e.offsetWidth - e.clientWidth - parseFloat(cs.borderLeftWidth) - parseFloat(cs.borderRightWidth), e.scrollHeight > e.clientHeight]; }"""


def _drag_wrap(page, slot: str) -> None:
    slots = page.evaluate("() => window.vhTiles.slots()")
    t = [x for x in slots if x["s"] == slot][0]
    wb = page.evaluate("() => { const r = document.getElementById('vh-presence').getBoundingClientRect(); return [r.left + 5, r.top + 5]; }")
    page.mouse.move(wb[0], wb[1])
    page.mouse.down()
    page.mouse.move(t["l"] + t["w"] / 2, t["t"] + t["h"] * 0.6, steps=12)
    page.mouse.up()
    page.wait_for_timeout(900)
    page.mouse.move(200, 30)


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        # ohne --hide-scrollbars (Playwright-Standard), sonst sind Scrollbars immer 0 px breit
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"],
                                     ignore_default_args=["--hide-scrollbars"])
        for w, h, theme in ((1440, 900, "dark"), (1440, 900, "light"), (1024, 768, "dark")):
            tag = f"{w}-{theme}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-rg')) {{ sessionStorage.setItem('vhx-rg', '1'); localStorage.clear(); }}"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            try:
                _setup(page, base)
                _data(page, "delta.takt", {"active": True}, sender="agent-AJ_test1")
                for i in range(40):
                    _data(page, "transcript", {"role": "agent" if i % 2 else "user", "text": f"Satz {i}: Inhalt der Mitschrift " * 2},
                          sender="agent-AJ_test1")
                for i in range(30):
                    _dec(page, {"id": f"s{i}", "n": 200 + i, "op": OP, "agent": "Claude Code", "q": f"Frage {i}?", "options": [],
                                "state": "open", "created": time.time()})
                for k in ("log", "dec"):
                    page.evaluate(f"() => window.vhOppSet('{k}', true)")
                page.evaluate("() => window.vhOppSet('board', false)")
                page.mouse.move(200, 30)
                page.wait_for_timeout(1200)

                # Ziehen: Mitte und zurück, dann Statusboard auf
                page.evaluate("() => window.vhTranscriptSet('bottom')")
                page.wait_for_timeout(500)
                _drag_wrap(page, "m")
                m1 = page.evaluate("() => window.vhTiles.info().map")
                _drag_wrap(page, "b")
                page.click("#btn-vh-board")
                page.wait_for_timeout(1200)
                page.mouse.move(200, 30)
                hs = page.evaluate(H_OF, PANS + ["vh-transcript-wrap"])
                info = page.evaluate("() => window.vhTiles.info()")
                ok = m1["wrap"] == "m" and info["map"]["wrap"] == "b" and all(x[2] == "visible" for x in hs) \
                    and all(x[1] >= h * 0.6 for x in hs[:3]) and hs[3][1] <= 96
                ck(f"{tag} drag mid and back, open board", ok, json.dumps([m1, info["map"], hs]))
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"regress-drag-{tag}.png"))

                # Satz blendet bei Stille aus, Platz geht an die Boards; neuer Satz blendet ihn wieder ein
                page.evaluate("() => window.vhTranscriptSet('min')")
                _data(page, "transcript", {"role": "agent", "text": "Ein neuer Satz in der Leiste"}, sender="agent-AJ_test1")
                page.wait_for_timeout(1200)
                LS = """() => { const w = document.getElementById('vh-transcript-wrap'), t = document.getElementById('vh-tr-ticker');
                  return [w.classList.contains('vh-tr-live'), Math.round(w.getBoundingClientRect().height), parseFloat(getComputedStyle(t).opacity),
                          Math.round(document.getElementById('vh-opp-log').getBoundingClientRect().height)]; }"""
                a = page.evaluate(LS)
                page.wait_for_timeout(8800)
                b = page.evaluate(LS)
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"regress-silent-{tag}.png"))
                _data(page, "transcript", {"role": "user", "text": "Und wieder etwas gesagt"}, sender="agent-AJ_test1")
                page.wait_for_timeout(1000)
                c = page.evaluate(LS)
                ck(f"{tag} line fades when silent, space to boards", a[0] and a[2] == 1 and not b[0] and b[2] == 0 and b[1] <= a[1] - 15
                   and b[3] >= a[3] + 15 and c[0] and c[2] == 1 and c[1] == a[1], json.dumps([a, b, c]))

                # schmale Scrollbars
                page.evaluate("() => window.vhTranscriptSet('bottom')")
                page.wait_for_timeout(600)
                sd = page.evaluate(SBW, "#vh-opp-dec")
                st = page.evaluate(SBW, "#vh-transcript")
                ck(f"{tag} thin scrollbars", sd[1] and 0 < sd[0] <= 6 and (not st[1] or 0 < st[0] <= 6), json.dumps([sd, st]))
                db = page.evaluate("() => { const r = document.getElementById('vh-opp-dec').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }")
                page.mouse.move(db[0], db[1])
                page.mouse.wheel(0, 300)
                page.wait_for_timeout(150)
                on = page.evaluate("() => document.getElementById('vh-opp-dec').classList.contains('vh-scrolling')")
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"regress-scroll-{tag}.png"))
                page.mouse.move(200, 30)
                page.wait_for_timeout(1300)
                off = page.evaluate("() => document.getElementById('vh-opp-dec').classList.contains('vh-scrolling')")
                ck(f"{tag} scrollbar shows while scrolling, hides after", on and not off, json.dumps([on, off]))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"regress-FAIL-{tag}.png"))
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
