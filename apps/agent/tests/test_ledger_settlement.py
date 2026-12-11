"""Laufende Abrechnung je Call (Vorfall 20.10.2026: Deploy-SIGKILL eines 27-min-Live-Calls,
Job AJ_cEzdL4joJLyp, hinterließ KEINE Ledger-Zeile, weil sie nur beim Call-Ende entstand).

Abgedeckt:
  - Zeile ab Sekunde 0 und Zwischenstand je <= 30 s (end_reason='running'); SIGKILL
    (kein Ende-Pfad) -> Zeile da, höchstens ein Takt fehlt; Wallet ist trotzdem je
    Kostenereignis abgebucht (die Zeile ist Beleg, keine zweite Abbuchung).
  - Recovery: close_stale schließt tote 'running'-Zeilen als 'killed' (Job-Prozess-Start).
  - Nie doppelt: Wiederholungen, Ende nach Zwischenstand, Handover (zweiter Job im Raum).
  - Guthaben leer mitten im Call -> Ansage + Ende, Normal und Live.
  - Leerlauf ohne Mensch beendet Normal und Live.
  - Owner/Ausnahme: "hätte gekostet" im Ledger, nie eine Abbuchung.

Simulierte Calldauer über die vorgespulte Uhr (time.monotonic = Uhr der Event-Loop).
"""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit import rtc

import agent.worker as w
from agent import freetier
from agent.billing import db, ledger, pricing
from agent.live import CostMeter

from .billing_helpers import paid_account
from .test_worker import _Emitter, _metric

OWNER_KEY = "anon:" + "c" * 64


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("VOICEHOOK_PRICE_FACTOR_NORMAL", "VOICEHOOK_PRICE_FACTOR_LIVE", "VOICEHOOK_VAT_RATE",
              "VOICEHOOK_USD_EUR", "VH_FREE_EXEMPT_KEYS", "VH_FREE_EXEMPT_ACCOUNTS",
              "VH_MAX_CALL_SECONDS", "VH_IDLE_NO_HUMAN_SECONDS", "VH_LEDGER_CHECKPOINT_S",
              "VH_LEDGER_STALE_S"):
        monkeypatch.delenv(k, raising=False)


def _stt(seconds: float):
    return _metric("STTMetrics", audio_duration=seconds)


def _rt(inp: int, out: int):
    return _metric("RealtimeModelMetrics", input_tokens=inp, output_tokens=out,
                   input_token_details=None, output_token_details=None)


def _cost(live_mode: bool, scale: float = 1.0):
    return _rt(int(4000 * scale), int(2000 * scale)) if live_mode else _stt(60.0 * scale)


def _usd(m, live_mode: bool) -> float:
    return CostMeter("live" if live_mode else "pipeline").add(m)


def _ueur(m, live_mode: bool) -> int:
    return pricing.charge_ueur(_usd(m, live_mode), "live" if live_mode else "normal")


def _rows() -> list[dict]:
    conn = db.connect()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM call_ledger ORDER BY id").fetchall()]
    finally:
        conn.close()


def _usage(acc: str) -> list[dict]:
    conn = db.connect()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM usage WHERE account_id = ? AND usd > 0",
                                              (acc,)).fetchall()]
    finally:
        conn.close()


