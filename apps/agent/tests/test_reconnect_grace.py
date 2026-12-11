"""Frist ohne Menschen mit wartenden Agenten (Vorfall 07.10. bold-drift-brisk-5V3H).

13:39:56 UTC schloss LiveKit gast-pducmf (PEER_CONNECTION_DISCONNECTED -> Grund
CONNECTION_TIMEOUT, Laptop-Schlaf/Netz), 120 s später löschte der Server den Raum,
Claude über die Bridge flog raus. Jetzt: Agenten im Raum + unerwarteter Abbruch ->
VH_IDLE_NO_HUMAN_AGENT_SECONDS (300 s); bewusstes Auflegen (CLIENT_INITIATED) und Räume
ohne Agenten bleiben bei 120 s. Zeiten skaliert (Frist 0.1 s, Agenten-Frist 0.3 s).
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from livekit import rtc

import agent.worker as worker
from agent import humans, redispatch
from agent.worker import CallGuard

from .test_call_guard import FakeCtx, FakeRoom, FakeSession

BASE, AGENT = 0.1, 0.3
DR = rtc.DisconnectReason


class _Local:
    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []

    async def publish_data(self, payload: bytes, topic: str = "", reliable: bool = True) -> None:
        self.published.append((topic, json.loads(payload.decode())))


def _room(*, operator: bool) -> FakeRoom:
    room = FakeRoom()
    room.local_participant = _Local()
    room.join("gast-pducmf")
    room.join("voice-ai-1", kind=rtc.ParticipantKind.PARTICIPANT_KIND_AGENT)  # Delta-Worker
    if operator:
        op = SimpleNamespace(identity="claude-bridge-1", kind=rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD,
                             attributes={"vh.role": "agent"})
        room.remote_participants[op.identity] = op
        room.emit("participant_connected", op)
    return room


def _leave(room: FakeRoom, identity: str, reason) -> None:  # noqa: ANN001
    p = room.remote_participants.pop(identity)
    p.disconnect_reason = reason
    room.emit("participant_disconnected", p)


def _guard(room: FakeRoom):
    ctx, session = FakeCtx(room), FakeSession()
    return CallGuard(ctx, session, max_seconds=None, idle_seconds=BASE, agent_idle_seconds=AGENT), ctx


async def test_unexpected_drop_with_agent_waits_agent_grace_and_tells_why():
    room = _room(operator=True)
    guard, ctx = _guard(room)
    guard.start()
    _leave(room, "gast-pducmf", DR.CONNECTION_TIMEOUT)
    await asyncio.sleep(0.2)                       # Grundfrist vorbei, Agent wartet
    assert guard.end_reason is None and ctx.deleted == []
    await asyncio.sleep(0.2)
    assert guard.end_reason == "idle_no_human" and ctx.deleted == ["test-room"]
    topic, msg = room.local_participant.published[-1]
    assert topic == "call_end" and msg["reason"] == "idle_no_human" and msg["grace_s"] == round(AGENT)
    assert "kein Mensch mehr verbunden" in msg["message"]


async def test_return_within_agent_grace_keeps_call():
    room = _room(operator=True)
    guard, ctx = _guard(room)
    guard.start()
    _leave(room, "gast-pducmf", DR.CONNECTION_TIMEOUT)
    await asyncio.sleep(0.2)
    room.join("gast-pducmf")                       # Client-Reconnect, gleiche Identität
    await asyncio.sleep(0.25)
    assert guard.end_reason is None and ctx.deleted == []
    await guard.end("test_cleanup", delete_room=False)


async def test_deliberate_hangup_with_agent_keeps_base_grace():
    room = _room(operator=True)
    guard, ctx = _guard(room)
    guard.start()
    _leave(room, "gast-pducmf", DR.CLIENT_INITIATED)  # Auflegen-Knopf / Tab zu
    await asyncio.sleep(0.15)
    assert guard.end_reason == "idle_no_human" and ctx.deleted == ["test-room"]


async def test_unexpected_drop_without_agent_gets_long_grace():
    """Produktentscheidung 15.11. (Handy im Hintergrund): unerwarteter Abbruch hält die lange Frist auch ohne wartende Agenten
    (vorher Grundfrist, Produktentscheidung 04.10.); bewusstes Auflegen bleibt bei der Grundfrist (test_grace_matrix)."""
    room = _room(operator=False)                   # nur Delta
    guard, ctx = _guard(room)
    guard.start()
    _leave(room, "gast-pducmf", DR.CONNECTION_TIMEOUT)
    await asyncio.sleep(0.15)                      # über der Grundfrist (0.1), unter der langen (0.3)
    assert guard.end_reason is None
    await asyncio.sleep(0.25)
    assert guard.end_reason == "idle_no_human" and ctx.deleted == ["test-room"]
    assert guard._end_grace_kind == "unexpected"


async def test_agent_leaving_during_grace_keeps_long_grace(monkeypatch):
    """Seit 15.11. entscheidet der unerwartete Abbruch des Menschen, nicht der wartende Agent."""
    monkeypatch.setattr(worker, "IDLE_RECHECK_S", 0.02)
    room = _room(operator=True)
    guard, ctx = _guard(room)
    guard.start()
    _leave(room, "gast-pducmf", DR.CONNECTION_TIMEOUT)
    await asyncio.sleep(0.05)
    _leave(room, "claude-bridge-1", DR.CLIENT_INITIATED)
    await asyncio.sleep(0.12)
    assert guard.end_reason is None
    await asyncio.sleep(0.25)
    assert guard.end_reason == "idle_no_human"


async def test_no_human_from_start_with_agent_keeps_base_grace():
    room = _room(operator=True)
    room.remote_participants.pop("gast-pducmf")    # nie ein Mensch da: kein Abbruch
    guard, ctx = _guard(room)
    guard.start()
    await asyncio.sleep(0.15)
    assert guard.end_reason == "idle_no_human"


# -- Env ---------------------------------------------------------------------
def test_agent_grace_env(monkeypatch):
    monkeypatch.delenv("VH_IDLE_NO_HUMAN_SECONDS", raising=False)
    monkeypatch.delenv("VH_IDLE_NO_HUMAN_AGENT_SECONDS", raising=False)
    assert humans.agent_no_human_seconds() == 300.0 == worker.idle_no_human_agent_seconds()
    monkeypatch.setenv("VH_IDLE_NO_HUMAN_AGENT_SECONDS", "600")
    assert humans.agent_no_human_seconds() == 600.0
    for raw in ("", "x", "0", "-5"):
        monkeypatch.setenv("VH_IDLE_NO_HUMAN_AGENT_SECONDS", raw)
        assert humans.agent_no_human_seconds() == 300.0
    monkeypatch.setenv("VH_IDLE_NO_HUMAN_AGENT_SECONDS", "60")  # nie kürzer als die Grundfrist
    assert humans.agent_no_human_seconds() == 120.0


@pytest.mark.parametrize("agents,deliberate,expected", [
    (True, False, 300.0), (True, True, 120.0), (False, False, 300.0), (False, True, 120.0)])   # Produktentscheidung 15.11.: unerwartet = 300 s auch ohne Agenten
def test_grace_matrix(monkeypatch, agents, deliberate, expected):  # noqa: ANN001
    monkeypatch.delenv("VH_IDLE_NO_HUMAN_SECONDS", raising=False)
    monkeypatch.delenv("VH_IDLE_NO_HUMAN_AGENT_SECONDS", raising=False)
    assert humans.grace_seconds(agents=agents, deliberate=deliberate) == expected


def test_ended_message():
    assert humans.ended_message("idle_no_human", 300) == (
        "Der Raum wurde beendet, weil seit 300 s kein Mensch mehr verbunden war.")
    assert "max_duration" in humans.ended_message("max_duration")


# -- Janitor (HTTP-Dienst) ---------------------------------------------------
HUMAN = {"identity": "gast-pducmf", "kind": 0}
DELTA = {"identity": "agent-AJ_x", "kind": "AGENT"}
CLAUDE = {"identity": "claude-bridge-1", "kind": 0, "attributes": {"vh.role": "agent"}}


def _janitor(parts: dict, t: list[float]):
    deleted: list[str] = []
    rd = redispatch.Redispatcher(list_rooms=lambda: list(parts), list_participants=lambda r: parts[r],
                                 dispatch=lambda r, a: None, clock=lambda: t[0],
                                 delete_room=deleted.append, mark_ended=lambda r, w: None,
                                 no_human_s=120.0, agent_no_human_s=300.0)
    return rd, deleted


@pytest.mark.parametrize("others,limit", [([DELTA, CLAUDE], 330.0), ([DELTA], 330.0)])   # Produktentscheidung 15.11.: Worker da -> Worker entscheidet, Janitor erst nach Frist + 30
def test_janitor_grace_after_drop(others, limit):  # noqa: ANN001
    t = [0.0]
    parts = {"r": [HUMAN, *others]}
    rd, deleted = _janitor(parts, t)
    rd.scan()
    parts["r"] = list(others)                       # Mensch weg
    t[0] = 1.0
    rd.scan()
    t[0] = 1.0 + limit - 1
    rd.scan()
    assert deleted == []
    t[0] = 1.0 + limit
    rd.scan()
    assert deleted == ["r"]


def test_janitor_never_seen_human_keeps_base_grace():
    t = [0.0]
    rd, deleted = _janitor({"r": [DELTA, CLAUDE]}, t)
    rd.scan()
    t[0] = 120.0
    rd.scan()
    assert deleted == ["r"]



@pytest.mark.parametrize("base,agent", [(None, None), ("120", "300"), ("200", "250"), ("400", "300"), ("90", "900")])
def test_departure_timeout_always_above_longest_grace(monkeypatch, base, agent):  # noqa: ANN001
    """Review Team 15.11.: LiveKit darf den Raum nie vor dem Ende der Frist schließen (departure ≥ Frist + 30)."""
    from agent import server

    for k, v in (("VH_IDLE_NO_HUMAN_SECONDS", base), ("VH_IDLE_NO_HUMAN_AGENT_SECONDS", agent)):
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)
    longest = max(humans.grace_seconds(agents=a, deliberate=d) for a in (True, False) for d in (True, False))
    assert server._departure_timeout_s() >= longest + 30
