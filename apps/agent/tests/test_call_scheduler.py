"""Termin-Anrufe (Agent ruft mich an, Teil 4, Produktentscheidung 19.10.2026): fällige Termine wählen, Fake-Wähler."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from agent.billing import call_me, call_scheduler, db, phone

from .test_call_me import FakeProvider, _ready


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    call_me._locks.clear()
    call_me.set_provider(None)
    monkeypatch.setenv(call_me.FLAG_ENV, "1")
    monkeypatch.setattr(call_me, "COOLDOWN_S", 0)
    yield
    call_me.set_provider(None)


NOW = datetime(2026, 10, 19, 12, 0, tzinfo=UTC)


def _row(acc: str, at: datetime, status: str = "pending") -> int:
    with db._Tx() as c:
        cur = c.execute("INSERT INTO scheduled_calls (account_id, at, reason, status, created_at, updated_at)"
                        " VALUES (?, ?, 'scheduled', ?, ?, ?)",
                        (acc, at.replace(microsecond=0).isoformat(), status, NOW.isoformat(), NOW.isoformat()))
        return int(cur.lastrowid)


def _status(sid: int) -> str:
    conn = db.connect()
    try:
        return conn.execute("SELECT status FROM scheduled_calls WHERE id = ?", (sid,)).fetchone()[0]
    finally:
        conn.close()


def test_due_row_is_dialed_once_and_done():
    acc = _ready()
    fake = FakeProvider()
    call_me.set_provider(fake)
    sid = _row(acc, NOW - timedelta(seconds=10))
    future = _row(acc, NOW + timedelta(minutes=5))
    out = asyncio.run(call_scheduler.run_once(NOW))
    assert [o["id"] for o in out] == [sid] and out[0]["status"] == "answered"
    assert _status(sid) == "done" and _status(future) == "pending"
    assert len(fake.calls) == 1 and fake.calls[0].reason == "scheduled" and fake.calls[0].room == ""
    assert asyncio.run(call_scheduler.run_once(NOW)) == []   # nie zweimal
    assert phone.cost_log(acc)["phone_calls"][0]["reason"] == "scheduled"


def test_missed_row_is_cancelled_not_dialed_late():
    acc = _ready()
    fake = FakeProvider()
    call_me.set_provider(fake)
    sid = _row(acc, NOW - timedelta(seconds=call_scheduler.LATE_S + 60))
    out = asyncio.run(call_scheduler.run_once(NOW))
    assert out == [{"id": sid, "status": "missed"}] and _status(sid) == "cancelled" and fake.calls == []


def test_cancelled_and_claimed_rows_are_ignored():
    acc = _ready()
    fake = FakeProvider()
    call_me.set_provider(fake)
    _row(acc, NOW - timedelta(seconds=5), status="cancelled")
    _row(acc, NOW - timedelta(seconds=5), status="claimed")
    assert asyncio.run(call_scheduler.run_once(NOW)) == [] and fake.calls == []


def test_rules_still_apply_but_not_quiet_hours():
    acc = _ready(quiet_from="00:00", quiet_to="23:59")   # ganzer Tag Ruhezeit
    fake = FakeProvider()
    call_me.set_provider(fake)
    sid = _row(acc, NOW)
    assert asyncio.run(call_scheduler.run_once(NOW))[0]["status"] == "answered"   # Mensch hat den Termin gelegt
    phone.save_prefs(acc, {**phone.get_prefs(acc), "reasons": ["done"]})
    sid2 = _row(acc, NOW)
    out = asyncio.run(call_scheduler.run_once(NOW))
    assert out == [{"id": sid2, "status": "refused", "why": "reason"}]
    assert _status(sid) == "done" and _status(sid2) == "done" and len(fake.calls) == 1


def test_flag_off_or_no_provider_never_dials(monkeypatch):
    acc = _ready()
    sid = _row(acc, NOW)
    out = asyncio.run(call_scheduler.run_once(NOW))
    assert out == [{"id": sid, "status": "refused", "why": "not_available"}]


def test_loop_skips_work_when_flag_off(monkeypatch):
    monkeypatch.delenv(call_me.FLAG_ENV)
    ran = []

    async def fake_run_once(now=None):
        ran.append(1)
        return []

    async def stop(_s):
        raise asyncio.CancelledError

    monkeypatch.setattr(call_scheduler, "run_once", fake_run_once)
    monkeypatch.setattr(call_scheduler.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(call_scheduler.loop())
    assert ran == []
