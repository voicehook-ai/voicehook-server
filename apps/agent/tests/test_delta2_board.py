"""Delta 2 Board (delta2/board.py): Befund Produktentscheidung 12.11. im Call keen-solid-onyx-EBT5 („Die Entscheidungen, die
ich anklicke, werden nicht abgeräumt.“). Klick -> Karte entschieden -> Ereignis an den Agenten; Gast-Klick auf eine
Konto-Frage abgelehnt; Karte übersteht einen Neustart des Workers. Positivkontrolle: auf 12e3d3be fehlt board.py,
und delta2/worker.py verwarf delta.decide (Absender kein Agent)."""

from __future__ import annotations

import asyncio
import inspect
import json
from types import SimpleNamespace

from agent import callstate, kanban_live
from agent.delta2 import board as board_mod
from agent.delta2 import worker as d2w

ROOM = "keen-solid-onyx-EBT5"
OP = "timo-1"
HUMAN = "oli"
GUEST = "gast-anna"


class _Room:
    def __init__(self, *, guest: bool = False) -> None:
        self.name = ROOM
        self.sent: list[tuple[str, dict, list[str]]] = []
        self.handlers: dict[str, list] = {}
        self.remote_participants = {
            HUMAN: SimpleNamespace(identity=HUMAN, name="Inhaber", kind=0, attributes={"vh.owner": "1", "vh.name": "Inhaber"}),
            OP: SimpleNamespace(identity=OP, name="Timo", kind=0,
                                attributes={"vh.role": "agent", "vh.name": "Timo", "vh.owner_agent": "1"}),
        }
        if guest:
            self.remote_participants[GUEST] = SimpleNamespace(identity=GUEST, name="Anna", kind=0,
                                                              attributes={"vh.name": "Anna"})
        self.local_participant = SimpleNamespace(identity="voice-ai-d2", publish_data=self._pub,
                                                 register_rpc_method=lambda *_a, **_k: None)

    def on(self, ev: str, fn) -> None:  # noqa: ANN001
        self.handlers.setdefault(ev, []).append(fn)

    async def _pub(self, payload: bytes, topic: str = "", reliable: bool = True,
                   destination_identities: list[str] | None = None) -> None:
        self.sent.append((topic, json.loads(payload), list(destination_identities or [])))


def _board(room: _Room, on_fix=None) -> board_mod.Board:  # noqa: ANN001
    return board_mod.Board(room, is_human=d2w.is_human, is_agent=d2w.is_agent, on_fix=on_fix)


async def _rpc(b: board_mod.Board, **req) -> dict:
    return json.loads(await b.hub.rpc(SimpleNamespace(caller_identity=OP, payload=json.dumps(req))))


def _click(room: _Room, who: str, did: str, verdict: str = "yes", option: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(topic="delta.decide", participant=room.remote_participants[who],
                           data=json.dumps({"id": did, "verdict": verdict, "option": option}).encode())


async def _settle(b: board_mod.Board) -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)
    for sv in b.savers.values():
        await sv.drain()


def test_click_from_human_decides_card_and_wakes_agent(monkeypatch):
    monkeypatch.setattr(kanban_live, "enabled", lambda: False)

    async def run() -> None:
        room = _Room()
        b = _board(room)
        q = await _rpc(b, question="Deploy jetzt?")
        assert b.on_packet(_click(room, HUMAN, q["id"])) is True     # gehört dem Board, nicht Delta
        await _settle(b)
        it = b.hub.board.items[q["id"]]
        assert (it.state, it.verdict) == ("decided", "yes")
        ev = [o for t, o, d in room.sent if t == "operator.decision" and d == [OP]]
        assert ev and ev[-1]["id"] == q["id"] and ev[-1]["verdict"] == "yes"
        assert not b.hub.board.open_items()                           # abgeräumt

    asyncio.run(run())


