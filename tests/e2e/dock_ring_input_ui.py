"""E2E Ring-Zoom, Mausrad und Plus-Pill neben den Andock-Zonen (Produktentscheidung 10.10.2026, Punkte 9, 11, 12).

Echter lokaler livekit-server + livekit-client (Harness wie status_log_ui.py), 1280 x 800:
  plus      Plus-Pill pulst nur ohne Agenten (Klasse vh-plus-pulse, Animation am "+"); mit
            Agenten statisch sichtbar; geht der letzte Agent, pulst sie wieder
  rad       Mausrad (CDP mouseWheel) über jedem Panel und der gedockten Mitschrift: Ring-Zoom
            unverändert, scrollbarer Inhalt scrollt; über freiem Hintergrund zoomt der Ring
  strg      Strg plus Mausrad mit ganzzahligem Schritt (Browser-Zoom) wird über Panels NICHT
            blockiert; Trackpad-Pinch (Strg plus krummes Delta) über Panels wird geschluckt (die
            Seite skaliert nicht); über dem Ring blockiert der Ring-Zoom wie bisher
  pinch     Zwei-Finger-Pinch (Touch) auf einem Panel zoomt den Ring nicht
  zoom      Ring per Nutzer-Zoom (Mausrad über dem Ring) bis zum Anschlag: Panel-Boxen unverändert,
            nichts klappt zusammen,
            Panels liegen über dem Ring (elementFromPoint in der Mitte trifft das Panel). Der
            Größen-Regler sitzt im Design-Panel, das die Panels schließt (bestehendes Verhalten);
            er setzt denselben Nutzer-Zoom.
0 Console-Errors.

Lauf: python3 tests/e2e/dock_ring_input_ui.py [shot_dir]   (Exit 0 = grün)
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps"))
import dock_zones_ui as dz  # noqa: E402
import multi_operator_ui as mo  # noqa: E402
import status_log_ui as sl  # noqa: E402

RING_JS = "() => { const x = window.vhRingScreen(); return [x.left, x.top, x.right, x.bottom].map(v => Math.round(v)); }"
PLUS_JS = """() => { const p = document.getElementById('vh-pres-plus'), s = p && p.querySelector('svg');
  return p ? { pulse: p.classList.contains('vh-plus-pulse'), anim: s ? getComputedStyle(s).animationName : '',
               vis: !p.hidden && getComputedStyle(p).display !== 'none' } : null; }"""
BOX_JS = """(id) => { const e = document.getElementById(id); const b = e.getBoundingClientRect();
  return { box: [b.left, b.top, b.right, b.bottom].map(Math.round), st: e.scrollTop, sh: e.scrollHeight, ch: e.clientHeight }; }"""
SYN_JS = """([id, dy, ctrl, onRing]) => { let t = document.getElementById(id);
  let x, y; if (onRing) { const r = window.vhRingScreen(); x = (r.left + r.right) / 2; y = r.top + 6; t = document.elementFromPoint(x, y); }
  else { const b = t.getBoundingClientRect(); x = b.left + b.width / 2; y = b.top + Math.min(40, b.height / 2); }
  const ev = new WheelEvent('wheel', { deltaY: dy, deltaMode: 0, ctrlKey: ctrl, bubbles: true, cancelable: true, clientX: x, clientY: y });
  t.dispatchEvent(ev); return { prevented: ev.defaultPrevented, target: t.tagName + '#' + (t.id || '') }; }"""
PINCH_JS = """(id) => { const e = document.getElementById(id), b = e.getBoundingClientRect(), cx = b.left + b.width / 2, cy = b.top + 40;
  const mk = (i, dx) => new Touch({ identifier: i, target: e, clientX: cx + dx, clientY: cy, pageX: cx + dx, pageY: cy });
  e.dispatchEvent(new TouchEvent('touchstart', { touches: [mk(1, -20), mk(2, 20)], targetTouches: [mk(1, -20), mk(2, 20)], bubbles: true, cancelable: true }));
  for (let i = 1; i <= 6; i++) e.dispatchEvent(new TouchEvent('touchmove', { touches: [mk(1, -20 - i * 15), mk(2, 20 + i * 15)], targetTouches: [mk(1, -20 - i * 15), mk(2, 20 + i * 15)], bubbles: true, cancelable: true }));
  e.dispatchEvent(new TouchEvent('touchend', { touches: [], bubbles: true, cancelable: true })); return true; }"""


def _same(a, b, tol=4):
    """Ring-Box gleich bis auf das Wiegen der Kamera (wenige px); Zoom ändert sie um viele px."""
    return all(abs(x - y) <= tol for x, y in zip(a, b, strict=True))


def _wheel(cdp, x, y, dy):
    cdp.send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": dy})


def _run(page, base, peers, d, log):
    sl._join(page, base)
    time.sleep(1.0)
    p = page.evaluate(PLUS_JS)
    assert p and p["vis"] and p["pulse"] and p["anim"] == "vh-plus-pulse", ("plus ohne Agent pulst", p)
    peers.run(peers.join_all())
    mo._wait(page, "() => !document.getElementById('btn-vh-board').hidden", 10000)
    mo._wait(page, f"() => !({PLUS_JS})().pulse", 6000)
    p = page.evaluate(PLUS_JS)
    assert p["vis"] and p["anim"] == "none", ("plus mit Agent statisch sichtbar", p)
    log.append(("plus", "ohne Agent pulst, mit Agent statisch"))
    peers.run(peers.send(mo.CLAUDE, "operator.status", sl.BOARD_C))
    peers.run(peers.send(mo.CLAUDE, "operator.activity", {"lines": [f"12:00:{i:02d} Bash: Schritt {i}" for i in range(15)], "ts": time.time()}))
    for i in range(14):
        peers.run(peers.send(mo.WORKER, "transcript", {"role": "user", "text": f"Zeile {i} der Mitschrift, damit sie scrollt."}))
    mo._wait(page, "() => !document.getElementById('vh-opp-board').hidden")   # erster Status öffnet das Board (Einblendung)
    for k in ("log", "dec"):
        page.click(f"#btn-vh-{k}")
    mo._wait(page, "() => ['board','log','dec'].every(k => !document.getElementById('vh-opp-' + k).hidden)")
    page.evaluate("() => { window.vhDock.place('wrap', 'l'); }")
    time.sleep(0.6)
    info = page.evaluate("() => window.vhDock.info()")
    assert info["wrapZone"] == "l", ("Mitschrift links", info)
    cdp = page.context.new_cdp_session(page)

    # rad: über jedem Panel und der Mitschrift zoomt nichts, Inhalt scrollt
    for pid in ("vh-opp-board", "vh-opp-log", "vh-opp-dec", "vh-transcript"):
        r0 = page.evaluate(RING_JS)
        b0 = page.evaluate(BOX_JS, pid)
        if pid == "vh-transcript":
            page.evaluate("() => { document.getElementById('vh-transcript').scrollTop = 0; }")
            b0 = page.evaluate(BOX_JS, pid)
        x, y = (b0["box"][0] + b0["box"][2]) / 2, b0["box"][1] + min(60, (b0["box"][3] - b0["box"][1]) / 2)
        for _ in range(3):
            _wheel(cdp, x, y, 120)
        time.sleep(0.8)
        r1 = page.evaluate(RING_JS)
        b1 = page.evaluate(BOX_JS, pid)
        assert _same(r1, r0), ("Ring zoomt über", pid, r0, r1)
        if b0["sh"] > b0["ch"] + 4:
            assert b1["st"] > b0["st"], ("Panel scrollt nicht", pid, b0, b1)
        log.append(("rad", pid, "Ring gleich", f"scroll {b0['st']} -> {b1['st']}" if b0["sh"] > b0["ch"] + 4 else "nicht scrollbar"))
    # über freiem Hintergrund (Ring) zoomt es
    r0 = page.evaluate(RING_JS)
    _wheel(cdp, (r0[0] + r0[2]) / 2, r0[1] + 8, -240)
    time.sleep(1.0)
    r1 = page.evaluate(RING_JS)
    assert not _same(r1, r0, 10), ("Ring zoomt über dem Ring nicht", r0, r1)
    log.append(("rad", "Ring", "zoomt", r0, r1))

    # strg: Browser-Zoom nicht blockieren, Trackpad-Pinch über Panels schlucken
    a = page.evaluate(SYN_JS, ["vh-opp-board", 100, True, False])
    b = page.evaluate(SYN_JS, ["vh-opp-board", 3.5, True, False])
    c = page.evaluate(SYN_JS, ["vh-opp-board", 100, False, False])
    rr = page.evaluate(SYN_JS, ["vh-opp-board", 100, True, True])
    assert not a["prevented"] and b["prevented"] and not c["prevented"], ("strg/pinch über Panel", a, b, c)
    assert rr["prevented"], ("über dem Ring: Ring-Zoom blockiert Strg plus Rad wie bisher", rr)
    log.append(("strg", "Panel: Strg+Rad 100 frei, Pinch 3.5 geschluckt, Rad frei", "Ring: Strg+Rad geblockt (Ring-Zoom)"))

    # pinch per Touch auf einem Panel (vorher den Zoom aus dem Strg-Test über dem Ring ausgleiten lassen)
    time.sleep(1.5)
    r0 = page.evaluate(RING_JS)
    page.evaluate(PINCH_JS, "vh-opp-log")
    time.sleep(0.8)
    assert _same(page.evaluate(RING_JS), r0), ("Pinch auf Panel zoomt den Ring", r0, page.evaluate(RING_JS))
    log.append(("pinch", "Panel: Ring gleich"))

    # zoom: Größen-Regler auf Maximum, Panels bleiben, liegen über dem Ring
    time.sleep(1.0)
    g0 = page.evaluate(dz.GEO_JS, dz.HEAD_IDS)
    e0 = page.evaluate("() => window.vhDock.info().eff")
    # Das Design-Panel (Größen-Regler) schließt die Panels (bestehendes Verhalten); dieselbe
    # Nutzer-Zoom-Größe per Mausrad über dem Ring bis zum Anschlag
    rc = page.evaluate(RING_JS)
    for _ in range(25):
        _wheel(cdp, (rc[0] + rc[2]) / 2, (rc[1] + rc[3]) / 2, -120)
        time.sleep(0.05)
    time.sleep(2.0)
    g1 = page.evaluate(dz.GEO_JS, dz.HEAD_IDS)
    e1 = page.evaluate("() => window.vhDock.info().eff")
    ring = page.evaluate(RING_JS)
    assert e1 == e0, ("Zonen nach Ring-Zoom", e0, e1)
    p0 = {n: [round(v) for v in r][:3] for n, r in g0["panels"]}
    p1 = {n: [round(v) for v in r][:3] for n, r in g1["panels"]}
    assert p0 == p1 and [round(v) for v in g0["wrap"]] == [round(v) for v in g1["wrap"]], ("Boxen nach Ring-Zoom", p0, p1)
    hits = page.evaluate("""() => ['vh-opp-board', 'vh-opp-log', 'vh-opp-dec'].map(id => { const e = document.getElementById(id), b = e.getBoundingClientRect();
      const h = document.elementFromPoint(b.left + b.width / 2, b.top + Math.min(30, b.height / 2)); return !!h && (h === e || e.contains(h)); })""")
    assert all(hits), ("Panels über dem Ring", hits)
    assert ring[2] - ring[0] > (g0["obst"]["ring"][2] - g0["obst"]["ring"][0]) * 1.2, ("Ring wurde nicht größer", g0["obst"]["ring"], ring)
    if d:
        page.screenshot(path=os.path.join(d, "1280-ring-gross.png"))
    log.append(("zoom", "Nutzer-Zoom Anschlag: Zonen und Boxen gleich, Panels oben", ring))

    # plus: letzter Agent geht -> wieder Pulsen
    peers.run(peers.close())
    mo._wait(page, f"() => ({PLUS_JS})().pulse", 30000)
    log.append(("plus", "nach dem Gehen wieder Pulsen"))


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    ok, detail, log = False, "", []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800}, has_touch=True)
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            mo._route(page, lk_url)
            peers = sl.Peers(lk_url)
            try:
                _run(page, base, peers, shot_dir, log)
                errs = [e for e in errors if "favicon" not in e]
                assert not errs, ("console", errs[:5])
                ok = True
            except Exception as e:  # noqa: BLE001
                detail = f"{e!r} | console={errors[:3]}"
                if shot_dir:
                    page.screenshot(path=os.path.join(shot_dir, "1280-FAIL.png"))
            finally:
                ctx.close()
                with contextlib.suppress(Exception):
                    peers.run(peers.close())
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    for row in log:
        print("  ", *row)
    print(f"{'PASS' if ok else 'FAIL'} 1280x800: {detail or 'plus/rad/strg/pinch/zoom ok, 0 Console-Errors'}")
    return 0 if ok else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
