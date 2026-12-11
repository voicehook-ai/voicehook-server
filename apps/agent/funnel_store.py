"""Raum-Etikett für den Funnel (Produktentscheidung 10.10., Variante A): Kampagnen-Quelle je Raum.

Die Seite hält utm_source/utm_campaign nur im Arbeitsspeicher der geöffneten Landing und
schickt sie einmal beim Anlegen eines Raums mit (host-call, invite-room, live-room); bei
create_call ist die Quelle der Link-Typ "create-call". Der Server legt nur die normalisierte
Quelle und Kampagne an den Raum (Tabelle room_source), dazu Stufen-Markierungen am Raum
(room_stage: "invite" = Einladung kopiert/geteilt, "agent" = externer Agent tritt bei,
"setup:<tab>" = Einrichtungs-Einzeiler im Panel "Deine KI hinzufügen" kopiert, nur der Tab-Name).
Dazu die Geräteklasse des anlegenden Browsers (device: mobile/desktop/unknown, 21.10.), nur
aus dem User-Agent abgeleitet (admin_funnel.device_class); der User-Agent selbst wird nie
gespeichert. Bei create_call steht als Kampagne die Programmklasse des anlegenden MCP-Clients
(27.11., mcp_server.client_campaign): ein Wert aus einer festen Liste, abgeleitet aus
clientInfo-Name oder Produktname im User-Agent; auch hier nie der Name oder User-Agent selbst.
Keine IP, kein Konto, keine Gerätekennung.

Schrittdauern (23.10., Inhaber Variante A): landing_at = Zeitpunkt, zu dem die Landing geladen
wurde, nur als Abstand (Sekunden seit Seitenaufruf, performance.now) beim Anlegen mitgeschickt;
kein Cookie, nichts im Browser gespeichert. Stufe "login" = am Raum hat sich ein Konto angemeldet
(beim Anlegen, per "Mit meinem Guthaben weitermachen" oder Anmeldung während/nach dem Call),
"signup" = dieses Konto wurde erst nach dem Anlegen des Raums erstellt, "topup" = eine Aufladung,
die beim Bezahlen diesem Raum zugeordnet wurde. Alle drei werden beim Schreiben als Stufe am Raum
festgehalten; das Konto selbst steht nie in dieser Datei (kein Schlüssel, kein Hash, Produktentscheidung 23.10.:
nur Raum-/anonyme IDs). Aufladungen ohne Raum zählen nur als Tagessumme (Tabelle unassigned:
Tag, Stufe, Anzahl). Meldet sich ein Ausnahme-Konto am Raum an, steht dort nur "internal"
(der Raum zählt dann nirgends). Ausgewertet wird nur als Summe je Tag x
Quelle x Stufe bzw. Stufe x Geräteklasse (admin_funnel). Nicht im call_ledger.

Datei: $VOICEHOOK_STATE_DIR/funnel.sqlite. Aufbewahrung, ein gemeinsamer Löschlauf
purge_all(): Etiketten/Stufen älter als KEEP_DAYS (35) und die Tagesdateien der Tageszähler
($VOICEHOOK_STATE_DIR/funnel/*.json) älter als 25 Monate (admin_funnel.KEEP_MONTHS). Er läuft
beim Start von voicehook-http und danach alle 6 h (server._funnel_retention), zusätzlich
höchstens einmal je Tag beim Schreiben eines Etiketts.
Fehler beim Schreiben brechen nie einen Call ab (nur Log-Warnung ohne Inhalte).
"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

logger = logging.getLogger("voicehook.funnel")

KEEP_DAYS = 35
# Wem gehört ein über create_call geöffneter Call, und als was tritt der Agent bei? (08.12., Befund "Agent
# bleibt Gast und stumm": Erstkontakt ohne Konto, Kunde mit Konto über einen Connector ohne Schlüssel.) Genau
# ein Wert je Gruppe, nur vom Server gesetzt (agent_call.open bzw. der Operator-Join), nie von der Seite:
# sie stehen nicht in CLIENT_STAGES. Kein Konto, kein Schlüssel, keine IP: nur die Klasse.
CREATOR_STAGES = ("creator_call", "creator_browser", "creator_none")   # Konto des Aufrufers / des Browsers / keins
AGENT_KIND_STAGES = ("agent_owner", "agent_caller", "agent_guest")     # eigener Agent / Anrufer-Agent / Gast
# Call auf der Seite gestartet (host-call, live-room), mit bzw. ohne angemeldetes Konto. Zusammen mit
# AGENT_KIND_STAGES zeigt das, als was der Agent auf dem Standardweg der Startseite beitritt (Karte XXXXXXXX).
PAGE_STAGES = ("page_account", "page_none")
STAGES = ("invite", "setup", "agent", "login", "signup", "topup",      # am Raum markierte Stufen (Rest: Ledger)
          *CREATOR_STAGES, *AGENT_KIND_STAGES, *PAGE_STAGES)
CLIENT_STAGES = ("invite", "setup")   # darf die Seite melden (POST /api/funnel/event)
# Vor-Raum-Stufen der Startseite (Landing-Funnel): kein Raum, nur Tageszähler je Quelle und Stufe.
# start/start_delta = Klick auf den Haupt- bzw. Zweit-Einstieg, setup_open = Setup-Text sichtbar,
# setup_auto = Text beim Klick in die Zwischenablage gelegt, setup_copy = Kopieren-Knopf gedrückt.
PRE_STAGES = ("start", "start_delta", "setup_open", "setup_auto", "setup_copy")
# MCP-Weg (01.12.2026, Ziel "an Agenten verkaufen"): Tageszähler je Programmklasse, Stufe und Art
# des Aufrufers. Zeigt, welche Programme über /mcp wirklich Calls anlegen, beitreten und sprechen,
# getrennt nach eigenen (Ausnahme-Konto), fremden mit Agent-Schlüssel und anonymen Aufrufern.
# Nur Zähler: keine Raum-ID, kein Konto, kein User-Agent, kein Inhalt.
MCP_STAGES = ("create_call", "join_wait", "join_ok", "next", "say", "decide")
MCP_WHO = ("anon", "key", "exempt")
_MCP_CLIENT_RE = re.compile(r"^(?:c|ua)-[a-z0-9_.-]{1,40}$")
SETUP_TABS = ("claude", "codex", "opencode", "other")   # einziges Metadatum von "setup" (Tab-Name)
_ROOM_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS room_source (
    room TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    campaign TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    device TEXT NOT NULL DEFAULT 'unknown'
);
CREATE INDEX IF NOT EXISTS idx_room_source_created ON room_source(created_at);
CREATE TABLE IF NOT EXISTS room_stage (
    room TEXT NOT NULL,
    stage TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (room, stage)
);
CREATE TABLE IF NOT EXISTS pre_stage (
    day TEXT NOT NULL,
    source TEXT NOT NULL,
    stage TEXT NOT NULL,
    n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, source, stage)
);
CREATE TABLE IF NOT EXISTS mcp_stage (
    day TEXT NOT NULL,
    client TEXT NOT NULL,
    who TEXT NOT NULL,
    stage TEXT NOT NULL,
    n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, client, who, stage)
);
CREATE TABLE IF NOT EXISTS unassigned (
    day TEXT NOT NULL,
    stage TEXT NOT NULL,
    n INTEGER NOT NULL,
    PRIMARY KEY (day, stage)
);
"""
LANDING_MAX_S = 86400.0   # landing_at nur, wenn die Landing höchstens 24 h vor dem Raum geladen wurde
_LOCK = threading.Lock()
_last_purge = 0.0


