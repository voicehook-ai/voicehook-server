"""E2E minimierte Mitschrift (Ticker), Produktentscheidung 08.10.2026.

Bug: minimiert sah Inhaber nur seine eigenen Sätze, Deltas und des Operators Sätze fehlten
(zeitweise). Ursache: Live schickt das finale Nutzer-Transkript erst NACH der Antwort
(turn_complete); die Zeile sortiert sich im Verlauf per t davor ein, überschrieb aber den
einzeiligen Ticker. Dazu Inhabers Wunsch: auf dem Desktop zeigt der Ticker eine Aussage,
die länger als eine Zeile ist, zweizeilig ohne Ellipsis, scrollt zeilenweise mit und geht
nach Sprechende (oder Fallback) wieder auf eine Zeile.

Echter lokaler livekit-server + livekit-client im Browser, Worker-Ersatz sendet
`transcript` / `transcript.live` wie der Worker. Geprüft:

  race      Live-Reihenfolge: Delta antwortet, danach kommt das Nutzer-Final mit älterem t
            -> Ticker zeigt weiter Delta; ebenso während einer Operator-Ausgabe
  short     kurze Zeile -> eine Zeile (Höhe wie bisher)
  long      lange Operator-Ausgabe -> zwei Zeilen, keine Ellipsis, scrollt während des
            Sprechens weiter, nach phase=end wieder eine Zeile
  fallback  ohne phase=end -> nach dem Fallback (20 s) wieder eine Zeile
  grow      Nutzer-Zwischenfassungen wachsen mit (am Ende verankert), Final -> eine Zeile
  still     Chips, Plus-Pill, Panel bleiben beim Wachsen stehen (Bounding-Boxen)
  phone     390 px: Ticker bleibt aus, nichts verschiebt sich
0 Console-Errors.

Lauf: python3 tests/e2e/mini_ticker_ui.py [shot_dir]   (Exit 0 = grün)
Env wie multi_operator_ui.py (LIVEKIT_SERVER_BIN, VH_WEB_DIR für die Positivkontrolle).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
import multi_operator_ui as mo  # noqa: E402

LONG = ("Der Pull Request ist gemergt, die Tests sind gruen und die Vorschau laeuft. Ich schaue mir "
        "jetzt noch die Logs vom Wochenende an und melde mich gleich mit einer kurzen Zusammenfassung.")
LONG2 = ("Kurzer Zwischenstand: Die Migration ist durch, der Index wird gerade neu aufgebaut und "
         "das dauert noch etwa zwei Minuten, danach starte ich die Pruefung.")

TICK_JS = """() => { const e = document.getElementById('vh-tr-ticker'); const cs = getComputedStyle(e);
  const b = e.getBoundingClientRect();
  return { text: e.textContent, two: e.classList.contains('vh-tick-2'), show: e.classList.contains('show'),
           h: b.height, top: b.top, display: cs.display, ellipsis: cs.textOverflow, ws: cs.whiteSpace,
           st: e.scrollTop, sh: e.scrollHeight, ch: e.clientHeight }; }"""

BOXES_JS = """() => { const r = s => { const e = document.querySelector(s); if (!e) return null;
    const b = e.getBoundingClientRect(); return [b.top, b.left, b.width, b.height].map(v => Math.round(v * 10) / 10); };
  return { wrap: r('#vh-transcript-wrap'), pres: r('#vh-presence'), plus: r('#vh-pres-plus'),
           chips: [...document.querySelectorAll('#vh-presence .vh-pres-chip')].map(e => {
             const b = e.getBoundingClientRect(); return [b.top, b.left].map(v => Math.round(v * 10) / 10); }) }; }"""


class Peers(mo.Peers):
    async def join_all(self) -> None:
        await self._join(mo.WORKER, agent=True)
        await self._join(mo.CLAUDE, name="Claude", attrs={"vh.role": "agent", "vh.name": "Claude",
                                                          "vh.model": "opus-5-5"})
        self.beat[mo.CLAUDE] = True
        self.loop.create_task(self._beat(mo.CLAUDE))


def _tick(page) -> dict:
    return page.evaluate(TICK_JS)


def _send(peers: Peers, topic: str, obj: dict) -> None:
    peers.run(peers.send(mo.WORKER, topic, obj))


def _op_start(peers: Peers, sid: str, text: str) -> None:
    _send(peers, "transcript.live", {"phase": "start", "role": "operator", "id": sid, "text": text,
                                     "op": mo.CLAUDE, "speaker": "Claude"})


def _clip(page):
    b = page.evaluate("() => { const b = document.getElementById('vh-transcript-wrap').getBoundingClientRect();"
                      " return [b.left, b.top, b.width, b.height]; }")
    return {"x": max(0, b[0] - 40), "y": max(0, b[1] - 70), "width": b[2] + 80, "height": b[3] + 110}


def _shot(page, d, name, clip=True):
    if d:
        page.screenshot(path=str(Path(d) / name), clip=_clip(page) if clip else None)


def _desktop(page, peers: Peers, d) -> None:
    t0 = time.time() - 10
    # race: Live-Reihenfolge (Nutzer-Final nach Deltas Antwort, älteres t)
    _send(peers, "transcript", {"role": "user", "text": "Sag mal,", "id": "GI_r1", "t": t0, "final": False,
                                "speaker": "Inhaber"})
    mo._wait(page, "() => document.getElementById('vh-tr-ticker').textContent.startsWith('Inhaber: Sag mal')")
    _send(peers, "transcript", {"role": "agent", "text": "Paris.", "id": "GR_r1", "t": t0 + 4, "final": True,
                                "speaker": "Delta"})
    mo._wait(page, "() => document.getElementById('vh-tr-ticker').textContent === 'Delta: Paris.'")
    _send(peers, "transcript", {"role": "user", "text": "Sag mal, was ist die Hauptstadt von Frankreich?",
                                "id": "GI_r1", "t": t0, "final": True, "speaker": "Inhaber"})
    mo._wait(page, "() => [...document.querySelectorAll('#vh-transcript .vh-tr-row')].some("
                   "r => r.textContent.includes('Frankreich'))")
    time.sleep(0.3)
    assert _tick(page)["text"] == "Delta: Paris.", ("race delta", _tick(page))
    # während einer Operator-Ausgabe: Zwischenfassung davor, Final danach
    _send(peers, "transcript", {"role": "user", "text": "Und der", "id": "GI_r2", "t": t0 + 5, "final": False,
                                "speaker": "Inhaber"})
    mo._wait(page, "() => document.getElementById('vh-tr-ticker').textContent.startsWith('Inhaber: Und der')")
    _op_start(peers, "SP_r", "Das Deploy ist durch.")
    mo._wait(page, "() => document.getElementById('vh-tr-ticker').textContent.startsWith('Claude:')")
    _send(peers, "transcript", {"role": "user", "text": "Und der Deploy?", "id": "GI_r2", "t": t0 + 5,
                                "final": True, "speaker": "Inhaber"})
    mo._wait(page, "() => [...document.querySelectorAll('#vh-transcript .vh-tr-row')].some("
                   "r => r.textContent.includes('Deploy?'))")
    time.sleep(0.3)
    assert _tick(page)["text"] == "Claude: Das Deploy ist durch.", ("race operator", _tick(page))
    _send(peers, "transcript.live", {"phase": "end", "role": "operator", "id": "SP_r", "interrupted": False,
                                     "op": mo.CLAUDE})

    # short: eine Zeile wie bisher
    _send(peers, "transcript", {"role": "agent", "text": "Alles klar.", "id": "GR_s1", "t": time.time(),
                                "final": True, "speaker": "Delta"})
    mo._wait(page, "() => document.getElementById('vh-tr-ticker').textContent === 'Delta: Alles klar.'")
    time.sleep(0.4)
    short = _tick(page)
    assert not short["two"] and 15 <= short["h"] <= 18 and short["ellipsis"] == "ellipsis", ("short", short)
    base = page.evaluate(BOXES_JS)
    _shot(page, d, "1_kurz.png")

    # long: Operator-Ausgabe ab Sprechbeginn
    _op_start(peers, "SP_l", LONG)
    mo._wait(page, "() => document.getElementById('vh-tr-ticker').classList.contains('vh-tick-2')")
    time.sleep(0.5)  # Höhen-Transition
    s = _tick(page)
    assert s["text"] == "Claude: " + LONG and s["ellipsis"] == "clip" and s["ws"] == "normal", ("long", s)
    assert 29 <= s["h"] <= 32 and s["st"] == 0 and s["sh"] > s["ch"] + 10, ("long box", s)
    now = page.evaluate(BOXES_JS)
    assert now == base, ("still", base, now)
    _shot(page, d, "2_lang_start.png")
    mo._wait(page, "() => document.getElementById('vh-tr-ticker').scrollTop > 0", 16000)
    time.sleep(0.5)
    s = _tick(page)
    assert s["two"] and s["st"] > 0, ("scroll", s)
    assert page.evaluate(BOXES_JS) == base, ("still scroll", base, page.evaluate(BOXES_JS))
    _shot(page, d, "3_lang_mitte.png")
    _send(peers, "transcript.live", {"phase": "end", "role": "operator", "id": "SP_l", "interrupted": False,
                                     "op": mo.CLAUDE})
    mo._wait(page, "() => !document.getElementById('vh-tr-ticker').classList.contains('vh-tick-2')", 3000)
    time.sleep(0.4)
    s = _tick(page)
    assert 15 <= s["h"] <= 18 and s["show"] and s["st"] == 0, ("end", s)
    assert page.evaluate(BOXES_JS) == base, ("still end", base, page.evaluate(BOXES_JS))
    _shot(page, d, "4_nach_ende.png")

    # fallback: kein phase=end -> nach 20 s wieder eine Zeile, vorher bleibt sie offen
    _op_start(peers, "SP_f", LONG2)
    mo._wait(page, "() => document.getElementById('vh-tr-ticker').classList.contains('vh-tick-2')")
    t_start = time.time()
    time.sleep(12)
    assert _tick(page)["two"], ("fallback too early", _tick(page))
    mo._wait(page, "() => !document.getElementById('vh-tr-ticker').classList.contains('vh-tick-2')", 12000)
    took = time.time() - t_start
    assert 18 <= took <= 23, ("fallback timing", took)

    # grow: Nutzer-Zwischenfassungen wachsen mit, Final -> eine Zeile
    t1 = time.time()
    words = LONG.split()
    for n in (6, 18, len(words)):
        _send(peers, "transcript", {"role": "user", "text": " ".join(words[:n]), "id": "u-g1", "t": t1,
                                    "final": False, "speaker": "Inhaber"})
        time.sleep(0.6)
    s = _tick(page)
    assert s["two"] and s["text"].endswith(words[-1]), ("grow", s)
    assert s["st"] + s["ch"] >= s["sh"] - 2, ("grow anchored", s)
    _send(peers, "transcript", {"role": "user", "text": LONG, "id": "u-g1", "t": t1, "final": True,
                                "speaker": "Inhaber"})
    mo._wait(page, "() => !document.getElementById('vh-tr-ticker').classList.contains('vh-tick-2')", 3000)
    assert page.evaluate(BOXES_JS) == base, ("still grow", base, page.evaluate(BOXES_JS))


def _phone(page, peers: Peers, d) -> None:
    base = page.evaluate(BOXES_JS)
    _op_start(peers, "SP_p", LONG)
    mo._wait(page, "() => [...document.querySelectorAll('#vh-transcript .vh-tr-row')].some("
                   "r => r.textContent.includes('Logs vom Wochenende'))")
    time.sleep(0.5)
    s = _tick(page)
    assert s["display"] == "none" and s["h"] == 0, ("phone ticker", s)
    assert page.evaluate(BOXES_JS) == base, ("phone still", base, page.evaluate(BOXES_JS))
    _shot(page, d, "390_lang.png", clip=False)


def _one(browser, base: str, lk_url: str, peers: Peers, w: int, h: int, shot_dir) -> str:
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("try { localStorage.setItem('vh-tr-mode-v1', 'min'); } catch (_) {}")
    mo._route(page, lk_url)
    try:
        page.goto(base + f"/r/{mo.ROOM}?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
        peers.run(peers.join_all())
        mo._wait(page, "() => document.body.classList.contains('vh-transcript-min')")
        if w > 640:
            mo._wait(page, f"() => ({mo.CHIPS_JS})().length === 1", 10000)
        time.sleep(1.0)
        (_desktop if w > 640 else _phone)(page, peers, shot_dir)
        errs = [e for e in errors if "favicon" not in e]
        assert not errs, ("console", errs[:5])
        return ""
    except Exception as e:  # noqa: BLE001
        _shot(page, shot_dir, f"{w}_fail.png", clip=False)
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
            for w, h in ((390, 844), (1280, 800)):
                peers = Peers(lk_url)
                try:
                    err = _one(browser, base, lk_url, peers, w, h, shot_dir)
                finally:
                    peers.run(peers.close())
                ok = "phone unverändert" if w <= 640 else "race/short/long/fallback/grow/still ok"
                results.append((w, not err, err or f"{ok}, 0 Console-Errors"))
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
