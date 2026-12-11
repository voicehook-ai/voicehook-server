"""E2E Multi-Operator (echter lokaler livekit-server + echter livekit-client im Browser).

Produktentscheidung 06.10.: Call mit Delta und ZWEI Operatoren (Claude über die Bridge, DeepSeek
über die CLI), beide hießen "Claude" und waren gelb. Geprüft je Viewport 390 und 1280:

  chips    zwei Operator-Chips "Claude" und "DeepSeek" (seit #249 nur das Label; vh.model opus-5-5 / v3,
           Modell nur noch als Ersatz ohne Label), Dot-Farben verschieden
  names    jede Transkriptzeile trägt den Sprechernamen (Delta / Claude / DeepSeek)
  colors   Operator-Zeilen in der Farbe ihres Chips, Claude != DeepSeek
  speak    transcript.live start mit op=DeepSeek -> nur DeepSeeks Chip leuchtet
  stale    DeepSeek ohne Lebenszeichen (> 20 s), Claude frisch -> nur DeepSeeks Chip weg
  off      DeepSeek alive:false -> weg, Claude bleibt
  gone     Claude verlässt den Raum -> DeepSeek rückt in den ersten Chip nach
0 Console-Errors.

Teilnehmer (Python, livekit rtc): zwei Operatoren mit vh.role=agent/vh.name/vh.model
(wie /api/token?invite=1 bzw. Bridge-Join) und ein Worker-Ersatz (Identität
agent-AJ_*, Kind AGENT), der transcript/transcript.live mit `op`/`speaker` sendet.

Lauf: python3 tests/e2e/multi_operator_ui.py [shot_dir]   (Exit 0 = grün)
Env: LIVEKIT_SERVER_BIN (Default: livekit-server im PATH), VH_PY_LK (Python mit
livekit + livekit-api, Default: dieses), VH_WEB_DIR (Positivkontrolle gegen alten Stand).
"""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

