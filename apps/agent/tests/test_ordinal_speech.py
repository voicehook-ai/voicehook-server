"""Produktentscheidung 10.11.2026 im Call (über Timo, wörtlich): „Du musst die Wörter über Zahlen wörtlich generieren.
Wenn Du 4 Punkts schreibst, dann liest der 4. Anstatt viertens. Musst viertens schreiben. Das muss im
Systemprompt von Delta fest integriert sein und nicht mehr rausgenommen werden.“

Schutz gegen das Entfernen: Fällt ORDINAL_RULE aus einem Kern (normal, live, solo, v5, DE und EN) oder
ordinal_speech.tts_transform aus den TTS-Transforms, schlägt dieser Test fehl. Nicht abschwächen, nicht
löschen; eine Änderung der Regel braucht Inhabers Ja.
"""
from __future__ import annotations

import asyncio

import pytest

from agent import core, ordinal_speech, v5graph, worker
from agent import lang as call_lang
from agent import solo as solo_mode
from agent.ordinal_speech import adverb, speak_ordinals


@pytest.mark.parametrize("raw,spoken", [
    ("Drei Punkte: 1. Kosten prüfen. 2. Daten laden. 4. Mail schicken.",
     "Drei Punkte: Erstens, Kosten prüfen. Zweitens, Daten laden. Viertens, Mail schicken."),
    ("1. Erster Schritt\n2. Zweiter Schritt", "Erstens, Erster Schritt\nZweitens, Zweiter Schritt"),
    ("Am 4. November um 14 Uhr.", "Am vierten November um 14 Uhr."),
    ("Bis zum 4.11. ist es fertig.", "Bis zum vierten November ist es fertig."),
    ("Das ist der 4. Punkt.", "Das ist der vierte Punkt."),
    ("Das ist zum 2. Mal passiert.", "Das ist zum zweiten Mal passiert."),
])
def test_ordnungszahl_wird_wort(raw, spoken):
    assert speak_ordinals(raw) == spoken


@pytest.mark.parametrize("raw", ["Es gibt 3. Nicht mehr.", "Version 2.5 ist live.", "Wir haben 12 Karten.",
                                 "Das kostet 12,50 Euro.", "Ohne Zahlen bleibt alles gleich."])
def test_anderes_bleibt(raw):
    assert speak_ordinals(raw) == raw


def test_adverb():
    assert [adverb(n) for n in (1, 2, 3, 4, 7, 20)] == [
        "erstens", "zweitens", "drittens", "viertens", "siebtens", "zwanzigstens"]


def _stream(chunks):
    async def src():
        for c in chunks:
            yield c

    async def go():
        return "".join([x async for x in ordinal_speech.tts_transform(src())])
    return asyncio.run(go())


def test_transform_haelt_kontext_ueber_chunks():
    """Gestreamt: "der " + "4" + "." + " Punkt" kommt getrennt, gesprochen wird "der vierte Punkt"."""
    assert _stream(["Das ist der ", "4", ".", " Punkt. ", "Am 4.", " November."]) == \
        "Das ist der vierte Punkt. Am vierten November."
    assert _stream(["Zwei Dinge: 1.", " Kosten. ", "2. Daten."]) == "Zwei Dinge: Erstens, Kosten. Zweitens, Daten."


def test_transform_englisch_unveraendert(monkeypatch):
    monkeypatch.setattr(call_lang, "_current", call_lang.EN)
    assert _stream(["On 4. November", " at 2."]) == "On 4. November at 2."


# ----- Schutz: fest im Prompt und in der Sprachausgabe -------------------------------------------

def _kerne() -> list[tuple[str, str]]:
    out, before = [], call_lang.current()
    try:
        for en in (False, True):
            call_lang.set_current("en" if en else "de")
            with pytest.MonkeyPatch.context() as mp:
                for solo in (False, True):
                    mp.setattr(solo_mode, "first_person", lambda solo=solo: solo)
                    out.append((f"normal en={en} solo={solo}", core.core_normal("Delta", "Inhaber")))
                    out.append((f"live en={en} solo={solo}", core.core_live("Delta", "Inhaber")))
    finally:
        call_lang.set_current(before)
    return out


def test_regel_steht_in_jedem_kern_genau_einmal():
    for name, text in _kerne():
        rule = core.ORDINAL_RULE_EN if "en=True" in name else core.ORDINAL_RULE
        assert text.count(rule) == 1, name


def test_regel_steht_in_v5():
    assert core.ORDINAL_RULE in v5graph.V5_RULES
    assert core.ORDINAL_RULE_EN in v5graph.V5_RULES_EN


def test_regel_inhalt_bleibt():
    assert "viertens" in core.ORDINAL_RULE and "am vierten November" in core.ORDINAL_RULE
    assert "fourth" in core.ORDINAL_RULE_EN


def test_transform_haengt_vor_der_sprachausgabe():
    assert ordinal_speech.tts_transform in worker.tts_transforms()


def test_zahlen_regel_nicht_mehr_doppelt():
    """Audit 10.11.: die Zahlen-Regel stand zweimal im Kern (zweites replace traf dieselbe Stelle)."""
    for name, text in _kerne():
        rule = core.NUMBERS_RULE_EN if "en=True" in name else core.NUMBERS_RULE
        assert text.count(rule) == 1, name
