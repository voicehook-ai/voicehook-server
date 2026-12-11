"""Beim Start von voicehook-http: Bridge-Sessions aus bridge_store zurück in ihre Räume.

Jede gespeicherte, nicht beendete Session wird sofort wieder unter ihrem Token-Hash
registriert (Anfragen mit dem alten Token warten kurz, statt 404 zu bekommen) und
verbindet sich im Hintergrund neu, unter derselben Identität, mit Name/Modell/Stimme vom Join
(server.operator_attrs, wie beim Join).
Kein Dispatch, kein CreateRoom (server.bridge_restore_token). Beendeter Raum (410) oder
Raum ohne Menschen und ohne Delta/gelöscht (409) -> Session endet, `next` liefert {"type":"ended"}.
Mit der Session kommt ihr Call-Zustand zurück (callstate.py, Vorfall 19.10.): Helfer-Inboxen,
Fragen-Notizen, Relay-Kennungen und noch nicht abgeholte decision/helper_decision in `next`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from fastapi import HTTPException

from . import bridge, bridge_store, callstate

logger = logging.getLogger("voicehook.bridge")

_TASKS: set[asyncio.Task] = set()


def _mono(wall: float | None, now_wall: float, now_mono: float) -> float | None:
    return None if wall is None else now_mono + (wall - now_wall)


async def _reconnect(s: bridge.Session, row: dict) -> None:
    from . import server as srv  # noqa: PLC0415  (server importiert bridge_routes)

    try:
        try:
            tok = await asyncio.to_thread(
                srv.bridge_restore_token, row["room"], row["identity"], name=row["name"],
                model=row["model"], username=row["username"], voice=row.get("voice") or "",
                surface=row.get("surface") or "http")
        except HTTPException as e:
            reason = {410: "call_ended", 409: "no_human"}.get(e.status_code, "restore_failed")
            logger.warning("[bridge] restore room=%s identity=%s -> %s", s.room_name, s.identity, reason)
            await s.end(reason, disconnect=False)
            return
        lk_url = srv.os.environ.get("VOICEHOOK_BRIDGE_LIVEKIT_URL") or tok.url
        try:
            await asyncio.wait_for(s.room.connect(lk_url, tok.token, bridge.ROOM_OPTIONS()),
                                   timeout=bridge.CONNECT_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001
            logger.warning("[bridge] restore connect room=%s: %s", s.room_name, type(e).__name__)
            await s.end("restore_failed", disconnect=False)
            with contextlib.suppress(Exception):
                await s.room.disconnect()
            return
        if s.humans_present() == 0:  # Mensch gerade weg: seine Rückkehr kommt als human_rejoined
            s.presence["left"] = True
        s.touch()
        s.guard_task = asyncio.create_task(bridge.guard(s))
        logger.info("[bridge] restored room=%s identity=%s", s.room_name, s.identity)
    except Exception as e:  # noqa: BLE001
        logger.warning("[bridge] restore room=%s failed: %s", s.room_name, type(e).__name__)
        await s.end("restore_failed", disconnect=False)
    finally:
        if s.ready is not None:
            s.ready.set()


async def restore_all() -> list[bridge.Session]:
    """Gespeicherte Sessions registrieren; aktive verbinden im Hintergrund neu."""
    rows = await asyncio.to_thread(bridge_store.load)
    now_wall, now_mono = time.time(), time.monotonic()
    out = []
    for row in rows:
        if row["token_hash"] in bridge.REGISTRY.sessions:
            continue
        s = bridge.Session(token_hash=row["token_hash"], room_name=row["room"], identity=row["identity"],
                           ip=row["ip"], room=bridge.ROOM_FACTORY(),
                           idle_timeout_s=float(row["idle_timeout_s"]), max_s=None,
                           surface=row.get("surface") or "http")
        s.expires_at = _mono(row["expires_at"], now_wall, now_mono)
        s.max_s = (row["expires_at"] - row["created_at"]) if row["expires_at"] else None
        s.seq = s.seq_reserved = int(row["seq"] or 0)
        s.label = row.get("name") or ""
        s.activity_own = True  # Stand vor dem Neustart unbekannt: keine Erinnerung, nur Veraltet-Logik
        s.first_check = False
        bridge.wire(s)
        from .bridge_routes import wire_context, wire_presence  # noqa: PLC0415
        wire_presence(s)
        wire_context(s)
        bridge.REGISTRY.add(s)
        out.append(s)
        if row["ended_at"] is not None:
            s.ended = True  # Grabstein: `next` -> ended, say -> 410, nie wiederbeleben
            s.ended_at = _mono(row["ended_at"], now_wall, now_mono)
            s.end_reason = row["end_reason"]
            await s.events.close()
            continue
        try:
            n = s.relay_restore(await asyncio.to_thread(callstate.load, row["room"], s.relay_part()))
        except Exception as e:  # noqa: BLE001  Zustand fehlt -> Session trotzdem zurück
            logger.warning("[bridge] restore state room=%s: %s", s.room_name, type(e).__name__)
            n = 0
        if n:
            logger.info("[bridge] restored state room=%s items=%d", s.room_name, n)
        s.ready = asyncio.Event()
        t = asyncio.create_task(_reconnect(s, row))
        _TASKS.add(t)
        t.add_done_callback(_TASKS.discard)
    if out:
        logger.info("[bridge] restoring %d session(s) after restart", len(out))
    return out
