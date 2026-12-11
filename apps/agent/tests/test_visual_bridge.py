"""Bridge: POST /api/bridge/visual und say mit emotion/shape (vh.visual, visual.py)."""

from __future__ import annotations

from agent import bridge
from agent.tests.test_bridge import FakeRoom, _env, _h, _join, client  # noqa: F401  Fixtures

HOUSE = {"type": "polygon", "points": [[0.2, 0.9], [0.2, 0.5], [0.5, 0.2], [0.8, 0.5], [0.8, 0.9]],
         "closed": True, "label": "Haus"}


def _last(topic: str) -> dict:
    pub = [p for t, p in FakeRoom.instances[-1].local_participant.published if t == topic]
    return pub[-1]


def test_visual_publishes_operator_visual(client):  # noqa: F811
    j = _join(client)
    r = client.post("/api/bridge/visual", headers=_h(j["session"]), json={"shape": HOUSE, "emotion": "calm"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] and body["shape"]["type"] == "polygon" and body["emotion"]["label"] == "calm"
    p = _last("operator.visual")
    assert p["shape"]["label"] == "Haus" and p["shape"]["hold_ms"] == 2500
    assert "operator.visual" in bridge.SEND_TOPICS


def test_visual_rate_limit_and_validation(client):  # noqa: F811
    j = _join(client)
    h = _h(j["session"])
    assert client.post("/api/bridge/visual", headers=h, json={"shape": "check"}).status_code == 200
    r = client.post("/api/bridge/visual", headers=h, json={"shape": "loop"})
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"
    # nur Emotion: kein Rate-Limit für Formen
    assert client.post("/api/bridge/visual", headers=h, json={"emotion": "joy"}).status_code == 200
    r = client.post("/api/bridge/visual", headers=h, json={})
    assert r.status_code == 400 and r.json()["error"] == "invalid"
    r = client.post("/api/bridge/visual", headers=h, json={"shape": {"type": "path", "d": "A 1 1"}})
    assert r.status_code == 400 and r.json()["error"] == "invalid" and "invalid shape" in r.json()["detail"]
    r = client.post("/api/bridge/visual", headers=h, json={"emotion": "wut"})
    assert r.status_code == 400 and r.json()["error"] == "invalid"


def test_say_carries_emotion_and_shape(client):  # noqa: F811
    j = _join(client)
    r = client.post("/api/bridge/say", headers=_h(j["session"]),
                    json={"text": "So läuft das.", "emotion": {"label": "curious", "arousal": 0.4},
                          "shape": {"type": "path", "d": "M0.1 0.5 L0.9 0.5"}})
    assert r.status_code == 200
    p = _last("operator.say")
    assert p["text"] == "So läuft das." and p["emotion"]["label"] == "curious"
    assert p["shape"] == {"type": "path", "d": "M 0.1 0.5 L 0.9 0.5", "hold_ms": 2500}


def test_say_without_visual_unchanged(client):  # noqa: F811
    j = _join(client)
    client.post("/api/bridge/say", headers=_h(j["session"]), json={"text": "Hallo"})
    p = _last("operator.say")
    assert "emotion" not in p and "shape" not in p


# ----- Abgleich mit der CLI (voicehook-agent PR #42): genau diese Bodies ---------------------
CLI_BODIES = [
    {"shape": {"type": "preset", "name": "arrow_right", "hold_ms": 8000}},
    {"shape": {"type": "polygon", "points": [[0.2, 0.9], [0.2, 0.5], [0.5, 0.2], [0.8, 0.5], [0.8, 0.9]],
               "closed": True, "hold_ms": 8000, "label": "Haus"}, "emotion": "calm"},
    {"shape": {"type": "path", "d": "M0.1 0.8 Q0.5 0.1 0.9 0.8", "hold_ms": 3000},
     "emotion": {"label": "curious", "valence": 0.3, "arousal": 0.5}},
    {"shape": {"type": "multi", "label": "Heute zu morgen", "hold_ms": 4000, "items": [
        {"type": "polygon", "points": [[0.06, 0.32], [0.36, 0.32], [0.36, 0.68], [0.06, 0.68]], "closed": True},
        {"type": "path", "d": "M0.4 0.5 L0.6 0.5 M0.53 0.42 L0.6 0.5 L0.53 0.58"},
        {"type": "preset", "name": "check"}]}},
]


def test_cli_bodies_accepted_by_bridge(client, monkeypatch):  # noqa: F811
    import agent.visual as visual

    t = {"now": 1000.0}
    monkeypatch.setattr(visual.time, "monotonic", lambda: t["now"])
    j = _join(client)
    for body in CLI_BODIES:
        t["now"] += 2.5
        r = client.post("/api/bridge/visual", headers=_h(j["session"]), json=body)
        assert r.status_code == 200, (body, r.json())
        p = _last("operator.visual")
        assert p["shape"]["type"] == body["shape"]["type"]
        assert p["shape"]["hold_ms"] == body["shape"]["hold_ms"]
        assert p["shape"].get("label") == body["shape"].get("label")
        assert ("emotion" in p) == ("emotion" in body)
        t["now"] += 2.5
        r = client.post("/api/bridge/say", headers=_h(j["session"]), json={"text": "Schau.", **body})
        assert r.status_code == 200, (body, r.json())
        assert _last("operator.say")["shape"]["type"] == body["shape"]["type"]


async def test_cli_bodies_accepted_by_worker():
    """Dieselben Bodies auf dem Datenkanal (operator.visual, operator.say) -> vh.visual."""
    import asyncio

    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_say_queue import FakeSession
    from agent.tests.test_visual import _pkt, _room, _visuals

    t = {"now": 0.0}
    room = _room()
    h = build_relay_handlers(FakeSession(), RelayAgent(instructions="x", speakers=None), room=room,
                             say_quiet=0.0, clock=lambda: t["now"])
    for body in CLI_BODIES:
        t["now"] += 2.5
        await h.on_op_visual(_pkt("claude-1", body))
    t["now"] += 2.5
    await h.on_say(_pkt("claude-1", {"text": "Schau.", **CLI_BODIES[1]}))
    for _ in range(5):
        await asyncio.sleep(0)
    vis = _visuals(room)
    assert [v["shape"]["type"] for v in vis] == ["preset", "polygon", "path", "multi", "polygon"]
    assert vis[0]["shape"]["hold_ms"] == 8000 and vis[3]["shape"]["label"] == "Heute zu morgen"
    assert vis[1]["emotion"]["label"] == "calm" and vis[2]["emotion"]["arousal"] == 0.5
