"""E2E Statusboard + Aktivität: schmales Fenster und Desktop-Freeze (Produktentscheidung 09.10.2026).

Echter lokaler livekit-server + livekit-client im Browser (Harness wie status_log_ui.py),
ein Operator (Claude) schickt operator.status / operator.activity, der Worker-Ersatz die
Mitschrift. Geprüft je Größe:

Handy (html.vh-phone): seit 10.10. sind Board, Log und Entscheidungen Tabs im gemeinsamen
  Sheet unter dem Ring; geprüft in mobile_tab_sheet.py (nutzt den Harness dieser Datei).
Schmales Fenster ohne Touch (560 x 800, kein vh-phone): Knöpfe in der zweiten Reihe,
  Panel öffnet, nichts überlappt die obere Reihe.
Desktop (1280 x 800): Pixelvergleich gegen VH_BEFORE_DIR (alter web/-Stand), geschlossen
  und mit offenem Board; Ring (Canvas) aus, Alter, Uhrzeiten und Agent-Chip maskiert.
0 Console-Errors (lokale /api-404 werden getrennt gezählt).

Lauf: python3 tests/e2e/mobile_board_sheet.py [shot_dir]   (Exit 0 = grün)
Env: LIVEKIT_SERVER_BIN, optional VH_BEFORE_DIR (web/ von main) für den Desktop-Vergleich.
"""

from __future__ import annotations

import http.server
import os
import sys
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
import multi_operator_ui as mo  # noqa: E402

WEB = Path(__file__).resolve().parents[2] / "web"
BEFORE = os.environ.get("VH_BEFORE_DIR")
BOARD = {"doing": "Baut den Fix, ETA 2 min",
         "open": ["Login-Redirect testen", "Changelog ergänzen", "PR zur Review stellen"],
         "done": ["Fehler reproduziert", "Ursache im Token-Refresh gefunden", "Repro-Test geschrieben"]}
LINES = ["12:00:00 Read: web/auth.js gelesen", "12:00:25 Grep: Token-Refresh im Code gesucht",
         "12:00:47 Edit: Refresh-Bedingung in auth.js korrigiert", "12:01:10 Bash: npm test, 42 Tests grün",
         "12:01:29 Bash: Playwright-Lauf Login gestartet"]

BOX_JS = """(sel) => { const e = document.querySelector(sel); if (!e) return null; const cs = getComputedStyle(e);
  if (e.hidden || cs.display === 'none' || cs.visibility === 'hidden') return null;
  const b = e.getBoundingClientRect(); if (!b.width || !b.height) return null;
  return { x: b.left, y: b.top, r: b.right, b: b.bottom, w: b.width, h: b.height }; }"""
STATE_JS = """() => ({ board: !document.getElementById('vh-opp-board').hidden, log: !document.getElementById('vh-opp-log').hidden,
  tr: window.vhmState ? window.vhmState().open : null, ring: window.vhmState ? window.vhmState().ring : null,
  z: +getComputedStyle(document.getElementById('vh-opp')).zIndex,
  zb: +getComputedStyle(document.getElementById('btn-vh-board')).zIndex,
  phone: document.documentElement.classList.contains('vh-phone') })"""


class Peers(mo.Peers):
    async def join_all(self) -> None:
        await self._join(mo.WORKER, agent=True)
        await self._join(mo.CLAUDE, name="Claude", attrs={"vh.role": "agent", "vh.name": "Claude", "vh.model": "opus-5-5"})
        self.beat[mo.CLAUDE] = True
        self.loop.create_task(self._beat(mo.CLAUDE))


def _serve(web: Path) -> tuple[http.server.ThreadingHTTPServer, str]:
    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(web), **k)

        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.split("?")[0] in ("/", f"/r/{mo.ROOM}"):
                self.path = "/voice.html"
            return super().do_GET()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _ov(a, b) -> float:
    if not a or not b:
        return 0.0
    return max(0.0, min(a["r"], b["r"]) - max(a["x"], b["x"])) * max(0.0, min(a["b"], b["b"]) - max(a["y"], b["y"]))


