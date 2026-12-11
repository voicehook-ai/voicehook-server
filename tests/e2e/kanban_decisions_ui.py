"""E2E (headless Chromium, gemockter LiveKit-Raum wie kanban_ui_control_ui.py): Entscheidungen im Kanban (Produktentscheidung 06.11.2026:
"Ich hätte gern die Entscheidungen in den offenen Entscheidungen eingebettet").

390 x 844 (Touch, Handy-Sheet) und 1280 x 800, dunkel:
  owner    Inhaber (delta.kanban da) mit 3 offenen + 2 beantworteten Call-Entscheidungen: Abschnitt "Entscheidungen" im
           Kanban zeigt die 3 offenen (dieselben Karten wie das Call-Board), "Beantwortet (2)" zugeklappt; Kanban-Karte 23
           (Entscheidung d43 steht im Board des Calls) nicht doppelt, "aus früheren Calls (2)" mit Karte 30 und Abschluss 16;
           das alte Panel Entscheidungen bleibt zu, Zahl am Knopf 3
  single   Entscheidungen öffnen das Kanban als Einzelspalte (nur der Abschnitt), Knopf "Ganzes Kanban" -> alle Spalten
  auto     Kanban zu, neue offene Entscheidung -> Einzelspalte (nicht das alte Panel); offenes ganzes Kanban bleibt ganz
  button   Knopf (Handy: Tab) Entscheidungen -> Einzelspalte, Kanban-Knopf -> wieder ganz
  answer   Ja an d1 im Kanban -> nach dem Countdown geht dasselbe Paket raus wie im alten Panel ({id, verdict: yes})
  big      Klick auf Entscheidung d2 -> Großansicht (#vh-lb) mit derselben Karte; Option B dort merkt vor (Countdown),
           noch einmal bricht ab, nichts geht raus; Esc schließt, Kanban bleibt offen
  guest    Gast (kein delta.kanban): altes Panel Entscheidungen geht wie bisher auf, kein Kanban, kein Abschnitt
  layout   Kanban im Bild, nichts ragt aus der Spalte, keine Überlappung, keine waagerechte Seiten-Scrollleiste
  errors   0 Page-/Console-Errors (404 der Attrappe für unbekannte /api/-Routen wie in kanban_ui_control_ui.py ignoriert)
Lauf: cd tests/e2e && uv run -q --with playwright python kanban_decisions_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from kanban_panel_ui import STATES, _cards, _kb  # noqa: E402
from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402

SENT = "() => window._sent.filter(x => x.topic === 'delta.decide').map(x => x.d)"
GEO = """() => {
  const p = document.getElementById('vh-opp-kanban'), h = document.getElementById('vh-kb-dech'), pd = document.getElementById('vh-opp-dec');
  const vis = (e) => !!e && !e.hidden && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().width > 0;
  const r = (e) => { if (!e) return null; const x = e.getBoundingClientRect(); return { l: x.left, t: x.top, r: x.right, b: x.bottom, w: x.width, h: x.height }; };
  const col = p && p.querySelector('.vh-kb-dec-col');
  const its = h ? [...h.querySelectorAll('.vh-dec-it')] : [];
  const dh = h && h.querySelector('.vh-dec-done-hd'), ea = col && col.querySelector('.vh-kb-earlier');
  const cr = col ? col.getBoundingClientRect() : null;
  const parts = col ? [...col.querySelectorAll('.vh-dec-it, .vh-dec-it button, .vh-dec-it input, .vh-kb-card, .vh-kb-earlier, .vh-dec-done-hd')] : [];
  const over = parts.filter(e => { const x = e.getBoundingClientRect(); return x.width > 0 && (x.left < cr.left - 1 || x.right > cr.right + 1); })
    .map(e => e.className + ' ' + Math.round(e.getBoundingClientRect().right) + '>' + Math.round(cr.right));
  const boxes = col ? [...its, ...(ea ? [ea] : []), ...(dh ? [dh] : []), ...col.querySelectorAll('.vh-kb-card')].map(e => [e, e.getBoundingClientRect()]).filter(x => x[1].height > 0) : [];
  const ov = [];
  for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) {
    const a = boxes[i][1], b = boxes[j][1];
    if (boxes[i][0].contains(boxes[j][0]) || boxes[j][0].contains(boxes[i][0])) continue;
    const w = Math.min(a.right, b.right) - Math.max(a.left, b.left), hh = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    if (w > 1 && hh > 1) ov.push(boxes[i][0].className + ' / ' + boxes[j][0].className);
  }
  const bn = document.querySelector('#btn-vh-dec .vh-dec-n');
  return { pan: vis(p), dec: vis(pd), host: !!h, head: col ? col.querySelector('h3').textContent : null,
    n: col ? col.querySelector('.vh-kb-n').textContent : null,
    open: its.filter(e => !e.classList.contains('done')).map(e => e.dataset.id),
    done: its.filter(e => e.classList.contains('done')).map(e => e.dataset.id),
    dh: dh ? [dh.textContent, dh.getAttribute('aria-expanded')] : null, ea: ea ? ea.textContent : null,
    cards: col ? [...col.querySelectorAll('.vh-kb-card')].map(e => e.dataset.nr || ('dc' + e.dataset.dc)) : [],
    over, ov, btnN: bn && !bn.hidden ? bn.textContent : '', doc: document.documentElement.scrollWidth - innerWidth,
    box: r(p), col: r(col), vw: innerWidth, vh: innerHeight,
    kbBtn: vis(document.getElementById('btn-vh-kanban')),
    cols: p ? p.querySelectorAll('.vh-kb-col').length : 0, fullB: vis(p && p.querySelector('.vh-kb-fullb')),
    max: !!p && p.classList.contains('vh-pan-max'),
    decOpen: pd ? pd.querySelectorAll('.vh-dec-it:not(.done)').length : 0 }; }"""
LB = """() => { const lb = document.getElementById('vh-lb');
  const vis = !!lb && !lb.hidden && lb.getBoundingClientRect().width > 0, f = lb && lb.querySelector('.vh-dec-full .vh-dec-it');
  return { vis, id: f ? f.dataset.id : null, t: lb ? (lb.querySelector('.vh-lb-t') || {}).textContent : '',
    opts: f ? f.querySelectorAll('.vh-dec-opt').length : 0, pend: f ? f.querySelectorAll('.vh-dec-opt.pend').length : 0,
    undo: f ? !!f.querySelector('.vh-dec-undo') : false }; }"""


def _items(now: float) -> list[dict]:
    base = {"op": OP, "agent": "Claude Code", "options": [], "state": "open", "created": now - 30}
    done = {**base, "state": "decided", "locked": True, "by": "Inhaber", "answered_via": "click"}
    return [
        {**base, "id": "d1", "n": 1, "q": "Heute noch deployen?"},
        {**base, "id": "d2", "n": 2, "q": "Welche Variante für das Decision Board?", "options": ["Raster 3 Spalten", "2 Spalten"], "rec": 0},
        {**base, "id": "d43", "n": 3, "q": "Darf die neue Begrüßungsmail an die drei Testkonten raus?"},
        {**done, "id": "d4", "n": 4, "q": "Logo dunkel lassen?", "verdict": "yes", "at": now - 200},
        {**done, "id": "d5", "n": 5, "q": "Tests über Nacht?", "verdict": "no", "at": now - 100},
    ]


def _kcards(now: float) -> list[dict]:
    out = _cards(now)
    c30 = {**[c for c in out if c["nr"] == 23][0], "nr": 30, "title": "Preisseite: Jahresrabatt anzeigen?", "topic_key": "t30",
           "decisions": [{"id": "d90", "number": 12, "card_type": "decision", "state": "open", "question": "Jahresrabatt 20 % anzeigen?"}]}
    return out + [c30]


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:900]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h in ((390, 844), (1280, 800)):
            for role in ("owner", "guest"):
                tag, touch = f"{w}-{role}", w < 500
                ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                          has_touch=touch, is_mobile=touch)
                ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-kbd')) { sessionStorage.setItem('vhx-kbd', '1'); localStorage.clear(); }"
                                    " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark'); } catch (_) {}")
                page = ctx.new_page()
                errors: list[str] = []
                page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
                page.on("pageerror", lambda e, errors=errors: errors.append("pageerror " + str(e)))
                _route(page)
                page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

                def shot(name, page=page, tag=tag):
                    if shot_dir:
                        page.screenshot(path=str(Path(shot_dir) / f"kbdec-{tag}-{name}.png"))

                def press(sel, page=page, touch=touch):
                    loc = page.locator(sel).first
                    loc.scroll_into_view_if_needed()
                    loc.tap() if touch else loc.click()
                    page.wait_for_timeout(350)
                def close_lb(page=page, touch=touch):   # Handy: X (keine Taste), sonst Esc
                    if touch:
                        page.locator("#vh-lb .vh-lb-x").tap()
                    else:
                        page.keyboard.press("Escape")
                    page.wait_for_timeout(300)
                try:
                    _start_call(page, base)
                    page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                    _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                    page.evaluate("""() => { window._sent = []; window.lkRoom.localParticipant.publishData = async (d, o) => {
                      window._sent.push({ topic: o && o.topic, d: JSON.parse(new TextDecoder().decode(d)) }); }; }""")
                    if not touch:
                        page.mouse.move(2, 2)
                    now = time.time()
                    if role == "owner":
                        _kb(page, {"op": "reset", "cards": _kcards(now), "states": STATES})
                        page.wait_for_timeout(400)
                    for it in _items(now):
                        _dec(page, it)
                    page.wait_for_timeout(1300)
                    g = page.evaluate(GEO)
                    shot("1-start")
                    if role == "guest":
                        ck(f"{tag} guest: altes Panel geht auf, 3 offen, kein Kanban, kein Abschnitt",
                           g["dec"] and g["decOpen"] == 3 and not g["pan"] and not g["host"] and not g["kbBtn"], json.dumps(g))
                    else:
                        ck(f"{tag} owner: Abschnitt Entscheidungen mit 3 offenen, Beantwortet (2) zu",
                           g["pan"] and not g["dec"] and g["head"] == "Entscheidungen" and g["open"] == ["d1", "d2", "d43"] and g["done"] == []
                           and g["dh"] == ["▸Beantwortet (2)", "false"] and g["n"] == "5", json.dumps(g))
                        ck(f"{tag} single: neue Entscheidungen öffnen das Kanban als Einzelspalte mit Knopf Ganzes Kanban",
                           g["cols"] == 1 and g["fullB"] and (touch or not g["max"]), json.dumps(g))
                        ck(f"{tag} owner: frühere Calls ohne doppelte (Karte 23 weg, 30 und Abschluss 16 da)",
                           g["ea"] == "aus früheren Calls (2)" and g["cards"] == ["30", "dc16"], json.dumps(g))
                        if not touch:
                            ck(f"{tag} owner: Zahl am Knopf Entscheidungen", g["btnN"] == "3", json.dumps(g))
                        # Layout
                        b = g["box"]
                        ck(f"{tag} layout: Kanban im Bild, nichts ragt raus, keine Überlappung",
                           b and b["l"] >= -0.5 and b["r"] <= g["vw"] + 0.5 and not g["over"] and not g["ov"] and g["doc"] <= 0, json.dumps(g))
                        # auto: Kanban zu, neue Entscheidung -> Kanban auf
                        page.evaluate("() => window.vhOppSet('kanban', false)")
                        page.wait_for_timeout(300)
                        closed = page.evaluate(GEO)
                        _dec(page, {"op": OP, "agent": "Claude Code", "options": [], "state": "open", "id": "d6", "n": 6,
                                    "q": "Rückruf-Plan für Samstag freigeben?", "created": time.time() - 2})
                        page.wait_for_timeout(900)
                        g = page.evaluate(GEO)
                        ck(f"{tag} auto: neue Entscheidung öffnet das Kanban als Einzelspalte, nicht das alte Panel",
                           not closed["pan"] and g["pan"] and not g["dec"] and g["open"] == ["d1", "d2", "d43", "d6"] and g["cols"] == 1,
                           json.dumps([closed["pan"], g]))
                        shot("2-auto")
                        # full: Knopf Ganzes Kanban -> alle Spalten (Desktop groß wie sonst)
                        press("#vh-opp-kanban .vh-kb-fullb")
                        g = page.evaluate(GEO)
                        ck(f"{tag} full: Ganzes Kanban zeigt alle Spalten", g["pan"] and g["cols"] >= 4 and not g["fullB"]
                           and (touch or g["max"]) and g["head"] == "Entscheidungen" and len(g["open"]) == 4, json.dumps(g))
                        shot("2b-full")
                        # auto bei offenem ganzen Kanban: bleibt ganz
                        _dec(page, {"op": OP, "agent": "Claude Code", "options": [], "state": "open", "id": "d7", "n": 7,
                                    "q": "Newsletter heute raus?", "created": time.time() - 2})
                        page.wait_for_timeout(900)
                        g = page.evaluate(GEO)
                        ck(f"{tag} auto: offenes ganzes Kanban bleibt ganz", g["pan"] and g["cols"] >= 4 and len(g["open"]) == 5, json.dumps(g))
                        # button: Knopf bzw. Tab Entscheidungen -> Einzelspalte
                        if touch:
                            press("#vhm-tab-dec")
                        else:
                            press("#btn-vh-dec")
                        page.wait_for_timeout(400)
                        g = page.evaluate(GEO)
                        tabk = page.evaluate("() => window.vhmState ? window.vhmState().tab : null") if touch else "kanban"
                        ck(f"{tag} button: Knopf/Tab Entscheidungen zeigt die Einzelspalte",
                           g["pan"] and not g["dec"] and len(g["open"]) == 5 and tabk == "kanban" and g["cols"] == 1 and g["fullB"], json.dumps([tabk, g]))
                        # Kanban-Knopf (Desktop) öffnet danach wieder das ganze Kanban
                        if not touch:
                            page.evaluate("() => window.vhOppSet('kanban', false)")
                            press("#btn-vh-kanban")
                            g2 = page.evaluate(GEO)
                            press("#btn-vh-dec")
                            g3 = page.evaluate(GEO)
                            ck(f"{tag} button: Kanban-Knopf ganz, Entscheidungen-Knopf wieder Einzelspalte",
                               g2["cols"] >= 4 and g2["max"] and g3["cols"] == 1 and not g3["max"], json.dumps([g2, g3]))
                        shot("3-button")
                        # answer: Ja an d1 im Kanban
                        page.evaluate("() => { window._sent = []; }")
                        press("#vh-kb-dech .vh-dec-it[data-id='d1'] .vh-dec-th.yes")
                        page.wait_for_timeout(5800)
                        sent = page.evaluate(SENT)
                        ck(f"{tag} answer: Ja im Kanban -> gleiches Paket wie im alten Panel", sent == [{"id": "d1", "verdict": "yes"}], json.dumps(sent))
                        page.wait_for_timeout(3600)   # Attrappe quittiert nicht: "gesendet" läuft nach 4 s ab und zeichnet neu
                        # big: Klick auf d2 -> Großansicht
                        page.evaluate("() => { window._sent = []; }")
                        press("#vh-kb-dech .vh-dec-it[data-id='d2'] .vh-dec-q")
                        lb = page.evaluate(LB)
                        ck(f"{tag} big: Klick auf Entscheidung -> Großansicht mit derselben Karte",
                           lb["vis"] and lb["id"] == "d2" and lb["opts"] == 2 and lb["t"] == "Entscheidungen #2", json.dumps(lb))
                        shot("4-big")
                        press("#vh-lb .vh-dec-full .vh-dec-opt >> nth=1")
                        lb1 = page.evaluate(LB)
                        shot("5-big-pend")
                        press("#vh-lb .vh-dec-full .vh-dec-opt >> nth=1")
                        lb2 = page.evaluate(LB)
                        page.wait_for_timeout(5500)
                        sent = page.evaluate(SENT)
                        ck(f"{tag} big: Option dort merkt vor, noch einmal bricht ab, nichts geht raus",
                           lb1["pend"] == 1 and lb1["undo"] and lb2["pend"] == 0 and not lb2["undo"] and sent == [], json.dumps([lb1, lb2, sent]))
                        close_lb()
                        g = page.evaluate(GEO)
                        ck(f"{tag} big: Esc bzw. X schließt, Kanban bleibt offen", not page.evaluate(LB)["vis"] and g["pan"], json.dumps(g))
                        # Karte aus früheren Calls öffnet groß wie bisher (#856)
                        press("#vh-opp-kanban .vh-kb-dec-col .vh-kb-card[data-nr='30'] .vh-kb-t")
                        lbk = page.evaluate("() => { const lb = document.getElementById('vh-lb'); const f = lb && lb.querySelector('.vh-kb-full'); return { vis: !!lb && !lb.hidden, nr: f ? f.dataset.nr : null }; }")
                        ck(f"{tag} big: Karte aus früheren Calls öffnet groß", lbk["vis"] and lbk["nr"] == "30", json.dumps(lbk))
                        close_lb()
                        g = page.evaluate(GEO)
                        ck(f"{tag} layout: nach dem Ablauf nichts ragt raus, keine Überlappung", not g["over"] and not g["ov"] and g["doc"] <= 0, json.dumps(g))
                        shot("6-end")
                    errs = [e for e in errors if "favicon" not in e]
                    ck(f"{tag} errors: 0 Page-/Console-Errors", not errs, json.dumps(errs))
                except Exception as e:  # noqa: BLE001
                    ck(f"{tag} Ablauf", False, f"{type(e).__name__}: {e} | {errors[:3]}")
                    shot("error")
                finally:
                    ctx.close()
        browser.close()
    srv.shutdown()
    bad = [r for r in rows if not r[1]]
    for name, ok, detail in rows:
        print(("OK   " if ok else "FAIL ") + name + ("" if ok else "  " + detail))
    print(f"\n{len(rows) - len(bad)}/{len(rows)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
