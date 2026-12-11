"""E2E (headless Chromium, gemockter LiveKit-Raum wie per_session_sections_ui.py): Panel-Größen und leere
Sektionen (Produktentscheidung 19.10.2026, Live-Call: "Entscheidungen in der Mitte maximieren, so wie vorher den Chat").

Zustand: Agent "Claude Code" + 3 Helfer (laptop-01: Produkt Review, Ring-Lab, Docs), 6 Entscheidungen
(5 offen bei Agent, Produkt Review, Ring-Lab; 1 entschiedene bei Docs). Board, Aktivität, Entscheidungen offen.
Desktop 1280 x 900 (dunkel und hell):
  modes     Knopf im Kopf jedes Panels mit den Icons der Mitschrift; Zyklus normal -> groß -> klein -> normal
  max       Entscheidungen groß: >= 560 px breit, hoch; Board, Aktivität und Mitschrift solange ausgeblendet
            (Fenster-Raster, Produktentscheidung 19.10.); Inhalt scrollt im Panel
  sections  Entscheidungen: nur Sektionen mit offener Frage (Docs mit nur entschiedener fehlt); Board-Sektion
            ohne Stand und Aktivitäts-Sektion ohne Zeile fehlen, erscheinen mit Inhalt
  one       nur eines groß: Board groß -> Entscheidungen normal; Mitschrift groß -> Board normal; Panel groß ->
            Mitschrift zurück
  esc       Esc stellt das große Panel zurück, Mitschrift bleibt unverändert
  min       klein = nur Kopf
  persist   vh-pan-mode-v1 in localStorage
  autohide  alle offenen entschieden -> Panel zu, Knopf sichtbar, grau, ohne Zahl; neue offene -> wieder da
Handy 390 x 844 (dunkel und hell): Sheet auf Tab Entscheidungen, kein Größen-Knopf, nur Sektionen mit offener
Frage, Auto-Ausblenden. Je Lauf 0 Console-Errors, kein horizontaler Scroll.
Screenshots maxpanel-*.png in shot_dir.
Lauf: uv run --with playwright python tests/e2e/panel_max_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402

OP = "claude-qwpnb35local-eb67"   # Agent auf dem Mac laptop-01 (Helfer-Titel ohne Rechner-Zusatz)
HELPERS = ["Produkt Review", "Ring-Lab", "Docs"]

SECS_JS = """(pid) => { const b = document.querySelector('#' + pid + ' .vh-opp-body');
  return [...b.children].filter(s => s.classList.contains('vh-opp-sec'))
    .map(s => ((s.querySelector('.vh-opp-nm') || {}).textContent || '').replace(/^[▾▸]/, '')); }"""
BOX_JS = """(sel) => { const e = document.querySelector(sel); if (!e || e.hidden) return null;
  const cs = getComputedStyle(e); if (cs.display === 'none') return null;
  const r = e.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height,
  sh: e.scrollHeight, ch: e.clientHeight, oy: cs.overflowY, z: cs.zIndex }; }"""


def _data(page, topic: str, obj: dict, sender: str = OP) -> None:
    page.evaluate(f"() => window.lkRoom._data({json.dumps(sender)}, {json.dumps(topic)}, {json.dumps(obj)})")


def _dec(page, item: dict) -> None:
    _data(page, "delta.decisions", {"op": "upsert", "item": item}, sender="agent-AJ_test1")


def _items() -> list[dict]:
    now = time.time()
    base = {"op": OP, "agent": "Claude Code", "options": [], "state": "open"}
    long_q = "Soll der Ring-PR mit den neuen Satelliten heute noch live gehen, oder warten wir auf das Review von Konrad?"
    return [
        {**base, "id": "d1", "n": 1, "q": "Heute noch deployen?", "created": now - 300},
        {**base, "id": "d2", "n": 2, "q": "Welche Variante für das Decision Board?", "options": ["Raster 3 Spalten", "2 Spalten", "so lassen"],
         "rec": 0, "created": now - 240},
        {**base, "id": "d3", "n": 3, "sender": "laptop-01: Produkt Review", "q": "PR 458 mergen?", "options": ["Ja, jetzt", "Nach CI"], "rec": 1,
         "created": now - 200},
        {**base, "id": "d4", "n": 4, "sender": "laptop-01: Produkt Review", "q": "Doku gleich mitziehen?", "created": now - 150},
        {**base, "id": "d5", "n": 5, "sender": "laptop-01: Ring-Lab", "q": long_q, "options": ["Heute", "Morgen", "Nach Review"], "rec": 2,
         "created": now - 90},
        {**base, "id": "d6", "n": 6, "sender": "laptop-01: Docs", "q": "Changelog schreiben?", "state": "decided", "verdict": "yes",
         "by": "Inhaber", "by_id": "host-x", "at": now - 60, "locked": True, "created": now - 120},
    ]


def _overlap(a: dict | None, b: dict | None) -> float:
    if not a or not b:
        return 0.0
    return max(0.0, min(a["r"], b["r"]) - max(a["l"], b["l"])) * max(0.0, min(a["b"], b["b"]) - max(a["t"], b["t"]))


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:500]))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.screenshot(path=str(Path(shot_dir) / f"maxpanel-{name}.png"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme in ((1280, 900, "dark"), (1280, 900, "light"), (390, 844, "dark"), (390, 844, "light")):
            tag = f"{w}-{theme}"
            phone = w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-pm')) {{ sessionStorage.setItem('vhx-pm', '1');"
                                f" localStorage.clear(); }} localStorage.setItem('vh-mode-v1', 'speech');"
                                f" localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))   # Stand-Zeile aus
            try:
                _start_call(page, base)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                _data(page, "operator.status", {"doing": "Koordiniert die Helfer", "open": ["PR 460 reviewen", "Raster planen"],
                                                "done": ["Relay live"]})
                # Docs meldet sich nur über eine Entscheidung (kein Stand): Board-Sektion fehlt
                for i, hname in enumerate(HELPERS[:2]):
                    _data(page, "operator.status", {"sub": f"laptop-01: {hname}", "doing": f"{hname}: Schritt {i + 1}",
                                                    "open": ["Tests"], "done": ["Setup"] if i else []})
                # Aktivität: Agent und Produkt Review, Ring-Lab ohne Zeile
                lines = []
                for i in range(24):
                    t = f"relay: Helfer laptop-01: Produkt Review: Arbeitsschritt {i}" if i % 2 else f"Bash: Tests Lauf {i}"
                    lines.append(f"10:00:{i:02d} {t}")
                _data(page, "operator.activity", {"lines": lines[-15:], "op": OP})
                for it in _items():
                    _dec(page, it)
                if not phone:
                    for which in ("board", "log", "dec"):
                        page.evaluate(f"() => window.vhOppSet('{which}', true)")
                else:
                    page.evaluate("() => window.vhOppSet('dec', true)")
                page.wait_for_timeout(1300)

                dsecs = page.evaluate(SECS_JS, "vh-opp-dec")
                ck(f"{tag} dec sections only open", dsecs == ["Claude Code", "Produkt Review", "Ring-Lab"],
                   json.dumps(dsecs, ensure_ascii=False))
                if phone:
                    vis = page.evaluate("() => { const b = document.querySelector('#vh-opp-dec .vh-opp-mode'); return !!b && b.getClientRects().length > 0; }")
                    ck(f"{tag} no mode button on phone", not vis)
                    st = page.evaluate("() => window.vhmState ? window.vhmState() : null")
                    ck(f"{tag} sheet on dec", bool(st and st.get("open") and st.get("tab") == "dec"), json.dumps(st))
                    shot(page, f"dec-{w}-{theme}")
                else:
                    bsecs = page.evaluate(SECS_JS, "vh-opp-board")
                    ck(f"{tag} board hides empty", bsecs == ["Claude Code", "Produkt Review", "Ring-Lab"],
                       json.dumps(bsecs, ensure_ascii=False))
                    lsecs = page.evaluate(SECS_JS, "vh-opp-log")
                    ck(f"{tag} log hides empty", lsecs == ["Claude Code", "Produkt Review"], json.dumps(lsecs, ensure_ascii=False))
                    icons = page.evaluate("""() => ['board', 'log', 'dec'].map(k => { const b = document.querySelector('#vh-opp-' + k + ' .vh-wc-size');
                      return b ? b.dataset.mode + '|' + (b.title || '') : null; })""")
                    ck(f"{tag} mode buttons (Größe zeigt nächste Aktion)", all(x and x.split("|")[0] == "bottom" and x.split("|")[1] in ("Vergrößern", "Enlarge") for x in icons), json.dumps(icons, ensure_ascii=False))
                    same_icon = page.evaluate("""() => { const t = document.getElementById('vh-tr-mode'), b = document.querySelector('#vh-opp-dec .vh-opp-mode');
                      return !!t && !!b && getComputedStyle(t).width === getComputedStyle(b).width && getComputedStyle(t).borderRadius === getComputedStyle(b).borderRadius; }""")
                    ck(f"{tag} mode button = transcript style", same_icon)

                    # groß
                    page.click("#vh-opp-dec .vh-wc-size")
                    page.wait_for_timeout(500)
                    d = page.evaluate(BOX_JS, "#vh-opp-dec")
                    bb = page.evaluate(BOX_JS, "#vh-opp-board")
                    lb = page.evaluate(BOX_JS, "#vh-opp-log")
                    mx = page.evaluate("() => [window.vhPanMax(), document.body.classList.contains('vh-pan-max'), window.vhDock && window.vhDock.info().max]")
                    ck(f"{tag} dec max state", mx == ["dec", True, "dec"], json.dumps(mx))
                    ck(f"{tag} dec max size", bool(d and d["w"] >= 560 and d["h"] >= 450 and d["z"] == "40"), json.dumps(d))
                    # Groß = alle anderen ausgeblendet (Produktentscheidung 19.10.: "Wenn du Sachen maximierst, musst du die anderen
                    # Sachen ausblenden"); sie bleiben offen und kommen beim Zurück wieder
                    hid = page.evaluate("""() => ['vh-opp-board', 'vh-opp-log', 'vh-transcript-wrap'].map(id => {
                      const e = document.getElementById(id); return !e.hidden && getComputedStyle(e).visibility === 'hidden'; })""")
                    ck(f"{tag} others hidden", all(hid) and bool(bb and lb), json.dumps([hid, d]))
                    ck(f"{tag} dec scrolls inside", bool(d and d["oy"] == "auto"), json.dumps(d))
                    page.mouse.move(10, 10)
                    shot(page, f"dec-{w}-{theme}")
                    # Fokus im großen Panel: Sektion zuklappen bleibt möglich, Scroll im Panel
                    page.evaluate("() => { const p = document.getElementById('vh-opp-dec'); p.scrollTop = p.scrollHeight; }")
                    # nur eines groß (Board ist gerade ausgeblendet: per API wie Kachel-Menü/delta.ui)
                    page.evaluate("() => window.vhPanSet('board', 'expanded')")
                    page.wait_for_timeout(400)
                    st = page.evaluate("() => [window.vhPanMode('board'), window.vhPanMode('dec'), window.vhPanMax()]")
                    ck(f"{tag} one max (panels)", st == ["expanded", "bottom", "board"], json.dumps(st))
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(300)
                    st = page.evaluate("() => [window.vhPanMode('board'), window.vhPanMax(), document.body.classList.contains('vh-transcript-expanded')]")
                    ck(f"{tag} esc restores panel", st == ["bottom", None, False], json.dumps(st))
                    # Mitschrift groß -> Panel zurück; Panel groß -> Mitschrift zurück
                    page.evaluate("() => window.vhPanSet('dec', 'expanded')")
                    page.evaluate("() => window.vhTranscriptSet('expanded')")
                    st = page.evaluate("() => [window.vhPanMode('dec'), document.body.classList.contains('vh-transcript-expanded')]")
                    ck(f"{tag} transcript max demotes panel", st == ["bottom", True], json.dumps(st))
                    page.evaluate("() => window.vhPanSet('dec', 'expanded')")   # Panel ist ausgeblendet, solange die Mitschrift groß ist
                    page.wait_for_timeout(300)
                    st = page.evaluate("() => [window.vhPanMode('dec'), document.body.classList.contains('vh-transcript-expanded')]")
                    ck(f"{tag} panel max demotes transcript", st == ["expanded", False], json.dumps(st))
                    # klein (Minimieren-Knopf; Größe-Knopf ist im großen Fenster "Verkleinern")
                    page.click("#vh-opp-dec .vh-wc-min")
                    page.wait_for_timeout(400)
                    d = page.evaluate(BOX_JS, "#vh-opp-dec")
                    body_vis = page.evaluate("() => getComputedStyle(document.querySelector('#vh-opp-dec .vh-opp-body')).display")
                    ck(f"{tag} min header only", bool(d and d["h"] < 60) and body_vis == "none", json.dumps([d, body_vis]))
                    shot(page, f"min-{w}-{theme}")
                    page.click("#vh-opp-dec .vh-wc-min")   # Wiederherstellen
                    page.wait_for_timeout(300)
                    store = page.evaluate("() => JSON.parse(localStorage.getItem('vh-pan-mode-v1') || '{}')")
                    ck(f"{tag} persist", store.get("dec") == "bottom" and set(store) == {"board", "log", "dec", "kanban"}, json.dumps(store))
                    page.evaluate("() => window.vhPanSet('dec', 'expanded')")
                    page.wait_for_timeout(300)
                    # leere Sektion erscheint mit Inhalt
                    _data(page, "operator.status", {"sub": "laptop-01: Docs", "doing": "Changelog", "open": [], "done": []})
                    page.wait_for_timeout(300)
                    bsecs = page.evaluate(SECS_JS, "vh-opp-board")
                    ck(f"{tag} board section appears", "Docs" in bsecs, json.dumps(bsecs, ensure_ascii=False))
                    _data(page, "operator.status", {"sub": "laptop-01: Docs", "doing": "", "open": [], "done": []})
                    page.wait_for_timeout(300)
                    bsecs = page.evaluate(SECS_JS, "vh-opp-board")
                    ck(f"{tag} cleared board section hidden", "Docs" not in bsecs, json.dumps(bsecs, ensure_ascii=False))

                # Auto-Ausblenden: alle offenen entscheiden. Zeiger vorher aus dem Panel (sonst hält es bis
                # 2 s nach dem Verlassen stehen, panel_theme_sort_ui.py)
                page.mouse.move(2, 2)
                for it in _items():
                    if it["state"] == "open":
                        _dec(page, {**it, "state": "decided", "verdict": "yes", "by": "Inhaber", "by_id": "host-x",
                                    "at": time.time(), "locked": True})
                page.wait_for_timeout(3300)
                st = page.evaluate("""() => { const p = document.getElementById('vh-opp-dec'), b = document.getElementById('btn-vh-dec'),
                  n = b.querySelector('.vh-dec-n'); return { hidden: p.hidden, btn: !b.hidden, on: b.classList.contains('on'), badge: !n.hidden,
                  title: b.title, m: window.vhmState ? window.vhmState() : null }; }""")
                ok = st["hidden"] and st["on"] is False and st["badge"] is False and "keine offenen" in st["title"]
                if not phone:
                    ok = ok and st["btn"]
                ck(f"{tag} autohide when none open", ok, json.dumps(st, ensure_ascii=False))
                shot(page, f"empty-{w}-{theme}")
                _dec(page, {"id": "d7", "n": 7, "op": OP, "agent": "Claude Code", "q": "Raster als nächstes bauen?",
                            "options": [], "state": "open", "created": time.time()})
                page.wait_for_timeout(1300)
                st = page.evaluate("() => [document.getElementById('vh-opp-dec').hidden, document.getElementById('btn-vh-dec').classList.contains('on')]")
                dsecs = page.evaluate(SECS_JS, "vh-opp-dec")
                ck(f"{tag} reappears on new open", st == [False, True] and dsecs == ["Claude Code"], json.dumps([st, dsecs], ensure_ascii=False))
                if not phone:
                    mx = page.evaluate("() => window.vhPanMax()")
                    ck(f"{tag} reappears large (remembered)", mx == "dec", json.dumps(mx))
                    shot(page, f"reappear-{w}-{theme}")
                hs = page.evaluate("() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
                ck(f"{tag} no h-scroll", hs <= 0, str(hs))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"maxpanel-FAIL-{tag}.png"))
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
