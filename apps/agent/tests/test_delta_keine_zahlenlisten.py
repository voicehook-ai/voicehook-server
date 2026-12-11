"""P1, Produktentscheidung 22.10.2026 (zum 3./4. Mal): Delta liest keine Zahlenlisten, Tabellen oder Aufzählungen
mit Zahlen vor; statt der Liste die Kernaussage plus "Details auf der Karte". Erklären in mehreren
Sätzen bleibt erlaubt, nur die Liste selbst wird ersetzt (Korrektur Produktentscheidung 22.10.). Code entscheidet (numlist + outfilter + fester Satz),
die Regel im Kern bittet das Modell nur.

Warum es bisher durchrutschte (alles rot auf main vor diesem Fix):
  - LIST_MIN war 4: "offen sind 60, 61, 63" (drei Nummern) lief durch,
  - "60,61,63" ohne Leerzeichen war EIN Token (wie eine Dezimalzahl),
  - "erstens 0,43 zweitens 0,23" und "0,43 Euro, 0,23 Euro": Ordinal- und Einheitswörter brachen die Reihe,
  - Tabellen mit "|" bzw. Tab und "1. 2. 3." zählten nicht; der Satzfilter schnitt nach "1." ab,
  - feste Sätze (session.say) und der Regel-5-Satz "lies den ganzen Status vor" liefen am Filter vorbei.
"""

from __future__ import annotations

import pytest

from agent import core
from agent import lang as call_lang
from agent.numlist import NUMLIST_LINE, NUMLIST_LINE_EN, speakable, speaks_number_list
from agent.outfilter import SpeechFilter

LISTS = [
    "Offen sind 60, 61, 63.",                                          # Kartennummern, drei
    "Offen sind 60,61,63,64 und 66.",                                  # kommagetrennt ohne Leerzeichen
    "Offen sind die Karten 60, 61, 63, 64, 65, 66, 67, 68, 70 und 71.",
    "Erstens 0,43, zweitens 0,23, drittens 0,20.",                     # Aufzählung mit Beträgen
    "erstens 0,43 zweitens 0,23 drittens 0,20",
    "Gemini kostet 0,43 Euro, Claude 0,23 Euro und Google 0,20 Euro pro Minute.",
    "| Anbieter | Minute | Monat | | Gemini | 0,43 | 12,90 | | Claude | 0,23 | 6,90 |",   # Tabelle
    "Gemini\t0,43\t12,90",                                             # Tab-Struktur
    "1. Lead-Pause 2. Kosten 3. Stimmen",                              # nummerierte Aufzählung
    "Die Punkte: 1. Lead-Pause, 2. Kosten.",
    "Open are cards 60, 61 and 63.",                                   # englisch
    "First 0.43, second 0.23, third 0.20.",
    "Gemini costs 0.43 dollars, Claude 0.23 dollars and Google 0.20 dollars.",
    "Es ist 3,5 mal schneller, 20 Prozent weniger, 4 Tests rot.",      # Werte per Komma angereiht
]
KEEP = [
    "Am 21.10.2026 um 12:12 Uhr lief Version 0.21.3.",                 # Datum, Uhrzeit, Version
    "Der Call ist am 22. Oktober 2026 um 14:30 Uhr.",
    "Das kostet 0,43 Euro pro Minute.",                                # ein Betrag
    "Zehn Karten offen, die nächste ist die zur Lead-Pause.",
    "Karte 63 ist die zur Lead-Pause.",                                # eine Zahl auf Nachfrage
    "Zwischen 2 und 3 Uhr, dann um 5.",
    "Es sind dreiundzwanzig Fragen offen, zwei davon dringend.",
    "Erstens das Board, zweitens der Ring.",                           # Aufzählung ohne Zahlen
    "The call is on October 22, 2026 at 2:30 pm.",
    "That one costs 0.43 dollars, two of them are open.",
    "Ten cards are open, the next one is about the lead pause.",
    "Ich habe 3 von 5 Tests repariert, 2 fehlen noch.",                # Erklärung, keine Liste
    "Seit 2024 haben wir 300 Kunden, davon 40 aktiv.",
]

EXPLANATION = (   # mehrsätzige Erklärung ohne Zahlenliste: bleibt Wort für Wort
    "Die Lead-Pause greift, sobald ein Kontakt geantwortet hat. Dann stoppt die Sequenz für "
    "diesen Kontakt, die anderen laufen weiter. Das spart Nachfass-Mails an Leute, die schon "
    "reagiert haben. Kosten pro Minute liegen bei 0,43 Euro, das steht auch auf der Karte. "
    "Wenn du magst, erkläre ich dir noch, wie die Pause wieder aufgehoben wird. "
)


@pytest.mark.parametrize("text", LISTS)
def test_lists_detected(text: str) -> None:
    assert speaks_number_list(text)


@pytest.mark.parametrize("text", KEEP)
def test_dates_times_single_amounts_kept(text: str) -> None:   # Positivkontrolle
    assert not speaks_number_list(text)


def _filter() -> SpeechFilter:
    return SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                        prompt_texts=lambda: ())


def _run(chunks: list[str]) -> str:
    f = _filter()
    return "".join(f.feed(c) for c in chunks) + f.flush()


