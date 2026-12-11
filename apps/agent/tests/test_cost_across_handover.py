"""Kostenanzeige je Call statt je Job (Live-Befund 21.10.2026, Raum onyx-calm-lumen-G3AW).

Ein Deploy-Handover ("[handover] job=X takes over from agent-Y") startet im selben Raum einen
neuen Job. Abrechnung und Ledger-Zeile bleiben je Job (korrekt), der Payload auf Topic `cost`
zählte aber nur den eigenen Job: die Anzeige sprang auf 0. Jetzt addiert der neue Job die
abgerechneten Beträge der anderen Jobs desselben Raums seit seiner Anlegezeit.

Abgedeckt:
  - Repro: zwei Jobs im selben Raum, Anzeige nach dem Handover = Summe beider.
  - Der abgelöste Job schreibt nach dem Start des neuen noch einen Zwischenstand: der
    nächste Ledger-Takt des neuen Jobs holt ihn nach.
  - Positivkontrolle: neuer Call im selben Slug (Raum neu angelegt) startet bei 0; ein
    einzelner Job zählt wie bisher; Raum ohne Anlegezeit -> keine Basis.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from livekit import rtc

from agent.billing import ledger

from .test_ledger_settlement import (
    _Call,
    _drive,
    _park_counter,
    _rec,
    _rows,
    _stt,
    _ueur,
    _until,
    _wallet_room,
)


def _agent(identity: str) -> SimpleNamespace:
    return SimpleNamespace(identity=identity, kind=rtc.ParticipantKind.PARTICIPANT_KIND_AGENT, attributes={})


def _costs(call: _Call) -> list[dict]:
    return [json.loads(c.kwargs["payload"]) for c in call.room.local_participant.publish_data.call_args_list
            if c.kwargs.get("topic") == "cost"]


def _call(monkeypatch, room: str, job: str, created: datetime | None, *, takeover: str = "") -> _Call:
    others = {takeover: _agent(takeover)} if takeover else None
    c = _Call(monkeypatch, room=room, live_mode=False, job=job, others=others,
              metadata=json.dumps({"vh_takeover": takeover}) if takeover else "")
    if created is not None:
        c.room.creation_time = created
    return c


def _eur(*ms) -> float:  # noqa: ANN002
    return round(sum(_ueur(m, False) for m in ms) / 1e6, 4)


async def _old_job_until_handover(c: _Call, m) -> None:  # noqa: ANN001
    await _until(lambda: len(_rows()) == 1)
    await c.emit(m)
    c.room.remote_participants["agent-j2"] = _agent("agent-j2")
    c.room.emit("participant_connected", _agent("agent-j2"))      # handover before: Stand sichern
    await _until(lambda: _rows()[0]["billed_ueur"] > 0)


def test_display_after_handover_is_sum_of_both_jobs(monkeypatch):
    _wallet_room("hs-r", "normal")
    created = datetime.now(UTC) - timedelta(minutes=5)
    a, b = _stt(120.0), _stt(30.0)

    old = _call(monkeypatch, "hs-r", "j1", created)
    _drive(old, lambda c: _old_job_until_handover(c, a))
    assert _costs(old)[-1]["eur"] == _eur(a)

    async def new(c: _Call):
        await c.emit(b)

    newcall = _call(monkeypatch, "hs-r", "j2", created, takeover="agent-j1")
    _drive(newcall, new)
    newcall.ctx.shutdown.assert_not_called()
    sent = _costs(newcall)
    assert sent[-1]["eur"] == _eur(a, b) > _eur(b)                   # Summe, nicht wieder ab 0
    rows = {r["job"]: r for r in _rows()}                              # Abrechnung bleibt je Job
    assert rows["j1"]["billed_ueur"] == _ueur(a, False)
    assert ledger.call_billed_before("hs-r", "j2", created.isoformat())[0] == _ueur(a, False)


def test_late_checkpoint_of_old_job_is_picked_up_on_next_tick(monkeypatch):
    _wallet_room("hl-r", "normal")
    created = datetime.now(UTC) - timedelta(minutes=5)
    a, a2, b, b2 = _stt(60.0), _stt(40.0), _stt(10.0), _stt(5.0)
    loads: list[str] = []
    real = ledger.call_billed_before

    def counted(*args):  # noqa: ANN002
        out = real(*args)
        loads.append(f"{args[1]}:{out[0]}")
        return out

    monkeypatch.setattr(ledger, "call_billed_before", counted)
    parks = _park_counter(monkeypatch)

    async def go():
        old = _call(monkeypatch, "hl-r", "j1", created)
        await old.start()
        await old.emit(a)
        new = _call(monkeypatch, "hl-r", "j2", created, takeover="agent-j1")
        await new.start()                                              # j1 hat noch 0 in der Zeile
        await new.emit(b)
        assert _costs(new)[-1]["eur"] == _eur(b)
        await old.emit(a2)                                             # letzte Meldung vor dem Kill
        # Muster aus test_ledger_settlement (#630): erst vorspulen, wenn beide Takte auf ihre
        # Frist warten; sonst lag die Frist unter CI-Last hinter dem Vorspulen (Wackler 23.10.)
        await _until(lambda: len(parks) >= 2)
        await old.advance(31.0)                                        # beide Takte: j1 sichert, j2 liest
        await _until(lambda: {r["job"]: r for r in _rows()}["j1"]["billed_ueur"] == _ueur(a, False) + _ueur(a2, False))
        base = _ueur(a, False) + _ueur(a2, False)
        await _until(lambda: len(parks) >= 4)                          # beide Takte warten wieder
        await new.advance(31.0)                                        # gemeinsame Loop-Uhr: nächster Takt
        await _until(lambda: f"j2:{base}" in loads)                    # Takt des neuen Jobs hat gelesen
        await new.emit(b2)
        assert _costs(new)[-1]["eur"] == _eur(a, a2, b, b2)

    asyncio.run(go())


def test_new_call_in_same_slug_starts_at_zero(monkeypatch):
    """Positivkontrolle: voriger Call im selben Slug hat Zeilen, der Raum ist neu angelegt."""
    _wallet_room("ns-r", "normal")
    prev = _stt(200.0)
    first = _call(monkeypatch, "ns-r", "j1", datetime.now(UTC) - timedelta(minutes=30))
    _drive(first, lambda c: _old_job_until_handover(c, prev))
    assert _rows()[0]["billed_ueur"] > 0

    b = _stt(20.0)

    async def go(c: _Call):
        await c.emit(b)

    again = _call(monkeypatch, "ns-r", "j9", datetime.now(UTC))     # Raum nach dem Ende neu
    _drive(again, go)
    assert _costs(again)[-1]["eur"] == _eur(b)


def test_single_job_counts_as_before(monkeypatch):
    _wallet_room("sj-r", "normal")
    a, b = _stt(30.0), _stt(15.0)

    async def go(c: _Call):
        await c.emit(a)
        await c.emit(b)

    call = _call(monkeypatch, "sj-r", "j1", datetime.now(UTC) - timedelta(seconds=3))
    _drive(call, go)
    sent = _costs(call)
    assert [s["eur"] for s in sent] == [_eur(a), _eur(a, b)]
    assert all(s["secs"] < 60 for s in sent)                          # keine Fremdbasis in der Zeit


def test_unknown_room_creation_time_means_no_base(monkeypatch):
    _wallet_room("nt-r", "normal")
    a = _stt(90.0)
    old = _call(monkeypatch, "nt-r", "j1", None)
    _drive(old, lambda c: _old_job_until_handover(c, a))

    b = _stt(10.0)

    async def go(c: _Call):
        await c.emit(b)

    new = _call(monkeypatch, "nt-r", "j2", None, takeover="agent-j1")
    _drive(new, go)
    assert _costs(new)[-1]["eur"] == _eur(b)


def test_secs_count_from_call_start_after_handover(monkeypatch):
    """ct/min nach dem Handover: Zeitbasis ist der erste Job des Calls, nicht der neue Job."""
    _wallet_room("sc-r", "normal")
    created = datetime.now(UTC) - timedelta(minutes=10)
    ledger.insert(_rec("sc-r", "j0", reason="killed", ended=datetime.now(UTC), dur=480.0)
                  | {"billed_ueur": 50_000})
    b = _stt(10.0)

    async def go(c: _Call):
        await c.emit(b)

    new = _call(monkeypatch, "sc-r", "j1", created, takeover="agent-j0")
    _drive(new, go)
    last = _costs(new)[-1]
    assert last["eur"] == round((50_000 + _ueur(b, False)) / 1e6, 4)
    assert 480 <= last["secs"] <= 500
