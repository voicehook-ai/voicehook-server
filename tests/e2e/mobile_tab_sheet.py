"""E2E Handy: ein Fenster unter dem Ring, Sheet mit Tabs (Produktentscheidung 10.10.2026).

Echter lokaler livekit-server + livekit-client im Browser (Harness wie mobile_board_sheet.py),
ein Operator (Claude) schickt operator.status / operator.activity, der Worker-Ersatz die
Mitschrift, zwei offene Entscheidungen (delta.decisions) und Sprachbefehle (delta.ui); er
empfängt delta.decide. Geprüft bei 390 x 844, 360 x 640 und 320 x 568, DE und EN, dunkel
und hell (html.vh-phone):

  auto      neue offene Entscheidungen öffnen das Sheet auf Entscheidungen; Mensch schließt es
  zu        Mini-Zeile = letzte Zeile der Mitschrift, Text-Knopf mit Zähler offener
            Entscheidungen, keine Einzelknöpfe oben (Board, Log, Entscheidungen)
  text      Text-Knopf öffnet das Sheet auf dem zuletzt gewählten Tab (frisch: Mitschrift)
  tabs      Mitschrift, Entscheidungen, Log, Status passen ohne Scrollen in die Leiste;
            Tab-Wechsel zeigt genau einen Inhalt, elementFromPoint im Inhalt = Inhalt
  badges    Entscheidungen 2, Log Zahl neuer Zeilen und Status Punkt, beide weg nach Ansehen
  boxen     offenes Sheet: 0 px Überlappung mit Plus-Pill, unteren Knöpfen, Kopf, Regler-Chip
  266       zurück auf Mitschrift: neueste Nachricht ab ihrer Oberkante sichtbar
Zusätzlich (DE dunkel, je Größe):
  reload    zuletzt gewählter Tab (Log) nach Reload gemerkt, Sheet nach Reload zu
  mini      Mini-Zeile antippen öffnet die Mitschrift (auch wenn zuletzt Log)
  ui        delta.ui vom Worker (decisions, board) und vom Agenten (log) öffnet den Tab,
            "board zu" schließt das Sheet
  decide    Daumen hoch im Tab Entscheidungen -> delta.decide {id, verdict: yes} am Worker
  pill      Agent ohne Lebenszeichen: Plus-Pill sichtbar, offenes Sheet frei davon
  gate      Join-Gate vor dem Beitritt mit Mitschrift-Zeile: Gate-Pill und Mini-Zeile
            stapeln unter dem Ring, 0 px Überlappung
0 Console-Errors (lokale /api-404 getrennt gezählt).

Lauf: python3 tests/e2e/mobile_tab_sheet.py [shot_dir]   (Exit 0 = grün)
Env: LIVEKIT_SERVER_BIN.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
import mobile_board_sheet as mb  # noqa: E402

mo = mb.mo
ROWS = [("user", "Gut. Und bitte vorher die Tests laufen lassen.", {}),
        ("operator", "Mache ich. Zwei Fragen liegen als Entscheidung bei dir.", {"op": mo.CLAUDE, "speaker": "Claude"}),
        ("agent", "Claude hat zwei offene Entscheidungen für dich, und das ist eine längere Nachricht, damit "
                  "die Mitschrift scrollen muss und die neueste Zeile ab ihrer Oberkante lesbar bleibt.", {"speaker": "Delta"})]
DEC = [{"id": "d1", "n": 1, "op": mo.CLAUDE, "agent": "Claude", "q": "Soll ich den Fix nach den Tests auf main mergen?",
        "options": [], "rec": None, "state": "open"},
       {"id": "d2", "n": 2, "op": mo.CLAUDE, "agent": "Claude", "q": "Welche Variante für das Handy-Sheet?",
        "options": ["Mini-Zeile", "Nur der Ring"], "rec": 0, "state": "open"}]
TABS = ("tr", "dec", "log", "board")
ST_JS = "() => window.vhmState()"
TOP_JS = """([x, y]) => { const e = document.elementFromPoint(x, y); if (!e) return null;
  const p = e.closest('#vh-transcript, #vh-opp-dec, #vh-opp-log, #vh-opp-board'); return p ? p.id : (e.id || e.tagName); }"""
PANE = {"tr": "vh-transcript", "dec": "vh-opp-dec", "log": "vh-opp-log", "board": "vh-opp-board"}


class Peers(mb.Peers):
    async def join_all(self) -> None:
        await super().join_all()
        self.votes = []

        def _data(pkt) -> None:  # noqa: ANN001
            if pkt.topic == "delta.decide":
                o = json.loads(pkt.data.decode())
                if "verdict" in o:   # {get: true} = Stand anfordern, kein Votum
                    self.votes.append(o)

        self.rooms[mo.WORKER].on("data_received", _data)


class Run(mb.Run):
    def badge(self, k):
        return self.page.evaluate("""(k) => { const b = document.querySelector('#vhm-tab-' + k + ' .vhm-badge');
          return b && !b.hidden ? (b.classList.contains('vhm-dotb') ? '.' : b.textContent) : ''; }""", k)

    def check_open(self, name, tab):
        st = self.page.evaluate(ST_JS)
        assert st["open"] and st["tab"] == tab, (name, "tab", st)
        vis = self.page.evaluate("""(ids) => ids.map(id => { const e = document.getElementById(id);
          return !!e && !e.hidden && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().height > 0; })""",
                                 [PANE[k] for k in TABS])
        assert vis == [k == tab for k in TABS], (name, "inhalt", dict(zip(TABS, vis, strict=True)))
        sh = self.box("#vhm-ts")
        refs = {"plus": "#vh-pres-add", "knoepfe": "#vh-bottom-bar", "kopf": "#vhm-head", "gate": "#vh-join-gate",
                "regler": "#vh-takt"}
        ovs = {k: round(mb._ov(sh, self.box(s)), 1) for k, s in refs.items()}
        assert all(v == 0 for v in ovs.values()), (name, "überlappung", ovs)
        pn = self.box("#" + PANE[tab])
        top = self.page.evaluate(TOP_JS, [pn["x"] + pn["w"] / 2, pn["y"] + min(40, pn["h"] / 2)])
        assert top == PANE[tab], (name, "inhalt verdeckt", top)
        bar = self.page.evaluate("() => { const t = document.querySelector('#vhm-ts .vhm-tabs'); return [t.scrollWidth, t.clientWidth]; }")
        assert bar[0] <= bar[1] + 1, (name, "tabs passen nicht", bar)
        ring = st["ring"]
        self.log.append((self.tag, name, round(sh["y"]), round(sh["b"]), ovs,
                         f"ring {round(ring['top'])}..{round(ring['bottom'])} x{ring['scale']:.2f}" if ring else ""))


def _call(page, base, peers, run):
    mb._call(page, base, peers, run)
    for role, text, extra in ROWS:
        peers.run(peers.send(mo.WORKER, "transcript", {"role": role, "text": text, **extra}))
    for it in DEC:
        peers.run(peers.send(mo.WORKER, "delta.decisions", {"op": "upsert", "item": {**it, "created": time.time()}}))
    peers.run(peers.send(mo.CLAUDE, "operator.status", mb.BOARD))
    peers.run(peers.send(mo.WORKER, "delta.takt", {"active": True}))   # Regler-Chip (#288) im Dock
    run.wait("() => { const n = document.querySelector('#btn-vh-dec .vh-dec-n'); return n && !n.hidden && n.textContent === '2'; }")
    # neue offene Entscheidung öffnet das Sheet auf Entscheidungen (Produktentscheidung 19.10., decision_autoshow.py);
    # der Mensch wechselt auf Mitschrift und schließt das Sheet mit dem Text-Knopf
    run.wait("() => { const s = window.vhmState(); return s.open && s.tab === 'dec'; }")
    page.click("#vhm-tab-tr")
    run.wait("() => window.vhmState().tab === 'tr'")
    page.click("#vhm-text")
    run.wait("() => !window.vhmState().open")
    time.sleep(1.0)


def _core(page, base, peers, run):
    _call(page, base, peers, run)
    # zu: Mini-Zeile, Text-Knopf-Zähler, keine Einzelknöpfe oben
    st = page.evaluate(ST_JS)
    assert not st["open"], ("zu", st)
    mini = run.box("#vhm-ts")
    assert mini and 40 <= mini["h"] <= 48, ("mini-zeile", mini)
    last = page.evaluate("""() => { const r = [...document.querySelectorAll('#vh-transcript .vh-tr-row')].pop();
      const v = r && getComputedStyle(r).display !== 'none' && r.getBoundingClientRect().height > 0; return [v, r ? r.textContent : '']; }""")
    assert last[0] and "Entscheidungen" in last[1], ("mini letzte zeile", last)
    for b in ("#btn-vh-board", "#btn-vh-log", "#btn-vh-dec"):
        assert run.box(b) is None, ("knopf oben sichtbar", b)
    tb = page.evaluate("() => { const b = document.querySelector('#vhm-text .vhm-badge'); return b && !b.hidden ? b.textContent : ''; }")
    assert tb == "2", ("text-knopf zähler", tb)
    assert run.badge("dec") == "2" and run.badge("log") and run.badge("board") == ".", \
        ("badges", run.badge("dec"), run.badge("log"), run.badge("board"))
    for k, s in (("plus", "#vh-pres-add"), ("knoepfe", "#vh-bottom-bar")):
        assert mb._ov(mini, run.box(s)) == 0, ("mini vs", k)
    run.shot("1-zu")
    # Text-Knopf: frisch auf Mitschrift
    page.click("#vhm-text")
    run.wait("() => window.vhmState().open")
    time.sleep(0.6)
    run.check_open("text", "tr")
    run.shot("2-mitschrift")
    for i, k in enumerate(("dec", "log", "board"), start=3):
        page.click(f"#vhm-tab-{k}")
        run.wait(f"() => window.vhmState().tab === '{k}' && !document.getElementById('{PANE[k]}').hidden")
        time.sleep(0.5)
        run.check_open(k, k)
        if k == "dec":
            assert run.badge("dec") == "2", ("dec badge im tab", run.badge("dec"))
            n = page.evaluate("() => document.querySelectorAll('#vh-opp-dec .vh-dec-th.yes').length")
            assert n == 1, ("daumen im tab", n)
        else:
            time.sleep(0.6)
            assert run.badge(k) == "", (k, "badge nach ansehen", run.badge(k))
        run.shot(f"{i}-{ {'dec': 'entscheidungen', 'log': 'log', 'board': 'status'}[k] }")
    # zurück auf Mitschrift: neueste Nachricht ab Oberkante sichtbar (#266)
    page.click("#vhm-tab-tr")
    run.wait("() => window.vhmState().tab === 'tr' && !document.getElementById('vh-transcript').hidden")
    time.sleep(0.6)
    rd = page.evaluate("""() => { const t = document.getElementById('vh-transcript'), r = [...t.querySelectorAll('.vh-tr-row')].pop();
      const a = t.getBoundingClientRect(), b = r.getBoundingClientRect(); return [b.top - a.top, a.bottom - b.top, t.scrollHeight > t.clientHeight]; }""")
    assert rd[0] >= -1 and rd[1] > 0, ("266 oberkante", rd)


def _full(page, base, peers, run):
    _core(page, base, peers, run)
    # zuletzt gewählter Tab nach Reload gemerkt
    page.click("#vhm-tab-log")
    run.wait("() => window.vhmState().tab === 'log'")
    mb._join(page, base)
    run.wait("() => !document.getElementById('btn-vh-board').hidden", 10000)
    for it in DEC:   # Worker-Ersatz ohne Replay: Stand nach dem Reload neu schicken
        peers.run(peers.send(mo.WORKER, "delta.decisions", {"op": "upsert", "item": {**it, "created": time.time()}}))
    time.sleep(1.0)
    st = page.evaluate(ST_JS)
    assert not st["open"] and st["last"] == "log", ("reload", st)
    page.click("#vhm-text")
    run.wait("() => window.vhmState().open")
    assert page.evaluate(ST_JS)["tab"] == "log", ("reload tab", page.evaluate(ST_JS))
    # Mini-Zeile antippen öffnet die Mitschrift
    page.keyboard.press("Escape")
    run.wait("() => !window.vhmState().open")
    peers.run(peers.send(mo.WORKER, "transcript", {"role": "user", "text": "Und jetzt die Mini-Zeile.", "speaker": "Inhaber"}))
    time.sleep(0.6)
    m = run.box("#vhm-ts")
    page.mouse.click(m["x"] + 60, m["y"] + m["h"] / 2)
    run.wait("() => window.vhmState().open && window.vhmState().tab === 'tr'")
    page.keyboard.press("Escape")
    run.wait("() => !window.vhmState().open")
    # Sprachbefehle / show: delta.ui vom Worker und vom Agenten öffnet den Tab
    for who, panel, tab in ((mo.WORKER, "decisions", "dec"), (mo.WORKER, "board", "board"), (mo.CLAUDE, "log", "log")):
        time.sleep(0.6)   # außerhalb des Bündel-Fensters ("Board und Log" zeigt am Handy nur das Board)
        peers.run(peers.send(who, "delta.ui", {"panel": panel, "open": True, "via": "voice"}))
        run.wait(f"() => window.vhmState().open && window.vhmState().tab === '{tab}' && !document.getElementById('{PANE[tab]}').hidden")
    time.sleep(0.4)
    run.check_open("delta.ui", "log")
    peers.run(peers.send(mo.WORKER, "delta.ui", {"panel": "log", "open": False, "via": "voice"}))
    run.wait("() => !window.vhmState().open")
    # Daumen hoch im Tab Entscheidungen
    page.click("#vhm-text")
    page.click("#vhm-tab-dec")
    run.wait("() => !document.getElementById('vh-opp-dec').hidden")
    page.click("#vh-opp-dec .vh-dec-th.yes")
    t0 = time.time()
    while not peers.votes and time.time() - t0 < 5:
        time.sleep(0.1)
    assert peers.votes and peers.votes[0].get("id") == "d1" and peers.votes[0].get("verdict") == "yes", ("decide", peers.votes)
    run.shot("6-entscheidung-daumen")
    # Agent ohne Lebenszeichen: Plus-Pill sichtbar, Sheet frei davon
    page.click("#vhm-tab-board")
    peers.beat[mo.CLAUDE] = False
    peers.run(peers.send(mo.CLAUDE, "operator.alive", {"alive": False, "ts": time.time()}))
    run.wait("() => { const e = document.getElementById('vh-pres-add'); return e && !e.hidden && getComputedStyle(e).display !== 'none'; }", 30000)
    time.sleep(0.8)
    st = page.evaluate(ST_JS)
    assert run.box("#vh-pres-add"), "pill"
    run.check_open("pill", st["tab"])
    run.shot("7-plus-pill")
    peers.beat[mo.CLAUDE] = True


def _gate(page, base, peers, run):
    # vor dem Beitritt: Gate-Pill unter dem Ring; mit einer Mitschrift-Zeile stapeln Gate und Mini-Zeile
    page.goto(base + f"/r/{mo.ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.evaluate("""() => { const t = document.getElementById('vh-transcript'); const r = document.createElement('div');
      r.className = 'vh-tr-row system'; const s = document.createElement('span'); s.className = 'vh-tr-txt';
      s.textContent = 'Zeile aus dem letzten Call'; r.appendChild(s); t.appendChild(r); }""")
    time.sleep(1.5)
    g, m, bar = run.box("#vh-join-gate"), run.box("#vhm-ts"), run.box("#vh-bottom-bar")
    assert g and m, ("gate/mini", g, m)
    ring = page.evaluate(ST_JS)["ring"]
    assert mb._ov(g, m) == 0 and mb._ov(g, bar) == 0, ("gate vs mini/knöpfe", g, m, bar)
    assert g["y"] >= ring["bottom"] - 1 or g["b"] <= m["y"], ("gate unter ring", g, ring)
    run.log.append((run.tag, "gate", round(g["y"]), round(g["b"]), {"mini_oben": round(m["y"])}, ""))
    run.shot("8-gate-mini")


def _one(browser, base, lk, w, h, lang, theme, mode, d, tag):
    peers = Peers(lk)
    ctx = mb._context(browser, w, h, lang, theme, True)
    ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-tab')) { sessionStorage.setItem('vhx-tab', '1'); localStorage.removeItem('vh-mtab-v1'); } } catch (_) {}")
    page = ctx.new_page()
    errors, notfound = [], []
    page.on("console", lambda m: (notfound if "404" in m.text else errors).append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk)
    run = Run(page, d, tag)
    try:
        mode(page, base, peers, run)
        assert not [e for e in errors if "favicon" not in e], ("console", errors[:5])
        return "", run.log, len(notfound)
    except Exception as e:  # noqa: BLE001
        run.shot("FAIL")
        return f"{e!r} | console={errors[:3]}", run.log, len(notfound)
    finally:
        ctx.close()
        peers.run(peers.close())


def run(d: str) -> int:
    proc, lk, tmp = mo._start_lk()
    srv, base = mb._serve(mb.WEB)
    results, table = [], []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            cases = []
            for w, h in ((390, 844), (360, 640), (320, 568)):
                cases += [(w, h, "de", "dark", _full), (w, h, "de", "light", _core), (w, h, "en", "dark", _core)]
                cases += [(w, h, "de", "dark", _gate)]
            for w, h, lang, theme, mode in cases:
                tag = f"{w}-{lang}-{theme}" + ("-gate" if mode is _gate else "")
                err, log, nf = _one(browser, base, lk, w, h, lang, theme, mode, d, tag)
                table += log
                results.append((tag + f" ({mode.__name__})", not err, err or f"ok ({nf} lokale /api-404)"))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    print("Bounding-Boxes (Sheet oben/unten, Überlappung px², Ring):")
    for row in table:
        print("  ", *row)
    for tag, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {tag}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/vh-mobile-tabs"
    Path(out).mkdir(parents=True, exist_ok=True)
    sys.exit(run(out))
