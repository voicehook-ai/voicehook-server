"""E2E show (Produktentscheidung 10.10.2026): Karten in der Call-Seite. Echter lokaler livekit-server,
echter API-Server (REST-Bridge und /mcp), echter livekit-client im Browser, Worker-Ersatz mit
dem echten BoardCache (Wiederholung der letzten 20 Karten für neu geladene Browser).

Je Breite 1280, 390 und 320, je hell und dunkel:
  preview  Text-Karte -> nur Vorschau oben links (Großansicht bleibt zu), XSS-Text bleibt Text
  newest   Code, Bild (SVG; mit <script> lehnt der Server ab, 19.10.), Link -> Vorschau zeigt die neueste,
           Zahl 4, Bild als Thumbnail geladen
  boxes    Vorschau ohne Überlappung mit Brand-Pill, Kopfzeile, Board-/Log-Knöpfen, Chips
  large    Antippen -> Großansicht, neueste oben, Code horizontal scrollbar ohne das Layout zu
           sprengen, Bild ganz sichtbar (contain), Esc / X / Klick außerhalb schließen
  close    eine Karte schließen -> weg, Zahl 3; nach Reload kommen die übrigen 3 wieder
  panel    show(panel cards/board/none) öffnet bzw. schließt Großansicht und Board
  errors   0 Console-Errors
Screenshots nach argv[1]: <theme>_<w>_1_vorschau.png, _2_gross.png.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_chip_emoji as ce  # noqa: E402  (Server-Umgebung, LiveKit, API-Server, Agenten)

mo = ce.mo
from playwright.sync_api import sync_playwright  # noqa: E402

from agent.boardcache import BoardCache  # noqa: E402

SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
FAIL: list[str] = []
LONG_CODE = "def build(x):\n    return " + " + ".join(f"step_{i}(x)" for i in range(30)) + "\n"
THEMES = os.environ.get("VH_THEMES", "dark,light").split(",")
SIZES = [s for s in ((1280, 800), (390, 844), (320, 700)) if str(s[0]) in os.environ.get("VH_SIZES", "1280,390,320").split(",")]
NEW = "%d neu"   # Zähler ungesehener Karten (DE)
XSS = '<img src=x onerror="window.__xss=1"><b>fett</b>'
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500" font-family="system-ui, sans-serif">'
       '<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
       '<path d="M0 0L10 5L0 10z" fill="#1a1a1a"/></marker></defs><rect width="800" height="500" fill="#ffffff"/>'
       '<rect x="40" y="170" width="260" height="160" rx="20" fill="#e3f2f7" stroke="#1a1a1a" stroke-width="4"/>'
       '<text x="170" y="262" font-size="36" text-anchor="middle">Browser</text>'
       '<rect x="500" y="170" width="260" height="160" rx="20" fill="#fdeedd" stroke="#1a1a1a" stroke-width="4"/>'
       '<text x="630" y="262" font-size="36" text-anchor="middle">Server</text>'
       '<line x1="310" y1="250" x2="485" y2="250" stroke="#1a1a1a" stroke-width="6" marker-end="url(#a)"/></svg>')


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        FAIL.append(what)


class Worker(mo.Peers):
    """Worker-Ersatz mit dem echten BoardCache: merkt Karten/Boards der Agenten und schickt
    sie einem (neu) beitretenden Menschen erneut, wie apps/agent/worker.py."""

    async def join_all(self) -> None:
        await self._join(mo.WORKER, agent=True)
        room = self.rooms[mo.WORKER]
        self.cache = BoardCache()

        def on_data(pkt) -> None:
            p = pkt.participant
            if p is not None and (p.attributes or {}).get("vh.role") == "agent":
                self.cache.note(pkt.topic, p.identity, pkt.data)

        def on_join(p) -> None:
            if p.identity == mo.HOST:
                self.loop.create_task(self.cache.replay_to(room, p.identity))
        room.on("data_received", on_data)
        room.on("participant_connected", on_join)


class Show(ce.Agents):
    def show(self, **body) -> dict:
        return self._post("/api/bridge/show", self.rest["A"], body)

    def show_mcp(self, **args) -> dict:
        return self._arun(self._mcp("show", {"session": self.mcp, **args}))

    def join_two(self) -> None:
        self.rest["A"] = self._post("/api/bridge/join", None, {
            "invite_url": self.invite_url(), "label": "Promo-Agent", "model": "claude-opus-5-5", "quiet": True})["session"]
        self.mcp = self._arun(self._mcp("join", {"invite_url": self.invite_url(), "label": "voicehook-dev2",
                                                 "model": "claude-sonnet-5", "quiet": True}))["session"]


STATE = """() => { const pv = document.getElementById('vh-cards-pv'), ov = document.getElementById('vh-cards');
  const R = e => { if (!e) return null; const cs = getComputedStyle(e); if (cs.display === 'none' || e.hidden) return null;
    const b = e.getBoundingClientRect(); if (!b.width || !b.height) return null;
    return {x: +b.left.toFixed(1), y: +b.top.toFixed(1), r: +b.right.toFixed(1), b: +b.bottom.toFixed(1)}; };
  const im = pv && pv.querySelector('img');
  const cards = [...document.querySelectorAll('#vh-cards .vh-card-row')].map(c => ({ kind: c.dataset.kind,
    t: c.querySelector('.vh-card-t').textContent, fresh: !!c.querySelector('.vh-card-new') }));
  const detail = document.querySelector('#vh-cards .vh-card-big');
  const pre = document.querySelector('#vh-cards .vh-card pre'), box = document.querySelector('#vh-cards .vh-cards-box');
  const big = document.querySelector('#vh-cards .vh-card-img');
  const others = {};
  ['#label', '#vhm-head', '#vhm-stack', '#vhm-morebtn', '#vhm-lang', '#btn-vh-board', '#btn-vh-log', '#btn-vh-dec', '#btn-theme',
   '#vh-presence', '#vh-join-gate', '#btn-vh-account', '#btn-vh-lang', '#btn-vh-design', '#vh-info-btn',
   '#vh-transcript-wrap', '#vh-bottom-bar'].forEach(s => { const r = R(document.querySelector(s)); if (r) others[s] = r; });
  const nb = pv && pv.querySelector('.vh-cpv-n');
  return { pv: R(pv), badge: nb && nb.textContent ? R(nb) : null, pvText: pv ? pv.querySelector('.vh-cpv-t').textContent : '', n: pv ? pv.querySelector('.vh-cpv-n').textContent : '',
    thumb: im ? im.naturalWidth : null, ov: !!(ov && !ov.hidden), cards, others, detail: detail ? detail.dataset.kind : null,
    pre: pre ? { sw: pre.scrollWidth, cw: pre.clientWidth } : null,
    box: box ? { sw: box.scrollWidth, cw: box.clientWidth, r: R(box) } : null,
    big: big ? { nw: big.naturalWidth, fit: getComputedStyle(big).objectFit, r: R(big) } : null,
    board: !!R(document.getElementById('vh-opp-board')), xss: window.__xss || 0, svgxss: window.__svgxss || 0,
    xssImg: document.querySelectorAll('#vh-cards img[onerror], #vh-cards b').length, vw: innerWidth, vh: innerHeight }; }"""


def _ov(a, b) -> bool:
    return bool(a and b) and a["x"] < b["r"] and b["x"] < a["r"] and a["y"] < b["b"] and b["y"] < a["b"]


def _pill(page, name: str) -> None:
    """Ausschnitt der Vorschau-Pill (für die Montage), nach der Einblend-Animation."""
    if not SHOTS:
        return
    time.sleep(0.45)
    b = page.evaluate("() => { const r = document.getElementById('vh-cards-pv').getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }")
    page.screenshot(path=os.path.join(SHOTS, name), clip={"x": max(0, b[0] - 8), "y": max(0, b[1] - 8),
                                                          "width": b[2] + 16, "height": b[3] + 16})


def wait(page, js: str, timeout: int = 10000) -> bool:
    try:
        page.wait_for_function(js, timeout=timeout)
        return True
    except Exception:  # noqa: BLE001
        return False


def run_case(browser, base, api, lk_url, w: int, h: int, theme: str, report: dict) -> None:
    tag = f"{theme}_{w}"
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                              device_scale_factor=2)
    ctx.add_init_script(f"try {{ localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (e) {{}}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    page.route("**/api/card/**", lambda r: r.fulfill(response=r.fetch(url=api + "/api/card/" + r.request.url.split("/api/card/", 1)[1])))
    agents = Show(api)
    try:
        page.goto(base + f"/r/{mo.ROOM}?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
        agents.join_two()
        phone = page.evaluate("() => document.documentElement.classList.contains('vh-phone')")
        if phone:
            wait(page, "() => document.querySelectorAll('#vhm-stack .vhm-av').length >= 4", 15000)
        else:
            wait(page, f"() => ({ce.CHIP_TEXTS})().length === 2", 15000)
        time.sleep(0.8)
        # 1) Text-Karte: nur Vorschau, XSS bleibt Text
        agents.show(text=XSS + "\nZweite Zeile", title="Notiz")
        ok = wait(page, "() => { const p = document.getElementById('vh-cards-pv'); return p && !p.hidden; }")
        st = page.evaluate(STATE)
        check(ok and st["pvText"] == "Notiz" and not st["ov"], f"{tag} Text-Karte: Vorschau ja, Großansicht zu ({st['pvText']!r})")
        _pill(page, f"{tag}_0a_pill_text.png")
        # 2) Code (MCP), Bild, Link
        agents.show_mcp(text=LONG_CODE, kind="code", title="build.py")
        wait(page, "() => document.querySelector('#vh-cards-pv .vh-cpv-t').textContent === 'build.py'")
        _pill(page, f"{tag}_0b_pill_code.png")
        agents.show(kind="image", image=SVG, title="Ablauf", context="Ablauf Server")
        agents.show(kind="link", text="https://voicehook.ai/docs/mcp", title="Doku")
        ok = wait(page, f"() => document.querySelector('#vh-cards-pv .vh-cpv-n').textContent === '{NEW % 4}'")
        st = page.evaluate(STATE)
        check(ok and st["pvText"] == "Doku", f"{tag} Vorschau zeigt die neueste (Doku), 4 neu ({st['pvText']!r}, n={st['n']})")
        # Bild-Vorschau: kurz das Bild als neueste zeigen (Thumbnail)
        agents.show(kind="image", image=SVG.replace("Server", "Worker"), title="Ablauf 2", context="Ablauf Worker")
        wait(page, "() => { const i = document.querySelector('#vh-cards-pv img'); return i && i.complete && i.naturalWidth > 0; }")
        time.sleep(0.5)   # Einblend-Animation fertig
        st = page.evaluate(STATE)
        _pill(page, f"{tag}_0c_pill_bild.png")
        check((st["thumb"] or 0) > 0 and st["n"] == NEW % 5, f"{tag} Bild-Karte: Thumbnail geladen ({st['thumb']}), {st['n']}")
        b, p = st["badge"], st["pv"]
        check(b is not None and p is not None and b["x"] >= p["x"] and b["r"] <= p["r"] - 2,
              f"{tag} Zähler liegt ganz in der Pill (Zähler {b}, Pill {p})")
        hits = [k for k, r in st["others"].items() if _ov(st["pv"], r)]
        check(st["pv"] is not None and not hits and st["pv"]["r"] <= st["vw"] and st["pv"]["x"] >= 0,
              f"{tag} Vorschau ohne Überlappung {st['pv']} mit {hits}")
        report[f"{tag}_preview"] = st
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"{tag}_1_vorschau.png"))
        # 3) Historie per Antippen: Liste aller Karten, neueste oben, alle "neu"
        page.click("#vh-cards-pv")
        wait(page, "() => !document.getElementById('vh-cards').hidden")
        time.sleep(0.4)
        st = page.evaluate(STATE)
        kinds = [c["kind"] for c in st["cards"]]
        check(st["ov"] and kinds == ["image", "link", "image", "code", "text"] and all(c["fresh"] for c in st["cards"]),
              f"{tag} Historie: neueste oben, alle neu {kinds}")
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"{tag}_2_liste.png"))
        # Code groß: horizontal scrollbar, Layout hält
        page.click("#vh-cards .vh-card-row[data-kind=code]")
        wait(page, "() => !!document.querySelector('#vh-cards .vh-card-big')")
        st = page.evaluate(STATE)
        check(st["detail"] == "code" and st["pre"] and st["pre"]["sw"] > st["pre"]["cw"] and st["box"]["sw"] <= st["box"]["cw"] + 1,
              f"{tag} Code groß, horizontal scrollbar (pre {st['pre']})")
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"{tag}_3_code.png"))
        page.click("#vh-cards .vh-card-back")
        # Bild groß (contain)
        page.click("#vh-cards .vh-card-row[data-kind=image]")
        wait(page, "() => { const i = document.querySelector('#vh-cards .vh-card-img'); return i && i.complete && i.naturalWidth > 0; }")
        st = page.evaluate(STATE)
        check(st["big"] and st["big"]["nw"] > 0 and st["big"]["fit"] == "contain", f"{tag} Bild groß (contain) {st['big']}")
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"{tag}_2_gross.png"))
        page.click("#vh-cards .vh-card-back")
        # Text groß: XSS bleibt Text
        page.click("#vh-cards .vh-card-row[data-kind=text]")
        wait(page, "() => !!document.querySelector('#vh-cards .vh-card-big')")
        st = page.evaluate(STATE)
        check(st["xss"] == 0 and st["svgxss"] == 0 and st["xssImg"] == 0, f"{tag} XSS/SVG-Skript nicht ausgeführt")
        txt = page.evaluate("() => (document.querySelector('#vh-cards .vh-card-big .vh-card-txt') || {}).textContent || ''")
        check(txt.startswith(XSS), f"{tag} XSS-Payload als Text sichtbar")
        report[f"{tag}_large"] = st
        # 4) Schließen = zurück zur Liste; nichts verschwindet, gesehene sind nicht mehr neu
        page.click("#vh-cards .vh-card-back")
        wait(page, "() => !document.querySelector('#vh-cards .vh-card-big')")
        st = page.evaluate(STATE)
        fresh = [c["kind"] for c in st["cards"] if c["fresh"]]
        check(len(st["cards"]) == 5 and fresh == ["link", "image"], f"{tag} geschlossen, alle 5 in der Historie, neu: {fresh}")
        check(st["n"] == NEW % 2, f"{tag} Pill zeigt 2 neu ({st['n']})")
        page.keyboard.press("Escape")
        check(wait(page, "() => document.getElementById('vh-cards').hidden", 3000), f"{tag} Esc schließt")
        page.click("#vh-cards-pv")
        wait(page, "() => !document.getElementById('vh-cards').hidden")
        page.click("#vh-cards-x")
        check(wait(page, "() => document.getElementById('vh-cards').hidden", 3000), f"{tag} X schließt")
        if not phone:
            page.click("#vh-cards-pv")
            wait(page, "() => !document.getElementById('vh-cards').hidden")
            page.mouse.click(8, h - 8)
            check(wait(page, "() => document.getElementById('vh-cards').hidden", 3000), f"{tag} Klick außerhalb schließt")
        # 5) Reload: alle 5 wieder da, gesehen bleibt gesehen
        page.reload()
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
        ok = wait(page, f"() => {{ const n = document.querySelector('#vh-cards-pv .vh-cpv-n'); return n && n.textContent === '{NEW % 2}'; }}", 15000)
        page.click("#vh-cards-pv")
        wait(page, "() => document.querySelectorAll('#vh-cards .vh-card-row').length === 5")
        st = page.evaluate(STATE)
        check(ok and len(st["cards"]) == 5, f"{tag} nach Reload alle 5 Karten, 2 neu ({st['n']}, {len(st['cards'])})")
        page.keyboard.press("Escape")
        # 6) Panels per show
        agents.show(panel="cards")
        check(wait(page, "() => !document.getElementById('vh-cards').hidden"), f"{tag} show(panel cards) öffnet die Großansicht")
        agents.show(panel="none")
        check(wait(page, "() => document.getElementById('vh-cards').hidden"), f"{tag} show(panel none) schließt")
        agents.show(panel="board")
        ok = wait(page, "() => { const b = document.getElementById('vh-opp-board'); return b && !b.hidden && getComputedStyle(b).display !== 'none'; }")
        check(ok, f"{tag} show(panel board) öffnet das Board")
        agents.show(panel="none")
        check(wait(page, "() => document.getElementById('vh-opp-board').hidden"), f"{tag} show(panel none) schließt das Board")
        time.sleep(0.5)
        check(not errors, f"{tag} 0 Console-Errors {errors[:3]}")
    finally:
        agents.leave_all()
        ctx.close()
        time.sleep(1.0)


def main() -> int:
    proc, lk_url, _tmp = mo._start_lk()
    os.environ["LIVEKIT_URL"] = lk_url
    api_srv, api = ce._api_server()
    web, base = mo._serve(lk_url)
    report: dict = {}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for theme in THEMES:
                for w, h in SIZES:
                    worker = Worker(lk_url)   # je Fall frisch: der Karten-Cache gehört zu einem Call
                    worker.run(worker.join_all())
                    try:
                        run_case(browser, base, api, lk_url, w, h, theme, report)
                    finally:
                        with contextlib.suppress(Exception):
                            worker.run(worker.close())
                        time.sleep(0.5)
            browser.close()
    finally:
        web.shutdown()
        api_srv.should_exit = True
        proc.terminate()
    if SHOTS:
        Path(SHOTS, "boxes.json").write_text(json.dumps(report, indent=1, ensure_ascii=False))
    print("GRÜN" if not FAIL else f"ROT: {len(FAIL)} Fehler", flush=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
