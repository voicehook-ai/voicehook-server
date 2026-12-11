"""E2E Gratis-Ende im Browser (Produktentscheidung 10.10., F4GS): echter lokaler livekit-server, echter
livekit-client, Worker-Ersatz sendet wie worker.py operator.notice {kind low_balance,
reason} und danach call_end free_limit. Geprüft bei 1280 und 390, DE:

  guest     Hinweis "Deine Gratis-Minuten sind gleich aufgebraucht." mit Aufladen und
            Einloggen (kein "Mit meinem Guthaben"), der Call läuft weiter (verbunden)
  end       call_end free_limit: Zeile "Gratis-Minuten aufgebraucht" in der Mitschrift,
            Aufladen-Overlay geht auf
  balance   angemeldet mit Guthaben: dritter Knopf "Mit meinem Guthaben weitermachen";
            Klick -> POST /api/room/pay {room, identity} mit Wallet-Token, danach Topic
            vh.payer an den Worker, Hinweis weg, Call läuft weiter
  exempt    angemeldetes Ausnahme-Konto, Worker meldet free.state ohne exempt: stiller
            POST /api/room/pay mit exempt_only, kein Hinweis
0 Console-Errors.

Lauf: python3 tests/e2e/free_end_warning_ui.py [shot_dir]   (Exit 0 = grün)
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
import multi_operator_ui as mo  # noqa: E402

LOW_JS = """() => { const e = document.getElementById('vh-low-bal'); if (!e || e.hidden) return null;
  return { text: e.textContent, buttons: [...e.querySelectorAll('button')].map(b => b.textContent) }; }"""


class Peers(mo.Peers):
    async def join_all(self) -> None:
        from livekit import rtc

        await self._join(mo.WORKER, agent=True)
        self.payer: list[dict] = []
        room = self.rooms[mo.WORKER]

        def _data(pkt: rtc.DataPacket) -> None:
            if pkt.topic == "vh.payer":
                self.payer.append(json.loads(pkt.data))
        room.on("data_received", _data)


def _route(page, lk_url: str, me: dict, calls: list) -> None:
    mo._route(page, lk_url)

    def me_h(route):
        return route.fulfill(status=200, body=json.dumps(me), content_type="application/json")

    def pay_h(route):
        body = json.loads(route.request.post_data or "{}")
        calls.append({"body": body, "wallet": bool(route.request.headers.get("x-wallet-token"))})
        kind = "exempt" if me.get("free", {}).get("exempt") else ("none" if body.get("exempt_only") else "wallet")
        return route.fulfill(status=200, body=json.dumps({"ok": True, "kind": kind}), content_type="application/json")
    page.route("**/api/me", me_h)
    # Caddy schreibt /aufladen auf aufladen.html um; der statische Testserver nicht
    page.route("**/aufladen?embed=1", lambda route: route.fulfill(
        status=200, body=(mo.WEB / "aufladen.html").read_text(encoding="utf-8"), content_type="text/html"))
    for extra in ("**/api/me/styles", "**/api/wallet"):
        page.route(extra, lambda route: route.fulfill(status=200, body="{}", content_type="application/json"))
    page.route("**/api/room/pay", pay_h)


def _one(browser, base, lk_url, w, h, case, shot_dir) -> str | None:
    peers = Peers(lk_url)
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    logged = case in ("balance", "exempt")
    me = {"free": {"eur_left": 0.01, "eur_per_day": 0.25, "exempt": case == "exempt"},
          "balance_eur": 5.0 if case == "balance" else None,
          "email_masked": "o***@e***.com" if logged else None, "email_verified": logged}
    calls: list = []
    _route(page, lk_url, me, calls)
    if logged:
        page.add_init_script("try { localStorage.setItem('vh-wallet-v1', 'wt_test_token_123'); } catch (e) {}")
    try:
        page.goto(base + f"/r/{mo.ROOM}?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
        peers.run(peers.join_all())
        mo._wait(page, f"() => window.lkRoom.remoteParticipants.has('{mo.WORKER}')", 10000)  # Absender bekannt
        page.wait_for_timeout(500)
        if case == "exempt":
            peers.run(peers.send(mo.WORKER, "free.state", {"eur_left": 0.01, "eur_per_day": 0.25, "exempt": False}))
            mo._wait(page, "() => true", 1000)
            page.wait_for_timeout(1500)
            assert calls and calls[0]["body"]["exempt_only"] is True and calls[0]["wallet"], ("exempt pay", calls)
            assert calls[0]["body"]["room"] == mo.ROOM and calls[0]["body"]["identity"] == mo.HOST, calls
            peers.run(asyncio_sleep(1.0))
            assert peers.payer == [{"kind": "exempt"}], ("vh.payer", peers.payer)
            return None
        reason = "free"
        peers.run(peers.send(mo.WORKER, "operator.notice", {"kind": "low_balance", "reason": reason,
                                                             "minutes_left": 1, "seconds_left": 55}))
        mo._wait(page, f"() => !!({LOW_JS})()", 5000)
        low = page.evaluate(LOW_JS)
        assert low["text"].startswith("Deine Gratis-Minuten sind gleich aufgebraucht."), low
        want = ["Aufladen", "Mit meinem Guthaben weitermachen"] if case == "balance" else ["Aufladen", "Einloggen"]
        assert low["buttons"] == want, low
        assert page.evaluate("() => window.lkRoom && window.lkRoom.state") == "connected"
        if shot_dir:
            page.screenshot(path=f"{shot_dir}/free_end_{case}_{w}.png")
        if case == "balance":
            page.click("#vh-low-bal button:has-text('Mit meinem Guthaben weitermachen')")
            mo._wait(page, f"() => !({LOW_JS})()", 5000)
            assert calls and calls[-1]["body"]["exempt_only"] is False and calls[-1]["wallet"], calls
            peers.run(asyncio_sleep(1.0))
            assert peers.payer == [{"kind": "wallet"}], peers.payer
            assert page.evaluate("() => window.lkRoom && window.lkRoom.state") == "connected"
            return None
        peers.run(peers.send(mo.WORKER, "call_end", {"reason": "free_limit"}))
        try:
            mo._wait(page, "() => !window.lkRoom || window.lkRoom.state !== 'connected'", 8000)
        except Exception:
            raise AssertionError(("not ended", page.evaluate("() => [window.lkRoom && window.lkRoom.state, document.getElementById('vh-err') && document.getElementById('vh-err').textContent]"))) from None
        rows = page.evaluate("() => [...document.querySelectorAll('#vh-transcript .vh-tr-row')].map(r => r.textContent)")
        assert any("Gratis-Minuten aufgebraucht" in r for r in rows), rows
        mo._wait(page, "() => { const o = document.getElementById('vh-tuo'); return o && !o.hidden; }", 5000)
        if shot_dir:
            page.screenshot(path=f"{shot_dir}/free_end_{case}_{w}_ended.png")
        return None
    except AssertionError as e:
        return str(e)[:400]
    finally:
        if errors:
            print("console errors", case, w, errors[:3])
            results_errors.append((case, w))
        peers.run(peers.close())
        ctx.close()


results_errors: list = []


async def asyncio_sleep(s: float) -> None:
    import asyncio
    await asyncio.sleep(s)


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    results = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for case in ("guest", "balance", "exempt"):
                for w, h in ((1280, 800), (390, 844)):
                    err = _one(browser, base, lk_url, w, h, case, shot_dir)
                    results.append((case, w, err))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    for case, w, err in results:
        print(f"{'PASS' if not err else 'FAIL'} {case} {w}px {err or ''}")
    return 0 if all(not e for _c, _w, e in results) and not results_errors else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