class _Call:
    """Treibt den echten Worker-entrypoint mit Fake-Raum/Session und vorgespulter Uhr."""

    def __init__(self, monkeypatch, *, room: str, live_mode: bool, humans: int = 1, job: str = "j1",
                 metadata: str = "", others: dict | None = None) -> None:
        if live_mode:
            monkeypatch.setenv("VOICEHOOK_PIPELINE", "live")
        else:
            monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
            monkeypatch.setenv("VOICEHOOK_STT_GATE", "0")
        monkeypatch.setenv("VH_FREE_TICK_SECONDS", "0.02")
        self.session = s = _Emitter()
        s.start = AsyncMock()
        s.aclose = AsyncMock()
        s.say = MagicMock(return_value=SimpleNamespace(wait_for_playout=AsyncMock()))
        s.generate_reply = MagicMock(return_value=SimpleNamespace(wait_for_playout=AsyncMock()))
        monkeypatch.setattr(w, "build_session", lambda **_: s)
        self.room = r = _Emitter()
        r.name = room
        r.remote_participants = {f"h{i}": SimpleNamespace(identity=f"user-{i}", kind=None, attributes={})
                                 for i in range(humans)}
        r.remote_participants.update(others or {})
        r.local_participant = SimpleNamespace(identity=f"agent-{job}", publish_data=AsyncMock())
        self.cbs: list = []
        self.ctx = SimpleNamespace(connect=AsyncMock(), room=r, job=SimpleNamespace(id=job, metadata=metadata),
                                   shutdown=MagicMock(), delete_room=AsyncMock(),
                                   add_shutdown_callback=self.cbs.append, deleted=[])
        self.offset = 0.0
        real = time.monotonic
        monkeypatch.setattr(time, "monotonic", lambda: real() + self.offset)

    async def start(self) -> None:
        await w.entrypoint(self.ctx)
        await asyncio.sleep(0.05)

    async def emit(self, m) -> None:
        self.session.emit("metrics_collected", SimpleNamespace(metrics=m))
        await asyncio.sleep(0.01)

    async def advance(self, seconds: float, steps: int = 10) -> None:
        for _ in range(steps):
            self.offset += seconds / steps
            await asyncio.sleep(0.01)

    async def shutdown_callbacks(self, reason: str = "worker_drain") -> None:
        for cb in self.cbs:  # wie livekit JobContext: Callback mit oder ohne Grund
            res = cb(reason) if inspect.signature(cb).parameters else cb()
            if inspect.isawaitable(res):
                await res

    def said(self) -> list[str]:
        return [c.args[0] for c in self.session.say.call_args_list] + [
            str(c.kwargs.get("user_input", "")) for c in self.session.generate_reply.call_args_list]


async def _until(pred, timeout: float = 30.0) -> None:  # noqa: ANN001
    """Warten, bis der Zwischenstand (läuft im Thread) in der DB steht. perf_counter ist
    nicht vorgespult."""
    end = time.perf_counter() + timeout
    while True:
        try:
            if pred():
                return
        except (IndexError, KeyError):
            pass
        if time.perf_counter() > end:
            raise AssertionError("Zwischenstand nicht rechtzeitig geschrieben")
        await asyncio.sleep(0.01)


def _drive(call: _Call, script) -> None:  # noqa: ANN001
    async def go():
        await call.start()
        await script(call)
        # danach endet asyncio.run: alle Tasks weg, kein Ende-Pfad = SIGKILL, sofern das
        # Skript den Call nicht selbst beendet hat

    asyncio.run(go())


def _wallet_room(room: str, mode: str, cents: int = 1000, sid: str | None = None) -> str:
    acc = paid_account(cents, session_id=sid or f"cs_{room}")[0]
    db.bind_room(room, acc, mode)
    return acc


# -- Takt -------------------------------------------------------------------------------
def test_checkpoint_interval_default_and_capped(monkeypatch):
    assert ledger.checkpoint_seconds() == 30.0
    monkeypatch.setenv("VH_LEDGER_CHECKPOINT_S", "90")
    assert ledger.checkpoint_seconds() == 30.0                     # nie mehr als 30 s Verlust
    monkeypatch.setenv("VH_LEDGER_CHECKPOINT_S", "kaputt")
    assert ledger.checkpoint_seconds() == 30.0
    monkeypatch.setenv("VH_LEDGER_CHECKPOINT_S", "10")
    assert ledger.checkpoint_seconds() == 10.0
    monkeypatch.setenv("VH_LEDGER_STALE_S", "5")
    assert ledger.stale_seconds() == 30.0                           # mindestens 3 Takte


