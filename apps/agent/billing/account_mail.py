"""Transaktionale Konto-Mails über Resend (Produktentscheidung 20.10.2026), Versand über billing/mail.py.

  welcome  einmal, wenn ein Konto entsteht (erster erfolgreicher Login, Magic-Link,
           Google oder GitHub: db.login_verified_email_ex created=True). Link auf /account.
  topup    nach gutgeschriebener Stripe-Aufladung (Webhook): Betrag, neues Guthaben,
           Datum, Beleg-Link (Rechnung oder Stripe-Zahlungsbeleg), falls Stripe ihn liefert.
  credit   nach manueller Gutschrift durch Owner/Admin (POST /api/admin/credit), gleiche
           Mail mit "Gutschrift" statt "Aufladung".

Idempotent über db.mail_log (claim vor dem Versand, Freigabe bei Fehler): Webhook-
Wiederholungen, Doppelklicks und Retries schicken nie eine zweite Mail. Sprache =
accounts.lang (UI-Sprache, gemerkt bei Login/Checkout/Kontoseite), sonst Deutsch.
Keine Gesprächsinhalte, Adresse nie im Log. Alle Funktionen werfen nie (laufen als
Hintergrund-Task nach der HTTP-Antwort).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from . import db, mail, stripe_api

logger = logging.getLogger("voicehook.billing")


def _deliver(key: str, kind: str, account_id: str, build) -> bool:  # noqa: ANN001
    """Gemeinsamer Ablauf: Ziel lesen, claimen, bauen, senden; bei Fehler freigeben."""
    if not mail.configured():
        logger.warning("[mail] %s skipped: mail not configured", kind)
        return False
    target = db.account_mail_target(account_id)
    if target is None:
        logger.warning("[mail] %s skipped: no verified account %s", kind, account_id)
        return False
    if not db.claim_mail(key, kind, account_id):
        logger.info("[mail] %s already sent (%s)", kind, account_id)
        return False
    email, lang = target
    try:
        mail.send(email, build(mail.norm_lang(lang)), idempotency_key=f"vh-{key}")
    except Exception as e:  # noqa: BLE001  MailError oder Bau-Fehler: freigeben, nie werfen
        db.release_mail(key)
        logger.error("[mail] %s send failed (%s): %s", kind, account_id, e)
        return False
    logger.info("[mail] %s sent (%s)", kind, account_id)
    return True


def send_welcome(account_id: str) -> bool:
    return _deliver(f"welcome:{account_id}", "welcome", account_id,
                    lambda lang: mail.welcome_message(lang=lang))


def _parse_ts(raw: str | None) -> datetime:
    try:
        ts = datetime.fromisoformat(raw or "")
        return ts if ts.tzinfo else ts.replace(tzinfo=UTC)
    except ValueError:
        return datetime.now(UTC)


def send_topup(session_id: str) -> bool:
    """Bestätigung zur gutgeschriebenen Session (nur Sessions in stripe_sessions)."""
    row = db.stripe_session_row(session_id)
    if row is None:
        return False
    if db.session_reversed(session_id):   # inzwischen erstattet/zurückgebucht: keine "eingegangen"-Mail
        logger.info("[mail] topup skipped: session %s reversed", session_id)
        return False
    acc = row["account_id"]

    def build(lang: str) -> dict:
        receipt = stripe_api.receipt_url(session_id) if stripe_api.configured() else None
        return mail.credit_message(kind="topup", amount_cents=int(row["amount_cents"]),
                                   balance_cents=db.balance_ueur(acc) // 10_000,
                                   when=_parse_ts(row["processed_at"]), lang=lang, receipt_url=receipt)

    return _deliver(f"topup:{session_id}", "topup", acc, build)


def send_credit(credit: dict) -> bool:
    """Bestätigung einer manuellen Gutschrift (Zeile aus db.admin_credits als dict)."""
    acc = credit["target_account_id"]
    return _deliver(
        f"credit:{credit['request_id']}", "credit", acc,
        lambda lang: mail.credit_message(kind="credit", amount_cents=int(credit["amount_cents"]),
                                         balance_cents=int(credit["balance_after_ueur"]) // 10_000,
                                         when=_parse_ts(credit["created_at"]), lang=lang))