WEB = Path(os.environ.get("VH_WEB_DIR") or Path(__file__).resolve().parents[2] / "web")
KEY, SECRET = "devkey", "secret-secret-secret-secret-secret"
ROOM = "calm-ember-tide-XTWQ"
HOST = "host-x"
CLAUDE, DEEPSEEK, WORKER = "claude-bridge-a1", "deepseek-box-b2", "agent-AJ_mo1"


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _start_lk() -> tuple[subprocess.Popen, str, str]:
    binp = os.environ.get("LIVEKIT_SERVER_BIN") or shutil.which("livekit-server")
    if not binp:
        raise SystemExit("livekit-server fehlt (LIVEKIT_SERVER_BIN setzen)")
    port, tcp = _free_port(), _free_port()
    udp = _free_port()
    d = tempfile.mkdtemp(prefix="vh-lk-")
    cfg = Path(d) / "lk.yaml"
    cfg.write_text(
        f"port: {port}\nbind_addresses: ['127.0.0.1']\n"
        f"rtc:\n  tcp_port: {tcp}\n  udp_port: {udp}\n  use_external_ip: false\n  node_ip: 127.0.0.1\n"
        f"keys:\n  {KEY}: {SECRET}\nlogging:\n  level: warn\n"
    )
    proc = subprocess.Popen([binp, "--config", str(cfg)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return proc, f"ws://127.0.0.1:{port}", d


def _token(identity: str, *, attrs: dict | None = None, name: str | None = None, agent: bool = False) -> str:
    from livekit import api

    t = (api.AccessToken(KEY, SECRET).with_identity(identity)
         .with_grants(api.VideoGrants(room_join=True, room=ROOM, can_publish=True, can_publish_data=True,
                                      can_subscribe=True)))
    if name:
        t = t.with_name(name)
    if attrs:
        t = t.with_attributes(attrs)
    if agent:
        t = t.with_kind("agent")
    return t.to_jwt()


class Peers:
    """Operatoren + Worker-Ersatz in eigener Event-Loop (Hintergrund-Thread)."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.loop = asyncio.new_event_loop()
        self.rooms: dict = {}
        self.beat: dict[str, bool] = {}
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def run(self, coro, timeout: float = 15.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def _join(self, identity: str, **kw) -> None:
        from livekit import rtc

        room = rtc.Room()
        await room.connect(self.url, _token(identity, **kw))
        self.rooms[identity] = room

    async def join_all(self) -> None:
        await self._join(WORKER, agent=True)
        await self._join(CLAUDE, name="Claude", attrs={"vh.role": "agent", "vh.name": "Claude", "vh.model": "opus-5-5"})
        await self._join(DEEPSEEK, name="DeepSeek", attrs={"vh.role": "agent", "vh.name": "DeepSeek", "vh.model": "v3"})
        for op in (CLAUDE, DEEPSEEK):
            self.beat[op] = True
            self.loop.create_task(self._beat(op))

    async def _beat(self, op: str) -> None:
        while op in self.rooms:
            if self.beat.get(op):
                await self.send(op, "operator.alive", {"alive": True, "ts": time.time(), "idle_s": 1})
            await asyncio.sleep(1.0)

    async def send(self, ident: str, topic: str, obj: dict) -> None:
        room = self.rooms.get(ident)
        if room is not None:
            await room.local_participant.publish_data(json.dumps(obj).encode(), topic=topic, reliable=True)

    async def leave(self, ident: str) -> None:
        room = self.rooms.pop(ident, None)
        if room is not None:
            await room.disconnect()

    async def close(self) -> None:
        for ident in list(self.rooms):
            await self.leave(ident)


def _serve(lk_url: str) -> tuple[http.server.ThreadingHTTPServer, str]:
    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(WEB), **k)

        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.split("?")[0] in ("/", f"/r/{ROOM}"):
                self.path = "/voice.html"
            return super().do_GET()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _route(page, lk_url: str) -> None:
    api = {
        "/api/me": {"free": {"eur_left": 0.67, "eur_per_day": 0.3}, "balance_eur": None, "email_masked": None},
        "/api/free/remaining": {"enabled": True, "eur_left": 0.67, "eur_per_day": 0.3},
        "/api/host-call": {"token": _token(HOST), "url": lk_url, "room": ROOM, "identity": HOST},
        "/api/live/status": {"available": False},
        "/api/billing/config": {"normal": 1.0, "live": 2.0},
    }

    def handle(route):
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        body = api.get(path)
        if body is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    page.route("**/api/**", handle)


CHIPS_JS = """() => [...document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot="agent"]')]
  .filter(el => getComputedStyle(el).display !== 'none')
  .map(el => ({ label: el.querySelector('.vh-pres-label').textContent, op: el.dataset.op || '',
                dot: getComputedStyle(el.querySelector('.vh-pres-dot')).color, speak: el.classList.contains('speak') }))"""

ROWS_JS = """() => [...document.querySelectorAll('#vh-transcript .vh-tr-row')]
  .filter(r => !r.classList.contains('system'))
  .map(r => ({ role: r.className, text: r.querySelector('.vh-tr-txt').textContent, color: getComputedStyle(r).color }))"""


def _wait(page, js: str, timeout: int = 8000) -> None:
    page.wait_for_function(js, timeout=timeout)


def _chips(page) -> list[dict]:
    return page.evaluate(CHIPS_JS)


def _shot(page, d, name):
    if d:
        page.screenshot(path=os.path.join(d, name))


def _one(browser, base: str, lk_url: str, peers: Peers, w: int, h: int, shot_dir) -> str:
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    _route(page, lk_url)
    try:
        page.goto(base + f"/r/{ROOM}?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        _wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
        peers.run(peers.join_all())
        # 1) zwei Chips, Label (seit #249 ohne Modell), verschiedene Farben
        _wait(page, f"() => ({CHIPS_JS})().length === 2", 10000)
        c = _chips(page)
        labels = sorted(x["label"] for x in c)
        assert labels == ["Claude", "DeepSeek"], ("labels", c)   # seit #249 nur das Label, Modell nur als Ersatz ohne Label
        assert c[0]["dot"] != c[1]["dot"], ("chip colors equal", c)
        _shot(page, shot_dir, f"{w}_1_two_chips.png")
        # 2) Transkript: Namen + Farben je Operator (Worker sendet op/speaker)
        peers.run(peers.send(WORKER, "transcript", {"role": "agent", "text": "Ich frag kurz nach.", "speaker": "Delta"}))
        peers.run(peers.send(WORKER, "transcript", {"role": "operator", "text": "Das Deploy ist durch.", "op": CLAUDE, "speaker": "Claude"}))
        peers.run(peers.send(WORKER, "transcript", {"role": "operator", "text": "Tests sind grün.", "op": DEEPSEEK}))
        _wait(page, f"() => ({ROWS_JS})().length >= 3")
        rows = page.evaluate(ROWS_JS)
        by = {r["text"].split(":")[0]: r for r in rows}
        assert {"Delta", "Claude", "DeepSeek"} <= set(by), ("names", rows)
        assert by["Claude"]["color"] != by["DeepSeek"]["color"], ("row colors equal", rows)
        dots = {x["op"]: x["dot"] for x in c}
        # Zeilenfarbe == Chip-Farbe desselben Operators (beide lesen --vh-*-ink)
        assert by["Claude"]["color"] == dots[CLAUDE] and by["DeepSeek"]["color"] == dots[DEEPSEEK], ("row!=chip", rows, dots)
        _shot(page, shot_dir, f"{w}_2_transcript.png")
        # 3) Sprechbeginn DeepSeek -> nur dessen Chip leuchtet
        peers.run(peers.send(WORKER, "transcript.live", {"phase": "start", "role": "operator", "id": "SP_1",
                                                          "text": "Ich prüfe das Log.", "op": DEEPSEEK}))
        _wait(page, f"() => ({CHIPS_JS})().some(x => x.op === '{DEEPSEEK}' && x.speak)")
        c = {x["op"]: x for x in _chips(page)}
        assert c[DEEPSEEK]["speak"] and not c[CLAUDE]["speak"], ("speak", c)
        _shot(page, shot_dir, f"{w}_3_deepseek_speaks.png")
        peers.run(peers.send(WORKER, "transcript.live", {"phase": "end", "role": "operator", "id": "SP_1",
                                                          "interrupted": False, "op": DEEPSEEK}))
        # 4) stale: DeepSeek ohne Lebenszeichen, Uhr +25 s, Claude schickt frisch -> nur DeepSeek weg
        peers.beat[DEEPSEEK] = False
        page.evaluate("() => { const o = Date.now.bind(Date); Date.now = () => o() + 25000; }")
        _wait(page, f"() => ({CHIPS_JS})().length === 1")
        c = _chips(page)
        assert [x["op"] for x in c] == [CLAUDE], ("stale", c)
        _shot(page, shot_dir, f"{w}_4_deepseek_stale.png")
        peers.beat[DEEPSEEK] = True  # Positivkontrolle: frisch -> wieder da
        _wait(page, f"() => ({CHIPS_JS})().length === 2")
        # 5) alive:false nur für DeepSeek
        peers.beat[DEEPSEEK] = False
        peers.run(peers.send(DEEPSEEK, "operator.alive", {"alive": False, "ts": time.time()}))
        _wait(page, f"() => ({CHIPS_JS})().length === 1")
        assert [x["op"] for x in _chips(page)] == [CLAUDE], ("off", _chips(page))
        peers.beat[DEEPSEEK] = True
        _wait(page, f"() => ({CHIPS_JS})().length === 2")
        # 6) Claude geht -> DeepSeek bleibt (rückt in den ersten Chip), Farbe bleibt
        ds_dot = {x["op"]: x["dot"] for x in _chips(page)}[DEEPSEEK]
        peers.run(peers.leave(CLAUDE))
        _wait(page, f"() => ({CHIPS_JS})().length === 1")
        c = _chips(page)
        assert c[0]["op"] == DEEPSEEK and c[0]["label"] == "DeepSeek" and c[0]["dot"] == ds_dot, ("gone", c)
        _shot(page, shot_dir, f"{w}_5_claude_gone.png")
        assert not errors, f"Console-Errors: {errors}"
        return ""
    except Exception as e:  # noqa: BLE001
        return f"{e!r} | console={errors[:5]}"
    finally:
        ctx.close()


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = _start_lk()
    srv, base = _serve(lk_url)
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
                results.append((w, not err, err or "chips/names/colors/speak/stale/off/gone ok, 0 Console-Errors"))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    for w, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {w}px: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
