"""Live-Bug 22.10.2026 (Raum orbit-prime-brisk-57DM): Entscheidung #8 legte ein Sprach-Join
(Operator) an, der den Call danach verließ. Dieselbe Session (jetzt als Helfer, gleiches Label)
und der Router bekamen beim Löschen 403 "only the agent that created this decision may change or
delete it"; nur Inhaber konnte sie wegklicken.

Fix: Ist der Anleger nicht mehr im Call, dürfen (a) eine Nachfolge-Identität mit gleichem Label
(auch als Helfer) und (b) jeder Operator/Router im Raum die Frage ändern oder löschen. Solange der
Anleger im Call ist, gilt die bisherige Regel; Helfer anderer Labels bleiben 403. Offene Fragen
eines gegangenen Anlegers ohne Nachfolger schließt der Worker nach ORPHAN_S als "gegenstandslos"
(sichtbar im Verlauf, nie still gelöscht), abschaltbar per VOICEHOOK_ORPHAN_CLOSE=0."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from agent import decisions as dm
from agent.decisions import DecisionError

from .test_decisions import _board, _hub, _peer, _rpc


def _gone(ident: str):
    return lambda op: op != ident


def test_creator_gone_same_label_helper_and_router_may_delete():
    b, _ = _board()
    a = b.apply("voice-join-1", "voicehook-dev", {"question": "A?"})[1]
    c = b.apply("voice-join-1", "voicehook-dev", {"question": "B?"})[1]
    d = b.apply("voice-join-1", "voicehook-dev", {"question": "C?", "options": ["x", "y"]})[1]
    present = _gone("voice-join-1")
    # (a) dieselbe Session als Helfer über den Router (anderes op, sender "<Rechner>: <Label>")
    _it, res, dropped = b.apply("router-cli", "Router", {"id": a["id"], "delete": True,
                                                         "sender": "devbox: voicehook-dev"}, present)
    assert res["deleted"] and dropped == [a["id"]]
    # (b) der Router/Operator selbst (ohne sender)
    _it, res, _ = b.apply("router-cli", "Router", {"id": c["id"], "delete": True}, present)
    assert res["deleted"]
    # Ändern: Besitz geht an den Nachfolger (Antwort-Ziel)
    it, _res, _ = b.apply("router-cli", "Router", {"id": d["id"], "question": "Neu?",
                                                   "sender": "devbox: voicehook-dev"}, present)
    assert (it.question, it.op, it.sender) == ("Neu?", "router-cli", "devbox: voicehook-dev")


def test_creator_present_keeps_old_rule_and_other_helper_stays_403():
    """Positivkontrolle: Anleger im Call -> fremder Operator und gleicher Label-Helfer 403;
    Anleger weg -> Helfer mit anderem Label weiter 403."""
    b, _ = _board()
    out = b.apply("voice-join-1", "voicehook-dev", {"question": "A?"})[1]
    for present in (None, lambda op: True):
        for req in ({"id": out["id"], "delete": True},
                    {"id": out["id"], "delete": True, "sender": "devbox: voicehook-dev"}):
            with pytest.raises(DecisionError) as e:
                b.apply("router-cli", "Router", req, present)
            assert e.value.status == 403
    with pytest.raises(DecisionError) as e:
        b.apply("router-cli", "Router", {"id": out["id"], "delete": True,
                                         "sender": "devbox: Filter + CRM"}, _gone("voice-join-1"))
    assert e.value.status == 403
    assert out["id"] in b.items


def test_hub_rpc_creator_left_router_deletes():
    async def go():
        voice = _peer("voice-join-1", agent=True, name="voicehook-dev")
        router = _peer("router-cli", agent=True, name="Router")
        hub, _lp = _hub(voice, router, _peer("inhaber", name="Inhaber"))
        a = await _rpc(hub, "voice-join-1", {"question": "Q?"})
        assert (await _rpc(hub, "router-cli", {"id": a["id"], "delete": True}))["status"] == 403
        del hub.room.remote_participants["voice-join-1"]     # Anleger verlässt den Call
        r = await _rpc(hub, "router-cli", {"id": a["id"], "delete": True})
        assert r["ok"] and r["deleted"]
    asyncio.run(go())


def test_orphan_closed_as_void_after_ttl_hidden_but_kept_in_history(monkeypatch, caplog):
    monkeypatch.delenv("VOICEHOOK_ORPHAN_CLOSE", raising=False)
    voice = _peer("voice-join-1", agent=True, name="voicehook-dev")
    hub, lp = _hub(voice, _peer("inhaber", name="Inhaber"))
    clock = {"t": 1_760_000_000.0}
    hub.board.wall = lambda: clock["t"]

    async def go():
        a = await _rpc(hub, "voice-join-1", {"question": "Geheime Frage XYZ?"})
        hub.tick()
        assert hub.board.items[a["id"]].state == "open"
        del hub.room.remote_participants["voice-join-1"]
        hub.tick()                                          # Abwesenheit beginnt
        clock["t"] += dm.ORPHAN_S - 1
        hub.tick()
        assert hub.board.items[a["id"]].state == "open"
        lp.sent.clear()
        with caplog.at_level(logging.INFO, logger="voicehook.decisions"):
            clock["t"] += 2
            hub.tick()
            await asyncio.sleep(0)
        it = hub.board.items[a["id"]]
        assert (it.state, it.verdict, it.locked) == ("decided", "void", True)
        # Board-Hygiene (26.10.): verschwindet von der Seite (delete), bleibt als "offen geblieben" im Verlauf
        ups = [o for o, _d in lp.sent.topics(dm.TOPIC_STATE)]
        assert ups and ups[-1] == {"op": "delete", "id": a["id"]}
        assert not lp.sent.topics(dm.TOPIC_EVENT)            # niemand mehr da, kein Ereignis
        assert a["id"] not in [i.id for i in hub.board.visible()]
        assert it.hidden and it.closed == "left_open"
        assert a["id"] in [r["id"] for r in hub.board.recent_listing("x")]
        assert "XYZ" not in caplog.text
        # Mensch kann sie nicht mehr beantworten
        assert hub.board.decide(a["id"], "yes", None, "inhaber", "Inhaber", "click")[1] == "taken"
    asyncio.run(go())


def test_orphan_not_closed_with_successor_or_when_disabled(monkeypatch):
    voice = _peer("voice-join-1", agent=True, name="voicehook-dev")
    succ = _peer("voice-join-2", agent=True, name="voicehook-dev")
    hub, _lp = _hub(voice)
    clock = {"t": 1_760_000_000.0}
    hub.board.wall = lambda: clock["t"]

    async def go():
        a = await _rpc(hub, "voice-join-1", {"question": "Q?"})
        del hub.room.remote_participants["voice-join-1"]
        hub.room.remote_participants["voice-join-2"] = succ   # Nachfolger mit gleichem Label
        hub.tick()
        clock["t"] += dm.ORPHAN_S * 2
        hub.tick()
        assert hub.board.items[a["id"]].state == "open"
        # Nachfolger weg, Schalter aus: bleibt offen
        monkeypatch.setenv("VOICEHOOK_ORPHAN_CLOSE", "0")
        del hub.room.remote_participants["voice-join-2"]
        hub.tick()
        clock["t"] += dm.ORPHAN_S * 2
        hub.tick()
        assert hub.board.items[a["id"]].state == "open"
        # Schalter an: läuft weiter ab dem ersten Tick ohne Nachfolger
        monkeypatch.delenv("VOICEHOOK_ORPHAN_CLOSE")
        hub.tick()
        assert hub.board.items[a["id"]].verdict == "void"
    asyncio.run(go())


def test_void_persists_and_reads_in_texts():
    from agent import agenda, awareness

    b, _ = _board()
    out = b.apply("op-a", "dev2", {"question": "Q?"})[1]
    gone = b.close_orphans(lambda op: False, lambda label: False, ttl=0.0)
    assert [i.id for i in gone] == [out["id"]]
    it = b.items[out["id"]]
    assert "gegenstandslos" in dm._verdict_text(it) or "obsolete" in dm._verdict_text(it)
    assert agenda._verdict(it, False) == "gegenstandslos" and agenda._verdict(it, True) == "obsolete"
    assert "gegenstandslos" in awareness._answer(it, False)
    assert awareness._short_answer(it, True) == "obsolete"
    b2, _ = _board()
    b2.load_dict(json.loads(json.dumps(b.to_dict())))
    assert b2.items[out["id"]].verdict == "void"
