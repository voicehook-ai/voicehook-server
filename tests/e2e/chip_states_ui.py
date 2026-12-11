"""E2E Agenten-Chip: in JEDEM Zustand nur Delta-Indikator plus ganzer Name (Produktentscheidung 10.10.2026, Punkt 13).

Befund live (Raum 89WL): Der Chip des Promo-Agenten zeigte statt des Deltas einen drehenden
Ladekreis und dahinter zwei Pills. Ursache: Ladekreis bei .joining/.connecting (Beitreten ohne
Lebenszeichen, z. B. quiet-Join) ersetzte das Delta; vor #324 standen Zusatz-Texte als Pills daneben.

Echter lokaler livekit-server + livekit-client, ein Operator, Worker-Ersatz. Je Breite 1280 (Chip-
Zeile) und 390 (Handy, Im-Call-Sheet) alle Kombinationen aus
  status ja/nein  x  activity frisch/alt  x  spricht ja/nein  x  arbeitet an Antwort (operator.working)
  ja/nein  x  Label mit/ohne Emoji
plus quiet-Join (Agent ohne Lebenszeichen: verbindet) und "hört nicht zu" (notlisten, Vorrang).
Nach jeder Kombination:
  - im Chip sichtbar nur Delta und Name; kein Ladekreis, keine Zusatz-Pills, Zustandstext nur
    für Screenreader (1 px) und im title des Deltas
  - Name ganz (scrollWidth <= clientWidth)
  - Licht am Delta genau dann, wenn aktiv (spricht, Aktivität frisch, arbeitet an Antwort) und
    nicht "hört nicht zu"; data-state passt (notlisten > working > active > still)
  - Handy: im Im-Call-Sheet dieselbe Aussage am Delta (.vhm-pdl), Name ganz, kein Ladekreis
0 Console-Errors.

Lauf: python3 tests/e2e/chip_states_ui.py [shot_dir]   (Exit 0 = grün)
Env wie multi_operator_ui.py (VH_WEB_DIR = Gegenprobe gegen alten Stand).
"""

from __future__ import annotations

import itertools
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
import multi_operator_ui as mo  # noqa: E402

OP = mo.CLAUDE
NAME = "Promo-Agent"

CHIP_JS = """() => { const el = [...document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot="agent"]')].find(e => e.dataset.op);
  if (!el) return null; const cs = getComputedStyle(el); if (cs.display === 'none') return { hidden: true };
  const vis = e => { const s = getComputedStyle(e), b = e.getBoundingClientRect(); return s.display !== 'none' && s.visibility !== 'hidden' && b.width > 1 && b.height > 1; };
  const kids = [...el.children].filter(vis).map(e => e.className.baseVal !== undefined ? 'svg' : e.className.split(' ')[0]);
  const l = el.querySelector('.vh-pres-label'), run = el.querySelector('.vh-dlt-run'), dl = el.querySelector('.vh-pres-dot');
  const spin = el.querySelector('.vh-pres-spin');
  return { cls: el.className, state: el.dataset.state, kids, label: l.textContent, cut: l.scrollWidth > l.clientWidth,
           spin: !!spin && vis(spin), run: !!run && getComputedStyle(run).display !== 'none', title: dl && dl.title,
           pills: [...document.querySelectorAll('#vh-presence .vh-pres-chip, #vh-presence button')].filter(vis).length }; }"""
SHEET_JS = """() => { const b = document.querySelector('#vhm-parts-body .vhm-part[data-slot="agent"]'); if (!b) return null;
  const sp = b.querySelector(':scope > span:nth-child(2)'), d = sp.querySelector('.vhm-pdl');
  const vis = e => { const s = getComputedStyle(e), r = e.getBoundingClientRect(); return s.display !== 'none' && r.width > 1 && r.height > 1; };
  return { name: sp.firstChild.textContent, cut: sp.scrollWidth > sp.clientWidth + 0.5, on: !!d && d.classList.contains('on'),
           nl: !!d && d.classList.contains('nl'), title: d && d.title, dvis: !!d && vis(d),
           spin: [...document.querySelectorAll('#vhm-ui .vh-pres-spin, #vhm-parts-body .vh-pres-spin')].some(vis) }; }"""


class Peers(mo.Peers):
    async def join_all(self) -> None:   # Worker sofort, der Operator einzeln (quiet-Phase)
        await self._join(mo.WORKER, agent=True)

    async def join_op(self, beat: bool) -> None:
        await self._join(OP, name=NAME, attrs={"vh.role": "agent", "vh.name": NAME, "vh.model": "opus-5-5"})
        self.beat[OP] = beat
        self.loop.create_task(self._beat(OP))


def _set(page, peers, status, act, speak, working, emoji, notlisten):
    st = {"doing": "baut die Startseite", "open": ["Texte"]} if status else {"doing": ""}
    st["emoji"] = "✅" if emoji else ""
    peers.run(peers.send(OP, "operator.status", st))
    if act == "frisch":
        peers.run(peers.send(OP, "operator.activity", {"lines": [f"12:00:{int(time.time()) % 60:02d} Edit: index.html"], "ts": time.time()}))
    else:
        page.evaluate("() => window.vhStaleTestAdvance && window.vhStaleTestAdvance(65000)")
    peers.run(peers.send(mo.WORKER, "transcript.live", {"phase": "start" if speak else "end", "role": "operator", "id": "SP_C",
                                                         "text": "Ich baue gerade.", "op": OP, "interrupted": False}))
    peers.run(peers.send(mo.WORKER, "operator.working", {"op": OP, "on": bool(working)}))
    if notlisten:
        peers.beat[OP] = False
        peers.run(peers.send(OP, "operator.alive", {"alive": True, "ts": time.time(), "idle_s": 30}))
    else:
        peers.beat[OP] = True
        peers.run(peers.send(OP, "operator.alive", {"alive": True, "ts": time.time(), "idle_s": 1}))
    time.sleep(2.4)   # ein Takt von vhAgentAliveSync (2 s)


