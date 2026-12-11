"""Kundenlernen: Produkt-Ereignisse angemeldeter Konten serverseitig an PostHog (EU).

Zweck (Produktentscheidung 24.11.): verstehen, was zahlende Kunden tun, wie es zur Zahlung kommt und
warum sie bleiben. Beschreibung, Ereignis-Tabelle und Einschalten: docs/kundenlernen.md.

Grenzen (fest, die Tests in tests/test_kundenlernen.py halten sie):
- NUR der Server sendet an PostHog. Kein Skript eines Dritten im Browser, keine Cookies. Was
  unsere Seiten selbst melden (web/besuch.js), nimmt besuchslernen.py an und gibt es hier weiter.
- Standard AUS: ohne Env VOICEHOOK_POSTHOG_KEY (öffentlicher Projekt-Token phc_...)
  passiert nichts, kein Netzwerkaufruf, kein Thread.
- distinct_id = Konto-ID (billing accounts.id). Nie gesendet: E-Mail, Name, IP, User-Agent,
  Raumname, Invite-Code, Gesprächsinhalt, Stripe-IDs, Tokens. Je Ereignis gilt eine
  Whitelist von Property-Schlüsseln (EVENTS); Werte sind nur bool, Zahl oder ein kurzes
  Wort aus [a-z0-9_.-]. Alles andere wird verworfen und gezählt. Jedes Ereignis trägt
  `$geoip_disable: true`, nie `$ip`.
- Quelle (`source`, `campaign`): wo ein Raum bekannt ist, liest der Sender-Thread das
  vorhandene Funnel-Etikett (funnel_store room_source, schon normiert) nur lesend dazu.
  Bei create_call-Räumen ist `campaign` die Programmklasse des anlegenden MCP-Clients aus einer
  festen Liste (mcp_server.client_campaign, z. B. c-claude-ai, ua-opencode, ua-prober): nie der
  User-Agent oder clientInfo-Name selbst, nur die Klasse, wie bei der Geräteklasse.
- Ausnahme-Konten (VH_FREE_EXEMPT_ACCOUNTS), Ausnahme-Merkmale (VH_FREE_EXEMPT_KEYS) und
  interne Räume senden nichts: dieselbe Logik wie überall (freetier.account_exempt,
  freetier.exempt_keys, freetier.is_exempt), keine eigene Liste.
- Kein Aufrufer wird gebremst oder scheitert: capture() legt nur in eine Warteschlange mit
  fester Obergrenze (QUEUE_MAX) und kehrt zurück. Ein Daemon-Thread prüft die Ausnahme
  (Lesen aus SQLite, also nie im Request) und schickt Batches an <host>/batch/. Volle
  Schlange: verwerfen, zählen, Zahl loggen. Sendefehler: eine Logzeile `[kundenlernen] ...`
  ohne Nutzdaten, Ereignisse verloren und gezählt. Nur stdlib (urllib).

Ein Ereignis ohne Konto (anonymer Gratis-Call) wird nie gesendet (gezählt als no_account).

Besuchslernen (besuchslernen.py) gibt seine schon geprüften Browser-Ereignisse über denselben
Sender weiter (enqueue_ready): gleiche Schlange, gleicher Thread, gleicher einziger Netzaufruf.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import logging
import os
import queue
import re
import sqlite3
import threading
import time
import urllib.request
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger("voicehook.kundenlernen")

ENV_KEY = "VOICEHOOK_POSTHOG_KEY"
ENV_HOST = "VOICEHOOK_POSTHOG_HOST"
ENV_DISABLED = "VOICEHOOK_POSTHOG_DISABLED"       # 1 = nie senden (Abnahme-Units, infra/systemd)
ENV_OPTOUT = "VOICEHOOK_POSTHOG_OPTOUT_ACCOUNTS"  # Konto-IDs, die widersprochen haben (Art. 21)
OFF_VALUES = frozenset({"", "off", "0", "false", "aus", "-"})   # Key-Werte, die AUS bedeuten
ON_VALUES = frozenset({"1", "true", "yes", "on", "ja", "an"})   # nur diese Werte von ENV_DISABLED schalten aus
KEY_PREFIX = "phc_"      # öffentlicher PostHog-Projekt-Token; alles andere gilt als AUS
DEFAULT_HOST = "https://eu.i.posthog.com"

QUEUE_MAX = 500          # feste Obergrenze der Warteschlange (Ereignisse)
RESERVE = 20             # zusätzliche Plätze nur für PRIORITY (nie durch Wiederholbares belegt)
PRIORITY = frozenset({"topup_paid", "account_created"})   # einmalig je Konto/Zahlung
CALL_END_FLUSH_S = 1.0   # Call-Ende (Worker-Job): höchstens so lange synchron warten, nie im HTTP-Request
WAKE_POLL_S = 0.02       # so oft prüft der Sender in der Sammelzeit, ob jemand auf ihn wartet
START_LIMIT_S = 3600.0   # free_limit_reached at=start: höchstens einmal je Konto in dieser Zeit
MEMO_MAX = 2000          # Obergrenze je Merker im Speicher
BATCH_MAX = 50           # höchstens so viele Ereignisse je POST
LINGER_S = 0.5           # so lange sammelt der Sender nach dem ersten Ereignis weiter
HTTP_TIMEOUT_S = 3.0
SEND_TRIES = 2           # ein zweiter Versuch, danach verloren (gezählt + geloggt)
EXIT_FLUSH_S = 2.0       # beim Prozessende höchstens so lange auf die Schlange warten
EXEMPT_CACHE_S = 300.0
LIB = "voicehook-server"

# Ereignis -> erlaubte Property-Schlüssel. Einzige Quelle; docs/kundenlernen.md spiegelt sie.
EVENTS: dict[str, frozenset[str]] = {
    "account_created": frozenset({"method"}),
    "logged_in": frozenset({"method"}),
    "call_started": frozenset({"pay", "mode", "entry", "has_balance", "source", "campaign"}),
    "agent_joined": frozenset({"kind", "owner_agent", "has_owner_key", "source", "campaign"}),
    "call_ended": frozenset({"duration_s", "cost_ueur", "free_ueur", "wallet_ueur", "pay", "mode",
                             "end_reason", "source", "campaign"}),
    "free_limit_reached": frozenset({"at", "mode"}),
    "checkout_started": frozenset({"amount_cents", "source", "campaign"}),
    "topup_paid": frozenset({"amount_cents", "nth_topup", "balance_before_ueur", "source", "campaign"}),
    "balance_empty": frozenset({"at", "mode"}),
    "agent_key_created": frozenset(),
}

# Textwerte: je Schlüssel eine feste Menge, wo sie geschlossen ist; sonst ein enges Muster.
# Offen (Muster): end_reason (Gründe aus Worker/CallGuard), source/campaign (Funnel, normiert).
VALUES: dict[str, frozenset[str]] = {
    "method": frozenset({"google", "github", "email"}),
    "pay": frozenset({"free", "wallet", "none"}),
    "mode": frozenset({"normal", "live"}),
    "entry": frozenset({"web", "cli", "mcp"}),
    "kind": frozenset({"cli", "mcp", "bridge"}),
    "at": frozenset({"start", "call"}),
}
_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}\Z")   # kein Bindestrich/Punkt: nie ein Raum-Slug
_SOURCE_RE = re.compile(r"^[a-z0-9_.-]{1,64}\Z")      # Quelle/Kampagne: schon normiert (admin_funnel)
PATTERNS: dict[str, re.Pattern] = {"end_reason": _REASON_RE, "source": _SOURCE_RE, "campaign": _SOURCE_RE}
_IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}\Z")
_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")   # Konto-ID: nie eine Adresse o. Ä.
_OPTOUT_RE = re.compile(r"^acc_[0-9a-f]{24}\Z")       # so legt billing/db.py _new_account Konten an
_OPTOUT_SPLIT = re.compile(r"[,;\s]+")
_COUNT_KEYS = ("queued", "sent", "dropped_full", "dropped_props", "dropped_event",
               "skipped_exempt", "skipped_optout", "skipped_error", "skipped_repeat",
               "no_account", "send_failed", "optout_invalid")

_LOCK = threading.Lock()
_Q: queue.Queue = queue.Queue(maxsize=QUEUE_MAX + RESERVE)
_THREAD: threading.Thread | None = None
_PID = 0
_COUNTS: dict[str, int] = dict.fromkeys(_COUNT_KEYS, 0)
_FULL_LOG_AT = 0.0
_EXEMPT: dict[str, tuple[bool, float]] = {}
_METHODS: OrderedDict[str, tuple[str, float]] = OrderedDict()
_METHOD_TTL_S = 1800.0
_METHOD_MAX = 500
_START_SEEN: OrderedDict[str, float] = OrderedDict()             # Konto -> letzter free_limit at=start
_JOIN_SEEN: OrderedDict[tuple[str, str], float] = OrderedDict()  # (Raum, Agent-Art) schon gemeldet
_PENDING: OrderedDict[str, tuple] = OrderedDict()                # Raum -> call_started bis _issue
_ERR_LOGGED = False
_BADKEY_LOGGED = False
_OPTOUT: tuple[str, frozenset[str], int] | None = None           # (Rohwert, gültige Konten, ungültige)
_WAKE = threading.Event()                                        # flush() wartet: nicht sammeln, kurzer Timeout


# ----- Schalter ------------------------------------------------------------------------
def _key() -> str:
    """Projekt-Token oder "" = AUS. AUS sind auch die Werte in OFF_VALUES (box_env kann einen
    Wert nicht löschen, darum `off`) und jeder Prozess mit VOICEHOOK_POSTHOG_DISABLED=1."""
    global _BADKEY_LOGGED
    if os.environ.get(ENV_DISABLED, "").strip().lower() in ON_VALUES:
        return ""
    from . import abnahme_role  # noqa: PLC0415

    if abnahme_role.is_abnahme():   # zweite Sicherung neben der Unit-Zeile: nie Ereignisse aus der Abnahme
        return ""
    v = os.environ.get(ENV_KEY, "").strip()
    if v.lower() in OFF_VALUES:
        return ""
    if not v.startswith(KEY_PREFIX):   # Tippfehler, falscher Eintrag, privater Schlüssel: nie senden
        if not _BADKEY_LOGGED:
            _BADKEY_LOGGED = True
            logger.warning("[kundenlernen] %s beginnt nicht mit %s: Kundenlernen bleibt AUS", ENV_KEY, KEY_PREFIX)
        return ""
    return v


def optout_accounts() -> frozenset[str]:
    """Konten, die der Auswertung widersprochen haben (VOICEHOOK_POSTHOG_OPTOUT_ACCOUNTS).
    Trenner: Komma, Semikolon, Leerraum, Zeilenumbruch; Groß/Klein egal (Konto-IDs sind klein).
    Einträge, die nicht wie eine Konto-ID aussehen, zählen als ungültig (counts optout_invalid)
    und stehen einmal je Wert im Log, nur als Anzahl. Die Env wird beim Prozessstart gelesen:
    eine Änderung wirkt erst nach dem Deploy."""
    global _OPTOUT
    raw = os.environ.get(ENV_OPTOUT, "")
    hit = _OPTOUT
    if hit is not None and hit[0] == raw:
        return hit[1]
    parts = [p.lower() for p in _OPTOUT_SPLIT.split(raw) if p]
    good = frozenset(p for p in parts if _OPTOUT_RE.match(p))
    bad = sum(1 for p in parts if not _OPTOUT_RE.match(p))
    _OPTOUT = (raw, good, bad)
    with _LOCK:
        _COUNTS["optout_invalid"] = bad
    if parts:
        logger.log(logging.WARNING if bad else logging.INFO,
                   "[kundenlernen] Widerspruchsliste: gültig=%d ungültig=%d", len(good), bad)
    return good


def enabled() -> bool:
    return bool(_key())


def _host() -> str:
    h = os.environ.get(ENV_HOST, "").strip().rstrip("/") or DEFAULT_HOST
    return h if h.startswith("https://") else DEFAULT_HOST


def counts() -> dict[str, int]:
    """Zähler dieses Prozesses (Log, Tests). Nur Zahlen, keine Nutzdaten."""
    with _LOCK:
        return dict(_COUNTS)


def _count(name: str, n: int = 1) -> int:
    with _LOCK:
        _COUNTS[name] += n
        return _COUNTS[name]


# ----- Annahme (nie blockierend, wirft nie) ----------------------------------------------
def _text_ok(key: str, v: object) -> bool:
    """Textwert erlaubt? Feste Menge je Schlüssel (VALUES), sonst das Muster des Schlüssels
    (PATTERNS); ein Schlüssel ohne beides nimmt keinen Text. Nie etwas, das wie eine
    IP-Adresse oder E-Mail aussieht."""
    if not isinstance(v, str) or "@" in v or ":" in v or _IPV4_RE.match(v):
        return False
    if key in VALUES:
        return v in VALUES[key]
    pat = PATTERNS.get(key)
    return bool(pat and pat.match(v))


def _clean(event: str, props: dict | None) -> dict[str, Any]:
    """Nur erlaubte Schlüssel mit harmlosen Werten; der Rest wird verworfen und gezählt."""
    allowed = EVENTS[event]
    out: dict[str, Any] = {}
    bad = 0
    for k, v in (props or {}).items():
        if v is None:
            continue   # "nicht bekannt": weglassen, kein Verlust
        if k not in allowed:
            bad += 1
        elif isinstance(v, bool) or (isinstance(v, int | float) and v == v and abs(v) < 1e15) or _text_ok(k, v):
            out[k] = v
        else:
            bad += 1
    if bad:
        total = _count("dropped_props", bad)
        logger.warning("[kundenlernen] %s: %d Property verworfen (nicht erlaubt), gesamt=%d",
                       event, bad, total)
    return out


def capture(account_id: str | None, event: str, props: dict | None = None, *,
            room: str | None = None, free_keys: Any = None,
            src_room: str | None = None, src_checkout: str | None = None) -> bool:
    """Ereignis für ein Konto einreihen. True = eingereiht.

    account_id  Konto (billing accounts.id) = distinct_id. None + `room`: der Sender-Thread
                sucht das Konto des Raums (Ersteller eines Gratis-Raums oder Wallet-Bindung);
                der Raumname bleibt im Prozess und wird nie gesendet.
    free_keys   Gratis-Merkmale des Aufrufers, wenn bekannt: steht eines in
                VH_FREE_EXEMPT_KEYS, wird nichts gesendet.
    src_room    Raum, dessen Funnel-Etikett (funnel_store room_source: Quelle, Kampagne) der
                Sender-Thread als `source`/`campaign` anhängt, wenn das Ereignis sie erlaubt.
                `room` gilt auch dafür. Kein Etikett: Properties fehlen. Der Raumname wird
                nie gesendet.
    src_checkout  Checkout-Session, deren Funnel-Raum (db.checkout_room) dasselbe liefert;
                die Session-ID bleibt im Prozess.
    Ohne VOICEHOOK_POSTHOG_KEY: sofort False, kein Thread. Wirft nie, blockiert nie.
    """
    try:
        if not enabled():
            return False
        if event not in EVENTS:
            total = _count("dropped_event")
            logger.warning("[kundenlernen] unbekanntes Ereignis verworfen, gesamt=%d", total)
            return False
        if not account_id and not room:
            _count("no_account")
            return False
        if account_id and account_id in optout_accounts():
            _count("skipped_optout")
            return False
        if free_keys:
            from . import freetier  # noqa: PLC0415  spät: Modul bleibt ohne Rest importierbar

            allowed = freetier.exempt_keys()
            if allowed and any(k in allowed for k in free_keys):
                _count("skipped_exempt")
                return False
        item = (account_id or None, room or None, event, _clean(event, props), time.time(),
                src_room or room or None, src_checkout or None)
        _ensure_thread()
        # Volle Schlange: Wiederholbares zuerst. Die letzten RESERVE Plätze nimmt nur PRIORITY
        # (Aufladung, neues Konto), die es je Konto/Zahlung genau einmal gibt.
        if event not in PRIORITY and _Q.qsize() >= QUEUE_MAX:
            _note_full()
            return False
        try:
            _Q.put_nowait(item)
        except queue.Full:
            _note_full()
            return False
        _count("queued")
        return True
    except Exception as e:  # noqa: BLE001  Kundenlernen bricht nie einen Aufrufer ab
        logger.warning("[kundenlernen] capture failed: %s", type(e).__name__)
        return False


_READY = "ready"   # Marke eines fertig gebauten Ereignisses in der Schlange (enqueue_ready)
READY_MAX = QUEUE_MAX // 2   # Besuchs-Ereignisse füllen höchstens die halbe Schlange: Konto-Ereignisse behalten Platz


def enqueue_ready(event: dict) -> bool:
    """Ein von besuchslernen.py fertig gebautes und dort geprüftes Ereignis einreihen. Hier wird
    nichts mehr nachgeschlagen (kein Konto, keine Ausnahme: das hat der Aufrufer getan), nur
    `$geoip_disable` und `$lib` erzwungen und `$ip` verworfen. True = eingereiht. Wirft nie."""
    try:
        if not enabled() or not isinstance(event, dict) or not event.get("event") or not event.get("distinct_id"):
            return False
        props = {k: v for k, v in (event.get("properties") or {}).items() if k != "$ip"}
        props["$geoip_disable"] = True
        props.setdefault("$lib", LIB)
        item = (_READY, {"event": event["event"], "distinct_id": event["distinct_id"],
                         "timestamp": datetime.fromtimestamp(time.time(), UTC).isoformat(), "properties": props})
        _ensure_thread()
        if _Q.qsize() >= READY_MAX:
            _note_full()
            return False
        try:
            _Q.put_nowait(item)
        except queue.Full:
            _note_full()
            return False
        _count("queued")
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("[kundenlernen] enqueue failed: %s", type(e).__name__)
        return False


def _note_full() -> None:
    global _FULL_LOG_AT
    total = _count("dropped_full")
    now = time.monotonic()
    if total == 1 or now - _FULL_LOG_AT >= 60.0:   # sichtbar, aber kein Log-Sturm
        _FULL_LOG_AT = now
        logger.warning("[kundenlernen] Warteschlange voll (%d): Ereignis verworfen, verworfen gesamt=%d",
                       QUEUE_MAX, total)


# ----- Sender-Thread ---------------------------------------------------------------------
def _ensure_thread() -> None:
    global _THREAD, _PID, _Q
    pid = os.getpid()
    if _THREAD is not None and _THREAD.is_alive() and pid == _PID:
        return
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive() and pid == _PID:
            return
        if _PID and pid != _PID:   # nach fork: Thread und Schlange gehören dem Elternprozess
            _Q = queue.Queue(maxsize=QUEUE_MAX + RESERVE)
        first = pid != _PID
        _PID = pid
        _THREAD = threading.Thread(target=_run, args=(_Q,), name="kundenlernen", daemon=True)
        _THREAD.start()
    if first:
        atexit.register(_at_exit)
        optout_accounts()   # Start: Widerspruchsliste einmal lesen und Anzahl loggen


def _run(q: queue.Queue) -> None:
    while True:
        batch = [q.get()]
        end = time.monotonic() + LINGER_S
        while len(batch) < BATCH_MAX:
            left = end - time.monotonic()
            if left <= 0 or _WAKE.is_set():   # jemand wartet (flush): nicht weiter sammeln
                break
            try:
                batch.append(q.get(timeout=min(left, WAKE_POLL_S)))
            except queue.Empty:
                continue
        while _WAKE.is_set() and len(batch) < BATCH_MAX:   # was schon da ist, geht im selben Batch mit
            try:
                batch.append(q.get_nowait())
            except queue.Empty:
                break
        try:
            _process(batch)
        except Exception as e:  # noqa: BLE001  der Sender stirbt nie
            _count("send_failed", len(batch))
            logger.warning("[kundenlernen] batch failed: %s n=%d", type(e).__name__, len(batch))
        finally:
            for _ in batch:
                q.task_done()


class _ReadError(Exception):
    """Ausnahme-Zustand nicht lesbar: nicht senden, nicht merken (fail-closed)."""


def _note_error(what: str, e: BaseException) -> None:
    global _ERR_LOGGED
    total = _count("skipped_error")
    if not _ERR_LOGGED:   # einmal je Prozess; die Summe steht im Zähler und in der Ende-Zeile
        _ERR_LOGGED = True
        logger.warning("[kundenlernen] %s nicht lesbar (%s): Ereignis NICHT gesendet, gesamt=%d",
                       what, type(e).__name__, total)


def _exempt(account: str) -> bool:
    """Konto in VH_FREE_EXEMPT_ACCOUNTS? Dieselbe Liste und Abfrage wie freetier.account_exempt,
    aber ein Lesefehler wird NICHT zu False (das hieße senden), sondern _ReadError: der
    Aufrufer verwirft und zählt. Nur ein sauber gelesenes Ergebnis kommt in den Cache."""
    now = time.monotonic()
    hit = _EXEMPT.get(account)
    if hit and hit[1] > now:
        return hit[0]
    from . import freetier  # noqa: PLC0415

    allowed = freetier.exempt_accounts()
    val = False
    if allowed:
        from .billing import db  # noqa: PLC0415

        try:
            conn = db.connect()
            try:
                rows = conn.execute(
                    "SELECT o.provider, o.subject FROM accounts a"
                    " JOIN oauth_identities o ON o.email = a.email"
                    " WHERE a.id = ? AND a.email_verified_at IS NOT NULL", (account,)).fetchall()
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001
            raise _ReadError("Ausnahme-Konto") from e
        val = any((r[0], str(r[1])) in allowed for r in rows)
    if len(_EXEMPT) > MEMO_MAX:
        _EXEMPT.clear()
    _EXEMPT[account] = (val, now + EXEMPT_CACHE_S)
    return val


def _resolve_room(room: str) -> str | None:
    """Konto eines Raums (wie billing_routes.note_agent_join) oder None. "" = interner Raum:
    Admin-/Operator-Raum (free_rooms.exempt), Review-Raum oder Ausnahme-Merkmal am Raum, also
    alles, was das Ledger als operator/review/owner führt. Lesefehler -> _ReadError."""
    from . import freetier, review_room  # noqa: PLC0415
    from .billing import db  # noqa: PLC0415

    try:
        conn = freetier.connect()
        try:
            row = conn.execute("SELECT keys, exempt, account FROM free_rooms WHERE room = ?", (room,)).fetchone()
        finally:
            conn.close()
        if row is not None and row[1]:
            return ""
        if review_room.is_review_room(room):
            return ""
        acc = row[2] if row is not None and row[2] else None
        if acc is None:
            b = db.room_binding(room)
            acc = b[0] if b else None
    except Exception as e:  # noqa: BLE001
        raise _ReadError("Raum") from e
    if acc is None:
        return None
    allowed = freetier.exempt_keys()
    if row is not None and allowed and any(k in allowed for k in (row[0] or "").split(",") if k):
        return ""
    return acc


def _source(event: str, src_room: str | None, src_checkout: str | None) -> dict[str, str]:
    """Quelle und Kampagne aus dem Funnel-Etikett des Raums (nur lesend). Fehlt Etikett oder
    Datei, oder erlaubt das Ereignis die Schlüssel nicht: {}. Fehler -> {} (eine Logzeile)."""
    if "source" not in EVENTS[event] or not (src_room or src_checkout):
        return {}
    try:
        from . import funnel_store  # noqa: PLC0415

        room = src_room
        if not room and src_checkout:
            from .billing import db  # noqa: PLC0415

            room = db.checkout_room(src_checkout)
        path = funnel_store.db_path()
        if not room or not path.exists():
            return {}
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
        try:
            row = conn.execute("SELECT source, campaign FROM room_source WHERE room = ?", (room,)).fetchone()
        except sqlite3.OperationalError:   # Tabelle fehlt (noch nie geschrieben)
            return {}
        finally:
            conn.close()
        if row is None:
            return {}
        out: dict[str, str] = {}
        for key, v in (("source", row[0]), ("campaign", row[1])):
            if not v:
                continue   # keine Kampagne: weglassen, kein Verlust
            if _text_ok(key, v):   # derselbe Filter wie für alle Textwerte (nie IP-/E-Mail-artig)
                out[key] = v
            else:
                total = _count("dropped_props")
                logger.warning("[kundenlernen] %s: %s verworfen (nicht erlaubt), gesamt=%d", event, key, total)
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning("[kundenlernen] source read failed: %s", type(e).__name__)
        return {}


def _event(account: str, event: str, props: dict, ts: float) -> dict:
    return {
        "event": event,
        "distinct_id": account,
        "timestamp": datetime.fromtimestamp(ts, UTC).isoformat(),
        "properties": {**props, "$geoip_disable": True, "$lib": LIB},
    }


def _process(batch: list[tuple]) -> None:
    out: list[dict] = []
    for item in batch:
        if item[0] == _READY:   # Besuchslernen: schon geprüft und fertig gebaut
            out.append(item[1])
            continue
        account, room, event, props, ts, src_room, src_checkout = item
        try:
            if account is None:
                account = _resolve_room(room)
                if account is None:
                    _count("no_account")
                    continue
            if account == "" or _exempt(account):
                _count("skipped_exempt")
                continue
            if account in optout_accounts():
                _count("skipped_optout")
                continue
            if not _ACCOUNT_RE.match(account):
                _count("no_account")
                continue
            # agent_joined: erst hier merken, wenn Konto und Ausnahme sauber gelesen sind und das
            # Ereignis wirklich in den Batch geht. Lesefehler oder "Raum hat noch kein Konto"
            # davor merken nichts, der nächste Beitritt wird wieder geprüft.
            if event == "agent_joined" and room and _seen(_JOIN_SEEN, (room, props.get("kind") or "")):
                _count("skipped_repeat")
                continue
            out.append(_event(account, event, {**props, **_source(event, src_room, src_checkout)}, ts))
        except _ReadError as e:
            _note_error(str(e), e.__cause__ or e)
        except Exception as e:  # noqa: BLE001
            _count("send_failed")
            logger.warning("[kundenlernen] prepare failed: %s", type(e).__name__)
    if not out:
        return
    key = _key()
    if not key:
        return
    err = ""
    for _ in range(SEND_TRIES):
        try:
            _post(_host() + "/batch/", {"api_key": key, "batch": out})
            _count("sent", len(out))
            return
        except Exception as e:  # noqa: BLE001
            err = type(e).__name__
    total = _count("send_failed", len(out))
    logger.warning("[kundenlernen] send failed: %s n=%d, verloren gesamt=%d", err, len(out), total)


def _post(url: str, payload: dict) -> None:
    """Der einzige Netzwerkaufruf (Tests ersetzen genau diese Funktion)."""
    req = urllib.request.Request(
        url, data=json.dumps(payload, separators=(",", ":")).encode(),
        headers={"Content-Type": "application/json", "User-Agent": LIB}, method="POST")
    with urllib.request.urlopen(req, timeout=_http_timeout()) as r:
        r.read(1024)


def _http_timeout() -> float:
    """Wartet jemand synchron (flush am Call-Ende), darf der Versuch nicht länger dauern als
    dessen Warten."""
    return min(HTTP_TIMEOUT_S, CALL_END_FLUSH_S) if _WAKE.is_set() else HTTP_TIMEOUT_S


def flush(timeout: float = EXIT_FLUSH_S) -> bool:
    """Warten, bis die Schlange abgearbeitet ist (Call-Ende, Tests, Prozessende). True = leer.
    Weckt den Sender sofort: solange jemand wartet, sammelt er nicht (keine LINGER_S)."""
    q = _Q
    end = time.monotonic() + max(0.0, timeout)
    _WAKE.set()
    try:
        with q.all_tasks_done:
            while q.unfinished_tasks:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                q.all_tasks_done.wait(left)
        return True
    finally:
        _WAKE.clear()


def _at_exit() -> None:
    try:
        if os.getpid() != _PID:
            return
        done = flush(EXIT_FLUSH_S)
        c = counts()
        if (not done or c["dropped_full"] or c["send_failed"] or c["dropped_props"]
                or c["skipped_error"] or c["skipped_repeat"]):
            logger.warning("[kundenlernen] Ende: sent=%d dropped_full=%d send_failed=%d dropped_props=%d"
                           " skipped_error=%d skipped_repeat=%d offen=%d", c["sent"], c["dropped_full"],
                           c["send_failed"], c["dropped_props"], c["skipped_error"], c["skipped_repeat"],
                           _Q.unfinished_tasks)
    except Exception:  # noqa: BLE001, S110
        pass


# ----- Helfer für die Aufrufstellen (je eine Zeile dort, alle werfen nie) -------------------
def note_login_method(token: str | None, method: str) -> None:
    """OAuth-Callback: merken, dass dieser Login-Link von Google/GitHub kam. Nur der Hash des
    Links, nur im Speicher, kurz. Fehlt der Eintrag beim Einlösen (z. B. Neustart
    dazwischen), meldet logged_in() method=email."""
    try:
        if not enabled() or not token:
            return
        now = time.monotonic()
        with _LOCK:
            for k in [k for k, (_m, exp) in _METHODS.items() if exp <= now]:
                del _METHODS[k]
            while len(_METHODS) >= _METHOD_MAX:
                _METHODS.popitem(last=False)
            _METHODS[hashlib.sha256(token.encode()).hexdigest()] = (method, now + _METHOD_TTL_S)
    except Exception as e:  # noqa: BLE001
        logger.warning("[kundenlernen] note method failed: %s", type(e).__name__)


def logged_in(account_id: str, created: bool, token: str | None) -> None:
    """Login-Link eingelöst (billing_routes.api_login_verify): logged_in, bei neuem Konto
    davor account_created."""
    try:
        if not enabled():
            return
        method = "email"
        if token:
            with _LOCK:
                hit = _METHODS.pop(hashlib.sha256(token.encode()).hexdigest(), None)
            if hit and hit[1] > time.monotonic():
                method = hit[0]
        if created:
            capture(account_id, "account_created", {"method": method})
        capture(account_id, "logged_in", {"method": method})
    except Exception as e:  # noqa: BLE001
        logger.warning("[kundenlernen] login failed: %s", type(e).__name__)


def call_started(account_id: str | None, mode: str, wallet: str | None, free_keys: Any,
                 entry: str | None = None, room: str | None = None) -> None:
    """Neuer Raum mit Zahler (neben billing_routes.register_new_room). Konto = Anfragender,
    sonst das zahlende Wallet-Konto; ohne Konto (anonymer Gratis-Call) wird nichts gesendet.
    pay: free = Gratis-Budget zuerst (has_balance: Guthaben dahinter), wallet = nur Guthaben,
    none = ungezählt (Gratis und Gating aus)."""
    pay = "free" if free_keys is not None else ("wallet" if wallet else "none")
    capture(account_id or wallet, "call_started",
            {"pay": pay, "mode": mode, "entry": entry, "has_balance": bool(wallet)},
            free_keys=free_keys, src_room=room)


def call_started_pending(room: str, account_id: str | None, mode: str, wallet: str | None,
                         free_keys: Any, entry: str | None = None) -> None:
    """agent_call.before_human_join kennt Zahler und Konto, der Raum entsteht aber erst danach
    (server._issue). Hier nur merken (Speicher, begrenzt); call_started_commit sendet."""
    try:
        if not enabled() or not room:
            return
        with _LOCK:
            while len(_PENDING) >= MEMO_MAX:
                _PENDING.popitem(last=False)
            _PENDING[room] = (account_id, mode, wallet, free_keys, entry, time.monotonic())
    except Exception as e:  # noqa: BLE001
        logger.warning("[kundenlernen] pending failed: %s", type(e).__name__)


def call_started_commit(room: str) -> None:
    """Raum ist angelegt: das gemerkte call_started senden (einmal; ohne Merker nichts)."""
    try:
        with _LOCK:
            hit = _PENDING.pop(room, None)
        if hit and time.monotonic() - hit[5] < 60.0:
            call_started(hit[0], hit[1], hit[2], hit[3], hit[4], room)
    except Exception as e:  # noqa: BLE001
        logger.warning("[kundenlernen] commit failed: %s", type(e).__name__)


def _seen(memo: OrderedDict, key: Any, ttl: float | None = None) -> bool:
    """True = schon gemerkt (innerhalb ttl). Sonst merken; der Merker ist begrenzt."""
    now = time.monotonic()
    with _LOCK:
        hit = memo.get(key)
        if hit is not None and (ttl is None or now - hit < ttl):
            return True
        memo.pop(key, None)
        while len(memo) >= MEMO_MAX:
            memo.popitem(last=False)
        memo[key] = now
    return False


def free_limit_at_start(account_id: str | None, mode: str, free_keys: Any = None) -> None:
    """Neuer Call abgelehnt (402 free_limit, billing_routes.payer_for_call). Die Seite kann das
    beliebig oft auslösen: höchstens ein Ereignis je Konto je Stunde, der Rest wird gezählt
    (skipped_repeat)."""
    try:
        if not enabled():
            return
        if not account_id:
            _count("no_account")
            return
        if _seen(_START_SEEN, account_id, START_LIMIT_S):
            _count("skipped_repeat")
            return
        capture(account_id, "free_limit_reached", {"at": "start", "mode": mode}, free_keys=free_keys)
    except Exception as e:  # noqa: BLE001
        logger.warning("[kundenlernen] free_limit failed: %s", type(e).__name__)


def agent_joined(room: str, *, kind: str | None, owner_agent: bool, has_owner_key: bool) -> None:
    """Externer Agent tritt bei (server.py, neben billing_routes.note_agent_join). Das Konto
    des Raums sucht der Sender-Thread; Gast-Raum ohne Konto und interner Raum: nichts.
    Höchstens einmal je Raum und Agent-Art (Token-Erneuerung und Wiederbeitritt zählen nicht
    neu); Wiederholungen werden gezählt (skipped_repeat)."""
    try:
        if not enabled() or not room:
            return
        with _LOCK:
            known = (room, kind if _text_ok("kind", kind) else "") in _JOIN_SEEN   # nur nachsehen
        if known:
            _count("skipped_repeat")
            return
        capture(None, "agent_joined",
                {"kind": kind or None, "owner_agent": bool(owner_agent), "has_owner_key": bool(has_owner_key)},
                room=room)
    except Exception as e:  # noqa: BLE001
        logger.warning("[kundenlernen] agent_joined failed: %s", type(e).__name__)


def call_ended(rec: dict, *, sync_s: float = 0.0) -> None:
    """Endzeile des Call-Ledgers ist geschrieben (billing/ledger.py CallLedger.write, einmal
    je Job). Nur Kunden-Calls: payer_category free oder wallet mit Konto; review, operator,
    owner und anonymous senden nichts. Ende wegen free_limit / wallet_empty zusätzlich als
    free_limit_reached / balance_empty.

    sync_s > 0 (nur CallLedger.write, also Worker-Job am Call-Ende, nie ein HTTP-Request):
    danach höchstens so lange warten, bis gesendet ist. Der Job-Prozess endet gleich danach;
    ein Daemon-Thread überlebt das nicht und atexit läuft in forkserver-Kindern nicht."""
    try:
        if not enabled():
            return
        pay = rec.get("payer_category")
        acc = rec.get("account_id")
        if pay not in ("free", "wallet"):
            if pay == "anonymous":
                _count("no_account")
            return
        if not acc:
            _count("no_account")
            return
        mode = rec.get("mode")
        reason = str(rec.get("end_reason") or "unknown").split(":", 1)[0].lower()
        capture(acc, "call_ended", {
            "duration_s": int(rec.get("duration_s") or 0),
            "cost_ueur": int(rec.get("billed_ueur") or 0),
            "free_ueur": int(rec.get("charged_free_ueur") or 0),
            "wallet_ueur": int(rec.get("charged_wallet_ueur") or 0),
            "pay": pay, "mode": mode,
            "end_reason": reason if _REASON_RE.match(reason) else "other",
        }, src_room=rec.get("room"))
        if reason == "free_limit":
            capture(acc, "free_limit_reached", {"at": "call", "mode": mode})
        elif reason == "wallet_empty":
            capture(acc, "balance_empty", {"at": "call", "mode": mode})
        if sync_s > 0 and not flush(sync_s):   # Logzeile HIER, der Prozess endet gleich
            logger.warning("[kundenlernen] Call-Ende: nach %.1f s nicht gesendet, offen=%d (verloren, wenn"
                           " der Prozess jetzt endet)", sync_s, _Q.unfinished_tasks)
    except Exception as e:  # noqa: BLE001
        logger.warning("[kundenlernen] call_ended failed: %s", type(e).__name__)


def reset_for_tests() -> None:
    """Zähler, Caches und Schlange leeren (der Thread, falls gestartet, läuft weiter)."""
    global _FULL_LOG_AT, _ERR_LOGGED, _BADKEY_LOGGED, _OPTOUT
    flush(1.0)
    with _LOCK:
        for k in _COUNT_KEYS:
            _COUNTS[k] = 0
        _EXEMPT.clear()
        _METHODS.clear()
        _START_SEEN.clear()
        _JOIN_SEEN.clear()
        _PENDING.clear()
        _FULL_LOG_AT = 0.0
        _ERR_LOGGED = False
        _BADKEY_LOGGED = False
        _OPTOUT = None
