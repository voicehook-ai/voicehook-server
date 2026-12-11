"""Decision Board per freier Sprache (Bug 20.10.2026, Inhaber im Call): "Ja, ist freigegeben" zu
einer offenen Entscheidung blieb offen. parse_voice kannte ohne Nummer nur "Daumen hoch"/"Option B",
nie ein freies Ja (decisions._PATTERNS), Live hatte gar keinen Sprachweg (worker: nur `not live_mode`).

Soll (Code entscheidet): genau eine offene Entscheidung + eindeutiges Ja/Nein -> schließen und dem
Anleger (bzw. Helfer, sender) zustellen wie ein Klick; mehrere -> Rückfrage aus einem Pool, nie zweimal
gleich; "warte noch" -> offen; ein Ja zu einer anderen Frage von Delta schließt nichts.
Positivkontrolle: auf origin/main rot (parse_free, Hub.note_spoken, ask_which, _decision_live fehlen)."""

from __future__ import annotations

import asyncio
import inspect
import logging

import pytest

from agent import decisions as dm
from agent import lang as call_lang
from agent.decisions import parse_free, parse_voice
from agent.tests.test_decisions import _PEERS, _hub, _rpc


@pytest.fixture
def de():
    call_lang.set_current("de")
    yield
    call_lang.set_current("de")


@pytest.fixture
def en():
    call_lang.set_current("en")
    yield
    call_lang.set_current("de")


# ----- Parser --------------------------------------------------------------------------

@pytest.mark.parametrize("text,number,verdict", [
    ("Ja, ist freigegeben", None, "up"),
    ("Ja.", None, "up"),
    ("ja", None, "up"),
    ("Passt, mach", None, "up"),
    ("Go!", None, "up"),
    ("genehmigt", None, "up"),
    ("Delta, das ist freigegeben", None, "up"),
    ("Okay, kannst du machen", None, "up"),
    ("Nein, nicht freigeben", None, "down"),
    ("nein", None, "down"),
    ("abgelehnt", None, "down"),
    ("Nicht machen", None, "down"),
    ("Nummer zwei ist freigegeben", 2, "up"),
    ("freigegeben für drei", 3, "up"),
    ("Ja für Nummer zwei", 2, "up"),
    ("yes", None, "up"),
    ("Yes, approved", None, "up"),
    ("go ahead", None, "up"),
    ("sounds good, ship it", None, "up"),
    ("no, don't do it", None, "down"),
    ("rejected", None, "down"),
    ("number two is approved", 2, "up"),
])
def test_free_positive(text, number, verdict):
    cmd = parse_free(text)
    assert cmd is not None and (cmd.number, cmd.verdict, cmd.free) == (number, verdict, True)


@pytest.mark.parametrize("text", [
    "warte noch", "Nein, warte noch", "noch nicht", "Moment", "not yet", "wait", "hold on",
    "Ja, für zwei Personen bitte", "ja für zwei", "Ist das freigegeben?", "kannst du freigeben?",
    "Wie weit bist du?", "Ja, und schreib dann noch die Tests", "yes, and tell me the status",
    "thumbs up, great job everyone", "my answer is no", "Das ist meine Antwort auf alles", "",
    "Nummer zwei und Nummer drei sind freigegeben",
])
def test_free_negative(text):
    assert parse_free(text) is None


def test_fixed_patterns_unchanged():
    """Positivkontrolle der Bestandsmuster: bloßes ja bleibt für parse_voice kein Befehl."""
    assert parse_voice("ja") is None and parse_voice("Daumen hoch für zwei") == dm.VoiceCmd(2, "up")


# ----- Hub: eine offene Entscheidung --------------------------------------------------

def test_one_open_free_yes_closes_and_reaches_creator(de):
    async def go():
        hub, lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        a = await _rpc(hub, "dev2-bridge", {"question": "PR 449 mergen?"})
        # P1 23.10.: ohne vorgelesene Karte ist ein freies Ja kein Befehl (mitgehörtes Gespräch)
        assert hub.voice("Ja, ist freigegeben") is None and not hub.is_voice_command("Ja, ist freigegeben")
        hub.note_card_read(1)                                   # Delta liest Karte 1 vor
        assert hub.is_voice_command("Ja, ist freigegeben")
        assert hub.voice("Ja, ist freigegeben") == "Nummer 1 für dev2: ja, sag zurück, falls nicht."
        await asyncio.sleep(0.01)
        evs = lp.sent.topics(dm.TOPIC_EVENT)
        assert [(e["number"], e["verdict"], e["by"], d) for e, d in evs] == [(1, "yes", "Inhaber", ["dev2-bridge"])]
        it = hub.board.items[a["id"]]
        assert it.state == "decided" and it.via == "voice"
        # Board-Stand geht an die Menschen wie beim Klick
        ups = [o for o, _ in lp.sent.topics(dm.TOPIC_STATE) if o.get("op") == "upsert"]
        assert ups[-1]["item"]["state"] == "decided"
    asyncio.run(go())


