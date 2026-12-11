"""E2E doppelter Helfer (Produktentscheidung 20.10.2026): dieselbe Helfer-Session ("voicehook-dev") meldet
sich nach einem Deploy des Haupt-Agenten mit neuem Relay-Token unter anderem Rechner-Label
("devbox", danach "laptop-01"). Erwartet: genau EINE Gruppe für "voicehook-dev" in Board,
Aktivität und Entscheidungen, mit dem neuesten Stand; die alte Karte ist weg. Positivkontrolle:
ein zweiter Helfer ("Produkt Review") bleibt eine eigene Gruppe. Echter lokaler livekit-server, echter
API-Server, Worker-Ersatz mit BoardCache (Replay für neue Menschen), echter livekit-client im
Browser; Host-Seite (live) und neue Betrachter (Replay) bei 1280/390/320 px, kein horizontaler
Scroll, 0 Console-Errors. Kein bezahlter STT/TTS/LLM.

Lauf: python3 tests/e2e/helper_duplicate_ui.py [shot_dir]   (Exit 0 = grün)
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import decision_board as db  # noqa: E402  (setzt Env, Logging, sys.path)
import mobile_board_sheet as mb  # noqa: E402
import multi_operator_ui as mo  # noqa: E402
import relay_helpers_ui as rh  # noqa: E402

DEV, OTHER = "voicehook-dev", "Produkt Review"
OLD, NEW = "Alter Stand vor dem Deploy", "Neuer Stand nach dem Deploy"
Q = "Darf ich den Fix deployen?"


def _groups(page, pid: str) -> dict | None:
    return page.evaluate(rh.GROUPS_JS, pid)


def _check(page, ck, tag: str, shots: str | None) -> None:
    for which, pid in (("board", "vh-opp-board"), ("log", "vh-opp-log"), ("dec", "vh-opp-dec")):
        rh._open(page, which)
        try:
            g = db._until(lambda pid=pid: (lambda x: x if x and x["nGrp"] >= (1 if pid == "vh-opp-dec" else 2) else None)(_groups(page, pid)),
                          f"{tag} {which} Gruppen", 10)
        except AssertionError:
            g = _groups(page, pid) or {"secs": [], "nGrp": 0}
        grps = [s for s in g["secs"] if s["grp"]]
        heads = [s["head"].lstrip("▾▸") for s in grps]
        dev = [s for s in grps if s["head"].lstrip("▾▸").startswith(DEV)]
        other = [s for s in grps if s["head"].lstrip("▾▸").startswith(OTHER)]
        # Entscheidungen: nur Helfer mit Frage haben dort eine Gruppe (Produkt Review fragt nichts)
        ok = len(dev) == 1 and (len(grps) == 1 if which == "dec" else (len(other) == 1 and len(grps) == 2))
        if ok and which == "board":
            # offene Frage (unter altem Label gestellt) zeigt die Pille "Frage" am aktuellen Eintrag
            ok = (NEW in dev[0]["text"] and OLD not in dev[0]["text"] and "laptop-01" in dev[0]["text"]
                  and "Frage" in dev[0]["text"])
        if ok and which == "dec":
            ok = Q in dev[0]["text"]
        if shots:
            page.screenshot(path=os.path.join(shots, f"{tag}-{which}.png"))
        ck(f"{tag} {which} ein Eintrag je Helfer", ok, json.dumps(heads, ensure_ascii=False)
           + " helpers=" + json.dumps(page.evaluate("() => window.vhSecHelpers()"), ensure_ascii=False))
        hs = page.evaluate(rh.HSCROLL_JS)
        ck(f"{tag} {which} kein h-scroll", hs <= 0, str(hs))


def _viewer(browser, base, lk_url, w, h, n, ck, shots) -> None:  # noqa: ANN001
    ctx = mb._context(browser, w, h, "de", "dark", w < 500)
    ctx.add_init_script("try { localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark'); } catch (_) {}")
    page = ctx.new_page()
    errs = db._errors(page)
    db._route(page, lk_url, f"gast-{n}", f"Gast{n}")
    tag = f"replay-{w}"
    try:
        db._join_page(page, base)
        page.wait_for_function("() => !document.getElementById('btn-vh-board').hidden", timeout=20000)
        _check(page, ck, tag, shots)
        ck(f"{tag} console", not errs, str(errs[:5]))
    except AssertionError as e:
        if shots:
            page.screenshot(path=os.path.join(shots, f"FAIL-{tag}.png"))
        ck.rows.append((tag, False, repr(e)[:500]))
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
                worker.run(rh._with_board_cache(worker))
                dev2 = db.Rest(api)
                dev2.join("Produkt To-dos", "setodos-bridge")
                dev2.drain()
                dev2.c.post("/api/bridge/status", headers=dev2.h, json={"doing": "Koordiniert die Helfer"})
                # Browser muss den Bridge-Teilnehmer kennen, sonst verwirft er frühe Pakete (bridge.EARLY_TOPICS)
                hp.wait_for_function("() => document.body.textContent.includes('Koordiniert die Helfer')", timeout=15000)
                time.sleep(1.0)
                # vor dem Deploy: Token mit Label "devbox"
                tok_a = dev2.c.post("/api/bridge/activity/relay-token", headers=dev2.h, json={"label": "devbox"}).json()["token"]
                for frm in (DEV, OTHER):
                    ck(f"devbox line {frm}", rh._relay(dev2.c, tok_a, "", {"from": frm, "text": "Tests laufen"}).status_code == 200)
                    ck(f"devbox status {frm}", rh._relay(dev2.c, tok_a, "/status", {
                        "from": frm, "doing": OLD if frm == DEV else "Review läuft", "open": ["Review"]}).status_code == 200)
                rd = rh._relay(dev2.c, tok_a, "/decide", {"from": DEV, "question": Q})
                ck("devbox decide", rd.status_code == 200, rd.text)
                time.sleep(1.5)
                if shots:
                    rh._open(hp, "board")
                    hp.screenshot(path=os.path.join(shots, "host-1280-vor-deploy-board.png"))
                # nach dem Deploy: relay.json neu, Token mit Label "laptop-01", gleiches from
                tok_b = dev2.c.post("/api/bridge/activity/relay-token", headers=dev2.h, json={"label": "laptop-01"}).json()["token"]
                ck("qwp line", rh._relay(dev2.c, tok_b, "", {"from": DEV, "text": "PR offen"}).status_code == 200)
                ck("qwp status", rh._relay(dev2.c, tok_b, "/status", {"from": DEV, "doing": NEW, "open": ["E2E"]}).status_code == 200)
                time.sleep(1.5)
                _check(hp, ck, "host-1280", shots)
                ck("host console", not herrs, str(herrs[:5]))
                for n, (w, h) in enumerate(((1280, 800), (390, 844), (320, 568)), start=1):
                    _viewer(browser, base, lk_url, w, h, n, ck, shots)
                host.close()
            finally:
                browser.close()
    except AssertionError as e:
        print(f"FAIL {e}")
        ck.rows.append(("run", False, repr(e)[:300]))
    finally:
        with __import__("contextlib").suppress(Exception):
            worker.run(worker.room.disconnect(), 5)
        srv.shutdown()
        proc.terminate()
    logs = db.LOG.getvalue()
    leaks = [x for x in (Q, OLD, NEW, "PR offen", "Tests laufen") if x in logs]
    ck.rows.append(("logs", not leaks, f"leaks={leaks}"))
    for name, good, detail in ck.rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if all(g for _n, g, _d in ck.rows) else 1


if __name__ == "__main__":
    code = run(sys.argv[1] if len(sys.argv) > 1 else None)
    sys.stdout.flush()
    os._exit(code)
