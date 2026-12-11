"""E2E Einblendung von Status und Aktivität (Produktentscheidung 10.10.2026).

Echter lokaler livekit-server + livekit-client im Browser (Harness wie mobile_board_sheet.py),
zwei Operatoren (Claude, DeepSeek) schicken operator.status / operator.activity, der
Worker-Ersatz Mitschrift und Wiederholungen (replay, op, age_s). Date.now im Browser ist
verstellbar (window.__vhSkew), damit die 20-s-Drossel ohne echtes Warten prüfbar ist.

Desktop 1280 x 800:
  kontrolle  vor dem ersten Status: Board zu, kein Zähler, kein Toast (Positivkontrolle)
  auto       erster Status öffnet das Statusboard einmal
  zu         geschlossen bleibt es zu, auch bei weiteren Ständen
  toast      weiterer Stand: Toast "<Label>: <doing>" ca. 4 s, Zähler am Board-Knopf
  doppelt    gleicher Stand noch einmal: kein Toast, Zähler bleibt
  agent2     Stand des zweiten Agenten: Toast mit seinem Namen, Zähler 2
  gesehen    Board öffnen: Zähler weg
  drossel    Aktivität: erste Zeile eingeblendet, zweite binnen 20 s nicht, nach 21 s
             (Uhr verstellt) wieder; anderer Agent unabhängig
  reload     Reload im selben Call + Wiederholung vom Worker: Board öffnet nicht erneut
  neuer      Auflegen, neuer Call: erster Status öffnet wieder einmal
Handy 390 x 844 (html.vh-phone):
  kontrolle  vor dem ersten Status: Mini-Zeile zeigt die Mitschrift, kein Badge
  status     Status: kein Sheet, Mini-Zeile ca. 6 s "<Label>: <doing>", Punkt am Status-Tab,
             danach wieder die Mitschrift
  drossel    Aktivität wie am Desktop (20 s je Agent)
  beitritt   Agent tritt bei, der schon Status hat (Wiederholung vom Worker): einmal dieselbe
             Einblendung, doppelte Wiederholung nicht
Beide: der Chip-Zustand "arbeitet" bleibt unberührt (Klasse working nicht gesetzt).
0 Console-Errors (lokale /api-404 getrennt gezählt).

Lauf: python3 tests/e2e/einblendung_ui.py [shot_dir]   (Exit 0 = grün)
Env: LIVEKIT_SERVER_BIN.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
import mobile_board_sheet as mb  # noqa: E402

mo = mb.mo
ST_A = {"doing": "Baut den Fix, ETA 2 min", "open": ["Login-Redirect testen"], "done": ["Fehler reproduziert"]}
ST_B = {"doing": "Tests laufen, 42 von 60 grün", "open": ["PR zur Review stellen"], "done": ["Fix gebaut"]}
ST_D = {"doing": "Indiziert die Logs vom Wochenende", "open": [], "done": []}
ST_D2 = {"doing": "Schreibt die Zusammenfassung", "open": [], "done": []}
SKEW = """() => { if (window.__vhSkewOn) return; window.__vhSkewOn = true; window.__vhSkew = 0;
  const n = Date.now.bind(Date); Date.now = () => n() + window.__vhSkew; }"""
TOAST_JS = """() => { const t = document.getElementById('vh-tuo-toast');
  return t && !t.hidden && t.dataset.kind === 'ein' ? t.textContent : ''; }"""
BADGE_JS = """() => { const b = document.querySelector('#btn-vh-board .vh-opp-n');
  if (!b || b.hidden) return ''; const r = b.getBoundingClientRect(); return r.width > 0 ? b.textContent : ''; }"""
BOARD_OPEN = "() => !document.getElementById('vh-opp-board').hidden"
PEEK_JS = """() => { const p = document.getElementById('vhm-peek'); if (!p) return '';
  const cs = getComputedStyle(p), r = p.getBoundingClientRect();
  return cs.display !== 'none' && r.height > 0 ? p.textContent : ''; }"""
TRV_JS = """() => { const t = document.getElementById('vh-transcript'); return !!t && getComputedStyle(t).visibility !== 'hidden'; }"""
TAB_BADGE_JS = """() => { const b = document.querySelector('#vhm-tab-board .vhm-badge');
  return b && !b.hidden ? (b.classList.contains('vhm-dotb') ? '.' : b.textContent) : ''; }"""
WORKING_JS = "() => document.querySelectorAll('.vh-pres-chip.working').length"


class Peers(mo.Peers):
    """Worker + Claude; DeepSeek tritt je Test selbst bei (join_ds)."""

    async def join_all(self) -> None:
        await self._join(mo.WORKER, agent=True)
        await self._join(mo.CLAUDE, name="Claude", attrs={"vh.role": "agent", "vh.name": "Claude", "vh.model": "opus-5-5"})
        self.beat[mo.CLAUDE] = True
        self.loop.create_task(self._beat(mo.CLAUDE))

    async def join_ds(self) -> None:
        await self._join(mo.DEEPSEEK, name="DeepSeek", attrs={"vh.role": "agent", "vh.name": "DeepSeek", "vh.model": "v3"})
        self.beat[mo.DEEPSEEK] = True
        self.loop.create_task(self._beat(mo.DEEPSEEK))


def _lines(*texts):
    return {"lines": [f"12:00:{i:02d} Bash: {t}" for i, t in enumerate(texts)], "ts": time.time()}


def _join(page, base, run):
    mb._join(page, base)
    page.evaluate(SKEW)


def _still(page, js, want, secs=1.2):
    """js liefert über secs Sekunden durchgehend want (keine Einblendung)."""
    t0 = time.time()
    while time.time() - t0 < secs:
        got = page.evaluate(js)
        assert got == want, ("unerwartet", js[:60], got, want)
        time.sleep(0.15)


def _desktop(page, base, peers, run):
    _join(page, base, run)
    peers.run(peers.join_all())
    run.wait("() => !document.getElementById('btn-vh-board').hidden", 10000)
    peers.run(peers.send(mo.WORKER, "transcript", {"role": "agent", "text": "Claude ist im Call.", "speaker": "Delta"}))
    time.sleep(1.0)
    # kontrolle
    assert not page.evaluate(BOARD_OPEN), "kontrolle: board offen vor dem ersten status"
    assert page.evaluate(BADGE_JS) == "" and page.evaluate(TOAST_JS) == "", "kontrolle: zähler/toast"
    run.shot("0-kontrolle")
    # auto
    peers.run(peers.send(mo.CLAUDE, "operator.status", ST_A))
    run.wait(BOARD_OPEN + " && document.querySelector('#vh-opp-board .vh-opp-doing')")
    assert page.evaluate(TOAST_JS) == "", ("auto: kein toast beim ersten status", page.evaluate(TOAST_JS))
    time.sleep(0.5)
    run.shot("1-auto-panel")
    # zu
    page.click("#btn-vh-board")
    run.wait("() => document.getElementById('vh-opp-board').hidden")
    # toast + zähler
    peers.run(peers.send(mo.CLAUDE, "operator.status", ST_B))
    run.wait(TOAST_JS.replace("t.textContent : ''", "t.textContent.includes('Claude: Tests laufen') : false"))
    t_on = time.time()
    assert page.evaluate(TOAST_JS) == "Claude: " + ST_B["doing"], ("toast text", page.evaluate(TOAST_JS))
    run.wait(f"() => ({BADGE_JS})() === '1'")
    assert not page.evaluate(BOARD_OPEN), "zu: board wieder geöffnet"
    run.shot("2-toast-badge")
    run.wait("() => document.getElementById('vh-tuo-toast').hidden", 6000)
    dur = time.time() - t_on
    assert 3.0 <= dur <= 5.0, ("toast dauer", round(dur, 2))
    # doppelt
    peers.run(peers.send(mo.CLAUDE, "operator.status", ST_B))
    _still(page, TOAST_JS, "")
    assert page.evaluate(BADGE_JS) == "1", ("doppelt zähler", page.evaluate(BADGE_JS))
    # agent2
    peers.run(peers.join_ds())
    run.wait("() => document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot=\"agent\"].in').length >= 2", 10000)
    peers.run(peers.send(mo.DEEPSEEK, "operator.status", ST_D))
    run.wait(TOAST_JS.replace("t.textContent : ''", "t.textContent.startsWith('DeepSeek: ') : false"))
    assert page.evaluate(TOAST_JS) == "DeepSeek: " + ST_D["doing"], ("toast ds", page.evaluate(TOAST_JS))
    run.wait(f"() => ({BADGE_JS})() === '2'")
    assert not page.evaluate(BOARD_OPEN), "agent2: board geöffnet"
    # gesehen
    page.click("#btn-vh-board")
    run.wait(BOARD_OPEN)
    run.wait(f"() => ({BADGE_JS})() === ''")
    page.click("#btn-vh-board")
    run.wait("() => document.getElementById('vh-opp-board').hidden")
    assert page.evaluate(BADGE_JS) == "", "gesehen: zähler zurück"
    run.wait("() => document.getElementById('vh-tuo-toast').hidden", 6000)
    # drossel (Aktivität)
    peers.run(peers.send(mo.CLAUDE, "operator.activity", _lines("Build gestartet")))
    run.wait(TOAST_JS.replace("t.textContent : ''", "t.textContent === 'Claude: Build gestartet' : false"))
    run.wait("() => document.getElementById('vh-tuo-toast').hidden", 6000)
    page.evaluate("() => { window.__vhSkew += 10000; }")   # gut 14 s später: noch gedrosselt
    peers.run(peers.send(mo.CLAUDE, "operator.activity", _lines("Build gestartet", "Lint grün")))
    _still(page, TOAST_JS, "")
    # anderer Agent unabhängig
    peers.run(peers.send(mo.DEEPSEEK, "operator.activity", _lines("Logs geladen")))
    run.wait(TOAST_JS.replace("t.textContent : ''", "t.textContent === 'DeepSeek: Logs geladen' : false"))
    run.wait("() => document.getElementById('vh-tuo-toast').hidden", 6000)
    page.evaluate("() => { window.__vhSkew += 6000; }")    # über 20 s nach der ersten Einblendung
    peers.run(peers.send(mo.CLAUDE, "operator.activity", _lines("Build gestartet", "Lint grün", "Tests grün")))
    run.wait(TOAST_JS.replace("t.textContent : ''", "t.textContent === 'Claude: Tests grün' : false"))
    assert page.evaluate(WORKING_JS) == 0, "working gesetzt"
    run.wait("() => document.getElementById('vh-tuo-toast').hidden", 6000)
    # reload im selben Call: Wiederholung vom Worker öffnet nicht erneut
    _join(page, base, run)
    run.wait("() => !document.getElementById('btn-vh-board').hidden", 10000)
    time.sleep(0.8)
    peers.run(peers.send(mo.WORKER, "operator.status", {**ST_B, "op": mo.CLAUDE, "age_s": 30, "replay": True}))
    _still(page, BOARD_OPEN, False, 1.5)
    # neuer Call: auflegen, wieder beitreten, erster Status öffnet einmal
    page.click("#btn-vh-call")
    run.wait("() => !(window.lkRoom && window.lkRoom.state === 'connected')", 10000)
    time.sleep(1.5)
    _join(page, base, run)
    run.wait("() => !document.getElementById('btn-vh-board').hidden", 10000)
    time.sleep(0.8)
    peers.run(peers.send(mo.CLAUDE, "operator.status", ST_A))
    run.wait(BOARD_OPEN + " && document.querySelector('#vh-opp-board .vh-opp-doing')")


def _phone(page, base, peers, run):
    _join(page, base, run)
    peers.run(peers.join_all())
    run.wait("() => !document.getElementById('btn-vh-board').hidden", 10000)
    peers.run(peers.send(mo.WORKER, "transcript", {"role": "agent", "text": "Claude ist im Call.", "speaker": "Delta"}))
    run.wait("() => document.querySelectorAll('#vh-transcript .vh-tr-row').length >= 1")
    time.sleep(1.0)
    # kontrolle
    assert page.evaluate(PEEK_JS) == "" and page.evaluate(TRV_JS), "kontrolle: mini-zeile"
    assert page.evaluate(TAB_BADGE_JS) == "", ("kontrolle badge", page.evaluate(TAB_BADGE_JS))
    run.shot("0-kontrolle")
    # status
    peers.run(peers.send(mo.CLAUDE, "operator.status", ST_A))
    run.wait(PEEK_JS.replace("p.textContent : ''", "p.textContent === 'Claude: " + ST_A["doing"] + "' : false"))
    t_on = time.time()
    assert not page.evaluate(TRV_JS), "status: mitschrift unter der einblendung sichtbar"
    run.wait(f"() => ({TAB_BADGE_JS})() === '.'", 3000)
    mini, peek = run.box("#vhm-ts"), run.box("#vhm-peek")
    assert mini and peek and peek["x"] >= mini["x"] and peek["r"] <= mini["r"] and peek["y"] >= mini["y"] and peek["b"] <= mini["b"], \
        ("peek in mini-zeile", mini, peek)
    for s in ("#vh-pres-add", "#vh-bottom-bar"):
        assert mb._ov(peek, run.box(s)) == 0, ("peek überlappt", s)
    run.shot("1-mini-zeile")
    _still(page, "() => window.vhmState().open || !document.getElementById('vh-opp-board').hidden", False, 1.0)
    run.wait("() => !(" + PEEK_JS + ")()", 8000)
    dur = time.time() - t_on
    assert 5.0 <= dur <= 7.0, ("mini dauer", round(dur, 2))
    assert page.evaluate(TRV_JS), "mitschrift danach zurück"
    assert not page.evaluate("() => window.vhmState().open"), "kein auto-sheet"
    # drossel
    peers.run(peers.send(mo.CLAUDE, "operator.activity", _lines("Build gestartet")))
    run.wait(PEEK_JS.replace("p.textContent : ''", "p.textContent === 'Claude: Build gestartet' : false"))
    run.wait("() => !(" + PEEK_JS + ")()", 8000)
    page.evaluate("() => { window.__vhSkew += 10000; }")   # gut 16 s später: noch gedrosselt
    peers.run(peers.send(mo.CLAUDE, "operator.activity", _lines("Build gestartet", "Lint grün")))
    _still(page, PEEK_JS, "")
    page.evaluate("() => { window.__vhSkew += 6000; }")
    peers.run(peers.send(mo.CLAUDE, "operator.activity", _lines("Build gestartet", "Lint grün", "Tests grün")))
    run.wait(PEEK_JS.replace("p.textContent : ''", "p.textContent === 'Claude: Tests grün' : false"))
    run.wait("() => !(" + PEEK_JS + ")()", 8000)
    # beitritt: DeepSeek kommt mit Stand (Wiederholung vom Worker)
    peers.run(peers.join_ds())
    run.wait("() => document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot=\"agent\"].in').length >= 2", 10000)
    time.sleep(0.5)
    rep = {**ST_D2, "op": mo.DEEPSEEK, "age_s": 40, "replay": True}
    peers.run(peers.send(mo.WORKER, "operator.status", rep))
    run.wait(PEEK_JS.replace("p.textContent : ''", "p.textContent === 'DeepSeek: " + ST_D2["doing"] + "' : false"))
    run.wait(f"() => ({TAB_BADGE_JS})() === '.'", 3000)
    run.shot("2-beitritt")
    run.wait("() => !(" + PEEK_JS + ")()", 8000)
    peers.run(peers.send(mo.WORKER, "operator.status", rep))
    _still(page, PEEK_JS, "")
    assert not page.evaluate("() => window.vhmState().open"), "kein auto-sheet (beitritt)"
    assert page.evaluate(WORKING_JS) == 0, "working gesetzt"


def run(d: str) -> int:
    proc, lk, tmp = mo._start_lk()
    srv, base = mb._serve(mb.WEB)
    results = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for tag, w, h, touch, mode in (("1280-de-dark", 1280, 800, False, _desktop),
                                           ("390-de-dark", 390, 844, True, _phone)):
                peers = Peers(lk)
                ctx = mb._context(browser, w, h, "de", "dark", touch)
                page = ctx.new_page()
                errors, notfound = [], []
                page.on("console", lambda m, e=errors, n=notfound: (n if "404" in m.text else e).append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda x, e=errors: e.append(str(x)))
                mo._route(page, lk)
                r = mb.Run(page, d, tag)
                try:
                    mode(page, base, peers, r)
                    errs = [e for e in errors if "favicon" not in e]
                    assert not errs, ("console", errs[:5])
                    results.append((tag, True, f"ok ({len(notfound)} lokale /api-404)"))
                except Exception as e:  # noqa: BLE001
                    r.shot("FAIL")
                    import traceback
                    tb = [f"{f.lineno}" for f in traceback.extract_tb(e.__traceback__) if f.filename.endswith("einblendung_ui.py")]
                    results.append((tag, False, f"{e!r} @ {','.join(tb)} | console={errors[:3]}"))
                finally:
                    ctx.close()
                    peers.run(peers.close())
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    for tag, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {tag}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/vh-einblendung"
    Path(out).mkdir(parents=True, exist_ok=True)
    sys.exit(run(out))