def test_one_open_free_no_and_wait(de):
    async def go():
        hub, lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        a = await _rpc(hub, "dev2-bridge", {"question": "Deploy?"})
        hub.note_card_read(1)
        assert hub.voice("Nein, warte noch") is None and not hub.is_voice_command("warte noch")
        assert hub.board.items[a["id"]].state == "open"
        assert hub.voice("Nein, nicht freigeben") == "Nummer 1 für dev2: nein, sag zurück, falls nicht."
        await asyncio.sleep(0.01)
        assert [e["verdict"] for e, _ in lp.sent.topics(dm.TOPIC_EVENT)] == ["no"]
    asyncio.run(go())


def test_free_yes_english(en):
    async def go():
        hub, lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        await _rpc(hub, "dev2-bridge", {"question": "Ship it?"})
        hub.note_card_read(1)
        assert hub.voice("Yes, approved") == "Number 1 for dev2: yes, tell me if that's wrong."
        await asyncio.sleep(0.01)
        assert [e["verdict"] for e, _ in lp.sent.topics(dm.TOPIC_EVENT)] == ["yes"]
    asyncio.run(go())


def test_free_yes_with_options_uses_recommendation_or_asks(de):
    async def go():
        hub, _lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        a = await _rpc(hub, "dev2-bridge", {"question": "Wie?", "options": ["kurz", "lang"], "recommend": 1})
        hub.note_card_read(1)
        assert hub.voice("passt") == "Karte 1: Option B, lang, gesetzt, sag zurück, falls nicht."
        assert hub.board.items[a["id"]].option == 1
        await _rpc(hub, "dev2-bridge", {"question": "Was?", "options": ["x", "y"]})
        hub.board.lock_for("dev2-bridge")
        hub.note_card_read(2)
        assert hub.voice("ja") == "Welche Option für Nummer 2? A oder B, oder eine eigene Antwort."
    asyncio.run(go())


def test_no_open_decision_free_yes_is_normal_turn(de):
    async def go():
        hub, _lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        assert hub.voice("ja") is None and not hub.is_voice_command("ja")
        a = await _rpc(hub, "dev2-bridge", {"question": "Deploy?"})
        hub.note_card_read(1)
        hub.voice("ja")
        hub.board.lock_for("dev2-bridge")
        assert hub.board.items[a["id"]].state == "decided"
        assert hub.voice("ja") is None   # nichts mehr offen: normaler Turn
    asyncio.run(go())


# ----- Mischform aus Ja- und Nein-Wörtern: nie schließen, nachfragen ---------------

@pytest.mark.parametrize("text", ["Nein, passt schon", "ja, nein, warte", "passt nicht", "Mach das nicht",
                                  "no, that's fine", "yes no"])
def test_mixed_is_neither_yes_nor_no(text):
    cmd = parse_free(text)
    assert cmd is not None and cmd.verdict == "mixed"


def test_mixed_asks_back_never_closes_and_negated_yes_stays_no(de):
    async def go():
        hub, lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        a = await _rpc(hub, "dev2-bridge", {"question": "Deploy?"})
        hub.note_card_read(1)
        asks = [hub.voice(t) for t in ("Nein, passt schon", "passt nicht", "ja, nein, warte", "Nein, passt schon")]
        assert all(s and "Nummer 1" in s and "nein" in s for s in asks)
        assert all(x != y for x, y in zip(asks, asks[1:], strict=False))
        assert hub.board.items[a["id"]].state == "open" and not lp.sent.topics(dm.TOPIC_EVENT)
        # Positivkontrolle: verneintes Board-Wort bleibt ein klares Nein
        assert hub.voice("nein, nicht freigeben") == "Nummer 1 für dev2: nein, sag zurück, falls nicht."
        await asyncio.sleep(0.01)
        assert [e["verdict"] for e, _ in lp.sent.topics(dm.TOPIC_EVENT)] == ["no"]
    asyncio.run(go())


