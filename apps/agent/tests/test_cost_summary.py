"""Kostenansicht (Produktentscheidung 19.10.2026): "hätte gekostet" (Kundenpreis) gegen tatsächlich bezahlt."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from agent import style_routes
from agent.billing import db, phone
from agent.server import app

from .billing_helpers import make_account, paid_account

NOW = datetime(2026, 10, 19, 18, 0, tzinfo=UTC)   # 20:00 in Berlin
_JOB = itertools.count(1)


def _ledger(acc, started, *, payer, billed, wallet=0, free=0, sip=0, room="r", dur=120):
    with db._Tx() as c:
        c.execute("INSERT INTO call_ledger (room, job, mode, payer_category, account_id, started_at, ended_at,"
                  " duration_s, usd_cost, billed_ueur, charged_wallet_ueur, charged_free_ueur, sip_billed_ueur,"
                  " end_reason) VALUES (?, ?, 'normal', ?, ?, ?, ?, ?, 0.01, ?, ?, ?, ?, 'hangup')",
                  (room, f"j{next(_JOB)}", payer, acc, started.isoformat(), started.isoformat(), dur, billed, wallet, free, sip))


def test_owner_would_cost_but_paid_nothing_and_periods():
    acc, _ = make_account("owner@example.com")
    _ledger(acc, NOW - timedelta(hours=1), payer="owner", billed=2_000_000)                # heute
    _ledger(acc, NOW - timedelta(hours=21), payer="owner", billed=1_000_000)               # gestern 23:00 Berlin
    _ledger(acc, NOW - timedelta(days=10), payer="owner", billed=5_000_000)                # nur 30 Tage
    _ledger(acc, NOW - timedelta(days=40), payer="owner", billed=9_000_000)                # außerhalb
    s = phone.cost_summary(acc, now=NOW)
    assert s["today"] == {"calls": 1, "minutes": 2.0, "would_cost_eur": 2.0, "paid_eur": 0.0, "free_eur": 0.0,
                          "exempt_calls": 1}
    assert s["7d"]["would_cost_eur"] == 3.0 and s["7d"]["calls"] == 2
    assert s["30d"]["would_cost_eur"] == 8.0 and s["30d"]["paid_eur"] == 0.0


def test_wallet_and_phone_counted_once():
    acc, _ = paid_account(2000)
    _ledger(acc, NOW - timedelta(minutes=30), payer="wallet", billed=500_000, wallet=400_000, free=100_000,
            sip=50_000, room="r1")
    with db._Tx() as c:   # dieselben Telefonkosten stehen auch in phone_calls: nur einmal zählen
        c.execute("INSERT INTO phone_calls (account_id, room, reason, started_at, billed_ueur, outcome)"
                  " VALUES (?, 'r1', 'done', ?, 50000, 'answered')", (acc, (NOW - timedelta(minutes=29)).isoformat()))
    t = phone.cost_summary(acc, now=NOW)["today"]
    assert t["would_cost_eur"] == 0.55 and t["paid_eur"] == 0.45 and t["free_eur"] == 0.1 and t["exempt_calls"] == 0


def test_api_summary_only_on_first_page_and_paid_per_row():
    style_routes._HITS.clear()
    acc, tok = make_account("api@example.com")
    # Die Route nimmt die echte Uhr, "heute" beginnt um Mitternacht Europe/Berlin (phone.cost_summary). Der
    # Eintrag liegt deshalb auf JETZT: mit "jetzt minus 5 Minuten" lag er zwischen 00:00 und 00:05 Berliner Zeit
    # am Vortag, und der Test war dann rot (derselbe Fehler wie in #1078, CI 07.12. um Mitternacht).
    _ledger(acc, datetime.now(UTC), payer="owner", billed=1_230_000)
    c = TestClient(app)
    r = c.get("/api/account/costs", headers={"X-Wallet-Token": tok}).json()
    assert r["summary"]["today"]["would_cost_eur"] == 1.23 and r["summary"]["today"]["exempt_calls"] == 1
    assert r["calls"][0]["paid_eur"] == 0.0 and r["calls"][0]["exempt"] is True
    assert "summary" not in c.get("/api/account/costs?offset=25", headers={"X-Wallet-Token": tok}).json()


def test_ein_call_kurz_vor_mitternacht_berlin_zaehlt_zu_gestern_nicht_zu_heute():
    """Hält fest, dass die Zusammenfassung am Tagesrand richtig zuordnet (kein Produktbefund): um 00:03 Berliner
    Zeit ist ein Call von 23:58 gestern, einer von 00:01 heute. Genau das machte den Test oben früher rot."""
    from zoneinfo import ZoneInfo

    acc, _tok = make_account("rand@example.com")
    berlin = ZoneInfo("Europe/Berlin")
    now = datetime(2026, 12, 8, 0, 3, tzinfo=berlin).astimezone(UTC)
    _ledger(acc, datetime(2026, 12, 7, 23, 58, tzinfo=berlin).astimezone(UTC), payer="owner", billed=1_000_000)
    _ledger(acc, datetime(2026, 12, 8, 0, 1, tzinfo=berlin).astimezone(UTC), payer="owner", billed=2_000_000, room="r2")
    s = phone.cost_summary(acc, now=now)
    assert s["today"]["calls"] == 1 and s["today"]["would_cost_eur"] == 2.0
    assert s["7d"]["calls"] == 2 and s["7d"]["would_cost_eur"] == 3.0
