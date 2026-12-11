"""Dauerhafter Demo-Raum für das Review im Anthropic-Directory (Produktentscheidung 09.10.2026).

Ein fester Raum (fester Slug, Env VH_REVIEW_ROOM_SLUG) mit langlebigen Einladungen, nur
für Reviewer von Konnektor und Plugin. Admin (Bearer VOICEHOOK_LIVE_KEY, nie in der URL;
ohne Key 404, wie /api/admin/free-pot):

    POST   /api/admin/review-room  {ttl_days?}  anlegen bzw. rotieren -> room_url + agent_url
    GET    /api/admin/review-room[?reveal=1]    Stand (Budget, Limits); reveal=1 auch die
                                                aktuellen Links (gleiche Generation, gleicher Code)
    DELETE /api/admin/review-room               widerrufen: alle Einladungen sofort ungültig,
                                                laufender Call endet (Raum gelöscht)

Einladungen (tokens.mint_review_invite): HMAC über Raum, Ablauf, Generation und Rolle.
Rotieren und Widerrufen erhöhen die Generation, jede ältere Einladung ist danach
ungültig ("revoked"). Rolle "h" = Raum-Link für den Menschen (gilt auch für den Agent-
Join, weil die Oberfläche im Call genau diesen Link zum Kopieren anbietet), "o" =
Agent-Einladung (nur Operator-Join; startet nie selbst einen Call).

Kosten: eigener Topf in ECHTEN Kosten (cost_usd x USD_EUR, wie der interne Gratis-Deckel),
weder Inhabers Wallet noch der allgemeine Gratis-Topf. Monatsdeckel VH_REVIEW_EUR_MONTH
(Default 15), Tagesdeckel VH_REVIEW_EUR_DAY (Default 3), kaputt/negativ -> 0 = gesperrt.
Der Worker bucht jedes Kostenereignis hier (ReviewBudget); ist ein Deckel erreicht,
kurze Ansage und Call-Ende (Grund review_budget), neue Calls 402. Ledger: payer_category
"review".

Limits je UTC-Tag: VH_REVIEW_CALLS_PER_DAY (Default 10) neue Calls, VH_REVIEW_JOINS_PER_DAY
(Default 60) Token für den Raum (Mensch und Agent, Reloads eingeschlossen). Gleichzeitig
läuft höchstens EIN Call: der Raum ist fest, wer während eines Calls öffnet, kommt in
denselben Call.

Fester Raum trotz "beendete Räume nie wiederbeleben" (freetier.ended_rooms): nur ein
Mensch mit gültigem Raum-Link öffnet ihn neu (Ende-Markierung weg, Zählung "neuer Call",
_issue legt ihn per CreateRoom an). Agent-Join in einen beendeten Raum: 409 mit Hinweis,
erst den Link im Browser zu öffnen. Sprache des Raums: Englisch (Reviewer).

Datenschutz: Einladungen und Links stehen nie im Log und nie in der Datenbank (sie
werden aus Raum, Ablauf, Generation und INVITE_SECRET jedes Mal neu berechnet).
Datei: $VOICEHOOK_STATE_DIR/review.sqlite.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .slug import is_valid_slug
from .tokens import mint_review_invite

logger = logging.getLogger("voicehook.review")

router = APIRouter()

DEFAULT_SLUG = "voicehook-review-room-DEMO"
ENV_SLUG = "VH_REVIEW_ROOM_SLUG"
DEFAULT_TTL_DAYS = 60
MAX_TTL_DAYS = 90
DEFAULT_EUR_MONTH = 15.0
DEFAULT_EUR_DAY = 3.0
DEFAULT_CALLS_PER_DAY = 10
DEFAULT_JOINS_PER_DAY = 60
UEUR_PER_EUR = 1_000_000
PAYER = "review"
END_REASON = "review_budget"

_INIT_LOCK = threading.Lock()
_INITIALIZED: set[str] = set()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_room (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    room TEXT NOT NULL,
    gen INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0,
    call_open INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS review_usage (
    day TEXT PRIMARY KEY,
    month TEXT NOT NULL,
    real_ueur INTEGER NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT 0,
    joins INTEGER NOT NULL DEFAULT 0
);
"""


