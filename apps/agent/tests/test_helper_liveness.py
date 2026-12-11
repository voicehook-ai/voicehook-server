"""Helfer-Liveness (Produktentscheidung 26.10.2026): last_seen je Helfer, Detektor mit injizierbarer Uhr,
Warnung an die Seite (operator.status op helper_liveness) und Router-Ereignis helper_stale /
helper_fresh. Kein echtes Warten."""

from __future__ import annotations

import logging

import pytest

from agent import bridge
from agent import helper_liveness as hl
from agent.helper_liveness import Tracker

from .test_bridge import FakeRoom, _env, _h, _join, client  # noqa: F401  (Fixtures)
from .test_decide_bridge import worker  # noqa: F401
from .test_helper_answer_delivery import _mint

SND = "Mac: dev-x"


class Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture(autouse=True)
def _liveness_env(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_HELPER_STALE_S", raising=False)
    monkeypatch.delenv("VOICEHOOK_HELPER_ACK_STALE_S", raising=False)
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)


def _tr():
    c = Clock()
    return c, Tracker(clock=c)


def test_poller_that_stops_polling_goes_stale_with_no_poll():
    c, tr = _tr()
    tr.seen(SND, poll=True)
    c.t += hl.stale_s() - 1
    assert tr.check() == []
    c.t += 2
    ch = tr.check()
    assert len(ch) == 1 and ch[0].state == "stale" and ch[0].grund == "no_poll"
    assert ch[0].since == 1_000_000.0 and ch[0].helper == "dev-x"
    assert ch[0].page() == {"op": "helper_liveness", "helper": "dev-x", "id": "dev-x", "state": "stale",
                            "since": 1_000_000.0, "grund": "no_poll"}
    assert ch[0].router() == {"type": "helper_stale", "topic": "operator.helper_stale", "helper": "dev-x",
                              "since": 1_000_000.0, "grund": "no_poll"}
    assert tr.check() == []   # einmal gemeldet, nicht bei jedem Tick


def test_delivered_without_ack_goes_stale_no_ack_even_while_polling():
    c, tr = _tr()
    tr.seen(SND, poll=True)
    tr.delivered(SND, ["d1"])
    for _ in range(4):   # pollt weiter, ackt nie
        c.t += 20
        tr.seen(SND, poll=True)
    ch = tr.check()
    assert [(x.state, x.grund) for x in ch] == [("stale", "no_ack")]


def test_positive_control_polling_helper_stays_fresh_no_events():
    c, tr = _tr()
    for _ in range(40):
        c.t += 25
        tr.seen(SND, poll=True)
        tr.delivered(SND, ["d1"])
        c.t += 1
        tr.acked(SND, ["d1"])
        assert tr.check() == []


def test_non_poller_only_judged_by_ack():
    c, tr = _tr()
    tr.seen(SND)   # schreibt nur Board/Feed
    c.t += 10_000
    assert tr.check() == []


def test_recovery_is_immediate_and_clears():
    c, tr = _tr()
    tr.seen(SND, poll=True)
    c.t += hl.stale_s() + 1
    assert tr.check()[0].state == "stale"
    tr.seen(SND, poll=True)
    ch = tr.check()
    assert [(x.state, x.grund) for x in ch] == [("alive", None)]
    assert ch[0].router() == {"type": "helper_fresh", "topic": "operator.helper_fresh", "helper": "dev-x"}
    assert ch[0].page()["state"] == "alive"
    # no_ack-Recovery durch den ack
    tr.delivered(SND, ["d1"])
    c.t += hl.ack_stale_s() + 1
    tr.seen(SND, poll=True)
    assert tr.check()[0].grund == "no_ack"
    tr.acked(SND, ["d1"])
    assert tr.check()[0].state == "alive"


def test_stale_state_repeats_for_late_pages_without_router_event():
    c, tr = _tr()
    tr.seen(SND, poll=True)
    c.t += hl.stale_s() + 1
    tr.check()
    c.t += hl.REPEAT_S
    ch = tr.check()
    assert len(ch) == 1 and ch[0].repeat and ch[0].router() is None and ch[0].page()["state"] == "stale"


