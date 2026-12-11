"""Konto-Mails über Resend (Produktentscheidung 20.10.2026): Login-Mail in UI-Sprache (erste = Bestätigung),
Willkommens-Mail genau einmal beim Anlegen, Aufladungs-Bestätigung nach dem Webhook,
idempotent bei Stripe-Wiederholungen. Resend ist gemockt (mail.send -> outbox)."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from agent import billing_routes
from agent.billing import account_mail, db, mail, stripe_api
from agent.server import app

from .billing_helpers import make_account
from .test_billing import _env as _billing_env  # noqa: F401  (Stripe/LiveKit-Env, autouse)
from .test_billing import _event, _post_webhook

MAIL = "neu.kunde@example.org"


@pytest.fixture(autouse=True)
def _fresh_limits():
    billing_routes._LOGIN_HITS.clear()


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def outbox(monkeypatch):
    sent: list[tuple[str, dict]] = []
    monkeypatch.setenv("RESEND_SENDING_API_KEY", "re_test_sending_do_not_use")
    monkeypatch.setattr(mail, "send", lambda to, msg, **k: sent.append((to, msg)))
    return sent


def _login_mail(outbox) -> dict:
    return [m for _to, m in outbox if "#login=" in m["text"]][-1]


def _token(outbox) -> str:
    return re.search(r"#login=(\S+)", _login_mail(outbox)["text"]).group(1)


def _login(client, outbox, email=MAIL, lang=None, verify_lang=None):
    body = {"email": email} | ({"lang": lang} if lang else {})
    r = client.post("/api/login", json=body, headers={"x-forwarded-for": "7.7.7.7"})
    assert r.status_code == 200
    v = {"token": _token(outbox), "nonce": r.json()["login_nonce"]} | ({"lang": verify_lang} if verify_lang else {})
    r2 = client.post("/api/login/verify", json=v)
    assert r2.status_code == 200
    return r2.json()


def _kinds(outbox) -> list[str]:
    out = []
    for _to, m in outbox:
        s = m["subject"]
        out.append("login" if "#login=" in m["text"] else "welcome" if "Willkommen" in s or "Welcome" in s
                   else "credit" if "Gutschrift" in s or "credited" in s else "topup")
    return out


# ----- Login-Mail ---------------------------------------------------------------
def test_first_login_mail_is_confirmation_de(client, outbox):
    client.post("/api/login", json={"email": MAIL}, headers={"x-forwarded-for": "7.7.7.1"})
    m = _login_mail(outbox)
    assert m["subject"] == "Bestätige deine E-Mail für voicehook"
    assert "bestätigst du deine E-Mail-Adresse" in m["text"] and "kein Passwort" in m["text"]
    assert "https://vh.test/impressum" in m["text"] and "https://vh.test/datenschutz" in m["html"]


def test_login_mail_english_and_known_account_is_plain_login(client, outbox):
    make_account(MAIL)
    client.post("/api/login", json={"email": MAIL, "lang": "en-US"}, headers={"x-forwarded-for": "7.7.7.2"})
    m = _login_mail(outbox)
    assert m["subject"] == "Your voicehook sign-in link"
    assert "voicehook has no password" in m["text"]
    assert "https://vh.test/imprint" in m["text"] and "/impressum" not in m["text"]


def test_login_response_identical_for_known_and_unknown(client, outbox):
    a = client.post("/api/login", json={"email": "x1@example.org"}, headers={"x-forwarded-for": "7.7.7.3"}).json()
    make_account("x2@example.org")
    b = client.post("/api/login", json={"email": "x2@example.org"}, headers={"x-forwarded-for": "7.7.7.4"}).json()
    assert a.keys() == b.keys() and a["sent"] == b["sent"] and a["expires_in"] == b["expires_in"]


def test_bad_lang_falls_back_to_german(client, outbox):
    client.post("/api/login", json={"email": MAIL, "lang": "<script>"}, headers={"x-forwarded-for": "7.7.7.5"})
    assert _login_mail(outbox)["subject"].startswith("Bestätige")


# ----- Willkommen ----------------------------------------------------------------
def test_welcome_once_on_account_creation_in_ui_language(client, outbox):
    j = _login(client, outbox, lang="en", verify_lang="en")
    acc = db.account_for_token(j["wallet_token"])
    assert _kinds(outbox) == ["login", "welcome"]
    to, w = outbox[-1]
    assert to == MAIL and w["subject"] == "Welcome to voicehook"
    # Knopf führt zum Call (Startseite), nicht zur Kontoseite; die Kontoseite steht als Link im Text.
    assert 'href="https://vh.test/"' in w["html"] and "Start a call" in w["html"]
    assert "https://vh.test/account" in w["text"] and "free minutes" in w["text"]
    assert "https://vh.test/imprint" in w["text"]
    assert db.account_mail_target(acc) == (MAIL, "en")          # Sprache am Konto gemerkt
    _login(client, outbox, lang="en", verify_lang="en")         # zweiter Login: kein zweites Willkommen
    assert _kinds(outbox) == ["login", "welcome", "login"]
    assert account_mail.send_welcome(acc) is False               # auch direkt nicht doppelt
    assert len(outbox) == 3


def test_existing_account_login_sends_no_welcome(client, outbox):
    make_account(MAIL)
    _login(client, outbox)
    assert _kinds(outbox) == ["login"]


def test_welcome_failure_releases_claim_and_never_breaks_login(client, monkeypatch, caplog):
    monkeypatch.setenv("RESEND_SENDING_API_KEY", "re_test_sending_do_not_use")
    sent = []

    def flaky(to, msg, **k):
        if "Willkommen" in msg["subject"]:
            raise mail.MailError("resend 500")
        sent.append((to, msg))

    monkeypatch.setattr(mail, "send", flaky)
    with caplog.at_level(logging.INFO):
        j = _login(client, sent)
    assert j["email_verified"] is True
    acc = db.account_for_token(j["wallet_token"])
    assert MAIL not in caplog.text                              # Adresse nie im Log
    monkeypatch.setattr(mail, "send", lambda to, msg, **k: sent.append((to, msg)))
    assert account_mail.send_welcome(acc) is True               # freigegeben -> nachholbar
    assert account_mail.send_welcome(acc) is False


# ----- Aufladung -------------------------------------------------------------------
def _checkout(client, monkeypatch, headers, amount=20, lang="de"):
    sid = f"cs_mail_{amount}_{lang}"
    monkeypatch.setattr(stripe_api, "create_checkout_session",
                        lambda params: {"id": sid, "url": "https://checkout.stripe.test/x"})
    r = client.post("/api/checkout", json={"amount_eur": amount, "lang": lang}, headers=headers)
    assert r.status_code == 200, r.text
    return sid


def test_topup_mail_once_with_amount_balance_and_receipt(client, outbox, monkeypatch):
    acc, wallet = make_account("zahler@example.org")
    sid = _checkout(client, monkeypatch, {"X-Wallet-Token": wallet}, amount=20, lang="en")
    monkeypatch.setattr(stripe_api, "retrieve_checkout_session", lambda s, **k: {
        "id": s, "invoice": None,
        "payment_intent": {"latest_charge": {"receipt_url": "https://pay.stripe.com/receipts/r_1"}}})
    ev = _event(sid, amount_cents=2000)
    assert _post_webhook(client, ev).json()["credited"] is True
    assert _post_webhook(client, ev).json()["duplicate"] is True     # Stripe-Wiederholung
    assert _post_webhook(client, ev).json()["duplicate"] is True
    topups = [(to, m) for to, m in outbox if _kinds([(to, m)]) == ["topup"]]
    assert len(topups) == 1
    to, m = topups[0]
    assert to == "zahler@example.org"
    assert m["subject"] == "voicehook: top-up of €20.00 received"
    assert "New balance: €20.00" in m["text"] and "Amount: €20.00" in m["text"]
    assert "Receipt / invoice: https://pay.stripe.com/receipts/r_1" in m["text"]
    assert "https://vh.test/imprint" in m["text"]


def test_topup_mail_german_prefers_invoice_and_works_without_receipt(client, outbox, monkeypatch):
    acc, wallet = make_account("de@example.org")
    sid = _checkout(client, monkeypatch, {"X-Wallet-Token": wallet}, amount=10, lang="de")
    monkeypatch.setattr(stripe_api, "retrieve_checkout_session", lambda s, **k: {
        "invoice": {"hosted_invoice_url": "https://invoice.stripe.com/i/1"},
        "payment_intent": {"latest_charge": {"receipt_url": "https://pay.stripe.com/receipts/r_2"}}})
    _post_webhook(client, _event(sid, amount_cents=1000))
    m = outbox[-1][1]
    assert m["subject"] == "voicehook: Aufladung über 10,00 € eingegangen"
    assert "Neues Guthaben: 10,00 €" in m["text"] and "Beleg / Rechnung: https://invoice.stripe.com/i/1" in m["text"]
    assert "Uhr" in m["text"] and "https://vh.test/impressum" in m["text"]
    # ohne Stripe-Beleg (Fehler/fehlt): Mail trotzdem, nur ohne Zeile
    sid2 = _checkout(client, monkeypatch, {"X-Wallet-Token": wallet}, amount=11, lang="de")
    monkeypatch.setattr(stripe_api, "retrieve_checkout_session",
                        lambda s, **k: (_ for _ in ()).throw(stripe_api.StripeError("x")))
    _post_webhook(client, _event(sid2, amount_cents=1100))
    assert "Beleg" not in outbox[-1][1]["text"] and "21,00 €" in outbox[-1][1]["text"]


def test_topup_mail_retried_on_next_webhook_after_failure(client, outbox, monkeypatch):
    acc, wallet = make_account("retry@example.org")
    sid = _checkout(client, monkeypatch, {"X-Wallet-Token": wallet}, amount=10)
    real = list(outbox)
    monkeypatch.setattr(mail, "send", lambda to, msg, **k: (_ for _ in ()).throw(mail.MailError("resend 503")))
    assert _post_webhook(client, _event(sid, amount_cents=1000)).json()["credited"] is True
    monkeypatch.setattr(mail, "send", lambda to, msg, **k: real.append((to, msg)))
    _post_webhook(client, _event(sid, amount_cents=1000))      # Wiederholung holt die Mail nach
    _post_webhook(client, _event(sid, amount_cents=1000))
    assert _kinds(real).count("topup") == 1
    assert db.balance_ueur(acc) == 1000 * 10_000               # Guthaben nur einmal


def test_unknown_session_sends_no_mail(client, outbox):
    _post_webhook(client, _event("cs_fremd", amount_cents=5000))
    assert outbox == []


def test_no_mail_without_resend_key(client, monkeypatch):
    monkeypatch.delenv("RESEND_SENDING_API_KEY", raising=False)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    calls = []
    monkeypatch.setattr(mail, "send", lambda *a, **k: calls.append(a))
    acc, wallet = make_account("nokey@example.org")
    sid = _checkout(client, monkeypatch, {"X-Wallet-Token": wallet}, amount=10)
    assert _post_webhook(client, _event(sid, amount_cents=1000)).json()["credited"] is True
    assert calls == []


# ----- Texte -------------------------------------------------------------------------
def test_credit_message_wording_and_escaping():
    when = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
    de = mail.credit_message(kind="credit", amount_cents=1000, balance_cents=123456, when=when, lang="de")
    assert de["subject"] == "voicehook: Gutschrift über 10,00 €" and "Neues Guthaben: 1.234,56 €" in de["text"]
    assert "20.10.2026, 14:00 Uhr" in de["text"]
    en = mail.credit_message(kind="credit", amount_cents=1000, balance_cents=123456, when=when, lang="en")
    assert en["subject"] == "voicehook: €10.00 credited to your balance" and "€1,234.56" in en["text"]
    evil = mail.login_message('https://x/"><script>', 15)
    assert "<script>" not in evil["html"]


def test_resend_gets_idempotency_key(monkeypatch):
    import json as _json

    seen = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"{}"

    def fake_urlopen(req, timeout=0):
        seen["headers"] = dict(req.header_items())
        seen["body"] = _json.loads(req.data)
        return _Resp()

    monkeypatch.setenv("RESEND_SENDING_API_KEY", "re_test_sending_do_not_use")
    monkeypatch.setattr(mail.urllib.request, "urlopen", fake_urlopen)
    acc, _w = make_account("idem@example.org")
    assert account_mail.send_welcome(acc) is True
    assert seen["headers"].get("Idempotency-key") == f"vh-welcome:{acc}"
    assert seen["body"]["to"] == ["idem@example.org"]


def test_no_topup_mail_after_refund(client, outbox, monkeypatch):
    acc, wallet = make_account("refund@example.org")
    sid = _checkout(client, monkeypatch, {"X-Wallet-Token": wallet}, amount=10)
    monkeypatch.setattr(mail, "send", lambda *a, **k: (_ for _ in ()).throw(mail.MailError("down")))
    _post_webhook(client, _event(sid, amount_cents=1000, payment_intent="pi_refund_1"))
    db.reverse_payment("pi_refund_1", "refund:ch_1:1000", "refund", 1000, cumulative=True)
    monkeypatch.setattr(mail, "send", lambda to, msg, **k: outbox.append((to, msg)))
    _post_webhook(client, _event(sid, amount_cents=1000, payment_intent="pi_refund_1"))
    assert "topup" not in _kinds(outbox)
