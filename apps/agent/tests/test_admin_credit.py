"""Web-Gutschrift abgeschaltet (Produktentscheidung 20.10.2026): POST /api/admin/credit und das CSRF-Token
antworten 410 für jeden, auch für das Owner-Konto mit gültigem Body. Nichts wird gebucht, keine
Mail. Gutschriften nur per `vh-admin credit` (test_admin_cli.py). Das Audit bleibt append-only."""

from __future__ import annotations

import json
import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient

from agent.billing import admin_credit as core
from agent.billing import db, mail
from agent.server import app

from .billing_helpers import make_account
from .test_billing import _env as _billing_env  # noqa: F401  (Stripe/LiveKit-Env, autouse)

OWNER_GH = "133575310"
OWNER_MAIL = "owner@example.org"


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def outbox(monkeypatch):
    sent: list[tuple[str, dict]] = []
    monkeypatch.setenv("RESEND_SENDING_API_KEY", "re_test_sending_do_not_use")
    monkeypatch.setattr(mail, "send", lambda to, msg, **k: sent.append((to, msg)))
    return sent


@pytest.fixture
def owner(monkeypatch):
    acc, wallet = make_account(OWNER_MAIL)
    db.record_oauth_identity("github", OWNER_GH, OWNER_MAIL)
    monkeypatch.setenv("VH_FREE_EXEMPT_ACCOUNTS", f"github:{OWNER_GH}")
    return acc, wallet


def _count() -> int:
    conn = db.connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM admin_credits").fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize("who", ["owner", "anon", "other"])
def test_web_credit_is_gone_for_everyone(client, owner, outbox, who):
    acc, wallet = owner
    h = {"content-type": "application/json", "origin": "https://vh.test", "sec-fetch-site": "same-origin"}
    if who == "owner":
        h["X-Wallet-Token"] = wallet
    elif who == "other":
        h["X-Wallet-Token"] = make_account("kunde@example.org")[1]
    r = client.get("/api/admin/credit/csrf", headers=h)
    assert r.status_code == 410 and "csrf_token" not in r.text
    body = {"request_id": uuid.uuid4().hex, "amount_cents": 1000, "reason": "Test", "self": True}
    r = client.post("/api/admin/credit", content=json.dumps(body), headers=h | {"X-CSRF-Token": "vhc_1.x"})
    assert r.status_code == 410 and r.json()["detail"] == "gone"
    assert r.headers["cache-control"] == "no-store"
    assert db.balance_ueur(acc) == 0 and _count() == 0 and outbox == []


def test_garbage_body_is_gone_too(client):
    r = client.post("/api/admin/credit", content=b"x" * 10_000, headers={"content-type": "text/plain"})
    assert r.status_code == 410


def test_no_other_admin_credit_routes(client, owner):
    _acc, wallet = owner
    h = {"X-Wallet-Token": wallet}
    for method in ("GET", "PUT", "PATCH", "DELETE"):
        assert client.request(method, "/api/admin/credit", headers=h).status_code in (404, 405)
    for path in ("/api/admin/credits", "/api/admin/credit/audit", "/api/admin/credit/replay-req-0000001"):
        for method in ("GET", "PUT", "PATCH", "DELETE", "POST"):
            assert client.request(method, path, headers=h).status_code in (404, 405)


def test_audit_rows_cannot_be_updated_or_deleted(owner):
    acc, _wallet = owner
    core.book("audit-req-00000001", admin="cli:test", target=acc, amount_cents=100, reason="Audit", ip="cli:local")
    conn = db.connect()
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE admin_credits SET amount_cents = 1")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM admin_credits")
        assert conn.execute("SELECT COUNT(*) FROM admin_credits").fetchone()[0] == 1
    finally:
        conn.close()
