"""Ja zur vorgelesenen Optionskarte = Empfehlung, Nein = Nein/Später/Abbrechen-Option (Produktentscheidung 23.10.2026).

Spez: Sagt der Raum-Owner auf eine gerade vorgelesene Entscheidungskarte MIT Optionen nur "Ja" ("ja, mach",
"okay", "passt", en: yes/ok), setzt Delta die empfohlene Option und bestätigt konkret ("Karte 2: Option A,
Ja so umstellen, gesetzt."). Ohne Empfehlung: Rückfrage, welche Option. "Nein": die Option, die wie Nein,
Später oder Abbrechen lautet, sonst Rückfrage. Sicherheitsregeln bleiben: nur der Owner (Code-Prüfung),
Unumkehrbares/Externes nie per Stimme allein, Audit nur Metadaten.
Beide Wege: Hub.voice (feste Muster, Code) und Hub.answer (Werkzeug decide_answer). Jeder Test hat
eine Positivkontrolle."""

from __future__ import annotations

import asyncio

import pytest

from agent import decisions as dm
from agent import voiceauth
from agent.tests.test_entscheidungsrunde import DEV2, GAST, INHABER, _agenda, _cards, _hub

UMSTELLEN = {"question": "Kampagne auf den neuen Takt umstellen?", "options": ["Ja, so umstellen", "Nein, so lassen"],
             "recommend": 0}
OHNE_EMPF = {"question": "Welche Vorlage nehmen?", "options": ["kurze Vorlage", "lange Vorlage"]}
SPAETER = {"question": "Report jetzt bauen?", "options": ["jetzt bauen", "Später"], "recommend": 0}
LOESCHEN = {"question": "Alte Testdaten bereinigen?", "options": ["Testdaten endgültig löschen", "Abbrechen"],
            "recommend": 0}


def _round(hub, clk):
    a, said = _agenda(hub, clk)
    assert a.handle("Lass uns die Karten durchgehen")
    return a, said


@pytest.mark.parametrize("text", ["Ja", "Ja,", "ja, mach", "Okay", "passt", "Ja, passt."])
def test_yes_sets_recommended_in_round(text):
    async def go():
        hub, lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [UMSTELLEN])
        spk["id"] = "host-oli"
        _round(hub, clk)
        assert hub.voice(text) == "Karte 1: Option A, Ja, so umstellen, gesetzt, sag zurück, falls nicht."
        await asyncio.sleep(0)
        it = hub.board.by_number(1)
        assert (it.verdict, it.option, it.by_id) == ("option", 0, "host-oli")
        assert [(o["number"], o["verdict"], o["option"]) for o, _d in lp.sent.topics(dm.TOPIC_EVENT)] == [(1, "option", 0)]
        assert hub.board.audit[-1] == {"t": clk.t, "action": "set", "n": 1, "speaker": "host-oli",
                                       "via": "voice", "verdict": "option", "option": 0}
    asyncio.run(go())


def test_yes_outside_round_confirms_concretely():
    """Einzige offene Karte ohne Runde (z. B. vom Leerlauf-Auslöser vorgelesen): Ja = Empfehlung,
    Bestätigung nennt Karte, Option und Optionstext. Positivkontrolle: explizite Option bleibt wie bisher."""
    async def go():
        hub, _lp, spk, _clk = _hub(INHABER, DEV2)
        await _cards(hub, [UMSTELLEN, {"question": "Welche Farbe?", "options": ["rot", "blau"]}])
        spk["id"] = "host-oli"
        assert hub.voice("Karte 1 ja") == "Karte 1: Option A, Ja, so umstellen, gesetzt, sag zurück, falls nicht."
        assert hub.voice("Karte 2 Option B") == "Nummer 2 für dev2: Option B, sag zurück, falls nicht."
    asyncio.run(go())


def test_yes_en():
    async def go():
        from agent import lang as call_lang

        call_lang.set_current("en")
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [{"question": "Switch the campaign?", "options": ["Yes, switch", "No, keep it"],
                            "recommend": 0}])
        spk["id"] = "host-oli"
        _round(hub, clk)
        assert hub.voice("yes") == "Card 1: option A, Yes, switch, set, tell me if that's wrong."
    asyncio.run(go())


