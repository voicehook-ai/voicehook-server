"""Bridge überlebt den Neustart von voicehook-http + höchstens EIN Delta pro Raum.

Echter lokaler livekit-server, echter HTTP-Dienst (`python -m agent http`), echte
Worker-Prozesse. Nie Prod. Drei Teile:

  A  Bridge-Join, say/next, SIGTERM an voicehook-http (wartender `next` muss sofort
     zurückkommen), Neustart, `next` mit dem ALTEN Token -> 200, Bridge wieder im Raum
     mit gleicher Identität, say kommt beim Menschen an (seq steigt weiter).
  B  Vorfall 06.10. cobalt-lumen-brisk-49JW: Live-Raum, Delta (Sim, voice-ai-live, "blue")
     im Raum, Worker voice-ai ("green", Sim) registriert. HTTP-Neustart, dann Bridge-Join
     wie Claude nach dem 404. Erwartet: genau EIN Agent im Raum.
  C  Zweite Verteidigungslinie: echter Worker (agent.worker, voice-ai) bekommt per
     CreateDispatch einen Raum, in dem schon ein Delta sitzt -> der neuere geht still.

  LIVEKIT_SERVER=/pfad/livekit-server VH_TREE=<repo> python tests/e2e/bridge_restart.py
  (VH_TREE = zu prüfender Stand, z. B. ein main-Worktree als Positivkontrolle)
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from livekit import api, rtc

TREE = Path(os.environ.get("VH_TREE", Path(__file__).resolve().parents[2])).resolve()
HOST, PORT, HTTP_PORT = "127.0.0.2", 17990, 17491
URL, KEY, SECRET = f"ws://{HOST}:{PORT}", "e2ekey", "e2e-secret-0123456789abcdef0123456789abcdef"
BASE = f"http://127.0.0.1:{HTTP_PORT}"
OUT = Path(tempfile.mkdtemp(prefix="vh-bridge-e2e-"))
STATE = OUT / "state"
PYPATH = os.pathsep.join([str(TREE / "apps"), str(OUT)] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p])

SIM = '''
import asyncio
from livekit.agents import JobContext
async def entrypoint(ctx: JobContext):
    await ctx.connect()
    await asyncio.sleep(600)
'''
SIM_MAIN = '''
import os, sys
from livekit.agents import AgentServer, WorkerOptions, cli
from vhsim import entrypoint
if __name__ == "__main__":
    s = AgentServer.from_server_options(WorkerOptions(entrypoint_fnc=entrypoint,
        agent_name=os.environ["SIM_AGENT"], port=0, load_threshold=0.99, load_fnc=lambda *a: 0.0))
    cli.run_app(s)
'''


def env(**kw) -> dict:
    return {**os.environ, "PYTHONPATH": PYPATH, "LIVEKIT_URL": URL, "LIVEKIT_API_KEY": KEY,
            "LIVEKIT_API_SECRET": SECRET, "VOICEHOOK_STATE_DIR": str(STATE), "VOICEHOOK_HTTP_PORT": str(HTTP_PORT),
            "VOICEHOOK_REDISPATCH": "0", "VH_REQUIRE_OPERATOR_INVITE": "0", "INVITE_SECRET": "e2e-invite",
            "VH_WORKER_LOAD_THRESHOLD": "0.99", "DEEPGRAM_API_KEY": "fake", "GOOGLE_API_KEY": "fake", **kw}


def log(name: str):
    return open(OUT / f"{name}.log", "a")  # noqa: SIM115


def start_http() -> subprocess.Popen:
    p = subprocess.Popen([sys.executable, "-m", "agent", "http"], cwd=TREE, env=env(),
                         stdout=log("http"), stderr=subprocess.STDOUT)
    end = time.time() + 20
    while time.time() < end:
        try:
            urllib.request.urlopen(BASE + "/healthz", timeout=1).read()
            return p
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("http did not start")


def http(method: str, path: str, body: dict | None = None, tok: str | None = None,
         timeout: float = 70) -> tuple[int, dict]:
    h = {"content-type": "application/json"}
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    req = urllib.request.Request(BASE + path, method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
    except OSError as e:
        return 0, {"error": type(e).__name__}


def restart_http(p: subprocess.Popen) -> tuple[subprocess.Popen, float]:
    t0 = time.time()
    p.send_signal(signal.SIGTERM)  # = systemctl restart (KillSignal=SIGTERM)
    p.wait(timeout=20)
    p2 = start_http()
    return p2, round(time.time() - t0, 2)


def register_room(room: str, mode: str) -> None:
    code = (f"from agent import freetier; freetier.register_room({room!r}, {mode!r}, [], exempt=True)")
    subprocess.run([sys.executable, "-c", code], env=env(), check=True, cwd=TREE)


async def lk_create(room: str) -> None:
    async with api.LiveKitAPI(URL.replace("ws", "http"), KEY, SECRET) as lk:
        await lk.room.create_room(api.CreateRoomRequest(name=room, empty_timeout=600))


async def lk_dispatch(room: str, agent: str) -> None:
    async with api.LiveKitAPI(URL.replace("ws", "http"), KEY, SECRET) as lk:
        await lk.agent_dispatch.create_dispatch(api.CreateAgentDispatchRequest(agent_name=agent, room=room))


async def lk_sid(room: str, identity: str) -> str | None:
    async with api.LiveKitAPI(URL.replace("ws", "http"), KEY, SECRET) as lk:
        r = await lk.room.list_participants(api.ListParticipantsRequest(room=room))
        return next((p.sid for p in r.participants if p.identity == identity), None)


async def lk_parts(room: str) -> list[tuple[str, int]]:
    async with api.LiveKitAPI(URL.replace("ws", "http"), KEY, SECRET) as lk:
        r = await lk.room.list_participants(api.ListParticipantsRequest(room=room))
        return [(p.identity, int(p.kind)) for p in r.participants]


def agents(parts: list[tuple[str, int]]) -> list[str]:
    return sorted(i for i, k in parts if k == 4)  # ParticipantInfo.Kind.AGENT


class Human:
    """Ein Mensch im Raum (Browser-Ersatz), sammelt operator.say."""

    def __init__(self, room: str) -> None:
        self.room_name, self.says, self.room = room, [], None

    async def join(self) -> None:
        self.room = rtc.Room()
        tok = (api.AccessToken(KEY, SECRET).with_identity("host-user").with_name("Host")
               .with_grants(api.VideoGrants(room_join=True, room=self.room_name)).to_jwt())

        @self.room.on("data_received")
        def _d(pkt):  # noqa: ANN001
            if pkt.topic == "operator.say":
                self.says.append((pkt.participant.identity if pkt.participant else None,
                                  json.loads(bytes(pkt.data).decode())))
        await self.room.connect(URL, tok)


def lk_count(room: str) -> list[str]:
    return agents(asyncio.run(lk_parts(room)))


def wait_for(pred, timeout: float = 20.0, step: float = 0.3):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(step)
    return pred()


def registered(name: str) -> bool:
    f = OUT / f"{name}.log"
    return f.exists() and "registered worker" in f.read_text(errors="replace")


def start_sim(agent: str, name: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(OUT / "vhsim_main.py"), "start"], cwd=OUT,
                            env=env(SIM_AGENT=agent), stdout=log(name), stderr=subprocess.STDOUT)


def start_real_worker(name: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-m", "agent", "start"], cwd=TREE,
                            env=env(VOICEHOOK_HTTP_DISABLED="1", VOICEHOOK_AGENT_NAME="voice-ai",
                                    VOICEHOOK_STT_GATE="0"),
                            stdout=log(name), stderr=subprocess.STDOUT)


def main() -> int:
    (OUT / "vhsim.py").write_text(SIM)
    (OUT / "vhsim_main.py").write_text(SIM_MAIN)
    cfg = OUT / "lk.yaml"
    cfg.write_text(f"port: {PORT}\nbind_addresses: [\"{HOST}\"]\nrtc:\n  tcp_port: {PORT + 1}\n"
                   f"  port_range_start: 51200\n  port_range_end: 51300\n  use_external_ip: false\n"
                   f"  node_ip: {HOST}\nkeys:\n  {KEY}: {SECRET}\nroom:\n  auto_create: false\n")
    lk = subprocess.Popen([os.environ.get("LIVEKIT_SERVER", "livekit-server"), "--config", str(cfg)],
                          stdout=log("lk"), stderr=subprocess.STDOUT)
    procs: list[subprocess.Popen] = []
    res: dict = {"tree": str(TREE), "tmp": str(OUT)}
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()

    def run(coro):
        return asyncio.run_coroutine_threadsafe(coro, loop).result(30)

    try:
        time.sleep(1.5)
        httpp = start_http()
        procs.append(httpp)

        # ---------------- A: Bridge überlebt den Neustart ----------------
        room_a = "e2e-bridge-a"
        run(lk_create(room_a))
        register_room(room_a, "normal")
        human = Human(room_a)
        run(human.join())
        st, j = http("POST", "/api/bridge/join", {"room": room_a, "name": "Claude", "model": "e2e"})
        tok, ident = j.get("session"), j.get("identity")
        st_say1, say1 = http("POST", "/api/bridge/say", {"text": "vor dem Neustart"}, tok)
        st_next0, _ = http("GET", "/api/bridge/next?timeout=1", tok=tok)
        sid0 = run(lk_sid(room_a, ident))
        pending: dict = {}
        t = threading.Thread(target=lambda: pending.update(
            r=http("GET", "/api/bridge/next?timeout=50", tok=tok), t=time.time()))
        t.start()
        time.sleep(1.0)
        t_term = time.time()
        httpp, restart_s = restart_http(httpp)
        procs.append(httpp)
        t.join(60)
        st_next, nxt = http("GET", "/api/bridge/next?timeout=1", tok=tok)
        # neu verbunden = gleiche Identität, NEUE Teilnehmer-SID (die alte ist ein Geist
        # bis LiveKit den toten Prozess abräumt)
        back = wait_for(lambda: (sid := run(lk_sid(room_a, ident))) is not None and sid != sid0, 25)
        st_say2, say2 = http("POST", "/api/bridge/say", {"text": "nach dem Neustart"}, tok)
        wait_for(lambda: len(human.says) >= 2, 5)
        res["A"] = {
            "join": st, "identity": ident, "say1": [st_say1, say1.get("seq")], "next_before": st_next0,
            "pending_next_on_sigterm": {"status": pending.get("r", (None, {}))[0],
                                        "body": pending.get("r", (None, {}))[1],
                                        "returned_after_s": round(pending.get("t", 0) - t_term, 2)},
            "http_restart_s": restart_s,
            "next_with_old_token": [st_next, nxt.get("type") or nxt.get("detail")],
            "bridge_back_in_room_same_identity": bool(back),
            "say2": [st_say2, say2.get("seq") or say2.get("detail")],
            "human_got_says": [(i, d.get("text"), d.get("_seq")) for i, d in human.says],
        }
        run(human.room.disconnect())

        # ---------------- B: Doppel-Dispatch nach HTTP-Neustart ----------------
        room_b = "e2e-cobalt-live"
        run(lk_create(room_b))
        register_room(room_b, "live")
        blue = start_sim("voice-ai-live", "sim-live-blue")
        green = start_sim("voice-ai", "sim-green")
        procs += [blue, green]
        assert wait_for(lambda: registered("sim-live-blue") and registered("sim-green"), 40), "sims not registered"
        human_b = Human(room_b)
        run(human_b.join())
        run(lk_dispatch(room_b, "voice-ai-live"))  # wie live-room: Delta auf live-blue
        before = wait_for(lambda: lk_count(room_b), 20)
        httpp, restart_b = restart_http(httpp)  # Deploy: voicehook-http neu
        procs.append(httpp)
        stj, jb = http("POST", "/api/bridge/join", {"room": room_b, "name": "Claude", "model": "e2e",
                                                    "identity": "claude-bridge-7cb6"})
        time.sleep(8)
        after = lk_count(room_b)
        res["B"] = {"agents_before": before, "http_restart_s": restart_b, "bridge_join": stj,
                    "agents_8s_after_bridge_join": after, "exactly_one_agent": len(after) == 1}
        http("POST", "/api/bridge/leave", {}, jb.get("session"))
        run(human_b.room.disconnect())
        green.send_signal(signal.SIGTERM)

        # ---------------- C: Worker verlässt Raum mit vorhandenem Delta ----------------
        room_c = "e2e-dup-worker"
        run(lk_create(room_c))
        register_room(room_c, "normal")
        real = start_real_worker("real-worker")
        procs.append(real)
        human_c = Human(room_c)
        run(human_c.join())
        run(lk_dispatch(room_c, "voice-ai-live"))   # Delta sitzt schon (Sim)
        first = wait_for(lambda: lk_count(room_c), 20)
        assert wait_for(lambda: registered("real-worker"), 60), "real worker not registered"
        run(lk_dispatch(room_c, "voice-ai"))        # Race, der am Server vorbeirutscht
        peak = wait_for(lambda: len(lk_count(room_c)) > 1 and lk_count(room_c), 15) or lk_count(room_c)
        time.sleep(12)
        final = lk_count(room_c)
        wlog = (OUT / "real-worker.log").read_text(errors="replace")
        res["C"] = {"agents_first": first, "agents_peak": peak, "agents_12s_later": final,
                    "worker_log_duplicate": [ln.strip()[-160:] for ln in wlog.splitlines() if "[duplicate]" in ln][:2],
                    "call_end_logged": "call_end" in wlog, "exactly_one_agent": len(final) == 1}
        run(human_c.room.disconnect())

        a = res["A"]
        res["PASS"] = bool(
            a["next_with_old_token"] == [200, "timeout"] and a["bridge_back_in_room_same_identity"]
            and a["pending_next_on_sigterm"]["status"] == 200 and a["pending_next_on_sigterm"]["returned_after_s"] < 2
            and isinstance(a["say2"][1], int) and a["say2"][1] > a["say1"][1]
            and res["B"]["exactly_one_agent"] and res["C"]["exactly_one_agent"])
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res["PASS"] else 1
    finally:
        for p in procs:
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
        for p in procs:
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
        lk.terminate()


if __name__ == "__main__":
    sys.exit(main())
