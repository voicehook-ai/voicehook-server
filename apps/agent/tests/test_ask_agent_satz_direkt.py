"""Nach einer gelungenen Weitergabe spricht der Code den festen Satz sofort; das Modell wird dafür nicht noch
einmal gefragt. Abnahme-Läufe 08.12.: zwischen ask_agent und Deltas Satz lagen 1,34 bis 1,48 s (zweiter
Modell-Aufruf), nur um den Satz zu wiederholen, den das Werkzeug zurückgab."""

from __future__ import annotations

import pytest
from livekit.agents import StopResponse

from agent import relay
from agent.delta_tools import make_tools
from agent.tests.test_delta_route import _relay, _talk, agent_room_published

AUFTRAG = "Bitte prüf die Rechnungen von gestern und gib mir danach Bescheid."
SATZ = "Gebe ich an Claude weiter."


async def _aufbau(monkeypatch, *, owner: bool = True, an: bool = True):  # noqa: ANN001, ANN202
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, h, cl = await _relay(owner=owner)
    said: list[str] = []
    del h
    agent.handoff_direct_on = an
    agent.reply_raw_text = False
    _talk(agent, (("user", AUFTRAG),))
    return agent, said, cl


def _session_of(agent):  # noqa: ANN001, ANN202
    """Die Sitzung, die build_relay_handlers bekam: say_handoff_direct hält sie im Abschluss."""
    fn = agent.say_handoff_direct
    return next(c.cell_contents for c in fn.__closure__ if type(c.cell_contents).__name__ == "TaktSession")


async def _ask(agent, **kw):  # noqa: ANN001, ANN202
    tools = {t.id: t for t in make_tools({"agent": agent})}
    return await tools["ask_agent"](question=AUFTRAG, to="Claude", **kw)


@pytest.mark.asyncio
async def test_gelungene_weitergabe_spricht_den_satz_direkt(monkeypatch, caplog):
    agent, _said, cl = await _aufbau(monkeypatch)
    sess = _session_of(agent)
    spoken: list[str] = []
    sess.say = lambda text, allow_interruptions=True, **k: spoken.append(text)
    with caplog.at_level("INFO"), pytest.raises(StopResponse):   # StopResponse: kein zweiter Modell-Aufruf
        await _ask(agent)
    assert spoken == [SATZ]
    pub = agent_room_published(agent)
    assert len(pub) == 1 and pub[0][1]["destination_identities"] == [cl]
    assert SATZ in agent.own_said                               # als gesprochen gemerkt
    assert "satz direkt gesprochen" in caplog.text


@pytest.mark.asyncio
async def test_modell_hat_schon_text_geliefert_dann_wie_bisher(monkeypatch):
    """Grenze (Ilka): kein doppeltes Sprechen. Hat das Modell im selben Aufruf schon Text, bleibt alles beim Alten."""
    agent, _said, _cl = await _aufbau(monkeypatch)
    sess = _session_of(agent)
    spoken: list[str] = []
    sess.say = lambda text, allow_interruptions=True, **k: spoken.append(text)
    agent.reply_raw_text = True
    assert await _ask(agent) == SATZ
    assert spoken == [] and len(agent_room_published(agent)) == 1


@pytest.mark.asyncio
async def test_nicht_gesendet_wird_nie_direkt_gesprochen(monkeypatch):
    """Grenze: nur nach ok. Gast ohne Namensanrede: der Hinweis geht ans Modell, der Code spricht nichts."""
    agent, _said, _cl = await _aufbau(monkeypatch, owner=False)
    sess = _session_of(agent)
    spoken: list[str] = []
    sess.say = lambda text, allow_interruptions=True, **k: spoken.append(text)
    out = await _ask(agent)
    assert out.startswith("Nicht gesendet") and spoken == [] and agent_room_published(agent) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fall", ["schalter", "nicht_eingeschaltet", "say_wirft"])
async def test_rueckfall_auf_den_alten_weg(monkeypatch, fall):
    agent, _said, _cl = await _aufbau(monkeypatch, an=fall != "nicht_eingeschaltet")
    sess = _session_of(agent)
    spoken: list[str] = []
    if fall == "say_wirft":
        def boom(*a, **k):  # noqa: ANN002, ANN003, ANN202
            raise RuntimeError("tts weg")
        sess.say = boom
    else:
        sess.say = lambda text, allow_interruptions=True, **k: spoken.append(text)
    if fall == "schalter":
        monkeypatch.setenv(relay.ENV_ASK_AGENT_DIRECT, "0")
    assert await _ask(agent) == SATZ                             # das Modell bekommt den Satz wie bisher
    assert spoken == [] and len(agent_room_published(agent)) == 1


@pytest.mark.asyncio
async def test_sicherheitsnetz_spricht_nicht_direkt(monkeypatch):
    """Das Netz (Zusage/Absage) gibt seinen Satz in den Ausgabestrom; dort darf nichts zusätzlich gesprochen werden."""
    agent, _said, _cl = await _aufbau(monkeypatch)
    sess = _session_of(agent)
    spoken: list[str] = []
    sess.say = lambda text, allow_interruptions=True, **k: spoken.append(text)
    assert agent.refusal_handoff(AUFTRAG) == SATZ
    assert spoken == []


@pytest.mark.asyncio
async def test_andere_werkzeuge_unveraendert(monkeypatch):
    agent, _said, _cl = await _aufbau(monkeypatch)
    sess = _session_of(agent)
    spoken: list[str] = []
    sess.say = lambda text, allow_interruptions=True, **k: spoken.append(text)
    tools = {t.id: t for t in make_tools({"agent": agent})}
    out = await tools["send_transcript"](agent="Claude")
    assert isinstance(out, str) and spoken == []