def test_guest_click_on_account_question_is_ignored_owner_click_counts(monkeypatch):
    class _KB:   # Konto-Kanban: nur der signierte Inhaber darf Konto-Fragen beantworten
        def __init__(self, room, hub, **_kw) -> None:  # noqa: ANN001
            self.room = room

        def owners(self) -> list[str]:
            return [HUMAN]

        def owner_ident(self, ident: str) -> bool:
            return ident == OP

        def account(self) -> str:
            return "acc_test"

        def goal_for(self, *_a, **_k):  # noqa: ANN002, ANN003
            return None

        on_decision = register = bind = on_join = on_leave = on_packet = close = lambda *a, **k: None  # noqa: E731

        async def drain(self) -> None:
            return None

    monkeypatch.setattr(kanban_live, "enabled", lambda: True)
    monkeypatch.setattr(kanban_live, "KanbanLive", _KB)

    async def run() -> None:
        room = _Room(guest=True)
        b = _board(room)
        assert b.hub.owner_humans() == [HUMAN]                        # Owner-Gate verdrahtet
        it = b.hub.create_kanban("Karte 12 löschen?", ["Ja", "Nein"], None)
        assert it is not None
        b.on_packet(_click(room, GUEST, it.id, "option", 0))
        await _settle(b)
        assert b.hub.board.items[it.id].state != "decided"           # Gast: abgelehnt
        b.on_packet(_click(room, HUMAN, it.id, "option", 0))
        await _settle(b)
        assert b.hub.board.items[it.id].state == "decided"

    asyncio.run(run())


def test_card_survives_worker_restart_and_click_after_restart_reaches_agent(monkeypatch):
    """Zweitreview #966 B6: der Stand muss durch shutdown() selbst auf die Platte (kein drain vorher)."""
    monkeypatch.setattr(kanban_live, "enabled", lambda: False)

    async def run() -> None:
        room = _Room()
        b = _board(room)
        for sv in b.savers.values():
            sv.delay = 60.0                                           # Schreiben wartet: nur der Flush hilft
        q = await _rpc(b, question="Farbe?", options=["rot", "blau"])
        await asyncio.sleep(0.01)
        await b.shutdown(ended=False)                                  # d2-Neustart, Mensch noch im Raum
        assert callstate.load(ROOM, "decisions")                      # durch shutdown geschrieben
        room2 = _Room()                                                # neuer Worker, selber Raum
        b2 = _board(room2)
        assert q["id"] in b2.hub.board.items
        b2.on_packet(_click(room2, HUMAN, q["id"], "option", 1))
        await _settle(b2)
        ev = [o for t, o, d in room2.sent if t == "operator.decision" and d == [OP]]
        assert ev and ev[-1]["id"] == q["id"] and ev[-1]["option"] == 1

    asyncio.run(run())


def test_call_end_deletes_saved_state(monkeypatch):
    """Zweitreview #966 B1: echtes Ende (kein Mensch mehr) -> Fragen/Antworten nicht bis zu 12 h auf Platte."""
    monkeypatch.setattr(kanban_live, "enabled", lambda: False)

    async def run() -> None:
        room = _Room()
        b = _board(room)
        await _rpc(b, question="Deploy?")
        await _settle(b)
        assert callstate.load(ROOM, "decisions")
        await b.shutdown(ended=True)
        assert callstate.parts(ROOM) == []
        for sv in b.savers.values():                                   # späte Schreiber schreiben nicht mehr
            sv.put({"counter": 99})
        await _settle(b)
        assert callstate.parts(ROOM) == []

    asyncio.run(run())


def test_ack_reaches_hub_and_human_join_gets_replay_disconnect_forgets(monkeypatch):
    monkeypatch.setattr(kanban_live, "enabled", lambda: False)
    seen: list = []

    async def run() -> None:
        room = _Room()
        b = _board(room)
        monkeypatch.setattr(b.hub, "on_ack", lambda snd, ids, op=None: seen.append(("ack", snd, ids, op)))
        monkeypatch.setattr(b.hub, "on_operator_left", lambda ident, sub=None, terminal=False:
                            seen.append(("left", ident, terminal)) or 0)
        ack = SimpleNamespace(topic="operator.decision_ack", participant=room.remote_participants[OP],
                              data=json.dumps({"sender": OP, "ids": ["d1"]}).encode())
        assert b.on_packet(ack) is True
        ack_h = SimpleNamespace(topic="operator.decision_ack", participant=room.remote_participants[HUMAN],
                                data=json.dumps({"sender": OP, "ids": ["d2"]}).encode())
        assert b.on_packet(ack_h) is True                              # Mensch darf nicht quittieren
        assert seen == [("ack", OP, ["d1"], OP)]
        await _rpc(b, question="Offen?")
        room.sent.clear()
        b.on_connected(room.remote_participants[HUMAN])                # neu geladener Browser
        await _settle(b)
        assert any(t == "delta.decisions" and d == [HUMAN] for t, _o, d in room.sent)
        b.on_disconnected(room.remote_participants[OP])
        assert ("left", OP, False) in seen

    asyncio.run(run())