# -- SIGKILL ----------------------------------------------------------------------------
@pytest.mark.parametrize("live_mode", [False, True])
def test_sigkill_leaves_running_row_with_at_most_one_tick_gap(monkeypatch, live_mode):
    mode = "live" if live_mode else "normal"
    acc = _wallet_room("kill-r", mode)
    a, b = _cost(live_mode), _cost(live_mode, 0.5)
    seen: dict = {}

    async def script(c: _Call):
        await _until(lambda: len(_rows()) == 1)
        seen["start"] = _rows()                                      # Zeile ab Sekunde 0
        await c.emit(a)
        await c.advance(31.0)                                        # ein Takt
        await _until(lambda: _rows()[0]["usd_cost"] > 0)
        seen["tick"] = _rows()
        await c.emit(b)                                              # nach dem letzten Takt ...
        await c.advance(5.0)                                         # ... dann SIGKILL

    _drive(_Call(monkeypatch, room="kill-r", live_mode=live_mode), script)

    assert len(seen["start"]) == 1 and seen["start"][0]["end_reason"] == "running"
    assert seen["start"][0]["usd_cost"] == 0
    rows = _rows()
    assert len(rows) == 1
    r = rows[0]
    assert r["end_reason"] == "running" and r["job"] == "j1" and r["payer_category"] == "wallet"
    assert r["usd_cost"] == pytest.approx(_usd(a, live_mode), abs=1e-6)  # Stand des letzten Takts
    assert r["billed_ueur"] == r["charged_wallet_ueur"] == _ueur(a, live_mode)
    assert r["duration_s"] >= 30.0
    # Abgebucht ist trotzdem ALLES (je Kostenereignis), nur der Beleg hinkt <= 1 Takt nach
    assert 10_000_000 - db.balance_ueur(acc) == _ueur(a, live_mode) + _ueur(b, live_mode)

    # Recovery beim nächsten Job-Prozess-Start: tot -> killed, Beträge = letzter Stand
    later = datetime.now(UTC) + timedelta(seconds=ledger.stale_seconds() + 1)
    assert ledger.close_stale(now=later) == 1
    k = _rows()[0]
    assert k["end_reason"] == "killed"
    assert k["usd_cost"] == r["usd_cost"] and k["charged_wallet_ueur"] == r["charged_wallet_ueur"]


def _park_counter(monkeypatch) -> list[float]:
    """Zählt, wie oft der Ledger-Takt (worker._ledger_ticker) in sein asyncio.sleep geht,
    mit dem Stand der vorgespulten Uhr. Ohne das ist der Test ein Wettlauf: der Takt legt
    seinen nächsten 30-s-Timer erst nach Checkpoint + close_stale_throttled (zwei
    Thread-Hops) an. Auf einer belasteten Maschine beginnt c.advance(31) davor, die Frist
    liegt dann hinter dem Vorspulen und der Takt feuert nie (CI-rot)."""
    parks: list[float] = []
    real_sleep = asyncio.sleep

    def sleep(delay, *a, **k):  # noqa: ANN001, ANN202
        if sys._getframe(1).f_code.co_name == "_ledger_ticker":
            parks.append(time.monotonic())
        return real_sleep(delay, *a, **k)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    return parks


def test_running_row_is_refreshed_every_tick(monkeypatch):
    _wallet_room("tick-r", "normal")
    stamps: list[str] = []
    parks = _park_counter(monkeypatch)

    async def script(c: _Call):
        u = _usd(_stt(10.0), False)
        for i in range(4):
            await _until(lambda i=i: len(parks) == i + 1)            # Takt wartet auf seine Frist
            await c.emit(_stt(10.0))
            await c.advance(31.0)                                    # genau ein Takt
            await _until(lambda i=i: _rows()[0]["usd_cost"] >= (i + 1) * u - 1e-6)
            stamps.append(_rows()[0]["ended_at"])

    _drive(_Call(monkeypatch, room="tick-r", live_mode=False), script)
    assert stamps == sorted(stamps) and len(set(stamps)) == 4     # ended_at = letzter Zwischenstand
    r = _rows()[0]
    assert r["usd_cost"] == pytest.approx(4 * _usd(_stt(10.0), False), abs=1e-6)


def test_normal_end_overwrites_running_row(monkeypatch):
    acc = _wallet_room("end-r", "normal")

    async def script(c: _Call):
        await c.emit(_stt(30.0))
        await c.advance(31.0)
        await c.emit(_stt(30.0))
        c.session.emit("close", SimpleNamespace(reason=SimpleNamespace(value="user_initiated")))
        await asyncio.sleep(0.05)
        await c.advance(31.0)                                        # kein Takt nach dem Ende
        await c.shutdown_callbacks()

    c = _Call(monkeypatch, room="end-r", live_mode=False)
    _drive(c, script)
    rows = _rows()
    assert len(rows) == 1
    r = rows[0]
    assert r["end_reason"] == "session_close:user_initiated"
    assert r["usd_cost"] == pytest.approx(2 * _usd(_stt(30.0), False), abs=1e-6)
    assert r["charged_wallet_ueur"] == 10_000_000 - db.balance_ueur(acc) == r["billed_ueur"]
    assert ledger.close_stale(now=datetime.now(UTC) + timedelta(hours=1)) == 0  # Ende bleibt Ende


