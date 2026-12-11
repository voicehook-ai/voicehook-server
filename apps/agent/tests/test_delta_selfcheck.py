"""Selbstprüfung vor jeder Aussage (selfcheck.py, Inhaber Live-Call 21.10.2026).

1. Dedupe gegen andere Agenten: was ein Operator/Router per say oder ein Helfer per
   Activity/Board in den letzten 90 s gesagt hat, sagt Delta nicht noch einmal.
2. Nur Ergebnisse: Handgriffe und rohe Tool-Namen nie sprechen, weder in Deltas Ausgabe
   (outfilter.SpeechFilter) noch aus Feed-Zeilen (activity.speakable).
Jeder Fall mit Positivkontrolle. Synthetische Texte, keine Transkript-Inhalte.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from agent import lang as call_lang
from agent import solo
from agent.activity import speakable, speakable_lines
from agent.helpers import HelperFeed
from agent.outfilter import SpeechFilter
from agent.selfcheck import (
    PEER_WINDOW_S,
    PeerLog,
    handgriff,
    has_tool_name,
    is_tool_label,
    peer_window_s,
    repeats_peer,
    results_only,
)
from agent.tests.test_delta_no_repeat import _new_turn, _operator_says, _reply, _setup

ROUTER = "Calendly läuft wieder."
ANSWER = "Calendly läuft wieder. Vier Kunden sind grün, einer ist abgelaufen."
ANSWER_NEW = "Vier Kunden sind grün, einer ist abgelaufen."


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")
    monkeypatch.delenv("VOICEHOOK_DELTA_PEER_WINDOW_S", raising=False)
    yield
    solo.set_current(False)


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _filter(peer: list[str] | None = None, *, solo_on: bool = False) -> SpeechFilter:
    said = list(peer or [])
    return SpeechFilter(allow_wait=lambda: True, on_wait=lambda: None, on_content=lambda: None,
                        allow_route=lambda: False, solo=lambda: solo_on, prompt_texts=lambda: (),
                        peer_repeats=lambda s: repeats_peer(s, said))


def _run(f: SpeechFilter, text: str) -> str:
    return (f.feed(text + " ") + f.flush()).strip()


# ===== 1. Dedupe gegen andere Agenten ==================================================
def test_pflicht_router_sentence_dropped():
    """Pflicht-Testfall: Router sagte "Calendly läuft wieder." -> nur der Mehrwert bleibt."""
    assert _run(_filter([ROUTER]), ANSWER) == ANSWER_NEW


def test_pflicht_positive_control_without_router():
    assert _run(_filter([]), ANSWER) == ANSWER
    assert _run(_filter(["Der Export läuft über Google Drive."]), ANSWER) == ANSWER


def test_repeats_peer_short_sentence_needs_full_match_in_one_text():
    assert repeats_peer("Calendly läuft wieder.", ["Calendly läuft wieder, alles gut."])
    assert not repeats_peer("Calendly läuft wieder.", ["Calendly ist gerade langsam."])   # nur ein Begriff
    assert not repeats_peer("Calendly läuft wieder.", ["Calendly hängt.", "Der Export läuft."])  # verteilt
    for short in ("Ja, genau.", "Läuft.", "Okay."):   # unter zwei Kernbegriffen nie
        assert not repeats_peer(short, [short])
    assert not repeats_peer("Calendly läuft wieder.", [])


def test_repeats_peer_long_sentence_uses_threshold():
    said = ["Der Export läuft über Google Drive, die Videos landen im Ordner Rohschnitt."]
    assert repeats_peer("Die Videos landen im Ordner Rohschnitt.", said)
    assert not repeats_peer("Die Vorschau dauert noch zwei Minuten.", said)


def test_peer_window_default_env_and_off(monkeypatch):
    assert peer_window_s() == PEER_WINDOW_S == 90.0
    monkeypatch.setenv("VOICEHOOK_DELTA_PEER_WINDOW_S", "30")
    assert peer_window_s() == 30.0
    monkeypatch.setenv("VOICEHOOK_DELTA_PEER_WINDOW_S", "kaputt")
    assert peer_window_s() == 90.0
    monkeypatch.setenv("VOICEHOOK_DELTA_PEER_WINDOW_S", "0")
    log = PeerLog(_Clock())
    log.add(ROUTER)
    assert log.recent() == []                       # 0 = aus


def test_peer_log_window_sources_and_board():
    clock = _Clock()
    log = PeerLog(clock)
    log.add(ROUTER, "say")
    log.add_board({"doing": "baut den Login-Fix", "done": ["PR 458 gemergt"], "open": ["Review"]})
    assert log.recent() == [ROUTER, "baut den Login-Fix", "PR 458 gemergt"]   # Offenes zählt nicht
    assert log.recent(("say",)) == [ROUTER]
    clock.t += 89.0
    assert ROUTER in log.recent()
    clock.t += 2.0                                   # 91 s: aus dem Fenster
    assert log.recent() == []
    log.add_board({"done": ["PR 458 gemergt"]})      # Helfer-Board alt, kein Auffrischen
    assert log.recent() == []
    log.add(ROUTER, "say")                           # erneut gesagt: frisch
    assert log.recent() == [ROUTER]


def test_helper_feed_reports_new_lines_once():
    got: list[str] = []
    feed = HelperFeed(_Clock(), on_line=got.append)
    snap = {"lines": ["12:00:00 relay: Helfer Mac: Doku: PR 458 gemergt"]}
    assert feed.note(snap)
    assert not feed.note(snap)                       # gleicher Schnappschuss: nichts Neues
    assert got == ["PR 458 gemergt"]


async def test_e2e_router_say_then_delta_drops_only_repeat(monkeypatch, caplog):
    """Relay: Router-say "Calendly läuft wieder." -> Deltas Antwort ohne diesen Satz."""
    agent, session, h = await _setup()
    await _operator_says(h, session, ROUTER)
    await asyncio.sleep(0.01)
    await _new_turn(h, agent)
    agent.operator_active = lambda: None             # Delta-Gate aus: nur der Ausgabefilter zählt
    with caplog.at_level(logging.INFO, logger="voicehook.outfilter"):
        out = await _reply(agent, monkeypatch, "Okay, und die Kunden?", ANSWER)
    # Karte #9 A (Produktentscheidung 11.11.): kein Peer-Abgleich mehr, die Antwort bleibt ganz
    assert out.strip() == ANSWER.strip()
    assert not any("peer verworfen" in r.getMessage() for r in caplog.records)
    assert not any("Calendly" in r.getMessage() for r in caplog.records)   # Logs ohne Inhalt


async def test_e2e_positive_control_no_router(monkeypatch):
    agent, _s, h = await _setup()
    await _new_turn(h, agent)
    assert (await _reply(agent, monkeypatch, "Okay, und die Kunden?", ANSWER)).strip() == ANSWER


async def test_e2e_helper_activity_counts_as_said(monkeypatch):
    """10.11. (Inhabers Regel „nichts still verwerfen“, calm-lucid-cobalt): eine Activity-/Board-Zeile hat der
    Nutzer nie GEHÖRT. Delta darf sie ansagen; nur Gehörtes (says) zählt als gesagt."""
    agent, session, h = await _setup()
    from agent.tests.test_delta_no_repeat import _pkt  # noqa: PLC0415

    await h.on_activity(_pkt({"lines": ["12:00:00 relay: Helfer Mac: Kalender: Calendly läuft wieder"]}))
    await _new_turn(h, agent)
    agent.operator_active = lambda: None
    assert (await _reply(agent, monkeypatch, "Okay, und die Kunden?", ANSWER)).strip() == ANSWER


# ===== 2. Nur Ergebnisse, keine Handgriffe ==============================================
@pytest.mark.parametrize("sentence", [
    "Moment, ich schau kurz.", "Ich schaue mal nach.", "Ich habe X ausgeführt.",
    "Ich habe den Befehl abgesetzt.", "Ich führe das Skript aus.", "Lass mich kurz nachsehen.",
    "Ich habe nachgeschaut.", "Let me take a look.", "I ran the command.", "I'm just looking.",
    "Claude hat SendMessage an den Router geschickt.", "Ich nutze gh.", "Ich rufe curl auf.",
])
def test_handgriff_sentences_dropped(sentence):
    assert results_only(sentence) is None, sentence
    assert _run(_filter(), sentence) == "", sentence


@pytest.mark.parametrize(("sentence", "kept"), [
    ("Ich habe den Befehl abgesetzt, Calendly läuft wieder.", "Calendly läuft wieder."),
    ("Ich schaue mir die Logs an, der Fehler liegt im Login.", "Der Fehler liegt im Login."),
    ("Ich habe nachgeschaut: Calendly läuft.", "Calendly läuft."),
    ("Ich habe per Bash die Tests laufen lassen, alle grün.", "Ich habe die Tests laufen lassen, alle grün."),
    ("Ich habe mit curl die API abgefragt, sie antwortet mit 200.",
     "Ich habe die API abgefragt, sie antwortet mit 200."),
])
def test_handgriff_clause_cut_result_kept(sentence, kept):
    assert results_only(sentence) == kept
    assert _run(_filter(), sentence) == kept


@pytest.mark.parametrize("sentence", [   # Positivkontrolle: Ergebnisse und feste Sätze bleiben
    "Calendly läuft wieder, vier Kunden grün.", ANSWER_NEW, "Der Agent hat den PR gemergt.",
    "Ich habe die Tests ausgeführt, alle grün.", "SSH-Zugang geht wieder.", "Claude baut den Login-Fix.",
    "Moment, Claude schaut.", "Ich prüfe das gerade.", "One moment, let me check.",
    "I'm checking that right now.", "Der Router hat die Mail gelesen und geantwortet.",
])
def test_results_stay(sentence):
    assert results_only(sentence) == sentence
    assert _run(_filter(), sentence) == sentence


def test_solo_keeps_fixed_wait_line():
    """Solo: Delta ist der Agent, "Moment, ich schau kurz." ist der feste Wartesatz (Regel 1)."""
    assert _run(_filter(solo_on=True), "Moment, ich schau kurz.") == "Moment, ich schau kurz."
    assert _run(_filter(solo_on=True), "Ich habe den Befehl abgesetzt.") == ""   # Ausführen trotzdem nie
    assert not handgriff("Moment, ich schau kurz.", look=False)


def test_tool_names():
    for t in ("SendMessage", "per Bash", "mit dem WebFetch", "gh pr view", "über ssh", "das Agent-Tool",
              "Read(", "mcp__voicehook__say"):
        assert has_tool_name(t), t
    for t in ("Der Agent ist im Call.", "Read the docs later.", "SSH-Zugang geht wieder.",
              "Die Grafik ist fertig.", "Ich habe die Datei gelesen und editiert."):
        assert not has_tool_name(t), t
    assert is_tool_label("Bash") and is_tool_label("Edit") and not is_tool_label("note")


def test_activity_lines_without_tool_names_and_handgriffe():
    assert speakable_lines(["12:00 Bash: Tests gelaufen, 12 rot"]) == ["12:00 Tests gelaufen, 12 rot"]
    assert speakable_lines(["12:00 note: baue den Login-Fix"]) == ["12:00 note: baue den Login-Fix"]
    assert speakable("Ich habe den Befehl abgesetzt") is None
    assert speakable("SendMessage an den Router geschickt") is None
    assert speakable("Befehl abgesetzt, Calendly läuft wieder") == "Calendly läuft wieder"
    assert speakable("Calendly läuft wieder, vier Kunden grün") == "Calendly läuft wieder, vier Kunden grün"
    assert speakable("PR 458 gemergt") == "PR 458 gemergt"
    # Helfer-Zeilen: Label bleibt, Inhalt ohne Handgriff
    assert speakable_lines(["12:01 relay: Helfer Mac: Kalender: Ich habe das Skript ausgeführt",
                            "12:02 relay: Helfer Mac: Kalender: Calendly läuft wieder"]) \
        == ["12:02 relay: Helfer Mac: Kalender: Calendly läuft wieder"]
