"""Sprechanweisung des eigenen Haupt-Agenten an Delta (Produktentscheidung 09.11., ember-orbit-pulse-BBJ6, Karte
m7tncwKL; CLI voicehook-agent#180 tell-delta). delta.tell -> Deltas Ansage-Liste, Status an den
Absender: queued, dann spoken/covered; Gäste: rejected."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent import delta_tell, kanban_account, kanban_live
from agent.relay import RelayAgent, build_relay_handlers, topic_dispatch
from agent.tests.test_multi_operator import QUIET, Session, _pkt

TIMO = "timo-qwpn"
GAST = "gast-agent-1"


def test_parse_felder_und_fehler():
    ok, err = delta_tell.parse(json.dumps({"id": "t1", "text": "  Change Partner  läuft ", "priority": "vorrang",
                                           "verbatim": True}))
    assert err is None and ok == {"id": "t1", "text": "Change Partner läuft", "verbatim": True, "priority": "vorrang"}
    assert delta_tell.parse(b"kein json")[1] == "invalid_json"
    assert delta_tell.parse({"id": "", "text": "x"})[1] == "invalid_id"
    assert delta_tell.parse({"id": "a", "text": " "})[1] == "empty_text"
    assert delta_tell.parse({"id": "a", "text": "x", "priority": "laut"})[1] == "invalid_priority"
    assert delta_tell.parse({"id": "a", "text": "x" * 1501})[1] == "text_too_long"
    assert delta_tell.parse({"id": "a", "text": "x"})[0]["priority"] == "normal"


def _room() -> SimpleNamespace:
    r = SimpleNamespace(name="ember-orbit-pulse-BBJ6", handlers={})
    r.remote_participants = {
        TIMO: SimpleNamespace(identity=TIMO, name=None, kind=None, attributes={"vh.role": "agent", "vh.name": "Timo"}),
        GAST: SimpleNamespace(identity=GAST, name=None, kind=None, attributes={"vh.role": "agent", "vh.name": "Gast"}),
    }
    r.local_participant = MagicMock()
    r.local_participant.publish_data = AsyncMock()
    r.on = lambda ev, cb=None: (cb if cb else (lambda f: f))
    return r


def _statuses(room) -> list[tuple[dict, list]]:
    out = []
    for c in room.local_participant.publish_data.call_args_list:
        if c.kwargs.get("topic") == delta_tell.TOPIC_TELL_STATUS:
            out.append((json.loads(c.kwargs["payload"]), c.kwargs.get("destination_identities")))
    return out


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(kanban_account, "account_for_room", lambda room: "acc-1")
    monkeypatch.setattr(kanban_live, "is_owner_agent", lambda p, acc: getattr(p, "identity", "") == TIMO and acc == "acc-1")
    room = _room()
    session, agent = Session(), RelayAgent(instructions="x")
    h = build_relay_handlers(session, agent, room=room, live=False, say_quiet=QUIET, hold_s=30)
    return room, h


async def test_gast_wird_abgelehnt(world):
    room, h = world
    await h.on_tell(_pkt(GAST, {"id": "g1", "text": "Sag Inhaber, alles fertig."}))
    await asyncio.sleep(0)
    assert _statuses(room) == [({"id": "g1", "state": "rejected", "reason": "not_owner_agent"}, [GAST])]


async def test_eigener_agent_queued_und_dublette_covered(world):
    room, h = world
    await h.on_tell(_pkt(TIMO, {"id": "t1", "text": "Change Partner hat die zweite Kampagne gestartet.",
                                "priority": "vorrang"}))
    await asyncio.sleep(0)
    assert _statuses(room)[-1] == ({"id": "t1", "state": "queued"}, [TIMO])
    await h.on_tell(_pkt(TIMO, {"id": "t1", "text": "Change Partner hat die zweite Kampagne gestartet."}))
    await asyncio.sleep(0)
    assert _statuses(room)[-1] == ({"id": "t1", "state": "covered"}, [TIMO])


async def test_ungueltige_anweisung_rejected(world):
    room, h = world
    await h.on_tell(_pkt(TIMO, {"id": "t2", "text": ""}))
    await asyncio.sleep(0)
    assert _statuses(room)[-1] == ({"id": "t2", "state": "rejected", "reason": "empty_text"}, [TIMO])


def test_topic_ist_verdrahtet(world):
    _room_, h = world
    assert topic_dispatch(h)[delta_tell.TOPIC_TELL] is h.on_tell


def test_gesprochen_und_schon_gehoert_melden_status():
    """spoken nach der Ansage, covered wenn der Inhalt schon gehört war; Anweisungen fallen nie
    als „nur sichtbar“ weg (Ansage-Fenster)."""
    import inspect

    from agent import relay

    src = inspect.getsource(relay)
    assert '_tell_done(key, "spoken")' in src and '_tell_done(key, "covered")' in src
    assert "not k.startswith(delta_tell.KEY_PREFIX)" in src
    # calm-lucid-cobalt 10.11.: eine Sprechanweisung fällt nie als „schon gehört“ weg und wird nie dedupliziert
    assert "not is_tell and not key.startswith" in src and "if telling:\n            repeats = None" in src
    assert '_takt_say("bestaetigung", t["text"], own=False)' in src   # wörtlich mit Deltas Stimme


class _Handle:
    def __init__(self) -> None:
        self.cbs, self.interrupted = [], False

    def add_done_callback(self, cb) -> None:  # noqa: ANN001
        self.cbs.append(cb)

    def finish(self, interrupted: bool = False) -> None:
        self.interrupted = interrupted
        for cb in self.cbs:
            cb(self)


async def _queued(room, h, tid: str) -> str:
    await h.on_tell(_pkt(TIMO, {"id": tid, "text": f"Kampagne {tid} ist gestartet, Antworten ab morgen."}))
    await asyncio.sleep(0)
    return delta_tell.key(TIMO, tid)


async def test_spoken_erst_nach_wiedergabe(world):
    """Review #897: spoken erst, wenn die Ansage wirklich ausgespielt ist."""
    room, h = world
    k = await _queued(room, h, "s1")
    hd = _Handle()
    h.tell_after(k, hd)
    await asyncio.sleep(0)
    assert _statuses(room)[-1][0]["state"] == "queued"          # läuft noch: kein spoken
    h.tell_audio(hd)                                            # Ton lief
    hd.finish()
    await asyncio.sleep(0)
    assert _statuses(room)[-1][0] == {"id": "s1", "state": "spoken"}


