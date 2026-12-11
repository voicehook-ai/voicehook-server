"""E2E Helfer-Karte entfernbar (Produktentscheidung 20.10.2026): ein Helfer, der sein Board leert
(relay/status ohne doing/open/done, wie `vh-helper status "<name>" ""`), steht danach NICHT mehr
als leere Sektion auf der Call-Seite, auch nicht nach dem Zustand aus den Hooks (relay/state
"leerlauf" kommt nach dem Leeren) und nicht bei einem neu beitretenden Menschen (Replay aus dem
Board-Cache). Eine Helfer-Gruppe ohne Board, Activity und offene Entscheidung verschwindet in allen
drei Panels.

Echter lokaler livekit-server, echter API-Server (in-process), Worker-Ersatz mit Board-Cache wie
relay_helpers_ui.py. Kein bezahlter STT/TTS/LLM.

Ablauf
  set       Helfer "Gate" (nur Board) und "Scout" (Board + Feed-Zeile) setzen ihr Board: beide im
            Statusboard (Positivkontrolle: das Board kommt an)
  clear     beide leeren ihr Board, danach relay/state "leerlauf": Statusboard ohne beide Helfer,
            Aktivität zeigt Scout weiter (Positivkontrolle: Helfer mit Activity bleibt), Gate steht
            in keinem Panel und nirgends auf der Seite
  cli       CLI als Haupt-Agent publiziert das Board eines lokalen Helfers "Lab" roh: Board setzen,
            dann "fertig" (leert wie beim Haupt-Board) plus Zustand: Lab steht nirgends mehr
  replay    neuer Mensch bei 1280/390/320 px: dasselbe, kein horizontaler Scroll, 0 Console-Errors

Lauf: python3 tests/e2e/helper_card_remove_ui.py [shot_dir]   (Exit 0 = grün)
Env: LIVEKIT_SERVER_BIN wie multi_operator_ui.py
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import decision_board as db  # noqa: E402  (setzt Env, Logging, sys.path)
import mobile_board_sheet as mb  # noqa: E402
import multi_operator_ui as mo  # noqa: E402
from relay_helpers_ui import HSCROLL_JS, _open, _relay, _with_board_cache  # noqa: E402

GATE, SCOUT = "Gate", "Scout"
K_GATE, K_SCOUT = f"Mac: {GATE}", f"Mac: {SCOUT}"
# CLI als Haupt-Agent (WebRTC): lokaler Relay bzw. Pump publiziert das Helfer-Board roh als er selbst
# (voicehook-agent cli.py _serve_relay_request), ohne die Normalisierung des Servers
K_LAB = "Box: Lab"
CLI_OP = "cli-op"

PANELS_JS = """() => { const out = {};
  for (const [k, id] of [['board', 'vh-opp-board'], ['log', 'vh-opp-log'], ['dec', 'vh-opp-dec']]) {
    const p = document.getElementById(id);
    out[k] = p && !p.hidden ? [...p.querySelectorAll('.vh-grp')].map(s => s.dataset.helper || '?') : null;
  }
  out.anywhere = [...document.querySelectorAll('[data-helper]')].map(s => s.dataset.helper);
  return out; }"""


def _panels(page) -> dict:
    out: dict = {}
    for which in ("board", "log", "dec"):
        _open(page, which)
        out[which] = page.evaluate(PANELS_JS)[which]
    out["anywhere"] = page.evaluate(PANELS_JS)["anywhere"]
    return out


def _cleared(p: dict) -> bool:
    return (p["board"] is not None and K_GATE not in p["board"] and K_SCOUT not in p["board"] and K_LAB not in p["board"]
            and K_LAB not in p["anywhere"]
            and p["log"] is not None and K_SCOUT in p["log"] and K_GATE not in p["log"]
            and p["dec"] is not None and K_GATE not in p["dec"])


def _viewer(browser, base, lk_url, w, h, n, ck, shots) -> None:
    ctx = mb._context(browser, w, h, "de", "dark", w < 500)
    ctx.add_init_script("try { localStorage.setItem('vh-mode-v1', 'speech'); } catch (_) {}")
    page = ctx.new_page()
    errs = db._errors(page)
    db._route(page, lk_url, f"gast-{n}", f"Gast{n}")
    tag = f"replay-{w}"
    try:
        db._join_page(page, base)
        page.wait_for_function("() => !document.getElementById('btn-vh-board').hidden", timeout=20000)
        time.sleep(1.5)   # Replay aus dem Board-Cache
        last = {}

        def probe():  # noqa: ANN202
            last.update(_panels(page))
            return last if _cleared(last) else None

        with contextlib.suppress(AssertionError):
            db._until(probe, f"{tag} geleerte Helfer weg", 8)
        ck(f"{tag} geleerter Helfer weg, Scout mit Activity bleibt", _cleared(last) and K_GATE not in last["anywhere"],
           json.dumps(last, ensure_ascii=False))
        hs = page.evaluate(HSCROLL_JS)
        ck(f"{tag} kein h-scroll", hs <= 0, str(hs))
        if shots:
            for which in ("board", "log"):
                _open(page, which)
                page.screenshot(path=os.path.join(shots, f"{tag}-{which}.png"))
        ck(f"{tag} console", not errs, str(errs[:5]))
    finally:
        ctx.close()


def run(shots: str | None) -> int:
    from playwright.sync_api import sync_playwright

    if shots:
        os.makedirs(shots, exist_ok=True)
    proc, lk_url, _tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    ck = db.Check()
    worker = db.Worker(lk_url)
    try:
        api = db.start_api(lk_url)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            try:
                host = mb._context(browser, 1280, 800, "de", "dark", False)
                hp = host.new_page()
                herrs = db._errors(hp)
                db._route(hp, lk_url, "host-keep", "Haupt")
                db._join_page(hp, base)
                worker.run(worker.start())
                worker.run(_with_board_cache(worker))
                dev2 = db.Rest(api)
                dev2.join("Produkt To-dos", "setodos-bridge")
                dev2.drain()
                time.sleep(2)   # Browser kennt die Bridge als Agent (frühere Pakete verwirft er, kein Thema hier)
                dev2.c.post("/api/bridge/status", headers=dev2.h, json={"doing": "Baut den Relay-Endpunkt"})
                tok = dev2.c.post("/api/bridge/activity/relay-token", headers=dev2.h, json={"label": "Mac"}).json()["token"]
                # set: beide Helfer setzen ihr Board, Scout schreibt zusätzlich eine Feed-Zeile
                ck("relay line scout", _relay(dev2.c, tok, "", {"text": f"{SCOUT}: Logs gelesen"}).status_code == 200)
                # CLI-Haupt-Agent mit lokalem Helfer "Lab"
                peers = mo.Peers(lk_url)
                peers.run(peers._join(CLI_OP, name="CLI", attrs={"vh.role": "agent", "vh.name": "CLI", "vh.model": "opus-5-5",
                                                                 "vh.transport": "cli"}))
                seen: dict = {}

                def set_all():  # noqa: ANN202
                    # Boards setzen (idempotent, wiederholt bis der Browser die Absender kennt)
                    for frm, key in ((GATE, K_GATE), (SCOUT, K_SCOUT)):
                        if key in (seen.get("board") or []):
                            continue
                        _relay(dev2.c, tok, "/status", {"from": frm, "doing": f"{frm} prüft", "open": ["Review"]})
                        _relay(dev2.c, tok, "/state", {"from": frm, "state": "arbeitet"})
                    peers.run(peers.send(CLI_OP, "operator.status", {"sub": K_LAB, "doing": "Lab misst", "open": ["Bericht"],
                                                                     "state": "arbeitet"}))
                    time.sleep(1.0)
                    seen.update(_panels(hp))
                    return seen if seen["board"] and {K_GATE, K_SCOUT, K_LAB} <= set(seen["board"]) else None

                with contextlib.suppress(AssertionError):
                    db._until(set_all, "Boards aller Helfer da", 15)
                ck("set: alle Helfer im Statusboard (positiv)", bool(seen.get("board")) and {K_GATE, K_SCOUT, K_LAB} <= set(seen["board"]),
                   json.dumps(seen, ensure_ascii=False))
                if shots:
                    _open(hp, "board")
                    hp.screenshot(path=os.path.join(shots, "host-1280-set-board.png"))
                # clear: Board leeren wie `vh-helper status "<name>" ""`, danach Zustand aus den Hooks
                for frm in (GATE, SCOUT):
                    ck(f"relay clear {frm}", _relay(dev2.c, tok, "/status", {"from": frm, "doing": ""}).status_code == 200)
                    ck(f"relay idle {frm}", _relay(dev2.c, tok, "/state", {"from": frm, "state": "leerlauf"}).status_code == 200)
                # CLI: der Helfer meldet sich fertig (wie das Haupt-Board: "fertig" leert), danach Zustand aus den Hooks
                peers.run(peers.send(CLI_OP, "operator.status", {"sub": K_LAB, "doing": "fertig", "open": [], "done": []}))
                peers.run(peers.send(CLI_OP, "operator.status", {"sub": K_LAB, "doing": "fertig", "open": [], "done": [],
                                                                 "state": "leerlauf"}))
                last: dict = {}

                def probe():  # noqa: ANN202
                    last.update(_panels(hp))
                    return last if _cleared(last) else None

                with contextlib.suppress(AssertionError):
                    db._until(probe, "host geleerte Helfer weg", 10)
                if shots:
                    for which in ("board", "log"):
                        _open(hp, which)
                        hp.screenshot(path=os.path.join(shots, f"host-1280-cleared-{which}.png"))
                ck("host: geleerter Helfer weg, Scout mit Activity bleibt", _cleared(last) and K_GATE not in last["anywhere"],
                   json.dumps(last, ensure_ascii=False))
                n = 1
                for w, h in ((1280, 800), (390, 844), (320, 568)):
                    n += 1
                    _viewer(browser, base, lk_url, w, h, n, ck, shots)
                ck("host console", not herrs, str(herrs[:5]))
                with contextlib.suppress(Exception):
                    peers.run(peers.close())
                host.close()
            finally:
                browser.close()
    except AssertionError as e:
        print(f"FAIL {e}")
        ck.rows.append(("run", False, repr(e)[:300]))
    finally:
        with contextlib.suppress(Exception):
            worker.run(worker.room.disconnect(), 5)
        srv.shutdown()
        proc.terminate()
    logs = db.LOG.getvalue()
    leaks = [x for x in ("Logs gelesen", "prüft") if x in logs]
    ck.rows.append(("logs", not leaks, f"leaks={leaks}"))
    for name, good, detail in ck.rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if all(g for _n, g, _d in ck.rows) else 1


if __name__ == "__main__":
    code = run(sys.argv[1] if len(sys.argv) > 1 else None)
    sys.stdout.flush()
    os._exit(code)
