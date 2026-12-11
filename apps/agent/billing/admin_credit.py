"""Gemeinsamer Kern der manuellen Gutschrift (Produktentscheidung 20.10.2026).

Genutzt von der Server-CLI `vh-admin credit` (agent/admin_cli.py), dem einzigen Weg. Der frühere
Web-Endpunkt POST /api/admin/credit antwortet 410 (agent/admin_credit_routes.py). Eine Stelle für
Limits, Idempotenz und Buchung:

  * Betrag: positive ganze Cent, höchstens VOICEHOOK_ADMIN_CREDIT_MAX_EUR (Default 50) je
    Gutschrift und VOICEHOOK_ADMIN_CREDIT_DAILY_MAX_EUR (Default 100) je UTC-Tag über alle
    Gutschriften zusammen (gezählt in admin_credits).
  * request_id (16..64 Zeichen [A-Za-z0-9_-]) = Idempotenz-Schlüssel (db.admin_credit).
  * Grund: Leerraum zusammengefasst, 3..200 Zeichen.
  * Ziel: existierendes, bestätigtes Konto.
  * Buchung + Audit-Zeile in billing.sqlite admin_credits (append-only per Trigger).
Logzeilen ohne Mail-Adresse und ohne IP.
"""

from __future__ import annotations

import logging
import os
import re

from . import db

logger = logging.getLogger("voicehook.billing")

DEFAULT_MAX_EUR, DEFAULT_DAILY_EUR = 50, 100
REASON_MIN, REASON_MAX = 3, 200
REQ_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class Rejected(Exception):
    """Gutschrift abgelehnt. code: kurzer Schlüssel, status: HTTP-Status, detail: Text."""

    def __init__(self, code: str, status: int, detail: str | None = None) -> None:
        super().__init__(detail or code)
        self.code, self.status, self.detail = code, status, detail or code


def _env_eur(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        v = int(raw)
    except ValueError:
        return default
    return v if v > 0 else default


def max_cents() -> int:
    return _env_eur("VOICEHOOK_ADMIN_CREDIT_MAX_EUR", DEFAULT_MAX_EUR) * 100


def daily_cents() -> int:
    return _env_eur("VOICEHOOK_ADMIN_CREDIT_DAILY_MAX_EUR", DEFAULT_DAILY_EUR) * 100


def check_request_id(request_id: str) -> str:
    if not isinstance(request_id, str) or not REQ_ID_RE.fullmatch(request_id):
        raise Rejected("request_id", 422, "request_id: 16..64 of [A-Za-z0-9_-]")
    return request_id


def normalize_reason(raw: str) -> str:
    reason = " ".join((raw or "").split())
    if len(reason) < REASON_MIN:
        raise Rejected("reason", 422, "reason required")
    if len(reason) > REASON_MAX:
        raise Rejected("reason", 422, f"reason: at most {REASON_MAX} characters")
    return reason


def check_amount(amount_cents: int) -> int:
    cap = max_cents()
    if (not isinstance(amount_cents, int) or isinstance(amount_cents, bool)
            or amount_cents <= 0 or amount_cents > cap):
        raise Rejected("amount", 422, f"amount_cents must be 1..{cap}")
    return amount_cents


def resolve_target(*, email: str | None = None, account_id: str | None = None) -> str | None:
    """Bestätigtes Zielkonto zu genau einer Angabe (E-Mail oder Konto-ID), sonst None."""
    if bool(email) == bool(account_id):
        raise Rejected("target", 422, "exactly one of self, email, account_id")
    if email:
        return db.account_id_for_email(email)
    row = db.account(account_id or "")
    return row["id"] if row is not None and row["email_verified_at"] else None


_STATUS = {"unknown_account": 404, "conflict": 409, "daily_cap": 409}


def book(request_id: str, *, admin: str, target: str, amount_cents: int, reason: str,
         ip: str) -> tuple[dict, bool]:
    """Prüfen und buchen. Liefert (Audit-Zeile als dict, neu). Wirft Rejected.
    `reason` wird hier normalisiert; Wiederholung mit gleichen Daten -> (alte Zeile, False)."""
    check_request_id(request_id)
    reason = normalize_reason(reason)
    check_amount(amount_cents)
    try:
        row, new = db.admin_credit(request_id, admin_account_id=admin, target_account_id=target,
                                   amount_cents=amount_cents, reason=reason, ip=ip,
                                   daily_cap_cents=daily_cents())
    except db.AdminCreditError as e:
        logger.warning("[admin-credit] rejected %s: admin %s target %s %s cents", e.code, admin, target,
                       amount_cents)
        raise Rejected(e.code, _STATUS.get(e.code, 400)) from None
    credit = dict(row)
    logger.info("[admin-credit] %s request=%s admin=%s target=%s cents=%s", "credited" if new else "duplicate",
                credit["request_id"], admin, target, credit["amount_cents"])
    return credit, new
