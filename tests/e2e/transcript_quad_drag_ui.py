"""E2E (headless Chromium, gemockter LiveKit-Raum wie window_layout_ui.py): Mitschrift allein im Raster
(Produktentscheidung 22.10.2026 live: "Wenn außer dem Transkript nichts offen ist und ich die vierteilige Ansicht wähle, lässt
sich das Transkript nicht verschieben, es bleibt unten fest").

1280 x 800 dunkel (Nachtrag Inhaber: "betrifft JEDE Ansicht, nicht nur die vierteilige"):
  alone     alle Panels zu, nur die Mitschrift; für JEDE Vorlage der Layout-Auswahl (Groß Mitte = Standard,
            Halb/Halb, Viertel 2x2, Drittel, Leiste Seite) die Mitschrift am Kachel-Knopf in einen anderen Slot
            ziehen: Zuordnung wrap = Ziel UND die Mitschrift liegt danach sichtbar in diesem Slot; wieder auf
            "Unten" ziehen: zurück an ihren gewohnten Platz unten in der Mitte (wie vorher)
  control   Positivkontrolle: Statusboard + Aktivität offen, Viertel 2x2, Mitschrift auf "Oben links" ziehen
            -> tauscht mit Aktivität (auch vor dem Fix grün, sonst ist der Test kaputt)
Handy 390 x 844: kein Layout-Knopf, Mitschrift wie bisher (Sheet), kein Raster.
Je Lauf 0 Console-Errors, kein h-Scroll. Screenshots tquad-*.png.
Lauf: uv run --with playwright python tests/e2e/transcript_quad_drag_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import _data  # noqa: E402
from window_layout_ui import BOX, _setup  # noqa: E402

PANS = ("board", "log", "dec")


def _drag(page, src: dict, dst: dict) -> None:
    page.mouse.move(src["l"] + src["w"] / 2, src["t"] + src["h"] / 2)
    page.mouse.down()
    page.mouse.move(src["l"] + src["w"] / 2 + 30, src["t"] + src["h"] / 2 - 20, steps=4)
    page.mouse.move(dst["l"] + dst["w"] / 2, dst["t"] + dst["h"] / 2, steps=10)
    page.wait_for_timeout(120)
    page.mouse.up()
    page.wait_for_timeout(600)


SYNC = """() => { const i = window.vhTiles.info(), w = document.getElementById('vh-transcript-wrap');
  if (!i) return true; const q = i.rects.wrap, r = w.getBoundingClientRect();
  if (!q) return !w.classList.contains('vh-tile-on');
  return Math.abs(r.left - q[0]) < 1 && Math.abs(r.top - q[1]) < 1 && Math.abs(r.right - q[2]) < 1 && Math.abs(r.bottom - q[3]) < 1; }"""


def _still(page, sel: str = "#vh-transcript-wrap") -> dict | None:
    """Lage nach dem Ablegen, wenn das Raster sie angewandt hat und sie steht (devbox ausgelastet: rAF und
    Übergänge laufen dann deutlich länger)."""
    with contextlib.suppress(Exception):
        page.wait_for_function(SYNC, timeout=8000)
    prev = None
    for _ in range(40):
        cur = page.evaluate(BOX, sel)
        if cur and prev and all(abs(cur[k] - prev[k]) < 0.5 for k in ("l", "t", "w", "h")):
            return cur
        prev = cur
        page.wait_for_timeout(200)
    return prev


def _pick(page, preset: str) -> None:
    page.click("#btn-vh-layout")
    page.wait_for_timeout(250)
    page.click(f'#vh-tiles-pop .vh-tile-pb[data-v="{preset}"]')
    page.wait_for_timeout(250)
    page.keyboard.press("Escape")
    page.wait_for_timeout(500)


def _slot(page, s: str) -> dict:
    return [x for x in page.evaluate("() => window.vhTiles.slots()") if x["s"] == s][0]


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.mouse.move(2, 2)
            page.screenshot(path=str(Path(shot_dir) / f"tquad-{name}.png"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h in ((1280, 800), (390, 844)):
            tag = f"{w}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                      reduced_motion="reduce")   # Lage sofort messbar, auch auf ausgelasteter Box
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-tq')) { sessionStorage.setItem('vhx-tq', '1'); localStorage.clear(); }"
                                " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark'); } catch (_) {}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            page.route("**/api/voice/experimental", lambda r: r.fulfill(json={"voices": []}))
            try:
                _setup(page, base)
                for i in range(8):
                    _data(page, "transcript", {"role": "agent" if i % 2 else "user", "text": f"Satz {i}: Inhalt der Mitschrift"},
                          sender="agent-AJ_test1")
                if w < 500:
                    page.wait_for_timeout(900)
                    st = page.evaluate("""() => ({ btn: !!document.getElementById('btn-vh-layout') && document.getElementById('btn-vh-layout').getClientRects().length > 0,
                      on: window.vhTiles.on(), cls: document.documentElement.classList.contains('vh-tiles'),
                      wrap: getComputedStyle(document.getElementById('vh-transcript-wrap')).display !== 'none' })""")
                    ck(f"{tag} phone unchanged", not st["btn"] and not st["on"] and not st["cls"] and st["wrap"], json.dumps(st))
                    shot(page, f"phone-{tag}")
                else:
                    # ── allein: alle Panels zu, nur die Mitschrift, in JEDER Vorlage ─────────────────
                    for k in PANS:
                        page.evaluate(f"() => window.vhOppSet('{k}', false)")
                    page.evaluate("() => window.vhTranscriptSet('bottom')")
                    page.mouse.move(2, 2)
                    page.wait_for_timeout(900)
                    w0 = _still(page)   # gewohnter Platz unten in der Mitte
                    for pre, to in (("bigmid", "m"), ("halves", "l"), ("quarters", "tl"), ("thirds", "r"), ("bar", "main")):
                        _pick(page, pre)
                        i0 = page.evaluate("() => window.vhTiles.info()")
                        a = _still(page)
                        if pre == "bigmid":
                            shot(page, f"alone-before-{tag}")
                        src = page.evaluate("() => { const r = document.getElementById('vh-presence').getBoundingClientRect(); return { l: r.left, t: r.top, w: 10, h: 10, r: r.left + 10, b: r.top + 10 }; }")
                        dst = _slot(page, to)
                        _drag(page, src, dst)
                        i1 = page.evaluate("() => window.vhTiles.info()")
                        b = _still(page)
                        if pre == "bigmid":
                            shot(page, f"alone-after-{tag}")
                        inside = bool(b) and b["l"] >= dst["l"] - 2 and b["r"] <= dst["l"] + dst["w"] + 2 and abs(b["t"] - dst["t"]) <= 4
                        moved = bool(a) and bool(b) and (abs(b["l"] - a["l"]) > 20 or abs(b["t"] - a["t"]) > 20)
                        ck(f"{tag} alone {pre}: drag to {to}", bool(src) and i0 and i0["preset"] == pre and i1["map"]["wrap"] == to
                           and inside and moved, json.dumps([src, i0 and i0["map"], i1 and i1["map"], dst, a, b]))
                        # zurück auf "Unten": wieder an ihrem gewohnten Platz unten in der Mitte
                        _drag(page, page.evaluate("() => { const r = document.getElementById('vh-presence').getBoundingClientRect(); return { l: r.left, t: r.top, w: 10, h: 10, r: r.left + 10, b: r.top + 10 }; }"), _slot(page, "b"))
                        i2 = page.evaluate("() => window.vhTiles.info()")
                        c = _still(page)
                        back = bool(c) and abs(c["l"] - w0["l"]) <= 2 and abs(c["w"] - w0["w"]) <= 2 and abs(c["b"] - w0["b"]) <= 2
                        ck(f"{tag} alone {pre}: drag back to bottom", i2["map"]["wrap"] == "b" and back, json.dumps([i2["map"], w0, c]))

                    # ── Positivkontrolle: zwei Panels offen ─────────────────────────────────────
                    for k in ("board", "log"):
                        page.evaluate(f"() => window.vhOppSet('{k}', true)")
                    page.wait_for_timeout(900)
                    _pick(page, "quarters")
                    c0 = page.evaluate("() => window.vhTiles.info()")
                    src = page.evaluate("() => { const r = document.getElementById('vh-presence').getBoundingClientRect(); return { l: r.left, t: r.top, w: 10, h: 10, r: r.left + 10, b: r.top + 10 }; }")
                    _drag(page, src, _slot(page, "tl"))
                    c1 = page.evaluate("() => window.vhTiles.info()")
                    w4 = _still(page)
                    ck(f"{tag} control two panels: drag swaps", c1["map"]["wrap"] == "tl" and c1["map"]["log"] == c0["map"]["wrap"]
                       and bool(w4) and w4["r"] <= w / 2 + 2, json.dumps([c0["map"], c1["map"], w4]))
                    shot(page, f"control-{tag}")
                hs = page.evaluate("() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
                ck(f"{tag} no h-scroll", hs <= 0, str(hs))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"tquad-FAIL-{tag}.png"))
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
