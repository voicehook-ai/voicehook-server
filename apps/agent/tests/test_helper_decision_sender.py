"""Live-Bug 21.10.2026 (Call onyx-calm-lumen-G3AW): helper_decision kam beim Router als
from="Steuern" (#21) bzw. "Lager-Box" (#22) an, beide Sessions sagten "nicht von mir".

Befund (callstate + Log, nur Metadaten): #21 und #22 waren keine decide-Fragen der Helfer,
sondern automatisch erkannte Entwürfe (question_check.py) aus deren Status-Boards. Der
Absender stimmte (Zitat steht im Board "devbox: Steuern"), aber:
1. #21 ist ein Duplikat von #14 (gleiche Frage, gleicher Kontext, gleicher Helfer): der
   Router wechselte von Bridge auf CLI WebRTC (neue Identität), die Prüfung lief je
   (op, sender) und legte dieselbe Board-Zeile ein zweites Mal an.
2. Die Antwort trug weder die Frage noch "automatisch erkannt": weder der Router
   (helper_decision, question "") noch der Helfer konnten sie zuordnen.
3. Hinter einer CLI WebRTC kam die Rückfrage question_check nie beim Helfer an (pump/answer
   nahm nur decision an), also konnte er weder fragen noch "keine Frage" bestätigen.
Positivkontrolle: zwei Helfer mit gleichem Label, verschiedenem from, jede Antwort landet
nur beim richtigen."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from agent import bridge

from .test_bridge import _env, _h, _wait  # noqa: F401  (_env: Fixture)
from .test_decide_bridge import WorkerSim, _vote
from .test_helper_access import (  # noqa: F401  (Fixtures)
    CLI,
    _cli_hub,
    _cli_worker,
    _helper_decide,
    _iso,
    _pump,
    _serve_decide,
    client,
)
from .test_question_check import _peer, _setup

STEUERN = "devbox: Steuern"
LINE = "wartet auf deine Freigabe für die Steuer-Abgabe"


def _board(sub: str, doing: str) -> bytes:
    return json.dumps({"sub": sub, "doing": doing, "open": [], "done": []}).encode()


def _two_routers(x) -> None:  # noqa: ANN001
    """Router einmal als Bridge (dev2-bridge), dann als CLI WebRTC (andere Identität)."""
    x.hub.room.remote_participants["router-webrtc"] = _peer("router-webrtc", agent=True, name="Router")


# ---- 1. kein Duplikat nach Identitätswechsel des Routers ----------------------------- #
def test_same_helper_board_after_router_reconnect_is_not_drafted_twice():
    async def go():
        x = _setup()
        _two_routers(x)
        assert x.net.on_packet("operator.status", "dev2-bridge", _board(STEUERN, LINE)) == 1
        await x.net.drain()
        x.clock.t += 91
        assert await x.net.sweep() == 1
        (first,) = x.hub.board.items.values()
        assert first.auto and first.sender == STEUERN
        # Router verbindet sich neu (neue Identität), das Board des Helfers kommt wieder
        x.clock.t += 5
        x.net.on_packet("operator.status", "router-webrtc", _board(STEUERN, LINE))
        await x.net.drain()
        x.clock.t += 91
        await x.net.sweep()
        autos = [i for i in x.hub.board.items.values() if i.auto]
        assert len(autos) == 1, [(i.number, i.op) for i in autos]
        assert len(x.net.classify.calls) == 1
    asyncio.run(go())


def test_draft_with_same_helper_and_question_is_not_created_again_after_restart():
    """Auch ohne Gedächtnis der Prüfung (Worker-Neustart): dieselbe automatisch erkannte Frage
    desselben Helfers steht schon auf dem Board (offen oder beantwortet) -> kein zweiter Entwurf."""
    async def go():
        x = _setup()
        _two_routers(x)
        a = await x.hub.create_auto("dev2-bridge", STEUERN, "Freigabe für die Steuer-Abgabe?", "ctx")
        assert a is not None
        b = await x.hub.create_auto("router-webrtc", STEUERN, "Freigabe für die Steuer-Abgabe?", "ctx")
        assert b is None
        # anderer Helfer, gleiche Frage: eigener Entwurf
        c = await x.hub.create_auto("router-webrtc", "devbox: Lager-Box", "Freigabe für die Steuer-Abgabe?", "ctx")
        assert c is not None and c.sender == "devbox: Lager-Box"
    asyncio.run(go())


def test_open_decision_of_helper_counts_across_router_identities():
    async def go():
        x = _setup()
        _two_routers(x)
        await x.hub.create_auto("dev2-bridge", STEUERN, "Etwas anderes?", "ctx")
        assert x.net.on_packet("operator.status", "router-webrtc", _board(STEUERN, LINE)) == 0
        await x.net.drain()
        assert x.net.classify.calls == []
    asyncio.run(go())


# ---- 2. Antwort trägt Frage und "automatisch erkannt" -------------------------------- #
def test_auto_answer_carries_question_and_auto_to_helper_and_router_copy():
    async def go():
        x = _setup()
        it = await x.hub.create_auto("dev2-bridge", STEUERN, "Freigabe für die Steuer-Abgabe?", "ctx")
        it.state, it.verdict, it.by = "decided", "yes", "Inhaber"
        ev = it.event()
        assert ev["auto"] is True and ev["question"] == "Freigabe für die Steuer-Abgabe?"
        de = bridge.decision_event(ev)
        assert de["auto"] is True and de["question"] == "Freigabe für die Steuer-Abgabe?"
        hd = bridge.RelayInbox().helper_decision_event(STEUERN, de)
        assert (hd["from"], hd["label"], hd["question"], hd["auto"]) == (
            "Steuern", "devbox", "Freigabe für die Steuer-Abgabe?", True)
    asyncio.run(go())


def test_own_decide_answer_has_no_auto_but_the_question():
    async def go():
        x = _setup()
        it, _r, _g = x.hub.board.apply("dev2-bridge", "dev2", {"question": "Q?", "sender": STEUERN})
        it.state, it.verdict = "decided", "no"
        ev = it.event()
        # Sicherheitsreview 19.11.: die Frage reist immer mit (der Fragende prüft den beantworteten Text)
        assert "auto" not in ev and ev["question"] == "Q?" and ev["rev"] == 1
        hd = bridge.RelayInbox().helper_decision_event(STEUERN, bridge.decision_event(ev))
        assert "auto" not in hd
    asyncio.run(go())


# ---- 3. question_check erreicht den Helfer auch hinter CLI WebRTC -------------------- #
def test_cli_hub_forwards_question_check_to_helper_known_only_by_board(client, monkeypatch):  # noqa: F811
    out, keys = _cli_hub(client, monkeypatch, label="devbox")
    tok = out["token"]
    r = client.post("/api/activity/relay/status", headers=_h(tok), json={"from": "Steuern", "doing": LINE})
    assert r.status_code == 200, r.text
    assert any(i["kind"] == "status" for i in _pump(client, keys["pump"], 1))
    ev = {"type": "question_check", "id": "q1234abcd", "quote": LINE, "wait_s": 90,
          "text": "klingt nach einer Frage", "sender": STEUERN}
    ans = client.post("/api/helper/pump/answer", headers=_h(keys["pump"]), json={"sender": STEUERN, "event": ev})
    assert ans.status_code == 200, ans.text
    assert "helper_decision" not in ans.json()                     # keine Kopie: nur eine Rückfrage
    got = client.get("/api/activity/relay/next", headers=_h(tok),
                     params={"from": "Steuern", "timeout": 0}).json()["events"]
    assert [(e["type"], e["id"]) for e in got] == [("question_check", "q1234abcd")]
    assert client.get("/api/activity/relay/next", headers=_h(tok),
                      params={"from": "Lager-Box", "timeout": 0}).json() == {"events": []}


# ---- Positivkontrolle: zwei Helfer, gleiches Label, verschiedenes from ---------------- #
def test_two_helpers_same_label_each_answer_reaches_only_its_sender(client, monkeypatch):  # noqa: F811
    w = WorkerSim()
    _cli_worker(w)
    out, keys = _cli_hub(client, monkeypatch, label="devbox")
    tok = out["token"]
    ids = {}
    for frm, q in (("Steuern", "Abgabe heute?"), ("Lager-Box", "Box neu starten?")):
        th, res = _helper_decide(client, tok, {"from": frm, "question": q})
        _serve_decide(client, w, keys["pump"])
        th.join(5)
        ids[frm] = res[0].json()["id"]
    s = SimpleNamespace(loop=client.portal.call(asyncio.get_running_loop))
    copies = {}
    for frm, verdict in (("Lager-Box", "no"), ("Steuern", "yes")):
        n = len([x for x in w.sent if x[0] == "operator.decision"])
        _vote(w, s, ids[frm], verdict)
        _wait(lambda n=n: len([x for x in w.sent if x[0] == "operator.decision"]) > n)
        _t, ev, dest = [x for x in w.sent if x[0] == "operator.decision"][-1]
        assert dest == [CLI] and ev["sender"] == f"devbox: {frm}"
        ans = client.post("/api/helper/pump/answer", headers=_h(keys["pump"]),
                          json={"sender": ev["sender"], "event": ev})
        copies[frm] = ans.json()["helper_decision"]
    assert {f: (c["from"], c["label"], c["id"], c["verdict"]) for f, c in copies.items()} == {
        "Steuern": ("Steuern", "devbox", ids["Steuern"], "yes"),
        "Lager-Box": ("Lager-Box", "devbox", ids["Lager-Box"], "no")}
    for frm, verdict in (("Steuern", "yes"), ("Lager-Box", "no")):
        got = client.get("/api/activity/relay/next", headers=_h(tok),
                         params={"from": frm, "timeout": 0}).json()["events"]
        assert [(e["id"], e["verdict"]) for e in got] == [(ids[frm], verdict)]
