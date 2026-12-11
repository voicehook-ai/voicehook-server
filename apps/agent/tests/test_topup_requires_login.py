"""Aufladen nur mit Login (Produktentscheidung 05.10.2026): Guthaben hängt immer an einem Konto.

Seit 06.10. gerade gezogen (kein Altbestand mit Guthaben): keine anonymen Wallets,
kein Claim, kein Wiederherstellungs-Link, keine Gutschrift ohne von uns angelegte
Session für ein angemeldetes Konto.

Teil 1: Verhalten (401 ohne Login, Session-Zuordnung, Webhook bucht genau dieses Konto).
Teil 2: Sicherheitstests, je mit Positivkontrolle (Inhaber: "keine Sicherheitslücken
einkaufen"): fremde/gefälschte Tokens und Konto-IDs, manipulierte Metadaten, nicht
von uns angelegte Sessions, unsignierte/manipulierte/alte Events, Doppelzustellung,
offene Weiterleitung, CSRF.

Positivkontrolle gegen main (945ca45): test_checkout_without_login_is_401 ist dort rot
(Checkout ohne Login 200).
"""

from __future__ import annotations

import hashlib
import json
import time

import pytest
from fastapi.testclient import TestClient

from agent import billing_routes, oauth_routes
from agent.billing import db, stripe_api
from agent.server import app
from agent.tests.billing_helpers import make_account

