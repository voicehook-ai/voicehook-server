"""Herkunft jeder Entscheidung (Produktentscheidung 23.10.2026): WER hat die Karte gesetzt.

Anlass: die Antwort auf Karte 2 kam beim Absender nur als "option" an, ohne Herkunft.
Jedes Antwort-Ereignis (decision an den Anleger, helper_decision, Listen/Board) trägt
answered_by owner|guest|delta_voice|helper|agent, answered_via click|voice|api,
answered_by_label (nur helper/agent) und die Rolle des Menschen (answered_role owner|guest). Nie Namen oder Inhalte im Log.
Jeder Test hat die Positivkontrolle (der andere Weg liefert den anderen Wert)."""

from __future__ import annotations

import asyncio
import json
import logging

from agent import bridge
from agent import decisions as dm
from agent import lang as call_lang
from agent.decisions import Board
from agent.tests.test_decisions import _PEERS, _hub, _rpc
from agent.tests.test_entscheidungsrunde import DEV2, GAST, INHABER
from agent.tests.test_entscheidungsrunde import _hub as _auth_hub


def _events(lp, to="dev2-bridge"):
    return [o for o, d in lp.sent.topics(dm.TOPIC_EVENT) if d == [to]]


def _upserts(lp):
    return [o["item"] for o, _d in lp.sent.topics(dm.TOPIC_STATE) if o.get("op") == "upsert"]


def test_click_is_owner_click_and_voice_is_delta_voice():
    async def go():
        call_lang.set_current("de")
        # owner nur mit signiertem vh.owner=1 (Sicherheitsreview 11.11., test_answered_role_strict.py)
        oli = _signed(_PEERS["inhaber"])
        hub, lp = _hub(oli, *[p for k, p in _PEERS.items() if k != "inhaber"])
        a = await _rpc(hub, "dev2-bridge", {"question": "Kurz?", "options": ["kurz", "lang"]})
        b = await _rpc(hub, "dev2-bridge", {"question": "Deploy?"})
        await hub.on_vote(_vote_of(oli, {"id": a["id"], "verdict": "option", "option": 1}))
        ev = _events(lp)[-1]
        assert (ev["answered_by"], ev["answered_via"], ev["verdict"], ev["option"]) == ("owner", "click", "option", 1)
        assert "answered_role" in ev and ev["answered_role"] == "owner"
        assert "(owner, click)" in ev["text"]
        # Positivkontrolle: dieselbe Karte per Stimme -> delta_voice/voice
        assert hub.voice("Nummer 2 Daumen hoch")
        await asyncio.sleep(0)
        ev2 = _events(lp)[-1]
        assert ev2["number"] == b["number"]
        # Sprecher unbekannt, zwei Menschen: Rolle nicht zuordenbar -> guest (kein Rückfall auf owner)
        assert (ev2["answered_by"], ev2["answered_via"], ev2["answered_role"]) == ("delta_voice", "voice", "guest")
        assert ev["answered_owner_signed"] is True and ev2["answered_owner_signed"] is False
        # Board-Daten (upsert an die Menschen) tragen dieselbe Herkunft
        ups = {u["n"]: u for u in _upserts(lp) if u["state"] == "decided"}
        assert (ups[1]["answered_by"], ups[1]["answered_via"]) == ("owner", "click")
        assert (ups[2]["answered_by"], ups[2]["answered_via"], ups[2]["answered_role"]) == ("delta_voice", "voice", "guest")
    asyncio.run(go())


def test_decide_answer_tool_is_delta_voice_owner_and_guest_click_is_guest():
    async def go():
        call_lang.set_current("de")
        hub, lp, spk, _clk = _auth_hub(INHABER, GAST, DEV2)
        c1 = await _rpc(hub, "dev2-bridge", {"question": "Soll ich den Build neu starten?"})
        c2 = await _rpc(hub, "dev2-bridge", {"question": "Logs aufräumen?"})
        s = hub.answer(1, "yes", None, None, utterance="ja, Karte eins ja", speaker="host-oli",
                       utterance_age_s=1.0)
        assert "gesetzt" in s
        await asyncio.sleep(0)
        ev = _events(lp)[-1]
        assert ev["id"] == c1["id"]
        assert (ev["answered_by"], ev["answered_via"], ev["answered_role"]) == ("delta_voice", "voice", "owner")
        # Positivkontrolle: Klick eines Gasts ist "guest/click", nicht owner
        await hub.on_vote(_vote_of(GAST, {"id": c2["id"], "verdict": "no"}))
        ev2 = _events(lp)[-1]
        assert ev2["id"] == c2["id"]
        assert (ev2["answered_by"], ev2["answered_via"], ev2["answered_role"]) == ("guest", "click", "guest")
        # Owner-Klick (Positivkontrolle der Rolle) auf neuer Karte
        c3 = await _rpc(hub, "dev2-bridge", {"question": "Weiter?"})
        await hub.on_vote(_vote_of(INHABER, {"id": c3["id"], "verdict": "yes"}))
        assert _events(lp)[-1]["answered_by"] == "owner"
    asyncio.run(go())


