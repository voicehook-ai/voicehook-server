"""Live-Bug 21.10.2026 (vivid-ivory-spark-JSZ3, Inhaber): Delta las Nummernlisten der offenen
Entscheidungen vor ("Offen sind 2, 3, 4, ..."). Code entscheidet: Ausgabefilter und Live-Sperre."""

from __future__ import annotations

import asyncio
import logging

import pytest

from agent import awareness
from agent.numlist import NUMLIST_LINE, speaks_number_list
from agent.outfilter import SpeechFilter

LISTS = [
    "Offen sind die Fragen 2, 3, 4, 5, 6, 7, 8 und 9.",
    "Offen sind 2, 3, 4, 5, 6, 7, 8, 9, 10, 12,",                 # Live 12:14, abgebrochen mit Komma
    "Offen sind zwei, drei, vier und fünf.",
    "Frage zwei, Frage drei, Frage vier und Frage fünf.",
    "PR 581, 582, 583 und 584 sind offen.",
    "Open are questions 2, 3, 4 and 5.",
    "Die Entscheidung d1a2b3c4d ist offen.",
    "Das Konto acc_9f8e7d6c gehört dazu.",
    "Es ist 3,5 mal schneller, 20 Prozent weniger, 4 Tests rot.",   # P1 22.10.: höchstens zwei Zahlen je Satz
]
KEEP = [
    "Frage fünf ist offen.",
    "Bis achttausend Tokens kaum langsamer.",
    "Es gibt zwei offene Fragen.",
    "Es sind dreiundzwanzig Fragen offen.",
    "Am 21.10.2026 um 12:12 Uhr lief Version 0.21.3.",
    "Zwischen 2 und 3 Uhr, dann um 5.",
    "Raum vivid-ivory-spark-JSZ3 ist offen.",
    "We have one hundred twenty three tests.",
]


@pytest.mark.parametrize("text", LISTS)
def test_number_lists_and_ids_detected(text: str) -> None:
    assert speaks_number_list(text)


@pytest.mark.parametrize("text", KEEP)
def test_normal_sentences_kept(text: str) -> None:   # Positivkontrolle
    assert not speaks_number_list(text)


def _filter() -> SpeechFilter:
    return SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                        prompt_texts=lambda: ())


def test_speech_filter_replaces_list_once() -> None:
    f = _filter()
    out = f.feed("Welche Frage meinst du? Offen sind 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, ") + f.flush()
    assert "2, 3" not in out and "Welche Frage meinst du?" in out
    assert NUMLIST_LINE in out
    f = _filter()
    out = f.feed("Offen sind die Fragen 2, 3, 4, 5, 6, 7, 8 und 9. Dazu d1a2b3c4d und e5f6a7b8c. ") + f.flush()
    assert out.count(NUMLIST_LINE) == 1 and "d1a2" not in out


def test_speech_filter_keeps_single_numbers() -> None:   # Positivkontrolle
    f = _filter()
    text = "Frage fünf ist offen. Bis achttausend Tokens kaum langsamer. "
    assert f.feed(text) + f.flush() == text


def test_no_content_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    f = _filter()
    f.feed("Offen sind 2, 3, 4, 5, 6. ")
    assert "2, 3" not in caplog.text and "numlist" in caplog.text


def test_live_transcription_aborts_number_list() -> None:
    from agent.relay import RelayAgent

    agent = RelayAgent(instructions="x", speakers=None)
    hits: list[int] = []
    agent.on_number_list = lambda: hits.append(1) or True

    async def gen(chunks):  # noqa: ANN001, ANN202
        for c in chunks:
            yield c

    async def run(chunks):  # noqa: ANN001, ANN202
        return [c async for c in agent.transcription_node(gen(chunks), None)]

    out = asyncio.run(run(["Offen sind ", "2, 3, ", "4, 5, ", "6, 7."]))
    assert hits == [1] and "6, 7." not in "".join(out)
    hits.clear()
    out = asyncio.run(run(["Frage fünf ", "ist offen."]))   # Positivkontrolle
    assert hits == [] and "".join(out) == "Frage fünf ist offen."


def test_overview_tail_names_content_not_numbers() -> None:
    assert "nie eine Reihe von Nummern" in awareness.OVERVIEW_TAIL
    assert "never a series of numbers" in awareness.OVERVIEW_TAIL_EN
