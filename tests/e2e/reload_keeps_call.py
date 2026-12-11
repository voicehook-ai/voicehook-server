"""E2E gegen einen echten lokalen LiveKit-Server (nie Prod): Reload beendet den Call nicht.

Vorfall 06.10. (nova-fresh-drift-SUP6, 09:17:19 und 09:35:36 UTC): Seiten-Reload ->
"closing agent session due to participant disconnect" -> call_end
session_close:participant_disconnected. livekit-agents schließt die Session per Default
(close_on_disconnect=True), sobald der verknüpfte Mensch geht; die 120-s-Frist des
CallGuard kam nie zum Zug.

Sim-Worker = echte livekit-agents AgentSession + RoomIO (ohne STT/LLM/TTS, also ohne Kosten)
mit genau den Raum-Optionen und dem Relink aus apps/agent/worker.py (ROOM_OPTIONS_KW,
relink_room_io). Er sendet jede Sekunde auf Topic `sim.state` {closed, linked, audio_in}.
Der "Browser" ist ein echter LiveKit-Teilnehmer, der wie ein Reload trennt
(CLIENT_INITIATED) und neu beitritt:
  1. gast-a joint -> Session verknüpft mit gast-a
  2. Reload, gleiche Identität (vh-id:v1:<slug>) -> Session lebt, wieder an gast-a
  3. Reload, neue Identität gast-b -> Session lebt, Audio-Eingang an gast-b

  LIVEKIT_SERVER=/pfad/livekit-server .venv/bin/python tests/e2e/reload_keeps_call.py
  ... reload_keeps_call.py main   # Positivkontrolle: alte Optionen (close_on_disconnect=True) -> FAIL
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from livekit import api, rtc

REPO = Path(__file__).resolve().parents[2]
PORT = 7995
URL, KEY, SECRET = f"ws://127.0.0.1:{PORT}", "devkey", "secret"
ROOM = "etest-reload-keep-9WKJ"
MODE = sys.argv[1] if len(sys.argv) > 1 else "branch"

SIM = '''
import asyncio, json, os, sys
from livekit.agents import Agent, AgentServer, AgentSession, JobContext, WorkerOptions, cli, room_io
from agent import worker

MAIN = os.environ["SIM_MODE"] == "main"

async def entrypoint(ctx: JobContext):
    await ctx.connect()
    session = AgentSession()
    closed = {"v": None}
    session.on("close", lambda ev: closed.__setitem__("v", str(getattr(ev, "reason", ev))))
    kw = {"close_on_disconnect": True, "delete_room_on_close": False} if MAIN else worker.ROOM_OPTIONS_KW
    await session.start(agent=Agent(instructions="sim"), room=ctx.room, room_options=room_io.RoomOptions(**kw))
    if not MAIN:
        ctx.room.on("participant_connected", lambda p: worker.relink_room_io(session, ctx.room, p))
    while True:
        rio = session._room_io
        lp = rio.linked_participant if rio else None
        ai = rio._audio_input._participant_identity if rio and rio._audio_input else None
        st = {"closed": closed["v"], "linked": lp.identity if lp else None, "audio_in": ai}
        try:
            await ctx.room.local_participant.publish_data(json.dumps(st), topic="sim.state")
        except Exception:
            pass
        await asyncio.sleep(0.5)

if __name__ == "__main__":
    cli.run_app(AgentServer.from_server_options(WorkerOptions(entrypoint_fnc=entrypoint, agent_name="sim")))
'''


def _tok(identity: str) -> str:
    return (api.AccessToken(KEY, SECRET).with_identity(identity)
            .with_grants(api.VideoGrants(room_join=True, room=ROOM)).to_jwt())


class Human:
    """Browser-Ersatz: echter Teilnehmer, Mikro-Track, liest sim.state."""

    def __init__(self) -> None:
        self.state: dict = {}
        self.room: rtc.Room | None = None

    async def join(self, identity: str) -> None:
        r = rtc.Room()

        def on_data(pkt: rtc.DataPacket) -> None:
            if pkt.topic == "sim.state":
                self.state = {**json.loads(pkt.data), "t": time.time()}
        r.on("data_received", on_data)
        await r.connect(URL, _tok(identity))
        src = rtc.AudioSource(48000, 1)
        await r.local_participant.publish_track(rtc.LocalAudioTrack.create_audio_track("mic", src),
                                                rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
        self.room = r

    async def reload(self) -> None:  # Tab-Reload: Client trennt (CLIENT_INITIATED)
        if self.room:
            await self.room.disconnect()
        self.room = None
        self.state = {}  # nur Zustand nach dem Wiederbeitritt zählt
        await asyncio.sleep(1.5)

    async def wait(self, pred, timeout: float = 15) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            if self.state and time.time() - self.state["t"] < 2 and pred(self.state):
                return {**self.state, "ok": True}
            await asyncio.sleep(0.2)
        return {**self.state, "ok": False, "fresh": bool(self.state) and time.time() - self.state.get("t", 0) < 2}


async def scenario() -> dict:
    async with api.LiveKitAPI(URL.replace("ws", "http"), KEY, SECRET) as lk:
        await lk.room.create_room(api.CreateRoomRequest(name=ROOM, empty_timeout=300))
        await lk.agent_dispatch.create_dispatch(api.CreateAgentDispatchRequest(agent_name="sim", room=ROOM))
    h = Human()
    ev: dict = {}
    await h.join("gast-a")
    ev["1_join"] = await h.wait(lambda s: s["linked"] == "gast-a" and not s["closed"], 40)
    await h.reload()
    await h.join("gast-a")
    ev["2_reload_same_identity"] = await h.wait(lambda s: s["linked"] == "gast-a" and s["audio_in"] == "gast-a"
                                                and not s["closed"])
    await h.reload()
    await h.join("gast-b")
    ev["3_reload_new_identity"] = await h.wait(lambda s: s["linked"] == "gast-b" and s["audio_in"] == "gast-b"
                                               and not s["closed"])
    if h.room:
        await h.room.disconnect()
    return ev


def main() -> int:
    out = Path(tempfile.mkdtemp(prefix="vh-reload-"))
    (out / "sim_worker.py").write_text(SIM)
    lk = subprocess.Popen([os.environ.get("LIVEKIT_SERVER", "livekit-server"), "--dev", "--bind", "127.0.0.1",
                           "--port", str(PORT)], stdout=open(out / "lk.log", "w"), stderr=subprocess.STDOUT)  # noqa: SIM115
    env = {**os.environ, "PYTHONPATH": str(REPO / "apps"), "LIVEKIT_URL": URL, "LIVEKIT_API_KEY": KEY,
           "LIVEKIT_API_SECRET": SECRET, "SIM_MODE": MODE}
    wk = None
    try:
        time.sleep(2)
        wk = subprocess.Popen([sys.executable, str(out / "sim_worker.py"), "dev"], env=env, cwd=out,
                              stdout=open(out / "worker.log", "w"), stderr=subprocess.STDOUT)  # noqa: SIM115
        time.sleep(6)
        ev = asyncio.run(scenario())
        ok = all(v["ok"] for v in ev.values())
        print(json.dumps({"mode": MODE, "PASS": ok, "steps": ev, "logs": str(out)}, indent=1))
        return 0 if ok else 1
    finally:
        if wk:
            wk.terminate()
            try:
                wk.wait(timeout=20)
            except subprocess.TimeoutExpired:
                wk.kill()
        lk.terminate()


if __name__ == "__main__":
    sys.exit(main())