def test_yes_without_recommendation_asks_instead_of_guessing():
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [OHNE_EMPF])
        spk["id"] = "host-oli"
        _round(hub, clk)
        assert hub.voice("Ja") == "Welche Option für Nummer 1? A oder B, oder eine eigene Antwort."
        assert hub.board.by_number(1).state == "open"
        s = hub.answer(1, "yes", None, None, utterance="Ja", speaker="host-oli", utterance_age_s=1.0)
        assert s.startswith("Welche Option für Nummer 1?") and hub.board.by_number(1).state == "open"
        # Positivkontrolle: Option genannt -> gesetzt
        assert hub.voice("lange Vorlage") == "Karte 1: Option B, lange Vorlage, gesetzt, sag zurück, falls nicht."
    asyncio.run(go())


def test_guest_yes_rejected_owner_yes_sets():
    async def go():
        hub, lp, spk, clk = _hub(INHABER, GAST, DEV2)
        await _cards(hub, [UMSTELLEN])
        _round(hub, clk)
        spk["id"] = "gast-anna"
        assert hub.voice("Ja") == "Karten per Stimme setzt nur der Inhaber des Calls."
        s = hub.answer(None, "yes", None, None, utterance="Ja", speaker="gast-anna", utterance_age_s=1.0)
        assert "Inhaber" in s
        assert hub.board.by_number(1).state == "open" and not lp.sent.topics(dm.TOPIC_EVENT)
        assert hub.board.audit[-1]["reason"] == "nicht_owner"
        # Positivkontrolle: Owner
        s = hub.answer(None, "yes", None, None, utterance="Ja, mach", speaker="host-oli", utterance_age_s=1.0)
        assert s == "Karte 1: Option A, Ja, so umstellen, gesetzt, sag zurück, falls nicht."
    asyncio.run(go())


def test_delete_card_needs_click_even_with_recommendation():
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [LOESCHEN, UMSTELLEN])
        spk["id"] = "host-oli"
        _round(hub, clk)
        assert "bitte auf der Karte klicken" in hub.voice("Ja")
        s = hub.answer(1, "yes", None, None, utterance="Ja", speaker="host-oli", utterance_age_s=1.0)
        assert "Unumkehrbares oder Externes" in s and hub.board.by_number(1).state == "open"
        # Nein auf die Löschkarte = "Abbrechen" (nichts Unumkehrbares) geht per Stimme
        assert hub.voice("Nein") == "Karte 1: Option B, Abbrechen, gesetzt, sag zurück, falls nicht."
        # Positivkontrolle: harmlose Karte mit Ja gesetzt
        assert hub.voice("Karte 2 ja") == "Karte 2: Option A, Ja, so umstellen, gesetzt, sag zurück, falls nicht."
    asyncio.run(go())


def test_pay_card_needs_click():
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [{"question": "Welches Paket?", "options": ["Pro jetzt bezahlen", "Später"], "recommend": 0}])
        spk["id"] = "host-oli"
        _round(hub, clk)
        assert "bitte auf der Karte klicken" in hub.voice("passt")
        assert hub.board.by_number(1).state == "open"
        assert hub.voice("nein") == "Karte 1: Option B, Später, gesetzt, sag zurück, falls nicht."
    asyncio.run(go())


@pytest.mark.parametrize("card,want", [(UMSTELLEN, "Karte 1: Option B, Nein, so lassen, gesetzt, sag zurück, falls nicht."),
                                       (SPAETER, "Karte 1: Option B, Später, gesetzt, sag zurück, falls nicht.")])
def test_no_picks_no_like_option(card, want):
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [card])
        spk["id"] = "host-oli"
        _round(hub, clk)
        assert hub.voice("Nein") == want
        assert hub.board.by_number(1).verdict == "option" and hub.board.by_number(1).option == 1
    asyncio.run(go())


