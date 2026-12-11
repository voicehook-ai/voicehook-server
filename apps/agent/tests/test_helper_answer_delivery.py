"""Verlässliche Zustellung der Kartenantworten + sichtbare Quittung je Karte (Inhaber Karte 9,
23.10.2026). Eine Helfer-Karte wird beantwortet; die Antwort landet in der Inbox des
antwortenden Helfers (relay/next) UND als Kopie beim Router. Sobald der Helfer sie über
relay/next konsumiert und quittiert (POST /api/activity/relay/ack bzw. TOPIC_ACK), setzt der
Worker Item.delivered und spiegelt es an die Menschen: die Karte zeigt "beim Helfer angekommen".
Haupt-Agent-Karten (sender None) tragen nie ein delivered-Feld und werden vom Ack nie berührt.

Positivkontrolle: auf origin/main rot (kein delivered, keine relay/ack-Route, kein on_ack)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agent import bridge, decisions
from agent.decisions import Board, Hub

from .test_bridge import FakeRoom, _env, _h, _join, _wait, client  # noqa: F401  (Fixtures)
from .test_decide_bridge import _vote, worker  # noqa: F401  (Fixture)


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)
    monkeypatch.setattr(bridge, "ACTIVITY_PUBLISH_S", 0)


def _mint(c, j, label="Mac") -> str:  # noqa: ANN001
    r = c.post("/api/bridge/activity/relay-token", headers=_h(j["session"]), json={"label": label})
    assert r.status_code == 200, r.text
    return r.json()["token"]


# ---- Einheit: Board.public / Hub.on_ack -------------------------------------------------- #
def test_helper_card_public_carries_delivered_only_once_decided_and_only_for_helpers():
    b = Board()
    it, _, _ = b.apply("op1", "dev2", {"question": "Deploy?", "sender": "Mac: A"})
    assert "delivered" not in it.public()                    # offen: kein Signal
    b.decide(it.id, "yes", None, "h1", "Inhaber", "click")
    assert it.public()["delivered"] is False                 # beantwortet, noch nicht angekommen
    it.delivered = True
    assert it.public()["delivered"] is True
    main, _, _ = b.apply("op1", "dev2", {"question": "Haupt?"})   # Haupt-Agent-Karte
    b.decide(main.id, "no", None, "h1", "Inhaber", "click")
    assert "delivered" not in main.public()                  # sender None: nie ein delivered-Feld


@pytest.mark.asyncio
async def test_on_ack_marks_delivered_broadcasts_and_is_idempotent():
    sent = []

    async def publish(payload, topic="", reliable=True, destination_identities=None):  # noqa: ANN001
        sent.append((topic, json.loads(payload.decode()), destination_identities))
    lp = SimpleNamespace(identity="voice-ai", publish_data=publish)
    op = SimpleNamespace(identity="op1", name="dev2", attributes={"vh.role": "agent", "vh.name": "dev2"})
    human = SimpleNamespace(identity="h1", name="Inhaber", attributes={})
    room = SimpleNamespace(local_participant=lp, remote_participants={"op1": op, "h1": human})
    hub = Hub(room, is_human=lambda p: not p.attributes, is_operator=lambda p: bool(p.attributes),
              human_label=lambda p: p.name, agent_label=lambda p: p.attributes["vh.name"])
    it, _, _ = hub.board.apply("op1", "dev2", {"question": "Q?", "sender": "Mac: A"})
    hub.board.decide(it.id, "yes", None, "h1", "Inhaber", "click")
    main, _, _ = hub.board.apply("op1", "dev2", {"question": "Haupt?"})
    hub.board.decide(main.id, "no", None, "h1", "Inhaber", "click")
    sent.clear()
    # Quittung des richtigen Helfers für die richtige Karte
    hub.on_ack("Mac: A", [it.id, main.id, "d00000000"])
    await _drain(hub)
    assert it.delivered is True
    assert main.delivered is False   # Haupt-Agent-Karte (sender None) nie berührt
    states = [o for t, o, _ in sent if t == decisions.TOPIC_STATE and o.get("op") == "upsert"]
    assert states and states[-1]["item"]["id"] == it.id and states[-1]["item"]["delivered"] is True
    # idempotent: zweite Quittung tut nichts
    sent.clear()
    hub.on_ack("Mac: A", [it.id])
    await _drain(hub)
    assert [o for t, o, _ in sent if t == decisions.TOPIC_STATE] == []
    # ein anderer Helfer quittiert nicht für fremde Karten
    other, _, _ = hub.board.apply("op1", "dev2", {"question": "Q2?", "sender": "Mac: B"})
    hub.board.decide(other.id, "yes", None, "h1", "Inhaber", "click")
    hub.on_ack("Mac: A", [other.id])
    await _drain(hub)
    assert other.delivered is False
    # Haupt-Agent quittiert die eigene Karte selbst (sender = eigene Identität, Team 06.11.)
    hub.on_ack("op2", [main.id], op="op2")                 # fremder Agent: nichts
    await _drain(hub)
    assert main.delivered is False
    hub.on_ack("op1", [main.id], op="op1")
    await _drain(hub)
    assert main.delivered is True and main.public()["delivered"] is True


async def _drain(hub) -> None:  # noqa: ANN001
    import asyncio
    for _ in range(5):
        await asyncio.sleep(0)
        if not hub._tasks:
            break


# ---- E2E über HTTP: decide -> vote -> next -> ack -> delivered -------------------------- #
def test_full_delivery_receipt_roundtrip(client, worker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    s = bridge.REGISTRY.get(j["session"])
    one = client.post("/api/activity/relay/decide", headers=_h(tok),
                      json={"from": "Produkt To-dos", "question": "Deploy?"}).json()
    did = one["id"]
    it = worker.hub.board.items[did]
    assert it.sender == "Mac: Produkt To-dos"
    # Mensch antwortet -> Kopie beim Router UND in der Helfer-Inbox, Karte noch nicht angekommen
    _vote(worker, s, did, "yes")
    _wait(lambda: s.relay_inbox.get("Mac: Produkt To-dos"))
    assert it.public()["delivered"] is False
    nrouter = client.get("/api/bridge/next?timeout=2", headers=_h(j["session"])).json()
    assert nrouter["type"] == "helper_decision" and nrouter["id"] == did   # Router-Kopie
    # Helfer konsumiert die Antwort
    got = client.get("/api/activity/relay/next", headers=_h(tok),
                     params={"from": "Produkt To-dos", "timeout": 0}).json()
    assert got["events"] and got["events"][0]["verdict"] == "yes"
    # Helfer quittiert -> die Session publiziert operator.decision_ack an den Worker (TOPIC_ACK)
    ack = client.post("/api/activity/relay/ack", headers=_h(tok),
                      json={"from": "Produkt To-dos", "ids": [did]})
    assert ack.status_code == 200 and ack.json() == {"ok": True, "acked": 1}
    pub = _wait_pub(s, decisions.TOPIC_ACK)
    assert pub == {"sender": "Mac: Produkt To-dos", "ids": [did]}
    # Worker empfängt das Paket (sein _on_data ruft on_ack) -> delivered, Karte "angekommen".
    # Auf dem Loop des Workers, damit der TOPIC_STATE-Broadcast wirklich läuft (wie _vote).
    s.loop.call_soon_threadsafe(lambda: worker.hub.on_ack(pub["sender"], pub["ids"]))
    _wait(lambda: worker.hub.board.items[did].delivered)
    assert worker.hub.board.items[did].public()["delivered"] is True


def _wait_pub(s, topic: str) -> dict:  # noqa: ANN001
    """Das zuletzt von der Session publizierte Paket des Topics (FakeLocal.published)."""
    _wait(lambda: any(t == topic for t, _ in s.room.local_participant.published))
    return next(p for t, p in reversed(s.room.local_participant.published) if t == topic)


def test_ack_requires_from_and_ignores_unknown_ids(client, worker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    assert client.post("/api/activity/relay/ack", headers=_h(tok),
                       json={"ids": ["d00000000"]}).status_code == 422        # from fehlt
    r = client.post("/api/activity/relay/ack", headers=_h(tok),
                    json={"from": "Produkt To-dos", "ids": ["d00000000"]})
    assert r.status_code == 200 and r.json()["acked"] == 1                     # unbekannte id: still
    assert client.post("/api/activity/relay/ack", json={"from": "A", "ids": ["x"]}).status_code == 401


def test_fetch_alone_acks_so_answered_card_clears(client, worker):  # noqa: F811
    """Produktentscheidung 29.10.: beantwortete Karten blieben stehen, weil nach relay/next nie ein relay/ack kam
    (MCP helper_next, CLI ohne Hook-Lauf; Box-Log: 2281 next, 0 ack). Abholen allein quittiert jetzt.
    Positivkontrolle: vor dem Abholen kein Ack-Paket, Antwort nicht verloren (steht in events)."""
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    s = bridge.REGISTRY.get(j["session"])
    did = client.post("/api/activity/relay/decide", headers=_h(tok),
                      json={"from": "Tradingbot", "question": "Weiter?"}).json()["id"]
    _vote(worker, s, did, "yes")
    _wait(lambda: s.relay_inbox.get("Mac: Tradingbot"))
    assert not any(t == decisions.TOPIC_ACK for t, _ in s.room.local_participant.published)   # Positivkontrolle
    got = client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "Tradingbot", "timeout": 0}).json()
    assert [e["id"] for e in got["events"]] == [did] and got["events"][0]["verdict"] == "yes"
    pub = _wait_pub(s, decisions.TOPIC_ACK)
    assert pub == {"sender": "Mac: Tradingbot", "ids": [did]}
    s.loop.call_soon_threadsafe(lambda: worker.hub.on_ack(pub["sender"], pub["ids"]))
    _wait(lambda: worker.hub.board.items[did].delivered)
    # ein leeres Abholen quittiert nichts
    n = sum(1 for t, _ in s.room.local_participant.published if t == decisions.TOPIC_ACK)
    client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "Tradingbot", "timeout": 0})
    assert sum(1 for t, _ in s.room.local_participant.published if t == decisions.TOPIC_ACK) == n
