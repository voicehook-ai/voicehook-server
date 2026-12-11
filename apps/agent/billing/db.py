"""SQLite-Ledger für das Prepaid-Guthaben (portiert aus voicehook-v3 billing/db.py).

Datei: $VOICEHOOK_STATE_DIR/billing.sqlite (wie budget.py: HTTP-Server und Worker
laufen auf derselben Box und teilen sich das State-Verzeichnis). WAL + Busy-Timeout,
jede Schreiboperation in einer eigenen BEGIN-IMMEDIATE-Transaktion.

Schema:
    accounts(id, email, balance_ueur, debt_ueur, created_at, updated_at, email_verified_at)
        Konto = bestätigte E-Mail (Magic-Link, Google oder GitHub, login_verified_email).
        Seit 05.10.2026 gibt es nur noch angemeldete Konten: Aufladen braucht Login,
        die Stripe-Mail legt nie ein Konto an. Eine bestätigte Adresse gehört
        höchstens einem Konto (Teilindex). Ein Wallet-Token eines Kontos ohne
        email_verified_at gilt nirgends als angemeldet (verified_account_for_token).
    login_links(token_hash PK, email, created_at, expires_at, used_at, requester_hash,
                nonce_hash)
        Magic-Link-Tokens (nur SHA-256), einmalig, kurzlebig (LOGIN_TTL_S).
        requester_hash = SHA-256 des Wallet-Tokens, das den Link ANGEFORDERT hat
        (Review PR #93 critical, Login-CSRF): nur genau dieses Wallet darf beim
        Einlösen mit dem Konto verknüpft werden.
        nonce_hash = SHA-256 der login_nonce, die NUR der anfordernde Browser
        bekommt (Rest-Login-CSRF, Re-Review PR #93): ohne passende Nonce wird der
        Link erst nach ausdrücklicher Bestätigung (confirm) eingelöst.
        Saldo in µEUR, brutto. debt_ueur = offener Fehlbetrag aus Erstattung/
        Rückbuchung, wird bei der nächsten Gutschrift zuerst verrechnet.
    tokens(token_hash PK, account_id, kind 'wallet', created_at, last_used_at)
        Nur SHA-256 der Tokens wird gespeichert; der Klartext geht genau einmal
        an den Browser (Wallet-Token -> localStorage). Wiederherstellungs-Links gibt
        es seit 05.10.2026 nicht mehr (anmelden statt Link).
    checkout_sessions(session_id PK, account_id, amount_cents, created_at, room)
        Welche Checkout-Session WIR für welches angemeldete Konto angelegt haben
        (POST /api/checkout). Der Webhook bucht nur Sessions aus dieser Tabelle und
        nur auf dieses Konto, nie nach den Stripe-Metadaten allein. room (nullable, 23.10.):
        Raum, dem die Aufladung im Funnel zugeordnet wird (aktueller bzw. letzter Raum des
        Browsers); nach der Gutschrift steht dazu nur die Stufe "topup" am Raum in funnel.sqlite.
    stripe_sessions(session_id PK, account_id, amount_cents, processed_at, claimed_at,
                    payment_intent)
        Idempotenz: eine Checkout-Session wird genau einmal gutgeschrieben
        (claimed_at ist Altbestand und wird nicht mehr benutzt).
    reversals(key PK, session_id, kind 'refund'|'dispute', cents, debited_ueur,
              shortfall_ueur, ts)
        Erstattungen/Rückbuchungen: je Schlüssel genau einmal abgezogen. Reicht der
        Saldo nicht, bleibt er bei 0 und der Fehlbetrag steht in shortfall_ueur
        (und als Schuld in accounts.debt_ueur).
    room_wallets(room PK, account_id, mode, created_at, expires_at, closed_at)
        Welches Konto zahlt für welchen Raum (erste Zuordnung gewinnt). Gilt nur
        bis zum Call-Ende (closed_at, Notdeckel expires_at = Anlage + 24 h,
        vom Worker gesetzt). Danach läuft kein Call mehr auf Kosten des Kontos
        (Review 01.10. #2: sonst Endlos-Calls per bekanntem Slug).
    usage(id, account_id, room, mode, usd, charge_ueur, balance_after_ueur, ts)
        Jede Abbuchung einzeln, nachvollziehbar; charge_ueur = tatsächlich abgezogen.
    oauth_states(state_hash PK, provider, code_verifier, next_path, nonce_hash,
                 requester_hash, created_at, expires_at)
        Laufende Google/GitHub-Anmeldungen (oauth_routes.py): state nur als Hash,
        einmalig (beim Callback gelöscht), OAUTH_STATE_TTL_S gültig. nonce_hash /
        requester_hash wie in login_links; der Callback legt damit einen normalen
        Login-Link an, eingelöst wird er über /api/login/verify wie der Mail-Link.
    oauth_identities(provider, subject, email, created_at, last_login_at)
        Welche Anbieter-ID (Google sub / GitHub id) zuletzt mit welcher BESTÄTIGTEN
        Adresse kam. Nur Vermerk: die Konto-Identität bleibt die E-Mail.
    call_ledger(id, room, job, mode, payer_category, account_id, started_at, ended_at,
                duration_s, human_speech_s, Mengen..., usd_cost, prices_as_of,
                charged_free_ueur, charged_wallet_ueur, billed_ueur, end_reason)
        Eine Zeile je Call (billing/ledger.py), auch Owner-/Operator-/Gratis-Räume.
        Keine Transkripte, keine E-Mails. UNIQUE(room, job): doppeltes Schreiben
        desselben Jobs bleibt eine Zeile. Auswertung: scripts/ledger_report.py.
        Seit 18.10.2026 (Agent ruft mich an, Teil 1) zusätzlich die Telefonkosten
        desselben Calls: sip_ring_s, sip_talk_s, sip_usd_est, sip_billed_ueur.

Konto-Mails + manuelle Gutschrift (Produktentscheidung 20.10.2026; billing/account_mail.py, admin_credit_routes.py):
    mail_log(key PK, kind, account_id, claimed_at)
        Höchstens eine Mail je Anlass (welcome:<acc>, topup:<session>, credit:<request_id>).
    admin_credits(request_id PK, admin_account_id, target_account_id, amount_cents, reason,
                  ip, created_at, balance_after_ueur)
        Gutschrift durch Owner/Admin und zugleich Audit-Log; UPDATE/DELETE per Trigger gesperrt.

Gründer-Bonus (Produktentscheidung 21.10.2026; Regeln in billing/founder_bonus.py):
    founder_bonus(account_id PK, session_id UNIQUE, pct, bonus_ueur, created_at)
        +pct % auf die ERSTE Stripe-Aufladung, gebucht in record_stripe_session, je Konto einmal.
    first_agent_calls(account_id PK, room, created_at)
        Erster Raum des Kontos, in dem ein externer Agent beigetreten ist (Karte nach dem Call).

Telefon (Agent ruft mich an, Teil 1 von 5, Produktentscheidung 18.10.2026; Logik in billing/phone.py):
    accounts.phone_e164, accounts.phone_verified_at
        Nummer des Kontos (nur +49), erst nach Code-Bestätigung verified.
    call_prefs(account_id PK, mode 'always'|'daily_budget', daily_budget_ueur,
               max_calls_per_day 1..10 (3), reasons CSV, quiet_from, quiet_to, tz, updated_at)
    phone_calls(id, account_id, room, reason, started_at, ring_s, talk_s,
                provider_usd_est, provider_usd_cdr, billed_ueur, outcome)
        Eine Zeile je Wählversuch. provider_usd_cdr kommt später aus dem CDR des Anbieters.
    scheduled_calls(id, account_id, at, reason, status pending|claimed|done|cancelled,
                    created_at, updated_at)
    phone_verifications(id, account_id, phone_e164, channel 'sms'|'call', code_hash,
                        created_at, expires_at, attempts, consumed_at)
        Bestätigungscodes (nur Hash), höchstens 3 Versand-Versuche je Konto und 24 h
        (billing/phone_verify.py). Versand kommt mit der Telefonie-Phase.
    Aufbewahrung wie call_ledger: 13 Monate (ledger.purge_old).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

_INIT_LOCK = threading.Lock()
_INITIALIZED_PATHS: set[str] = set()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    balance_ueur INTEGER NOT NULL DEFAULT 0,
    debt_ueur INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    token_hash TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id),
    kind TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT
);
CREATE TABLE IF NOT EXISTS stripe_sessions (
    session_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id),
    amount_cents INTEGER NOT NULL,
    processed_at TEXT NOT NULL,
    claimed_at TEXT,
    payment_intent TEXT
);
CREATE TABLE IF NOT EXISTS checkout_sessions (
    session_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id),
    amount_cents INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reversals (
    key TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES stripe_sessions(session_id),
    kind TEXT NOT NULL,
    cents INTEGER NOT NULL,
    debited_ueur INTEGER NOT NULL,
    shortfall_ueur INTEGER NOT NULL,
    ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS room_wallets (
    room TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id),
    mode TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at REAL,
    closed_at TEXT
);
CREATE TABLE IF NOT EXISTS room_creators (
    room TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    room TEXT NOT NULL,
    mode TEXT NOT NULL,
    usd REAL NOT NULL,
    charge_ueur INTEGER NOT NULL,
    balance_after_ueur INTEGER NOT NULL,
    ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_account ON usage(account_id);
CREATE TABLE IF NOT EXISTS login_links (
    token_hash TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    used_at REAL,
    requester_hash TEXT,
    nonce_hash TEXT
);
CREATE TABLE IF NOT EXISTS oauth_states (
    state_hash TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    code_verifier TEXT NOT NULL,
    next_path TEXT NOT NULL,
    nonce_hash TEXT NOT NULL,
    requester_hash TEXT,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_identities (
    provider TEXT NOT NULL,
    subject TEXT NOT NULL,
    email TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_login_at TEXT NOT NULL,
    PRIMARY KEY (provider, subject)
);
CREATE TABLE IF NOT EXISTS call_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room TEXT NOT NULL,
    job TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL,
    payer_category TEXT NOT NULL,
    account_id TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    duration_s REAL NOT NULL,
    human_speech_s REAL,
    stt_audio_s REAL NOT NULL DEFAULT 0,
    tts_chars INTEGER NOT NULL DEFAULT 0,
    llm_in_tokens INTEGER NOT NULL DEFAULT 0,
    llm_out_tokens INTEGER NOT NULL DEFAULT 0,
    llm_total_tokens INTEGER NOT NULL DEFAULT 0,
    summarizer_tokens INTEGER NOT NULL DEFAULT 0,
    live_in_text_tokens INTEGER NOT NULL DEFAULT 0,
    live_in_audio_tokens INTEGER NOT NULL DEFAULT 0,
    live_in_cached_tokens INTEGER NOT NULL DEFAULT 0,
    live_out_text_tokens INTEGER NOT NULL DEFAULT 0,
    live_out_audio_tokens INTEGER NOT NULL DEFAULT 0,
    usd_cost REAL NOT NULL DEFAULT 0,
    prices_as_of TEXT,
    charged_free_ueur INTEGER NOT NULL DEFAULT 0,
    charged_wallet_ueur INTEGER NOT NULL DEFAULT 0,
    billed_ueur INTEGER NOT NULL DEFAULT 0,
    end_reason TEXT,
    UNIQUE (room, job)
);
CREATE INDEX IF NOT EXISTS idx_call_ledger_started ON call_ledger(started_at);
"""

