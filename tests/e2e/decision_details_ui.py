"""E2E (headless Chromium, gemockter LiveKit-Raum wie decision_auto_ui.py): Entscheidungsliste nach Nummer sortiert
und Aufklapp-Details je Frage (Produktentscheidung 21.10.2026: "die Entscheidungsliste muss auf jeden Fall nach der Nummer sortiert
werden"; "ein Details Aufklapppfeil rechts neben dem Text ... wo dann der restliche Kontext zu sehen ist"; "ordentlich
formatiert ... nicht alles einen Kontext zeigen, sondern das, was relevant für den Leser ist").

320 und 390 (Touch, html.vh-phone) dunkel, 1280 dunkel und hell:
  sort      offene Fragen und beantwortete (Block "Beantwortet") je Absender nach Nummer aufsteigend, auch wenn die
            Pakete durcheinander kommen und die spätere Nummer früher beantwortet wurde
  arrow     Pfeil nur an Fragen mit context/faq (#10, #9), keiner an #1/#8 (ohne) und #7 (automatisch erkannt);
            rechts neben dem Fragetext, ganz im Panel, aria-expanded false
  open      Klick bzw. Tippen klappt auf: aria-expanded true, Abschnitte Was / Warum / Bei Ja / Bei Nein als
            hervorgehobene Marken, Fließtext in kurzen Absätzen, Stichpunkte als Liste, FAQ als Frage/Antwort-Liste
  keys      Tastatur: Enter klappt zu, Leertaste wieder auf (Fokus bleibt am Pfeil)
  stable    Update von #10 (neuer Kontext): bleibt aufgeklappt, Reihenfolge unverändert
  xss       HTML in Frage, context und faq erscheint als Text: kein img/script/svg aus den Daten, window.__xss leer
  layout    keine horizontale Scroll-Leiste (Seite und Panel), 0 Console-Errors, Screenshot je Viewport
Lauf: python tests/e2e/decision_details_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import OP, _dec  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

IT = "#vh-opp-dec .vh-dec-it[data-id='{}']"
CTX = ("Was: Der Login-Fix für Kunde Nord.\nWarum: Sessions laufen nach 5 Minuten ab, Kunden fliegen raus.\n"
       "- Tests sind grün\n- Review durch Konrad ist durch\n"
       "Bei Ja: geht jetzt live, Neustart dauert 20 Sekunden. Bei Nein: wartet bis morgen früh.")
FAQ = [{"q": "Was ändert sich für Kunden?", "a": "Nur der Login bleibt länger offen."},
       {"q": "Kann man zurück?", "a": "Ja, Rollback in einer Minute."}]
XSS = '<img src=x onerror="window.__xss=1">'
B = {"op": OP, "agent": "Claude Code", "options": [], "state": "open"}


def _scene(page) -> None:
    now = time.time()
    _setup(page, page.vh_base)
    # durcheinander: #10 vor #8; beantwortet: #13 zuletzt, #11 zuerst (Verlauf früher: neueste Antwort oben)
    _dec(page, {**B, "id": "d10", "n": 10, "q": "Login-Fix heute deployen?", "context": CTX, "faq": FAQ, "created": now - 30})
    _dec(page, {**B, "id": "d8", "n": 8, "q": "Ohne Hintergrund?", "created": now - 50})
    _dec(page, {**B, "id": "d9", "n": 9, "q": XSS + " Frage mit HTML?", "created": now - 40,
                "context": "<script>window.__xss=2</script> Was: <b>fett</b> bleibt Text.",
                "faq": [{"q": "<svg onload=window.__xss=3>?", "a": "<img src=y onerror=window.__xss=4>"}]})
    _dec(page, {**B, "id": "d7", "n": 7, "q": "Automatisch erkannt?", "auto": True, "created": now - 60})
    done = {**B, "state": "decided", "verdict": "yes", "by": "Inhaber", "by_id": "host-x", "locked": True}
    _dec(page, {**done, "id": "d12", "n": 12, "q": "Changelog mitschreiben?", "at": now - 10, "created": now - 20,
                "context": "Was: Changelog.\nBei Ja: kommt in den Release."})
    _dec(page, {**done, "id": "d11", "n": 11, "q": "Zuerst gestellt, zuerst beantwortet?", "at": now - 100, "created": now - 25})
    _dec(page, {**done, "id": "d13", "n": 13, "q": "Zuletzt gestellt, zuletzt beantwortet?", "at": now - 5, "created": now - 15})


STATE = """() => {
  const p = document.querySelector('#vh-opp-dec');
  const main = [...p.querySelectorAll('.vh-opp-body > .vh-opp-sec:not(.vh-grp):not(.vh-dec-done-sec) .vh-dec-it')].map(e => e.dataset.id);
  const done = [...p.querySelectorAll('.vh-dec-done-sec:not(.vh-grp) .vh-dec-it')].map(e => e.dataset.id);
  const arrows = [...p.querySelectorAll('.vh-dec-it')].filter(e => e.querySelector('.vh-dec-more')).map(e => e.dataset.id);
  return { main, done, arrows }; }"""
GEO = """(id) => {
  const it = document.querySelector("#vh-opp-dec .vh-dec-it[data-id='" + id + "']");
  const b = it && it.querySelector('.vh-dec-more'), q = it && it.querySelector('.vh-dec-q'), pan = document.querySelector('#vh-opp-dec');
  const d = it && it.querySelector('.vh-dec-det');
  const r = (e) => { if (!e) return null; const x = e.getBoundingClientRect(); return { l: x.left, r: x.right, t: x.top, b: x.bottom, w: x.width, h: x.height }; };
  const sc = [...pan.querySelectorAll('*')].filter(e => e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).overflowX !== 'visible').length;
  return { exp: b && b.getAttribute('aria-expanded'), ctl: b && b.getAttribute('aria-controls'), label: b && b.getAttribute('aria-label'),
    b: r(b), q: r(q), pan: r(pan), det: d && !d.hidden ? r(d) : null, detId: d && d.id,
    lbls: d ? [...d.querySelectorAll('.vh-dec-lbl')].map(e => e.textContent) : [],
    paras: d ? d.querySelectorAll('.vh-dec-p').length : 0, lis: d ? [...d.querySelectorAll('li')].map(e => e.textContent) : [],
    dt: d ? [...d.querySelectorAll('dt')].map(e => e.textContent) : [], dd: d ? [...d.querySelectorAll('dd')].map(e => e.textContent) : [],
    txt: d ? d.textContent : '', sc, doc: document.documentElement.scrollWidth - window.innerWidth,
    focus: document.activeElement === b }; }"""


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:700]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme in ((320, 640, "dark"), (390, 844, "dark"), (1280, 800, "dark"), (1280, 800, "light")):
            tag, touch = f"{w}-{theme}", w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                      has_touch=touch, is_mobile=touch)
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-dd')) {{ sessionStorage.setItem('vhx-dd', '1'); localStorage.clear(); }}"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            page.vh_base = base
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

            def shot(name, page=page, tag=tag):
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"dec-details-{tag}-{name}.png"))

            def press(sel, page=page, touch=touch):
                loc = page.locator(sel)
                loc.scroll_into_view_if_needed()
                if touch:
                    loc.tap()
                else:
                    loc.click()
                page.wait_for_timeout(350)
            try:
                _scene(page)
                page.evaluate("() => window.vhOppSet('dec', true)")
                if not touch:
                    page.mouse.move(2, 2)
                page.wait_for_timeout(1500)
                press("#vh-opp-dec .vh-dec-done-hd")
                st = page.evaluate(STATE)
                mine = [i for i in st["main"] if i in ("d1", "d2", "d7", "d8", "d9", "d10")]
                ck(f"{tag} sort open", mine == ["d1", "d2", "d7", "d8", "d9", "d10"], json.dumps(st))
                ck(f"{tag} sort done", st["done"] == ["d11", "d12", "d13"], json.dumps(st))
                ck(f"{tag} arrow only with context", set(st["arrows"]) == {"d9", "d10", "d12"}, json.dumps(st))
                g = page.evaluate(GEO, "d10")
                right = bool(g["b"] and g["q"] and g["b"]["l"] >= g["q"]["l"] + g["q"]["w"] * 0.5 and g["b"]["t"] < g["q"]["b"]
                             and g["b"]["r"] <= g["pan"]["r"] + 0.5 and g["b"]["w"] >= (40 if touch else 24) - 0.5)
                ck(f"{tag} arrow right of text", right and g["exp"] == "false" and g["det"] is None and g["ctl"] == g["detId"]
                   and "10" in (g["label"] or ""), json.dumps(g))
                shot("1-closed")
                press(IT.format("d10") + " .vh-dec-more")
                g = page.evaluate(GEO, "d10")
                ck(f"{tag} open", g["exp"] == "true" and g["det"] is not None
                   and g["lbls"][:4] == ["Was", "Warum", "Bei Ja", "Bei Nein"]
                   and g["lis"] == ["Tests sind grün", "Review durch Konrad ist durch"]
                   and g["dt"] == [f["q"] for f in FAQ] and g["dd"] == [f["a"] for f in FAQ], json.dumps(g, ensure_ascii=False))
                ck(f"{tag} details inside panel", bool(g["det"]) and g["det"]["l"] >= g["pan"]["l"] - 0.5
                   and g["det"]["r"] <= g["pan"]["r"] + 0.5 and g["sc"] == 0 and g["doc"] <= 0, json.dumps(g))
                page.locator(IT.format("d10") + " .vh-dec-det").scroll_into_view_if_needed()
                shot("2-open")
                if shot_dir:
                    page.locator("#vh-opp-dec").screenshot(path=str(Path(shot_dir) / f"dec-details-{tag}-panel.png"))
                # Tastatur
                page.focus(IT.format("d10") + " .vh-dec-more")
                page.keyboard.press("Enter")
                page.wait_for_timeout(350)
                g1 = page.evaluate(GEO, "d10")
                page.keyboard.press(" ")
                page.wait_for_timeout(350)
                g2 = page.evaluate(GEO, "d10")
                ck(f"{tag} keys", g1["exp"] == "false" and g1["det"] is None and g2["exp"] == "true" and g2["det"] is not None
                   and g2["focus"], json.dumps([g1["exp"], g2["exp"], g2["focus"]]))
                # stabil bei Update
                _dec(page, {**B, "id": "d10", "n": 10, "q": "Login-Fix heute deployen?", "context": CTX + "\nNeu: Konrad ist erreichbar.",
                            "faq": FAQ, "created": time.time() - 30})
                page.wait_for_timeout(600)
                g = page.evaluate(GEO, "d10")
                st2 = page.evaluate(STATE)
                ck(f"{tag} stable on update", g["exp"] == "true" and "Konrad ist erreichbar" in g["txt"] and st2["main"] == st["main"],
                   json.dumps([st2, g["exp"]]))
                # XSS
                press(IT.format("d9") + " .vh-dec-more")
                x = page.evaluate("""() => { const p = document.querySelector('#vh-opp-dec');
                  return { xss: window.__xss === undefined ? null : window.__xss, img: p.querySelectorAll('img, script, iframe').length,
                    svg: [...p.querySelectorAll('svg')].filter(s => s.getAttribute('onload') !== null).length, b: p.querySelectorAll('.vh-dec-det b:not(.vh-dec-lbl)').length,
                    txt: (document.querySelector("#vh-opp-dec .vh-dec-it[data-id='d9']") || {}).textContent || '' }; }""")
                ck(f"{tag} xss escaped", x["xss"] is None and x["img"] == 0 and x["svg"] == 0 and x["b"] == 0
                   and "<img src=x" in x["txt"] and "<script>" in x["txt"] and "<svg onload" in x["txt"], json.dumps(x))
                shot("3-xss")
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                shot("FAIL")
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
