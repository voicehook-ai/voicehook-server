"""Agenda im Call (Produktentscheidung 21.10.2026 live): "Nach Turn von mir, wenn ich vorher was angesagt hab als
Agenda, muss Delta wieder einsteigen und weiter fortfahren."

Repro als Dialog: Inhaber sagt "wir gehen jetzt nacheinander alle offenen Fragen durch", offen sind
2, 5 und 9; Antworten ja / nein / Option -> Delta stellt 2, dann 5, dann 9 selbst und meldet "Alle
Fragen durch". Positivkontrolle: ohne die Anweisung stellt Delta keine Frage. Auf origin/main rot
(agenda.py fehlt). Seit 22.10. (Entscheidungsrunde) heißen sie Karten, Bestätigung konkret mit
"gesetzt"; der Leerlauf-Auslöser ist hier aus (eigene Tests in test_entscheidungsrunde.py)."""

from __future__ import annotations

import asyncio
import inspect

import pytest

from agent import agenda as ag
from agent import decisions as dm
from agent import lang as call_lang
from agent.agenda import Agenda, is_start, is_stop, number_sentence
from agent.tests.test_decisions import _PEERS, _hub, _rpc, _vote


@pytest.fixture(autouse=True)
def de():
    call_lang.set_current("de")
    yield
    call_lang.set_current("de")


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


async def _setup():
    """Board mit offenen Fragen 2, 5, 9 (die übrigen gelöscht), Agenda mit Testuhr."""
    hub, lp = _hub(*_PEERS.values())
    ids = {}
    for n in range(1, 10):
        req = {"question": f"Frage Nummer {n} deployen"}
        if n == 9:
            req = {"question": "Welcher Weg?", "options": ["schnell", "sicher"]}
        out = await _rpc(hub, "dev2-bridge", req)
        ids[n] = out["id"]
    for n in (1, 3, 4, 6, 7, 8):
        await _rpc(hub, "dev2-bridge", {"id": ids[n], "delete": True})
    said: list[str] = []
    clk = Clock()
    a = Agenda(hub, said.append, mono=clk, idle_s=0)   # Leerlauf-Auslöser: test_entscheidungsrunde.py
    hub.agenda = a
    return hub, lp, a, said, clk, ids


def _turn(hub, a, text):
    """Normal-Modus wie im Worker: agenda.handle, sonst der Entscheidungs-Sprachweg."""
    if a.handle(text):
        return True
    s = hub.voice(text)
    if s:
        a.say(s)
    return bool(s)


async def _quiet(a, clk, s):
    clk.t += s
    a.tick()
    await asyncio.sleep(0)
    await asyncio.sleep(0)


@pytest.mark.parametrize("text", [
    "Wir gehen jetzt nacheinander alle offenen Fragen durch",
    "wir gehen der Reihe nach die Fragen durch",
    "Lass uns die Fragen durchgehen",
    "gehen wir die offenen Fragen eins nach dem anderen durch",
    "Delta, wir gehen jetzt die Fragen durch.",
    "Let's go through the questions one by one",
    "go through all open decisions",
])
def test_start_positive(text):
    assert is_start(text)


@pytest.mark.parametrize("text", [
    "ja", "Wie weit bist du?", "Hast du Fragen?", "Die Fragen sind gut", "geh das durch",
    "Ich gehe heute durch den Park", "",
])
def test_start_negative(text):
    assert not is_start(text)


@pytest.mark.parametrize("text", ["Stopp mit den Fragen", "stop with the questions", "Später weiter",
                                  "machen wir später weiter"])
def test_stop(text):
    assert is_stop(text)


def test_dialog_2_5_9_then_done():
    async def go():
        hub, lp, a, said, clk, ids = await _setup()
        assert _turn(hub, a, "Wir gehen jetzt nacheinander alle offenen Fragen durch")
        assert said[-1] == "Karte 2 von dev2: Frage Nummer 2 deployen? Ja oder nein?"
        # ja -> Frage 2 zu, Bezug bestätigt, Anleger bekommt das Ereignis
        assert _turn(hub, a, "Ja")
        assert said[-1] == "Karte 2: ja, gesetzt, sag zurück, falls nicht."
        await asyncio.sleep(0)
        assert hub.board.by_number(2).state == "decided" and hub.board.by_number(2).verdict == "yes"
        ev = [o for o, d in lp.sent.topics(dm.TOPIC_EVENT) if d == ["dev2-bridge"]]
        assert [o["number"] for o in ev] == [2] and ev[0]["verdict"] == "yes"
        # zu früh (1 s) oder während Inhaber spricht: nichts
        await _quiet(a, clk, 1.0)
        assert said[-1] == "Karte 2: ja, gesetzt, sag zurück, falls nicht."
        a.activity(user=True)
        await _quiet(a, clk, 5.0)
        assert said[-1] == "Karte 2: ja, gesetzt, sag zurück, falls nicht."
        a.activity(user=False)
        await _quiet(a, clk, 2.0)
        assert said[-1] == "Karte 5 von dev2: Frage Nummer 5 deployen? Ja oder nein?"
        # nein -> 5 zu, weiter mit 9 (Optionen, ohne Nummernlisten/IDs)
        assert _turn(hub, a, "nein")
        assert said[-1] == "Karte 5: nein, gesetzt, sag zurück, falls nicht."
        await _quiet(a, clk, 2.0)
        assert said[-1] == "Karte 9 von dev2: Welcher Weg? Zur Wahl stehen A, schnell, oder B, sicher. Was nimmst du?"
        assert not any(i in s for s in said for i in ids.values())
        # bloßes ja bei einer Optionsfrage ohne Empfehlung: Rückfrage zur aktuellen Frage, kein Raten
        assert _turn(hub, a, "ja")
        assert "Nummer 9" in said[-1] and hub.board.by_number(9).state == "open"
        assert _turn(hub, a, "Option B")
        assert said[-1] == "Karte 9: Option B, sicher, gesetzt, sag zurück, falls nicht."
        await _quiet(a, clk, 2.0)
        assert said[-1] == "Alle Karten durch." and not a.active
        # danach keine weitere Ansage
        n = len(said)
        await _quiet(a, clk, 30.0)
        assert len(said) == n
    asyncio.run(go())