WH_SECRET = "whsec_test_do_not_use"
EUR = 1_000_000  # µEUR


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_do_not_use")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WH_SECRET)
    monkeypatch.setenv("VOICEHOOK_PUBLIC_URL", "https://vh.test")
    for k in ("VOICEHOOK_TOPUP_MIN_EUR", "VOICEHOOK_TOPUP_MAX_EUR", "STRIPE_ACCOUNT_TAX_ID"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def stripe_calls(monkeypatch):
    calls: list[dict] = []

    def fake_create(params, **_):
        calls.append(params)
        n = len(calls)
        return {"id": f"cs_login_{n}", "url": f"https://checkout.stripe.test/cs_login_{n}"}

    monkeypatch.setattr(stripe_api, "create_checkout_session", fake_create)
    return calls


def _event(session_id, metadata=None, *, amount_cents=2000, email="stripe@else.where",
           etype="checkout.session.completed"):
    return {
        "id": "evt_" + session_id, "type": etype,
        "data": {"object": {
            "id": session_id, "object": "checkout.session", "amount_total": amount_cents,
            "currency": "eur", "payment_status": "paid",
            "customer_details": {"email": email}, "metadata": metadata or {},
            "payment_intent": "pi_" + session_id,
        }},
    }


def _post(client, body: bytes, sig: str | None):
    headers = {"content-type": "application/json"}
    if sig is not None:
        headers["stripe-signature"] = sig
    return client.post("/api/stripe/webhook", content=body, headers=headers)


def _webhook(client, session_id, metadata=None, *, secret=WH_SECRET, ts=None, **kw):
    body = json.dumps(_event(session_id, metadata, **kw)).encode()
    return _post(client, body, stripe_api.sign(body, secret, int(ts or time.time())))


def _account_count() -> int:
    conn = db.connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    finally:
        conn.close()


def _unverified_wallet() -> tuple[str, str]:
    """Konto ohne bestätigte Mail (gibt es seit 05.10. nicht mehr; hier künstlich)."""
    with db._Tx() as conn:
        acc = db._new_account(conn, "unbestaetigt@example.com")
    return acc, db.issue_token(acc, "wallet")


def _checkout(client, wallet, amount=20, **kw):
    return client.post("/api/checkout", json={"amount_eur": amount, **kw.pop("extra", {})},
                       headers={"X-Wallet-Token": wallet} if wallet else {}, **kw)


# ===== Teil 1: Verhalten ==============================================================
def test_checkout_without_login_is_401(stripe_calls):
    r = TestClient(app).post("/api/checkout", json={"amount_eur": 20})
    assert r.status_code == 401
    assert r.json()["detail"] == "login required"
    assert stripe_calls == []


def test_checkout_after_logout_is_401(stripe_calls, login_headers):
    c = TestClient(app, headers=login_headers)
    assert c.post("/api/checkout", json={"amount_eur": 20}).status_code == 200   # Positivkontrolle
    assert c.post("/api/logout").json()["revoked"] is True
    assert c.post("/api/checkout", json={"amount_eur": 20}).status_code == 401
    assert len(stripe_calls) == 1


def test_amount_check_still_applies_when_logged_in(stripe_calls, login_headers):
    c = TestClient(app, headers=login_headers)
    assert c.post("/api/checkout", json={"amount_eur": 5}).status_code == 400
    assert c.post("/api/checkout", json={"amount_eur": 10}).status_code == 200


def test_checkout_logged_in_registers_session_for_account(stripe_calls):
    acc, wallet = make_account("Kunde@Example.com")
    r = _checkout(TestClient(app), wallet)
    assert r.status_code == 200, r.text
    assert r.json()["session_id"] == "cs_login_1"
    assert stripe_calls[0]["metadata"] == {"vh_amount_eur": "20", "vh_account": acc, "vh_login": "1"}
    assert stripe_calls[0]["customer_email"] == "kunde@example.com"
    assert db.checkout_owner("cs_login_1") == acc            # Zuordnung liegt bei uns


def test_checkout_after_oauth_style_login(stripe_calls):
    """Google/GitHub: Callback legt einen Login-Link an, /api/login/verify löst ein ->
    dasselbe angemeldete Konto wie per Magic-Link."""
    nonce = "n" * 32
    link = db.create_login_link_for_nonce("oauth@example.com",
                                          nonce_hash=hashlib.sha256(nonce.encode()).hexdigest(),
                                          requester_hash=None)
    client = TestClient(app)
    v = client.post("/api/login/verify", json={"token": link, "nonce": nonce})
    assert v.status_code == 200, v.text
    assert "recovery_url" not in v.json() and "wallet_linked" not in v.json()
    wallet = v.json()["wallet_token"]
    assert _checkout(client, wallet, 10).status_code == 200
    assert db.checkout_owner("cs_login_1") == db.account_for_token(wallet)


def test_webhook_credits_exactly_the_checkout_account(stripe_calls):
    acc, wallet = make_account("kunde@example.com")
    other, _ = make_account("andere@example.com")
    client = TestClient(app)
    assert _checkout(client, wallet).status_code == 200
    n_before = _account_count()
    # Stripe-Mail ist die andere Adresse: zählt nie.
    r = _webhook(client, "cs_login_1", stripe_calls[0]["metadata"], email="andere@example.com")
    assert r.status_code == 200 and r.json()["credited"] is True
    assert db.balance_ueur(acc) == 20 * EUR and db.balance_ueur(other) == 0
    assert _account_count() == n_before
    assert client.get("/api/wallet", headers={"X-Wallet-Token": wallet}).json()["balance_eur"] == 20


def test_checkout_status_for_return_page(stripe_calls):
    acc, wallet = make_account("kunde@example.com")
    _other, other_wallet = make_account("andere@example.com")
    client = TestClient(app)
    _checkout(client, wallet)
    h = {"X-Wallet-Token": wallet}
    st = client.get("/api/checkout/status", params={"session_id": "cs_login_1"}, headers=h)
    assert st.status_code == 200 and st.json()["credited"] is False          # Webhook noch nicht da
    _webhook(client, "cs_login_1")
    st = client.get("/api/checkout/status", params={"session_id": "cs_login_1"}, headers=h)
    assert st.json()["credited"] is True and st.json()["balance_eur"] == 20
    # Fremdes Konto / ausgeloggt / unbekannte Session: nichts erfahren
    assert client.get("/api/checkout/status", params={"session_id": "cs_login_1"},
                      headers={"X-Wallet-Token": other_wallet}).status_code == 404
    assert client.get("/api/checkout/status", params={"session_id": "cs_login_1"}).status_code == 401
    assert client.get("/api/checkout/status", params={"session_id": "cs_nope"}, headers=h).status_code == 404


def test_claim_and_recovery_endpoints_are_gone():
    c = TestClient(app)
    assert c.post("/api/wallet/claim", json={"session_id": "cs_x"}).status_code == 404
    assert c.post("/api/wallet/recover", json={"code": "vhr_" + "x" * 40}).status_code == 404


def test_unverified_wallet_is_logged_in_nowhere():
    acc, tok = _unverified_wallet()
    c = TestClient(app)
    h = {"X-Wallet-Token": tok}
    me = c.get("/api/me", headers=h).json()
    assert me["email_masked"] is None and me["email_verified"] is None and me["balance_eur"] is None
    assert c.get("/api/wallet", headers=h).status_code == 401
    assert c.post("/api/checkout", json={"amount_eur": 20}, headers=h).status_code == 401
    # Positivkontrolle: bestätigtes Konto wird erkannt
    _a, good = make_account("ok@example.com")
    me = c.get("/api/me", headers={"X-Wallet-Token": good}).json()
    assert me["email_verified"] is True and me["email_masked"] == "o***@e***.com"


def test_login_never_takes_over_unverified_account_or_links_wallet():
    unv, tok = _unverified_wallet()
    acc, wallet = db.login_verified_email("unbestaetigt@example.com")   # gleiche Adresse
    assert acc != unv                                                   # nie übernommen
    assert db.account_for_token(tok) == unv and db.account_for_token(wallet) == acc


# ===== Teil 2: Sicherheitstests ========================================================
# --- S1 Checkout: fremde/gefälschte Tokens, Konto-ID nur aus der Session -------------
@pytest.mark.parametrize("token", ["", "vhw_forged_" + "a" * 40, "x" * 500, "vhr_" + "b" * 40])
def test_s1_forged_or_unknown_token_is_401(stripe_calls, token):
    _acc, good = make_account()
    c = TestClient(app)
    assert _checkout(c, token or None).status_code == 401
    assert stripe_calls == []
    assert _checkout(c, good).status_code == 200                         # Positivkontrolle


def test_s1_unverified_token_is_401(stripe_calls):
    _acc, tok = _unverified_wallet()
    assert _checkout(TestClient(app), tok).status_code == 401
    assert stripe_calls == []


def test_s1_account_id_in_body_or_query_is_ignored(stripe_calls):
    victim, _vw = make_account("opfer@example.com")
    attacker, aw = make_account("angreifer@example.com")
    c = TestClient(app)
    payload = {"amount_eur": 20, "account_id": victim, "vh_account": victim,
               "metadata": {"vh_account": victim}, "customer_email": "opfer@example.com"}
    q = f"?account_id={victim}&vh_account={victim}"
    # ohne Login: auch mit Opfer-ID 401
    assert c.post("/api/checkout" + q, json=payload).status_code == 401
    # mit Angreifer-Login: Session gehört dem Angreifer, nie dem Opfer
    r = c.post("/api/checkout" + q, json=payload, headers={"X-Wallet-Token": aw})
    assert r.status_code == 200
    assert stripe_calls[-1]["metadata"]["vh_account"] == attacker
    assert stripe_calls[-1]["customer_email"] == "angreifer@example.com"
    assert db.checkout_owner(r.json()["session_id"]) == attacker
    _webhook(c, r.json()["session_id"], {"vh_account": victim})
    assert db.balance_ueur(victim) == 0 and db.balance_ueur(attacker) == 20 * EUR


# --- S2 Webhook: manipulierte Metadaten, nicht von uns angelegte Sessions -------------
def test_s2_metadata_account_is_never_trusted(stripe_calls):
    owner, ow = make_account("owner@example.com")
    victim, _ = make_account("opfer@example.com")
    c = TestClient(app)
    sid = _checkout(c, ow).json()["session_id"]
    r = _webhook(c, sid, {"vh_account": victim, "vh_login": "1"})       # gültige Signatur
    assert r.status_code == 200 and r.json()["credited"] is True
    assert db.balance_ueur(owner) == 20 * EUR                           # nur der Session-Inhaber
    assert db.balance_ueur(victim) == 0


def test_s2_session_not_created_by_us_is_never_credited():
    victim, _ = make_account("opfer@example.com")
    c = TestClient(app)
    n_before = _account_count()
    r = _webhook(c, "cs_foreign", {"vh_account": victim, "vh_login": "1"})
    assert r.status_code == 200 and r.json()["ignored"] == "unknown_session"
    assert db.balance_ueur(victim) == 0 and _account_count() == n_before
    # Positivkontrolle: dieselbe Session, von uns für das Konto angelegt -> gebucht
    db.register_checkout("cs_foreign", victim, 2000)
    assert _webhook(c, "cs_foreign").json()["credited"] is True
    assert db.balance_ueur(victim) == 20 * EUR


@pytest.mark.parametrize("kind", ["missing", "unverified"])
def test_s2_session_for_missing_or_unverified_account_not_credited(kind, caplog):
    if kind == "missing":  # Konto verschwunden (FK sonst dagegen): Zeile roh anlegen
        conn = db.connect()
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("INSERT INTO checkout_sessions (session_id, account_id, amount_cents, created_at)"
                     " VALUES ('cs_bad', 'acc_missing', 2000, 'x')")
        conn.commit()
        conn.close()
    else:
        db.register_checkout("cs_bad", _unverified_wallet()[0], 2000)
    n_before = _account_count()
    r = _webhook(TestClient(app), "cs_bad")
    assert r.status_code == 200 and r.json()["ignored"] == "unknown_account"
    assert _account_count() == n_before and not db.session_credited("cs_bad")
    assert any("ALARM" in rec.getMessage() for rec in caplog.records)


def test_s2_legacy_session_without_marker_is_not_credited(caplog):
    """Altpfad entfernt: Session ohne vh_login/vh_account, nie von uns registriert."""
    n_before = _account_count()
    r = _webhook(TestClient(app), "cs_legacy", {"vh_amount_eur": "10"}, amount_cents=1000)
    assert r.status_code == 200 and r.json()["ignored"] == "unknown_session"
    assert _account_count() == n_before
    assert any("ALARM" in rec.getMessage() for rec in caplog.records)


# --- S3 Webhook: unsigniert, falsch signiert, manipuliert, alt, doppelt ----------------
def test_s3_unsigned_forged_tampered_old_and_duplicate_events():
    acc, _ = make_account()
    db.register_checkout("cs_s3", acc, 2000)
    c = TestClient(app)
    body = json.dumps(_event("cs_s3")).encode()
    now = int(time.time())
    assert _post(c, body, None).status_code == 400                                  # unsigniert
    assert _post(c, body, "").status_code == 400
    assert _post(c, body, stripe_api.sign(body, "whsec_wrong", now)).status_code == 400   # falsches Secret
    good_sig = stripe_api.sign(body, WH_SECRET, now)
    tampered = body.replace(b'"amount_total": 2000', b'"amount_total": 900000')
    assert tampered != body and _post(c, tampered, good_sig).status_code == 400     # Body manipuliert
    old = stripe_api.sign(body, WH_SECRET, now - 3600)                               # Replay, 1 h alt
    assert _post(c, body, old).status_code == 400
    assert db.balance_ueur(acc) == 0
    r = _post(c, body, good_sig)                                                     # Positivkontrolle
    assert r.status_code == 200 and r.json()["credited"] is True
    again = _post(c, body, good_sig)                                                 # Doppelzustellung
    assert again.json() == {"received": True, "credited": False, "duplicate": True}
    other_event_same_session = json.dumps(_event("cs_s3", amount_cents=5000,
                                                  etype="checkout.session.async_payment_succeeded")).encode()
    assert _post(c, other_event_same_session,
                 stripe_api.sign(other_event_same_session, WH_SECRET, now)).json()["duplicate"] is True
    assert db.balance_ueur(acc) == 20 * EUR


# --- S4 Offene Weiterleitung -----------------------------------------------------------
EVIL_NEXT = ["https://evil.example/x", "//evil.example", "/\\evil.example", "\\\\evil.example",
             "http:evil.example", "javascript:alert(1)", "/login?next=https://evil.example",
             "/aufladen\r\nLocation: https://evil.example", " https://evil.example"]


@pytest.mark.parametrize("value", EVIL_NEXT)
def test_s4_safe_next_rejects_foreign_targets(value):
    assert oauth_routes.safe_next(value) == oauth_routes.DEFAULT_NEXT


def test_s4_safe_next_keeps_own_amount_return():
    assert oauth_routes.safe_next("/aufladen?amount=50") == "/aufladen?amount=50"     # Positivkontrolle


@pytest.mark.parametrize("value", EVIL_NEXT + ["/aufladen?amount=50"])
def test_s4_oauth_redirect_stays_on_site(monkeypatch, value):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "csecret")
    billing_routes._LOGIN_HITS.clear()  # Ratenlimit je IP gilt über alle Parameterfälle
    c = TestClient(app)
    start = c.post("/api/auth/google/start", json={"next": value})
    assert start.status_code == 200
    state = dict(p.split("=", 1) for p in start.json()["authorize_url"].split("?", 1)[1].split("&"))["state"]
    r = c.get("/api/auth/google/callback", params={"state": state, "error": "access_denied"},
              follow_redirects=False)
    loc = r.headers["location"]
    assert r.status_code == 302 and loc.startswith("/login") and "evil" not in loc
    if value == "/aufladen?amount=50":
        assert loc == "/login?next=/aufladen%3Famount%3D50#error=denied"


