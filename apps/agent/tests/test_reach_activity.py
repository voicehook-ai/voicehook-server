"""Erreichbarkeit zaehlt frisches say/status/activity, nicht nur operator.alive
(Produktentscheidung 13.10.2026, Raum CDDT): Delta sagte "Claude ist gerade nicht erreichbar",
obwohl Claude Aktivitaet in den Call pushte. Die CLI sendet das Lebenszeichen nur,
solange sie next/say bedient; ein Agent, der nur Aktivitaet pusht, galt sonst als
unerreichbar. Jetzt: beschaeftigt, nicht unerreichbar, solange Activity/Board frisch."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent.alive import ALIVE_STALE_S, TOPIC_ALIVE, unreachable_sentence
from agent.relay import build_relay_handlers
from agent.tests.test_agent_name_status import _Clock, _normal

UNREACH = f"'{unreachable_sentence('Claude')}'"


def _alive(alive: bool = True):
    return SimpleNamespace(topic=TOPIC_ALIVE,
                           data=json.dumps({"alive": alive, "ts": 1.0, "idle_s": 0}).encode())


def _activity(op: str, lines):
    return SimpleNamespace(data=json.dumps({"lines": lines}).encode(),
                           participant=SimpleNamespace(identity=op))


def _said_unreachable(agent) -> bool:
    return any(UNREACH in str(c.args[0]) for c in agent.update_instructions.await_args_list if c.args)


@pytest.mark.asyncio
async def test_fresh_activity_keeps_reachable():
    agent, clock = _normal(), _Clock()
    h = build_relay_handlers(MagicMock(), agent, clock=clock)
    await h.on_agent_presence(True, "Claude")
    await h.on_alive(_alive())
    clock.t += ALIVE_STALE_S + 1          # Lebenszeichen laeuft aus
    await h.on_activity(_activity("Claude", ["Baut den Fix, ETA 2 min"]))  # aber Aktivitaet kommt
    await h.check_reach()
    assert not _said_unreachable(agent)   # beschaeftigt, nicht unerreichbar


@pytest.mark.asyncio
async def test_stale_activity_still_unreachable():
    """Positivkontrolle: weder Lebenszeichen noch Aktivitaet frisch -> unerreichbar."""
    agent, clock = _normal(), _Clock()
    h = build_relay_handlers(MagicMock(), agent, clock=clock)
    await h.on_agent_presence(True, "Claude")
    await h.on_alive(_alive())
    await h.on_activity(_activity("Claude", ["Baut den Fix"]))
    clock.t += ALIVE_STALE_S + 1          # Lebenszeichen UND Aktivitaet laufen aus
    await h.check_reach()
    assert _said_unreachable(agent)


@pytest.mark.asyncio
async def test_activity_then_quiet_goes_unreachable():
    """Aktivitaet haelt nur ihr eigenes Fenster; danach wieder unerreichbar."""
    agent, clock = _normal(), _Clock()
    h = build_relay_handlers(MagicMock(), agent, clock=clock)
    await h.on_agent_presence(True, "Claude")
    await h.on_alive(_alive())
    clock.t += ALIVE_STALE_S + 1
    await h.on_activity(_activity("Claude", ["Baut den Fix"]))
    await h.check_reach()
    assert not _said_unreachable(agent)   # frisch: erreichbar
    clock.t += ALIVE_STALE_S + 1          # jetzt auch die Aktivitaet alt
    await h.check_reach()
    assert _said_unreachable(agent)       # jetzt unerreichbar
