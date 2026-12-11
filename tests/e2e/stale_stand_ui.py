"""E2E Stand veraltet am Agenten-Chip (Produktentscheidung 08.10.2026, Stufe 3 A).

Echter lokaler livekit-server + livekit-client im Browser, ein Operator (Claude) mit
Lebenszeichen. Die Zeit wird per Test-Hook vorgespult (window.vhStaleTestAdvance datiert
alle Zeitstempel zurück, ein neues Board/Log setzt sie wieder auf jetzt). Geprüft:

1280  chip      aktiver Agent (Board mit doing), 3 min ohne Update -> Chip "Stand 3 Min alt"
                (title "Stand veraltet seit 3 Min"), Name bleibt lesbar
      count     weitere 2 min -> "seit 5 Min"
      panel     Statusboard-Alter rot ("vor 5 min"), gleiche Zeitstempel
      still     Chips und Transkript bewegen sich nicht, Plus-Pill bleibt sichtbar (Regel 10.10.)
      log/board neues Log bzw. Board -> Zusatz sofort weg
      inactive  Board leer ("fertig"), 10 min -> kein Zusatz
390   sheet     Teilnehmer-Liste zeigt den Zustand am Delta (title, Text im DOM), nach neuem Board weg;
                Kopfzeile still
Punkt 10 (Produktentscheidung 10.10.): Zustand nur noch am Delta vor dem Namen (aktiv: Licht läuft die Kante
      entlang, still: ruhig und gedimmt), kein Punkt, kein sichtbarer Text; Langform im title des
      Deltas, Text im DOM (Screenreader). Label immer ganz:
      1280 "✅ voicehook-dev2-staging" und "Codex": Chip einzeilig, scrollWidth == clientWidth;
           dazu im auf 390 und 320 verkleinerten Fenster (Desktop-Layout): Label ganz (darf umbrechen)
      390/320 Handy: Im-Call-Sheet mit ganzem Namen und Delta (aktiv/still)
0 Console-Errors.

Lauf: python3 tests/e2e/stale_stand_ui.py [shot_dir]   (Exit 0 = grün)
Env wie multi_operator_ui.py (VH_WEB_DIR = Gegenprobe gegen alten Stand).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
import multi_operator_ui as mo  # noqa: E402

BOARD = {"doing": "baut den Login", "open": ["Tests"]}

CHIP_JS = """() => { const el = [...document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot="agent"]')]
    .find(e => e.dataset.op && getComputedStyle(e).display !== 'none');
  if (!el) return null; const s = el.querySelector('.vh-pres-stale');
  return { stale: el.classList.contains('stalestand'),
           text: s && getComputedStyle(s).display !== 'none' ? s.textContent : '', long: s ? s.title : '',
           label: Math.round(el.querySelector('.vh-pres-label').getBoundingClientRect().width),
           labelCut: (l => l.scrollWidth > l.clientWidth)(el.querySelector('.vh-pres-label')),
           chipR: Math.round(el.getBoundingClientRect().right), subR: s ? Math.round(s.getBoundingClientRect().right) : 0,
           sharing: el.classList.contains('sharing') }; }"""

BOXES_JS = """() => { const r = s => { const e = document.querySelector(s); if (!e) return null;
    const b = e.getBoundingClientRect(); return [b.top, b.left, b.width, b.height].map(v => Math.round(v * 10) / 10); };
  const plus = document.getElementById('vh-pres-plus');
  return { wrap: r('#vh-transcript-wrap'), plusHidden: !!(plus && plus.hidden),
           chips: [...document.querySelectorAll('#vh-presence .vh-pres-chip')].filter(e => getComputedStyle(e).display !== 'none')
             .map(e => { const b = e.getBoundingClientRect(); return [b.top, b.left, b.height].map(v => Math.round(v * 10) / 10); }) }; }"""

AGE_JS = """() => { const a = document.querySelector('#vh-opp-board .vh-opp-age');
  return a ? { text: a.textContent, stale: a.classList.contains('stale') } : null; }"""


class Peers(mo.Peers):
    NAME = "Claude"

    async def join_all(self) -> None:
        await self._join(mo.WORKER, agent=True)
        await self._join(mo.CLAUDE, name=self.NAME,
                         attrs={"vh.role": "agent", "vh.name": self.NAME, "vh.model": "opus-5-5"})
        self.beat[mo.CLAUDE] = True
        self.loop.create_task(self._beat(mo.CLAUDE))


def _shot(page, d, name):
    if d:
        page.screenshot(path=os.path.join(d, name))


def _join(page, base, peers):
    page.goto(base + f"/r/{mo.ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
    peers.run(peers.join_all())
    mo._wait(page, f"() => ({mo.CHIPS_JS})().length === 1", 10000)


def _advance(page, s: float) -> None:
    page.evaluate("(ms) => window.vhStaleTestAdvance(ms)", int(s * 1000))


def _desktop(page, base, peers, d) -> None:
    _join(page, base, peers)
    peers.run(peers.send(mo.CLAUDE, "operator.status", BOARD))
    mo._wait(page, "() => !!document.getElementById('btn-vh-board') && !document.getElementById('btn-vh-board').hidden")
    time.sleep(1.0)
    c = page.evaluate(CHIP_JS)
    assert c and not c["stale"] and c["text"] == "", ("frisch", c)
    base_boxes = page.evaluate(BOXES_JS)
    assert not base_boxes["plusHidden"], ("plus (Regel 10.10.: immer sichtbar)", base_boxes)
    _shot(page, d, "1280_1_frisch.png")

    _advance(page, 181)
    mo._wait(page, f"() => ({CHIP_JS})().stale")
    c = page.evaluate(CHIP_JS)
    assert c["text"] == "Stand 3 Min alt" and c["long"] == "Stand veraltet seit 3 Min" and not c["sharing"], ("3 min", c)
    # lesbar = Label nicht abgeschnitten; seit #249 nur "Claude" (39 px), keine Mindestbreite mehr
    assert c["label"] > 0 and not c["labelCut"] and c["subR"] <= c["chipR"], ("name lesbar, Zusatz im Chip", c)
    boxes = page.evaluate(BOXES_JS)
    assert [x[:2] for x in boxes["chips"]] == [x[:2] for x in base_boxes["chips"]], ("chips bewegt", base_boxes, boxes)
    assert [x[2] for x in boxes["chips"]] == [x[2] for x in base_boxes["chips"]], ("chip-hoehe", base_boxes, boxes)
    assert boxes["wrap"] == base_boxes["wrap"] and not boxes["plusHidden"], ("wrap/plus", base_boxes, boxes)
    _shot(page, d, "1280_2_veraltet_3min.png")

    _advance(page, 120)
    mo._wait(page, f"() => ({CHIP_JS})().text === 'Stand 5 Min alt'", 4000)
    # erster Status im Call hat das Board schon geöffnet (Einblendung, Produktentscheidung 10.10.)
    mo._wait(page, "() => !document.getElementById('vh-opp-board').hidden")
    age = page.evaluate(AGE_JS)
    assert age and age["stale"] and age["text"] == "vor 5 min", ("panel", age)
    _shot(page, d, "1280_3_veraltet_5min_panel.png")
    page.click("#btn-vh-board")

    # neues Log -> sofort weg (vor dem nächsten 2-s-Takt)
    assert page.evaluate(CHIP_JS)["stale"], "vor dem Log noch veraltet"
    t0 = time.time()
    peers.run(peers.send(mo.CLAUDE, "operator.activity", {"lines": ["12:00:00 Edit: relay.py"], "ts": time.time()}))
    mo._wait(page, f"() => !({CHIP_JS})().stale", 800)
    took_log = time.time() - t0
    assert page.evaluate(CHIP_JS)["text"] == "", "log weg"
    _shot(page, d, "1280_4_nach_log.png")

    # wieder veraltet, neues Board -> weg
    _advance(page, 200)
    mo._wait(page, f"() => ({CHIP_JS})().stale")
    peers.run(peers.send(mo.CLAUDE, "operator.status", {"doing": "testet", "open": []}))
    mo._wait(page, f"() => !({CHIP_JS})().stale", 800)

    # inaktiv: Board leer, keine Aussage -> auch nach 10 min kein Zusatz
    peers.run(peers.send(mo.CLAUDE, "operator.status", {"doing": "fertig"}))
    time.sleep(0.8)
    _advance(page, 600)
    time.sleep(2.5)
    c = page.evaluate(CHIP_JS)
    assert c and not c["stale"] and c["text"] == "", ("inaktiv", c)
    _shot(page, d, "1280_5_inaktiv_still.png")
    print(f"  1280: Zusatz nach Log in {took_log:.2f} s weg")


LONG_JS = """() => { const el = [...document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot="agent"]')]
    .find(e => e.dataset.op && getComputedStyle(e).display !== 'none');
  if (!el) return null; const l = el.querySelector('.vh-pres-label'), u = document.querySelector('#vh-presence .vh-pres-chip[data-slot="user"]');
  const sub = [...el.querySelectorAll('.vh-pres-sub')].find(x => getComputedStyle(x).display !== 'none');
  const dl = el.querySelector('.vh-pres-dot'), run = el.querySelector('.vh-dlt-run'), db = dl.getBoundingClientRect();
  const sb = sub ? sub.getBoundingClientRect() : null, cb = el.getBoundingClientRect();
  // Textbreite unabhängig vom Clipping messen (Canvas, gleiche Schrift); mehrzeilig: längste Zeile
  const cs = getComputedStyle(l), cv = document.createElement('canvas').getContext('2d'); cv.font = cs.font;
  const lines = cs.whiteSpace === 'nowrap' || l.getBoundingClientRect().height < parseFloat(cs.lineHeight || '0') * 1.5
    ? [l.textContent] : [];
  const tw = lines.length ? cv.measureText(l.textContent).width : 0;
  return { label: l.textContent, sw: l.scrollWidth, cw: l.clientWidth,
           tw: Math.round(tw * 10) / 10, lw: Math.round(l.getBoundingClientRect().width * 10) / 10,
           // Ellipse unmöglich: in schmalen Fenstern ist das Label nie schmaler als sein Text (min-width max-content)
           // bzw. darf umbrechen; Chrome zeigte bei 0,4 px Luft schon "…", das Layout meldet dann noch kein Abschneiden
           cutText: tw > l.getBoundingClientRect().width + 0.5,
           noEllipsis: innerWidth > 640 || cs.whiteSpace !== 'nowrap' || cs.textOverflow !== 'ellipsis' || cs.minWidth === 'max-content', chipH: Math.round(cb.height), userH: Math.round(u.getBoundingClientRect().height),
           sub: sub ? { cls: sub.className, w: Math.round(sb.width), h: Math.round(sb.height), text: sub.textContent } : null,
           delta: { cls: el.className, state: el.dataset.state, title: dl.title, run: !!run && getComputedStyle(run).display !== 'none',
                    anim: run ? getComputedStyle(run).animationName : '', op: parseFloat(getComputedStyle(dl).opacity),
                    before: db.right <= l.getBoundingClientRect().left + 0.5 } }; }"""


def _lbl(peers):
    return ("✅ " if peers.NAME.startswith("voicehook") else "") + peers.NAME


def _chip_ok(c, state, where, one_line):
    """Label ganz, Zustand am Delta vor dem Namen (Punkt 10): aktiv = Licht läuft (data-state
    active, Animation vh-dlt-run), still = ruhig und gedimmt; kein Punkt, kein sichtbarer Text;
    Zustand im title des Deltas und als versteckter Text im DOM."""
    print(f"  chip {where} {state}: {c['label']!r} Text {c['tw']} px in Label {c['lw']} px, sw/cw {c['sw']}/{c['cw']}, Höhe {c['chipH']}")
    assert c["sw"] <= c["cw"] and not c["cutText"] and c["noEllipsis"], (where, "label abgeschnitten", state, c)
    if one_line:
        assert c["chipH"] <= c["userH"] + 1, (where, "chip zweizeilig", state, c)
    s, d = c["sub"], c["delta"]
    cls, title, text = (("vh-pres-stale", "Stand veraltet seit 3 Min", "Stand 3 Min alt") if state == "stale"
                        else ("vh-pres-act", "arbeitet gerade", "arbeitet gerade"))
    assert s and cls in s["cls"] and s["w"] <= 1 and s["h"] <= 1 and s["text"] == text, (where, "Text nur für Screenreader", state, c)
    assert d["title"] == title and d["before"], (where, "Delta: title / vor dem Namen", state, c)
    speaks = " speak" in f" {d['cls']} "   # Sprechen zählt ebenfalls als aktiv (Licht läuft)
    if state == "act":
        assert d["state"] == "active" and d["run"] and d["anim"] == "vh-dlt-run" and d["op"] == 1, (where, "Delta aktiv", c)
    elif speaks:
        assert d["state"] == "still" and d["run"] and d["op"] == 1, (where, "Delta spricht (aktiv) trotz Stand alt", c)
    else:
        assert d["state"] == "still" and not d["run"] and d["op"] < 1, (where, "Delta still", c)


def _desktop_long(page, base, peers, d) -> None:
    """Zustand am Delta, Label nie abgeschnitten (10.10.): 1280 einzeilig, dann im auf
    390 und 320 verkleinerten Fenster (Desktop-Layout, Chip-Zeile) Label ganz, Delta sichtbar."""
    _join(page, base, peers)
    lbl, tag = _lbl(peers), peers.NAME.split("-")[0].lower()
    peers.run(peers.send(mo.CLAUDE, "operator.status", {**BOARD, **({"emoji": "✅"} if lbl.startswith("✅") else {})}))
    mo._wait(page, f"() => ({LONG_JS})()?.label === {lbl!r}", 6000)
    _advance(page, 181)
    mo._wait(page, f"() => ({CHIP_JS})().stale")
    _chip_ok(page.evaluate(LONG_JS), "stale", "1280", True)
    _shot(page, d, f"1280_{tag}_stale.png")
    peers.run(peers.send(mo.CLAUDE, "operator.activity", {"lines": ["12:00:00 Edit: relay.py"], "ts": time.time()}))
    mo._wait(page, f"() => ({CHIP_JS})().sharing", 3000)
    _chip_ok(page.evaluate(LONG_JS), "act", "1280", True)
    _shot(page, d, f"1280_{tag}_arbeitet.png")
    for w in (390, 320):
        page.set_viewport_size({"width": w, "height": 800})
        time.sleep(0.6)
        assert not page.evaluate("() => document.documentElement.classList.contains('vh-phone')"), "Desktop-Layout erwartet"
        peers.run(peers.send(mo.CLAUDE, "operator.activity", {"lines": [f"12:00:0{w % 7} Edit: relay.py"], "ts": time.time()}))
        mo._wait(page, f"() => ({CHIP_JS})().sharing", 3000)
        _chip_ok(page.evaluate(LONG_JS), "act", f"{w} (Fenster)", lbl == "Codex")
        _shot(page, d, f"{w}fenster_{tag}_arbeitet.png")
        _advance(page, 181)
        mo._wait(page, f"() => ({CHIP_JS})().stale", 4000)
        _chip_ok(page.evaluate(LONG_JS), "stale", f"{w} (Fenster)", lbl == "Codex")
        time.sleep(2.5)   # ein Takt von vhAgentAliveSync (2 s): danach noch ganz
        _chip_ok(page.evaluate(LONG_JS), "stale", f"{w} (Fenster, nach Takt)", lbl == "Codex")
        _shot(page, d, f"{w}fenster_{tag}_stale.png")


PDOT_JS = """() => { const b = [...document.querySelectorAll('#vhm-parts-body .vhm-part[data-slot="agent"]')][0]; if (!b) return null;
  const sp = b.querySelector(':scope > span:nth-child(2)'), dot = sp.querySelector('.vhm-pdl'), r = dot ? dot.getBoundingClientRect() : null;
  const run = dot && dot.querySelector('.vh-dlt-run');
  return { name: sp.firstChild.textContent, cut: sp.scrollWidth > sp.clientWidth + 0.5,
           dot: dot ? { on: dot.classList.contains('on'), w: Math.round(r.width), title: dot.title, text: dot.textContent,
                        run: !!run && getComputedStyle(run).display !== 'none',
                        vis: r.width > 0 && r.right <= sp.getBoundingClientRect().right + 0.5 } : null }; }"""


def _pdot_ok(page, state, where, lbl):
    title = "Stand veraltet seit 3 Min" if state == "stale" else "arbeitet gerade"
    mo._wait(page, f"() => {{ const d = document.querySelector('#vhm-parts-body .vhm-part[data-slot=agent] .vhm-pdl'); return d && d.title === {title!r}; }}", 4000)
    p = page.evaluate(PDOT_JS)
    assert p and p["name"] == lbl and not p["cut"], (where, "name ganz", state, p)
    assert p["dot"] and p["dot"]["vis"] and p["dot"]["w"] >= 10, (where, "Delta sichtbar", state, p)
    assert p["dot"]["title"] == title and p["dot"]["text"] == title, (where, "title/text", state, p)
    speaks = page.evaluate("() => !![...document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot=agent]')].find(e => e.dataset.op && e.classList.contains('speak'))")
    want = state == "act" or speaks   # Sprechen zählt als aktiv (wie am Desktop-Chip)
    assert p["dot"]["on"] == want and p["dot"]["run"] == want, (where, "aktiv/still", state, speaks, p)


def _phone(page, base, peers, d) -> None:
    """Handy (html.vh-phone): Im-Call-Sheet zeigt den Zustand am Delta neben dem ganzen Namen."""
    _join(page, base, peers)
    lbl, w = _lbl(peers), page.viewport_size["width"]
    peers.run(peers.send(mo.CLAUDE, "operator.status", {**BOARD, **({"emoji": "✅"} if lbl.startswith("✅") else {})}))
    time.sleep(1.5)
    head0 = page.evaluate("() => { const b = document.getElementById('vhm-stack').getBoundingClientRect(); return [b.top, b.left, b.width]; }")
    _advance(page, 181)
    mo._wait(page, f"() => ({CHIP_JS})()?.stale")
    page.click("#vhm-stack")
    _pdot_ok(page, "stale", f"{w} handy", lbl)
    head1 = page.evaluate("() => { const b = document.getElementById('vhm-stack').getBoundingClientRect(); return [b.top, b.left, b.width]; }")
    assert head0 == head1, ("stack bewegt", head0, head1)
    time.sleep(1.0)  # Sheet-Animation
    _shot(page, d, f"{w}_1_teilnehmer_veraltet_{peers.NAME[:5]}.png")
    peers.run(peers.send(mo.CLAUDE, "operator.activity", {"lines": ["12:00:00 Edit: relay.py"], "ts": time.time()}))
    _pdot_ok(page, "act", f"{w} handy", lbl)
    time.sleep(1.0)
    _shot(page, d, f"{w}_2_teilnehmer_arbeitet_{peers.NAME[:5]}.png")
    peers.run(peers.send(mo.CLAUDE, "operator.status", {"doing": "testet"}))
    _advance(page, 0)
    mo._wait(page, "() => { const d = document.querySelector('#vhm-parts-body .vhm-part[data-slot=agent] .vhm-pdl'); return d && !d.title.startsWith('Stand'); }", 4000)


def _one(browser, base, lk_url, peers, w, h, shot_dir) -> str:
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    try:
        (_phone if w <= 640 else _desktop_long if getattr(peers, "NAME", "") != "Claude" else _desktop)(page, base, peers, shot_dir)
        errs = [e for e in errors if "favicon" not in e]
        assert not errs, ("console", errs[:5])
        return ""
    except Exception as e:  # noqa: BLE001
        _shot(page, shot_dir, f"{w}_fail.png")
        return f"{e!r} | console={errors[:5]}"
    finally:
        ctx.close()


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    results = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for w, h, nm in ((1280, 800, "Claude"), (390, 844, "Claude"), (1280, 800, "voicehook-dev2-staging"), (1280, 800, "Codex"),
                             (390, 844, "voicehook-dev2-staging"), (320, 568, "voicehook-dev2-staging"), (390, 844, "Codex")):
                peers = Peers(lk_url)
                peers.NAME = nm
                try:
                    err = _one(browser, base, lk_url, peers, w, h, shot_dir)
                finally:
                    peers.run(peers.close())
                ok = ("chip/count/panel/still/log/board/inactive ok" if w > 640 and nm == "Claude"
                      else "1280 einzeilig, 390/320 Fenster: Label ganz, Zustand am Delta" if w > 640
                      else "Im-Call-Sheet: Name ganz, Zustand am Delta, still")
                results.append((f"{w}-{nm}", not err, err or f"{ok}, 0 Console-Errors"))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    for w, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {w}px: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
