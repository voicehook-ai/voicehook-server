"""E2E (headless Chromium, gemockter LiveKit-Raum wie max_toolbar_ui.py): Fenster-Punchliste Produktentscheidung 28.10.2026.

  1 voice   Stimmen-Knopf #vh-voice-btn ist klein und sitzt UNTEN in der Pillen-Zeile neben CLI aktiv (voice_btn_pill_ui.py), in 1280/768/390/320 und allen Zuständen (vor dem Call, im Call ohne und mit
            Agent, Mitschrift minimiert / normal / groß): sichtbar, mittig, keine Überlappung mit Chips, Plus-Pille,
            Fensterknöpfen, Klick öffnet die Stimmenwahl.
  2 order   Fensterknöpfe rechts oben bei ALLEN Fenstern (Statusboard, Aktivität, Entscheidungen, Mitschrift, Karten)
            in derselben Reihenfolge Minimieren, Größe, Schließen, gleicher Abstand zum rechten Rand und zwischen den Knöpfen.
  3 state   Zustandslogik: normal = Minimieren + Vergrößern; groß = Minimieren + Verkleinern; minimiert = Wiederherstellen
            + Vergrößern (kein Minimieren). Je Klick neuer Zustand, Symbol (data-act) und aria-label/title ändern sich;
            DE und EN. Größen-Knopf zeigt die NÄCHSTE Aktion. Doppelklick auf die Titelleiste = groß/zurück.
  4 reach   Maximiertes Fenster: Kopfzeile (Knopfreihe), Stimmen-Knopf und eigene Fensterknöpfe bleiben frei (elementFromPoint),
            Klick auf Knopf eines anderen Fensters stellt zurück (#753) und zeigt es vorn.
  5 drag    Kachel-/Anordnen-Knöpfe sind weg; Ziehen am Titel (Maus und Touch via CDP) tauscht den Platz, Anordnung überlebt Reload (vh-tiles-v1),
            Fenster bleiben bei Verkleinerung (1280 -> 768 -> 390 -> 320) im Sichtfeld; Titelleiste touch-action none (Touch).
Positivkontrolle: ein absichtlich verdeckender Kasten wird erkannt. 0 Console-Errors, keine horizontale Scrollbar.
Screenshots punchlist-*.png in shot_dir.
Lauf: uv run -q --with playwright python tests/e2e/window_controls_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import API, _route, _serve  # noqa: E402
from panel_max_ui import HELPERS, OP, _data, _dec, _items  # noqa: E402
from voice_window_ui import CATALOG  # noqa: E402

API.setdefault("/api/voices", {"voices": []})
API.setdefault("/api/room/watch-interval", {"minutes": 15})
ROOM = "calm-ember-tide-XTWQ"
ARGS = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"]
INIT = ("try { if (!sessionStorage.getItem('vhx-wc')) { sessionStorage.setItem('vhx-wc', '1'); localStorage.clear(); }"
        " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark');"
        " localStorage.setItem('vh-purpose-dismissed-v1', '1'); } catch (_) {}")
T = {  # erwartete Texte
    "de": {"min": "Minimieren", "restore": "Wiederherstellen", "max": "Vergrößern", "shrink": "Verkleinern"},
    "en": {"min": "Minimize", "restore": "Restore", "max": "Enlarge", "shrink": "Shrink"},
}
WINS = {  # Fenster -> (min, size, close, Kopf)
    "board": ("#vh-opp-board .vh-wc-min", "#vh-opp-board .vh-wc-size", "#vh-opp-board .vh-opp-x", "#vh-opp-board .vh-opp-hd"),
    "log": ("#vh-opp-log .vh-wc-min", "#vh-opp-log .vh-wc-size", "#vh-opp-log .vh-opp-x", "#vh-opp-log .vh-opp-hd"),
    "dec": ("#vh-opp-dec .vh-wc-min", "#vh-opp-dec .vh-wc-size", "#vh-opp-dec .vh-opp-x", "#vh-opp-dec .vh-opp-hd"),
    "wrap": ("#vh-tr-min", "#vh-tr-mode", None, "#vh-presence"),
    "cards": (None, "#vh-cards-mode", "#vh-cards-x", "#vh-cards .vh-cards-hd"),
}
BOX = """(sel) => { const e = document.querySelector(sel); if (!e) return null; const cs = getComputedStyle(e);
  if (e.hidden || cs.display === 'none' || cs.visibility === 'hidden') return null;
  const r = e.getBoundingClientRect(); if (!r.width || !r.height) return null;
  return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height, cx: (r.left + r.right) / 2, cy: (r.top + r.bottom) / 2 }; }"""
FREE = """(sel) => { const e = document.querySelector(sel); if (!e || e.hidden || !e.getClientRects().length) return 'hidden';
  const r = e.getBoundingClientRect();
  if (r.left < -1 || r.top < -1 || r.right > innerWidth + 1 || r.bottom > innerHeight + 1) return 'offscreen';
  const t = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return e.contains(t) ? 'free' : 'covered by ' + (t ? (t.id || String(t.className).slice(0, 40) || t.tagName) : 'nothing'); }"""
WSTATE = """(k) => k === 'wrap' ? (document.body.classList.contains('vh-transcript-expanded') ? 'expanded' : document.body.classList.contains('vh-transcript-min') ? 'min' : 'bottom')
  : k === 'cards' ? (document.getElementById('vh-cards').classList.contains('vh-cards-max') ? 'expanded' : 'bottom') : window.vhPanMode(k)"""


def ov(a: dict | None, b: dict | None) -> float:
    if not a or not b:
        return 0.0
    return max(0.0, min(a["r"], b["r"]) - max(a["l"], b["l"])) * max(0.0, min(a["b"], b["b"]) - max(a["t"], b["t"]))


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.mouse.move(2, 2)
            page.screenshot(path=str(Path(shot_dir) / f"punchlist-{name}.png"))

    def join(page, lang: str, agent: bool = True, full: bool = True) -> None:
        page.goto(base + f"/r/{ROOM}?go=1" + ("&lang=en" if lang == "en" else ""))
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        if not agent:
            page.wait_for_timeout(500)
            return
        page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_test1')")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.micOn", timeout=5000)
        if not full:
            page.wait_for_timeout(500)
            return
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

    def new_page(browser, w: int, h: int, lang: str):
        kw = {"is_mobile": True, "has_touch": True} if w < 500 else {}
        ctx = browser.new_context(permissions=["microphone"], locale="en-US" if lang == "en" else "de-DE",
                                  viewport={"width": w, "height": h}, **kw)
        ctx.add_init_script(INIT)
        page = ctx.new_page()
        errs: list[str] = []
        page.on("console", lambda m, errs=errs: errs.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e, errs=errs: errs.append(str(e)))
        _route(page)
        page.route("**/api/voices", lambda r: r.fulfill(status=200, body=json.dumps(CATALOG), content_type="application/json"))
        return ctx, page, errs

    # ── 1 voice: fester Platz ────────────────────────────────────────────────────────────────────────────────────────────
    def voice_pos(page, phone: bool) -> dict:
        return page.evaluate("""(phone) => {
          const r = (e) => { if (!e || e.hidden) return null; const cs = getComputedStyle(e); if (cs.display === 'none') return null;
            const b = e.getBoundingClientRect(); return b.width ? { l: b.left, t: b.top, r: b.right, b: b.bottom, cx: (b.left + b.right) / 2 } : null; };
          const q = (s) => r(document.querySelector(s));
          const btn = q('#vh-voice-btn'), pres = q('#vh-presence'), wrap = q('#vh-transcript-wrap');
          const t = btn && document.elementFromPoint((btn.l + btn.r) / 2, (btn.t + btn.b) / 2);
          return { btn, pres, wrap, free: !!t && !!t.closest('#vh-voice-btn'), vw: innerWidth, vh: innerHeight,
            others: ['#vh-pres-plus', '#vh-tr-ctl', '#vh-mode-row', '#vh-presence .vh-pres-chip[data-slot="agent"]', '#vh-presence .vh-pres-chip[data-slot="user"]',
              '#vh-presence .vh-pres-chip[data-slot="voice-ai"]', '#vh-pres-add'].map(s => [s, q(s)]),
            sx: document.documentElement.scrollWidth > innerWidth + 1 }; }""", phone)

    def check_voice(page, tag: str, phone: bool, ref: dict) -> None:
        # Ort seit 29.10.: klein UNTEN in der Pillen-Zeile (neben "CLI aktiv"), Details in voice_btn_pill_ui.py
        v = voice_pos(page, phone)
        b = v["btn"]
        ck(f"{tag}: voice button visible and not covered", bool(b) and v["free"] and b["l"] >= 0 and b["r"] <= v["vw"] and b["b"] <= v["vh"], json.dumps(v)[:300])
        if not b:
            return
        ck(f"{tag}: voice button compact", (b["b"] - b["t"]) <= 30 and (b["r"] - b["l"]) < v["vw"] * 0.7, json.dumps(b))
        if v["wrap"] and v["pres"]:
            ck(f"{tag}: voice button below the chip row", b["t"] >= v["pres"]["b"] - 1, f"{b['t']} vs {v['pres']['b']}")
        hit = [(s, round(ov(b, o))) for s, o in v["others"] if o and ov(b, o) > 1]
        ck(f"{tag}: voice button overlaps nothing", not hit, json.dumps(hit))
        ck(f"{tag}: no h-scroll", not v["sx"])

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=ARGS)
        for w, h in ((1280, 800), (768, 800), (390, 844), (320, 700)):
            phone = w < 500
            tag = f"{w}"
            ref: dict = {}
            ctx, page, errs = new_page(browser, w, h, "de")
            try:
                page.goto(base + "/")
                page.wait_for_selector("#vh-voice-btn:not([hidden])", timeout=8000)
                page.wait_for_timeout(600)
                check_voice(page, f"1 {tag} before call", phone, ref)
                shot(page, f"1-nachher-{tag}-vorcall")
                page.click("#vh-voice-btn")
                page.wait_for_selector("#vh-vw:not([hidden]) .vh-vw-row", timeout=5000)
                ck(f"1 {tag} before call: click opens voice window", True)
                page.keyboard.press("Escape")
                join(page, "de", agent=False)
                check_voice(page, f"1 {tag} call without agent", phone, ref)
                shot(page, f"1-nachher-{tag}-call")
                join(page, "de", agent=True, full=True)
                check_voice(page, f"1 {tag} call with agent", phone, ref)
                if not phone:
                    for st in ("min", "bottom", "expanded"):
                        page.evaluate(f"() => window.vhTranscriptSet('{st}')")
                        page.wait_for_timeout(500)
                        check_voice(page, f"1 {tag} call transcript={st}", phone, ref)
                        if st == "min":
                            shot(page, f"1-nachher-{tag}-call-min")
                    page.evaluate("() => window.vhTranscriptSet('bottom')")
                    page.wait_for_timeout(300)
                page.click("#vh-voice-btn", timeout=3000)
                page.wait_for_selector("#vh-vw:not([hidden]) .vh-vw-row", timeout=5000)
                ck(f"1 {tag} in call: click opens voice window", True)
                shot(page, f"1-nachher-{tag}-call-agent")
                page.keyboard.press("Escape")
                bad = [e for e in errs if "favicon" not in e]
                ck(f"1 {tag} console errors", not bad, "; ".join(bad[:3]))
            except Exception as e:  # noqa: BLE001
                ck(f"1 {tag} run", False, repr(e))
            ctx.close()

        # ── 2/3 Fensterknöpfe: Reihenfolge, Zustände, DE/EN ──────────────────────────────────────────────────────────────
        for lang in ("de", "en"):
            for w, h in ((1280, 800), (768, 800)):
                tag = f"{w}-{lang}"
                ctx, page, errs = new_page(browser, w, h, lang)
                try:
                    join(page, lang)
                    page.evaluate("() => { ['board','log','dec'].forEach(k => window.vhOppSet(k, true)); }")
                    page.wait_for_timeout(500)
                    t = T[lang]
                    page.evaluate("() => { window.vhTranscriptSet('bottom'); ['board','log','dec'].forEach(k => window.vhPanSet(k, 'bottom')); window.vhCardsSetMax(false, true); window.vhCardsOpen(true); }")
                    page.wait_for_timeout(500)
                    # 2: Reihenfolge und Abstände
                    pos = {}
                    for k, (smn, ssz, scl, shd) in WINS.items():
                        pos[k] = {"min": page.evaluate(BOX, smn) if smn else None, "size": page.evaluate(BOX, ssz),
                                  "x": page.evaluate(BOX, scl) if scl else None, "hd": page.evaluate(BOX, shd)}
                    for k, p in pos.items():
                        ordered = p["size"] is not None and (p["min"] is None or p["min"]["r"] <= p["size"]["l"]) and (p["x"] is None or p["size"]["r"] <= p["x"]["l"])
                        ck(f"2 {tag} {k}: order min, size, close", ordered, json.dumps(p)[:300])
                        if k != "cards":
                            ck(f"2 {tag} {k}: has minimize button", p["min"] is not None)
                    # gemeinsame Stelle: Abstand Größe -> X und Mitte zu X bei allen Panels gleich; Mitschrift: rechts im Kopf
                    gaps = {k: round(p["x"]["l"] - p["size"]["r"], 1) for k, p in pos.items() if p["x"] and k != "cards"}
                    ck(f"2 {tag} panels: same gap size->close", len(set(gaps.values())) == 1, json.dumps(gaps))
                    mins = {k: round(p["size"]["l"] - p["min"]["r"], 1) for k, p in pos.items() if p["min"]}
                    ck(f"2 {tag} all windows: same gap min->size", max(mins.values()) - min(mins.values()) <= 1.5, json.dumps(mins))
                    ck(f"2 {tag} all windows: same button size", len({(round(p["size"]["w"]), round(p["size"]["h"])) for p in pos.values()}) == 1,
                       json.dumps({k: [p["size"]["w"], p["size"]["h"]] for k, p in pos.items()}))
                    rd = {k: round(p["hd"]["r"] - (p["x"] or p["size"])["r"], 1) for k, p in pos.items() if k not in ("wrap",)}
                    ck(f"2 {tag} panels/cards: close/size at the right edge of the title bar", max(rd.values()) < 24, json.dumps(rd))
                    ck(f"2 {tag} no tile/arrange buttons", page.evaluate("() => !document.querySelector('.vh-tile-btn, #vh-tile-wbtn') && ![...document.querySelectorAll('.vh-dock-b, #vh-dock-wbtn')].some(b => b.getClientRects().length)"))
                    shot(page, f"2-nachher-{tag}")
                    page.evaluate("() => window.vhCardsOpen(false)")
                    # 3: Zustandslogik je Fenster (Cards nur Größe)
                    for k in ("board", "log", "dec", "wrap"):
                        smn, ssz, scl, shd = WINS[k]
                        page.evaluate("(k) => { window.vhCardsOpen(false); }", k)

                        def snap(smn=smn, ssz=ssz, k=k, page=page):   # Schleifenwerte binden
                            return page.evaluate("""([a, b, kk]) => { const f = (s) => { const e = document.querySelector(s); return e ? { act: e.dataset.act, title: e.title, aria: e.getAttribute('aria-label'),
                              svg: e.innerHTML.length } : null; }; return { min: f(a), size: f(b), st: (""" + WSTATE + """)(kk) }; }""", [smn, ssz, k])

                        def expect(st: str, mn_act: str, sz_act: str, what: str, t=t, tag=tag, k=k, snap=snap) -> None:
                            s = snap()
                            ok = (s["st"] == st and s["min"]["act"] == mn_act and s["size"]["act"] == sz_act
                                  and s["min"]["title"] == t["restore" if mn_act == "restore" else "min"]
                                  and s["size"]["title"] == t["shrink" if sz_act == "shrink" else "max"]
                                  and t["restore" if mn_act == "restore" else "min"] in s["min"]["aria"]
                                  and t["shrink" if sz_act == "shrink" else "max"] in s["size"]["aria"])
                            ck(f"3 {tag} {k}: {what}", ok, json.dumps(s))

                        page.evaluate("() => { window.vhTranscriptSet('bottom'); ['board','log','dec'].forEach(q => window.vhPanSet(q, 'bottom')); }")
                        page.wait_for_timeout(250)
                        expect("bottom", "min", "max", "normal shows Minimize + Enlarge")
                        page.click(ssz)
                        page.wait_for_timeout(300)
                        expect("expanded", "min", "shrink", "after Enlarge: Minimize + Shrink (no Enlarge)")
                        page.click(ssz)
                        page.wait_for_timeout(300)
                        expect("bottom", "min", "max", "Shrink goes back to normal")
                        page.click(smn)
                        page.wait_for_timeout(300)
                        expect("min", "restore", "max", "minimized shows Restore + Enlarge (no Minimize)")
                        page.click(ssz)
                        page.wait_for_timeout(300)
                        expect("expanded", "min", "shrink", "minimized -> Enlarge gives large")
                        page.click(smn)
                        page.wait_for_timeout(300)
                        expect("min", "restore", "max", "large -> Minimize gives minimized")
                        page.click(smn)
                        page.wait_for_timeout(300)
                        expect("bottom", "min", "max", "Restore gives normal")
                        # Doppelklick Titelleiste (Lage nach jedem Wechsel neu messen: das Fenster zieht um)
                        def dbl(shd=shd, k=k, page=page) -> None:
                            page.wait_for_timeout(450)
                            hd = page.evaluate(BOX, shd)
                            page.mouse.dblclick(*((hd["l"] + 24, hd["cy"]) if k != "wrap" else (hd["l"] + 6, hd["t"] + 4)))
                            page.wait_for_timeout(350)
                        dbl()
                        st1 = page.evaluate(WSTATE, k)
                        dbl()
                        st2 = page.evaluate(WSTATE, k)
                        ck(f"3 {tag} {k}: double click on title bar toggles large/normal", st1 == "expanded" and st2 == "bottom", f"{st1} {st2}")
                        page.evaluate("() => { window.vhTranscriptSet('bottom'); ['board','log','dec'].forEach(q => window.vhPanSet(q, 'bottom')); }")
                    # Karten: nur Größe, Aktion = nächste
                    page.evaluate("() => { window.vhCardsSetMax(false, true); window.vhCardsOpen(true); }")
                    page.wait_for_timeout(300)
                    c0 = page.evaluate("() => { const e = document.getElementById('vh-cards-mode'); return [e.dataset.act, e.title]; }")
                    page.click("#vh-cards-mode")
                    page.wait_for_timeout(250)
                    c1 = page.evaluate("() => { const e = document.getElementById('vh-cards-mode'); return [e.dataset.act, e.title, document.getElementById('vh-cards').classList.contains('vh-cards-max')]; }")
                    ck(f"3 {tag} cards: size button shows next action", c0 == ["max", t["max"]] and c1 == ["shrink", t["shrink"], True], json.dumps([c0, c1]))
                    page.evaluate("() => window.vhCardsOpen(false)")
                    bad = [e for e in errs if "favicon" not in e]
                    ck(f"2/3 {tag} console errors", not bad, "; ".join(bad[:3]))
                except Exception as e:  # noqa: BLE001
                    ck(f"2/3 {tag} run", False, repr(e))
                ctx.close()

        # ── 4 reach: maximiertes Fenster blockiert nie ───────────────────────────────────────────────────────────────────
        for w, h in ((1280, 800), (768, 800), (390, 844), (320, 700)):
            tag = f"{w}"
            phone = w < 500
            ctx, page, errs = new_page(browser, w, h, "de")
            try:
                join(page, "de")
                bar = ["#btn-vh-tr", "#btn-vh-board", "#btn-vh-log", "#btn-vh-dec"] if not phone else ["#vhm-morebtn", "#vhm-lang"]
                page.evaluate("() => { ['board','log','dec'].forEach(k => window.vhOppSet(k, true)); }")
                page.evaluate("() => { window.vhCardsOpen(false); window.vhTranscriptSet('bottom'); ['board','log','dec'].forEach(k => window.vhPanSet(k, 'bottom')); }")
                page.wait_for_timeout(400)
                page.evaluate("() => { const d = document.createElement('div'); d.id = 'wc-cover'; d.style.cssText = 'position:fixed;inset:0;z-index:99999'; document.body.appendChild(d); }")
                cov = [page.evaluate(FREE, s) for s in bar]
                page.evaluate("() => document.getElementById('wc-cover').remove()")
                ck(f"4 {tag} control: cover box detected", all(c.startswith("covered") or c == "hidden" for c in cov) and any(c.startswith("covered") for c in cov), json.dumps(cov))
                if phone:
                    ck(f"4 {tag} phone: head buttons free", all(page.evaluate(FREE, s) == "free" for s in bar), json.dumps([page.evaluate(FREE, s) for s in bar]))
                    page.evaluate("() => { window.vhCardsSetMax(true, true); window.vhCardsOpen(true); }")
                    page.wait_for_timeout(300)
                    ck(f"4 {tag} phone: cards max, X free", page.evaluate(FREE, "#vh-cards-x") == "free")
                    page.evaluate("() => window.vhCardsOpen(false)")
                    if page.evaluate(BOX, "#vh-voice-btn"):
                        ck(f"4 {tag} phone: voice button free", page.evaluate(FREE, "#vh-voice-btn") == "free")
                else:
                    # Einblendung (Toast) liegt oben mittig und darf die Knopfreihe nicht blockieren (breite Texte reichen bei 768 über Knöpfe)
                    page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); t.textContent = 'Claude Code: Tests Lauf 14 mit einem deutlich längeren Text, damit die Einblendung breit wird'; t.hidden = false; }")
                    page.wait_for_timeout(200)
                    tb = page.evaluate(BOX, "#vh-tuo-toast")
                    btns = {s: page.evaluate(BOX, s) for s in bar}
                    overlap = [s for s, b in btns.items() if b and tb and ov(tb, b) > 1]
                    ck(f"4 {tag} toast: positive control, toast geometrically covers toolbar buttons" if w <= 900 else f"4 {tag} toast visible", bool(tb) and (bool(overlap) or w > 900), json.dumps([tb, overlap]))
                    ck(f"4 {tag} toast: toolbar buttons stay hit-testable under the toast", all(page.evaluate(FREE, s) == "free" for s in bar), json.dumps({s: page.evaluate(FREE, s) for s in bar}))
                    if overlap:
                        c0 = page.evaluate(BOX, "#btn-vh-board")
                        before = page.evaluate("() => !document.getElementById('vh-opp-board').hidden")
                        page.mouse.click(c0["cx"], c0["cy"])
                        page.wait_for_timeout(400)
                        after = page.evaluate("() => !document.getElementById('vh-opp-board').hidden")
                        ck(f"4 {tag} toast: click on a covered toolbar button works", before != after, f"{before}->{after}")
                        page.mouse.click(c0["cx"], c0["cy"])
                        page.wait_for_timeout(300)
                    page.evaluate("() => { document.getElementById('vh-tuo-toast').hidden = true; }")
                    for mx in ("wrap", "board", "log", "dec"):
                        page.evaluate("() => { window.vhCardsOpen(false); window.vhTranscriptSet('bottom'); ['board','log','dec'].forEach(k => { window.vhPanSet(k, 'bottom'); window.vhOppSet(k, true); }); }")
                        page.wait_for_timeout(250)
                        page.evaluate("(k) => { if (k === 'wrap') window.vhTranscriptSet('expanded'); else window.vhPanSet(k, 'expanded'); }", mx)
                        page.wait_for_timeout(450)
                        fr = {s: page.evaluate(FREE, s) for s in bar}
                        ck(f"4 {tag} max={mx}: top button row free", all(v == "free" for v in fr.values()), json.dumps(fr))
                        own = WINS[mx]
                        fo = {s: page.evaluate(FREE, s) for s in own[:3] if s}
                        ck(f"4 {tag} max={mx}: own window buttons free", all(v == "free" for v in fo.values()), json.dumps(fo))
                        if mx == "wrap" and page.evaluate(BOX, "#vh-voice-btn"):
                            ck(f"4 {tag} max=wrap: voice button free + opens", page.evaluate(FREE, "#vh-voice-btn") == "free")
                        # Klick auf Knopf eines anderen Fensters: maximiertes zurück, anderes vorn
                        other = "#btn-vh-board" if mx != "board" else "#btn-vh-log"
                        okey = "board" if mx != "board" else "log"
                        c = page.evaluate(BOX, other)
                        page.mouse.click(c["cx"], c["cy"])
                        page.wait_for_timeout(500)
                        stm = page.evaluate(WSTATE, mx)
                        front = page.evaluate(FREE, f"#vh-opp-{okey} .vh-opp-hd")
                        ck(f"4 {tag} max={mx} -> click {okey} button: restored, {okey} in front", stm != "expanded" and front == "free", f"{stm} {front}")
                        if mx == "wrap":
                            shot(page, f"4-nachher-{tag}-wrapmax")
                bad = [e for e in errs if "favicon" not in e]
                ck(f"4 {tag} console errors", not bad, "; ".join(bad[:3]))
            except Exception as e:  # noqa: BLE001
                ck(f"4 {tag} run", False, repr(e))
            ctx.close()

        # ── 5 drag: Ziehen, Merken, im Sichtfeld ─────────────────────────────────────────────────────────────────────────
        ctx, page, errs = new_page(browser, 1280, 800, "de")
        try:
            join(page, "de")
            page.evaluate("() => { ['board','log','dec'].forEach(k => window.vhOppSet(k, true)); window.vhTiles.setPreset('bigmid'); }")
            page.wait_for_timeout(500)
            m0 = page.evaluate("() => window.vhTiles.info().map")
            slots = page.evaluate("() => window.vhTiles.slots()")
            tgt = [x for x in slots if x["s"] == m0["board"]][0]
            hb = page.evaluate(BOX, "#vh-opp-log .vh-opp-ttl")
            ck("5 title bar draggable by touch (touch-action none)", page.evaluate("() => getComputedStyle(document.querySelector('#vh-opp-log .vh-opp-hd')).touchAction") == "none")
            page.mouse.move(hb["l"] + 10, hb["cy"])
            page.mouse.down()
            page.mouse.move(hb["l"] + 40, hb["t"] + 30, steps=4)
            page.mouse.move(tgt["l"] + tgt["w"] / 2, tgt["t"] + tgt["h"] / 2, steps=8)
            page.mouse.up()
            page.wait_for_timeout(500)
            m1 = page.evaluate("() => window.vhTiles.info().map")
            ck("5 drag on title swaps place", m1["log"] == m0["board"] and m1["board"] == m0["log"], json.dumps([m0, m1]))
            shot(page, "5-nachher-1280-drag")
            stored = page.evaluate("() => { try { return JSON.parse(localStorage.getItem('vh-tiles-v1')); } catch (_) { return null; } }")
            ck("5 arrangement stored", bool(stored), json.dumps(stored)[:200])
            join(page, "de")
            page.evaluate("() => { ['board','log','dec'].forEach(k => window.vhOppSet(k, true)); }")
            page.wait_for_timeout(600)
            m2 = page.evaluate("() => window.vhTiles.info().map")
            ck("5 arrangement survives reload", m2["log"] == m1["log"] and m2["board"] == m1["board"], json.dumps([m1, m2]))
            # Transkript am Kopf ziehen
            slots = page.evaluate("() => window.vhTiles.slots()")
            mid = [x for x in slots if x["s"] == "m"][0]
            hw = page.evaluate(BOX, "#vh-presence")
            page.mouse.move(hw["l"] + 6, hw["t"] + 4)
            page.mouse.down()
            page.mouse.move(mid["l"] + mid["w"] / 2, mid["t"] + mid["h"] / 2, steps=10)
            page.mouse.up()
            page.wait_for_timeout(500)
            m3 = page.evaluate("() => window.vhTiles.info().map")
            ck("5 transcript draggable at its title bar", m3["wrap"] != m2["wrap"], json.dumps([m2, m3]))
            # Verkleinern: alle sichtbaren Fenster bleiben im Sichtfeld
            for vw_, vh_ in ((1280, 800), (900, 800), (768, 800), (700, 800), (600, 800), (390, 844), (320, 700)):
                page.set_viewport_size({"width": vw_, "height": vh_})
                page.wait_for_timeout(500)
                with contextlib.suppress(Exception):   # Raster rechnet nach dem Resize verzögert neu (unter Last bis ~2 s): bis zum Ende warten
                    page.wait_for_function("""() => ['vh-opp-board','vh-opp-log','vh-opp-dec','vh-transcript-wrap'].every(id => { const e = document.getElementById(id);
                      if (!e || e.hidden || getComputedStyle(e).display === 'none') return true; const r = e.getBoundingClientRect(); return !r.width || (r.left >= -1 && r.right <= innerWidth + 1); })""", timeout=3000)
                out = page.evaluate("""() => ['vh-opp-board','vh-opp-log','vh-opp-dec','vh-transcript-wrap'].map(id => { const e = document.getElementById(id); if (!e || e.hidden) return null;
                  const cs = getComputedStyle(e); if (cs.display === 'none') return null; const r = e.getBoundingClientRect(); if (!r.width) return null;
                  return [id, Math.round(r.left), Math.round(r.right), innerWidth, r.left >= -1 && r.right <= innerWidth + 1]; }).filter(x => x && !x[4])""")
                ck(f"5 resize {vw_}: windows stay in view", not out, json.dumps(out))
            bad = [e for e in errs if "favicon" not in e]
            ck("5 console errors", not bad, "; ".join(bad[:3]))
        except Exception as e:  # noqa: BLE001
            ck("5 run", False, repr(e))
        ctx.close()
        # Touch-Ziehen am Titel (Tablet 1024 px, echte Touch-Ereignisse über CDP)
        kw = {"has_touch": True}
        ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1024, "height": 768}, **kw)
        ctx.add_init_script(INIT)
        page = ctx.new_page()
        errs = []
        page.on("console", lambda m, errs=errs: errs.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e, errs=errs: errs.append(str(e)))
        _route(page)
        try:
            join(page, "de")
            page.evaluate("() => { ['board','log','dec'].forEach(k => window.vhOppSet(k, true)); window.vhTiles.setPreset('bigmid'); }")
            page.wait_for_timeout(500)
            m0 = page.evaluate("() => window.vhTiles.info().map")
            slots = page.evaluate("() => window.vhTiles.slots()")
            tgt = [x for x in slots if x["s"] == m0["board"]][0]
            hb = page.evaluate(BOX, "#vh-opp-log .vh-opp-ttl")
            cdp = ctx.new_cdp_session(page)
            x0, y0 = hb["l"] + 10, hb["cy"]
            x1, y1 = tgt["l"] + tgt["w"] / 2, tgt["t"] + tgt["h"] / 2
            cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x0, "y": y0}]})
            for i in range(1, 13):
                cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x0 + (x1 - x0) * i / 12, "y": y0 + (y1 - y0) * i / 12}]})
                page.wait_for_timeout(20)
            cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            page.wait_for_timeout(500)
            m1 = page.evaluate("() => window.vhTiles.info().map")
            ck("5 touch drag on title swaps place", m1["log"] == m0["board"] and m1["board"] == m0["log"], json.dumps([m0, m1]))
            bad = [e for e in errs if "favicon" not in e]
            ck("5 touch console errors", not bad, "; ".join(bad[:3]))
        except Exception as e:  # noqa: BLE001
            ck("5 touch run", False, repr(e))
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
