"""Besuchslernen: feste Browser-Ereignisse annehmen, prüfen und an PostHog (EU) weitergeben.

Zweck (Produktentscheidung 26.11.2026): den Weg eines Besuchers vom Seitenaufruf bis zum ersten Gespräch
und zur Zahlung sehen. web/besuch.js sendet kleine feste Ereignisse an DIESEN Server; der
Server prüft sie hart und gibt sie über den Sender-Thread von kundenlernen.py weiter. Im
Browser läuft kein Skript eines Dritten, PostHog sieht nur die Box. Beschreibung und
Ereignis-Tabelle: docs/kundenlernen.md, Abschnitt Besuchslernen.

GET  /api/besuch/config -> {"stage": "off" | "consent" | "all"}
POST /api/besuch/e      -> 204, oder 200 {"linked": true} / {"renew": true}
     Body (höchstens BODY_MAX Bytes): {"e": <Ereignis>, "p": {...}, "id": <Kennung>?}

Stufen (Env VOICEHOOK_BESUCH, Standard im Code "all"; nur wirksam, wenn kundenlernen an ist):
- off      nichts: keine Leiste, kein Ereignis wird angenommen.
- consent  nur Ereignisse MIT Kennung (der Browser schickt sie erst nach "Einverstanden").
- all      zusätzlich Ereignisse OHNE Kennung: reine Zählung, je Ereignis eine frische
           Zufalls-ID und `$process_person_profile: false`, nichts ist verknüpfbar.
Ein unbekannter Wert der Env gilt als off (eine Logzeile).

Grenzen (fest, tests/test_besuchslernen.py hält sie):
- Whitelist wie in kundenlernen (EVENTS, VALUES, PATTERNS): unbekanntes Ereignis verworfen,
  fremder Schlüssel oder Wert außerhalb der festen Menge bzw. des engen Musters verworfen und
  gezählt. Nie Adresse, Pfad, Raum, Einladungs-Code, Name, E-Mail, freier Text.
- Nie weitergegeben: IP (`$geoip_disable`, nie `$ip`), User-Agent, Cookie, Wallet-Token. Aus
  dem User-Agent entsteht nur die grobe Geräteklasse `device` (admin_funnel.device_class).
- Wer ist es (distinct_id), hier entschieden, nie vom Browser:
    ohne Kennung            frische Zufalls-ID je Ereignis, kein Personenprofil
    Kennung, kein Konto     die Kennung, kein Personenprofil
    Kennung + Konto         die Konto-ID (dieselbe wie kundenlernen). EINMAL je Kennung und Konto
                            geht ein `$identify` mit `$anon_distinct_id`, nur wenn die Kennung noch
                            mit keinem anderen Konto verbunden wurde. Der Merker (_LINKS) lebt im
                            Speicher mit Obergrenze; der Browser merkt sich die Verbindung zusätzlich
                            an der Kennung (Zusatz ":k"): eine so markierte Kennung, die der Server
                            nicht kennt (Neustart), wird nie neu verbunden.
    Konflikt                Kennung gehört schon zu einem anderen Konto, oder sie ist als verbunden
                            markiert und niemand ist angemeldet (abgemeldet): nicht verbinden, das
                            Ereignis zählt ohne Kennung, Antwort {"renew": true}: der Browser zieht
                            eine neue Kennung.
  Ein Konto zählt nur mit Kennung (also mit Einwilligung); ohne Kennung bleibt auch ein
  angemeldeter Browser reine Zählung.
- Nichts gesendet für: Bots und Programme (admin_funnel._BOT_RE, ua_class), intern markierte
  Browser (Cookie vh_int), Ausnahme-Merkmale und Ausnahme-Konten, Widerspruchsliste. Ein
  Lesefehler heißt nicht senden (fail-closed).
- Ratenbegrenzung im Speicher je Client (freetier.ip_bucket: IPv4 voll, IPv6 als /64-Netz):
  RATE_LIMIT Ereignisse je RATE_WINDOW s. Ist der Zähler voll (_MAX_IPS Clients im Fenster),
  wird ein neuer Client abgelehnt statt der Zähler geleert: viele Adressen entsperren niemanden.
  Dazu ein Gesamt-Deckel über alle Clients (GLOBAL_LIMIT je RATE_WINDOW s); Überschuss wird
  verworfen und gezählt, eine Logzeile je Fenster ohne Nutzdaten. Die IP lebt nur im Speicher,
  wird nie geloggt, nie gespeichert, nie weitergegeben.
- Eine POST-Anfrage mit fremder Origin-Kopfzeile wird verworfen (kein Einspeisen von fremden
  Seiten aus). Ohne Origin bleibt sie erlaubt (alte Browser); Browser senden sie bei POST mit.
- Antwort immer schnell und ohne Auskunft: 204 auch bei Müll, Übergröße, Rate, Stufe off.
  Kein Aufrufer wartet auf PostHog (Warteschlange von kundenlernen).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from collections import OrderedDict, deque

from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from . import admin_funnel, billing_routes, freetier, kundenlernen

logger = logging.getLogger("voicehook.besuchslernen")
router = APIRouter()

ENV_STAGE = "VOICEHOOK_BESUCH"
STAGES = ("off", "consent", "all")
DEFAULT_STAGE = "all"
BODY_MAX = 2048          # Bytes; ein echtes Ereignis hat unter 300
RATE_LIMIT = 120         # Ereignisse je Client (IPv4 bzw. IPv6-/64) ...
RATE_WINDOW = 60.0       # ... in so vielen Sekunden
_MAX_IPS = 5000          # so viele Clients im Fenster; darüber wird ein NEUER Client abgelehnt
GLOBAL_LIMIT = 600       # angenommene Ereignisse aller Clients je Fenster (einige hundert Besucher am Tag stoßen nie an)
LINKS_MAX = 20000        # Obergrenze des Merkers Kennung -> Konto
LIB = "voicehook-besuch"

GROUPS = frozenset({"home", "room", "setup", "guides", "docs", "login", "aufladen", "konto", "legal", "other"})
# Ereignis -> erlaubte Property-Schlüssel. Einzige Quelle am Server; web/besuch.js (EVENTS) und
# docs/kundenlernen.md spiegeln sie, test_besuchslernen.py vergleicht alle drei.
EVENTS: dict[str, frozenset[str]] = {
    "consent_given": frozenset({"group"}),
    "page_viewed": frozenset({"group", "lang", "source", "campaign", "ref_host"}),
    "cta_clicked": frozenset({"group", "name"}),
    "mic_prompted": frozenset({"group", "state"}),
    "mic_granted": frozenset({"group"}),
    "mic_denied": frozenset({"group", "reason"}),
    "room_joined": frozenset({"group", "mode"}),
    "first_speech": frozenset({"group"}),
    "agent_connected": frozenset({"group", "kind"}),
    "call_left": frozenset({"group", "dur_bucket", "reason"}),
    "checkout_clicked": frozenset({"group", "amount_cents"}),
}
# Werte je (Ereignis, Schlüssel) bzw. je Schlüssel: nur feste Mengen.
VALUES: dict[str, frozenset[str]] = {
    "group": GROUPS,
    "lang": frozenset({"de", "en"}),
    "name": frozenset({"start_call", "start_delta", "login", "topup", "copy_agent_guide", "try_first"}),
    "state": frozenset({"granted", "prompt", "denied", "unknown"}),
    "mic_denied.reason": frozenset({"NotAllowedError", "NotFoundError", "NotReadableError", "SecurityError",
                                    "OverconstrainedError", "AbortError", "unsupported", "other"}),
    "mode": frozenset({"normal", "live", "invite"}),
    "kind": frozenset({"delta", "agent"}),
    "dur_bucket": frozenset({"<10s", "10-60s", "1-5m", ">5m"}),
    "call_left.reason": frozenset({"hangup", "ended", "page_close"}),
}
# Offene Werte: enges Muster, nie IP- oder E-Mail-artig (wie kundenlernen._text_ok).
PATTERNS: dict[str, re.Pattern] = {
    "source": re.compile(r"^[a-z0-9_.-]{1,64}\Z"),
    "campaign": re.compile(r"^[a-z0-9_.-]{1,64}\Z"),
    "ref_host": re.compile(r"^(?=.{4,80}\Z)[a-z0-9-]+(\.[a-z0-9-]+)+\Z"),
}
AMOUNT_MAX = 10_000_000
_IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}\Z")
_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_COUNT_KEYS = ("accepted", "anonymous", "with_id", "with_account", "identified", "renew", "dropped_event",
               "dropped_props", "dropped_body", "dropped_rate", "dropped_global", "dropped_origin", "dropped_stage", "dropped_bot",
               "skipped_internal", "skipped_error", "not_queued")

_LOCK = threading.Lock()
_COUNTS: dict[str, int] = dict.fromkeys(_COUNT_KEYS, 0)
_HITS: dict[str, deque[float]] = {}
_LINKS: OrderedDict[str, str] = OrderedDict()   # Kennung -> Konto, mit dem sie verbunden wurde
_STAGE_LOGGED = False
_SWEPT_AT = 0.0
_ALL: deque[float] = deque()   # Zeitpunkte der angenommenen Ereignisse aller Clients (Gesamt-Deckel)
_GLOBAL_LOG_AT = 0.0


def _count(name: str, n: int = 1) -> None:
    with _LOCK:
        _COUNTS[name] += n


def counts() -> dict[str, int]:
    """Zähler dieses Prozesses (Tests, Log). Nur Zahlen."""
    with _LOCK:
        return dict(_COUNTS)


def reset_for_tests() -> None:
    global _STAGE_LOGGED, _SWEPT_AT, _GLOBAL_LOG_AT
    with _LOCK:
        for k in _COUNT_KEYS:
            _COUNTS[k] = 0
        _SWEPT_AT = 0.0
        _GLOBAL_LOG_AT = 0.0
        _ALL.clear()
        _HITS.clear()
        _LINKS.clear()
        _STAGE_LOGGED = False


# ----- Stufe -----------------------------------------------------------------------------
def stage() -> str:
    """off | consent | all. off, wenn kundenlernen aus ist oder die Env einen unbekannten Wert hat."""
    global _STAGE_LOGGED
    if not kundenlernen.enabled():
        return "off"
    raw = os.environ.get(ENV_STAGE, "").strip().lower()
    if not raw:
        return DEFAULT_STAGE
    if raw in STAGES:
        return raw
    if not _STAGE_LOGGED:
        _STAGE_LOGGED = True
        logger.warning("[besuchslernen] %s hat einen unbekannten Wert: Besuchslernen bleibt AUS", ENV_STAGE)
    return "off"


# ----- Wer fragt -------------------------------------------------------------------------
def _is_bot(ua: str) -> bool:
    """Kein Browser: leerer User-Agent, Bot, Vorschau, Bibliothek, Headless (Muster aus admin_funnel)."""
    ua = (ua or "").strip()
    return (not ua or bool(admin_funnel._BOT_RE.search(ua)) or bool(admin_funnel._HEADLESS_RE.search(ua))
            or admin_funnel.ua_class(ua) != "browser")


def _device(ua: str) -> str:
    d = admin_funnel.device_class(ua)
    return d if d in ("mobile", "desktop") else "other"


def _excluded(request: Request, client_ip: str, account: str | None) -> bool:
    """Intern oder ausgenommen? Dieselbe Logik wie überall (freetier, kundenlernen, admin_funnel).
    Wirft bei Lesefehlern (kundenlernen._ReadError): der Aufrufer sendet dann nicht."""
    if request.cookies.get(admin_funnel.INTERNAL_COOKIE) == "1":
        return True
    keys = freetier.identity_keys(request.headers.get(freetier.ANON_HEADER), client_ip, account=account)
    allowed = freetier.exempt_keys()
    if allowed and any(k in allowed for k in keys):
        return True
    return bool(account and (account in kundenlernen.optout_accounts() or kundenlernen._exempt(account)))


def stage_for(request: Request, client_ip: str) -> str:
    """Stufe für diesen Anfragenden; off auch für Bots, Interne, Ausnahmen und bei Lesefehlern."""
    try:
        s = stage()
        if s == "off" or _is_bot(request.headers.get("user-agent", "")):
            return "off"
        return "off" if _excluded(request, client_ip, billing_routes.logged_in_account(request)) else s
    except Exception as e:  # noqa: BLE001
        logger.warning("[besuchslernen] config failed: %s", type(e).__name__)
        return "off"


# ----- Prüfung ---------------------------------------------------------------------------
def _value_ok(event: str, key: str, v: object) -> bool:
    if key == "amount_cents":
        return isinstance(v, int) and not isinstance(v, bool) and 0 < v <= AMOUNT_MAX
    if not isinstance(v, str):
        return False
    allowed = VALUES.get(f"{event}.{key}") or VALUES.get(key)
    if allowed is not None:
        return v in allowed
    pat = PATTERNS.get(key)
    return bool(pat and pat.match(v) and "@" not in v and not _IPV4_RE.match(v))


def clean(event: object, props: object) -> dict | None:
    """Geprüfte Properties oder None (Ereignis unbekannt). Fremde Schlüssel und Werte außerhalb
    der Whitelist fallen weg und werden gezählt; `group` muss da sein, sonst gilt "other"."""
    if not isinstance(event, str) or event not in EVENTS:
        return None
    out: dict = {}
    bad = 0
    for k, v in (props.items() if isinstance(props, dict) else ()):
        if v is None:
            continue
        if isinstance(k, str) and k in EVENTS[event] and _value_ok(event, k, v):
            out[k] = v
        else:
            bad += 1
    if bad:
        _count("dropped_props", bad)
    out.setdefault("group", "other")
    return out


def parse_id(raw: object) -> tuple[str, bool] | None:
    """Kennung des Browsers: (uuid, schon mit einem Konto verbunden) oder None."""
    if not isinstance(raw, str) or len(raw) > 40:
        return None
    linked = raw.endswith(":k")
    core = raw[:-2] if linked else raw
    return (core, linked) if _ID_RE.match(core) else None


def _rate_ok(ip: str, now: float) -> str:
    """"" = annehmen, sonst der Zähler des Grundes ("dropped_rate" je Client, "dropped_global")."""
    global _SWEPT_AT, _GLOBAL_LOG_AT
    key = freetier.ip_bucket(ip or "-")   # IPv6: ein /64 ist EIN Client
    with _LOCK:
        # Abgelaufenes wegräumen, höchstens einmal je Fenster oder wenn der Zähler voll ist: eine IP
        # bleibt nur so lange im Speicher, wie sie für die Zählung gebraucht wird.
        if now - _SWEPT_AT >= RATE_WINDOW or len(_HITS) >= _MAX_IPS:
            _SWEPT_AT = now
            for k in [k for k, q in _HITS.items() if not q or now - q[-1] >= RATE_WINDOW]:
                del _HITS[k]
        q = _HITS.get(key)
        if q is None:
            # Zähler voll: den neuen Client ablehnen. Nie leeren, nie Ältere verdrängen, sonst
            # entsperrt eine Flut von Adressen jeden, der gerade gedeckelt ist.
            if len(_HITS) >= _MAX_IPS:
                return "dropped_rate"
        else:
            while q and now - q[0] >= RATE_WINDOW:
                q.popleft()
            if len(q) >= RATE_LIMIT:
                return "dropped_rate"
        while _ALL and now - _ALL[0] >= RATE_WINDOW:
            _ALL.popleft()
        if len(_ALL) >= GLOBAL_LIMIT:
            if now - _GLOBAL_LOG_AT >= RATE_WINDOW:
                _GLOBAL_LOG_AT = now
                logger.warning("[besuchslernen] Gesamt-Deckel erreicht (%d je %d s): weitere Ereignisse verworfen, bisher=%d",
                               GLOBAL_LIMIT, int(RATE_WINDOW), _COUNTS["dropped_global"] + 1)
            return "dropped_global"
        if q is None:   # erst jetzt merken: ein am Gesamt-Deckel verworfener Client belegt keinen Platz
            q = _HITS[key] = deque()
        q.append(now)
        _ALL.append(now)
        return ""


def _origin_ok(request: Request) -> bool:
    """Fremde Seite? Die Origin-Kopfzeile muss, wenn sie da ist, die eigene Site sein: die
    öffentliche Basis-URL (billing_routes._public_base) oder derselbe Host wie die Anfrage."""
    origin = request.headers.get("origin")
    if origin is None:
        return True
    origin = origin.strip().rstrip("/").lower()
    if origin == billing_routes._public_base().lower():
        return True
    host = (request.headers.get("host") or "").strip().lower()
    return bool(host) and origin in (f"https://{host}", f"http://{host}")


def _link(vid: str, flagged: bool, account: str) -> str:
    """Kennung mit Konto verbinden? "new" (jetzt verbinden, $identify senden), "known" (schon
    mit diesem Konto verbunden) oder "conflict" (anderes Konto)."""
    with _LOCK:
        have = _LINKS.get(vid)
        if have is not None:
            _LINKS.move_to_end(vid)
            return "known" if have == account else "conflict"
        # Der Browser sagt "schon verbunden", der Server weiß es nicht mehr (Neustart, Obergrenze):
        # nie neu verbinden. Die Ereignisse gehen ohnehin unter der Konto-ID.
        if flagged:
            return "known"
        _LINKS[vid] = account
        while len(_LINKS) > LINKS_MAX:
            _LINKS.popitem(last=False)
        return "new"


def _unlink(vid: str, account: str) -> None:
    """Verbindung wieder vergessen (das $identify kam nicht in die Schlange): beim nächsten Ereignis neu."""
    with _LOCK:
        if _LINKS.get(vid) == account:
            del _LINKS[vid]


def _handle(request: Request, client_ip: str, body: bytes) -> dict | None:
    """Ein Ereignis prüfen und einreihen. Rückgabe: Antwort-Felder für den Browser oder None."""
    s = stage()
    if s == "off":
        _count("dropped_stage")
        return None
    if not _origin_ok(request):
        _count("dropped_origin")
        return None
    why = _rate_ok(client_ip, time.monotonic())
    if why:
        _count(why)
        return None
    ua = request.headers.get("user-agent", "")
    if _is_bot(ua):
        _count("dropped_bot")
        return None
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        data = None
    if not isinstance(data, dict) or set(data) - {"e", "p", "id"}:
        _count("dropped_event")
        return None
    event = data.get("e")
    props = clean(event, data.get("p"))
    if props is None:
        _count("dropped_event")
        return None
    vid = parse_id(data.get("id"))
    if s == "consent" and vid is None:
        _count("dropped_stage")
        return None
    # Konto zählt nur mit Kennung (Einwilligung). Ausnahme-Prüfung immer, mit allem, was da ist.
    account = billing_routes.logged_in_account(request)
    try:
        if _excluded(request, client_ip, account):
            _count("skipped_internal")
            return None
    except Exception as e:  # noqa: BLE001  Ausnahme nicht lesbar: nicht senden
        _count("skipped_error")
        logger.warning("[besuchslernen] Ausnahme nicht lesbar (%s): Ereignis NICHT gesendet", type(e).__name__)
        return None
    props["device"] = _device(ua)
    answer: dict | None = None
    out: list[dict] = []
    if vid is None:
        distinct, personless, kind = uuid.uuid4().hex, True, "anonymous"
    elif account and kundenlernen._ACCOUNT_RE.match(account):
        how = _link(vid[0], vid[1], account)
        if how == "conflict":
            distinct, personless, kind, answer = uuid.uuid4().hex, True, "anonymous", {"renew": True}
            _count("renew")
        else:
            distinct, personless, kind = account, False, "with_account"
            linked = True
            if how == "new":
                # Erst wenn das $identify wirklich in der Schlange liegt, gilt die Verbindung. Ist die
                # Schlange voll: wieder vergessen, dem Browser nichts melden, beim nächsten Ereignis neu.
                if kundenlernen.enqueue_ready({"event": "$identify", "distinct_id": account,
                                               "properties": {"$anon_distinct_id": vid[0], "$lib": LIB}}):
                    _count("identified")
                else:
                    _unlink(vid[0], account)
                    linked = False
            if linked and not vid[1]:
                answer = {"linked": True}
    elif vid[1]:   # als verbunden markiert, aber niemand angemeldet: abgemeldet -> neue Kennung
        distinct, personless, kind, answer = uuid.uuid4().hex, True, "anonymous", {"renew": True}
        _count("renew")
    else:
        distinct, personless, kind = vid[0], True, "with_id"
    final = {**props, "$lib": LIB}
    if personless:
        final["$process_person_profile"] = False
    out.append({"event": event, "distinct_id": distinct, "properties": final})
    queued = [kundenlernen.enqueue_ready(ev) for ev in out]
    if all(queued):
        _count("accepted")
        _count(kind)
    else:
        _count("not_queued")
    return answer


# ----- Routen ----------------------------------------------------------------------------
def _client_ip(request: Request) -> str:
    from . import server  # noqa: PLC0415  spät: server importiert dieses Modul

    return server._client_ip(request)


@router.get("/api/besuch/config")
def besuch_config(request: Request) -> JSONResponse:
    return JSONResponse({"stage": stage_for(request, _client_ip(request))}, headers={"Cache-Control": "no-store"})


async def _read_capped(request: Request) -> bytes | None:
    """Body bis BODY_MAX lesen; None, wenn er größer ist (dann wird nicht weitergelesen)."""
    try:
        if int(request.headers.get("content-length") or 0) > BODY_MAX:
            return None
    except ValueError:
        return None
    buf = b""
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > BODY_MAX:
            return None
    return buf


@router.post("/api/besuch/e")
async def besuch_event(request: Request) -> Response:
    """Immer 204 (oder 200 mit einem Feld für den Browser), nie eine Auskunft über den Grund."""
    answer = None
    try:
        body = await _read_capped(request)
        if body is None:
            _count("dropped_body")
        else:
            answer = await run_in_threadpool(_handle, request, _client_ip(request), body)
    except Exception as e:  # noqa: BLE001  nie ein Fehler nach außen
        logger.warning("[besuchslernen] event failed: %s", type(e).__name__)
    if answer:
        return JSONResponse(answer, headers={"Cache-Control": "no-store"})
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
