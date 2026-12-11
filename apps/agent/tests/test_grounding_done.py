"""Nur "erledigt" ist fertig (Produktentscheidung 18.10.2026, Live-Call): Board doing "CI für PR 409 läuft
gerade (noch NICHT grün)" wurde zu "PR 409 ist jetzt auch durch und grün", doing "schließt die
2 offenen Demo-Positionen" zu "Ich habe die zwei offenen Demo-Positionen geschlossen".
Plus 2A: "Das beantwortet am besten Inhaber." nur bei echter Vokativ-Frage eines Agenten an Delta.

Positivkontrolle: alle Regel-Tests sind auf origin/main (d443c06) rot (Regel fehlt), die 2A-Tests
mit "Delta-Fix ... Soll ich das anstoßen?" ebenso (Einwurf kam)."""

from __future__ import annotations

from agent import lang, solo
from agent.board import board_block
from agent.core import core_normal
from agent.relay import asks_delta_question
from agent.statustakt import stream_instruction
from agent.tests.test_address_priority import _world
from agent.tests.test_multi_operator import DS, _finish_all, _pkt

CI = "CI für PR 409 läuft gerade (noch NICHT grün)"
DEMO = "ein Hintergrund-Agent schließt die 2 offenen Demo-Positionen"
BOARD = {"doing": CI, "open": [DEMO], "done": ["PR 408 gemergt"], "faq": []}


def _solo() -> None:
    solo.set_current(True)
    solo.set_present(True)


def _has_rule_de(text: str) -> None:
    assert "nie in der Vergangenheit" in text
    assert "wörtlich unter erledigt" in text
    for w in ("grün", "durch", "gemergt", "deployt", "geschlossen"):
        assert w in text


def _has_rule_en(text: str) -> None:
    assert "never in the past tense" in text
    assert "literally stands under done" in text
    for w in ("green", "passed", "merged", "deployed", "closed"):
        assert w in text


def test_solo_core_rule_de_en():
    _solo()
    de = core_normal("Claude")
    _has_rule_de(de)
    assert "machst gerade oder offen" in de and "ich bin dran" in de
    lang.set_current("en")
    _has_rule_en(core_normal("Claude"))


def test_solo_board_block_rule_de_en():
    _solo()
    out = board_block(BOARD, "Claude")
    assert CI in out
    _has_rule_de(out)
    assert "machst gerade oder offen" in out
    lang.set_current("en")
    _has_rule_en(board_block(BOARD, "Claude"))


def test_non_solo_board_block_rule_de_en():
    out = board_block(BOARD, "Claude")
    assert "macht gerade:" in out
    _has_rule_de(out)
    assert "macht gerade oder offen" in out and "dritten Person" in out
    lang.set_current("en")
    out = board_block(BOARD, "Claude")
    _has_rule_en(out)
    assert "third person" in out


def test_board_block_without_fields_has_no_rule():
    assert board_block({"doing": "", "open": [], "done": [], "faq": []}, "Claude") == (
        " Sprich von Claude immer in der dritten Person, nie als ich.")


def test_stream_instruction_keeps_labels_and_rule():
    items = [("doing", CI), ("done", "PR 408 gemergt"), ("open", DEMO)]
    out = stream_instruction(items)
    assert f'mache gerade: "{CI}"' in out
    assert 'erledigt: "PR 408 gemergt"' in out
    assert f'offen: "{DEMO}"' in out
    _has_rule_de(out)
    assert "Jeder Punkt behält seine Art" in out
    assert "nie in einem Satz vermischen" in out
    lang.set_current("en")
    out = stream_instruction(items)
    assert f'doing now: "{CI}"' in out and 'done: "PR 408 gemergt"' in out
    _has_rule_en(out)
    assert "Never mix ongoing and done items in one sentence" in out


# ----- 2A: Verweis an den Menschen nur bei echter Frage an Delta ------------------------
def test_asks_delta_question_vocative_and_question_only():
    assert asks_delta_question("Delta, weißt du, wo die Logs liegen?")
    assert asks_delta_question("Kannst du das prüfen, Delta?")
    assert asks_delta_question("Ok. Delta: läuft das?")
    assert not asks_delta_question("Delta-Fix ist drin. Soll ich das anstoßen?")
    assert not asks_delta_question("Delta, der Fix ist drin.")          # keine Frage
    assert not asks_delta_question("Soll ich das anstoßen?")
    assert not asks_delta_question("Delta prüft das gleich. Passt das so?")


async def test_operator_question_to_human_no_delta_notice():
    session, agent, room, h = _world()
    await h.on_say(_pkt(DS, {"text": "Delta-Fix ist drin. Soll ich das anstoßen?", "seq": 1}))
    await _finish_all(session)
    assert not [t for t in session.said if t.startswith("Das beantwortet")]
    await h.on_say(_pkt(DS, {"text": "Delta, weißt du, wo die Logs liegen?", "seq": 2}))
    await _finish_all(session)                                          # Positivkontrolle
    assert [t for t in session.said if t.startswith("Das beantwortet")] == [
        "Das beantwortet am besten Inhaber."]


async def test_solo_never_delta_notice():
    _solo()
    session, agent, room, h = _world()
    await h.on_say(_pkt(DS, {"text": "Delta, weißt du, wo die Logs liegen?", "seq": 1}))
    await _finish_all(session)
    assert not [t for t in session.said if t.startswith("Das beantwortet")]
