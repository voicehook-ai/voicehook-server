"""Bridge-Operator, der nur next/say macht, gilt für Delta nie als "nicht erreichbar"
(Produktentscheidung 06.10.: "Claude ist gerade nicht erreichbar", obwohl die Bridge aktiv war).

Kette: bridge.Session.heartbeat (Guard-Takt 1 s, alle ALIVE_EVERY_S = 10 s, solange
serving()) -> operator.alive {alive, ts, idle_s} vom LK-Teilnehmer der Bridge-Session
(= Operator-Identität) -> Worker alive.OperatorAlive.on_packet -> reachable (Stale 20 s).
Simulierte Uhr über 5 Minuten, Client macht alle 7 s ein next (busy) oder say (touch).
"""

from __future__ import annotations

import pytest

from agent import bridge
from agent.alive import ALIVE_STALE_S, OperatorAlive


class _Local:
    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []

    async def publish_data(self, data: bytes, reliable: bool = True, topic: str = "") -> None:  # noqa: ARG002
        import json

        self.published.append((topic, json.loads(data.decode())))


class _Room:
    def __init__(self) -> None:
        self.local_participant = _Local()


async def _simulate(monkeypatch, *, serve_until: float, total: float) -> list[bool]:
    clock = [1000.0]
    monkeypatch.setattr(bridge.time, "monotonic", lambda: clock[0])
    room = _Room()
    s = bridge.Session(token_hash="h", room_name="r", identity="claude-bridge-1", ip="1.2.3.4",
                       room=room, idle_timeout_s=0, max_s=None)  # Idle-Guard aus -> 10-min-Fenster
    s.touch()  # Agent hat die Session nach dem Join abgeholt (vorher kein Lebenszeichen)
    alive = OperatorAlive()
    seen = 0
    reach: list[bool] = []
    t0 = clock[0]
    while clock[0] - t0 < total:
        clock[0] += bridge.GUARD_TICK_S
        el = clock[0] - t0
        if el < serve_until and int(el) % 7 == 0:  # next (läuft) bzw. say
            s.touch()
        await s.heartbeat(clock[0])
        for topic, payload in room.local_participant.published[seen:]:
            assert topic == "operator.alive"
            alive.on_packet(payload, clock[0])
        seen = len(room.local_participant.published)
        reach.append(alive.reachable(True, clock[0]))
    return reach


@pytest.mark.asyncio
async def test_bridge_next_say_only_never_unreachable(monkeypatch):
    monkeypatch.setattr(bridge, "ALIVE_EVERY_S", 10.0)
    reach = await _simulate(monkeypatch, serve_until=1e9, total=300)
    assert all(reach), f"unerreichbar bei Sekunde {reach.index(False) + 1}"


@pytest.mark.asyncio
async def test_bridge_alive_cadence_below_stale_window(monkeypatch):
    assert bridge.ALIVE_EVERY_S + bridge.GUARD_TICK_S < ALIVE_STALE_S


@pytest.mark.asyncio
async def test_positive_control_unserved_bridge_goes_unreachable(monkeypatch):
    """Positivkontrolle: bedient niemand die Session (> Idle-Fenster), endet das
    Lebenszeichen und Delta darf "nicht erreichbar" sagen. Der Test kann also rot werden."""
    monkeypatch.setattr(bridge, "ALIVE_EVERY_S", 10.0)
    monkeypatch.setattr(bridge, "DEFAULT_IDLE_MIN", 1.0)  # Fenster 60 s statt 10 min
    reach = await _simulate(monkeypatch, serve_until=5, total=150)
    assert reach[:60] == [True] * 60
    assert reach[-1] is False


@pytest.mark.asyncio
async def test_alive_payload_matches_cli(monkeypatch):
    clock = [5.0]
    monkeypatch.setattr(bridge.time, "monotonic", lambda: clock[0])
    room = _Room()
    s = bridge.Session(token_hash="h", room_name="r", identity="claude-bridge-1", ip="1.2.3.4",
                       room=room, idle_timeout_s=600, max_s=None)
    s.touch()  # abgeholt
    await s.heartbeat(clock[0])
    (topic, p), = room.local_participant.published
    assert topic == "operator.alive" and p["alive"] is True
    assert isinstance(p["ts"], float) and "idle_s" in p