def test_filter_card_numbers_kurzform() -> None:
    out = _run(["Zehn Karten sind offen. ", "Offen sind 60, ", "61, 63, 64. "])
    assert out == "Zehn Karten sind offen. " + NUMLIST_LINE + " "
    assert NUMLIST_LINE == "Details auf der Karte."


def test_filter_numbered_list_streamed() -> None:
    # Satzfilter schnitt bisher nach "1." ab, jede Zeile hatte dann nur eine Zahl
    out = _run(["Drei Punkte sind offen. 1. ", "Lead-Pause 0,43 Euro. 2. Kosten ", "0,23 Euro. 3. Stimmen."])
    assert out.startswith("Drei Punkte sind offen. ") and "0,43" not in out and "0,23" not in out
    assert out.count(NUMLIST_LINE) == 1


def test_filter_cost_table_and_ordinals() -> None:
    out = _run(["Die Kosten pro Minute: erstens 0,43 zweitens 0,23 drittens 0,20. ", "Das war's."])
    assert "0,43" not in out and NUMLIST_LINE in out and "Das war's." in out
    out = _run(["| Gemini | 0,43 |\n| Claude | 0,23 |\n"])
    assert "0,43" not in out and NUMLIST_LINE in out


def test_filter_keeps_single_values() -> None:   # Positivkontrolle
    text = "Der Call ist am 22. Oktober 2026 um 14:30 Uhr. Das kostet 0,43 Euro pro Minute. "
    assert _run([text]) == text


def test_filter_keeps_multi_sentence_explanation() -> None:   # Gegenprobe (Korrektur 22.10.)
    assert _run([EXPLANATION[:70], EXPLANATION[70:]]) == EXPLANATION
    assert speakable(EXPLANATION.strip()) == EXPLANATION.strip()


def test_filter_replaces_only_the_list() -> None:
    out = _run(["Die Lead-Pause greift nach einer Antwort. ", "Offen sind 60, 61, 63. ",
                "Die nächste Karte ist die zur Lead-Pause, das erkläre ich gern genauer. "])
    assert out == ("Die Lead-Pause greift nach einer Antwort. " + NUMLIST_LINE + " "
                   "Die nächste Karte ist die zur Lead-Pause, das erkläre ich gern genauer. ")


def test_filter_english() -> None:
    call_lang.set_current("en")
    try:
        out = _run(["Ten cards are open. Open are 60, 61 and 63. "])
        assert out == "Ten cards are open. " + NUMLIST_LINE_EN + " "
        assert NUMLIST_LINE_EN == "The details are on the card."
    finally:
        call_lang.set_current("de")


def test_speakable_for_fixed_sentences() -> None:
    # feste Sätze (Bestätigung, Merkliste, Kartenrunde) laufen an der LLM-Pipeline vorbei
    assert speakable("Noch kurz von vorhin: offen sind 60, 61, 63.") == NUMLIST_LINE
    assert speakable("Karte 63: Option B, gesetzt. Kosten: 0,43, 0,23 und 0,20 Euro.") == (
        "Karte 63: Option B, gesetzt. " + NUMLIST_LINE)
    keep = "Karte 63: Option B, gesetzt. Am 22.10.2026 um 14:30 Uhr."
    assert speakable(keep) == keep                         # Positivkontrolle


@pytest.mark.parametrize("lang,needle", [("de", "Details auf der Karte"), ("en", "details are on the card")])
def test_prompt_rule_prominent(lang: str, needle: str) -> None:
    call_lang.set_current(lang)
    try:
        for text in (core.core_normal("Claude", visual=False), core.core_live("Claude")):
            head = text.split("\n1. ", 1)[0]          # vor Regel 1: ganz oben
            assert needle in head
    finally:
        call_lang.set_current("de")


def _card(context: str, question: str = "Lead-Pause aktivieren") -> object:
    from types import SimpleNamespace

    return SimpleNamespace(number=63, question=question, options=["ja", "nein"], recommend=0,
                           context=context, auto=False, who=lambda: "dev2")


def test_card_sentence_round_no_number_lists() -> None:
    # Entscheidungsrunde (#619): card_sentence spricht per session.say am Ausgabefilter vorbei
    from agent.agenda import card_sentence

    out = card_sentence(_card("Offen sind noch die Karten 60, 61, 64 und 66."), en=False)
    assert "60, 61" not in out and NUMLIST_LINE in out
    assert out.startswith("Karte 63 von dev2: Lead-Pause aktivieren?") and "dev2 empfiehlt A, ja." in out
    assert "Zur Wahl stehen A, ja, oder B, nein." in out   # Liste im Hintergrund nimmt die Optionen nicht mit
    out = card_sentence(_card("Kosten: erstens 0,43 zweitens 0,23 drittens 0,20."), en=False)
    assert "0,43" not in out and NUMLIST_LINE in out


def test_card_sentence_normal_card_unchanged() -> None:   # Positivkontrolle
    from agent.agenda import card_sentence

    ctx = "Moritz hat den Zugang am 22.10.2026 um 14:30 Uhr freigeschaltet, Kosten 0,43 Euro pro Minute."
    out = card_sentence(_card(ctx), en=False)
    assert out == ("Karte 63 von dev2: Lead-Pause aktivieren? " + ctx + " Zur Wahl stehen A, ja, oder B, "
                   "nein. dev2 empfiehlt A, ja. Was nimmst du?")
    assert NUMLIST_LINE not in out
