"""Messzeile erster_ton (Team 10.12., Abnahme D1): je Sprechende genau eine Zeile
"[delta-stream] erster_ton quelle=<quittung|llm|vorstart> ms=<int>", nur Enum und Zahl, nie Text.
Keine Verhaltensänderung: die Ausgabe des Stroms bleibt dieselbe (eigene Prüfung je Quelle)."""

from __future__ import annotations

import logging
import re
import time

import pytest
from livekit.agents import llm as lk_llm

from agent import lang as call_lang
from agent.deltastream import DeltaStream

LINE = re.compile(r"^\[delta-stream\] erster_ton quelle=(quittung|llm|vorstart) ms=(-?\d+)$")
SECRET_WORDS = ("Rechnungen", "gestern", "bezahlt", "arbeitet", "Claude", "Router")


@pytest.fixture(autouse=True)
def _env(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setenv("VOICEHOOK_DELTA_MIN_SILENCE_S", "0")
    monkeypatch.setattr(call_lang, "_current", "de")


def _ds() -> DeltaStream:
    return DeltaStream(commit=lambda: None, redecide=lambda: None, agent_speaking=lambda: False,
                       on_close=lambda: None, router_ack=lambda: "Ich gebe das an den Router weiter.")


def _chat(content: str) -> lk_llm.ChatChunk:
    return lk_llm.ChatChunk(id="x", delta=lk_llm.ChoiceDelta(role="assistant", content=content))


async def _turn(ds: DeltaStream, chunks: list, *, start_while_speaking: bool = False) -> list:
    """Person spricht, hört auf (Sprechende), Delta-Aufruf läuft, Ausgabe beginnt hörbar."""
    async def inner():  # noqa: ANN202
        for c in chunks:
            yield c

    ds.on_user_state(speaking=True)
    ds.on_transcript(final=True)
    if start_while_speaking:
        n = ds.start()                                   # Aufruf startet noch während des Sprechens
        ds.on_user_state(speaking=False, ended_at=time.time() - 0.2)
    else:
        ds.on_user_state(speaking=False, ended_at=time.time() - 0.2)
        n = ds.start()
    out = [c async for c in ds.wrap(inner(), n)]
    ds.on_agent_state(speaking=True)
    ds.on_agent_state(speaking=False)
    ds.on_agent_state(speaking=True)                     # zweiter Ton im selben Turn: keine zweite Zeile
    return out


def _lines(caplog) -> list[str]:  # noqa: ANN001
    return [r.getMessage() for r in caplog.records if "erster_ton" in r.getMessage()]


def _text(out: list) -> str:
    return "".join(c if isinstance(c, str) else (c.delta.content or "") for c in out)


def _check(caplog, quelle: str) -> None:  # noqa: ANN001
    lines = _lines(caplog)
    assert len(lines) == 1, lines
    m = LINE.fullmatch(lines[0])
    assert m is not None, lines[0]
    assert m.group(1) == quelle
    assert 150 <= int(m.group(2)) < 5000          # ab dem zurückdatierten Sprechende (0,2 s), nicht ab dem Ereignis
    assert not any(w in lines[0] for w in SECRET_WORDS)   # kein Text der Person, des Modells oder der Quittung


async def test_quelle_quittung_bei_abgabe(caplog) -> None:  # noqa: ANN001
    """D1-Weg: [antwort] wird an den eigenen Agenten abgegeben, hörbar ist nur die Quittung am Stromende."""
    caplog.set_level(logging.INFO, logger="voicehook.deltastream")
    ds = _ds()
    ds.defer, ds.defer_commit = (lambda named: True), (lambda: "Claude arbeitet dran.")
    out = await _turn(ds, ["[antwort] Die Rechnungen von gestern ", "sind alle bezahlt."])
    assert out == ["Claude arbeitet dran."]          # Verhalten unverändert
    _check(caplog, "quittung")


async def test_quelle_quittung_bei_router_ansage(caplog) -> None:  # noqa: ANN001
    caplog.set_level(logging.INFO, logger="voicehook.deltastream")
    ds = _ds()
    out = await _turn(ds, [_chat("[router]"), _chat(" Rechnungen")])
    assert _text(out) == "Ich gebe das an den Router weiter."
    _check(caplog, "quittung")


@pytest.mark.parametrize("chunks", [["[antwort] Die Rechnungen von gestern ", "sind alle bezahlt."],
                                    [_chat("[antwort]"), _chat(" Die Rechnungen von gestern sind alle bezahlt.")]])
async def test_quelle_llm(caplog, chunks) -> None:  # noqa: ANN001
    caplog.set_level(logging.INFO, logger="voicehook.deltastream")
    out = await _turn(_ds(), chunks)
    assert _text(out).strip() == "Die Rechnungen von gestern sind alle bezahlt."
    _check(caplog, "llm")


async def test_quelle_vorstart(caplog) -> None:  # noqa: ANN001
    caplog.set_level(logging.INFO, logger="voicehook.deltastream")
    out = await _turn(_ds(), ["[kurz] Rechnungen, verstehe."], start_while_speaking=True)
    assert _text(out).strip() == "Rechnungen, verstehe."
    _check(caplog, "vorstart")


async def test_keine_zeile_ohne_hoerbaren_text(caplog) -> None:  # noqa: ANN001
    """[schweigen]: nichts gesprochen, also auch kein erster Ton; fremde Ausgabe danach zählt nicht."""
    caplog.set_level(logging.INFO, logger="voicehook.deltastream")
    out = await _turn(_ds(), ["[schweigen]"])
    assert out == [] and _lines(caplog) == []


async def test_neue_aeusserung_neue_zeile(caplog) -> None:  # noqa: ANN001
    caplog.set_level(logging.INFO, logger="voicehook.deltastream")
    ds = _ds()
    await _turn(ds, ["[kurz] Mhm."])
    await _turn(ds, ["[kurz] Okay."])
    assert [LINE.fullmatch(x).group(1) for x in _lines(caplog)] == ["llm", "llm"]


async def test_quelle_quittung_bei_direktem_weitergabe_satz(monkeypatch, caplog) -> None:  # noqa: ANN001
    """Abnahme 10.12. (solo-wake aus): D1 lief über ask_agent und den direkten Satz (relay.say_handoff_direct),
    nicht über wrap(); dort fehlte die Zeile. Jetzt: quelle=quittung, ohne Text."""
    from livekit.agents import StopResponse

    from agent.tests.test_ask_agent_satz_direkt import SATZ, _ask, _aufbau, _session_of

    caplog.set_level(logging.INFO, logger="voicehook.deltastream")
    agent, _said, _cl = await _aufbau(monkeypatch)
    ds = _ds()
    agent.delta_stream = ds
    ds.on_user_state(speaking=True)
    ds.on_user_state(speaking=False, ended_at=time.time() - 0.2)
    spoken: list[str] = []
    _session_of(agent).say = lambda text, allow_interruptions=True, **k: spoken.append(text)
    with pytest.raises(StopResponse):
        await _ask(agent)
    assert spoken == [SATZ]                                 # Verhalten unverändert
    ds.on_agent_state(speaking=True)
    _check(caplog, "quittung")
    assert SATZ not in _lines(caplog)[0]
