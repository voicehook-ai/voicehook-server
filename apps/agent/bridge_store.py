"""Bridge-Sessions überleben einen Neustart von voicehook-http (Deploy, Absturz).

Vorfall 06.10.: nach dem Deploy war die Bridge-Session von Claude weg ("unknown or
expired bridge session"), die Sessions lagen nur im Prozessspeicher. Hier liegt pro
Session das Nötigste in $VOICEHOOK_STATE_DIR/bridge.sqlite, damit der neue Prozess
sie beim Start wieder in den Raum bringt (gleiche Identität, gleicher Token):

  token_hash  SHA-256 des Session-Tokens (der Token selbst wird NIE gespeichert)
  room, identity, ip, name, model, voice, username, idle_timeout_s
  surface     "http" (/api/bridge/*) oder "mcp" (/mcp): Texte für den Agenten passen dazu
  created_at, expires_at (Wanduhr, NULL = kein Deckel), last_active
  seq         say-seq-Basis (reserviert in Blöcken, nach dem Neustart nur größer)
  ended_at, end_reason  beendet = nie wiederbeleben

Keine Einladung, kein LiveKit-Token, kein Persona-Text: wiederhergestellt wird nur die
Verbindung. Delta behält Persona und Board, solange sein Worker läuft (der Neustart
betrifft nur den HTTP-Dienst). Aufräumen: beendete Zeilen nach KEEP_ENDED_S,
abgelaufene und lange inaktive sofort beim Laden (prune).
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
import time
from pathlib import Path

logger = logging.getLogger("voicehook.bridge")

SEQ_BLOCK = 100            # say-seq wird in Blöcken reserviert (ein Schreibzugriff je 100 says)
TOUCH_EVERY_S = 30.0       # last_active höchstens so oft schreiben
KEEP_ENDED_S = 300.0       # beendete Sessions antworten nach dem Neustart noch mit "ended"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bridge_sessions (
  token_hash TEXT PRIMARY KEY,
  room TEXT NOT NULL,
  identity TEXT NOT NULL,
  ip TEXT NOT NULL DEFAULT '',
  name TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  voice TEXT NOT NULL DEFAULT '',
  username TEXT NOT NULL DEFAULT '',
  surface TEXT NOT NULL DEFAULT 'http',
  idle_timeout_s REAL NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL,
  last_active REAL NOT NULL,
  seq INTEGER NOT NULL DEFAULT 0,
  ended_at REAL,
  end_reason TEXT
);
"""


def enabled() -> bool:
    return os.environ.get("VH_BRIDGE_PERSIST", "1").strip() != "0"


def db_path() -> Path:
    base = os.environ.get("VOICEHOOK_STATE_DIR", "/opt/voicehook/state")
    return Path(base) / "bridge.sqlite"


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None, check_same_thread=False)
    with contextlib.suppress(sqlite3.DatabaseError):
        conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(_SCHEMA)
    _migrate(conn)
    with contextlib.suppress(OSError):
        path.chmod(0o600)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Spalten, die nach der ersten Version dazukamen (#157 vh.voice, MCP surface), idempotent ergänzen."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(bridge_sessions)")}
    if "voice" not in cols:
        with contextlib.suppress(sqlite3.OperationalError):  # parallel schon ergänzt
            conn.execute("ALTER TABLE bridge_sessions ADD COLUMN voice TEXT NOT NULL DEFAULT ''")
    if "surface" not in cols:  # Remote-MCP (09.10.)
        with contextlib.suppress(sqlite3.OperationalError):
            conn.execute("ALTER TABLE bridge_sessions ADD COLUMN surface TEXT NOT NULL DEFAULT 'http'")


def _exec(sql: str, args: tuple = ()) -> None:
    if not enabled():
        return
    try:
        conn = connect()
        try:
            conn.execute(sql, args)
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001  Persistenz darf eine laufende Session nie stören
        logger.warning("[bridge-store] write failed: %s", type(e).__name__)


def save(*, token_hash: str, room: str, identity: str, ip: str, name: str, model: str,
         username: str, idle_timeout_s: float, expires_at: float | None, seq: int,
         voice: str = "", surface: str = "http", now: float | None = None) -> None:
    now = time.time() if now is None else now
    _exec(
        "INSERT OR REPLACE INTO bridge_sessions (token_hash, room, identity, ip, name, model, "
        "voice, username, surface, idle_timeout_s, created_at, expires_at, last_active, seq) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (token_hash, room, identity, ip, name, model, voice or "", username, surface or "http",
         float(idle_timeout_s), now, expires_at, now, int(seq)),
    )


def touch(token_hash: str, now: float | None = None) -> None:
    _exec("UPDATE bridge_sessions SET last_active = ? WHERE token_hash = ? AND ended_at IS NULL",
          (time.time() if now is None else now, token_hash))


def reserve_seq(token_hash: str, seq: int) -> None:
    _exec("UPDATE bridge_sessions SET seq = MAX(seq, ?) WHERE token_hash = ?", (int(seq), token_hash))


def mark_ended(token_hash: str, reason: str, now: float | None = None) -> None:
    _exec("UPDATE bridge_sessions SET ended_at = ?, end_reason = ? WHERE token_hash = ? AND ended_at IS NULL",
          (time.time() if now is None else now, (reason or "")[:64], token_hash))


def prune(now: float | None = None) -> None:
    """Janitor: beendete Zeilen nach KEEP_ENDED_S, abgelaufene (Admin-Deckel) und solche,
    die länger als ihr Idle-Fenster nichts mehr getan haben, sofort."""
    now = time.time() if now is None else now
    _exec(
        "DELETE FROM bridge_sessions WHERE (ended_at IS NOT NULL AND ended_at < ?) "
        "OR (ended_at IS NULL AND expires_at IS NOT NULL AND expires_at <= ?) "
        "OR (ended_at IS NULL AND idle_timeout_s > 0 AND last_active + idle_timeout_s < ?)",
        (now - KEEP_ENDED_S, now, now),
    )


def load(now: float | None = None) -> list[dict]:
    """Alle noch relevanten Sessions (aktive und frisch beendete), nach prune()."""
    if not enabled():
        return []
    prune(now)
    try:
        conn = connect()
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM bridge_sessions ORDER BY created_at").fetchall()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("[bridge-store] load failed: %s", type(e).__name__)
        return []
    return [dict(r) for r in rows]
