"""Agent gerade nicht aktiv (Produktentscheidung 21.10., Variante-A-Rest).

Live 21.10.: ein MCP-Agent in claude.ai hatte seinen Turn beendet; die Bridge sendete das
Lebenszeichen weiter (Session lebt), sein idle_s wuchs. Delta sagte "beschäftigt, die Antwort
kommt gleich", niemand antwortete. Jetzt: ab agent_idle_s() (Env VOICEHOOK_AGENT_IDLE_S,
Default 45 s) ohne Abruf sagt Delta ehrlich "nicht aktiv, Nachricht hinterlegt", gedrosselt.
"""

from __future__ import annotations

import asyncio

import pytest

from agent import alive, lang, solo
from agent.alive import busy_sentence, inactive_sentence
from agent.tests.test_address_priority import _setup_listen
from agent.tests.test_multi_operator import CL, DS, _pkt


def _inactive_lines(session) -> list[str]:
    return [t for t in session.said if "nicht aktiv" in t]


async def test_sleeping_agent_delta_says_inactive_not_busy(monkeypatch):
    session, agent, h = await _setup_listen(monkeypatch)
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 120}))   # Turn beendet, Bridge lebt
    agent.operator_address_turn("Claude, hörst du mich?")
    await asyncio.sleep(0.2)
    assert inactive_sentence("Claude") in session.said
    assert busy_sentence("Claude") not in session.said
    assert "kommt gleich" not in " ".join(session.said)


async def test_positive_control_busy_agent_below_threshold(monkeypatch):
    session, agent, h = await _setup_listen(monkeypatch)
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 30}))    # steckt in Tools, < 45 s
    agent.operator_address_turn("Claude, wie weit?")
    await asyncio.sleep(0.2)
    assert busy_sentence("Claude") in session.said
    assert _inactive_lines(session) == []


async def test_inactive_throttled_not_every_sentence(monkeypatch):
    from agent import relay as rl
    session, agent, h = await _setup_listen(monkeypatch)
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 120}))
    for text in ("Claude, hallo?", "Claude, bist du da?", "Claude, und jetzt?"):
        agent.operator_address_turn(text)
        await asyncio.sleep(0.15)
    assert len(_inactive_lines(session)) == 1
    monkeypatch.setattr(rl, "INACTIVE_REPEAT_S", 0.0)                # Drossel abgelaufen
    agent.operator_address_turn("Claude, noch mal?")
    await asyncio.sleep(0.2)
    lines = _inactive_lines(session)
    assert len(lines) == 2 and lines[0] != lines[1]                 # variiert


async def test_agent_back_in_next_no_inactive(monkeypatch):
    session, agent, h = await _setup_listen(monkeypatch)
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 120}))
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0}))      # holt wieder ab
    agent.operator_address_turn("Claude, Stand?")
    await asyncio.sleep(0.2)
    assert _inactive_lines(session) == []


async def test_fresh_say_counts_as_active(monkeypatch):
    session, agent, h = await _setup_listen(monkeypatch)
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 120}))
    await h.on_say(_pkt(CL, {"text": "Bin dran.", "seq": 1}))
    agent.operator_address_turn("Claude, Stand?")
    await asyncio.sleep(0.2)
    assert _inactive_lines(session) == []


async def test_env_threshold(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_AGENT_IDLE_S", "200")
    session, agent, h = await _setup_listen(monkeypatch)
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 120}))
    agent.operator_address_turn("Claude, Stand?")
    await asyncio.sleep(0.2)
    assert _inactive_lines(session) == [] and busy_sentence("Claude") in session.said


def test_threshold_env_parsing(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_AGENT_IDLE_S", raising=False)
    assert alive.agent_idle_s() == 45.0
    monkeypatch.setenv("VOICEHOOK_AGENT_IDLE_S", "90")
    assert alive.agent_idle_s() == 90.0
    for bad in ("x", "0", "-5"):
        monkeypatch.setenv("VOICEHOOK_AGENT_IDLE_S", bad)
        assert alive.agent_idle_s() == 45.0


def test_inactive_state():
    a = alive.OperatorAlive()
    assert not a.inactive(0.0, 45)                              # nie gesehen
    a.on_packet({"alive": True}, 0.0)
    assert not a.inactive(0.0, 45)                              # alte CLI ohne idle_s
    a.on_packet({"alive": True, "idle_s": 40}, 100.0)
    assert not a.inactive(104.0, 45) and a.inactive(105.0, 45)  # idle_s + seither
    assert not a.inactive(200.0, 45)                            # stale: "nicht erreichbar"
    a.on_packet({"alive": False}, 210.0)
    assert not a.inactive(210.0, 45)


@pytest.mark.parametrize("en", [False, True])
def test_sentences_honest_no_dash_no_promise(en):
    lang.set_current("en" if en else "de")
    texts = [inactive_sentence("Claude", i) for i in range(2)]
    solo.set_current(True)
    solo.set_present(True)
    texts += [inactive_sentence("Claude", i) for i in range(2)]
    for t in texts:
        assert "–" not in t and "—" not in t
        assert "gleich" not in t and "shortly" not in t
    assert "Claude" in texts[0] and "Claude" not in texts[2]
    assert texts[2].startswith("I'm" if en else "Ich")
    _ = DS