def _signed(p):
    from types import SimpleNamespace

    return SimpleNamespace(identity=p.identity, name=p.name, attributes={**p.attributes, "vh.owner": "1"}, kind=0)


def _vote_of(p, obj):
    from types import SimpleNamespace

    return SimpleNamespace(participant=p, data=json.dumps(obj).encode())


def test_helper_and_agent_origin_on_board_and_in_events():
    """Helfer/Agent setzt (Weg api): Board.decide mit answered_by helper bzw. agent. Kopie an den
    Haupt-Agenten (helper_decision) und Liste tragen die Herkunft."""
    b = Board()
    it, _r, _g = b.apply("dev2-bridge", "dev2", {"question": "Q?", "sender": "devbox: Produkt To-dos"})
    got, kind = b.decide(it.id, "yes", None, "dev2-bridge", "dev2", "api", answered_by="helper")
    assert kind == "decided"
    ev = got.event()
    assert (ev["answered_by"], ev["answered_via"]) == ("helper", "api") and "answered_role" not in ev
    de = bridge.decision_event(ev)
    assert (de["answered_by"], de["answered_via"], de["answered_by_label"]) == ("helper", "api", "dev2")
    hd = bridge.RelayInbox().helper_decision_event("devbox: Produkt To-dos", de)
    assert (hd["type"], hd["answered_by"], hd["answered_via"], hd["answered_by_label"]) == (
        "helper_decision", "helper", "api", "dev2")
    assert got.public()["answered_by"] == "helper"
    assert got.listing("dev2-bridge", 0)["answered_by"] == "helper"
    # Positivkontrolle: Agent ohne answered_by auf Weg api -> agent
    it2, _r, _g = b.apply("dev2-bridge", "dev2", {"question": "Q2?"})
    got2, _k = b.decide(it2.id, "no", None, "dev2-bridge", "dev2", "api")
    assert got2.event()["answered_by"] == "agent"


def test_origin_survives_restart_and_revoke_clears_it():
    b = Board()
    it, _r, _g = b.apply("op", "dev2", {"question": "Q?"})
    b.decide(it.id, "yes", None, "host-oli", "Inhaber", "voice", answered_by="delta_voice", role="owner")
    b2 = Board()
    assert b2.load_dict(json.loads(json.dumps(b.to_dict()))) == 1
    it2 = b2.items[it.id]
    assert it2.origin() == {"answered_by": "delta_voice", "answered_via": "voice",
                           "answered_by_label": "", "answered_role": "owner", "answered_owner_signed": False,
                           "answered_owner_voice": False}
    got, kind = b2.revoke(it.number, "host-oli")
    assert kind == dm.REVOKED and got.origin() == {}
    # Positivkontrolle: alter Stand ohne Feld lädt, Herkunft leer statt erfunden
    raw = b.to_dict()
    for d in raw["items"]:
        for k in ("answered_by", "answered_via", "answered_by_label", "answered_role"):
            d.pop(k)
    b3 = Board()
    assert b3.load_dict(raw) == 1 and b3.items[it.id].origin() == {}
    assert "answered_by" not in b3.items[it.id].event()


def test_bridge_passes_only_known_origin_values():
    ev = bridge.decision_event({"id": "d1", "number": 1, "verdict": "yes", "by": "Inhaber",
                                "answered_by": "Inhaber Müller", "via": "telepathy", "role": "chef"})
    assert "answered_by" not in ev and "via" not in ev and "answered_role" not in ev
    ok = bridge.decision_event({"id": "d1", "number": 1, "verdict": "yes", "by": "Inhaber",
                                "answered_by": "owner", "answered_via": "click", "answered_role": "owner",
                                "answered_by_label": "Inhaber"})
    assert (ok["answered_by"], ok["answered_via"], ok["answered_role"]) == ("owner", "click", "owner")
    assert ok["answered_by_label"] == ""   # Menschen: nie ein Name im Label


def test_log_has_origin_but_no_names_or_content(caplog):
    async def go():
        oli = _signed(_PEERS["inhaber"])
        hub, _lp = _hub(oli, *[p for k, p in _PEERS.items() if k != "inhaber"])
        a = await _rpc(hub, "dev2-bridge", {"question": "Geheimfrage Zebra?"})
        with caplog.at_level(logging.INFO, logger=dm.logger.name):
            await hub.on_vote(_vote_of(oli, {"id": a["id"], "verdict": "yes"}))
    asyncio.run(go())
    lines = [r.getMessage() for r in caplog.records if "[decide]" in r.getMessage()]
    assert any("answered_by=owner" in m and "via=click" in m for m in lines)
    assert not any("Inhaber" in m or "Zebra" in m for m in lines)
