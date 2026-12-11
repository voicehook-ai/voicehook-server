"""E2E Decision Board blendet sich ein (Produktentscheidung 19.10.2026): Ein Agent stellt per decide eine
Frage, die Call-Seite öffnet das Panel Entscheidungen sofort und sichtbar, ohne show().

Echter lokaler livekit-server + livekit-client im Browser (Harness wie mobile_tab_sheet.py),
Worker-Ersatz schickt delta.decisions (reset, upsert) wie apps/agent/decisions.py.
Geprüft bei 1280 x 800 (Desktop), 390 x 844 und 320 x 568 (Handy, Touch), DE:

  neu       anderes Panel offen (Desktop Statusboard, Handy Tab Log), neue offene Entscheidung
            mit 3 Optionen -> Panel Entscheidungen sichtbar (Handy: Sheet auf Tab Entscheidungen),
            Mitte der Kopfzeile nicht verdeckt, 0 px Überlappung mit Plus-Pill und Knopfleiste
  zu        Mensch schließt das Panel; Update desselben Items, reset + Replay und ein schon
            entschiedenes neues Item öffnen NICHT
  reload    Seite neu laden, erneuter Beitritt, reset + Replay des bekannten Items -> bleibt zu
  wieder    nächste neue offene Entscheidung öffnet wieder
  zen       Ring-Modus Zen gewählt, Panel zu, neue Entscheidung -> sichtbar
  musik     Call im Musikmodus (Modus-Knopf, sonst body.vh-mode-music wie setMode), Panel zu,
            neue Entscheidung -> sichtbar
0 Console-Errors, kein horizontaler Scroll.

Lauf: python3 tests/e2e/decision_autoshow.py [shot_dir]   (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web python3 tests/e2e/decision_autoshow.py   (Positivkontrolle: main ROT)
Env: LIVEKIT_SERVER_BIN, VH_W (nur diese Breite, z. B. 320).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
import mobile_board_sheet as mb  # noqa: E402

mo = mb.mo
WEB = Path(os.environ.get("VH_WEB") or mb.WEB)
TOPIC = "delta.decisions"


def _item(i: str, n: int, state: str = "open", **extra) -> dict:
    it = {"id": i, "n": n, "op": mo.CLAUDE, "agent": "Claude", "q": f"Frage Nummer {n}: welche Variante nehmen wir?",
          "options": ["Variante A", "Variante B", "Variante C"], "rec": 1, "state": state, "created": time.time()}
    return {**it, **extra}


VIS_JS = """() => { const p = document.getElementById('vh-opp-dec'); if (!p || p.hidden) return null;
  const cs = getComputedStyle(p); if (cs.display === 'none' || cs.visibility === 'hidden') return null;
  for (let e = p; e; e = e.parentElement) { const s = getComputedStyle(e);
    if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) return null; }
  const r = p.getBoundingClientRect(); if (r.width < 40 || r.height < 40) return null;
  if (r.bottom <= 0 || r.top >= innerHeight || r.right <= 0 || r.left >= innerWidth) return null;
  const x = Math.min(innerWidth - 2, Math.max(1, r.left + r.width / 2)), y = Math.min(innerHeight - 2, Math.max(1, r.top + Math.min(40, r.height / 2)));
  const top = document.elementFromPoint(x, y);
  return { x: r.left, y: r.top, w: r.width, h: r.height, b: r.bottom, top: !!(top && p.contains(top)) }; }"""
DIAG_JS = """() => ({ m: window.vhmState ? window.vhmState() : null, has: !!(window.vhDecHas && window.vhDecHas()),
  hidden: document.getElementById('vh-opp-dec').hidden, btn: document.getElementById('btn-vh-dec').hidden })"""
SCROLL_JS = "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"


class Run(mb.Run):
    def dec(self):
        return self.page.evaluate(VIS_JS)

    def expect_open(self, name, t=4.0):
        end = time.time() + t
        v = None
        while time.time() < end:
            v = self.dec()
            if v and v["top"]:
                break
            time.sleep(0.1)
        assert v and v["top"], (name, "Panel Entscheidungen nicht sichtbar", v, self.page.evaluate(DIAG_JS))
        time.sleep(0.4)   # Einblend-Animation
        v = self.dec()
        assert v and v["top"], (name, "Panel verdeckt", v)
        box = self.box("#vhm-ts" if self.phone else "#vh-opp-dec")
        ovs = {}
        for k, s in {"plus": "#vh-pres-add", "knoepfe": "#vh-bottom-bar"}.items():
            o = self.box(s)
            if o:
                ovs[k] = round(mb._ov(box, o), 1)
        assert all(x == 0 for x in ovs.values()), (name, "überlappung", ovs)
        sc = self.page.evaluate(SCROLL_JS)
        assert sc <= 0, (name, "horizontaler Scroll", sc)
        self.log.append((self.tag, name, round(v["y"]), round(v["b"]), ovs, ""))
        self.shot(name)

    def expect_closed(self, name, t=1.5):
        time.sleep(t)
        v = self.dec()
        assert not v, (name, "Panel wieder aufgegangen", v)

    def close(self):
        if self.phone:
            self.page.evaluate("() => window.vhOppSet('decisions', false)")   # wie der Tab-Schließer
        else:
            self.page.click("#vh-opp-dec .vh-opp-x")
        self.wait("() => document.getElementById('vh-opp-dec').hidden")


def _send(peers, *objs):
    for o in objs:
        peers.run(peers.send(mo.WORKER, TOPIC, o))


def _scenario(page, base, peers, run):
    mb._join(page, base)
    peers.run(peers.join_all())
    run.phone = page.evaluate("() => document.documentElement.classList.contains('vh-phone')")
    run.wait("() => !!(window.vhDecCtx && window.vhDecCtx.worker())", 10000)   # Worker als voice-ai erkannt
    if not run.phone:
        run.wait("() => !document.getElementById('btn-vh-board').hidden", 10000)
    peers.run(peers.send(mo.CLAUDE, "operator.status", mb.BOARD))
    peers.run(peers.send(mo.CLAUDE, "operator.activity", {"lines": mb.LINES, "ts": time.time()}))
    # anderes Panel offen (wie per show): Desktop Statusboard, Handy Tab Log
    other = "log" if run.phone else "board"
    peers.run(peers.send(mo.WORKER, "delta.ui", {"panel": other, "open": True}))
    if run.phone:
        run.wait("() => { const s = window.vhmState(); return s.open && s.tab === 'log'; }")
    else:
        run.wait("() => !document.getElementById('vh-opp-board').hidden")
    time.sleep(0.5)
    assert not run.dec(), "Entscheidungen schon offen"

    _send(peers, {"op": "upsert", "item": _item("dA", 1)})
    run.expect_open("1-neu")
    if run.phone:
        st = page.evaluate("() => window.vhmState()")
        assert st["open"] and st["tab"] == "dec", ("1-neu", "sheet", st)

    run.close()
    _send(peers, {"op": "upsert", "item": _item("dA", 1, q="Frage Nummer 1, neu formuliert?")})
    run.expect_closed("2-update")
    _send(peers, {"op": "reset"}, {"op": "upsert", "item": _item("dA", 1)})
    run.expect_closed("2-replay")
    _send(peers, {"op": "upsert", "item": _item("dZ", 9, state="decided", verdict="yes", by="Inhaber", by_id=mo.HOST,
                                               at=time.time(), locked=True)})
    run.expect_closed("2-entschieden")

    page.reload()
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
    run.wait("() => !!(window.vhDecCtx && window.vhDecCtx.worker())", 10000)
    time.sleep(0.5)
    _send(peers, {"op": "reset"}, {"op": "upsert", "item": _item("dA", 1)},
          {"op": "upsert", "item": _item("dZ", 9, state="decided", verdict="yes", by="Inhaber", by_id=mo.HOST,
                                         at=time.time(), locked=True)})
    run.wait("() => window.vhDecHas && window.vhDecHas()", 10000)
    run.expect_closed("3-reload")

    _send(peers, {"op": "upsert", "item": _item("dB", 2)})
    run.expect_open("4-wieder")
    run.close()

    # Zen: Modus per Experimental-Store (wie der Zen-Knopf: work = true)
    page.evaluate("""() => { try { const k = 'vh-exp-p-v1'; const o = JSON.parse(localStorage.getItem(k) || '{}');
      o.work = true; localStorage.setItem(k, JSON.stringify(o)); } catch (_) {} }""")
    time.sleep(0.6)
    _send(peers, {"op": "upsert", "item": _item("dC", 3)})
    run.expect_open("5-zen")
    run.close()

    # Musik: Call im Musikmodus (Modus-Knopf, wie der Mensch)
    switched = page.evaluate("""() => { const b = document.querySelector('#vh-mode-row .vh-seg[data-mode="music"]');
      if (b && b.getClientRects().length) { b.click(); return 'knopf'; }
      document.body.classList.add('vh-mode-music'); return 'klasse'; }""")
    time.sleep(0.8)
    run.log.append((run.tag, "musik via " + switched, 0, 0, {}, ""))
    _send(peers, {"op": "upsert", "item": _item("dD", 4)})
    run.expect_open("6-musik")


def _one(browser, base, lk, w, h, d, tag):
    peers = mb.Peers(lk)
    touch = w < 700
    ctx = mb._context(browser, w, h, "de", "dark", touch)
    ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-dec')) { sessionStorage.setItem('vhx-dec', '1');"
                        " localStorage.removeItem('vh-mtab-v1'); localStorage.removeItem('vh-exp-p-v1'); } } catch (_) {}")
    page = ctx.new_page()
    errors, notfound = [], []
    page.on("console", lambda m: (notfound if "404" in m.text else errors).append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk)
    run = Run(page, d, tag)
    run.phone = touch
    try:
        _scenario(page, base, peers, run)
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
    srv, base = mb._serve(WEB)
    results, table = [], []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            sizes = ((1280, 800), (390, 844), (320, 568))
            only = os.environ.get("VH_W")
            for w, h in [x for x in sizes if not only or str(x[0]) == only]:
                tag = f"{w}"
                err, log, nf = _one(browser, base, lk, w, h, d, tag)
                table += log
                results.append((tag, not err, err or f"ok ({nf} lokale /api-404)"))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    print("Bounding-Boxes (Panel oben/unten, Überlappung px²):")
    for row in table:
        print("  ", *row)
    for tag, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {tag}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/vh-dec-autoshow"
    Path(out).mkdir(parents=True, exist_ok=True)
    sys.exit(run(out))