def test_leave_packet_closes_agent_cards_and_clears_deltas_view(monkeypatch):
    """Zweitreview #966 B3: die Korrektur nach operator.leave erreicht auch Deltas Zustand (on_fix)."""
    monkeypatch.setattr(kanban_live, "enabled", lambda: False)
    fixes: list = []

    async def run() -> None:
        room = _Room()
        b = _board(room, on_fix=lambda snd, topic, obj: fixes.append((snd, topic)))
        await _rpc(b, question="Offen?")
        status = SimpleNamespace(topic="operator.status", participant=room.remote_participants[OP],
                                 data=json.dumps({"doing": "baut"}).encode())
        assert b.on_packet(status) is False                           # Board merkt, Delta liest weiter
        leave = SimpleNamespace(topic="operator.leave", participant=room.remote_participants[OP], data=b"{}")
        assert b.on_packet(leave) is True
        await _settle(b)
        assert not b.hub.board.open_items()
        assert (OP, "operator.status") in fixes

    asyncio.run(run())


def test_worker_hands_every_packet_to_board_before_agent_filter_and_registers_shutdown_early():
    src = inspect.getsource(d2w.entrypoint)
    on_data = src[src.index("def on_data"):]
    assert on_data.index("board.on_packet(pkt)") < on_data.index("sender not in st.agents")
    assert src.index("ctx.add_shutdown_callback(_shutdown)") < src.index("await session.start(")
    assert "board.shutdown(ended=ended)" in src


def test_owner_click_on_kanban_question_resolves_pending_and_pins_leitstern(monkeypatch):
    """Review #966 F1: ohne hub.on_kanban verpuffte der Owner-Klick auf eine Kanban-Rückfrage
    (Leitstern-Vorschlag, click_only): kein resolve_pending, kein Anpinnen."""
    from agent import kanban_delta

    calls: list = []

    class _Store:
        def resolve_pending(self, account, did, verdict, option, origin):  # noqa: ANN001
            calls.append(("resolve", account, did, verdict, option, isinstance(origin, dict)))
            return {"result": "resolved", "sentence": "Leitstern angepinnt."}

    class _KB:
        def __init__(self, room, hub, **_kw) -> None:  # noqa: ANN001
            pass

        def owners(self) -> list[str]:
            return [HUMAN]

        def owner_ident(self, ident: str) -> bool:
            return ident == OP

        def account(self) -> str:
            return "acc_test"

        def goal_for(self, *_a, **_k):  # noqa: ANN002, ANN003
            return None

        on_decision = register = bind = on_join = on_leave = on_packet = close = lambda *a, **k: None  # noqa: E731

        async def leitsterne(self) -> None:
            calls.append(("leitsterne",))

        async def push_goals(self, acc: str) -> None:
            calls.append(("push_goals", acc))

        async def drain(self) -> None:
            return None

    monkeypatch.setattr(kanban_live, "enabled", lambda: True)
    monkeypatch.setattr(kanban_live, "KanbanLive", _KB)
    monkeypatch.setattr(kanban_delta, "enabled", lambda: True)
    monkeypatch.setattr(kanban_delta, "load_store", lambda: _Store())

    async def run() -> None:
        room = _Room()
        b = _board(room)
        it = b.hub.create_kanban("Leitstern „Urlaub vorbereiten“ anpinnen?", [], None, click_only=True)
        assert it is not None
        b.on_packet(_click(room, HUMAN, it.id, "yes"))
        await _settle(b)
        assert ("resolve", "acc_test", it.id, "yes", None, True) in calls
        assert ("leitsterne",) in calls and ("push_goals", "acc_test") in calls

    asyncio.run(run())


def test_delta_rule_from_own_agent_lands_in_lageblock_guest_refused(monkeypatch):
    """Befund Team 12.11.: delta-rule an Delta 2 lieferte RpcError (vh.delta_notes nicht registriert)."""
    from agent.delta2 import prompt
    from agent.delta2.state import CallState

    monkeypatch.setattr(kanban_live, "enabled", lambda: False)

    async def run() -> None:
        room = _Room(guest=True)
        room.remote_participants["gast-bot"] = SimpleNamespace(identity="gast-bot", name="Fremd", kind=0,
                                                               attributes={"vh.role": "agent", "vh.name": "Fremd"})
        b = _board(room)
        req = {"kind": "rule", "op": "add", "text": "Sag nie, etwas sei erledigt, solange der Agent es nicht meldet."}
        own = json.loads(await b.notes.rpc(SimpleNamespace(caller_identity=OP, payload=json.dumps(req))))
        assert own["ok"] is True
        guest = json.loads(await b.notes.rpc(SimpleNamespace(caller_identity="gast-bot", payload=json.dumps(req))))
        assert guest["ok"] is False and guest["status"] == 403
        st = CallState()
        st.notes = b.notes.store
        assert "Sag nie, etwas sei erledigt" in prompt.situation(st)

    asyncio.run(run())