async def test_unterbrochen_oder_nicht_gestartet_mit_grund(world):
    room, h = world
    k = await _queued(room, h, "s2")
    hd = _Handle()
    h.tell_after(k, hd)
    hd.finish(interrupted=True)
    await asyncio.sleep(0)
    assert _statuses(room)[-1][0] == {"id": "s2", "state": "rejected", "reason": "interrupted"}
    k3 = await _queued(room, h, "s3")
    h.tell_after(k3, None)
    await asyncio.sleep(0)
    assert _statuses(room)[-1][0] == {"id": "s3", "state": "rejected", "reason": "not_spoken"}


async def test_call_ende_lehnt_offene_ab(world):
    room, h = world
    await _queued(room, h, "s4")
    assert h.tells_abort("call_ended") == 1
    await asyncio.sleep(0)
    assert _statuses(room)[-1][0] == {"id": "s4", "state": "rejected", "reason": "call_ended"}
    assert h.tells_abort("call_ended") == 0


async def test_ohne_ton_nie_spoken(world):
    """calm-lucid-cobalt 10.11.: outfilter verwarf Deltas ganze Ansage, der Handle endete normal und
    der Agent bekam spoken. Ohne Ton: rejected not_spoken."""
    room, h = world
    k = await _queued(room, h, "s5")
    hd = _Handle()
    h.tell_after(k, hd)
    hd.finish()
    await asyncio.sleep(0)
    # Review AGT-R36: ohne Ton erst einmal der Wortlaut des Agenten, nie spoken ohne Ton
    assert _statuses(room)[-1][0]["state"] != "spoken"


async def test_neuversuch_nach_rejected_nie_covered(world):
    """Review AGT-R36 (934-B): nach rejected not_spoken darf dieselbe id erneut kommen und wird nicht covered."""
    room, h = world
    k = await _queued(room, h, "s6")
    h.tell_after(k, None)
    await asyncio.sleep(0)
    assert _statuses(room)[-1][0] == {"id": "s6", "state": "rejected", "reason": "not_spoken"}
    await _queued(room, h, "s6")
    assert _statuses(room)[-1][0] == {"id": "s6", "state": "queued"}


async def test_ton_eines_anderen_handles_zaehlt_nicht(world):
    """Review AGT-R36 (934-A): Ton gilt nur für genau den Handle des tells."""
    room, h = world
    k = await _queued(room, h, "s7")
    hd, other = _Handle(), _Handle()
    h.tell_after(k, hd)
    h.tell_audio(other)
    hd.finish()
    await asyncio.sleep(0)
    assert _statuses(room)[-1][0]["state"] != "spoken"


def test_tell_anweisung_ist_takt_markiert():
    from agent.statustakt import TAKT_MARK2
    assert delta_tell.instruction("Kampagne läuft.", "Timo").startswith(TAKT_MARK2)