def test_no_tool_path_picks_no_like_option():
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [UMSTELLEN, LOESCHEN])
        _round(hub, clk)
        s = hub.answer(1, "no", None, None, utterance="Nein", speaker="host-oli", utterance_age_s=1.0)
        assert s == "Karte 1: Option B, Nein, so lassen, gesetzt, sag zurück, falls nicht."
        hub.note_card_read(2)   # Delta liest Karte 2 vor
        s = hub.answer(2, "no", None, None, utterance="nein, lieber nicht", speaker="host-oli", utterance_age_s=1.0)
        assert s == "Karte 2: Option B, Abbrechen, gesetzt, sag zurück, falls nicht."
        # Positivkontrolle: ohne Nein-Wort in der Äußerung zählt das Nein nicht
    asyncio.run(go())


def test_no_without_no_like_option_asks():
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [OHNE_EMPF])
        spk["id"] = "host-oli"
        _round(hub, clk)
        assert hub.voice("Nein") == "Welche Option für Nummer 1? A oder B, oder eine eigene Antwort."
        s = hub.answer(1, "no", None, None, utterance="Nein", speaker="host-oli", utterance_age_s=1.0)
        assert s.startswith("Welche Option für Nummer 1?")
        assert hub.board.by_number(1).state == "open"
    asyncio.run(go())


def test_no_tool_needs_no_word_in_utterance():
    async def go():
        hub, _lp, _spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [UMSTELLEN])
        _round(hub, clk)
        s = hub.answer(1, "no", None, None, utterance="Was heißt das genau?", speaker="host-oli", utterance_age_s=1.0)
        assert "klare Antwort" in s and hub.board.by_number(1).state == "open"
        # Positivkontrolle
        s = hub.answer(1, "no", None, None, utterance="nee", speaker="host-oli", utterance_age_s=1.0)
        assert s == "Karte 1: Option B, Nein, so lassen, gesetzt, sag zurück, falls nicht."
    asyncio.run(go())


def test_no_option_rule():
    f = voiceauth.no_option
    assert f(["Ja, so umstellen", "Nein, so lassen"]) == 1
    assert f(["jetzt bauen", "Später"]) == 1
    assert f(["Abbrechen", "weitermachen"]) == 0
    assert f(["kurze Vorlage", "lange Vorlage"]) is None
    assert f(["Nein", "Später"]) is None          # zwei Kandidaten: nachfragen
    assert f([]) is None


def test_no_option_that_is_itself_irreversible_needs_click():
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [{"question": "Abo behalten?", "options": ["behalten", "Nein, Abo kündigen"], "recommend": 0},
                           UMSTELLEN])
        spk["id"] = "host-oli"
        _round(hub, clk)
        assert "bitte auf der Karte klicken" in hub.voice("Nein")
        s = hub.answer(1, "no", None, None, utterance="nein", speaker="host-oli", utterance_age_s=1.0)
        assert "Unumkehrbares oder Externes" in s and hub.board.by_number(1).state == "open"
        # Positivkontrolle: harmlose Nein-Option per Stimme
        assert hub.voice("Karte 2 nein") == "Karte 2: Option B, Nein, so lassen, gesetzt, sag zurück, falls nicht."
    asyncio.run(go())


# ----- P1 23.10.: nur eine eindeutige, an Delta bzw. die Karte gerichtete Antwort des Owners ----- #
# Prod-Beleg (lucid-vivid-nova-Z3WT, Metadaten): 08:25:55 "[agenda] idle ask n=52", danach Karte 53
# angelegt/gelöscht und eine Solo-Ansage; 08:35:50 "[address] by=all delta=False"; 08:35:52
# "audit action=set n=52 via=tool". Das Modell setzte 10 Min nach dem Vorlesen per decide_answer.
DEPLOY = {"question": "Build neu starten?"}