def test_voice_decision_through_real_hub_with_owner_in_room(monkeypatch):
    """Sprach-Entscheidung mit echtem Hub und voiceauth: Owner allein im Raum, „Ja zu Nummer 1“ entscheidet."""
    monkeypatch.setattr(kanban_live, "enabled", lambda: False)

    async def run() -> None:
        room = _Room()
        b = _board(room)
        q = await _rpc(b, question="Deploy jetzt?")
        assert "zuordnen" in b.hub.voice("Ja zu Nummer 1")           # ohne Sprecher: abgelehnt, fester Satz
        assert b.hub.board.items[q["id"]].state == "open"
        sentence = b.hub.voice("Ja zu Nummer 1", HUMAN)                # Owner allein im Raum
        assert sentence
        await _settle(b)
        assert b.hub.board.items[q["id"]].state == "decided"
        assert any(t == "operator.decision" and d == [OP] for t, _o, d in room.sent)

    asyncio.run(run())


def test_guest_voice_decision_never_counts(monkeypatch):
    """Review 2c (Gegenprobe): ein Gast sagt „Ja zu Nummer 2“ (Ilka: „Ja für zwei“), das zählt nie. Der signierte
    Owner zählt auch mit Gast im Raum (voiceauth Regel 1: Sprecher ist die transkribierte Spur, Owner per vh.owner)."""
    monkeypatch.setattr(kanban_live, "enabled", lambda: False)

    async def run() -> None:
        room = _Room(guest=True)
        b = _board(room)
        await _rpc(b, question="Erste?")
        q2 = await _rpc(b, question="Deploy jetzt?")
        s_guest = b.hub.voice("Ja zu Nummer 2", GUEST)
        await _settle(b)
        assert s_guest and "Inhaber" in s_guest                         # fester Ablehnungssatz
        assert b.hub.board.items[q2["id"]].state == "open"
        assert not any(t == "operator.decision" for t, _o, _d in room.sent)
        assert b.hub.voice("Ja zu Nummer 2", HUMAN)
        await _settle(b)
        assert b.hub.board.items[q2["id"]].state == "decided"

    asyncio.run(run())


def test_sole_guest_never_decides_by_voice(monkeypatch):
    """Zweitreview 2c B1: Owner kurz weg (Neuladen, Netz), ein Gast allein im Raum sagt „Ja zu Nummer 1“. Die Ausnahme
    „einziger Mensch gilt als Owner“ aus voiceauth gilt in Delta 2 nicht: nur vh.owner=1 zählt."""
    monkeypatch.setattr(kanban_live, "enabled", lambda: False)

    async def run() -> None:
        room = _Room(guest=True)
        b = _board(room)
        q = await _rpc(b, question="Deploy jetzt?")
        del room.remote_participants[HUMAN]
        s = b.hub.voice("Ja zu Nummer 1", GUEST)
        await _settle(b)
        assert s and "Inhaber" in s
        assert b.hub.board.items[q["id"]].state == "open"
        assert not any(t == "operator.decision" for t, _o, _d in room.sent)

    asyncio.run(run())


def test_bare_undo_only_in_next_turn(monkeypatch):
    """Zweitreview 2c B2: VoiceTurn meldet jeden Turn (note_heard). „Stimmt nicht“ direkt danach nimmt zurück, nach zwei
    normalen Turns nicht mehr (dann antwortet das Modell)."""
    from agent.delta2.board import VoiceTurn

    monkeypatch.setattr(kanban_live, "enabled", lambda: False)

    async def run() -> None:
        room = _Room()
        b = _board(room)
        vt = VoiceTurn(b.hub)
        q = await _rpc(b, question="Deploy jetzt?")
        vt.heard(HUMAN)
        assert vt.decide("Ja zu Nummer 1")
        await _settle(b)
        assert b.hub.board.items[q["id"]].state == "decided"
        for t in ("Wie spät ist es?", "Was macht Timo?"):
            vt.heard(HUMAN)
            assert vt.decide(t) is None
        vt.heard(HUMAN)
        assert vt.decide("Stimmt nicht.") is None
        assert b.hub.board.items[q["id"]].state == "decided"

        q2 = await _rpc(b, question="Zweite?")
        vt.heard(HUMAN)
        assert vt.decide("Ja zu Nummer 2")
        await _settle(b)
        vt.heard(HUMAN)
        assert vt.decide("Stimmt nicht.")                              # direkt danach: zurückgenommen
        assert b.hub.board.items[q2["id"]].state == "open"

    asyncio.run(run())


