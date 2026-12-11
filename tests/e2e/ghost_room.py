"""E2E Geister-Call (Vorfall 04.10.2026, drift-quartz-ember-3DL3) gegen echten livekit-server.

Echt sind: livekit-server (Config wie auf der Box, nur auto_create je nach Stand), drei
echte rtc-Teilnehmer (Mensch host-*, Delta agent-*, Claude claude-* mit vh.role=agent),
der echte CallGuard aus `--repo` (worker.py des jeweiligen Stands), RoomService-API.
Gefakt ist nur die AgentSession (kein STT/LLM/TTS nötig, der Ablauf hängt nicht daran).

Ablauf wie in prod: Raum wird vom Server angelegt, alle drei sind drin, der Mensch fällt
raus, der Leerlauf-Deckel (hier 2 s) beendet den Call, der Mensch kommt mit seinem ALTEN
Token zurück (kein /api/token, wie iOS 12:31:53).

    LIVEKIT_SERVER=/pfad/livekit-server .venv/bin/python tests/e2e/ghost_room.py \\
        --repo <worktree> --auto-create {true,false} [--scenario ghost|janitor|reconnect]

Szenarien:
  ghost      wie oben (drift-quartz-ember-3DL3)
  janitor    kein Worker im Raum, nur Claude, kein Mensch: der Janitor im HTTP-Dienst
             (redispatch.Redispatcher, echte twirp-Aufrufe) löscht den Raum nach der Frist
             (hier 3 s). Exit 1 = Claude sitzt danach weiter allein im Raum.
  reconnect  Mensch 2 s weg (Frist 5 s), kommt mit altem Token zurück (flux-solid-clear-R6NN,
             skaliert): Call und Raum bleiben, Delta bleibt. Exit 1 = Call beendet.

Exit 0 = kein Geister-Call; Exit 1 = Geister-Call (Mensch allein mit Claude ohne Delta).
Positivkontrolle: alter Stand (origin/integ/r8) + auto_create true -> Exit 1.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

KEY, SECRET = "devkey", "secret_secret_secret_secret_secret"
URL, HTTP = "ws://127.0.0.1:7880", "http://127.0.0.1:7880"
ROOM = "drift-quartz-ember-e2e"


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def start_lk(auto_create: bool) -> subprocess.Popen:
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as cfg:
        cfg.write(f"port: 7880\nrtc:\n  tcp_port: 7881\n  port_range_start: 50100\n  port_range_end: 50200\n"
                  f"  use_external_ip: false\nkeys:\n  {KEY}: {SECRET}\nroom:\n"
                  f"  auto_create: {'true' if auto_create else 'false'}\nlogging:\n  level: warn\n")
    lk = subprocess.Popen([os.environ.get("LIVEKIT_SERVER", "livekit-server"), "--config", cfg.name,
                           "--bind", "127.0.0.1", "--node-ip", "127.0.0.1"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return lk


def token(identity: str, attrs: dict | None = None) -> str:
    from livekit import api
    t = (api.AccessToken(KEY, SECRET).with_identity(identity)
         .with_grants(api.VideoGrants(room_join=True, room=ROOM)).with_ttl(__import__("datetime").timedelta(hours=1)))
    if attrs:
        t = t.with_attributes(attrs)
    return t.to_jwt()


async def connect(identity: str, tok: str):
    from livekit import rtc
    room = rtc.Room()
    reasons: list[str] = []
    room.on("disconnected", lambda r=None: reasons.append(str(r)))
    await asyncio.wait_for(room.connect(URL, tok), 10)
    room._vh_reasons = reasons  # noqa: SLF001
    log(f"{identity} verbunden")
    return room


async def room_names(lkapi) -> list[str]:
    from livekit import api
    return [r.name for r in (await lkapi.room.list_rooms(api.ListRoomsRequest())).rooms]


async def participants(lkapi, room: str) -> list[str]:
    from livekit import api
    try:
        return [p.identity for p in (await lkapi.room.list_participants(api.ListParticipantsRequest(room=room))).participants]
    except Exception:  # noqa: BLE001
        return []


async def run_janitor(args, lkapi, srv) -> int:
    from agent import redispatch
    if hasattr(srv, "_ensure_room"):
        srv._ensure_room(ROOM)
    else:
        from livekit import api
        await lkapi.room.create_room(api.CreateRoomRequest(name=ROOM))
    claude = await connect("claude-qwpnb35qwpde-69a7", token("claude-qwpnb35qwpde-69a7", {"vh.role": "agent"}))
    kw = dict(list_rooms=redispatch._lk_rooms, list_participants=redispatch._lk_participants,
              dispatch=lambda r, a: None, mode_of=lambda r: None)
    if "delete_room" in __import__("inspect").signature(redispatch.Redispatcher).parameters:
        kw.update(delete_room=redispatch._lk_delete, mark_ended=redispatch._mark_ended, no_human_s=3.0,
                  ended_of=redispatch.room_is_ended)
    rd = redispatch.Redispatcher(**kw)
    for _ in range(8):  # 8 Takte à 0,5 s (prod: alle 3 s)
        await asyncio.to_thread(rd.scan)
        await asyncio.sleep(0.5)
    await asyncio.sleep(1.0)
    rooms, peers = await room_names(lkapi), await participants(lkapi, ROOM)
    log(f"nach Janitor-Frist: rooms={rooms} teilnehmer={peers} claude-disconnect={claude._vh_reasons}")
    ghost = ROOM in rooms and any(p.startswith("claude-") for p in peers)
    with contextlib.suppress(Exception):
        await claude.disconnect()
    log("ERGEBNIS: " + ("GEISTER-RAUM (Claude allein, kein Mensch)" if ghost else "Raum ohne Mensch beendet"))
    return 1 if ghost else 0


async def run_reconnect(args, lkapi, srv) -> int:
    from livekit import api

    from agent import worker
    if hasattr(srv, "_ensure_room"):
        srv._ensure_room(ROOM)
    host_tok = token("host-4bgdnl")
    host = await connect("host-4bgdnl", host_tok)
    delta = await connect("agent-AJ_e2e", token("agent-AJ_e2e"))
    claude = await connect("claude-qwpnb35qwpde-3daf", token("claude-qwpnb35qwpde-3daf", {"vh.role": "agent"}))

    class Ctx:
        def __init__(self, room):
            self.room, self.job, self.shut = room, SimpleNamespace(id="AJ_e2e"), []

        def delete_room(self, name=None):
            return lkapi.room.delete_room(api.DeleteRoomRequest(room=name or ROOM))

        def shutdown(self, reason=""):
            self.shut.append(reason)

    class Sess:
        def on(self, ev, cb=None):
            return cb

        async def aclose(self):
            pass
    guard = worker.CallGuard(Ctx(delta), Sess(), max_seconds=600, idle_seconds=5.0)
    guard.start()
    await asyncio.sleep(1.0)
    await host.disconnect()
    log("host-4bgdnl Netz weg (2 s)")
    await asyncio.sleep(2.0)
    host = await connect("host-4bgdnl", host_tok)
    await asyncio.sleep(6.0)  # über die alte Frist hinaus
    peers = await participants(lkapi, ROOM)
    log(f"nach Rückkehr +6 s: ended={guard.ended} reason={guard.end_reason} teilnehmer={peers}")
    ok = not guard.ended and "agent-AJ_e2e" in peers and "host-4bgdnl" in peers
    await guard.end("e2e_cleanup", delete_room=True)
    for r in (host, delta, claude):
        with contextlib.suppress(Exception):
            await r.disconnect()
    log("ERGEBNIS: " + ("Call überlebt den Reconnect" if ok else "Call durch Reconnect beendet"))
    return 0 if ok else 1


async def run(args) -> int:
    sys.path.insert(0, os.path.join(args.repo, "apps"))
    state = tempfile.mkdtemp(prefix="vh-ghost-state-")
    os.environ.update(VOICEHOOK_STATE_DIR=state, LIVEKIT_URL=URL, LIVEKIT_API_KEY=KEY, LIVEKIT_API_SECRET=SECRET,
                      INVITE_SECRET="e2e-invite-secret", DEEPGRAM_API_KEY="x", GOOGLE_API_KEY="x")
    import inspect

    from livekit import api

    from agent import worker
    lkapi = api.LiveKitAPI(HTTP, KEY, SECRET)
    if args.scenario != "ghost":
        from agent import server as srv
        try:
            return await (run_janitor if args.scenario == "janitor" else run_reconnect)(args, lkapi, srv)
        finally:
            await lkapi.aclose()

    # 1) Server legt den Raum an (neuer Stand: server._ensure_room; alter: Join legte ihn an)
    from agent import server as srv
    if hasattr(srv, "_ensure_room"):
        srv._ensure_room(ROOM)
        log(f"server._ensure_room -> rooms={await room_names(lkapi)}")
    host_tok = token("host-ut46y7")
    host = await connect("host-ut46y7", host_tok)
    delta = await connect("agent-AJ_e2e", token("agent-AJ_e2e"))
    claude = await connect("claude-qwpnb35qwpde-69a7", token("claude-qwpnb35qwpde-69a7", {"vh.role": "agent"}))

    # 2) echter CallGuard im Delta-Teilnehmer
    class Ctx:
        def __init__(self, room):
            self.room, self.job, self.shut = room, SimpleNamespace(id="AJ_e2e"), []

        def delete_room(self, name=None):
            return lkapi.room.delete_room(api.DeleteRoomRequest(room=name or ROOM))

        def shutdown(self, reason=""):
            self.shut.append(reason)

    class Sess:
        def __init__(self):
            self.h = {}

        def on(self, ev, cb=None):
            self.h.setdefault(ev, []).append(cb)
            return cb

        async def aclose(self):
            pass

    kw = dict(max_seconds=600, idle_seconds=2.0)
    if "mark_ended" in inspect.signature(worker.CallGuard).parameters:
        from agent import freetier
        kw["mark_ended"] = freetier.mark_room_ended
    ctx = Ctx(delta)
    guard = worker.CallGuard(ctx, Sess(), **kw)
    guard.start()
    await asyncio.sleep(1.0)

    # 3) Mensch fällt raus (iOS 12:30:34), Leerlauf-Deckel schlägt zu
    await host.disconnect()
    log("host-ut46y7 raus")
    for _ in range(60):
        if guard.ended:
            break
        await asyncio.sleep(0.1)
    log(f"call_end reason={guard.end_reason}")
    await delta.disconnect()
    await asyncio.sleep(2.0)
    rooms = await room_names(lkapi)
    log(f"nach call_end: rooms={rooms} teilnehmer={await participants(lkapi, ROOM)} "
        f"claude-disconnect={getattr(claude, '_vh_reasons', [])}")

    # 4) Mensch kommt mit ALTEM Token zurück
    ghost = False
    try:
        back = await connect("host-ut46y7", host_tok)
        await asyncio.sleep(1.5)
        peers = await participants(lkapi, ROOM)
        others = [p for p in peers if p != "host-ut46y7"]
        no_delta = not any(p.startswith("agent-") for p in others)
        ghost = no_delta and any(p.startswith("claude-") for p in others)
        log(f"Rejoin mit altem Token OK: teilnehmer={peers} -> {'GEISTER-CALL' if ghost else 'kein Geist'}")
        if no_delta and not ghost:
            log("Mensch allein ohne Delta (Raum neu angelegt durch auto_create)")
            ghost = True
        await back.disconnect()
    except Exception as e:  # noqa: BLE001
        log(f"Rejoin mit altem Token abgelehnt: {type(e).__name__}: {str(e)[:120]}")

    # 5) neuer Stand: Token-Weg 410
    if hasattr(srv, "_ensure_room"):
        from fastapi.testclient import TestClient

        from agent.tokens import mint_invite
        r = TestClient(srv.app).post("/api/token", json={"room": ROOM, "identity": "host-ut46y7",
                                                          "invite": mint_invite(ROOM, 600)})
        log(f"POST /api/token nach call_end -> {r.status_code} {r.json().get('detail')}")
        ghost = ghost or r.status_code != 410
        log(f"rooms nach /api/token: {await room_names(lkapi)}")
    with contextlib.suppress(Exception):
        await claude.disconnect()
    await lkapi.aclose()
    log("ERGEBNIS: " + ("GEISTER-CALL (Mensch ohne Delta)" if ghost else "kein Geister-Call"))
    return 1 if ghost else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--auto-create", choices=["true", "false"], required=True)
    ap.add_argument("--scenario", choices=["ghost", "janitor", "reconnect"], default="ghost")
    args = ap.parse_args()
    lk = start_lk(args.auto_create == "true")
    try:
        time.sleep(2.0)
        log(f"livekit-server room.auto_create={args.auto_create}, repo={args.repo}")
        return asyncio.run(run(args))
    finally:
        lk.terminate()
        lk.wait(10)


if __name__ == "__main__":
    sys.exit(main())
