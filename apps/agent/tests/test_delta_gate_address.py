"""Live-Bugs 21.10.2026 (vector-orbit-orbit-MD6L, Inhaber): "Delta direkt ansprechen funktioniert
nie", "Router, siehst du Deltas Output?" -> Delta: "Entschuldige, das gehört nicht zum Thema.",
"Moment, ich schau kurz" ohne Folge. Code entscheidet:
  * Delta zählt am Satzende auch ohne Komma ("was ist offen Delta?"), auch als "Dälta".
  * Router/Operator angesprochen (Rollenwort oder Name): Delta schweigt ganz.
  * Operator aktiv: kein Wartesatz mehr, Delta schweigt.
"""

from __future__ import annotations

import contextlib

import pytest
from livekit.agents import StopResponse

from agent.addressing import addressed, addresses_role
from agent.tests.test_address_priority import CL, _Msg, _part, _world


@pytest.mark.parametrize("text", [
    "Was ist offen Delta?", "was steht auf dem Board delta", "Dälta, was ist offen?",
    "Delter wie ist der Stand?", "Wie ist der Stand, Delta?",
])
def test_delta_addressed_variants(text: str) -> None:
    assert addressed(text)["delta"]


@pytest.mark.parametrize("text", [
    "Die Delta-Variante ist besser als die andere.", "Ich brauche die Data.",
    "Wir haben ein Delta von drei Prozent im Umsatz.",
])
def test_delta_not_addressed_mid_sentence(text: str) -> None:   # Positivkontrolle
    assert not addressed(text)["delta"]


@pytest.mark.parametrize("text", [
    "Router, siehst du Deltas Output?", "Hey Router was machst du gerade", "Operator: bitte mergen",
    "kannst du das mergen, Router?",
])
def test_role_addressed(text: str) -> None:
    assert addresses_role(text)


@pytest.mark.parametrize("text", ["Der Router ist schnell.", "Was ist offen?", "Delta, frag den Router."])
def test_role_not_addressed(text: str) -> None:   # Positivkontrolle
    assert not addresses_role(text)


def _one_agent():
    session, agent, room, h = _world()
    room.remote_participants = {CL: _part(CL, "VH-Promo"), "gast-1": _part("gast-1", human_name="Inhaber")}
    return session, agent, room, h


async def test_router_role_maps_to_single_agent() -> None:
    _s, agent, _r, _h = _one_agent()
    a = agent.operator_address_turn("Router, siehst du Deltas Output?")
    assert a["agent"] and not a["delta"] and a["target"] == CL
    b = agent.operator_address_turn("Was ist offen?")               # Positivkontrolle
    assert not b["agent"]
    c = agent.operator_address_turn("Delta, was macht der Router?")  # Delta geht vor
    assert c["delta"] and not c["agent"]


async def test_router_addressed_delta_silent(caplog: pytest.LogCaptureFixture) -> None:
    session, agent, _r, _h = _one_agent()
    caplog.set_level("INFO")
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Router, siehst du Deltas Output?"))
    assert "Agent angesprochen (by=role): Delta schweigt" in caplog.text
    assert session.said == []


async def test_named_agent_addressed_delta_silent() -> None:
    session, agent, _r, _h = _world()
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Claude, ist der Fix live?"))
    assert session.said == []


async def test_delta_addressed_not_silenced(caplog: pytest.LogCaptureFixture) -> None:   # Positivkontrolle
    _s, agent, _r, _h = _one_agent()
    caplog.set_level("INFO")
    agent.on_delta_addressed = lambda text: False
    with contextlib.suppress(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Was ist offen Delta?"))
    assert "Delta schweigt" not in caplog.text
