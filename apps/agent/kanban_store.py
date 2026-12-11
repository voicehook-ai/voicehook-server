"""Konto-Kanban (K1): Speicher und Zustandsautomat.

Plan: docs/design/kanban-konto.md (Abschnitte 13, 14, 15, 22 bis 29), verbindliches Format:
docs/design/kanban-schnittstellen.md. Dieses Modul ist der EINE Speicher aller Schreiber
(Worker-Spiegel, Delta, Datenkanal, HTTP-Dienst, Relay); es hat keine Routen, keinen
Worker-Haken und keine Oberfläche (K2 bis K5).

Datei: $VOICEHOOK_STATE_DIR/kanban.sqlite (WAL, 0600, wie bridge_store.connect). Eigene Datei,
weil
  * bridge.sqlite raumweise gelöscht wird (callstate.delete beim Call-Ende), das Kanban aber
    Call-Ende, Absturz und Rejoin überleben muss;
  * billing.sqlite das Abrechnungs-Ledger ist (append-only-Trigger, Buchungen) und
    freetier.sqlite das Gratis-Kontingent; beide enthalten keine Gesprächsinhalte. Karten
    tragen Inhabers zitierten Satz, deshalb getrennt und je Konto hart löschbar.
Schlüssel ist das Konto (`account` wie account_routes.require_account bzw. billing accounts.id).
Worker und HTTP-Dienst laufen auf derselben Box und öffnen dieselbe Datei; jeder Schreibvorgang
ist eine eigene BEGIN-IMMEDIATE-Transaktion. Aufrufer im Event-Loop nutzen asyncio.to_thread.

Schnittstellen (kanban-schnittstellen.md 7, 8, 10): propose, task_move/task_assign/task_reopen/
task_discard/task_correct, link_pending/resolve_pending, mark_announced/unannounced/subscribe;
dazu transition, mirror, on_decision, orphan_check, wartet_violations. Kein Zustand je Raum:
jeder Aufruf nennt das Konto.

Vertrag über die Schnittstelle hinaus (mit dev-1 abgestimmt, bleibt so):
  * link_pending liefert `sentence` mit der Board-Nummer ("Steht als Nummer N auf dem Board.");
    Delta sagt diesen Satz statt des propose-Satzes.
  * Alle ask_*-Ergebnisse und die Freigabe (is_sensitive) liefern `pending_id`.
  * Eine Karte geht erst bei link_pending nach `wartet` (Invariante "wartet hat offene
    Entscheidung"), nicht schon bei propose.
  * Owner-Befehle (task_move usw.) tragen `actor_kind` in `args`, Pflicht "owner"; ein nicht
    eindeutig zuordenbarer Name ergibt `reason: "ambiguous"`.
  * resolve_pending wirkt höchstens einmal (zweiter Aufruf: `already_resolved`).
  * `refs` im Vorschlag wertet der Store noch nicht aus (offen für K2).
  * Nur eigene Agenten (Schnittstellen 10d): Actor.owner_agent setzt allein der Server; jede
    Agenten- bzw. Helfer-Aktion mit owner_agent=False ist 403 `not_owner_agent` (transition,
    list_cards, mirror); seen und on_decision nehmen `owner_agent` als Argument des Servers,
    task_events_for filtert operator.task bzw. helper_task.
  * Rechte (Runde 3): EINE Prüfstelle `authorize(actor, action, card, ctx)` mit der Tabelle
    `RIGHTS` (eine Zeile je Aktion: Rollen plus Zusatzbedingung), am Anfang jedes Übergangs.
    Identität typisiert (`ActorId(kind, id)`, Vergleich nur über kind und id, nie Labels);
    owner, agent und guest ohne id: 400 `invalid_actor`; fehlende Identität wird nie system.
    Zuständig ist allein der aktuelle assignee (pick setzt picker und assignee zusammen).

Grundregeln:
  * Code entscheidet, nie ein Modell: jeder Zustandswechsel läuft durch `transition`.
  * Texte sind Daten, nie Anweisungen; gescrubbt (activity.scrub), Grenzen wie board.ITEM_MAX
    und decisions.CONTEXT_MAX, zu lang = 422, nie gekürzt; einzige Ausnahme Inhabers Wortlaut
    (source.wording), der laut Schnittstelle 10.1 an decisions.CONTEXT_MAX gekürzt wird.
  * Keine Gesprächsinhalte im Log: nur Kartennummer, Ergebnis-Code, Weg.
  * Keine neuen Schwellen: decisions.SIMILAR, decisions.TOPIC_SIMILAR, decisions.UNDO_S,
    decisions.orphan_close_s() (ORPHAN_S, gleich boardcache.GONE_KEEP_S).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import board, decisions
from .activity import scrub

log = logging.getLogger("agent.kanban")

# --- Konstanten (alle aus vorhandenen Modulen, keine neuen Zahlen) ---------------------------
TEXT_MAX = board.ITEM_MAX              # Titel, Stand, Punkte, Beleg
WORDING_MAX = decisions.CONTEXT_MAX    # Inhabers zitierter Satz an der Karte
SIMILAR = decisions.SIMILAR            # dieselbe Karte
TOPIC_SIMILAR = decisions.TOPIC_SIMILAR  # dasselbe Thema bzw. Grauzone
UNDO_S = decisions.UNDO_S              # task_correct nach der Anlage

GRAN_ORDER, GRAN_TOPIC = "order", "topic"
GRANULARITIES = (GRAN_ORDER, GRAN_TOPIC)
MARKS = ("verworfen", "verwaist", "auto", "ohne_link", "aus_entscheidung", "neu")
ACTOR_KINDS = ("owner", "guest", "delta_voice", "helper", "agent", "system")
# Akteure, deren Schritt als „Inhaber“ (Inhaber) gilt (kanban_live.task_event, seit #677 referenziert, fehlte:
# AttributeError bei jedem Kanban-Ereignis an Agenten, Live 12.11. flux-lucid-orbit-T4LC)
OWNER_KINDS = ("owner", "delta_voice")   # delta_voice: Owner per Stimme (voiceauth), Review #973
# Typisierte Identität (Runde 3): Actor.kind -> ActorId.kind. Helfer sind Agenten (ihr Schlüssel
# decisions.source_key beginnt mit "h\n", label_key enthält nie einen Zeilenumbruch, die
# Namensräume sind also getrennt); delta_voice ist Delta (Inhabers Stimme nach voiceauth).
ID_KINDS = ("owner", "system", "delta", "agent", "helper", "guest")
_ID_KIND = {"owner": "owner", "system": "system", "delta_voice": "delta", "agent": "agent",
            "helper": "helper", "guest": "guest"}
AGENT_IDS = ("agent", "helper")            # Rollen, die als Agent des Kontos handeln (eigene Namensräume)
NEEDS_ID = ("owner", "agent", "helper", "guest")     # ohne id: 400 invalid_actor
# Serverseitiges Kennzeichen einer Kanban-Rückfrage (Runde 4): Item.op (Identität des Anlegers) setzt der
# Hub aus der geprüften Anmeldung, nie aus dem Request. NIE aus sender/agent ableiten (Client-gesetzt).
KANBAN_OP = "kanban"
KANBAN_MARK = "\nkanban"                   # asked_key einer Kanban-Frage; ein normalisierter Schlüssel kann so nie lauten


def norm_key(v: object) -> str:
    """Schlüssel EINMAL zentral normalisieren (Runde 4): strip. Gilt beim Erzeugen von ActorId und
    Actor und beim Speichern von assignee/picked/Agenten."""
    return str(v or "").strip()


def key_kind(key: str) -> str:
    """Namensraum eines Schlüssels: Helfer-Quellschlüssel (decisions.source_key) beginnen mit "h\n"."""
    return "helper" if norm_key(key).startswith("h\n") else "agent"
ACK_VIA = ("cli", "relay", "board", "api")
DEC_OPEN = "open"
KANBAN_SENDER = "Kanban"

SEED_STATES = (
    # key, order, group, label_de, label_en, needs
    ("beauftragt", 10, "work", "Beauftragt", "Assigned", ""),
    ("in_arbeit", 20, "work", "In Arbeit", "In progress", "picked"),
    ("wartet", 30, "decision", "Wartet auf deine Entscheidung", "Waiting for your decision", "decision"),
    ("beendet", 40, "final", "Fertig", "Done", "proof"),   # Anzeige "Fertig" (Schnittstellen 10c)
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kanban_account (
  account TEXT PRIMARY KEY, granularity TEXT NOT NULL DEFAULT 'order',
  next_nr INTEGER NOT NULL DEFAULT 1, next_ask INTEGER NOT NULL DEFAULT 1, updated_at REAL,
  next_goal INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS kanban_state (
  key TEXT PRIMARY KEY, ord INTEGER NOT NULL, grp TEXT NOT NULL, label_de TEXT NOT NULL,
  label_en TEXT NOT NULL, needs TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS kanban_card (
  id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, nr INTEGER NOT NULL,
  title TEXT NOT NULL, state TEXT NOT NULL, marks TEXT NOT NULL DEFAULT '[]',
  topic_key TEXT NOT NULL DEFAULT '', assignee TEXT, picked TEXT, eta TEXT, last TEXT,
  source TEXT, origin TEXT, proof TEXT, closed TEXT, done_card TEXT, owner_at REAL,
  points TEXT NOT NULL DEFAULT '[]', version INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, done_at REAL, goal INTEGER, goal_by TEXT,
  UNIQUE(account, nr));
CREATE TABLE IF NOT EXISTS kanban_event (
  id INTEGER PRIMARY KEY AUTOINCREMENT, card_id INTEGER NOT NULL, account TEXT NOT NULL,
  at REAL NOT NULL, actor_kind TEXT NOT NULL, actor_key TEXT NOT NULL DEFAULT '',
  actor_label TEXT NOT NULL DEFAULT '', action TEXT NOT NULL, from_state TEXT, to_state TEXT,
  note TEXT, room TEXT, announce INTEGER NOT NULL DEFAULT 0, announced_at REAL, announced_by TEXT,
  eta TEXT, decision_number INTEGER);
CREATE INDEX IF NOT EXISTS kanban_event_card ON kanban_event(card_id, id);
CREATE INDEX IF NOT EXISTS kanban_event_todo ON kanban_event(account, announced_at, announce);
CREATE TABLE IF NOT EXISTS kanban_decision (
  account TEXT NOT NULL, decision_id TEXT NOT NULL, room TEXT, number INTEGER,
  card_type TEXT NOT NULL DEFAULT 'decision', question TEXT, options TEXT, recommend INTEGER,
  summary TEXT, evidence TEXT, live INTEGER, ask TEXT, asked_by TEXT, sender TEXT, context TEXT,
  created REAL, state TEXT NOT NULL DEFAULT 'open', verdict TEXT, option INTEGER, answer TEXT,
  answered_by TEXT, answered_via TEXT, answered_by_label TEXT, answered_role TEXT,
  decided_at REAL, card_id INTEGER, kanban_kind TEXT NOT NULL DEFAULT '', kanban_payload TEXT,
  asked_key TEXT, goal INTEGER, goal_by TEXT, PRIMARY KEY(account, decision_id));
CREATE INDEX IF NOT EXISTS kanban_decision_card ON kanban_decision(card_id);
CREATE INDEX IF NOT EXISTS kanban_decision_state ON kanban_decision(account, state);
CREATE INDEX IF NOT EXISTS kanban_decision_room ON kanban_decision(account, room);
CREATE TABLE IF NOT EXISTS kanban_decision_event (
  id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, decision_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('decided','revoked','redecided','void','expired')),
  "by" TEXT, via TEXT, role TEXT, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS kanban_decision_event_dec ON kanban_decision_event(account, decision_id);
CREATE TABLE IF NOT EXISTS kanban_agent (
  account TEXT NOT NULL, key TEXT NOT NULL, label TEXT NOT NULL, kind TEXT NOT NULL,
  last_seen REAL NOT NULL, last_room TEXT, PRIMARY KEY(account, key));
CREATE TABLE IF NOT EXISTS kanban_pending (
  id TEXT PRIMARY KEY, account TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
  decision_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, resolved_at REAL, resolution TEXT,
  room TEXT);
CREATE INDEX IF NOT EXISTS kanban_pending_dec ON kanban_pending(account, decision_id);
CREATE TABLE IF NOT EXISTS kanban_dup_ok (
  account TEXT NOT NULL, a INTEGER NOT NULL, b INTEGER NOT NULL, PRIMARY KEY(account, a, b));
CREATE TABLE IF NOT EXISTS kanban_goal (
  id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, nr INTEGER NOT NULL,
  title TEXT NOT NULL, title_key TEXT NOT NULL, done_when TEXT, project TEXT NOT NULL DEFAULT 'sonstiges',
  state TEXT NOT NULL DEFAULT 'offen', created_by TEXT NOT NULL, created_at REAL NOT NULL,
  updated_at REAL NOT NULL, closed_at REAL, UNIQUE(account, nr));
CREATE TABLE IF NOT EXISTS kanban_room_goal (
  account TEXT NOT NULL, room TEXT NOT NULL, goal_nr INTEGER NOT NULL, call_id INTEGER,
  set_by TEXT NOT NULL, set_at REAL NOT NULL, PRIMARY KEY(account, room, goal_nr));
CREATE INDEX IF NOT EXISTS kanban_room_goal_room ON kanban_room_goal(room);
"""


# --- Fehler und Identität ---------------------------------------------------------------------

class KanbanError(Exception):
    """Fehler wie kanban-schnittstellen.md Abschnitt 2 (HTTP und RPC gleich), ohne Inhalte."""

    def __init__(self, code: int, error: str, detail: str = "", card: dict | None = None) -> None:
        super().__init__(f"{code} {error} {detail}".strip())
        self.code, self.error, self.detail, self.card = code, error, detail, card

    def payload(self) -> dict:
        d: dict = {"ok": False, "code": self.code, "error": self.error}
        if self.detail:
            d["detail"] = self.detail
        if self.card is not None:
            d["card"] = self.card
        return d


@dataclass(frozen=True)
class ActorId:
    """Wer handelt, typisiert: kind owner|system|delta|agent|guest, id = Schlüssel (nie das Label).
    Rechte vergleichen nur (kind, id), nie Labels oder Namen; für owner, agent und guest ist id
    Pflicht (sonst 400 invalid_actor)."""

    kind: str
    id: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", norm_key(self.id))


@dataclass(frozen=True)
class Actor:
    """Wer handelt: kind owner|guest|delta_voice|helper|agent|system; key = decisions.label_key
    des Chip-Labels bzw. source_key eines Helfers; via = cli|relay|board|api|click|voice.

    `owner_agent` (Schnittstellen 10d): True nur für Agenten bzw. Helfer des Konto-Inhabers (Join
    mit Owner-Token, vom Inhaber bzw. seinem Haupt-Agenten ausgestellte Helfer-Credentials,
    Agenten-Schlüssel vhak_ dieses Kontos). Setzt NUR der Server (K2/K3) beim Bau des Actors aus
    der geprüften Anmeldung, nie aus dem Request: `actor(dict)` liest das Feld nie. Standard
    False, also werden Agenten-Aktionen ohne ausdrückliche Server-Bestätigung abgelehnt
    (403 not_owner_agent)."""

    kind: str
    key: str = ""
    label: str = ""
    via: str = "api"
    owner_agent: bool = False
    # Inhaber-Aktionen im Auftrag des Inhabers (Produktentscheidung 06.11.: "Räum selber ab", Steuerung per
    # Stimme): nur ein eigener Agent (owner_agent) im Call, solange der Inhaber im Raum ist. Setzt
    # NUR kanban_routes._cli_actor nach der Prüfung, nie aus Daten (`actor(dict)` liest es nie).
    owner_ops: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "key", norm_key(self.key))

    def who(self) -> dict:
        return {"key": self.key, "label": self.label or self.key,
                "kind": "helper" if self.kind == "helper" else "agent"}

    @property
    def ident(self) -> ActorId:
        return ActorId(_ID_KIND.get(self.kind, ""), self.key)

    @property
    def owner(self) -> bool:
        return self.kind == "owner"


def _actor_error(a: object) -> KanbanError | None:
    """Fail-closed: unbekannte Art bzw. fehlende id für owner, agent, guest -> 400 invalid_actor."""
    if not isinstance(a, Actor) or a.kind not in ACTOR_KINDS:
        return KanbanError(400, "invalid_actor", "kind")
    if a.ident.kind in NEEDS_ID and not a.ident.id:
        return KanbanError(400, "invalid_actor", "id")
    return None


def actor(v: Actor | dict) -> Actor:
    if isinstance(v, Actor):
        a = v
    elif isinstance(v, dict):
        a = Actor(str(v.get("kind") or ""), str(v.get("key") or ""), str(v.get("label") or ""),
                  str(v.get("via") or "api"))
    else:
        raise KanbanError(400, "invalid_actor", "kind")
    err = _actor_error(a)
    if err:
        raise err
    return a


def origin(answered_by: str, answered_via: str, answered_by_label: str = "",
           answered_role: str | None = None) -> dict:
    d = {"answered_by": answered_by, "answered_via": answered_via,
         "answered_by_label": answered_by_label or ""}
    if answered_role:
        d["answered_role"] = answered_role
    return d


def _origin_of(item: dict) -> dict:
    """Herkunft aus dem Item (feat/decision-origin); fehlt sie, abgeleitet aus `via`
    (kanban-konto.md 17c: click -> owner/click, voice -> delta_voice/voice, auto -> system)."""
    if item.get("answered_by"):
        return origin(item["answered_by"], item.get("answered_via") or "click",
                      item.get("answered_by_label") or "", item.get("answered_role"))
    via = item.get("via") or ""
    if via == "voice":
        return origin("delta_voice", "voice")
    if via == "click":
        return origin("owner", "click")
    return origin("system", "api")


# --- Verbindung --------------------------------------------------------------------------------

def db_path() -> Path:
    return Path(os.environ.get("VOICEHOOK_STATE_DIR", "/opt/voicehook/state")) / "kanban.sqlite"


class _Conn(sqlite3.Connection):
    """Verbindung mit Postausgang: Verlaufszeilen gehen erst NACH dem COMMIT an subscribe-Hörer
    (ein Rollback meldet nichts). `room` und `said` gelten für alle Zeilen dieser Transaktion."""

    outbox: list
    room: str | None = None
    said: bool = False
    goal: tuple | None = None   # (Ziel-Nr, Weg) für neue Karten dieser Transaktion (mirror)


_INIT_LOCK = threading.Lock()
_INITIALIZED: set[str] = set()


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None, check_same_thread=False,
                           factory=_Conn)
    conn.row_factory = sqlite3.Row
    conn.outbox = []
    with contextlib.suppress(sqlite3.DatabaseError):
        conn.execute("PRAGMA journal_mode=WAL")
    key = str(path)
    if key not in _INITIALIZED or not path.exists():
        with _INIT_LOCK:
            init_schema(conn)
            with contextlib.suppress(OSError):
                path.chmod(0o600)
            _INITIALIZED.add(key)
    return conn


