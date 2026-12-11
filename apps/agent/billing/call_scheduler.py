"""Termin-Anrufe (Agent ruft mich an, Teil 4 von 5, Produktentscheidung 19.10.2026).

Fällige Zeilen aus scheduled_calls (Kontoseite "Termine") werden einzeln beansprucht
(pending -> claimed, nur wenn noch pending: zwei Prozesse wählen nie dieselbe Zeile) und
über call_me.call_me mit reason 'scheduled' gewählt; danach 'done'. Dieselben Regeln wie
beim Agenten-Anruf (Schalter, Anbieter, Freigabe, Nummer, Anlass, Tageszähler, Budget,
Guthaben), nur die Ruhezeit gilt nicht: den Zeitpunkt hat der Mensch selbst gewählt.

Verpasst (Server war aus, mehr als LATE_S zu spät): 'cancelled' statt verspätet anrufen.
Läuft nur, solange VOICEHOOK_PHONE_CALLS an ist (Start-Hook in server.py).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from . import call_me, db

logger = logging.getLogger("voicehook.call_scheduler")

TICK_S = 30
LATE_S = 15 * 60
BATCH = 20


def _now() -> datetime:
    return datetime.now(UTC)


def _set(sid: int, status: str, *, only_from: str) -> bool:
    with db._Tx() as conn:
        cur = conn.execute("UPDATE scheduled_calls SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
                           (status, _now().isoformat(), sid, only_from))
        return cur.rowcount == 1


def due(now: datetime | None = None) -> list[tuple[int, str, str]]:
    """(id, account_id, at) aller fälligen offenen Termine, älteste zuerst."""
    now = now or _now()
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, account_id, at FROM scheduled_calls WHERE status = 'pending' AND at <= ?"
            " ORDER BY at ASC, id ASC LIMIT ?", (now.replace(microsecond=0).isoformat(), BATCH)).fetchall()
    finally:
        conn.close()
    return [(int(r["id"]), r["account_id"], r["at"]) for r in rows]


async def run_once(now: datetime | None = None) -> list[dict]:
    """Ein Durchlauf: jede fällige Zeile beanspruchen, wählen (oder verwerfen), abschließen."""
    now = now or _now()
    out: list[dict] = []
    for sid, acc, at in due(now):
        try:
            late = (now - datetime.fromisoformat(at)).total_seconds() > LATE_S
        except ValueError:
            late = True
        if late:
            if _set(sid, "cancelled", only_from="pending"):
                logger.info("[schedule] id=%d missed, cancelled", sid)
                out.append({"id": sid, "status": "missed"})
            continue
        if not _set(sid, "claimed", only_from="pending"):
            continue   # anderer Prozess war schneller oder Mensch hat abgesagt
        try:
            res = await call_me.call_me(acc, room="", reason="scheduled")
        except Exception as e:  # noqa: BLE001  ein kaputter Termin hält die anderen nicht auf
            logger.warning("[schedule] id=%d failed: %s", sid, type(e).__name__)
            res = {"status": "failed"}
        _set(sid, "done", only_from="claimed")
        out.append({"id": sid, **res})
    return out


async def loop() -> None:
    while True:
        try:
            if call_me.flag_on():
                await run_once()
        except Exception as e:  # noqa: BLE001
            logger.warning("[schedule] tick failed: %s", type(e).__name__)
        await asyncio.sleep(TICK_S)


__all__ = ["due", "run_once", "loop", "TICK_S", "LATE_S"]