# -- Recovery ---------------------------------------------------------------------------
def _rec(room: str, job: str, *, reason: str, ended: datetime, dur: float = 10.0, usd: float = 0.1) -> dict:
    base = {c: 0 for c in ledger.COLUMNS}  # Mengen 0, wie eine Zeile ohne Verbrauch
    return base | {"room": room, "job": job, "mode": "normal", "payer_category": "wallet", "account_id": "a",
            "started_at": (ended - timedelta(seconds=dur)).isoformat(), "ended_at": ended.isoformat(),
            "duration_s": dur, "human_speech_s": None, "usd_cost": usd, "charged_wallet_ueur": 5,
            "billed_ueur": 5, "charged_free_ueur": 0, "end_reason": reason}


def test_close_stale_only_touches_old_running_rows():
    now = datetime.now(UTC)
    ledger.insert(_rec("a", "dead", reason="running", ended=now - timedelta(minutes=10)))
    ledger.insert(_rec("b", "alive", reason="running", ended=now - timedelta(seconds=20)))
    ledger.insert(_rec("c", "done", reason="idle_no_human", ended=now - timedelta(minutes=10)))
    assert ledger.close_stale(now=now) == 1
    got = {r["job"]: r["end_reason"] for r in _rows()}
    assert got == {"dead": "killed", "alive": "running", "done": "idle_no_human"}
    assert ledger.close_stale(now=now) == 0                          # idempotent


def test_prewarm_closes_stale_rows(monkeypatch):
    monkeypatch.setattr(w, "preload_modules", lambda: None)
    ledger.insert(_rec("a", "dead", reason="running", ended=datetime.now(UTC) - timedelta(minutes=10)))
    w.prewarm_process(None)
    assert _rows()[0]["end_reason"] == "killed"


def test_killed_row_revived_by_a_late_end():
    """Job lebte doch (z. B. Event-Loop hing > stale_seconds): sein Ende gewinnt."""
    now = datetime.now(UTC)
    ledger.insert(_rec("a", "j", reason="running", ended=now - timedelta(minutes=10)))
    ledger.close_stale(now=now)
    ledger.insert(_rec("a", "j", reason="session_close:user_initiated", ended=now, dur=700, usd=0.5))
    r = _rows()[0]
    assert r["end_reason"] == "session_close:user_initiated" and r["usd_cost"] == 0.5


# -- Nie doppelt --------------------------------------------------------------------------
def test_upsert_is_idempotent_and_never_goes_backwards():
    now = datetime.now(UTC)
    ledger.insert(_rec("r", "j", reason="running", ended=now, dur=60, usd=0.2))
    ledger.insert(_rec("r", "j", reason="running", ended=now, dur=60, usd=0.2))   # Wiederholung
    ledger.insert(_rec("r", "j", reason="running", ended=now, dur=30, usd=0.1))   # älterer Stand
    assert len(_rows()) == 1 and _rows()[0]["usd_cost"] == 0.2
    ledger.insert(_rec("r", "j", reason="wallet_empty", ended=now, dur=90, usd=0.3))
    ledger.insert(_rec("r", "j", reason="running", ended=now, dur=120, usd=0.9))  # nach dem Ende
    ledger.insert(_rec("r", "j", reason="shutdown:x", ended=now, dur=130, usd=1.0))  # zweites Ende
    rows = _rows()
    assert len(rows) == 1
    assert rows[0]["end_reason"] == "wallet_empty" and rows[0]["usd_cost"] == 0.3


def test_checkpoint_keeps_phone_costs():
    now = datetime.now(UTC)
    ledger.insert(_rec("r", "j", reason="running", ended=now, dur=10))
    assert ledger.add_phone_cost("r", "j", ring_s=5, talk_s=50, usd_est=0.01, billed_ueur=777)
    ledger.insert(_rec("r", "j", reason="running", ended=now, dur=40))
    ledger.insert(_rec("r", "j", reason="idle_no_human", ended=now, dur=60))
    r = _rows()[0]
    assert r["sip_billed_ueur"] == 777 and r["sip_talk_s"] == 50 and r["end_reason"] == "idle_no_human"


