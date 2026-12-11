"""E2E (headless Chromium, gemockter LiveKit-Raum): schmale Fenster einspaltig, Anordnung übersteht Resize.

Produktentscheidung 23.10.2026 live (Call, Desktop-Chrome, Fenster ca. 700 px): Teilnehmer-Spalte links abgeschnitten,
Mitschrift zu einem schmalen Streifen gequetscht, Entscheidungen über der Mitschrift, "9+" über dem Titel,
schwarze Leerfläche, Panels lassen sich nicht verschieben. Dazu (Router, zwei Belege): Fenster schmal und
wieder groß -> Entscheidungen von allein zu; danach öffnet der Entscheidungs-Knopf sie nicht mehr.

Raum: Mensch, Delta, Operator "Claude Code" plus 10 Agenten (lange Namen bis 40 Zeichen), 14 Mitschrift-
Zeilen, 11 offene Entscheidungen (6 mit drei Optionen, Knopf "9+"), Statusboard, Aktivität, Takt.

Teil 1, je Breite (600/700/800/1024 hell und dunkel, 320/390/1280/1920 dunkel, 1024 x 640 und 800 x 640 mit
Zoom 125 % per deviceScaleFactor), Mitschrift mittel und groß:
  - kein horizontaler Scroll; jede sichtbare Box (Knöpfe, Panels, Mitschrift, Chips, Pill "+", Takt, Options-
    Pills, Uhrzeit) liegt horizontal im Viewport (sichtbarer Teil, Schnitt mit scrollenden Vorfahren)
  - keine Überlappung zwischen den Panels und der Mitschrift (Desktop)
  - Einspalten-Fall (Desktop unter 768 px): Mitschrift >= 90 % der Fensterbreite
  - letzte Uhrzeit der Mitschrift ganz sichtbar; Options-Pills ganz im Entscheidungs-Panel
  - Titel nicht verdeckt: kein Kopf-Knopf überdeckt #label, elementFromPoint über dem Titel trifft keinen Knopf
  - Pill "+" sichtbar und per elementFromPoint klickbar; offene Panels nie ausgeblendet (vh-dock-parked)
  - 0 Console-Errors
Teil 2, Live-Resize in einem Lauf (page.set_viewport_size), offen: Entscheidungen, Mitschrift, Statusboard:
  A  eigene Anordnung (Viertel: Mitschrift oben links, Entscheidungen oben rechts, Statusboard unten rechts),
     1280 -> 700 -> 1280, dann 1280 -> 1024 -> 800 -> 700 -> 600 -> 1280
  B  Standard-Anordnung 1920 -> 700 -> 1920 und 1920 -> 600 -> 1920 (1920 x 1080)
  C  nach A: Neuladen bei 700, dann 1280
  Je Schritt: offene Panels gleich, Entscheidungen sichtbar, nichts überlappt, nichts außerhalb, gespeicherter
  Zustand (vh-tiles-v1, vh-dock-v1, vh-opp-v1, vh-pan-mode-v1) unverändert; schmal: Reihenfolge aus der Anordnung
  (links vor rechts, oben vor unten) und stabil; zurück breit: Zuordnung und Boxen wie vorher (+-2 px);
  Klick auf den Entscheidungs-Knopf nach dem Resize schließt bzw. öffnet die Entscheidungen (zweiter Klick zeigt
  sie in ihrem Slot) und verschiebt die Mitschrift nicht.
Lauf: uv run --with playwright python tests/e2e/narrow_layout_ui.py [shot_dir]
(Exit 0 = grün; auf origin/main ROT.)
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from chip_row_axis import _join  # noqa: E402
from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402

AG = [(f"ag-{i}-x{i}", n, "m") for i, n in enumerate([
    "Claude", "DeepSeek Riesenname XL", "GPT", "Gemini Recherche Lang", "Codex", "Hermes",
    "Agent mit einem sehr langen Namen ab 40", "Llama", "Qwen", "Grok"])]
KEYS = ["vh-tiles-v1", "vh-dock-v1", "vh-opp-v1", "vh-pan-mode-v1"]

SETUP_TAKT = """() => { const r = window.lkRoom; r.emit('DataReceived', new TextEncoder().encode(JSON.stringify(
  { stage: 'ask', every_min: null, user_set: false, active: true })), r.remoteParticipants.get('agent-AJ_test1'), 0, 'delta.takt'); }"""
KEEP = """(ids) => { setInterval(() => { const r = window.lkRoom; if (!r) return; ids.forEach(id => { const p = r.remoteParticipants.get(id);
  if (p) r.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ alive: true, idle_s: 1 })), p, 0, 'operator.alive'); }); }, 5000); }"""
SIG = """() => JSON.stringify([...document.querySelectorAll('#vh-transcript-wrap, #vh-presence, #vh-pres-plus, .vh-opp-pan, #label')]
  .map(e => { const r = e.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height), e.hidden]; })
  .concat([document.documentElement.className, document.getElementById('vh-transcript-wrap').className]))"""

GEO = r"""() => {
  const vw = innerWidth, vh = innerHeight, H = document.documentElement, B = document.body;
  const R = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
  const shown = (e) => { if (!e || e.hidden || e.closest('[hidden]')) return false; const cs = getComputedStyle(e); const r = e.getBoundingClientRect();
    return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
  const clipsX = (a) => { const cs = getComputedStyle(a); return cs.overflowX !== 'visible' || cs.overflowY !== 'visible'; };
  const cut = (r, c) => [Math.max(r[0], c[0]), Math.max(r[1], c[1]), Math.min(r[2], c[2]), Math.min(r[3], c[3])];
  // sichtbarer Teil: Schnitt mit jedem beschneidenden Vorfahren (fixe/absolute Elemente nur, wenn der Vorfahr ihr Bezug ist)
  const vis = (e) => { let r = R(e); const pos = getComputedStyle(e).position, op = e.offsetParent;
    for (let a = e.parentElement; a && a !== B && a !== H; a = a.parentElement) {
      if (pos === 'fixed') break;
      if (clipsX(a) && (pos !== 'absolute' || (op && (op === a || a.contains(op))))) r = cut(r, R(a)); }
    return r; };
  const empty = (r) => r[2] - r[0] <= 0.5 || r[3] - r[1] <= 0.5;
  const name = (e) => e.id || ((e.className && e.className.baseVal === undefined ? e.className : '') + '').split(' ')[0] + ':' + (e.title || e.textContent || '').trim().slice(0, 18);
  const sel = 'body > button, .vh-opp-btn, #label, .vh-opp-pan, #vh-transcript-wrap, #vh-presence .vh-pres-chip, #vh-pres-plus, #vh-tr-mode, '
    + '#vh-takt, #vh-takt select, #vh-takt button, .vh-dec-opt, .vh-dec-yn button, .vh-tile-btn';
  const out = [];
  document.querySelectorAll(sel).forEach(e => { if (!shown(e)) return; const v = vis(e); if (empty(v)) return;
    if (v[0] < -0.5 || v[2] > vw + 0.5) out.push([name(e), v.map(Math.round)]); });
  const pans = ['log', 'dec', 'board'].map(k => document.getElementById('vh-opp-' + k));
  const W = document.getElementById('vh-transcript-wrap');
  const open = pans.filter(p => p && !p.hidden).map(p => p.id.slice(7));
  // offen, aber ausgeblendet (display none, z. B. vh-dock-parked); unsichtbar hinter einer großen Ebene (vh-tile-hidden) ist gewollt
  const parked = pans.filter(p => p && !p.hidden && getComputedStyle(p).display === 'none').map(p => p.id.slice(7) + ':' + p.className);
  const boxes = pans.concat([W]).filter(p => p && shown(p) && !p.classList.contains('vh-tile-hidden'))
    .map(p => [p.id === 'vh-transcript-wrap' ? 'wrap' : p.id.slice(7), R(p), p.classList.contains('vh-pan-max') || p.classList.contains('vh-tile-max')]);
  // letzte Uhrzeit der Mitschrift
  let ts = null; const tl = [...document.querySelectorAll('#vh-transcript .vh-tr-ts')].filter(shown);
  if (tl.length && shown(document.getElementById('vh-transcript'))) { const e = tl[tl.length - 1]; e.scrollIntoView({ block: 'nearest' });
    ts = { r: R(e), v: vis(e), sw: e.scrollWidth, cw: e.clientWidth, w: R(W) }; }
  // Options-Pills im Entscheidungs-Panel (horizontal ganz im Panel)
  const pd = document.getElementById('vh-opp-dec'); const pills = [];
  if (pd && shown(pd)) { const pr = R(pd); pd.querySelectorAll('.vh-dec-opt, .vh-dec-yn button').forEach(o => { if (!shown(o)) return; const r = R(o);
    if (r[0] < pr[0] - 0.5 || r[2] > pr[2] + 0.5) pills.push([o.textContent.trim().slice(0, 16), r.map(Math.round), pr.map(Math.round)]); }); }
  // Titel: kein Kopf-Knopf darüber, elementFromPoint trifft keinen Knopf
  const lab = document.getElementById('label'); let title = [];
  if (shown(lab)) { const lr = R(lab);
    document.querySelectorAll('body > button, .vh-opp-btn').forEach(b => { if (!shown(b)) return; const r = R(b);
      const a = Math.max(0, Math.min(r[2], lr[2]) - Math.max(r[0], lr[0])) * Math.max(0, Math.min(r[3], lr[3]) - Math.max(r[1], lr[1]));
      if (a > 1) title.push(b.id + ' ' + Math.round(a)); });
    for (let i = 1; i < 8; i++) { const x = lr[0] + (lr[2] - lr[0]) * i / 8, y = (lr[1] + lr[3]) / 2, h = document.elementFromPoint(x, y);
      if (h && h.closest && h.closest('button')) title.push('hit ' + (h.closest('button').id || 'button') + '@' + Math.round(x)); } }
  // Pill "+"
  const plus = document.getElementById('vh-pres-plus'); let pl = null;
  if (shown(plus)) { plus.scrollIntoView({ block: 'nearest' }); const r = R(plus), v = vis(plus);
    const h = document.elementFromPoint((r[0] + r[2]) / 2, (r[1] + r[3]) / 2);
    pl = { hit: !!(h && plus.contains(h)), full: Math.abs((v[2] - v[0]) - (r[2] - r[0])) < 0.6 && Math.abs((v[3] - v[1]) - (r[3] - r[1])) < 0.6, r: r.map(Math.round) }; }
  return { vw, vh, docSW: Math.max(H.scrollWidth, B.scrollWidth), out, open, parked, boxes, ts, pills, title, plus: pl,
           phone: H.classList.contains('vh-phone'), html: H.className, exp: B.classList.contains('vh-transcript-expanded'),
           wrapW: shown(W) ? R(W)[2] - R(W)[0] : 0 }; }"""

STATE = """(ks) => Object.assign(Object.fromEntries(ks.map(k => [k, localStorage.getItem(k)])),
  { tr: ['vh-transcript-min', 'vh-transcript-expanded'].filter(c => document.body.classList.contains(c)).join(',') })"""
RECTS = """() => { const o = {}; ['log', 'dec', 'board'].forEach(k => { const p = document.getElementById('vh-opp-' + k);
  if (p && !p.hidden && getComputedStyle(p).display !== 'none' && !p.classList.contains('vh-tile-hidden')) { const r = p.getBoundingClientRect(); o[k] = [r.left, r.top, r.right, r.bottom].map(Math.round); } });
  const w = document.getElementById('vh-transcript-wrap'); if (getComputedStyle(w).display !== 'none') { const r = w.getBoundingClientRect(); o.wrap = [r.left, r.top, r.right, r.bottom].map(Math.round); }
  return o; }"""
MAP = "() => { try { const i = window.vhTiles && window.vhTiles.state(); return i ? JSON.stringify(i) : null; } catch (_) { return null; } }"


def _ov(a, b) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _settle(page) -> bool:
    # Resize/Klick: dock.js legt im nächsten Bild neu, das Raster gleitet 200 ms; danach drei gleiche Proben
    page.mouse.move(2, 2)
    page.wait_for_timeout(450)
    last, same = None, 0
    for _ in range(30):
        page.wait_for_timeout(150)
        cur = page.evaluate(SIG)
        same = same + 1 if cur == last else 0
        last = cur
        if same >= 3:
            return True
    return False


def _setup(page, base: str, panels=("board", "log", "dec")) -> None:
    _start_call(page, base)
    page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
    page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
    _data(page, "operator.alive", {"alive": True, "idle_s": 1})
    for a in AG:
        _join(page, *a)
    page.evaluate(KEEP, [OP] + [a[0] for a in AG])
    page.evaluate(SETUP_TAKT)
    for i in range(14):
        _data(page, "transcript", {"role": "agent" if i % 2 else "user", "text": f"Satz {i}: Inhalt der Mitschrift mit etwas mehr Text " * 2},
              sender="agent-AJ_test1" if i % 2 else "host-x")
    _data(page, "operator.status", {"doing": "Koordiniert die Helfer", "open": ["PR 460 reviewen", "Raster planen"], "done": ["Relay live"]})
    _data(page, "operator.activity", {"lines": [f"10:00:{i:02d} Bash: Tests Lauf {i}" for i in range(15)], "op": OP})
    now = time.time()
    for n in range(1, 12):
        _dec(page, {"op": OP, "agent": "Claude Code", "id": f"d{n}", "n": n, "state": "open", "created": now - 400 + n,
                    "q": f"Frage {n}: Welche Variante nehmen wir für das Raster?",
                    "options": ["Raster 3 Spalten", "2 Spalten", "so lassen"] if n % 2 else [], "rec": 0})
    page.wait_for_timeout(400)
    for k in ("board", "log", "dec"):
        page.evaluate(f"() => window.vhOppSet('{k}', {'true' if k in panels else 'false'})")
    page.evaluate("() => { ['vh-tuo-toast', 'vh-topnotes'].forEach(i => { const e = document.getElementById(i); if (e) e.style.display = 'none'; }); }")


def _judge(g: dict, narrow: bool) -> list[str]:
    bad: list[str] = []
    if g["docSW"] > g["vw"]:
        bad.append(f"horizontaler Scroll {g['docSW']} > {g['vw']}")
    for nm, r in g["out"][:6]:
        bad.append(f"außerhalb: {nm} {r}")
    if g["parked"]:
        bad.append(f"offen, aber ausgeblendet: {g['parked']}")
    if not g["phone"]:
        bx = [b for b in g["boxes"] if narrow or not b[2]]
        for i, (na, ra, _m) in enumerate(bx):
            for nb, rb, _n in bx[i + 1:]:
                if _ov(ra, rb) > 1:
                    bad.append(f"{na} überlappt {nb} ({round(_ov(ra, rb))} px²)")
        if narrow and g["wrapW"] < 0.9 * g["vw"]:
            bad.append(f"Mitschrift {round(g['wrapW'])} px < 90 % von {g['vw']}")
    ts = g["ts"]
    if ts and (ts["sw"] > ts["cw"] + 1 or ts["r"][0] < ts["w"][0] - 0.5 or ts["r"][2] > ts["w"][2] + 0.5 or ts["r"][2] > g["vw"] + 0.5):
        bad.append(f"Uhrzeit abgeschnitten {[round(x) for x in ts['r']]} in {[round(x) for x in ts['w']]}")
    for p in g["pills"][:3]:
        bad.append(f"Option abgeschnitten {p}")
    for t in g["title"][:4]:
        bad.append(f"Titel verdeckt: {t}")
    if g["plus"] is None:
        if not g["phone"]:
            bad.append("Pill + nicht sichtbar")
    elif not g["plus"]["hit"] or not g["plus"]["full"]:
        bad.append(f"Pill + nicht klickbar/angeschnitten {g['plus']}")
    return bad


def _ctx(browser, w, h, theme, dsf=1.0):
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h}, device_scale_factor=dsf)
    ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-nl')) {{ sessionStorage.setItem('vhx-nl', '1'); localStorage.clear(); }}"
                        f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status == 404 else None)
    _route(page)
    page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
    return ctx, page, errors


def _order(rects: dict) -> list[str]:
    return [k for k, _ in sorted(rects.items(), key=lambda kv: (kv[1][1], kv[1][0]))]


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []
    only = os.environ.get("VH_ONLY", "")

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:900]))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.mouse.move(2, 2)
            page.screenshot(path=str(Path(shot_dir) / f"narrow-{name}.png"))

    static = [(w, 800, t, 1.0) for w in (600, 700, 800, 1024) for t in ("dark", "light")]
    static += [(320, 640, "dark", 1.0), (390, 844, "dark", 1.0), (1280, 800, "dark", 1.0), (1920, 1080, "dark", 1.0)]
    static += [(1024, 640, "dark", 1.25), (800, 640, "dark", 1.25)]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        # ── Teil 1: feste Breiten ──
        for w, h, theme, dsf in static:
            tag = f"{w}x{h}-{theme}" + ("-z125" if dsf != 1 else "")
            if only and only not in tag:
                continue
            ctx, page, errors = _ctx(browser, w, h, theme, dsf)
            try:
                _setup(page, base)
                for z in ("bottom", "expanded"):
                    page.evaluate(f"() => window.vhTranscriptSet('{z}')")
                    _settle(page)
                    g = page.evaluate(GEO)
                    narrow = not g["phone"] and w < 768
                    bad = _judge(g, narrow)
                    ck(f"{tag} {z}", not bad, json.dumps([bad[:6], g["html"]], ensure_ascii=False))
                    page.evaluate("() => { const o = document.getElementById('vh-opp'); if (o) o.scrollTop = 0; scrollTo(0, 0); }")
                    shot(page, f"{tag}-{z}")
                ck(f"{tag} console", not errors, str(errors[:4]))
            except Exception as e:  # noqa: BLE001
                ck(f"{tag} run", False, f"{e} | {errors[:3]}")
                shot(page, f"FAIL-{tag}")
            finally:
                ctx.close()

        # ── Teil 2: Live-Resize ──
        def resize_seq(tag: str, w0: int, h0: int, steps: list[int], arrange: bool, reload_after: bool = False) -> None:
            if only and only not in tag:
                return
            ctx, page, errors = _ctx(browser, w0, h0, "dark")
            try:
                _setup(page, base, panels=("board", "dec"))
                _settle(page)
                page.evaluate("() => window.vhTranscriptSet('bottom')")
                if arrange:
                    page.evaluate("() => { const T = window.vhTiles; T.setPreset('quarters'); T.assign('wrap', 'tl'); T.assign('dec', 'tr');"
                                  " T.assign('board', 'br'); T.assign('log', 'bl'); }")
                _settle(page)
                r0, s0, m0 = page.evaluate(RECTS), page.evaluate(STATE, KEYS), page.evaluate(MAP)
                g0 = page.evaluate(GEO)
                ck(f"{tag} start {w0}", "dec" in r0 and "board" in r0 and "wrap" in r0 and not _judge(g0, False),
                   json.dumps([r0, _judge(g0, False)[:3]], ensure_ascii=False))
                orders: list[list[str]] = []
                for wi in steps:
                    page.set_viewport_size({"width": wi, "height": h0})
                    _settle(page)
                    g = page.evaluate(GEO)
                    narrow = wi < 768
                    bad = _judge(g, narrow)
                    rr = page.evaluate(RECTS)
                    if g["open"] != ["dec", "board"] and sorted(g["open"]) != ["board", "dec"]:
                        bad.append(f"offene Panels {g['open']}")
                    if "dec" not in rr:
                        bad.append("Entscheidungen nicht sichtbar")
                    if page.evaluate(STATE, KEYS) != s0:
                        bad.append(f"gespeicherter Zustand geändert {page.evaluate(STATE, KEYS)} != {s0}")
                    if page.evaluate(MAP) != m0:
                        bad.append("Zuordnung (vhTiles.state) geändert")
                    if narrow:
                        orders.append(_order(rr))
                        if arrange and _order(rr) != ["wrap", "dec", "board"]:
                            bad.append(f"Reihenfolge schmal {_order(rr)} statt wrap, dec, board")
                    if narrow and not arrange:
                        # Produktentscheidung 26.10. (Karte 11): schmal steht die Mitschrift IMMER oben, ohne Scrollen sichtbar
                        if _order(rr)[0] != "wrap":
                            bad.append(f"Mitschrift schmal nicht zuerst {_order(rr)}")
                        if rr.get("wrap") and not rr["wrap"][1] < h0:
                            bad.append(f"Mitschrift schmal nicht ohne Scrollen sichtbar top={rr['wrap'][1]}")
                    if wi == w0:
                        for k in r0:
                            if k not in rr or any(abs(a - b) > 2 for a, b in zip(r0[k], rr[k], strict=True)):
                                bad.append(f"{k} zurück {rr.get(k)} != vorher {r0[k]}")
                    ck(f"{tag} -> {wi}", not bad, json.dumps([bad[:5], rr], ensure_ascii=False))
                    if wi < 768:
                        shot(page, f"{tag}-{wi}")
                if len(orders) > 1:
                    ck(f"{tag} schmal Reihenfolge stabil", all(o == orders[0] for o in orders), str(orders))
                # Klick auf den Entscheidungs-Knopf nach dem Resize: schließt, zweiter Klick zeigt sie wieder, Mitschrift bleibt
                wr0 = page.evaluate(RECTS).get("wrap")
                page.click("#btn-vh-dec")
                _settle(page)
                r1 = page.evaluate(RECTS)
                page.click("#btn-vh-dec")
                _settle(page)
                r2 = page.evaluate(RECTS)
                bad = []
                if "dec" in r1:
                    bad.append("erster Klick schließt nicht")
                if "dec" not in r2:
                    bad.append("zweiter Klick zeigt die Entscheidungen nicht")
                elif any(abs(a - b) > 2 for a, b in zip(r2["dec"], r0["dec"], strict=True)):
                    bad.append(f"Entscheidungen nicht im alten Slot {r2['dec']} != {r0['dec']}")
                if arrange and (r2.get("wrap") != wr0 or r1.get("wrap") != wr0):
                    bad.append(f"Mitschrift verschoben {wr0} -> {r1.get('wrap')} -> {r2.get('wrap')}")
                ck(f"{tag} Klick Entscheidungen", not bad, json.dumps([bad, r1, r2], ensure_ascii=False))
                if reload_after:
                    page.set_viewport_size({"width": 700, "height": h0})
                    page.reload()
                    _setup(page, base, panels=("board", "dec"))
                    _settle(page)
                    g = page.evaluate(GEO)
                    rr = page.evaluate(RECTS)
                    bad = _judge(g, True)
                    if _order(rr) != ["wrap", "dec", "board"]:
                        bad.append(f"Reihenfolge nach Neuladen {_order(rr)}")
                    s1 = page.evaluate(STATE, ["vh-tiles-v1", "vh-dock-v1"])
                    if {k: s1[k] for k in ("vh-tiles-v1", "vh-dock-v1")} != {k: s0[k] for k in ("vh-tiles-v1", "vh-dock-v1")}:
                        bad.append("gespeicherte Anordnung nach Neuladen schmal geändert")
                    ck(f"{tag} Neuladen 700", not bad, json.dumps([bad[:5], rr], ensure_ascii=False))
                    page.set_viewport_size({"width": w0, "height": h0})
                    _settle(page)
                    rr = page.evaluate(RECTS)
                    bad = [f"{k} {rr.get(k)} != {r0[k]}" for k in r0 if k not in rr or any(abs(a - b) > 2 for a, b in zip(r0[k], rr[k], strict=True))]
                    ck(f"{tag} Neuladen 700 -> {w0}", not bad, json.dumps(bad[:4], ensure_ascii=False))
                ck(f"{tag} console", not errors, str(errors[:4]))
            except Exception as e:  # noqa: BLE001
                ck(f"{tag} run", False, f"{e} | {errors[:3]}")
                shot(page, f"FAIL-{tag}")
            finally:
                ctx.close()

        resize_seq("A-eigen", 1280, 800, [700, 1280, 1024, 800, 700, 600, 1280], True, reload_after=True)
        resize_seq("B-std-700", 1920, 1080, [700, 1920], False)
        resize_seq("B-std-600", 1920, 1080, [600, 1920], False)
        browser.close()
    srv.shutdown()
    for name, good, detail in rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    ok = bool(rows) and all(r[1] for r in rows)
    print(f"{sum(r[1] for r in rows)}/{len(rows)} PASS")
    print("GRUEN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
