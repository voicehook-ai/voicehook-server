"""Karten-Klick vor participant_connected (Produktentscheidung 23.10.2026, Raum lucid-vivid-nova-Z3WT 06:39:38:
"[decide] vote ignoriert (kein Mensch)" beim Reconnect). livekit liefert das Paket eines noch
unbekannten Absenders mit participant=None; der Worker gibt delta.decide jetzt wie alle anderen
Pakete über den SenderGate (hält bis zum Beitritt). Agenten bleiben ausgeschlossen."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from livekit.rtc import DataPacket

from agent import worker
from agent.opvoice import SenderGate
from agent.tests.test_decisions import _PEERS, _hub, _rpc


class _Event:
    def __init__(self, identity: str, payload: bytes) -> None:
        self.data_packet_received = SimpleNamespace(participant_identity=identity)
        self.payload = payload

    def WhichOneof(self, _f: str) -> str:  # noqa: N802
        return "data_packet_received"


class _Room:
    """Wie livekit.rtc.Room: unbekannter Absender -> participant=None."""

    def __init__(self) -> None:
        self.remote_participants: dict = {}
        self.on_data = None

    def _on_room_event(self, event: _Event) -> None:
        p = self.remote_participants.get(event.data_packet_received.participant_identity)
        self.on_data(DataPacket(data=event.payload, kind=0, participant=p, topic="delta.decide"))


@pytest.mark.asyncio
async def test_vote_before_join_is_held_and_counted_agent_still_ignored() -> None:
    hub, _lp = _hub(*[p for k, p in _PEERS.items() if k != "inhaber"])
    card = await _rpc(hub, "dev2-bridge", {"question": "Deploy heute?"})
    room = _Room()
    gate = SenderGate(room, max_wait=2.0)
    room.on_data = lambda pkt: gate.dispatch(hub.on_vote, pkt)
    room._on_room_event(_Event("inhaber", json.dumps({"id": card["id"], "verdict": "yes"}).encode()))
    await asyncio.sleep(0.05)
    assert hub.board.by_number(1).state == "open"               # gehalten, nicht verworfen
    inhaber = _PEERS["inhaber"]
    room.remote_participants[inhaber.identity] = inhaber
    hub.room.remote_participants[inhaber.identity] = inhaber
    gate.on_connected(inhaber)
    for _ in range(50):
        if hub.board.by_number(1).state != "open":
            break
        await asyncio.sleep(0.02)
    assert hub.board.by_number(1).state == "decided"            # Positivkontrolle: gezählt

    card2 = await _rpc(hub, "dev2-bridge", {"question": "Zweite Frage?"})
    bot = _PEERS["claude"]
    room.remote_participants[bot.identity] = bot
    room._on_room_event(_Event(bot.identity, json.dumps({"id": card2["id"], "verdict": "yes"}).encode()))
    await asyncio.sleep(0.05)
    assert hub.board.by_number(2).state == "open"               # Agent: nie


def test_worker_routes_votes_through_sender_gate() -> None:
    import inspect

    src = inspect.getsource(worker)
    assert "sender_gate.dispatch(dec_hub.on_vote, packet)" in src
    assert "asyncio.create_task(dec_hub.on_vote(packet))" not in src