def test_mixed_with_several_open_needs_the_read_card(de):
    async def go():
        hub, _lp = _hub(_PEERS["inhaber"], _PEERS["dev2"], _PEERS["claude"])
        await _rpc(hub, "dev2-bridge", {"question": "Deploy?"})
        await _rpc(hub, "claude-x", {"question": "Mergen?"})
        assert hub.voice("Nein, passt schon") is None          # kein Bezug: kein Befehl (P1 23.10.)
        hub.note_card_read(2)
        s = hub.voice("Nein, passt schon")
        assert s and "Nummer 2" in s and "nein" in s
        assert all(i.state == "open" for i in hub.board.items.values())
    asyncio.run(go())


def test_mixed_english(en):
    async def go():
        hub, _lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        await _rpc(hub, "dev2-bridge", {"question": "Ship it?"})
        hub.note_card_read(1)
        s = hub.voice("no, that's fine")
        assert s and "number 1" in s and "yes or no" in s.lower()
        assert hub.voice("no, don't do it") == "Number 1 for dev2: no, tell me if that's wrong."
    asyncio.run(go())


# ----- Mehrere offen: Rückfrage aus dem Pool ---------------------------------------

def test_several_open_without_read_card_close_nothing(de):
    """P1 23.10.: mehrere offen, keine vorgelesen: ein freies Ja ist kein Befehl (früher Rückfrage
    "Welche Nummer?"). Positivkontrolle: Nummer genannt bzw. Karte vorgelesen."""
    async def go():
        hub, lp = _hub(_PEERS["inhaber"], _PEERS["dev2"], _PEERS["claude"])
        await _rpc(hub, "dev2-bridge", {"question": "Deploy?"})
        await _rpc(hub, "claude-x", {"question": "Mergen?"})
        assert all(hub.voice("Ja, ist freigegeben") is None for _ in range(3))
        assert not lp.sent.topics(dm.TOPIC_EVENT)                        # nichts geschlossen
        assert all(i.state == "open" for i in hub.board.items.values())
        assert hub.voice("Nummer zwei ist freigegeben") == "Nummer 2 für Claude: ja, sag zurück, falls nicht."
        hub.note_spoken("Karte 1 von dev2: Deploy?")
        assert hub.voice("Ja, ist freigegeben") == "Nummer 1 für dev2: ja, sag zurück, falls nicht."
    asyncio.run(go())


# ----- Kontext: ein Ja zu Deltas anderer Frage --------------------------------------

def test_yes_to_another_question_of_delta_does_not_close(de):
    async def go():
        hub, lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        a = await _rpc(hub, "dev2-bridge", {"question": "PR mergen?"})
        hub.note_spoken("Soll ich dir den Stand von dev2 kurz vorlesen?")
        assert hub.voice("Ja") is None and not hub.is_voice_command("ja, mach")
        assert hub.board.items[a["id"]].state == "open"
        # P1 23.10.: auch ein Board-Wort braucht den Bezug, Deltas andere Frage löst ihn
        assert hub.voice("Ja, ist freigegeben") is None
        hub.note_spoken("Karte 1 von dev2: PR mergen?")                  # Positivkontrolle
        assert hub.voice("Ja, ist freigegeben") == "Nummer 1 für dev2: ja, sag zurück, falls nicht."
        await asyncio.sleep(0.01)
        assert len(lp.sent.topics(dm.TOPIC_EVENT)) == 1
    asyncio.run(go())


def test_yes_after_delta_names_the_decision_or_old_question_closes(de):
    async def go():
        hub, _lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        a = await _rpc(hub, "dev2-bridge", {"question": "PR mergen?"})
        hub.note_spoken("Neue Frage von dev2 auf dem Board: PR mergen?")    # Bezug: Absender/Board
        assert hub.voice("ja") == "Nummer 1 für dev2: ja, sag zurück, falls nicht."
        b = await _rpc(hub, "dev2-bridge", {"question": "Deploy starten?"})
        t = [100.0]
        hub.mono = lambda: t[0]
        hub.note_spoken("Willst du noch einen Kaffee?")
        assert hub.voice("ja") is None                                     # frisch: gehört dorthin
        t[0] += dm.SPOKEN_S + 1
        assert hub.voice("ja") is None              # keine Zeitgrenze: der Bezug kommt nur vom Inhalt (P1 23.10.)
        hub.note_spoken("Karte 2 von dev2: Deploy starten?")
        assert hub.voice("ja") == "Nummer 2 für dev2: ja, sag zurück, falls nicht."
        assert hub.board.items[a["id"]].state == hub.board.items[b["id"]].state == "decided"
    asyncio.run(go())


