"""E2E gegen einen echten lokalen LiveKit-Server (nie Prod): Chips + Einladung nach Resume.

Vorfall 06.10. (Raum nova-fresh-drift-SUP6): Deploy lud Caddy neu, die Signal-WSS brach ab,
Client und Agent machten Resume bzw. Reconnect. Danach zeigte die UI keinen Delta-Chip und
kein Einladungs-Schnipsel mehr, obwohl Delta im Raum war und antwortete.

Ablauf je Layout (Desktop 1280, Desktop schmal 390 ohne Touch = Layout A, Handy 390 mit
Mobile-Emulation), jeweils frische Seite auf /r/<slug>?invite=<code>&go=1:
  1. Delta (Kind AGENT, identity agent-AJ_*, Audio-Track) im Raum, kein Claude
     -> Delta-Chip "in", Einladungs-Schnipsel sichtbar (Kopieren-Knopf mit Fläche)
  2. room.simulateScenario('signal-reconnect')  -> wie 1.
  3. room.simulateScenario('full-reconnect')    -> wie 1.
  4. Claude (vh.role=agent, operator.alive) tritt bei -> Schnipsel weg, Agent-Chip "in"
  5. Claude geht -> Schnipsel wieder da
  5b. Claude über die HTTPS-Bridge (echter agent.server, /api/bridge/join) -> Chip sichtbar, Schnipsel weg
  5c. Bridge-Session endet (/api/bridge/leave) -> Chip weg, Schnipsel zurück
  6. Reload -> Join-Gate -> wie 1.
  7./8. Frischer Start über "Agent einladen" (Hauptknopf), dann full-reconnect -> wie 1.
Jeweils 0 Console-Errors. Screenshots "nur Delta" und "Claude dabei" nach --shots.

  LIVEKIT_SERVER=/pfad/livekit-server .venv/bin/python tests/e2e/reconnect_ui.py [--shots DIR] [--web DIR]
  ... --web <alter Stand>/web   # Positivkontrolle: muss FAIL liefern
"""

from __future__ import annotations

import argparse
import asyncio
import http.server
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from livekit import api, rtc
from playwright.sync_api import sync_playwright

REPO = Path(__file__).resolve().parents[2]
PORT = 7880  # agent.server prüft "Mensch im Raum" fest über 127.0.0.1:7880 (_lk_http_url)
APP_PORT = 7481
LK_WS, LK_HTTP, KEY, SECRET = f"ws://127.0.0.1:{PORT}", f"http://127.0.0.1:{PORT}", "devkey", "secret"
ROOM = "etest-calm-tide-3EA6"
INVITE = "e2einvite"

API_STUB = {
    "/api/me": {"free": {"eur_left": 0.67, "eur_per_day": 0.3}, "balance_eur": None, "email_masked": None},
    "/api/free/remaining": {"enabled": True, "eur_left": 0.67, "eur_per_day": 0.3},
    "/api/live/status": {"available": False},
    "/api/billing/config": {"normal": 1.0, "live": 2.0},
}


def _token(identity: str, *, kind: str | None = None, attrs: dict | None = None, name: str | None = None) -> str:
    t = (api.AccessToken(KEY, SECRET).with_identity(identity)
         .with_grants(api.VideoGrants(room_join=True, room=ROOM, can_publish=True,
                                      can_subscribe=True, can_publish_data=True)))
    if kind:
        t = t.with_kind(kind)
    if attrs:
        t = t.with_attributes(attrs)
    if name:
        t = t.with_name(name)
    return t.to_jwt()


