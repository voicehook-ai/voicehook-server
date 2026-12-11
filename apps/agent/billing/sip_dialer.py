"""Wähler für call_me über livekit-sip -> Telnyx (Option C, Produktentscheidung 19.10.2026).

Holt das Telefon des Konto-Inhabers als Teilnehmer "phone" in den laufenden Raum:
twirp livekit.SIP/CreateSIPParticipant (box-lokal, wie redispatch._twirp) mit
wait_until_answered, ringing_timeout RING_TIMEOUT_S und max_call_duration = max_talk_s.
Kehrt erst nach dem Abheben zurück (oder mit dem SIP-Fehler); beim Abheben ruft dial()
req.on_answered(ring_s), damit call_me sofort antwortet, während dial() bis zum Auflegen
weiterläuft. Danach wird alle POLL_S
ListParticipants gefragt, bis "phone" den Raum verlässt (aufgelegt, Raum weg) oder die
Höchstdauer + Reserve erreicht ist (dann RemoveParticipant = auflegen).

Ergebnis (call_me.DialResult):
  answered    abgehoben; ring_s bis zum Abheben, talk_s vom Abheben bis zum Verlassen
  busy        SIP 486 / 600
  no_answer   SIP 480 / 408 / 487 / 603, Klingel-Timeout (twirp deadline_exceeded, Socket-Timeout)
  failed      alles andere (Trunk falsch, LiveKit/SIP nicht erreichbar, Raum fehlt)
usd ist die Schätzung talk_min x VOICEHOOK_PHONE_EST_USD_PER_MIN (Telnyx-CDR kommt später).

Aktiv nur, wenn VOICEHOOK_PHONE_CALLS an ist UND VOICEHOOK_SIP_TRUNK_ID gesetzt ist (install()
beim Start von voicehook-http). Teilnehmer-Attribute des Telefons (für die Eröffnung durch den Agenten im Raum, Worker liest sie):
  vh.call_message  die (bereinigte, max. 200 Zeichen) Nachricht des rufenden Agenten
  vh.call_reason   done | blocked | decision | scheduled
  vh.call_from     Name des rufenden Agenten (nur wenn bekannt)
Datenschutz: hide_phone_number (die Nummer steht nicht in den
Teilnehmer-Attributen, die Agenten im Raum sehen), keine Nummer und keine Nachricht im Log.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, Protocol

from . import call_me

logger = logging.getLogger("voicehook.sip_dialer")

TRUNK_ENV = "VOICEHOOK_SIP_TRUNK_ID"
TWIRP_ENV = "VOICEHOOK_LK_TWIRP"          # wie redispatch: eigener Testserver
DEFAULT_TWIRP = "http://127.0.0.1:7880"
IDENTITY = "phone"
RING_TIMEOUT_S = 30
POLL_S = 2.0
END_SLACK_S = 20                           # über max_talk_s hinaus, dann selbst auflegen
HTTP_TIMEOUT_S = 10
BUSY_CODES = {486, 600}
NO_ANSWER_CODES = {408, 480, 487, 603}
NO_ANSWER_TWIRP = {"deadline_exceeded"}


class TwirpError(Exception):
    def __init__(self, code: str, msg: str = "", meta: dict | None = None, status: int = 0):
        super().__init__(f"{code}: {msg}")
        self.code = code
        self.msg = msg
        self.meta = meta or {}
        self.status = status


class Transport(Protocol):
    def call(self, service: str, method: str, body: dict, grants: dict,
             timeout: float) -> dict: ...


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def mint_jwt(key: str, secret: str, grants: dict, ttl_s: int = 120) -> str:
    """LiveKit-Server-JWT; grants = {'video': {...}} und/oder {'sip': {'call': True}}."""
    from .. import abnahme_role  # noqa: PLC0415

    abnahme_role.block("sip-dialer")   # ein Anruf aus der Abnahme erreichte einen echten Menschen: nie
    now = int(time.time())
    h = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    p = _b64(json.dumps({"iss": key, "sub": "voicehook-sip-dialer", "nbf": now - 5,
                         "exp": now + ttl_s, **grants}).encode())
    sig = _b64(hmac.new(secret.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest())
    return f"{h}.{p}.{sig}"


class HttpTwirp:
    """twirp über urllib (synchron, im Thread aufgerufen). Fehler -> TwirpError."""

    def __init__(self, base: str, key: str, secret: str):
        self.base, self._key, self._secret = base.rstrip("/"), key, secret

    def call(self, service: str, method: str, body: dict, grants: dict, timeout: float) -> dict:
        req = urllib.request.Request(
            f"{self.base}/twirp/livekit.{service}/{method}", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + mint_jwt(self._key, self._secret, grants,
                                                           ttl_s=int(timeout) + 60)})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as f:  # noqa: S310  box-lokal
                return json.loads(f.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                d = json.loads(e.read() or b"{}")
            except ValueError:
                d = {}
            raise TwirpError(str(d.get("code") or "unknown"), str(d.get("msg") or ""),
                             {str(k): str(v) for k, v in (d.get("meta") or {}).items()},
                             e.code) from None
        except TimeoutError:
            raise TwirpError("deadline_exceeded", "client timeout") from None
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                raise TwirpError("deadline_exceeded", "client timeout") from None
            raise TwirpError("unavailable", type(e.reason).__name__) from None


def sip_status(err: TwirpError) -> int | None:
    raw = err.meta.get("sip_status_code")
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    m = re.search(r"\b([3-6]\d\d)\b", err.msg or "")
    return int(m.group(1)) if m else None


def classify(err: TwirpError) -> str:
    code = sip_status(err)
    if code in BUSY_CODES:
        return "busy"
    if code in NO_ANSWER_CODES or (code is None and err.code in NO_ANSWER_TWIRP):
        return "no_answer"
    return "failed"


class LiveKitSipProvider:
    """call_me.Provider: CreateSIPParticipant in den Raum, Dauer per ListParticipants."""

    def __init__(self, trunk_id: str, transport: Transport, *, ring_timeout_s: int = RING_TIMEOUT_S,
                 poll_s: float = POLL_S, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Any] = asyncio.sleep):
        self.trunk_id = trunk_id
        self.t = transport
        self.ring_timeout_s = ring_timeout_s
        self.poll_s = poll_s
        self._clock = clock
        self._sleep = sleep

    async def _call(self, method: str, body: dict, grants: dict, timeout: float = HTTP_TIMEOUT_S,
                    service: str = "SIP") -> dict:
        return await asyncio.to_thread(self.t.call, service, method, body, grants, timeout)

    async def _present(self, room: str) -> bool | None:
        """True/False: "phone" im Raum ja/nein; None: Frage gescheitert (nochmal)."""
        try:
            d = await self._call("ListParticipants", {"room": room},
                                 {"video": {"roomAdmin": True, "room": room}}, service="RoomService")
        except TwirpError as e:
            return False if e.code == "not_found" else None
        except Exception:  # noqa: BLE001
            return None
        return any(p.get("identity") == IDENTITY for p in d.get("participants") or [])

    def _hangup_bg(self, room: str) -> None:
        """Auflegen ohne await (auch beim Abbruch von außen): eigener Thread, Fehler egal."""
        def run() -> None:
            try:
                self.t.call("RoomService", "RemoveParticipant", {"room": room, "identity": IDENTITY},
                            {"video": {"roomAdmin": True, "room": room}}, HTTP_TIMEOUT_S)
            except Exception as e:  # noqa: BLE001
                logger.info("[sip] hangup: %s", type(e).__name__)
        threading.Thread(target=run, name="sip-hangup", daemon=True).start()

    async def dial(self, req: call_me.DialRequest) -> call_me.DialResult:
        if not req.room:
            # Termin-Anrufe (call_scheduler, room="") brauchen einen eigenen Raum mit Agent:
            # noch nicht gebaut. Lieber ehrlich failed als ein Anruf ins Leere.
            logger.info("[sip] no room for reason=%s, not dialing", req.reason)
            return call_me.DialResult(outcome="failed")
        if req.max_talk_s <= 0:
            return call_me.DialResult(outcome="failed")
        body = {
            "sip_trunk_id": self.trunk_id, "sip_call_to": req.e164, "room_name": req.room,
            "participant_identity": IDENTITY, "participant_name": req.name or IDENTITY,
            "wait_until_answered": True, "hide_phone_number": True, "play_dialtone": False,
            "ringing_timeout": f"{int(self.ring_timeout_s)}s",
            "max_call_duration": f"{int(req.max_talk_s)}s",
        }
        attrs = {"vh.call_reason": req.reason}
        if req.message:
            attrs["vh.call_message"] = req.message
        if req.agent:
            attrs["vh.call_from"] = req.agent
        body["participant_attributes"] = attrs
        t0 = self._clock()
        answered_at: float | None = None
        try:
            try:
                await self._call("CreateSIPParticipant", body, {"sip": {"call": True}},
                                 timeout=self.ring_timeout_s + 20)
            except TwirpError as e:
                outcome = classify(e)
                logger.info("[sip] dial room=%s reason=%s -> %s (twirp=%s sip=%s)", req.room,
                            req.reason, outcome, e.code, sip_status(e))
                return call_me.DialResult(outcome=outcome, ring_s=round(self._clock() - t0, 1))
            answered_at = self._clock()
            ring_s = answered_at - t0
            if req.on_answered is not None:
                try:
                    req.on_answered(round(ring_s, 1))
                except Exception as e:  # noqa: BLE001  Meldung darf das Gespräch nicht stören
                    logger.warning("[sip] on_answered: %s", type(e).__name__)
            deadline = answered_at + req.max_talk_s + END_SLACK_S
            while True:
                await self._sleep(self.poll_s)
                if await self._present(req.room) is False:
                    break
                if self._clock() >= deadline:
                    self._hangup_bg(req.room)
                    break
            talk_s = min(self._clock() - answered_at, float(req.max_talk_s) + self.poll_s)
        except asyncio.CancelledError:
            if answered_at is not None:   # call_me-Timeout o. Ä.: nie eine Leitung offen lassen
                self._hangup_bg(req.room)
            raise
        usd = round(talk_s / 60.0 * call_me.est_usd_per_min(), 6)
        logger.info("[sip] answered room=%s reason=%s ring_s=%.1f talk_s=%.1f", req.room,
                    req.reason, ring_s, talk_s)
        return call_me.DialResult(outcome="answered", ring_s=round(ring_s, 1),
                                  talk_s=round(talk_s, 1), usd=usd)


def install() -> bool:
    """Start-Hook (server.py): Wähler setzen, nur mit Schalter an und Trunk-ID."""
    trunk = os.environ.get(TRUNK_ENV, "").strip()
    if not (call_me.flag_on() and trunk):
        return False
    key, secret = os.environ.get("LIVEKIT_API_KEY", ""), os.environ.get("LIVEKIT_API_SECRET", "")
    if not (key and secret):
        logger.warning("[sip] %s set but LiveKit keys missing, dialer not installed", TRUNK_ENV)
        return False
    base = os.environ.get(TWIRP_ENV, "") or DEFAULT_TWIRP
    call_me.set_provider(LiveKitSipProvider(trunk, HttpTwirp(base, key, secret)))
    logger.info("[sip] livekit sip dialer installed")
    return True


__all__ = ["LiveKitSipProvider", "HttpTwirp", "TwirpError", "classify", "install", "mint_jwt"]