def test_solo_first_person_line_counts_as_decision_context(de):
    """Solo: Delta spricht als der Agent ("Ich habe eine Frage auf dem Board"), das Ja danach zählt."""
    async def go():
        hub, _lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        await _rpc(hub, "dev2-bridge", {"question": "Soll ich die Migration starten?"})
        hub.note_spoken("Soll ich die Migration jetzt starten?")           # Delta liest die Frage vor
        assert hub.voice("Ja, mach") == "Nummer 1 für dev2: ja, sag zurück, falls nicht."
    asyncio.run(go())


# ----- Relay-Helfer (sender, #449): Ereignis mit sender an die Bridge -----------------

def test_helper_decision_by_free_voice_reaches_helper(de):
    async def go():
        hub, lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        await _rpc(hub, "dev2-bridge", {"question": "Tests grün, PR stellen?", "sender": "Mac: Produkt To-dos"})
        hub.note_card_read(1)
        s = hub.voice("ja, ist freigegeben")
        assert s is not None and s.startswith("Nummer 1 für Helfer") and s.endswith(": ja, sag zurück, falls nicht.")
        await asyncio.sleep(0.01)
        (ev, dest), = lp.sent.topics(dm.TOPIC_EVENT)
        assert dest == ["dev2-bridge"] and ev["sender"] == "Mac: Produkt To-dos" and ev["verdict"] == "yes"
    asyncio.run(go())


# ----- Normal und Live: Verdrahtung --------------------------------------------------

def test_relay_hook_free_yes_stops_llm(de):
    """Normal: RelayAgent.on_user_turn_completed -> operator_decision -> fester Satz, kein LLM."""
    from unittest.mock import MagicMock

    from livekit.agents import StopResponse

    from agent.relay import RelayAgent

    async def go():
        hub, _lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        await _rpc(hub, "dev2-bridge", {"question": "Deploy?"})
        hub.note_card_read(1)
        agent = RelayAgent(instructions="x", speakers=None)
        said: list[str] = []
        agent.operator_decision = lambda t: bool((s := hub.voice(t)) and not said.append(s))
        msg = MagicMock()
        msg.text_content = "Ja, ist freigegeben"
        with pytest.raises(StopResponse):
            await agent.on_user_turn_completed(MagicMock(), new_message=msg)
        assert said == ["Nummer 1 für dev2: ja, sag zurück, falls nicht."]
    asyncio.run(go())


def test_worker_wires_live_and_spoken_context():
    """Live hatte keinen Sprachweg (nur `if not live_mode`); jetzt _decision_live im Transkript-Handler,
    dazu Deltas gesprochene Sätze als Kontext (conversation_item_added -> note_spoken)."""
    from agent import worker

    src = inspect.getsource(worker)
    assert "def _decision_live(" in src and "if rt and dec_cmd:" in src
    assert "dec_hub.note_spoken(text)" in src
    assert "not rt and dec_hub.is_voice_command" not in src


def test_decision_live_interrupts_gemini_and_says_fixed_sentence(de, monkeypatch):
    """Live-Pfad nachgebaut wie im Worker: Hub.voice + interrupt + speak_notice(live=True)."""
    from agent import relay

    calls: list = []
    monkeypatch.setattr(relay, "live_say", lambda session, text: calls.append(("say", text)))

    class S:
        def interrupt(self, force=False):  # noqa: ANN001
            calls.append(("interrupt", force))

    async def go():
        hub, _lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        await _rpc(hub, "dev2-bridge", {"question": "Deploy?"})
        hub.note_card_read(1)
        sentence = hub.voice("yes")
        S().interrupt(force=True)
        relay.speak_notice(S(), sentence, live=True)
    asyncio.run(go())
    assert calls == [("interrupt", True), ("say", "Nummer 1 für dev2: ja, sag zurück, falls nicht.")]


def test_no_content_in_logs_free(caplog, de):
    caplog.set_level(logging.DEBUG)

    async def go():
        hub, _lp = _hub(*_PEERS.values())
        await _rpc(hub, "dev2-bridge", {"question": "Geheimprojekt Zebra?"})
        hub.note_spoken("Soll ich Kolibri vorlesen?")
        hub.voice("ja")
        hub.voice("Ja, ist freigegeben")
        await asyncio.sleep(0.01)
    asyncio.run(go())
    assert "[decide]" in caplog.text
    for s in ("Zebra", "Kolibri", "freigegeben", "Inhaber"):
        assert s not in caplog.text, s
