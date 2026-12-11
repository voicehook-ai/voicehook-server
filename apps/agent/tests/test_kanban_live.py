"""Konto-Kanban K2: Worker-Spiegel (kanban_live.py) mit Fake-Raum wie test_decisions.

Pflicht (Inhaber, Karte 39; kanban-schnittstellen.md 10d): nur eigene Agenten des Konto-Inhabers.
Ein fremder Agent (Gast-Einladung im selben Raum, ohne signiertes vh.owner_agent) wird bei
list/pick/update/done/release, beim Spiegel seines Boards, bei Helfer-Boards und bei
operator.task/helper_task abgelehnt; Positivkontrolle: der eigene Agent darf alles davon."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent import decisions as dm
from agent import kanban_account as ka
from agent import kanban_live as kl
from agent import kanban_store as ks
from agent import server

ACC = "acc-kanban"
OWNER = ks.Actor("owner", "inhaber", "Inhaber", "click")


class FakeLP:
    def __init__(self) -> None:
        self.identity = "voice-ai"
        self.sent: list[tuple[str, dict, list[str]]] = []
        self.rpc: dict = {}

    async def publish_data(self, payload: bytes, topic: str = "", reliable: bool = True,
                           destination_identities: list[str] | None = None) -> None:
        self.sent.append((topic, json.loads(payload.decode()), list(destination_identities or [])))

    def register_rpc_method(self, name: str, fn) -> None:  # noqa: ANN001
        self.rpc[name] = fn

    def topic(self, t: str) -> list[tuple[dict, list[str]]]:
        return [(o, d) for tp, o, d in self.sent if tp == t]


def _human(ident: str, *, owner: bool = False) -> SimpleNamespace:
    attrs = {"vh.owner": "1", ka.ATTR_OWNER_ACCT: ka.tag(ACC)} if owner else {}   # signiert vom Server
    return SimpleNamespace(identity=ident, name=ident.title(), attributes=attrs)


def _agent(ident: str, label: str, *, own: bool) -> SimpleNamespace:
    attrs = {"vh.role": "agent", "vh.name": label}
    if own:
        attrs.update(ka.owner_attrs(ACC))   # setzt nur der Server beim Token (issue_token_get)
    return SimpleNamespace(identity=ident, name=label, attributes=attrs, kind=0)


INHABER = _human("inhaber", owner=True)
GAST = _human("gast")
MINE = _agent("claude-mine", "dev-2", own=True)
FREMD = _agent("claude-gast", "gast-agent", own=False)
FREMD_GLEICH = _agent("claude-gast2", "dev-2", own=False)   # fremder Agent mit gleichem Chip-Label


def _setup(*peers, account: str | None = ACC):
    lp = FakeLP()
    room = SimpleNamespace(name="lucid-test-room", local_participant=lp,
                           remote_participants={p.identity: p for p in peers})
    is_op = lambda p: (p.attributes or {}).get("vh.role") == "agent"   # noqa: E731
    hub = dm.Hub(room, is_human=lambda p: not is_op(p), is_operator=is_op,
                 human_label=lambda p: p.name, agent_label=dm.chip_label)
    acc = {"v": account}
    live = kl.KanbanLive(room, hub, account=lambda: acc["v"], is_human=lambda p: not is_op(p),
                         is_operator=is_op, agent_label=dm.chip_label)
    hub.on_kanban_mirror = live.on_decision
    hub.owner_humans = live.owners          # wie worker.py
    hub.is_owner_agent = live.owner_ident
    hub.account_for = live.account          # wie worker.py
    hub.register()
    live.register()
    return live, hub, lp, room, acc


async def _settle(live: kl.KanbanLive) -> None:
    for _ in range(6):
        await asyncio.sleep(0)
        await live.drain()
    await asyncio.sleep(0.01)
    await live.drain()


async def _rpc(lp: FakeLP, caller: str, req: dict) -> dict:
    fn = lp.rpc[kl.RPC_TASKS]
    return json.loads(await fn(SimpleNamespace(caller_identity=caller, payload=json.dumps(req))))


def _status(p, obj: dict) -> tuple[str, object, bytes]:
    return "operator.status", p, json.dumps(obj).encode()


@pytest.fixture(autouse=True)
def _clean():
    yield
    ks.unsubscribe_all()


# --- RPC vh.tasks ---------------------------------------------------------------------------

def test_rpc_eigener_agent_darf_alles_fremder_bekommt_403_bei_jedem_op():
    async def go():
        live, _hub, lp, _room, _acc = _setup(INHABER, GAST, MINE, FREMD)
        card = ks.create_card(ACC, "voicehook CLI: dev-2 baut task pick und task done.", actor=OWNER,
                              assignee={"key": "dev-2", "label": "dev-2", "kind": "agent"})
        nr = card["nr"]
        # fremder Agent: jeder op abgelehnt, nichts geändert (auch mit selbst behauptetem Flag)
        for req in ({"op": "list"}, {"op": "list", "scope": "all"}, {"op": "pick", "nr": nr},
                    {"op": "update", "nr": nr, "note": "x"}, {"op": "done", "nr": nr, "proof": "pr:1"},
                    {"op": "release", "nr": nr}, {"op": "pick", "nr": nr, "owner_agent": True}):
            out = await _rpc(lp, FREMD.identity, req)
            assert out == {"ok": False, "code": 403, "error": "not_owner_agent",
                           "detail": "only the account owner's agents"}, req
        assert ks.get_card(ACC, nr)["state"] == "beauftragt"
        assert ks.get_card(ACC, nr)["picked"] is None
        # Positivkontrolle: eigener Agent list -> pick -> update -> release -> pick -> done
        out = await _rpc(lp, MINE.identity, {"op": "list"})
        assert out["ok"] and [c["nr"] for c in out["cards"]] == [nr]
        assert {s["key"] for s in out["states"]} >= {"beauftragt", "in_arbeit", "wartet", "beendet"}
        out = await _rpc(lp, MINE.identity, {"op": "pick", "nr": nr, "eta": "15:30"})
        assert out["ok"] and out["card"]["state"] == "in_arbeit" and out["card"]["eta"] == "15:30"
        out = await _rpc(lp, MINE.identity, {"op": "update", "nr": nr, "note": "Tests laufen."})
        assert out["ok"] and out["card"]["last"]["text"] == "Tests laufen."
        out = await _rpc(lp, MINE.identity, {"op": "release", "nr": nr})
        assert out["ok"] and out["card"]["state"] == "beauftragt"
        await _rpc(lp, MINE.identity, {"op": "pick", "nr": nr})
        out = await _rpc(lp, MINE.identity, {"op": "done", "nr": nr})
        assert out == {"ok": False, "code": 400, "error": "bad_request", "detail": "proof required"}
        out = await _rpc(lp, MINE.identity, {"op": "done", "nr": nr, "proof": "pr:612"})
        assert out["ok"] and out["card"]["state"] == "beendet"
        await _settle(live)
    asyncio.run(go())


def test_rpc_fremder_agent_mit_gleichem_label_bleibt_fremd():
    async def go():
        _live, _hub, lp, _room, _acc = _setup(INHABER, MINE, FREMD_GLEICH)
        nr = ks.create_card(ACC, "Abstand im Handymenü angleichen.", actor=OWNER,
                            assignee={"key": "dev-2", "label": "dev-2", "kind": "agent"})["nr"]
        out = await _rpc(lp, FREMD_GLEICH.identity, {"op": "pick", "nr": nr})
        assert out["error"] == "not_owner_agent"
        assert (await _rpc(lp, MINE.identity, {"op": "pick", "nr": nr}))["ok"] is True
    asyncio.run(go())


def test_rpc_ohne_konto_404_und_unbekannter_op_400():
    async def go():
        _live, _hub, lp, _room, _acc = _setup(INHABER, MINE, account=None)
        assert (await _rpc(lp, MINE.identity, {"op": "list"}))["error"] == "no_account"
        assert (await _rpc(lp, MINE.identity, {"op": "steal"}))["error"] == "bad_request"
    asyncio.run(go())


# --- Spiegel operator.status ----------------------------------------------------------------

def test_spiegel_nur_eigene_boards():
    async def go():
        live, _hub, _lp, _room, _acc = _setup(INHABER, MINE, FREMD)
        live.bind()
        live.on_packet(*_status(FREMD, {"open": ["Gast-Agent baut die Preisseite neu."]}))
        await _settle(live)
        assert ks.list_cards(ACC, OWNER, "all") == []          # fremd: keine Karte
        live.on_packet(*_status(MINE, {"open": ["Preisseite: mobile Abstände prüfen."]}))
        await _settle(live)
        cards = ks.list_cards(ACC, OWNER, "all")
        assert [c["title"] for c in cards] == ["Preisseite: mobile Abstände prüfen."]
        assert cards[0]["assignee"]["key"] == "dev-2"
        nr = cards[0]["nr"]
        # fremde done-Meldung mit Kartennummer bewegt die eigene Karte nicht
        live.on_packet(*_status(FREMD, {"done": [{"text": f"Karte {nr} erledigt.", "proof": "pr:9", "card": nr}]}))
        await _settle(live)
        assert ks.get_card(ACC, nr)["state"] == "beauftragt"
        # Positivkontrolle: eigene done-Meldung mit card + proof beendet sie
        live.on_packet(*_status(MINE, {"done": [{"text": "Abstände angeglichen.", "proof": "pr:612", "card": nr}]}))
        await _settle(live)
        c = ks.get_card(ACC, nr)
        assert c["state"] == "beendet" and c["proof"]["kind"] == "pr"
        live.close()
    asyncio.run(go())


def test_helfer_board_erbt_merkmal_des_haupt_agenten():
    async def go():
        live, _hub, _lp, _room, _acc = _setup(INHABER, MINE, FREMD)
        live.bind()
        live.on_packet(*_status(FREMD, {"sub": "gast: helfer", "open": ["Fremder Helfer plant etwas."]}))
        await _settle(live)
        assert ks.list_cards(ACC, OWNER, "all") == []
        live.on_packet(*_status(MINE, {"sub": "werkbank: preisseite", "open": ["Preisseite: Kacheln prüfen."]}))
        await _settle(live)
        cards = ks.list_cards(ACC, OWNER, "all")
        assert len(cards) == 1 and cards[0]["assignee"]["kind"] == "helper"
        live.close()
    asyncio.run(go())


def test_fremde_lebenszeichen_zaehlen_nicht():
    async def go():
        live, _hub, _lp, _room, _acc = _setup(INHABER, MINE, FREMD)
        live.on_packet("operator.alive", FREMD, json.dumps({"alive": True}).encode())
        live.on_join(FREMD)
        await _settle(live)
        assert ks.known_agents(ACC) == []
        live.on_packet("operator.alive", MINE, json.dumps({"alive": True}).encode())
        await _settle(live)
        assert [a["key"] for a in ks.known_agents(ACC)] == ["dev-2"]
    asyncio.run(go())


# --- Entscheidungen -------------------------------------------------------------------------

def test_entscheidung_fremder_agent_wird_nicht_gespiegelt():
    async def go():
        live, hub, _lp, _room, _acc = _setup(INHABER, MINE, FREMD)
        live.bind()
        await _settle(live)
        rpc = hub.room.local_participant.rpc[dm.RPC_METHOD]
        f = json.loads(await rpc(SimpleNamespace(caller_identity=FREMD.identity,
                                                 payload=json.dumps({"question": "Fremde Frage?"}))))
        m = json.loads(await rpc(SimpleNamespace(caller_identity=MINE.identity,
                                                 payload=json.dumps({"question": "Eigene Frage?"}))))
        await _settle(live)
        assert ks.get_decision(ACC, f["id"]) is None
        assert ks.get_decision(ACC, m["id"])["state"] == "open"
        # Antwort auf die fremde Frage legt keine Karte "aus_entscheidung" an
        it, kind = hub.board.decide(f["id"], "yes", None, "inhaber", "Inhaber", "click", None)
        await hub._after_decide(it, kind, "click", "inhaber")
        await _settle(live)
        assert ks.get_decision(ACC, f["id"]) is None
        assert ks.list_cards(ACC, OWNER, "all") == []
        # Positivkontrolle: Antwort auf die eigene Frage kommt ins Konto
        it, kind = hub.board.decide(m["id"], "yes", None, "inhaber", "Inhaber", "click", None)
        await hub._after_decide(it, kind, "click", "inhaber")
        await _settle(live)
        assert ks.get_decision(ACC, m["id"])["state"] == "decided"
        live.close()
    asyncio.run(go())


# --- operator.task / helper_task ------------------------------------------------------------

def test_operator_task_nur_an_eigenen_agenten():
    async def go():
        live, _hub, lp, _room, _acc = _setup(INHABER, MINE, FREMD_GLEICH)
        live.bind()
        await _settle(live)
        nr = ks.create_card(ACC, "Rückruf-Nummer festlegen.", actor=OWNER)["nr"]
        ks.transition(ACC, nr, {"type": "assign", "assignee": {"key": "dev-2", "label": "dev-2",
                                                              "kind": "agent"}}, OWNER)
        await _settle(live)
        sent = lp.topic(kl.TOPIC_TASK)
        assert sent, "eigener Agent bekommt das Ereignis (Positivkontrolle)"
        for msg, dest in sent:
            assert dest == [MINE.identity]
            assert msg["type"] == "task" and msg["nr"] == nr
        assert all(FREMD_GLEICH.identity not in d for _t, _m, d in lp.sent)
        # delta.kanban nur an den Owner-Menschen
        assert all(d == ["inhaber"] for _m, d in lp.topic(kl.TOPIC_KANBAN))
        live.close()
    asyncio.run(go())


def test_helper_task_nur_ueber_eigenen_haupt_agenten():
    async def go():
        live, _hub, lp, _room, _acc = _setup(INHABER, MINE, FREMD)
        live.bind()
        live.on_packet(*_status(MINE, {"sub": "werkbank: preisseite", "open": ["Preisseite: Kacheln prüfen."]}))
        live.on_packet(*_status(FREMD, {"sub": "gast: helfer", "open": ["Gast plant die Startseite."]}))
        await _settle(live)
        cards = ks.list_cards(ACC, OWNER, "all")
        assert len(cards) == 1
        nr = cards[0]["nr"]
        ks.transition(ACC, nr, {"type": "move", "state": "beendet"}, OWNER)
        await _settle(live)
        got = [(m, d) for m, d in lp.topic(kl.TOPIC_TASK) if m.get("type") == "helper_task"]
        assert got and all(d == [MINE.identity] for _m, d in got)
        assert got[-1][0]["sender"] == "werkbank: preisseite"
        assert all(FREMD.identity not in d for _t, _m, d in lp.sent)
        live.close()
    asyncio.run(go())


# --- Invariante, Bindung, Browser -----------------------------------------------------------

def test_invariante_wartet_stellt_fehlende_frage_ueber_create_kanban():
    async def go():
        live, hub, _lp, _room, _acc = _setup(INHABER, MINE)
        nr = ks.create_card(ACC, "Testnummer für den Rückruf festlegen.", actor=OWNER,
                            assignee={"key": "dev-2", "label": "dev-2", "kind": "agent"})["nr"]
        ks.on_decision(ACC, "alter-call", {"id": "dalt0001", "number": 7, "question": "Handy oder Festnetz?",
                                           "options": ["Handy", "Festnetz"], "agent": "dev-2", "card": nr},
                       "created", who_key="dev-2", owner_agent=True)
        ks.transition(ACC, nr, {"type": "link_decision", "decision_id": "dalt0001", "number": 7},
                      ks.Actor("system"))
        assert ks.get_card(ACC, nr)["state"] == "wartet"
        assert not hub.board.items
        assert await live.ensure_wartet() == 1
        (it,) = hub.board.items.values()
        assert it.op == dm.KANBAN_OP and it.question == "Handy oder Festnetz?" and it.options == ["Handy", "Festnetz"]
        refs = {r["id"]: r["state"] for r in ks.get_card(ACC, nr)["decisions"]}
        assert refs[it.id] == "open" and refs["dalt0001"] == "void"
        assert await live.ensure_wartet() == 0          # liegt jetzt auf dem Board: nichts doppelt
    asyncio.run(go())


def test_spaete_bindung_zieht_eigene_boards_nach_und_replay_nur_owner():
    async def go():
        live, _hub, lp, _room, acc = _setup(INHABER, GAST, MINE, FREMD, account=None)
        live.on_packet(*_status(MINE, {"open": ["Startseite: Hero-Text kürzen."]}))
        live.on_packet(*_status(FREMD, {"open": ["Gast: eigene Idee."]}))
        await _settle(live)
        assert not live.bind()                           # noch kein Konto
        acc["v"] = ACC
        assert live.bind() and not live.bind()           # idempotent
        await _settle(live)
        assert [c["title"] for c in ks.list_cards(ACC, OWNER, "all")] == ["Startseite: Hero-Text kürzen."]
        resets = [(m, d) for m, d in lp.topic(kl.TOPIC_KANBAN) if m["op"] == "reset"]
        assert resets and all(d == ["inhaber"] for _m, d in resets)
        live.close()
    asyncio.run(go())


def test_void_item_schliesst_offene_frage():
    hub = _setup(INHABER, MINE)[1]
    it = hub.board.create_kanban("Neu oder zu Karte 12?", ["Neu", "Zu Karte 12"], None)

    async def go():
        assert hub.void_item(it.id) is it
        assert it.state == "decided" and it.verdict == dm.VOID
        assert hub.void_item(it.id) is None
    asyncio.run(go())


# --- Server setzt das Merkmal ---------------------------------------------------------------

def test_server_setzt_owner_agent_nur_auf_anweisung():
    _n, attrs = server.operator_attrs(name="dev-2")
    assert kl.ATTR_OWNER_AGENT not in attrs     # operator_attrs kennt das Merkmal nicht mehr (eine Stelle: issue_token_get)
    assert ka.owner_attrs(ACC) == {kl.ATTR_OWNER_AGENT: "1", ka.ATTR_OWNER_ACCT: ka.tag(ACC)}
    assert server._is_room_owner("raum", None) is False   # ohne Request nie eigener Agent


# --- Sicherheit: nur Menschen/Agenten GENAU dieses Kontos, nie Rundsendung -----------------------

def test_owners_ohne_signiertes_owner_attribut_leer_auch_wenn_einziger_mensch():
    live = _setup(GAST, MINE)[0]
    assert live.owners() == []                       # kein Rückfall "einziger Mensch" (voiceauth)
    assert _setup(INHABER, GAST, MINE)[0].owners() == ["inhaber"]   # Positivkontrolle


def test_owner_mit_fremdem_konto_tag_bekommt_nichts():
    async def go():
        a_human = _human("a-mensch", owner=True)
        live, _hub, lp, _room, acc = _setup(a_human, MINE)
        nr = ks.create_card("acc-B", "Karte von B.", actor=OWNER,
                            assignee={"key": "dev-2", "label": "dev-2", "kind": "agent"})["nr"]
        acc["v"] = "acc-B"   # Gast B bindet den Wallet: Abrechnungskonto des Raums wechselt
        assert live.owners() == []
        assert live.owner_agent(MINE) is False
        out = await _rpc(lp, MINE.identity, {"op": "pick", "nr": nr})
        assert out["code"] == 403 and out["error"] == "not_owner_agent"
        live.bind()
        await _settle(live)
        assert lp.topic(kl.TOPIC_KANBAN) == []
        assert ks.get_card("acc-B", nr)["picked"] is None
        # Positivkontrolle: Tag von B -> B's Mensch und Agent
        b_h = SimpleNamespace(identity="b-mensch", name="B", attributes={"vh.owner": "1", ka.ATTR_OWNER_ACCT: ka.tag("acc-B")})
        b_a = SimpleNamespace(identity="b-agent", name="b", kind=0,
                              attributes={"vh.role": "agent", "vh.name": "dev-2", **ka.owner_attrs("acc-B")})
        room = live.room
        room.remote_participants.update({"b-mensch": b_h, "b-agent": b_a})
        assert live.owners() == ["b-mensch"] and live.owner_agent(b_a) is True
    asyncio.run(go())


def test_account_for_room_ist_ersteller_nicht_zahler(monkeypatch):
    """Produktentscheidung 26.10.: Kanban-Konto = Ersteller, auch wenn ein Gast mit eigenem Wallet zahlt
    (Ende-zu-Ende: test_kanban_owner_creator.py)."""
    from agent.billing import db
    monkeypatch.setattr(db, "room_creator", lambda r: "acc-creator")
    monkeypatch.setattr(db, "room_wallet", lambda r, now=None: ("acc-gast", "m"))   # Gast B zahlt
    assert ka.account_for_room("r") == "acc-creator"
    monkeypatch.setattr(server.billing_routes, "logged_in_account", lambda req: "acc-creator")
    assert server._is_room_owner("r", object()) is True
    monkeypatch.setattr(server.billing_routes, "logged_in_account", lambda req: "acc-gast")
    assert server._is_room_owner("r", object()) is False      # Zahler ist nie Inhaber
    monkeypatch.setattr(db, "room_creator", lambda r: None)   # anonym erstellt
    assert ka.account_for_room("r") is None and server._is_room_owner("r", object()) is False


def test_helper_key_eine_form():
    assert dm.source_key("op-1", "Sub A") == dm.source_key(None, "Sub A")   # Helfer = Session, nicht Relay


def test_hub_uebergibt_kanban_ask_und_origin_an_den_store(monkeypatch):
    live, hub = _setup(INHABER, MINE)[:2]
    seen = []
    monkeypatch.setattr(live.store, "on_decision", lambda *a, **k: seen.append(k) or [])
    d = {"id": "dX", "op": "kanban", "kanban": True, "number": 1}   # Item.kanban (#664), nur Board.create_kanban
    live._decision_sync("acc", d, "decided", origin={"answered_by": "owner", "answered_via": "click"})
    assert seen[-1]["kanban_ask"] is True and seen[-1]["origin"]["answered_by"] == "owner"
    live._decision_sync("acc", {"id": "dZ", "op": "kanban", "number": 3}, "decided")   # op allein zählt nie
    assert seen[-1]["kanban_ask"] is False
    live._decision_sync("acc", {"id": "dY", "op": "agent-1", "number": 2}, "created")
    assert seen[-1]["kanban_ask"] is False and seen[-1]["origin"] is None


# --- Kanban-Fragen: nur Konto-Inhaber und eigene Agenten (dev-3, Karte 39) -------------------
def _vote(who, did: str, **kw):
    return SimpleNamespace(participant=who, data=json.dumps({"id": did, "verdict": "option", "option": 0, **kw}).encode())


def _sent_ids(lp: FakeLP) -> set[str]:
    return {d for t, _o, ds in lp.sent if t == dm.TOPIC_STATE for d in ds}


def test_kanban_frage_geht_nur_an_owner_nicht_an_gaeste():
    async def go():
        live, hub, lp, _r, _a = _setup(INHABER, GAST, MINE, FREMD)
        it = hub.create_kanban("Neu oder zu Karte 12?", ["Neu", "Zu Karte 12"], None)
        await _settle(live)
        assert it.audience == "owner"
        assert _sent_ids(lp) == {"inhaber"}                      # Broadcast: nie Gast
        lp.sent.clear()
        await hub.replay_to("gast")
        await hub.replay_to("inhaber")
        await hub.republish()
        sent = [(o, d) for t, o, d in lp.sent if t == dm.TOPIC_STATE]
        assert all(d == ["inhaber"] for o, d in sent if o.get("item"))
        assert not any(o.get("item") for o, d in sent if "gast" in d)
        for caller, expect in (("claude-mine", True), ("claude-gast", False)):   # Liste: nur eigener Agent
            out = json.loads(await hub.list_rpc(SimpleNamespace(caller_identity=caller, payload="{}")))
            assert (it.id in {r["id"] for r in out["open"]}) is expect
    asyncio.run(go())


def test_gast_klick_loest_kanban_karte_nicht_auf_owner_schon():
    async def go():
        live, hub, _lp, _r, _a = _setup(INHABER, GAST, MINE)
        got = []
        hub.on_kanban = lambda i, origin: got.append((i.id, origin))
        it = hub.create_kanban("Neu oder zu Karte 12?", ["Neu", "Zu Karte 12"], None)
        await hub.on_vote(_vote(GAST, it.id))
        assert it.state == "open" and not got
        await hub.on_vote(_vote(INHABER, it.id))
        assert it.state == "decided" and [(i, o["answered_by"], o["answered_via"]) for i, o in got] == [
            (it.id, "owner", "click")]
    asyncio.run(go())


def test_gast_stimme_und_tool_setzen_kanban_karte_nicht():
    async def go():
        live, hub, _lp, _r, _a = _setup(INHABER, GAST, MINE)
        hub.voice_auth = lambda spk: (True, "ok")   # auch eine (zu) großzügige Stimmprüfung lässt Gäste nicht durch
        it = hub.create_kanban("Neu oder zu Karte 12?", ["Neu", "Zu Karte 12"], None)
        said = f"Karte {it.number}, Option A"      # Bezug: Nummer selbst gesagt (main P1 23.10.)
        hub.voice(said, speaker="gast")
        assert it.state == "open"
        hub.answer(it.number, "option", 0, None, utterance=said, speaker="gast", utterance_age_s=1)
        assert it.state == "open"
        hub.answer(it.number, "option", 0, None, utterance=said, speaker="inhaber", utterance_age_s=1)
        assert it.state == "decided" and it.by_id == "inhaber"
    asyncio.run(go())


def test_klick_herkunft_owner_nur_fuer_signierten_owner():
    async def go():
        live, hub, _lp, _r, _a = _setup(INHABER, GAST, MINE)
        seen = []
        hub.on_kanban_mirror = lambda it, ch, *o: seen.append((ch, o[0]["answered_by"] if o else None))
        it = hub.board.apply("claude-mine", "dev-2", {"question": "Handy oder Festnetz?", "options": ["Handy", "Festnetz"]})[0]
        await hub.on_vote(_vote(GAST, it.id))
        assert ("decided", "guest") in seen and ("decided", "owner") not in seen
        it2 = hub.board.apply("claude-mine", "dev-2", {"question": "Tag oder Nacht?", "options": ["Tag", "Nacht"]})[0]
        await hub.on_vote(_vote(INHABER, it2.id))
        assert ("decided", "owner") in seen
    asyncio.run(go())


def test_owner_cache_haengt_am_konto():
    async def go():
        live, hub, _lp, room, acc = _setup(INHABER, MINE)
        assert live.owner_ident("claude-mine") is True
        room.remote_participants.pop("claude-mine")            # Agent geht
        assert live.owner_ident("claude-mine") is True          # gleiches Konto: gemerkt
        acc["v"] = "acc-b"                                      # Gast B bindet Wallet
        assert live.owner_ident("claude-mine") is False         # Cache gilt nur fuers Konto
        assert live.bind() and live._owner_ids == {}            # bind leert
        acc["v"] = None
        assert kl.is_owner_agent(MINE, None) is False
        live._owner_ids.clear()
        room.remote_participants["claude-mine"] = MINE
        assert live.owner_agent(MINE) is False and live._owner_ids == {}   # nichts gespeichert
    asyncio.run(go())


def test_raum_von_a_gast_b_bindet_wallet_keine_entscheidung_von_a():
    async def go():
        live, hub, lp, room, acc = _setup(INHABER, MINE)
        live.bind()
        live.on_packet(*_status(MINE, {"open": ["Startseite: Hero-Text kürzen."]}))
        hub.board.apply("claude-mine", "dev-2", {"question": "Handy oder Festnetz?", "options": ["Handy", "Festnetz"]})
        ask = hub.create_kanban("Neu oder zu Karte 12?", ["Neu", "Zu Karte 12"], None)
        await _settle(live)
        room.remote_participants.pop("claude-mine")             # A-Agent geht
        room.remote_participants.pop("inhaber")                  # Raum: nur noch Gast B
        room.remote_participants["gast-b"] = _human("gast-b")
        acc["v"] = "acc-b"
        lp.sent.clear()
        assert live.bind()
        await _settle(live)
        assert ks.list_cards("acc-b", OWNER, "all") == []       # nichts von A in B's Kanban
        assert ks.get_decision("acc-b", ask.id) is None
        await hub.replay_to("gast-b")
        assert not any(o.get("item", {}).get("id") == ask.id for t, o, d in lp.sent if "gast-b" in d)
    asyncio.run(go())


# --- Sprachkanal: Kanban-Fragen nie in Gast-Ohren (Inhaber) ------------------------------------

def _frage(hub):
    return hub.create_kanban("Neu oder zu Karte 12?", ["Neu", "Zu Karte 12"], None)


def test_lookup_gast_im_raum_keine_auskunft_nur_owner_wie_bisher():
    async def go():
        _l, hub, _lp, _r, _a = _setup(INHABER, GAST, MINE)
        it = _frage(hub)
        q = f"Was ist Frage {it.number}?"
        assert hub.lookup(q) is None and hub.is_lookup(q) is False
        _l2, hub2, _lp2, _r2, _a2 = _setup(INHABER, MINE)   # Positivkontrolle: nur Owner
        it2 = _frage(hub2)
        q2 = f"Was ist Frage {it2.number}?"
        assert hub2.is_lookup(q2) is True
        assert "Neu oder zu Karte 12" in (hub2.lookup(q2) or "")
    asyncio.run(go())


def test_entscheidungsrunde_gast_im_raum_liest_keine_kanban_frage_vor():
    from agent.agenda import Agenda

    async def go():
        for peers, expect in (((INHABER, GAST, MINE), 0), ((INHABER, MINE), 1)):
            _l, hub, _lp, _r, _a = _setup(*peers)
            _frage(hub)
            said: list[str] = []
            a = Agenda(hub, said.append, idle_s=0)
            assert len(a._open()) == expect
    asyncio.run(go())


def test_delta_kontext_ohne_owner_karten_wenn_gast_im_raum():
    async def go():
        _l, hub, _lp, _r, _a = _setup(INHABER, GAST, MINE)
        it = _frage(hub)
        assert it.id not in {i.id for i in hub.voice_board().visible()}
        assert hub.voice_board().open_items() == []
        _l2, hub2, _lp2, _r2, _a2 = _setup(INHABER, MINE)   # Positivkontrolle
        it2 = _frage(hub2)
        assert it2.id in {i.id for i in hub2.voice_board().visible()}
        assert [i.id for i in hub2.voice_board().open_items()] == [it2.id]
    asyncio.run(go())


def test_unklar_pfad_greift_nicht_auf_kanban_karte_wenn_gast_im_raum():
    async def go():
        _l, hub, _lp, _r, _a = _setup(INHABER, GAST, MINE)
        it = _frage(hub)
        text = f"Ich verstehe Nummer {it.number} nicht."
        assert dm.unclear_number(text, hub.voice_board().open_items()) is None or not hub.voice_board().open_items()
        assert not [i for i in hub.voice_board().open_items() if i.number == it.number]
        _l2, hub2, _lp2, _r2, _a2 = _setup(INHABER, MINE)
        it2 = _frage(hub2)
        assert [i.number for i in hub2.voice_board().open_items()] == [it2.number]
    asyncio.run(go())


def test_worker_verdrahtung_nutzt_voice_board():
    import inspect

    from agent import worker
    src = inspect.getsource(worker)
    assert src.count("dec_hub.voice_board()") >= 3
    assert "dec_hub.board.open_items()" not in src and "dec_hub.board.visible()" not in src
    assert "dec_hub.account_for = kb_live.account" in src   # Kanban-Fragen tragen ihr Konto


# --- Gegenpruefung: fremder Agent, Kontowechsel, _trim, voice_undo -----------------------------

def _agent_other_acc(ident: str, label: str, account: str) -> SimpleNamespace:
    attrs = {"vh.role": "agent", "vh.name": label, **ka.owner_attrs(account)}   # eigener Agent eines ANDEREN Kontos
    return SimpleNamespace(identity=ident, name=label, attributes=attrs, kind=0)


def test_fremder_agent_owner_allein_hoert_keine_kanban_frage():
    """Owner ist der einzige Mensch, ein fremder Agent (Gast-Einladung bzw. MCP/Bridge ohne
    Agenten-Schluessel, oder signiert fuer ein anderes Konto) ist im Raum: Delta spricht auf
    transcript ohne Zielliste -> keine Kanban-Frage in voice_board/Agenda/lookup/visible_items."""
    from agent.agenda import Agenda

    async def go():
        for fremd in (FREMD, _agent_other_acc("claude-b", "dev-b", "acc-b")):
            _l, hub, _lp, _r, _a = _setup(INHABER, MINE, fremd)
            it = _frage(hub)
            assert hub.guest_present() is True
            assert hub.voice_board().open_items() == [] and it.id not in {i.id for i in hub.voice_board().visible()}
            assert hub.visible_items() == []
            assert len(Agenda(hub, [].append, idle_s=0)._open()) == 0
            q = f"Was ist Frage {it.number}?"
            assert hub.lookup(q) is None and hub.is_lookup(q) is False
            assert hub.visible_items("inhaber") == [it]           # Klickseite des Owners bleibt
        _l2, hub2, _lp2, _r2, _a2 = _setup(INHABER, MINE)          # Positivkontrolle: nur eigene
        it2 = _frage(hub2)
        assert hub2.guest_present() is False
        assert [i.id for i in hub2.voice_board().open_items()] == [it2.id]
    asyncio.run(go())


def _owner_of(ident: str, account: str) -> SimpleNamespace:
    return SimpleNamespace(identity=ident, name=ident.title(),
                           attributes={"vh.owner": "1", ka.ATTR_OWNER_ACCT: ka.tag(account)})


def test_kontowechsel_alte_kanban_fragen_unsichtbar_geschlossen_loeschung_nur_alte_owner():
    """Gast G bindet Wallet (account_for_room=G) und laedt mit vh.owner=1 seines Kontos neu:
    Inhabers offene Kanban-Fragen sind fuer G unsichtbar (Broadcast, Replay, Klick, Liste, Stimme)
    und gegenstandslos geschlossen; die Loeschung geht nur an Inhabers Owner-Identitaet."""
    async def go():
        g = _owner_of("gast-g", "acc-g")
        g_agent = _agent_other_acc("claude-g", "dev-g", "acc-g")
        live, hub, lp, room, acc = _setup(INHABER, MINE)
        live.bind()
        got = []
        hub.on_kanban = lambda i, origin: got.append(i.id)
        ask = _frage(hub)
        await _settle(live)
        assert ask.account == ACC
        room.remote_participants.pop("claude-mine")
        room.remote_participants["gast-g"] = g
        room.remote_participants["claude-g"] = g_agent
        acc["v"] = "acc-g"
        # schon vor bind: Konto am Item passt nicht -> unsichtbar fuer G
        assert hub._may_see(ask, "gast-g") is False
        lp.sent.clear()
        assert live.bind()
        await _settle(live)
        assert ask.state == "decided" and ask.verdict == dm.VOID and ask.locked
        dels = [(o, d) for t, o, d in lp.sent if t == dm.TOPIC_STATE and o.get("op") == "delete" and o.get("id") == ask.id]
        assert dels and all(d == ["inhaber"] for _o, d in dels)
        assert not any("gast-g" in d and (o.get("id") == ask.id or (o.get("item") or {}).get("id") == ask.id)
                       for t, o, d in lp.sent)
        lp.sent.clear()
        await hub.replay_to("gast-g")
        await hub._broadcast([hub._upsert(ask)])
        assert not any((o.get("item") or {}).get("id") == ask.id for t, o, d in lp.sent)
        assert hub.visible_items("gast-g") == [] and ask not in hub.voice_board().ordered()
        await hub.on_vote(_vote(g, ask.id))
        assert not got and ask.by_id is None
        out = json.loads(await hub.list_rpc(SimpleNamespace(caller_identity="claude-g", payload="{}")))
        assert ask.id not in {r["id"] for r in out["open"] + out["recent"]}
        q2 = _frage(hub)                                         # Positivkontrolle: neue Frage von G
        assert q2.account == "acc-g" and hub._may_see(q2, "gast-g") is True
    asyncio.run(go())


def test_trim_loeschung_einer_kanban_frage_nur_an_owner(monkeypatch):
    async def go():
        live, hub, lp, _r, _a = _setup(INHABER, GAST, MINE)
        ask = _frage(hub)
        await hub.on_vote(_vote(INHABER, ask.id))
        assert ask.state == "decided"
        monkeypatch.setattr(dm, "HISTORY_MAX", 0)
        lp.sent.clear()
        out = json.loads(await hub.rpc(SimpleNamespace(caller_identity="claude-mine",
                                                       payload=json.dumps({"question": "Tag oder Nacht?",
                                                                           "options": ["Tag", "Nacht"]}))))
        assert out["ok"] and ask.id not in hub.board.items
        dels = [d for t, o, d in lp.sent if t == dm.TOPIC_STATE and o.get("op") == "delete" and o.get("id") == ask.id]
        assert dels and all(d == ["inhaber"] for d in dels)
    asyncio.run(go())


def test_voice_undo_kanban_ohne_rueckfall_einziger_mensch():
    async def go():
        _l, hub, _lp, _r, _a = _setup(INHABER, MINE)
        ask = _frage(hub)
        for n in (ask.number, None):
            got, kind = hub.board.decide(ask.id, "option", 0, "inhaber", "Inhaber", "voice")
            assert kind in ("decided", "changed", "same")
            hub.undo_voice(n, speaker=None)                      # Sprecher unbekannt: kein Rueckfall
            assert ask.state == "decided" and ask.by_id == "inhaber"
        hub.undo_voice(ask.number, speaker="inhaber")             # Positivkontrolle
        assert ask.state == "open"


def test_panel_replay_je_karte_mit_verlauf_unter_paketgrenze():
    """K4: Replay = leeres reset plus je Karte ein upsert mit Verlauf; kein Paket über PACKET_MAX,
    auch bei vielen Karten mit langem Verlauf (älteste Verlaufszeilen fallen weg, history_more zählt)."""
    async def go():
        live, _hub, lp, _room, _acc = _setup(INHABER, MINE)
        await _settle(live)
        long = "Startseite: " + "lange Zeile " * 12
        for i in range(30):
            ks.create_card(ACC, f"{long} Nummer {i}.", actor=OWNER)
        c = ks.list_cards(ACC, OWNER, "all")[0]
        for i in range(120):   # langer Verlauf an einer Karte
            ks.transition(ACC, c["nr"], {"type": "assign", "assignee": {"key": f"a{i % 2}", "label": long, "kind": "agent"}},
                          OWNER)
        lp.sent.clear()
        n = await live.replay_to(["inhaber"])
        pk = lp.topic(kl.TOPIC_KANBAN)
        assert n == 30 and pk[0][0] == {"op": "reset", "cards": [], "states": pk[0][0]["states"]}
        ups = [m for m, _d in pk[1:]]
        assert len(ups) == 30 and all(m["op"] == "upsert" for m in ups)
        assert all(len(json.dumps(m, ensure_ascii=False).encode()) <= kl.PACKET_MAX for m, _d in pk)
        big = next(m["card"] for m in ups if m["card"]["nr"] == c["nr"])
        assert big["history"] and big["history_more"] > 0
        assert {"at", "by", "kind", "action", "from", "to", "note"} <= set(big["history"][0])
        small = next(m["card"] for m in ups if m["card"]["nr"] != c["nr"])
        assert small["history_more"] == 0 and small["history"][0]["action"]
        live.close()
    asyncio.run(go())


def test_panel_gast_bekommt_weder_replay_noch_live_upsert():
    """K4: Karten samt Verlauf und Wortlaut gehen nur an den signierten Inhaber (Positivkontrolle: inhaber)."""
    async def go():
        live, _hub, lp, _room, _acc = _setup(INHABER, GAST, MINE)
        await _settle(live)
        card = ks.create_card(ACC, "Rückruf-Plan prüfen.", actor=OWNER)
        lp.sent.clear()
        assert live.owners() == ["inhaber"]                 # Gast ist nie Ziel
        assert await live.replay_to(live.owners()) == 1
        await live._push_card(ACC, card["nr"])
        pk = lp.topic(kl.TOPIC_KANBAN)
        assert any(m["op"] == "upsert" for m, _d in pk)     # Positivkontrolle: Inhaber bekommt die Karte
        assert all(d == ["inhaber"] for _m, d in pk)         # Gast nie
        live.close()
    asyncio.run(go())


# --- Aktivität an der Karte in Arbeit (Statusboard entfällt, Produktentscheidung 05.11.2026) -----------------

def _act(p, *lines: str) -> tuple[str, object, bytes]:
    return "operator.activity", p, json.dumps({"lines": list(lines), "ts": 1}).encode()


def _acts(nr: int) -> list[dict]:
    return [e for e in ks.events(ACC, nr) if e["action"] == "activity"]


def test_aktivitaet_eigener_agent_landet_im_verlauf_der_karte_in_arbeit_und_im_paket(caplog):
    caplog.set_level("INFO")

    async def go():
        live, _hub, lp, _room, _acc = _setup(INHABER, MINE)
        live.bind()
        live.on_packet(*_status(MINE, {"doing": "Preisseite: Kacheln mobil prüfen."}))
        await _settle(live)
        card = ks.list_cards(ACC, OWNER, "all")[0]
        assert card["state"] == "in_arbeit"
        lp.sent.clear()
        live.on_packet(*_act(MINE, "10:00:01 Bash: Geheimer Testtext Kachelraster gemessen"))
        await _settle(live)
        evs = _acts(card["nr"])
        assert [(e["action"], e["note"], e["from_state"], e["to_state"]) for e in evs] == [
            ("activity", "Geheimer Testtext Kachelraster gemessen", "in_arbeit", "in_arbeit")]
        after = ks.get_card(ACC, card["nr"])
        assert after["state"] == "in_arbeit" and after["version"] == card["version"]   # kein Zustandswechsel
        ups = [m["card"] for m, d in lp.topic(kl.TOPIC_KANBAN) if m["op"] == "upsert" and d == ["inhaber"]]
        assert ups and ups[-1]["nr"] == card["nr"]
        h = ups[-1]["history"][-1]
        assert h["action"] == "activity" and h["note"] == "Geheimer Testtext Kachelraster gemessen"
        assert h["by"] == "dev-2" and h["kind"] == "agent"
        live.close()
    asyncio.run(go())
    logs = [r.getMessage() for r in caplog.records]
    assert any("action=activity n=1" in m for m in logs)
    assert not any("Geheimer Testtext" in m for m in logs)          # nie der Text im Log


def test_aktivitaet_fremder_agent_haengt_nichts_an():
    async def go():
        live, _hub, lp, _room, _acc = _setup(INHABER, MINE, FREMD_GLEICH)
        live.bind()
        live.on_packet(*_status(MINE, {"doing": "Preisseite: Kacheln mobil prüfen."}))
        await _settle(live)
        nr = ks.list_cards(ACC, OWNER, "all")[0]["nr"]
        live.on_packet(*_act(FREMD_GLEICH, "10:00:01 Bash: Fremder baut etwas Eigenes"))
        await _settle(live)
        assert _acts(nr) == []
        live.on_packet(*_act(MINE, "10:00:02 Bash: Eigener misst die Kacheln"))     # Positivkontrolle
        await _settle(live)
        assert [e["note"] for e in _acts(nr)] == ["Eigener misst die Kacheln"]
        live.close()
    asyncio.run(go())


def test_aktivitaet_ohne_karte_in_arbeit_haengt_nichts_an():
    async def go():
        live, _hub, _lp, _room, _acc = _setup(INHABER, MINE)
        live.bind()
        card = ks.create_card(ACC, "Preisseite: Kacheln mobil prüfen.", actor=OWNER,
                              assignee={"key": "dev-2", "label": "dev-2", "kind": "agent"})   # zugewiesen, nicht gepickt
        live.on_packet(*_act(MINE, "10:00:01 Bash: Misst die Kacheln nach"))
        await _settle(live)
        assert _acts(card["nr"]) == []
        assert ks.get_card(ACC, card["nr"])["state"] == "beauftragt"
        assert [a["key"] for a in ks.known_agents(ACC)] == ["dev-2"]              # Lebenszeichen bleibt
        live.close()
    asyncio.run(go())


def test_aktivitaet_helfer_ueber_sub_an_seine_karte():
    async def go():
        live, _hub, _lp, _room, _acc = _setup(INHABER, MINE)
        live.bind()
        live.on_packet(*_status(MINE, {"sub": "werkbank: preisseite", "doing": "Preisseite: Kacheln prüfen."}))
        live.on_packet(*_status(MINE, {"doing": "Startseite: Hero neu setzen."}))
        await _settle(live)
        cards = {c["assignee"]["kind"]: c["nr"] for c in ks.list_cards(ACC, OWNER, "all")}
        live.on_packet(*_act(MINE, "10:00:01 relay: Helfer werkbank: preisseite: Kacheln vermessen"))
        await _settle(live)
        live.on_packet(*_act(MINE, "10:00:01 relay: Helfer werkbank: preisseite: Kacheln vermessen",
                             "10:00:03 Edit: Hero Abstand angepasst"))
        await _settle(live)
        assert [(e["note"], e["actor_kind"]) for e in _acts(cards["helper"])] == [("Kacheln vermessen", "helper")]
        assert [e["note"] for e in _acts(cards["agent"])] == ["Hero Abstand angepasst"]
        live.close()
    asyncio.run(go())


def test_aktivitaet_flut_begrenzt():
    async def go():
        live, _hub, _lp, _room, _acc = _setup(INHABER, MINE)
        live.bind()
        live.on_packet(*_status(MINE, {"doing": "Preisseite: Kacheln mobil prüfen."}))
        await _settle(live)
        nr = ks.list_cards(ACC, OWNER, "all")[0]["nr"]
        old = [f"09:00:{i:02d} Bash: Alter Schritt Nummer {i}" for i in range(10)]
        live.on_packet(*_act(MINE, *old))               # erstes Paket: nur die neueste Zeile
        await _settle(live)
        assert [e["note"] for e in _acts(nr)] == ["Alter Schritt Nummer 9"]
        live.on_packet(*_act(MINE, *old))               # derselbe Schnappschuss: nichts Neues
        live.on_packet(*_act(MINE, *old, "10:00:00 Bash: Alter Schritt Nummer 9"))   # gleiche Zeile direkt danach
        await _settle(live)
        assert len(_acts(nr)) == 1
        new = [f"10:01:{i:02d} Bash: Neuer Schritt Nummer {i}" for i in range(12)]
        live.on_packet(*_act(MINE, *new))
        await _settle(live)
        assert len(_acts(nr)) == ks.ACTIVITY_PER_MIN    # höchstens N je Karte und Minute
        live.close()
    asyncio.run(go())


def test_append_activity_minutenfenster_und_obergrenze_je_karte():
    dev2 = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True)
    nr = ks.create_card(ACC, "Preisseite: Kacheln mobil prüfen.", actor=OWNER, assignee=dev2.who())["nr"]
    ks.transition(ACC, nr, {"type": "pick"}, dev2)
    t = 1_000_000.0
    res = [ks.append_activity(ACC, dev2, f"Schritt {i}", now=t + i)["result"] for i in range(8)]
    assert res == ["added"] * ks.ACTIVITY_PER_MIN + ["throttled"] * 2
    assert ks.append_activity(ACC, dev2, "Schritt 5", now=t + 9)["result"] == "same"
    for i in range(40):                                  # nach je einer Minute wieder frei
        ks.append_activity(ACC, dev2, f"Später {i}", now=t + 120 + i * 11)
    assert len(_acts(nr)) == ks.ACTIVITY_KEEP
    assert _acts(nr)[-1]["note"] == "Später 39"
    assert ks.get_card(ACC, nr)["state"] == "in_arbeit"
    fremd = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=False)
    with pytest.raises(ks.KanbanError) as e:
        ks.append_activity(ACC, fremd, "Fremder Schritt", now=t + 999)
    assert e.value.code == 403
    other = ks.Actor("agent", "dev-9", "dev-9", "cli", owner_agent=True)
    assert ks.append_activity(ACC, other, "Ohne Karte", now=t + 999) == {"result": "no_card"}


def test_append_activity_dedupe_nur_direkt_hintereinander():
    dev2 = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True)
    nr = ks.create_card(ACC, "Preisseite: Kacheln mobil prüfen.", actor=OWNER, assignee=dev2.who())["nr"]
    ks.transition(ACC, nr, {"type": "pick"}, dev2)
    t = 1_000_000.0
    res = [ks.append_activity(ACC, dev2, x, now=t + i * 20)["result"] for i, x in enumerate("ABAA")]
    assert res == ["added", "added", "added", "same"]
    assert [e["note"] for e in _acts(nr)] == ["A", "B", "A"]


def test_work_card_neueste_eigene_karte_in_arbeit_nicht_verworfen():
    dev2 = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True)
    a = ks.create_card(ACC, "Karte eins für die Arbeit hier.", actor=OWNER, assignee=dev2.who())["nr"]
    b = ks.create_card(ACC, "Karte zwei für die Arbeit hier.", actor=OWNER, assignee=dev2.who())["nr"]
    ks.transition(ACC, a, {"type": "pick"}, dev2, now=1000.0)
    ks.transition(ACC, b, {"type": "pick"}, dev2, now=2000.0)
    assert ks.append_activity(ACC, dev2, "Schritt eins", now=3000.0)["nr"] == b
    ks.transition(ACC, b, {"type": "discard"}, OWNER, now=3001.0)
    assert ks.append_activity(ACC, dev2, "Schritt zwei", now=3002.0)["nr"] == a


def test_aktivitaet_kuerzen_kommt_im_naechsten_paket_an():
    async def go():
        live, _hub, lp, _room, _acc = _setup(INHABER, MINE)
        live.bind()
        live.on_packet(*_status(MINE, {"doing": "Preisseite: Kacheln mobil prüfen."}))
        await _settle(live)
        nr = ks.list_cards(ACC, OWNER, "all")[0]["nr"]
        dev2 = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True)
        t = 1_000_000.0
        for i in range(ks.ACTIVITY_KEEP + 5):
            ks.append_activity(ACC, dev2, f"Schritt {i}", now=t + i * 11)
        await _settle(live)
        ups = [m["card"] for m, d in lp.topic(kl.TOPIC_KANBAN) if m["op"] == "upsert" and m["card"]["nr"] == nr]
        notes = [h["note"] for h in ups[-1]["history"] if h["action"] == "activity"]
        assert notes == [f"Schritt {i}" for i in range(5, ks.ACTIVITY_KEEP + 5)]   # gekürzt, Neueste dabei
        assert ups[-1]["history"][0]["action"] == "created"                          # Zustandsverlauf bleibt
        live.close()
    asyncio.run(go())


def test_act_seen_leave_leert_und_ist_begrenzt(monkeypatch):
    live, _hub, _lp, _room, _acc = _setup(INHABER, MINE)
    live._activity_items(MINE.identity, {"lines": ["10:00:01 Bash: Schritt eins hier"]})
    assert MINE.identity in live._act_seen

    async def leave():
        live.on_leave(MINE)
        await _settle(live)
    asyncio.run(leave())
    assert MINE.identity not in live._act_seen
    monkeypatch.setattr(kl, "ACT_IDENTS_MAX", 3)
    for i in range(5):
        live._activity_items(f"id-{i}", {"lines": [f"10:00:0{i} Bash: Schritt {i} hier"]})
    assert list(live._act_seen) == ["id-2", "id-3", "id-4"]
