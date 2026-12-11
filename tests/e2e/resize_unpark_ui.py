"""E2E (headless Chromium, gemockter LiveKit-Raum): Entscheidungen bleiben nach Fenstergröße sichtbar.

Produktentscheidung 23.10.2026 live: Fenster schmal und wieder breit -> Entscheidungen offen, aber unsichtbar; der Klick auf den
Entscheidungs-Knopf schloss sie bzw. öffnete die Mitschrift-Ansicht statt der Entscheidungen. Ursache: die Andock-Zonen
(schmal, ohne Raster) setzen vh-dock-parked an Panels ohne Platz; nach dem Wechsel ins Raster (breit) blieb die Klasse
hängen, html.vh-dock .vh-dock-parked = display none.

Ablauf: Entscheidungen + Statusboard offen bei 1280 x 800, schmale Breite (vh-dock-parked an einem Panel oder, seit #648,
die Einspalten-Ansicht html.vh-narrow, sonst ist die Probe nicht aussagekräftig), zurück auf 1280. Asserts:
  - Entscheidungs-Panel sichtbar (checkVisibility, Panels sind fixed: offsetParent immer null; im Viewport), kein Panel trägt vh-dock-parked
  - Klick auf #btn-vh-dec schließt, zweiter Klick öffnet die Entscheidungen (sichtbar)
  - Mitschrift-Position unverändert, 0 Console-Errors
Teil 2 (kaputter gespeicherter Zustand, Produktentscheidung 23.10.: "Klick auf Entscheidungen ändert nur die Größe eines anderen
Panels"): vh-tiles-v1 mit zwei Panels im selben Slot und der Mitschrift im Entscheidungs-Slot, vh-opp-v1 nicht lesbar,
vh-theme-v1 = light vorab. Asserts: Raster gültig (jeder Slot außer Unten/Leiste genau ein Fenster), kaputte Schlüssel
weg, Theme unverändert, Klick auf #btn-vh-dec öffnet die Entscheidungen sichtbar und überlappungsfrei; danach eigene
Anordnung + Statusboard groß, Layout-Menü -> "Ansicht zurücksetzen": Standard (Groß Mitte, Standard-Slots, Größen
normal), Layout-Schlüssel weg, kein Neuladen, Call verbunden, Entscheidungen weiter offen und sichtbar.
Lauf: uv run --with playwright python tests/e2e/resize_unpark_ui.py  (Exit 0 = grün; auf origin/main ROT)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402

PROBE = """() => { const vw = innerWidth, vh = innerHeight;
  const o = { parked: [...document.querySelectorAll('.vh-opp-pan')].filter(p => p.classList.contains('vh-dock-parked')).map(p => p.id) };
  ['dec', 'board', 'log'].forEach(k => { const p = document.getElementById('vh-opp-' + k); if (!p) return; const r = p.getBoundingClientRect();
    o[k] = { open: !p.hidden, op: p.checkVisibility() && getComputedStyle(p).display !== 'none', inv: r.width > 0 && r.height > 0 && r.left >= -0.5 && r.top >= -0.5 && r.right <= vw + 0.5 && r.bottom <= vh + 0.5 }; });
  const w = document.getElementById('vh-transcript-wrap').getBoundingClientRect();
  o.wrap = [w.left, w.top, w.width, w.height].map(Math.round); return o; }"""


def _settle(page) -> None:
    page.mouse.move(2, 2)
    page.wait_for_timeout(450)
    last, same = None, 0
    for _ in range(30):
        page.wait_for_timeout(150)
        cur = json.dumps(page.evaluate(PROBE))
        same = same + 1 if cur == last else 0
        last = cur
        if same >= 3:
            return


def _vis(p: dict) -> bool:
    return p["open"] and p["op"] and p["inv"]


BROKEN = {"p": "quarters", "side": "r", "a": {"quarters": {"log": "tl", "dec": "tr", "board": "tr", "wrap": "tr"}}}
DEFAULT = {"p": "bigmid", "map": {"log": "l", "dec": "m", "board": "r", "wrap": "b"}}
LKEYS = ["vh-tiles-v1", "vh-dock-v1", "vh-opp-v1", "vh-pan-mode-v1", "vh-tr-mode-v1"]
GRID = """() => { const S = window.vhTiles.state(), m = S.a[S.p], seen = {}, bad = [];
  Object.keys(m).forEach(k => { const s = m[k]; if (s === 'b' || (S.p === 'bar' && s === 'side')) return; if (seen[s]) bad.push(seen[s] + '+' + k + '@' + s); seen[s] = k; });
  return { p: S.p, map: m, bad }; }"""
LS = "(ks) => Object.fromEntries(ks.map(k => [k, localStorage.getItem(k)]))"
OVL = """() => { const r = (id) => { const e = document.getElementById(id); if (!e || e.hidden || !e.checkVisibility()) return null; const b = e.getBoundingClientRect(); return [b.left, b.top, b.right, b.bottom]; };
  const a = r('vh-opp-dec'), out = []; ['vh-opp-board', 'vh-opp-log', 'vh-transcript-wrap'].forEach(id => { const b = r(id);
  if (a && b && Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0])) * Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1])) > 1) out.push(id); }); return out; }"""
CALL = "() => ({ inCall: !!document.querySelector('.vh-in-call'), room: window.lkRoom ? String(window.lkRoom.state) : null, mark: window.__vhMark === 1 })"


def part2(browser, base: str, ck) -> None:
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800})
    ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-p2')) { sessionStorage.setItem('vhx-p2', '1'); localStorage.clear();"
                        " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'light');"
                        f" localStorage.setItem('vh-tiles-v1', '{json.dumps(BROKEN)}'); localStorage.setItem('vh-opp-v1', '{{kaputt'); }} }} catch (_) {{}}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status == 404 else None)
    _route(page)
    page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
    page.route("**/api/voice/experimental", lambda r: r.fulfill(json={"voices": []}))
    try:
        _start_call(page, base)
        page.evaluate("() => { window.__vhMark = 1; const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
        page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
        _data(page, "operator.alive", {"alive": True, "idle_s": 1})
        _data(page, "operator.status", {"doing": "Koordiniert", "open": ["PR reviewen"], "done": ["Relay live"]})
        _dec(page, {"op": OP, "agent": "Claude Code", "id": "d1", "n": 1, "state": "open", "created": time.time() - 10,
                    "q": "Frage 1: Welche Variante?", "options": ["A", "B"], "rec": 0})
        page.evaluate("() => { window.vhOppSet('board', true); window.vhOppSet('dec', false); }")   # neue Entscheidung öffnet sie selbst
        _settle(page)
        g = page.evaluate(GRID)
        ls = page.evaluate(LS, LKEYS + ["vh-theme-v1"])
        ck("kaputt: Raster gültig (ein Fenster je Slot)", not g["bad"], json.dumps(g))
        ck("kaputt: kaputte Schlüssel weg, Theme bleibt", ls["vh-opp-v1"] != "{kaputt" and ls["vh-tiles-v1"] != json.dumps(BROKEN)
           and ls["vh-theme-v1"] == "light", json.dumps(ls))
        page.click("#btn-vh-dec")
        _settle(page)
        p = page.evaluate(PROBE)
        ov = page.evaluate(OVL)
        ck("kaputt: Klick öffnet Entscheidungen sichtbar", _vis(p["dec"]) and _vis(p["board"]), json.dumps(p))
        ck("kaputt: Entscheidungen überlappen nichts", not ov, str(ov))

        page.evaluate("() => { const T = window.vhTiles; T.setPreset('quarters'); T.assign('dec', 'bl'); T.assign('wrap', 'tl'); window.vhPanSet('board', 'expanded'); }")
        _settle(page)
        has = page.evaluate("() => !!document.getElementById('btn-vh-layout') && !document.getElementById('btn-vh-layout').hidden")
        reset_ok = False
        if has:
            page.click("#btn-vh-layout")
            page.wait_for_timeout(200)
            reset_ok = page.locator("#vh-tile-reset").count() == 1 and page.locator("#vh-tile-reset").is_visible()
            label = page.locator("#vh-tile-reset").inner_text() if reset_ok else ""
            ck("Menü: Knopf 'Ansicht zurücksetzen'", reset_ok and label.strip() == "Ansicht zurücksetzen", label)
        else:
            ck("Menü: Knopf 'Ansicht zurücksetzen'", False, "kein Layout-Knopf")
        if reset_ok:
            page.click("#vh-tile-reset")
            _settle(page)
            g = page.evaluate(GRID)
            ls = page.evaluate(LS, LKEYS + ["vh-theme-v1"])
            pm = page.evaluate("() => ['board', 'log', 'dec'].map(k => window.vhPanMode ? window.vhPanMode(k) : '?')")
            ck("Reset: Standard-Anordnung", g["p"] == DEFAULT["p"] and g["map"] == DEFAULT["map"], json.dumps(g))
            ck("Reset: Größen normal", pm == ["bottom", "bottom", "bottom"], str(pm))
            ck("Reset: Layout-Schlüssel weg, Theme bleibt", ls["vh-tiles-v1"] is None and ls["vh-dock-v1"] is None
               and ls["vh-theme-v1"] == "light", json.dumps(ls))
            c = page.evaluate(CALL)
            ck("Reset: kein Neuladen, Call verbunden", c["mark"] and c["inCall"] and c["room"] == "connected", json.dumps(c))
            p = page.evaluate(PROBE)
            ck("Reset: Entscheidungen offen und sichtbar", _vis(p["dec"]) and not page.evaluate(OVL), json.dumps(p))
        ck("Teil 2: 0 Console-Errors", not errors, str(errors[:4]))
    except Exception as e:  # noqa: BLE001
        ck("Teil 2 run", False, f"{e} | {errors[:3]}")
    finally:
        ctx.close()


def run() -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800})
        ctx.add_init_script("try { localStorage.clear(); localStorage.setItem('vh-mode-v1', 'speech'); } catch (_) {}")
        page = ctx.new_page()
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status == 404 else None)
        _route(page)
        page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
        page.route("**/api/voice/experimental", lambda r: r.fulfill(json={"voices": []}))
        try:
            _start_call(page, base)
            page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
            page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
            _data(page, "operator.alive", {"alive": True, "idle_s": 1})
            for i in range(8):
                _data(page, "transcript", {"role": "agent" if i % 2 else "user", "text": f"Satz {i}: Inhalt der Mitschrift " * 3},
                      sender="agent-AJ_test1" if i % 2 else "host-x")
            _data(page, "operator.status", {"doing": "Koordiniert", "open": ["PR reviewen"], "done": ["Relay live"]})
            now = time.time()
            for n in range(1, 6):
                _dec(page, {"op": OP, "agent": "Claude Code", "id": f"d{n}", "n": n, "state": "open", "created": now - 100 + n,
                            "q": f"Frage {n}: Welche Variante?", "options": ["A", "B"], "rec": 0})
            page.wait_for_timeout(300)
            for k, on in (("board", True), ("log", False), ("dec", True)):
                page.evaluate(f"() => window.vhOppSet('{k}', {'true' if on else 'false'})")
            page.evaluate("() => window.vhTranscriptSet('bottom')")
            _settle(page)
            g0 = page.evaluate(PROBE)
            ck("1280 Start: Entscheidungen sichtbar", _vis(g0["dec"]) and _vis(g0["board"]), json.dumps(g0))

            parked_at = None
            for w in (700, 680, 660, 720, 740):
                page.set_viewport_size({"width": w, "height": 800})
                _settle(page)
                g = page.evaluate(PROBE)
                # seit #648 gilt hier die Einspalten-Ansicht (html.vh-narrow) statt der Andock-Zonen: gleicher Wechsel
                # des Layout-Pfads schmal -> Raster, Probe bleibt aussagekräftig
                nar = page.evaluate("() => document.documentElement.classList.contains('vh-narrow')")
                if g["parked"] or nar:
                    parked_at = (w, g["parked"] or "vh-narrow")
                    break
            ck("schmal: vh-dock-parked oder vh-narrow gesetzt (Probe aussagekräftig)", parked_at is not None, str(parked_at))

            page.set_viewport_size({"width": 1280, "height": 800})
            _settle(page)
            g1 = page.evaluate(PROBE)
            ck("zurück 1280: Entscheidungen sichtbar", _vis(g1["dec"]), json.dumps(g1))
            ck("zurück 1280: kein Panel geparkt", not g1["parked"], str(g1["parked"]))
            ck("zurück 1280: Statusboard sichtbar", _vis(g1["board"]), json.dumps(g1["board"]))

            page.click("#btn-vh-dec")
            _settle(page)
            g2 = page.evaluate(PROBE)
            ck("1. Klick schließt Entscheidungen", not g2["dec"]["open"], json.dumps(g2["dec"]))
            page.click("#btn-vh-dec")
            _settle(page)
            g3 = page.evaluate(PROBE)
            ck("2. Klick öffnet Entscheidungen sichtbar", _vis(g3["dec"]) and not g3["parked"], json.dumps(g3))
            ck("Mitschrift-Position unverändert", g3["wrap"] == g0["wrap"] and g1["wrap"] == g0["wrap"],
               f"{g0['wrap']} -> {g1['wrap']} -> {g3['wrap']}")
            ck("0 Console-Errors", not errors, str(errors[:4]))
        except Exception as e:  # noqa: BLE001
            ck("run", False, f"{e} | {errors[:3]}")
        finally:
            ctx.close()
        part2(browser, base, ck)
        browser.close()
    srv.shutdown()
    for name, good, detail in rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    ok = bool(rows) and all(r[1] for r in rows)
    print(f"{sum(r[1] for r in rows)}/{len(rows)} PASS")
    print("GRUEN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
