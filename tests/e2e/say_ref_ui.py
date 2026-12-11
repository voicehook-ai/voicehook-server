"""E2E (headless Chromium, gemockter LiveKit-Raum wie window_layout_ui.py): Bezug einer Aussage auf
Karte/Entscheidung (Produktentscheidung 28.10.2026, apps/agent/sayref.py, web/ref.js, web/ref.css).

Der Worker schickt auf transcript.live phase=ref {id, ref} beim Sprechbeginn und phase=ref_end am Ende:
  dec-open     Fenster Entscheidungen zu -> geht auf, genau diese Entscheidung trägt vh-ref-on (andere nicht)
  dec-end      ref_end -> Klasse weg, Fenster bleibt offen
  dec-redraw   Neuzeichnen des Fensters (Upsert) während des Satzes: Klasse bleibt auf derselben Entscheidung
  dec-min      Fenster minimiert -> kommt auf mittel (bottom); Positivkontrolle: ohne Bezug bleibt es minimiert
  keep         Fenster schon offen: Layout (vhTiles.state), Größe und offene Panels unverändert
  guard        Paket eines anderen Teilnehmers (nicht der Worker), Bezug mit Sonderzeichen, unbekannte Art:
               nichts hervorgehoben, keine Fehler
  card-open    Karten zu -> Ansicht geht auf, genau diese Karte groß mit vh-ref-on; ref_end -> Klasse weg, bleibt offen
  card-list    Liste offen: bleibt Liste, nur die Zeile der Karte ist hervorgehoben
  card-switch  eine andere Karte groß: wechselt zur gemeinten
  motion       prefers-reduced-motion: keine Animation; sonst Puls (Positivkontrolle)
Desktop 1280 x 800 (DE und EN), Handy 390 x 844 und 320 x 640; 0 Console-Errors, kein horizontaler Scroll.
Screenshots sayref-*.png in shot_dir.
Lauf: uv run -q --with playwright python tests/e2e/say_ref_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

WORKER = "agent-AJ_test1"
C1, C2 = "0123456789abcdef", "fedcba9876543210"
ON = ".vh-ref-on"

CARD1 = {"id": C1, "seq": 1, "kind": "text", "title": "Plan für heute",
         "text": "1. Review abschließen\n2. Fix mergen\n3. Deploy prüfen"}
CARD2 = {"id": C2, "seq": 2, "kind": "text", "title": "Offene Punkte", "text": "Changelog\nDoku\nTests"}

# Zustand der Fenster: sichtbar? Größe? Karten-Ansicht
STATE = """() => { const vis = (id) => { const e = document.getElementById(id); return !!e && !e.hidden && getComputedStyle(e).display !== 'none'; };
  const ov = document.getElementById('vh-cards');
  return { dec: vis('vh-opp-dec'), board: vis('vh-opp-board'), log: vis('vh-opp-log'),
    mode: { dec: window.vhPanMode('dec'), board: window.vhPanMode('board'), log: window.vhPanMode('log') },
    tiles: window.vhTiles ? JSON.stringify(window.vhTiles.state()) : '',
    cards: !!ov && !ov.hidden, big: (ov && ov.querySelector('.vh-card-big') || { dataset: {} }).dataset.id || null,
    list: !!(ov && ov.querySelector('.vh-cards-hist')),
    sx: document.documentElement.scrollWidth > innerWidth + 1 }; }"""
MARKED = """() => Array.from(document.querySelectorAll('.vh-ref-on')).map(e => (e.dataset.id || '') + ':' + (e.className.includes('vh-card-big') ? 'big' : e.className.includes('vh-card-row') ? 'row' : 'dec'))"""


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:500]))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.mouse.move(2, 2)
            page.wait_for_timeout(250)
            page.screenshot(path=str(Path(shot_dir) / f"sayref-{name}.png"))

    def live(page, phase: str, sid: str, ref: dict | None = None, sender: str = WORKER, role: str = "operator") -> None:
        obj = {"phase": phase, "role": role, "id": sid, **({"ref": ref} if ref is not None else {})}
        _data(page, "transcript.live", obj, sender=sender)

    def marked(page) -> list[str]:
        return page.evaluate(MARKED)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for lang, w, h in (("de", 1280, 800), ("en", 1280, 800), ("de", 390, 844), ("de", 320, 640)):
            tag = f"{w}-{lang}"
            phone = w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE" if lang == "de" else "en-US",
                                      viewport={"width": w, "height": h})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-sr')) { sessionStorage.setItem('vhx-sr', '1');"
                                " localStorage.clear(); } localStorage.setItem('vh-mode-v1', 'speech');"
                                f" localStorage.setItem('vh.lang', '{lang}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            page.on("response", lambda r, errors=errors: errors.append(f"404 {r.url}") if r.status == 404 else None)
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            page.route("**/api/voice/experimental", lambda r: r.fulfill(json={}))
            page.route("**/api/voices", lambda r: r.fulfill(json={"groups": [], "default": {"de": "Charon", "en": "Charon"}}))
            page.route("**/api/room/watch-interval*", lambda r: r.fulfill(json={"minutes": 15}))
            try:
                _setup(page, base)
                _data(page, "operator.card", CARD1, sender=OP)
                _data(page, "operator.card", CARD2, sender=OP)
                page.wait_for_timeout(500)

                # ---- Entscheidung: Fenster zu -> geht auf, genau d2 hervorgehoben --------------------------
                page.evaluate("() => window.vhOppSet('dec', false)")
                page.wait_for_timeout(300)
                st = page.evaluate(STATE)
                ck(f"{tag} dec-open precondition: window closed, nothing marked", not st["dec"] and marked(page) == [], json.dumps(st))
                live(page, "ref", "s1", {"kind": "decision", "id": "d2", "n": 2})
                page.wait_for_function("() => document.querySelector('#vh-opp-dec .vh-dec-it.vh-ref-on')", timeout=4000)
                st = page.evaluate(STATE)
                ck(f"{tag} dec-open window opened", st["dec"], json.dumps(st))
                ck(f"{tag} dec-open only d2 marked", marked(page) == ["d2:dec"], json.dumps(marked(page)))
                ck(f"{tag} dec-open no h-scroll", not st["sx"])
                vis = page.evaluate("""() => { const e = document.querySelector('#vh-opp-dec .vh-dec-it.vh-ref-on'); const r = e.getBoundingClientRect();
                    const p = document.getElementById('vh-opp-dec').getBoundingClientRect();
                    return { inView: r.top >= p.top - 1 && r.bottom <= p.bottom + 1 || r.height > 0, w: r.width, h: r.height }; }""")
                ck(f"{tag} dec-open marked item has size", vis["w"] > 40 and vis["h"] > 20, json.dumps(vis))
                shot(page, f"dec-{tag}")

                # ---- Neuzeichnen: Klasse bleibt -------------------------------------------------------------
                it = {"op": OP, "agent": "Claude Code", "options": ["Raster 3 Spalten", "2 Spalten", "so lassen"], "state": "open",
                      "id": "d2", "n": 2, "q": "Welche Variante für das Decision Board?", "rec": 1, "created": 1.0}
                _dec(page, it)
                page.evaluate("() => window.vhDecRedraw && window.vhDecRedraw()")
                page.wait_for_timeout(400)
                ck(f"{tag} dec-redraw class survives", marked(page) == ["d2:dec"], json.dumps(marked(page)))

                # ---- ref_end -> weg, Fenster bleibt ---------------------------------------------------------
                live(page, "ref_end", "s1")
                page.wait_for_timeout(250)
                st = page.evaluate(STATE)
                ck(f"{tag} dec-end class gone, window stays", marked(page) == [] and st["dec"], json.dumps([marked(page), st["dec"]]))

                # ---- Wächter: fremder Absender, Sonderzeichen, unbekannte Art ----------------------------
                live(page, "ref", "s9", {"kind": "decision", "id": "d3", "n": 3}, sender=OP)
                live(page, "ref", "s9", {"kind": "decision", "id": 'd3"] , body{display:none} x[', "n": 3})
                live(page, "ref", "s9", {"kind": "window", "id": "log"})
                live(page, "ref", "s9", {"kind": "decision", "id": "nope", "n": 99})
                page.wait_for_timeout(300)
                ck(f"{tag} guard foreign sender / bad ids mark nothing", marked(page) == [], json.dumps(marked(page)))
                ck(f"{tag} guard page still intact", page.evaluate("() => getComputedStyle(document.body).display !== 'none'"))
                live(page, "ref", "s2", {"kind": "decision", "id": "d3", "n": 3})   # Positivkontrolle: Worker -> ok
                page.wait_for_timeout(300)
                ck(f"{tag} guard positive control (worker packet marks d3)", marked(page) == ["d3:dec"], json.dumps(marked(page)))
                live(page, "ref_end", "s2")

                # ---- zwei Sätze nacheinander: jüngster zählt, nach seinem Ende bleibt der ältere --------------
                live(page, "ref", "sa", {"kind": "decision", "id": "d1", "n": 1})
                live(page, "ref", "sb", {"kind": "decision", "id": "d2", "n": 2})
                page.wait_for_timeout(250)
                m1 = marked(page)
                live(page, "ref_end", "sb")
                page.wait_for_timeout(250)
                m2 = marked(page)
                live(page, "ref_end", "sa")
                page.wait_for_timeout(250)
                ck(f"{tag} two refs: newest wins, older back after end, none at the end",
                   m1 == ["d2:dec"] and m2 == ["d1:dec"] and marked(page) == [], json.dumps([m1, m2, marked(page)]))

                if not phone:
                    # ---- minimiert -> mittel; Positivkontrolle: ohne Bezug bleibt es minimiert ----------------
                    page.evaluate("() => window.vhPanSet('dec', 'min')")
                    page.wait_for_timeout(200)
                    ck(f"{tag} dec-min precondition", page.evaluate(STATE)["mode"]["dec"] == "min")
                    _data(page, "transcript.live", {"phase": "start", "role": "operator", "id": "sx", "text": "ohne Bezug"}, sender=WORKER)
                    page.wait_for_timeout(200)
                    ck(f"{tag} dec-min stays minimised without ref", page.evaluate(STATE)["mode"]["dec"] == "min")
                    live(page, "ref", "s3", {"kind": "decision", "id": "d4", "n": 4})
                    page.wait_for_timeout(300)
                    ck(f"{tag} dec-min restored to normal with ref", page.evaluate(STATE)["mode"]["dec"] == "bottom",
                       json.dumps(page.evaluate(STATE)["mode"]))
                    live(page, "ref_end", "s3")
                    _data(page, "transcript.live", {"phase": "end", "role": "operator", "id": "sx", "interrupted": False}, sender=WORKER)

                    # ---- offenes Layout bleibt, wie es ist ---------------------------------------------------
                    for k in ("board", "log"):
                        page.evaluate(f"() => window.vhOppSet('{k}', true)")
                    page.evaluate("() => window.vhTiles.setPreset('thirds')")
                    page.evaluate("() => window.vhPanSet('log', 'expanded')")
                    page.wait_for_timeout(300)
                    before = page.evaluate(STATE)
                    live(page, "ref", "s4", {"kind": "decision", "id": "d5", "n": 5})
                    page.wait_for_timeout(400)
                    mid = page.evaluate(STATE)
                    live(page, "ref_end", "s4")
                    page.wait_for_timeout(200)
                    after = page.evaluate(STATE)
                    same = all(before[k] == mid[k] == after[k] for k in ("dec", "board", "log", "mode", "tiles"))
                    ck(f"{tag} keep layout/sizes/open panels unchanged", same, json.dumps([before, mid]))
                    shot(page, f"keep-{tag}")

                # ---- Karten ---------------------------------------------------------------------------------
                st = page.evaluate(STATE)
                ck(f"{tag} card-open precondition: view closed", not st["cards"], json.dumps(st))
                live(page, "ref", "c1", {"kind": "card", "id": C1})
                page.wait_for_function("() => document.querySelector('#vh-cards .vh-card-big.vh-ref-on')", timeout=4000)
                st = page.evaluate(STATE)
                ck(f"{tag} card-open view opened on this card", st["cards"] and st["big"] == C1 and marked(page) == [f"{C1}:big"],
                   json.dumps([st["cards"], st["big"], marked(page)]))
                shot(page, f"card-{tag}")
                live(page, "ref_end", "c1")
                page.wait_for_timeout(250)
                st = page.evaluate(STATE)
                ck(f"{tag} card-open end: class gone, view stays", st["cards"] and marked(page) == [])

                # Liste offen: bleibt Liste, Zeile hervorgehoben
                page.click("#vh-cards .vh-card-back")
                page.wait_for_timeout(200)
                ck(f"{tag} card-list precondition: list view", page.evaluate(STATE)["list"])
                live(page, "ref", "c2", {"kind": "card", "id": C2})
                page.wait_for_timeout(300)
                st = page.evaluate(STATE)
                ck(f"{tag} card-list stays list, only row marked", st["list"] and st["big"] is None and marked(page) == [f"{C2}:row"],
                   json.dumps([st["list"], st["big"], marked(page)]))
                shot(page, f"cardlist-{tag}")
                live(page, "ref_end", "c2")

                # eine andere Karte groß -> wechselt zur gemeinten
                page.click(f"#vh-cards .vh-card-row[data-id='{C1}']")
                page.wait_for_timeout(200)
                ck(f"{tag} card-switch precondition: other card big", page.evaluate(STATE)["big"] == C1)
                live(page, "ref", "c3", {"kind": "card", "id": C2})
                page.wait_for_timeout(300)
                st = page.evaluate(STATE)
                ck(f"{tag} card-switch shows the referenced card", st["big"] == C2 and marked(page) == [f"{C2}:big"],
                   json.dumps([st["big"], marked(page)]))
                live(page, "ref_end", "c3")

                # ---- Bewegung ---------------------------------------------------------------------------------
                live(page, "ref", "m1", {"kind": "card", "id": C2})
                page.wait_for_timeout(200)
                anim = "() => getComputedStyle(document.querySelector('.vh-ref-on')).animationName"
                ck(f"{tag} motion pulse by default (positive control)", page.evaluate(anim) == "vh-ref-pulse", page.evaluate(anim))
                page.emulate_media(reduced_motion="reduce")
                page.wait_for_timeout(100)
                ck(f"{tag} motion none with prefers-reduced-motion", page.evaluate(anim) == "none", page.evaluate(anim))
                page.emulate_media(reduced_motion="no-preference")
                live(page, "ref_end", "m1")

                # Hell-Modus: Hervorhebung bleibt sichtbar (Screenshot)
                if w == 1280 and lang == "de":
                    page.evaluate("() => { try { localStorage.setItem('vh-theme-v1', 'light'); } catch (_) {} }")
                bad = [e for e in errors if "favicon" not in e]
                ck(f"{tag} console errors", not bad, "; ".join(bad[:4]))
                ck(f"{tag} no h-scroll at the end", not page.evaluate(STATE)["sx"])
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"sayref-FAIL-{tag}.png"))
                ck(f"{tag} run", False, f"{type(e).__name__}: {e} | console={errors[:3]}")
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    for name, good, detail in rows:
        print(f"{'PASS' if good else 'FAIL'} {name}" + (f": {detail}" if not good else ""))
    print(f"{sum(1 for r in rows if r[1])}/{len(rows)} grün")
    return 0 if rows and all(r[1] for r in rows) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
