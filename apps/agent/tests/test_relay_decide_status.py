"""Helfer-Sessions über den Activity-Relay (Produktentscheidung 19.10.2026): Entscheidungsfragen mit
eigenem Absender (sender) aufs Decision Board, Antwort zurück an die fragende Helfer-Session
(GET /api/activity/relay/next), und ein eigenes Status-Board je Helfer (operator.status mit sub).
Positivkontrolle: auf origin/main rot (sender/sub, Routen relay/decide|status|next fehlen)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent import board as board_mod
from agent import bridge, decisions
from agent.boardcache import BoardCache
from agent.decisions import Board, DecisionError
from agent.relay import RelayAgent

from .test_activity_attribution import LABELS, M, _three_ops
from .test_bridge import FakeRoom, _env, _h, _join, _wait, client  # noqa: F401  (Fixtures)
from .test_decide_bridge import _vote, worker  # noqa: F401  (Fixture)


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)
    monkeypatch.setattr(bridge, "ACTIVITY_PUBLISH_S", 0)


# ---- Vertrag A: decide mit sender (Worker) ------------------------------------------ #
def test_sender_is_checked_scrubbed_and_shown():
    b = Board()
    it, out, _ = b.apply("op1", "dev2", {"question": "Deploy?", "sender": "  Mac:   Produkt  To-dos "})
    assert it.sender == "Mac: Produkt To-dos" and it.public()["sender"] == "Mac: Produkt To-dos"
    it2, _, _ = b.apply("op1", "dev2", {"question": "x?", "sender": "Mac: ghp_abcdefghijklmnopqrst"})
    assert "ghp_" not in it2.sender and "[redacted]" in it2.sender
    for bad in ("", "   ", "x" * (decisions.SENDER_MAX + 1), 5):
        with pytest.raises(DecisionError) as e:
            b.apply("op1", "dev2", {"question": "q", "sender": bad})
        assert e.value.status == 422
    plain, _, _ = b.apply("op1", "dev2", {"question": "ohne"})
    assert plain.sender is None and "sender" not in plain.public()


def test_change_and_delete_only_same_identity_and_same_sender():
    b = Board()
    it, _, _ = b.apply("op1", "dev2", {"question": "Deploy?", "sender": "Mac: A"})
    for op, snd in (("op1", None), ("op1", "Mac: B"), ("op2", None)):
        req = {"id": it.id, "delete": True}
        if snd:
            req["sender"] = snd
        with pytest.raises(DecisionError) as e:
            b.apply(op, "x", req)
        assert e.value.status == 403
    main, _, _ = b.apply("op1", "dev2", {"question": "Haupt?"})
    with pytest.raises(DecisionError):
        b.apply("op1", "dev2", {"id": main.id, "delete": True, "sender": "Mac: A"})
    assert b.apply("op1", "x", {"id": it.id, "question": "Neu?", "sender": "Mac: A"})[0].question == "Neu?"
    # 21.10.: derselbe Helfer über einen anderen Haupt-Agenten-Weg (MCP -> CLI, neue op) bzw.
    # ein neues Credential (anderes Label) behält seine Fragen (test_helper_decision_owner.py)
    assert b.apply("op2", "x", {"id": it.id, "delete": True, "sender": "devbox: A"})[1]["deleted"]


def test_no_open_limit_per_identity_and_sender():
    b = Board()
    for i in range(12):
        b.apply("op1", "dev2", {"question": f"q{i}?", "sender": "Mac: A"})
    b.apply("op1", "dev2", {"question": "anderer Helfer", "sender": "Mac: B"})
    b.apply("op1", "dev2", {"question": "Agent selbst"})
    assert len(b.open_items()) == 14


def test_event_and_confirm_sentence_carry_sender(monkeypatch):
    from agent import lang as call_lang
    monkeypatch.setattr(call_lang, "_current", "de")
    b = Board()
    it, _, _ = b.apply("op1", "dev2", {"question": "Deploy?", "sender": "Mac: A"})
    got, kind = b.decide(it.id, "yes", None, "h1", "Inhaber", "click")
    assert kind == "decided" and got.event()["sender"] == "Mac: A"
    assert "Helfer A" in decisions.confirm_sentence(got)
    plain, _, _ = b.apply("op1", "dev2", {"question": "x?"})
    b.decide(plain.id, "no", None, "h1", "Inhaber", "click")
    assert "sender" not in plain.event() and "dev2" in decisions.confirm_sentence(plain)


@pytest.mark.asyncio
async def test_hub_rpc_sender_reaches_board_and_owner_event():
    sent = []

    async def publish(payload, topic="", reliable=True, destination_identities=None):  # noqa: ANN001
        sent.append((topic, json.loads(payload.decode()), destination_identities))
    lp = SimpleNamespace(identity="voice-ai", publish_data=publish)
    op = SimpleNamespace(identity="op1", name="dev2", attributes={"vh.role": "agent", "vh.name": "dev2"})
    human = SimpleNamespace(identity="h1", name="Inhaber", attributes={})
    room = SimpleNamespace(local_participant=lp, remote_participants={"op1": op, "h1": human})
    hub = decisions.Hub(room, is_human=lambda p: not p.attributes, is_operator=lambda p: bool(p.attributes),
                        human_label=lambda p: p.name, agent_label=lambda p: p.attributes["vh.name"])
    out = json.loads(await hub.rpc(SimpleNamespace(caller_identity="op1",
                                                   payload=json.dumps({"question": "Q?", "sender": "Mac: A"}))))
    assert out["ok"]
    state = [o for t, o, _ in sent if t == decisions.TOPIC_STATE]
    assert state[-1]["item"]["sender"] == "Mac: A"
    pkt = SimpleNamespace(participant=human, data=json.dumps({"id": out["id"], "verdict": "yes"}).encode())
    await hub.on_vote(pkt)
    ev = [o for t, o, d in sent if t == decisions.TOPIC_EVENT]
    assert ev and ev[-1]["sender"] == "Mac: A"


# ---- Vertrag A: operator.status mit sub ------------------------------------------------ #
def test_board_sub_normalized():
    assert board_mod.board_sub({"sub": "  Mac:  A "}) == "Mac: A"
    assert board_mod.board_sub({"doing": "x"}) is None
    assert "[redacted]" in board_mod.board_sub({"sub": "Mac: token=abcdef"})
    for bad in ("", " ", "x" * (board_mod.SUB_MAX + 1), 3):
        assert board_mod.board_sub({"sub": bad}) is False


def test_boardcache_keeps_main_and_sub_board_apart():
    c = BoardCache()
    c.note("operator.status", "op1", json.dumps({"doing": "Haupt"}).encode())
    c.note("operator.status", "op1", json.dumps({"doing": "Helfer", "sub": "Mac: A"}).encode())
    got = [json.loads(p) for t, p in c.replay() if t == "operator.status"]
    assert {g.get("sub") for g in got} == {None, "Mac: A"}
    c.note("operator.status", "op1", json.dumps({"sub": "Mac: A", "doing": "", "open": [], "done": []}).encode())
    got = [json.loads(p) for t, p in c.replay() if t == "operator.status"]
    assert [g.get("doing") for g in got] == ["Haupt"]   # leeres Helfer-Board: Karte weg


@pytest.mark.asyncio
async def test_relay_instructions_list_helper_board_and_keep_main_board(monkeypatch):
    from agent import lang as call_lang
    monkeypatch.setattr(call_lang, "_current", "de")
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _three_ops(agent)

    def pkt(b):  # noqa: ANN001, ANN202
        return SimpleNamespace(data=json.dumps(b).encode(), participant=SimpleNamespace(identity=M))
    await h.on_status(pkt({"doing": "Haupt-Task baut", "open": [], "done": []}))
    clock.t += 30
    await h.on_status(pkt({"doing": "Ring-Test", "open": ["Review"], "done": [], "sub": "Mac: A"}))
    instr = agent.update_instructions.await_args.args[0]
    assert "Haupt-Task baut" in instr and "Ring-Test" in instr and "Helfer A" in instr
    assert LABELS[M] in instr
    clock.t += 30
    await h.on_status(pkt({"doing": "", "open": [], "done": [], "sub": "Mac: A"}))
    instr = agent.update_instructions.await_args.args[0]
    assert "Ring-Test" not in instr and "Haupt-Task baut" in instr


# ---- Vertrag B: HTTP ------------------------------------------------------------------- #
def _mint(c, j, label="Mac") -> str:  # noqa: ANN001
    r = c.post("/api/bridge/activity/relay-token", headers=_h(j["session"]), json={"label": label})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def test_relay_decide_roundtrip_answer_only_to_asking_helper(client, worker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    r = client.post("/api/activity/relay/decide", headers=_h(tok),
                    json={"from": "Produkt To-dos", "question": "Deploy?", "options": ["jetzt", "morgen"]})
    assert r.status_code == 200, r.text
    one = r.json()
    assert one.pop("warnings")  # warnings: context/faq fehlen (entrymeta.py, CLI 0.21.4)
    assert one == {"ok": True, "id": one["id"], "number": 1, "rev": 1}
    it = worker.hub.board.items[one["id"]]
    assert it.sender == "Mac: Produkt To-dos" and it.op == "dev2-bridge"
    # 422 ohne from, gleiche Fehlercodes wie /api/bridge/decide
    assert client.post("/api/activity/relay/decide", headers=_h(tok), json={"question": "q"}).status_code == 422
    assert client.post("/api/activity/relay/decide", headers=_h(tok),
                       json={"from": "x" * 41, "question": "q"}).status_code == 422
    assert client.post("/api/activity/relay/decide", headers=_h(tok),
                       json={"from": "B", "question": "x" * 161}).status_code == 422
    # anderer Helfer (from) darf die Frage nicht löschen; der Agent selbst auch nicht
    assert client.post("/api/activity/relay/decide", headers=_h(tok),
                       json={"from": "Andere", "id": one["id"], "delete": True}).status_code == 403
    assert client.post("/api/bridge/decide", headers=_h(j["session"]),
                       json={"id": one["id"], "delete": True}).status_code == 403
    s = bridge.REGISTRY.get(j["session"])
    _vote(worker, s, one["id"], "option", 1)
    _wait(lambda: s.relay_inbox.get("Mac: Produkt To-dos"))
    # nicht im eigenen next der Besitzer-Session
    n = client.get("/api/bridge/next?timeout=0.3", headers=_h(j["session"])).json()
    assert n["type"] != "decision"
    other = client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "Andere", "timeout": 0}).json()
    assert other == {"events": []}
    got = client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "Produkt To-dos", "timeout": 0}).json()
    ev = got["events"]
    assert len(ev) == 1 and {k: ev[0][k] for k in ("type", "id", "number", "verdict", "option", "by")} == {
        "type": "decision", "id": one["id"], "number": 1, "verdict": "option", "option": 1, "by": "Inhaber"}
    again = client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "Produkt To-dos", "timeout": 0})
    assert again.json() == {"events": []}
    assert client.get("/api/activity/relay/next", headers=_h(tok), params={"timeout": 0}).status_code == 422


def test_relay_next_waits_for_answer(client, worker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    one = client.post("/api/activity/relay/decide", headers=_h(tok), json={"from": "A", "question": "Q?"}).json()
    s = bridge.REGISTRY.get(j["session"])
    s.loop.call_later(0.3, lambda: asyncio.ensure_future(worker.hub.on_vote(SimpleNamespace(
        participant=worker.humans["host-user"], data=json.dumps({"id": one["id"], "verdict": "yes"}).encode()))))
    got = client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "A", "timeout": 5}).json()
    assert got["events"] and got["events"][0]["verdict"] == "yes"


def test_relay_inbox_bounded(client, worker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    s = bridge.REGISTRY.get(j["session"])
    for i in range(bridge.RELAY_INBOX_MAX + 5):
        s.relay_inbox_put("Mac: A", {"type": "decision", "id": f"d{i:08x}"})
    assert len(s.relay_inbox["Mac: A"]) == bridge.RELAY_INBOX_MAX


def test_relay_status_publishes_sub_board_without_touching_main(client):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    s = bridge.REGISTRY.get(j["session"])
    seen_before = s.board_seen
    r = client.post("/api/activity/relay/status", headers=_h(tok),
                    json={"from": "Produkt To-dos", "doing": "Ring-Test", "open": ["Review"]})
    assert r.status_code == 200 and {k: v for k, v in r.json().items() if k != "warnings"} == {"ok": True}
    topic, payload = FakeRoom.instances[-1].local_participant.published[-1]
    assert topic == "operator.status" and payload["sub"] == "Mac: Produkt To-dos"
    assert payload["doing"] == "Ring-Test" and payload["open"] == ["Review"]
    assert s.board_seen == seen_before and s.board_doing is None   # Haupt-Board unberührt
    r = client.post("/api/activity/relay/status", headers=_h(tok), json={"from": "Produkt To-dos"})
    assert r.status_code == 200
    topic, payload = FakeRoom.instances[-1].local_participant.published[-1]
    assert payload == {"sub": "Mac: Produkt To-dos", "device": "Mac", "doing": "", "open": [], "done": []}
    assert client.post("/api/activity/relay/status", headers=_h(tok), json={"doing": "x"}).status_code == 422
    assert client.post("/api/activity/relay/status", json={"from": "A"}).status_code == 401


def test_relay_routes_rate_limited_per_token(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bridge, "ACTIVITY_LIMIT", 2)
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    codes = [client.post("/api/activity/relay/status", headers=_h(tok),
                         json={"from": "A", "doing": f"s{i}"}).status_code for i in range(3)]
    assert codes == [200, 200, 429]


# ---- Kopie an den Haupt-Agenten (Produktentscheidung 19.10.): next type helper_decision ------------- #
def test_helper_answer_copied_to_main_next_and_helper_inbox_unchanged(client, worker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    one = client.post("/api/activity/relay/decide", headers=_h(tok),
                      json={"from": "Produkt To-dos", "question": "Deploy  now?", "options": ["jetzt", "morgen"]}).json()
    s = bridge.REGISTRY.get(j["session"])
    _vote(worker, s, one["id"], "option", 1)
    _wait(lambda: s.relay_inbox.get("Mac: Produkt To-dos"))
    n = client.get("/api/bridge/next?timeout=2", headers=_h(j["session"])).json()
    assert {k: n.get(k) for k in ("type", "from", "label", "id", "number", "question", "verdict", "option", "by")} == {
        "type": "helper_decision", "from": "Produkt To-dos", "label": "Mac", "id": one["id"], "number": 1,
        "question": "Deploy now?", "verdict": "option", "option": 1, "by": "Inhaber"}
    assert "sender" not in n and "text" not in n
    # Helfer bekommt seine Antwort wie bisher (type decision)
    got = client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "Produkt To-dos", "timeout": 0}).json()
    assert [(e["type"], e["id"], e["option"]) for e in got["events"]] == [("decision", one["id"], 1)]
    # eigene Frage des Agenten bleibt type decision, ohne Kopie
    own = client.post("/api/bridge/decide", headers=_h(j["session"]), json={"question": "Eigene?"}).json()
    _vote(worker, s, own["id"], "yes")
    n2 = client.get("/api/bridge/next?timeout=2", headers=_h(j["session"])).json()
    assert n2["type"] == "decision" and n2["id"] == own["id"]
    assert client.get("/api/bridge/next?timeout=0.2", headers=_h(j["session"])).json()["type"] == "timeout"


def test_helper_answer_copy_on_sse_topic_for_cli_bridge_transport(client, worker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    one = client.post("/api/activity/relay/decide", headers=_h(tok), json={"from": "B", "question": "Name?"}).json()
    s = bridge.REGISTRY.get(j["session"])
    sent = []
    orig = s.broadcast
    s.broadcast = lambda ev: (sent.append(ev), orig(ev))[1]
    _vote(worker, s, one["id"], "no")
    n = client.get("/api/bridge/next?timeout=2", headers=_h(j["session"])).json()
    assert n["type"] == "helper_decision" and n["verdict"] == "no" and "option" not in n
    assert n["from"] == "B" and n["label"] == "Mac" and n["question"] == "Name?"
    hd = [e for e in sent if e.get("topic") == bridge.HELPER_DECISION_TOPIC]
    assert len(hd) == 1 and hd[0]["payload"]["type"] == "helper_decision" and hd[0]["payload"]["id"] == one["id"]


def test_helper_decision_event_fallback_without_note_and_meta_bounded():
    inbox = bridge.RelayInbox()
    ev = {"type": "decision", "id": "d0000aaaa", "number": 3, "verdict": "yes", "by": "Inhaber", "ts": 1.0}
    hd = inbox.helper_decision_event("devbox: Produkt To-dos", ev)
    assert (hd["label"], hd["from"], hd["question"], hd["verdict"], hd["number"]) == (
        "devbox", "Produkt To-dos", "", "yes", 3)
    other = inbox.helper_decision_event("devbox: A", {**ev, "verdict": "other", "text": "lieber Blau", "changed": True})
    assert other["text"] == "lieber Blau" and other["changed"] is True
    inbox.relay_note("d0000aaaa", "Mac: x", "Helfer: y", "Q?")   # Label/from mit ": " exakt aus der Notiz
    hd = inbox.helper_decision_event("Mac: x: Helfer: y", ev)
    assert (hd["label"], hd["from"], hd["question"]) == ("Mac: x", "Helfer: y", "Q?")
    inbox.relay_note("d0000aaaa", "Mac: x", "Helfer: y", None)   # Änderung ohne Frage behält sie
    assert inbox.helper_decision_event("s", ev)["question"] == "Q?"
    for i in range(bridge.RELAY_META_MAX + 5):
        inbox.relay_note(f"d{i:08x}", "L", "F", "q")
    assert len(inbox.relay_meta) == bridge.RELAY_META_MAX
    inbox.relay_forget(f"d{bridge.RELAY_META_MAX + 4:08x}")
    assert len(inbox.relay_meta) == bridge.RELAY_META_MAX - 1


# ---- Lesepfad GET /relay/status und clear (Watcher-Merge) ------------------------------ #
def _room_pkts():
    return FakeRoom.instances[-1].local_participant.published


def test_relay_status_read_returns_last_board_and_state(client):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    url = "/api/activity/relay/status"
    r = client.get(url, headers=_h(tok), params={"from": "Lesepfad Probe"})
    assert r.status_code == 200 and r.json() == {"board": None, "state": None}   # unbekannt
    client.post(url, headers=_h(tok), json={"from": "Lesepfad Probe", "doing": "Ring", "open": ["A"], "state": "arbeitet",
                                            "project": "voicehook"})
    got = client.get(url, headers=_h(tok), params={"from": "Lesepfad Probe"}).json()
    assert got["state"] == "arbeitet"
    assert got["board"]["doing"] == "Ring" and got["board"]["open"] == ["A"] and got["board"]["project"] == "voicehook"
    assert client.get(url, headers=_h(tok), params={"from": "Anderer"}).json() == {"board": None, "state": None}
    client.post("/api/activity/relay/state", headers=_h(tok), json={"from": "Lesepfad Probe", "state": "wartet"})
    assert client.get(url, headers=_h(tok), params={"from": "Lesepfad Probe"}).json()["state"] == "wartet"


def test_relay_status_read_auth_and_from_codes(client):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    url = "/api/activity/relay/status"
    assert client.get(url, params={"from": "A"}).status_code == 401
    assert client.get(url, headers=_h("kaputt"), params={"from": "A"}).status_code == 403
    assert client.get(url, headers=_h(tok)).status_code == 422
    assert client.get(url, headers=_h(tok), params={"from": "x" * 41}).status_code == 422


def test_relay_status_read_never_other_room(client):  # noqa: F811
    j1 = _join(client, name="dev2", identity="dev2-bridge")
    tok1 = _mint(client, j1)
    url = "/api/activity/relay/status"
    client.post(url, headers=_h(tok1), json={"from": "A", "doing": "geheim"})
    from agent import bridge_routes as br
    s1 = bridge.REGISTRY.get(j1["session"])
    assert (s1.room_name, "Mac: A") in br._HELPER_LAST
    # fremder Raum mit gleichem sub: Eintrag existiert, ist über das Token dieses Raums aber nie lesbar
    br._HELPER_LAST[("anderer-raum", "Mac: B")] = {"board": {"doing": "fremd", "open": [], "done": []}, "state": "frage"}
    try:
        got = client.get(url, headers=_h(tok1), params={"from": "B"}).json()
        assert got == {"board": None, "state": None}
    finally:
        br._HELPER_LAST.pop(("anderer-raum", "Mac: B"), None)


def test_relay_status_clear_removes_entry_state_and_page_pill(client):  # noqa: F811
    from agent import bridge_routes as br
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    s = bridge.REGISTRY.get(j["session"])
    url = "/api/activity/relay/status"
    client.post(url, headers=_h(tok), json={"from": "A", "doing": "x", "state": "arbeitet"})
    assert (s.room_name, "Mac: A") in br._HELPER_LAST
    r = client.post(url, headers=_h(tok), json={"from": "A", "clear": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    topic, payload = _room_pkts()[-1]
    assert topic == "operator.status"
    assert payload == {"sub": "Mac: A", "device": "Mac", "doing": "", "open": [], "done": [], "state": None}
    assert (s.room_name, "Mac: A") not in br._HELPER_LAST
    assert client.get(url, headers=_h(tok), params={"from": "A"}).json() == {"board": None, "state": None}
    # boardcache: Paket entfernt das Helfer-Board samt Zustand vollständig
    c = BoardCache()
    c.note("operator.status", "op1", json.dumps({"sub": "Mac: A", "doing": "x", "open": [], "done": [],
                                                  "state": "arbeitet"}).encode())
    assert [t for t, _ in c.replay() if t == "operator.status"]
    c.note("operator.status", "op1", json.dumps(payload).encode())
    assert [t for t, _ in c.replay() if t == "operator.status"] == []


def test_relay_status_clear_false_keeps_old_behavior(client):  # noqa: F811
    from agent import bridge_routes as br
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    s = bridge.REGISTRY.get(j["session"])
    url = "/api/activity/relay/status"
    client.post(url, headers=_h(tok), json={"from": "A", "doing": "x", "state": "wartet"})
    assert client.post(url, headers=_h(tok), json={"from": "A", "clear": False}).status_code == 200
    _t, payload = _room_pkts()[-1]
    assert payload == {"sub": "Mac: A", "device": "Mac", "doing": "", "open": [], "done": [], "state": "wartet"}   # Zustand bleibt
    assert (s.room_name, "Mac: A") in br._HELPER_LAST
