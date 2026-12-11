"""Stand veraltet (Stufe 3 A, Produktentscheidung 08.10.2026): Delta sagt bei einer Stand-Nachfrage
ehrlich, seit wann der Agent keinen Stand gemeldet hat, plus den letzten bekannten Stand.
Code entscheidet (stalestand.py, RelayAgent.llm_node), nie das Modell."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import Agent, llm

from agent import relay, stalestand
from agent.relay import (
    DEFAULT_PERSONA,
    TOPIC_ACTIVITY,
    TOPIC_STATUS,
    RelayAgent,
    build_relay_handlers,
)
from agent.stalestand import stale_minutes, stale_sentence, stale_visible_s
from agent.statustakt import TAKT_MARK


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _pkt(payload, topic=TOPIC_STATUS):
    return SimpleNamespace(topic=topic, data=json.dumps(payload).encode())


def _setup(live=False):
    clock = _Clock()
    if live:
        agent = MagicMock()
        agent.chat_ctx = llm.ChatContext.empty()

        async def _upd(ctx):
            agent.chat_ctx = ctx

        agent.update_chat_ctx = AsyncMock(side_effect=_upd)
    else:
        agent = RelayAgent(instructions=DEFAULT_PERSONA, speakers=None)
    agent.update_instructions = AsyncMock()
    session = MagicMock()
    room = SimpleNamespace(local_participant=SimpleNamespace(publish_data=AsyncMock()))
    h = build_relay_handlers(session, agent, room=room, clock=clock, live=live,
                             status_interval_s=0, activity_interval=0)
    return agent, h, session, room, clock


def _ctx(q: str):
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="system", content="KERN")
    ctx.add_message(role="user", content=q)
    return ctx


def _fake_llm(monkeypatch, seen: list):
    async def fake_llm_node(_agent, ctx, _tools, _ms):
        seen.append([getattr(i, "text_content", "") for i in ctx.items])
        yield "Vom Modell formuliert."

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)


async def _answer(agent, q: str) -> str:
    out = [c async for c in agent.llm_node(_ctx(q), [], None)]
    return "".join(c if isinstance(c, str) else (c.delta.content or "") for c in out)


# ----- Schwelle -------------------------------------------------------------------------
def test_threshold_default_180_env_and_off(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_STALE_VISIBLE_S", raising=False)
    assert stale_visible_s() == 180.0 == relay.BOARD_STALE_S
    for bad in ("-1", "abc", "nan"):
        monkeypatch.setenv("VOICEHOOK_STALE_VISIBLE_S", bad)
        assert stale_visible_s() == 180.0
    monkeypatch.setenv("VOICEHOOK_STALE_VISIBLE_S", "0")
    assert stale_visible_s() == 0.0
    monkeypatch.setenv("VOICEHOOK_STALE_VISIBLE_S", "240")
    assert stale_visible_s() == 240.0


def test_other_thresholds_untouched():
    from agent import bridge, statustakt

    assert bridge.STALE_ERROR_S == 60.0          # #198 stale_error
    assert statustakt.fresh_s() == float("inf")   # #666: Status-Takt ohne Frische-Fenster


@pytest.mark.parametrize("kw,want", [
    # aktiv: Board mit doing, letztes Update 181 s her -> 3 Min
    ({"board": {"doing": "baut", "open": []}, "board_at": 0.0}, 3),
    # genau an der Schwelle: noch nicht
    ({"board": {"doing": "baut", "open": []}, "board_at": 181.0 - 180.0 + 0.0001}, None),
    # Board leer (fertig), kein say: nicht aktiv -> still
    ({"board": None, "board_at": 0.0}, None),
    # Board leer, aber say vor 2 min: aktiv
    ({"board": None, "board_at": 0.0, "said_at": 61.0}, 3),
    # nie ein Board, seit Join > 60 s: aktiv, Alter seit Join
    ({"board": None, "board_at": None}, 3),
    # Log frischer als Board: nicht veraltet
    ({"board": {"doing": "baut", "open": []}, "board_at": 0.0, "activity_at": 100.0}, None),
])
def test_stale_minutes_rule(kw, want):
    args = {"board": None, "board_at": None, "activity_at": None, "said_at": None, "joined_at": 0.0}
    args.update(kw)
    assert stale_minutes(181.0, threshold=180.0, **args) == want


def test_sentence_fixed_and_honest():
    assert stale_sentence("Claude", 4, "Claude baut den Login.") == (
        "Claude hat seit 4 Minuten keinen Stand gemeldet, zuletzt hieß es: Claude baut den Login.")
    assert stale_sentence(None, 1) == "Dein Agent hat seit einer Minute keinen Stand gemeldet."


# ----- Delta (Normal): fester Satz statt Modell -------------------------------------------
@pytest.mark.asyncio
async def test_normal_stale_over_3min_says_fixed_sentence(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_STALE_VISIBLE_S", raising=False)
    agent, h, session, room, clock = _setup()
    seen: list = []
    _fake_llm(monkeypatch, seen)
    await h.on_agent_presence(True, "Claude")
    await h.on_status(_pkt({"doing": "baut den Login", "open": ["Tests"]}))
    clock.t += 4 * 60 + 5
    text = await _answer(agent, "Was macht Claude gerade?")
    assert text == "Claude hat seit 4 Minuten keinen Stand gemeldet, zuletzt hieß es: Claude baut den Login."
    assert seen == []                                    # kein Modell, keine Erfindung
    await h.on_user_text("Was macht Claude gerade?")     # Nachfrage geht trotzdem raus
    room.local_participant.publish_data.assert_awaited_once()
    session.say.assert_not_called()                      # Normal: nur llm_node spricht


@pytest.mark.asyncio
async def test_normal_under_3min_model_answers(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_STALE_VISIBLE_S", raising=False)
    agent, h, *_rest, clock = _setup()
    seen: list = []
    _fake_llm(monkeypatch, seen)
    await h.on_agent_presence(True, "Claude")
    await h.on_status(_pkt({"doing": "baut den Login"}))
    clock.t += 170
    text = await _answer(agent, "Was macht Claude gerade?")
    assert "keinen Stand gemeldet" not in text and len(seen) == 1
    # Log-Update hält den Stand frisch, auch wenn das Board alt ist
    clock.t += 100
    await h.on_activity(_pkt({"lines": ["12:00:00 Edit: relay.py"]}, TOPIC_ACTIVITY))
    clock.t += 100
    assert "keinen Stand gemeldet" not in await _answer(agent, "Was macht Claude gerade?")


@pytest.mark.asyncio
async def test_inactive_agent_stays_quiet(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_STALE_VISIBLE_S", raising=False)
    agent, h, *_rest, clock = _setup()
    seen: list = []
    _fake_llm(monkeypatch, seen)
    await h.on_agent_presence(True, "Claude")
    await h.on_status(_pkt({"doing": "baut"}))
    clock.t += 6
    await h.on_status(_pkt({"doing": "fertig"}))         # Board leer: nicht aktiv
    clock.t += 10 * 60
    assert "keinen Stand gemeldet" not in await _answer(agent, "Was macht Claude gerade?")
    # keine Stand-Frage: nie der feste Satz, auch wenn veraltet
    await h.on_status(_pkt({"doing": "baut wieder"}))
    clock.t += 10 * 60
    assert "keinen Stand gemeldet" not in await _answer(agent, "Was kostet das?")
    # Positivkontrolle: dieselbe Lage mit Stand-Frage -> fester Satz
    assert "seit 10 Minuten keinen Stand gemeldet" in await _answer(agent, "Wie ist der Stand?")


@pytest.mark.asyncio
async def test_env_zero_turns_it_off(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_STALE_VISIBLE_S", "0")
    agent, h, *_rest, clock = _setup()
    seen: list = []
    _fake_llm(monkeypatch, seen)
    await h.on_agent_presence(True, "Claude")
    await h.on_status(_pkt({"doing": "baut"}))
    clock.t += 30 * 60
    assert "keinen Stand gemeldet" not in await _answer(agent, "Was macht Claude gerade?")


@pytest.mark.asyncio
async def test_log_only_stand_is_formulated_with_fixed_head(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_STALE_VISIBLE_S", raising=False)
    agent, h, *_rest, clock = _setup()
    seen: list = []
    _fake_llm(monkeypatch, seen)
    await h.on_agent_presence(True, "Claude")
    await h.on_activity(_pkt({"lines": ["12:00:00 Edit: fix login redirect"]}, TOPIC_ACTIVITY))
    clock.t += 5 * 60
    await _answer(agent, "Was macht Claude gerade?")
    instr = seen[-1][-1]
    assert instr.startswith(TAKT_MARK)
    assert '"Claude hat seit 5 Minuten keinen Stand gemeldet"' in instr
    assert '"fix login redirect"' in instr and "nichts dazuerfinden" in instr


# ----- Live: gleicher Satz per speak_notice ---------------------------------------------
@pytest.mark.asyncio
async def test_live_stale_speaks_fixed_sentence(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_STALE_VISIBLE_S", raising=False)
    agent, h, session, room, clock = _setup(live=True)
    await h.on_agent_presence(True, "Claude")
    await h.on_status(_pkt({"doing": "baut den Login"}))
    clock.t += 60
    await h.on_user_text("Was macht Claude gerade?")     # frisch: kein Satz
    session.generate_reply.assert_not_called()
    clock.t += 200
    await h.on_user_text("Wie ist der Stand?")
    instr = session.generate_reply.call_args.kwargs["user_input"]
    assert instr.startswith("[System]") and instr.endswith(
        "«Claude hat seit 4 Minuten keinen Stand gemeldet, zuletzt hieß es: Claude baut den Login.»")


def test_module_constants():
    assert stalestand.ACTIVE_SAY_S == 300.0 and stalestand.JOIN_GRACE_S == 60.0
