"""E2E create_call über Neustarts von voicehook-http (P0 10.10.2026, cobalt-keen-vivid-Y3MK).

Echter Agent-Server als eigener Prozess (Neustart = SIGTERM + neuer Prozess, gleicher
VOICEHOOK_STATE_DIR), echter livekit-server auf 127.0.0.1:7880 (Dev-Modus, devkey/secret;
_room_has_human fragt immer dort per ListParticipants). Der Mensch ist ein livekit-rtc-
Teilnehmer OHNE Audio-Track (Mikro verweigert). Geprüft:

  drain    join wartet (Mensch noch nicht da), Server bekommt SIGTERM: join antwortet sofort
           mit JSON 503 "server restarting: call join again in 2 s", kein abgeschnittener Stream
  restart  create_call -> Neustart -> Mensch öffnet human_url + tritt ohne Track bei ->
           Neustart -> join findet den Menschen (session, peers mit dem Menschen)
  left     Mensch geht -> join wartet und antwortet 409 "the person left the call"
           (Positivkontrolle: ohne Menschen kein join)

Lauf: livekit-server --dev --bind 127.0.0.1 &  python3 tests/e2e/agent_call_restart.py
(Exit 0 = grün, ~40 s)
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APPS = ROOT / "apps"
SECRET = "e2e-agent-call-restart-secret"
WRAP = f"""
import os, sys
sys.path.insert(0, {str(APPS)!r})
from agent import agent_call, server as srv
agent_call.JOIN_WAIT_S = 8.0
srv._ensure_agent_dispatched = lambda *a, **k: None   # kein Worker im Test
import uvicorn
from agent.__main__ import _DrainingServer
_DrainingServer(uvicorn.Config(srv.app, host="127.0.0.1", port=int(sys.argv[1]), log_config=None)).run()
"""


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Srv:
    def __init__(self, state: str) -> None:
        self.port = _free_port()
        self.env = dict(os.environ, LIVEKIT_URL="ws://127.0.0.1:7880", LIVEKIT_API_KEY="devkey",
                        LIVEKIT_API_SECRET="secret", INVITE_SECRET=SECRET, VOICEHOOK_STATE_DIR=state,
                        VH_REQUIRE_OPERATOR_INVITE="1", VH_BRIDGE_EGRESS_NETS="127.0.0.0/8,::1/128",
                        VOICEHOOK_PUBLIC_URL="https://voicehook.ai")
        self.p: subprocess.Popen | None = None
        self.base = f"http://127.0.0.1:{self.port}"
        self.starts = 0

    def start(self) -> None:
        self.starts += 1
        self.p = subprocess.Popen([sys.executable, "-c", WRAP, str(self.port)], env=self.env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(150):
            try:
                urllib.request.urlopen(self.base + "/healthz", timeout=1)
                return
            except Exception:  # noqa: BLE001
                time.sleep(0.1)
        raise SystemExit("server not up")

    def stop(self) -> None:
        if self.p is not None:
            self.p.send_signal(signal.SIGTERM)
            self.p.wait(20)

    def restart(self) -> None:
        self.stop()
        self.start()

    def mcp(self, name: str, args: dict, timeout: float = 70) -> dict:
        req = urllib.request.Request(self.base + "/mcp", method="POST", data=json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}).encode(),
            headers={"content-type": "application/json", "accept": "application/json, text/event-stream",
                     "mcp-protocol-version": "2025-06-18"})
        b = urllib.request.urlopen(req, timeout=timeout).read().decode()
        msgs = [json.loads(x[5:]) for x in b.splitlines() if x.startswith("data:")] or [json.loads(b)]
        r = [m for m in msgs if "result" in m][-1]["result"]
        return {"_error": r["content"][0]["text"]} if r.get("isError") else r["structuredContent"]


class Human:
    """Mensch im Raum ohne Track (eigene Event-Loop)."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.room = None

    def run(self, coro, timeout: float = 20):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    async def join(self, url: str, token: str) -> None:
        from livekit import rtc

        self.room = rtc.Room()
        await self.room.connect(url, token)

    async def leave(self) -> None:
        if self.room is not None:
            await self.room.disconnect()


def run() -> int:
    socket.create_connection(("127.0.0.1", 7880), timeout=2).close()  # livekit-server --dev läuft
    state = tempfile.mkdtemp(prefix="vh-acr-state-")
    s = Srv(state)
    human = Human()
    res: dict = {}
    ok = True
    try:
        s.start()
        # drain: join wartet, SIGTERM -> 503 JSON
        call0 = s.mcp("create_call", {"lang": "de"})
        out: dict = {}
        th = threading.Thread(target=lambda: out.update(r=s.mcp("join", {"invite_url": call0["operator_invite_url"], "name": "Claude"})))
        th.start()
        time.sleep(1.5)
        t0 = time.monotonic()
        s.stop()
        th.join(10)
        res["drain"] = {"answer": out.get("r"), "after_s": round(time.monotonic() - t0, 2)}
        ok &= "503: server restarting: call join again in 2 s" in str(out.get("r"))
        s.start()
        # restart: create -> restart -> open + human without track -> restart -> join
        call = s.mcp("create_call", {"lang": "de"})
        res["share_text_has_link"] = call["human_url"] in call["share_text"]
        s.restart()
        inv = urllib.parse.parse_qs(urllib.parse.urlparse(call["human_url"]).query)["invite"][0]
        q = urllib.parse.urlencode({"room": call["room"], "identity": "gast-e2eac", "invite": inv})
        tok = json.loads(urllib.request.urlopen(urllib.request.Request(
            f"{s.base}/api/token?{q}", headers={"X-Anon-Id": "anon-e2e-restart-0123"}), timeout=15).read())
        human.run(human.join(tok.get("url") or "ws://127.0.0.1:7880", tok["token"]))
        res["human_tracks"] = len(human.room.local_participant.track_publications)
        s.restart()
        j = s.mcp("join", {"invite_url": call["operator_invite_url"], "name": "Claude"})
        res["restart_join"] = {k: j.get(k) for k in ("room", "peers")} if "session" in j else j
        ok &= "session" in j and j["room"] == call["room"] and res["human_tracks"] == 0
        if "session" in j:
            s.mcp("leave", {"session": j["session"]})
        # left: Mensch geht -> join wartet, 409
        human.run(human.leave())
        time.sleep(1.0)
        j2 = s.mcp("join", {"invite_url": call["operator_invite_url"], "name": "Claude"})
        res["left_join"] = j2.get("_error", "unexpected session")[:90]
        ok &= "409: the person left the call" in res["left_join"]
    except Exception as e:  # noqa: BLE001
        res["FAIL"] = repr(e)[:300]
        ok = False
    finally:
        s.stop()
    print(json.dumps(res, ensure_ascii=False, indent=1))
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
