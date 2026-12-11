"""Verbundene Rechner und Hausmeister (Produktentscheidung 28.10.2026).

Der Hausmeister (früher Watcher) der voicehook-agent CLI ist in JEDEM Call des Konto-Inhabers
automatisch dabei, ohne dass ihn jemand pro Call startet: die CLI erkennt neue Calls des
Kontos selbst, bindet die laufenden lokalen Sessions an (Helfer-Credentials) und hält Board,
Activity und Kanban aktuell. Kein Kunde erzeugt je Schlüssel oder Tokens; die Rechte kommen
vom Konto-Inhaber über eine EINMALIGE Rechner-Verbindung (device_store.py, Device-Flow), die
er angemeldet mit einem Klick im Browser erlaubt.

Kopplung (öffentlich, Ratenlimit je IP):
  POST /api/device/start {name}          -> {device_code, user_code, verify_url, interval, expires_in}
  POST /api/device/poll  {device_code}   -> 428 pending | 200 {device_token, account_hint} einmal
                                            | 403 denied | 410 expired | 429 slow_down
Seite /device (web/device.html, angemeldet):
  GET  /api/device/pairing?code=         -> {name, status}
  POST /api/device/pairing {code, allow} -> {status: approved|denied}
Kontoseite "Verbundene Rechner" (angemeldet):
  GET /api/account/devices, DELETE /api/account/devices/{id}  (Trennen: Schlüssel sofort tot,
      laufende Hausmeister dieses Rechners verlassen ihre Calls, ihre Credentials -> 410)
Rechner (Bearer vhdv_..., sonst 401):
  GET  /api/device/calls?wait=0..25      -> {calls: [{room, started_at, owner_present}]}
  POST /api/device/calls/{room}/caretaker -> {url, token, expires_at}
  POST /api/device/calls/{room}/helpers {labels} -> {helpers: [{label, url, token, expires_at}]}

Hausmeister im Call: der Server hält je (Raum, Rechner) eine eigene Bridge-Session (wie
/api/bridge/join), deren Session-Token NIEMAND bekommt: sie spricht nie, fragt nie `next` ab
und ist nur Relay-Besitzer. Sie tritt mit der owner-delegierten Einladung "ow" bei, die der
Server hier selbst prägt, nachdem er Rechner-Konto == Raum-Konto (kanban_account.
account_for_room, Ersteller) geprüft hat; damit ist sie eigener Agent (agent_keys (d), signiertes
vh.owner_agent=1 + Konto-Tag) und ihre Relay-Credentials sind owner_agent (agent_keys.
session_owner, Kanban relay/tasks). Nie aus dem Request-Body, Gäste-Agenten nie.

Unsichtbarkeit: das signierte Attribut vh.caretaker=hidden blendet den Hausmeister auf der
Call-Seite (kein Chip, keine eigene Spalte, keine Beitrittszeile) und im Worker (keine Ansage,
keine Stimme, nie Lead) aus; er schreibt nur in die Helfer-Plätze der Labels, für die er postet
(sub "<Rechner>: <Label>"). Standard unsichtbar (Produktentscheidung 05.11.: "der soll doch nur kanban und graph
füllen", "der stört die logik"). Nur zum Testen: VOICEHOOK_CARETAKER_VISIBLE=1 setzt vh.caretaker=visible,
dann erscheint er wie ein normaler Agent "Hausmeister".

Logs nur Metadaten (Raum, Rechner-Kennung, Ergebnis), nie Schlüssel, Codes, Konto oder Inhalte.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import device_store as ds
from . import kanban_account as ka

log = logging.getLogger("agent.device")
router = APIRouter()

NO_STORE = {"Cache-Control": "no-store"}
START_LIMIT, START_WINDOW = 10, 600       # Kopplungen je IP
POLL_LIMIT, POLL_WINDOW = 300, 600        # Abfragen je IP (5 s Takt, mehrere Rechner hinter einer IP)
DEVICE_LIMIT, DEVICE_WINDOW = 600, 600    # Aufrufe je Rechner
PAIR_LIMIT, PAIR_WINDOW = 30, 600         # Code-Eingaben je Konto auf /device
CALLS_WAIT_MAX = 25.0
CALLS_TICK_S = 2.0
HELPERS_MAX = 20
CARETAKER_ATTR = "vh.caretaker"
CARETAKER_IDENT = "caretaker-"


def caretaker_visible() -> bool:
    """VOICEHOOK_CARETAKER_VISIBLE: Standard 0 (unsichtbar, Produktentscheidung 05.11.); nur 1/true/on/yes zeigt den
    Hausmeister als Agenten (Testzwecke)."""
    return os.environ.get("VOICEHOOK_CARETAKER_VISIBLE", "0").strip().lower() in ("1", "true", "on", "yes")


def caretaker_attrs() -> dict[str, str]:
    """Signierte Token-Attribute des Hausmeisters (server.operator_token_get)."""
    return {CARETAKER_ATTR: "visible" if caretaker_visible() else "hidden"}


def _rate(key: str, limit: int, window: float) -> None:
    from . import style_routes  # noqa: PLC0415

    if not style_routes._rate_ok(key, limit, window):
        raise HTTPException(status_code=429, detail="rate_limited")


def _ip(request: Request) -> str:
    from . import billing_routes  # noqa: PLC0415

    return billing_routes.client_ip(request)


def _public_base() -> str:
    return os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")


# ---- Kopplung ------------------------------------------------------------------------------ #
class StartRequest(BaseModel):
    name: str = Field(..., max_length=400)


class PollRequest(BaseModel):
    device_code: str = Field(..., max_length=200)


class PairRequest(BaseModel):
    code: str = Field(..., max_length=40)
    allow: bool


@router.post("/api/device/start")
def device_start(req: StartRequest, request: Request) -> JSONResponse:
    _rate("dev-start:" + _ip(request), START_LIMIT, START_WINDOW)
    try:
        name = ds.clean_name(req.name)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    out = ds.start(name)
    out["verify_url"] = f"{_public_base()}/device?code={out['user_code']}"
    return JSONResponse(out, headers=NO_STORE)


@router.post("/api/device/poll")
def device_poll(req: PollRequest, request: Request) -> JSONResponse:
    _rate("dev-poll:" + _ip(request), POLL_LIMIT, POLL_WINDOW)
    st, hit = ds.poll(req.device_code)
    if st == "approved" and hit:
        return JSONResponse({"device_token": hit["device_token"], "account_hint": ds.mask_account(hit["account"])},
                            headers=NO_STORE)
    code = {"pending": 428, "slow_down": 429, "denied": 403, "expired": 410, "unknown": 410}[st]
    return JSONResponse({"status": st}, status_code=code, headers=NO_STORE)


def _account(request: Request) -> str:
    from . import account_routes  # noqa: PLC0415

    return account_routes.require_account(request)


@router.get("/api/device/pairing")
def device_pairing_info(request: Request, code: str = "") -> JSONResponse:
    acc = _account(request)
    _rate("dev-pair:" + acc, PAIR_LIMIT, PAIR_WINDOW)
    info = ds.pairing_info(code)
    if info is None:   # 200 statt 404: Tippfehler im Code ist kein Fehler der Seite (Konsole bleibt sauber)
        return JSONResponse({"status": "unknown"}, headers=NO_STORE)
    return JSONResponse({"name": info["name"], "status": info["status"]}, headers=NO_STORE)


@router.post("/api/device/pairing")
def device_pairing_decide(req: PairRequest, request: Request) -> JSONResponse:
    acc = _account(request)
    _rate("dev-pair:" + acc, PAIR_LIMIT, PAIR_WINDOW)
    st = ds.decide(req.code, acc, req.allow)
    if st in ("approved", "denied"):
        return JSONResponse({"status": st}, headers=NO_STORE)
    code = {"unknown": 404, "expired": 410, "used": 409}[st]
    raise HTTPException(status_code=code, detail=st)


# ---- Kontoseite ----------------------------------------------------------------------------- #
@router.get("/api/account/devices")
def account_devices(request: Request) -> JSONResponse:
    acc = _account(request)
    return JSONResponse({"devices": ds.list_devices(acc)}, headers=NO_STORE)


@router.delete("/api/account/devices/{did}")
async def account_device_revoke(did: str, request: Request) -> JSONResponse:
    acc = _account(request)
    if not ds.revoke(acc, did):
        raise HTTPException(status_code=404, detail="unknown device")
    n = await end_caretakers(did, "device_revoked")
    log.info("device revoke id=%s caretakers=%d", did, n)
    return JSONResponse({"ok": True}, headers=NO_STORE)


# ---- Rechner-Zugang ------------------------------------------------------------------------- #
def device_auth(request: Request) -> dict:
    """{id, account, name} zum Bearer vhdv_...; fehlt, unbekannt oder getrennt -> 401."""
    from . import bridge_routes  # noqa: PLC0415

    tok = bridge_routes._bearer(request)
    if not tok:
        raise HTTPException(status_code=401, detail="missing Authorization: Bearer <device token>")
    dev = ds.lookup(tok)
    if dev is None:
        raise HTTPException(status_code=401, detail="unknown or revoked device")
    _rate("dev:" + dev["id"], DEVICE_LIMIT, DEVICE_WINDOW)
    return dev


def _participants(room: str) -> list[dict] | None:
    from . import server as srv  # noqa: PLC0415

    return srv._lk_participants(room)


def _room_ended(room: str) -> str | None:
    from . import freetier  # noqa: PLC0415

    try:
        return freetier.room_ended(room)
    except Exception as e:  # noqa: BLE001
        log.warning("device room_ended: %s", type(e).__name__)
        return None


def live_calls(account: str) -> list[dict]:
    """Laufende Calls des Kontos: vom Konto angelegt (Ersteller, nie der Zahler), nicht beendet
    und mit Teilnehmern im LiveKit-Raum. owner_present = ein Mensch mit signiertem vh.owner=1
    DIESES Kontos ist im Raum. Nicht lesbar -> nicht gelistet (nie geraten)."""
    from . import voiceauth  # noqa: PLC0415
    from .billing import db  # noqa: PLC0415

    try:
        rooms = db.active_room_starts(account)
    except Exception as e:  # noqa: BLE001
        log.warning("device calls: %s", type(e).__name__)
        return []
    out = []
    for room, started in rooms:
        if _room_ended(room) is not None:
            continue
        parts = _participants(room)
        if not parts:
            continue
        owner = False
        for p in parts:
            attrs = p.get("attributes") if isinstance(p.get("attributes"), dict) else {}
            if attrs.get("vh.role") != "agent" and voiceauth.is_owner_attr(attrs) and ka.acct_matches(attrs, account):
                owner = True
        out.append({"room": room, "started_at": started, "owner_present": owner})
    return out


# Rechner-ID -> Signatur der letzten /calls-Antwort (nur dieser Prozess, begrenzt)
_LAST_CALLS: dict[str, str] = {}
_LAST_CALLS_MAX = 10_000


def _calls_sig(calls: list[dict]) -> str:
    return "|".join(sorted(f"{c['room']}:{int(bool(c['owner_present']))}" for c in calls))


@router.get("/api/device/calls")
async def device_calls(request: Request, wait: float = 0.0) -> JSONResponse:
    """Long-Poll: antwortet sofort, wenn sich die Liste seit der letzten Antwort an DIESEN Rechner
    geändert hat, sonst erst bei einer Änderung oder nach `wait` Sekunden. Vorher antwortete er
    bei jedem laufenden Call sofort; die CLI fragte dann ohne Pause erneut (Bug 28.10.: ~400
    Abfragen je Minute, Rechner-Ratenlimit leer, jede Helfer-Anfrage 429, Ja holte niemanden)."""
    dev = device_auth(request)
    deadline = time.monotonic() + max(0.0, min(float(wait), CALLS_WAIT_MAX))
    while True:
        calls = await asyncio.to_thread(live_calls, dev["account"])
        sig = _calls_sig(calls)
        if sig != _LAST_CALLS.get(dev["id"], "") or time.monotonic() >= deadline \
                or await request.is_disconnected():
            if len(_LAST_CALLS) >= _LAST_CALLS_MAX and dev["id"] not in _LAST_CALLS:
                _LAST_CALLS.pop(next(iter(_LAST_CALLS)))
            _LAST_CALLS[dev["id"]] = sig
            return JSONResponse({"calls": calls}, headers=NO_STORE)
        await asyncio.sleep(min(CALLS_TICK_S, max(0.0, deadline - time.monotonic())))
        if not await asyncio.to_thread(ds.exists, dev["id"]):   # während des Wartens getrennt
            raise HTTPException(status_code=401, detail="unknown or revoked device")


def _room_for_device(room: str, dev: dict) -> None:
    """404 unbekannter Raum, 403 Raum eines anderen Kontos, 410 Call vorbei."""
    from . import bridge_routes  # noqa: PLC0415

    if not bridge_routes._ROOM_RE.match(room or ""):
        raise HTTPException(status_code=404, detail="unknown room")
    acc = ka.account_for_room(room)
    if not acc:
        raise HTTPException(status_code=404, detail="unknown room")
    if acc != dev["account"]:
        raise HTTPException(status_code=403, detail="not a call of this account")
    if _room_ended(room) is not None:
        raise HTTPException(status_code=410, detail="call has ended")


# (Raum, Rechner) -> Session-Token-Hash der Hausmeister-Session (nur dieser Prozess)
CARETAKERS: dict[tuple[str, str], str] = {}
_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}


def _caretaker_label(room: str) -> str:
    return "Session Watcher"   # in allen Sprachen englisch (Produktentscheidung 29.10.2026)


async def caretaker_session(room: str, dev: dict, ip: str) -> Any:
    """Laufende Hausmeister-Session des Rechners im Raum, sonst eine neue (Bridge-Session ohne
    ausgegebenes Session-Token). Fehler wie der Join (409 kein Mensch, 429, 502, 503)."""
    from . import bridge  # noqa: PLC0415
    from . import server as srv  # noqa: PLC0415
    from .tokens import mint_owner_invite  # noqa: PLC0415

    key = (room, dev["id"])
    lock = _LOCKS.setdefault(key, asyncio.Lock())
    async with lock:
        h = CARETAKERS.get(key)
        s = bridge.REGISTRY.sessions.get(h) if h else None
        if s is not None and not s.ended:
            return s
        CARETAKERS.pop(key, None)
        err = bridge.REGISTRY.room_join_error(room)
        if err:
            raise HTTPException(status_code=429, detail=err)
        err = bridge.REGISTRY.capacity_error(room, ip)
        if err:
            raise HTTPException(status_code=429, detail=err)
        label = _caretaker_label(room)
        identity = CARETAKER_IDENT + dev["id"][:8]
        # (d) owner-delegierte Einladung, hier vom Server geprägt: Konto des Rechners == Raum-Konto
        # ist oben geprüft (_room_for_device), nie aus dem Request.
        invite = mint_owner_invite(room, int(time.time()) + 3600)
        tok = await asyncio.to_thread(
            srv.operator_token_get, room=room, identity=identity, invite="1", ttl_seconds=3600,
            name=label, model="caretaker", op_invite=invite, bridge_surface="caretaker",
            owner_agent=True, caretaker=True)
        lk_url = os.environ.get("VOICEHOOK_BRIDGE_LIVEKIT_URL") or tok.url
        slot = (room, ip)
        bridge.REGISTRY.pending.append(slot)
        lk_room = bridge.ROOM_FACTORY()
        _token, token_hash = bridge.REGISTRY.new_token()   # Klartext verworfen: niemand spricht als Hausmeister
        s = bridge.Session(token_hash=token_hash, room_name=room, identity=identity, ip=ip, room=lk_room,
                           idle_timeout_s=0.0, max_s=bridge.max_call_seconds(), surface="caretaker")
        s.label = label
        s.owner_agent = True
        s.owner_acct = ka.tag(dev["account"])
        s.caretaker_device = dev["id"]
        bridge.wire(s)
        try:
            await asyncio.wait_for(lk_room.connect(lk_url, tok.token, bridge.ROOM_OPTIONS()),
                                   timeout=bridge.CONNECT_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001
            log.warning("caretaker connect failed room=%s: %s", room, type(e).__name__)
            with contextlib.suppress(Exception):
                await lk_room.disconnect()
            raise HTTPException(status_code=502, detail="livekit connect failed") from None
        finally:
            with contextlib.suppress(ValueError):
                bridge.REGISTRY.pending.remove(slot)
        bridge.REGISTRY.add(s)
        CARETAKERS[key] = token_hash
        s.guard_task = asyncio.create_task(bridge.guard(s, idle_say=None))
        if caretaker_visible():   # Testphase: wie ein normaler Agent mit Beitrittszeile
            with contextlib.suppress(Exception):
                await s.add_joined_line()
        log.info("caretaker join room=%s device=%s visible=%s", room, dev["id"], caretaker_visible())
        return s


async def end_caretakers(did: str, reason: str) -> int:
    """Rechner getrennt: seine Hausmeister verlassen ihre Calls (Credentials danach 410)."""
    from . import bridge  # noqa: PLC0415

    n = 0
    for key, h in list(CARETAKERS.items()):
        if key[1] != did:
            continue
        CARETAKERS.pop(key, None)
        s = bridge.REGISTRY.sessions.get(h)
        if s is not None and not s.ended:
            await s.end(reason)
            n += 1
    return n


def _relay_cred(s: Any, label: str, exp: int) -> dict:
    from . import bridge_routes  # noqa: PLC0415
    from .tokens import mint_relay_token  # noqa: PLC0415

    token = mint_relay_token(s.room_name, exp, s.relay_current_id(), label)
    return {"url": _public_base() + bridge_routes.RELAY_PATH, "token": token, "expires_at": float(exp)}


def _cred_exp(s: Any) -> int:
    from . import bridge_routes  # noqa: PLC0415

    left = s.expires_in()
    ttl = bridge_routes.RELAY_TTL_S if left is None else min(bridge_routes.RELAY_TTL_S, left)
    return int(time.time()) + int(ttl)


@router.post("/api/device/calls/{room}/caretaker")
async def device_caretaker(room: str, request: Request) -> JSONResponse:
    """Relay-Credential des Hausmeisters für genau diesen Call (owner_agent). Relay-Label =
    Rechnername; der Hausmeister postet mit from=<Session-Label> in deren Helfer-Platz."""
    dev = device_auth(request)
    _room_for_device(room, dev)
    s = await caretaker_session(room, dev, _ip(request))
    out = _relay_cred(s, dev["name"], _cred_exp(s))
    log.info("caretaker credential room=%s device=%s", room, dev["id"])
    return JSONResponse(out, headers=NO_STORE)


class HelpersRequest(BaseModel):
    labels: list[str] = Field(..., min_length=1, max_length=HELPERS_MAX)


@router.post("/api/device/calls/{room}/helpers")
async def device_helpers(room: str, req: HelpersRequest, request: Request) -> JSONResponse:
    """Helfer-Credentials je lokaler Session (owner_agent wie der Hausmeister). Relay-Label =
    Rechnername, damit `from=<label>` der Session und des Hausmeisters denselben Platz
    "<Rechner>: <label>" treffen. Je Label ein eigenes Token (eigener Ratenlimit-Topf)."""
    from . import bridge_routes  # noqa: PLC0415

    dev = device_auth(request)
    labels: list[str] = []
    for raw in req.labels:
        lab = bridge_routes.relay_from(raw)   # 1-40 Zeichen, eine Zeile, gescrubbt (422)
        if lab not in labels:
            labels.append(lab)
    _room_for_device(room, dev)
    s = await caretaker_session(room, dev, _ip(request))
    exp = _cred_exp(s)
    # unterschiedlicher Ablauf je Label (Sekunden): eigene Signatur, eigener Ratenlimit-Topf
    helpers = [{"label": lab, **_relay_cred(s, dev["name"], exp - i)} for i, lab in enumerate(labels)]
    log.info("caretaker helpers room=%s device=%s n=%d", room, dev["id"], len(helpers))
    return JSONResponse({"helpers": helpers}, headers=NO_STORE)
