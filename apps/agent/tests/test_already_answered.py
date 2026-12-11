"""Delta fragt nie, was der Nutzer schon beantwortet hat (Produktentscheidung 26.10.2026, Live-Bug: Karte zur
Google-Umstellung vorgelesen, obwohl Inhaber schon geantwortet hatte). Code entscheidet, kein Modellurteil."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent import already_answered as aa
from agent import awareness
from agent import lang as call_lang
from agent.agenda import Agenda
from agent.tests.test_decisions import _PEERS, _hub, _rpc


@pytest.fixture(autouse=True)
def de():
    call_lang.set_current("de")
    yield
    call_lang.set_current("de")


def _card(question="Google-Umstellung jetzt durchführen?", created=100.0, state="open", options=None):
    return SimpleNamespace(id="c1", number=1, question=question, options=options or [], created=created, state=state)


def test_repro_user_answered_after_card_created():
    log = aa.UserLog()
    log.add("ja, mach die Google-Umstellung", at=150.0)
    r = aa.check(_card(), log)
    assert r == ("said", "ja, mach die Google-Umstellung")
    assert "Du hast schon gesagt" in aa.confirm_sentence(r[1], en=False)


def test_utterance_before_card_does_not_count():
    log = aa.UserLog()
    log.add("ja, mach die Google-Umstellung", at=50.0)
    assert aa.check(_card(), log) is None


def test_decided_card_is_answered_any_origin():
    assert aa.check(_card(state="decided"), aa.UserLog()) == ("decided", None)


def test_positive_control_other_topic_still_asks():
    log = aa.UserLog()
    log.add("Wie läuft eigentlich das Deployment der Rechnungen?", at=150.0)
    log.add("Ich brauche gleich einen Kaffee", at=160.0)
    assert aa.check(_card(), log) is None


def test_user_question_about_it_is_no_answer():
    log = aa.UserLog()
    log.add("Was ist die Google-Umstellung genau?", at=150.0)
    assert aa.check(_card(), log) is None


def test_single_shared_word_is_not_enough():
    log = aa.UserLog()
    log.add("Google ist heute langsam", at=150.0)
    assert aa.check(_card(), log) is None


def test_prompt_block_lists_only_answered_cards():
    log = aa.UserLog()
    log.add("ja, mach die Google-Umstellung", at=150.0)
    assert "Google-Umstellung" in aa.prompt_block([_card()], log, en=False)
    assert aa.prompt_block([_card()], aa.UserLog(), en=False) == ""


def test_confirmed_only_once():
    c, conf = _card(), aa.Confirmed()
    assert conf.first(c) and not conf.first(c)


def test_rule_in_prompt_all_variants():
    for en in (False, True):
        for solo in (False, True):
            txt = awareness.snapshot_rules(en=en, solo=solo)
            assert (awareness.NO_REASK_EN if en else awareness.NO_REASK_DE) in txt


async def _setup(log):
    hub, _lp = _hub(*_PEERS.values())
    out1 = await _rpc(hub, "dev2-bridge", {"question": "Google-Umstellung jetzt durchführen?"})
    out2 = await _rpc(hub, "dev2-bridge", {"question": "Rechnungen archivieren"})
    said: list[str] = []
    a = Agenda(hub, said.append, idle_s=0)
    hub.agenda = a
    aa.guard_agenda(a, log, said.append, en=lambda: False)
    return hub, a, said, out1, out2


def test_agenda_skips_answered_card_and_confirms():
    async def go():
        log = aa.UserLog()
        hub, a, said, out1, _o2 = await _setup(log)
        log.add("ja, mach die Google-Umstellung")   # nach dem Anlegen
        a.start()
        return a, said
    a, said = asyncio.run(go())
    assert any("Du hast schon gesagt" in s and "Google-Umstellung" in s for s in said)
    assert not any(s.startswith("Frage 1") or "Google-Umstellung jetzt" in s for s in said)
    assert 1 in a.done and a.current == 2   # weiter mit der nächsten


def test_agenda_positive_control_asks_when_user_talked_elsewhere():
    async def go():
        log = aa.UserLog()
        hub, a, said, *_ = await _setup(log)
        log.add("ich muss gleich los, Kaffee holen")
        a.start()
        return a, said
    a, said = asyncio.run(go())
    assert a.current == 1 and 1 not in a.done
    assert not any("Du hast schon gesagt" in s for s in said)
    assert any("Google-Umstellung" in s for s in said)


def test_agenda_decided_card_not_read_and_no_confirmation():
    async def go():
        log = aa.UserLog()
        hub, a, said, out1, _o2 = await _setup(log)
        hub.board.by_number(1).state = "decided"
        a.start()
        return a, said
    a, said = asyncio.run(go())
    assert not any("Google-Umstellung" in s for s in said)
    assert not any("Du hast schon gesagt" in s for s in said)