def test_click_answer_confirms_and_advances():
    async def go():
        hub, lp, a, said, clk, ids = await _setup()
        a.handle("lass uns die Fragen durchgehen")
        await hub.on_vote(_vote("inhaber", {"id": ids[2], "verdict": "yes"}))
        assert said[-1] == "Karte 2: ja, gesetzt."   # Klick: kein Rücknahme-Hinweis
        await _quiet(a, clk, 2.0)
        assert said[-1].startswith("Karte 5 von dev2")
    asyncio.run(go())


def test_side_topic_nudges_once():
    async def go():
        hub, lp, a, said, clk, ids = await _setup()
        a.handle("wir gehen die Fragen durch")
        assert not a.handle("Wie ist eigentlich das Wetter morgen in Hamburg")   # Nebenthema: normaler Turn
        n = len(said)
        await _quiet(a, clk, 3.0)
        assert len(said) == n
        await _quiet(a, clk, 3.5)
        assert said[-1] == "Weiter mit Karte 2?"
        assert a.is_command("ja") and _turn(hub, a, "ja")
        assert said[-1].startswith("Karte 2 von dev2") and hub.board.by_number(2).state == "open"
        # zweites Nebenthema zur selben Frage: kein zweites Nachfragen
        a.handle("Und was macht eigentlich der Build gerade")
        n = len(said)
        await _quiet(a, clk, 20.0)
        assert len(said) == n
    asyncio.run(go())


def test_stop_ends_and_positive_control_without_instruction():
    async def go():
        hub, lp, a, said, clk, ids = await _setup()
        # Positivkontrolle: ohne Anweisung stellt Delta keine Frage; ein bloßes ja ohne vorgelesene
        # Karte ist kein Entscheidungsbefehl (P1 23.10.), mit Bezug schon
        await _quiet(a, clk, 30.0)
        assert said == [] and a.current_open() is None
        assert hub.voice_cmd("ja") is None
        hub.note_card_read(2)
        assert hub.voice_cmd("ja") is not None and hub.voice_cmd("ja").number == 2
        hub.note_spoken("Anderes Thema.")
        assert not a.handle("ja") and not a.is_command("ja")
        a.handle("wir gehen die Fragen durch")
        assert _turn(hub, a, "Stopp mit den Fragen")
        assert said[-1] == "Okay, wir machen später weiter." and not a.active
        n = len(said)
        await _quiet(a, clk, 30.0)
        assert len(said) == n
    asyncio.run(go())


def test_no_open_questions():
    async def go():
        hub, lp = _hub(*_PEERS.values())
        said: list[str] = []
        a = Agenda(hub, said.append)
        assert a.handle("wir gehen die Fragen durch") and said == ["Es sind keine Karten offen."]
        assert not a.active
    asyncio.run(go())


def test_number_sentence_en():
    async def go():
        hub, *_ = await _setup()
        assert number_sentence(hub.board.ordered(), 9, en=True) == (
            "Question 9 from dev2: Welcher Weg? The options are A, schnell, or B, sicher.")
        assert number_sentence(hub.board.ordered(), 3, en=True) == ""
    asyncio.run(go())


def test_no_content_logged():
    src = inspect.getsource(ag)
    for line in src.splitlines():
        if "logger." in line:
            assert "text" not in line.split("logger.")[1] and "question" not in line.split("logger.")[1]


def test_worker_wiring_both_modes():
    from agent import worker

    src = inspect.getsource(worker)
    assert "dec_hub.agenda = agenda" in src
    assert "agenda.handle(t) or _decision_voice(t)" in src      # Normal-Modus
    assert "rt and is_final and agenda.handle(text)" in src   # Live: fester Satz
    assert "agenda.tick()" in src