@pytest.mark.parametrize("live_mode", [False, True])
def test_many_checkpoints_never_debit_twice(monkeypatch, live_mode):
    mode = "live" if live_mode else "normal"
    acc = _wallet_room("dbl-r", mode)
    m = _cost(live_mode, 0.25)
    # Vor jedem Vorspulen warten, bis der Takt auf seine nächste Frist wartet (wie
    # test_running_row_is_refreshed_every_tick); sonst feuerte unter CI-Last der letzte Takt
    # nie und _until lief ab (Wackler 22.10., Load ~120).
    parks = _park_counter(monkeypatch)

    async def script(c: _Call):
        k = 0

        async def tick() -> None:
            nonlocal k
            k += 1
            await _until(lambda: len(parks) >= k)
            await c.advance(31.0)

        for _ in range(3):
            await c.emit(m)
            await tick()
            await tick()                                             # Takte ohne Kosten
        await _until(lambda: _rows()[0]["charged_wallet_ueur"] == 3 * _ueur(m, live_mode))

    _drive(_Call(monkeypatch, room="dbl-r", live_mode=live_mode), script)
    assert len(_usage(acc)) == 3                                     # genau eine Abbuchung je Ereignis
    assert 10_000_000 - db.balance_ueur(acc) == 3 * _ueur(m, live_mode)
    r = _rows()[0]
    assert len(_rows()) == 1 and r["charged_wallet_ueur"] == 3 * _ueur(m, live_mode)


def test_handover_checkpoints_old_job_and_new_job_has_own_row(monkeypatch):
    """Deploy-Handover: neuer Delta (Job j2, vh_takeover) kommt, der alte (j1) sichert sofort
    seinen Stand und wird dann hart gestoppt. Jede Kostenmeldung wird genau einmal gebucht,
    jede steht in genau einer Zeile."""
    acc = _wallet_room("ho-r", "live")
    a, b, c2 = _cost(True), _cost(True, 0.5), _cost(True, 0.25)
    seen: dict = {}

    async def old(c: _Call):
        await _until(lambda: len(_rows()) == 1)                     # Zeile ab Start
        await c.emit(a)
        await c.advance(10.0)                                        # noch kein Takt
        seen["before"] = _rows()[0]["usd_cost"]
        newcomer = SimpleNamespace(identity="agent-j2", kind=rtc.ParticipantKind.PARTICIPANT_KIND_AGENT,
                                   attributes={})
        c.room.remote_participants["agent-j2"] = newcomer
        c.room.emit("participant_connected", newcomer)               # handover before
        await _until(lambda: _rows()[0]["usd_cost"] > 0)
        seen["after"] = _rows()[0]["usd_cost"]
        await c.emit(b)                                              # letzte Meldung vor dem Kill

    _drive(_Call(monkeypatch, room="ho-r", live_mode=True, job="j1"), old)
    assert seen["before"] == 0
    assert seen["after"] == pytest.approx(_usd(a, True), abs=1e-6)

    oldp = SimpleNamespace(identity="agent-j1", kind=rtc.ParticipantKind.PARTICIPANT_KIND_AGENT, attributes={})

    async def new(c: _Call):
        # Wie test_running_row_is_refreshed_every_tick: erst vorspulen, wenn der Takt von j2 auf
        # seine Frist wartet, und danach sein Schreiben (Thread) abwarten. Sonst lag unter
        # CI-Last die Frist hinter dem Vorspulen bzw. asyncio.run endete vor dem Schreiben,
        # die j2-Zeile blieb bei 0 (Wackler 20.10./22.10., assert 0.0 == 0.009).
        await _until(lambda: len(parks) >= 1)
        await c.emit(c2)
        await c.advance(31.0)
        await _until(lambda: {r["job"]: r for r in _rows()}["j2"]["usd_cost"] > 0)

    parks = _park_counter(monkeypatch)
    newcall = _Call(monkeypatch, room="ho-r", live_mode=True, job="j2",
                    metadata=json.dumps({"vh_takeover": "agent-j1"}), others={"agent-j1": oldp})
    _drive(newcall, new)
    newcall.ctx.shutdown.assert_not_called()                         # kein Duplikat-Abbruch

    rows = {r["job"]: r for r in _rows()}
    assert set(rows) == {"j1", "j2"}
    assert rows["j2"]["usd_cost"] == pytest.approx(_usd(c2, True), abs=1e-6)
    assert rows["j2"]["charged_wallet_ueur"] == _ueur(c2, True)
    assert len(_usage(acc)) == 3                                     # a, b, c2: je einmal
    assert 10_000_000 - db.balance_ueur(acc) == sum(_ueur(x, True) for x in (a, b, c2))


