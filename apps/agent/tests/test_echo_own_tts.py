"""Echo eigener Ausgabe (P1 23.10.2026, Raum lucid-vivid-nova-Z3WT): Router-Ansagen und Deltas
Antworten kamen über Lautsprecher und Mikrofon als Nutzer-Turns zurück und kippten den
Hauptsprecher-Filter auf das Echo. Inhaltlicher Abgleich, keine Zeitgrenze."""

from __future__ import annotations

import logging

import pytest
from livekit.agents import Agent

from agent.relay import RelayAgent
from agent.speaker import PrimarySpeakerFilter
from agent.tests.test_speaker import _final, _final_texts

ROUTER = ("Ich habe dir die Karte verkleinert, damit sie nicht zu groß ist, und sie dann "
          "in den WhatsApp Chat mit dir gelegt. Ja, das Bild ist jetzt da.")
DELTA = "Noch kurz von vorhin, du hast mir im Call nur gesagt, dass der Router warten soll."


def _seg(text: str, spk: int, t0: float) -> list[tuple[str, float, float, int]]:
    """Deepgram-Wörter je 0,4 s für Sprecher `spk` ab `t0`."""
    return [(w, t0 + i * 0.4, t0 + i * 0.4 + 0.35, spk) for i, w in enumerate(text.split())]


async def _run(agent: RelayAgent, events, monkeypatch) -> list[str]:
    async def fake_default(_agent, audio, _ms):
        async for _f in audio:
            pass
        for e in events:
            yield e

    monkeypatch.setattr(Agent.default, "stt_node", staticmethod(fake_default))

    async def audio():
        yield "frame"

    return _final_texts([e async for e in agent.stt_node(audio(), None)])


def _agent(speakers=None) -> RelayAgent:
    return RelayAgent(instructions="x", speakers=speakers)


@pytest.mark.asyncio
async def test_echo_der_laufenden_router_ansage_wird_verworfen(monkeypatch, caplog):
    agent = _agent()
    agent.echo.chunk("speech_router", ROUTER)          # transcription_node: Ausgabe läuft
    echo = "damit sie nicht zu groß ist und sie dann in den WhatsApp Chat mit gelegt"
    caplog.set_level(logging.INFO, logger="voicehook.echo")
    out = await _run(agent, [_final(_seg(echo, 2, 0.0))], monkeypatch)
    assert out == []
    # Log nur die Länge, nie Inhalte
    assert "[echo] verworfen len=" in caplog.text
    assert "WhatsApp" not in caplog.text and "groß" not in caplog.text


@pytest.mark.asyncio
async def test_echo_von_deltas_eigener_antwort_wird_verworfen(monkeypatch):
    agent = _agent()
    agent.echo.spoken("speech_delta", DELTA)           # conversation_item_added: gesprochen
    echo = "noch kurz von vorhin du hast mir im call nur gesagt"
    out = await _run(agent, [_final(_seg(echo, 2, 0.0))], monkeypatch)
    assert out == []


@pytest.mark.asyncio
async def test_echter_neuer_nutzersatz_kommt_durch(monkeypatch):
    agent = _agent()
    agent.echo.chunk("speech_router", ROUTER)
    agent.echo.spoken("speech_delta", DELTA)
    real = "Schick mir die Karte bitte nochmal per Mail statt WhatsApp"
    out = await _run(agent, [_final(_seg(real, 1, 0.0))], monkeypatch)
    assert out == [real]


@pytest.mark.asyncio
async def test_ja_kommt_durch_obwohl_ja_in_der_ansage_vorkam(monkeypatch):
    agent = _agent()
    agent.echo.chunk("speech_router", ROUTER)          # enthält "Ja, das Bild ist jetzt da"
    out = await _run(agent, [_final(_seg("Ja", 1, 0.0)), _final(_seg("Ja das", 1, 2.0))], monkeypatch)
    assert out == ["Ja", "Ja das"]


@pytest.mark.asyncio
async def test_ohne_gesprochenen_text_geht_alles_durch(monkeypatch):
    """Positivkontrolle: derselbe Satz ohne vorherige Ausgabe ist ein echter Nutzersatz."""
    agent = _agent()
    echo = "damit sie nicht zu groß ist und sie dann in den WhatsApp Chat mit gelegt"
    out = await _run(agent, [_final(_seg(echo, 1, 0.0))], monkeypatch)
    assert out == [echo]


@pytest.mark.asyncio
async def test_echo_kippt_den_hauptsprecher_nicht(monkeypatch):
    """Beleg 07:51:15: 11,5 s Echo (S2) schalteten den Hauptsprecher vom Inhaber (S1) um, danach
    wurden Inhabers Sätze verworfen. Echo zählt jetzt gar nicht erst als Sprechzeit."""
    agent = _agent(PrimarySpeakerFilter(min_primary_s=3.0))
    agent.echo.chunk("speech_router", ROUTER)
    agent.echo.spoken("speech_delta", DELTA)
    oliver1 = "Okay dann leg mir das Bild bitte in den Chat und sag Bescheid"
    oliver2 = "Und wie weit ist der Helfer mit dem Deploy"
    events = [_final(_seg(oliver1, 1, 0.0))]
    t = 10.0
    for chunk in ("ich habe dir die karte verkleinert damit sie nicht zu groß ist",
                  "und sie dann in den whatsapp chat mit dir gelegt",
                  "noch kurz von vorhin du hast mir im call nur gesagt",
                  "dass der router warten soll ja das bild ist jetzt da"):
        events.append(_final(_seg(chunk, 2, t)))
        t += len(chunk.split()) * 0.4 + 0.2
    events.append(_final(_seg(oliver2, 1, t + 1.0)))
    out = await _run(agent, events, monkeypatch)
    assert out == [oliver1, oliver2]
    assert agent.speakers.primary == "S1"


def test_verzoegertes_echo_ueberlebt_eine_nutzerantwort():
    """Echo kam im Beleg ca. 22 s verzögert; Inhaber antwortet oft vorher. Erst nach dem
    zweiten echten Turn gilt die alte Ausgabe nicht mehr (Inhalt statt Zeitgrenze)."""
    agent = _agent()
    agent.echo.spoken("speech_router", ROUTER)
    echo = "und sie dann in den whatsapp chat mit dir gelegt"
    agent.echo.user_turn("Okay passt so, mach weiter mit dem Deploy")
    assert agent.echo.is_echo(echo)
    agent.echo.user_turn("Und dann noch die Mail an Moritz bitte")
    assert not agent.echo.is_echo(echo)


def test_kurze_antworten_und_echos_altern_nichts():
    agent = _agent()
    agent.echo.spoken("speech_router", ROUTER)
    for t in ("Ja", "Nein danke", "und sie dann in den whatsapp chat mit dir gelegt"):
        agent.echo.user_turn(t)
    agent.echo.user_turn("Okay passt so, mach weiter mit dem Deploy")
    assert agent.echo.is_echo("damit sie nicht zu groß ist und sie dann")
