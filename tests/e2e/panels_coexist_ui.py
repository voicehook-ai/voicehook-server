"""E2E (headless Chromium, gemockter LiveKit-Raum wie window_layout_ui.py): mehrere Panels gleichzeitig offen, die
Mitschrift verdrängt nichts (Produktentscheidung 23.10.2026 live: "man kann nicht mehr zwei Sachen gleichzeitig öffnen; wenn ich das
Transkript öffne, schiebt es das andere Ding nur runter").

Ursache: Seit #634 liegt die Mitschrift auch allein im Raster-Slot, in den sie gezogen wurde. Ziehen auf den Slot eines
geschlossenen Panels tauscht nicht (nur sichtbare Fenster tauschen), beim späteren Öffnen teilten sich Panel und
Mitschrift den Slot (gestapelt, Panel halb so hoch, "schiebt runter").

1400 x 900 dunkel, je Vorlage (Groß Mitte, Halb/Halb, Viertel 2x2, Drittel, Leiste Seite):
  stored    alle Panels zu, Mitschrift per Kachel-Knopf in den Slot von Entscheidungen ziehen (#634-Nutzen: sie liegt
            danach sichtbar dort), dann Entscheidungen, Statusboard, Aktivität per Knopf öffnen: alle sichtbar, kein
            Panel teilt den Slot der Mitschrift, keine Überlappung, Entscheidungen so hoch wie ohne Mitschrift
            (Ausnahme Viertel: die Mitschrift nimmt das freie Viertel, die Spalte teilt sich gewollt)
  reverse   Panels offen, Mitschrift aus und wieder an (Knopf): kein Panel verliert Slot oder Sichtbarkeit
  back      Panels wieder zu: die Mitschrift kehrt in ihren gezogenen Slot zurück (Zuordnung blieb gemerkt)
  panels    Statusboard auf den Slot der geschlossenen Entscheidungen ziehen, dann Entscheidungen öffnen: getauscht,
            beide nebeneinander, Vorlage bleibt (seit #680 setzte geteilter Slot die ganze Ansicht zurück)
700 x 800 (unter 768 kein Raster): zwei Panels + Mitschrift sichtbar, keine Überlappung.
Je Lauf 0 Console-Errors, kein h-Scroll. Screenshots coexist-*.png.
Lauf: uv run --with playwright python tests/e2e/panels_coexist_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from transcript_quad_drag_ui import _drag, _pick, _slot, _still  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

PANS = ("dec", "board", "log")
CASES = (("bigmid", "m"), ("halves", "r"), ("quarters", "tr"), ("thirds", "m"), ("bar", "main"))
RECTS = """() => { const o = {}; ['log', 'dec', 'board'].forEach(k => { const p = document.getElementById('vh-opp-' + k);
  const cs = p && getComputedStyle(p);
  if (p && !p.hidden && cs.display !== 'none' && cs.visibility !== 'hidden' && !p.classList.contains('vh-tile-hidden')) {
    const r = p.getBoundingClientRect(); o[k] = [r.left, r.top, r.right, r.bottom]; } });
  const w = document.getElementById('vh-transcript-wrap'), cs = getComputedStyle(w);
  if (cs.display !== 'none' && !w.classList.contains('vh-tile-hidden')) { const r = w.getBoundingClientRect(); o.wrap = [r.left, r.top, r.right, r.bottom]; }
  return o; }"""


def _ov(a, b) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _overlaps(r: dict) -> list[str]:
    ks = list(r)
    return [f"{a}/{b}" for i, a in enumerate(ks) for b in ks[i + 1:] if _ov(r[a], r[b]) > 4]


def _btn(page, k: str, on: bool) -> None:
    """Panel per Knopf oben rechts öffnen/schließen (wie der Nutzer), nur wenn es nicht schon so ist."""
    sel = "#btn-vh-tr" if k == "wrap" else f"#btn-vh-{k}"
    cur = page.evaluate(f"() => document.querySelector('{sel}').classList.contains('on')")
    if cur != on:
        page.click(sel)
    page.mouse.move(2, 2)
    page.wait_for_timeout(500)


def _settle(page) -> dict:
    page.wait_for_timeout(500)
    prev = None
    for _ in range(30):
        cur = page.evaluate(RECTS)
        if prev and cur.keys() == prev.keys() and all(abs(cur[k][i] - prev[k][i]) < 0.5 for k in cur for i in range(4)):
            return cur
        prev = cur
        page.wait_for_timeout(200)
    return prev or {}


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:700]))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.mouse.move(2, 2)
            page.screenshot(path=str(Path(shot_dir) / f"coexist-{name}.png"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h in ((1400, 900), (700, 800)):
            tag = f"{w}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                      reduced_motion="reduce")
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-co')) { sessionStorage.setItem('vhx-co', '1'); localStorage.clear(); }"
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
                page.wait_for_timeout(800)
                if w < 768:
                    for k in PANS:
                        _btn(page, k, False)
                    _btn(page, "dec", True)
                    _btn(page, "board", True)
                    page.evaluate("() => window.vhTranscriptSet('bottom')")
                    r = _settle(page)
                    ck(f"{tag} narrow: dec + board + transcript visible, no overlap",
                       all(k in r for k in ("dec", "board", "wrap")) and not _overlaps(r), json.dumps(r))
                    shot(page, f"narrow-{tag}")
                else:
                    for pre, to in CASES:
                        _pick(page, pre)
                        for k in PANS:
                            _btn(page, k, False)
                        _btn(page, "wrap", True)
                        page.evaluate("() => window.vhTranscriptSet('bottom')")
                        page.wait_for_timeout(500)
                        page.evaluate("() => window.vhTiles.drop('wrap', 'b')")
                        page.wait_for_timeout(400)
                        dst = _slot(page, to)
                        _drag(page, page.evaluate("() => { const r = document.getElementById('vh-presence').getBoundingClientRect(); return { l: r.left, t: r.top, w: 10, h: 10, r: r.left + 10, b: r.top + 10 }; }"), dst)
                        a = _still(page)
                        i0 = page.evaluate("() => window.vhTiles.info()")
                        alone = bool(a) and i0["map"]["wrap"] == to and abs(a["t"] - dst["t"]) <= 4 and a["l"] >= dst["l"] - 2
                        ck(f"{tag} {pre}: transcript alone dragged to {to} (#634 kept)", alone, json.dumps([i0["map"], dst, a]))
                        # Panels per Knopf öffnen, Entscheidungen zuerst (ihr Slot = Slot der Mitschrift)
                        for k in PANS:
                            _btn(page, k, True)
                        r = _settle(page)
                        i1 = page.evaluate("() => window.vhTiles.info()")
                        eff = i1.get("eff") or i1["map"]
                        share = [k for k in PANS if k in r and eff.get(k) == eff.get("wrap") and eff.get("wrap") != "b"
                                 and not (pre == "bar" and eff.get("wrap") == "side")]
                        # Entscheidungen füllen ihren ganzen Slot (gestapelt wären sie halb so hoch)
                        ds = _slot(page, i1["map"]["dec"])
                        dh = r["dec"][3] - r["dec"][1] if "dec" in r else 0
                        tall = dh >= 0.9 * ds["h"]
                        ok = all(k in r for k in (*PANS, "wrap")) and not share and not _overlaps(r) and tall
                        ck(f"{tag} {pre}: 3 panels + transcript coexist", ok,
                           json.dumps({"map": i1["map"], "eff": eff, "share": share, "ov": _overlaps(r), "dec_h": [dh, ds["h"]], "r": r}))
                        # umgekehrt: Mitschrift aus und wieder an, Panels bleiben sichtbar in ihrem Slot
                        _btn(page, "wrap", False)
                        r0 = _settle(page)
                        ck(f"{tag} {pre}: transcript off keeps panels", all(k in r0 for k in PANS) and "wrap" not in r0, json.dumps(r0))
                        _btn(page, "wrap", True)
                        r2 = _settle(page)
                        same = all(k in r2 and abs(r2[k][0] - r[k][0]) < 2 and abs(r2[k][1] - r[k][1]) < 2 for k in PANS)
                        ck(f"{tag} {pre}: transcript on again keeps panels", same and "wrap" in r2 and not _overlaps(r2),
                           json.dumps([r, r2]))
                        if pre in ("bigmid", "quarters"):
                            shot(page, f"{pre}-{tag}")
                        # Panels zu: Mitschrift zurück in ihren gezogenen Slot
                        for k in PANS:
                            _btn(page, k, False)
                        b = _still(page)
                        i3 = page.evaluate("() => window.vhTiles.info()")
                        ck(f"{tag} {pre}: panels closed -> transcript back in {to}",
                           i3["map"]["wrap"] == to and bool(b) and abs(b["t"] - dst["t"]) <= 4, json.dumps([i3["map"], dst, b]))
                    # Panel auf den Slot eines geschlossenen Panels gezogen: beim Öffnen teilen sie sich keinen Slot,
                    # die Ansicht wird nicht zurückgesetzt (Vorlage bleibt)
                    if w >= 768:
                        _pick(page, "thirds")
                        for k in PANS:
                            _btn(page, k, False)
                        _btn(page, "board", True)
                        pg0 = page.evaluate("() => window.vhTiles.info()")
                        page.evaluate("() => window.vhTiles.drop('board', window.vhTiles.info().map.dec)")
                        page.wait_for_timeout(500)
                        _btn(page, "dec", True)
                        r = _settle(page)
                        pg1 = page.evaluate("() => window.vhTiles.info()")
                        m = pg1["map"]
                        ck(f"{tag} panel onto closed panel's slot: both open side by side",
                           pg1["preset"] == "thirds" and m["board"] == pg0["map"]["dec"] and m["dec"] != m["board"]
                           and "dec" in r and "board" in r and not _overlaps(r), json.dumps([pg0["map"], m, r]))
                        shot(page, f"panels-{tag}")
                hs = page.evaluate("() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
                ck(f"{tag} no h-scroll", hs <= 0, str(hs))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"coexist-FAIL-{tag}.png"))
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