# -- Harte Grenzen ------------------------------------------------------------------------
@pytest.mark.parametrize("live_mode", [False, True])
def test_wallet_runs_out_mid_call_ends_call(monkeypatch, live_mode):
    mode = "live" if live_mode else "normal"
    acc = _wallet_room("empty-r", mode)
    m = _cost(live_mode)
    keep = 2 * _ueur(m, live_mode) + _ueur(m, live_mode) // 2       # reicht für 2,5 Ereignisse
    db.charge(acc, 10_000_000 - keep, room="topup-elsewhere", mode=mode, usd=0)

    async def script(c: _Call):
        for _ in range(2):
            await c.emit(m)
            await c.advance(31.0)
        assert c.ctx.shutdown.call_count == 0                        # läuft, solange Guthaben da
        await c.emit(m)                                              # Saldo -> 0
        await asyncio.sleep(0.1)
        await c.shutdown_callbacks()

    c = _Call(monkeypatch, room="empty-r", live_mode=live_mode)
    _drive(c, script)
    c.ctx.shutdown.assert_called_once_with(reason="call_guard:wallet_empty")
    assert any(w.WALLET_EMPTY_ANNOUNCEMENT in s for s in c.said())
    assert db.balance_ueur(acc) == 0
    r = _rows()[0]
    assert len(_rows()) == 1 and r["end_reason"] == "wallet_empty"
    assert r["charged_wallet_ueur"] == keep                          # nie mehr als da war


@pytest.mark.parametrize("live_mode", [False, True])
def test_free_pot_then_wallet_exhausted_ends_call(monkeypatch, live_mode):
    """Erst Gratis-Topf, dann Wallet (gleiche Reihenfolge wie bisher); beides leer -> Ende."""
    mode = "live" if live_mode else "normal"
    monkeypatch.setenv("VH_FREE_EUR_PER_DAY", "0.001")
    keys = freetier.identity_keys("anon-ls", "9.9.9.9")
    freetier.register_room("pot-r", mode, keys)
    acc = _wallet_room("pot-r", mode)
    m = _cost(live_mode)
    db.charge(acc, 10_000_000 - _ueur(m, live_mode), room="x", mode=mode, usd=0)

    async def script(c: _Call):
        for _ in range(4):
            await c.emit(m)
            await c.advance(31.0)
        await c.shutdown_callbacks()

    c = _Call(monkeypatch, room="pot-r", live_mode=live_mode)
    _drive(c, script)
    reason = c.ctx.shutdown.call_args.kwargs["reason"]
    assert reason in ("call_guard:wallet_empty", "call_guard:free_limit")
    r = _rows()[0]
    assert r["charged_free_ueur"] > 0 and r["end_reason"] in ("wallet_empty", "free_limit")
    assert db.balance_ueur(acc) == 0


@pytest.mark.parametrize("live_mode", [False, True])
def test_idle_no_human_ends_call_normal_and_live(monkeypatch, live_mode):
    mode = "live" if live_mode else "normal"
    _wallet_room("idle-r", mode)

    async def script(c: _Call):
        await c.emit(_cost(live_mode, 0.1))
        gone = c.room.remote_participants.pop("h0")
        gone.disconnect_reason = rtc.DisconnectReason.CLIENT_INITIATED
        c.room.emit("participant_disconnected", gone)
        await c.advance(180.0, steps=20)                             # > 120 s ohne Mensch
        await asyncio.sleep(0.1)
        await c.shutdown_callbacks()

    c = _Call(monkeypatch, room="idle-r", live_mode=live_mode)
    _drive(c, script)
    c.ctx.shutdown.assert_called_once_with(reason="call_guard:idle_no_human")
    assert _rows()[0]["end_reason"] == "idle_no_human"


