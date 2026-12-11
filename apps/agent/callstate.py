"""Call-Zustand je Raum überlebt einen Deploy (Vorfall 19.10.2026 prime-solar-lumen-WG7Q).

Nach einem Deploy (vh-deploy, Blue-Green mit --force-restart) waren im laufenden Call alle
offenen Entscheidungen weg, die Nummerierung begann neu: die alte Worker-Farbe wurde hart
gestoppt, Redispatch schickte einen neuen Delta, und dessen Decision Board war leer. Board-
Cache (Statusboards inkl. Helfer-Boards, Feed, Karten) und die Helfer-Inboxen des HTTP-
Dienstes lagen ebenso nur im Speicher.

Hier liegt dieser Stand je Raum in derselben Datei wie die Bridge-Sessions
($VOICEHOOK_STATE_DIR/bridge.sqlite, bridge_store.connect: WAL, 0600, VH_BRIDGE_PERSIST=0
schaltet beides ab), Tabelle call_state (room, part) -> JSON:

  decisions        Worker: Decision Board (decisions.Board.to_dict, inkl. Zähler, beantwortet)
  boards           Worker: BoardCache (Status/Feed je Operator, Helfer-Boards, Karten)
  relay:<hash>     HTTP: Helfer-Inboxen, Fragen-Notizen, Kennungen und noch nicht abgeholte
                   decision/helper_decision-Ereignisse einer Bridge-/MCP-Session
  hub:<identity>   HTTP: dasselbe für den Helfer-Hub eines direkt verbundenen Agenten (CLI)

Datenschutz: Fragen, Antworten und Boards sind Gesprächsinhalte. Sie liegen nur so lange auf
Platte wie der Call läuft: Call-Ende (Worker, freetier.mark_room_ended) löscht den Raum,
Session-Ende löscht ihren relay-Teil, prune() alles, was KEEP_S lang nicht geschrieben wurde.
Ins Log kommen nur Metadaten (Raum, Teil, Anzahl). Fehler stören nie den Call.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from . import bridge_store

logger = logging.getLogger("voicehook.callstate")

KEEP_S = 12 * 3600.0       # nie geschriebener Stand gilt danach als verwaist
MAX_BYTES = 2_000_000      # je Teil; größer wird nicht gespeichert (nie den Call stören)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS call_state (
  room TEXT NOT NULL,
  part TEXT NOT NULL,
  data TEXT NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (room, part)
);
"""


def enabled() -> bool:
    return bridge_store.enabled()


def _connect() -> sqlite3.Connection:
    conn = bridge_store.connect()
    conn.executescript(_SCHEMA)
    return conn


def _run(sql: str, args: tuple = ()) -> list[tuple]:
    if not enabled():
        return []
    try:
        conn = _connect()
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001  Persistenz darf einen laufenden Call nie stören
        logger.warning("[callstate] %s failed: %s", sql.split(" ", 1)[0].lower(), type(e).__name__)
        return []


def save(room: str, part: str, obj: Any, now: float | None = None) -> bool:
    if not room or not part or not enabled():
        return False
    try:
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as e:
        logger.warning("[callstate] encode %s: %s", part.split(":", 1)[0], type(e).__name__)
        return False
    if len(data) > MAX_BYTES:
        logger.warning("[callstate] %s too large (%d bytes), not saved", part.split(":", 1)[0], len(data))
        return False
    _run("INSERT OR REPLACE INTO call_state (room, part, data, updated_at) VALUES (?,?,?,?)",
         (room, part, data, time.time() if now is None else now))
    return True


def load(room: str, part: str, now: float | None = None) -> Any:
    """Gespeicherter Stand oder None (nichts da, verwaist, unlesbar)."""
    if not room or not part or not enabled():
        return None
    prune(now)
    rows = _run("SELECT data FROM call_state WHERE room = ? AND part = ?", (room, part))
    if not rows:
        return None
    try:
        return json.loads(rows[0][0])
    except (TypeError, ValueError):
        return None


def delete(room: str, part: str | None = None) -> None:
    """Teil eines Raums löschen, ohne `part` den ganzen Raum (Call-Ende)."""
    if not room:
        return
    if part is None:
        _run("DELETE FROM call_state WHERE room = ?", (room,))
        try:   # Bilder und Dateien der Karten (cards.ImageStore) enden mit dem Call
            from . import cards  # noqa: PLC0415

            cards.IMAGES.drop_room(room)
        except Exception as e:  # noqa: BLE001
            logger.warning("[callstate] cards room=%s: %s", room, type(e).__name__)
    else:
        _run("DELETE FROM call_state WHERE room = ? AND part = ?", (room, part))


def prune(now: float | None = None) -> None:
    now = time.time() if now is None else now
    _run("DELETE FROM call_state WHERE updated_at < ?", (now - KEEP_S,))


def parts(room: str) -> list[str]:
    return [r[0] for r in _run("SELECT part FROM call_state WHERE room = ? ORDER BY part", (room,))]


_NOTHING = object()


class Saver:
    """Schreibt den jeweils neuesten Stand EINES Teils im Hintergrund (ein Schreiber je Teil,
    der neueste gewinnt, nie ein älterer nach einem neueren; SQLite nie im Event-Loop).
    `put` nimmt den Stand oder eine Funktion, die ihn erst beim Schreiben baut (verzögert:
    viele Pakete in `delay` s = ein Schreibzugriff). Nach close() wird nichts mehr geschrieben."""

    def __init__(self, room: str, part: str, delay: float = 0.0) -> None:
        self.room, self.part, self.delay = room, part, delay
        self._pending: Any = _NOTHING
        self._task: asyncio.Task | None = None
        self.closed = False

    def put(self, snap: Any | Callable[[], Any]) -> None:
        if self.closed:
            return
        self._pending = snap
        if self._task is not None and not self._task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # ohne Loop (Tests, Skripte): sofort
            self.flush()
            return
        self._task = loop.create_task(self._run())

    def _take(self) -> Any:
        snap, self._pending = self._pending, _NOTHING
        return snap() if callable(snap) else snap

    async def _run(self) -> None:
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        while self._pending is not _NOTHING and not self.closed:
            snap = self._take()
            await asyncio.to_thread(save, self.room, self.part, snap)

    def flush(self) -> None:
        """Wartenden Stand sofort (synchron) schreiben."""
        if self._pending is not _NOTHING and not self.closed:
            save(self.room, self.part, self._take())

    async def drain(self) -> None:
        """Bis alles Wartende geschrieben ist (Tests, Shutdown)."""
        t = self._task
        if t is not None and not t.done():
            await t
        if self._pending is not _NOTHING and not self.closed:
            await asyncio.to_thread(save, self.room, self.part, self._take())

    def close(self) -> None:
        self.closed = True
        self._pending = _NOTHING

    def discard(self) -> None:
        """Schließen und den Teil löschen; läuft gerade ein Schreibzugriff, danach noch einmal
        löschen (nie ein Rest nach Call-/Session-Ende)."""
        self.close()
        delete(self.room, self.part)
        t = self._task
        if t is not None and not t.done():
            t.add_done_callback(lambda _t: delete(self.room, self.part))
