"""Anrede neutral (Produktentscheidung 05.11.2026: "nimm mal bitte die Geschlechts Personalisierung raus. Das
passt nicht immer."; Anlass: Delta sagte "meine Helferin Timo, da sie ...").

Agenten bekommen nie ein Wort, einen Artikel oder ein Pronomen aus dem Stimmengeschlecht: beim
Namen, sonst "Agent". Die Prompt-Regel (alle Kerne, v5, Teilnehmerliste) verlangt Namen statt
er/sie bzw. Helferin/Helfer, auch für Menschen. voice_gender bleibt nur für die Stimmenauswahl.
Positivkontrolle: der Katalog unterscheidet die Stimmen weiterhin, die Anrede aber nicht.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from agent import activity, core, opvoice, participants, statustakt, v5graph, worker
from agent import lang as call_lang
from agent import solo as solo_mode

FEMALE, MALE = "de-DE-Chirp3-HD-Leda", "de-DE-Chirp3-HD-Orus"
_GENDERED = re.compile(r"\b(Helferin|Helfer|meine|mein|die|der|sie|er)\b")


@pytest.fixture(autouse=True)
def _de(monkeypatch):
    monkeypatch.setattr(call_lang, "is_en", lambda: False)


def test_katalog_bleibt_fuer_stimmenauswahl():
    assert set(opvoice.CHIRP3_HD_VOICES) == opvoice.FEMALE_VOICES | opvoice.MALE_VOICES
    assert opvoice.voice_gender(FEMALE) == "f" and opvoice.voice_gender(MALE) == "m"   # Positivkontrolle


def _op(ident, name, voice):
    return SimpleNamespace(identity=ident, name=name,
                           attributes={"vh.role": "agent", "vh.name": name, "vh.voice": voice})


def _room(*ps):
    return SimpleNamespace(remote_participants={p.identity: p for p in ps})


def _people(voice):
    return participants.participants(_room(_op("a", "Timo", voice)), is_human=lambda p: False,
                                     is_operator=lambda p: True)


def test_anrede_identisch_bei_weiblicher_und_maennlicher_stimme(monkeypatch):
    f, m = _people(FEMALE), _people(MALE)
    assert f == m == [("a", "Timo", "Agent")]
    blk_f, blk_m = participants.participants_block(f), participants.participants_block(m)
    assert blk_f == blk_m
    assert "Timo (Agent)" in blk_f
    assert "meine Helferin\" (sie)" not in blk_f and "mein Helfer\" (er)" not in blk_f
    assert "(Helferin)" not in blk_f and "(Helfer)" not in blk_f
    assert core.NEUTRAL_RULE in blk_f
    monkeypatch.setattr(call_lang, "is_en", lambda: True)
    assert core.NEUTRAL_RULE_EN in participants.participants_block(f)


@pytest.mark.parametrize("first", [True, False])
def test_helfer_ref_nur_name(first, monkeypatch):
    monkeypatch.setattr(solo_mode, "first_person", lambda: first)
    assert statustakt._helper_ref("Timo", False) == "Timo"
    assert statustakt._helper_ref("Timo", True) == "Timo"
    assert statustakt._helper_ref(None, False) == "ein Agent"
    say = statustakt.helper_say("Tests laufen", "Timo")
    assert "Helferin Timo" not in say and "Helfer Timo" not in say


def test_join_ansage_ohne_geschlecht(monkeypatch):
    monkeypatch.setattr(solo_mode, "is_solo", lambda: False)
    assert worker.join_announce_text(["Timo"]) == "Timo ist jetzt im Call und hört zu."
    assert worker.join_announce_text([""]) == "Ein Agent ist jetzt im Call und hört zu."
    assert not _GENDERED.search(worker.join_announce_text([""]).replace("Ein Agent", ""))


def test_relay_regel_ohne_helfer_beispiel():
    lines = ["10:00:00 relay: Helfer Timo: baut"]
    assert "mein Helfer" not in activity.relay_rule(lines, True, False)
    assert "my helper" not in activity.relay_rule(lines, True, True)


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("en", [False, True])
def test_neutral_regel_in_allen_kernen(first, en, monkeypatch):
    monkeypatch.setattr(solo_mode, "first_person", lambda: first)
    monkeypatch.setattr(call_lang, "is_en", lambda: en)
    monkeypatch.setattr(call_lang, "_current", call_lang.EN if en else call_lang.DE)
    rule = core.NEUTRAL_RULE_EN if en else core.NEUTRAL_RULE
    assert rule in core.core_normal("Claude")
    assert rule in core.core_live("Claude")


def test_neutral_regel_inhalt_und_v5():
    assert "Namen" in core.NEUTRAL_RULE and "Helferin" in core.NEUTRAL_RULE and "Geschlecht" in core.NEUTRAL_RULE
    assert "name" in core.NEUTRAL_RULE_EN and "she" in core.NEUTRAL_RULE_EN
    assert core.NEUTRAL_RULE in v5graph.v5_core("Claude")
    assert "\n10. " in v5graph.v5_core("Claude", visual=True)