# -- Owner / Ausnahme ---------------------------------------------------------------------
@pytest.mark.parametrize("free_on", [True, False])
@pytest.mark.parametrize("live_mode", [False, True])
def test_owner_room_with_wallet_is_never_debited(monkeypatch, live_mode, free_on):
    mode = "live" if live_mode else "normal"
    monkeypatch.setenv("VH_FREE_EXEMPT_KEYS", OWNER_KEY)
    if not free_on:
        monkeypatch.setenv("VH_FREE_EUR_PER_DAY", "0")              # Gratis-Prüfung aus
    freetier.register_room("own-r", mode, [OWNER_KEY])
    acc = _wallet_room("own-r", mode)
    m = _cost(live_mode)

    async def script(c: _Call):
        for _ in range(3):
            await c.emit(m)
            await c.advance(31.0)
        await c.shutdown_callbacks()

    c = _Call(monkeypatch, room="own-r", live_mode=live_mode)
    _drive(c, script)
    assert db.balance_ueur(acc) == 10_000_000 and _usage(acc) == []
    r = _rows()[0]
    assert r["payer_category"] == "owner"
    assert r["billed_ueur"] == 3 * _ueur(m, live_mode) > 0           # "hätte gekostet"
    assert r["charged_wallet_ueur"] == r["charged_free_ueur"] == 0
    c.ctx.shutdown.assert_not_called()


def test_exempt_account_wallet_is_never_debited(monkeypatch):
    acc = _wallet_room("exacc-r", "normal")
    monkeypatch.setattr(freetier, "account_exempt", lambda a: a == acc)
    monkeypatch.setenv("VH_FREE_EUR_PER_DAY", "0")

    async def script(c: _Call):
        await c.emit(_stt(120.0))
        await c.advance(31.0)
        await _until(lambda: _rows()[0]["billed_ueur"] > 0)

    _drive(_Call(monkeypatch, room="exacc-r", live_mode=False), script)
    assert db.balance_ueur(acc) == 10_000_000 and _usage(acc) == []
    r = _rows()[0]
    assert r["billed_ueur"] > 0 and r["charged_wallet_ueur"] == 0
    assert r["payer_category"] == "owner"                           # nicht "wallet": nichts abgebucht


def test_exempt_wallet_charger_unit():
    acc = paid_account(1000, session_id="cs_unit")[0]
    db.bind_room("u-r", acc, "normal")
    wc = w.WalletCharger("u-r", "normal")
    wc.lookup()
    wc.exempt = True
    assert wc.charge(1.0) is False and wc.is_empty() is False
    assert db.balance_ueur(acc) == 10_000_000


def test_overlapping_jobs_never_count_each_others_debits(monkeypatch):
    """Handover-Überlappung: der alte Job schreibt noch Takte, während der neue schon bucht.
    Seine Zeile zählt nur die eigenen Abbuchungen (vorher: usage des Raums seit Job-Start)."""
    acc = _wallet_room("ov-r", "normal")
    a, c2 = _stt(60.0), _stt(20.0)

    async def go():
        old = _Call(monkeypatch, room="ov-r", live_mode=False, job="j1")
        await old.start()
        await old.emit(a)
        oldp = SimpleNamespace(identity="agent-j1", kind=rtc.ParticipantKind.PARTICIPANT_KIND_AGENT,
                               attributes={})
        new = _Call(monkeypatch, room="ov-r", live_mode=False, job="j2",
                    metadata=json.dumps({"vh_takeover": "agent-j1"}), others={"agent-j1": oldp})
        await new.start()
        await new.emit(c2)
        await old.advance(31.0)                                      # beide schreiben einen Takt
        await _until(lambda: all(r["charged_wallet_ueur"] > 0 for r in _rows()) and len(_rows()) == 2)

    asyncio.run(go())
    rows = {r["job"]: r for r in _rows()}
    assert rows["j1"]["charged_wallet_ueur"] == _ueur(a, False)
    assert rows["j2"]["charged_wallet_ueur"] == _ueur(c2, False)
    assert 10_000_000 - db.balance_ueur(acc) == _ueur(a, False) + _ueur(c2, False)


def test_close_stale_uses_running_partial_index():
    ledger.close_stale()
    conn = db.connect()
    try:
        plan = " ".join(str(tuple(r)) for r in conn.execute(
            "EXPLAIN QUERY PLAN UPDATE call_ledger SET end_reason = 'killed'"
            " WHERE end_reason = 'running' AND ended_at < '2026'").fetchall())
    finally:
        conn.close()
    assert "idx_call_ledger_running" in plan