_SIP_LEDGER_COLUMNS = (("sip_ring_s", "REAL"), ("sip_talk_s", "REAL"),
                       ("sip_usd_est", "REAL"), ("sip_billed_ueur", "INTEGER"))
# Eigene Stimme (22.10.2026, selfhost_cost.py): gebuchte Pod-Sekunden (Anteil dieses Calls)
# und Zeichen, die wirklich vom eigenen Server kamen (nicht als Google-Zeichen gebucht).
_SELFHOST_LEDGER_COLUMNS = (("selfhost_tts_s", "REAL"), ("selfhost_tts_chars", "INTEGER"))

# Welche Calls nutzen gerade die eigene Stimme (Anteil am Pod-Preis, selfhost_cost.py)?
# Ein Herzschlag je (room, job), alte Zeilen löscht der nächste Herzschlag. Neue Tabelle:
# Rollback-sicher (alter Code liest sie nie).
_SELFHOST_SCHEMA = """
CREATE TABLE IF NOT EXISTS selfhost_tts_active (
    room TEXT NOT NULL,
    job TEXT NOT NULL DEFAULT '',
    seen_at REAL NOT NULL,
    PRIMARY KEY (room, job)
);
-- Posten "GPU Leerlauf/Kaltstart" (selfhost_cost.book_overhead): GPU-Server-Zeit ohne Call mit
-- aktiver eigener Stimme, je UTC-Tag und Server addiert. Unsere Kosten, kein Kundenpreis.
CREATE TABLE IF NOT EXISTS selfhost_gpu_overhead (
    day TEXT NOT NULL,
    server_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT '',
    usd_h REAL NOT NULL DEFAULT 0,
    cold_s REAL NOT NULL DEFAULT 0,
    idle_s REAL NOT NULL DEFAULT 0,
    usd REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (day, server_id)
);
"""

_PHONE_SCHEMA = """
CREATE TABLE IF NOT EXISTS call_prefs (
    account_id TEXT PRIMARY KEY REFERENCES accounts(id),
    mode TEXT NOT NULL DEFAULT 'always' CHECK (mode IN ('always', 'daily_budget')),
    daily_budget_ueur INTEGER NOT NULL DEFAULT 0 CHECK (daily_budget_ueur >= 0),
    max_calls_per_day INTEGER NOT NULL DEFAULT 3 CHECK (max_calls_per_day BETWEEN 1 AND 10),
    reasons TEXT NOT NULL DEFAULT 'done,blocked,decision,scheduled',
    quiet_from TEXT NOT NULL DEFAULT '21:00',
    quiet_to TEXT NOT NULL DEFAULT '08:00',
    tz TEXT NOT NULL DEFAULT 'Europe/Berlin',
    updated_at TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS phone_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    room TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ring_s REAL NOT NULL DEFAULT 0,
    talk_s REAL NOT NULL DEFAULT 0,
    provider_usd_est REAL NOT NULL DEFAULT 0,
    provider_usd_cdr REAL,
    billed_ueur INTEGER NOT NULL DEFAULT 0,
    outcome TEXT NOT NULL DEFAULT 'pending'
);
CREATE INDEX IF NOT EXISTS idx_phone_calls_account ON phone_calls(account_id, started_at);
CREATE TABLE IF NOT EXISTS scheduled_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    at TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT 'scheduled',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'claimed', 'done', 'cancelled')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scheduled_calls_account ON scheduled_calls(account_id, at);
CREATE INDEX IF NOT EXISTS idx_call_ledger_account ON call_ledger(account_id, started_at);
CREATE TABLE IF NOT EXISTS phone_verifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    phone_e164 TEXT NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('sms', 'call')),
    code_hash TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    consumed_at REAL
);
CREATE INDEX IF NOT EXISTS idx_phone_verifications_account ON phone_verifications(account_id, created_at);
CREATE TABLE IF NOT EXISTS call_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    account_id TEXT NOT NULL,
    room TEXT NOT NULL,
    pin_hash TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    used_at REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    phone_call_id INTEGER,
    fallback_at REAL
);
"""