# Entscheidungen kanonisch in der DB, Migration Stufe 1 (Entscheidung 32, 06.11.): nur Schema,
# rückwärtskompatibel. Noch liest und schreibt kein Code diese Felder (außer der Migration).
_DEC_COLS_V1 = (
    ("kanban_decision", "title TEXT"), ("kanban_decision", "faq TEXT"),            # faq: JSON
    ("kanban_decision", "audience TEXT"), ("kanban_decision", "closed TEXT"),      # closed: JSON
    ("kanban_decision", "hidden INTEGER NOT NULL DEFAULT 0"), ("kanban_decision", "seen_role TEXT"),
    ("kanban_decision", "op TEXT"), ("kanban_decision", "auto INTEGER NOT NULL DEFAULT 0"),
    ("kanban_decision", "ttl_s REAL"), ("kanban_decision", "ttl_at REAL"),
    ("kanban_decision", "notified REAL"),
    ("kanban_decision", "delivered TEXT"),             # JSON, z. B. {to, at, read_at}
    ("kanban_decision", "orphan_since REAL"),
    ("kanban_decision", "asker_kind TEXT"),            # owner_agent | guest_agent | kanban
    ("kanban_decision", "rev INTEGER NOT NULL DEFAULT 1"),
    ("kanban_decision", "call_number INTEGER"),        # alte Raumnummer
    ("kanban_account", "next_dec INTEGER NOT NULL DEFAULT 1"),
)
SCHEMA_VERSION = 1   # PRAGMA user_version nach der Migration Stufe 1


def _columns(conn, tbl: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})")}


def init_schema(conn: sqlite3.Connection) -> None:
    """Schema anlegen bzw. ergänzen und die Datenmigration einmal ausführen (idempotent).
    Arbeitet auf einer beliebigen Verbindung (auch scripts/kanban_migrate_check.py)."""
    conn.executescript(_SCHEMA)
    for tbl, col in (("kanban_event", "eta TEXT"), ("kanban_event", "decision_number INTEGER"),
                     # Audit Inhaber-Aktion eines Agenten (#850): "owner_ops:<bridge|mcp|livekit|pump>"
                     ("kanban_event", "actor_via TEXT"),
                     ("kanban_decision", "asked_key TEXT"),   # ältere Datei (10b, Runde 3)
                     # Ziele (Neue Oberfläche, Variante B): Feld `goal` an Karte und Entscheidung
                     ("kanban_account", "next_goal INTEGER NOT NULL DEFAULT 1"),
                     ("kanban_card", "goal INTEGER"), ("kanban_card", "goal_by TEXT"),
                     ("kanban_decision", "goal INTEGER"), ("kanban_decision", "goal_by TEXT"),
                     # Leitsterne (goals.for_room): angepinnte Konto-Ziele gelten in jedem Call
                     ("kanban_goal", "pinned INTEGER NOT NULL DEFAULT 0")):
        with contextlib.suppress(sqlite3.OperationalError):
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col}")
    for tbl, col in _DEC_COLS_V1:
        if col.split()[0] not in _columns(conn, tbl):
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col}")
    conn.executemany("INSERT OR IGNORE INTO kanban_state(key, ord, grp, label_de, label_en, needs)"
                     " VALUES (?,?,?,?,?,?)", SEED_STATES)
    # 10c: alter Seed-Name "Beendet" -> "Fertig"; ein bewusst anders benannter Zustand bleibt.
    conn.execute("UPDATE kanban_state SET label_de = 'Fertig' WHERE key = 'beendet' AND label_de = 'Beendet'")
    _migrate_v1(conn)


def _migrate_v1(conn: sqlite3.Connection) -> bool:
    """Stufe 1 (allein deploybar): call_number = bisherige number (Kopie), kanban_account-Zeilen
    für fehlende Konten, next_dec = max(number je Konto) + 1 als Startwert. `number` bleibt
    UNVERÄNDERT, solange _upsert_decision/link_pending noch Raumnummern hineinschreiben.
    TODO(Stufe 3): eigene Migration v2 (user_version 2) nummeriert number je Konto 1..n nach
    created um, erst wenn alle Schreibpfade next_dec/call_number nutzen.
    Genau einmal je Datei (PRAGMA user_version), in EINER Transaktion, damit parallel
    startende Prozesse (Worker, HTTP-Dienst) nicht doppelt migrieren.
    -> True, wenn diese Verbindung migriert hat."""
    if conn.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
        return False
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
            if own:
                conn.execute("COMMIT")
            return False
        conn.execute("UPDATE kanban_decision SET call_number = number WHERE call_number IS NULL")
        accs = [r[0] for r in conn.execute("SELECT DISTINCT account FROM kanban_decision")]
        now = time.time()
        conn.executemany("INSERT OR IGNORE INTO kanban_account(account, updated_at) VALUES (?, ?)",
                         [(acc, now) for acc in accs])
        conn.execute("UPDATE kanban_account SET next_dec = 1 + COALESCE((SELECT MAX(number) FROM"
                     " kanban_decision d WHERE d.account = kanban_account.account), 0)")
        n = conn.execute("SELECT COUNT(*) FROM kanban_decision").fetchone()[0]
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        if own:
            conn.execute("COMMIT")
    except BaseException:
        if own:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
        raise
    log.info("kanban: Migration Stufe 1 (Entscheidungen), %d Konten, %d Entscheidungen", len(accs), n)
    return True


def _reset_for_tests() -> None:
    """Schema-Merker leeren (jede Operation öffnet ohnehin eine eigene Verbindung)."""
    _INITIALIZED.clear()


@contextlib.contextmanager
def _tx(room: str | None = None, said: bool = False):
    conn = connect()
    conn.room, conn.said = room, said
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    _dispatch(conn.outbox)


@contextlib.contextmanager
def _ro():
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def _j(v) -> str | None:
    return None if v is None else json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def _u(v):
    return None if v in (None, "") else json.loads(v)


# --- Texte und Belege --------------------------------------------------------------------------

def _text(v: object, cap: int = TEXT_MAX, field: str = "text", required: bool = True) -> str | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise KanbanError(400, "bad_request", field)
        return None
    if not isinstance(v, str):
        raise KanbanError(400, "bad_request", field)
    s = " ".join(v.split())
    if len(s) > cap:                      # Rohlänge: scrub darf ein zu langes Feld nicht kürzen
        raise KanbanError(422, "invalid_value", field)
    s = scrub(s)
    if len(s) > cap:
        raise KanbanError(422, "invalid_value", field)
    return s


def _wording(v: object) -> str | None:
    """Inhabers zitierte Sätze (kanban-schnittstellen.md 10.1): gescrubbt, nur an der belegten
    Grenze decisions.CONTEXT_MAX gekürzt, sonst unverändert."""
    if not isinstance(v, str) or not v.strip():
        return None
    return scrub(v.strip())[:WORDING_MAX]


_URL = re.compile(r"https?://\S+")
_URL_FULL = re.compile(r"^https?://\S+$")


def parse_proof(v: object, by: str = "", at: float | None = None) -> dict:
    """Beleg-Syntax (kanban-schnittstellen.md 3): pr:<nr>, url:<http(s)>, live:<http(s)>, sonst
    freier Text. `live:` ohne URL ist ein Formfehler (422), nichts wird geändert."""
    at = time.time() if at is None else at
    if isinstance(v, dict):
        kind, value = v.get("kind"), v.get("value")
        if kind not in ("text", "pr", "url", "live", "decision", "owner") or not isinstance(value, str):
            raise KanbanError(422, "invalid_value", "proof")
        return {"kind": kind, "value": _text(value, field="proof"), "at": v.get("at") or at,
                "by": v.get("by") or by}
    s = _text(v, field="proof")
    low = s.lower()
    for pre in ("pr:", "url:", "live:"):
        if low.startswith(pre):
            rest = s[len(pre):].strip()
            if pre == "pr:":
                if not rest.isdigit():
                    raise KanbanError(422, "invalid_value", "proof")
            elif not _URL_FULL.match(rest):
                raise KanbanError(422, "invalid_value", "proof")
            return {"kind": pre[:-1], "value": rest, "at": at, "by": by}
    return {"kind": "text", "value": s, "at": at, "by": by}


def proof_from_done_text(text: str, proof: object = None, by: str = "",
                         at: float | None = None) -> tuple[dict, list[str]]:
    """Beleg einer Board-done-Zeile: ausdrücklicher proof gewinnt; Text-Präfix LIVE mit Link ->
    live; LIVE ohne Link -> text plus Markierung ohne_link (Beleg wird nie erfunden)."""
    if proof:
        return parse_proof(proof, by, at), []
    s = _text(text, field="done")
    if s.upper().startswith("LIVE"):
        m = _URL.search(s)
        if m:
            return {"kind": "live", "value": m.group(0), "at": time.time() if at is None else at,
                    "by": by}, []
        return {"kind": "text", "value": s, "at": time.time() if at is None else at, "by": by}, ["ohne_link"]
    return {"kind": "text", "value": s, "at": time.time() if at is None else at, "by": by}, []


def topic_key(title: str) -> str:
    return " ".join(sorted(decisions.words(title)))


# --- Zustände und Konto-Einstellungen ----------------------------------------------------------

def states(conn: sqlite3.Connection | None = None) -> list[dict]:
    def q(c):
        return [{"key": r["key"], "order": r["ord"], "group": r["grp"], "label": r["label_de"],
                 "label_en": r["label_en"], "needs": r["needs"]}
                for r in c.execute("SELECT * FROM kanban_state ORDER BY ord, key")]
    if conn is not None:
        return q(conn)
    with _ro() as c:
        return q(c)


