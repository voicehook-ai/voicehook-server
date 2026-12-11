"""E2E (echter livekit-server + echter livekit-client): Statusboard und Aktivität ohne
verwaiste Agenten, Panels scrollbar (Produktentscheidung 10.10.2026, Raum FHQL).

orphan (1280 Panels, 390 Tabs im Sheet unter dem Ring):
  - zwei Agenten "opencode" und "dev2" mit Board und Aktivität, Board-Panel offen
  - opencode geht -> nach <= 5 s weder im Board noch in der Aktivität, kein Chip, kein Avatar,
    nicht im "Im Call"-Sheet; dev2 unverändert (Zeile, Farbe)
  - ein spätes transcript.live mit op = gegangener opencode legt nichts neu an
  - Rejoin mit neuer Identität und demselben Label -> genau eine opencode-Zeile, dieselbe Farbe
  - zweiter Agent mit gleichem Label, während opencode da ist -> nicht zusammengelegt (2 Zeilen,
    verschiedene Farben)
scroll (Desktop 1280x800, 1280x700, 1440x900 per Mausrad; Handy 390, 320 per Touch-Geste):
  - Board mit 10 offenen und 10 erledigten Punkten, Aktivität mit 30 Zeilen
  - Mausrad bzw. Wischen über dem Panel scrollt das Panel (scrollTop steigt), die letzte Zeile
    wird sichtbar; Mausrad über dem Panel zoomt den Ring nicht (kein preventDefault)
  - Positivkontrolle: Wischen bzw. Mausrad auf dem Ring außerhalb der Panels wirkt weiter
0 Console-Errors.

Lauf: python3 tests/e2e/opp_orphan_scroll.py [shot_dir]   (Exit 0 = grün)
      VH_WEB_DIR=/pfad/zu/altem/web ... (Positivkontrolle: rot)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import multi_operator_ui as mo  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

OC, DV, OC2, OC3 = "opencode-bridge-e0a8", "dev2-bridge-0ad4", "opencode-bridge-2fc2", "opencode-bridge-77zz"
PHONE = {"device_scale_factor": 3, "is_mobile": True, "has_touch": True,
         "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                       "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"}

STATE = """() => {
  const sec = (id) => [...document.querySelectorAll('#' + id + ' .vh-opp-sec')].map(s => {
    const n = s.querySelector('.vh-opp-nm'); return n ? n.textContent.trim() : ''; });
  const chips = [...document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot="agent"]')]
    .filter(e => getComputedStyle(e).display !== 'none' && e.classList.contains('in'))
    .map(e => ({ op: e.dataset.op, label: e.querySelector('.vh-pres-label').textContent, k: e.dataset.opK || '0' }));
  const av = [...document.querySelectorAll('#vhm-head .vhm-av[data-slot="agent"]')].length;
  return { board: sec('vh-opp-board'), log: sec('vh-opp-log'), chips, av };
}"""


class Peers(mo.Peers):
    async def agent(self, ident: str, label: str) -> None:
        await self._join(ident, name=label, attrs={"vh.role": "agent", "vh.name": label})
        self.beat[ident] = True
        self.loop.create_task(self._beat(ident))


def _wait(fn, limit: float = 8.0, what: str = ""):  # noqa: ANN202
    t0 = time.time()
    last = None
    while time.time() - t0 < limit:
        last = fn()
        if last:
            return last
        time.sleep(0.1)
    raise AssertionError(f"Timeout: {what} (zuletzt {last})")


def _open_call(browser, base, lk_url, w, h, phone):  # noqa: ANN001, ANN202
    args = {"viewport": {"width": w, "height": h}, **(PHONE if phone else {"device_scale_factor": 1})}
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", **args)
    ctx.add_init_script("try { localStorage.setItem('vh-seen-v1', '1'); localStorage.removeItem('vh-opp-v1'); } catch (_) {}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    page.goto(base + f"/r/{mo.ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
    return ctx, page, errors


def _board(peers, ident, name, n_open=1, n_done=0, n_log=1):  # noqa: ANN001
    peers.run(peers.send(ident, "operator.status", {
        "doing": f"{name} arbeitet am Punkt eins mit einer längeren Beschreibung",
        "open": [f"{name} offen {i:02d}: ein offener Punkt mit genug Text für zwei Zeilen" for i in range(n_open)],
        "done": [f"{name} erledigt {i:02d}: ein erledigter Punkt" for i in range(n_done)]}))
    peers.run(peers.send(ident, "operator.activity", {
        "lines": [f"12:{i // 60:02d}:{i % 60:02d} Bash: {name} Schritt {i:02d}" for i in range(n_log)], "ts": time.time()}))


def _shooter(page, shot_dir, w):  # noqa: ANN001, ANN202
    return (lambda n: page.screenshot(path=os.path.join(shot_dir, f"{w}_{n}.png"))) if shot_dir else (lambda n: None)


TAB_JS = """(k) => { if (!window.vhmState().open) document.getElementById('vhm-text').click();
  document.getElementById('vhm-tab-' + k).click(); }"""


def _panel(page, k: str, phone: bool) -> None:
    """Panel öffnen: Desktop per Knopf oben, Handy (seit 10.10.) als Tab im Sheet unter dem Ring."""
    if phone:
        page.evaluate(TAB_JS, k)
    elif page.evaluate("(k) => document.getElementById('vh-opp-' + k).hidden", k):
        page.click("#btn-vh-" + k)   # Board ist nach dem ersten Status schon offen (Einblendung, 10.10.)


def orphan(browser, base, lk_url, w, h, phone, shot_dir) -> str:
    tag = f"orphan {w}{' handy' if phone else ''}"
    ctx, page, errors = _open_call(browser, base, lk_url, w, h, phone)
    shot = _shooter(page, shot_dir, w)
    peers = Peers(lk_url)
    try:
        peers.run(peers._join(mo.WORKER, agent=True))
        peers.run(peers.agent(OC, "opencode"))
        peers.run(peers.agent(DV, "dev2"))
        _wait(lambda: len(page.evaluate(STATE)["chips"]) == 2, what=f"{tag}: zwei Chips")
        time.sleep(0.8)
        _board(peers, OC, "opencode")
        _board(peers, DV, "dev2")
        _panel(page, "board", phone)
        try:
            s0 = _wait(lambda: sorted((s := page.evaluate(STATE))["board"]) == ["dev2", "opencode"] and s, limit=4, what="")
        except AssertionError:
            _board(peers, OC, "opencode")   # erstes Paket kam vor dem Chip an: nochmal
            _board(peers, DV, "dev2")
            s0 = _wait(lambda: sorted((s := page.evaluate(STATE))["board"]) == ["dev2", "opencode"] and s,
                       what=f"{tag}: zwei Board-Zeilen {page.evaluate(STATE)}")
        k = {c["label"]: c["k"] for c in s0["chips"]}
        shot("orphan_0_beide")
        # opencode geht
        peers.beat[OC] = False
        peers.run(peers.leave(OC))
        t0 = time.time()
        s1 = _wait(lambda: (s := page.evaluate(STATE))["board"] == ["dev2"] and [c["label"] for c in s["chips"]] == ["dev2"] and s,
                   limit=5.5, what=f"{tag}: opencode nach dem Gehen weg (<= 5 s)")
        gone_s = time.time() - t0
        assert s1["chips"][0]["k"] == k["dev2"], f"{tag}: dev2 hat die Farbe gewechselt {s1}"
        if phone:
            assert s1["av"] == 1, f"{tag}: Avatar von opencode bleibt {s1}"
            page.click("#vhm-stack")
            time.sleep(0.6)
            parts = page.evaluate("() => [...document.querySelectorAll('#vhm-parts .vhm-part')].map(b => b.textContent)")
            assert not any("opencode" in x for x in parts), f"{tag}: opencode im Im-Call-Sheet {parts}"
            page.evaluate("() => document.querySelectorAll('#vhm-parts [data-vhm-close]').forEach(b => b.click())")
            time.sleep(0.4)
        _panel(page, "log", phone)
        _wait(lambda: page.evaluate(STATE)["log"] == ["dev2"], what=f"{tag}: Aktivität ohne opencode")
        if phone:
            _panel(page, "board", phone)   # Handy: nur ein Tab offen; Board wieder zeigen
        # spätes Ereignis des Gegangenen legt nichts an
        peers.run(peers.send(mo.WORKER, "transcript.live", {"phase": "start", "role": "operator", "id": "SP_late",
                                                             "text": "Bis später", "op": OC}))
        time.sleep(2.5)
        s2 = page.evaluate(STATE)
        assert "opencode" not in s2["board"] and [c["label"] for c in s2["chips"]] == ["dev2"], f"{tag}: spätes Ereignis {s2}"
        shot("orphan_1_gegangen")
        # Rejoin, gleiches Label, neue Identität
        peers.run(peers.agent(OC2, "opencode"))
        _wait(lambda: len(page.evaluate(STATE)["chips"]) == 2, what=f"{tag}: Rejoin-Chip")
        time.sleep(0.8)
        _board(peers, OC2, "opencode")
        try:
            s3 = _wait(lambda: (s := page.evaluate(STATE))["board"].count("opencode") == 1 and len(s["board"]) == 2 and s,
                       what=f"{tag}: Rejoin genau eine opencode-Zeile")
        except AssertionError as e:
            raise AssertionError(f"{e} {page.evaluate(STATE)}") from e
        k3 = {c["label"]: c["k"] for c in s3["chips"]}
        assert k3["opencode"] == k["opencode"], f"{tag}: Rejoin andere Farbe {k} -> {k3}"
        shot("orphan_2_rejoin")
        # zweiter Agent mit gleichem Label: nicht zusammenlegen
        peers.run(peers.agent(OC3, "opencode"))
        _wait(lambda: len(page.evaluate(STATE)["chips"]) == 3, what=f"{tag}: dritter Chip")
        time.sleep(0.8)
        _board(peers, OC3, "opencode")
        s4 = _wait(lambda: (s := page.evaluate(STATE))["board"].count("opencode") == 2 and s, what=f"{tag}: gleiches Label, 2 Zeilen")
        ks = [c["k"] for c in s4["chips"] if c["label"] == "opencode"]
        assert len(set(ks)) == 2, f"{tag}: gleiches Label, gleiche Farbe {s4}"
        assert not errors, f"{tag}: Console-Errors {errors[:5]}"
        return f"{tag}: weg nach {gone_s:.1f} s, spätes Ereignis ignoriert, Rejoin gleiche Farbe, gleiches Label getrennt"
    finally:
        peers.run(peers.close())
        ctx.close()


PANEL = """(id) => { const p = document.getElementById(id); const r = p.getBoundingClientRect();
  const items = p.querySelectorAll('li'); const last = items[items.length - 1]; const lr = last ? last.getBoundingClientRect() : null;
  return { top: p.scrollTop, sh: p.scrollHeight, ch: p.clientHeight, r: { t: r.top, b: r.bottom, l: r.left, rr: r.right },
           lastVisible: !!lr && lr.top >= r.top - 0.5 && lr.bottom <= r.bottom + 0.5, lastText: last ? last.textContent : '' }; }"""


def scroll(browser, base, lk_url, w, h, phone, shot_dir) -> str:
    tag = f"scroll {w}x{h}{' handy' if phone else ''}"
    ctx, page, errors = _open_call(browser, base, lk_url, w, h, phone)
    shot = _shooter(page, shot_dir, w)
    peers = Peers(lk_url)
    try:
        page.evaluate("""() => { window.__vhWheelPrevented = 0; window.addEventListener('wheel', (e) => {
          setTimeout(() => { if (e.defaultPrevented) window.__vhWheelPrevented++; }, 0); }, { passive: true }); }""")
        peers.run(peers._join(mo.WORKER, agent=True))
        peers.run(peers.agent(DV, "dev2"))
        _wait(lambda: len(page.evaluate(STATE)["chips"]) == 1, what=f"{tag}: Chip")
        time.sleep(0.8)
        _board(peers, DV, "dev2", n_open=10, n_done=10, n_log=30)
        if not phone:   # Board kappt je Agent auf 10+10: zweiter Agent, damit es auch bei 900 px überläuft
            peers.run(peers.agent(OC, "opencode"))
            _wait(lambda: len(page.evaluate(STATE)["chips"]) == 2, what=f"{tag}: zweiter Chip")
            time.sleep(0.8)
            _board(peers, OC, "opencode", n_open=10, n_done=10, n_log=30)
        _panel(page, "board", phone)
        _wait(lambda: page.evaluate("() => !document.getElementById('vh-opp-board').hidden"), what=f"{tag}: Board offen")
        time.sleep(0.5)
        p0 = page.evaluate(PANEL, "vh-opp-board")
        assert p0["sh"] > p0["ch"] + 20, f"{tag}: Board passt ohne Scrollen ({p0})"
        time.sleep(0.5)
        p0 = page.evaluate(PANEL, "vh-opp-board")
        assert not p0["lastVisible"], f"{tag}: letzte Zeile schon sichtbar ({p0})"
        cx, cy = (p0["r"]["l"] + p0["r"]["rr"]) / 2, (p0["r"]["t"] + p0["r"]["b"]) / 2
        if phone:
            cdp = ctx.new_cdp_session(page)
            y0 = p0["r"]["b"] - 12
            for _ in range(18):   # echtes Wischen (Touch-Ereignisse), Finger im Panel (Tab-Leiste: kleinere Fläche, mehr Züge)
                cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": cx, "y": y0}]})
                for i in range(1, 9):
                    cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": cx, "y": y0 - i * 8}]})
                    time.sleep(0.016)
                cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
                time.sleep(0.15)
                if page.evaluate(PANEL, "vh-opp-board")["lastVisible"]:
                    break
        else:
            page.mouse.move(cx, cy)
            for _ in range(15):
                page.mouse.wheel(0, 240)
                time.sleep(0.08)
                if page.evaluate(PANEL, "vh-opp-board")["lastVisible"]:
                    break
        time.sleep(2.2)   # zwei Neuaufbauten des Panels (je 1 s): die Position muss bleiben
        p1 = page.evaluate(PANEL, "vh-opp-board")
        assert p1["top"] > p0["top"] and p1["lastVisible"], f"{tag}: Board nicht gescrollt bzw. zurückgesprungen {p0} -> {p1}"
        if not phone:
            assert page.evaluate("() => window.__vhWheelPrevented") == 0, f"{tag}: Mausrad über dem Panel abgefangen (Ring-Zoom)"
        shot(f"scroll_{w}x{h}_board_unten")
        # Positivkontrolle: Ring außerhalb der Panels
        if phone:
            page.click("#vhm-text")   # Sheet zu, damit der Ring frei ist
            time.sleep(0.5)
            rx, ry = w / 2, h * 0.3
            cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": rx + 80, "y": ry}]})
            for i in range(1, 9):
                cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": rx + 80 - i * 20, "y": ry}]})
                time.sleep(0.016)
            cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            _wait(lambda: page.evaluate("() => { const n = document.getElementById('vh-swipe-name'); return !!n && n.classList.contains('on'); }"),
                  limit=3, what=f"{tag}: Wischen auf dem Ring wechselt den Style nicht mehr")
        else:
            n0 = page.evaluate("() => window.__vhWheelPrevented")
            page.mouse.move(w * 0.3, h * 0.35)
            page.mouse.wheel(0, 120)
            time.sleep(0.2)
            assert page.evaluate("() => window.__vhWheelPrevented") > n0, f"{tag}: Mausrad auf dem Ring wirkt nicht mehr (Zoom)"
        assert not errors, f"{tag}: Console-Errors {errors[:5]}"
        return f"{tag}: Board scrollt bis zur letzten Zeile, Ring-Geste außerhalb wirkt"
    finally:
        peers.run(peers.close())
        ctx.close()


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    results = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            cases = [(orphan, 1280, 800, False), (orphan, 390, 844, True),
                     (scroll, 1280, 800, False), (scroll, 1280, 700, False), (scroll, 1440, 900, False),
                     (scroll, 390, 844, True), (scroll, 320, 640, True)]
            for fn, w, h, phone in cases:
                try:
                    results.append((f"{fn.__name__} {w}x{h}", True, fn(browser, base, lk_url, w, h, phone, shot_dir)))
                except Exception as e:  # noqa: BLE001
                    results.append((f"{fn.__name__} {w}x{h}", False, repr(e)[:600]))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    print(json.dumps({"pass": sum(r[1] for r in results), "total": len(results)}))
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
