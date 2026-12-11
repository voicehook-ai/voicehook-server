"""Fähigkeiten der Teilnehmer je Konto über Calls hinweg merken (Produktentscheidung 27.10.2026: "Ja, dauerhaft merken").

Baut auf abilities.py auf (AbilityLog je Call). Hier: Speicher im Konto, Vorladen, API.

  * Tabelle account_abilities in billing.sqlite (billing/db.py): account_id, who (Chip-Label des Agenten,
    nie Menschenname, nie Telefonnummer), ability (kurzer Satz, max 120 Zeichen), kind (Schlüssel der
    Mustertabelle, z. B. browser, ssh:devbox, x:<satz>), source (detected | declared), first_seen,
    last_seen (ISO UTC). UNIQUE(account_id, who, kind). Keine Gesprächsinhalte.
  * Schreiben: bei jedem im Call neu erkannten oder erneut bestätigten Eintrag (idempotenter Upsert,
    last_seen neu). Konto = Zahler bzw. angemeldeter Ersteller des Raums (vocab.room_payer-Regel,
    serverseitig aus der SQLite, nie aus Raum-Metadaten). Gast-Raum ohne Konto: nichts.
  * Vorladen beim Job-Start: Einträge mit last_seen jünger als RETENTION_DAYS (90 Tage) als "bekannt
    aus früheren Calls" im AbilityLog. Ältere werden nicht geladen und beim Laden/Schreiben gelöscht.
  * GET /api/me/abilities, POST /api/me/abilities/delete {ids | kind+who}: nur angemeldet, eigenes Konto.
  * Logs nur Anzahlen, nie Texte.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from .abilities import TEXT_MAX, AbilityLog
from .billing import db

logger = logging.getLogger("voicehook.account_abilities")

router = APIRouter()

RETENTION_DAYS = 90
WHO_MAX = 40
MAX_BODY = 20_000
_PHONE_RE = re.compile(r"\+?\d[\d\s\-/().]{5,}")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")


def clean_who(who: object) -> str | None:
    """Chip-Label des Agenten; Telefonnummern, Mails und Steuerzeichen werden abgelehnt."""
    w = " ".join(str(who or "").split())
    if not w or len(w) > WHO_MAX or _CTRL_RE.search(w) or "@" in w or _PHONE_RE.search(w):
        return None
    return w


def _cutoff(now: datetime | None = None) -> str:
    return ((now or datetime.now(UTC)) - timedelta(days=RETENTION_DAYS)).isoformat()


def _prune(conn, account_id: str, now: datetime | None = None) -> int:  # noqa: ANN001
    cur = conn.execute("DELETE FROM account_abilities WHERE account_id = ? AND last_seen < ?",
                       (account_id, _cutoff(now)))
    return cur.rowcount or 0


def upsert(account_id: str | None, entries: list[dict[str, Any]], now: datetime | None = None) -> int:
    """Einträge des Calls ins Konto (idempotent, last_seen neu). -> Anzahl geschrieben."""
    if not account_id:
        return 0
    ts = (now or datetime.now(UTC)).isoformat()
    n = 0
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _prune(conn, account_id, now)
            for e in entries:
                who, key = clean_who(e.get("who")), str(e.get("key") or "")[:80]
                ability = " ".join(str(e.get("de") or "").split())[:TEXT_MAX]
                if not who or not key or not ability or e.get("known"):
                    continue
                source = "declared" if e.get("source") == "declared" else "detected"
                conn.execute(
                    "INSERT INTO account_abilities (account_id, who, ability, kind, source, first_seen, last_seen)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT(account_id, who, kind) DO UPDATE SET ability = excluded.ability,"
                    " source = excluded.source, last_seen = excluded.last_seen",
                    (account_id, who, ability, key, source, ts, ts))
                n += 1
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    return n


def load(account_id: str | None, now: datetime | None = None) -> list[dict[str, Any]]:
    """Einträge des Kontos, last_seen nicht älter als 90 Tage (ältere werden gelöscht), neueste zuerst."""
    if not account_id:
        return []
    conn = db.connect()
    try:
        _prune(conn, account_id, now)
        rows = conn.execute(
            "SELECT id, who, ability, kind, source, first_seen, last_seen FROM account_abilities"
            " WHERE account_id = ? AND last_seen >= ? ORDER BY last_seen DESC, id DESC",
            (account_id, _cutoff(now))).fetchall()
    finally:
        conn.close()
    return [{"id": r["id"], "who": r["who"], "ability": r["ability"], "kind": r["kind"], "source": r["source"],
             "first_seen": r["first_seen"], "last_seen": r["last_seen"]} for r in rows]


def delete(account_id: str, *, ids: list[int] | None = None, kind: str | None = None,
           who: str | None = None) -> int:
    """Eigene Einträge löschen: über ids oder über kind (+ who). Fremde Konten bleiben unberührt."""
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            gone = 0
            if ids:
                q = ",".join("?" * len(ids))
                gone += conn.execute(f"DELETE FROM account_abilities WHERE account_id = ? AND id IN ({q})",
                                     (account_id, *ids)).rowcount or 0
            if kind:
                sql, args = "DELETE FROM account_abilities WHERE account_id = ? AND (kind = ? OR kind LIKE ?)", \
                    [account_id, kind, kind.replace("%", "").replace("_", "") + ":%"]
                if who:
                    sql += " AND who = ?"
                    args.append(who)
                gone += conn.execute(sql, args).rowcount or 0
            conn.execute("COMMIT")
            return gone
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def attach(log: AbilityLog, account_id: str | None) -> int:
    """Worker beim Job-Start: Konto-Einträge vorladen, neue Einträge des Calls ins Konto schreiben.
    Ohne Konto (Gast) passiert nichts. Fehler stören den Call nie. -> Anzahl vorgeladen."""
    if not account_id:
        return 0
    n = 0
    try:
        rows = [dict(r, key=r["kind"]) for r in load(account_id)]
        n = log.preload(rows)
        logger.info("[account_abilities] preloaded=%d", n)
    except Exception as e:  # noqa: BLE001
        logger.warning("[account_abilities] load failed: %s", type(e).__name__)

    def _write(entries: list[dict[str, Any]]) -> None:
        try:
            logger.info("[account_abilities] written=%d", upsert(account_id, entries))
        except Exception as e:  # noqa: BLE001
            logger.warning("[account_abilities] write failed: %s", type(e).__name__)

    def _sink(entries: list[dict[str, Any]]) -> None:
        try:
            asyncio.get_running_loop().create_task(asyncio.to_thread(_write, entries))
        except RuntimeError:
            _write(entries)

    log.on_account = _sink
    return n


# ----- API (Vorbild vocab.py) ------------------------------------------------------
def _limited(acc: str) -> None:
    from . import style_routes

    if not style_routes._rate_ok("abilities:" + acc, style_routes.ME_LIMIT, style_routes.ME_WINDOW):
        raise HTTPException(status_code=429, detail="rate_limited")


@router.get("/api/me/abilities")
def api_my_abilities(request: Request) -> dict:
    """Was Delta über die Agenten des angemeldeten Kontos weiß. Gast: 401."""
    from . import style_routes

    acc = style_routes._require_account(request)
    _limited(acc)
    return {"items": load(acc), "retention_days": RETENTION_DAYS}


@router.post("/api/me/abilities/delete")
async def api_delete_abilities(request: Request) -> dict:
    """Eigene Einträge löschen: {ids: [..]} oder {kind, who?}."""
    from . import style_routes

    acc = style_routes._require_account(request)
    _limited(acc)
    data = await style_routes._json_body(request, MAX_BODY)
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="object expected")
    ids = data.get("ids")
    kind, who = data.get("kind"), data.get("who")
    if ids is not None and (not isinstance(ids, list) or len(ids) > 200
                            or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids)):
        raise HTTPException(status_code=422, detail="ids: list of integers expected")
    if kind is not None and (not isinstance(kind, str) or not kind.strip() or len(kind) > 80):
        raise HTTPException(status_code=422, detail="kind: text expected")
    if who is not None and (not isinstance(who, str) or len(who) > 200):
        raise HTTPException(status_code=422, detail="who: text expected")
    if not ids and not kind:
        raise HTTPException(status_code=422, detail="ids or kind expected")
    gone = await asyncio.to_thread(delete, acc, ids=ids or None, kind=kind.strip() if kind else None,
                                   who=" ".join(who.split()) if who else None)
    logger.info("[account_abilities] removed=%d", gone)
    return {"removed": gone, "items": load(acc), "retention_days": RETENTION_DAYS}