def add_state(key: str, *, order: int, group: str, label_de: str, label_en: str, needs: str = "") -> None:
    """Neuer Zustand = neue Zeile, keine Migration der Karten (sie speichern nur den key)."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,31}", key or "") or needs not in ("", "picked", "decision", "proof"):
        raise KanbanError(422, "invalid_value", "state")
    with _tx() as c:
        c.execute("INSERT OR REPLACE INTO kanban_state VALUES (?,?,?,?,?,?)",
                  (key, int(order), group, label_de, label_en, needs))


def _state_row(c, key: str) -> sqlite3.Row:
    r = c.execute("SELECT * FROM kanban_state WHERE key = ?", (key,)).fetchone()
    if r is None:
        raise KanbanError(422, "invalid_value", "state")
    return r


def _acct(c, account: str) -> sqlite3.Row:
    if not account:
        raise KanbanError(404, "no_account")
    c.execute("INSERT OR IGNORE INTO kanban_account(account, updated_at) VALUES (?, ?)",
              (account, time.time()))
    return c.execute("SELECT * FROM kanban_account WHERE account = ?", (account,)).fetchone()


def granularity(account: str) -> str:
    with _tx() as c:
        return _acct(c, account)["granularity"]


def set_granularity(account: str, mode: str) -> None:
    """F1 (Abschnitt 27): order (Standard) oder topic; wirkt nur auf neue Anordnungen."""
    if mode not in GRANULARITIES:
        raise KanbanError(422, "invalid_value", "granularity")
    with _tx() as c:
        _acct(c, account)
        c.execute("UPDATE kanban_account SET granularity = ?, updated_at = ? WHERE account = ?",
                  (mode, time.time(), account))


# --- Karte laden, speichern, darstellen --------------------------------------------------------

_JSON_COLS = ("marks", "assignee", "picked", "last", "source", "origin", "proof", "closed",
              "done_card", "points")


def _load_row(r: sqlite3.Row) -> dict:
    c = dict(r)
    for k in _JSON_COLS:
        c[k] = _u(c[k])
    c["marks"] = c["marks"] or []
    c["points"] = c["points"] or []
    return c


def _load(conn, account: str, nr: int) -> dict:
    if not isinstance(nr, int) or isinstance(nr, bool):
        raise KanbanError(422, "invalid_value", "nr")
    r = conn.execute("SELECT * FROM kanban_card WHERE account = ? AND nr = ?", (account, nr)).fetchone()
    if r is None:
        raise KanbanError(404, "unknown_card")
    return _load_row(r)


def _all(conn, account: str) -> list[dict]:
    return [_load_row(r) for r in conn.execute(
        "SELECT * FROM kanban_card WHERE account = ? ORDER BY nr", (account,))]


def _decs(conn, account: str, card_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM kanban_decision WHERE account = ? AND card_id = ? "
                        "ORDER BY created, decision_id", (account, card_id)).fetchall()


def _open_count(conn, account: str, card_id: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM kanban_decision WHERE account = ? AND card_id = ? "
                        "AND card_type = 'decision' AND state = 'open'", (account, card_id)).fetchone()[0]


def _render(conn, c: dict) -> dict:
    decs = []
    for d in _decs(conn, c["account"], c["id"]):
        if d["card_type"] == "done":
            continue
        ref = {"id": d["decision_id"], "number": d["number"], "card_type": d["card_type"],
               "state": d["state"], "question": d["question"] or ""}
        for k in ("verdict", "option"):
            if d[k] is not None:
                ref[k] = d[k]
        if d["answer"]:
            ref["text"] = d["answer"]
        decs.append(ref)
    src = c["source"]
    return {
        "nr": c["nr"], "title": c["title"], "state": c["state"], "marks": list(c["marks"]),
        "open_decisions": _open_count(conn, c["account"], c["id"]),
        "assignee": c["assignee"], "picked": c["picked"], "eta": c["eta"], "last": c["last"],
        "points": c["points"],
        "source": ({"wording": src.get("wording", ""), "at": src.get("at")} if src else None),
        "orders": [dict(o) for o in (src or {}).get("orders") or []],
        "decisions": decs, "proof": c["proof"], "closed": c["closed"], "done_card": c["done_card"],
        "topic_key": c["topic_key"], "version": c["version"], "updated_at": c["updated_at"],
        "goal": c.get("goal"), "goal_by": c.get("goal_by"),
    }


def _save(conn, c: dict, evs: list[dict], now: float) -> None:
    c["version"] = int(c.get("version") or 0) + 1
    c["updated_at"] = now
    conn.execute(
        "UPDATE kanban_card SET title=?, state=?, marks=?, topic_key=?, assignee=?, picked=?, eta=?,"
        " last=?, source=?, origin=?, proof=?, closed=?, done_card=?, owner_at=?, points=?, version=?,"
        " updated_at=?, done_at=? WHERE id = ?",
        (c["title"], c["state"], _j(c["marks"]), c["topic_key"], _j(c["assignee"]), _j(c["picked"]),
         c["eta"], _j(c["last"]), _j(c["source"]), _j(c["origin"]), _j(c["proof"]), _j(c["closed"]),
         _j(c["done_card"]), c["owner_at"], _j(c["points"]), c["version"], now, c.get("done_at"),
         c["id"]))
    _write_events(conn, c, evs)


# Ansage-Kandidaten (dev-1 B7): Wechsel, die Delta im Call ansagt; reine Stand-Updates nicht.
ANNOUNCE_ACTIONS = frozenset({"created", "picked", "released", "state", "proof", "marked", "unmarked",
                              "decision_answered", "decision_revoked", "closed", "reopened",
                              "assigned", "reassigned", "merged", "done_card"})


def _announce(e: dict) -> bool:
    if e["action"] not in ANNOUNCE_ACTIONS:
        return False
    return e["action"] != "state" or e["from_state"] != e["to_state"]


def _write_events(conn, c: dict, evs: list[dict]) -> None:
    room = getattr(conn, "room", None)
    said = getattr(conn, "said", False)
    for e in evs:
        if "id" in e:                     # schon geschrieben (verschachtelte Übergänge)
            continue
        ann = _announce(e)
        e.setdefault("room", room)
        e.setdefault("eta", None)
        if e["to_state"] == "wartet":         # 10b: Nummer der verlinkten offenen Entscheidung
            if e.get("decision_number") is None:
                r = conn.execute("SELECT number FROM kanban_decision WHERE account = ? AND card_id = ?"
                                 " AND card_type = 'decision' AND state = 'open' AND number IS NOT NULL"
                                 " ORDER BY created DESC, rowid DESC LIMIT 1", (c["account"], c["id"])).fetchone()
                e["decision_number"] = r["number"] if r else None
        else:
            e["decision_number"] = None
        cur = conn.execute(
            "INSERT INTO kanban_event(card_id, account, at, actor_kind, actor_key, actor_label, action,"
            " from_state, to_state, note, room, announce, announced_at, announced_by, eta, decision_number,"
            " actor_via) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (c["id"], c["account"], e["at"], e["actor_kind"], e["actor_key"], e["actor_label"],
             e["action"], e["from_state"], e["to_state"], e.get("note"), e["room"], 1 if ann else 0,
             e["at"] if (ann and said) else None, "delta" if (ann and said) else None,
             e["eta"], e["decision_number"], e.get("actor_via")))
        e.update(id=cur.lastrowid, event_id=cur.lastrowid, nr=c["nr"], card_id=c["id"], account=c["account"],
                 announce=ann)
        outbox = getattr(conn, "outbox", None)
        if outbox is not None:
            outbox.append({**e, "proof": _proof_out(e["to_state"], c)})


def _ev(evs: list, a: Actor, action: str, frm: str | None, to: str | None, now: float,
        note: str | None = None, **extra) -> dict:
    e = {"at": now, "actor_kind": a.kind, "actor_key": a.key, "actor_label": a.label,
         "action": action, "from_state": frm, "to_state": to, "note": note}
    if a.owner_ops:   # Audit: Inhaber-Aktion eines Agenten mit Bearer-Typ, ohne Inhalte
        e["actor_via"] = f"owner_ops:{a.via}"
    e.update(extra)
    evs.append(e)
    return e


def _new_card(conn, account: str, title: str, a: Actor, now: float, *, assignee=None, state="beauftragt",
              marks=(), source=None, origin_=None, points=None, proof=None, note=None) -> dict:
    acc = _acct(conn, account)
    nr = acc["next_nr"]
    conn.execute("UPDATE kanban_account SET next_nr = next_nr + 1 WHERE account = ?", (account,))
    t = _text(title, field="title")
    pts = [{"idx": i, "text": _text(p, field="point"), "done": False, "at": now, "by": a.label or a.key}
           for i, p in enumerate(points or [])]
    src = None
    if source:
        src = {k: v for k, v in source.items() if k in ("at", "room", "call_started", "speaker")}
        src["wording"] = _wording(source.get("wording")) or ""
        src["speaker"] = "owner"
    _state_row(conn, state)
    goal = getattr(conn, "goal", None) or (None, None)
    cur = conn.execute(
        "INSERT INTO kanban_card(account, nr, title, state, marks, topic_key, assignee, source, origin,"
        " points, proof, created_at, updated_at, version, done_at, goal, goal_by)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?)",
        (account, nr, t, state, _j(list(marks)), topic_key(t), _j(assignee), _j(src), _j(origin_),
         _j(pts), _j(proof), now, now, now if state == "beendet" else None, *goal))
    c = _load_row(conn.execute("SELECT * FROM kanban_card WHERE id = ?", (cur.lastrowid,)).fetchone())
    _write_events(conn, c, [{"at": now, "actor_kind": a.kind, "actor_key": a.key, "actor_label": a.label,
                             "action": "created", "from_state": None, "to_state": state, "note": note}])
    log.info("kanban created nr=%s via=%s", nr, a.kind)
    return c


def create_card(account: str, title: str, *, actor: Actor | dict, assignee: dict | None = None,
                source: dict | None = None, origin: dict | None = None, points: list | None = None,
                marks: list | None = None, now: float | None = None) -> dict:
    """Karte anlegen (Kontoseite, Tests, interne Wege); Nummer vergibt der Speicher."""
    a = _actor(actor)
    _allow(a, "create")
    now = time.time() if now is None else now
    for m in marks or []:
        if m not in MARKS:
            raise KanbanError(422, "invalid_value", "marks")
    with _tx() as c:
        card = _new_card(c, account, title, a, now, assignee=_who(assignee), source=source,
                         origin_=origin, points=points, marks=marks or ())
        return _render(c, card)


_actor = actor


def _who(v) -> dict | None:
    if v is None:
        return None
    if isinstance(v, Actor):
        return v.who()
    if isinstance(v, dict) and norm_key(v.get("key")):
        return {"key": norm_key(v["key"]), "label": str(v.get("label") or norm_key(v["key"])),
                "kind": "helper" if v.get("kind") == "helper" else "agent"}
    raise KanbanError(422, "invalid_value", "assignee")


def get_card(account: str, nr: int) -> dict:
    with _ro() as c:
        return _render(c, _load(c, account, nr))


def events(account: str, nr: int) -> list[dict]:
    with _ro() as c:
        card = _load(c, account, nr)
        return [dict(r) for r in c.execute("SELECT at, actor_kind, actor_key, actor_label, action, "
                                           "from_state, to_state, note, announced_at, actor_via FROM kanban_event "
                                           "WHERE card_id = ? ORDER BY id", (card["id"],))]


# --- Aktivität an der Karte in Arbeit (Statusboard entfällt, Produktentscheidung 05.11.2026) ----------------
# Jede Feed-Zeile (operator.activity) eines eigenen Agenten bzw. Helfers wird Verlaufseintrag
# action "activity" an SEINER Karte in Arbeit, ohne Zustandswechsel. Flutgrenzen:
# - ACTIVITY_PER_MIN: der Hook schreibt je Tool-Aufruf eine Zeile, die CLI schickt bis zu 12 Pakete
#   je Minute (Takt 5 s) mit je mehreren neuen Zeilen. 6 je Karte und Minute (im Mittel eine je
#   10 s) reichen, um auf der Karte zu sehen, woran gerade gearbeitet wird, ohne den Verlauf mit
#   Tool-Schritten zuzuschütten; der Rest bleibt im Live-Feed des Calls.
# - ACTIVITY_KEEP: höchstens so viele activity-Einträge je Karte, ältere werden gelöscht. 20 x
#   (TEXT_MAX 200 + ca. 130 Zeichen Rahmen) = ca. 6,6 KB, unter der Hälfte von kanban_live.PACKET_MAX
#   (15 KB): Karte und echte Zustandswechsel im Verlauf fallen der Paketgrenze nicht zum Opfer.
# - Dieselbe Zeile direkt hintereinander zählt einmal.
ACTIVITY_PER_MIN = 6
ACTIVITY_WINDOW_S = 60.0
ACTIVITY_KEEP = 20


def _work_card(conn, account: str, a: Actor) -> dict | None:
    """Karte, an der `a` gerade arbeitet: in_arbeit, von ihm gepickt und ihm zugewiesen, offen,
    nicht verworfen; bei mehreren die zuletzt geänderte. Filter in SQL (nicht alle Karten im
    Schreib-Lock laden), _holds_pick prüft das Ergebnis noch einmal wie überall."""
    i = a.ident
    if i.kind not in AGENT_IDS or not i.id:
        return None
    r = conn.execute(
        "SELECT * FROM kanban_card WHERE account = ? AND state = 'in_arbeit' AND closed IS NULL"
        " AND json_extract(picked, '$.by_key') = ? AND json_extract(assignee, '$.key') = ?"
        " AND COALESCE(json_extract(assignee, '$.kind'), 'agent') = ?"
        " AND NOT EXISTS (SELECT 1 FROM json_each(kanban_card.marks) WHERE value = 'verworfen')"
        " ORDER BY updated_at DESC, nr DESC LIMIT 1",
        (account, i.id, i.id, "helper" if i.kind == "helper" else "agent")).fetchone()
    if r is None:
        return None
    c = _load_row(r)
    return c if _holds_pick(c, a) else None


def append_activity(account: str, who: Actor | dict, text: str, *, now: float | None = None) -> dict:
    """Aktivitätszeile als Verlaufseintrag (action "activity", note = Zeile) an die Karte in Arbeit
    des Meldenden hängen. Kein Zustandswechsel, keine Versionsänderung; das Ereignis geht über
    subscribe an delta.kanban. -> {result: added|same|throttled|no_card|blank, nr?, reason?, trimmed?}
    `trimmed`: so viele ältere activity-Zeilen fielen dem Deckel ACTIVITY_KEEP zum Opfer.
    Nur eigene Agenten bzw. Helfer (403 not_owner_agent), nur der Zuständige und Picker."""
    a = _actor(who)
    now = time.time() if now is None else now
    if not isinstance(text, str) or is_blank(text):
        return {"result": "blank", "reason": skip_reason(text) if isinstance(text, str) else SKIP_EMPTY}
    from .textfix import cut_words  # noqa: PLC0415

    note = _text(cut_words(scrub(" ".join(text.split())), TEXT_MAX), field="note")
    with _tx() as c:
        card = _work_card(c, account, a)
        if card is None:
            _allow(a, "mirror_create")       # fremder Agent: 403 statt stillem "keine Karte"
            return {"result": "no_card"}
        _allow(a, "update", card)
        rows = c.execute("SELECT note, at FROM kanban_event WHERE card_id = ? AND action = 'activity'"
                         " ORDER BY id DESC LIMIT ?", (card["id"], ACTIVITY_PER_MIN)).fetchall()
        if rows and rows[0]["note"] == note:
            return {"result": "same", "nr": card["nr"]}
        if sum(1 for r in rows if r["at"] > now - ACTIVITY_WINDOW_S) >= ACTIVITY_PER_MIN:
            return {"result": "throttled", "nr": card["nr"]}
        evs: list = []
        _ev(evs, a, "activity", card["state"], card["state"], now, note)
        _write_events(c, card, evs)
        # Kürzen in derselben Transaktion: das Ereignis oben geht erst nach dem COMMIT raus
        # (_dispatch), das folgende delta.kanban-upsert liest den Verlauf also schon gekürzt und
        # ersetzt die Karte auf der Seite ganz (kanban.js put), gekürzte Zeilen verschwinden dort.
        cur = c.execute("DELETE FROM kanban_event WHERE account = ? AND card_id = ? AND action = 'activity' AND id NOT IN"
                        " (SELECT id FROM kanban_event WHERE account = ? AND card_id = ? AND action = 'activity'"
                        " ORDER BY id DESC LIMIT ?)", (account, card["id"], account, card["id"], ACTIVITY_KEEP))
        out = {"result": "added", "nr": card["nr"]}
        if cur.rowcount and cur.rowcount > 0:
            out["trimmed"] = cur.rowcount     # Speicherdeckel ACTIVITY_KEEP: so viele ältere Zeilen gelöscht
        return out


def list_cards(account: str, who: Actor | dict, scope: str = "mine") -> list[dict]:
    """Sicht je Rolle (kanban-konto.md 17a): Owner alles; Agent eigene, zugewiesene, freie
    `beauftragt` ohne Zuständigen und verwaiste; Helfer nur eigene und zugewiesene."""
    a = _actor(who)
    _allow(a, "list")
    if scope not in ("mine", "assigned", "open", "all"):
        raise KanbanError(422, "invalid_value", "scope")
    with _ro() as c:
        out = []
        for card in _all(c, account):
            mine = assigned = _holds(card, a)
            if a.ident.kind in AGENT_IDS:
                free = (card["state"] == "beauftragt" and not card["assignee"]) or "verwaist" in card["marks"]
                if "verworfen" in card["marks"]:
                    continue
                if a.kind == "helper" and not mine:
                    continue
                if not (mine or free):
                    continue
            if scope == "mine" and not mine:
                continue
            if scope == "assigned" and not assigned:
                continue
            if scope == "open" and (card["state"] == "beendet" or "verworfen" in card["marks"]):
                continue
            out.append(_render(c, card))
        return out


def delete_card(account: str, nr: int, *, actor: Actor | dict | None = None) -> None:
    """Hart: Karte samt Punkten, Verlauf und Wortlaut; die Nummer wird nie wiederverwendet.
    Rechte: RIGHTS["delete"] (owner, system); ohne `actor` handelt der Server als system."""
    _allow(Actor("system") if actor is None else actor, "delete")
    with _tx() as c:
        card = _load(c, account, nr)
        c.execute("DELETE FROM kanban_event WHERE card_id = ?", (card["id"],))
        c.execute("UPDATE kanban_decision SET card_id = NULL WHERE card_id = ?", (card["id"],))
        c.execute("DELETE FROM kanban_card WHERE id = ?", (card["id"],))
    log.info("kanban deleted nr=%s", nr)


def delete_agent_cards(account: str, key: str, *, actor: Actor | dict | None = None) -> int:
    actor = Actor("system") if actor is None else actor
    _allow(actor, "delete")
    with _ro() as c:
        nrs = [r["nr"] for r in c.execute(
            "SELECT nr, assignee FROM kanban_card WHERE account = ?", (account,))
            if norm_key((_u(r["assignee"]) or {}).get("key")) == norm_key(key)]
    for nr in nrs:
        delete_card(account, nr, actor=actor)
    return len(nrs)


def delete_account(account: str, *, actor: Actor | dict | None = None) -> None:
    """Konto löschen bzw. "alles löschen": alle Zeilen des Kontos (RIGHTS["delete"])."""
    _allow(Actor("system") if actor is None else actor, "delete")
    with _tx() as c:
        for t in ("kanban_event", "kanban_card", "kanban_decision", "kanban_agent", "kanban_pending",
                  "kanban_dup_ok", "kanban_goal", "kanban_account"):
            c.execute(f"DELETE FROM {t} WHERE account = ?", (account,))  # noqa: S608 (feste Namen)
    from . import wissen  # noqa: PLC0415

    wissen.delete_account(account)   # Wissen des Kontos (eigene Datei wissen.sqlite) gehört dazu


# --- Der Zustandsautomat -----------------------------------------------------------------------

def _ord(conn, key: str) -> int:
    return _state_row(conn, key)["ord"]


def _picker(card: dict) -> str | None:
    return (card["picked"] or {}).get("by_key")


def _assignee_key(card: dict) -> str | None:
    return (card["assignee"] or {}).get("key")


def _mark(card: dict, m: str, on: bool) -> bool:
    has = m in card["marks"]
    if on and not has:
        card["marks"] = [*card["marks"], m]
        return True
    if not on and has:
        card["marks"] = [x for x in card["marks"] if x != m]
        return True
    return False


def _need_closed_ok(card: dict) -> None:
    if card["closed"]:
        raise KanbanError(409, "card_closed")


# --- Rechte: EINE Prüfstelle (Runde 3, Inhabers Entscheidung "Zentral neu, voll testen") ---------
# Jede Aktion hat genau eine Zeile: erlaubte Rollen (ActorId.kind) plus Zusatzbedingung. Jeder
# Übergang ruft authorize() an seinem Anfang; im Modul gibt es keine verstreuten Prüfungen mehr.
# "zuständig" = aktueller assignee (nach pick ist picker = assignee, beide werden immer zusammen
# gesetzt); frühere Picks geben keine Rechte. Fail-closed: fehlende Identität -> 400 invalid_actor.


@dataclass(frozen=True)
class Right:
    roles: frozenset[str]            # erlaubte ActorId.kind
    cond: str = ""                   # Zusatzbedingung (Name in _CONDS), "" = keine
    deny: tuple[int, str] = (403, "owner_only")   # Fehler für eine nicht erlaubte Rolle
    note: str = ""


def _right(roles: str, cond: str = "", deny: tuple[int, str] = (403, "owner_only"), note: str = "") -> Right:
    return Right(frozenset(roles.split()), cond, deny, note)


_NY = (403, "not_yours")

RIGHTS: dict[str, Right] = {
    # Lesen und Anlegen
    "list": _right("owner delta system agent helper", note="Agenten sehen nur eigene, zugewiesene und freie"),
    "create": _right("owner system delta", note="Agenten legen nur über den Spiegel an"),
    "mirror_create": _right("agent helper", deny=_NY, note="Neuanlage aus der eigenen Board-Zeile"),
    # Agenten-Befehle (Schnittstellen 3)
    "pick": _right("agent helper", "pick", _NY, "frei, eigen, verwaist; fertige nur der aktuelle Zuständige"),
    "update": _right("owner agent helper", "holder", _NY, "Agent: Zuständiger und Picker"),
    "done": _right("owner agent helper", "holder", _NY, "Agent: Zuständiger und Picker"),
    "release": _right("owner agent helper", "holder", _NY, "Agent: Zuständiger und Picker"),
    "mirror": _right("agent helper", "assignee", _NY, "nur der Zuständige"),
    # Owner (Board, Sprachbefehle über task_*); eigener Agent im Auftrag des Inhabers im Call
    # (Actor.owner_ops, Produktentscheidung 06.11.): auf allen Karten des Kontos, im Verlauf als Agent. Helfer nie.
    "move": _right("owner agent", "owner_ops", note="Agent: nur mit owner_ops"),
    "assign": _right("owner agent", "owner_ops", note="Agent: nur mit owner_ops"),
    "reopen": _right("owner agent", "owner_ops", note="auch closed; Agent: nur mit owner_ops"),
    "discard": _right("owner agent", "owner_ops", note="Agent: nur mit owner_ops"),
    "title": _right("owner agent", "owner_ops", note="Agent: nur mit owner_ops"),
    "correct": _right("owner"),
    "merge": _right("owner", note="Karte wird Punkt einer anderen Karte (Kontoseite, Aufräumen)"),
    "delete": _right("owner system", note="harte Löschung (Karte, Agenten-Karten, Konto), nur Server-Pfade"),
    "owner_cmd": _right("owner", note="task_move/assign/reopen/discard/correct"),
    "close": _right("owner system", note="Abhaken der Abschluss-Karte"),
    # Markierungen, Punkte, Entscheidungen
    "mark": _right("owner system agent helper", "mark", note="verworfen nur Owner, verwaist Owner/System, sonst Zuständiger"),
    "unmark": _right("owner system agent helper", "mark", note="wie mark"),
    "point_add": _right("owner delta system agent helper", "assignee", note="Agent: nur der Zuständige"),
    "relay_create": _right("agent helper", deny=_NY, note="Wächter/Helfer legt Karte mit Inhabers Wortlaut an (eigener Agent)"),
    "relay_point": _right("agent helper", deny=_NY, note="Wächter/Helfer hängt Unterpunkt an offene Karte"),
    "relay_list": _right("agent helper", deny=_NY, note="Wächter: alle nicht verworfenen Karten des Kontos (scope=all, nur Relay)"),
    "relay_link": _right("agent helper", deny=_NY, note="Wächter/Helfer verknüpft Entscheidung des Kontos mit Karte"),
    "link_decision": _right("owner system agent helper", "link",
                            note="Agent: Zuständiger, eigene und noch keiner Karte gehörende Entscheidung"),
    "link_pending": _right("system delta", note="Kanban-Rückfrage mit ihrem kanban_pending verknüpfen (Hub-Pfad)"),
    "decision_answered": _right("system", note="nur der Hub-Pfad"),
    "decision_revoked": _right("system", note="nur der Hub-Pfad"),
    # Ziele (Neue Oberfläche, Variante B): Agenten nur eigene (Schlüssel je Konto), nie Gäste
    "goal_write": _right("owner agent helper delta", note="Ziel anlegen/ändern; Agent nur eigene Ziele ändern"),
    "goal_assign": _right("owner delta", note="Element einem Ziel zuordnen/umordnen (Mensch oder Delta)"),
    "goal_delete": _right("owner", note="Ziel löschen"),
    # Leitsterne (Klick-Pflicht, Produktentscheidung 10.11.): Anlegen, erreicht und verworfen nur der Inhaber per Klick;
    # Agenten und Delta schlagen vor (decide-Karte goal_set/goal_close), lesen und binden offene Ziele an den Raum
    "goal_create": _right("owner", note="Ziel anlegen (Agenten/Delta: nur Vorschlag per decide-Karte)"),
    "goal_close": _right("owner", note="Ziel erreicht/verworfen bzw. wieder offen (Klick)"),
    "goal_pin": _right("owner", note="Ziel an-/abpinnen (gilt in jedem Call des Kontos)"),
    "goal_read": _right("owner agent helper delta", note="Leitsterne lesen (nur eigene Agenten)"),
    "goal_bind": _right("owner agent delta", note="offene Ziele an den Raum binden (höchstens 3)"),
    "goal_propose": _right("owner agent delta", note="Ziel vorschlagen bzw. erreicht/verworfen vorschlagen"),
    # Delta
    "propose": _right("delta"),
    "resolve_pending": _right("owner delta system", note="Antwort auf eine Kanban-Rückfrage"),
}

TRANSITIONS = frozenset({"pick", "update", "done", "release", "move", "assign", "reopen", "discard", "title",
                         "mark", "unmark", "mirror", "point_add", "link_decision", "decision_answered",
                         "decision_revoked", "close", "correct", "merge"})


def _who_ident(who: dict | None) -> ActorId | None:
    """Zuständiger (Who) als Identität; Helfer- und Agenten-Schlüssel haben getrennte Namensräume."""
    if not who or not norm_key(who.get("key")):
        return None
    return ActorId("helper" if who.get("kind") == "helper" else "agent", norm_key(who["key"]))


def _holds(card: dict, a: Actor) -> bool:
    """Ist `a` der aktuelle Zuständige der Karte? Vergleich nur über (kind, id)."""
    i = a.ident
    return i.kind in AGENT_IDS and bool(i.id) and _who_ident(card["assignee"]) == i


def _holds_pick(card: dict, a: Actor) -> bool:
    return _holds(card, a) and _picker(card) == a.ident.id


def _scope(a: Actor) -> KanbanError:
    return KanbanError(403, "helper_scope") if a.kind == "helper" else KanbanError(403, "not_yours")


def _c_pick(a: Actor, role: str, card: dict, ctx: dict) -> KanbanError | None:
    if card["closed"]:
        return KanbanError(409, "card_closed")
    mine = _holds(card, a)
    if a.kind == "helper" and not mine:
        return KanbanError(403, "helper_scope")
    if card["state"] == "beendet":                # Wiederöffnen: nur der aktuelle Zuständige
        return None if mine else KanbanError(403, "not_yours")
    if card["state"] == "wartet" and not card["assignee"]:
        return KanbanError(403, "not_yours")      # ungezuweisene wartet-Karte: erst der Owner weist zu (auch verwaist)
    if mine or "verwaist" in card["marks"]:
        return None
    if card["picked"]:
        return KanbanError(409, "already_picked", (card["picked"] or {}).get("by_label", ""))
    if card["assignee"]:
        return KanbanError(403, "not_yours")
    return None


def _c_holder(a: Actor, role: str, card: dict, ctx: dict) -> KanbanError | None:
    if role not in AGENT_IDS:
        return None
    return None if _holds_pick(card, a) else _scope(a)


def _c_assignee(a: Actor, role: str, card: dict, ctx: dict) -> KanbanError | None:
    if role not in AGENT_IDS:
        return None
    return None if _holds(card, a) else _scope(a)


def _c_mark(a: Actor, role: str, card: dict, ctx: dict) -> KanbanError | None:
    m = ctx.get("mark")
    if m not in MARKS:
        return KanbanError(422, "invalid_value", "mark")
    if m == "verworfen":
        return None if role == "owner" else KanbanError(403, "owner_only")
    if m == "verwaist" or role not in AGENT_IDS:
        return None if role in ("owner", "system") else KanbanError(403, "owner_only")
    return None if _holds(card, a) else _scope(a)


def _c_link(a: Actor, role: str, card: dict, ctx: dict) -> KanbanError | None:
    if role not in AGENT_IDS:                           # Owner bzw. System dürfen auch umhängen
        return None
    if not _holds(card, a):
        return _scope(a)
    d = ctx.get("decision")
    if d is None:
        return KanbanError(403, "not_yours", "decision")
    if d["card_id"] is not None and d["card_id"] != card["id"]:
        return KanbanError(403, "not_yours", "decision")
    if d["asked_key"] == KANBAN_MARK or _g(d, "kanban_kind"):   # Kanban-Fragen hängen nur Owner/System um
        return KanbanError(403, "not_yours", "decision")
    sender = d["asked_key"] if d["asked_key"] else decisions.label_key(d["asked_by"])
    if ActorId(a.ident.kind, sender or "") != a.ident:
        return KanbanError(403, "not_yours", "decision")
    return None


def _c_owner_ops(a: Actor, role: str, card: dict, ctx: dict) -> KanbanError | None:
    """Owner immer; Agent nur mit dem vom Server gesetzten owner_ops (Inhaber im Call)."""
    if role == "owner" or (role == "agent" and a.kind == "agent" and a.owner_ops):
        return None
    return KanbanError(403, "owner_only")


_CONDS: dict[str, Callable[[Actor, str, dict, dict], KanbanError | None]] = {
    "pick": _c_pick, "holder": _c_holder, "assignee": _c_assignee, "mark": _c_mark, "link": _c_link,
    "owner_ops": _c_owner_ops,
}


def _identity(actor: Actor | dict) -> tuple[Actor | None, KanbanError | None]:
    """Erster Schritt jeder Prüfung: gültige Identität (400 invalid_actor) und, für Agenten,
    eigener Agent des Konto-Inhabers (403 not_owner_agent, nur vom Server gesetzt)."""
    try:
        a = _actor(actor)
    except KanbanError as e:
        return None, e
    if a.ident.kind in AGENT_IDS and not a.owner_agent:
        return None, KanbanError(403, "not_owner_agent")
    return a, None


def authorize(actor: Actor | dict, action: str, card: dict | None = None,
              ctx: dict | None = None) -> KanbanError | None:
    """Die EINE Prüfstelle: None = erlaubt, sonst der KanbanError (nicht geworfen). Reihenfolge:
    Identität (400 invalid_actor), eigener Agent (403 not_owner_agent, Schnittstellen 10d),
    Rolle laut RIGHTS[action], Zusatzbedingung an der Karte."""
    a, err = _identity(actor)
    if err is not None:
        return err
    rule = RIGHTS.get(action)
    if rule is None:
        return KanbanError(400, "bad_request", "action")
    role = a.ident.kind
    if role not in rule.roles:
        return KanbanError(*rule.deny)
    if rule.cond:
        if card is None:
            return KanbanError(400, "bad_request", "card")
        return _CONDS[rule.cond](a, role, card, ctx or {})
    return None


def _allow(a: Actor | dict, action: str, card: dict | None = None, ctx: dict | None = None) -> None:
    err = authorize(a, action, card, ctx)
    if err is not None:
        raise err


def _set_state(conn, card: dict, to: str, evs: list, a: Actor, now: float, action: str = "state",
               note: str | None = None, **extra) -> None:
    frm = card["state"]
    row = _state_row(conn, to)
    if row["needs"] == "decision" and _open_count(conn, card["account"], card["id"]) == 0:
        raise KanbanError(409, "invalid_transition", "wartet needs open decision")
    if row["needs"] == "proof" and not card["proof"]:
        raise KanbanError(409, "invalid_transition", "proof required")
    card["state"] = to
    if to == "beendet" and frm != "beendet":
        card["done_at"] = now
        if "aus_entscheidung" not in card["marks"] and not extra.pop("no_done_card", False):
            extra["done_card_wanted"] = True
    _ev(evs, a, action, frm, to, now, note, **extra)


def _after_work_state(card: dict) -> str:
    return "in_arbeit" if card["picked"] else "beauftragt"


def _reopen(conn, card: dict, evs: list, a: Actor, now: float, to: str) -> None:
    old = card["proof"]
    note = f"proof {old['kind']}: {old['value']}" if old else None
    if card["closed"]:
        note = (note + "; " if note else "") + "closed " + str(card["closed"].get("number"))
    card["proof"], card["closed"], card["done_at"] = None, None, None
    _mark(card, "ohne_link", False)
    if card["done_card"]:
        card["done_card"] = None
    frm = card["state"]
    card["state"] = to
    _ev(evs, a, "reopened", frm, to, now, note, task_event="reopened")


def _apply(conn, card: dict, ev: dict, a: Actor, now: float) -> list[dict]:   # noqa: C901 (eine Tabelle)
    evs: list[dict] = []
    t = ev.get("type")
    ver = ev.get("version")
    if ver is not None and ver != card["version"]:
        raise KanbanError(409, "version_conflict", card=_render(conn, card))

    if t == "pick":
        # Rechte: RIGHTS["pick"] (authorize); picker und assignee werden immer zusammen gesetzt.
        card["picked"] = {"by_key": a.key, "by_label": a.label or a.key, "at": now,
                          "ack_via": a.via if a.via in ACK_VIA else "api"}
        card["assignee"] = a.who()
        if _mark(card, "verwaist", False):
            _ev(evs, a, "unmarked", card["state"], card["state"], now, "verwaist")
        if ev.get("eta") is not None:
            card["eta"] = _text(ev["eta"], field="eta")
        if ev.get("note"):
            card["last"] = {"text": _text(ev["note"], field="note"), "at": now, "by_key": a.key,
                            "by_label": a.label or a.key}
        if card["state"] == "beendet":
            _reopen(conn, card, evs, a, now, "in_arbeit")
        frm = card["state"]
        to = frm if frm == "wartet" else "in_arbeit"
        card["state"] = to
        _ev(evs, a, "picked", frm, to, now, eta=card["eta"] if ev.get("eta") is not None else None)

    elif t == "update":
        _need_closed_ok(card)
        if ev.get("note") is None and ev.get("eta") is None and ev.get("point") is None:
            raise KanbanError(400, "bad_request", "note")
        if ev.get("note") is not None:
            card["last"] = {"text": _text(ev["note"], field="note"), "at": now, "by_key": a.key,
                            "by_label": a.label or a.key}
        if ev.get("eta") is not None:
            card["eta"] = _text(ev["eta"], field="eta")
        if ev.get("point") is not None:
            pt = _point(card, ev["point"])
            if ev.get("point_done") is not None:
                pt["done"] = bool(ev["point_done"])
                pt["at"], pt["by"] = now, a.label or a.key
        _ev(evs, a, "updated", card["state"], card["state"], now, card["last"]["text"] if card["last"] else None,
            eta=card["eta"] if ev.get("eta") is not None else None)

    elif t == "done":
        _need_closed_ok(card)
        if not ev.get("proof"):
            raise KanbanError(400, "bad_request", "proof required")
        proof = parse_proof(ev["proof"], a.label or a.key, now)
        if ev.get("note"):
            card["last"] = {"text": _text(ev["note"], field="note"), "at": now, "by_key": a.key,
                            "by_label": a.label or a.key}
        for m in ev.get("marks") or []:
            _mark(card, m, True)
        if ev.get("point") is not None:
            pt = _point(card, ev["point"])
            pt.update(done=True, proof=proof, at=now, by=a.label or a.key)
            _ev(evs, a, "point", card["state"], card["state"], now, f"point {pt['idx']} done")
            if all(p["done"] for p in card["points"]) and card["state"] != "beendet":
                card["proof"] = proof
                _set_state(conn, card, "beendet", evs, a, now, "proof")
        else:
            card["proof"] = proof
            if card["state"] != "beendet":
                _set_state(conn, card, "beendet", evs, a, now, "proof")

    elif t == "release":
        _need_closed_ok(card)
        if not card["picked"]:
            raise KanbanError(409, "invalid_transition", "not picked")
        card["picked"] = None
        frm = card["state"]
        if frm == "in_arbeit":
            card["state"] = "beauftragt"
        _ev(evs, a, "released", frm, card["state"], now, ev.get("note") and _text(ev["note"], field="note"))

    elif t == "move":
        to = ev.get("state")
        if not isinstance(to, str):
            raise KanbanError(400, "bad_request", "state")
        _state_row(conn, to)
        card["owner_at"] = now
        frm = card["state"]
        if frm == "beendet" and to != "beendet":
            _reopen(conn, card, evs, a, now, to if to != "wartet" else _after_work_state(card))
            if to == "wartet":
                _set_state(conn, card, "wartet", evs, a, now)
        elif to == frm:
            _ev(evs, a, "state", frm, to, now, "owner")
        else:
            if to == "beendet" and not card["proof"]:
                card["proof"] = {"kind": "owner", "value": "vom Inhaber abgeschlossen", "at": now,
                                 "by": a.label or "owner"}
            _set_state(conn, card, to, evs, a, now, no_done_card=True, task_event="moved")

    elif t == "assign":
        _need_closed_ok(card)
        who = _who(ev.get("assignee"))
        before = _assignee_key(card)
        card["assignee"], card["picked"] = who, None
        card["owner_at"] = now
        _mark(card, "verwaist", False)
        frm = card["state"]
        if frm not in ("wartet", "beendet"):
            card["state"] = "beauftragt"
        _ev(evs, a, "reassigned" if before else "assigned", frm, card["state"], now,
            f"{before or '-'} -> {who['key'] if who else '-'}",
            task_event="reassigned" if before else "assigned")

    elif t == "reopen":
        if card["state"] != "beendet" and not card["closed"] and "verworfen" not in card["marks"]:
            raise KanbanError(409, "invalid_transition", "not done")
        card["owner_at"] = now
        _mark(card, "verworfen", False)
        if card["state"] == "beendet" or card["closed"]:
            _reopen(conn, card, evs, a, now, _after_work_state(card))
        else:
            _ev(evs, a, "unmarked", card["state"], card["state"], now, "verworfen", task_event="reopened")

    elif t == "discard":
        if _mark(card, "verworfen", True):
            card["owner_at"] = now
            _ev(evs, a, "marked", card["state"], card["state"], now, "verworfen", task_event="discarded")

    elif t == "merge":
        # Owner legt zusammen (Kontoseite): Titel wird Punkt der Zielkarte (erledigt, wenn diese
        # Karte schon beendet war), diese Karte verworfen. Anders als task_correct ohne Zeitfenster.
        into = ev.get("into")
        if not isinstance(into, int) or isinstance(into, bool):
            raise KanbanError(422, "invalid_value", "merge_into")
        target = _load(conn, card["account"], into)
        if target["id"] == card["id"]:
            raise KanbanError(422, "invalid_value", "merge_into")
        _allow(a, "point_add", target)
        tevs = _apply(conn, target, {"type": "point_add", "text": card["title"]}, a, now)
        if card["state"] == "beendet":
            pt = target["points"][-1]
            pt.update(done=True, proof=card["proof"], at=now, by=a.label or a.key)
        _save(conn, target, tevs, now)
        _mark(card, "verworfen", True)
        card["owner_at"] = now
        _ev(evs, a, "merged", card["state"], card["state"], now, f"merged into {target['nr']}",
            task_event="discarded")

    elif t == "title":
        card["title"] = _text(ev.get("title"), field="title")
        _ev(evs, a, "updated", card["state"], card["state"], now, "title")

    elif t in ("mark", "unmark"):
        m = ev.get("mark")
        if _mark(card, m, t == "mark"):
            extra = {"task_event": "orphaned"} if (m == "verwaist" and t == "mark") else {}
            _ev(evs, a, "marked" if t == "mark" else "unmarked", card["state"], card["state"], now, m, **extra)

    elif t == "mirror":
        # Statusboard-Spiegel: nur vorwärts, nie gegen eine neuere Owner-Aktion, nie auf closed;
        # nur der meldende Agent auf eigener Karte (RIGHTS["mirror"]: aktueller Zuständiger).
        if card["closed"] or "verworfen" in card["marks"]:
            return []
        changed = ev.get("changed_at")
        if card["owner_at"] and changed is not None and changed <= card["owner_at"]:
            return []
        to = ev.get("state")
        if to not in ("in_arbeit", "beendet") or _ord(conn, to) <= _ord(conn, card["state"]):
            return []
        text = _text(ev.get("text"), field="text")
        if to == "in_arbeit":
            if not card["picked"]:
                card["picked"] = {"by_key": a.key, "by_label": a.label or a.key, "at": now, "ack_via": "board"}
                card["assignee"] = a.who()
            card["last"] = {"text": text, "at": now, "by_key": a.key, "by_label": a.label or a.key}
            _set_state(conn, card, "in_arbeit", evs, a, now)
        else:
            proof, marks = proof_from_done_text(text, ev.get("proof"), a.label or a.key, now)
            card["proof"] = proof
            for m in marks:
                _mark(card, m, True)
            card["last"] = {"text": text, "at": now, "by_key": a.key, "by_label": a.label or a.key}
            _set_state(conn, card, "beendet", evs, a, now, "proof")

    elif t == "point_add":
        _need_closed_ok(card)
        if card["state"] == "beendet":
            raise KanbanError(409, "invalid_transition", "card done")
        text = _text(ev.get("text"), field="point")
        card["points"] = [*card["points"], {"idx": len(card["points"]), "text": text, "done": False,
                                            "at": now, "by": a.label or a.key}]
        _ev(evs, a, "point", card["state"], card["state"], now, f"point {len(card['points']) - 1} added")

    elif t == "link_decision":
        # RIGHTS["link_decision"]: Owner, System (auch Delta-Weg create_kanban, umhängen erlaubt)
        # bzw. der Zuständige mit eigener, noch keiner Karte gehörender Entscheidung; ein Agent
        # öffnet dabei nie eine beendete bzw. abgehakte Karte wieder.
        by_agent = a.ident.kind in AGENT_IDS
        did = ev.get("decision_id")
        row = conn.execute("SELECT card_id FROM kanban_decision WHERE account = ? AND decision_id = ?",
                           (card["account"], did)).fetchone()
        old_id = row["card_id"] if row is not None else None
        conn.execute("UPDATE kanban_decision SET card_id = ? WHERE account = ? AND decision_id = ?",
                     (card["id"], card["account"], did))
        if old_id is not None and old_id != card["id"]:
            _after_unlink(conn, old_id, a, now)
        frm = card["state"]
        _ev(evs, a, "decision_linked", frm, frm, now, str(ev.get("number") or ""))
        if not card["closed"] and "verworfen" not in card["marks"] and frm != "wartet" \
                and not (by_agent and frm == "beendet") \
                and _open_count(conn, card["account"], card["id"]) > 0:
            if frm == "beendet":
                _reopen(conn, card, evs, a, now, _after_work_state(card))
            _set_state(conn, card, "wartet", evs, a, now, decision_number=ev.get("number"))

    elif t == "decision_answered":
        frm = card["state"]
        num = ev.get("number")
        extra = {"task_event": "decision_answered",
                 "decision": {k: v for k, v in (("number", num), ("verdict", ev.get("verdict")),
                                                ("option", ev.get("option")), ("text", ev.get("text")))
                              if v is not None},
                 "origin": ev.get("origin")}
        _ev(evs, a, "decision_answered", frm, frm, now, f"#{num} {ev.get('verdict')}", **extra)
        if ev.get("freigabe") and ev.get("verdict") == "no" and _mark(card, "verworfen", True):
            _ev(evs, a, "marked", frm, frm, now, "verworfen", task_event="discarded")
        if card["closed"] or "verworfen" in card["marks"]:
            return evs
        if frm == "wartet" and _open_count(conn, card["account"], card["id"]) == 0:
            _set_state(conn, card, _after_work_state(card), evs, a, now)

    elif t == "decision_revoked":
        frm = card["state"]
        num = ev.get("number")
        _ev(evs, a, "decision_revoked", frm, frm, now, f"#{num}", task_event="decision_revoked",
            decision={"number": num, "verdict": decisions.REVOKED})
        if card["closed"] or "verworfen" in card["marks"]:
            return evs
        if frm != "wartet":
            if frm == "beendet":
                card["proof"], card["done_at"] = None, None
                card["done_card"] = None
            _set_state(conn, card, "wartet", evs, a, now, decision_number=num)

    elif t == "close":
        # Abhaken der Abschluss-Karte (Abschnitt 22): endgültig beendet.
        org = ev.get("origin") or origin("owner", "click")
        if card["state"] != "beendet":
            if not card["proof"]:
                card["proof"] = {"kind": "owner", "value": "abgehakt vom Inhaber", "at": now,
                                 "by": org.get("answered_by_label") or "owner"}
            _set_state(conn, card, "beendet", evs, a, now, no_done_card=True)
        closed = {"at": now, "decision_id": ev.get("decision_id"), "number": ev.get("number"), **org}
        if ev.get("reply"):
            closed["reply"] = _text(ev["reply"], cap=decisions.ANSWER_MAX, field="reply")
        card["closed"] = closed
        if card["done_card"]:
            card["done_card"] = {**card["done_card"], "state": "seen"}
        _ev(evs, a, "closed", card["state"], card["state"], now, f"#{ev.get('number')}",
            task_event="closed", reply=closed.get("reply"), origin=org)

    elif t == "correct":
        if now - card["created_at"] > UNDO_S:
            raise KanbanError(409, "invalid_transition", "too_late")
        if ev.get("assignee") is not None:
            who = _who(ev["assignee"])
            before = _assignee_key(card)
            card["assignee"], card["picked"] = who, None
            for d in _decs(conn, card["account"], card["id"]):
                if d["kanban_kind"] == "ask_assignee" and d["state"] == DEC_OPEN:
                    conn.execute("UPDATE kanban_decision SET state = ? WHERE account = ? AND decision_id = ?",
                                 (decisions.VOID, card["account"], d["decision_id"]))
                    _ev(evs, a, "updated", card["state"], card["state"], now, f"void #{d['number']}",
                        void_decision=d["decision_id"])
            frm = card["state"]
            if frm == "wartet" and _open_count(conn, card["account"], card["id"]) == 0:
                card["state"] = _after_work_state(card)
            _ev(evs, a, "reassigned" if before else "assigned", frm, card["state"], now,
                f"{before or '-'} -> {who['key'] if who else '-'}", task_event="assigned")
        if ev.get("title") is not None:
            card["title"] = _text(ev["title"], field="title")
            _ev(evs, a, "updated", card["state"], card["state"], now, "title")
        if ev.get("discard"):
            _mark(card, "verworfen", True)
            _ev(evs, a, "marked", card["state"], card["state"], now, "verworfen", task_event="discarded")
        if ev.get("merge_into") is not None:
            target = _load(conn, card["account"], ev["merge_into"])
            if target["id"] == card["id"]:
                raise KanbanError(422, "invalid_value", "merge_into")
            _allow(a, "point_add", target)
            tevs = _apply(conn, target, {"type": "point_add", "text": card["title"]}, a, now)
            _save(conn, target, tevs, now)
            _mark(card, "verworfen", True)
            _ev(evs, a, "merged", card["state"], card["state"], now, f"merged into {target['nr']}")
    else:
        raise KanbanError(400, "bad_request", "event type")
    return evs


def _point(card: dict, idx) -> dict:
    if not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx < len(card["points"]):
        raise KanbanError(422, "invalid_value", "point")
    return card["points"][idx]


def _after_unlink(conn, card_id: int, a: Actor, now: float) -> None:
    """Entscheidung wurde (von Owner bzw. System) an eine andere Karte gehängt: die alte Karte
    bleibt nie `wartet` ohne offene Entscheidung (Invariante)."""
    r = conn.execute("SELECT * FROM kanban_card WHERE id = ?", (card_id,)).fetchone()
    if r is None:
        return
    old = _load_row(r)
    if old["state"] != "wartet" or old["closed"] or "verworfen" in old["marks"]:
        return
    if _open_count(conn, old["account"], old["id"]) > 0:
        return
    evs: list[dict] = []
    _set_state(conn, old, _after_work_state(old), evs, a, now, note="decision moved")
    _save(conn, old, evs, now)


def _transition(conn, account: str, nr: int, ev: dict, a: Actor, now: float) -> tuple[dict, list[dict]]:
    t = ev.get("type")
    _, err = _identity(a)                 # Identität und eigener Agent vor jedem Lesen der Karte
    if err is not None:
        raise err
    if t not in TRANSITIONS:
        raise KanbanError(400, "bad_request", "event type")
    card = _load(conn, account, nr)
    ctx: dict = {"mark": ev.get("mark")}
    if t == "link_decision":
        ctx["decision"] = conn.execute("SELECT card_id, asked_by, asked_key FROM kanban_decision"
                                       " WHERE account = ? AND decision_id = ?",
                                       (account, str(ev.get("decision_id") or ""))).fetchone()
    _allow(a, t, card, ctx)
    evs = _apply(conn, card, ev, a, now)
    if evs:
        _save(conn, card, evs, now)
    if a.ident.kind in AGENT_IDS and ev.get("type") in ("pick", "update", "done", "release"):
        _seen(conn, account, a.key, a.label or a.key, a.who()["kind"], None, now)
    return card, evs


def transition(account: str, nr: int, event: dict, actor: Actor | dict, *,
               room: str | None = None, now: float | None = None) -> tuple[dict, list[dict]]:
    """Der EINE Zustandswechsel (kanban-konto.md 14 und 24). Prüft Berechtigung, die `needs` des
    Zielzustands und die Invariante "wartet hat offene Entscheidung", schreibt den Verlauf und
    gibt (Karte, neue Verlaufszeilen) zurück. Verlaufszeilen tragen für K2/K7 zusätzlich
    `task_event` (operator.task), `done_card_wanted` (Abschluss-Karte anlegen) bzw.
    `void_decision` (Frage auf dem Live-Board VOID setzen). Fehler: KanbanError.

    Rechte: allein authorize() mit der Tabelle RIGHTS (eine Zeile je Ereignis-Typ), aufgerufen am
    Anfang; vorher Identität (400 invalid_actor) und eigener Agent (403 not_owner_agent)."""
    a = _actor(actor)
    now = time.time() if now is None else now
    with _tx(room) as c:
        card, evs = _transition(c, account, nr, event, a, now)
        out = _render(c, card)
    if evs:
        log.info("kanban transition nr=%s type=%s actor=%s", nr, event.get("type"), a.kind)
    return out, evs


# --- Agenten, verwaist -------------------------------------------------------------------------

def orphan_s() -> float:
    """ORPHAN_S aus decisions (Env VOICEHOOK_ORPHAN_CLOSE_S), gleich boardcache.GONE_KEEP_S."""
    return decisions.orphan_close_s()


# Frist für die Markierung `verwaist` im Konto (Aufräumen 30.10.2026: mit ORPHAN_S = 30 Min waren
# 416 von 419 offenen Karten markiert, die Markierung unterschied nichts mehr). Sessions laufen über
# Nacht und Wochenende weiter, daher zwei Tage; Annahme, per Env einstellbar.
STALE_S = 48 * 3600.0


def stale_s() -> float:
    """VOICEHOOK_KANBAN_STALE_S: Sekunden ohne Lebenszeichen bis `verwaist` (Standard STALE_S)."""
    try:
        v = float(os.environ.get("VOICEHOOK_KANBAN_STALE_S") or STALE_S)
    except ValueError:
        return STALE_S
    return v if v > 0 else STALE_S


def _seen(conn, account: str, key: str, label: str, kind: str, room: str | None, at: float) -> list[int]:
    key = norm_key(key)
    if not key:
        return []
    _acct(conn, account)
    conn.execute(
        "INSERT INTO kanban_agent(account, key, label, kind, last_seen, last_room) VALUES (?,?,?,?,?,?)"
        " ON CONFLICT(account, key) DO UPDATE SET label = excluded.label, kind = excluded.kind,"
        " last_seen = MAX(last_seen, excluded.last_seen), last_room = COALESCE(excluded.last_room, last_room)",
        (account, key, label or key, kind, at, room))
    back = []
    sysa = Actor("system")
    for card in _all(conn, account):
        k = _picker(card) or _assignee_key(card)
        if k == key and "verwaist" in card["marks"]:
            _allow(sysa, "unmark", card, {"mark": "verwaist"})
            _mark(card, "verwaist", False)
            evs: list = []
            _ev(evs, sysa, "unmarked", card["state"], card["state"], at, "verwaist")
            _save(conn, card, evs, at)
            back.append(card["nr"])
    return back


def seen(account: str, key: str, label: str = "", kind: str = "agent", room: str | None = None, *,
         at: float | None = None, owner_agent: bool = False) -> list[int]:
    """Lebenszeichen eines Agenten bzw. Helfers (alive, status, activity, task-Aufruf). Hebt
    `verwaist` seiner Karten auf; gibt die Nummern zurück. Nur eigene Agenten des Konto-Inhabers
    (`owner_agent`, setzt der Server, Schnittstellen 10d): ein fremder Agent wird nie als Agent
    des Kontos gemerkt und nie Zuständigen-Kandidat."""
    if not owner_agent:
        return []
    at = time.time() if at is None else at
    with _tx() as c:
        return _seen(c, account, norm_key(decisions.label_key(key) if kind != "helper" else key), label, kind,
                     room, at)


def known_agents(account: str) -> list[dict]:
    with _ro() as c:
        return [dict(r) for r in c.execute("SELECT key, label, kind, last_seen, last_room FROM kanban_agent"
                                           " WHERE account = ? ORDER BY last_seen DESC", (account,))]


def orphan_check(account: str, *, now: float | None = None, active: list[str] | tuple = ()) -> list[dict]:
    """Kriterium verwaist (Abschnitt 15): `beauftragt` mit Zuständigem oder `in_arbeit`, nicht
    verworfen, nicht closed, Zuständiger seit stale_s() ohne Lebenszeichen und kein aktiver
    Nachfolger mit demselben label_key (`active`). Markiert und gibt die Ereignisse zurück."""
    now = time.time() if now is None else now
    limit = stale_s()
    active_keys = {decisions.label_key(k) for k in active} | set(active)
    out = []
    sysa = Actor("system")
    with _tx() as c:
        seen_at = {r["key"]: r["last_seen"] for r in c.execute(
            "SELECT key, last_seen FROM kanban_agent WHERE account = ?", (account,))}
        for card in _all(c, account):
            if "verwaist" in card["marks"] or "verworfen" in card["marks"] or card["closed"]:
                continue
            if not (card["state"] == "in_arbeit" or (card["state"] == "beauftragt" and card["assignee"])):
                continue
            k = _picker(card) or _assignee_key(card)
            if not k or k in active_keys:
                continue
            last = seen_at.get(k, card["updated_at"])
            if now - last <= limit:
                continue
            _allow(sysa, "mark", card, {"mark": "verwaist"})
            _mark(card, "verwaist", True)
            evs: list = []
            _ev(evs, sysa, "marked", card["state"], card["state"], now, "verwaist", task_event="orphaned")
            _save(c, card, evs, now)
            out.append({"nr": card["nr"], "event": "orphaned"})
    return out


def wartet_violations(account: str) -> list[dict]:
    """Invariante "wartet braucht offene Entscheidung" (Teil 4 Punkt 6): Karten in `wartet`, nicht
    verworfen, ohne offene verlinkte Entscheidung. `decision` = letzte verlinkte Frage (zum
    Nachpflegen über Board.apply in K2) oder None."""
    out = []
    with _ro() as c:
        for card in _all(c, account):
            if card["state"] != "wartet" or "verworfen" in card["marks"]:
                continue
            if _open_count(c, account, card["id"]) > 0:
                continue
            decs = [d for d in _decs(c, account, card["id"]) if d["card_type"] == "decision"]
            out.append({"nr": card["nr"], "card": _render(c, card),
                        "decision": _dec_dict(decs[-1]) if decs else None})
    return out


# --- Entscheidungen im Konto -------------------------------------------------------------------

def _dec_dict(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in ("options", "evidence", "kanban_payload"):
        d[k] = _u(d[k])
    return d


def get_decision(account: str, decision_id: str) -> dict | None:
    with _ro() as c:
        return _dec_dict(c.execute("SELECT * FROM kanban_decision WHERE account = ? AND decision_id = ?",
                                   (account, decision_id)).fetchone())


OPEN_DEC_STATES = (DEC_OPEN, "unseen")


def open_decisions(account: str) -> list[dict]:
    """Nur lesen (Delta, kanban_read.py): offene bzw. noch ungesehene Entscheidungen des Kontos, neueste
    zuerst, je {decision_id, number, room, question, state, created, asked_by, card_nr}. Abschluss-Karten zählen nicht."""
    with _ro() as c:
        rows = c.execute(
            "SELECT d.decision_id, d.number, d.room, d.question, d.state, d.created, d.asked_by, k.nr AS card_nr"
            " FROM kanban_decision d LEFT JOIN kanban_card k ON k.id = d.card_id"
            " WHERE d.account = ? AND d.state IN (?, ?) AND d.card_type != 'done'"
            " ORDER BY d.created DESC, d.decision_id", (account, *OPEN_DEC_STATES)).fetchall()
        return [dict(r) for r in rows]


def _g(item, k, default=None):
    if isinstance(item, dict):
        return item.get(k, default)
    return getattr(item, k, default)


def _upsert_decision(conn, account: str, room: str | None, item, state: str,
                     asked_key: str | None = None) -> sqlite3.Row:
    did = str(_g(item, "id") or "")
    if not did:
        raise KanbanError(400, "bad_request", "decision id")
    _acct(conn, account)
    org = _origin_of({k: _g(item, k) for k in ("answered_by", "answered_via", "answered_by_label",
                                                "answered_role", "via")}) if state != DEC_OPEN else {}
    question = _g(item, "question") or _g(item, "title") or ""
    conn.execute(
        "INSERT INTO kanban_decision(account, decision_id, room, number, card_type, question, options,"
        " recommend, summary, evidence, live, ask, asked_by, sender, context, created, state, asked_key,"
        " goal, goal_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(account, decision_id) DO UPDATE SET state = excluded.state,"
        " goal = CASE WHEN goal_by IN ('owner','delta') THEN goal ELSE COALESCE(excluded.goal, goal) END,"
        " goal_by = CASE WHEN goal_by IN ('owner','delta') THEN goal_by ELSE COALESCE(excluded.goal_by, goal_by) END,"
        " number = COALESCE(excluded.number, number), room = COALESCE(excluded.room, room),"
        " asked_key = COALESCE(asked_key, excluded.asked_key)",
        (account, did, room, _g(item, "number") or _g(item, "n"), _g(item, "card_type") or "decision",
         scrub(str(question)), _j(list(_g(item, "options") or [])), _g(item, "recommend"),
         _g(item, "summary"), _j(_g(item, "evidence")), 1 if _g(item, "live") else 0, _g(item, "ask"),
         _g(item, "agent") or _g(item, "asked_by"), _g(item, "sender"),
         scrub(str(_g(item, "context") or "")) or None, _g(item, "created") or time.time(), state,
         asked_key or None, _g(item, "goal") or None, (_g(item, "goal_by") or "agent") if _g(item, "goal") else None))
    if state != DEC_OPEN and org:
        conn.execute(
            "UPDATE kanban_decision SET verdict = ?, option = ?, answer = ?, answered_by = ?,"
            " answered_via = ?, answered_by_label = ?, answered_role = ?, decided_at = ?"
            " WHERE account = ? AND decision_id = ?",
            (_g(item, "verdict"), _g(item, "option"), _g(item, "answer") or _g(item, "text"),
             org["answered_by"], org["answered_via"], org["answered_by_label"], org.get("answered_role"),
             _g(item, "decided_at") or time.time(), account, did))
    return conn.execute("SELECT * FROM kanban_decision WHERE account = ? AND decision_id = ?",
                        (account, did)).fetchone()


_CARD_REF = re.compile(r"\b(?:karte|card)\s+(\d{1,6})\b", re.IGNORECASE)


def _ref(text: str, card: int | None) -> int | None:
    """Ausdrücklich genannte Karte (Regeln 1 und 2)."""
    if card is not None:
        return card
    m = _CARD_REF.search(text or "")
    return int(m.group(1)) if m else None


def _eligible(card: dict, who: ActorId) -> bool:
    """Spiegel-Ziel: der Meldende ist aktueller Zuständiger (Picker, falls gepickt, ist derselbe)."""
    p = _picker(card)
    return bool(who.id) and _who_ident(card["assignee"]) == who and (p is None or p == who.id)


def _match(conn, account: str, who_key: str, text: str, card: int | None = None) -> dict | None:
    """Zuordnung einer Meldung zur Karte (Abschnitt 24), erste Regel gewinnt. Jede Regel trifft
    nur Karten des meldenden Agenten (aktueller Zuständiger, Runde 3); fremde Karten nie, dann
    keine Zuordnung."""
    who = ActorId(key_kind(who_key or ""), who_key or "")
    cards = [c for c in _all(conn, account) if not c["closed"] and _eligible(c, who)]
    by_nr = {c["nr"]: c for c in cards}
    ref = _ref(text, card)
    if ref is not None:                                          # 1. card / 2. "Karte 14", "card 14"
        return by_nr.get(ref)
    mine = [c for c in cards if "verworfen" not in c["marks"]]
    best, score = None, 0.0
    for c in mine:                                               # 3. dieselbe Board-Zeile
        s = max([decisions.similarity(text, c["title"])] +
                [decisions.similarity(text, p["text"]) for p in c["points"]])
        if s >= SIMILAR and s > score:
            best, score = c, s
    if best:
        return best
    work = [c for c in mine if c["state"] == "in_arbeit" and _picker(c) == who.id]
    return work[0] if len(work) == 1 else None                   # 4. genau eine in_arbeit


def match_card(account: str, who_key: str, text: str, card: int | None = None) -> int | None:
    with _ro() as c:
        m = _match(c, account, who_key, text, card)
        return m["nr"] if m else None


def on_decision(account: str, room: str | None, item, change: str, *, who_key: str | None = None,
                owner_agent: bool = False, kanban_ask: bool = False, origin: dict | None = None,
                now: float | None = None) -> list[dict]:
    """Jede Entscheidung des Kontos (Teil 2 Punkt 4), `change` = created | decided | revoked |
    void | expired. Verknüpft mit Karten (Abschnitt 14), legt bei beantworteter Entscheidung ohne
    Karte eine Karte `aus_entscheidung` an (Abschnitt 23), schließt bei `seen` einer
    Abschluss-Karte (Abschnitt 22) und löst Kanban-Rückfragen auf (resolve_ask).

    `owner_agent` (setzt nur der Hub/Server, Schnittstellen 10d): Absender ist ein Agent des
    Konto-Inhabers bzw. der Owner-Weg. Sonst (Agent eines Gastes) wird nichts gespeichert, nichts
    verknüpft und keine Karte angelegt; Kanban-eigene Rückfragen (serverseitig: Parameter `kanban_ask`, nur der Hub setzt ihn, bzw. kanban_kind
    nach link_pending, nie sender/agent) gelten immer.
    Ein Agent verknüpft nur mit Karten, für die er zuständig ist (gepickt bzw. zugewiesen), und
    öffnet dabei nie eine beendete Karte wieder. `origin` (nur der Hub setzt ihn): Pflicht für `decided` auf Kanban-Rückfragen, sonst wird nichts aufgelöst.
    Idempotent: ein zweites `decided` derselben
    Entscheidung (auch nach resolve_pending) schreibt keine zweite Verlaufszeile."""
    if change not in ("created", "decided", "revoked", "void", "expired"):
        raise KanbanError(422, "invalid_value", "change")
    now = time.time() if now is None else now
    state = {"created": _g(item, "state") or DEC_OPEN, "decided": "decided", "revoked": DEC_OPEN,
             "void": decisions.VOID, "expired": "expired"}[change]
    if change == "created" and state not in (DEC_OPEN, "unseen"):
        state = DEC_OPEN
    if change == "decided" and _g(item, "card_type") == "done":
        state = "decided"
    sysa = Actor("system")
    evs: list[dict] = []
    with _tx() as c:
        prev = c.execute("SELECT * FROM kanban_decision WHERE account = ? AND decision_id = ?",
                         (account, str(_g(item, "id") or ""))).fetchone()
        # Kanban-Rückfrage NUR aus serverseitigem Kennzeichen (Runde 4): Parameter kanban_ask des Hubs bzw. das
        # beim link_pending gesetzte kanban_kind; op/sender/agent/asked_by sind Client-gesetzt, zählen nie.
        kanban_ask = bool(kanban_ask) or (prev is not None and bool(prev["kanban_kind"]))
        if not (owner_agent or kanban_ask):
            return []
        if change == "decided" and (kanban_ask or (prev is not None and prev["kanban_kind"] in PENDING_KINDS)):
            # Kanban-Rückfrage lösen nur Owner-Klick bzw. delta_voice/system, vom Aufrufer (Hub) als
            # Parameter übergeben; answered_by im Item allein reicht nie (P6b).
            try:
                denied = origin is None or authorize(_answer_actor(origin), "resolve_pending") is not None
            except KanbanError:
                denied = True
            if denied:
                return []
            item = {**(item if isinstance(item, dict) else vars(item)), "answered_by": origin.get("answered_by"),
                    "answered_via": origin.get("answered_via"), "answered_by_label": origin.get("answered_by_label", ""),
                    "answered_role": origin.get("answered_role")}
        elif change == "decided" and origin:   # Herkunft vom Hub (Klick nur mit Owner-Prüfung), nicht aus via abgeleitet
            item = {**(item if isinstance(item, dict) else vars(item)), "answered_by": origin.get("answered_by"),
                    "answered_via": origin.get("answered_via"), "answered_by_label": origin.get("answered_by_label", ""),
                    "answered_role": origin.get("answered_role")}
        key = norm_key(who_key or decisions.label_key(_g(item, "agent")))
        if change == "created" and not kanban_ask and not key:
            raise KanbanError(400, "invalid_actor", "sender")       # fail-closed, nie als system
        if change == "decided" and prev is not None and prev["state"] == "decided":
            return []                                   # schon verarbeitet (idempotent)
        row = _upsert_decision(c, account, room, item, state,
                               asked_key=(KANBAN_MARK if kanban_ask else key) if change == "created" else None)
        card_type = row["card_type"]
        if change == "created":
            if kanban_ask:
                return []
            ref = _g(item, "card")
            target = None
            agent_a = Actor(key_kind(key), key, _g(item, "agent") or key, "api", True)
            if card_type == "done":
                target = _match(c, account, key, row["question"] or "", ref)
                if target and authorize(agent_a, "link_decision", target, {"decision": row}) is None:
                    target["done_card"] = {"decision_id": row["decision_id"], "number": row["number"],
                                           "state": "unseen"}
                    c.execute("UPDATE kanban_decision SET card_id = ? WHERE account = ? AND decision_id = ?",
                              (target["id"], account, row["decision_id"]))
                    e: list = []
                    _ev(e, sysa, "done_card", target["state"], target["state"], now, f"#{row['number']}")
                    _save(c, target, e, now)
                    evs += e
                return evs
            if ref is not None:
                target = next((x for x in _all(c, account) if x["nr"] == ref and _holds(x, agent_a)), None)
            else:
                best = 0.0
                for x in _all(c, account):
                    if x["closed"] or "verworfen" in x["marks"] or x["state"] == "beendet":
                        continue
                    if not _holds(x, agent_a):
                        continue
                    s = max([decisions.similarity(row["question"], x["title"])] +
                            [decisions.similarity(row["question"], p["text"]) for p in x["points"]])
                    if s >= TOPIC_SIMILAR and s > best:
                        target, best = x, s
            if target is not None:
                _, e = _transition(c, account, target["nr"], {"type": "link_decision",
                                                              "decision_id": row["decision_id"],
                                                              "number": row["number"]}, agent_a, now)
                evs += e
            return evs

        linked = None
        if row["card_id"] is not None:
            r = c.execute("SELECT nr FROM kanban_card WHERE id = ?", (row["card_id"],)).fetchone()
            linked = r["nr"] if r else None
        org = _origin_of({k: row[k] for k in ("answered_by", "answered_via", "answered_by_label",
                                              "answered_role")}) if row["answered_by"] else None
        if change == "decided":
            if card_type == "done":
                if linked is not None and _g(item, "verdict") == "seen":
                    _, e = _transition(c, account, linked, {
                        "type": "close", "decision_id": row["decision_id"], "number": row["number"],
                        "origin": org, "reply": _g(item, "text") or _g(item, "answer")}, sysa, now)
                    evs += e
                return evs
            if row["kanban_kind"] in PENDING_KINDS:
                res = _resolve(c, account, row, _g(item, "verdict"), _g(item, "option"), now, org)
                evs += res.pop("_events", [])
                if res["result"] == "already_resolved" or row["kanban_kind"] not in ("ask_assignee", "freigabe"):
                    linked = None                       # schon über resolve_pending beantwortet
            if linked is not None:
                _, e = _transition(c, account, linked, {
                    "type": "decision_answered", "decision_id": row["decision_id"], "number": row["number"],
                    "verdict": row["verdict"], "option": row["option"], "text": row["answer"],
                    "origin": org, "freigabe": row["kanban_kind"] == "freigabe"}, sysa, now)
                evs += e
            elif not row["kanban_kind"] and not kanban_ask:
                exists = c.execute("SELECT 1 FROM kanban_event e JOIN kanban_card k ON k.id = e.card_id"
                                   " WHERE k.account = ? AND e.action = 'created' AND e.note = ?",
                                   (account, "decision " + row["decision_id"])).fetchone()
                if not exists:
                    evs += _card_from_decision(c, account, row, org, now)
            return evs
        if change == "revoked" and linked is not None:
            _, e = _transition(c, account, linked, {"type": "decision_revoked", "decision_id": row["decision_id"],
                                                    "number": row["number"]}, sysa, now)
            evs += e
    return evs


def _answer_text(row: sqlite3.Row) -> str:
    opts = _u(row["options"]) or []
    v = row["verdict"]
    if v == "option" and row["option"] is not None and 0 <= row["option"] < len(opts):
        return opts[row["option"]]
    if v == "other" and row["answer"]:
        return row["answer"]
    return {"yes": "Ja", "no": "Nein"}.get(v or "", v or "")


def _card_from_decision(conn, account: str, row: sqlite3.Row, org: dict | None, now: float) -> list[dict]:
    """Abschnitt 23: beantwortete Entscheidung ohne Karte -> Karte `beendet`, `aus_entscheidung`."""
    q = (row["question"] or "").rstrip(" ?")
    title = f"{q}, entschieden: {_answer_text(row)}."
    if len(title) > TEXT_MAX:
        title = f"Entscheidung {row['number']}, entschieden: {_answer_text(row)}."
    asker = row["asked_by"]
    who = {"key": decisions.label_key(asker), "label": asker, "kind": "agent"} if asker else None
    proof = {"kind": "decision", "value": f"#{row['number']} {row['verdict']}", "at": now, "by": "owner"}
    sysa = Actor("system")
    _allow(sysa, "create")
    conn.goal = (row["goal"], row["goal_by"]) if row["goal"] else None   # Karte erbt das Ziel der Frage
    card = _new_card(conn, account, title, sysa, now, assignee=who, state="beendet",
                     marks=("aus_entscheidung",), origin_=org, proof=proof,
                     note="decision " + row["decision_id"])
    conn.goal = None
    conn.execute("UPDATE kanban_decision SET card_id = ? WHERE account = ? AND decision_id = ?",
                 (card["id"], account, row["decision_id"]))
    return [{"nr": card["nr"], "action": "created", "to_state": "beendet"}]


# --- Rückfragen (Decision Board) und kanban_pending --------------------------------------------
# Der Speicher hat keinen Zugriff aufs Entscheidungsboard (kanban-schnittstellen.md 10.4): `_ask`
# legt nur den Eintrag in kanban_pending an und gibt {pending_id, ask: {question, options,
# context}} zurück. Der Aufrufer (Worker) legt die Frage über decisions.Hub.create_kanban an
# (Absender "Kanban") und ruft link_pending; die Antwort kommt über decide_answer ->
# resolve_pending. Auch ask_assignee und freigabe (Karte existiert schon) laufen über
# kanban_pending, damit link_pending für alle Rückfragen gleich ist.

PENDING_KINDS = ("ask_merge", "ask_reopen", "ask_duplicate", "ask_assignee", "freigabe",
                 "goal_set", "goal_close")   # Leitsterne (goals.propose): Wirkung nur per Inhaber-Klick
_ON_BOARD = " Steht als Nummer {num} auf dem Board."


def _ask(conn, account: str, room: str | None, question: str, options: list[str], kind: str,
         payload: dict, now: float, context: str = "", sentence: str = "") -> dict:
    pid = "p" + secrets.token_hex(6)
    p = {**payload, "question": question, "options": list(options), "context": context,
         "sentence": sentence}
    conn.execute("INSERT INTO kanban_pending(id, account, kind, payload, decision_id, created_at, room)"
                 " VALUES (?,?,?,?,'',?,?)", (pid, account, kind, _j(p), now, room))
    return {"pending_id": pid, "ask": {"question": question, "options": list(options), "context": context}}


def pending(account: str, *, open_only: bool = False) -> list[dict]:
    with _ro() as c:
        rows = c.execute("SELECT * FROM kanban_pending WHERE account = ? ORDER BY created_at, id", (account,))
        out = [{**dict(r), "payload": _u(r["payload"])} for r in rows]
    return [p for p in out if not (open_only and p["resolved_at"])]


def link_pending(account: str, pending_id: str, decision_id: str, *, number: int | None = None,
                 room: str | None = None, now: float | None = None) -> dict:
    """Die vom Aufrufer angelegte Frage mit dem kanban_pending-Eintrag verknüpfen. Legt die Frage
    als kanban_decision an (asked_by "Kanban"); bei ask_assignee und freigabe wird sie an die
    Karte gehängt (erst jetzt `wartet`, Invariante). -> {ok, pending_id, decision_id, number,
    sentence, nr?}; `sentence` nennt die Nummer, Delta sagt ihn statt des propose-Satzes."""
    now = time.time() if now is None else now
    did = str(decision_id or "")
    if not did:
        raise KanbanError(400, "bad_request", "decision_id")
    _allow(Actor("system"), "link_pending")             # Hub-Pfad, über die zentrale Prüfstelle (Runde 4)
    with _tx(room) as c:
        p = c.execute("SELECT * FROM kanban_pending WHERE account = ? AND id = ?",
                      (account, pending_id)).fetchone()
        if p is None:
            raise KanbanError(404, "unknown_card", "pending")
        if p["decision_id"] and p["decision_id"] != did:
            raise KanbanError(409, "invalid_transition", "pending linked")
        payload = _u(p["payload"]) or {}
        nr = payload.get("nr") if p["kind"] in ("ask_assignee", "freigabe") else None
        card = _load(c, account, nr) if nr is not None else None
        link_card = card is not None and payload.get("mode") != "assign"
        ex = c.execute("SELECT card_id, kanban_kind, asked_key FROM kanban_decision WHERE account = ? AND"
                       " decision_id = ?", (account, did)).fetchone()
        if ex is not None:
            # Nur eine Kanban-Entscheidung darf verknüpft werden: vom Hub mit kanban_ask angelegt
            # (asked_key = KANBAN_MARK) bzw. schon für genau dieses pending verknüpft. Jede andere
            # bestehende Entscheidung bleibt unangetastet (409).
            fresh = not ex["kanban_kind"] and ex["asked_key"] == KANBAN_MARK
            if not (fresh or (ex["kanban_kind"] and p["decision_id"] == did)):
                raise KanbanError(409, "invalid_transition", "not a kanban decision")
        c.execute(
            "INSERT INTO kanban_decision(account, decision_id, room, number, card_type, question, options,"
            " asked_by, context, created, state, card_id, kanban_kind, kanban_payload, asked_key)"
            " VALUES (?,?,?,?,'decision',?,?,?,?,?,'open',NULL,?,?,?)"
            " ON CONFLICT(account, decision_id) DO UPDATE SET asked_by = excluded.asked_by,"
            " kanban_kind = excluded.kanban_kind, kanban_payload = excluded.kanban_payload,"
            " number = COALESCE(excluded.number, number), room = COALESCE(excluded.room, room)",
            (account, did, room or p["room"], number, payload.get("question") or "",
             _j(payload.get("options") or []), KANBAN_SENDER, payload.get("context") or None, now,
             p["kind"], p["payload"], KANBAN_MARK))
        c.execute("UPDATE kanban_pending SET decision_id = ? WHERE id = ?", (did, pending_id))
        if link_card and (ex is None or ex["card_id"] != card["id"]):
            # Umhängen über die link_decision-Transition: setzt card_id, lässt die alte Karte per
            # _after_unlink `wartet` verlassen und setzt die neue auf `wartet`.
            _transition(c, account, nr, {"type": "link_decision", "decision_id": did, "number": number},
                        Actor("system"), now)
    tpl = payload.get("sentence") or ""
    out = {"ok": True, "pending_id": pending_id, "decision_id": did, "number": number,
           "sentence": tpl.replace("{num}", str(number)) if number is not None
           else tpl.replace(_ON_BOARD, " Steht auf dem Board.")}
    if nr is not None:
        out["nr"] = nr
    log.info("kanban pending linked kind=%s", p["kind"])
    return out


def _pick_option(verdict, option) -> int | None:
    if verdict == "option" and isinstance(option, int):
        return option
    if verdict == "yes":
        return 0
    return None


def _answer_actor(org: dict | None) -> Actor:
    """Wer eine Kanban-Rückfrage beantwortet hat (Herkunft). Fail-closed: ohne Herkunft bzw. mit
    unbekannter Art 400 invalid_actor, nie owner und nie system."""
    org = org or {}
    kind = org.get("answered_by")
    label = str(org.get("answered_by_label") or "")
    via = str(org.get("answered_via") or "click")
    if kind == "owner":
        return Actor("owner", "owner", label or "Inhaber", via)
    if kind == "delta_voice":
        return Actor("delta_voice", "delta", label, via)
    if kind == "system":
        return Actor("system", "", label, via)
    if kind in ACTOR_KINDS:
        return Actor(kind, decisions.label_key(label) or kind, label, via)
    raise KanbanError(400, "invalid_actor", "origin")


def _as_owner(who: Actor) -> Actor:
    """Nur Inhabers Klick (origin owner) wirkt bei Owner-Schritten (zuweisen, wieder öffnen, verwerfen)
    als Owner. delta_voice bekommt KEINE Owner-Rechte (10f, Runde 4), System bzw. andere bleiben, wer
    sie sind."""
    if who.kind == "owner":
        return Actor("owner", "owner", who.label or "Inhaber", who.via)
    return who


def _resolve(conn, account: str, row: sqlite3.Row, verdict, option, now: float,
             org: dict | None = None) -> dict:
    p = conn.execute("SELECT * FROM kanban_pending WHERE account = ? AND decision_id = ?",
                     (account, row["decision_id"])).fetchone()
    if p is not None and p["resolved_at"]:
        return {"result": "already_resolved", "_events": []}
    kind = row["kanban_kind"]
    payload = _u(row["kanban_payload"]) or {}
    opt = _pick_option(verdict, option)
    who = _answer_actor(org)
    _allow(who, "resolve_pending")
    own = _as_owner(who)
    evs: list[dict] = []
    res: dict = {"result": "discarded"}

    def create():
        _allow(who, "create")
        card = _new_card(conn, account, payload["title"], who, now,
                         assignee=payload.get("assignee"), source=payload.get("source"),
                         origin_=payload.get("origin"))
        return {"result": "created", "nr": card["nr"]}

    if kind in ("goal_set", "goal_close"):
        from . import goals  # noqa: PLC0415  (goals importiert diesen Speicher)

        res = goals.resolve_goal(conn, account, kind, payload, opt, who, now)
    elif kind == "ask_assignee":
        cands = payload.get("candidates") or []
        nr = payload.get("nr")
        if opt is not None and 0 <= opt < len(cands):
            # Zuweisung immer über die assign-Transition (setzt picked zurück), nie nur assignee
            _, e = _transition(conn, account, nr, {"type": "assign", "assignee": cands[opt]}, own, now)
            evs += e
            res = {"result": "assigned", "nr": nr}
        else:
            res = {"result": "unchanged", "nr": nr}
    elif kind == "freigabe":
        res = {"result": "approved" if opt == 0 else "discarded", "nr": payload.get("nr")}
    elif kind == "ask_merge":
        if opt == 0:
            res = create()
        elif opt == 1:
            _, e = _transition(conn, account, payload["target"], {"type": "point_add", "text": payload["title"]},
                               who, now)
            evs += e
            res = {"result": "point_added", "nr": payload["target"]}
    elif kind == "ask_reopen":
        if opt == 0:
            _, e = _transition(conn, account, payload["target"], {"type": "reopen"}, own, now)
            evs += e
            _, e = _transition(conn, account, payload["target"], {"type": "point_add", "text": payload["title"]},
                               who, now)
            evs += e
            res = {"result": "reopened", "nr": payload["target"]}
        elif opt == 1:
            res = create()
    elif kind == "ask_duplicate":
        if "pair" in payload:
            a_nr, b_nr = payload["pair"]
            if opt in (0, 1):
                keep, drop = (a_nr, b_nr) if opt == 0 else (b_nr, a_nr)
                card = _load(conn, account, drop)
                _allow(own, "discard", card)
                e = []
                _mark(card, "verworfen", True)
                _ev(e, who, "merged", card["state"], card["state"], now, f"duplicate of {keep}",
                    task_event="discarded")
                _save(conn, card, e, now)
                evs += e
                res = {"result": "merged", "nr": keep}
            elif opt == 2:
                conn.execute("INSERT OR IGNORE INTO kanban_dup_ok(account, a, b) VALUES (?,?,?)",
                             (account, min(a_nr, b_nr), max(a_nr, b_nr)))
                res = {"result": "kept_both"}
        elif opt == 0:
            res = {"result": "duplicate", "nr": payload["target"]}
        elif opt == 1:
            res = create()
    conn.execute("UPDATE kanban_pending SET resolved_at = ?, resolution = ? WHERE account = ? AND decision_id = ?",
                 (now, res["result"], account, row["decision_id"]))
    o = org or {}
    conn.execute("UPDATE kanban_decision SET state = CASE WHEN state = 'open' THEN 'decided' ELSE state END,"
                 " verdict = COALESCE(verdict, ?), option = COALESCE(option, ?),"
                 " answered_by = COALESCE(answered_by, ?), answered_via = COALESCE(answered_via, ?),"
                 " answered_by_label = COALESCE(answered_by_label, ?), decided_at = COALESCE(decided_at, ?)"
                 " WHERE account = ? AND decision_id = ?",
                 (verdict, option, o.get("answered_by"), o.get("answered_via"), o.get("answered_by_label"),
                  now, account, row["decision_id"]))
    log.info("kanban resolve kind=%s result=%s", kind, res["result"])
    res["_events"] = evs
    return res


def resolve_pending(account: str, decision_id: str, verdict: str, option: int | None = None,
                    origin: dict | None = None, *, now: float | None = None) -> dict:
    """Antwort auf eine Kanban-Rückfrage (kanban-schnittstellen.md 10.4) über decide_answer:
    legt an, hängt an, öffnet wieder, verwirft, weist zu bzw. merkt sich "beide behalten".
    Höchstens einmal (zweiter Aufruf: already_resolved). -> {result, nr?, events}.
    `origin` ist Pflicht (fail-closed, Runde 3): ohne Herkunft 400 invalid_actor; erlaubt sind
    owner, delta_voice und system (RIGHTS["resolve_pending"]), sonst 403 owner_only."""
    now = time.time() if now is None else now
    _allow(_answer_actor(origin), "resolve_pending")
    with _tx() as c:
        row = c.execute("SELECT * FROM kanban_decision WHERE account = ? AND decision_id = ?",
                        (account, decision_id)).fetchone()
        if row is None or not row["kanban_kind"]:
            raise KanbanError(404, "unknown_card", "decision")
        res = _resolve(c, account, row, verdict, option, now, origin)
        evs = res.pop("_events")
        if res["result"] != "already_resolved" and row["kanban_kind"] in ("ask_assignee", "freigabe") \
                and row["card_id"] is not None:
            nr = c.execute("SELECT nr FROM kanban_card WHERE id = ?", (row["card_id"],)).fetchone()
            if nr is not None:
                _, e = _transition(c, account, nr["nr"], {
                    "type": "decision_answered", "decision_id": decision_id, "number": row["number"],
                    "verdict": verdict, "option": option, "origin": origin,
                    "freigabe": row["kanban_kind"] == "freigabe"}, Actor("system"), now)
                evs += e
        res["events"] = evs
        return res


def resolve_ask(account: str, decision_id: str, verdict: str, option: int | None = None, *,
                now: float | None = None) -> dict:
    """Name aus kanban-konto.md 29; gleich resolve_pending mit Herkunft owner/click."""
    return resolve_pending(account, decision_id, verdict, option, origin("owner", "click", "Inhaber"), now=now)


# --- Dedup und Spiegel -------------------------------------------------------------------------

def _best(cards: list[dict], text: str) -> tuple[dict | None, float]:
    best, score = None, 0.0
    for x in cards:
        s = max([decisions.similarity(text, x["title"])] +
                [decisions.similarity(text, p["text"]) for p in x["points"]])
        if s > score:
            best, score = x, s
    return best, score


def _dedup_pool(conn, account: str) -> list[dict]:
    """Alle nicht verworfenen Karten des Kontos, ohne Zeitfenster und ohne Höchstzahl; closed
    zählt nicht (abgehakte Karten bekommen immer eine neue Karte)."""
    return [x for x in _all(conn, account) if "verworfen" not in x["marks"] and not x["closed"]]


# Board-Zeilen, die keine Aufgabe sind (Aufräumen 30.10.2026: 200 von 459 Karten): Systemmeldungen,
# die Helfer in ihr Statusboard übernehmen, und Statusschnappschüsse des Session Watchers. Feste
# Liste im Code (Zeilenanfang, ohne Groß/Klein), kein Modellurteil; die Zeile bleibt Board-Text,
# der Agent gilt trotzdem als lebendig.
NOTICE_PREFIXES = (
    "call gewechselt", "neuer call", "wichtig: alter call", "router: call", "call ist beendet",
    "this session is being continued", "<cross-session-message", "<pasted_content",
    "frischer zugang", "neuer helfer-zugang", "frischer voicehook-helfer-zugang", "voicehook-helfer-zugang",
    "helfer-zugang", "board-relay für call", "inhaber hat dich fürs statusboard abonniert",
    "die sitzung arbeitet gerade", "arbeitet gerade am thema", "inaktiv seit ", "keine meldung seit ",
)
_NOTICE_RE = re.compile(r"^die sitzung\b.{0,80}\barbeitet gerade\b")


def is_notice(text: str) -> bool:
    t = " ".join(str(text or "").split()).casefold()
    return t.startswith(NOTICE_PREFIXES) or bool(_NOTICE_RE.match(t))


# Zeilen ohne Inhalt (Fehlerbild: ein Stop-Hook setzt Status mit leerer bzw. nicht gesetzter Variable,
# das Board enthält dann "null", "None", "{}", "''", "..." und dergleichen): kein Buchstabe oder keine
# Ziffer, oder ein Platzhalterwort. Fester Code, kein Modellurteil.
BLANK_WORDS = frozenset({"null", "none", "nil", "undefined", "nan", "n/a"})


# Bruchstücke von Status-Argumenten (09.11.: 11 Karten "--context", "--faq", "Frage::Antwort", weil ein
# Helfer die CLI-Flags an vh-helper hängte, das jedes Argument als offenen Punkt schickt): eine Zeile,
# die mit "--" beginnt, oder nur ein FAQ-Paar "Frage?::Antwort" bzw. der Platzhalter "Frage::Antwort".
# "C++ std::vector" o. ä. bleibt eine Karte: das FAQ-Paar braucht ein "?" direkt vor "::".
_FAQ_PAIR = re.compile(r"^[^:]{1,300}\?\s*::\s*\S")
_FAQ_PLACEHOLDER = frozenset({"frage::antwort", "question::answer"})


def is_arg_fragment(text: str) -> bool:
    t = " ".join(str(text or "").split())
    return t.startswith("--") or t.casefold() in _FAQ_PLACEHOLDER or bool(_FAQ_PAIR.match(t))


def is_blank(text: str) -> bool:
    return skip_reason(text) is not None


# Gründe, aus denen eine Board-Zeile keine Karte wird (Produktentscheidung 10.11.: nichts still verwerfen, alles
# Aussortierte sichtbar mit Grund). Der Grund steht im Ergebnis von mirror/append_activity (`reason`)
# und im Log von kanban_live (nur Grund, Abschnitt und Anzahl, nie der Text).
SKIP_EMPTY = "leer"                 # kein Buchstabe, keine Ziffer
SKIP_PLACEHOLDER = "platzhalter"    # "null", "None", "undefined" ...
SKIP_ARG = "argument"               # "--context", "Frage::Antwort" ...
SKIP_NOTICE = "systemmeldung"       # NOTICE_PREFIXES, Statusschnappschuss


def skip_reason(text: str) -> str | None:
    """Grund, aus dem die Zeile inhaltslos ist (SKIP_EMPTY | SKIP_PLACEHOLDER | SKIP_ARG), sonst None."""
    t = " ".join(str(text or "").split()).casefold()
    if not any(ch.isalnum() for ch in t):
        return SKIP_EMPTY
    if t in BLANK_WORDS:
        return SKIP_PLACEHOLDER
    if is_arg_fragment(text):
        return SKIP_ARG
    return None


def mirror(account: str, who: Actor | dict, section: str, text: str, *, proof=None, card: int | None = None,
           changed_at: float | None = None, now: float | None = None, goal: int | None = None,
           goal_by: str = "agent") -> dict:
    """Wie _mirror_card; `goal` (Nr eines Ziels, vom Aufrufer aufgelöst) bekommt eine neue Karte gleich
    mit, eine schon bestehende nach den Vorrangregeln (goals.tag_card: Mensch/Delta > Agent > geerbt)."""
    r = _mirror_card(account, who, section, text, proof=proof, card=card, changed_at=changed_at, now=now,
                     goal=(goal, goal_by) if goal else None)
    if goal and r.get("nr") and r.get("result") != "created":
        from . import goals  # noqa: PLC0415

        goals.tag_card(account, r["nr"], goal, goal_by, actor=who, now=now)
    return r


def _mirror_card(account: str, who: Actor | dict, section: str, text: str, *, proof=None, card: int | None = None,
                 changed_at: float | None = None, now: float | None = None, goal: tuple | None = None) -> dict:
    """Eine Zeile des Statusboards eines Agenten bzw. Helfers (open | doing | done) in das Konto
    spiegeln (K2 ruft das je normalisierter Zeile). Idempotent: dieselbe Zeile ändert nichts.
    -> {result: created|same|point_added|moved|done|ask_duplicate|unassigned|notice|blank, nr?, ask?, reason?}
    `blank`: die Zeile hat keinen Inhalt (skip_reason), es entsteht und ändert sich keine Karte.
    `notice`: open- bzw. doing-Zeile ist eine Systemmeldung oder ein Statusschnappschuss
    (is_notice), es entsteht und ändert sich keine Karte. Beide tragen `reason` (SKIP_*).

    Wirkt nur auf Karten des meldenden Agenten (selbst gepickt, bzw. ihm zugewiesen und ungepickt:
    dann pickt er sie zuerst wie `task pick`); nennt die Meldung eine fremde Karte, gibt es keine
    Zuordnung (`unassigned`, kein Fehler, die Meldung bleibt nur Board-Text). Agenten fremder
    Teilnehmer: 403 not_owner_agent, nichts wird gespiegelt (Schnittstellen 10d)."""
    a = _actor(who)
    _allow(a, "mirror_create")
    now = time.time() if now is None else now
    if section not in ("open", "doing", "done"):
        raise KanbanError(422, "invalid_value", "section")
    text = _text(text, field="text")
    with _tx() as c:
        c.goal = goal
        _seen(c, account, a.key, a.label, a.who()["kind"], None, now)
        why = skip_reason(text)
        if why:
            return {"result": "blank", "reason": why}
        if section != "done" and is_notice(text):
            return {"result": "notice", "reason": SKIP_NOTICE}
        if section == "open":
            if card is not None:      # nennt die Zeile ihre Karte, ist die Zuordnung eindeutig
                ref = _match(c, account, a.key, text, card)
                return {"result": "same", "nr": ref["nr"]} if ref else {"result": "unassigned"}
            return _mirror_open(c, account, a, text, changed_at, now)
        if section == "done" and _ref(text, card) is None:
            # Dieselbe done-Zeile wirkt nur einmal (Call 06.11.: der Beleg blieb im Board stehen, jeder Status
            # beendete über Regel 4 die gerade neue doing-Karte, Delta las hochzählende Nummern vor).
            nk = _nk(text)
            for x in _all(c, account):
                if x["state"] == "beendet" and _holds(x, a) and _nk((x.get("last") or {}).get("text")) == nk:
                    return {"result": "same", "nr": x["nr"]}
        target = _match(c, account, a.key, text, card)
        if target is None:
            if _ref(text, card) is not None:
                return {"result": "unassigned"}
            if section == "doing":
                new = _new_card(c, account, text, a, now, assignee=a.who(), origin_=origin("agent", "api", a.label))
                _, evs = _transition(c, account, new["nr"], {"type": "mirror", "state": "in_arbeit", "text": text,
                                                             "changed_at": changed_at}, a, now)
                return {"result": "created", "nr": new["nr"]}
            return {"result": "unassigned"}
        if target["closed"] or "verworfen" in target["marks"]:
            return {"result": "same", "nr": target["nr"]}
        if target["owner_at"] and changed_at is not None and changed_at <= target["owner_at"]:
            return {"result": "same", "nr": target["nr"]}
        picked: list = []
        if _picker(target) is None and target["state"] != "beendet":
            # ihm zugewiesen und ungepickt: erst pick wie task pick (Ack über das Board)
            _, picked = _transition(c, account, target["nr"], {"type": "pick"},
                                    Actor(a.kind, a.key, a.label, "board", a.owner_agent), now)
            target = _load(c, account, target["nr"])
        if section == "doing":
            _, evs = _transition(c, account, target["nr"], {"type": "mirror", "state": "in_arbeit", "text": text,
                                                            "changed_at": changed_at}, a, now)
            return {"result": "moved" if (evs or picked) else "same", "nr": target["nr"]}
        # done: Punkt erledigt bzw. Karte beendet
        _allow(a, "mirror", target)
        pts = [p for p in target["points"] if not p["done"] and decisions.similarity(text, p["text"]) >= SIMILAR]
        if pts and target["state"] != "beendet":
            p_proof, marks = proof_from_done_text(text, proof, a.label or a.key, now)
            pt = target["points"][pts[0]["idx"]]
            pt.update(done=True, proof=p_proof, at=now, by=a.label or a.key)
            evs: list = []
            _ev(evs, a, "point", target["state"], target["state"], now, f"point {pt['idx']} done")
            if all(p["done"] for p in target["points"]):
                target["proof"] = p_proof
                for m in marks:
                    _mark(target, m, True)
                _set_state(c, target, "beendet", evs, a, now, "proof")
            _save(c, target, evs, now)
            return {"result": "done", "nr": target["nr"],
                    "done_card_wanted": any(e.get("done_card_wanted") for e in evs)}
        _, evs = _transition(c, account, target["nr"], {"type": "mirror", "state": "beendet", "text": text,
                                                        "proof": proof, "changed_at": changed_at}, a, now)
        out = {"result": "done" if evs else "same", "nr": target["nr"]}
        if any(e.get("done_card_wanted") for e in evs):
            out["done_card_wanted"] = True
        return out


# --- Wächter/Helfer: Karte mit Wortlaut, Unterpunkt, Entscheidung verknüpfen ----------------

def _nk(v: object) -> str:
    """Vergleichsform eines Satzes: Leerraum zusammengefasst, klein."""
    return " ".join(str(v or "").split()).casefold()


def _order_wording(v: object) -> str:
    """Inhabers Wortlaut für eine Order: Pflicht, nie gekürzt (zu lang = 422), gescrubbt."""
    if not isinstance(v, str) or not v.strip():
        raise KanbanError(400, "bad_request", "wording")
    w = v.strip()
    if len(w) > WORDING_MAX:
        raise KanbanError(422, "invalid_value", "wording")
    w = scrub(w)
    if len(w) > WORDING_MAX:
        raise KanbanError(422, "invalid_value", "wording")
    return w


def _orders(card: dict) -> list[dict]:
    return list((card.get("source") or {}).get("orders") or [])


def _add_order(card: dict, wording: str, a: Actor, now: float) -> dict | None:
    """Order (Inhabers Auftrag) an die Karte hängen; gleicher Wortlaut = nichts Neues."""
    src = dict(card.get("source") or {})
    orders = _orders(card)
    if any(_nk(o.get("wording")) == _nk(wording) for o in orders):
        return None
    o = {"id": "a-" + secrets.token_hex(4), "wording": wording, "at": now, "source": a.via or "relay"}
    src.setdefault("wording", wording)
    src.setdefault("at", now)
    src["speaker"] = "owner"
    src["orders"] = [*orders, o]
    card["source"] = src
    return o


def _open_card(card: dict) -> bool:
    return card["state"] != "beendet" and not card["closed"] and "verworfen" not in card["marks"]


def relay_list(account: str, actor: Actor | dict) -> list[dict]:
    """Sicht des Wächters (eigener Agent des Inhabers) für scope=all über Relay: alle Karten des Kontos
    außer verworfenen, damit er neu oder Unterpunkt entscheiden und Drift prüfen kann."""
    a = _actor(actor)
    _allow(a, "relay_list")
    with _ro() as c:
        return [_render(c, x) for x in _all(c, account) if "verworfen" not in x["marks"]]


def relay_create(account: str, actor: Actor | dict, title: str, wording: str, *, assignee_label: str | None = None,
                 state: str = "beauftragt", now: float | None = None) -> dict:
    """Karte mit Inhabers Wortlaut anlegen (Wächter/Helfer). Idempotent: derselbe Wortlaut (normalisiert)
    an einer offenen Karte des Kontos -> {result: same, card}. -> {result: created|same, card}."""
    a = _actor(actor)
    _allow(a, "relay_create")
    if state not in ("beauftragt", "in_arbeit"):
        raise KanbanError(422, "invalid_value", "state")
    w = _order_wording(wording)
    t = _text(title, field="title")
    who = None
    if assignee_label is not None:
        lbl = _text(assignee_label, 120, field="assignee")
        who = {"key": decisions.label_key(lbl), "label": lbl, "kind": "agent"}
        if not who["key"]:
            raise KanbanError(422, "invalid_value", "assignee")
    if state == "in_arbeit" and who is None:
        raise KanbanError(422, "invalid_value", "assignee")
    now = time.time() if now is None else now
    with _tx() as c:
        for card in _all(c, account):
            if _open_card(card) and (_nk(w) in {_nk(o.get("wording")) for o in _orders(card)}
                                     or _nk(w) == _nk((card.get("source") or {}).get("wording"))):
                return {"result": "same", "card": _render(c, card)}
        card = _new_card(c, account, t, a, now, assignee=who, source={"at": now, "wording": w},
                         origin_=origin("agent", "api", a.label))
        _add_order(card, w, a, now)
        if state == "in_arbeit":
            card["state"] = "in_arbeit"
            card["picked"] = {"by_key": who["key"], "by_label": who["label"], "at": now, "ack_via": "relay"}
        evs: list = []
        _ev(evs, a, "order", card["state"], card["state"], now, "order added")
        _save(c, card, evs, now)
        return {"result": "created", "card": _render(c, card)}


def relay_point(account: str, actor: Actor | dict, nr: int, text: str, wording: str | None = None, *,
                now: float | None = None) -> dict:
    """Unterpunkt an eine offene Karte (Wächter/Helfer). Idempotent auf gleichen Punkttext.
    -> {result: point_added|same, card, evs}"""
    a = _actor(actor)
    _allow(a, "relay_point")
    pt = _text(text, field="point")
    w = _order_wording(wording) if wording is not None and str(wording).strip() else None
    now = time.time() if now is None else now
    with _tx() as c:
        card = _load(c, account, nr)
        if not _open_card(card):
            raise KanbanError(409, "invalid_transition", "card not open")
        evs: list = []
        same = any(_nk(p["text"]) == _nk(pt) for p in card["points"])
        if not same:
            evs = _apply(c, card, {"type": "point_add", "text": pt}, a, now)
        if w and _add_order(card, w, a, now):
            _ev(evs, a, "order", card["state"], card["state"], now, "order added")
        if evs:
            _save(c, card, evs, now)
        return {"result": "same" if not evs else "point_added", "card": _render(c, card), "evs": evs}


def relay_link(account: str, actor: Actor | dict, nr: int, decision_id: str, *,
               now: float | None = None) -> dict:
    """Entscheidung des Kontos mit der Karte verknüpfen. 404 unbekannt, 409 hängt an anderer Karte."""
    a = _actor(actor)
    _allow(a, "relay_link")
    now = time.time() if now is None else now
    with _tx() as c:
        card = _load(c, account, nr)
        row = c.execute("SELECT card_id, number FROM kanban_decision WHERE account = ? AND decision_id = ?",
                        (account, str(decision_id or ""))).fetchone()
        if row is None:
            raise KanbanError(404, "unknown_decision")
        if row["card_id"] is not None and row["card_id"] != card["id"]:
            raise KanbanError(409, "already_linked")
        if row["card_id"] == card["id"]:
            return {"result": "same", "card": _render(c, card), "evs": []}
        evs = _apply(c, card, {"type": "link_decision", "decision_id": decision_id, "number": row["number"]},
                     a, now)
        _save(c, card, evs, now)
        return {"result": "linked", "card": _render(c, card), "evs": evs}


def _dup_ok(conn, account: str, a_nr: int, b_nr: int) -> bool:
    return conn.execute("SELECT 1 FROM kanban_dup_ok WHERE account = ? AND a = ? AND b = ?",
                        (account, min(a_nr, b_nr), max(a_nr, b_nr))).fetchone() is not None


def _mirror_open(conn, account: str, a: Actor, text: str, changed_at, now: float) -> dict:
    pool = _dedup_pool(conn, account)
    mine = [x for x in pool if _holds(x, a)]
    best, score = _best([x for x in mine if x["state"] != "beendet"], text)
    if best is not None and score >= SIMILAR:
        return {"result": "same", "nr": best["nr"]}
    done, dscore = _best([x for x in mine if x["state"] == "beendet"], text)
    if done is not None and dscore >= SIMILAR:
        # Vorwärts-Regel: ein alter Stand öffnet nie wieder; nur eine NACH dem Beenden geänderte
        # Zeile wird eine neue Karte mit Verweis (Board-Weg, Abschnitt 24).
        if changed_at is None or changed_at <= (done.get("done_at") or done["updated_at"]):
            return {"result": "same", "nr": done["nr"]}
        new = _new_card(conn, account, text, a, now, assignee=a.who(), origin_=origin("agent", "api", a.label),
                        note=f"follows {done['nr']}")
        return {"result": "created", "nr": new["nr"]}
    if granularity_conn(conn, account) == GRAN_TOPIC and best is not None and score >= TOPIC_SIMILAR \
            and _eligible(best, a.ident):
        _transition(conn, account, best["nr"], {"type": "point_add", "text": text}, a, now)
        return {"result": "point_added", "nr": best["nr"]}
    others = [x for x in pool if x not in mine and x["state"] != "beendet"]
    obest, oscore = _best(others, text)
    new = _new_card(conn, account, text, a, now, assignee=a.who(), origin_=origin("agent", "api", a.label))
    if obest is not None and oscore >= SIMILAR:
        if _dup_ok(conn, account, obest["nr"], new["nr"]):
            return {"result": "created", "nr": new["nr"]}
        ol = (obest["assignee"] or {}).get("label") or "niemand"
        q = f"Karte {obest['nr']} bei {ol} und Karte {new['nr']} bei {a.label or a.key} sind gleich. Welche behalten?"
        ask = _ask(conn, account, None, q, [f"Karte {obest['nr']} behalten", f"Karte {new['nr']} behalten",
                                            "Beide behalten"], "ask_duplicate",
                   {"pair": [obest["nr"], new["nr"]]}, now, context=new["title"])
        return {"result": "ask_duplicate", "nr": new["nr"], **ask}
    return {"result": "created", "nr": new["nr"]}


def granularity_conn(conn, account: str) -> str:
    return _acct(conn, account)["granularity"]


# --- Delta: propose ----------------------------------------------------------------------------

def _resolve_assignee(conn, account: str, name: str | None, room_agents) -> tuple[dict | None, list[dict]]:
    """Name gegen Konto (kanban_agent) und Raum prüfen: genau ein Treffer -> Who; mehrere ->
    Kandidaten für ask_assignee; keiner -> niemand (nie geraten)."""
    if not name:
        return None, []
    n = decisions.label_key(name)
    pool: dict[str, dict] = {}
    for r in conn.execute("SELECT key, label, kind FROM kanban_agent WHERE account = ? ORDER BY last_seen DESC",
                          (account,)):
        pool[r["key"]] = {"key": r["key"], "label": r["label"], "kind": r["kind"]}
    for x in room_agents or []:
        # Nur eigene Agenten (Schnittstellen 10d): der Worker kennzeichnet sie mit owner_agent=True;
        # alles andere (auch blanke Namen) zählt nur, wenn es schon in kanban_agent steht.
        if isinstance(x, dict) and x.get("owner_agent") is True and x.get("key"):
            w = _who(x)
            pool.setdefault(w["key"], w)

    def session(k: str) -> str:
        return k.rsplit(": ", 1)[-1] if ": " in k else k

    pool = dict(sorted(pool.items(), key=lambda kv: kv[1]["label"].casefold()))
    exact = [w for k, w in pool.items() if k == n or decisions.label_key(w["label"]) == n]
    if len(exact) == 1:
        return exact[0], []
    if exact:
        return None, exact[: len(decisions.LETTERS)]
    part = [w for k, w in pool.items() if session(k) == n or session(decisions.label_key(w["label"])) == n]
    if len(part) == 1:
        return part[0], []
    return None, part[: len(decisions.LETTERS)]


_SENT = {
    "created": "Ich lege das als Aufgabe an, Karte {nr}.",
    "created_for": "Ich lege das als Aufgabe für {label} an, Karte {nr}.",
    "created_freigabe": "Ich lege das als Karte {nr} an und brauche deine Freigabe." + _ON_BOARD,
    "point_added": "Ich nehme das als Punkt in Karte {nr} auf.",
    "duplicate": "Das steht schon als Karte {nr}.",
    "ask_merge": "Das klingt wie Karte {nr}. Neu anlegen oder zu Karte {nr}?" + _ON_BOARD,
    "ask_reopen": "Karte {nr} ist fertig. Wieder öffnen oder neue Karte?" + _ON_BOARD,
    "ask_duplicate": "Das klingt wie Karte {nr} bei {label}. Gehört es dazu oder neue Karte?" + _ON_BOARD,
    "ask_assignee": "Ich lege das als Karte {nr} an. Wer soll sie übernehmen?" + _ON_BOARD,
    "rejected_not_owner": "Aufgaben lege ich nur für den Kontoinhaber an.",
    "rejected_not_fresh": "Das ist schon eine Weile her, sag es bitte noch einmal.",
    "rejected_not_grounded": "Das habe ich so nicht gehört, sag es bitte noch einmal.",
    "rejected_empty": "Da fehlt mir die Aufgabe, sag sie bitte noch einmal.",
}


def _tpl(key: str, **kw) -> str:
    """Satz mit Platzhalter {num} für die Board-Nummer (füllt link_pending)."""
    return _SENT[key].format(num="{num}", **kw)


def _plain(tpl: str) -> str:
    """Satz für Delta, solange die Board-Nummer noch nicht feststeht."""
    return tpl.replace(_ON_BOARD, " Steht auf dem Board.")


def _rej(reason: str) -> dict:
    return {"result": "rejected", "reason": reason, "sentence": _SENT["rejected_" + reason]}


def propose(account: str, room: str, proposal: dict, *, gate: dict | None = None,
            room_agents=None, now: float | None = None) -> dict:
    """Delta-Vorschlag `task.proposed` (kanban-schnittstellen.md 7 und 10). Der Code entscheidet:
    Gate, Dedup über decisions.similarity (ab SIMILAR gleicher Zuständiger -> duplicate, anderer ->
    ask_duplicate; TOPIC_SIMILAR bis SIMILAR -> ask_merge bzw. im Modus topic point_added; Treffer
    auf beendet -> ask_reopen; darunter neu), Zuständiger nur bestätigt. `same_as` ist nur ein
    Hinweis und wird nie ohne Code-Schwelle übernommen. Ein Vorschlag ändert nie direkt eine
    bestehende Karte (Ausnahme: Konto-Modus topic, Abschnitt 27). Gespeichert wird aus dem
    Gespräch nur `wording` (Inhabers zitierte Sätze) als source.wording.

    `ask_*` (und Freigabe bei is_sensitive): zusätzlich `pending_id` und `ask: {question, options,
    context}`; der Aufrufer legt die Frage an und ruft link_pending (Abschnitt 10.4).
    `gate` = Prüfergebnisse des Workers (voiceauth.room_check, frisch, grounded, is_sensitive);
    fehlt ein Schlüssel, gilt die Prüfung als vom Aufrufer bestanden."""
    now = time.time() if now is None else now
    g = {"owner": True, "fresh": True, "grounded": True, "sensitive": False, **(gate or {})}
    title = proposal.get("title")
    if not isinstance(title, str) or not title.strip():
        return _rej("empty")
    for k, reason in (("owner", "not_owner"), ("fresh", "not_fresh"), ("grounded", "not_grounded")):
        if not g[k]:
            return _rej(reason)
    if proposal.get("answered_by") not in (None, "delta_voice"):
        return _rej("not_owner")
    title = _text(title, field="title")
    src = {"wording": proposal.get("wording") or "", "at": proposal.get("at") or now,
           "room": proposal.get("room") or room}
    org = origin("delta_voice", proposal.get("answered_via") or "voice", "Delta")
    delta = Actor("delta_voice", "", "Delta", "voice")
    _allow(delta, "propose")
    with _tx(room, said=True) as c:
        who, cands = _resolve_assignee(c, account, proposal.get("assignee"), room_agents)
        wkey = who["key"] if who else None
        pool = _dedup_pool(c, account)
        best, score = _best(pool, title)
        payload = {"title": title, "source": src, "origin": org, "assignee": who}

        def ask(kind: str, target: dict, options: list[str]) -> dict:
            q = {"ask_merge": f"Neu anlegen oder zu Karte {target['nr']}?",
                 "ask_reopen": f"Karte {target['nr']} ist fertig. Wieder öffnen?",
                 "ask_duplicate": f"Gehört das zu Karte {target['nr']}?"}[kind]
            label = (target["assignee"] or {}).get("label") or "niemand"
            tpl = _tpl(kind, nr=target["nr"], label=label)
            a = _ask(c, account, room, q, options, kind, {**payload, "target": target["nr"]}, now,
                     context=title, sentence=tpl)
            return {"result": kind, **a, "sentence": _plain(tpl)}

        if best is not None and score >= SIMILAR:
            if best["state"] == "beendet":
                return ask("ask_reopen", best, [f"Karte {best['nr']} wieder öffnen", "Neue Karte"])
            if _assignee_key(best) == wkey:
                return {"result": "duplicate", "nr": best["nr"],
                        "sentence": _SENT["duplicate"].format(nr=best["nr"])}
            return ask("ask_duplicate", best, [f"Zu Karte {best['nr']}", "Neue Karte"])
        if best is not None and score >= TOPIC_SIMILAR:
            if best["state"] == "beendet":
                return ask("ask_reopen", best, [f"Karte {best['nr']} wieder öffnen", "Neue Karte"])
            if granularity_conn(c, account) == GRAN_TOPIC and _assignee_key(best) == wkey:
                _transition(c, account, best["nr"], {"type": "point_add", "text": title}, delta, now)
                return {"result": "point_added", "nr": best["nr"],
                        "sentence": _SENT["point_added"].format(nr=best["nr"])}
            return ask("ask_merge", best, ["Neue Karte", f"Zu Karte {best['nr']}"])

        card = _new_card(c, account, title, delta, now, assignee=who, source=src, origin_=org)
        nr = card["nr"]
        if cands:
            tpl = _tpl("ask_assignee", nr=nr)
            a = _ask(c, account, room, f"Wer übernimmt Karte {nr}?", [w["label"] for w in cands],
                     "ask_assignee", {"nr": nr, "candidates": cands}, now, context=title, sentence=tpl)
            return {"result": "ask_assignee", "nr": nr, **a, "sentence": _plain(tpl)}
        if g["sensitive"]:
            tpl = _tpl("created_freigabe", nr=nr)
            a = _ask(c, account, room, f"Karte {nr} freigeben?", ["Freigeben", "Verwerfen"], "freigabe",
                     {"nr": nr}, now, context=title, sentence=tpl)
            return {"result": "created", "nr": nr, **a, "sentence": _plain(tpl)}
        s = (_SENT["created_for"].format(label=who["label"], nr=nr) if who
             else _SENT["created"].format(nr=nr))
        return {"result": "created", "nr": nr, "sentence": s}


# --- Delta: Owner-Sprachbefehle (kanban-schnittstellen.md 8 und 10.2) --------------------------

_OWNER_SENT = {
    "move": "Karte {nr} steht jetzt auf {label}.",
    "assign": "Karte {nr} geht an {label}.",
    "reopen": "Karte {nr} ist wieder offen.",
    "discard": "Karte {nr} ist verworfen.",
    "correct": "Karte {nr} ist korrigiert.",
    "ask_assignee": "Welcher Agent soll Karte {nr} übernehmen?" + _ON_BOARD,
    "not_owner": "Karten ändere ich nur für den Kontoinhaber.",
    "unknown_card": "Eine Karte {nr} finde ich nicht.",
    "invalid_transition": "Das geht bei Karte {nr} gerade nicht.",
    "too_late": "Karte {nr} ist dafür zu alt, das geht nur noch über Verschieben oder Zuweisen.",
    "ambiguous": "Den Namen kann ich keinem Agenten sicher zuordnen, sag ihn bitte genauer.",
}


def _owner_rej(nr, reason: str) -> dict:
    return {"result": "rejected", "nr": nr, "reason": reason,
            "sentence": _OWNER_SENT[reason].format(nr=nr if nr is not None else "")}


def _owner_cmd(account: str, room: str | None, args: dict, build, now: float | None) -> dict:
    """Gemeinsamer Rahmen: Owner-Prüfung des Aufrufers plus actor_kind == "owner" im Store,
    Fehler als `reason` statt Ausnahme (gleicher Stil wie propose)."""
    args = args if isinstance(args, dict) else {}
    nr = args.get("nr")
    if args.get("actor_kind") != "owner":
        return _owner_rej(nr, "not_owner")
    now = time.time() if now is None else now
    via = str(args.get("via") or "voice")
    a = Actor("owner", "owner", str(args.get("label") or "Inhaber"), via)
    _allow(a, "owner_cmd")
    try:
        with _tx(room, said=via == "voice") as c:
            out = build(c, a, nr, now)
    except KanbanError as e:
        if e.code == 404 or (e.code == 422 and e.detail == "nr"):
            return _owner_rej(nr, "unknown_card")
        if e.detail in ("too_late", "ambiguous"):
            return _owner_rej(nr, e.detail)
        return _owner_rej(nr, "invalid_transition")
    log.info("kanban owner cmd nr=%s result=%s", nr, out["result"])
    return out


def _ok(kind: str, nr: int, **kw) -> dict:
    return {"result": "ok", "nr": nr, "sentence": _OWNER_SENT[kind].format(nr=nr, **kw)}


def _name(c, account: str, args: dict) -> tuple[dict | None, list[dict]]:
    name = args.get("assignee")
    if not isinstance(name, str) or not name.strip():
        raise KanbanError(400, "bad_request", "assignee")
    who, cands = _resolve_assignee(c, account, name, args.get("room_agents"))
    if who is None and not cands:
        raise KanbanError(422, "invalid_value", "ambiguous")
    return who, cands


def task_move(account: str, room: str | None, args: dict, *, now: float | None = None) -> dict:
    """Owner verschiebt (Abschnitt 14): jede Richtung, `beendet` ohne Beleg -> proof owner
    "vom Inhaber abgeschlossen", ohne Abschluss-Karte, setzt owner_at."""
    def build(c, a, nr, now):
        state = args.get("state")
        if not isinstance(state, str):
            raise KanbanError(400, "bad_request", "state")
        _transition(c, account, nr, {"type": "move", "state": state}, a, now)
        return _ok("move", nr, label=_state_row(c, state)["label_de"])
    return _owner_cmd(account, room, args, build, now)


def task_assign(account: str, room: str | None, args: dict, *, now: float | None = None) -> dict:
    """Owner weist neu zu; Name gegen kanban_agent und Raum (`room_agents`) geprüft, mehrdeutig ->
    ask_assignee (pending_id, ask), unbekannt -> rejected ambiguous (nie geraten)."""
    def build(c, a, nr, now):
        _load(c, account, nr)
        who, cands = _name(c, account, args)
        if who is not None:
            _transition(c, account, nr, {"type": "assign", "assignee": who}, a, now)
            return _ok("assign", nr, label=who["label"])
        tpl = _OWNER_SENT["ask_assignee"].format(nr=nr, num="{num}")
        ask = _ask(c, account, room, f"Wer übernimmt Karte {nr}?", [w["label"] for w in cands],
                   "ask_assignee", {"nr": nr, "candidates": cands, "mode": "assign"}, now,
                   sentence=tpl)
        return {"result": "ask_assignee", "nr": nr, **ask, "sentence": _plain(tpl)}
    return _owner_cmd(account, room, args, build, now)


def task_reopen(account: str, room: str | None, args: dict, *, now: float | None = None) -> dict:
    """Owner öffnet wieder (Abschnitt 24), auch abgehakte (`closed`) Karten."""
    def build(c, a, nr, now):
        _transition(c, account, nr, {"type": "reopen"}, a, now)
        return _ok("reopen", nr)
    return _owner_cmd(account, room, args, build, now)


def task_discard(account: str, room: str | None, args: dict, *, now: float | None = None) -> dict:
    """Markierung verworfen; Zustand und offene Entscheidungen bleiben (Abschnitt 24)."""
    def build(c, a, nr, now):
        _transition(c, account, nr, {"type": "discard"}, a, now)
        return _ok("discard", nr)
    return _owner_cmd(account, room, args, build, now)


def task_correct(account: str, room: str | None, args: dict, *, now: float | None = None) -> dict:
    """Korrektur direkt nach der Anlage (innerhalb decisions.UNDO_S): assignee (Name), title,
    discard, merge_into. Nur bestehende Karten mit nr, nie kanban_pending."""
    def build(c, a, nr, now):
        ev: dict = {"type": "correct"}
        if args.get("assignee") is not None:
            who, _ = _name(c, account, args)
            if who is None:
                raise KanbanError(422, "invalid_value", "ambiguous")
            ev["assignee"] = who
        for k in ("title", "discard", "merge_into"):
            if args.get(k) is not None:
                ev[k] = args[k]
        _transition(c, account, nr, ev, a, now)
        return _ok("correct", nr)
    return _owner_cmd(account, room, args, build, now)


# --- Ansagen und Live-Ereignisse (kanban-schnittstellen.md 10.3) ------------------------------

_EV_COLS = ("id, card_id, account, at, actor_kind, actor_key, actor_label, action, from_state, to_state,"
            " note, room, announced_at, announced_by, eta, decision_number")


def _proof_out(to_state: str | None, card: dict) -> dict | None:
    """Beleg {kind, value} im Fertig-Ereignis (to_state "beendet"), sonst None (Schnittstellen 10b)."""
    p = card.get("proof")
    if to_state != "beendet" or not p:
        return None
    return {"kind": p["kind"], "value": p["value"]}


def _event_out(r: sqlite3.Row, card: dict) -> dict:
    """Ereigniszeile wie Schnittstellen 10a/10b."""
    return {"event_id": r["id"], "nr": card["nr"], "action": r["action"], "from_state": r["from_state"],
            "to_state": r["to_state"], "actor_kind": r["actor_kind"], "actor_label": r["actor_label"],
            "at": r["at"], "note": r["note"], "eta": r["eta"], "decision_number": r["decision_number"],
            "proof": _proof_out(r["to_state"], card),
            "card": {"nr": card["nr"], "title": card["title"], "state": card["state"],
                     "assignee": card["assignee"]}}


def unannounced(account: str, room: str | None = None) -> list[dict]:
    """Noch nicht angesagte Übergänge (Schnittstellen 10a): Ansagen hängen am Ereignis, nicht an
    der Karte. -> list[event], je Ereignis {event_id, nr, action, from_state, to_state, actor_kind,
    actor_label, at, note, eta, decision_number, card: {nr, title, state, assignee}}, in der
    Reihenfolge des Verlaufs. Höchstens einmal je Verlaufszeile, übersteht Absturz und Rejoin."""
    q = (f"SELECT {_EV_COLS} FROM kanban_event WHERE account = ? AND announce = 1"  # noqa: S608
         " AND announced_at IS NULL")
    args: list = [account]
    if room is not None:
        q += " AND room = ?"
        args.append(room)
    with _ro() as c:
        cards: dict[int, dict | None] = {}
        out = []
        for r in c.execute(q + " ORDER BY id", args).fetchall():
            if r["card_id"] not in cards:
                row = c.execute("SELECT * FROM kanban_card WHERE id = ?", (r["card_id"],)).fetchone()
                cards[r["card_id"]] = _load_row(row) if row is not None else None
            card = cards[r["card_id"]]
            if card is not None:
                out.append(_event_out(r, card))
    return out


def mark_announced(account: str, event_ids: list[int], at: float | None = None, by: str = "") -> int:
    """Ansage-Vermerk (announced_at/announced_by) an diesen Verlaufszeilen setzen; nur noch offene
    Kandidaten. -> Anzahl der markierten Zeilen."""
    ids = [int(i) for i in event_ids or [] if isinstance(i, int) and not isinstance(i, bool)]
    if not ids:
        return 0
    at = time.time() if at is None else at
    marks = ",".join("?" * len(ids))
    with _tx() as c:
        cur = c.execute(f"UPDATE kanban_event SET announced_at = ?, announced_by = ? WHERE account = ?"  # noqa: S608
                        f" AND announce = 1 AND announced_at IS NULL AND id IN ({marks})",
                        (at, by or "", account, *ids))
        return cur.rowcount


def task_events_for(account: str, recipient: Actor | dict, evs: list[dict]) -> list[dict]:
    """Zustellfilter für operator.task bzw. helper_task (Schnittstellen 6 und 10d): nur Zeilen mit
    `task_event` an Karten, für die der Empfänger jetzt zuständig ist (gepickt bzw. zugewiesen).
    Agenten bzw. Helfer fremder Teilnehmer (owner_agent=False) bekommen nie ein Ereignis."""
    try:
        a = _actor(recipient)
    except KanbanError:
        return []                                   # fail-closed: ohne Identität kein Ereignis
    if a.ident.kind not in AGENT_IDS or not a.owner_agent:
        return []
    out = []
    with _ro() as c:
        cards: dict[int, dict | None] = {}
        for e in evs or []:
            if not e.get("task_event") or (e.get("account") or account) != account:
                continue
            nr = e.get("nr")
            if nr not in cards:
                try:
                    cards[nr] = _load(c, account, nr)
                except KanbanError:
                    cards[nr] = None
            card = cards[nr]
            if card is not None and _holds(card, a):
                out.append(dict(e))
    return out


_SUBS: dict[str, list[Callable[[dict], object]]] = {}
_SUBS_LOCK = threading.Lock()


def subscribe(account: str, fn: Callable[[dict], object]) -> Callable[[], None]:
    """In-process-Hörer je Konto: bekommt jede neue Verlaufszeile (Dict wie kanban_event plus nr,
    task_event usw.) nach dem COMMIT. Idempotent je (account, fn). -> unsubscribe()."""
    with _SUBS_LOCK:
        lst = _SUBS.setdefault(account, [])
        if fn not in lst:
            lst.append(fn)

    def unsubscribe() -> None:
        with _SUBS_LOCK:
            cur = _SUBS.get(account)
            if cur and fn in cur:
                cur.remove(fn)
            if cur == []:
                _SUBS.pop(account, None)
    return unsubscribe


def unsubscribe_all() -> None:
    with _SUBS_LOCK:
        _SUBS.clear()


def _dispatch(evs: list[dict]) -> None:
    for e in evs:
        with _SUBS_LOCK:
            fns = list(_SUBS.get(e.get("account") or "", ()))
        for fn in fns:
            try:
                fn(dict(e))
            except Exception as exc:  # noqa: BLE001 - Hörer darf den Store nie abbrechen
                log.warning("kanban subscriber failed nr=%s action=%s err=%s", e.get("nr"), e.get("action"),
                            type(exc).__name__)
