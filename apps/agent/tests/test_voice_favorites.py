"""Stimmen-Rangfolge (Produktentscheidung 07.10.2026) und Beitrittsgruß in der Agenten-Stimme.

- Automatisch: Leda, Zephyr, Orus der Reihe nach, dann erlaubte Restliste.
- Gesperrt (Fenrir, Aoede, Despina, Sulafat) nie automatisch, als Wunsch erlaubt.
- Wunschstimme hat Vorrang, außer sie ist Deltas Stimme; nie Deltas Stimme.
- Gruß-Bug: operator.say kam vor participant_connected (participant=None), lief in Deltas
  Stimme. SenderGate hält das Paket bis zum Beitritt, dann spricht die Agenten-Stimme.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from livekit.rtc import DataPacket

from agent.opvoice import (
    AUTO_VOICES,
    BLOCKED_VOICES,
    FAVORITE_VOICES,
    OperatorVoices,
    SenderGate,
    pick_voice,
)
from agent.tests.test_multi_operator import _build, _FakeTTS, _finish_all

DELTA = "de-DE-Chirp3-HD-Charon"
V = "de-DE-Chirp3-HD-{}".format


def _voices(delta: str = DELTA) -> OperatorVoices:
    return OperatorVoices(tts_factory=_FakeTTS, warm=False, delta=delta)


# ── Vergabe ─────────────────────────────────────────────────────────────────────
def test_favorites_in_order_per_agent_in_room():
    assert FAVORITE_VOICES == ("Leda", "Zephyr", "Orus")
    vo = _voices()
    vo.sync({"claude-a1": None})
    vo.sync({"claude-a1": None, "deepseek-b2": None})
    vo.sync({"claude-a1": None, "deepseek-b2": None, "gpt-c3": None})
    assert [vo.voice_for(i) for i in ("claude-a1", "deepseek-b2", "gpt-c3")] == \
        [V("Leda"), V("Zephyr"), V("Orus")]
    # Identität spielt keine Rolle mehr: wer zuerst da ist, bekommt Leda
    assert pick_voice("irgendwer-ffff", set(), delta=DELTA) == V("Leda")
    assert pick_voice("x", {V("Leda")}, delta=DELTA) == V("Zephyr")


def test_freed_favorite_goes_to_next_newcomer_existing_keep_theirs():
    vo = _voices()
    vo.sync({"a": None, "b": None})
    vo.sync({"b": None})                       # a (Leda) geht
    vo.sync({"b": None, "c": None})
    assert vo.voice_for("b") == V("Zephyr") and vo.voice_for("c") == V("Leda")


def test_after_favorites_rest_list_without_blocked():
    assert AUTO_VOICES[3:5] == ("Kore", "Puck")        # "mittel" vor den unbewerteten
    assert not BLOCKED_VOICES & set(AUTO_VOICES)
    assert {"Fenrir", "Aoede", "Despina", "Sulafat"} == BLOCKED_VOICES
    taken = {V(v) for v in FAVORITE_VOICES}
    assert pick_voice("x", taken, delta=DELTA) == V("Kore")


def test_blocked_never_automatic_even_when_exhausted():
    vo = _voices()
    ops: dict[str, str | None] = {}
    for n in range(40):                        # mehr Agenten als Stimmen: teilen
        ops[f"agent-{n}"] = None
        vo.sync(dict(ops))
    used = {vo.voice_for(i) for i in ops}
    assert not {V(b) for b in BLOCKED_VOICES} & used
    assert DELTA not in used


def test_wish_wins_blocked_wish_allowed_delta_wish_not():
    assert pick_voice("x", set(), wish="Puck", delta=DELTA) == V("Puck")
    assert pick_voice("x", set(), wish="Sulafat", delta=DELTA) == V("Sulafat")  # Wunsch ok
    assert pick_voice("x", set(), wish="Charon", delta=DELTA) == V("Leda")      # = Delta: nein
    vo = _voices()
    vo.sync({"a": "Orus", "b": None})
    assert vo.voice_for("a") == V("Orus") and vo.voice_for("b") == V("Leda")


def test_never_delta_voice_even_if_delta_is_a_favorite():
    delta = V("Leda")
    assert pick_voice("x", set(), delta=delta) == V("Zephyr")
    assert pick_voice("x", set(), wish="Leda", delta=delta) == V("Zephyr")
    vo = _voices(delta)
    vo.sync({"a": None, "b": None})
    assert [vo.voice_for("a"), vo.voice_for("b")] == [V("Zephyr"), V("Orus")]


# ── Beitrittsgruß ───────────────────────────────────────────────────────────────
class _Event:
    """proto RoomEvent data_packet_received (nur was SenderGate liest)."""

    def __init__(self, identity: str) -> None:
        self.data_packet_received = SimpleNamespace(participant_identity=identity)

    def WhichOneof(self, _f: str) -> str:  # noqa: N802
        return "data_packet_received"


class _Room:
    """Raum wie livekit.rtc.Room: _on_room_event verteilt data_received; ein Absender, den
    remote_participants noch nicht kennt, kommt mit participant=None an."""

    def __init__(self) -> None:
        self.remote_participants: dict = {}
        self.on_data = None

    def _on_room_event(self, event: _Event) -> None:
        ident = event.data_packet_received.participant_identity
        p = self.remote_participants.get(ident)
        self.on_data(DataPacket(data=event.payload, kind=0, participant=p, topic="operator.say"))


def _send(room: _Room, ident: str, payload: dict) -> None:
    ev = _Event(ident)
    ev.payload = json.dumps(payload).encode()
    room._on_room_event(ev)


async def test_greet_before_join_is_spoken_in_agent_voice():
    vo = _voices()
    session, _agent, _r, h = _build(voices=vo)
    room = _Room()
    gate = SenderGate(room, max_wait=2.0)
    room.on_data = lambda pkt: gate.dispatch(h.on_say, pkt)

    # Bridge: Gruß direkt nach dem Connect, Worker kennt den Agenten noch nicht
    _send(room, "claude-devbox-9044", {"text": "Hallo, hier ist Claude."})
    await asyncio.sleep(0.05)
    assert session.said == []                  # gehalten, nicht in Deltas Stimme
    # participant_connected: Worker vergibt die Stimme (_sync_role), dann der Gate
    p = SimpleNamespace(identity="claude-devbox-9044", attributes={"vh.role": "agent"})
    room.remote_participants[p.identity] = p
    vo.sync({p.identity: None})
    gate.on_connected(p)
    # zweites Paket (schon bekannt) überholt den Gruß nicht
    _send(room, "claude-devbox-9044", {"text": "Worum geht es?", "seq": 1})
    await _finish_all(session)
    assert session.said == ["Hallo, hier ist Claude.", "Worum geht es?"]
    frames = [f async for f in session.audio[0]]
    assert frames == [("frame", V("Leda"), "Hallo, hier ist Claude.")]   # Agenten-Stimme
    assert vo.voice_for("claude-devbox-9044") == V("Leda")


async def test_unknown_sender_timeout_falls_back_unchanged():
    vo = _voices()
    session, _agent, _r, h = _build(voices=vo)
    room = _Room()
    gate = SenderGate(room, max_wait=0.05)
    room.on_data = lambda pkt: gate.dispatch(h.on_say, pkt)
    _send(room, "ghost-1", {"text": "Niemand kommt."})
    await _finish_all(session)
    assert session.said == ["Niemand kommt."]
    assert session.audio[0] is None            # wie bisher: Deltas Session-TTS


async def test_known_sender_not_held():
    vo = _voices()
    session, _agent, _r, h = _build(voices=vo)
    room = _Room()
    p = SimpleNamespace(identity="claude-1", attributes={})
    room.remote_participants[p.identity] = p
    vo.sync({p.identity: "Zephyr"})
    gate = SenderGate(room, max_wait=5.0)
    room.on_data = lambda pkt: gate.dispatch(h.on_say, pkt)
    _send(room, "claude-1", {"text": "Sofort.", "seq": 1})
    await asyncio.sleep(0.01)
    await _finish_all(session)
    assert session.said == ["Sofort."]
    assert [f async for f in session.audio[0]] == [("frame", V("Zephyr"), "Sofort.")]