# ----- Konfiguration ----------------------------------------------------------------

def slug() -> str:
    """Fester Slug (muss slug.SLUG_RE erfüllen, sonst startet der Web-Client nicht)."""
    v = os.environ.get(ENV_SLUG, "").strip()
    return v if v and is_valid_slug(v) else DEFAULT_SLUG


def _env_eur(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        v = float(raw)
    except ValueError:
        return 0.0
    return v if math.isfinite(v) and v >= 0 else 0.0  # kaputt -> gesperrt, nie unbegrenzt


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def month_cap_ueur() -> int:
    return round(_env_eur("VH_REVIEW_EUR_MONTH", DEFAULT_EUR_MONTH) * UEUR_PER_EUR)


def day_cap_ueur() -> int:
    return round(_env_eur("VH_REVIEW_EUR_DAY", DEFAULT_EUR_DAY) * UEUR_PER_EUR)


def calls_per_day() -> int:
    return _env_int("VH_REVIEW_CALLS_PER_DAY", DEFAULT_CALLS_PER_DAY)


def joins_per_day() -> int:
    return _env_int("VH_REVIEW_JOINS_PER_DAY", DEFAULT_JOINS_PER_DAY)


# ----- Datenbank --------------------------------------------------------------------

def db_path() -> Path:
    return Path(os.environ.get("VOICEHOOK_STATE_DIR", "/opt/voicehook/state")) / "review.sqlite"


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None, check_same_thread=False)
    with contextlib.suppress(sqlite3.DatabaseError):
        conn.execute("PRAGMA journal_mode=WAL")
    key = str(path)
    if key not in _INITIALIZED:
        with _INIT_LOCK:
            if key not in _INITIALIZED:
                conn.executescript(_SCHEMA)
                _INITIALIZED.add(key)
    return conn


def _day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now))


def _month(now: float) -> str:
    return time.strftime("%Y-%m", time.gmtime(now))


