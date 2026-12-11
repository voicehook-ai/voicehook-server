"""Verbundene Rechner (Hausmeister der voicehook-agent CLI, Produktentscheidung 28.10.2026).

Ein Rechner wird EINMAL mit dem Konto verbunden, wie das Anmelden in einer App (OAuth-Device-
Flow): die CLI holt einen Kopplungscode (POST /api/device/start), der angemeldete Inhaber
öffnet /device?code=<user_code> und klickt "Erlauben", die CLI holt dann genau einmal ihren
Rechner-Schlüssel ab (POST /api/device/poll). Nie pro Call, nie ein Schlüssel, den ein Kunde
selbst erzeugt oder kopiert (harte Produktregel).

Gespeichert (kanban.sqlite, 0600, wie agent_keys): je Kopplung nur der SHA-256 des
device_code, der Anzeige-Code, der Rechnername, Zustand und Ablauf; je verbundenem Rechner nur
der SHA-256 des Schlüssels (`vhdv_`), Name, Konto, erstellt, zuletzt genutzt. Klartexte stehen
genau einmal in einer Antwort, nie im Log, nie in der Datenbank. Trennen löscht die Zeile:
der Schlüssel ist sofort tot (401).
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
from typing import Any

log = logging.getLogger("agent.device")

TOKEN_PREFIX = "vhdv_"
NAME_MAX = 40
CODE_TTL_S = 600          # Kopplungscode gültig (expires_in)
POLL_INTERVAL_S = 5       # Empfehlung an die CLI (interval)
POLL_MIN_GAP_S = 2.0      # schneller abfragen -> 429 slow_down
USER_CODE_LEN = 8
# gut lesbar, ohne 0/O, 1/I/L, 5/S, 8/B
USER_ALPHABET = "ACDEFGHJKMNPQRTUVWXY2345679"
DONE_KEEP_S = 3600        # erledigte/abgelaufene Kopplungen so lange behalten (410 statt 404)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS device_pairing (
  code_hash TEXT PRIMARY KEY, user_code TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  status TEXT NOT NULL, account TEXT, device_id TEXT, created_at REAL NOT NULL,
  expires_at REAL NOT NULL, last_poll REAL);
CREATE TABLE IF NOT EXISTS device_token (
  id TEXT PRIMARY KEY, account TEXT NOT NULL, name TEXT NOT NULL, hash TEXT NOT NULL UNIQUE,
  created_at REAL NOT NULL, last_used REAL);
CREATE INDEX IF NOT EXISTS device_token_acct ON device_token(account);
"""


def _conn():
    from . import kanban_store as ks  # noqa: PLC0415  (gleiche Datei kanban.sqlite, 0600)

    c = ks.connect()
    c.executescript(_SCHEMA)
    return c


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def clean_name(raw: object) -> str:
    """Rechnername: eine Zeile, 1-40 Zeichen, ohne '|' (Relay-Label). Sonst ValueError."""
    name = " ".join(raw.split()) if isinstance(raw, str) else ""
    if not name or len(name) > NAME_MAX or "|" in name or any(ord(ch) < 32 for ch in name):
        raise ValueError(f"name: 1-{NAME_MAX} characters, one line, no '|'")
    return name


def norm_user_code(raw: object) -> str:
    """Eingabe des Anzeige-Codes: Gross/klein, Bindestrich und Leerzeichen egal."""
    s = "".join(ch for ch in str(raw or "").upper() if ch.isalnum())
    return s if len(s) == USER_CODE_LEN and all(ch in USER_ALPHABET for ch in s) else ""


def _purge(c: Any, now: float) -> None:
    c.execute("DELETE FROM device_pairing WHERE expires_at < ?", (now - DONE_KEEP_S,))


# ---- Kopplung ------------------------------------------------------------------------------ #
def start(name: str, *, now: float | None = None) -> dict:
    """Neue Kopplung -> {device_code, user_code, expires_in, interval} (Klartexte genau einmal)."""
    now = time.time() if now is None else now
    device_code = secrets.token_urlsafe(32)
    c = _conn()
    try:
        _purge(c, now)
        for _ in range(8):
            user_code = "".join(secrets.choice(USER_ALPHABET) for _ in range(USER_CODE_LEN))
            try:
                c.execute("INSERT INTO device_pairing(code_hash, user_code, name, status, created_at, expires_at) "
                          "VALUES (?,?,?,?,?,?)", (_hash(device_code), user_code, name, "pending", now, now + CODE_TTL_S))
                break
            except Exception as e:  # noqa: BLE001  (sehr seltene Kollision des Anzeige-Codes)
                if "UNIQUE" not in str(e):
                    raise
        else:
            raise RuntimeError("no free user code")
    finally:
        c.close()
    log.info("device pairing started")
    return {"device_code": device_code, "user_code": user_code, "expires_in": CODE_TTL_S,
            "interval": POLL_INTERVAL_S}


def pairing_info(user_code: str, *, now: float | None = None) -> dict | None:
    """Für die Seite /device: {name, status} ("pending"|"approved"|"denied"|"expired"|"done")."""
    now = time.time() if now is None else now
    code = norm_user_code(user_code)
    if not code:
        return None
    c = _conn()
    try:
        r = c.execute("SELECT * FROM device_pairing WHERE user_code = ?", (code,)).fetchone()
    finally:
        c.close()
    if r is None:
        return None
    st = r["status"]
    if st == "pending" and r["expires_at"] <= now:
        st = "expired"
    return {"name": r["name"], "status": st, "expires_at": r["expires_at"]}