def _handler(web: Path):
    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(web), **k)

        def log_message(self, *a):
            pass

        def _json(self, body: dict, status: int = 200) -> None:
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            path, _, q = self.path.partition("?")
            if path == "/api/token":
                qs = urllib.parse.parse_qs(q)
                ident = qs.get("identity", ["gast-x"])[0]
                return self._json({"token": _token(ident), "url": LK_WS, "room": ROOM, "identity": ident})
            if path.startswith("/api/"):
                return self._json(API_STUB.get(path, {}))
            if path == "/" or path.startswith("/r/"):
                self.path = "/voice.html"
            return super().do_GET()

        def do_POST(self):
            path = self.path.partition("?")[0]
            if path == "/api/invite-room":  # "Agent einladen" (Normalmodus)
                n = int(self.headers.get("Content-Length") or 0)
                ident = json.loads(self.rfile.read(n) or b"{}").get("identity", "host-x")
                return self._json({"token": _token(ident), "url": LK_WS, "room": ROOM, "identity": ident,
                                   "invite_url": f"https://voicehook.ai/r/{ROOM}?invite={INVITE}",
                                   "expires_in": 3600})
            return self._json(API_STUB.get(path, {}))
    return H


class Peers:
    """Delta und Claude als echte LiveKit-Teilnehmer (python livekit.rtc) in eigenem Loop."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.rooms: dict[str, rtc.Room] = {}
        self.tasks: dict[str, asyncio.Task] = {}

    def run(self, coro, timeout: float = 20):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def _delta(self) -> None:
        r = rtc.Room()
        await r.connect(LK_WS, _token("agent-AJ_e2eDelta", kind="agent"))
        src = rtc.AudioSource(48000, 1)
        await r.local_participant.publish_track(rtc.LocalAudioTrack.create_audio_track("delta", src),
                                                rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))

        async def tone() -> None:
            n, i = 480, 0
            while True:
                f = rtc.AudioFrame.create(48000, 1, n)
                d = memoryview(f.data).cast("h")
                for k in range(n):
                    d[k] = int(3000 * math.sin(2 * math.pi * 220 * (i + k) / 48000))
                i += n
                await src.capture_frame(f)
        self.tasks["delta"] = asyncio.ensure_future(tone())
        self.rooms["delta"] = r

    async def _claude(self) -> None:
        r = rtc.Room()
        await r.connect(LK_WS, _token("claude-e2e-ab12", attrs={"vh.role": "agent", "vh.name": "Claude"},
                                      name="Claude"))

        async def alive() -> None:
            while True:
                await r.local_participant.publish_data(json.dumps({"alive": True}), topic="operator.alive")
                await asyncio.sleep(3)
        self.tasks["claude"] = asyncio.ensure_future(alive())
        self.rooms["claude"] = r

    async def _leave(self, who: str) -> None:
        t = self.tasks.pop(who, None)
        if t:
            t.cancel()
        r = self.rooms.pop(who, None)
        if r:
            await r.disconnect()

    def delta(self) -> None:
        self.run(self._delta())

    def claude(self) -> None:
        self.run(self._claude())

    def leave(self, who: str) -> None:
        self.run(self._leave(who))


class Bridge:
    """Echter agent.server (uvicorn) mit /api/bridge/*: Claude joint über die HTTPS-Bridge."""

    def __init__(self, out: Path) -> None:
        self.env = {**os.environ, "PYTHONPATH": str(REPO / "apps"), "LIVEKIT_API_KEY": KEY,
                    "LIVEKIT_API_SECRET": SECRET, "LIVEKIT_URL": LK_WS,
                    "INVITE_SECRET": "e2e-invite-secret-0123456789abcdef",
                    "VOICEHOOK_STATE_DIR": str(out / "state")}
        self.p = subprocess.Popen([sys.executable, "-m", "uvicorn", "agent.server:app", "--host", "127.0.0.1",
                                   "--port", str(APP_PORT), "--log-level", "warning"], env=self.env,
                                  stdout=open(out / "app.log", "w"), stderr=subprocess.STDOUT)  # noqa: SIM115
        self.session = ""

    def _post(self, path: str, body: dict, auth: bool = False) -> dict:
        h = {"Content-Type": "application/json"}
        if auth:
            h["Authorization"] = f"Bearer {self.session}"
        req = urllib.request.Request(f"http://127.0.0.1:{APP_PORT}{path}", data=json.dumps(body).encode(),
                                     headers=h, method="POST")
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read() or b"{}")

    def join(self) -> None:
        out = subprocess.run([sys.executable, "-c", "from agent.tokens import mint_invite;"
                              f"print(mint_invite({ROOM!r}, 600))"], env=self.env, capture_output=True,
                             text=True, check=True)
        j = self._post("/api/bridge/join", {"invite_url": f"http://x/r/{ROOM}?invite={out.stdout.strip()}",
                                            "name": "Claude", "model": "claude-e2e", "idle_timeout": 5})
        self.session = j["session"]

    def leave(self) -> None:
        self._post("/api/bridge/leave", {}, auth=True)

    def stop(self) -> None:
        self.p.terminate()


STATE_JS = """() => {
  const vis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const chip = (s) => document.querySelector('#vh-presence .vh-pres-chip[data-slot="' + s + '"]');
  const phone = document.documentElement.classList.contains('vh-phone');
  const av = (s) => !!document.querySelector('#vhm-stack .vhm-av[data-slot="' + s + '"]');
  const copy = document.querySelector('#vh-invite-banner .vh-invite-actions .vh-act-copy');
  return {
    phone,
    connected: !!(window.lkRoom && window.lkRoom.state === 'connected'),
    delta_in: !!(chip('voice-ai') && chip('voice-ai').classList.contains('in')),
    delta_seen: phone ? av('voice-ai') : vis(chip('voice-ai')),
    agent_in: !!(chip('agent') && chip('agent').classList.contains('in')),
    agent_seen: phone ? av('agent') : vis(chip('agent')),
    snippet: vis(copy),
    snippet_text: (document.getElementById('vh-invite-msg') || {}).textContent || '',
  };
}"""


def _wait(page, pred, what: str, timeout: float = 12) -> dict:
    """Wartet auf pred; bei Timeout wird der Schritt als FAIL notiert (Lauf geht weiter)."""
    end = time.time() + timeout
    st = {}
    while time.time() < end:
        st = page.evaluate(STATE_JS)
        if pred(st):
            return {**st, "ok": True}
        time.sleep(0.2)
    return {**st, "ok": False, "want": what}


def _only_delta(st: dict) -> bool:
    return st["connected"] and st["delta_in"] and st["delta_seen"] and st["snippet"] and not st["agent_in"]


def _join(page, base: str) -> None:
    page.goto(f"{base}/r/{ROOM}?invite={INVITE}&go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=15000)


def _scenario(page, name: str) -> dict:
    """simulateScenario in livekit-client; zählt die dabei gefeuerten Teilnehmer-Events."""
    return page.evaluate("""(n) => new Promise((res) => {
        const r = window.lkRoom; const ev = { participantDisconnected: 0, participantConnected: 0,
          reconnecting: 0, signalReconnecting: 0 }; let done = false;
        Object.keys(ev).forEach((k) => r.on(k, () => { ev[k]++; }));
        const fin = () => { if (!done) { done = true; setTimeout(() => res(ev), 1500); } };
        r.once('reconnected', fin);
        r.simulateScenario(n); setTimeout(fin, 12000); })""", name)


def run_layout(pw, base: str, peers: Peers, label: str, ctx_kw: dict, shots: Path | None,
               bridge: Bridge | None = None) -> dict:
    browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                       "--autoplay-policy=no-user-gesture-required"])
    ctx = browser.new_context(permissions=["microphone"], **ctx_kw)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    steps: dict = {}
    try:
        _join(page, base)
        steps["1_only_delta"] = _wait(page, _only_delta, "nur Delta: Chip + Schnipsel")
        if shots:
            page.screenshot(path=str(shots / f"{label}_only_delta.png"))
        steps["2_signal_reconnect_events"] = _scenario(page, "signal-reconnect")
        steps["2_signal_reconnect"] = _wait(page, _only_delta, "nach signal-reconnect")
        steps["3_full_reconnect_events"] = _scenario(page, "full-reconnect")
        steps["3_full_reconnect"] = _wait(page, _only_delta, "nach full-reconnect")
        peers.claude()
        steps["4_claude_in"] = _wait(page, lambda s: s["agent_in"] and s["agent_seen"] and not s["snippet"]
                                     and s["delta_in"], "Claude dabei: Schnipsel weg")
        if shots:
            page.screenshot(path=str(shots / f"{label}_claude_in.png"))
        peers.leave("claude")
        steps["5_claude_left"] = _wait(page, _only_delta, "Claude weg: Schnipsel zurück")
        if bridge:  # Claude über die HTTPS-Bridge (kein eigenes operator.alive)
            bridge.join()
            steps["5b_bridge_in"] = _wait(page, lambda s: s["agent_in"] and s["agent_seen"] and not s["snippet"],
                                          "Bridge-Claude: Chip sichtbar, Schnipsel weg")
            if shots:
                page.screenshot(path=str(shots / f"{label}_bridge_in.png"))
            bridge.leave()
            steps["5c_bridge_left"] = _wait(page, _only_delta, "Bridge-Session zu: Chip weg, Schnipsel zurück")
        page.evaluate("() => window.lkRoom && window.lkRoom.disconnect()")  # wie Tab-Reload
        _join(page, base)
        steps["6_reload"] = _wait(page, _only_delta, "nach Reload")
        page.evaluate("() => window.lkRoom && window.lkRoom.disconnect()")
        time.sleep(0.5)
        # "Agent einladen" (Hauptknopf, frischer Start): Schnipsel überlebt den vollen Reconnect
        # (vorher überschrieb "Delta verbindet neu …" es und räumte es danach ganz weg).
        page.goto(f"{base}/")
        page.wait_for_selector("#btn-vh-call", timeout=15000)
        page.evaluate("() => document.getElementById('btn-vh-call').click()")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=15000)
        steps["7_invite_btn"] = _wait(page, _only_delta, "Agent einladen: Delta + Schnipsel")
        steps["8_invite_btn_full_reconnect_events"] = _scenario(page, "full-reconnect")
        steps["8_invite_btn_full_reconnect"] = _wait(page, _only_delta, "Agent einladen, nach full-reconnect")
        page.evaluate("() => window.lkRoom && window.lkRoom.disconnect()")
        time.sleep(0.5)
    finally:
        browser.close()
    ok = not errors and all(v.get("ok", True) for v in steps.values())
    return {"layout": label, "PASS": ok, "console_errors": errors[:5],
            "steps": {k: {kk: vv for kk, vv in v.items() if kk != "snippet_text"} for k, v in steps.items()}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", default=str(REPO / "web"))
    ap.add_argument("--shots", default="")
    ap.add_argument("--only", default="", help="desktop1280|narrow390|phone390")
    ap.add_argument("--no-bridge", action="store_true", help="ohne echten agent.server (/api/bridge/*)")
    a = ap.parse_args()
    shots = Path(a.shots) if a.shots else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="vh-reconnect-"))
    lk = subprocess.Popen([os.environ.get("LIVEKIT_SERVER", "livekit-server"), "--dev", "--bind", "127.0.0.1",
                           "--port", str(PORT)], stdout=open(out / "lk.log", "w"), stderr=subprocess.STDOUT)  # noqa: SIM115
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _handler(Path(a.web)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    layouts = {
        "desktop1280": {"viewport": {"width": 1280, "height": 800}},
        "narrow390": {"viewport": {"width": 390, "height": 844}},
        "phone390": {"viewport": {"width": 390, "height": 844}, "screen": {"width": 390, "height": 844},
                     "is_mobile": True, "has_touch": True, "device_scale_factor": 3},
    }
    results = []
    peers = Peers()
    bridge = Bridge(out) if not a.no_bridge else None
    try:
        time.sleep(2)
        peers.delta()
        with sync_playwright() as pw:
            for label, kw in layouts.items():
                if a.only and label != a.only:
                    continue
                results.append(run_layout(pw, base, peers, label, kw, shots, bridge))
                print(json.dumps(results[-1]), flush=True)
    finally:
        try:
            peers.leave("claude")
            peers.leave("delta")
        except Exception:  # noqa: BLE001
            pass
        if bridge:
            bridge.stop()
        lk.terminate()
        srv.shutdown()
    ok = bool(results) and all(r["PASS"] for r in results)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
