"""Gemeinsame Test-Helfer fürs Guthaben (seit 05.10.2026: nur angemeldete Konten).

Konten entstehen nur noch über den Login (login_verified_email), Guthaben nur über
eine von uns angelegte Checkout-Session (register_checkout + record_stripe_session).
"""

from __future__ import annotations

import itertools

from agent.billing import db

_SEQ = itertools.count(1)


def make_account(email: str = "kunde@example.com") -> tuple[str, str]:
    """Angemeldetes Konto (bestätigte Mail) -> (account_id, wallet_token)."""
    return db.login_verified_email(email)


def credit(account_id: str, cents: int, session_id: str | None = None, *,
           payment_intent: str | None = None) -> str:
    """Guthaben wie nach einem bezahlten Checkout gutschreiben -> session_id."""
    sid = session_id or f"cs_seed_{next(_SEQ)}"
    db.register_checkout(sid, account_id, cents)
    assert db.record_stripe_session(sid, cents, payment_intent=payment_intent or "pi_" + sid)
    return sid


def paid_account(cents: int, email: str | None = None, session_id: str | None = None) -> tuple[str, str]:
    """Angemeldetes Konto mit Guthaben -> (account_id, wallet_token)."""
    acc, wallet = make_account(email or f"kunde{next(_SEQ)}@example.com")
    credit(acc, cents, session_id)
    return acc, wallet
