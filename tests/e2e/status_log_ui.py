"""E2E Statusboard + Aktivitätslog im Call (Produktentscheidung 08.10.2026).

Echter lokaler livekit-server + livekit-client im Browser. Zwei Operatoren (Claude,
DeepSeek) schicken operator.status / operator.activity; der Worker-Ersatz benutzt den
echten Cache aus apps/agent/boardcache.py (merkt das letzte Paket je Operator, schickt es
einem neu beigetretenen Browser nur an ihn). Geprüft bei 1280:

  buttons   zwei runde Knöpfe oben rechts, keine Überlappung mit der Reihe, Panels zu
  board     Abschnitt je Agent: macht gerade / offen / erledigt, Alter, rot ab 60 s,
            ohne Board "noch kein Status"
  log       letzte Zeilen, neueste zuerst, relative Zeit aus den Agenten-Uhrzeiten,
            ohne Feed "noch keine Aktivität"
  dup       gleiche aufeinanderfolgende Zeilen (Lebenszeichen "Höre zu") als eine Zeile
            mit Zähler und der Zeit der letzten (Produktentscheidung 17.10.)
  still     Chips, Plus-Pill und Panel unten bewegen sich beim Öffnen nicht
  reload    Zustand gemerkt, Inhalt sofort da (Wiederholung vom Worker, mit Alter)
  design    Design-Panel öffnen schließt beide Panels
Bei 390 (Handy, 10.10.): keine Knöpfe oben, Board und Log sind Tabs im Sheet unter dem Ring;
ein gemerkter Zustand "beide offen" öffnet nach dem Laden nichts (Details in mobile_tab_sheet.py).
0 Console-Errors.

Lauf: python3 tests/e2e/status_log_ui.py [shot_dir]   (Exit 0 = grün)
Env wie multi_operator_ui.py (LIVEKIT_SERVER_BIN, VH_WEB_DIR für die Positivkontrolle).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps"))
import multi_operator_ui as mo  # noqa: E402

from agent.boardcache import BoardCache  # noqa: E402

BOARD_C = {"doing": "Mini-Mitschrift testen", "open": ["Pull Request öffnen", "CI abwarten"],
           "done": ["Ursache gefunden"]}
BOARD_D = {"doing": "Index neu aufbauen", "open": ["Prüfung starten"]}
LINES_C = ["12:00:00 Read: Transkript-Code gelesen", "12:00:30 Edit: Ticker angepasst",
           "12:01:10 Bash: E2E gestartet"]

PAN_JS = """(id) => { const p = document.getElementById(id); if (!p || p.hidden || getComputedStyle(p).display === 'none') return null;
  return [...p.querySelectorAll('.vh-opp-sec')].map(s => ({
    who: s.querySelector('.vh-opp-who').firstChild.textContent,
    age: (s.querySelector('.vh-opp-age') || {}).textContent || '',
    stale: !!s.querySelector('.vh-opp-age.stale'),
    text: s.innerText,
    times: [...s.querySelectorAll('.vh-opp-t')].map(e => e.textContent),
    lines: [...s.querySelectorAll('.vh-opp-l')].map(e => e.textContent),
    counts: [...s.querySelectorAll('.vh-opp-log li')].map(li => (li.querySelector('.vh-opp-n') || {}).textContent || '') })); }"""

GRAY = "rgba(200, 200, 200, 0.55)"
COL_JS = """() => { const c = id => getComputedStyle(document.getElementById(id)).color;
  const t = document.createElement('span'); t.style.color = 'var(--vh-teal)'; document.body.appendChild(t);
  const teal = getComputedStyle(t).color; t.remove();
  const ttl = document.querySelector('#vh-opp-log .vh-opp-ttl');
  return { board: c('btn-vh-board'), log: c('btn-vh-log'), design: c('btn-vh-design'), teal,
           ttl: ttl && !document.getElementById('vh-opp-log').hidden ? getComputedStyle(ttl).color : null }; }"""

def _settle_col(page, key: str, target: str | None, timeout_ms: int = 3000) -> None:
    """Knopffarbe hat eine Transition: warten, bis COL_JS[key] den Zielwert hat (target = anderer
    Schlüssel in COL_JS, None = GRAY); danach prüft der Aufrufer exakt."""
    want = f"c[{target!r}]" if target else repr(GRAY)
    with contextlib.suppress(Exception):  # Assertion danach zeigt den echten Wert
        page.wait_for_function(f"() => {{ const c = ({COL_JS})(); return c[{key!r}] === {want}; }}", timeout=timeout_ms)


BTN_JS = """() => ['btn-vh-board', 'btn-vh-log', 'btn-vh-account', 'btn-vh-design', 'btn-info', 'btn-theme'].map(id => {
  const e = document.getElementById(id); const b = e.getBoundingClientRect();
  return { id, vis: !e.hidden && getComputedStyle(e).display !== 'none' && b.width > 0, l: b.left, r: b.right,
           on: e.classList.contains('on') }; })"""

BOXES_JS = """() => { const r = s => { const e = document.querySelector(s); if (!e) return null;
    const b = e.getBoundingClientRect(); return [b.top, b.left, b.width, b.height].map(v => Math.round(v * 10) / 10); };
  return { wrap: r('#vh-transcript-wrap'), plus: r('#vh-pres-plus'),
           chips: [...document.querySelectorAll('#vh-presence .vh-pres-chip')].map(e => {
             const b = e.getBoundingClientRect(); return [b.top, b.left].map(v => Math.round(v * 10) / 10); }) }; }"""


class Peers(mo.Peers):
    """Worker-Ersatz mit dem echten BoardCache + zwei Operatoren mit Lebenszeichen."""

    async def join_all(self) -> None:
        from livekit import rtc

        await self._join(mo.WORKER, agent=True)
        room = self.rooms[mo.WORKER]
        self.cache = BoardCache()
        self.replays = 0

        def _data(pkt) -> None:  # noqa: ANN001
            p = pkt.participant
            if p is not None and (p.attributes or {}).get("vh.role") == "agent":
                self.cache.note(pkt.topic, p.identity, pkt.data)

        def _conn(p) -> None:  # noqa: ANN001
            human = (p.attributes or {}).get("vh.role") != "agent" and p.kind != rtc.ParticipantKind.PARTICIPANT_KIND_AGENT
            if human:
                async def _go() -> None:
                    self.replays += await self.cache.replay_to(room, p.identity)
                asyncio.ensure_future(_go())

        room.on("data_received", _data)
        room.on("participant_connected", _conn)
        for ident, nm, md in ((mo.CLAUDE, "Claude", "opus-5-5"), (mo.DEEPSEEK, "DeepSeek", "v3")):
            await self._join(ident, name=nm, attrs={"vh.role": "agent", "vh.name": nm, "vh.model": md})
            self.beat[ident] = True
            self.loop.create_task(self._beat(ident))


def _shot(page, d, name):
    if d:
        page.screenshot(path=os.path.join(d, name))


def _join(page, base):
    page.goto(base + f"/r/{mo.ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)


def _desktop(page, base, peers: Peers, d) -> None:
    _join(page, base)
    peers.run(peers.join_all())
    mo._wait(page, f"() => ({mo.CHIPS_JS})().length === 2", 10000)
    mo._wait(page, "() => !document.getElementById('btn-vh-board').hidden")
    time.sleep(0.8)
    btns = {b["id"]: b for b in page.evaluate(BTN_JS)}
    assert btns["btn-vh-board"]["vis"] and btns["btn-vh-log"]["vis"], ("buttons", btns)
    row = sorted((b for b in btns.values() if b["vis"]), key=lambda b: b["l"])
    for a, b in zip(row, row[1:], strict=False):
        assert a["r"] <= b["l"], ("overlap", a, b)
    assert row[0]["id"] == "btn-vh-board" and row[1]["id"] == "btn-vh-log", ("order", row)
    assert page.evaluate(PAN_JS, "vh-opp-board") is None and page.evaluate(PAN_JS, "vh-opp-log") is None, "default zu"
    # Knopf-Farbe (Produktentscheidung 17.10.): Panel zu = grau, offen = Stilfarbe (--vh-teal, wie der Panel-Titel);
    # gilt auch für den Aussehen-Knopf
    col = page.evaluate(COL_JS)
    assert col["board"] == col["log"] == col["design"] == GRAY, ("knopf grau", col)
    page.click("#btn-vh-log")
    mo._wait(page, "() => !document.getElementById('vh-opp-log').hidden")
    assert page.evaluate("() => document.getElementById('btn-vh-log').classList.contains('on')"), "log .on"
    _settle_col(page, "log", "ttl")  # transition .3s auf color: Endwert abwarten
    col = page.evaluate(COL_JS)
    assert col["log"] == col["ttl"] != GRAY and col["board"] == GRAY, ("knopf aktiv", col)
    _shot(page, d, "0_log_knopf_an.png")
    page.click("#btn-vh-log")
    page.click("#btn-vh-design")
    mo._wait(page, "() => !document.getElementById('vh-design-panel').hidden")
    _settle_col(page, "design", "teal")
    col = page.evaluate(COL_JS)
    assert col["design"] == col["teal"] != GRAY and col["log"] == GRAY, ("design aktiv", col)
    page.click("#btn-vh-design")
    mo._wait(page, "() => document.getElementById('vh-design-panel').hidden")
    page.mouse.move(5, 400)  # Maus weg vom Knopf (Hover = helleres Grau, gewollt)
    _settle_col(page, "design", None)
    assert page.evaluate(COL_JS)["design"] == GRAY, ("design wieder grau", page.evaluate(COL_JS))
    base_boxes = page.evaluate(BOXES_JS)
    _shot(page, d, "1_beide_zu.png")

    # board: Claude frisch; DeepSeeks Board kommt als Wiederholung vom Worker mit Alter 70 s -> rot
    peers.run(peers.send(mo.CLAUDE, "operator.status", BOARD_C))
    peers.run(peers.send(mo.WORKER, "operator.status", {**BOARD_D, "op": mo.DEEPSEEK, "age_s": 70, "replay": True}))
    peers.cache.note("operator.status", mo.DEEPSEEK, json.dumps(BOARD_D).encode())
    # erster Status im Call öffnet das Board einmal automatisch (Einblendung, Produktentscheidung 10.10.)
    mo._wait(page, "() => document.querySelector('#vh-opp-board .vh-opp-doing') && "
                   "document.querySelector('#vh-opp-board').innerText.includes('Mini-Mitschrift')")
    secs = {s["who"]: s for s in page.evaluate(PAN_JS, "vh-opp-board")}
    assert set(secs) == {"Claude", "DeepSeek"}, ("sections", secs)
    c, ds = secs["Claude"], secs["DeepSeek"]
    for t in ("macht gerade", "Mini-Mitschrift testen", "offen", "Pull Request öffnen", "CI abwarten",
              "erledigt", "Ursache gefunden"):
        assert t in c["text"], ("board claude", t, c)
    assert not c["stale"] and c["age"].startswith("vor ") and c["age"].endswith(" s"), ("age claude", c)
    assert ds["stale"] and "Index neu aufbauen" in ds["text"], ("stale deepseek", ds)
    assert page.evaluate(BOXES_JS) == base_boxes, ("still board", base_boxes, page.evaluate(BOXES_JS))
    _shot(page, d, "2_board_offen.png")

    # log: nur Claude hat einen Feed
    peers.run(peers.send(mo.CLAUDE, "operator.activity", {"lines": LINES_C, "ts": time.time()}))
    # Der Feed setzt am Claude-Chip den Hinweis "arbeitet gerade" (#182): der Chip wird breiter,
    # mit kurzen Labels (#249) bricht DeepSeek in die zweite Zeile um. Das ist der Hinweis, nicht
    # das Panel; "still" misst deshalb ab dem Zustand mit Hinweis.
    mo._wait(page, "() => document.querySelector('#vh-presence .vh-pres-chip.sharing')")
    base_boxes = page.evaluate(BOXES_JS)
    page.click("#btn-vh-board")
    page.click("#btn-vh-log")
    mo._wait(page, "() => document.querySelectorAll('#vh-opp-log .vh-opp-l').length === 3")
    secs = {s["who"]: s for s in page.evaluate(PAN_JS, "vh-opp-log")}
    c = secs["Claude"]
    assert c["lines"] == ["Bash: E2E gestartet", "Edit: Ticker angepasst", "Read: Transkript-Code gelesen"], ("log order", c)
    assert c["times"][0] in ("vor 0 s", "vor 1 s", "vor 2 s") and c["times"][1] in ("vor 40 s", "vor 41 s", "vor 42 s") \
        and c["times"][2] == "vor 1 min", ("log times", c)
    assert "noch keine Aktivität" in secs["DeepSeek"]["text"], ("log empty", secs["DeepSeek"])
    assert page.evaluate(PAN_JS, "vh-opp-board") is None, "board zu"
    _shot(page, d, "3_log_offen.png")

    # dup: Lebenszeichen mehrfach hintereinander -> eine Zeile "×3" mit der letzten Zeit
    lines_dup = LINES_C + ["12:01:20 Bash: Höre zu", "12:01:40 Bash: Höre zu", "12:02:00 Bash: Höre zu"]
    peers.run(peers.send(mo.CLAUDE, "operator.activity", {"lines": lines_dup, "ts": time.time()}))
    mo._wait(page, "() => document.querySelector('#vh-opp-log .vh-opp-n')")
    c = {s["who"]: s for s in page.evaluate(PAN_JS, "vh-opp-log")}["Claude"]
    assert c["lines"] == ["Bash: Höre zu", "Bash: E2E gestartet", "Edit: Ticker angepasst",
                          "Read: Transkript-Code gelesen"], ("dup lines", c)
    assert c["counts"] == ["×3", "", "", ""] and c["times"][0] in ("vor 0 s", "vor 1 s", "vor 2 s") \
        and c["times"][1] == "vor 50 s", ("dup count/time", c)
    groups = page.evaluate("""() => window.vhOppGroups(['10:00:00 Bash: Höre zu', '10:00:05 Read: x',
        '10:00:09 Bash: Höre zu', '10:00:10 Bash: Höre zu']).map(g => g.text + ' ' + g.n + ' ' + g.line.slice(0, 8))""")
    assert groups == ["Bash: Höre zu 1 10:00:00", "Read: x 1 10:00:05", "Bash: Höre zu 2 10:00:10"], ("groups", groups)
    _shot(page, d, "3b_log_dup.png")
    peers.run(peers.send(mo.CLAUDE, "operator.activity", {"lines": LINES_C, "ts": time.time()}))
    mo._wait(page, "() => !document.querySelector('#vh-opp-log .vh-opp-n') && "
                   "document.querySelectorAll('#vh-opp-log .vh-opp-l').length === 3")
    page.click("#btn-vh-board")
    mo._wait(page, "() => !document.getElementById('vh-opp-board').hidden")
    assert page.evaluate(BOXES_JS) == base_boxes, ("still both", base_boxes, page.evaluate(BOXES_JS))
    _shot(page, d, "4_beide_offen.png")

    # reload: Zustand gemerkt, Inhalt sofort per Wiederholung (Operatoren schicken nichts neu)
    time.sleep(3.0)
    replays0 = peers.replays
    t0 = time.time()
    _join(page, base)
    mo._wait(page, "() => document.querySelector('#vh-opp-board .vh-opp-doing') && "
                   "document.querySelectorAll('#vh-opp-log .vh-opp-l').length === 3", 10000)
    took = time.time() - t0
    assert peers.replays >= replays0 + 3, ("replays", peers.replays, replays0)
    secs = {s["who"]: s for s in page.evaluate(PAN_JS, "vh-opp-board")}
    age_c = int(secs["Claude"]["age"].split()[1])
    assert age_c >= 3, ("replay age", secs["Claude"])
    assert "Index neu aufbauen" in secs["DeepSeek"]["text"], ("replay deepseek", secs)
    _shot(page, d, "5_nach_reload.png")

    # Design-Panel öffnen schließt beide
    page.click("#btn-vh-design")
    mo._wait(page, "() => !document.getElementById('vh-design-panel').hidden")
    assert page.evaluate(PAN_JS, "vh-opp-board") is None and page.evaluate(PAN_JS, "vh-opp-log") is None, "design"
    btns = {b["id"]: b for b in page.evaluate(BTN_JS)}
    assert not btns["btn-vh-board"]["on"] and not btns["btn-vh-log"]["on"], ("design btn", btns)
    _shot(page, d, "6_design_schliesst.png")
    print(f"  reload: Inhalt nach {took:.1f} s, Claude-Board 'vor {age_c} s'")


def _phone(page, base, peers: Peers, d) -> None:
    page.add_init_script("try { localStorage.setItem('vh-opp-v1', JSON.stringify({board: true, log: true})); } catch (_) {}")
    _join(page, base)
    peers.run(peers.join_all())
    peers.run(peers.send(mo.CLAUDE, "operator.status", BOARD_C))
    mo._wait(page, "() => !document.getElementById('btn-vh-board').hidden", 10000)
    time.sleep(1.0)
    st = page.evaluate("""() => ['btn-vh-board', 'btn-vh-log', 'vh-opp-board', 'vh-opp-log'].map(id => {
      const e = document.getElementById(id); return [id, !e.hidden && getComputedStyle(e).display !== 'none', e.getBoundingClientRect().width]; })""")
    vis = {x[0]: x[1] and x[2] > 0 for x in st}
    assert vis == {"btn-vh-board": False, "btn-vh-log": False, "vh-opp-board": False, "vh-opp-log": False}, ("phone", st)
    assert not page.evaluate("() => window.vhmState().open"), "sheet nach dem Laden zu"
    page.click("#vhm-text")
    page.click("#vhm-tab-board")
    peers.run(peers.send(mo.CLAUDE, "operator.status", BOARD_C))   # erstes Paket kann vor dem Chip ankommen
    mo._wait(page, "() => !document.getElementById('vh-opp-board').hidden && document.querySelector('#vh-opp-board .vh-opp-doing')")
    _shot(page, d, "390_tab_status.png")


def _one(browser, base: str, lk_url: str, peers: Peers, w: int, h: int, shot_dir) -> str:
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    try:
        (_desktop if w > 640 else _phone)(page, base, peers, shot_dir)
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
            for w, h in ((390, 844), (1280, 800)):
                peers = Peers(lk_url)
                try:
                    err = _one(browser, base, lk_url, peers, w, h, shot_dir)
                finally:
                    peers.run(peers.close())
                ok = "Board als Tab im Sheet" if w <= 640 else "buttons/board/log/still/reload/design ok"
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