def decide(user_code: str, account: str, allow: bool, *, now: float | None = None) -> str:
    """Inhaber erlaubt/lehnt ab. -> "approved"|"denied" oder Fehler "unknown"|"expired"|"used"."""
    now = time.time() if now is None else now
    code = norm_user_code(user_code)
    if not code:
        return "unknown"
    c = _conn()
    try:
        r = c.execute("SELECT * FROM device_pairing WHERE user_code = ?", (code,)).fetchone()
        if r is None:
            return "unknown"
        if r["status"] != "pending":
            return "used"
        if r["expires_at"] <= now:
            return "expired"
        st = "approved" if allow else "denied"
        n = c.execute("UPDATE device_pairing SET status = ?, account = ? WHERE code_hash = ? AND status = 'pending'",
                      (st, account if allow else None, r["code_hash"])).rowcount
    finally:
        c.close()
    if n != 1:
        return "used"
    log.info("device pairing %s", st)   # nur Metadaten: kein Code, kein Konto, kein Name
    return st


def poll(device_code: str, *, now: float | None = None) -> tuple[str, dict | None]:
    """CLI fragt ab -> ("pending"|"slow_down"|"denied"|"expired"|"unknown", None) oder
    ("approved", {device_token, account, id}) genau EINMAL; danach "expired"."""
    now = time.time() if now is None else now
    if not isinstance(device_code, str) or not device_code or len(device_code) > 200:
        return "unknown", None
    c = _conn()
    try:
        h = _hash(device_code)
        r = c.execute("SELECT * FROM device_pairing WHERE code_hash = ?", (h,)).fetchone()
        if r is None:
            return "unknown", None
        if r["status"] == "done":
            return "expired", None
        if r["status"] == "denied":
            return "denied", None
        if r["expires_at"] <= now:
            return "expired", None
        if r["status"] == "pending":
            if r["last_poll"] is not None and now - r["last_poll"] < POLL_MIN_GAP_S:
                return "slow_down", None
            c.execute("UPDATE device_pairing SET last_poll = ? WHERE code_hash = ?", (now, h))
            return "pending", None
        # approved: Schlüssel genau einmal ausgeben (Zeile wird atomar auf done gesetzt)
        if c.execute("UPDATE device_pairing SET status = 'done' WHERE code_hash = ? AND status = 'approved'",
                     (h,)).rowcount != 1:
            return "expired", None
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        did = secrets.token_hex(8)
        c.execute("INSERT INTO device_token(id, account, name, hash, created_at) VALUES (?,?,?,?,?)",
                  (did, r["account"], r["name"], _hash(token), now))
        c.execute("UPDATE device_pairing SET device_id = ? WHERE code_hash = ?", (did, h))
        acc = r["account"]
    finally:
        c.close()
    log.info("device connected id=%s", did)
    return "approved", {"device_token": token, "account": acc, "id": did}


# ---- verbundene Rechner -------------------------------------------------------------------- #
def _view(r: Any) -> dict:
    return {"id": r["id"], "name": r["name"], "created_at": r["created_at"], "last_used": r["last_used"]}


def list_devices(account: str) -> list[dict]:
    c = _conn()
    try:
        return [_view(r) for r in c.execute(
            "SELECT * FROM device_token WHERE account = ? ORDER BY created_at", (account,))]
    finally:
        c.close()


def revoke(account: str, did: str) -> bool:
    c = _conn()
    try:
        n = c.execute("DELETE FROM device_token WHERE account = ? AND id = ?", (account, did)).rowcount
    finally:
        c.close()
    if n:
        log.info("device revoked id=%s", did)
    return n == 1


def delete_account(account: str) -> int:
    c = _conn()
    try:
        return c.execute("DELETE FROM device_token WHERE account = ?", (account,)).rowcount
    finally:
        c.close()


def lookup(token: str, *, now: float | None = None) -> dict | None:
    """{id, account, name} zum Klartext-Schlüssel, sonst None; setzt last_used (höchstens alle
    60 s geschrieben). Ein Schlüssel eines gelöschten Kontos gilt nicht."""
    from .billing import db  # noqa: PLC0415

    if not isinstance(token, str) or not token.startswith(TOKEN_PREFIX) or len(token) > 200:
        return None
    now = time.time() if now is None else now
    c = _conn()
    try:
        r = c.execute("SELECT * FROM device_token WHERE hash = ?", (_hash(token),)).fetchone()
        if r is None:
            return None
        if r["last_used"] is None or now - r["last_used"] > 60:
            c.execute("UPDATE device_token SET last_used = ? WHERE id = ?", (now, r["id"]))
    finally:
        c.close()
    if db.account(r["account"]) is None:
        return None
    return {"id": r["id"], "account": r["account"], "name": r["name"]}


def alive(did: str, account: str) -> bool:
    """Rechner `did` gehört (noch) zu `account`? (Widerruf je Inhaber-Aktion, agent_keys.key_alive)."""
    c = _conn()
    try:
        return c.execute("SELECT 1 FROM device_token WHERE id = ? AND account = ?",
                         (did, account)).fetchone() is not None
    finally:
        c.close()


def exists(did: str) -> bool:
    c = _conn()
    try:
        return c.execute("SELECT 1 FROM device_token WHERE id = ?", (did,)).fetchone() is not None
    finally:
        c.close()


def mask_account(account: str) -> str:
    """account_hint: maskierte E-Mail des Kontos (billing_routes.mask_email), sonst "***"."""
    from . import billing_routes  # noqa: PLC0415
    from .billing import db  # noqa: PLC0415

    try:
        row = db.account(account)
        return (billing_routes.mask_email(str(row["email"] or "")) if row else None) or "***"
    except Exception:  # noqa: BLE001
        return "***"
