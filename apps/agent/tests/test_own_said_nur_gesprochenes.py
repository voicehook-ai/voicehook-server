"""own_said (Deltas "gesprochene Sätze") darf nur enthalten, was den Ausgabefilter passiert hat und ans TTS ging.
Wunsch Bodo #1088: aus own_said kommt die "gesprochene Frage", die im Raum mit Konto an den Anrufer-Agenten
geht (relay.route_to, delta_asked). Ein Tool-Argument oder ein verworfener Satz darf dort nie landen.

Grenze, die dieser Test NICHT prüft: own_said hält fest, was ans TTS übergeben wurde. Wird Delta mitten im Satz
unterbrochen, steht der Satz trotzdem ganz darin."""

from __future__ import annotations

import pytest

from agent import relay
from agent.delta_tools import make_tools
from agent.tests.test_delta_route import _relay, _talk
from agent.tests.test_delta_weitergeben import _answer

KARTE = "Karte 12 Preisliste Enterprise"


@pytest.mark.asyncio
async def test_verworfener_satz_steht_nicht_in_own_said(monkeypatch):
    """Der Filter ersetzt eine Behauptung ohne Beleg. In own_said steht der Ersatzsatz, nie das Original."""
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, _h, _cl = await _relay(owner=True)
    agent.claim_evidence.add_board("Claude", {"doing": "Start", "open": [], "done": ["Start"]})
    out = await _answer(agent, f"Ich bin da. Der Export zu {KARTE} ist korrigiert.", user="Wie steht es?")
    said = " ".join(agent.own_said)
    assert "Ich bin da." in said
    assert KARTE not in said and "korrigiert" not in said, said
    assert said.strip() and all(s in out for s in agent.own_said), (out, list(agent.own_said))


@pytest.mark.asyncio
async def test_tool_argumente_stehen_nie_in_own_said(monkeypatch):
    """ask_agent(question, why) mit Kartentitel: own_said bekommt nur den Satz, den Delta danach sagt."""
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, _h, _cl = await _relay(owner=True)
    _talk(agent, (("user", "Kannst du das heraussuchen?"),))
    tools = {t.id: t for t in make_tools({"agent": agent})}
    line = await tools["ask_agent"](question=f"Bitte {KARTE} heraussuchen", to="Claude", why=f"steht auf {KARTE}")
    assert KARTE not in " ".join(agent.own_said)
    assert KARTE not in line                                   # auch Deltas Weitergabe-Satz nennt sie nicht
    assert KARTE not in (agent._last_own_question() or "")


@pytest.mark.asyncio
async def test_gesprochene_frage_ist_die_aus_der_letzten_antwort(monkeypatch):
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, _h, _cl = await _relay(owner=True)
    await _answer(agent, "Ich habe die Datei gesehen. Soll Claude sie importieren?", user="Schau mal.")
    assert agent._last_own_question() == "Soll Claude sie importieren?"
