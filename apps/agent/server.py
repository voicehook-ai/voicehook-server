"""FastAPI surface for the voicehook agent.

PR-2 scope: HMAC-gated /api/token mint + /healthz. PR-6 added /status.
PR-12 adds belt-and-suspenders agent dispatch: on every POST /api/token we
fire `AgentDispatchService.CreateDispatch` for the room. JWT `roomConfig.agents`
auto-dispatches on FIRST participant join, but if the room was already created
by a operator peer (no agents claim), that path is dead — the explicit dispatch
guarantees an agent shows up either way. Idempotent server-side (LK dedups).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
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
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from . import (
    account_abilities,
    account_power,
    account_routes,
    admin_credit_routes,
    admin_funnel,
    agent_call,
    agent_keys,
    besuchslernen,
    billing_routes,
    budget,
    chip,
    cliversion,
    delta_profile_routes,
    deltavoice,
    device_routes,
    freetier,
    funnel_store,
    goals_routes,
    humans,
    kanban_account,
    kanban_routes,
    kundenlernen,
    live_voices,
    logredact,
    mcp_server,
    oauth_routes,
    oidc_provider,
    review_room,
    roster_routes,
    style_routes,
    version,
    vocab,
    watch_interval,
    watch_sessions,
    wissen_routes,
)
from . import lang as call_lang
from . import solo as solo_mode
from .admin_funnel import router as admin_funnel_router
from .bridge_routes import router as bridge_router
from .csp_report import router as csp_report_router
from .golinks import router as golinks_router
from .health import probe_all
from .slug import gen_slug, is_valid_slug
from .tokens import (
    ReservedIdentity,
    invite_kind,
    mint_invite,
    mint_livekit_token,
    mint_owner_invite,
    reason_enum,
    verify_invite,
)

logger = logging.getLogger("voicehook.server")
logredact.install()  # uvicorn.access: code/state/token/nonce/invite nie im Log

app = FastAPI(title="voicehook-agent", version="4.0.0-dev")


@app.exception_handler(ReservedIdentity)
def _reserved_identity(_request: Request, _exc: ReservedIdentity):
    from fastapi.responses import JSONResponse  # noqa: PLC0415
    return JSONResponse(status_code=400, content={"detail": "identity reserved"})
app.include_router(account_routes.router)  # Kontoseite: Kostenlog (/api/account/costs)
app.include_router(account_power.router)  # Power-Modus je Konto (/api/account/power)
app.include_router(delta_profile_routes.router)  # Delta-Profil je Konto (/api/account/delta-profile, EH15PcNA)
app.include_router(roster_routes.router)  # Zuständigkeits-Roster je Konto (/api/account/roster, XQ14jFc1)
app.include_router(watch_interval.router)  # Takt des Watchers (/api/room/watch-interval)
app.include_router(watch_sessions.router)  # Session-Liste des Session Watchers (/api/room/watch-sessions)
app.include_router(goals_routes.router)  # Ziele je Konto (/api/account/goals*, /api/cli/goals*)
app.include_router(wissen_routes.router)  # Wissen je Konto, Delta sucht selbst (/api/wissen*, wissen.py)
app.include_router(kanban_routes.router)  # Konto-Kanban K3 (/api/account/kanban*, /api/cli/tasks*, relay/tasks*)
app.include_router(billing_routes.router)  # Aufladen + Wallet (/api/checkout, /api/wallet, ...)
app.include_router(oauth_routes.router)  # Anmelden mit Google/GitHub (/api/auth/...)
app.include_router(oidc_provider.router)  # voicehook.ai als Anmeldung für eigene Produkte (/oauth/authorize)
app.include_router(deltavoice.router)  # Stimme im Burger-Menü am Konto (/api/me/voice)
app.include_router(account_abilities.router)  # Fähigkeiten der Agenten je Konto (/api/me/abilities)
app.include_router(vocab.router)  # Eigenes Vokabular für die Spracherkennung (/api/me/vocab)
app.include_router(style_routes.router)  # Meine Styles am Konto + geteilte Styles (/api/me/styles, /api/styles/share)
app.include_router(device_routes.router)  # Verbundene Rechner + Hausmeister (/api/device/*, /api/account/devices)
app.include_router(bridge_router)  # HTTPS-Brücke für Agenten ohne WebRTC (/api/bridge/*)
app.include_router(admin_credit_routes.router)  # /api/admin/credit abgeschaltet (410), Gutschrift nur per vh-admin CLI
app.include_router(admin_funnel_router)  # Anonyme UTM-Tageszahlen (/api/admin/funnel)
app.include_router(review_room.router)  # Review-Demo-Raum (/api/admin/review-room)
app.include_router(csp_report_router)  # CSP-Berichte als anonyme Tageszähler (/api/csp-report)
app.include_router(besuchslernen.router)  # Besuchslernen: Stufe und feste Browser-Ereignisse (/api/besuch/config, /api/besuch/e)
app.include_router(golinks_router)  # Promo-Kurzlinks /go/<code> -> / mit UTM (golinks.py)
mcp_server.install(app)  # Remote-MCP derselben Brücke (/mcp, Streamable HTTP, stateless)


# Abnahme-HTTP (Karte XXXXXXXX, Team 09.11.): eine zweite HTTP-Instanz des neuen Release auf 7401
# (voicehook-http-abnahme.service, VOICEHOOK_HTTP_ROLE=abnahme) darf keinen Hintergrund-Job des
# Prod-Dienstes doppelt starten: keine Bridge-Sessions übernehmen, keine Pods, Anrufe, SMS, Janitor.
# Die Rolle wird beim Start gelesen, nicht beim Import (Tests, gleiche Datei für beide Units).
STARTUP_JOBS: dict[str, Callable[[], Awaitable[None]]] = {}   # Name -> Startjob (Tests tauschen ihn hier aus)


def http_role() -> str:
    return os.environ.get("VOICEHOOK_HTTP_ROLE", "").strip().lower()


def _prod_only(fn):  # noqa: ANN001, ANN202
    name = fn.__name__
    STARTUP_JOBS[name] = fn

    async def run() -> None:
        if http_role() == "abnahme":
            logger.info("[http-role] abnahme: Startjob %s aus", name)
            return
        await STARTUP_JOBS[name]()

    run.__name__ = name
    return run


async def _restore_bridge_sessions() -> None:
    """Bridge-Sessions überleben den Neustart von voicehook-http (bridge_store)."""
    from .bridge_restore import restore_all  # noqa: PLC0415

    await restore_all()


app.router.on_startup.append(_prod_only(_restore_bridge_sessions))


async def _ledger_retention() -> None:
    """Kosten-Ledger: Zeilen älter als 13 Monate löschen (einmal je Tag und Prozess)."""
    from .billing.ledger import purge_old_daily  # noqa: PLC0415

    await asyncio.to_thread(purge_old_daily)


app.router.on_startup.append(_prod_only(_ledger_retention))


async def _power_gpu_watcher() -> None:
    """GPU auf Abruf: Watcher (Leerlauf, Höchstlaufzeit, Tagesdeckel) läuft nach Neustart weiter."""
    from .power_gpu import start_watcher  # noqa: PLC0415

    await start_watcher()


app.router.on_startup.append(_prod_only(_power_gpu_watcher))


async def _funnel_retention() -> None:
    """Funnel: Raum-Etiketten > 35 Tage und Tageszähler > 25 Monate löschen, beim Start und
    danach alle 6 h (ein Lauf, funnel_store.purge_all; wirft nie)."""
    async def loop() -> None:
        while True:
            await asyncio.to_thread(funnel_store.purge_all)
            await asyncio.sleep(6 * 3600)
    app.state.funnel_retention = asyncio.create_task(loop())


app.router.on_startup.append(_prod_only(_funnel_retention))


async def _helper_liveness() -> None:
    """Helfer-Liveness: Detektor alle TICK_S s über alle Haupt-Agenten (helper_liveness.py)."""
    from . import helper_liveness  # noqa: PLC0415

    app.state.helper_liveness = asyncio.create_task(helper_liveness.loop())


app.router.on_startup.append(_prod_only(_helper_liveness))


async def _kanban_orphans() -> None:
    """Konto-Kanban: verwaiste Karten markieren (Frist decisions.orphan_close_s(), K3)."""
    app.state.kanban_orphans = asyncio.create_task(kanban_routes.orphan_loop())


app.router.on_startup.append(_prod_only(_kanban_orphans))


async def _scheduled_calls() -> None:
    """Termin-Anrufe (Teil 4/5): alle 30 s fällige Termine wählen, nur bei VOICEHOOK_PHONE_CALLS an
    (Schleife prüft den Schalter je Durchlauf; ohne Anbieter endet jeder Versuch not_available)."""
    from .billing import call_me, call_scheduler  # noqa: PLC0415

    if call_me.flag_on():
        app.state.scheduled_calls = asyncio.create_task(call_scheduler.loop())


app.router.on_startup.append(_prod_only(_scheduled_calls))


async def _selfhost_gpu() -> None:
    """Eigene Stimme: GPU bei Bedarf starten, im Leerlauf/Deckel stoppen (selfhost_gpu.py).
    Nur mit VOICEHOOK_RUNPOD_API_KEY und VOICEHOOK_SELFHOST_TTS_KEY, sonst nichts."""
    from . import selfhost_gpu  # noqa: PLC0415

    if selfhost_gpu.enabled():
        app.state.selfhost_gpu = asyncio.create_task(selfhost_gpu.loop())


app.router.on_startup.append(_prod_only(_selfhost_gpu))


async def _sms_sender() -> None:
    """SMS über Telnyx (notify_me + Bestätigungscode), nur bei Schalter an und gesetzten Zugangsdaten."""
    from .billing import telnyx_sms  # noqa: PLC0415

    telnyx_sms.install()


app.router.on_startup.append(_prod_only(_sms_sender))


async def _sip_dialer() -> None:
    """Anruf-Wähler über livekit-sip -> Telnyx (billing/sip_dialer.py), nur bei Schalter an und
    gesetzter VOICEHOOK_SIP_TRUNK_ID; sonst bleibt call_me ohne Anbieter (not_available)."""
    from .billing import sip_dialer  # noqa: PLC0415

    sip_dialer.install()


app.router.on_startup.append(_prod_only(_sip_dialer))


class TokenRequest(BaseModel):
    room: str = Field(..., min_length=1, max_length=200)
    identity: str = Field(..., min_length=1, max_length=200)
    invite: str = Field(..., min_length=1, max_length=512)
    ttl_seconds: int = Field(3600, ge=60, le=86400)


class TokenResponse(BaseModel):
    token: str
    url: str
    room: str
    identity: str
    # CLI-Versions-Tor (cliversion.py): jede Antwort nennt min + latest der CLI
    cli_min: str = Field(default_factory=cliversion.cli_min)
    cli_latest: str = Field(default_factory=cliversion.cli_latest)
    # Versions-Hinweis (version.py): Stand des Servers, die CLI vergleicht selbst
    server_version: str = Field(default_factory=lambda: version.SERVER_VERSION)
    server_commit: str = Field(default_factory=lambda: version.commit())
    # Einladung für den Agenten-Link der Call-Seite (Produktentscheidung 28.10.): angemeldeter Raum-Inhaber ->
    # owner-delegierte Einladung "ow" (sein Agent wird owner_agent, Konto-Kanban); Gast, der mit
    # einer "ow"-Einladung kam -> klassische Einladung (ein Gast gibt nie Inhaber-Rechte weiter).
    # Sonst None: die Seite nimmt wie bisher ?invite= der eigenen URL.
    agent_invite: str | None = None
    # Agenten-Join (GET /api/token, invite=1; Karte XXXXXXXX): als was der Server diesen Agenten führt. Für
    # Menschen bleiben alle fünf None. Gäste bekommen NUR guest und den festen Hinweis, nie einen Grund:
    # ein Grund verriete, ob der Raum ein Konto hat (wie bei #1096 ausgeschlossen).
    owner_agent: bool | None = None
    caller_agent: bool | None = None
    caller_scope: str | None = None    # nur beim Anrufer: "question" | "last_sentence"
    guest: bool | None = None
    hint: str | None = None


@app.get("/api/version")
def api_version() -> dict:
    """Stand des Servers und der CLI (version.py), öffentlich: Decision Board, Skills, CLI.
    `sms_test: true` nur, wenn auf dieser Instanz ein Test-Konto für das Regressions-Gate eingetragen ist
    (billing/notify_me.py VOICEHOOK_SMS_TEST_ACCOUNTS); sonst fehlt das Feld. Nie eine Konto-ID."""
    from .billing import notify_me as _notify  # noqa: PLC0415

    return {"ok": True, **version.info(None), **({"sms_test": True} if _notify.test_mode() else {})}


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness probe. PR-6 adds functional probes (STT/TTS/LLM)."""
    return {"status": "ok"}


@app.get("/status")
def status() -> dict:
    """Functional health: each component's probe. 200 always; clients read `healthy`.

    Component checks today are env-presence (key/credentials). PR-10 promotes
    these to real round-trip probes (Deepgram WS handshake, TTS synthesize a
    tone, Gemini ping prompt) so /status reflects upstream availability, not
    just configuration.
    """
    probe = probe_all()
    return {
        "service": "voicehook-agent",
        "version": "4.0.0-dev",
        "probe": {"stt": probe.stt, "tts": probe.tts, "llm": probe.llm},
        "healthy": probe.healthy,
    }