# Konto-Mails (Produktentscheidung 20.10.): je Anlass höchstens eine Mail. key = 'welcome:<acc>' |
# 'topup:<session_id>' | 'credit:<request_id>'. Zeile = beansprucht/verschickt; schlägt der
# Versand fehl, wird sie wieder gelöscht (nächster Webhook-Versuch darf erneut). Kein Inhalt,
# keine Adresse.
# admin_credits: manuelle Gutschrift durch Owner/Admin (POST /api/admin/credit). Zugleich
# das Audit-Log: nur INSERT, UPDATE/DELETE bricht per Trigger ab (auch für jeden Code-Pfad).
_MAIL_SCHEMA = """
CREATE TABLE IF NOT EXISTS mail_log (
    key TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    account_id TEXT,
    claimed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS admin_credits (
    request_id TEXT PRIMARY KEY,
    admin_account_id TEXT NOT NULL,
    target_account_id TEXT NOT NULL REFERENCES accounts(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    reason TEXT NOT NULL,
    ip TEXT NOT NULL,
    created_at TEXT NOT NULL,
    balance_after_ueur INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_admin_credits_created ON admin_credits(created_at);
CREATE TRIGGER IF NOT EXISTS admin_credits_no_update BEFORE UPDATE ON admin_credits
BEGIN SELECT RAISE(ABORT, 'admin_credits is append-only'); END;
CREATE TRIGGER IF NOT EXISTS admin_credits_no_delete BEFORE DELETE ON admin_credits
BEGIN SELECT RAISE(ABORT, 'admin_credits is append-only'); END;
"""