def test_checkpoint_sqlite_runs_off_the_event_loop(monkeypatch):
    """Belegte billing.sqlite (busy timeout bis 5 s) darf nie Audio/Turns anhalten."""
    import threading

    _wallet_room("thr-r", "normal")
    threads: list[str] = []
    real_insert, real_sum = ledger.insert, ledger.wallet_charged_ueur

    def _insert(rec):
        threads.append(threading.current_thread().name)
        real_insert(rec)

    def _sum(*a):
        threads.append(threading.current_thread().name)
        return real_sum(*a)

    def _sweep(**kw):
        threads.append(threading.current_thread().name)
        return 0

    monkeypatch.setattr(ledger, "insert", _insert)
    monkeypatch.setattr(ledger, "close_stale_throttled", _sweep)
    import agent.billing.ledger as lm
    monkeypatch.setattr(lm, "wallet_charged_ueur", _sum)
    loop_thread: list[str] = []

    async def script(c: _Call):
        loop_thread.append(threading.current_thread().name)
        await c.emit(_stt(10.0))
        await c.advance(31.0)
        newcomer = SimpleNamespace(identity="agent-x", kind=rtc.ParticipantKind.PARTICIPANT_KIND_AGENT,
                                   attributes={})
        c.room.emit("participant_connected", newcomer)
        await _until(lambda: len(threads) >= 4)

    _drive(_Call(monkeypatch, room="thr-r", live_mode=False), script)
    assert len(threads) >= 4                                         # start, Takt, Sweep, Handover
    assert loop_thread[0] not in threads                             # nie im Event-Loop-Thread


def test_phone_minutes_in_running_call_count_once(monkeypatch):
    """Telefon-Minuten im laufenden Call: eigene Spalte sip_billed_ueur in DERSELBEN Zeile
    (die Zeile gibt es jetzt schon während des Calls), nie zusätzlich in charged_wallet_ueur.
    Vorher zählte usage (Raum seit Job-Start) die mode=phone-Buchung dort mit -> im
    Kostenlog paid = Wallet + Telefon doppelt."""
    from agent.billing import phone

    acc = _wallet_room("ph-r", "normal")
    m = _stt(60.0)
    booked: dict = {}

    async def script(c: _Call):
        await c.emit(m)
        await c.advance(31.0)
        booked.update(phone.book_phone_minutes(acc, room="ph-r", job="j1", reason="done",
                                               ring_s=5.0, talk_s=60.0, usd_est=0.02))
        await c.advance(31.0)                                        # Takt nach der Telefonbuchung
        c.session.emit("close", SimpleNamespace(reason=SimpleNamespace(value="user_initiated")))
        await asyncio.sleep(0.05)

    _drive(_Call(monkeypatch, room="ph-r", live_mode=False), script)
    assert booked["status"] == "booked" and booked["billed_ueur"] > 0
    r = _rows()[0]
    assert len(_rows()) == 1
    assert r["charged_wallet_ueur"] == _ueur(m, False)                # nur Agent
    assert r["sip_billed_ueur"] == booked["billed_ueur"] and r["sip_talk_s"] == 60.0
    assert 10_000_000 - db.balance_ueur(acc) == _ueur(m, False) + booked["billed_ueur"]
    log = phone.cost_log(acc)["calls"][0]
    assert log["paid_eur"] == pytest.approx(pricing.ueur_to_eur(_ueur(m, False) + booked["billed_ueur"]))


def test_exempt_wallet_gets_no_low_balance_warning(monkeypatch):
    monkeypatch.setenv("VH_FREE_EXEMPT_KEYS", OWNER_KEY)
    monkeypatch.setenv("VH_FREE_EUR_PER_DAY", "0")
    freetier.register_room("lb-r", "normal", [OWNER_KEY])
    acc = _wallet_room("lb-r", "normal", cents=1)                   # fast leer: würde sofort warnen
    calls: list = []
    monkeypatch.setattr(w, "publish_notice", AsyncMock(side_effect=lambda *a: calls.append(a)))

    async def script(c: _Call):
        for _ in range(5):
            await c.emit(_stt(120.0))
            await c.advance(31.0)

    c = _Call(monkeypatch, room="lb-r", live_mode=False)
    _drive(c, script)
    assert calls == [] and db.balance_ueur(acc) == 10_000
    assert not any("Guthaben" in s for s in c.said())
    c.ctx.shutdown.assert_not_called()


def test_low_balance_watch_skips_exempt_wallet():
    wc = w.WalletCharger("x", "normal")
    wc.exempt = True
    watch = w.LowBalanceWatch(None, wc)
    assert asyncio.run(watch.check()) is None and watch.warned is False