def db_path() -> Path:
    return Path(os.environ.get("VOICEHOOK_STATE_DIR", "/opt/voicehook/state")) / "funnel.sqlite"


def _connect() -> sqlite3.Connection:
    p = db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=5.0, isolation_level=None)
    conn.executescript(_SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(room_source)")}
    if "device" not in cols:  # Datei von vor dem 21.10.: Spalte nachziehen (alte Räume "unknown")
        conn.execute("ALTER TABLE room_source ADD COLUMN device TEXT NOT NULL DEFAULT 'unknown'")
    if "landing_at" not in cols:  # Datei von vor dem 23.10.: alte Räume ohne Landing-Zeit (NULL)
        conn.execute("ALTER TABLE room_source ADD COLUMN landing_at REAL")
    return conn


def _purge_labels(conn: sqlite3.Connection, now: float) -> int:
    cut = now - KEEP_DAYS * 86400
    n = conn.execute("DELETE FROM room_source WHERE created_at < ?", (cut,)).rowcount
    conn.execute("DELETE FROM room_stage WHERE created_at < ?", (cut,))
    conn.execute("DELETE FROM pre_stage WHERE day < ?", (time.strftime("%Y-%m-%d", time.gmtime(cut)),))
    day_cut = time.strftime("%Y-%m-%d", time.gmtime(cut))
    conn.execute("DELETE FROM unassigned WHERE day < ?", (day_cut,))
    conn.execute("DELETE FROM mcp_stage WHERE day < ?", (day_cut,))
    return n


def _purge(conn: sqlite3.Connection, now: float) -> None:
    """Schreibpfad: gemeinsamer Löschlauf höchstens einmal je Tag und Prozess."""
    global _last_purge
    if now - _last_purge < 86400:
        return
    _last_purge = now
    _purge_labels(conn, now)
    _purge_daily_files(now)


def _purge_daily_files(now: float) -> int:
    from .admin_funnel import purge_cache  # noqa: PLC0415  (zyklischer Import)

    try:
        return purge_cache(now, force=True)
    except OSError as e:
        logger.warning("[funnel] cache retention failed: %s", type(e).__name__)
        return 0


def purge_all(now: float | None = None) -> tuple[int, int]:
    """Ein Löschlauf: Etiketten > 35 Tage und Tageszähler-Dateien > 25 Monate.
    -> (gelöschte Etiketten, gelöschte Tagesdateien). Wirft nie."""
    now = time.time() if now is None else now
    labels = 0
    try:
        if db_path().exists():
            with _LOCK:
                conn = _connect()
                try:
                    labels = _purge_labels(conn, now)
                finally:
                    conn.close()
    except (OSError, sqlite3.Error) as e:
        logger.warning("[funnel] label retention failed: %s", type(e).__name__)
    return labels, _purge_daily_files(now)


def label(room: str, source: str | None, campaign: str | None, *, device: str | None = None,
          landing_s: float | None = None, account: str | None = None, now: float | None = None) -> None:
    """Etikett beim Anlegen des Raums (einmal; ein späteres Etikett ändert nichts).
    Quelle über admin_funnel.norm_source, ohne Quelle "direct". device: Geräteklasse aus
    admin_funnel.device_class, alles andere "unknown". landing_s: Sekunden seit dem Laden der
    Landing (0..LANDING_MAX_S, sonst keine Landing-Zeit). account: angemeldetes Konto des
    Anlegenden -> Stufe "login" zum Anlegezeitpunkt (nur die Stufe, das Konto wird nicht
    gespeichert; der Aufrufer lässt Ausnahme-Konten weg)."""
    from .admin_funnel import DEVICE_KEYS, _norm_utm, norm_source  # noqa: PLC0415  (zyklischer Import)

    if not room or not _ROOM_RE.match(room):
        return
    src = norm_source(source) if (source or "").strip() else "direct"
    cmp = _norm_utm(campaign) if (campaign or "").strip() and src != "direct" else ""
    dev = device if device in DEVICE_KEYS else "unknown"
    now = time.time() if now is None else now
    exempt = bool(account) and _exempt(account)
    land = None
    if isinstance(landing_s, int | float) and math.isfinite(landing_s) and 0 <= landing_s <= LANDING_MAX_S:
        land = now - float(landing_s)
    try:
        with _LOCK:
            conn = _connect()
            try:
                conn.execute("INSERT OR IGNORE INTO room_source (room, source, campaign, created_at, device, landing_at)"
                             " VALUES (?, ?, ?, ?, ?, ?)", (room, src, cmp, now, dev, land))
                if account:
                    _login(conn, room, None, now, exempt)
                _purge(conn, now)
            finally:
                conn.close()
    except (OSError, sqlite3.Error) as e:
        logger.warning("[funnel] label failed: %s", type(e).__name__)


def mark(room: str, stage: str, *, tab: str | None = None, now: float | None = None) -> bool:
    """Stufe am Raum merken, nur für etikettierte Räume (sonst nichts). True = gemerkt/da.
    "setup" braucht einen Tab aus SETUP_TABS und wird als "setup:<tab>" gemerkt."""
    if stage not in STAGES or not room or not _ROOM_RE.match(room):
        return False
    if stage == "setup":
        if tab not in SETUP_TABS:
            return False
        stage = f"setup:{tab}"
    now = time.time() if now is None else now
    try:
        with _LOCK:
            conn = _connect()
            try:
                if conn.execute("SELECT 1 FROM room_source WHERE room = ?", (room,)).fetchone() is None:
                    return False
                conn.execute("INSERT OR IGNORE INTO room_stage (room, stage, created_at) VALUES (?, ?, ?)",
                             (room, stage, now))
                _purge(conn, now)
                return True
            finally:
                conn.close()
    except (OSError, sqlite3.Error) as e:
        logger.warning("[funnel] mark failed: %s", type(e).__name__)
        return False


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def count_pre(stage: str, source: str | None, *, now: float | None = None) -> bool:
    """Vor-Raum-Stufe zählen (+1 je Tag, Quelle, Stufe). Nur Zähler, keine Raum-ID, keine Inhalte.
    Quelle über admin_funnel.norm_source, ohne Quelle "direct". Unbekannte Stufe: nichts."""
    from .admin_funnel import norm_source  # noqa: PLC0415  (zyklischer Import)

    if stage not in PRE_STAGES:
        return False
    src = norm_source(source) if (source or "").strip() else "direct"
    now = time.time() if now is None else now
    try:
        with _LOCK:
            conn = _connect()
            try:
                conn.execute("INSERT OR IGNORE INTO pre_stage (day, source, stage, n) VALUES (?, ?, ?, 0)",
                             (_day(now), src, stage))
                conn.execute("UPDATE pre_stage SET n = n + 1 WHERE day = ? AND source = ? AND stage = ?",
                             (_day(now), src, stage))
                _purge(conn, now)
                return True
            finally:
                conn.close()
    except (OSError, sqlite3.Error) as e:
        logger.warning("[funnel] count_pre failed: %s", type(e).__name__)
        return False


def read_pre(since: float, until: float) -> dict[str, dict[str, int]]:
    """Nur lesend: {Quelle: {Stufe: Anzahl}} für die UTC-Tage, die [since, until) berühren."""
    p = db_path()
    if not p.exists():
        return {}
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
    try:
        rows = conn.execute("SELECT source, stage, SUM(n) FROM pre_stage WHERE day >= ? AND day <= ?"
                            " GROUP BY source, stage", (_day(since), _day(until - 1))).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    out: dict[str, dict[str, int]] = {}
    for src, st, n in rows:
        out.setdefault(src, {})[st] = int(n)
    return dict(sorted(out.items()))


def count_mcp(stage: str, client: str | None, who: str | None, *, now: float | None = None) -> bool:
    """MCP-Stufe zählen (+1 je Tag, Programmklasse, Aufrufer-Art, Stufe). Unbekannte Stufe oder
    Art: nichts. Programmklasse nur in der Form von mcp_server.client_campaign ("c-..."/"ua-..."),
    sonst "c-unknown": nie Freitext aus der Anfrage."""
    if stage not in MCP_STAGES or who not in MCP_WHO:
        return False
    cl = client if isinstance(client, str) and _MCP_CLIENT_RE.match(client) else "c-unknown"
    now = time.time() if now is None else now
    try:
        with _LOCK:
            conn = _connect()
            try:
                key = (_day(now), cl, who, stage)
                conn.execute("INSERT OR IGNORE INTO mcp_stage (day, client, who, stage, n) VALUES (?, ?, ?, ?, 0)", key)
                conn.execute("UPDATE mcp_stage SET n = n + 1 WHERE day = ? AND client = ? AND who = ? AND stage = ?", key)
                _purge(conn, now)
                return True
            finally:
                conn.close()
    except (OSError, sqlite3.Error) as e:
        logger.warning("[funnel] count_mcp failed: %s", type(e).__name__)
        return False


def read_mcp(since: float, until: float) -> dict[str, dict[str, dict[str, int]]]:
    """Nur lesend: {Aufrufer-Art: {Programmklasse: {Stufe: Anzahl}}} für die UTC-Tage in [since, until)."""
    p = db_path()
    if not p.exists():
        return {}
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
    try:
        rows = conn.execute("SELECT who, client, stage, SUM(n) FROM mcp_stage WHERE day >= ? AND day <= ?"
                            " GROUP BY who, client, stage", (_day(since), _day(until - 1))).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    out: dict[str, dict[str, dict[str, int]]] = {}
    for who, cl, st, n in rows:
        out.setdefault(who, {}).setdefault(cl, {})[st] = int(n)
    return {w: dict(sorted(c.items())) for w, c in sorted(out.items())}


def _exempt(account: str) -> bool:
    """Ausnahme-Konto (VH_FREE_EXEMPT_ACCOUNTS)? Fehler -> False (dann normale Stufe)."""
    from . import freetier  # noqa: PLC0415

    try:
        return freetier.account_exempt(account)
    except Exception:  # noqa: BLE001  Funnel bricht nie etwas ab
        return False


def _login(conn: sqlite3.Connection, room: str, account_created: float | None, now: float,
           exempt: bool = False) -> bool:
    row = conn.execute("SELECT created_at FROM room_source WHERE room = ?", (room,)).fetchone()
    if row is None:
        return False
    if exempt:   # Ausnahme-Konto: Raum nur als intern vermerken (zählt nirgends), kein login
        conn.execute("INSERT OR IGNORE INTO room_stage (room, stage, created_at) VALUES (?, 'internal', ?)",
                     (room, now))
        return True
    if conn.execute("SELECT 1 FROM room_stage WHERE room = ? AND stage = 'login'", (room,)).fetchone():
        return True   # erste Anmeldung am Raum bleibt (auch ihr signup), spätere ändern nichts
    conn.execute("INSERT INTO room_stage (room, stage, created_at) VALUES (?, 'login', ?)", (room, now))
    if account_created is not None and account_created >= float(row[0]):
        conn.execute("INSERT OR IGNORE INTO room_stage (room, stage, created_at) VALUES (?, 'signup', ?)",
                     (room, max(account_created, float(row[0]))))
    return True


def mark_login(room: str, account: str, *, account_created: float | None = None,
               now: float | None = None) -> bool:
    """Stufe "login" (und "signup", wenn das Konto erst nach dem Raum angelegt wurde) am
    etikettierten Raum merken (Ausnahme-Konto: nur "internal"). Der Aufrufer prüft das Konto
    (angemeldet, bestätigt). Einmal je
    Raum (INSERT OR IGNORE: der erste Zeitpunkt bleibt). `account` dient nur der Prüfung, dass
    ein Konto da ist; gespeichert werden nur Stufe und Zeitpunkt. True = gemerkt/da."""
    if not account or not room or not _ROOM_RE.match(room):
        return False
    now = time.time() if now is None else now
    exempt = _exempt(account)
    try:
        with _LOCK:
            conn = _connect()
            try:
                return _login(conn, room, account_created, now, exempt)
            finally:
                conn.close()
    except (OSError, sqlite3.Error) as e:
        logger.warning("[funnel] login mark failed: %s", type(e).__name__)
        return False


def count_unassigned(stage: str, *, now: float | None = None) -> None:
    """Stufe ohne Raum (z. B. Aufladung, deren Browser keinen Raum kennt) nur als Tagessumme
    zählen: (UTC-Tag, Stufe) +1. Keine Kennung, kein Konto. Fehler nur als Log-Warnung."""
    if stage not in STAGES:
        return
    now = time.time() if now is None else now
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    try:
        with _LOCK:
            conn = _connect()
            try:
                conn.execute("INSERT INTO unassigned (day, stage, n) VALUES (?, ?, 1)"
                             " ON CONFLICT(day, stage) DO UPDATE SET n = n + 1", (day, stage))
            finally:
                conn.close()
    except (OSError, sqlite3.Error) as e:
        logger.warning("[funnel] unassigned count failed: %s", type(e).__name__)


def unassigned(day_from: str, day_to: str) -> dict[str, int]:
    """Nur lesend: {Stufe: Summe} der Tage day_from..day_to (ISO, einschließlich)."""
    p = db_path()
    if not p.exists():
        return {}
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
    try:
        rows = conn.execute("SELECT stage, SUM(n) FROM unassigned WHERE day >= ? AND day <= ? GROUP BY stage",
                            (day_from, day_to)).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    return {str(s): int(n or 0) for s, n in rows}


def is_labeled(room: str) -> bool:
    """Nur lesend: hat der Raum ein Etikett? Lesefehler/fehlende Datei -> False."""
    p = db_path()
    if not p.exists() or not _ROOM_RE.match(room or ""):
        return False
    try:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        return False
    try:
        return conn.execute("SELECT 1 FROM room_source WHERE room = ?", (room,)).fetchone() is not None
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def has_stage(room: str, stage: str) -> bool:
    """Nur lesend: ist die Stufe am Raum gemerkt? (Gründer-Bonus-Karte: war ein Agent da?)
    Lesefehler/fehlende Datei -> False."""
    p = db_path()
    if not p.exists() or not _ROOM_RE.match(room or ""):
        return False
    try:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        return False
    try:
        return conn.execute("SELECT 1 FROM room_stage WHERE room = ? AND stage = ?",
                            (room, stage)).fetchone() is not None
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def read(since: float, until: float) -> tuple[dict[str, tuple[str, str, float]], dict[str, set[str]]]:
    """Nur lesend: Etiketten mit created_at in [since, until) und deren Stufen.
    -> ({room: (source, campaign, created_at)}, {room: {stage, ...}})."""
    p = db_path()
    if not p.exists():
        return {}, {}
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
    try:
        try:
            rows = conn.execute("SELECT room, source, campaign, created_at FROM room_source"
                                " WHERE created_at >= ? AND created_at < ?", (since, until)).fetchall()
            st = conn.execute("SELECT s.room, s.stage FROM room_stage s JOIN room_source r ON r.room = s.room"
                              " WHERE r.created_at >= ? AND r.created_at < ?", (since, until)).fetchall()
        except sqlite3.OperationalError:  # Tabellen fehlen (noch nie geschrieben)
            return {}, {}
    finally:
        conn.close()
    labels = {r: (s, c, float(t)) for r, s, c, t in rows}
    stages: dict[str, set[str]] = {}
    for r, s in st:
        stages.setdefault(r, set()).add(s)
    return labels, stages


def devices(since: float, until: float) -> dict[str, str]:
    """Nur lesend: Geräteklasse je Raum für Etiketten mit created_at in [since, until).
    Datei von vor dem 21.10. (Spalte fehlt) oder ohne Tabellen: {} (alles "unknown")."""
    p = db_path()
    if not p.exists():
        return {}
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
    try:
        rows = conn.execute("SELECT room, device FROM room_source WHERE created_at >= ? AND created_at < ?",
                            (since, until)).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    return {r: str(d or "unknown") for r, d in rows}


def timeline(since: float, until: float) -> dict[str, dict]:
    """Nur lesend, für die Schrittdauern: Räume mit created_at in [since, until).
    -> {room: {source, created_at, landing_at|None, stages: {stage: ts}}}.
    Datei von vor dem 23.10. (Spalte fehlt) wird ohne Landing-Zeit gelesen (landing_at None)."""
    p = db_path()
    if not p.exists():
        return {}
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(room_source)")}
        if not cols:
            return {}
        land = "landing_at" if "landing_at" in cols else "NULL"
        rows = conn.execute(f"SELECT room, source, created_at, {land} FROM room_source"
                            " WHERE created_at >= ? AND created_at < ?", (since, until)).fetchall()
        st = conn.execute("SELECT s.room, s.stage, s.created_at FROM room_stage s JOIN room_source r"
                          " ON r.room = s.room WHERE r.created_at >= ? AND r.created_at < ?",
                          (since, until)).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    out = {r: {"source": s, "created_at": float(t), "landing_at": None if la is None else float(la),
               "stages": {}} for r, s, t, la in rows}
    for r, s, t in st:
        if r in out:
            stages = out[r]["stages"]
            stages[s] = min(float(t), stages.get(s, float(t)))
    return out


def reset_for_tests() -> None:
    global _last_purge
    _last_purge = 0.0
    with contextlib.suppress(OSError):
        db_path().unlink()