def test_mixed_speakers_in_one_turn_never_decide(monkeypatch):
    """Zweitreview 2c B3: Segmente eines Turns von Gast und Owner (Eingang umgeschaltet) -> kein Sprecher, abgelehnt."""
    from agent.delta2.board import VoiceTurn

    monkeypatch.setattr(kanban_live, "enabled", lambda: False)

    async def run() -> None:
        room = _Room(guest=True)
        b = _board(room)
        vt = VoiceTurn(b.hub)
        q = await _rpc(b, question="Deploy jetzt?")
        vt.heard(GUEST)
        vt.heard(HUMAN)
        s = vt.decide("Ja zu Nummer 1")
        await _settle(b)
        assert s and "zuordnen" in s
        assert b.hub.board.items[q["id"]].state == "open"

    asyncio.run(run())


def test_recognition_error_gives_normal_turn_apply_error_raises():
    """Review #981 P1: wirft das Erkennen, normaler Modell-Turn (None), sonst wäre Delta für den Call stumm;
    wirft das Anwenden, steigt der Fehler auf (agent.py sagt den festen Satz)."""
    from unittest.mock import MagicMock

    import pytest as _pt

    from agent.delta2.board import VoiceTurn

    hub = MagicMock()
    hub._undo_cmd.return_value = None
    hub.voice_cmd.side_effect = RuntimeError("parser")
    vt = VoiceTurn(hub)
    vt.heard(HUMAN)
    assert vt.decide("Was macht Timo?") is None
    hub.voice.assert_not_called()

    hub.voice_cmd.side_effect = None
    hub.voice_cmd.return_value = None
    assert vt.decide("Was macht Timo?") is None                       # kein Befehl: Hub.voice nie aufgerufen
    hub.voice.assert_not_called()

    hub.voice_cmd.return_value = object()
    hub.voice.side_effect = RuntimeError("apply")
    vt.heard(HUMAN)
    with _pt.raises(RuntimeError):
        vt.decide("Ja zu Nummer 1")


def test_phone_leg_without_owner_attr_cannot_decide_by_voice(monkeypatch):
    """Review #981 (b), sichtbar statt still: das call_me-Telefonbein (billing/sip_dialer, Identität „phone“)
    trägt nur vh.call_reason/-message/-from, kein vh.owner. Am Telefon entscheidet der Owner in Delta 2 daher nicht
    per Stimme, auch allein im Raum; er hört den festen Ablehnungssatz und kann klicken."""
    from agent.billing import sip_dialer

    monkeypatch.setattr(kanban_live, "enabled", lambda: False)

    async def run() -> None:
        room = _Room()
        b = _board(room)
        q = await _rpc(b, question="Deploy jetzt?")
        del room.remote_participants[HUMAN]
        room.remote_participants[sip_dialer.IDENTITY] = SimpleNamespace(
            identity=sip_dialer.IDENTITY, name="Inhaber", kind=3, attributes={"vh.call_reason": "call_me"})
        s = b.hub.voice("Ja zu Nummer 1", sip_dialer.IDENTITY)
        await _settle(b)
        assert s and "Inhaber" in s
        assert b.hub.board.items[q["id"]].state == "open"

    asyncio.run(run())


def test_note_heard_error_gives_normal_turn_and_reset_drops_rest():
    """Review #981: wirft note_heard, normaler Turn; reset() (Delta spricht) verwirft Sprecher-Reste eines
    verworfenen Turns, der nächste Turn ohne neues Segment hat keinen Sprecher."""
    from unittest.mock import MagicMock

    from agent.delta2.board import VoiceTurn

    hub = MagicMock()
    hub.note_heard.side_effect = RuntimeError("x")
    vt = VoiceTurn(hub)
    vt.heard(HUMAN)
    assert vt.decide("Ja zu Nummer 1") is None
    hub.voice.assert_not_called()

    hub.note_heard.side_effect = None
    hub._undo_cmd.return_value = None
    hub.voice_cmd.return_value = object()
    vt.heard(GUEST)                       # Segment eines verworfenen Turns
    vt.reset()                            # Delta beginnt zu sprechen
    vt.decide("Ja zu Nummer 1")
    assert hub.voice.call_args[0][1] is None


def test_delta2_has_no_text_input():
    """Review #981: lk.chat liefe an der Sprach-Entscheidung vorbei, Delta 2 startet ohne Text-Eingang."""
    import inspect

    from agent.delta2 import worker

    assert "RoomOptions(text_input=False, **ROOM_OPTIONS_KW)" in inspect.getsource(worker.entrypoint)
