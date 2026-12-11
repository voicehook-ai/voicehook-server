"""Live-Modus (Gemini Realtime) und ehrliche say-Ergebnisse (Vorfall 12.10., Raum 6WGA).

1. Brückensätze ("<Label> arbeitet dran.", "ist gerade beschäftigt") liefen im Live-Modus
   über session.say; das Realtime-Modell hat kein TTS, livekit warf "without a TTS model",
   der Nutzer hörte nichts. Jetzt: generate_reply mit wörtlicher Anweisung (relay.live_say).
2. say_status bzw. das say-Ergebnis (REST, MCP) sagt im Live-Modus verbatim false,
   mode live_paraphrase: die Stimme formuliert selbst.
3. Kontingent aus (CallGuard): offene says enden als dropped, spoken false, reason quota,
   statt mit der Session stumm zu verschwinden.
Nur Fakes, keine echten Calls, kein Gemini, kein TTS.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from agent.relay import QUOTA, TOPIC_SAY_STATUS
from agent.tests.test_address_priority import _world
from agent.tests.test_multi_operator import CL, DS, _build, _drain, _pkt, _pub

NO_TTS = "trying to generate speech from text without a TTS model or a RealtimeSession that supports say()"


def _live_session(session) -> list[str]:  # noqa: ANN001
    """Wie livekit mit RealtimeModel: say() wirft, generate_reply nimmt Anweisungen."""
    replies: list[str] = []

    def _say(*_a, **_k):  # noqa: ANN002, ANN003
        raise RuntimeError(NO_TTS)

    def _gen(instructions: str = "", user_input: str = "", allow_interruptions: bool = True, **_k):  # noqa: ANN003
        replies.append(instructions or user_input)
        return SimpleNamespace(add_done_callback=lambda cb: None, done=lambda: False)

    session.say = _say
    session.generate_reply = _gen
    return replies


async def _setup_live(monkeypatch):  # noqa: ANN001, ANN202
    from agent import relay as rl
    monkeypatch.setattr(rl, "NOT_LISTENING_S", 0.1)
    monkeypatch.setattr(rl, "WORKING_ACK_S", 0.1)
    session, agent, room, h = _world(live=True)
    replies = _live_session(session)
    await h.on_agent_presence(True, "Claude", None, operators=[CL, DS])
    return session, agent, h, replies


async def test_live_working_bridge_speaks_via_realtime(monkeypatch, caplog):
    """Turn abgeholt, Agent still: im Live-Modus kommt der Brückensatz über generate_reply."""
    session, agent, h, replies = await _setup_live(monkeypatch)
    agent.delta_fresh_update = lambda op: None
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))
    agent.operator_address_turn("Claude, mach bitte den Deploy")
    await asyncio.sleep(0.25)
    assert any(r.endswith("«Claude arbeitet dran.»") for r in replies), replies
    assert "say fehlgeschlagen" not in caplog.text


async def test_live_busy_bridge_speaks_via_realtime(monkeypatch, caplog):
    """Agent hört nicht zu (steckt in Tools): Delta überbrückt auch live hörbar."""
    from agent.alive import busy_sentence
    session, agent, h, replies = await _setup_live(monkeypatch)
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 30}))
    agent.operator_address_turn("Claude, wie weit bist du?")
    await asyncio.sleep(0.25)
    assert any(r.endswith(f"«{busy_sentence('Claude')}»") for r in replies), replies
    assert "say fehlgeschlagen" not in caplog.text


async def test_live_say_status_says_paraphrase_not_verbatim():
    session, _a, room, h = _build(live=True)
    _live_session(session)
    await h.on_say(_pkt(CL, {"text": "Der Deploy ist durch.", "seq": 1}))
    await _drain()
    st = [p for p, _d in _pub(room, TOPIC_SAY_STATUS)]
    assert st and all(p["verbatim"] is False and p["mode"] == "live_paraphrase" for p in st), st


async def test_normal_say_status_unchanged():
    _s, _a, room, h = _build()
    await h.on_say(_pkt(CL, {"text": "Der Deploy ist durch.", "seq": 1}))
    await _drain()
    st = [p for p, _d in _pub(room, TOPIC_SAY_STATUS)]
    assert st and all("verbatim" not in p and "mode" not in p for p in st), st


async def test_quota_drop_marks_running_and_queued_says(caplog):
    session, _a, room, h = _build()
    await h.on_say(_pkt(CL, {"text": "Erster Satz, läuft gerade.", "seq": 1}))
    await h.on_say(_pkt(CL, {"text": "Zweiter Satz, wartet.", "seq": 2}))
    await _drain()
    assert h.quota_drop("free_limit") == 2
    await _drain()
    dropped = [p for p, _d in _pub(room, TOPIC_SAY_STATUS) if p["state"] == "dropped"]
    assert sorted(p["seq"] for p in dropped) == [1, 2]
    assert all(p["reason"] == QUOTA and p["spoken"] is False and p["quota"] == "free_limit"
               for p in dropped)
    assert session.said == ["Erster Satz, läuft gerade."]  # der zweite kam nie in die Session
    assert "Kontingent aus (free_limit): 2 Aussagen verworfen" in caplog.text
    assert "Zweiter Satz" not in caplog.text  # nur Metadaten im Log


async def test_call_guard_quota_end_calls_on_quota_before_announce():
    from agent.tests.test_call_guard import FakeCtx, FakeRoom, FakeSession
    from agent.worker import CallGuard

    order: list[str] = []
    session = FakeSession()
    orig = session.say
    session.say = lambda text, **k: (order.append("announce"), orig(text, **k))[1]
    guard = CallGuard(FakeCtx(FakeRoom()), session, max_seconds=None, idle_seconds=60,
                      on_quota=lambda why: order.append(f"quota:{why}"))
    await guard.end("wallet_empty", delete_room=True, announce="Guthaben aus.")
    assert order == ["quota:wallet_empty", "announce"]


async def test_call_guard_other_end_no_quota():
    from agent.tests.test_call_guard import FakeCtx, FakeRoom, FakeSession
    from agent.worker import CallGuard

    seen: list[str] = []
    guard = CallGuard(FakeCtx(FakeRoom()), FakeSession(), max_seconds=None, idle_seconds=60,
                      on_quota=seen.append)
    await guard.end("idle_timeout", delete_room=True)
    assert seen == []