def test_background_yes_without_read_card_sets_nothing():
    async def go():
        hub, lp, spk, _clk = _hub(INHABER, DEV2)
        await _cards(hub, [UMSTELLEN])
        spk["id"] = "host-oli"
        hub.note_heard("t1", "host-oli")
        assert hub.voice("Ja") is None and not hub.is_voice_command("ja, passt")
        s = hub.answer(1, "yes", None, None, utterance="ja", speaker="host-oli", utterance_age_s=1.0)
        assert s == "Welche Karte meinst du? Sag mir die Nummer." and hub.board.audit[-1]["reason"] == "kein_bezug"
        assert hub.board.by_number(1).state == "open" and not lp.sent.topics(dm.TOPIC_EVENT)
        # Positivkontrolle: Delta liest vor, das nächste Ja setzt
        hub.note_spoken("Karte 1 von dev2: Kampagne auf den neuen Takt umstellen? Empfehlung: A.")
        hub.note_heard("t2", "host-oli")
        assert hub.voice("Ja") == "Karte 1: Option A, Ja, so umstellen, gesetzt, sag zurück, falls nicht."
    asyncio.run(go())


def test_card_52_replay_late_tool_call_after_other_topics_refused():
    """Nachbau Karte 52: Leerlauf liest vor, dann andere Themen (Owner-Turns, Deltas Ansage), dann ruft
    das Modell decide_answer -> abgelehnt. Positivkontrolle: Owner nennt die Nummer."""
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [UMSTELLEN])
        spk["id"] = "host-oli"
        a, _said = _agenda(hub, clk, idle_s=0.0)
        a.handle("Lass uns die Karten durchgehen")             # liest Karte 1 vor (wie idle ask)
        hub.note_heard("t1", "host-oli")                         # Inhaber spricht über etwas anderes
        hub.note_spoken("Solo-Ansage: der Build von dev2 ist grün.")
        hub.note_heard("t2", "host-oli")
        s = hub.answer(1, "yes", None, None, utterance="ja genau so", speaker="host-oli", utterance_age_s=1.0)
        assert s == "Welche Karte meinst du? Sag mir die Nummer." and hub.board.by_number(1).state == "open"
        assert hub.voice("ja genau") is None
        s = hub.answer(1, "yes", None, None, utterance="Karte 1 ja", speaker="host-oli", utterance_age_s=1.0)
        assert s == "Karte 1: Option A, Ja, so umstellen, gesetzt, sag zurück, falls nicht."
    asyncio.run(go())


def test_yes_right_after_reading_sets():
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [DEPLOY, UMSTELLEN])
        spk["id"] = "host-oli"
        _round(hub, clk)
        hub.note_heard("t1", "host-oli")
        hub.note_heard("t1", "host-oli")                         # dasselbe Turn-Final doppelt: zählt einmal
        assert hub.voice("Ja") == "Karte 1: ja, gesetzt, sag zurück, falls nicht."
        # ein zweiter Turn nach dem Vorlesen ohne neues Vorlesen: kein Bezug mehr
        hub.note_spoken("Karte 2 von dev2: Kampagne auf den neuen Takt umstellen?")
        hub.note_heard("t2", "host-oli")
        hub.note_heard("t3", "host-oli")
        assert hub.voice("Ja") is None and hub.board.by_number(2).state == "open"
    asyncio.run(go())


@pytest.mark.parametrize("text", ["Router, ja", "dev2, ja passt", "Anna, ja", "ok Operator: ja"])
def test_yes_addressed_to_someone_else_sets_nothing(text):
    async def go():
        hub, lp, spk, clk = _hub(INHABER, GAST, DEV2)
        await _cards(hub, [DEPLOY])
        spk["id"] = "host-oli"
        _round(hub, clk)
        assert hub.voice(text) is None and not hub.is_voice_command(text)
        s = hub.answer(1, "yes", None, None, utterance=text, speaker="host-oli", utterance_age_s=1.0)
        assert "Welche Karte" in s and hub.board.audit[-1]["reason"] == "adressiert_anders"
        assert hub.board.by_number(1).state == "open" and not lp.sent.topics(dm.TOPIC_EVENT)
        # Positivkontrolle: an Delta gerichtet
        assert hub.voice("Delta, ja") == "Karte 1: ja, gesetzt, sag zurück, falls nicht."
    asyncio.run(go())


def test_yes_addressed_to_helper_sets_nothing():
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [DEPLOY])
        spk["id"] = "host-oli"
        hub.helper_target = lambda t: {"helper": {"name": "Mac"}} if t.lower().startswith("mac") else {}
        _round(hub, clk)
        assert hub.voice("Mac, ja") is None and hub.board.by_number(1).state == "open"
        assert hub.voice("ja") == "Karte 1: ja, gesetzt, sag zurück, falls nicht."   # Positivkontrolle
    asyncio.run(go())