def _lk_admin_jwt(api_key: str, api_secret: str, room: str, *, create: bool = False,
                  list_rooms: bool = False) -> str:
    """Mint a 60s admin JWT for the LK twirp API (CreateDispatch; create=True: CreateRoom;
    list_rooms=True: ListRooms).

    Rolle abnahme (Team 07.12., L2): Zugang nur für Räume mit dem Präfix abn-. Ohne Raumnamen gibt es dort
    nur das reine Auflisten (list_rooms ohne create); alles andere wirft AbnahmeBlocked, fail-closed."""
    from . import abnahme_role  # noqa: PLC0415

    if room or create or not list_rooms:
        abnahme_role.room_guard(room, "livekit-admin")
    def b64u(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")
    h = b64u(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    p = b64u(json.dumps({"iss": api_key, "exp": int(time.time()) + 60,
                          "video": {"roomAdmin": True, "room": room,
                                    **({"roomCreate": True} if create else {}),
                                    **({"roomList": True} if list_rooms else {})}}).encode())
    sig = b64u(hmac.new(api_secret.encode(), f"{h}.{p}".encode(), hashlib.sha256).digest())
    return f"{h}.{p}.{sig}"


# Per-room locks serialize concurrent ensure-dispatch calls (operator invite=1 +
# user invite-mint can race → two voice-ai workers, #47). The lock makes the
# list-then-create check atomic within the process.
_DISPATCH_LOCKS: dict[str, threading.Lock] = {}
_DISPATCH_LOCKS_GUARD = threading.Lock()


def _room_lock(room: str) -> threading.Lock:
    with _DISPATCH_LOCKS_GUARD:
        return _DISPATCH_LOCKS.setdefault(room, threading.Lock())


# ----- Gemini-Live-Testmodus ------------------------------------------------
# Ein eigener Worker (`voice-ai-live`, VOICEHOOK_PIPELINE=live) übernimmt nur
# Räume, die über POST /api/admin/live-room (Schlüssel im
# Authorization-Header, NIE in einer URL) oder öffentlich über POST /api/live-room
# (Demo, siehe unten) angelegt werden. Zurück kommt ein normaler, raum-
# gebundener und ablaufender Einladungslink. Die Zuordnung Raum -> Worker gilt
# für JEDEN späteren Dispatch (Operator-Join, Invites): nie zwei Agents im Raum.
# Ohne VOICEHOOK_LIVE_KEY auf dem Server ist der Admin-Endpunkt aus (404).
LIVE_AGENT_NAME = os.environ.get("VOICEHOOK_LIVE_AGENT_NAME", "voice-ai-live")
# Normaler Worker, den diese HTTP-Instanz dispatcht. Standard voice-ai; die Abnahme-Instanz
# (Karte XXXXXXXX) setzt VOICEHOOK_DISPATCH_AGENT=voice-ai-abnahme und erreicht so nur den
# Abnahme-Worker im freien Slot, nie den Prod-Worker.
DISPATCH_AGENT_NAME = os.environ.get("VOICEHOOK_DISPATCH_AGENT", "voice-ai")
_ROOM_AGENT: dict[str, tuple[str, float]] = {}  # Raum -> (Worker, gültig bis)
# Live-Raum -> gewählte Gemini-Stimme (geprüft). Geht als Job-Metadaten an jeden Dispatch
# des Live-Workers (Token-Claim + CreateDispatch). Nur Prozessspeicher: nach einem Neustart
# von voicehook-http nimmt ein Re-Dispatch die Server-Stimme.
_ROOM_VOICE: dict[str, str] = {}
_ROOM_AGENT_MAX = 2000
_ROOM_AGENT_MAX_TTL = 86400  # nie länger als die längste Token-TTL; freetier hält free_rooms 7 Tage

# Ein Call lebt, bis er endet (Produktentscheidung 05.10.): Einladungslink, Wallet-Bindung und Live-
# Zuordnung gelten nicht mehr fest 1 h ab Anlage, sondern solange der Raum läuft. Ob er
# läuft, prüft jeder Join (_require_active_room: nach call_end 410, Bindung geschlossen).
# CALL_LEASE_S ist nur der Notdeckel für Räume, deren Ende nie gemeldet wurde. Der
# LiveKit-JWT behält ttl_seconds: er gilt nur für den Verbindungsaufbau, ein Reload holt
# mit der Einladung einen neuen.
CALL_LEASE_S = _ROOM_AGENT_MAX_TTL


def _live_key_ok(given: str) -> bool:
    key = os.environ.get("VOICEHOOK_LIVE_KEY", "")
    return bool(key) and bool(given) and hmac.compare_digest(given, key)


def _set_room_agent(room: str, agent_name: str, ttl_seconds: float = _ROOM_AGENT_MAX_TTL) -> None:
    if len(_ROOM_AGENT) >= _ROOM_AGENT_MAX:  # alte Einträge verwerfen (Prozess-Speicher)
        for k in list(_ROOM_AGENT)[: _ROOM_AGENT_MAX // 2]:
            _ROOM_AGENT.pop(k, None)
    _ROOM_AGENT[room] = (agent_name, time.time() + min(float(ttl_seconds), _ROOM_AGENT_MAX_TTL))


def _set_room_voice(room: str, voice: str | None) -> None:
    v = live_voices.valid_live_voice(voice)
    if not v:
        return
    if len(_ROOM_VOICE) >= _ROOM_AGENT_MAX:
        for k in list(_ROOM_VOICE)[: _ROOM_AGENT_MAX // 2]:
            _ROOM_VOICE.pop(k, None)
    _ROOM_VOICE[room] = v


def _agent_metadata(room: str, agent_name: str | None) -> str:
    """Job-Metadaten für den Dispatch: nur der Live-Worker bekommt die Stimme."""
    if agent_name != LIVE_AGENT_NAME:
        return ""
    return live_voices.job_metadata(_ROOM_VOICE.get(room))


DELTA2_AGENT_NAME = os.environ.get("VOICEHOOK_DELTA2_AGENT_NAME", "voice-ai-d2")


def _delta2_for(room: str) -> bool:
    """Delta 2 (apps/agent/delta2) nur nach delta2.gate (Konto in VOICEHOOK_DELTA2_ACCOUNTS, ausgenommen, keine
    fremde Zahler-Wallet; fail-closed). Gleiche Regel prüft der Worker beim Beitritt."""
    from .delta2.gate import room_allowed

    return room_allowed(room)


def _agent_for(room: str, default: str = DISPATCH_AGENT_NAME) -> str:
    if http_role() == "abnahme":
        # Die Abnahme-Instanz dispatcht nie etwas anderes als ihren eigenen Worker (Team 07.12.): kein
        # Live-Worker, kein Delta 2, keine gemerkte Zuordnung aus der Kopie. Jeder andere Worker schriebe in
        # den echten Zustand.
        return DISPATCH_AGENT_NAME
    entry = _ROOM_AGENT.get(room)
    if entry is None:
        # Zuordnung nur im Prozessspeicher, nach einem Neustart von voicehook-http weg.
        # Dann zählt die gespeicherte Raum-Art (Vorfall 06.10. cobalt-lumen-brisk-49JW:
        # Bridge-Rejoin nach Deploy dispatchte voice-ai in einen Live-Raum, zwei Bots).
        if default == DISPATCH_AGENT_NAME and _stored_room_mode(room) == "live":
            return LIVE_AGENT_NAME
        if default == DISPATCH_AGENT_NAME and http_role() != "abnahme" and _delta2_for(room):   # nach Live, nie Abnahme
            return DELTA2_AGENT_NAME
        return default
    if entry[1] <= time.time():  # Zuordnung abgelaufen (Review 01.10. #2)
        _ROOM_AGENT.pop(room, None)
        return default
    return entry[0]


def _stored_room_mode(room: str) -> str | None:
    """'live' | 'normal' aus Wallet-Bindung bzw. Gratis-Eintrag (überlebt Neustarts)."""
    try:
        b = billing_routes.db.room_binding(room)
        if b is not None:
            return b[1]
        rk = freetier.room_keys(room)
        return rk[0] if rk is not None else None
    except Exception as e:  # noqa: BLE001
        logger.warning("[agent-for] stored mode %s: %s", room, e)
        return None


def _require_active_room(room: str) -> None:
    """Raum mit Wallet-Bindung nur, solange die Bindung aktiv ist (Review 01.10. #1):
    nach Call-Ende oder Ablauf startet kein Join mehr einen Agent auf Kosten des
    Gastgebers. Dazu jeder Raum, dessen Call der Worker endgültig beendet hat
    (freetier.ended_rooms, auch ohne Bindung): 410, nie wieder ein Token, nie wieder
    angelegt (Vorfall 04.10. drift-quartz-ember-3DL3, Geister-Call)."""
    ended = freetier.room_ended(room)
    if ended:
        # Agenten (Bridge/CLI) bekommen den Grund statt nur "call has ended" (07.10.).
        raise HTTPException(status_code=410, detail=f"call has ended ({ended}): "
                            + humans.ended_message(ended))
    b = billing_routes.db.room_binding(room)
    if b is not None and b[2] != "active":
        raise HTTPException(status_code=410, detail="call has ended")


def _lk_http_url() -> str:
    """twirp-Basis: auf der Box immer LiveKit lokal (auch _dispatch_now). VOICEHOOK_LK_TWIRP:
    eigener Testserver (tests/e2e/hardstop_handover.py), wie in redispatch._twirp."""
    if override := os.environ.get("VOICEHOOK_LK_TWIRP", ""):
        return override
    livekit_url = os.environ.get("LIVEKIT_URL", "wss://rtc.voicehook.ai")
    http_url = livekit_url.replace("wss://", "https://").replace("ws://", "http://")
    if "127.0.0.1" in livekit_url or "localhost" in livekit_url or livekit_url.startswith(("wss://rtc.", "ws://rtc.")):
        http_url = "http://127.0.0.1:7880"
    return http_url


# Operator-Token nur mit Mensch (Produktentscheidung 04.10.: "Sessions ohne Mensch immer beenden"):
# Mensch gerade im Raum ODER ein Mensch hat vor <= OPERATOR_START_GRACE_S einen Token für
# diesen Raum geholt (Startfrist: der Mensch tritt gerade bei, Operator darf mitkommen).
OPERATOR_START_GRACE_S = 120.0
_HUMAN_TOKEN_AT: dict[str, float] = {}


def _note_human_token(room: str) -> None:
    if len(_HUMAN_TOKEN_AT) >= 4000:
        for k in list(_HUMAN_TOKEN_AT)[:2000]:
            _HUMAN_TOKEN_AT.pop(k, None)
    _HUMAN_TOKEN_AT[room] = time.time()


def _room_has_human(room: str) -> bool:
    """ListParticipants (Box-lokal); Mensch = humans.is_human. Fehler -> False."""
    from .humans import is_human

    api_key = os.environ.get("LIVEKIT_API_KEY", "")
    api_secret = os.environ.get("LIVEKIT_API_SECRET", "")
    if not api_key or not api_secret:
        return False
    req = urllib.request.Request(
        f"{_lk_http_url()}/twirp/livekit.RoomService/ListParticipants", method="POST",
        data=json.dumps({"room": room}).encode(),
        headers={"Authorization": f"Bearer {_lk_admin_jwt(api_key, api_secret, room)}",
                 "Content-Type": "application/json"})
    try:
        parts = json.loads(urllib.request.urlopen(req, timeout=3).read() or b"{}").get("participants") or []
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        logger.warning("[operator-gate] participants %s: %s", room, e)
        return False
    return any(is_human(p.get("identity") or "", p.get("kind"), p.get("attributes") or {}) for p in parts)


def _lk_participants(room: str) -> list[dict] | None:
    """ListParticipants (Box-lokal). None = nicht lesbar (Fehler, keine Credentials)."""
    api_key = os.environ.get("LIVEKIT_API_KEY", "")
    api_secret = os.environ.get("LIVEKIT_API_SECRET", "")
    if not api_key or not api_secret:
        return None
    req = urllib.request.Request(
        f"{_lk_http_url()}/twirp/livekit.RoomService/ListParticipants", method="POST",
        data=json.dumps({"room": room}).encode(),
        headers={"Authorization": f"Bearer {_lk_admin_jwt(api_key, api_secret, room)}",
                 "Content-Type": "application/json"})
    try:
        return json.loads(urllib.request.urlopen(req, timeout=3).read() or b"{}").get("participants") or []
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        logger.warning("[ensure-dispatch] participants %s: %s", room, e)
        return None


def _room_has_voice_agent(room: str) -> bool:
    """Sitzt schon ein Delta (LiveKit kind AGENT: voice-ai oder voice-ai-live, auch ein
    draining Worker der alten Farbe) im Raum? Nur unsere Worker treten als AGENT bei."""
    parts = _lk_participants(room)
    return bool(parts) and any(p.get("kind") in (4, "AGENT") for p in parts)


def _require_human_for_operator(room: str) -> None:
    """409 nur, wenn der Raum nie einen Menschen hatte. Ist der Mensch nur kurz weg, sitzt
    Delta noch im Raum (er kommt nur mit einem Menschen, _issue/_dispatch_for_operator): der
    Join wartet dann (humans_present 0, human_away), statt abgewiesen zu werden (12.10.: nach
    409 legte der Agent einen neuen Raum an). Kein offenes Ende: die Frist ohne Menschen
    (CallGuard/Janitor, humans.agent_no_human_seconds) beendet den Raum, danach 410
    (_require_active_room); ohne Menschen wird Delta nie nachgeholt, also keine Kosten."""
    t = _HUMAN_TOKEN_AT.get(room)
    if t is not None and time.time() - t <= OPERATOR_START_GRACE_S:
        return
    if _room_has_human(room):
        return
    if _room_has_voice_agent(room):  # Mensch kurz weg, Raum lebt noch (Delta wartet)
        return
    raise HTTPException(status_code=409, detail="no human in room")


# Call-Sprache je neuem Normal-Raum (lang.py): host-call / invite-room merken sie hier, der
# erste CreateRoom (_ensure_room) schreibt sie als Raum-Metadaten; ab dann ist LiveKit die
# Quelle (Worker, Browser-Gäste, Bridge lesen room.metadata). Nur Prozessspeicher, nur bis
# zur Anlage gebraucht; Deutsch wird nie eingetragen (Raum ohne Metadaten wie bisher).
_ROOM_LANG: dict[str, str] = {}
_AGENT_CALL_ROOMS: set[str] = set()  # agent_call: beim Öffnen gesetzt, vor dem CreateRoom
# Ein-Agent-Modus (solo.py) je neuem Raum: True/False wie bei der Anlage angegeben (host-call,
# invite-room, create_call); der erste CreateRoom schreibt {"vh.solo": 1|0}, bei schon
# bestehendem Raum _sync_room_solo (UpdateRoomMetadata). Ohne Eintrag
# schreibt er nichts, es gilt solo.default_on() (Env VOICEHOOK_SOLO_DEFAULT).
_ROOM_SOLO: dict[str, bool] = {}


def _set_room_solo(room: str, flag: bool | None) -> None:
    if flag is None:
        return
    if len(_ROOM_SOLO) >= _ROOM_AGENT_MAX:
        for k in list(_ROOM_SOLO)[: _ROOM_AGENT_MAX // 2]:
            _ROOM_SOLO.pop(k, None)
    _ROOM_SOLO[room] = bool(flag)


def _lk_room_metadata(room: str) -> str | None:
    """Metadaten des laufenden LiveKit-Raums (ListRooms, Box-lokal); None = unbekannt."""
    api_key = os.environ.get("LIVEKIT_API_KEY", "")
    api_secret = os.environ.get("LIVEKIT_API_SECRET", "")
    if not api_key or not api_secret:
        return None
    req = urllib.request.Request(
        f"{_lk_http_url()}/twirp/livekit.RoomService/ListRooms", method="POST",
        data=json.dumps({"names": [room]}).encode(),
        headers={"Authorization": f"Bearer {_lk_admin_jwt(api_key, api_secret, room, list_rooms=True)}",
                 "Content-Type": "application/json"},
    )
    try:
        rooms = json.loads(urllib.request.urlopen(req, timeout=3).read() or b"{}").get("rooms") or []
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, AttributeError) as e:
        logger.warning("[solo] list %s: %s", room, e)
        return None
    for r in rooms:
        if isinstance(r, dict) and r.get("name") == room:
            return r.get("metadata") or ""
    return None


def _room_is_solo(room: str) -> bool:
    """Ein-Agent-Modus des Raums: Angabe bei der Anlage (Prozessspeicher bzw. agent_call-
    Zeile), sonst die LiveKit-Raum-Metadaten, sonst solo.default_on()."""
    if room in _ROOM_SOLO:
        return _ROOM_SOLO[room]
    flag = agent_call.solo_flag(room)
    if flag is not None:
        return flag
    meta = _lk_room_metadata(room)
    return solo_mode.from_room_metadata(meta or "")


def _set_room_lang(room: str, lang: str | None) -> None:
    v = call_lang.normalize(lang)
    if not v or v == call_lang.DEFAULT:
        return
    if len(_ROOM_LANG) >= _ROOM_AGENT_MAX:
        for k in list(_ROOM_LANG)[: _ROOM_AGENT_MAX // 2]:
            _ROOM_LANG.pop(k, None)
    _ROOM_LANG[room] = v


def _ensure_room(room: str) -> None:
    """Raum explizit anlegen (CreateRoom, idempotent), BEVOR jemand beitritt.

    LiveKit läuft mit room.auto_create: false (infra/livekit): ein Join legt nie mehr
    selbst einen Raum an, sonst holt ein alter Token einen gelöschten Raum zurück.
    Nur nach _require_active_room aufrufen (beendete Räume nie neu anlegen).
    Fehler werden geloggt, nicht geworfen: der Join scheitert dann sichtbar."""
    api_key = os.environ.get("LIVEKIT_API_KEY", "")
    api_secret = os.environ.get("LIVEKIT_API_SECRET", "")
    if not api_key or not api_secret:
        return
    exists = _lk_room_exists(room)
    req = urllib.request.Request(
        f"{_lk_http_url()}/twirp/livekit.RoomService/CreateRoom",
        method="POST",
        data=json.dumps(_create_room_body(room, exists=exists)).encode(),
        headers={"Authorization": f"Bearer {_lk_admin_jwt(api_key, api_secret, room, create=True)}",
                 "Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req, timeout=3).read()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        logger.warning("[ensure-room] create %s: %s", room, e)
    if exists:
        _sync_room_solo(room)


def _sync_room_solo(room: str) -> None:
    """Bestehender Raum (Reload, früh geöffnet, Bug 18.10.): CreateRoom schreibt dort keine
    Metadaten (siehe _create_room_body), vh.solo käme nie beim Worker an, während die Bridge
    (_room_is_solo, SQLite zuerst) Solo annimmt. Darum vh.solo per UpdateRoomMetadata
    nachtragen, übrige Schlüssel (vh.lang, vh.ac) bleiben. Steht er schon so: nichts."""
    if room not in _ROOM_SOLO:
        return
    api_key = os.environ.get("LIVEKIT_API_KEY", "")
    api_secret = os.environ.get("LIVEKIT_API_SECRET", "")
    meta = _lk_room_metadata(room)
    if not api_key or not api_secret or meta is None:
        return
    try:
        data = json.loads(meta) if meta.strip() else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    want = 1 if _ROOM_SOLO[room] else 0
    if data.get(solo_mode.META_KEY) == want:
        return
    data[solo_mode.META_KEY] = want
    req = urllib.request.Request(
        f"{_lk_http_url()}/twirp/livekit.RoomService/UpdateRoomMetadata", method="POST",
        data=json.dumps({"room": room, "metadata": json.dumps(data, separators=(",", ":"))}).encode(),
        headers={"Authorization": f"Bearer {_lk_admin_jwt(api_key, api_secret, room)}",
                 "Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req, timeout=3).read()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        logger.warning("[solo] update metadata %s: %s", room, e)
        return
    logger.info("[solo] room=%s vh.solo=%d nachgetragen (Raum bestand schon)", room, want)


def _departure_timeout_s() -> int:
    """LiveKit schließt einen Raum departure_timeout s, nachdem der letzte Nicht-Agent
    gegangen ist (Default 20 s; Delta zählt als Agent nicht mit). Das kappte die
    Reconnect-Frist des CallGuard (120 s, mit wartenden Agenten 300 s): Vorfall 09.10.
    prime-cobalt-spark-WTWN, Handy im In-App-Browser weggewischt, Raum nach 20 s weg
    ("closing idle room, reason: departure timeout"). Das Ende gehört dem CallGuard; LK
    räumt nur auf, falls der Worker fehlt (Frist + 30 s)."""
    return int(humans.agent_no_human_seconds()) + 30


def _lk_room_exists(room: str) -> bool:
    """ListRooms {names: [room]} (Box-lokal). Fehler -> False (dann wie bisher mit Metadaten)."""
    api_key = os.environ.get("LIVEKIT_API_KEY", "")
    api_secret = os.environ.get("LIVEKIT_API_SECRET", "")
    if not api_key or not api_secret:
        return False
    req = urllib.request.Request(
        f"{_lk_http_url()}/twirp/livekit.RoomService/ListRooms", method="POST",
        data=json.dumps({"names": [room]}).encode(),
        headers={"Authorization": f"Bearer {_lk_admin_jwt(api_key, api_secret, room, list_rooms=True)}",
                 "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=3) as f:
            rooms = json.loads(f.read() or b"{}").get("rooms") or []
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        logger.warning("[ensure-room] list %s: %s", room, e)
        return False
    return any(r.get("name") == room for r in rooms if isinstance(r, dict))


def _create_room_body(room: str, *, exists: bool = False) -> dict:
    """CreateRoom-Body: departureTimeout (siehe oben) und Metadaten nur bei Bedarf:
    Call-Sprache ({"vh.lang": "en"}) und Agent-Call ({"vh.ac": 1}, agent_call.py: Delta
    sagt "Dein Agent kommt gleich dazu").

    exists=True (Rejoin in einen laufenden Raum): KEINE Metadaten. LiveKit übernimmt die
    Metadaten eines CreateRoom auch für einen bestehenden Raum; ein Rejoin setzte so eine im
    Call umgestellte Sprache (langswitch.py) auf die Anlage-Sprache zurück (Bug 17.10., ALK2)."""
    body: dict = {"name": room, "departureTimeout": _departure_timeout_s()}
    if exists:
        return body
    meta = json.loads(call_lang.room_metadata(_ROOM_LANG.get(room)) or "{}")
    if room in _AGENT_CALL_ROOMS:
        meta["vh.ac"] = 1
    if room in _ROOM_SOLO:
        meta[solo_mode.META_KEY] = 1 if _ROOM_SOLO[room] else 0
    if meta:
        body["metadata"] = json.dumps(meta, separators=(",", ":"))
    return body


def _dispatch_for_operator(room: str) -> None:
    """Operator-Join (#42): Delta nur nachholen, wenn JETZT ein Mensch im Raum ist. Nach
    dem Auflegen holte ein Operator-Join sonst einen zweiten Delta in einen leeren,
    neu angelegten Raum (Vorfall 09.10. prime-cobalt-spark-WTWN: Geister-Call). Kommt der
    Mensch später, dispatcht sein eigener Token (_issue)."""
    if _room_has_human(room):
        _ensure_agent_dispatched(room, DISPATCH_AGENT_NAME)
    else:
        logger.info("[ensure-dispatch] room=%s operator join without human, no dispatch", room)


def _ensure_agent_dispatched(room: str, agent_name: str = DISPATCH_AGENT_NAME) -> None:
    """Dispatch the worker assigned to this room (live rooms -> live worker)."""
    _dispatch_now(room, _agent_for(room, agent_name))


_FRESH_DISPATCH_NS = 60 * 10**9   # Agent braucht ein paar Sekunden zum Beitreten (#47)
_JOB_JOIN_NS = 20 * 10**9         # so lange darf ein laufender Job brauchen, bis er im Raum sitzt
_ACTIVE_JOB = {"JS_PENDING", "JS_RUNNING", None, ""}


def _job_alive(job: dict, present: set[str] | None, now_ns: int) -> bool:
    """Job zählt als lebend. Vorfall 19.10. cobalt-bold-drift-5Z7D: ein per SIGKILL beendeter
    Worker meldet nie ein Job-Ende, LiveKit führt den Job für immer als JS_RUNNING. Mit
    `present` (Identitäten im Raum) ist ein laufender Job ohne seinen Teilnehmer im Raum tot,
    sobald er älter als _JOB_JOIN_NS ist (ein frischer Job tritt gerade bei)."""
    st = job.get("state") or {}
    if st.get("status") not in _ACTIVE_JOB:
        return False
    if present is None:
        return True
    ident = st.get("participant_identity") or ""
    if ident and ident in present:
        return True
    t = int(st.get("updated_at") or st.get("started_at") or 0)
    return not t or now_ns - t < _JOB_JOIN_NS  # ohne Zeitstempel nicht beurteilbar: lebend


def _dispatch_plan(dispatches: list[dict], agent_name: str, now_ns: int,
                   present: set[str] | None = None) -> tuple[bool, list[str]]:
    """(keep, stale_ids): keep=True wenn ein lebender/frischer Dispatch existiert.
    present: Identitäten im Raum (None = unbekannt, jeder JS_RUNNING-Job zählt)."""
    stale = []
    for d in dispatches:
        if d.get("agent_name") != agent_name:
            continue
        state = d.get("state") or {}
        if not state.get("created_at"):
            return True, []  # nicht beurteilbar -> wie bisher: nie doppelt dispatchen (#47)
        jobs = state.get("jobs") or []
        if any(_job_alive(j, present, now_ns) for j in jobs):
            return True, []
        created = int(state.get("created_at") or 0)
        if not jobs and now_ns - created < _FRESH_DISPATCH_NS:
            return True, []
        stale.append(d.get("id"))
    return False, [x for x in stale if x]


def _dispatch_now(room: str, agent_name: str) -> str:
    """Ensure exactly one `agent_name` worker is dispatched for the room.

    Presence-idempotent (#47): under a per-room lock, ListDispatch first and skip
    CreateDispatch if a matching dispatch already exists. Plain CreateDispatch is
    NOT enough — two near-simultaneous callers (operator invite=1 + user invite-mint)
    both create before either registers, yielding a double agent.
    Returns what happened: "created" | "kept" (live dispatch or Delta present) | "skipped"
    (no keys) | "failed" (CreateDispatch error), so the redispatch log tells the truth."""
    api_key = os.environ.get("LIVEKIT_API_KEY", "")
    api_secret = os.environ.get("LIVEKIT_API_SECRET", "")
    if not api_key or not api_secret:
        return "skipped"
    http_url = _lk_http_url()  # twirp: auf der Box LiveKit lokal

    def _twirp(method: str, payload: dict) -> bytes:
        req = urllib.request.Request(
            f"{http_url}/twirp/livekit.AgentDispatchService/{method}",
            method="POST",
            data=json.dumps(payload).encode(),
            headers={"Authorization": f"Bearer {_lk_admin_jwt(api_key, api_secret, room)}",
                     "Content-Type": "application/json"},
        )
        return urllib.request.urlopen(req, timeout=3).read()

    with _room_lock(room):
        # Invariante: höchstens EIN Delta pro Raum (Vorfall 06.10. cobalt-lumen-brisk-49JW).
        # Wer schon drin sitzt, zählt, egal welcher Worker-Name und welche Farbe.
        parts = _lk_participants(room)  # None = nicht lesbar
        if parts and any(p.get("kind") in (4, "AGENT") for p in parts):
            logger.info("[ensure-dispatch] room=%s already has a voice agent, no dispatch", room)
            return "kept"
        present = {p.get("identity") for p in parts if p.get("identity")} if parts else None
        # already dispatched and alive? skip (closes the race). A dispatch whose
        # job ended (agent left after the idle cap, or its worker was SIGKILLed: job stays
        # JS_RUNNING without its participant) is stale -> delete + recreate,
        # otherwise the agent would never come back into this room.
        try:
            data = json.loads(_twirp("ListDispatch", {"room": room}) or b"{}")
            dispatches = data.get("agent_dispatches", [])
            now_ns = time.time_ns()
            keep, stale = _dispatch_plan(dispatches, agent_name, now_ns, present)
            if keep:
                logger.info("[ensure-dispatch] room=%s live %s dispatch exists, no new one", room, agent_name)
                return "kept"
            for other in {DISPATCH_AGENT_NAME, LIVE_AGENT_NAME, DELTA2_AGENT_NAME} - {agent_name}:   # nie zwei Stimmen
                if _dispatch_plan(dispatches, other, now_ns, present)[0]:
                    logger.warning("[ensure-dispatch] room=%s has a live %s dispatch, no %s",
                                   room, other, agent_name)
                    return "kept"
            for dispatch_id in stale:
                try:
                    _twirp("DeleteDispatch", {"dispatch_id": dispatch_id, "room": room})
                except (urllib.error.URLError, TimeoutError) as e:
                    logger.warning("[ensure-dispatch] delete stale %s: %s", dispatch_id, e)
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            logger.warning("[ensure-dispatch] list %s: %s", room, e)  # fall through to create
        payload = {"room": room, "agent_name": agent_name}
        meta = _agent_metadata(room, agent_name)
        if meta:
            payload["metadata"] = meta
        try:
            _twirp("CreateDispatch", payload)
        except (urllib.error.URLError, TimeoutError) as e:
            logger.warning("[ensure-dispatch] create %s: %s", room, e)
            return "failed"
        return "created"


def _require_human_identity(identity: str) -> None:
    """Menschen-Token nie mit Bot-/Mitschnitt-Identitaet (humans.human_identity_ok): ein Gast mit
    'claude-x' oder 'rec-x' waere weder Mensch noch Agent und hoerte Kanban-Inhalte mit
    (Gegenpruefung 26.10.). 400 "identity reserved" wie bei 'kanban'. Agenten: invite=1."""
    if not humans.human_identity_ok(identity):
        raise ReservedIdentity("identity reserved")


def _log_token_403(grund: str, invite: str) -> None:
    """Warum ein Mensch 403 bekam (Produktentscheidung 10.12.: 6x 403 ohne Grund im Journal). Nur Klassen, nie
    Einladung, Identität oder Raum."""
    logger.warning("token 403 grund=%s kind=%s", grund, invite_kind(invite))


def _mint(room: str, identity: str, invite: str, ttl_seconds: int, *, agent_name: str | None = DISPATCH_AGENT_NAME,
          request: Request | None = None, guest_name: str = "") -> TokenResponse:
    """Mensch per Einladung. `guest_name` (GET /api/token `name`, Produktentscheidung 20.10.): eigenes Label
    eines Gasts ohne Konto-Namen (zweiter Mensch im Call); der Konto-Name gewinnt."""
    _require_human_identity(identity)   # vor jeder Nebenwirkung (agent_call bindet sonst den Zahler)
    verdict = verify_invite(invite, room)
    if not verdict.valid:
        if verdict.reason == "expired":
            # Echt signiert, richtiger Raum, nur zu alt (Host-Einladung 24 h): ist der Raum
            # beendet, 410 wie immer (Seite zeigt "Neuen Call starten"); aktiv bleibt 403.
            _require_active_room(room)
        _log_token_403(reason_enum(verdict.reason), invite)
        raise HTTPException(status_code=403, detail=f"invalid invite: {verdict.reason}")
    try:
        if verdict.kind == "rv":  # Review-Raum (review_room.py): Budget, Tageslimits, Wiederöffnen
            review_room.before_human_join(room, verdict.role)
            _set_room_lang(room, "en")  # vor _issue: dessen _ensure_room legt den Raum an
        elif verdict.kind == "ac":  # Agent ruft an (agent_call.py): wer öffnet, zahlt
            _set_room_lang(room, agent_call.before_human_join(room, verdict.role, request))
    except HTTPException as e:
        if e.status_code == 403:
            _log_token_403("agent_invite" if verdict.kind == "ac" else "review_gate", invite)
        raise
    if verdict.kind == "ac":
        _set_room_solo(room, agent_call.solo_flag(room))
        if len(_AGENT_CALL_ROOMS) > 4000:
            _AGENT_CALL_ROOMS.clear()
        _AGENT_CALL_ROOMS.add(room)
    _adopt_operator_room(room)
    name = _human_name(request) or _clean_label(guest_name) or None
    owner = _is_room_owner(room, request)
    tok = _issue(room, identity, ttl_seconds, agent_name=agent_name, name=name, owner=owner)
    kundenlernen.call_started_commit(room)   # nur nach agent_call.before_human_join gemerkt, sonst nichts
    if owner:   # nur der angemeldete Ersteller bekommt die owner-delegierte Einladung
        tok.agent_invite = mint_owner_invite(room, verdict.exp)
    elif verdict.kind == "ow":   # Inhaber-Link an einen Menschen weitergegeben: der teilt nur klassisch
        tok.agent_invite = mint_invite(room, max(60, verdict.exp - int(time.time())))
    return tok


def _owner_agent_invite(room: str, request: Request | None) -> str | None:
    """Owner-delegierte Einladung für die Raumanlage (host-call, invite-room, live-room), Ablauf
    wie der Einladungslink (CALL_LEASE_S). Nur für den angemeldeten Ersteller, sonst None."""
    if not _is_room_owner(room, request):
        return None
    return mint_owner_invite(room, int(time.time()) + CALL_LEASE_S)


def _is_room_owner(room: str, request: Request | None) -> bool:
    """Tritt der ERSTELLER des Raums bei? (angemeldet, Konto = db.room_creator, Produktentscheidung 26.10.:
    ein Gast, der mit eigenem Guthaben zahlt, wird dadurch nie Inhaber). Dann trägt der Token
    vh.owner=1 (voiceauth.py: nur der Owner setzt Karten per Stimme). Anonym erstellter Raum,
    kein Login oder Fehler -> False (nie raten)."""
    if request is None:
        return False
    try:
        acc = billing_routes.logged_in_account(request)
        if not acc:
            return False
        return acc == kanban_account.account_for_room(room)   # Ersteller-Konto, eine Quelle
    except Exception as e:  # noqa: BLE001
        logger.warning("[token] owner check: %s", type(e).__name__)
        return False


def _room_mode(room: str) -> str:
    return "live" if _agent_for(room) == LIVE_AGENT_NAME else "normal"


def _room_has_payer(room: str) -> bool:
    """Weiß der Worker, wer diesen Raum zahlt? Gratis-Eintrag (auch exempt), Wallet-
    Bindung, oder Gratis-Kontingent des Modus aus (dann läuft er wie früher ungezählt).
    Lesefehler -> False (fail-closed, wie der Worker)."""
    mode = _room_mode(room)
    if not freetier.enabled(mode):
        return True
    try:
        return (freetier.room_keys(room) is not None or billing_routes.db.room_binding(room) is not None
                or review_room.is_review_room(room))  # eigener Kostentopf (review_room.py)
    except Exception as e:  # noqa: BLE001
        logger.error("[free] payer lookup room=%s failed: %s", room, e)
        return False


def _adopt_operator_room(room: str) -> None:
    """Gültige HMAC-Einladung für einen Normal-Raum, den der Server nie angelegt hat:
    die hat nur ausgestellt, wer INVITE_SECRET hält (call-starten, `agent.cli invite`),
    also ein Operator. Raum als exempt merken, sonst lehnt der Worker ihn seit PR #93
    ab (fail-closed auch im Normalmodus). Server-Räume (host-call, invite-room,
    live-room) haben ihren Eintrag schon und bleiben unverändert; Live-Räume ohne
    Eintrag bleiben abgelehnt."""
    if _room_mode(room) != "normal" or _room_has_payer(room):
        return
    try:
        if freetier.register_room_if_absent(room, "normal"):
            logger.info("[free] operator room=%s adopted via HMAC invite (exempt)", room)
    except Exception as e:  # noqa: BLE001
        logger.error("[free] adopt room=%s failed: %s", room, e)


# Raum-Owner (Produktentscheidung 22.10., Sicherheitsdesign Delta-Werkzeuge): wer den Raum anlegt (host-call,
# invite-room, live-room) bzw. mit dessen Konto beitritt. Signiertes Token-Attribut.
_OWNER_ATTRS = {"vh.owner": "1"}


def _owner_attrs(room: str) -> dict[str, str]:
    """vh.owner=1 plus Konto-Tag des Ersteller-Kontos (kanban_account): der Worker schickt
    delta.kanban nur an Menschen, deren Tag zum Raumkonto passt. Anonym erstellt: nur vh.owner=1
    (voiceauth wie vor K2), kein Kanban."""
    acc = kanban_account.account_for_room(room)
    return {**_OWNER_ATTRS, kanban_account.ATTR_OWNER_ACCT: kanban_account.tag(acc)} if acc else dict(_OWNER_ATTRS)


def _human_name(request: Request | None) -> str | None:
    """Anzeigename des angemeldeten Kontos dieses Browsers (accounts.display_name) oder None.
    Wird beim Token zum LiveKit-Namen des Menschen: Delta (Teilnehmerliste), Agenten
    (peers, Anrede) und decision.by zeigen ihn; ohne Namen heißt der Mensch "Gast"."""
    if request is None:
        return None
    try:
        return billing_routes.db.display_name(billing_routes.logged_in_account(request))
    except Exception as e:  # noqa: BLE001  der Name ist nie ein Grund, keinen Token zu geben
        logger.warning("[token] display_name: %s", type(e).__name__)
        return None


def _issue(room: str, identity: str, ttl_seconds: int, *, agent_name: str | None = DISPATCH_AGENT_NAME,
           name: str | None = None, owner: bool = False) -> TokenResponse:
    """Mint + dispatch for an already-authorized room. Skips invite verification —
    callers must have authorized the room themselves (HMAC invite, or a
    server-generated fresh slug in the host-call path). `owner`: Token trägt das signierte
    Attribut vh.owner=1 (Raum-Owner, voiceauth.py; der Browser kann es nicht selbst setzen)."""
    api_key = os.environ.get("LIVEKIT_API_KEY")
    api_secret = os.environ.get("LIVEKIT_API_SECRET")
    livekit_url = os.environ.get("LIVEKIT_URL", "wss://rtc.voicehook.ai")
    _require_human_identity(identity)   # _issue = Mensch (host-call, Einladung, Live-Raum)
    if not api_key or not api_secret:
        raise HTTPException(status_code=503, detail="server missing LiveKit credentials")
    _require_active_room(room)
    _ensure_room(room)
    _note_human_token(room)  # _issue = Mensch (host-call, Einladung, Live-Raum)
    if agent_name:
        agent_name = _agent_for(room, agent_name)  # Live-Räume -> Live-Worker
    token = mint_livekit_token(
        api_key=api_key, api_secret=api_secret,
        room=room, identity=identity, ttl_seconds=ttl_seconds,
        agent_name=agent_name, agent_metadata=_agent_metadata(room, agent_name), name=name or None,
        attributes=_owner_attrs(room) if owner else None,
    )
    # Fire explicit dispatch off the request path so the token returns fast
    # even if LK is slow; the agent shows up shortly after the participant
    # connects. Threading (not asyncio) to avoid event-loop coupling with the
    # sync FastAPI route handler.
    if agent_name:
        threading.Thread(
            target=_ensure_agent_dispatched, args=(room, agent_name), daemon=True
        ).start()
    return TokenResponse(token=token, url=livekit_url, room=room, identity=identity)


@app.post("/api/token", response_model=TokenResponse)
def issue_token(req: TokenRequest, request: Request) -> TokenResponse:
    """Mint a LK JWT — POST flow, HMAC invite required. Auto-dispatches voice-ai.

    Bindet NIE einen Raum an ein Wallet (Review 01.10.): zahlen tut nur, wer den Raum
    über host-call / live-room anlegt, nie ein Gast, der per Einladung beitritt. Ausnahme
    agent_call (Einladung "ac:h"): dort gibt es keinen Anleger, wer öffnet, zahlt."""
    return _mint(req.room, req.identity, req.invite, req.ttl_seconds, request=request)


_LABEL_MAX = 64


def _require_operator_invite() -> bool:
    """VH_REQUIRE_OPERATOR_INVITE=1: Operator-Join ohne HMAC-Einladung hart ablehnen.
    Default 0 (Übergangsfrist für alte CLIs), nach 1 bis 2 Tagen auf 1 stellen."""
    return os.environ.get("VH_REQUIRE_OPERATOR_INVITE", "0").strip() == "1"


def _operator_invite_gate(room: str, identity: str, op_invite: str, *, owner_key: bool = False) -> None:
    """Operator-Join (invite=1) nur mit echter HMAC-Einladung für genau diesen Raum.
    Ungültige Signatur: immer 403. Fehlende: laut loggen, mit Flag 403. Ausnahme `owner_key`: ein
    eigener Agent weist sich mit dem Schlüssel genau des Raumkontos aus (vhak_ bzw. Rechner vhdv_ oder
    angemeldetes Konto); das ist mindestens so stark wie eine Einladung (Team 10.11.: der Kundenserver
    hat nach connect nur den Geräteschlüssel, keinen Link)."""
    if not op_invite and owner_key:
        logger.info("operator join with owner key room=%s identity=%s", room, _clean_label(identity))
        return
    if op_invite:
        verdict = verify_invite(op_invite, room)
        if not verdict.valid:
            raise HTTPException(status_code=403, detail=f"invalid invite: {verdict.reason}")
        if verdict.kind == "rv":  # Review-Raum: Tageslimit, 409 solange kein Mensch ihn geöffnet hat
            review_room.before_operator_join(room)
        elif verdict.kind == "ac":  # Agent ruft an: 409 bis der Mensch öffnet, 410 verfallen
            agent_call.before_operator_join(room)
        return
    if _require_operator_invite():
        raise HTTPException(status_code=403, detail="operator invite required")
    logger.warning("legacy operator join without invite room=%s identity=%s",
                   room, _clean_label(identity))


def clean_label(v: str) -> str:
    """Operator self-report → safe display string: printable only, collapsed whitespace
    (uncapped; the chip label limit is checked by the caller, chip.check_label)."""
    v = "".join(" " if ch.isspace() else ch for ch in (v or "") if ch.isspace() or ch.isprintable())
    return " ".join(v.split())


def _clean_label(v: str) -> str:
    """clean_label capped at _LABEL_MAX chars (the chip ellipsizes further)."""
    return clean_label(v)[:_LABEL_MAX]


# Modell -> Anzeigename des Herstellers (Produktentscheidung 06.10.: DeepSeek nannte sich "Claude",
# weil die SKILL.md "name":"Claude" fest im Beispiel hatte). Passt `model` zu keinem
# Claude-Modell, aber `name` enthält "Claude", wird umbenannt statt abgelehnt.
_FOREIGN_MODELS: tuple[tuple[re.Pattern, str], ...] = tuple(
    (re.compile(pat, re.IGNORECASE), label) for pat, label in (
        (r"^deepseek", "DeepSeek"),
        (r"^(gpt|chatgpt|o[1-9](\b|-|$)|openai)", "GPT"),
        (r"^gemini", "Gemini"),
        (r"^(llama|meta-llama)", "Llama"),
        (r"^(mistral|mixtral|codestral|magistral|devstral)", "Mistral"),
        (r"^(qwen|qwq)", "Qwen"),
        (r"^grok", "Grok"),
        (r"^(kimi|moonshot)", "Kimi"),
        (r"^glm", "GLM"),
        (r"^(command|cohere)", "Cohere"),
        (r"^phi-?\d", "Phi"),
    )
)


def operator_display_name(name: str, model: str) -> str:
    """Name aus der Selbstauskunft, ausser er behauptet "Claude" bei fremdem Modell:
    dann der Herstellername des Modells (z. B. name "Claude", model "deepseek-v3" ->
    "DeepSeek"). Herstellerpräfix wie "deepseek/deepseek-v3" wird ignoriert."""
    if "claude" not in (name or "").lower():
        return name
    m = (model or "").strip().lower()
    m = m.rsplit("/", 1)[-1] if "/" in m else m
    if not m or "claude" in m:
        return name
    for pat, label in _FOREIGN_MODELS:
        if pat.search(m):
            logger.warning("operator name %r passt nicht zu model %r -> %r", name, model, label)
            return label
    return name


TRANSPORTS = ("cli", "bridge", "mcp")


def operator_transport(*, via_http: bool, surface: str = "") -> str:
    """Wie ein Operator verbunden ist, vom Server gemessen, nie Selbstauskunft (Produktentscheidung 19.10.).

    via_http: /api/token kam als echter HTTP-Request -> der Aufrufer verbindet sich selbst
    per WebRTC mit LiveKit (voicehook-agent CLI) -> "cli". Sonst hat der Server den Token
    für eine eigene Bridge-Session geholt (bridge_routes.join_session / bridge_restore):
    surface "mcp" (Einstieg /mcp) -> "mcp", alles andere (/api/bridge/*, auch CLI
    --transport bridge) -> "bridge". Landet als LiveKit-Attribut vh.transport im JWT; der
    Token gewährt kein canUpdateOwnMetadata, der Client kann es also nicht ändern."""
    if via_http:
        return "cli"
    return "mcp" if surface == "mcp" else "bridge"


def operator_attrs(*, name: str = "", model: str = "", username: str = "",
                   voice: str = "", transport: str = "",
                   status_every: int | None = None,
                   cli: str | None = None) -> tuple[str, dict[str, str]]:
    """LiveKit-Attribute eines Operators (vh.role/name/model/voice/user/transport/cli), eine Quelle für
    den Join (issue_token_get) und den Restore nach Neustart (bridge_restore_token):
    eine wiederhergestellte Bridge-Session behält so Anzeigename, Modell und Stimme."""
    op_model = _clean_label(model)
    op_name = operator_display_name(_clean_label(name), op_model)
    attrs = {"vh.role": "agent"}
    if transport in TRANSPORTS:
        attrs["vh.transport"] = transport
    if op_name:
        attrs["vh.name"] = op_name
    if op_model:
        attrs["vh.model"] = op_model
    from .opvoice import normalize_voice  # noqa: PLC0415

    op_voice = normalize_voice(_clean_label(voice))
    if op_voice:
        attrs["vh.voice"] = op_voice
    op_user = _clean_label(username)
    if op_user:
        attrs["vh.user"] = op_user
    from .statustakt import join_every_mode  # noqa: PLC0415

    if join_every_mode(status_every) is not None:  # Takt-Vorgabe des Agenten (Sekunden, 0 = aus)
        attrs["vh.status_every"] = str(status_every)
    if cli:  # CLI-Version (X-VH-CLI): das Decision Board zeigt "Update verfügbar" (version.py)
        attrs["vh.cli"] = cli
    return op_name, attrs


GUEST_HINT = "full access: the owner's agent link or an agent key"


def _ac_operator_invite(op_invite: str, room: str) -> bool:
    """Einladung, mit der ein Agent den Anrufer-Platz bekommen kann, für genau diesen Raum: die
    Agenten-Einladung aus create_call (Art "ac", Rolle "o") oder die klassische Einladung eines auf der
    Startseite gestarteten Calls (Art ""). Ob es den Platz gibt, entscheidet bridge_routes._caller_agent."""
    if not op_invite:
        return False
    try:
        verdict = verify_invite(op_invite, room)
        return bool(verdict.valid and ((verdict.kind == "ac" and verdict.role == "o") or verdict.kind == ""))
    except Exception as e:  # noqa: BLE001
        logger.warning("[token] ac invite check: %s", type(e).__name__)
        return False


@app.get("/api/token", response_model=TokenResponse)
def issue_token_get(
    room: str, identity: str = "", invite: str = "", ttl_seconds: int = 3600,
    name: str = "", model: str = "", op_invite: str = "", username: str = "",
    voice: str = "", request: Request = None,  # type: ignore[assignment]  (FastAPI setzt sie; Bridge ruft ohne)
    label: str = "", bridge_surface: str = "",
    status_every: int | None = None,
) -> TokenResponse:
    """Route GET /api/token (Doku: operator_token_get). Eigener Agent des Inhabers (Kanban,
    Schnittstellen 10d): nur mit `Authorization: Bearer vhak_...` des Kontos, dem der Raum
    gehört; nie aus einem Query-Parameter.

    Anrufer-Platz für die CLI (Karte XXXXXXXX, wie der Bridge-Join, #1085/#1088): `identity` darf fehlen,
    wenn `op_invite` die Agenten-Einladung aus create_call für genau diesen Raum ist; dann würfelt der
    Server sie und gibt sie zurück. Sonst 422 wie bisher. Ist der Join nicht der eigene Agent des Inhabers,
    entscheidet bridge_routes._caller_agent über den einen Platz des Raums: gewürfelte Identität wie im
    Bridge-Join; mitgebrachte Identität nur als Wiederbeitritt des gespeicherten Halters mit gültiger
    Einladung. Der Parameter caller_agent ist über HTTP nie setzbar."""
    rolled = False
    if not identity:
        if invite != "1" or not _ac_operator_invite(op_invite, room):
            raise HTTPException(status_code=422, detail="identity required")
        from . import bridge_routes  # noqa: PLC0415

        identity, rolled = bridge_routes.rolled_identity(label, name, model), True
    claim = None
    if invite == "1" and _ac_operator_invite(op_invite, room):
        from . import bridge_routes  # noqa: PLC0415

        def claim() -> str:   # läuft in operator_token_get nach allen Prüfungen, nie für den eigenen Agenten
            return bridge_routes._caller_agent(room, identity, op_invite, own_identity=not rolled, replaced=[],
                                               rejoin=not rolled)
    return operator_token_get(
        room=room, identity=identity, invite=invite, ttl_seconds=ttl_seconds, name=name, model=model,
        op_invite=op_invite, username=username, voice=voice, request=request, label=label,
        bridge_surface=bridge_surface, status_every=status_every, caller_claim=claim)


def owner_invite_account(op_invite: str, room: str) -> str | None:
    """(d) Owner-delegierte Einladung ("ow", nur für den angemeldeten Inhaber gemintet) für genau
    diesen Raum, gültig -> Ersteller-Konto des Raums, sonst None. Klassische Einladungen nie."""
    if not op_invite:
        return None
    try:
        verdict = verify_invite(op_invite, room)
        if not (verdict.valid and verdict.kind == "ow"):
            return None
        return kanban_account.account_for_room(room) or None
    except Exception as e:  # noqa: BLE001
        logger.warning("[token] owner invite check: %s", type(e).__name__)
        return None


def owner_agent_account(request: Request | None, room: str, *, trusted: bool = False,
                        op_invite: str = "") -> str | None:
    """Konto, dessen eigener Agent dieser Join ist (Schnittstellen 10e), sonst None. Immer das
    Ersteller-Konto des Raums (kanban_account.account_for_room, eine Quelle, nie der Zahler): (a) Join angemeldet
    als dieses Konto (wie _is_room_owner), (b) Agenten-Schlüssel `vhak_` genau dieses Kontos im
    Header Authorization, (c) `trusted`: Bridge hat den Schlüssel selbst geprüft, (d) `op_invite`
    ist eine owner-delegierte Einladung ("ow") für genau diesen Raum (der Inhaber hat den Link
    seinem Agenten gegeben, owner_invite_account). Fehler -> None."""
    try:
        acc = kanban_account.account_for_room(room)
        if not acc:
            return None
        if trusted:
            return acc
        if owner_invite_account(op_invite, room) == acc:
            return acc
        if request is None:
            return None
        if _is_room_owner(room, request):
            return acc
        auth = request.headers.get("authorization", "")
        tok = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if agent_keys.is_key(tok):   # vhak_ oder Rechner vhdv_ (Geräte-Login)
            hit = agent_keys.lookup(tok)
            if hit and hit[0] == acc:
                return acc
    except Exception as e:  # noqa: BLE001
        logger.warning("[token] owner agent check: %s", type(e).__name__)
    return None


JOIN_KEY_LIMIT, JOIN_KEY_WINDOW = 120, 600   # = account_routes.ACCOUNT_LIMIT/WINDOW (bestehende Werte)


def _room_key_header(request: Request | None, room: str) -> bool:
    """Ausnahme vom Einladungs-Gate (#927, Review Team 10.11.): NUR ein Schlüssel im Header Authorization
    (vhak_ bzw. Rechner vhdv_) genau des Raumkontos, nie eine Cookie-Session (sonst könnte ein Cross-Site-GET
    mit bekanntem Slug Tokens erzeugen und Voice-AI starten). Rate-Limit je Schlüssel und Raum; darüber 429."""
    if request is None:
        return False
    auth = request.headers.get("authorization", "")
    tok = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not tok or not agent_keys.is_key(tok):
        return False
    acc = kanban_account.account_for_room(room)
    hit = agent_keys.lookup(tok)
    if not acc or not hit or hit[0] != acc:
        return False
    from . import style_routes  # noqa: PLC0415

    kid = agent_keys.key_id(tok, acc) or tok[:12]
    if not style_routes._rate_ok(f"joinkey:{kid}:{room}", JOIN_KEY_LIMIT, JOIN_KEY_WINDOW):
        raise HTTPException(status_code=429, detail="too many joins with this key")
    return True


def _owner_key_header(request: Request | None, account: str) -> str | None:
    """Kennung des vhak_-Schlüssels genau dieses Kontos im Header Authorization des Joins
    (/api/token der CLI), sonst None. Fehler -> None."""
    if request is None:
        return None
    try:
        auth = request.headers.get("authorization", "")
        tok = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        return agent_keys.key_id(tok, account)
    except Exception as e:  # noqa: BLE001
        logger.warning("[token] owner key check: %s", type(e).__name__)
        return None


# Der Nachsatz gilt dem eigenen Wiederbeitritt: direkt nach einem Neustart des Servers kennt die Registry die
# alte Bridge-Sitzung nicht mehr, der Teilnehmer steht aber noch einige Sekunden in der Liste (Review).
IDENTITY_IN_USE = ("identity in use by another participant; if it was your own earlier session, "
                   "retry in a few seconds or join without an explicit identity")


def _require_identity_not_taken(room: str, identity: str, kid: str | None,
                                released: tuple[str, ...] = (), *, bridge: bool = False,
                                account: bool = False) -> None:
    """409, wenn ein Agenten-Join die Identität eines ANWESENDEN Teilnehmers übernehmen würde, der ihm
    nicht gehört (Befund Team 08.12., Karte XXXXXXXX). LiveKit trennt bei gleicher Identität den
    bisherigen Teilnehmer: wer eine Agenten-Einladung hatte, konnte so den Menschen oder einen eigenen
    Agenten des Inhabers aus dem Call werfen.

    Abgewiesen wird genau zweierlei, geprüft an der echten Teilnehmerliste und an serverseitig
    signierten Merkmalen, nie am Namen allein:
      - die Identität gehört einem anwesenden Teilnehmer, der KEIN über eine Einladung beigetretener Agent
        ist (kein serverseitig gesetztes vh.role=agent, oder LiveKit-Art AGENT): Mensch, Worker (Delta),
        Mitschnitt;
      - die Identität gehört einem anwesenden Agenten, der mit einem Agenten-Schlüssel beigetreten ist
        (vh.owner_kid), und dieser Join weist nicht denselben Schlüssel vor.
      - die Identität gehört einem anwesenden eigenen Agenten des Inhabers ohne Schlüssel-Kennung
        (vh.owner_agent: MCP, Bridge, ow-Einladung) und dieser Join weist das Konto des Raums nicht nach
        (`account`); oder dem Anrufer-Agenten eines Raums ohne Konto (vh.caller_agent), dann immer
        (Review #1087: beide tragen nie vh.owner_kid);
      - Bridge-Join (`bridge`): JEDE anwesende Identität. Eigene Bridge-Sitzungen gleicher Identität hat
        der Server vorher selbst beendet (`released`); was dann noch anwesend ist, gehört einem anderen.
    Unverändert erlaubt: Wiederbeitritt mit einer Identität, die niemand hält, die der Server in diesem
    Join selbst freigegeben hat (`released`, ersetzte Bridge-Sitzung) oder, nur auf dem CLI-Weg, die ein
    Agent OHNE Schlüssel hält (die CLI startet mit derselben Identität neu; das ist ohne Nachweis nicht
    von einer Übernahme zu trennen, offener Rest). Teilnehmerliste nicht lesbar: kein Abweisen, laut loggen (ein Ausfall der
    Liste darf keinen Agenten aussperren)."""
    parts = _lk_participants(room)
    if parts is None:
        logger.warning("[token] identitäts-prüfung: teilnehmerliste nicht lesbar, join erlaubt")
        return
    cur = next((p for p in parts if str(p.get("identity") or "") == identity), None)
    if cur is None or identity in released:
        return
    attrs = cur.get("attributes") if isinstance(cur.get("attributes"), dict) else {}
    if attrs.get("vh.role") != "agent" or humans.is_system_kind(cur.get("kind")):
        art = "mensch" if humans.is_human(identity, cur.get("kind"), attrs) else "system"
        logger.warning("[token] identität eines anwesenden teilnehmers abgelehnt art=%s room=%s", art, room)
        raise HTTPException(status_code=409, detail=IDENTITY_IN_USE)
    if bridge:
        logger.warning("[token] bridge: identität eines anwesenden teilnehmers abgelehnt room=%s", room)
        raise HTTPException(status_code=409, detail=IDENTITY_IN_USE)
    held = str(attrs.get(kanban_account.ATTR_OWNER_KID) or "")
    own_no_key = not held and str(attrs.get(kanban_account.ATTR_OWNER_AGENT) or "") == "1" and not account
    if own_no_key or str(attrs.get("vh.caller_agent") or "") == "1":   # CALLER_ATTR (deltaroute, #1085)
        logger.warning("[token] identität eines eigenen oder anrufer-agenten abgelehnt room=%s", room)
        raise HTTPException(status_code=409, detail=IDENTITY_IN_USE)
    if held and held != (kid or ""):
        logger.warning("[token] identität eines agenten mit schlüssel abgelehnt room=%s", room)
        raise HTTPException(status_code=409, detail=IDENTITY_IN_USE)


def operator_token_get(
    room: str, identity: str, invite: str = "", ttl_seconds: int = 3600,
    name: str = "", model: str = "", op_invite: str = "", username: str = "",
    voice: str = "", request: Request | None = None,
    label: str = "", bridge_surface: str = "",
    status_every: int | None = None, owner_agent: bool = False, caretaker: bool = False,
    released: tuple[str, ...] = (), caller_agent: bool = False, caller_konto: bool = False,
    caller_claim: Callable[[], str] | None = None,
) -> TokenResponse:
    """GET-flavor compat for voicehook-agent CLI (v3 protocol).

    The CLI passes `invite=1` for operator peers — a plain join token (no
    `roomConfig.agents` claim, so the JOIN itself won't dispatch). But the room
    may be agentless (the human entered via a path that never dispatched), and a
    non-developer operator can't be expected to know it must hand-trigger a
    dispatch (#42). So on every invite=1 join we also fire an explicit, idempotent
    CreateDispatch for voice-ai — LK dedups, so it's a no-op if one is already
    assigned. Net: any operator join guarantees voice-ai is in the room, automatically.
    Otherwise we require a real HMAC invite.

    `name` / `model` (operator self-report, CLI --name/--model) land in the JWT
    as LK `name` + `attributes` (vh.role/vh.name/vh.model) so the web presence
    chip can show "Claude · opus-5.5" instead of a guessed brand. Optional —
    older CLIs without them still get a plain token. `username` (CLI --username,
    optional) lands as `vh.user`: the worker puts it into Delta's core
    ("Der Nutzer heißt ...").

    `op_invite` (Paket 7): die echte HMAC-Einladung aus der Einladungs-URL. Ohne sie
    konnte jeder, der nur den Raumnamen kennt, als Agent beitreten und das
    Transkript mitlesen. Ungültig -> immer 403. Fehlt sie (alte CLI), siehe
    _operator_invite_gate: Übergangsfrist per VH_REQUIRE_OPERATOR_INVITE.

    `label` (09.10.): Chip-Text, ersetzt `name` (Alias bleibt); höchstens
    chip.LABEL_MAX Grapheme, sonst 422. Der Chip zeigt nur noch "[Emoji ]Label".

    `voice` (CLI --voice, Bridge-Join, optional): Wunschstimme im Normal-Modus,
    Chirp3-HD-Kurzname ("Puck") oder voller Name -> `vh.voice` (normalisiert);
    ungültig wird still weggelassen (opvoice.normalize_voice).

    `bridge_surface` (19.10.): nur für den direkten Aufruf der Bridge ("http"/"mcp"), ergibt
    vh.transport (operator_transport). Über HTTP wird er ignoriert: wer /api/token selbst
    holt, verbindet sich selbst per WebRTC und ist immer "cli".

    `owner_agent` (nur interne Aufrufer, Bridge-Join mit geprüftem Agenten-Schlüssel) bzw. der
    Header `Authorization: Bearer vhak_...` des Raum-Kontos: Token trägt vh.owner_agent=1, der
    Agent zählt als eigener Agent des Inhabers (Konto-Kanban, Schnittstellen 10d). Ebenso ein
    `op_invite` mit owner-delegierter Einladung "ow" (nur für den angemeldeten Inhaber gemintet,
    owner_invite_account); die klassische Einladung gibt das nie.

    `caretaker` (nur intern, device_routes.py): Hausmeister eines verbundenen Rechners; Token
    trägt vh.caretaker=visible|hidden (VOICEHOOK_CARETAKER_VISIBLE), Seite und Worker blenden
    ihn bei hidden aus (kein Chip, keine eigene Spalte, spricht nie).

    `status_every` (Bridge-/MCP-Join, optional, 19.10.): Takt der Statusansagen in Sekunden
    (0 = nur auf Frage, 10..59 oder volle Minuten bis 3600) -> `vh.status_every`; der Worker
    nimmt ihn als Vorgabe, solange der Mensch im Regler nichts gewählt hat.
    """
    if invite == "1":
        if request is not None:  # None: Bridge ruft direkt auf und prüft selbst (cliversion.py)
            cliversion.require_supported(request.headers)  # 426 nur für X-VH-CLI < cli_min
        if label.strip():
            try:
                name = chip.check_label(clean_label(label))
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e)) from None
        _operator_invite_gate(room, identity, op_invite, owner_key=_room_key_header(request, room))
        # Solo-Raum: weitere Agenten sind erlaubt (Produktentscheidung 20.10.), jeder mit eigener Stimme (solo.py)
        api_key = os.environ.get("LIVEKIT_API_KEY")
        api_secret = os.environ.get("LIVEKIT_API_SECRET")
        livekit_url = os.environ.get("LIVEKIT_URL", "wss://rtc.voicehook.ai")
        if not api_key or not api_secret:
            raise HTTPException(status_code=503, detail="server missing LiveKit credentials")
        _require_active_room(room)  # bekannter Slug allein startet keinen bezahlten Call
        _require_human_for_operator(room)  # 409: Raum ohne je einen Menschen (04.10./12.10.)
        _ensure_room(room)
        transport = operator_transport(via_http=request is not None, surface=bridge_surface)
        # Konto-Kanban (kanban-schnittstellen.md 10d): eigener Agent nur, wenn der Join selbst das
        # angemeldete Konto des Raums vorweist (wie vh.owner der Menschen); Bridge/MCP ohne Request
        # und Gast-Einladungen bleiben fremd (fail-closed). Agenten-Schlüssel vhak_: K3.
        op_name, attrs = operator_attrs(name=name, model=model, username=username, voice=voice,
                                        transport=transport, status_every=status_every,
                                        cli=cliversion.client_version(request.headers) if request is not None else None)
        acc = owner_agent_account(request, room, trusted=owner_agent, op_invite=op_invite)
        if not caretaker:   # Hausmeister: Identität vergibt der Server selbst (device_routes)
            _require_identity_not_taken(
                room, identity, _owner_key_header(request, acc) if acc and not owner_agent else None, released,
                bridge=request is None, account=bool(acc))
        # Anrufer-Platz erst HIER belegen (nur interne Aufrufer geben caller_claim mit): Einladung, Raum,
        # Mensch im Raum und Identität sind geprüft. Vorher belegt blieb der Platz nach einem 403/409 bis zu
        # agent_call.CALLER_GRACE_S an einer Identität hängen, die nie beitritt (Hinweis zu #1111).
        if caller_claim is not None and not acc and not caretaker:
            kind = caller_claim()
            caller_agent, caller_konto = bool(kind), kind == "konto"
        if acc:
            attrs.update(kanban_account.owner_attrs(acc))   # signiert, der Client kann es nicht setzen (10d)
            kid = None if owner_agent else _owner_key_header(request, acc)
            if kid:   # CLI mit Schlüssel (Entscheidung 28): Konto-Tag und Schlüssel-Kennung, signiert
                attrs[kanban_account.ATTR_OWNER_KEY] = kanban_account.tag(acc)
                attrs[kanban_account.ATTR_OWNER_KID] = kid
                ttl_seconds = min(ttl_seconds, kanban_account.OWNER_KEY_TTL_S)   # GET /api/token: bis 86400
        if caller_agent and not acc:   # nur intern (Bridge-Join, agent_call.claim_caller), nie neben owner
            from .deltaroute import CALLER_ATTR  # noqa: PLC0415

            attrs[CALLER_ATTR] = "1"
            if caller_konto:   # Raum mit Konto: der Worker schickt ihm dann nur Wortlaut der Person
                from .deltaroute import CALLER_KONTO_ATTR  # noqa: PLC0415

                attrs[CALLER_KONTO_ATTR] = "1"
        if caretaker:   # Hausmeister eines verbundenen Rechners (device_routes.py), nur intern
            from . import device_routes  # noqa: PLC0415

            attrs.update(device_routes.caretaker_attrs())
        token = mint_livekit_token(
            api_key=api_key, api_secret=api_secret,
            room=room, identity=identity, ttl_seconds=ttl_seconds,
            agent_name=None, name=op_name or None, attributes=attrs,
        )
        # auto-ensure voice-ai is present (presence-idempotent) — see docstring (#42).
        # Nur für Räume, deren Zahler der Worker kennt (PR #93): ein neuer, selbst
        # ausgedachter Slug startet keinen Gratis-Agent mehr; der Operator kann den
        # Raum betreten, voice-ai kommt erst mit dem Gastgeber (host-call/invite-room
        # oder HMAC-Link) dazu.
        if not caretaker:   # der Hausmeister ist kein Agent des Nutzers: kein Funnel, kein Gründer-Bonus
            funnel_store.mark(room, "agent")  # Funnel: externer Agent tritt bei (nur etikettierte Räume)
            # dazu die Art, als die er beitritt (serverseitig entschieden): eigener, Anrufer-Agent oder Gast
            funnel_store.mark(room, "agent_owner" if acc else "agent_caller" if caller_agent else "agent_guest")
            billing_routes.note_agent_join(room)  # Gründer-Bonus: erster Agent-Raum des Kontos (Karte danach)
            kundenlernen.agent_joined(room, kind=transport, owner_agent=bool(acc),
                                      has_owner_key=bool(acc and (owner_agent or kid)))
        if _room_has_payer(room):
            threading.Thread(
                target=_dispatch_for_operator, args=(room,), daemon=True
            ).start()
        else:
            logger.warning("[free] operator join room=%s has no payer, no dispatch", room)
        resp = TokenResponse(token=token, url=livekit_url, room=room, identity=identity)
        if not caretaker:   # als was der Server diesen Agenten führt (Gäste: nur guest + fester Hinweis)
            is_caller = bool(caller_agent and not acc)
            resp.owner_agent, resp.caller_agent = bool(acc), is_caller
            if is_caller:
                resp.caller_scope = "last_sentence" if caller_konto else "question"
            resp.guest = not acc and not is_caller
            if resp.guest:
                resp.hint = GUEST_HINT
        return resp
    return _mint(room, identity, invite, ttl_seconds, request=request, guest_name=name or label)


def bridge_restore_token(room: str, identity: str, *, name: str = "", model: str = "",
                         username: str = "", voice: str = "", surface: str = "http",
                         ttl_seconds: int = 3600) -> TokenResponse:
    """Operator-Token für eine Bridge-Session, die einen Neustart von voicehook-http
    überlebt hat (bridge_store). Die Einladung wurde beim ursprünglichen Join geprüft;
    gespeichert ist nur der Hash des Session-Tokens, nie die Einladung. Darum hier:
    beendeter Raum -> 410 (nie wiederbeleben), kein Mensch / Raum weg -> 409, KEIN
    CreateRoom und KEIN Dispatch (Delta sitzt schon im Raum; fehlt er, holt ihn der
    Re-Dispatch-Wächter mit der gespeicherten Raum-Art)."""
    api_key = os.environ.get("LIVEKIT_API_KEY")
    api_secret = os.environ.get("LIVEKIT_API_SECRET")
    livekit_url = os.environ.get("LIVEKIT_URL", "wss://rtc.voicehook.ai")
    if not api_key or not api_secret:
        raise HTTPException(status_code=503, detail="server missing LiveKit credentials")
    _require_active_room(room)
    _require_human_for_operator(room)
    op_name, attrs = operator_attrs(name=name, model=model, username=username, voice=voice,
                                    transport=operator_transport(via_http=False, surface=surface))
    token = mint_livekit_token(api_key=api_key, api_secret=api_secret, room=room, identity=identity,
                               ttl_seconds=ttl_seconds, agent_name=None, name=op_name or None,
                               attributes=attrs)
    return TokenResponse(token=token, url=livekit_url, room=room, identity=identity)


# ----- host-call: start a fresh call without an invite (#20) --------------
# The invite gate (#52 fix) protects EXISTING rooms — a leaked slug must not let
# strangers publish into your room. Starting a NEW room is different: there is no
# room to protect yet. So the server generates the slug itself (the caller cannot
# target an existing room → no hijack) and mints directly. Quota-abuse throttling
# is a stopgap per-IP limit here; the real gate is the free-tier wallet (#17-19).

_HOST_HITS: dict[str, list[float]] = {}
_HOST_LIMIT = 5          # calls
_HOST_WINDOW = 600       # seconds (per IP)


def _client_ip(request: Request) -> str:
    """Client-IP hinter Caddy (letztes X-Forwarded-For-Element), siehe billing_routes.client_ip."""
    return billing_routes.client_ip(request)


@app.get("/api/free/remaining")
def free_remaining(request: Request) -> dict:
    """Gratis-Rest heute für diesen Browser (X-Anon-Id) und diese IP, gezählt wie bei
    host-call / live-room (das knappere Merkmal gilt), Normal und Live gemeinsam.
    Nur lesen, nie buchen. Gratis aus -> enabled false, eur_left 0."""
    return {"enabled": freetier.enabled(), **_free_info(request)}


def _free_info(request: Request) -> dict:
    """{eur_left, eur_per_day[, exempt]} für /api/me und /api/free/remaining, aus
    freetier.free_state: dieselbe Rechnung wie Raumanlage (402) und Worker."""
    acc = billing_routes.request_account(request)
    keys = freetier.identity_keys(request.headers.get(freetier.ANON_HEADER), _client_ip(request), account=acc)
    st = freetier.free_state(keys, account=acc)
    out = {"eur_left": st["eur_left"], "eur_per_day": st["eur_per_day"],
           "min_left": st["min_left"], "min_per_day": st["min_per_day"]}
    if st["exempt"]:  # VH_FREE_EXEMPT_ACCOUNTS / _KEYS (Owner): unbegrenzt
        out["exempt"] = True
    return out


def _host_rate_ok(ip: str) -> bool:
    now = time.time()
    hits = [t for t in _HOST_HITS.get(ip, []) if now - t < _HOST_WINDOW]
    if len(hits) >= _HOST_LIMIT:
        _HOST_HITS[ip] = hits
        return False
    hits.append(now)
    _HOST_HITS[ip] = hits
    return True


# ----- Raumstatus für offene Tabs (Produktentscheidung 23.10.: alter Tab, "Beitreten" -> nichts) -----
# Ein Tab, der über Nacht offen stand, fragt beim Wieder-Fokus (und vor dem Beitreten ohne
# Einladung) nach, ob sein Raum noch läuft. Quelle wie _require_active_room: beendet
# (freetier.ended_rooms, u. a. Leerraum nach 120 s, VH-R27) oder Wallet-Bindung geschlossen.
# Nur Lesen, nur der Zustand: kein Grund, keine Teilnehmer, keine Kosten (VH-R26), darum
# ohne Einladung. Eigenes Rate-Limit (Fokuswechsel sind häufiger als Call-Starts).
_STATUS_HITS: dict[str, list[float]] = {}
_STATUS_LIMIT = 60       # Abfragen
_STATUS_WINDOW = 600     # Sekunden (je IP)


def _status_rate_ok(ip: str) -> bool:
    now = time.time()
    hits = [t for t in _STATUS_HITS.get(ip, []) if now - t < _STATUS_WINDOW]
    ok = len(hits) < _STATUS_LIMIT
    if ok:
        hits.append(now)
    _STATUS_HITS[ip] = hits
    return ok


def room_state(room: str) -> str:
    """'ended' | 'active' (aus Sicht des Servers beitretbar). Lesefehler -> 'active':
    der Beitritt selbst prüft dann wie bisher (410), nie ein laufender Call als beendet."""
    try:
        _require_active_room(room)
    except HTTPException as e:
        if e.status_code == 410:
            return "ended"
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning("[room-status] %s: %s", room, e)
    return "active"


@app.get("/api/room/status")
def room_status(room: str, request: Request) -> Response:
    if not is_valid_slug(room):
        raise HTTPException(status_code=422, detail="invalid room")
    if not _status_rate_ok(_client_ip(request)):
        raise HTTPException(status_code=429, detail="too many requests")
    body = json.dumps({"room": room, "state": room_state(room)})
    return Response(content=body, media_type="application/json", headers={"Cache-Control": "no-store"})


class HostCallRequest(BaseModel):
    identity: str = Field(..., min_length=1, max_length=200)
    ttl_seconds: int = Field(3600, ge=60, le=86400)
    # Call-Sprache (Normal-Modus): "de" | "en", Default Deutsch; Unbekanntes -> Deutsch
    lang: str | None = Field(None, max_length=16)
    # Kampagnen-Quelle der Landing (utm_source/utm_campaign aus dem Arbeitsspeicher der Seite),
    # nur als normalisiertes Etikett am Raum (funnel_store), nie gespeichert sonst.
    src: str | None = Field(None, max_length=80)
    cmp: str | None = Field(None, max_length=80)
    # Schrittdauern (23.10.): Sekunden seit dem Laden der Landing (performance.now der Seite), nur
    # als Abstand; funnel_store nimmt 0..24 h, alles andere ohne Landing-Zeit. Kein Cookie.
    lt: float | None = None
    # Ein-Agent-Modus (solo.py): None = Default (an, Env VOICEHOOK_SOLO_DEFAULT=0 schaltet ab), false = mehrere
    # Agenten wie bisher, true = ein Agent
    solo: bool | None = None


class InviteRoomResponse(TokenResponse):
    invite_url: str
    expires_in: int


def _room_invite_url(room: str) -> str:
    """Einladungslink mit HMAC-Einladung für genau diesen Raum, gültig CALL_LEASE_S
    (wie /api/invite-room und /api/live-room). Ohne ?invite= lehnt der Operator-Join
    mit VH_REQUIRE_OPERATOR_INVITE=1 ab (403 "operator invite required")."""
    invite = mint_invite(room, CALL_LEASE_S)
    base = os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")
    # Englischer Raum: ?lang=en, damit Gast-Seite und Agent die Call-Sprache vor dem Beitritt kennen
    lang_q = "&lang=en" if _ROOM_LANG.get(room) == "en" else ""
    return f"{base}/r/{room}?invite={invite}{lang_q}"


def _learn_entry(request: Request) -> str:
    """Einstieg eines neuen Calls für kundenlernen: CLI (Header X-VH-CLI) oder Web."""
    return "cli" if cliversion.client_version(request.headers) else "web"


@app.post("/api/host-call", response_model=InviteRoomResponse)
def host_call(req: HostCallRequest, request: Request) -> InviteRoomResponse:
    """Start a fresh call. Server-generated room (no hijack), direct mint +
    voice-ai dispatch. Zahlt: erst Gratis-Euro, dann Wallet (402 wenn beides leer).
    invite_url wie bei /api/invite-room: holt der Nutzer im Call einen Agenten dazu
    (Pill "+", Einladen-Knopf), trägt der kopierte Link die Einladung."""
    _require_human_identity(req.identity)   # vor Raum und Zahler
    ip = _client_ip(request)
    wallet, free_keys = billing_routes.payer_for_call(request, "normal", ip)
    if not _host_rate_ok(ip):
        raise HTTPException(status_code=429, detail="rate limited — try again later")
    room = gen_slug()
    acc = billing_routes.request_account(request)
    billing_routes.register_new_room(room, "normal", wallet, free_keys, CALL_LEASE_S, account=acc)
    _set_room_lang(room, req.lang)  # vor _issue: dessen _ensure_room legt den Raum an
    _set_room_solo(room, req.solo)
    funnel_store.label(room, req.src, req.cmp, device=admin_funnel.device_class(request.headers.get("user-agent")),
                       landing_s=req.lt, account=acc)
    funnel_store.mark(room, "page_account" if acc else "page_none")   # nur die Klasse, nie das Konto
    if not acc:   # Raum ohne Konto: der erste Agent mit dem kopierten Link darf den Anrufer-Platz nehmen
        with contextlib.suppress(Exception):
            agent_call.allow_plain(room)
    tok = _issue(room, req.identity, req.ttl_seconds, name=_human_name(request), owner=True)
    kundenlernen.call_started(acc, "normal", wallet, free_keys, _learn_entry(request), room)
    tok.agent_invite = _owner_agent_invite(room, request)
    return InviteRoomResponse(**tok.model_dump(), invite_url=_room_invite_url(room),
                              expires_in=CALL_LEASE_S)


@app.post("/api/invite-room", response_model=InviteRoomResponse)
def invite_room(req: HostCallRequest, request: Request) -> InviteRoomResponse:
    """"Agent einladen" im Normalmodus: neuer Raum mit denselben Prüfungen wie
    /api/host-call (Gratis-Euro, dann Wallet, 402, IP-Ratenlimit), Slug vom Server.

    Unterschied zu host-call: der Token des Gastgebers trägt keinen Agent-Claim
    (der Join selbst dispatcht nicht), voice-ai wird wie beim Operator-Join
    (invite=1) einmal explizit dispatcht. invite_url ist der Link für den externen
    Agent (CLI: `voicehook-agent join <invite_url>`), mit HMAC-Einladung, damit auch
    ein Mensch per Link genau in diesen Raum kommt.
    """
    _require_human_identity(req.identity)   # vor Raum und Zahler
    ip = _client_ip(request)
    wallet, free_keys = billing_routes.payer_for_call(request, "normal", ip)
    if not _host_rate_ok(ip):
        raise HTTPException(status_code=429, detail="rate limited, try again later")
    api_key = os.environ.get("LIVEKIT_API_KEY")
    api_secret = os.environ.get("LIVEKIT_API_SECRET")
    livekit_url = os.environ.get("LIVEKIT_URL", "wss://rtc.voicehook.ai")
    if not api_key or not api_secret:
        raise HTTPException(status_code=503, detail="server missing LiveKit credentials")
    room = gen_slug()
    acc = billing_routes.request_account(request)
    billing_routes.register_new_room(room, "normal", wallet, free_keys, CALL_LEASE_S, account=acc)
    _set_room_lang(room, req.lang)
    _set_room_solo(room, req.solo)
    funnel_store.label(room, req.src, req.cmp, device=admin_funnel.device_class(request.headers.get("user-agent")),
                       landing_s=req.lt, account=acc)
    funnel_store.mark(room, "page_account" if acc else "page_none")   # nur die Klasse, nie das Konto
    if not acc:   # Raum ohne Konto: der erste Agent mit dem kopierten Link darf den Anrufer-Platz nehmen
        with contextlib.suppress(Exception):
            agent_call.allow_plain(room)
    _ensure_room(room)
    _note_human_token(room)
    token = mint_livekit_token(
        api_key=api_key, api_secret=api_secret,
        room=room, identity=req.identity, ttl_seconds=req.ttl_seconds, agent_name=None,
        name=_human_name(request), attributes=_owner_attrs(room),  # Ersteller: vh.owner=1 + Konto-Tag
    )
    kundenlernen.call_started(acc, "normal", wallet, free_keys, _learn_entry(request), room)
    threading.Thread(target=_ensure_agent_dispatched, args=(room, DISPATCH_AGENT_NAME), daemon=True).start()
    return InviteRoomResponse(
        token=token, url=livekit_url, room=room, identity=req.identity,
        invite_url=_room_invite_url(room), expires_in=CALL_LEASE_S,
        agent_invite=_owner_agent_invite(room, request),
    )


_mask_email = billing_routes.mask_email  # auch in /api/login/verify


@app.get("/api/me")
def me(request: Request) -> dict:
    """Was hat dieser Browser noch? Gratis-Rest heute in Euro (X-Anon-Id + IP, gezählt
    wie host-call, Normal + Live gemeinsam) und, nur ANGEMELDET (X-Wallet-Token eines Kontos
    mit bestätigter Mail), Guthaben und die maskierte Konto-Mail. Sonst balance_eur,
    email_masked und email_verified null (Produktentscheidung 05.10.: ein Token ohne bestätigtes
    Konto gilt nirgends als angemeldet). has_called (nur angemeldet, sonst null): hatte das
    Konto schon ein Gespräch (billing/ledger.account_has_call). Nur lesen, nie buchen."""
    from .billing.ledger import account_has_call  # noqa: PLC0415

    free = _free_info(request)
    acc = billing_routes.logged_in_account(request)
    row = billing_routes.db.account(acc) if acc else None
    return {
        "free": free,
        "balance_eur": billing_routes.pricing.ueur_to_eur(int(row["balance_ueur"])) if row else None,
        "email_masked": _mask_email(row["email"]) if row else None,
        "email_verified": bool(row["email_verified_at"]) if row else None,
        "display_name": (row["display_name"] or None) if row else None,
        # Startseite: "Mit Delta sprechen" bleibt für Angemeldete sichtbar, solange False.
        "has_called": account_has_call(acc) if row else None,
        "topup_url": billing_routes.TOPUP_PATH,
    }


@app.post("/api/internal-mark/self")
def internal_mark_self(request: Request) -> Response:
    """Inhabers Browser markiert sich selbst als intern (Funnel, admin_funnel): nur wenn dieser
    Anfragende Gratis-Ausnahme hat (VH_FREE_EXEMPT_ACCOUNTS/_KEYS, wie /api/me exempt).
    Sonst 404. Setzt nur das Cookie vh_int=1, sonst nichts."""
    if not _free_info(request).get("exempt"):
        raise HTTPException(status_code=404, detail="not found")
    r = Response(status_code=204, headers={"Cache-Control": "no-store"})
    admin_funnel.set_internal_cookie(r)
    return r


class LiveRoomRequest(BaseModel):
    ttl_seconds: int = Field(3600, ge=300, le=86400)


class LiveRoomResponse(BaseModel):
    room: str
    url: str
    expires_in: int


@app.post("/api/admin/live-room", response_model=LiveRoomResponse)
def admin_live_room(req: LiveRoomRequest, request: Request) -> LiveRoomResponse:
    """Gemini-Live-Testraum anlegen (nur Admin). Schlüssel als Bearer-Header."""
    if not os.environ.get("VOICEHOOK_LIVE_KEY"):
        raise HTTPException(status_code=404, detail="not found")
    auth = request.headers.get("authorization", "")
    given = auth[7:] if auth.lower().startswith("bearer ") else ""
    if not _live_key_ok(given):
        raise HTTPException(status_code=401, detail="unauthorized")
    if budget.exhausted():
        raise HTTPException(status_code=402, detail="live budget for this month is used up")
    if http_role() == "abnahme":   # Live-Räume bekämen den echten Worker voice-ai-live: in der Abnahme nie
        raise HTTPException(status_code=404, detail="not found")
    room = gen_slug()
    _set_room_agent(room, LIVE_AGENT_NAME, CALL_LEASE_S)
    # Bekannt, aber nicht gezählt: der Live-Worker lehnt unbekannte Räume ab (fail-closed).
    freetier.register_room(room, "live", [], exempt=True)
    invite = mint_invite(room, CALL_LEASE_S)
    base = os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")
    logger.info("[admin] live room=%s -> %s", room, LIVE_AGENT_NAME)
    return LiveRoomResponse(room=room, url=f"{base}/r/{room}?invite={invite}", expires_in=CALL_LEASE_S)


@app.get("/api/admin/notify/fallbacks")
def admin_notify_fallbacks(request: Request) -> dict:
    """Zahl der wartenden Rückfall-Anrufe nach einer SMS (billing/notify_me.py, nur im Speicher). Für den
    Deploy: ein Neustart lässt sie ausfallen, also vorher nachsehen. Nur Admin (Bearer VOICEHOOK_LIVE_KEY, wie
    free-pot), nie öffentlich: die Zahl gilt über alle Konten. Ohne VOICEHOOK_LIVE_KEY aus (404)."""
    if not os.environ.get("VOICEHOOK_LIVE_KEY"):
        raise HTTPException(status_code=404, detail="not found")
    auth = request.headers.get("authorization", "")
    given = auth[7:] if auth.lower().startswith("bearer ") else ""
    if not _live_key_ok(given):
        raise HTTPException(status_code=401, detail="unauthorized")
    from .billing import notify_me  # noqa: PLC0415

    return {"pending": notify_me.pending_fallbacks(), "wait_s": int(notify_me.FALLBACK_S)}


@app.get("/api/admin/free-pot")
def admin_free_pot(request: Request) -> dict:
    """Stand des internen Gratis-Monatsdeckels (nur Admin, Bearer VOICEHOOK_LIVE_KEY, nie
    in der URL). Echte Kosten in EUR. Ohne VOICEHOOK_LIVE_KEY aus (404)."""
    if not os.environ.get("VOICEHOOK_LIVE_KEY"):
        raise HTTPException(status_code=404, detail="not found")
    auth = request.headers.get("authorization", "")
    given = auth[7:] if auth.lower().startswith("bearer ") else ""
    if not _live_key_ok(given):
        raise HTTPException(status_code=401, detail="unauthorized")
    try:
        st = freetier.pot_status()
    except Exception as e:  # noqa: BLE001
        logger.error("[free-pot] read failed: %s", e)
        raise HTTPException(status_code=503, detail="free pot unreadable (treated as empty)") from None

    def eur(ueur: int) -> float:
        return round(ueur / freetier.UEUR_PER_EUR, 4)

    return {
        "month": st["month"], "day": st["day"], "days_left": st["days_left"],
        "month_budget_eur": eur(st["month_budget_ueur"]),
        "month_used_eur": eur(st["month_used_ueur"]),
        "budget_today_eur": eur(st["budget_today_ueur"]),
        "today_used_eur": eur(st["today_used_ueur"]),
        "left_today_eur": eur(st["left_today_ueur"]),
    }


# ----- Live-Modus öffentlich (Demo, Produktentscheidung 30.09.) -------------------------
# "testweise für alle verfügbar ... für Demo erst mal für alle frei": jeder darf
# ohne Schlüssel einen Live-Raum starten. Schutz: dasselbe IP-Ratenlimit wie
# /api/host-call (gemeinsamer Zähler) und das Gratis-Kontingent (persönlicher Tageswert +
# globaler Monatstopf, freetier; seit 09.10. auch für Live die EINZIGE Gratis-Grenze).
# Die Monatssperre budget.py gilt nur noch für Owner-/Admin-Live. Schalter VOICEHOOK_LIVE_PUBLIC
# (Default an; 0/false/off/no = aus -> 404). Der Admin-Endpunkt bleibt davon unberührt.
# Nach außen gehen nie Beträge, nur verfügbar ja/nein.

def _live_public_on() -> bool:
    v = os.environ.get("VOICEHOOK_LIVE_PUBLIC", "1").strip().lower()
    return v not in {"0", "false", "off", "no", "aus"}


def _live_configured() -> bool:
    """Server hat alles, was ein Live-Raum braucht: Worker-Name, LiveKit-Zugang und
    einen Google-Zugang für Gemini Live (Worker liest dieselbe /opt/voicehook/.env).
    Ob der Dienst voice-ai-live gerade läuft, sieht der HTTP-Server nicht."""
    return bool(
        LIVE_AGENT_NAME.strip()
        and os.environ.get("LIVEKIT_API_KEY")
        and os.environ.get("LIVEKIT_API_SECRET")
        and (os.environ.get("GOOGLE_API_KEY") or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"))
    )


def _live_available() -> bool:
    # Gratis-Live hängt am Gratis-Topf (402 free_limit beim Anlegen), nicht mehr am
    # Owner-/Admin-Deckel budget.py (Produktentscheidung 09.10.: Owner-Tests zehren nicht am Gratis).
    return _live_public_on() and _live_configured()


@app.get("/api/live/status")
def live_status(request: Request) -> dict[str, bool]:
    """Darf die Oberfläche den Live-Schalter anbieten? Immer 200, nie Beträge.
    Mit gedecktem Wallet (X-Wallet-Token) zählt das Monatsbudget nicht."""
    if _live_public_on() and _live_configured() and _paying_wallet(request):
        return {"available": True}
    return {"available": _live_available()}


def _paying_wallet(request: Request) -> str | None:
    acc = billing_routes.logged_in_account(request)
    return acc if acc is not None and billing_routes.db.balance_ueur(acc) > 0 else None


class PublicLiveRoomResponse(TokenResponse):
    invite_url: str
    expires_in: int
    agent: str


class PublicLiveRoomRequest(HostCallRequest):
    # Gewählte Gemini-Stimme (Oberfläche, localStorage). Unbekannt/leer -> Server-Stimme.
    voice: str | None = Field(None, max_length=40)


@app.get("/api/live/voices")
def live_voices_list() -> dict:
    """Stimmen für den Live-Modus und die heutige Server-Stimme (Standard der Auswahl)."""
    return {"voices": list(live_voices.LIVE_VOICES), "default": live_voices.default_live_voice()}


@app.post("/api/live-room", response_model=PublicLiveRoomResponse)
def public_live_room(req: PublicLiveRoomRequest, request: Request) -> PublicLiveRoomResponse:
    """Wie /api/host-call, aber der neue Raum gehört dem Live-Worker. Antwort =
    host-call-Format (token/url/room/identity) plus Einladungslink für Mitspieler.
    `voice` (optional) wählt die Gemini-Stimme dieses Raums, gilt ab Call-Start."""
    if not _live_public_on():
        raise HTTPException(status_code=404, detail="not found")
    if not _live_configured():
        raise HTTPException(status_code=503, detail="live mode not available")
    _require_human_identity(req.identity)   # vor Raum und Zahler
    ip = _client_ip(request)
    wallet, free_keys = billing_routes.payer_for_call(request, "live", ip)  # 402 ohne Gratis/Guthaben
    # Owner-Live-Deckel (budget.py): nur für Owner (VH_FREE_EXEMPT_*), die sonst kein Limit
    # haben. Gratis und zahlende Kunden scheitern nie daran (Produktentscheidung 09.10.).
    acc = billing_routes.request_account(request)
    if free_keys is not None and freetier.is_exempt(free_keys, acc) and budget.exhausted():
        raise HTTPException(status_code=402, detail="live mode is used up for this month")
    if not _host_rate_ok(ip):
        raise HTTPException(status_code=429, detail="rate limited, try again later")
    if http_role() == "abnahme":   # Live-Räume bekämen den echten Worker voice-ai-live: in der Abnahme nie
        raise HTTPException(status_code=404, detail="not found")
    room = gen_slug()
    _set_room_agent(room, LIVE_AGENT_NAME, CALL_LEASE_S)
    _set_room_voice(room, req.voice)  # vor _issue: der Token-Claim trägt sie schon
    _set_room_lang(room, req.lang)  # Call-Sprache auch im Live-Modus (vor _issue/_ensure_room)
    billing_routes.register_new_room(room, "live", wallet, free_keys, CALL_LEASE_S, account=acc)
    funnel_store.label(room, req.src, req.cmp, device=admin_funnel.device_class(request.headers.get("user-agent")),
                       landing_s=req.lt, account=acc)
    funnel_store.mark(room, "page_account" if acc else "page_none")   # nur die Klasse, nie das Konto
    if not acc:   # Raum ohne Konto: der erste Agent mit dem kopierten Link darf den Anrufer-Platz nehmen
        with contextlib.suppress(Exception):
            agent_call.allow_plain(room)
    tok = _issue(room, req.identity, req.ttl_seconds, name=_human_name(request), owner=True)  # _agent_for -> Live-Worker
    kundenlernen.call_started(acc, "live", wallet, free_keys, _learn_entry(request), room)
    tok.agent_invite = _owner_agent_invite(room, request)
    invite = mint_invite(room, CALL_LEASE_S)
    base = os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")
    logger.info("[live] public room=%s -> %s", room, LIVE_AGENT_NAME)
    return PublicLiveRoomResponse(
        **tok.model_dump(), invite_url=f"{base}/r/{room}?invite={invite}",
        expires_in=CALL_LEASE_S, agent=LIVE_AGENT_NAME,
    )
