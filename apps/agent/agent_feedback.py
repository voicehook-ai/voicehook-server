"""Agenten-Feedback über MCP (Variante A, Draft): ein Agent meldet, was unklar, kaputt oder ein
Wunsch ist. Variante B (GitHub-Issue-Template) ist live.

Gespeichert wird NUR: kind (bug|unclear|wish), text (max 1000 Zeichen, maskiert), client (MCP-Client
Name/Version, max 80 Zeichen), Zeit und ob maskiert wurde. Nie Raum, Session, Einladung, Transkript,
Board, E-Mail, Konto-ID oder IP.

Maskierung nur mit vorhandenen Bausteinen (Vorgabe Ilka): activity.scrub (Schlüssel/Tokens),
logredact.redact_query (?invite=, token, code, vhak_/vhdv_) und billing_routes.mask_email je
gefundener Adresse. Raum-Slugs (/r/<slug> -> /r/<raum>) maskiert nur dieser Feedback-Pfad
(_mask_room); das Access-Log behält den Slug für die Diagnose. Ob maskiert wurde, geht sichtbar
an den Agenten zurück.

Speicher: $VOICEHOOK_STATE_DIR/agent_feedback.sqlite (eigene Datei, nicht die Billing-DB).
Speicherdauer KEEP_DAYS (90 Tage): Löschlauf beim ersten Connect je Prozess und bei jedem
Schreiben (store), keine eigene systemd-Unit.

Admin auf der Box (Paket heißt dort `agent`, Aufruf aus apps/, wie agent.freetier in DEPLOY.md),
Ausgabe nur auf stdout:
    cd /opt/voicehook/current/apps && ../venv/bin/python -m agent.agent_feedback list [--since YYYY-MM-DD]
    cd /opt/voicehook/current/apps && ../venv/bin/python -m agent.agent_feedback stats"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

from . import style_routes
from .activity import scrub
from .billing_routes import mask_email
from .logredact import redact_query

KINDS = ("bug", "unclear", "wish")
TEXT_MAX = 1000
CLIENT_MAX = 80
RATE_LIMIT, RATE_WINDOW = 5, 3600  # je Client und Stunde
KEEP_DAYS = 90

# Nur Erkennung; ersetzt wird mit billing_routes.mask_email.
# Raum-Slug in Pfad/URL; reddit.com/r/… wird mitmaskiert, das ist ok (Team 11.11.).
_ROOM = re.compile(r"/r/[^/?#&\s\"']+")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_feedback (
    id INTEGER PRIMARY KEY,
    ts TEXT,
    kind TEXT,
    text TEXT,
    client TEXT,
    masked INTEGER
);
"""
_INIT_LOCK = threading.Lock()
_INIT_PATHS: set[str] = set()


class FeedbackError(ValueError):
    """Falsche Eingabe (-> 422)."""


class RateLimited(Exception):
    """Zu viele Meldungen dieses Clients (-> 429)."""


def db_path() -> Path:
    return (
        Path(os.environ.get("VOICEHOOK_STATE_DIR", "/opt/voicehook/state"))
        / "agent_feedback.sqlite"
    )


def _connect() -> sqlite3.Connection:
    p = db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=5.0, isolation_level=None)
    key = str(p)
    if key not in _INIT_PATHS:
        with _INIT_LOCK:
            if key not in _INIT_PATHS:
                conn.executescript(_SCHEMA)
                purge(conn)
                _INIT_PATHS.add(key)
    return conn


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def purge(conn: sqlite3.Connection, now: float | None = None) -> int:
    """Einträge älter als KEEP_DAYS löschen; Anzahl gelöscht."""
    cut = _iso((time.time() if now is None else now) - KEEP_DAYS * 86400)
    return conn.execute("DELETE FROM agent_feedback WHERE ts < ?", (cut,)).rowcount


def _mask_emails(text: str) -> str:
    return _EMAIL.sub(lambda m: mask_email(m.group(0)) or "[redacted]", text)


def _mask_room(text: str) -> str:
    return _ROOM.sub("/r/<raum>", text)


def sanitize(text: str) -> tuple[str, bool]:
    """(maskierter Text, ob etwas maskiert wurde)."""
    clean = _mask_emails(scrub(redact_query(_mask_room(text))))
    return clean, clean != text


def store(kind: str, text: str, client: str, rate_key: str | None = None) -> dict:
    """Prüfen, maskieren, ratenbegrenzen, speichern. -> {status: stored, masked}."""
    if kind not in KINDS:
        raise FeedbackError(f"kind must be one of {', '.join(KINDS)}")
    if not isinstance(text, str) or not text.strip():
        raise FeedbackError("text required")
    if len(text) > TEXT_MAX:
        raise FeedbackError(f"text too long: {len(text)} > {TEXT_MAX} characters")
    client = sanitize((client or "").strip() or "unknown")[0][:CLIENT_MAX]
    if not style_routes._rate_ok(f"agent_feedback:{rate_key or client}", RATE_LIMIT, RATE_WINDOW):
        raise RateLimited
    clean, masked = sanitize(text.strip())
    ts = _iso(time.time())
    conn = _connect()
    try:
        purge(conn)
        conn.execute(
            "INSERT INTO agent_feedback (ts, kind, text, client, masked) VALUES (?, ?, ?, ?, ?)",
            (ts, kind, clean, client, int(masked)),
        )
    finally:
        conn.close()
    return {"status": "stored", "masked": masked}


# ----- Admin (stdout) -------------------------------------------------------------
def rows(since: str | None = None) -> list[tuple]:
    conn = _connect()
    try:
        purge(conn)
        q = "SELECT id, ts, kind, client, masked, text FROM agent_feedback"
        args: tuple = ()
        if since:
            q, args = q + " WHERE ts >= ?", (since,)
        return conn.execute(q + " ORDER BY ts, id", args).fetchall()
    finally:
        conn.close()


def stats() -> dict:
    """{total, masked_share, by_week: {YYYY-Www: n}, by_kind: {kind: n}}."""
    all_rows = rows()
    by_week: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    for _id, ts, kind, _client, _masked, _text in all_rows:
        y, w, _ = dt.date.fromisoformat(ts[:10]).isocalendar()
        week = f"{y}-W{w:02d}"
        by_week[week] = by_week.get(week, 0) + 1
        by_kind[kind] = by_kind.get(kind, 0) + 1
    total = len(all_rows)
    masked = sum(r[4] for r in all_rows)
    return {
        "total": total,
        "masked_share": (masked / total) if total else 0.0,
        "by_week": dict(sorted(by_week.items())),
        "by_kind": dict(sorted(by_kind.items())),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m agent.agent_feedback")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list", help="Einträge ausgeben")
    ls.add_argument("--since", help="YYYY-MM-DD (UTC)")
    sub.add_parser("stats", help="Anzahl je Woche und je kind, Anteil masked")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        since = None
        if a.since:
            try:
                since = dt.date.fromisoformat(a.since).isoformat()
            except ValueError:
                ap.error("--since: YYYY-MM-DD")
        for _id, ts, kind, client, masked, text in rows(since):
            print(
                f"{ts}\t{kind}\t{'masked' if masked else '-'}\t{client}\t{' '.join(text.split())}"
            )
        return 0
    st = stats()
    print(f"total\t{st['total']}")
    print(f"masked\t{st['masked_share']:.0%}")
    for k, n in st["by_kind"].items():
        print(f"kind\t{k}\t{n}")
    for w, n in st["by_week"].items():
        print(f"week\t{w}\t{n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