def test_s4_stripe_return_urls_ignore_request_host(stripe_calls):
    _acc, wallet = make_account()
    TestClient(app).post("/api/checkout", json={"amount_eur": 20}, headers={
        "X-Wallet-Token": wallet, "Host": "evil.example", "X-Forwarded-Host": "evil.example",
        "Origin": "https://evil.example", "Referer": "https://evil.example/"})
    p = stripe_calls[0]
    assert p["success_url"] == "https://vh.test/aufladen?session_id={CHECKOUT_SESSION_ID}"
    assert p["cancel_url"] == "https://vh.test/aufladen?topup=cancel"


def test_s4_login_get_link_redirect_is_relative():
    r = TestClient(app).get("/api/login/verify", params={"token": "x"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login#login=")


# --- S5 CSRF -------------------------------------------------------------------------
def test_s5_csrf_foreign_origin_without_header_is_401(stripe_calls):
    """Ein fremder Origin kann nur einfache Anfragen ohne eigene Header schicken (Formular,
    fetch no-cors). Ohne X-Wallet-Token gibt es keinen Login: kein Cookie trägt ihn."""
    _acc, wallet = make_account()
    c = TestClient(app)
    evil = {"Origin": "https://evil.example", "Referer": "https://evil.example/"}
    assert c.post("/api/checkout", json={"amount_eur": 20}, headers=evil).status_code == 401
    form = c.post("/api/checkout", data={"amount_eur": "20"}, headers=evil)          # HTML-Formular
    assert form.status_code in (401, 422)
    text = c.post("/api/checkout", content=b'{"amount_eur":20}',
                  headers={**evil, "content-type": "text/plain"})                    # fetch no-cors
    assert text.status_code in (401, 422)
    assert stripe_calls == []
    assert _checkout(c, wallet).status_code == 200                                    # Positivkontrolle


def test_s5_no_cors_grant_and_no_auth_cookie():
    _acc, wallet = make_account()
    c = TestClient(app)
    pre = c.options("/api/checkout", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,x-wallet-token"})
    assert "access-control-allow-origin" not in {k.lower() for k in pre.headers}
    assert "access-control-allow-headers" not in {k.lower() for k in pre.headers}
    nonce = "m" * 32
    link = db.create_login_link_for_nonce("c@example.com",
                                          nonce_hash=hashlib.sha256(nonce.encode()).hexdigest(),
                                          requester_hash=None)
    for r in (c.post("/api/login/verify", json={"token": link, "nonce": nonce}),
              c.get("/api/me", headers={"X-Wallet-Token": wallet, "Origin": "https://evil.example"}),
              c.get("/api/wallet", headers={"X-Wallet-Token": wallet, "Origin": "https://evil.example"})):
        assert r.status_code == 200
        assert "set-cookie" not in {k.lower() for k in r.headers}
        assert "access-control-allow-origin" not in {k.lower() for k in r.headers}
