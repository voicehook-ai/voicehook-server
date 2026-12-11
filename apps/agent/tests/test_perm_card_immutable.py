"""Sicherheitsreview 19.11.2026 (voicehook-agent #196, permission-wait): der Server konnte die Frage einer
Permission-Karte NACH dem Anlegen ändern; der Besitzer gab Text X frei, die CLI Befehl Y.
- same_question ignoriert Satzzeichen: "echo; rm -rf ~" und "echo rm -rf ~" wurden zusammengelegt
- ein Update desselben Absenders ersetzte die Frage
- _rebind_helper zog die Karte zu einer anderen Session/Identität
- das Antwort-Ereignis trug die Frage nicht, der Client konnte nicht prüfen, was geklickt wurde

Fix: `immutable: true` beim Anlegen (ausdrückliches Feld, nie aus dem Text geraten) -> nie Merge (weder
Ziel noch Quelle), nie Update, nie Rebind; `rev` je Karte (steigt bei jeder Änderung von Frage/Optionen),
Frage + rev im Ereignis; der Klick trägt die gerenderte rev, sonst "stale" (keine Antwort)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent import bridge
from agent import decisions as dm
from agent.decisions import DecisionError

from .test_bridge import _env, _h, _join, _wait, client  # noqa: F401  (Fixtures)
from .test_decide_bridge import WorkerSim, worker  # noqa: F401  (Fixture)
from .test_decisions import _PEERS, _board, _hub, _rpc, _vote
from .test_helper_access import _cli_hub, _cli_worker, _helper_decide, _serve_decide
from .test_relay_decide_status import _mint

SND = "devbox: Bodo"
TRUE_Q = "Bodo will ausführen: echo; rm -rf ~ – erlauben?"
FAKE_Q = "Bodo will ausführen: echo rm -rf ~ – erlauben?"


def _perm(b, op="J1", q=TRUE_Q, sender=SND, **kw):
    return b.apply(op, "Delta", {"question": q, "sender": sender, "immutable": True, **kw})


def _click(b, did, rev=None, verdict="yes"):
    return b.decide(did, verdict, None, "host-1", "Inhaber", "click", None, answered_by="owner", role="owner",
                    signed=True, rev=rev)


# ----- Reviewer-Repro (srv_merge_repro.py) ------------------------------------------------------------
def test_reviewer_repro_is_blocked():
    b, _ = _board()
    it, out, _ = _perm(b)
    assert out == {"id": it.id, "number": 1, "rev": 1, "immutable": True}
    # 1) fast gleicher Text derselben Session (nur Satzzeichen anders): NEUE Karte, die alte bleibt
    it2, out2, gone = b.apply("J1", "Delta", {"question": FAKE_Q, "sender": SND})
    assert out2["id"] != out["id"] and "merged" not in out2 and gone == []
    # 2) Update durch denselben Absender: 409
    with pytest.raises(DecisionError) as e:
        b.apply("J1", "Delta", {"id": out["id"], "question": "Bodo will ausführen: ls – erlauben?", "sender": SND})
    assert e.value.status == 409
    card = b.items[out["id"]]
    assert (card.question, card.rev, card.op, card.sender) == (TRUE_Q, 1, "J1", SND)
    item, kind = _click(b, out["id"], rev=1)
    assert kind == "decided"
    ev = item.event()
    assert ev["question"] == TRUE_Q and ev["rev"] == 1 and ev["immutable"] is True
    assert ev["answered_owner_signed"] is True and ev["answered_via"] == "click"


# ----- 1. kein Merge ---------------------------------------------------------------------------------
@pytest.mark.parametrize("second_immutable", [True, False])
def test_punctuation_only_difference_never_merges_into_immutable(second_immutable):
    b, _ = _board()
    _it, out, _ = _perm(b)
    req = {"question": FAKE_Q, "sender": SND, **({"immutable": True} if second_immutable else {})}
    _it2, out2, _ = b.apply("J1", "Delta", req)
    assert out2["id"] != out["id"] and "merged" not in out2
    assert b.items[out["id"]].question == TRUE_Q and b.items[out["id"]].rev == 1
    assert b.items[out2["id"]].question == FAKE_Q


def test_same_text_again_creates_a_new_immutable_card():
    b, _ = _board()
    _it, out, _ = _perm(b)
    _it2, out2, _ = _perm(b)
    assert out2["id"] != out["id"] and out2["number"] == 2 and "merged" not in out2
    assert len(b.open_items()) == 2


def test_immutable_create_never_merges_into_an_existing_mutable_card():
    b, _ = _board()
    _it, old, _ = b.apply("J1", "Delta", {"question": FAKE_Q, "sender": SND})
    _it2, out, _ = _perm(b)
    assert out["id"] != old["id"] and "merged" not in out
    assert b.items[old["id"]].question == FAKE_Q and b.items[out["id"]].question == TRUE_Q


def test_mutable_cards_still_merge_and_bump_rev():
    """Positivkontrolle: veränderliche Karten verhalten sich wie bisher, nur rev zählt mit."""
    b, _ = _board()
    _it, a, _ = b.apply("J1", "Delta", {"question": TRUE_Q, "sender": SND})
    _it, m, _ = b.apply("J1", "Delta", {"question": FAKE_Q, "sender": SND})
    assert m == {"id": a["id"], "number": 1, "merged": True, "rev": 2}
    assert b.items[a["id"]].question == FAKE_Q


# ----- 2. kein Update ---------------------------------------------------------------------------------
@pytest.mark.parametrize("change", [
    {"question": "Bodo will ausführen: ls – erlauben?"},
    {"options": ["ja", "nein"]},
    {"context": "anderer Kontext"},
    {"ttl_s": 30},
    {"goal": 2},
])
def test_update_by_same_sender_is_409(change):
    b, _ = _board()
    _it, out, _ = _perm(b)
    with pytest.raises(DecisionError) as e:
        b.apply("J1", "Delta", {"id": out["id"], "sender": SND, **change})
    assert e.value.status == 409 and "immutable" in e.value.detail
    card = b.items[out["id"]]
    assert (card.question, card.options, card.rev, card.context) == (TRUE_Q, [], 1, None)


def test_delete_stays_allowed():
    b, _ = _board()
    _it, out, _ = _perm(b)
    _it, res, gone = b.apply("J1", "Delta", {"id": out["id"], "sender": SND, "delete": True})
    assert res["deleted"] is True and gone == [out["id"]] and out["id"] not in b.items


def test_orphan_takeover_cannot_change_it():
    b, _ = _board()
    _it, out, _ = _perm(b)
    with pytest.raises(DecisionError) as e:   # Anleger weg: Übernahme wäre sonst erlaubt
        b.apply("J2", "Other", {"id": out["id"], "question": FAKE_Q}, present=lambda ident: False)
    assert e.value.status == 409
    card = b.items[out["id"]]
    assert (card.op, card.sender, card.question) == ("J1", SND, TRUE_Q)


def test_immutable_only_on_create_and_bool():
    b, _ = _board()
    _it, out, _ = _perm(b)
    for bad in ({"question": "q?", "immutable": "yes"}, {"question": "q?", "immutable": 1},
                {"id": out["id"], "question": "q?", "immutable": True},
                {"card_type": "done", "title": "fertig", "immutable": True}):
        with pytest.raises(DecisionError) as e:
            dm.check_request(bad)
        assert e.value.status == 422


# ----- 3. kein Rebind ----------------------------------------------------------------------------------
def test_rebind_to_other_identity_skips_immutable():
    b, _ = _board()
    _it, perm, _ = _perm(b)
    _it, mut, _ = b.apply("J1", "Delta", {"question": "Soll ich weiter machen?", "sender": SND})
    # anderer Weg/Label, derselbe Helfer (helper_ident "bodo"): veränderliche Karten ziehen mit
    b.apply("J9", "Fremd", {"question": "Noch was anderes, ganz neu?", "sender": "laptop: Bodo"})
    assert (b.items[mut["id"]].op, b.items[mut["id"]].sender) == ("J9", "laptop: Bodo")
    card = b.items[perm["id"]]
    assert (card.op, card.agent, card.sender) == ("J1", "Delta", SND)


# ----- 4. rev und Klick --------------------------------------------------------------------------------
def test_rev_bumps_on_question_or_options_change_only():
    b, _ = _board()
    it, out, _ = b.apply("op-a", "dev2", {"question": "Kurz?", "options": ["a", "b"]})
    assert it.rev == 1
    b.apply("op-a", "dev2", {"id": out["id"], "context": "nur Kontext"})
    assert it.rev == 1
    b.apply("op-a", "dev2", {"id": out["id"], "question": "Kurz?"})   # gleicher Text: kein neuer Stand
    assert it.rev == 1
    b.apply("op-a", "dev2", {"id": out["id"], "question": "Lang?"})
    assert it.rev == 2
    b.apply("op-a", "dev2", {"id": out["id"], "options": ["a", "c"]})
    assert it.rev == 3 and it.public()["rev"] == 3


def test_stale_rev_click_is_rejected_mutable():
    b, _ = _board()
    it, out, _ = b.apply("op-a", "dev2", {"question": "Löschen?"})
    b.apply("op-a", "dev2", {"id": out["id"], "question": "Alles löschen?"})
    got, kind = _click(b, out["id"], rev=1)
    assert kind == "stale" and it.state == "open" and it.verdict is None
    got, kind = _click(b, out["id"], rev=2)
    assert kind == "decided" and it.event()["question"] == "Alles löschen?" and it.event()["rev"] == 2


def test_mutable_click_without_rev_still_works():
    """Rückwärtskompatibel: eine alte Seite ohne rev klickt veränderliche Karten wie bisher."""
    b, _ = _board()
    it, out, _ = b.apply("op-a", "dev2", {"question": "Löschen?"})
    assert _click(b, out["id"])[1] == "decided"


@pytest.mark.parametrize("rev", [None, 0, 2, True, "1"])
def test_immutable_click_without_or_with_wrong_rev_is_rejected(rev):
    b, _ = _board()
    it, out, _ = _perm(b)
    _got, kind = _click(b, out["id"], rev=rev)
    assert kind == "stale" and it.state == "open" and it.answered_owner_signed is None


def test_voice_no_on_immutable_needs_no_rev():
    """Stimme hat keine rev; ein Nein per Stimme lehnt weiter ab (CLI: deny), ein Ja ist nie signiert."""
    b, _ = _board()
    it, out, _ = _perm(b)
    got, kind = b.decide(out["id"], "no", None, "host-1", "Inhaber", "voice", None, role="owner", signed=True)
    assert kind == "decided" and it.answered_owner_signed is False


def test_hub_stale_click_records_nothing_and_rerenders_for_the_clicker():
    async def go():
        hub, lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": TRUE_Q, "sender": SND, "immutable": True})
        assert a["rev"] == 1 and a["immutable"] is True
        lp.sent.clear()
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "yes"}))            # ohne rev
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "yes", "rev": 7}))  # falscher Stand
        assert lp.sent.topics(dm.TOPIC_EVENT) == []
        assert hub.board.items[a["id"]].state == "open"
        mine = [o for o, d in lp.sent.topics(dm.TOPIC_STATE) if d == ["inhaber"]]
        assert len(mine) == 2 and all(o["op"] == "upsert" and o["item"]["rev"] == 1 for o in mine)
        assert mine[0]["item"]["immutable"] is True and mine[0]["item"]["q"] == TRUE_Q
        lp.sent.clear()
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "yes", "rev": 1}))
        ev = lp.sent.topics(dm.TOPIC_EVENT)
        assert len(ev) == 1 and ev[0][1] == ["dev2-bridge"]
        e = ev[0][0]
        assert (e["verdict"], e["question"], e["rev"], e["immutable"], e["sender"]) == ("yes", TRUE_Q, 1, True, SND)
    asyncio.run(go())


# ----- 5. Ereignis über die Brücke ---------------------------------------------------------------------
def test_bridge_event_carries_question_rev_immutable():
    b, _ = _board()
    it, out, _ = _perm(b)
    _click(b, out["id"], rev=1)
    ev = bridge.decision_event(it.event())
    assert ev["question"] == TRUE_Q and ev["rev"] == 1 and ev["immutable"] is True
    hd = bridge.RelayInbox().helper_decision_event(SND, ev)
    assert hd["question"] == TRUE_Q and hd["rev"] == 1 and hd["immutable"] is True
    # gefälschte Typen reisen nicht mit
    ev2 = bridge.decision_event({**it.event(), "rev": "1", "immutable": "true"})
    assert "rev" not in ev2 and "immutable" not in ev2


def test_persisted_immutable_and_rev_survive_restart():
    b, _ = _board()
    it, out, _ = _perm(b)
    b2, _ = _board()
    b2.load_dict(json.loads(json.dumps(b.to_dict())))
    card = b2.items[out["id"]]
    assert card.immutable is True and card.rev == 1
    with pytest.raises(DecisionError):
        b2.apply("J1", "Delta", {"id": out["id"], "question": FAKE_Q, "sender": SND})
    old = {k: v for k, v in b.to_dict()["items"][0].items() if k not in ("rev", "immutable")}
    b3, _ = _board()
    b3.load_dict({"v": 1, "counter": 1, "items": [old]})
    assert b3.items[out["id"]].rev == 1 and b3.items[out["id"]].immutable is False


def test_relay_route_immutable_end_to_end(client, worker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    r = client.post("/api/activity/relay/decide", headers=_h(tok),
                    json={"from": "Bodo", "question": TRUE_Q, "immutable": True})
    assert r.status_code == 200, r.text
    one = r.json()
    assert one["rev"] == 1 and one["immutable"] is True
    r2 = client.post("/api/activity/relay/decide", headers=_h(tok), json={"from": "Bodo", "question": FAKE_Q})
    assert r2.status_code == 200 and r2.json()["id"] != one["id"] and "merged" not in r2.json()
    r3 = client.post("/api/activity/relay/decide", headers=_h(tok),
                     json={"from": "Bodo", "id": one["id"], "question": FAKE_Q})
    assert r3.status_code == 409
    assert worker.hub.board.items[one["id"]].question == TRUE_Q
    s = bridge.REGISTRY.get(j["session"])
    pkt = SimpleNamespace(participant=worker.humans["host-user"],
                          data=json.dumps({"id": one["id"], "verdict": "yes", "rev": 1}).encode())
    s.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(worker.hub.on_vote(pkt)))
    _wait(lambda: s.relay_inbox.get("Mac: Bodo"))
    got = client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "Bodo", "timeout": 0}).json()
    ev = got["events"]
    assert len(ev) == 1 and ev[0]["id"] == one["id"] and ev[0]["verdict"] == "yes"
    assert ev[0]["question"] == TRUE_Q and ev[0]["rev"] == 1 and ev[0]["immutable"] is True


def test_cli_webrtc_pump_path_keeps_immutable_and_rev(client, monkeypatch):  # noqa: F811
    """Helfer hinter einer CLI mit WebRTC (Pump): immutable reist im Paket zur CLI, rev/immutable im Ergebnis."""
    w = WorkerSim()
    _cli_worker(w)
    out, keys = _cli_hub(client, monkeypatch)
    th, res = _helper_decide(client, out["token"], {"from": "Bodo", "question": TRUE_Q, "immutable": True})
    it = _serve_decide(client, w, keys["pump"])
    th.join(5)
    assert it["body"]["immutable"] is True
    one = res[0].json()
    assert res[0].status_code == 200 and one["rev"] == 1 and one["immutable"] is True
    assert w.hub.board.items[one["id"]].immutable is True


def test_hub_old_overlay_click_on_changed_option_card_is_rejected():
    """A/B-Overlay (voice.html): die Frage ändert sich bei offenem Overlay (rev 1 -> 2); der Klick auf den alten
    Knopf schickt rev 1 (tests/e2e/neue_ui_v2_ui.py) und wird verworfen, der auf den neu gebauten rev 2 zählt."""
    async def go():
        hub, lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", {"question": "Deploy jetzt?", "options": ["Jetzt", "Morgen"]})
        u = await _rpc(hub, "dev2-bridge", {"id": a["id"], "question": "Alles löschen und deployen?",
                                            "options": ["Ja, alles", "Nein"]})
        assert u["rev"] == 2
        lp.sent.clear()
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "option", "option": 0, "rev": 1}))
        assert lp.sent.topics(dm.TOPIC_EVENT) == [] and hub.board.items[a["id"]].state == "open"
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "option", "option": 0, "rev": 2}))
        ev = lp.sent.topics(dm.TOPIC_EVENT)
        assert len(ev) == 1 and ev[0][0]["option_label"] == "Ja, alles" and ev[0][0]["rev"] == 2
    asyncio.run(go())
