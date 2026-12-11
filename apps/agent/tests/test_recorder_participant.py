"""Versteckter Mitschnitt (Identität rec-*, hidden): LiveKit-Clients sehen ihn nie, die
Server-API ListParticipants aber schon (live belegt 18.10., permission.hidden=true, kind
STANDARD). Er darf dort weder als Mensch zählen (Janitor hielte den Raum offen, Re-Dispatch
holte Delta in einen Raum ohne Menschen, Operator-Gate ginge auf) noch als wartender Agent
(längere Frist)."""

from __future__ import annotations

from agent import humans
from agent.redispatch import Redispatcher, needs_delta

HUMAN = {"identity": "host-ut46y7", "kind": "STANDARD"}
DELTA = {"identity": "agent-AJ_x", "kind": "AGENT"}
REC = {"identity": "rec-8a83e8", "kind": "STANDARD"}


def test_recorder_is_not_human_positive_control_host_is():
    assert not humans.is_human("rec-8a83e8", 0, {})
    assert humans.is_human("host-ut46y7", 0, {})        # Positivkontrolle
    assert humans.is_human("record-fan", 0, {})          # nur das Präfix "rec-", kein Wortanfang


def test_recorder_alone_never_triggers_delta_dispatch():
    assert not needs_delta([REC])
    assert needs_delta([HUMAN, REC])                     # Positivkontrolle: Mensch ohne Delta


def test_janitor_ends_room_when_only_recorder_and_delta_remain():
    t, deleted = [0.0], []
    rooms = {"r": [HUMAN, DELTA, REC]}
    rd = Redispatcher(list_rooms=lambda: list(rooms), list_participants=lambda r: rooms[r],
                      dispatch=lambda r, a: None, mode_of=lambda r: "normal", clock=lambda: t[0],
                      delete_room=deleted.append, mark_ended=lambda r, why: None,
                      no_human_s=120.0, agent_no_human_s=300.0)
    rd.scan()                                            # Mensch da: had_human
    rooms["r"] = [DELTA, REC]                            # Mensch weg, Mitschnitt bleibt
    rd.scan()
    t[0] = 329.0
    rd.scan()
    assert deleted == []
    t[0] = 330.0
    rd.scan()
    assert deleted == ["r"]                              # nie: Mitschnitt hält den Raum nicht offen. Bewusstes Auflegen
    # beendet der Worker (Delta) selbst nach 120 s (CallGuard, test_grace_matrix); der Janitor ist nur das Netz danach