class Run:
    def __init__(self, page, d, tag):
        self.page, self.d, self.tag, self.log = page, d, tag, []

    def box(self, sel):
        return self.page.evaluate(BOX_JS, sel)

    def st(self):
        return self.page.evaluate(STATE_JS)

    def shot(self, name):
        if self.d:
            self.page.screenshot(path=os.path.join(self.d, f"{self.tag}-{name}.png"))

    def wait(self, js, t=8000):
        self.page.wait_for_function(js, timeout=t)


def _join(page, base):
    page.goto(base + f"/r/{mo.ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)


def _context(browser, w, h, lang, theme, touch):
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE" if lang == "de" else "en-US",
                              viewport={"width": w, "height": h}, has_touch=touch, is_mobile=touch)
    ctx.add_init_script(f"""try {{ if (!sessionStorage.getItem('vhx-init')) {{ sessionStorage.setItem('vhx-init', '1');
      localStorage.setItem('vh-theme-v1', '{theme}'); localStorage.setItem('vh-swipe-hint-v1', '1');
      localStorage.removeItem('vh-opp-v1'); }} }} catch (_) {{}}""")
    return ctx


def _call(page, base, peers, run):
    _join(page, base)
    peers.run(peers.join_all())
    run.wait("() => !document.getElementById('btn-vh-board').hidden", 10000)
    peers.run(peers.send(mo.CLAUDE, "operator.status", BOARD))
    if not page.evaluate("() => document.documentElement.classList.contains('vh-phone')"):
        # Desktop: erster Status öffnet das Board einmal (Einblendung, Produktentscheidung 10.10.); der Mensch schließt es
        run.wait("() => !document.getElementById('vh-opp-board').hidden")
        page.click("#btn-vh-board")
        run.wait("() => document.getElementById('vh-opp-board').hidden")
    peers.run(peers.send(mo.CLAUDE, "operator.activity", {"lines": LINES, "ts": time.time()}))
    for role, text, extra in (("user", "Kannst du den Fehler im Login noch heute beheben?", {}),
                              ("agent", "Ich frage Claude, einen Moment.", {"speaker": "Delta"}),
                              ("operator", "Ich baue gerade den Fix, in zwei Minuten ist er fertig.", {"op": mo.CLAUDE, "speaker": "Claude"})):
        peers.run(peers.send(mo.WORKER, "transcript", {"role": role, "text": text, **extra}))
    run.wait("() => document.querySelectorAll('#vh-transcript .vh-tr-row:not(.system)').length >= 3")
    time.sleep(0.8)


def _narrow(page, base, peers, run):
    _call(page, base, peers, run)
    st = run.st()
    assert not st["phone"], "560 ohne Touch darf kein vh-phone sein"
    bb, bl = run.box("#btn-vh-board"), run.box("#btn-vh-log")
    assert bb and bl, "knöpfe 481-640 nicht sichtbar"
    top = [run.box(s) for s in ("#btn-theme", "#btn-info", "#btn-vh-design", "#btn-vh-account", "#btn-vh-lang", "#label")]
    for t in top:
        assert _ov(bb, t) == 0 and _ov(bl, t) == 0, ("knöpfe vs obere reihe", bb, bl, t)
    page.click("#btn-vh-board")
    run.wait("() => !document.getElementById('vh-opp-board').hidden && document.querySelector('#vh-opp-board .vh-opp-doing')")
    pan = run.box("#vh-opp-board")
    for t in top + [bb, bl]:
        assert _ov(pan, t) == 0, ("panel vs obere reihe", pan, t)
    run.log.append((run.tag, "board", round(pan["y"]), round(pan["b"]), None, {}))
    run.shot("board")


FREEZE = "*,*::before,*::after{animation:none !important;transition:none !important;caret-color:transparent !important}body>canvas{visibility:hidden !important}"
# Maskiert: Uhrzeiten/Alter und der Agent-Chip (sein Aktivitäts-Rahmen hängt vom Zeitpunkt ab).
MASK = ["#vh-opp .vh-opp-age", "#vh-opp .vh-opp-t", "#vh-transcript .vh-tr-ts", '#vh-presence .vh-pres-chip[data-slot="agent"]']


