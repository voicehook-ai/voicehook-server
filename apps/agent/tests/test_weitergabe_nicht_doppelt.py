"""Delta reicht per ask_agent echt weiter und sagt es danach in eigenen Worten ("Ich gebe das an Claude weiter").
Der Ausgabefilter hielt den Satz für eine erfundene Weitergabe, verwarf ihn, und das Sicherheitsnetz schickte
denselben Auftrag ein zweites Mal. Abnahme-Läufe 08.12. (02:12:36 und 03:55:24 UTC): zwei "[delta-route] ok=True"
mit gleicher Länge binnen 0,7 bis 1,5 s, dazwischen "invented:pass_on verworfen"."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent import relay
from agent.delta_tools import make_tools
from agent.tests.test_delta_route import _relay, _talk, agent_room_published
from agent.tests.test_delta_weitergeben import _answer

AUFTRAG = "Bitte prüf die Rechnungen von gestern und gib mir danach Bescheid."
ZUSAGE = "Ich gebe das an Claude weiter."


async def _nach_echter_weitergabe(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, _h, cl = await _relay(owner=True)
    agent.user_turn_seq = 1
    _talk(agent, (("user", AUFTRAG),))
    tools = {t.id: t for t in make_tools({"agent": agent})}
    await tools["ask_agent"](question=AUFTRAG, to="Claude", why="Auftrag der Person")
    assert len(agent_room_published(agent)) == 1
    return agent, cl


@pytest.mark.asyncio
async def test_zusage_nach_echter_weitergabe_sendet_nicht_noch_einmal(monkeypatch, caplog):
    """Vorher: 2 Pakete an den Agenten, der Satz verworfen und durch den Netz-Satz ersetzt."""
    agent, _cl = await _nach_echter_weitergabe(monkeypatch)
    with caplog.at_level("INFO"):
        out = await _answer(agent, ZUSAGE, user=AUFTRAG)
    assert len(agent_room_published(agent)) == 1           # kein zweites Paket
    assert out.strip() == ZUSAGE                           # Deltas eigener Satz wird gesprochen
    assert "invented:pass_on verworfen" not in caplog.text
    assert "zusage gedeckt, in diesem turn schon weitergereicht" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("satz", ["Ich gebe das weiter.", "Das gebe ich an Claude weiter.",
                                  "Ich leite das an Claude weiter."])
async def test_andere_wortlaute_derselben_zusage(monkeypatch, satz):
    agent, _cl = await _nach_echter_weitergabe(monkeypatch)
    out = await _answer(agent, satz, user=AUFTRAG)
    assert len(agent_room_published(agent)) == 1 and out.strip() == satz


@pytest.mark.asyncio
async def test_zusage_ohne_vorherige_weitergabe_loest_die_echte_aus(monkeypatch):
    """Gegenprobe (Bestand #1049): ohne ask_agent macht das Netz die Zusage wahr, genau einmal."""
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, _h, cl = await _relay(owner=True)
    agent.user_turn_seq = 1
    out = await _answer(agent, ZUSAGE, user=AUFTRAG)
    pub = agent_room_published(agent)
    assert len(pub) == 1 and pub[0][1]["destination_identities"] == [cl]
    assert out.strip() == "Gebe ich an Claude weiter."


@pytest.mark.asyncio
async def test_neuer_turn_deckt_nichts_mehr(monkeypatch):
    """Gegenprobe: die Weitergabe von vorhin deckt keine Zusage im nächsten Turn der Person."""
    agent, _cl = await _nach_echter_weitergabe(monkeypatch)
    agent.user_turn_seq = 2                                 # setzt der Worker am nächsten fertigen Turn
    out = await _answer(agent, ZUSAGE, user="Und bitte auch die Mahnungen.")
    assert len(agent_room_published(agent)) == 2            # das Netz reicht den NEUEN Wunsch weiter
    assert out.strip() == "Gebe ich an Claude weiter."


@pytest.mark.asyncio
async def test_zusage_an_einen_anderen_agenten_ist_nicht_gedeckt(monkeypatch, caplog):
    """Gegenprobe (Ilka): weitergereicht wurde an Claude. "Ich gebe das an Milan weiter" bleibt erfunden."""
    agent, _cl = await _nach_echter_weitergabe(monkeypatch)
    agent.claim_people = lambda: ["Claude", "Milan"]
    assert agent._handoff_this_turn(ZUSAGE) is True
    assert agent._handoff_this_turn("Ich gebe das an Milan weiter.") is False
    with caplog.at_level("INFO"):
        out = await _answer(agent, "Ich gebe das an Milan weiter.", user=AUFTRAG)
    assert "invented:pass_on verworfen" in caplog.text and "Milan" not in out


@pytest.mark.asyncio
async def test_andere_erfundene_handlungen_bleiben_verworfen(monkeypatch, caplog):
    """Gegenprobe: gedeckt ist nur die Weitergabe-Zusage, nie eine Mail oder ein Ticket."""
    agent, _cl = await _nach_echter_weitergabe(monkeypatch)
    with caplog.at_level("INFO"):
        out = await _answer(agent, "Ich schicke dir gleich eine Mail dazu.", user=AUFTRAG)
    assert "Mail" not in out and "invented:" in caplog.text
    assert len(agent_room_published(agent)) == 1


@pytest.mark.asyncio
async def test_absage_nach_echter_weitergabe_sendet_auch_nicht_doppelt(monkeypatch, caplog):
    """Dasselbe Netz, anderer Auslöser: Delta sagt nach der Weitergabe eine Absage."""
    agent, _cl = await _nach_echter_weitergabe(monkeypatch)
    with caplog.at_level("INFO"):
        line = agent.refusal_handoff(AUFTRAG)
    assert line == "Gebe ich an Claude weiter."
    assert len(agent_room_published(agent)) == 1
    assert "in diesem turn schon weitergereicht, nicht erneut gesendet" in caplog.text


def test_worker_zaehlt_fertige_turns():
    """Kopplung: ohne den Zähler im Worker gälte jede Weitergabe 60 s lang als "dieser Turn"."""
    src = (__import__("pathlib").Path(relay.__file__).parent / "worker.py").read_text()
    assert "agent.user_turn_seq = int(getattr(agent, \"user_turn_seq\", 0) or 0) + 1" in src
    a = SimpleNamespace(handoff_last=("Claude", 3, __import__("time").monotonic()), user_turn_seq=4)
    assert relay.RelayAgent.handoff_target_this_turn(a) is None
    a.user_turn_seq = 3
    assert relay.RelayAgent.handoff_target_this_turn(a) == "Claude"
