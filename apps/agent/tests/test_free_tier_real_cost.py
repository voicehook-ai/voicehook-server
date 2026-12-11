"""Gratis-Kontingent neu (Produktentscheidung 09.10.2026): Tagesbudget in ECHTEN Kosten, Live aus demselben
Topf, Monatsdeckel 100 EUR, Zeit-Fallback ohne Ledger, 1 Budget je Konto und Tag, IP-Deckel
für Mehrfach-Konten, keine Doppelbuchung, IP-Hash mit Tages-Salt, Ledger-Aufbewahrung 13 Monate."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

import agent.worker as w
from agent import freetier
from agent.billing import db, ledger
from agent.server import app

from .billing_helpers import make_account
from .test_freetier import (  # noqa: F401  (Fixture _env wirkt autouse über den Import)
    ANON_A,
    _env,
    _live,
    _rt,
    _run_free,
    _stt,
)

ANON_C = "anon-cccccccc-3333"
E = 1_000_000


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    for k in ("VH_FREE_EXEMPT_KEYS", "VH_FREE_EXEMPT_ACCOUNTS", "VH_FREE_COST_SOURCE",
              "VH_FREE_IP_SALT_SECRET", "VH_FREE_IP_ACCOUNTS_PER_DAY"):
        monkeypatch.delenv(k, raising=False)


# ----- Tagesbudget in echten Kosten ------------------------------------------------------
def test_default_day_budget_is_025_real_eur_about_13_min_normal_35_live(monkeypatch):
    monkeypatch.delenv("VH_FREE_EUR_PER_DAY", raising=False)
    assert freetier.limit_ueur() == 250_000
    # Messung 09.10.: Normal 0,0216 $/min, Live 0,078 $/min, Kurs 0,8924
    normal_min = 250_000 / (0.0216 * 0.8924 * E)
    live_min = 250_000 / (0.078 * 0.8924 * E)
    assert 12.5 < normal_min < 13.5 and 3.4 < live_min < 3.7
    st = freetier.free_state(freetier.identity_keys(ANON_A, "1.1.1.1"))
    assert st["min_per_day"] == {"normal": 10, "live": 3}         # "rund 10 / rund 3 Minuten"
    assert st["min_left"] == {"normal": 10, "live": 3}


def test_live_and_normal_drain_the_same_real_cost_pot(monkeypatch):
    keys = freetier.identity_keys(ANON_A, "1.1.1.1")
    freetier.register_room("rc-n", "normal", keys)
    _run_free(monkeypatch, room="rc-n", humans=1, wait_s=0.05, live_mode=False, metrics=[_stt(60.0)])
    freetier.register_room("rc-l", "live", keys)
    _run_free(monkeypatch, room="rc-l", humans=1, wait_s=0.05, metrics=[_rt(1000, 500)])
    real = round(0.0097 * 0.8924 * E) + round(0.009 * 0.8924 * E)
    assert freetier.used_ueur(keys) == real                          # ein Topf, echte Kosten
    assert freetier.pot_status()["today_used_ueur"] == real          # Monatstopf genau einmal


def test_month_cap_100_eur_blocks_when_used(monkeypatch, client):
    monkeypatch.delenv("VH_FREE_POT_EUR_MONTH", raising=False)
    assert freetier.pot_eur_month() == 100.0
    assert _live(client, ANON_A).status_code == 200                  # Positivkontrolle
    freetier.add_pot_ueur(freetier.pot_status()["budget_today_ueur"])
    assert _live(client, ANON_C, ip="3.3.3.3").status_code == 402    # Topf leer -> alle zu


# ----- Zeit-Fallback ohne Ledger -----------------------------------------------------------
def test_cost_source_auto_detects_ledger_and_env_wins(monkeypatch):
    assert freetier.cost_source() == "ledger"                        # call_ledger existiert (#213)
    monkeypatch.setenv("VH_FREE_COST_SOURCE", "time")
    assert freetier.cost_source() == "time"
    monkeypatch.setenv("VH_FREE_COST_SOURCE", "ledger")
    assert freetier.cost_source() == "ledger"


def test_cost_source_without_ledger_table_is_time(monkeypatch):
    conn = db.connect()
    conn.execute("DROP TABLE call_ledger")
    conn.close()
    assert freetier.cost_source() == "time"


def test_time_fallback_12_min_normal_3_min_live_share_one_day():
    limit = freetier.limit_ueur()
    assert freetier.time_ueur(12 * 60, "normal") == limit
    assert freetier.time_ueur(3 * 60, "live") == limit
    assert freetier.time_ueur(6 * 60, "normal") + freetier.time_ueur(90, "live") == limit  # halb + halb


def test_time_fallback_worker_books_time_not_cost(monkeypatch):
    """Ohne Ledger zählt die Zeit zwischen Ereignissen (Lücke gedeckelt), nicht der Preis."""
    monkeypatch.setenv("VH_FREE_COST_SOURCE", "time")
    keys = freetier.identity_keys(ANON_A, "1.1.1.1")
    fb = w.FreeBudget("tf-1", "live")
    freetier.register_room("tf-1", "live", keys)
    assert fb.load()
    t = [1000.0]
    monkeypatch.setattr(w.time, "monotonic", lambda: t[0])
    fb._last_t = t[0]
    t[0] += 90.0                                                    # 90 s, gedeckelt auf 30 s
    assert fb.take(19_115, 8_032) == 0                               # ganz gratis
    assert freetier.used_ueur(keys) == freetier.time_ueur(30, "live")
    t[0] += 10.0
    fb.take(19_115, 8_032)
    assert freetier.used_ueur(keys) == freetier.time_ueur(30, "live") + freetier.time_ueur(10, "live")
    assert freetier.pot_status()["today_used_ueur"] == 2 * 8_032     # Monatstopf weiter echt


# ----- 1 Budget je Konto und Tag, keine Doppelbelastung -----------------------------------
def test_account_budget_follows_account_across_devices(client):
    acc, tok = make_account("tester@example.com")
    k1 = freetier.identity_keys(ANON_A, "1.1.1.1", account=acc)
    freetier.add_ueur(k1, freetier.limit_ueur())                     # Gerät 1 verbraucht alles
    assert _live(client, ANON_C, ip="9.9.9.9", wallet=tok).status_code == 402   # Gerät 2: auch leer
    assert _live(client, "anon-dddddddd-4444", ip="9.9.9.9").status_code == 200  # Gast dort: frei


def test_guest_then_login_gets_no_second_budget(client):
    freetier.add_ueur(freetier.identity_keys(ANON_A, "1.1.1.1"), freetier.limit_ueur())
    _acc, tok = make_account("gast@example.com")
    assert _live(client, ANON_A, ip="1.1.1.1", wallet=tok).status_code == 402   # gleicher Browser


def test_account_usage_does_not_burden_guests_on_same_ip(client):
    """Vorher buchte ein Konto auf die Gast-IP: Kollegen hinter derselben IP verloren Gratis."""
    acc, tok = make_account("buero@example.com")
    freetier.add_ueur(freetier.identity_keys(ANON_A, "5.5.5.5", account=acc), freetier.limit_ueur())
    assert _live(client, ANON_C, ip="5.5.5.5").status_code == 200    # Gast im selben Büro
    assert freetier.used_ueur([freetier.identity_keys(None, "5.5.5.5")[0]]) == 0


def test_ip_cap_for_many_accounts(client, monkeypatch):
    """Mehrfach-Konten: alle Konten hinter einer IP zusammen höchstens 3 Tageswerte."""
    limit = freetier.limit_ueur()
    for i in range(3):
        acc, _ = make_account(f"multi{i}@example.com")
        freetier.add_ueur(freetier.identity_keys(f"anon-multi000{i}", "7.7.7.7", account=acc), limit)
    _acc4, tok4 = make_account("multi4@example.com")
    assert _live(client, "anon-multi0004", ip="7.7.7.7", wallet=tok4).status_code == 402
    monkeypatch.setenv("VH_FREE_IP_ACCOUNTS_PER_DAY", "4")              # Gegenprobe: Deckel 4
    assert _live(client, "anon-multi0004", ip="7.7.7.7", wallet=tok4).status_code == 200


def test_event_booked_once_per_budget_not_per_key():
    """Keine Doppelbuchung: ein Ereignis steht auf jedem Merkmal, der Rest sinkt aber nur einmal."""
    keys = freetier.identity_keys(ANON_A, "1.1.1.1")
    assert len(keys) == 2
    covered, _ = freetier.consume_ueur(keys, 30_000, real_ueur=10_000)
    assert covered == 30_000
    assert freetier.remaining_ueur(keys) == freetier.limit_ueur() - 10_000
    assert freetier.pot_status()["today_used_ueur"] == 10_000         # Topf genau einmal


# ----- IP-Hash mit Tages-Salt ----------------------------------------------------------------
def test_ip_salt_daily_rotating_restart_stable_never_stored(monkeypatch):
    d1, d2 = 1_791_000_000.0, 1_791_000_000.0 + 86_400
    plain = freetier.identity_keys(None, "1.2.3.4", now=d1)
    monkeypatch.setenv("VH_FREE_IP_SALT_SECRET", "s3cret-test-only")
    a = freetier.identity_keys(None, "1.2.3.4", now=d1)
    assert a != plain                                               # gesalzen
    assert freetier.identity_keys(None, "1.2.3.4", now=d1) == a     # neustartfest: gleiches Ergebnis
    assert freetier.identity_keys(None, "1.2.3.4", now=d2) != a     # nächster Tag: neues Salt
    assert freetier.identity_keys(ANON_A, "1.2.3.4", now=d1)[0] == freetier.identity_keys(ANON_A, None)[0]
    freetier.add_ueur(a, 1_000, now=d1)
    salt = freetier.ip_salt(d1)
    conn = sqlite3.connect(str(freetier.db_path()))
    dump = "\n".join(conn.iterdump())
    conn.close()
    assert salt not in dump and "s3cret" not in dump and "1.2.3.4" not in dump


def test_ip_salt_missing_keeps_old_hash():
    assert freetier.ip_salt() == ""
    assert freetier.identity_keys(None, "1.2.3.4") == [freetier._hash("ip", "1.2.3.4")]


# ----- Ledger: Aufbewahrung 13 Monate ------------------------------------------------------
def _ledger_row(room: str, ended: str) -> dict:
    rec = dict.fromkeys(ledger.COLUMNS, 0)
    rec.update(room=room, job="j", mode="normal", payer_category="free", account_id=None,
               started_at=ended, ended_at=ended, prices_as_of="2026-10-09", end_reason="t",
               human_speech_s=None)
    return rec


def test_ledger_purge_older_than_13_months_keeps_accounting():
    now = datetime(2026, 10, 9, 12, 0, tzinfo=UTC)
    ledger.insert(_ledger_row("old", "2025-09-08T23:00:00+00:00"))   # > 13 Monate
    ledger.insert(_ledger_row("edge", "2025-09-09T13:00:00+00:00"))  # < 13 Monate
    ledger.insert(_ledger_row("new", "2026-10-01T10:00:00+00:00"))
    acc, _ = make_account("beleg@example.com")
    db.charge(acc, 0, room="old", mode="normal", usd=0.0)             # usage-Zeile (Beleg)
    assert ledger.retention_cutoff_iso(now).startswith("2025-09-09T12:00")
    assert ledger.purge_old(now) == 1
    conn = db.connect()
    rooms = {r[0] for r in conn.execute("SELECT room FROM call_ledger")}
    usage = conn.execute("SELECT COUNT(*) FROM usage WHERE room = 'old'").fetchone()[0]
    conn.close()
    assert rooms == {"edge", "new"} and usage == 1                   # Buchhaltung bleibt
    assert ledger.purge_old(now) == 0                                # idempotent


def test_ledger_purge_daily_runs_once_per_day(monkeypatch):
    monkeypatch.setattr(ledger, "_purged_day", None)
    d = datetime(2026, 10, 9, 1, 0, tzinfo=UTC)
    assert ledger.purge_old_daily(d) == 0
    assert ledger.purge_old_daily(d.replace(hour=23)) is None        # heute schon gelaufen
    assert ledger.purge_old_daily(datetime(2026, 10, 10, 0, 5, tzinfo=UTC)) == 0
