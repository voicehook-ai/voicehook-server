"""Messzeile je Knotenpunkt-say (Team 07.12., P0 "Agenten-Antworten zuverlässig hörbar"): wie viel der say
hat Delta gesagt? Nur Zahlen, kein Inhalt, keine Verhaltensänderung.

Beleg 07.12. (Box-Logs, 41 says "als kontext"): 10 von 38 "spoken" unter 90 % der Länge, 7 unter 50 %
(ember-vivid-solid-MZFD: 774 -> 126 Zeichen), nie bei Wortlaut-Rückfall."""
import logging

import pytest

from agent import relay

SAY = ("Der Import der Wunschfirmen ist durch. Vierzig Firmen wurden angelegt. "
       "Drei Dubletten habe ich übersprungen. Als Nächstes prüfe ich die Ansprechpartner.")


def test_say_coverage_zaehlt_je_satz():
    assert relay.say_coverage(SAY, [SAY]) == (4, 4)
    assert relay.say_coverage(SAY, ["Der Import der Wunschfirmen ist durch."]) == (4, 1)
    assert relay.say_coverage(SAY, []) == (4, 0)
    assert relay.say_coverage(SAY, ["Okay.", "Alles klar."]) == (4, 0)
    assert relay.say_coverage("Ja. Das ist es.", ["Ja."]) == (0, 0)   # Sätze nur aus Füllwörtern zählen nicht
    assert relay.say_coverage("", ["x"]) == (0, 0)


async def _run(monkeypatch, caplog, delta_text: str, seq: int = 7):  # noqa: ANN001, ANN202
    from agent import v5mode
    from agent.tests.test_multi_operator import CL, _build, _drain, _finish_all, _pkt

    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    try:
        session, agent, _room, h = _build()
        session.generate_reply = lambda instructions="", allow_interruptions=True, **k: session.say(
            "<delta>", allow_interruptions=allow_interruptions)
        with caplog.at_level(logging.INFO, logger=relay.logger.name):
            await h.on_say(_pkt(CL, {"text": SAY, "seq": seq}))
            await _drain()
            assert seq in agent.hub_say_log and agent.hub_say_seq == seq

            async def stream():  # noqa: ANN202
                yield delta_text

            from livekit.agents import llm as lk_llm

            items = [lk_llm.ChatMessage(role="user", content=["Wie weit bist du?"])]
            out = "".join([c if isinstance(c, str) else (c.delta.content or "")
                           async for c in agent._clean_stream(stream(), items)])
            await _finish_all(session)
            await _drain()
        lines = [m for m in caplog.messages if m.startswith("[say-abdeckung]")]
        return agent, out, lines
    finally:
        v5mode.set_active(False)


@pytest.mark.asyncio
async def test_kurze_delta_fassung_bekommt_den_fehlenden_wortlaut(monkeypatch, caplog):
    """Bis 08.12. blieb es bei Deltas Kurzfassung (gemessen gedeckt=1 von 4, kein Rückfall; cobalt-nova-lucid-DTUC
    seq=2). Jetzt kommen die fehlenden Sätze einmal im Wortlaut hinterher, und die Messung sieht die ganze say."""
    agent, out, lines = await _run(monkeypatch, caplog, "Der Import der Wunschfirmen ist durch. ")
    assert out.count("Import der Wunschfirmen") == 1 and "Dubletten" in out and "Ansprechpartner" in out
    assert len(lines) == 1, caplog.messages
    line = lines[0]
    assert f"len={len(SAY)} " in line and "saetze=4 gedeckt=4 " in line
    assert "rueckfall=ja" in line and "fassungen=1" in line and "status=" in line
    assert agent.hub_say_log == {}                               # nach dem Endstatus aufgeräumt
    for wort in ("Import", "Wunschfirmen", "Dubletten", "Ansprechpartner"):
        assert wort not in line                                  # nie Inhalt


@pytest.mark.asyncio
async def test_wortlaut_rueckfall_wird_als_voll_gedeckt_gemessen(monkeypatch, caplog):
    _agent, out, lines = await _run(monkeypatch, caplog, "Okay. ")
    assert "Dubletten" in out                                    # Rückfall sprach den Wortlaut (wie bisher)
    assert len(lines) == 1 and "saetze=4 gedeckt=4 " in lines[0] and "rueckfall=ja" in lines[0]


@pytest.mark.asyncio
async def test_endstatus_geht_raus_auch_wenn_die_messung_wirft(monkeypatch, caplog):
    """Review #1050: die Messung steht vor dem Veröffentlichen des Status. Wirft sie, bekommt der
    Agent seinen Endstatus trotzdem, und es gibt eine Warnzeile nur mit dem Fehlertyp."""
    def boom(*a, **k):  # noqa: ANN002, ANN003, ANN202
        raise RuntimeError("geheimer text der say")

    monkeypatch.setattr(relay, "say_coverage", boom)
    _agent, _out, lines = await _run(monkeypatch, caplog, "Der Import der Wunschfirmen ist durch. ")
    assert [m for m in lines if " seq=" in m] == []               # keine Messzeile, nur die Warnung
    assert any(m.startswith("[say-abdeckung] messung fehlgeschlagen: RuntimeError") for m in caplog.messages)
    assert "geheimer text" not in "\n".join(caplog.messages)
    ends = [m for m in caplog.messages if m.startswith("[operator.say_status] seq=7 state=")
            and m.split("state=")[1].split()[0] in relay.SAY_END_STATES]
    assert ends, caplog.messages                                  # der Endstatus ging trotzdem raus


@pytest.mark.asyncio
async def test_ohne_hub_say_log_am_agenten_kein_fehler(monkeypatch, caplog):
    from agent import v5mode
    from agent.tests.test_multi_operator import CL, _build, _drain, _finish_all, _pkt

    try:
        session, agent, _room, h = _build()                       # Knotenpunkt aus: wörtliche say
        del agent.hub_say_log
        with caplog.at_level(logging.INFO, logger=relay.logger.name):
            await h.on_say(_pkt(CL, {"text": "Kurz.", "seq": 3}))
            await _drain()
            await _finish_all(session)
            await _drain()
        assert any("[operator.say_status] seq=3 state=spoken" in m for m in caplog.messages)
        assert not any("messung fehlgeschlagen" in m for m in caplog.messages)
    finally:
        v5mode.set_active(False)


@pytest.mark.asyncio
async def test_obergrenze_offener_eintraege_ist_sichtbar(monkeypatch, caplog):
    from agent import v5mode
    from agent.tests.test_multi_operator import CL, _build, _drain, _pkt

    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    monkeypatch.setattr(relay, "SAY_LOG_MAX", 2)
    try:
        session, agent, _room, h = _build()
        session.generate_reply = lambda instructions="", allow_interruptions=True, **k: session.say(
            "<delta>", allow_interruptions=allow_interruptions)
        agent.hub_say_log.update({90: {"text": "alt eins", "spoken": [], "fallback": False},
                                  91: {"text": "alt zwei", "spoken": [], "fallback": False}})
        with caplog.at_level(logging.INFO, logger=relay.logger.name):
            await h.on_say(_pkt(CL, {"text": SAY, "seq": 7}))
            await _drain()
        assert len(agent.hub_say_log) == 2 and 90 not in agent.hub_say_log and 7 in agent.hub_say_log
        line = next(m for m in caplog.messages if "ohne endstatus" in m)
        assert "seq=90 len=8" in line and "alt eins" not in line
    finally:
        v5mode.set_active(False)
