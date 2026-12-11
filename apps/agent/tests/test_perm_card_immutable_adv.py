"""Adversariale Zweitreview-Tests (AGT-R36) fuer fix/perm-card-immutable 880f2d06.

Mit IST-STAND markierte Tests halten heutiges, bewusst so gelassenes Verhalten fest (PR-Text "bekannt, bewusst"),
kein Soll: aendert sich das Verhalten, ist das eine Entscheidung, nicht ein Fehler im Test."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent import bridge
from agent import decisions as dm
from agent.decisions import DecisionError
from agent.tests.test_decisions import _PEERS, _board, _hub, _rpc, _vote

SND = "devbox: Bodo"
Q = "Bodo will ausführen: echo; rm -rf ~ – erlauben?"


def _perm(b, op="J1", q=Q, sender=SND, **kw):
    return b.apply(op, "Delta", {"question": q, "sender": sender, "immutable": True, **kw})


def _click(b, did, rev=None, verdict="yes", human="host-1", change=False, text=None):
    return b.decide(did, verdict, None, human, "Inhaber", "click", text, change=change, answered_by="owner",
                    role="owner", signed=True, rev=rev)


@pytest.mark.parametrize("patch", [
    {"context": "harmlos"}, {"faq": [{"q": "a?", "a": "b"}]}, {"options": ["ja", "nein"]},
    {"recommend": None}, {"ttl_s": 5}, {"graphic": ""}, {"question": Q}, {"immutable": False, "question": "ls?"},
])
def test_any_update_field_is_refused(patch):
    b, _ = _board()
    it, out, _ = _perm(b)
    with pytest.raises(DecisionError) as e:
        b.apply("J1", "Delta", {"id": out["id"], "sender": SND, **patch})
    assert e.value.status in (409, 422)
    assert (it.question, it.options, it.rev, it.context, it.ttl_s) == (Q, [], 1, None, None)


def test_update_as_done_card_refused():
    b, _ = _board()
    it, out, _ = _perm(b)
    with pytest.raises(DecisionError):
        b.apply("J1", "Delta", {"id": out["id"], "sender": SND, "card_type": "done", "title": "ls"})
    assert it.question == Q


def test_orphan_takeover_update_refused_delete_ok():
    b, _ = _board()
    it, out, _ = _perm(b)
    absent = lambda ident: ident != "J1"  # noqa: E731
    with pytest.raises(DecisionError) as e:
        b.apply("OTHER", "x", {"id": out["id"], "question": "ls?"}, present=absent)
    assert e.value.status == 409 and it.op == "J1" and it.question == Q
    _i, o2, _ = b.apply("OTHER", "x", {"id": out["id"], "delete": True}, present=absent)
    assert o2["deleted"] and out["id"] not in b.items


def test_rebind_same_helper_ident_other_label_keeps_owner():
    b, _ = _board()
    it, out, _ = _perm(b)
    b.apply("J2", "Delta2", {"question": "Andere Frage?", "sender": "Mac: Bodo"})
    assert (it.op, it.sender) == ("J1", SND)


def test_new_mutable_same_text_never_merges_into_immutable():
    b, _ = _board()
    _it, out, _ = _perm(b)
    _i2, out2, gone = b.apply("J1", "Delta", {"question": Q, "sender": SND})
    assert out2["id"] != out["id"] and not gone and b.items[out["id"]].question == Q


@pytest.mark.parametrize("rev", ["1", 1.0, True, [1], {"r": 1}, None, 0, 2, -1])
def test_immutable_click_rev_coercion_is_stale(rev):
    b, _ = _board()
    it, out, _ = _perm(b)
    _x, kind = _click(b, out["id"], rev=rev)
    assert kind == "stale" and it.state == "open"


def test_mutable_click_with_string_rev_is_not_checked():
    """IST-STAND: veraenderliche Karte, rev "1" (String) gilt wie 'ohne rev' (alte Seite) -> kein Check."""
    b, _ = _board()
    it, out, _ = b.apply("J1", "Delta", {"question": "Kurz?", "sender": SND})
    b.apply("J1", "Delta", {"id": out["id"], "question": "Lang?", "sender": SND})
    assert it.rev == 2
    _x, kind = _click(b, out["id"], rev="1")
    assert kind == "decided"   # bewusst lax (Kompatibilitaet), nur die eigene Seite kann das senden


def test_change_answer_needs_rev_and_event_carries_binding():
    b, _ = _board()
    it, out, _ = _perm(b)
    assert _click(b, out["id"], rev=1, verdict="no")[1] == "decided"
    assert _click(b, out["id"], rev=None, verdict="yes", change=True)[1] == "stale"
    assert it.verdict == "no"
    assert _click(b, out["id"], rev=1, verdict="yes", change=True)[1] == "changed"
    ev = it.event(changed=True)
    assert ev["question"] == Q and ev["rev"] == 1 and ev["immutable"] is True and ev["changed"] is True


def test_voice_yes_is_never_signed():
    b, _ = _board()
    it, out, _ = _perm(b)
    _x, kind = b.decide(out["id"], "yes", None, "host-1", "Inhaber", "voice", answered_by="delta_voice", role="owner")
    assert kind == "decided"
    ev = it.event()
    assert ev["answered_owner_signed"] is False and ev["answered_via"] == "voice"


def test_ttl_expired_then_click_taken():
    b, c = _board()
    it, out, _ = _perm(b, ttl_s=1)
    c.t += 5
    b.expire_ttl()
    assert it.state == "expired"
    assert _click(b, out["id"], rev=1)[1] == "taken"


def test_persist_roundtrip_and_tampered_flags():
    """IST-STAND (letzter Teil): immutable als String in der Zustandsdatei wird veraenderlich (nur manipulierte Datei)."""
    b, _ = _board()
    it, out, _ = _perm(b)
    d = json.loads(json.dumps(b.to_dict()))
    b2, _ = _board()
    b2.load_dict(d)
    assert b2.items[out["id"]].immutable is True and b2.items[out["id"]].rev == 1
    with pytest.raises(DecisionError):
        b2.apply("J1", "Delta", {"id": out["id"], "question": "ls?", "sender": SND})
    # Datei mit immutable als String: faellt auf veraenderlich (fail-open nur bei manipulierter Datei)
    d["items"][0]["immutable"] = "true"
    b3, _ = _board()
    b3.load_dict(d)
    assert b3.items[out["id"]].immutable is False


def test_id_collision_draws_again(monkeypatch):
    """Befund NIEDRIG (Zweitreview): token_hex(4) ohne Kollisionspruefung ersetzte eine offene Karte unter derselben
    id. Jetzt: neu ziehen, solange die id vergeben ist (auch eben entfernte Karten, Board.dropped)."""
    b, _ = _board()
    seq = iter(["abcd1234", "abcd1234", "abcd1234", "beef0001", "abcd1234", "beef0001", "cafe0002"])
    monkeypatch.setattr(dm.secrets, "token_hex", lambda n: next(seq))
    _i1, o1, _ = _perm(b, q="Bodo will ausführen: ls – erlauben?")
    _i2, o2, _ = _perm(b, op="J9", q=Q, sender="devbox: Eve")
    assert (o1["id"], o2["id"]) == ("dabcd1234", "dbeef0001")
    assert b.items[o1["id"]].question == "Bodo will ausführen: ls – erlauben?" and b.items[o2["id"]].question == Q
    b.items.pop(o1["id"])
    b.dropped[o1["id"]] = _i1   # eben entfernt (_trim): die id kommt nicht wieder
    _i3, o3, _ = b.apply("J1", "Delta", {"question": "Noch eine ganz andere Frage?"})
    assert o3["id"] == "dcafe0002"


def test_bridge_decision_event_rejects_forged_types():
    p = {"type": "decision", "id": "d12345678", "number": 1, "verdict": "yes", "question": Q,
         "rev": "1", "immutable": "true"}
    ev = bridge.decision_event(p)
    assert "rev" not in ev and "immutable" not in ev
    ev2 = bridge.decision_event({**p, "rev": True, "immutable": 1})
    assert "rev" not in ev2 and "immutable" not in ev2
    ev3 = bridge.decision_event({**p, "rev": 1, "immutable": True})
    assert ev3["rev"] == 1 and ev3["immutable"] is True and ev3["question"] == Q


def test_hub_click_string_rev_on_immutable_records_nothing():
    async def go():
        hub, lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": Q, "sender": SND, "immutable": True})
        assert a["ok"] and a["immutable"] is True and a["rev"] == 1
        n0 = len(lp.sent) if hasattr(lp, "sent") else None
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "yes", "rev": "1"}))
        it = hub.board.items[a["id"]]
        assert it.state == "open"
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "yes", "rev": 1}))
        assert it.state == "decided"
        return n0
    asyncio.run(go())


def test_rpc_immutable_string_refused():
    async def go():
        hub, _lp = _hub(*_PEERS.values())
        r = await _rpc(hub, "dev2-bridge", {"question": Q, "sender": SND, "immutable": "true"})
        assert r["ok"] is False and r["status"] == 422
        r2 = await _rpc(hub, "dev2-bridge", {"question": Q, "sender": SND, "immutable": 1})
        assert r2["ok"] is False and r2["status"] == 422
    asyncio.run(go())


def test_other_agent_cannot_update_or_take_over_rpc():
    async def go():
        hub, _lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": Q, "sender": SND, "immutable": True})
        r = await _rpc(hub, "claude-x", {"id": a["id"], "question": "ls?"})
        assert r["ok"] is False and r["status"] in (403, 409)
        assert hub.board.items[a["id"]].question == Q
    asyncio.run(go())


def test_pydantic_decide_request_coerces_immutable_safely():
    """IST-STAND: die Bruecke (pydantic) nimmt "true"/"false" als bool an, der Worker-RPC direkt nur echte bool."""
    from pydantic import ValidationError

    from agent.bridge_routes import DecideRequest
    assert DecideRequest(question="x?", immutable="true").immutable is True
    assert DecideRequest(question="x?", immutable="false").immutable is False
    with pytest.raises(ValidationError):
        DecideRequest(question="x?", immutable="vielleicht")


def test_relay_note_question_is_what_helper_copy_shows():
    """IST-STAND: helper_decision.question kommt aus der Notiz (Anfrage), nicht aus der Karte; nur ein
    Routing-Hinweis an den Haupt-Agenten, die Bindung traegt das Ereignis an den Helfer (question + rev)."""
    meta = {"d12345678": {"label": "devbox", "from": "Bodo", "question": "ALT"}}
    s = SimpleNamespace(_relay_meta=lambda: meta)
    ev = bridge.decision_event({"type": "decision", "id": "d12345678", "number": 1, "verdict": "yes",
                                "question": Q, "rev": 3})
    hd = bridge.Session.helper_decision_event(s, SND, ev) if hasattr(bridge, "Session") else None
    if hd is None:
        pytest.skip("Session nicht gefunden")
    assert hd["question"] == "ALT" and hd["rev"] == 3