def _state(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute(
        "SELECT room, gen, expires_at, revoked, call_open FROM review_room WHERE id = 1").fetchone()
    if row is None:
        return None
    return {"room": row[0], "gen": int(row[1]), "expires_at": int(row[2]),
            "revoked": bool(row[3]), "call_open": bool(row[4])}


def state() -> dict | None:
    conn = connect()
    try:
        return _state(conn)
    finally:
        conn.close()


def _active(st: dict | None, now: float) -> bool:
    return st is not None and not st["revoked"] and now <= st["expires_at"]


def invite_current(room: str, gen: int, *, now: float | None = None) -> bool:
    """Gehört eine Review-Einladung zur aktuellen Generation dieses Raums (nicht widerrufen,
    nicht abgelaufen)? Lesefehler -> False (fail-closed)."""
    now = time.time() if now is None else now
    try:
        st = state()
    except Exception as e:  # noqa: BLE001
        logger.error("[review] state unreadable: %s", type(e).__name__)
        return False
    return _active(st, now) and st["room"] == room and st["gen"] == int(gen)


def is_review_room(room: str, *, now: float | None = None) -> bool:
    """Ist `room` der aktive Review-Raum? (Server: Zahler bekannt; Worker: eigener Topf.)
    Lesefehler -> False."""
    now = time.time() if now is None else now
    try:
        st = state()
    except Exception as e:  # noqa: BLE001
        logger.error("[review] state unreadable: %s", type(e).__name__)
        return False
    return _active(st, now) and st["room"] == room


def rotate(ttl_days: int = DEFAULT_TTL_DAYS, *, now: float | None = None) -> dict:
    """Anlegen bzw. rotieren: neue Generation (alte Einladungen ungültig), neuer Ablauf."""
    now = time.time() if now is None else now
    ttl_days = max(1, min(int(ttl_days), MAX_TTL_DAYS))
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            st = _state(conn)
            gen = (st["gen"] if st else 0) + 1
            conn.execute(
                "INSERT OR REPLACE INTO review_room (id, room, gen, expires_at, revoked, call_open,"
                " updated_at) VALUES (1, ?, ?, ?, 0, ?, ?)",
                (slug(), gen, int(now) + ttl_days * 86400, 1 if st and st["call_open"] else 0, now),
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        return _state(conn)
    finally:
        conn.close()


def revoke(*, now: float | None = None) -> dict | None:
    """Widerrufen: Generation erhöhen und sperren. None = es gab nie einen Review-Raum."""
    now = time.time() if now is None else now
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            st = _state(conn)
            if st is None:
                conn.execute("ROLLBACK")
                return None
            conn.execute("UPDATE review_room SET gen = gen + 1, revoked = 1, call_open = 0,"
                         " updated_at = ? WHERE id = 1", (now,))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        return _state(conn)
    finally:
        conn.close()


def _usage(conn: sqlite3.Connection, now: float) -> dict:
    day, month = _day(now), _month(now)
    row = conn.execute(
        "SELECT COALESCE(SUM(real_ueur), 0),"
        " COALESCE(SUM(CASE WHEN day = ? THEN real_ueur ELSE 0 END), 0),"
        " COALESCE(SUM(CASE WHEN day = ? THEN calls ELSE 0 END), 0),"
        " COALESCE(SUM(CASE WHEN day = ? THEN joins ELSE 0 END), 0)"
        " FROM review_usage WHERE month = ?", (day, day, day, month)).fetchone()
    month_used, day_used, calls, joins = (int(x) for x in row)
    m_cap, d_cap = month_cap_ueur(), day_cap_ueur()
    reason = None
    if month_used >= m_cap:
        reason = "month_cap"
    elif day_used >= d_cap:
        reason = "day_cap"
    return {"month": month, "day": day, "month_used_ueur": month_used, "month_cap_ueur": m_cap,
            "day_used_ueur": day_used, "day_cap_ueur": d_cap, "calls_today": calls,
            "joins_today": joins, "exhausted": reason is not None, "reason": reason}


def usage(*, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    conn = connect()
    try:
        return _usage(conn, now)
    finally:
        conn.close()


def _bump(conn: sqlite3.Connection, now: float, *, real_ueur: int = 0, calls: int = 0,
          joins: int = 0) -> None:
    conn.execute(
        "INSERT INTO review_usage (day, month, real_ueur, calls, joins) VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(day) DO UPDATE SET real_ueur = real_ueur + excluded.real_ueur,"
        " calls = calls + excluded.calls, joins = joins + excluded.joins",
        (_day(now), _month(now), int(real_ueur), int(calls), int(joins)))


def book_real_ueur(real_ueur: int, *, now: float | None = None) -> dict:
    """Echte Kosten eines Kostenereignisses buchen; liefert den Stand danach."""
    now = time.time() if now is None else now
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if real_ueur > 0:
                _bump(conn, now, real_ueur=real_ueur)
            out = _usage(conn, now)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        return out
    finally:
        conn.close()


# ----- Zugang: Mensch öffnet den Raum, Agent tritt bei ------------------------------

_BUDGET_MSG = "the budget of this review room is used up for now, please try again tomorrow"


def _room_ended(room: str) -> bool:
    from . import freetier  # noqa: PLC0415

    return freetier.room_ended(room) is not None


def _reopen(room: str) -> None:
    """Ende-Markierung des letzten Calls entfernen (nur der Review-Raum, nur hier)."""
    from . import freetier  # noqa: PLC0415

    conn = freetier.connect()
    try:
        conn.execute("DELETE FROM ended_rooms WHERE room = ?", (room,))
        conn.commit()
    finally:
        conn.close()


def before_human_join(room: str, role: str, *, now: float | None = None) -> None:
    """Prüfungen vor dem Token für einen Menschen (Raum-Link). Wirft HTTPException:
    403 Agent-Einladung, 402 Budget leer, 429 Tageslimit. Ein neuer Call (Raum beendet
    oder seit dem Rotieren nie geöffnet) zählt als Call und öffnet den Raum wieder."""
    if role != "h":
        raise HTTPException(status_code=403, detail=(
            "invalid invite: this is the agent invite, open the room link in the browser"))
    now = time.time() if now is None else now
    ended = _room_ended(room)
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            st = _state(conn)
            if not _active(st, now) or st["room"] != room:
                raise HTTPException(status_code=403, detail="invalid invite: revoked")
            u = _usage(conn, now)
            if u["exhausted"]:
                raise HTTPException(status_code=402, detail=_BUDGET_MSG)
            if u["joins_today"] >= joins_per_day():
                raise HTTPException(status_code=429, detail="too many joins for the review room today")
            new_call = ended or not st["call_open"]
            if new_call and u["calls_today"] >= calls_per_day():
                raise HTTPException(status_code=429, detail="too many calls in the review room today")
            _bump(conn, now, joins=1, calls=1 if new_call else 0)
            if new_call:
                conn.execute("UPDATE review_room SET call_open = 1 WHERE id = 1")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    if ended:
        _reopen(room)
    if new_call:
        logger.info("[review] call opened room=%s", room)


def before_operator_join(room: str, *, now: float | None = None) -> None:
    """Prüfungen vor dem Token für einen Agenten (MCP/Bridge/CLI). 409, solange kein
    Mensch den Raum geöffnet hat (beendeter Raum wird nur über den Raum-Link neu
    geöffnet); 429 Tageslimit."""
    now = time.time() if now is None else now
    if _room_ended(room):
        raise HTTPException(status_code=409, detail=(
            "no human in the review room: open the room link in a browser first, then join"))
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            u = _usage(conn, now)
            if u["joins_today"] >= joins_per_day():
                raise HTTPException(status_code=429, detail="too many joins for the review room today")
            _bump(conn, now, joins=1)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


# ----- Worker: eigener Kostentopf ---------------------------------------------------

class ReviewBudget:
    """Kostentopf des Review-Raums im Worker. `active` wird EINMAL beim Start gelesen.
    book(usd) bucht die echten Kosten und liefert genau EINMAL True, sobald ein Deckel
    erreicht ist (dann Ansage + Call-Ende). Schreib-/Lesefehler zählen als erschöpft."""

    def __init__(self, room: str) -> None:
        self.room = room
        self.active = False
        self.exhausted = False
        self.booked_ueur = 0

    def load(self) -> bool:
        self.active = is_review_room(self.room)
        return self.active

    def check_start(self) -> bool:
        """True = Topf schon beim Start leer (Server lässt das eigentlich nicht zu)."""
        if not self.active:
            return False
        try:
            empty = usage()["exhausted"]
        except Exception as e:  # noqa: BLE001
            logger.error("[review] usage unreadable: %s", type(e).__name__)
            empty = True
        if empty:
            self.exhausted = True
        return empty

    def book(self, usd: float) -> bool:
        if not self.active or usd <= 0 or self.exhausted:
            return False
        from .billing import pricing  # noqa: PLC0415

        real = pricing.real_ueur(usd)
        try:
            st = book_real_ueur(real)
            self.booked_ueur += real
            empty = st["exhausted"]
        except Exception as e:  # noqa: BLE001
            logger.error("[review] book failed: %s", type(e).__name__)
            empty = True
        if empty:
            self.exhausted = True
            logger.warning("[review] budget reached in room=%s, ending call", self.room)
        return empty


# ----- Admin-Endpunkte --------------------------------------------------------------

def _require_admin(request: Request) -> None:
    from .admin_funnel import _require_admin as require  # noqa: PLC0415  (eine Auth-Quelle)

    require(request)


def _base_url() -> str:
    return os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")


def links(st: dict) -> dict:
    """Raum-Link (Mensch) und Agent-Link der aktuellen Generation. Nie loggen."""
    base, room = _base_url(), st["room"]
    human = mint_review_invite(room, st["expires_at"], st["gen"], "h")
    agent = mint_review_invite(room, st["expires_at"], st["gen"], "o")
    return {"room_url": f"{base}/r/{room}?invite={human}&lang=en&go=1",
            "agent_url": f"{base}/r/{room}?invite={agent}"}


def _eur(ueur: int) -> float:
    return round(int(ueur) / UEUR_PER_EUR, 4)


def _report(st: dict | None, now: float, *, reveal: bool = False) -> dict:
    u = usage(now=now)
    out: dict = {
        "room": st["room"] if st else slug(),
        "exists": st is not None,
        "active": _active(st, now),
        "generation": st["gen"] if st else 0,
        "revoked": bool(st and st["revoked"]),
        "expires_at": (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(st["expires_at"]))
                       if st else None),
        "budget": {"month": u["month"], "month_used_eur": _eur(u["month_used_ueur"]),
                   "month_cap_eur": _eur(u["month_cap_ueur"]), "day_used_eur": _eur(u["day_used_ueur"]),
                   "day_cap_eur": _eur(u["day_cap_ueur"]), "exhausted": u["exhausted"]},
        "limits": {"calls_today": u["calls_today"], "calls_per_day": calls_per_day(),
                   "joins_today": u["joins_today"], "joins_per_day": joins_per_day(),
                   "concurrent_calls": 1},
    }
    if reveal and _active(st, now):
        out.update(links(st))
    return out


class ReviewRoomRequest(BaseModel):
    ttl_days: int = Field(DEFAULT_TTL_DAYS, ge=1, le=MAX_TTL_DAYS)


@router.post("/api/admin/review-room")
def admin_review_room_rotate(request: Request, req: ReviewRoomRequest | None = None) -> dict:
    """Review-Raum anlegen bzw. rotieren (alte Einladungen ungültig). Antwort mit Links."""
    _require_admin(request)
    now = time.time()
    st = rotate((req or ReviewRoomRequest()).ttl_days, now=now)
    logger.info("[review] rotated room=%s gen=%d", st["room"], st["gen"])
    return _report(st, now, reveal=True)


@router.get("/api/admin/review-room")
def admin_review_room_status(request: Request, reveal: int = 0) -> dict:
    """Stand des Review-Raums; reveal=1 liefert die aktuellen Links (keine Rotation)."""
    _require_admin(request)
    now = time.time()
    return _report(state(), now, reveal=reveal == 1)


@router.delete("/api/admin/review-room")
def admin_review_room_revoke(request: Request) -> dict:
    """Widerrufen: alle Einladungen sofort ungültig, ein laufender Call endet."""
    _require_admin(request)
    now = time.time()
    st = revoke(now=now)
    if st is None:
        raise HTTPException(status_code=404, detail="no review room")
    from . import freetier  # noqa: PLC0415

    try:
        freetier.mark_room_ended(st["room"], "review_revoked", now)
    except Exception as e:  # noqa: BLE001
        logger.error("[review] mark ended failed: %s", type(e).__name__)
    _delete_lk_room(st["room"])
    logger.info("[review] revoked room=%s gen=%d", st["room"], st["gen"])
    return _report(st, now)


def _delete_lk_room(room: str) -> None:
    """Laufenden Call beenden (DeleteRoom, Box-lokal). Fehler nur loggen."""
    from . import server as srv  # noqa: PLC0415  (server bindet diesen Router ein)

    api_key = os.environ.get("LIVEKIT_API_KEY", "")
    api_secret = os.environ.get("LIVEKIT_API_SECRET", "")
    if not api_key or not api_secret:
        return
    req = urllib.request.Request(
        f"{srv._lk_http_url()}/twirp/livekit.RoomService/DeleteRoom", method="POST",
        data=json.dumps({"room": room}).encode(),
        headers={"Authorization": f"Bearer {srv._lk_admin_jwt(api_key, api_secret, room, create=True)}",
                 "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=3).read()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        logger.warning("[review] delete room %s: %s", room, type(e).__name__)
