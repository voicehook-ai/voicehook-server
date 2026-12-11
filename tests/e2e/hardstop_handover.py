"""Deploy-Hard-Stop gegen einen echten lokalen LiveKit-Server (nie Prod). Vorfall 19.10.2026
cobalt-bold-drift-5Z7D: nach dem SIGKILL der draining Farbe kam nie ein neuer Delta.

Echt: livekit-server (gleiche Version wie die Box), zwei Worker-Prozesse `voice-ai` (Sim-
Entrypoint mit dem echten Doppel-Schutz worker.other_voice_agent + handover.takeover_from_metadata),
ein rtc-"Mensch", Drain per SIGTERM (procctl, wie KillMode=mixed), Hard Stop per SIGKILL an die
ganze Prozessgruppe (wie systemctl kill), agent.handover before/after und der echte
Redispatcher + server._dispatch_now gegen twirp. Gefakt: nur die AgentSession (kein STT/LLM/TTS).

  LIVEKIT_SERVER=/pfad/livekit-server .venv/bin/python tests/e2e/hardstop_handover.py

Szenarien:
  root   Ursache: Job des toten Workers bleibt JS_RUNNING, Geist sitzt weiter im Raum;
         alter _dispatch_plan (ohne present) hätte nie neu dispatcht, neuer schon.
  mbb    make-before-break: neuer Delta sitzt VOR dem Kill im Raum (Lücke 0 s), bleibt
         trotz altem Delta (takeover), nach `after` genau ein Delta.
  after  nur Break (kein before): after entfernt den Geist und dispatcht, Delta < 20 s zurück.
  watch  nur der (reparierte) Redispatch-Wächter, ohne handover: Delta kommt zurück (Fallback).
Exit 0 = alle PASS.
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
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "apps"))
KEY, SECRET, PORT = "devkey", "secret_secret_secret_secret_secret", 7990  # eigener Port, nie 7880 (Box)
URL = f"ws://127.0.0.1:{PORT}"
os.environ.update({"LIVEKIT_API_KEY": KEY, "LIVEKIT_API_SECRET": SECRET, "LIVEKIT_URL": URL,
                   "VOICEHOOK_LK_TWIRP": f"http://127.0.0.1:{PORT}"})

from livekit import api, rtc  # noqa: E402

from agent import handover, redispatch  # noqa: E402
from agent import server as srv  # noqa: E402

SIM = '''
import asyncio, os, sys, time
sys.path.insert(0, os.environ["VH_APPS"])
from livekit.agents import AgentServer, JobContext, WorkerOptions, cli
from agent import procctl
from agent.handover import takeover_from_metadata
from agent.worker import other_voice_agent

def log(msg):
    with open(os.environ["SIM_OUT"], "a") as f:
        f.write(f"{time.time():.2f} {os.environ['COLOR']} {msg}\\n")

async def entrypoint(ctx: JobContext):
    await ctx.connect()
    tk = takeover_from_metadata(ctx.job.metadata)
    other = other_voice_agent(ctx.room, tk)
    log(f"joined {ctx.room.name} {ctx.room.local_participant.identity} takeover={tk or '-'} other={other or '-'}")
    if other:
        log("duplicate -> leave")
        ctx.shutdown(reason="duplicate_voice_agent")
        return
    while True:
        await asyncio.sleep(1)

if __name__ == "__main__":
    opts = {**procctl.worker_option_kwargs(), "load_fnc": lambda *a: 0.0}  # CI-/Rechnerlast egal
    s = AgentServer.from_server_options(WorkerOptions(entrypoint_fnc=entrypoint, agent_name="voice-ai", **opts))
    cli.run_app(s)
'''


class Box:
    def __init__(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="vh-hardstop-"))
        (self.tmp / "simworker.py").write_text(SIM)
        self.procs: list[subprocess.Popen] = []

    def worker(self, color: str) -> subprocess.Popen:
        env = {**os.environ, "VH_APPS": str(REPO / "apps"), "COLOR": color, "SIM_OUT": str(self.tmp / "sim.log"),
               "VH_DRAIN_TIMEOUT": "600", "PYTHONPATH": f"{self.tmp}:{REPO / 'apps'}"}
        p = subprocess.Popen([sys.executable, str(self.tmp / "simworker.py"), "start"], env=env, cwd=self.tmp,
                             stdout=open(self.tmp / f"{color}.stdout", "w"), stderr=subprocess.STDOUT,  # noqa: SIM115
                             start_new_session=True)                     # eigene Prozessgruppe = Unit-cgroup
        self.procs.append(p)
        end = time.time() + 60
        while time.time() < end:
            if "registered worker" in (self.tmp / f"{color}.stdout").read_text():
                return p
            time.sleep(0.3)
        raise AssertionError(f"{color} did not register")

    @staticmethod
    def drain(p: subprocess.Popen) -> None:
        p.send_signal(signal.SIGTERM)                                  # KillMode=mixed: nur Hauptprozess

    @staticmethod
    def hard_stop(p: subprocess.Popen) -> float:
        os.killpg(p.pid, signal.SIGKILL)                                 # systemctl kill --signal=SIGKILL
        t = time.time()
        p.wait(timeout=10)
        return t


def agents(room: str) -> list[str]:
    return [p["identity"] for p in redispatch._lk_participants(room) if p.get("kind") in (4, "AGENT")]


def wait_until(pred, timeout: float, step: float = 0.25) -> float | None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if pred():
                return time.time()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(step)
    return None


def job_of(room: str) -> dict:
    for d in handover.LiveKit().dispatches(room):
        for j in (d.get("state") or {}).get("jobs") or []:
            if (j.get("state") or {}).get("status") == "JS_RUNNING":
                return {"dispatch": d, **(j.get("state") or {})}
    return {}


async def human(room: str) -> rtc.Room:
    tok = (api.AccessToken(KEY, SECRET).with_identity(f"gast-{room[-4:]}")
           .with_grants(api.VideoGrants(room_join=True, room=room)).to_jwt())
    r = rtc.Room()
    await r.connect(URL, tok)
    return r


async def new_call(room: str) -> tuple[rtc.Room, str]:
    async with api.LiveKitAPI(URL.replace("ws", "http"), KEY, SECRET) as lk:
        await lk.room.create_room(api.CreateRoomRequest(name=room, empty_timeout=600))
    h = await human(room)
    await asyncio.to_thread(srv._dispatch_now, room, "voice-ai")
    t = await asyncio.to_thread(wait_until, lambda: agents(room), 30)
    assert t, f"no Delta in {room}"
    return h, agents(room)[0]


async def run() -> dict:
    box, ev = Box(), {}
    lk_bin = os.environ.get("LIVEKIT_SERVER", "livekit-server")
    (box.tmp / "lk.yaml").write_text(  # eigene Ports: auf dem Rechner läuft evtl. schon ein LiveKit
        f"port: {PORT}\nbind_addresses: [127.0.0.1]\nrtc:\n  tcp_port: {PORT + 1}\n  udp_port: {PORT + 2}\n"
        f"  use_external_ip: false\nkeys:\n  {KEY}: {SECRET}\nlogging:\n  level: info\n")
    lk = subprocess.Popen([lk_bin, "--config", str(box.tmp / "lk.yaml")],
                          stdout=open(box.tmp / "lk.log", "w"), stderr=subprocess.STDOUT)  # noqa: SIM115
    ev["tmp"] = str(box.tmp)
    rooms: list[rtc.Room] = []
    try:
        await asyncio.sleep(2)
        # ---- root + after: Delta auf A, A drainen, B aktiv, A hart stoppen ----------------
        a = box.worker("A")
        h, old = await new_call("call-root")
        rooms.append(h)
        await asyncio.to_thread(wait_until, lambda: job_of("call-root"), 10)
        old_job = job_of("call-root")
        assert old_job, json.dumps(handover.LiveKit().dispatches("call-root"))[:1500]
        b = box.worker("B")
        await asyncio.sleep(21)                                      # Call läuft schon (Job > _JOB_JOIN_NS)
        box.drain(a)
        await asyncio.sleep(1)
        t_kill = box.hard_stop(a)
        await asyncio.sleep(4)
        st = job_of("call-root")
        present = {p["identity"] for p in redispatch._lk_participants("call-root")}
        now = time.time_ns()
        ds = handover.LiveKit().dispatches("call-root")
        ev["root"] = {"job_status_4s_after_kill": st.get("status"), "ghost_still_in_room_4s": old in present,
                      "old_plan_keeps (no dispatch)": srv._dispatch_plan(ds, "voice-ai", now)[0],
                      "new_plan_keeps_once_ghost_gone": srv._dispatch_plan(
                          ds, "voice-ai", now, present - {old})[0]}
        ev["root"]["PASS"] = (st.get("status") == "JS_RUNNING" and ev["root"]["old_plan_keeps (no dispatch)"]
                              and not ev["root"]["new_plan_keeps_once_ghost_gone"])
        tg = [handover.Target("call-root", old, "voice-ai", "", old_job["dispatch"]["id"])]
        await asyncio.to_thread(handover.after, handover.LiveKit(), tg, 20)
        t_back = await asyncio.to_thread(wait_until, lambda: [x for x in agents("call-root") if x != old], 25)
        ev["after"] = {"delta_back_s_after_kill": round(t_back - t_kill, 1) if t_back else None,
                       "ghost_removed": old not in agents("call-root"), "agents": agents("call-root")}
        ev["after"]["PASS"] = bool(t_back and t_back - t_kill <= 20 and ev["after"]["ghost_removed"])

        # ---- mbb: Delta auf B, B drainen, C aktiv, before -> Kill -> after ------------------
        h2, old2 = await new_call("call-mbb")   # A ist tot, B aktiv: B nimmt
        rooms.append(h2)
        await asyncio.to_thread(wait_until, lambda: job_of("call-mbb"), 10)
        old2_job = job_of("call-mbb")
        c = box.worker("C")
        box.drain(b)
        await asyncio.sleep(1)
        tgs = await asyncio.to_thread(handover.find_targets, handover.LiveKit(), {old2_job["worker_id"]}, set())
        await asyncio.to_thread(handover.before, handover.LiveKit(), tgs, 15)
        both = agents("call-mbb")
        t_kill2 = box.hard_stop(b)
        await asyncio.to_thread(handover.after, handover.LiveKit(), tgs, 15)
        t_after2 = time.time()
        await asyncio.sleep(6)                                       # neuer bleibt (kein Doppel-Abgang)
        final = agents("call-mbb")
        sim = (box.tmp / "sim.log").read_text()
        ev["mbb"] = {"targets": sorted(f"{t.room}:{t.identity}" for t in tgs), "agents_before_kill": both,
                     "agents_6s_after": final, "gap_s": 0.0 if len(both) == 2 else None,
                     "kill_to_ghost_removed_s": round(t_after2 - t_kill2, 1),
                     "duplicate_leaves": sim.count("duplicate -> leave")}
        ev["mbb"]["PASS"] = (f"call-mbb:{old2}" in ev["mbb"]["targets"] and len(both) == 2 and old2 in both
                             and len(final) == 1 and final[0] != old2 and ev["mbb"]["duplicate_leaves"] == 0)

        # ---- watch: nur der reparierte Wächter (Fallback), Delta auf C, C drainen, D aktiv ---
        h3, old3 = await new_call("call-watch")
        rooms.append(h3)
        box.worker("D")
        box.drain(c)
        await asyncio.sleep(1)
        rd = redispatch.Redispatcher(list_rooms=lambda: ["call-watch"], list_participants=redispatch._lk_participants,
                                     dispatch=srv._dispatch_now, mode_of=lambda r: "normal")
        stop = threading.Event()

        def loop() -> None:
            while not stop.is_set():
                rd.scan()
                stop.wait(redispatch.REDISPATCH_INTERVAL_S)
        th = threading.Thread(target=loop, daemon=True)
        th.start()
        t_kill3 = box.hard_stop(c)
        t3 = await asyncio.to_thread(wait_until, lambda: [x for x in agents("call-watch") if x != old3], 60)
        stop.set()
        ev["watch"] = {"delta_back_s_after_kill": round(t3 - t_kill3, 1) if t3 else None}
        ev["watch"]["PASS"] = bool(t3)  # vorher: nie. Ohne handover after (Geist ~20 s) > 20 s: Fallback
        ev["sim_log"] = (box.tmp / "sim.log").read_text().splitlines()
        ev["PASS"] = all(ev[k]["PASS"] for k in ("root", "after", "mbb", "watch"))
        return ev
    finally:
        for r in rooms:
            await r.disconnect()
        for p in box.procs:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
        lk.terminate()


def main() -> int:
    ev = asyncio.run(run())
    print(json.dumps(ev, indent=2))
    return 0 if ev.get("PASS") else 1


if __name__ == "__main__":
    sys.exit(main())
