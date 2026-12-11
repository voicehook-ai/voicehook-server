"""Agent ruft mich an, Teil 1 (Produktentscheidung 18.10.2026): Telefon-Faktor, Migration, Telefon-
minuten nur aus Guthaben, Kostenlog je Konto. Kein Anbieter, keine echten Calls."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from agent import freetier, style_routes
from agent.billing import db, ledger, phone, pricing
from agent.server import app

from .billing_helpers import make_account, paid_account


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_PRICE_FACTOR_PHONE", raising=False)
    style_routes._HITS.clear()


@pytest.fixture
def client():
    return TestClient(app)


def _cols(table: str) -> set[str]:
    conn = db.connect()
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    finally:
        conn.close()


# ----- Preis ----------------------------------------------------------------------
def test_phone_factor_default_3_like_normal():
    assert pricing.factor("phone") == 3.0
    assert pricing.charge_ueur(1.0, "phone") == pricing.charge_ueur(1.0, "normal")


def test_phone_factor_env_and_broken_env_falls_back(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_PRICE_FACTOR_PHONE", "4")
    assert pricing.factor("phone") == 4.0
    assert pricing.charge_ueur(1.0, "phone") == round(1.0 * pricing.usd_eur() * 4 * 1.19 * 1_000_000)
    for bad in ("0", "-1", "abc"):
        monkeypatch.setenv("VOICEHOOK_PRICE_FACTOR_PHONE", bad)
        assert pricing.factor("phone") == 3.0   # nie 0 = kostenlos
    assert pricing.factor("normal") == 3.0 and pricing.factor("live") == 2.0  # unverändert


# ----- Migration ------------------------------------------------------------------
def test_schema_has_phone_tables_and_columns():
    assert {"phone_e164", "phone_verified_at"} <= _cols("accounts")
    assert {"sip_ring_s", "sip_talk_s", "sip_usd_est", "sip_billed_ueur"} <= _cols("call_ledger")
    assert {"account_id", "mode", "daily_budget_ueur", "max_calls_per_day", "reasons",
            "quiet_from", "quiet_to", "tz"} <= _cols("call_prefs")
    assert {"account_id", "room", "reason", "started_at", "ring_s", "talk_s", "provider_usd_est",
            "provider_usd_cdr", "billed_ueur", "outcome"} <= _cols("phone_calls")
    assert {"account_id", "at", "reason", "status"} <= _cols("scheduled_calls")


def test_migrate_idempotent_on_old_file():
    """Alte Datei (vor 18.10.: ohne Telefon-Spalten) -> zweimal migrieren = gleiches Schema."""
    conn = db.connect()
    conn.close()
    path = str(db.db_path())
    raw = sqlite3.connect(path)
    raw.executescript("DROP TABLE call_prefs; DROP TABLE phone_calls; DROP TABLE scheduled_calls;"
                      "ALTER TABLE accounts DROP COLUMN phone_e164;"
                      "ALTER TABLE call_ledger DROP COLUMN sip_billed_ueur;")
    raw.row_factory = sqlite3.Row
    db._migrate(raw)
    first = raw.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
    db._migrate(raw)
    second = raw.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
    raw.close()
    assert [tuple(r) for r in first] == [tuple(r) for r in second]
    assert "phone_e164" in _cols("accounts") and "sip_billed_ueur" in _cols("call_ledger")


def test_call_prefs_caps_enforced_in_db():
    acc, _ = make_account("prefs@example.com")
    with pytest.raises(sqlite3.IntegrityError), db._Tx() as conn:
        conn.execute("INSERT INTO call_prefs (account_id, max_calls_per_day, updated_at) VALUES (?, 11, 'x')",
                     (acc,))
    with db._Tx() as conn:
        conn.execute("INSERT INTO call_prefs (account_id, updated_at) VALUES (?, 'x')", (acc,))
        row = conn.execute("SELECT * FROM call_prefs WHERE account_id = ?", (acc,)).fetchone()
    assert (row["mode"], row["max_calls_per_day"], row["quiet_from"], row["quiet_to"]) == \
        ("always", 3, "21:00", "08:00")
    assert row["reasons"] == "done,blocked,decision,scheduled"


def test_ledger_insert_without_sip_fields_defaults_zero():
    rec = {c: 0 for c in ledger.COLUMNS if not c.startswith("sip_")}
    rec.update(room="r-nosip", job="j", mode="normal", payer_category="wallet", account_id=None,
               started_at="2026-10-18T10:00:00+00:00", ended_at="2026-10-18T10:01:00+00:00",
               prices_as_of="x", end_reason="hangup", human_speech_s=None)
    ledger.insert(rec)
    conn = db.connect()
    row = conn.execute("SELECT sip_ring_s, sip_billed_ueur FROM call_ledger WHERE room='r-nosip'").fetchone()
    conn.close()
    assert tuple(row) == (0.0, 0)


# ----- Buchen: nur Guthaben -------------------------------------------------------
def _usage(acc: str) -> list[sqlite3.Row]:
    conn = db.connect()
    try:
        return conn.execute("SELECT mode, charge_ueur, balance_after_ueur FROM usage WHERE account_id = ?",
                            (acc,)).fetchall()
    finally:
        conn.close()


def test_book_phone_charges_wallet_with_phone_mode():
    acc, _ = paid_account(1000)       # 10 EUR
    before = db.balance_ueur(acc)
    res = phone.book_phone_minutes(acc, room="r-ph", reason="done", ring_s=8, talk_s=60, usd_est=0.02)
    want = pricing.charge_ueur(0.02, "phone")
    assert res["status"] == "booked" and res["billed_ueur"] == want
    assert db.balance_ueur(acc) == before - want
    assert [(r["mode"], r["charge_ueur"]) for r in _usage(acc)] == [("phone", want)]


def test_book_phone_never_touches_free_pot(monkeypatch):
    acc, _ = paid_account(1000)
    calls = []
    monkeypatch.setattr(freetier, "consume_ueur", lambda *a, **k: calls.append(a) or (0, 0))
    keys = freetier.identity_keys("anon-phone-0001", "8.8.8.8", account=acc)
    left0 = freetier.free_state(keys, account=acc)["left_ueur"]
    phone.book_phone_minutes(acc, room="r-free", reason="blocked", ring_s=5, talk_s=30, usd_est=0.01)
    assert calls == []
    assert freetier.free_state(keys, account=acc)["left_ueur"] == left0


def test_book_phone_insufficient_books_nothing_fail_closed():
    acc, _ = make_account("leer@example.com")   # 0 EUR Guthaben, Gratis-Rest egal
    assert not phone.can_afford(acc)
    res = phone.book_phone_minutes(acc, room="r-empty", reason="done", ring_s=5, talk_s=60, usd_est=0.02)
    assert res["status"] == "insufficient" and res["billed_ueur"] == 0
    assert db.balance_ueur(acc) == 0 and _usage(acc) == []
    conn = db.connect()
    row = conn.execute("SELECT outcome, billed_ueur FROM phone_calls WHERE account_id = ?", (acc,)).fetchone()
    conn.close()
    assert tuple(row) == ("insufficient", 0)


def test_book_phone_partial_balance_is_insufficient_not_partial():
    acc, _ = paid_account(1000)
    db.charge(acc, db.balance_ueur(acc) - 5, room="drain", mode="normal", usd=0)  # 5 µEUR übrig
    with pytest.raises(db.InsufficientWalletError):
        db.charge_wallet_only(acc, 10, room="r", mode="phone", usd=0.0)
    assert db.balance_ueur(acc) == 5   # nichts abgezogen, nie unter 0


def test_phone_cost_lands_in_same_ledger_row():
    acc, _ = paid_account(1000)
    rec = {c: 0 for c in ledger.COLUMNS}
    rec.update(room="r-both", job="j1", mode="normal", payer_category="wallet", account_id=acc,
               started_at="2026-10-18T10:00:00+00:00", ended_at="2026-10-18T10:05:00+00:00",
               prices_as_of="x", end_reason="hangup", human_speech_s=None, billed_ueur=123)
    ledger.insert(rec)
    res = phone.book_phone_minutes(acc, room="r-both", job="j1", reason="decision", ring_s=7, talk_s=90,
                                   usd_est=0.03)
    conn = db.connect()
    row = conn.execute("SELECT billed_ueur, sip_ring_s, sip_talk_s, sip_billed_ueur FROM call_ledger"
                       " WHERE room='r-both'").fetchone()
    conn.close()
    assert tuple(row) == (123, 7.0, 90.0, res["billed_ueur"])


def test_retention_purges_old_phone_rows():
    acc, _ = paid_account(1000)
    old = (datetime.now(UTC) - timedelta(days=500)).isoformat()
    new = datetime.now(UTC).isoformat()
    with db._Tx() as conn:
        for ts in (old, new):
            conn.execute("INSERT INTO phone_calls (account_id, reason, started_at) VALUES (?, 'done', ?)", (acc, ts))
            conn.execute("INSERT INTO scheduled_calls (account_id, at, status, created_at, updated_at)"
                         " VALUES (?, ?, 'done', ?, ?)", (acc, ts, ts, ts))
        conn.execute("INSERT INTO scheduled_calls (account_id, at, status, created_at, updated_at)"
                     " VALUES (?, ?, 'pending', ?, ?)", (acc, old, old, old))
    ledger.purge_old()
    ledger.purge_old()   # idempotent
    conn = db.connect()
    n_pc = conn.execute("SELECT COUNT(*) FROM phone_calls").fetchone()[0]
    st = sorted(r[0] for r in conn.execute("SELECT status FROM scheduled_calls").fetchall())
    conn.close()
    assert n_pc == 1 and st == ["done", "pending"]


# ----- Kostenlog-API --------------------------------------------------------------
def test_costs_requires_login(client):
    assert client.get("/api/account/costs").status_code == 401
    assert client.get("/api/account/costs", headers={"X-Wallet-Token": "vhw_bogus"}).status_code == 401


def test_costs_unverified_account_401(client):
    conn = db.connect()
    conn.close()
    with db._Tx() as conn:
        acc = db._new_account(conn, "unbest@example.com")
    tok = db.issue_token(acc)
    assert client.get("/api/account/costs", headers={"X-Wallet-Token": tok}).status_code == 401


def test_costs_scoped_to_own_account_newest_first(client):
    me, my_tok = paid_account(1000, "ich@example.com")
    other, _ = paid_account(1000, "fremd@example.com")
    phone.book_phone_minutes(me, room="r-a", reason="done", ring_s=3, talk_s=10, usd_est=0.01)
    phone.book_phone_minutes(me, room="r-b", reason="blocked", ring_s=4, talk_s=20, usd_est=0.01)
    phone.book_phone_minutes(other, room="r-x", reason="decision", ring_s=9, talk_s=99, usd_est=0.05)
    r = client.get("/api/account/costs", headers={"X-Wallet-Token": my_tok})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert [p["reason"] for p in body["phone_calls"]] == ["blocked", "done"]
    assert all(p["talk_s"] != 99 for p in body["phone_calls"])
    flat = str(body)
    assert "r-a" not in flat and "fremd" not in flat and "provider_usd" not in flat


def test_costs_pagination(client):
    me, tok = paid_account(1000)
    for _ in range(3):
        phone.book_phone_minutes(me, room="r", reason="done", ring_s=1, talk_s=1, usd_est=0.001)
    b1 = client.get("/api/account/costs?limit=2", headers={"X-Wallet-Token": tok}).json()
    assert len(b1["phone_calls"]) == 2 and b1["next_offset"] == 2
    b2 = client.get("/api/account/costs?limit=2&offset=2", headers={"X-Wallet-Token": tok}).json()
    assert len(b2["phone_calls"]) == 1 and b2["next_offset"] is None
    assert client.get("/api/account/costs?limit=0", headers={"X-Wallet-Token": tok}).status_code == 422
    assert client.get("/api/account/costs?limit=101", headers={"X-Wallet-Token": tok}).status_code == 422


def test_costs_rate_limited(client, monkeypatch):
    from agent import account_routes

    monkeypatch.setattr(account_routes, "ACCOUNT_LIMIT", 2)
    _me, tok = paid_account(1000)
    codes = [client.get("/api/account/costs", headers={"X-Wallet-Token": tok}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_mask_phone_never_shows_full_number():
    assert phone.mask_phone("+4915112345678") == "+49***78"
    assert phone.mask_phone(None) is None