_BONUS_SCHEMA = """
CREATE TABLE IF NOT EXISTS founder_bonus (
    account_id TEXT PRIMARY KEY REFERENCES accounts(id),
    session_id TEXT NOT NULL UNIQUE,
    pct INTEGER NOT NULL,
    bonus_ueur INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS first_agent_calls (
    account_id TEXT PRIMARY KEY,
    room TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

_ABILITIES_SCHEMA = """
CREATE TABLE IF NOT EXISTS account_abilities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    who TEXT NOT NULL,
    ability TEXT NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'detected',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    UNIQUE(account_id, who, kind)
);
CREATE INDEX IF NOT EXISTS idx_account_abilities_acc ON account_abilities(account_id, last_seen);
"""

_POWER_SCHEMA = """
CREATE TABLE IF NOT EXISTS account_power (
    account_id TEXT PRIMARY KEY,
    gateway_url TEXT NOT NULL DEFAULT '',
    gateway_key TEXT NOT NULL DEFAULT '',
    private_mode INTEGER NOT NULL DEFAULT 0,
    cost_usd_per_h REAL,
    updated_at TEXT NOT NULL,
    prefs TEXT NOT NULL DEFAULT '{}'
);
"""

# GPU auf Abruf (power_gpu.py, 06.11.): EIN Zustand je Box (id=1, JSON), Nutzung je Raum (Herzschlag
# des Workers). Getrennte Prozesse (HTTP-Watcher, Worker) teilen den Stand nur hierüber.
_POWER_GPU_SCHEMA = """
CREATE TABLE IF NOT EXISTS power_gpu (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    data TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS power_gpu_use (
    room TEXT PRIMARY KEY,
    active INTEGER NOT NULL DEFAULT 0,
    last_seen REAL NOT NULL
);
"""

_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_accounts_email ON accounts(email);
CREATE INDEX IF NOT EXISTS idx_sessions_pi ON stripe_sessions(payment_intent);
CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_verified_email
    ON accounts(email) WHERE email_verified_at IS NOT NULL;
"""


def _migrate(conn: sqlite3.Connection) -> None:
    """Ältere Datei (erster PR-Stand) auf das aktuelle Schema heben. Idempotent."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='accounts'").fetchone()
    if row and "UNIQUE" in (row[0] or "").upper():  # E-Mail darf nicht mehr eindeutig sein
        conn.executescript(
            "PRAGMA foreign_keys=OFF;"
            "BEGIN IMMEDIATE;"
            "CREATE TABLE accounts_new (id TEXT PRIMARY KEY, email TEXT NOT NULL,"
            " balance_ueur INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);"
            "INSERT INTO accounts_new SELECT id, email, balance_ueur, created_at, updated_at FROM accounts;"
            "DROP TABLE accounts;"
            "ALTER TABLE accounts_new RENAME TO accounts;"
            "COMMIT;"
            "PRAGMA foreign_keys=ON;"
        )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(checkout_sessions)").fetchall()}
    if "room" not in cols:  # Funnel-Zuordnung (23.10.), nullable: Rollback-sicher
        conn.execute("ALTER TABLE checkout_sessions ADD COLUMN room TEXT")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(stripe_sessions)").fetchall()}
    if "payment_intent" not in cols:
        conn.execute("ALTER TABLE stripe_sessions ADD COLUMN payment_intent TEXT")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(accounts)").fetchall()}
    if "debt_ueur" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN debt_ueur INTEGER NOT NULL DEFAULT 0")
    if "email_verified_at" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN email_verified_at TEXT")
    if "display_name" not in cols:  # Name im Call (Produktentscheidung 10.10.), optional, nullable: Rollback-sicher
        conn.execute("ALTER TABLE accounts ADD COLUMN display_name TEXT")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(room_wallets)").fetchall()}
    if "expires_at" not in cols:  # Altbestand ohne Ablauf: sofort abgelaufen (fail-closed)
        conn.execute("ALTER TABLE room_wallets ADD COLUMN expires_at REAL")
        conn.execute("UPDATE room_wallets SET expires_at = 0")
    if "closed_at" not in cols:
        conn.execute("ALTER TABLE room_wallets ADD COLUMN closed_at TEXT")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(call_links)").fetchall()}
    if cols and "fallback_at" not in cols:   # Rückfall-Anruf zu diesem Link ausgelöst (Karte XXXXXXXX), additiv
        conn.execute("ALTER TABLE call_links ADD COLUMN fallback_at REAL")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(login_links)").fetchall()}
    if "requester_hash" not in cols:  # Altbestand: Links ohne Bindung verknüpfen nie ein Wallet
        conn.execute("ALTER TABLE login_links ADD COLUMN requester_hash TEXT")
    if "nonce_hash" not in cols:  # Altbestand ohne Nonce: Einlösen nur mit confirm
        conn.execute("ALTER TABLE login_links ADD COLUMN nonce_hash TEXT")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(accounts)").fetchall()}
    if "phone_e164" not in cols:  # Telefon (18.10.), nullable: Rollback-sicher
        conn.execute("ALTER TABLE accounts ADD COLUMN phone_e164 TEXT")
    if "phone_verified_at" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN phone_verified_at TEXT")
    if "lang" not in cols:  # Sprache für SMS/Anrufe (19.10.), nullable: Rollback-sicher
        conn.execute("ALTER TABLE accounts ADD COLUMN lang TEXT")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(call_ledger)").fetchall()}
    for col, typ in _SIP_LEDGER_COLUMNS:  # Telefonkosten in derselben Zeile wie die Agentkosten
        if col not in cols:
            conn.execute(f"ALTER TABLE call_ledger ADD COLUMN {col} {typ} NOT NULL DEFAULT 0")
    for col, typ in _SELFHOST_LEDGER_COLUMNS:  # eigene Stimme, Default 0: Rollback-sicher
        if col not in cols:
            conn.execute(f"ALTER TABLE call_ledger ADD COLUMN {col} {typ} NOT NULL DEFAULT 0")
    conn.executescript(_SELFHOST_SCHEMA)
    conn.executescript(_PHONE_SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(call_prefs)").fetchall()}
    if "enabled" not in cols:  # Anrufe nur nach ausdrücklicher Freigabe je Konto (19.10.), Default aus
        conn.execute("ALTER TABLE call_prefs ADD COLUMN enabled INTEGER NOT NULL DEFAULT 0")
    conn.executescript(_MAIL_SCHEMA)
    conn.executescript(_BONUS_SCHEMA)  # Gründer-Bonus (21.10.), neue Tabellen: Rollback-sicher
    conn.executescript(_ABILITIES_SCHEMA)  # Fähigkeiten der Teilnehmer je Konto (27.10.), idempotent
    conn.executescript(_POWER_SCHEMA)  # Power-Modus je Konto (account_power.py, 05.11.), neue Tabelle
    cols = {r[1] for r in conn.execute("PRAGMA table_info(account_power)").fetchall()}
    if "cost_usd_per_h" not in cols:  # Stundensatz je Konto (Review PR 819), NULL = Env
        conn.execute("ALTER TABLE account_power ADD COLUMN cost_usd_per_h REAL")
    if "prefs" not in cols:  # Power-Vorlieben je Konto (Stimme, Nachdenken, Modell; Karte XXXXXXXX, 06.11.)
        conn.execute("ALTER TABLE account_power ADD COLUMN prefs TEXT NOT NULL DEFAULT '{}'")
    conn.executescript(_POWER_GPU_SCHEMA)  # GPU auf Abruf (power_gpu.py, 06.11.), neue Tabellen
    conn.executescript(_INDEXES)


def db_path() -> Path:
    base = os.environ.get("VOICEHOOK_STATE_DIR", "/opt/voicehook/state")
    return Path(base) / "billing.sqlite"


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    with contextlib.suppress(sqlite3.DatabaseError):
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    key = str(path)
    if key not in _INITIALIZED_PATHS:
        with _INIT_LOCK:
            if key not in _INITIALIZED_PATHS:
                conn.executescript(_SCHEMA)
                _migrate(conn)
                _INITIALIZED_PATHS.add(key)
    return conn


class _Tx:
    """`with _Tx() as conn:` -> BEGIN IMMEDIATE ... COMMIT (ROLLBACK bei Fehler)."""

    def __enter__(self) -> sqlite3.Connection:
        self.conn = connect()
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        try:
            self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.conn.close()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


# ----- Konten ---------------------------------------------------------------
def _new_account(conn: sqlite3.Connection, email: str) -> str:
    """Immer ein NEUES Konto. Nie über die E-Mail suchen: Stripe Checkout prüft die
    Adresse nicht, wer eine fremde E-Mail eintippt, darf deren Konto nie erreichen."""
    email = normalize_email(email)
    acc = "acc_" + secrets.token_hex(12)
    now = _now()
    conn.execute(
        "INSERT INTO accounts (id, email, balance_ueur, created_at, updated_at) VALUES (?, ?, 0, ?, ?)",
        (acc, email, now, now),
    )
    return acc


def set_display_name(account_id: str, name: str | None) -> bool:
    """Anzeigename des Kontos setzen (None/"" löscht). True, wenn das Konto existiert."""
    conn = connect()
    try:
        cur = conn.execute("UPDATE accounts SET display_name = ?, updated_at = ? WHERE id = ?",
                           (name or None, _now(), account_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def display_name(account_id: str | None) -> str | None:
    """Anzeigename oder None (kein Konto, kein Name)."""
    if not account_id:
        return None
    row = account(account_id)
    return (row["display_name"] or None) if row is not None else None


def account(account_id: str) -> sqlite3.Row | None:
    conn = connect()
    try:
        return conn.execute(
            "SELECT id, email, balance_ueur, debt_ueur, created_at, updated_at, email_verified_at,"
            " display_name FROM accounts WHERE id = ?",
            (account_id,),
        ).fetchone()
    finally:
        conn.close()


def balance_ueur(account_id: str) -> int:
    row = account(account_id)
    return int(row["balance_ueur"]) if row else 0


# ----- Stripe-Sessions (idempotent) ------------------------------------------
class UnknownSessionError(LookupError):
    """Bezahlte Session, die wir nie angelegt haben (nicht in checkout_sessions)."""


class UnknownAccountError(LookupError):
    """Session gehört zu einem Konto, das fehlt oder nicht angemeldet (bestätigt) ist."""


def register_checkout(session_id: str, account_id: str, amount_cents: int, room: str | None = None) -> None:
    """Von uns angelegte Checkout-Session dem angemeldeten Konto zuordnen (vor der
    Antwort an den Browser). Nur diese Zuordnung entscheidet später über die Gutschrift.
    room: Raum für die Funnel-Stufe "topup" (optional, entscheidet nichts über Geld)."""
    with _Tx() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO checkout_sessions (session_id, account_id, amount_cents, created_at, room)"
            " VALUES (?, ?, ?, ?, ?)", (session_id, account_id, int(amount_cents), _now(), room),
        )


def checkout_room(session_id: str) -> str | None:
    """Funnel-Raum der Checkout-Session (oder None)."""
    conn = connect()
    try:
        row = conn.execute("SELECT room FROM checkout_sessions WHERE session_id = ?", (session_id,)).fetchone()
        return row["room"] if row and row["room"] else None
    finally:
        conn.close()


def checkout_owner(session_id: str) -> str | None:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT account_id FROM checkout_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        return row["account_id"] if row else None
    finally:
        conn.close()


def session_credited(session_id: str) -> bool:
    conn = connect()
    try:
        return conn.execute(
            "SELECT 1 FROM stripe_sessions WHERE session_id = ?", (session_id,)
        ).fetchone() is not None
    finally:
        conn.close()


def record_stripe_session(session_id: str, amount_cents: int, *,
                          payment_intent: str | None = None,
                          founder_bonus: tuple[int, str] | None = None) -> bool:
    """Bezahlte Checkout-Session gutschreiben. True = neu gutgeschrieben, False = Duplikat.

    Ziel-Konto kommt NUR aus checkout_sessions (von uns bei POST /api/checkout für ein
    angemeldetes Konto angelegt), nie aus Stripe-Metadaten oder der Stripe-Mail.
    Unbekannte Session -> UnknownSessionError, Konto fehlt oder ist nicht bestätigt
    -> UnknownAccountError; in beiden Fällen wird nichts gebucht und kein Konto
    angelegt. Prüfung auf Duplikat und Gutschrift laufen in EINER Transaktion: kein
    doppeltes Guthaben, auch nicht bei gleichzeitiger Wiederzustellung.

    `founder_bonus` = (Prozent, Ende als UTC-ISO) aus billing/founder_bonus.terms(): ist
    das die ERSTE Aufladung des Kontos und wurde die Checkout-Session vor dem Ende angelegt,
    kommen Prozent x Betrag zusätzlich aufs Guthaben (founder_bonus, je Konto einmal).
    """
    if amount_cents <= 0:
        raise ValueError(f"record_stripe_session: amount_cents must be > 0, got {amount_cents}")
    with _Tx() as conn:
        if conn.execute(
            "SELECT 1 FROM stripe_sessions WHERE session_id = ?", (session_id,)
        ).fetchone():
            return False
        own = conn.execute(
            "SELECT account_id, created_at FROM checkout_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        if own is None:
            raise UnknownSessionError(session_id)
        acc = own["account_id"]
        if not conn.execute(
            "SELECT 1 FROM accounts WHERE id = ? AND email_verified_at IS NOT NULL", (acc,)
        ).fetchone():
            raise UnknownAccountError(acc)
        now = _now()
        first = conn.execute(
            "SELECT 1 FROM stripe_sessions WHERE account_id = ? LIMIT 1", (acc,)
        ).fetchone() is None
        conn.execute(
            "INSERT INTO stripe_sessions (session_id, account_id, amount_cents, processed_at,"
            " payment_intent) VALUES (?, ?, ?, ?, ?)",
            (session_id, acc, amount_cents, now, payment_intent or None),
        )
        credit = amount_cents * 10_000  # 1 Cent = 10_000 µEUR
        if founder_bonus is not None and first and _before(own["created_at"], founder_bonus[1]):
            pct = int(founder_bonus[0])
            extra = amount_cents * 10_000 * pct // 100
            cur = conn.execute(
                "INSERT OR IGNORE INTO founder_bonus (account_id, session_id, pct, bonus_ueur, created_at)"
                " VALUES (?, ?, ?, ?, ?)", (acc, session_id, pct, extra, now),
            )
            if cur.rowcount == 1:
                credit += extra
        debt = int(conn.execute("SELECT debt_ueur FROM accounts WHERE id = ?", (acc,)).fetchone()[0])
        offset = min(debt, credit)  # offener Fehlbetrag (Erstattung/Rückbuchung) zuerst
        conn.execute(
            "UPDATE accounts SET balance_ueur = balance_ueur + ?, debt_ueur = debt_ueur - ?,"
            " updated_at = ? WHERE id = ?",
            (credit - offset, offset, now, acc),
        )
    return True


def _before(created_at: str | None, end_iso: str) -> bool:
    """created_at (UTC-ISO aus _now) liegt vor end_iso? Unlesbar -> False (kein Bonus)."""
    try:
        return datetime.fromisoformat(created_at or "") < datetime.fromisoformat(end_iso)
    except (TypeError, ValueError):
        return False


def has_topped_up(account_id: str) -> bool:
    """Hat das Konto je eine Stripe-Aufladung gutgeschrieben bekommen?"""
    conn = connect()
    try:
        return conn.execute(
            "SELECT 1 FROM stripe_sessions WHERE account_id = ? LIMIT 1", (account_id,)
        ).fetchone() is not None
    finally:
        conn.close()


def founder_bonus_row(account_id: str) -> sqlite3.Row | None:
    conn = connect()
    try:
        return conn.execute("SELECT * FROM founder_bonus WHERE account_id = ?", (account_id,)).fetchone()
    finally:
        conn.close()


def note_first_agent_call(account_id: str, room: str) -> bool:
    """Ersten Raum des Kontos mit externem Agenten merken (später ändert nichts). True = neu."""
    with _Tx() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO first_agent_calls (account_id, room, created_at) VALUES (?, ?, ?)",
            (account_id, room, _now()),
        )
        return cur.rowcount == 1


def first_agent_room(account_id: str) -> str | None:
    conn = connect()
    try:
        row = conn.execute("SELECT room FROM first_agent_calls WHERE account_id = ?", (account_id,)).fetchone()
        return row["room"] if row else None
    finally:
        conn.close()


# ----- Tokens ---------------------------------------------------------------
def issue_token(account_id: str, kind: str = "wallet") -> str:
    token = ("vhw_" if kind == "wallet" else "vhr_") + secrets.token_urlsafe(32)
    with _Tx() as conn:
        conn.execute(
            "INSERT INTO tokens (token_hash, account_id, kind, created_at) VALUES (?, ?, ?, ?)",
            (_hash(token), account_id, kind, _now()),
        )
    return token


_LAST_USED_EVERY_S = 3600  # last_used_at höchstens stündlich schreiben (Lesen ohne Schreibsperre)


def account_for_token(token: str | None, kind: str = "wallet") -> str | None:
    """Konto zum Token. Reiner Lesezugriff ohne BEGIN IMMEDIATE (Review 01.10. #7):
    Saldo-Abfragen blockieren keine Abbuchung. last_used_at nur, wenn älter als 1 h."""
    if not token or len(token) > 200:
        return None
    h = _hash(token)
    conn = connect()
    try:
        row = conn.execute(
            "SELECT account_id, last_used_at FROM tokens WHERE token_hash = ? AND kind = ?", (h, kind)
        ).fetchone()
        if row is None:
            return None
        last = row["last_used_at"]
        stale = True
        if last:
            with contextlib.suppress(ValueError):
                stale = (datetime.now(UTC) - datetime.fromisoformat(last)).total_seconds() > _LAST_USED_EVERY_S
        if stale:  # Zeitstempel ist Komfort: nie warten (busy_timeout 0), Sperre -> auslassen
            conn.execute("PRAGMA busy_timeout = 0")
            with contextlib.suppress(sqlite3.OperationalError):
                conn.execute("UPDATE tokens SET last_used_at = ? WHERE token_hash = ?", (_now(), h))
        return row["account_id"]
    finally:
        conn.close()


def verified_account_for_token(token: str | None) -> str | None:
    """Konto zum Wallet-Token, NUR wenn es angemeldet ist (bestätigte Mail). Einzige
    Quelle für "angemeldet" (Produktentscheidung 05.10.): Checkout, /api/me, /api/wallet, Calls."""
    acc = account_for_token(token)
    if acc is None:
        return None
    row = account(acc)
    return acc if row is not None and row["email_verified_at"] else None


def revoke_wallet_token(token: str | None) -> bool:
    """Abmelden: genau dieses Wallet-Token widerrufen (Zeile in tokens löschen, wie
    der Widerruf beim Login). Andere Tokens desselben Kontos (andere Geräte) bleiben. Idempotent: unbekannt/leer -> False, kein Fehler."""
    if not token or len(token) > 200:
        return False
    with _Tx() as conn:
        cur = conn.execute(
            "DELETE FROM tokens WHERE token_hash = ? AND kind = 'wallet'", (_hash(token),)
        )
        return cur.rowcount > 0


# ----- Raum -> Konto ----------------------------------------------------------
DEFAULT_BIND_TTL_S = 86400  # Notdeckel (server.CALL_LEASE_S); das Ende setzt close_room


def bind_room(room: str, account_id: str, mode: str, ttl_seconds: float = DEFAULT_BIND_TTL_S,
              *, now: float | None = None) -> bool:
    """Konto zahlt für diesen Raum, solange der Call läuft: bis zum Call-Ende (close_room),
    `ttl_seconds` ist nur der Notdeckel für ein nie gemeldetes Ende (Produktentscheidung 05.10.: nicht
    mehr fest 1 h, ein Delta-Neustart nach > 1 h belastet weiter dieselbe Wallet).
    Erste Zuordnung gewinnt (True = neu gebunden)."""
    now = time.time() if now is None else now
    with _Tx() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO room_wallets (room, account_id, mode, created_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (room, account_id, mode, _now(), now + float(ttl_seconds)),
        )
        return cur.rowcount == 1


def set_room_creator(room: str, account_id: str) -> bool:
    """Ersteller-Konto des Raums merken (Produktentscheidung 26.10.: Inhaber eines Raums ist IMMER sein
    Ersteller, auch wenn ein Gast mit eigenem Guthaben zahlt). Nur beim Anlegen
    (billing_routes.register_new_room), nie bei /api/room/pay. Erste Zuordnung gewinnt."""
    with _Tx() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO room_creators (room, account_id, created_at) VALUES (?, ?, ?)",
            (room, account_id, _now()),
        )
        return cur.rowcount == 1


def room_creator(room: str) -> str | None:
    """Konto, das den Raum angelegt hat, oder None (anonym erstellt bzw. Operator-Raum)."""
    conn = connect()
    try:
        row = conn.execute("SELECT account_id FROM room_creators WHERE room = ?", (room,)).fetchone()
    finally:
        conn.close()
    return row["account_id"] if row and row["account_id"] else None


def room_binding(room: str, now: float | None = None) -> tuple[str, str, str] | None:
    """(account_id, mode, state) mit state 'active' | 'closed' | 'expired', oder None
    (Raum hat nie einem Konto gehört)."""
    now = time.time() if now is None else now
    conn = connect()
    try:
        row = conn.execute(
            "SELECT account_id, mode, expires_at, closed_at FROM room_wallets WHERE room = ?", (room,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    if row["closed_at"]:
        state = "closed"
    elif row["expires_at"] is None or float(row["expires_at"]) <= now:
        state = "expired"
    else:
        state = "active"
    return row["account_id"], row["mode"], state


def room_wallet(room: str, now: float | None = None) -> tuple[str, str] | None:
    """(account_id, mode) nur für eine AKTIVE Bindung (nicht beendet, nicht abgelaufen)."""
    b = room_binding(room, now)
    return (b[0], b[1]) if b and b[2] == "active" else None


def active_rooms(account_id: str, now: float | None = None) -> list[str]:
    """Räume, die dieses Konto ANGELEGT hat (room_creators; Produktentscheidung 26.10.: Inhaber = Ersteller, nie
    der Zahler) und die jünger als DEFAULT_BIND_TTL_S sind (Notdeckel wie bind_room), z. B. für
    Kanban-Pushes. Beendete Räume filtert der Aufrufer (freetier.room_ended, eigene Datei)."""
    now = time.time() if now is None else now
    since = datetime.fromtimestamp(now - DEFAULT_BIND_TTL_S, UTC).isoformat()
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT room FROM room_creators WHERE account_id = ? AND created_at > ? ORDER BY created_at, room",
            (account_id, since),
        ).fetchall()
    finally:
        conn.close()
    return [r["room"] for r in rows]


def active_room_starts(account_id: str, now: float | None = None) -> list[tuple[str, float]]:
    """Wie active_rooms, mit Anlagezeit (Unix-Sekunden): [(room, created_at)] (verbundene
    Rechner, device_routes.py)."""
    now = time.time() if now is None else now
    since = datetime.fromtimestamp(now - DEFAULT_BIND_TTL_S, UTC).isoformat()
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT room, created_at FROM room_creators WHERE account_id = ? AND created_at > ?"
            " ORDER BY created_at, room",
            (account_id, since),
        ).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        try:
            ts = datetime.fromisoformat(str(r["created_at"])).timestamp()
        except ValueError:
            ts = 0.0
        out.append((r["room"], ts))
    return out


def close_room(room: str) -> bool:
    """Call-Ende: Bindung schließen, danach zahlt das Konto für diesen Raum nichts mehr."""
    with _Tx() as conn:
        cur = conn.execute(
            "UPDATE room_wallets SET closed_at = ? WHERE room = ? AND closed_at IS NULL", (_now(), room)
        )
        return cur.rowcount == 1


# ----- Abbuchung --------------------------------------------------------------
def charge(account_id: str, ueur: int, *, room: str, mode: str, usd: float) -> int:
    """`ueur` vom Konto abziehen (Saldo nie unter 0), Buchung protokollieren, neuen Saldo liefern."""
    ueur = max(0, int(ueur))
    with _Tx() as conn:
        row = conn.execute(
            "SELECT balance_ueur FROM accounts WHERE id = ?", (account_id,)
        ).fetchone()
        if row is None:
            return 0
        old = int(row["balance_ueur"])
        new = max(0, old - ueur)
        now = _now()
        conn.execute(
            "UPDATE accounts SET balance_ueur = ?, updated_at = ? WHERE id = ?", (new, now, account_id)
        )
        conn.execute(
            "INSERT INTO usage (account_id, room, mode, usd, charge_ueur, balance_after_ueur, ts)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (account_id, room, mode, float(usd), old - new, new, now),  # tatsächlich abgezogen
        )
        return new


class InsufficientWalletError(Exception):
    """Guthaben reicht nicht für die Buchung (charge_wallet_only bucht dann nichts)."""

    def __init__(self, need_ueur: int, have_ueur: int) -> None:
        super().__init__(f"need {need_ueur} have {have_ueur}")
        self.need_ueur = need_ueur
        self.have_ueur = have_ueur


def charge_wallet_only(account_id: str, ueur: int, *, room: str, mode: str, usd: float) -> int:
    """Wie charge(), aber fail-closed: reicht der Saldo nicht für den GANZEN Betrag,
    wird nichts gebucht (InsufficientWalletError). Nur Guthaben, nie der Gratis-Topf
    (freetier wird hier nie angefasst). Liefert den neuen Saldo."""
    ueur = max(0, int(ueur))
    with _Tx() as conn:
        row = conn.execute("SELECT balance_ueur FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if row is None:
            raise InsufficientWalletError(ueur, 0)
        old = int(row["balance_ueur"])
        if ueur > old or old <= 0:
            raise InsufficientWalletError(ueur, old)
        new = old - ueur
        now = _now()
        conn.execute("UPDATE accounts SET balance_ueur = ?, updated_at = ? WHERE id = ?",
                     (new, now, account_id))
        conn.execute(
            "INSERT INTO usage (account_id, room, mode, usd, charge_ueur, balance_after_ueur, ts)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (account_id, room, mode, float(usd), ueur, new, now),
        )
        return new


# ----- Erstattung / Rückbuchung -------------------------------------------------
def reverse_payment(
    payment_intent: str, key: str, kind: str, cents: int, *, cumulative: bool = False
) -> dict:
    """Erstattung (`kind`='refund') oder Rückbuchung ('dispute') vom Konto abziehen.

    `key` macht die Buchung idempotent (Wiederzustellung = keine zweite Abbuchung).
    `cents` ist der Betrag, den DIESE Buchung zurücknimmt; mit `cumulative=True` die
    Gesamtsumme dieser Art (Stripe meldet bei charge.refunded `amount_refunded`
    kumuliert), abgezogen wird dann nur der Zuwachs. Immer gedeckelt auf das, was
    von der Session noch nicht zurückgenommen wurde. Der Saldo fällt nie unter 0;
    der nicht gedeckte Teil wird in reversals.shortfall_ueur vermerkt und als Schuld
    (accounts.debt_ueur) bei der nächsten Gutschrift abgezogen.
    Ergebnis: {'status': 'reversed'|'duplicate'|'unknown_payment'|'nothing', ...}.
    """
    with _Tx() as conn:
        if conn.execute("SELECT 1 FROM reversals WHERE key = ?", (key,)).fetchone():
            return {"status": "duplicate"}
        s = conn.execute(
            "SELECT session_id, account_id, amount_cents FROM stripe_sessions WHERE payment_intent = ?",
            (payment_intent,),
        ).fetchone()
        if s is None:
            return {"status": "unknown_payment"}
        done = conn.execute(
            "SELECT COALESCE(SUM(cents), 0) FROM reversals WHERE session_id = ?", (s["session_id"],)
        ).fetchone()[0]
        if cumulative:
            same = conn.execute(
                "SELECT COALESCE(SUM(cents), 0) FROM reversals WHERE session_id = ? AND kind = ?",
                (s["session_id"], kind),
            ).fetchone()[0]
            cents = int(cents) - int(same)
        cents = max(0, min(int(cents), int(s["amount_cents"]) - int(done)))
        want = cents * 10_000
        fb = conn.execute("SELECT bonus_ueur FROM founder_bonus WHERE session_id = ?",
                          (s["session_id"],)).fetchone()
        if fb is not None and int(s["amount_cents"]) > 0:  # Gründer-Bonus anteilig mit zurück
            want += int(fb["bonus_ueur"]) * cents // int(s["amount_cents"])
        bal = conn.execute(
            "SELECT balance_ueur FROM accounts WHERE id = ?", (s["account_id"],)
        ).fetchone()
        have = int(bal["balance_ueur"]) if bal else 0
        debited = min(have, want)
        shortfall = want - debited
        now = _now()
        conn.execute(
            "INSERT INTO reversals (key, session_id, kind, cents, debited_ueur, shortfall_ueur, ts)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (key, s["session_id"], kind, cents, debited, shortfall, now),
        )
        if debited or shortfall:
            conn.execute(
                "UPDATE accounts SET balance_ueur = balance_ueur - ?, debt_ueur = debt_ueur + ?,"
                " updated_at = ? WHERE id = ?",
                (debited, shortfall, now, s["account_id"]),
            )
        return {"status": "reversed" if cents else "nothing", "account_id": s["account_id"],
                "cents": cents, "debited_ueur": debited, "shortfall_ueur": shortfall}



# ----- Magic-Link-Login ---------------------------------------------------------
LOGIN_TTL_S = 15 * 60


def _token_hash_or_none(token: str | None) -> str | None:
    return _hash(token) if token and len(token) <= 200 else None


def create_login_link(email: str, *, requester_token: str | None = None,
                      ttl_seconds: float = LOGIN_TTL_S, now: float | None = None) -> tuple[str, str]:
    """Einmal-Token für einen Login-Link an `email` plus login_nonce für den
    anfordernden Browser; von beiden wird nur der Hash gespeichert.
    requester_token = Wallet-Token des anfordernden Browsers (X-Wallet-Token); nur
    dieses Wallet darf beim Einlösen verknüpft werden (Login-CSRF, PR #93).
    Liefert (token, nonce): token geht in die Mail, nonce in die POST-Antwort."""
    nonce = "vhn_" + secrets.token_urlsafe(32)
    token = _insert_login_link(email, requester_hash=_token_hash_or_none(requester_token),
                               nonce_hash=_hash(nonce), ttl_seconds=ttl_seconds, now=now)
    return token, nonce


def create_login_link_for_nonce(email: str, *, nonce_hash: str, requester_hash: str | None,
                                ttl_seconds: float = LOGIN_TTL_S, now: float | None = None) -> str:
    """Login-Link wie create_login_link, aber für eine schon ausgegebene login_nonce
    (OAuth: die Nonce ging bei /api/auth/<p>/start an den Browser, der Link entsteht
    erst im Callback). Eingelöst wird er unverändert über consume_login_link."""
    return _insert_login_link(email, requester_hash=requester_hash, nonce_hash=nonce_hash,
                              ttl_seconds=ttl_seconds, now=now)


def _insert_login_link(email: str, *, requester_hash: str | None, nonce_hash: str,
                       ttl_seconds: float, now: float | None) -> str:
    now = time.time() if now is None else now
    token = "vhl_" + secrets.token_urlsafe(32)
    with _Tx() as conn:
        conn.execute("DELETE FROM login_links WHERE expires_at < ?", (now - 86400,))
        conn.execute(
            "INSERT INTO login_links (token_hash, email, created_at, expires_at, requester_hash, nonce_hash)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (_hash(token), normalize_email(email), now, now + float(ttl_seconds),
             requester_hash, nonce_hash),
        )
    return token


class LoginLink(NamedTuple):
    """Ergebnis von consume_login_link.
    status 'ok'               Link verbraucht, Login durchführen.
    status 'confirm_required' Link NICHT verbraucht: Nonce fehlt/falsch und kein
                              confirm. Nur email (für die Maske) ist gesetzt."""
    status: str
    email: str
    requester_hash: str | None = None


def consume_login_link(token: str | None, *, nonce: str | None = None, confirm: bool = False,
                       now: float | None = None) -> LoginLink | None:
    """Token einlösen. None = unbekannt, abgelaufen oder schon benutzt.

    Rest-Login-CSRF (Re-Review PR #93): ein Link, den ein Angreifer an SEINE Adresse
    angefordert und dem Opfer geschickt hat, darf einen Browser nicht still in das
    Angreiferkonto schalten. Deshalb:
      - passende login_nonce (= derselbe Browser hat angefordert) -> 'ok', mit
        requester_hash (Wallet-Verknüpfung nach den Regeln in login_verified_email);
      - sonst ohne confirm -> 'confirm_required', Link bleibt gültig;
      - sonst mit confirm (Login auf anderem Gerät, Nutzer hat die Adresse
        bestätigt) -> 'ok' OHNE requester_hash: ein Wallet des einlösenden
        Browsers wird dann nie verknüpft."""
    if not token or len(token) > 200:
        return None
    now = time.time() if now is None else now
    with _Tx() as conn:
        row = conn.execute(
            "SELECT email, expires_at, used_at, requester_hash, nonce_hash FROM login_links"
            " WHERE token_hash = ?",
            (_hash(token),),
        ).fetchone()
        if row is None or row["used_at"] is not None or float(row["expires_at"]) <= now:
            return None
        nonce_hash = _token_hash_or_none(nonce)
        same_browser = bool(nonce_hash and row["nonce_hash"]
                            and hmac.compare_digest(nonce_hash, row["nonce_hash"]))
        if not same_browser and not confirm:
            return LoginLink("confirm_required", row["email"])
        conn.execute("UPDATE login_links SET used_at = ? WHERE token_hash = ?", (now, _hash(token)))
        return LoginLink("ok", row["email"], row["requester_hash"] if same_browser else None)


def login_verified_email(email: str) -> tuple[str, str]:
    """(account_id, Wallet-Token), siehe login_verified_email_ex."""
    acc, wallet, _created = login_verified_email_ex(email)
    return acc, wallet


def has_verified_account(email: str) -> bool:
    """Gibt es zu der Adresse schon ein bestätigtes Konto? (Login-Mail: erster Link
    bestätigt die Adresse und legt das Konto an, Text entsprechend.)"""
    conn = connect()
    try:
        return conn.execute("SELECT 1 FROM accounts WHERE email = ? AND email_verified_at IS NOT NULL",
                            (normalize_email(email),)).fetchone() is not None
    finally:
        conn.close()


def login_verified_email_ex(email: str) -> tuple[str, str, bool]:
    """Login mit einer gerade BESTÄTIGTEN Adresse (Magic-Link, Google oder GitHub).

    Liefert (account_id, neues Wallet-Token) für das Konto, dem diese Adresse
    bestätigt gehört; gibt es keins, entsteht ein neues, sofort bestätigtes Konto.
    Seit 05.10.2026 (Aufladen nur mit Login) gibt es keine anonymen Wallets mehr:
    ein Wallet dieses Browsers wird nie verknüpft oder überführt, Konten ohne
    bestätigte Adresse werden nie übernommen. Jeder Login widerruft verbliebene
    Recovery-Codes (Altbestand); Wallet-Tokens anderer Geräte bleiben angemeldet.
    Liefert (account_id, Wallet-Token, created): created = Konto ist gerade neu entstanden
    (Willkommens-Mail, Produktentscheidung 20.10.).
    """
    email = normalize_email(email)
    wallet = "vhw_" + secrets.token_urlsafe(32)
    created = False
    with _Tx() as conn:
        now = _now()
        row = conn.execute(
            "SELECT id FROM accounts WHERE email = ? AND email_verified_at IS NOT NULL", (email,)
        ).fetchone()
        if row:
            target = row["id"]
        else:
            created = True
            target = _new_account(conn, email)
            conn.execute(
                "UPDATE accounts SET email_verified_at = ?, updated_at = ? WHERE id = ?",
                (now, now, target),
            )
        conn.execute("DELETE FROM tokens WHERE account_id = ? AND kind != 'wallet'", (target,))
        conn.execute(
            "INSERT INTO tokens (token_hash, account_id, kind, created_at) VALUES (?, ?, ?, ?)",
            (_hash(wallet), target, "wallet", now),
        )
    return target, wallet, created


# ----- OAuth (Google/GitHub, oauth_routes.py) ----------------------------------
OAUTH_STATE_TTL_S = 10 * 60


class OAuthState(NamedTuple):
    provider: str
    code_verifier: str
    next_path: str
    nonce_hash: str
    requester_hash: str | None


def create_oauth_state(provider: str, next_path: str, *, requester_token: str | None = None,
                       ttl_seconds: float = OAUTH_STATE_TTL_S,
                       now: float | None = None) -> tuple[str, str, str]:
    """Neuer OAuth-Ablauf: liefert (state, login_nonce, code_verifier).
    Gespeichert werden state und Nonce nur als Hash; der PKCE-Verifier muss im
    Klartext bleiben (er geht beim Code-Tausch an den Anbieter) und wird mit dem
    state beim Callback gelöscht."""
    now = time.time() if now is None else now
    state = secrets.token_urlsafe(32)
    nonce = "vhn_" + secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)  # 86 Zeichen, RFC 7636: 43..128
    with _Tx() as conn:
        conn.execute("DELETE FROM oauth_states WHERE expires_at < ?", (now,))
        conn.execute(
            "INSERT INTO oauth_states (state_hash, provider, code_verifier, next_path, nonce_hash,"
            " requester_hash, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (_hash(state), provider, verifier, next_path, _hash(nonce),
             _token_hash_or_none(requester_token), now, now + float(ttl_seconds)),
        )
    return state, nonce, verifier


def consume_oauth_state(provider: str, state: str | None, *,
                        now: float | None = None) -> OAuthState | None:
    """state einlösen: einmalig (wird immer gelöscht), nur für denselben Anbieter,
    nur vor Ablauf. None = unbekannt, benutzt, abgelaufen oder falscher Anbieter."""
    if not state or len(state) > 200:
        return None
    now = time.time() if now is None else now
    with _Tx() as conn:
        row = conn.execute(
            "SELECT provider, code_verifier, next_path, nonce_hash, requester_hash, expires_at"
            " FROM oauth_states WHERE state_hash = ?", (_hash(state),),
        ).fetchone()
        if row is None:
            return None
        conn.execute("DELETE FROM oauth_states WHERE state_hash = ?", (_hash(state),))
        if float(row["expires_at"]) <= now or row["provider"] != provider:
            return None
        return OAuthState(row["provider"], row["code_verifier"], row["next_path"],
                          row["nonce_hash"], row["requester_hash"])


def record_oauth_identity(provider: str, subject: str, email: str) -> None:
    """Anbieter-ID zur bestätigten Adresse vermerken (letzte gewinnt)."""
    now = _now()
    with _Tx() as conn:
        conn.execute(
            "INSERT INTO oauth_identities (provider, subject, email, created_at, last_login_at)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT(provider, subject) DO UPDATE SET"
            " email = excluded.email, last_login_at = excluded.last_login_at",
            (provider, str(subject), normalize_email(email), now, now),
        )


# ----- Konto-Mails (Produktentscheidung 20.10.) ----------------------------------------------
def claim_mail(key: str, kind: str, account_id: str | None) -> bool:
    """Anlass `key` für genau eine Mail beanspruchen. True = diese Stelle verschickt sie,
    False = schon verschickt/in Arbeit (Webhook-Wiederholung, Doppelklick)."""
    with _Tx() as conn:
        cur = conn.execute("INSERT OR IGNORE INTO mail_log (key, kind, account_id, claimed_at)"
                           " VALUES (?, ?, ?, ?)", (key, kind, account_id, _now()))
        return cur.rowcount == 1


def release_mail(key: str) -> None:
    """Versand fehlgeschlagen: Anlass wieder freigeben (nächster Versuch darf senden)."""
    with _Tx() as conn:
        conn.execute("DELETE FROM mail_log WHERE key = ?", (key,))


def mail_claimed(key: str) -> bool:
    """Anlass `key` schon verschickt/in Arbeit (mail_log-Zeile vorhanden)? Nur lesen."""
    conn = connect()
    try:
        return conn.execute("SELECT 1 FROM mail_log WHERE key = ?", (key,)).fetchone() is not None
    finally:
        conn.close()


def account_mail_target(account_id: str) -> tuple[str, str | None] | None:
    """(bestätigte Adresse, gemerkte Sprache) des Kontos oder None (kein bestätigtes Konto)."""
    conn = connect()
    try:
        row = conn.execute("SELECT email, lang FROM accounts WHERE id = ? AND email_verified_at IS NOT NULL",
                           (account_id,)).fetchone()
    finally:
        conn.close()
    if row is None or not row["email"]:
        return None
    return row["email"], row["lang"]


def stripe_session_row(session_id: str) -> sqlite3.Row | None:
    conn = connect()
    try:
        return conn.execute("SELECT session_id, account_id, amount_cents, processed_at FROM stripe_sessions"
                            " WHERE session_id = ?", (session_id,)).fetchone()
    finally:
        conn.close()


def session_reversed(session_id: str) -> bool:
    """Gibt es zu der Session schon eine Erstattung/Rückbuchung?"""
    conn = connect()
    try:
        return conn.execute("SELECT 1 FROM reversals WHERE session_id = ? AND cents > 0",
                            (session_id,)).fetchone() is not None
    finally:
        conn.close()


# ----- Manuelle Gutschrift (Owner/Admin, POST /api/admin/credit) -------------------
class AdminCreditError(Exception):
    """Gutschrift abgelehnt; code: unknown_account | daily_cap | conflict."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def admin_credit(request_id: str, *, admin_account_id: str, target_account_id: str, amount_cents: int,
                 reason: str, ip: str, daily_cap_cents: int, now: datetime | None = None) -> tuple[sqlite3.Row, bool]:
    """Gutschrift `amount_cents` auf ein BESTÄTIGTES Konto, idempotent je request_id.
    Liefert (Audit-Zeile, neu). Gleiche request_id mit gleichen Daten -> (alte Zeile, False),
    mit anderen Daten -> AdminCreditError('conflict'). Tagesdeckel (UTC-Tag, alle Admins
    zusammen) und Gutschrift laufen in EINER Transaktion. Offener Fehlbetrag (debt_ueur)
    wird wie bei der Aufladung zuerst verrechnet."""
    if not isinstance(amount_cents, int) or isinstance(amount_cents, bool) or amount_cents <= 0:
        raise ValueError("amount_cents must be a positive int")
    now = now or datetime.now(UTC)
    with _Tx() as conn:
        old = conn.execute("SELECT * FROM admin_credits WHERE request_id = ?", (request_id,)).fetchone()
        if old is not None:
            same = (old["admin_account_id"] == admin_account_id and old["target_account_id"] == target_account_id
                    and int(old["amount_cents"]) == amount_cents and old["reason"] == reason)
            if not same:
                raise AdminCreditError("conflict")
            return old, False
        if not conn.execute("SELECT 1 FROM accounts WHERE id = ? AND email_verified_at IS NOT NULL",
                            (target_account_id,)).fetchone():
            raise AdminCreditError("unknown_account")
        day0 = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        used = int(conn.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM admin_credits WHERE created_at >= ?",
                                (day0,)).fetchone()[0])
        if used + amount_cents > daily_cap_cents:
            raise AdminCreditError("daily_cap")
        credit = amount_cents * 10_000
        debt = int(conn.execute("SELECT debt_ueur FROM accounts WHERE id = ?", (target_account_id,)).fetchone()[0])
        offset = min(debt, credit)
        ts = now.astimezone(UTC).isoformat()
        conn.execute("UPDATE accounts SET balance_ueur = balance_ueur + ?, debt_ueur = debt_ueur - ?,"
                     " updated_at = ? WHERE id = ?", (credit - offset, offset, ts, target_account_id))
        bal = int(conn.execute("SELECT balance_ueur FROM accounts WHERE id = ?",
                               (target_account_id,)).fetchone()[0])
        conn.execute("INSERT INTO admin_credits (request_id, admin_account_id, target_account_id, amount_cents,"
                     " reason, ip, created_at, balance_after_ueur) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (request_id, admin_account_id, target_account_id, amount_cents, reason, ip, ts, bal))
        row = conn.execute("SELECT * FROM admin_credits WHERE request_id = ?", (request_id,)).fetchone()
    return row, True


def account_id_for_email(email: str) -> str | None:
    """Bestätigtes Konto zu einer Adresse (nur für den Admin-Pfad)."""
    conn = connect()
    try:
        row = conn.execute("SELECT id FROM accounts WHERE email = ? AND email_verified_at IS NOT NULL",
                           (normalize_email(email),)).fetchone()
    finally:
        conn.close()
    return row["id"] if row else None
