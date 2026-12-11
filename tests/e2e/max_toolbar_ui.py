"""E2E (headless Chromium, gemockter LiveKit-Raum wie window_layout_ui.py): maximiertes Fenster blockiert nie die
Bedienung (Produktentscheidung 28.10.2026: "Wenn das Transkript maximiert ist, verdeckt es die Bedienleiste, andere Fenster lassen
sich nicht mehr an-/ausschalten"; Präzisierung: "Klickt der User einen anderen Fenster-Button, rutscht das maximierte
Fenster in den Hintergrund bzw. auf Normalgröße, das gewählte kommt nach vorn. Maximiert darf nie Bedienung blockieren").

Zustand: Agent + 2 Helfer, Board, Aktivität, Entscheidungen offen, 2 Karten. Läufe: 1280 x 800 DE, 1280 x 800 EN
(?lang=en), 600 x 800 (schmal ohne Handy-Layout), Handy 390 x 844.
Je maximiertes Fenster (Mitschrift, Board, Aktivität, Entscheidungen, Karten):
  free    jeder Fenster-Knopf (Mitschrift, Board, Aktivität, Entscheidungen, Karten-Pille) sichtbar, im Fenster und per
          elementFromPoint am Mittelpunkt frei (nicht verdeckt)
  yield   Klick (echte Maus) auf jeden anderen Fenster-Knopf: das maximierte Fenster ist wieder normal (Mitschrift nicht
          groß, Panel nicht groß, Karten zu), das gewählte Fenster sichtbar, vorn (elementFromPoint in seiner Mitte)
  own     Klick auf den eigenen Knopf des maximierten Fensters schaltet es wie bisher aus (Mitschrift, Panels)
Dazu: Positivkontrolle (ein absichtlich verdeckender Kasten wird vom Prüfer erkannt), 0 Console-Errors (/api/voices und
/api/room/watch-interval mit 200, sonst 404), keine horizontale Scrollbar. Handy: Karten groß, X frei und schließt.
Screenshots maxtb-*.png in shot_dir.
Lauf: uv run -q --with playwright python tests/e2e/max_toolbar_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import API, _route, _serve  # noqa: E402
from panel_max_ui import HELPERS, OP, _data, _dec, _items  # noqa: E402

API.setdefault("/api/voices", {"voices": []})
API.setdefault("/api/room/watch-interval", {"minutes": 15})

BTN = {"wrap": "btn-vh-tr", "board": "btn-vh-board", "log": "btn-vh-log", "dec": "btn-vh-dec", "cards": "vh-cards-pv"}
PAN = {"board": "vh-opp-board", "log": "vh-opp-log", "dec": "vh-opp-dec"}

FREE = """(ids) => ids.map(id => { const e = document.getElementById(id);
  if (!e || e.hidden || !e.getClientRects().length) return [id, 'hidden'];
  const r = e.getBoundingClientRect();
  if (r.left < 0 || r.top < 0 || r.right > innerWidth || r.bottom > innerHeight) return [id, 'offscreen'];
  const t = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return [id, e.contains(t) ? 'free' : 'covered by ' + (t ? (t.id || t.className || t.tagName) : 'nothing')]; })"""
STATE = """() => { const cv = document.getElementById('vh-cards');
  const front = (e) => { if (!e || e.hidden) return false; const cs = getComputedStyle(e); if (cs.visibility === 'hidden' || cs.display === 'none') return false;
    const r = e.getBoundingClientRect(); if (r.width < 40 || r.height < 30) return false;
    const t = document.elementFromPoint(r.left + r.width / 2, r.top + Math.min(r.height / 2, 120)); return !!t && e.contains(t); };
  const o = { tr: document.body.classList.contains('vh-transcript-expanded') ? 'expanded' : 'other', cards: !!cv && !cv.hidden, cardsMax: !!cv && cv.classList.contains('vh-cards-max'),
    sx: document.documentElement.scrollWidth > innerWidth + 1, wrapFront: front(document.getElementById('vh-transcript-wrap')) };
  ['board', 'log', 'dec'].forEach(k => { o[k] = window.vhPanMode(k); o[k + 'Front'] = front(document.getElementById('vh-opp-' + k)); });
  return o; }"""
RESET = """() => { window.vhCardsOpen(false); window.vhCardsSetMax(false, true); window.vhTrShow(true); window.vhTranscriptSet('bottom');
  ['board', 'log', 'dec'].forEach(k => { window.vhPanSet(k, 'bottom'); window.vhOppSet(k, true); }); }"""


def _center(page, bid: str):
    return page.evaluate("(id) => { const r = document.getElementById(id).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }", bid)


def _make_max(page, which: str) -> None:
    page.evaluate(RESET)
    page.wait_for_timeout(250)
    if which == "wrap":
        page.evaluate("() => window.vhTranscriptSet('expanded')")
    elif which == "cards":
        page.evaluate("() => { window.vhCardsSetMax(true, true); window.vhCardsOpen(true); }")
    else:
        page.evaluate(f"() => window.vhPanSet('{which}', 'expanded')")
    page.wait_for_timeout(450)


def _is_max(st: dict, which: str) -> bool:
    if which == "wrap":
        return st["tr"] == "expanded"
    if which == "cards":
        return st["cards"]
    return st[which] == "expanded"


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.mouse.move(2, 2)
            page.screenshot(path=str(Path(shot_dir) / f"maxtb-{name}.png"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, lang in ((1280, 800, "de"), (1280, 800, "en"), (600, 800, "de"), (390, 844, "de")):
            tag = f"{w}-{lang}"
            phone = w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="en-US" if lang == "en" else "de-DE", viewport={"width": w, "height": h})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-mt')) { sessionStorage.setItem('vhx-mt', '1'); localStorage.clear(); }"
                                " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark'); } catch (_) {}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            try:
                page.goto(base + "/r/calm-ember-tide-XTWQ?go=1" + ("&lang=en" if lang == "en" else ""))
                page.wait_for_selector("#vh-join-gate", timeout=15000)
                page.click("#vh-join-gate")
                page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
                page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_test1')")
                page.wait_for_function("() => window.lkRoom && window.lkRoom.micOn", timeout=5000)
                # Call steht; hier nur Agent, Status, Aktivität, Entscheidungen, Karten
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                _data(page, "operator.status", {"doing": "Koordiniert die Helfer", "open": ["PR 460 reviewen"], "done": ["Relay live"]})
                for i, hn in enumerate(HELPERS[:2]):
                    _data(page, "operator.status", {"sub": f"laptop-01: {hn}", "doing": f"{hn}: Schritt {i + 1}", "open": ["Tests"], "done": []})
                _data(page, "operator.activity", {"lines": [f"10:00:{i:02d} Bash: Tests Lauf {i}" for i in range(15)], "op": OP})
                for it in _items():
                    _dec(page, it)
                for i in (1, 2):
                    _data(page, "operator.card", {"id": f"fedcba987654321{i}", "seq": i, "kind": "text", "title": f"Notiz {i}", "text": "Inhalt " * 30})
                page.wait_for_timeout(900)
                if phone:
                    page.evaluate("() => { window.vhCardsSetMax(true, true); window.vhCardsOpen(true); }")
                    page.wait_for_timeout(300)
                    r = page.evaluate("""() => { const x = document.getElementById('vh-cards-x'), r = x.getBoundingClientRect(),
                      t = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                      return { free: x.contains(t), open: !document.getElementById('vh-cards').hidden, sx: document.documentElement.scrollWidth > innerWidth + 1 }; }""")
                    ck(f"{tag} cards max: X free", r["open"] and r["free"], json.dumps(r))
                    ck(f"{tag} no h-scroll", not r["sx"])
                    shot(page, f"cards-{tag}")
                    page.mouse.click(*_center(page, "vh-cards-x"))
                    page.wait_for_timeout(200)
                    ck(f"{tag} X closes cards", page.evaluate("() => document.getElementById('vh-cards').hidden"))
                else:
                    # Positivkontrolle: der Prüfer erkennt einen absichtlich verdeckenden Kasten
                    page.evaluate(RESET)
                    page.wait_for_timeout(300)
                    base_ok = [x[1] for x in page.evaluate(FREE, list(BTN.values()))]
                    page.evaluate("() => { const d = document.createElement('div'); d.id = 'mt-cover'; d.style.cssText = 'position:fixed;inset:0;z-index:99999'; document.body.appendChild(d); }")
                    cov = [x[1] for x in page.evaluate(FREE, list(BTN.values()))]
                    page.evaluate("() => document.getElementById('mt-cover').remove()")
                    ck(f"{tag} control: no max -> all free", all(x == "free" for x in base_ok), json.dumps(base_ok))
                    ck(f"{tag} control: cover box detected", all(x.startswith("covered") for x in cov), json.dumps(cov))
                    for mx in ("wrap", "board", "log", "dec", "cards"):
                        _make_max(page, mx)
                        st = page.evaluate(STATE)
                        ck(f"{tag} max={mx}: really maximized", _is_max(st, mx), json.dumps(st))
                        fr = page.evaluate(FREE, list(BTN.values()))
                        ck(f"{tag} max={mx}: toolbar free", all(x[1] == "free" for x in fr), json.dumps(fr))
                        ck(f"{tag} max={mx}: no h-scroll", not st["sx"])
                        shot(page, f"{mx}-{tag}")
                        for tg in BTN:
                            if tg == mx:
                                continue
                            _make_max(page, mx)
                            page.mouse.click(*_center(page, BTN[tg]))
                            page.wait_for_timeout(500)
                            st2 = page.evaluate(STATE)
                            back = not _is_max(st2, mx)
                            if tg == "wrap":
                                shown = st2["wrapFront"] and st2["tr"] != "expanded"
                            elif tg == "cards":
                                shown = st2["cards"]
                            else:
                                shown = st2[tg + "Front"]
                            ck(f"{tag} max={mx} -> click {tg}: max back to normal, {tg} in front", back and shown, json.dumps(st2))
                            if tg == "dec":
                                shot(page, f"{mx}-to-{tg}-{tag}")
                        # eigener Knopf schaltet wie bisher aus (Karten: eigene Pille ist nur Öffnen)
                        if mx in ("wrap", "board", "log", "dec"):
                            _make_max(page, mx)
                            page.mouse.click(*_center(page, BTN[mx]))
                            page.wait_for_timeout(400)
                            st3 = page.evaluate(STATE)
                            if mx == "wrap":
                                ck(f"{tag} max={mx}: own button hides it", not st3["wrapFront"], json.dumps(st3))
                            else:
                                ck(f"{tag} max={mx}: own button closes it", not st3[mx + "Front"], json.dumps(st3))
                bad = [e for e in errors if "favicon" not in e]
                ck(f"{tag} console errors", not bad, "; ".join(bad))
            except Exception as e:  # noqa: BLE001
                ck(f"{tag} run", False, repr(e))
            ctx.close()
        browser.close()
    srv.shutdown()
    fails = [r for r in rows if not r[1]]
    for n, ok, d in rows:
        print(("PASS " if ok else "FAIL ") + n + ("" if ok else "  :: " + d))
    print(f"{len(rows) - len(fails)}/{len(rows)} ok")
    return 1 if fails else 0


if __name__ == "__main__":
    sd = sys.argv[1] if len(sys.argv) > 1 else None
    if sd:
        Path(sd).mkdir(parents=True, exist_ok=True)
    sys.exit(run(sd))
