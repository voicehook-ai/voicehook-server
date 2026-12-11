"""Keine Maximaldauer für Nutzer-Calls (Produktentscheidung 04.10.2026).

Default: VH_MAX_CALL_SECONDS leer -> kein Deckel, weder Normal noch Live noch HTTPS-Bridge.
Kostenschutz bleibt: Leerlauf-Ende (kein Mensch im Raum, auch wenn ein Operator-Agent
bleibt), Gratis-Limit, Guthaben, Live-Monatsbudget. Ein Admin-Deckel per Env greift weiter.

Simulierte Calldauer über die vorgespulte Uhr (time.monotonic + Event-Loop), keine
echte Wartezeit. Positivkontrolle: auf integ/r8 (Default 3600 s) sind die
Unbegrenzt-Tests und der Operator-Leerlauf-Test rot.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
from livekit import rtc

import agent.worker as w
from agent import bridge, freetier

from .test_call_guard import FakeCtx, FakeRoom, FakeSession
from .test_freetier import (  # noqa: F401  (Fixture _env wirkt autouse über den Import)
    ANON_A,
    _env,
    _rt,
    _run_free,
    _stt,
)

KEYS = freetier.identity_keys(ANON_A, "1.1.1.1")
SIM_S = 3601.0 * 3  # simulierte Calldauer, deutlich über dem alten 60-min-Deckel


@pytest.fixture(autouse=True)
def _no_cap_env(monkeypatch):
    monkeypatch.delenv("VH_MAX_CALL_SECONDS", raising=False)
    monkeypatch.delenv("VH_IDLE_NO_HUMAN_SECONDS", raising=False)
    monkeypatch.delenv("VH_FREE_EXEMPT_KEYS", raising=False)


class _FastClock:
    """Spult time.monotonic und damit die Uhr der Event-Loop (asyncio.sleep) vor."""

    def __init__(self, monkeypatch) -> None:  # noqa: ANN001
        self.offset = 0.0
        real = time.monotonic
        monkeypatch.setattr(time, "monotonic", lambda: real() + self.offset)

    async def run_for(self, seconds: float, steps: int = 40) -> None:
        for _ in range(steps):
            self.offset += seconds / steps
            await asyncio.sleep(0.005)


def _guard_from_env(room: FakeRoom):
    ctx, session = FakeCtx(room), FakeSession()
    guard = w.CallGuard(ctx, session, max_seconds=w.max_call_seconds(),
                        idle_seconds=w.idle_no_human_seconds())
    return guard, ctx, session


def _operator(identity: str) -> SimpleNamespace:
    return SimpleNamespace(identity=identity, kind=rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD,
                           attributes={"vh.role": "agent", "vh.name": "Delta"})


# -- 1. Kein Deckel per Default ---------------------------------------------------------
def test_default_has_no_max_duration():
    assert w.max_call_seconds() is None
    assert bridge.max_call_seconds() is None


def test_callguard_default_call_runs_past_3601s(monkeypatch):
    clock = _FastClock(monkeypatch)

    async def go():
        room = FakeRoom()
        room.join("gast-1")
        guard, ctx, session = _guard_from_env(room)
        guard.start()
        await clock.run_for(SIM_S)
        assert guard.end_reason is None and ctx.shutdowns == []
        assert w.MAX_CALL_ANNOUNCEMENT not in session.said      # keine Deckel-Ansage
        await guard.end("test_cleanup", delete_room=False)

    asyncio.run(go())


@pytest.mark.parametrize("live_mode", [False, True])
def test_entrypoint_call_runs_past_3601s_normal_and_live(monkeypatch, live_mode):
    """Ganzer Worker-Entrypoint, Mensch im Raum, Gratis-Ausnahme: kein Kostenende ->
    der Call läuft über 3 h simuliert weiter (Normal und Live)."""
    monkeypatch.setenv("VH_FREE_EXEMPT_KEYS", ",".join(KEYS))
    room = f"nocap-{live_mode}"
    freetier.register_room(room, "live" if live_mode else "normal", KEYS, exempt=True)
    ctx, session = _run_free(monkeypatch, room=room, humans=1, wait_s=0.05,
                             live_mode=live_mode, clock_jump_s=SIM_S)
    ctx.shutdown.assert_not_called()
    said = [c.args[0] for c in session.say.call_args_list] + [
        str(c.kwargs.get("user_input", "")) for c in session.generate_reply.call_args_list]
    assert not any(w.MAX_CALL_ANNOUNCEMENT in s for s in said)


# -- 2. Mit gesetzter Env greift der Deckel ----------------------------------------------
def test_env_cap_ends_call(monkeypatch):
    monkeypatch.setenv("VH_MAX_CALL_SECONDS", "3600")
    clock = _FastClock(monkeypatch)

    async def go():
        room = FakeRoom()
        room.join("gast-1")
        guard, ctx, session = _guard_from_env(room)
        guard.start()
        await clock.run_for(SIM_S)
        await asyncio.sleep(0.05)
        assert guard.end_reason == "max_duration"
        assert session.said == [w.MAX_CALL_ANNOUNCEMENT]        # Ansage nur mit Deckel
        assert ctx.shutdowns == ["call_guard:max_duration"]

    asyncio.run(go())


def test_env_cap_ends_entrypoint_call(monkeypatch):
    monkeypatch.setenv("VH_MAX_CALL_SECONDS", "3600")
    monkeypatch.setenv("VH_FREE_EXEMPT_KEYS", ",".join(KEYS))
    freetier.register_room("cap-n", "normal", KEYS, exempt=True)
    ctx, _ = _run_free(monkeypatch, room="cap-n", humans=1, wait_s=0.1, live_mode=False,
                       clock_jump_s=SIM_S)
    ctx.shutdown.assert_called_once_with(reason="call_guard:max_duration")


# -- 3. Leerer Raum beendet den Call (Leerlauf-Schutz statt Dauerdeckel) -----------------
def test_empty_room_ends_call_without_cap(monkeypatch):
    clock = _FastClock(monkeypatch)

    async def go():
        room = FakeRoom()
        room.join("gast-1")
        guard, ctx, _ = _guard_from_env(room)
        guard.start()
        room.leave("gast-1")
        await clock.run_for(180.0)                              # > 120 s Leerlauf (#152)
        await asyncio.sleep(0.05)
        assert guard.end_reason == "idle_no_human"
        assert ctx.shutdowns == ["call_guard:idle_no_human"]

    asyncio.run(go())


def test_operator_agent_alone_counts_as_empty_room(monkeypatch):
    """Mensch geht, der Operator-Agent (vh.role=agent, frei gewählte Identität) bleibt:
    früher zählte er als Mensch, nur der Dauerdeckel hätte den Call beendet."""
    clock = _FastClock(monkeypatch)

    async def go():
        room = FakeRoom()
        room.join("gast-1")
        op = _operator("inhaber-laptop")
        room.remote_participants[op.identity] = op
        room.emit("participant_connected", op)
        guard, ctx, _ = _guard_from_env(room)
        guard.start()
        room.leave("gast-1")
        await clock.run_for(180.0)                              # > 120 s Leerlauf (#152)
        await asyncio.sleep(0.05)
        assert guard.end_reason == "idle_no_human"
        assert ctx.deleted == [room.name]   # #152: ohne Mensch endet alles, Operator inklusive

    asyncio.run(go())


def test_is_human_excludes_operator_agent_with_free_identity():
    assert w.is_human(_operator("inhaber-laptop")) is False
    assert w.is_human(SimpleNamespace(identity="inhaber-laptop", attributes={},
                                      kind=rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD)) is True


# -- 4. Kostenschutz ohne Deckel: Gratis, Guthaben, Live-Budget beenden weiter -----------
def test_free_limit_still_ends_call_without_cap(monkeypatch):
    monkeypatch.setenv("VH_FREE_EUR_PER_DAY", "0.0001")
    freetier.register_room("cost-free", "normal", KEYS)
    ctx, _ = _run_free(monkeypatch, room="cost-free", humans=1, wait_s=0.1, live_mode=False,
                       metrics=[_stt(60.0)])
    ctx.shutdown.assert_called_once_with(reason="call_guard:free_limit")


def test_live_budget_still_ends_call_without_cap(monkeypatch):
    monkeypatch.setenv("VH_FREE_EXEMPT_KEYS", ",".join(KEYS))
    monkeypatch.setenv("VOICEHOOK_LIVE_BUDGET_USD_MONTH", "0.0001")
    freetier.register_room("cost-live", "live", KEYS)
    ctx, _ = _run_free(monkeypatch, room="cost-live", humans=1, wait_s=0.1, metrics=[_rt(1000, 500)])
    ctx.shutdown.assert_called_once_with(reason="call_guard:live_budget")


def test_wallet_empty_still_ends_call_without_cap(monkeypatch):
    from agent.billing import db

    from .test_wallet_worker import _account, _run
    from .test_worker import _metric

    acc = _account(1000, sid="cs_nocap")
    db.bind_room("r-nocap", acc, "normal")
    db.charge(acc, 10_000_000 - 100, room="r-nocap", mode="normal", usd=0)
    ctx, _, _ = _run(monkeypatch, live_mode=False, room="r-nocap",
                     metrics=[_metric("STTMetrics", audio_duration=10.0)] * 2)
    ctx.shutdown.assert_called_once_with(reason="call_guard:wallet_empty")


# -- 5. HTTPS-Bridge: kein Deckel per Default, Env-Deckel greift -------------------------
class _BridgeRoom:
    remote_participants: dict = {}


def test_bridge_session_default_never_expires(monkeypatch):
    async def go():
        s = bridge.Session(token_hash="h", room_name="r", identity="op", ip="1.1.1.1",
                           room=_BridgeRoom(), idle_timeout_s=0, max_s=bridge.max_call_seconds())
        assert s.expires_at is None and s.expires_in() is None
        monkeypatch.setattr(bridge, "GUARD_TICK_S", 0.005)
        real = time.monotonic
        monkeypatch.setattr(bridge.time, "monotonic", lambda: real() + SIM_S)
        task = asyncio.create_task(bridge.guard(s))
        await asyncio.sleep(0.1)
        assert not s.ended
        task.cancel()

    asyncio.run(go())


def test_bridge_session_env_cap(monkeypatch):
    monkeypatch.setenv("VH_MAX_CALL_SECONDS", "3600")

    async def go():
        s = bridge.Session(token_hash="h", room_name="r", identity="op", ip="1.1.1.1",
                           room=_BridgeRoom(), idle_timeout_s=0, max_s=bridge.max_call_seconds())
        assert s.max_s == 3600.0 and s.expires_in() in (3599, 3600)

    asyncio.run(go())