def test_thresholds_from_env(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_HELPER_STALE_S", "10")
    monkeypatch.setenv("VOICEHOOK_HELPER_ACK_STALE_S", "5")
    c, tr = _tr()
    tr.seen(SND, poll=True)
    c.t += 11
    assert tr.check()[0].grund == "no_poll"
    monkeypatch.setenv("VOICEHOOK_HELPER_STALE_S", "oops")
    assert hl.stale_s() == hl.STALE_S_DEFAULT


def test_log_has_no_content(caplog):
    c, tr = _tr()
    tr.seen("Mac: GEHEIMER-NAME", poll=True)
    tr.delivered("Mac: GEHEIMER-NAME", ["d-secret-id"])
    c.t += 1000
    with caplog.at_level(logging.DEBUG, logger="voicehook.helper_liveness"):
        tr.check()
        tr.seen("Mac: GEHEIMER-NAME", poll=True)
        tr.acked("Mac: GEHEIMER-NAME", ["d-secret-id"])
        tr.check()
    assert caplog.records
    txt = " ".join(r.getMessage() for r in caplog.records)
    assert "GEHEIMER" not in txt and "d-secret-id" not in txt


# ---- Server: Session emittiert Seite + Router-Ereignis --------------------------------- #
def test_session_emits_page_and_router_events(client):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    s = bridge.REGISTRY.get(j["session"])
    clk = Clock()
    s.relay_tracker().clock = clk
    r = client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "dev-x", "timeout": 0})
    assert r.status_code == 200
    s.relay_tracker().helpers["dev-x"].last_seen = clk.t   # Uhr des Tests
    client.portal.call(s.liveness_tick)
    pub = lambda: [p for t, p in s.room.local_participant.published if p.get("op") == "helper_liveness"]  # noqa: E731
    assert pub() == []   # frisch: nichts
    clk.t += hl.stale_s() + 1
    client.portal.call(s.liveness_tick)
    assert [p["state"] for p in pub()] == ["stale"] and pub()[0]["grund"] == "no_poll"
    ev = client.get("/api/bridge/next?timeout=2", headers=_h(j["session"])).json()
    assert ev["type"] == "helper_stale" and ev["helper"] == "dev-x" and ev["grund"] == "no_poll"
    # Recovery
    client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "dev-x", "timeout": 0})
    s.relay_tracker().helpers["dev-x"].last_seen = clk.t
    client.portal.call(s.liveness_tick)
    assert [p["state"] for p in pub()] == ["stale", "alive"]
    ev = client.get("/api/bridge/next?timeout=2", headers=_h(j["session"])).json()
    assert ev["type"] == "helper_fresh" and ev["helper"] == "dev-x"
    # Topic = Board
    assert {t for t, p in s.room.local_participant.published if p.get("op") == "helper_liveness"} == {"operator.status"}


def test_route_hooks_delivery_and_ack_tracked(client):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    s = bridge.REGISTRY.get(j["session"])
    clk = Clock()
    s.relay_tracker().clock = clk
    client.portal.call(lambda: s.relay_inbox_put(SND, {"type": "decision", "id": "d1", "verdict": "yes"}))
    got = client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "dev-x", "timeout": 0}).json()
    assert got["events"]
    h = s.relay_tracker().helpers["dev-x"]
    assert "d1" in h.unacked
    clk.t += hl.ack_stale_s() + 1
    client.portal.call(s.liveness_tick)
    ev = client.get("/api/bridge/next?timeout=2", headers=_h(j["session"])).json()
    assert ev["type"] == "helper_stale" and ev["grund"] == "no_ack"
    client.post("/api/activity/relay/ack", headers=_h(tok), json={"from": "dev-x", "ids": ["d1"]})
    assert not h.unacked


@pytest.mark.asyncio
async def test_hub_puts_liveness_into_pump():
    from agent.helper_hub import Hub

    hub = Hub("room-x", "op1")
    clk = Clock()
    hub.relay_tracker().clock = clk
    hub.relay_tracker().seen(SND, poll=True)
    clk.t += hl.stale_s() + 1
    await hub.liveness_tick()
    items = await hub.take(0)
    assert len(items) == 1 and items[0]["kind"] == "helper_liveness"
    assert items[0]["page"]["state"] == "stale" and items[0]["event"]["type"] == "helper_stale"
