"""Delta 2, Block 3a: CallGuard (Leerlauf, Höchstdauer, Ende nur über den Guard), Session überlebt Reconnects."""

from __future__ import annotations

import inspect

from agent import worker as old_worker
from agent.delta2 import worker


def _src() -> str:
    return inspect.getsource(worker.entrypoint)


def test_callguard_wie_im_alten_worker_vor_session_start():
    src = _src()
    assert "CallGuard(ctx, session, max_seconds=max_call_seconds(), idle_seconds=idle_no_human_seconds()," in src
    assert "agent_idle_seconds=idle_no_human_agent_seconds(), mark_ended=_mark_ended," in src
    assert src.index("guard.start()") < src.index("await session.start(")
    assert src.index("session = AgentSession(") < src.index("guard = CallGuard(")


def test_ende_nur_ueber_den_guard_nie_kein_mensch_beim_shutdown():
    """Karte XXXXXXXX: ein d2-Neustart mitten in einem Reconnect (gerade kein Mensch im Raum) hielt das für das
    Call-Ende und löschte das Board. Jetzt markiert nur mark_ended des Guards das Ende."""
    src = _src()
    shut = src[src.index("async def _shutdown"):src.index("ctx.add_shutdown_callback(_shutdown)")]
    assert 'ended = call_end["ended"]' in shut and "is_human" not in shut
    assert "_mark_ended = mark_ended_fn(board, call_end, _mark_room_ended)" in src


def test_session_schliesst_nicht_beim_reconnect_und_verknuepft_neu():
    """Wie der alte Worker (Vorfall 06.10.): close_on_disconnect=False, Rückkehr/neues Mikro -> relink_room_io."""
    assert old_worker.ROOM_OPTIONS_KW == {"close_on_disconnect": False, "delete_room_on_close": False}
    src = _src()
    assert "room_io.RoomOptions(text_input=False, **ROOM_OPTIONS_KW)" in src
    assert 'room.on("participant_connected", lambda p: relink_room_io(session, room, p))' in src
    assert 'room.on("track_published", lambda _pub, p: relink_room_io(session, room, p))' in src


async def test_mark_ended_verwirft_stand_und_markiert_den_raum(monkeypatch):
    """Echtes Ende: der gesicherte Stand ist weg, spätere Schreiber schreiben nicht mehr, der Raum ist beendet."""
    import asyncio

    from agent import callstate, kanban_live
    from agent.delta2 import board as board_mod

    from .test_delta2_board import ROOM, _board, _Room, _rpc, _settle

    monkeypatch.setattr(kanban_live, "enabled", lambda: False)
    b = _board(_Room())
    await _rpc(b, question="Deploy?")
    await _settle(b)
    assert callstate.load(ROOM, "decisions")
    call_end, marked = {"ended": False}, []
    mark = worker.mark_ended_fn(b, call_end, lambda r, why: (marked.append((r, why)), callstate.delete(r)))
    mark(ROOM, "idle_no_human")
    assert call_end["ended"] is True and marked == [(ROOM, "idle_no_human")]
    for sv in b.savers.values():
        sv.put({"counter": 99})
    await asyncio.sleep(0.05)
    assert callstate.parts(ROOM) == []
    assert isinstance(b, board_mod.Board)