def _expect_active(c, speak, act, working, notlisten):
    return (speak or act == "frisch" or working) and not notlisten


def _check_desktop(page, combo, base_pills):
    c = page.evaluate(CHIP_JS)
    status, act, speak, working, emoji, notlisten = combo
    assert c and not c.get("hidden"), ("chip fehlt", combo, c)
    assert not c["spin"], ("Ladekreis sichtbar", combo, c)
    assert c["kids"] == ["vh-pres-dot", "vh-pres-label"], ("nur Delta und Name sichtbar", combo, c)
    assert not c["cut"] and c["label"] == ("✅ " if emoji else "") + NAME, ("Name ganz", combo, c)
    want = _expect_active(None, speak, act, working, notlisten)
    speaks = " speak " in f" {c['cls']} "
    if speak:
        assert speaks, ("spricht nicht angekommen", combo, c)
    assert c["run"] == want, ("Licht am Delta", combo, want, c)
    st = "notlisten" if notlisten else "working" if working else "active" if act == "frisch" else "still"
    assert c["state"] == st, ("data-state", combo, st, c)
    assert c["pills"] == base_pills, ("zusätzliche Pills", combo, base_pills, c)
    return c


def _check_phone(page, combo):
    status, act, speak, working, emoji, notlisten = combo
    if not page.evaluate("() => !!document.querySelector('#vhm-parts-body .vhm-part')"):
        page.click("#vhm-stack")
        page.wait_for_function("() => !!document.querySelector('#vhm-parts-body .vhm-part[data-slot=agent]')", timeout=4000)
    time.sleep(0.4)
    p = page.evaluate(SHEET_JS)
    assert p and p["dvis"] and not p["spin"], ("Handy: Delta sichtbar, kein Ladekreis", combo, p)
    assert p["name"] == ("✅ " if emoji else "") + NAME and not p["cut"], ("Handy: Name ganz", combo, p)
    want = _expect_active(None, speak, act, working, notlisten)
    assert p["on"] == want and p["nl"] == bool(notlisten), ("Handy: Delta-Zustand", combo, want, p)
    return p


def _run(page, base, peers, d, w, log):
    page.goto(base + f"/r/{mo.ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
    peers.run(peers.join_all())
    # quiet-Join: Operator ohne Lebenszeichen -> verbindet (vorher: Ladekreis statt Delta)
    peers.run(peers.join_op(beat=False))
    mo._wait(page, "() => { const e = [...document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot=agent]')].find(x => x.dataset.op);"
                   " return e && (e.classList.contains('connecting') || e.classList.contains('joining')); }", 8000)
    time.sleep(0.5)
    if w > 640:
        c = page.evaluate(CHIP_JS)
        assert not c["spin"] and c["kids"] == ["vh-pres-dot", "vh-pres-label"], ("quiet-Join: Ladekreis statt Delta", c)
        assert c["title"] == "verbindet", ("quiet-Join: title", c)
        log.append((w, "quiet-join", c["cls"], c["title"]))
        if d:
            page.locator("#vh-presence").screenshot(path=os.path.join(d, f"{w}-quiet-join.png"))
    peers.beat[OP] = True
    peers.run(peers.send(OP, "operator.alive", {"alive": True, "ts": time.time(), "idle_s": 1}))
    time.sleep(2.4)
    base_pills = page.evaluate(CHIP_JS)["pills"] if w > 640 else 0
    n = 0
    for combo in itertools.product((True, False), ("frisch", "alt"), (False, True), (False, True), (False, True), (False,)):
        _set(page, peers, *combo)
        if w > 640:
            _check_desktop(page, combo, base_pills)
        else:
            _check_phone(page, combo)
        n += 1
    for combo in ((True, "frisch", True, True, True, True), (False, "alt", False, True, False, True)):   # hört nicht zu hat Vorrang
        _set(page, peers, *combo)
        r = _check_desktop(page, combo, base_pills) if w > 640 else _check_phone(page, combo)
        n += 1
        if d:
            (page.locator("#vh-presence") if w > 640 else page.locator("#vhm-parts-body")).screenshot(path=os.path.join(d, f"{w}-notlisten-{n}.png"))
        log.append((w, "notlisten", combo, r.get("title")))
    log.append((w, "kombinationen", n))


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    results, log = [], []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for w, h in ((1280, 800), (390, 844)):
                ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                          has_touch=w <= 640, is_mobile=w <= 640)
                page = ctx.new_page()
                errors: list[str] = []
                page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
                mo._route(page, lk_url)
                peers = Peers(lk_url)
                try:
                    _run(page, base, peers, shot_dir, w, log)
                    errs = [e for e in errors if "favicon" not in e]
                    assert not errs, ("console", errs[:5])
                    results.append((w, True, "alle Kombinationen: nur Delta und ganzer Name, kein Ladekreis, Licht nach Zustand"))
                except Exception as e:  # noqa: BLE001
                    if shot_dir:
                        page.screenshot(path=os.path.join(shot_dir, f"{w}-FAIL.png"))
                    results.append((w, False, f"{e!r} | console={errors[:3]}"))
                finally:
                    ctx.close()
                    peers.run(peers.close())
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    for row in log:
        print("  ", *row)
    for w, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {w}px: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else None
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
    sys.exit(run(out))
