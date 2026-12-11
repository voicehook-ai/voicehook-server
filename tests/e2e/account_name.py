"""E2E Name im Call (Produktentscheidung 10.10.2026): Kontoname setzen, Call, Agenten und decision.by
sehen ihn; ohne Namen "Gast"; 23 Zeichen: Meldung im Popup (ohne Anfrage), der Server
antwortet 422.

Echter livekit-server, echter API-Server in-process (Konto in billing.sqlite, /api/me,
/api/me/name, /api/token, Bridge), Worker-Ersatz mit echtem decisions.Hub, dev2 über REST,
zwei Menschen in Chromium: Inhaber angemeldet (Wallet-Token), ein Gast ohne Login.
Alle /api-Aufrufe der Seite gehen an den echten API-Server.

Lauf: python3 tests/e2e/account_name.py [shot_dir]   (Exit 0 = grün)
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import decision_board as db  # noqa: E402  (Env, API-Start, Worker-Ersatz, Rest-Agent)
import mobile_board_sheet as mb  # noqa: E402
import multi_operator_ui as mo  # noqa: E402

NAME = "Inhaber"


def _proxy(page, api: str) -> None:
    def handle(route):
        path = route.request.url.split("://", 1)[1].split("/", 1)[1]
        try:
            resp = route.fetch(url=f"{api}/{path}")
            route.fulfill(response=resp)
        except Exception:  # noqa: BLE001  Seite schon zu
            with contextlib.suppress(Exception):
                route.abort()
    page.route("**/api/**", handle)


def _ctx(browser, wallet: str | None):
    ctx = mb._context(browser, 1280, 800, "de", "dark", False)
    if wallet:
        ctx.add_init_script(f"try {{ localStorage.setItem('vh-wallet-v1', {json.dumps(wallet)}); }} catch (_) {{}}")
    return ctx


def run(shots: str | None) -> int:
    from playwright.sync_api import sync_playwright

    from agent.billing import db as bdb
    from agent.tokens import mint_invite

    if shots:
        os.makedirs(shots, exist_ok=True)
    proc, lk_url, _tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    api = db.start_api(lk_url)
    worker = db.Worker(lk_url)
    ck = db.Check()
    ok = True
    try:
        _acc, wallet = bdb.login_verified_email("olli@e2e.voicehook.test")
        inv = mint_invite(mo.ROOM, 900, secret=db.INVITE_SECRET)
        url = f"{base}/r/{mo.ROOM}?invite={inv}&go=1"
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            a = _ctx(browser, wallet)
            pa = a.new_page()
            errs = db._errors(pa)
            _proxy(pa, api)
            pa.goto(url)
            pa.wait_for_function("() => document.getElementById('btn-vh-account').classList.contains('in')", timeout=15000)
            # 1) Name setzen im Konto-Popup: 23 Zeichen -> Meldung (422), dann "Inhaber"
            pa.click("#btn-vh-account")
            pa.fill("#vh-acct-name-in", "x" * 23)
            pa.click("#vh-acct-name-save")
            pa.wait_for_function("() => !document.getElementById('vh-acct-name-msg').hidden", timeout=5000)
            long_msg = pa.text_content("#vh-acct-name-msg")
            pa.fill("#vh-acct-name-in", NAME)
            pa.click("#vh-acct-name-save")
            pa.wait_for_function("() => document.getElementById('vh-acct-name-msg').textContent.startsWith('Gespeichert')",
                                 timeout=5000)
            me = json.loads(pa.evaluate("async () => JSON.stringify(await (await fetch('/api/me', {headers: {'X-Wallet-Token': localStorage.getItem('vh-wallet-v1')}})).json())"))
            import httpx
            r422 = httpx.post(f"{api}/api/me/name", headers={"X-Wallet-Token": wallet}, json={"name": "y" * 23})
            ck("name setzen", "22" in long_msg and me.get("display_name") == NAME and r422.status_code == 422
               and "olli" not in json.dumps(me.get("display_name")), f"{long_msg!r} {me.get('display_name')}")
            if shots:
                pa.screenshot(path=os.path.join(shots, "name-popup.png"))
            pa.keyboard.press("Escape")
            # 2) Call betreten (Einladung, angemeldet): Token trägt den Namen
            pa.wait_for_selector("#vh-join-gate", timeout=15000)
            pa.click("#vh-join-gate")
            pa.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=15000)
            me_ident = pa.evaluate("() => window.lkRoom.localParticipant.identity")
            worker.run(worker.start())
            dev2 = db.Rest(api)
            dev2.join("dev2", "dev2-bridge")
            info = dev2.c.get("/api/bridge/info", headers=dev2.h).json()
            peer = next((p for p in info["peers"] if p["identity"] == me_ident), {})

            async def _delta_list():
                from agent.participants import participants
                from agent.worker import is_human, is_operator_agent
                return participants(worker.room, is_human=is_human, is_operator=is_operator_agent)
            plist = worker.run(_delta_list())
            ck("agenten + delta sehen den namen", peer.get("name") == NAME
               and any(lbl == NAME and kind == "Mensch" for _i, lbl, kind in plist),
               f"peer={peer.get('name')} delta={[(lbl, k) for _i, lbl, k in plist]}")
            # 3) decision.by = Name, im eigenen Panel "Du"
            dev2.drain()
            _s, d1 = dev2.decide(question="Soll ich deployen?")
            db._open_panel(pa)
            pa.wait_for_selector(f".vh-dec-it[data-id='{d1['id']}'] .vh-dec-th.yes", timeout=8000)
            pa.click(f".vh-dec-it[data-id='{d1['id']}'] .vh-dec-th.yes")
            ev = dev2.next(8)
            dev2.c.post("/api/bridge/say", headers=dev2.h, json={"text": "Okay."})   # fixiert die Entscheidung
            p = db._until(lambda: (lambda x: x if x and any(i["done"] for i in x["items"]) else None)(db._panel(pa)),
                          "Verlauf mit eigener Entscheidung", 15)
            ck("decision.by Name, Panel Du", ev.get("by") == NAME and p["items"][0]["res"].startswith("ja · Du"),
               f"by={ev.get('by')} res={p['items'][0]['res']}")
            if shots:
                pa.screenshot(path=os.path.join(shots, "name-decided-du.png"))
            # 4) Gast ohne Login: by = "Gast"
            b = _ctx(browser, None)
            pb = b.new_page()
            errs_b = db._errors(pb)
            _proxy(pb, api)
            pb.goto(url)
            pb.wait_for_selector("#vh-join-gate", timeout=15000)
            pb.click("#vh-join-gate")
            pb.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=15000)
            time.sleep(1.5)
            _s, d2 = dev2.decide(question="Darf ich den Branch löschen?")
            db._open_panel(pb)
            pb.wait_for_selector(f".vh-dec-it[data-id='{d2['id']}'] .vh-dec-th.no", timeout=8000)
            pb.click(f".vh-dec-it[data-id='{d2['id']}'] .vh-dec-th.no")
            ev2 = dev2.next(8)
            pa_res = db._until(lambda: (lambda x: x if x and sum(i["done"] for i in x["items"]) == 2 else None)(db._panel(pa)),
                               "Inhabers Verlauf zeigt Gast", 15)
            gast_line = next(i["res"] for i in pa_res["items"] if i["q"].startswith("#2"))
            ck("gast ohne namen", ev2.get("by") == "Gast" and "Gast" in gast_line, f"by={ev2.get('by')} line={gast_line}")
            if shots:
                pa.screenshot(path=os.path.join(shots, "name-gast-in-verlauf.png"))
            ck("console", not errs and not errs_b, str((errs + errs_b)[:5]))
            a.close()
            b.close()
            browser.close()
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"FAIL {type(e).__name__}: {str(e)[:300]}")
    finally:
        with contextlib.suppress(Exception):
            worker.run(worker.room.disconnect(), 5)
        srv.shutdown()
        proc.terminate()
    logs = db.LOG.getvalue()
    leak = NAME in "\n".join(ln for ln in logs.splitlines() if "voicehook" in ln or "agent" in ln)
    ck.rows.append(("logs ohne name", not leak, f"leak={leak}"))
    for name, good, detail in ck.rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if ok and all(g for _n, g, _d in ck.rows) else 1


if __name__ == "__main__":
    code = run(sys.argv[1] if len(sys.argv) > 1 else None)
    sys.stdout.flush()
    os._exit(code)