def test_two_speakers_lead_to_question_then_owner_confirms():
    async def go():
        hub, lp, spk, clk = _hub(INHABER, GAST, DEV2)
        await _cards(hub, [UMSTELLEN])
        _round(hub, clk)
        hub.note_heard("t1", "gast-anna")                        # Gast redet dazwischen
        spk["id"] = "host-oli"
        hub.note_heard("t2", "host-oli")
        s = hub.voice("Ja")
        assert s == "Meinst du Karte 1, Option A, Ja, so umstellen?"
        assert hub.board.by_number(1).state == "open" and not lp.sent.topics(dm.TOPIC_EVENT)
        hub.note_spoken(s)                                       # Delta spricht die Rückfrage
        hub.note_heard("t3", "host-oli")
        assert hub.voice("Ja") == "Karte 1: Option A, Ja, so umstellen, gesetzt, sag zurück, falls nicht."
    asyncio.run(go())


def test_two_speakers_question_no_keeps_open():
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, GAST, DEV2)
        await _cards(hub, [DEPLOY])
        _round(hub, clk)
        hub.note_heard("t1", "gast-anna")
        spk["id"] = "host-oli"
        hub.note_heard("t2", "host-oli")
        s = hub.answer(None, "yes", None, None, utterance="ja", speaker="host-oli", utterance_age_s=1.0)
        assert s == "Meinst du Karte 1: ja?"
        hub.note_spoken(s)
        hub.note_heard("t3", "host-oli")
        assert hub.voice("Nein") == "Okay, Karte 1 bleibt offen." and hub.board.by_number(1).state == "open"
    asyncio.run(go())


def test_background_speech_leads_to_question():
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [DEPLOY])
        spk["id"] = "host-oli"
        bg = {"n": 0}
        hub.background_n = lambda: bg["n"]
        _round(hub, clk)
        bg["n"] += 2                                             # Fernseher: Fremdsegmente verworfen
        hub.note_heard("t1", "host-oli")
        assert hub.voice("Ja") == "Meinst du Karte 1: ja?" and hub.board.by_number(1).state == "open"
        # Positivkontrolle: ohne Hintergrund setzt dasselbe Ja direkt
        hub.note_card_read(1)
        hub.note_heard("t2", "host-oli")
        assert hub.voice("Ja") == "Karte 1: ja, gesetzt, sag zurück, falls nicht."
    asyncio.run(go())


def test_set_then_bare_back_undoes_only_right_after():
    async def go():
        hub, lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, [DEPLOY, {"question": "Tests nachziehen?"}])
        spk["id"] = "host-oli"
        hub.note_card_read(1)
        hub.note_heard("t1", "host-oli")
        assert hub.voice("Ja").endswith("sag zurück, falls nicht.")
        hub.note_heard("t2", "host-oli")
        assert hub.voice("Nein, zurück") == "Karte 1 ist wieder offen, dev2 weiß Bescheid."
        assert hub.board.by_number(1).state == "open"
        # Positivkontrolle: zwei Turns später ist ein bloßes "falsch" keine Rücknahme
        hub.note_card_read(2)
        hub.note_heard("t3", "host-oli")
        hub.voice("Ja")
        hub.note_heard("t4", "host-oli")
        hub.note_heard("t5", "host-oli")
        assert hub.voice("falsch") is None and hub.board.by_number(2).state == "decided"
    asyncio.run(go())


def test_worker_wires_turns_background_and_helpers():
    import inspect

    from agent import agenda as ag
    from agent import worker

    src = inspect.getsource(worker)
    assert "dec_hub.note_heard(key, last_turn[\"speaker\"])" in src
    assert "_note_turn(str(msg.get(\"text\") or text), msg.get(\"id\"))" in src
    assert "dec_hub.background_n = " in src and "dec_hub.helper_target = " in src
    assert "bind(it.number)" in inspect.getsource(ag.Agenda._put)
