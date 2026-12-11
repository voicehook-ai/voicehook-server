"""Telefonnummer bestätigen (Agent ruft mich an, Teil 1 von 5, Produktentscheidung 18.10.2026).

Standard: Code per SMS. Fallback: "SMS kommt nicht an, bitte anrufen" = Rückruf, der den
Code ansagt; frühestens CALL_FALLBACK_AFTER_S (60 s) nach dem letzten SMS-Versand.
Höchstens MAX_SENDS_PER_DAY (3) Versand-Versuche je Konto in 24 h, SMS und Anruf
zusammen. Codes nur als Hash, CODE_TTL_S gültig, MAX_CHECK_ATTEMPTS Eingaben je Code.

Versand ist steckbar (set_sender) und in dieser Phase NICHT angeschlossen: ohne Sender
antwortet send_code mit 'not_available' und speichert nichts. Der echte Anbieter kommt
mit der Telefonie-Phase. Nie Nummern oder Codes im Klartext ins Log.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

from . import db
from .phone import mask_phone

logger = logging.getLogger("voicehook.phone")

CHANNELS = ("sms", "call")
MAX_SENDS_PER_DAY = 3
CALL_FALLBACK_AFTER_S = 60
CODE_TTL_S = 10 * 60
MAX_CHECK_ATTEMPTS = 5
CODE_DIGITS = 6
KEEP_S = 7 * 86400

# sender(channel, e164, code) -> None; wirft bei Fehlschlag.
Sender = Callable[[str, str, str], None]
_SENDER: Sender | None = None
_LOCK = threading.Lock()


class VerifyError(Exception):
    """Grund als code: no_phone, already_verified, not_available, daily_limit, too_early,
    send_failed, no_code, expired, too_many_attempts, wrong_code, bad_channel."""

    def __init__(self, code: str, **extra: object) -> None:
        super().__init__(code)
        self.code = code
        self.extra = extra


def set_sender(sender: Sender | None) -> None:
    global _SENDER
    with _LOCK:
        _SENDER = sender


def available() -> bool:
    return _SENDER is not None


def _hash(account_id: str, e164: str, code: str) -> str:
    return hashlib.sha256(f"vh-phone|{account_id}|{e164}|{code}".encode()).hexdigest()


def _phone(conn, account_id: str) -> tuple[str | None, bool]:  # noqa: ANN001
    row = conn.execute("SELECT phone_e164, phone_verified_at FROM accounts WHERE id = ?",
                       (account_id,)).fetchone()
    if row is None or not row["phone_e164"]:
        return None, False
    return row["phone_e164"], bool(row["phone_verified_at"])


def state(account_id: str, *, now: float | None = None) -> dict:
    """Für die Kontoseite: Versand möglich?, Rest heute, ab wann der Rückruf geht."""
    now = time.time() if now is None else now
    conn = db.connect()
    try:
        sends = conn.execute(
            "SELECT channel, created_at FROM phone_verifications WHERE account_id = ? AND created_at > ?"
            " ORDER BY created_at DESC", (account_id, now - 86400)).fetchall()
    finally:
        conn.close()
    last_sms = next((float(r["created_at"]) for r in sends if r["channel"] == "sms"), None)
    call_in = None
    if last_sms is not None and now - last_sms < CODE_TTL_S:
        call_in = max(0, int(round(CALL_FALLBACK_AFTER_S - (now - last_sms))))
    return {"verify_available": available(), "sends_left_today": max(0, MAX_SENDS_PER_DAY - len(sends)),
            "max_sends_per_day": MAX_SENDS_PER_DAY, "call_fallback_after_s": CALL_FALLBACK_AFTER_S,
            "call_fallback_in_s": call_in}


def send_code(account_id: str, channel: str, *, now: float | None = None) -> dict:
    """Code erzeugen und über den Sender schicken. Zählt nur bei erfolgreichem Versand."""
    if channel not in CHANNELS:
        raise VerifyError("bad_channel")
    now = time.time() if now is None else now
    code = "".join(secrets.choice("0123456789") for _ in range(CODE_DIGITS))
    with db._Tx() as conn:
        e164, verified = _phone(conn, account_id)
        if e164 is None:
            raise VerifyError("no_phone")
        if verified:
            raise VerifyError("already_verified")
        sender = _SENDER
        if sender is None:
            raise VerifyError("not_available")
        conn.execute("DELETE FROM phone_verifications WHERE account_id = ? AND created_at < ?",
                     (account_id, now - KEEP_S))
        n = conn.execute("SELECT COUNT(*) FROM phone_verifications WHERE account_id = ? AND created_at > ?",
                         (account_id, now - 86400)).fetchone()[0]
        if n >= MAX_SENDS_PER_DAY:
            raise VerifyError("daily_limit")
        if channel == "call":
            last = conn.execute(
                "SELECT MAX(created_at) FROM phone_verifications WHERE account_id = ? AND channel = 'sms'"
                " AND phone_e164 = ? AND created_at > ?", (account_id, e164, now - CODE_TTL_S)).fetchone()[0]
            if last is None:
                raise VerifyError("too_early", retry_in_s=CALL_FALLBACK_AFTER_S)
            wait = CALL_FALLBACK_AFTER_S - (now - float(last))
            if wait > 0:
                raise VerifyError("too_early", retry_in_s=int(wait) + 1)
        try:
            sender(channel, e164, code)
        except Exception as e:  # noqa: BLE001
            logger.warning("[phone] verify send %s to %s failed: %r", channel, mask_phone(e164), type(e).__name__)
            raise VerifyError("send_failed") from None
        conn.execute(
            "INSERT INTO phone_verifications (account_id, phone_e164, channel, code_hash, created_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?, ?)", (account_id, e164, channel, _hash(account_id, e164, code), now,
                                           now + CODE_TTL_S))
    logger.info("[phone] verify code sent via %s to %s", channel, mask_phone(e164))
    return {"ok": True, "channel": channel, "expires_in": CODE_TTL_S, **state(account_id, now=now)}


def check_code(account_id: str, code: str, *, now: float | None = None) -> dict:
    """Code prüfen (jüngster offener Code der aktuellen Nummer). Treffer -> bestätigt."""
    now = time.time() if now is None else now
    code = "".join(ch for ch in str(code or "") if ch.isdigit())[:CODE_DIGITS]
    with db._Tx() as conn:
        e164, verified = _phone(conn, account_id)
        if e164 is None:
            raise VerifyError("no_phone")
        if verified:
            return {"ok": True, "verified": True}
        row = conn.execute(
            "SELECT id, code_hash, expires_at, attempts FROM phone_verifications WHERE account_id = ?"
            " AND phone_e164 = ? AND consumed_at IS NULL ORDER BY created_at DESC LIMIT 1",
            (account_id, e164)).fetchone()
        if row is None:
            raise VerifyError("no_code")
        if float(row["expires_at"]) <= now:
            raise VerifyError("expired")
        if int(row["attempts"]) >= MAX_CHECK_ATTEMPTS:
            raise VerifyError("too_many_attempts")
        conn.execute("UPDATE phone_verifications SET attempts = attempts + 1 WHERE id = ?", (row["id"],))
        if len(code) != CODE_DIGITS or not hmac.compare_digest(_hash(account_id, e164, code), row["code_hash"]):
            # Fehlversuch zählen, auch wenn der Fehler die Transaktion beendet: erst COMMIT, dann werfen.
            wrong = True
        else:
            wrong = False
            conn.execute("UPDATE phone_verifications SET consumed_at = ? WHERE id = ?", (now, row["id"]))
            conn.execute("UPDATE accounts SET phone_verified_at = ?, updated_at = ? WHERE id = ?",
                         (datetime.now(UTC).isoformat(), datetime.now(UTC).isoformat(), account_id))
    if wrong:
        raise VerifyError("wrong_code", attempts_left=max(0, MAX_CHECK_ATTEMPTS - int(row["attempts"]) - 1))
    logger.info("[phone] number verified %s", mask_phone(e164))
    return {"ok": True, "verified": True}
