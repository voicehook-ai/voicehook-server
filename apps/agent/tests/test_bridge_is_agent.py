"""Live-Fund 22.10. (Raum orbit-prime-brisk-57DM, MCP-Bridge morningbrief-bridge-22aa): im
room-state stand die Bridge als kind "user" mit audio false. LiveKit führt jeden Bridge-, MCP-
und CLI-Agenten als STANDARD (kind 0), genau wie einen Browser; als Agent erkennbar ist er nur
am Attribut vh.role=agent (server.operator_attrs). Belegt hier:
  - room-state/peers tragen jetzt `role` ("agent" für die Bridge), kind_label bleibt roh.
  - Delta zählt die Bridge an keiner Stelle als Menschen (Teilnehmerliste/Anrede, Pausen und
    Ton-aus-Zustand, solo-Gruß, extra-human STT, Janitor/Re-Dispatch, Abrechnung).
  - RoomIO (Deltas Ohr) bleibt nie an der Bridge hängen, sobald ein Mensch da ist."""

from __future__ import annotations

from types import SimpleNamespace

from agent import bridge, extrahumans, humans, redispatch, worker
from agent.humanstate import ATTR_AWAY
from agent.participants import participants
from agent.server import operator_attrs

from .test_call_guard import _P, _FakeRio, _Room, _Sess


def _bridge_peer(ident: str = "morningbrief-bridge-22aa") -> SimpleNamespace:
    _name, attrs = operator_attrs(name="Morgenbriefing", model="claude-opus-5-5", transport="mcp")
    return SimpleNamespace(identity=ident, kind=0, name="Morgenbriefing", attributes=attrs,
                           track_publications={})


def _human(ident: str = "gast-c8yu09", **attrs) -> SimpleNamespace:
    return SimpleNamespace(identity=ident, kind=0, name="Inhaber", attributes=dict(attrs),
                           track_publications={"m": SimpleNamespace(kind=1, muted=False)})


def test_peer_info_role_agent_for_bridge():
    info = bridge.peer_info(_bridge_peer())
    assert info["kind_label"] == "user"            # roh wie LiveKit (unverändert, CLI-Parität)
    assert info["role"] == "agent" and info["operator"] is True and info["audio"] is False
    assert bridge.peer_info(_human())["role"] == "human"
    assert bridge.peer_info(SimpleNamespace(identity="voice-ai", kind=4, attributes={}))["role"] == "voicebot"
    assert bridge.peer_info(SimpleNamespace(identity="rec-x", kind=0, attributes={}))["role"] == "recorder"


def test_bridge_never_counts_as_human_anywhere():
    b, h = _bridge_peer(), _human()
    assert humans.is_human(b.identity, b.kind, b.attributes) is False
    assert worker.is_human(b) is False and worker.is_operator_agent(b) is True
    assert extrahumans._human(b) is False                                  # keine eigene STT
    assert redispatch.is_human({"identity": b.identity, "kind": 0, "attributes": b.attributes}) is False
    people = participants(SimpleNamespace(remote_participants={b.identity: b, h.identity: h}),
                          is_human=worker.is_human, is_operator=worker.is_operator_agent)
    kinds = {i: k for i, _l, k in people}
    assert kinds == {b.identity: "Agent", h.identity: "Mensch"}            # Anrede, "Wer ist im Call"


def test_bridge_session_humans_present_and_silent_state_ignore_bridge():
    """humans_present (next, Janitor-Hinweis) und Ton-aus/weg (Pausen) nur über Menschen."""
    b, h = _bridge_peer(), _human(**{ATTR_AWAY: "0"})
    s = SimpleNamespace(room=SimpleNamespace(remote_participants={b.identity: b, h.identity: h}))
    assert bridge.Session.human_identities(s) == [h.identity]
    s.human_identities = lambda: bridge.Session.human_identities(s)
    assert bridge.Session.humans_present(s) == 1
    s.room.remote_participants = {b.identity: b}
    assert bridge.Session.humans_present(s) == 0                            # nur Bridge: kein Mensch


def test_room_io_leaves_bridge_for_human_even_before_mic():
    """RoomIO hing an der Bridge (z. B. nach Reload des Menschen): der zurückkehrende Mensch
    wird sofort verknüpft, nicht erst, wenn sein Mikro veröffentlicht ist."""
    b = _P("morningbrief-bridge-22aa", {"vh.role": "agent", "vh.transport": "mcp"})
    h = _P("gast-q2vvqr")                                                 # noch ohne Mikro
    rio = _FakeRio(linked=b)
    assert worker.relink_room_io(_Sess(rio), _Room(b, h), h) is True
    assert rio.set_calls == ["gast-q2vvqr"]


def test_follow_live_input_moves_off_bridge_at_start():
    b = _P("morningbrief-bridge-22aa", {"vh.role": "agent", "vh.transport": "mcp"})
    h = _P("gast-c8yu09")
    h.track_publications = {"m": SimpleNamespace(kind=1, muted=False)}
    rio = _FakeRio(linked=b)
    assert worker.follow_live_input(_Sess(rio), _Room(b, h)) is True
    assert rio.set_calls == ["gast-c8yu09"]