def _desktop(page, base, peers, run, d, label):
    _call(page, base, peers, run)
    page.add_style_tag(content=FREEZE)
    time.sleep(0.5)
    shots = {}
    for state in ("zu", "board"):
        if state == "board":
            page.click("#btn-vh-board")
            run.wait("() => !document.getElementById('vh-opp-board').hidden && document.querySelector('#vh-opp-board .vh-opp-doing')")
            time.sleep(0.4)
        p = os.path.join(d, f"desktop-1280-{state}-{label}.png")
        page.screenshot(path=p, mask=[page.locator(s) for s in MASK], animations="disabled")
        shots[state] = p
    geo = page.evaluate("""() => ['btn-vh-board', 'btn-vh-log', 'vh-opp', 'vh-opp-board'].map(id => {
      const e = document.getElementById(id), b = e.getBoundingClientRect(), cs = getComputedStyle(e);
      return [id, Math.round(b.left), Math.round(b.top), Math.round(b.width), Math.round(b.height), cs.fontSize, cs.zIndex, cs.backgroundColor]; })""")
    return shots, geo


def _diff(a: str, b: str, out: str) -> int:
    from PIL import Image, ImageChops

    ia, ib = Image.open(a).convert("RGB"), Image.open(b).convert("RGB")
    if ia.size != ib.size:
        return -1
    dif = ImageChops.difference(ia, ib)
    n = sum(1 for px in dif.get_flattened_data() if px != (0, 0, 0))
    if n:
        dif.point(lambda v: 255 if v else 0).save(out)
    return n


def _one(browser, base, lk, w, h, lang, theme, touch, mode, d, tag):
    peers = Peers(lk)
    ctx = _context(browser, w, h, lang, theme, touch)
    page = ctx.new_page()
    errors, notfound = [], []
    page.on("console", lambda m: (notfound if "404" in m.text else errors).append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk)
    run = Run(page, d, tag)
    try:
        out = mode(page, base, peers, run)
        errs = [e for e in errors if "favicon" not in e]
        assert not errs, ("console", errs[:5])
        return "", run.log, len(notfound), out
    except Exception as e:  # noqa: BLE001
        run.shot("FAIL")
        return f"{e!r} | console={errors[:3]}", run.log, len(notfound), None
    finally:
        ctx.close()
        peers.run(peers.close())


def run(d: str) -> int:
    proc, lk, tmp = mo._start_lk()
    srv, base = _serve(WEB)
    srv0 = base0 = None
    if BEFORE:
        srv0, base0 = _serve(Path(BEFORE))
    results, table = [], []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            err, log, nf, _ = _one(browser, base, lk, 560, 800, "de", "dark", False, _narrow, d, "560-de-dark")
            table += log
            results.append(("560-de-dark", not err, err or f"ok ({nf} lokale /api-404)"))
            # Desktop 1280: nachher (+ vorher, wenn VH_BEFORE_DIR gesetzt)
            outs = {}
            for label, b in (("nachher", base), ("vorher", base0)):
                if not b:
                    continue
                err, _, nf, out = _one(browser, b, lk, 1280, 800, "de", "dark", False,
                                       lambda p, bb, pe, r, label=label: _desktop(p, bb, pe, r, d, label), d, f"1280-{label}")
                results.append((f"1280-{label}", not err, err or f"ok ({nf} lokale /api-404)"))
                outs[label] = out
            if outs.get("vorher") and outs.get("nachher"):
                for state in ("zu", "board"):
                    n = _diff(outs["vorher"][0][state], outs["nachher"][0][state], os.path.join(d, f"desktop-1280-{state}-diff.png"))
                    results.append((f"1280-pixel-{state}", n == 0, f"{n} abweichende Pixel"))
                same = outs["vorher"][1] == outs["nachher"][1]
                results.append(("1280-geometrie", same, f"{outs['nachher'][1]}" if same else f"{outs['vorher'][1]} != {outs['nachher'][1]}"))
            browser.close()
    finally:
        srv.shutdown()
        if srv0:
            srv0.shutdown()
        proc.terminate()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    print("Bounding-Boxes (Panel oben/unten, Dock-Oberkante, Überlappung px²):")
    for row in table:
        print("  ", *row)
    for tag, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {tag}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/vh-mobile-board"
    Path(out).mkdir(parents=True, exist_ok=True)
    sys.exit(run(out))
