"""bridge_idle (Live-Fund 22.10., MCP-Join vom Handy reagierte nach kurzer Zeit nicht mehr).

Eine MCP-Session in einer Chat-App lauscht nach ihrem Zug nicht weiter: `next` ist Long-Poll,
nichts weckt sie. Bisher sah Delta das nur über idle_s im 10-s-Lebenszeichen und frühestens
nach agent_idle_s() (45 s). Jetzt meldet die Bridge selbst listening/bridge_idle und schickt
das Lebenszeichen beim Wechsel sofort; der Worker hält das Flag je Operator bereit
(agent.operator_bridge_idle). Verpasste Nutzer-Turns kommen beim nächsten next gebündelt."""

from __future__ import annotations

import pytest

from agent import bridge
from agent.alive import OperatorAlive

from .test_bridge_alive_reach import _Room


def _session(monkeypatch, clock):  # noqa: ANN001, ANN202
    monkeypatch.setattr(bridge.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(bridge, "ALIVE_EVERY_S", 10.0)
    room = _Room()
    s = bridge.Session(token_hash="h", room_name="r", identity="morningbrief-bridge-22aa", ip="1.2.3.4",
                       room=room, idle_timeout_s=0, max_s=None, surface="mcp")
    s.touch()
    return s, room


@pytest.mark.asyncio
async def test_bridge_idle_flag_flips_immediately_after_threshold(monkeypatch):
    clock = [1000.0]
    s, room = _session(monkeypatch, clock)
    s.busy = 1                                   # next läuft
    await s.heartbeat(clock[0])
    first = room.local_participant.published[-1][1]
    assert first["listening"] is True and first["bridge_idle"] is False
    s.busy = 0
    s.next_end_at = clock[0]                     # Zug beendet, holt nicht mehr ab
    n = len(room.local_participant.published)
    for _ in range(int(bridge.BRIDGE_IDLE_S)):
        clock[0] += 1.0
        await s.heartbeat(clock[0])
    pkts = [p for _t, p in room.local_participant.published[n:]]
    assert pkts and pkts[-1]["bridge_idle"] is True and pkts[-1]["listening"] is False
    assert clock[0] - (1000.0) == bridge.BRIDGE_IDLE_S  # sofort beim Wechsel, kein 10-s-Warten
    alive = OperatorAlive()
    alive.on_packet(pkts[-1], 0.0)
    assert alive.idle_bridge(1.0) is True
    assert alive.idle_bridge(1.0 + alive.stale_s + 1) is False   # veraltetes Lebenszeichen


@pytest.mark.asyncio
async def test_bridge_back_in_next_clears_flag(monkeypatch):
    clock = [1000.0]
    s, room = _session(monkeypatch, clock)
    s.next_end_at = clock[0]
    clock[0] += bridge.BRIDGE_IDLE_S + 1
    await s.heartbeat(clock[0])
    assert room.local_participant.published[-1][1]["bridge_idle"] is True
    s.busy = 1
    clock[0] += 1.0
    await s.heartbeat(clock[0])
    assert room.local_participant.published[-1][1]["bridge_idle"] is False


def test_cli_alive_without_field_never_bridge_idle():
    a = OperatorAlive()
    a.on_packet({"alive": True, "ts": 1, "idle_s": 300}, 0.0)
    assert a.idle_bridge(1.0) is False


def test_env_off(monkeypatch):  # noqa: ANN001
    monkeypatch.setenv("VOICEHOOK_BRIDGE_IDLE_S", "0")
    assert bridge.bridge_idle_s() == 0.0
    monkeypatch.setenv("VOICEHOOK_BRIDGE_IDLE_S", "x")
    assert bridge.bridge_idle_s() == bridge.BRIDGE_IDLE_S
