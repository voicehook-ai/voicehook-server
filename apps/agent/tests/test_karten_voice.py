"""Entscheidungskarten per Sprache entscheidbar (Produktentscheidung 29.10.2026: "Delta liest nur die Frage vor").

Spez (dev-1/karten-voice):
1. Vorlesen einer Karte: Frage, Kontext in zwei bis drei Sätzen, Empfehlung, was jede Option bewirkt
   (Optionen + faq), natürlich gesprochen, höchstens eine Kernzahl, keine Zahlenlisten.
2. Delta liest offene Karten selbst der Reihe nach (aufsteigende Nummer), eine zur Zeit, sobald nichts
   anderes ansteht; nicht während des Nutzer-Vorrangs; die Antwort geht an die gerade gelesene Karte,
   danach die nächste; Beantwortetes nie wieder.
3. Deltas Prompt: liest Delta selbst eine Karte vor, dann nie nur die Frage.
Jeder Test mit Positivkontrolle."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent import agenda as ag
from agent import decisions as dm
from agent import lang as call_lang
from agent.numlist import NUMLIST_LINE
from agent.tests.test_entscheidungsrunde import DEV2, INHABER, _agenda, _cards, _hub, _tick


@pytest.fixture(autouse=True)
def de(monkeypatch):
    call_lang.set_current("de")
    monkeypatch.delenv("VOICEHOOK_IDLE_CARDS", raising=False)
    monkeypatch.delenv("VOICEHOOK_IDLE_CARD_S", raising=False)
    yield
    call_lang.set_current("de")


def _card(**kw):
    base = {"number": 5, "question": "Welchen Zugang für Lemlist nehmen", "auto": False,
            "options": ["neuen Zugang anlegen", "vorhandenen Zugang nutzen"], "recommend": 1,
            "context": ("Es geht um den Lemlist-Zugang für die Kampagne von Moritz. Der vorhandene Zugang "
                        "hat schon alle Rechte. Ein neuer kostet 59 Euro im Monat. Dazu kommen 12 Euro "
                        "Einrichtung. Das steht alles auf der Rechnung."),
            "faq": [{"q": "Was passiert bei A?", "a": "Ich lege einen zweiten Zugang an. Moritz bestätigt ihn."},
                    {"q": "Warum B?", "a": "Weil der vorhandene Zugang schon eingerichtet ist."}],
            "who": lambda: "dev2"}
    base.update(kw)
    return SimpleNamespace(**base)


# ----- 1. Vorlese-Text ------------------------------------------------------------------------ #
def test_card_sentence_has_context_recommendation_options_effects():
    out = ag.card_sentence(_card(), en=False)
    assert out == ("Karte 5 von dev2: Welchen Zugang für Lemlist nehmen? Es geht um den Lemlist-Zugang für die "
                   "Kampagne von Moritz. Der vorhandene Zugang hat schon alle Rechte. Ein neuer kostet 59 Euro "
                   "im Monat. Zur Wahl stehen A, neuen Zugang anlegen, oder B, vorhandenen Zugang nutzen. Bei A: "
                   "Ich lege einen zweiten Zugang an. dev2 empfiehlt B, vorhandenen Zugang nutzen, weil der "
                   "vorhandene Zugang schon eingerichtet ist. Was nimmst du?")
    assert "12 Euro" not in out                  # höchstens eine Kernzahl, der Rest steht auf der Karte
    assert "Rechnung" not in out                 # zwei bis drei Sätze Kontext, nicht alles
    en = ag.card_sentence(_card(), en=True)
    assert "The options are A, neuen Zugang anlegen, or B," in en and "dev2 recommends B" in en
    assert en.endswith("What do you pick?") and "With A: " in en


def test_card_sentence_yes_no_effects_from_faq():
    it = _card(number=6, question="Kampagne pausieren", options=[], recommend=None,
               context="Die Antwortquote ist stark gefallen.",
               faq=[{"q": "Was passiert bei Ja?", "a": "Bis Montag gehen keine neuen Mails raus."},
                    {"q": "Und wenn nein?", "a": "Es läuft weiter wie bisher."}])
    assert ag.card_sentence(it, en=False) == (
        "Karte 6 von dev2: Kampagne pausieren? Die Antwortquote ist stark gefallen. Bei Ja: Bis Montag gehen "
        "keine neuen Mails raus. Bei Nein: Es läuft weiter wie bisher. Ja oder nein?")


def test_card_sentence_without_faq_positive_control():
    # Positivkontrolle: ohne vorbereitete Antworten keine erfundene Wirkung, Frage und Kontext bleiben
    out = ag.card_sentence(_card(faq=None, context="Kurz: der alte Zugang läuft aus."), en=False)
    assert "Bei A" not in out and "Bei B" not in out and "weil" not in out
    assert out == ("Karte 5 von dev2: Welchen Zugang für Lemlist nehmen? Kurz: der alte Zugang läuft aus. Zur "
                   "Wahl stehen A, neuen Zugang anlegen, oder B, vorhandenen Zugang nutzen. dev2 empfiehlt B, "
                   "vorhandenen Zugang nutzen. Was nimmst du?")


def test_card_sentence_number_list_in_context_keeps_options():
    out = ag.card_sentence(_card(context="Offen sind noch die Karten 60, 61, 64 und 66.", faq=None), en=False)
    assert "60, 61" not in out and out.count(NUMLIST_LINE) == 1
    assert "Zur Wahl stehen A, neuen Zugang anlegen, oder B, vorhandenen Zugang nutzen." in out
    assert out.endswith("Was nimmst du?")


# ----- 2. Delta liest selbst der Reihe nach, eine Karte zur Zeit --------------------------------- #
CARDS = [
    {"question": "Punkt drei zuerst?", "context": "Karte mit kleinster Nummer bleibt vorne."},
    {"question": "Welchen Zugang nehmen?", "options": ["neuen Zugang anlegen", "vorhandenen Zugang nutzen"],
     "recommend": 1, "context": "Es geht um die Kampagne von Moritz. Der vorhandene Zugang hat alle Rechte.",
     "faq": [{"q": "Was passiert bei A?", "a": "Ich lege einen zweiten Zugang an."}]},
    {"question": "Build-Cache aufräumen?", "context": "Der Cache ist voll."},
]


def test_idle_reads_in_order_one_at_a_time_answer_hits_current_card():
    async def go():
        hub, _lp, spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, CARDS)
        spk["id"] = "host-oli"
        a, said = _agenda(hub, clk, busy=lambda **_k: False)
        await _tick(a, clk, 9.0)
        assert said == [ag.card_sentence(hub.board.by_number(1), en=False)]   # kleinste Nummer zuerst
        assert "Karte mit kleinster Nummer" in said[0] and said[0].endswith("Ja oder nein?")
        for _ in range(5):                                                    # eine zur Zeit: keine zweite
            await _tick(a, clk, 60.0)
        assert len(said) == 1
        assert hub.voice("ja") == "Karte 1: ja, gesetzt, sag zurück, falls nicht."   # an die gelesene Karte
        assert hub.board.by_number(1).state == "decided"
        assert hub.board.by_number(2).state == "open" and hub.board.by_number(3).state == "open"
        await _tick(a, clk, 2.0)                                              # danach sofort die nächste
        assert said[-1] == ag.card_sentence(hub.board.by_number(2), en=False)
        assert "Bei A: Ich lege einen zweiten Zugang an." in said[-1] and "dev2 empfiehlt B" in said[-1]
        assert hub.voice("vorhandenen Zugang nutzen").startswith("Karte 2: Option B")
        await _tick(a, clk, 2.0)
        assert said[-1].startswith("Karte 3 von dev2: Build-Cache aufräumen?")
        assert hub.voice("nein") == "Karte 3: nein, gesetzt, sag zurück, falls nicht."
        await _tick(a, clk, 2.0)
        assert said[-1] == "Alle Karten durch." and not a.active
        n_read = [s.split(" ")[1] for s in said if s.startswith("Karte ") and " von " in s]
        assert n_read == ["1", "2", "3"]                                      # nichts doppelt
        for _ in range(3):                                                    # Beantwortetes nie wieder
            await _tick(a, clk, 600.0)
        assert said[-1] == "Alle Karten durch."
    asyncio.run(go())


def test_idle_waits_while_busy_positive_control():
    # Nutzer-Vorrang / laufendes Thema (relay.idle_busy): nichts; danach liest Delta (Positivkontrolle)
    async def go():
        hub, _lp, _spk, clk = _hub(INHABER, DEV2)
        await _cards(hub, CARDS)
        busy = {"v": True}
        a, said = _agenda(hub, clk, busy=lambda **_k: busy["v"])
        for _ in range(4):
            await _tick(a, clk, 30.0)
        assert said == []
        busy["v"] = False
        await _tick(a, clk, 1.0)
        assert said == [ag.card_sentence(hub.board.by_number(1), en=False)]
    asyncio.run(go())


async def test_relay_idle_busy_holds_during_user_priority(monkeypatch) -> None:
    """Nutzer-Vorrang (#780): nach einer Nutzeräußerung im Delta-Strom liest der Leerlauf keine Karte,
    bis Delta reagiert hat; danach frei (Positivkontrolle)."""
    import time as _t

    from agent.tests.test_delta_silent_thread import _setup_working

    _session, agent, _room, h, _replies = await _setup_working(monkeypatch)

    class _DS:
        reacted_at = 0.0

    # _held ist die Vorrang-Sperre, die idle_busy (Leerlauf-Auslöser der Karten) prüft
    held = dict(zip(h.idle_busy.__code__.co_freevars, h.idle_busy.__closure__, strict=True))["_held"].cell_contents
    agent.delta_stream = _DS()
    assert held() is False                                  # Positivkontrolle: vorher frei
    await h.on_user_text("Wen betrifft das?")
    assert held() is True and h.idle_busy(topic=False) is True   # Vorrang: keine Karte
    agent.delta_stream.reacted_at = _t.monotonic() + 1.0    # Delta hat geantwortet
    assert held() is False                                  # Positivkontrolle: Sperre wieder frei


# ----- Solo-Strom: keine "Nummer 5 von ..."-Ansage vorab, die Runde liest ganz ------------------- #
@pytest.mark.parametrize("idle", ["1", "0"])
def test_solo_stream_leaves_cards_to_agenda(monkeypatch, idle):
    from agent.tests.test_solo import _Clock, _on, _pkt, _settle, _stream_handlers

    monkeypatch.setenv("VOICEHOOK_IDLE_CARDS", idle)

    async def go():
        _on(False)
        _session, _agent, h = _stream_handlers(_Clock())
        h.set_decisions(lambda: [("d1", 1, "Soll ich deployen?", ["ja", "nein"])])
        await h.on_agent_presence(True, "Claude")
        await h.on_status(_pkt({"doing": "baue den Login"}))
        await h.decisions_changed()
        await _settle()
        return [k for k, _t in h.solo_stream()]

    kinds = asyncio.run(go())
    if idle == "1":
        assert "decision" not in kinds and "doing" in kinds   # Runde liest die Karte, Board-Strom bleibt
    else:
        assert "decision" in kinds                            # Positivkontrolle: ohne Leerlauf-Runde wie bisher


# ----- 3. Prompt ------------------------------------------------------------------------------ #
@pytest.mark.parametrize("en,needle", [(False, "nie nur die Frage"), (True, "never just the question")])
def test_prompt_reads_card_fully(en, needle):
    rules = dm.explain_rules(en=en)
    assert needle in rules
    assert ("Empfehlung mit Grund" in rules) if not en else ("recommendation with its reason" in rules)
    assert ("höchstens eine Zahl" in rules) if not en else ("at most one number" in rules)
