"""Sofort-Bestätigung eines Nutzer-Turns an den Agenten (Inhaber, Live 20.10.2026, Solo,
Raum flux-ember-tide-NETK): nach einer langen Ansage an Claude Code sagte Delta GAR NICHTS
(Delta-Gate "Operator aktiv (say_vor_0s)", Wartesatz-Drossel "schon gesagt", "Queue hat
Vorrang"). Jetzt: genau EINE kurze, inhaltsbezogene, variierte Bestätigung unter 1 s, vor
einer wartenden Operator-say, nie über eine laufende Äußerung.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from livekit.agents import StopResponse

from agent import lang as call_lang
from agent import solo as solo_mode
from agent.tests.test_status_takt import _pkt, _setup
from agent.turnack import AckPool, is_command

ASK = "Mach mal den Blur raus und dreh die Qualität hoch."
USER_WORDS = ("Blur", "Qualität", "raus", "hoch")


def _clean(text: str, who: str = "Claude") -> bool:
    """Live-Bug 23.10. (Wortsalat "sinnvoll unterscheiden normale Frage Denkbudget braucht, ich
    kümmer mich"): nennt den Zuständigen, kein Wort aus dem Nutzersatz, kein "ich kümmer mich"."""
    low = text.lower()
    return who in text and not any(w.lower() in low for w in USER_WORDS) and "ich kümmer" not in low


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")


def _state(session, new: str) -> None:  # noqa: ANN001
    session.agent_state = new
    session.listeners["agent_state_changed"](SimpleNamespace(old_state="x", new_state=new))


def _user(session, state: str) -> None:  # noqa: ANN001
    session.user_state = state
    session.listeners["user_state_changed"](SimpleNamespace(old_state="x", new_state=state))


async def _turn(agent, session, text: str) -> bool:  # noqa: ANN001
    """Nutzer spricht und beendet den Turn; True = StopResponse (keine LLM-Antwort)."""
    _user(session, "speaking")
    _user(session, "listening")
    try:
        await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(text_content=text))
    except StopResponse:
        return True
    finally:
        _clock[0].t += 1   # Abstand nach dem Nutzer (Queue-Lücke, Fake-Uhr)
    return False


_clock: list = [None]


async def _mk(**kw):  # noqa: ANN003, ANN202
    agent, session, h, clock = await _setup(**kw)
    _clock[0] = clock
    return agent, session, h, clock


def _acks(caplog) -> list[str]:  # noqa: ANN001
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("[ack] gesagt")]


# ── Logik: Inhalt und Pool ────────────────────────────────────────────────────────────
def test_ack_names_responsible_never_user_words() -> None:
    pool = AckPool(rng=lambda n: 0)       # schlimmster Zufall: immer die erste Option
    lines = [pool.line("Router", en=False) for _ in range(6)]
    assert all(a != b for a, b in zip(lines, lines[1:], strict=False))   # nie zweimal gleich
    assert all(_clean(x, "Router") for x in lines)
    assert AckPool(rng=lambda n: 0).line("Router", en=False) == "Okay, Router schaut sich das an."
    assert "dein Agent" in AckPool(rng=lambda n: 0).line(None, en=False)   # ohne Label
    assert all("Router" in AckPool(rng=lambda n, i=i: i).line("Router", en=True) for i in range(3))
    # Positivkontrolle: der alte Satz aus dem Live-Fall fällt durch
    assert not _clean("Alles klar, Blur raus und Qualität hoch, ich kümmer mich.", "Router")


# ── Wirkung im Relay (Fake-Session) ───────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_ack_under_1s_although_operator_active_and_say_waiting(caplog) -> None:  # noqa: ANN001
    caplog.set_level(logging.INFO)
    agent, session, h, clock = await _mk(mode=None)
    await h.on_say(_pkt({"text": "Ich schau mir das an.", "seq": 1}))   # Operator hat gesprochen
    session.handles[-1].finish()
    _state(session, "listening")
    assert agent.operator_active() is None                          # seit 22.10. kein Zeitfenster-Schweigen
    _user(session, "speaking")
    await h.on_say(_pkt({"text": "Der Build ist durch.", "seq": 2}))  # wartet: Nutzer spricht
    assert "Der Build ist durch." not in session.said
    _user(session, "listening")
    t0 = time.monotonic()
    with pytest.raises(StopResponse):                                # keine LLM-Antwort
        await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(text_content=ASK))
    clock.t += 1
    ack = session.handles[-1]
    assert time.monotonic() - t0 < 1.0
    assert _clean(ack.text) and ack.text != "Der Build ist durch."   # Bestätigung vor der Queue
    await asyncio.sleep(0.05)
    assert session.said[-1] == ack.text                              # say wartet dahinter
    ack.finish()
    _state(session, "listening")
    await asyncio.sleep(0.05)
    assert session.said[-1] == "Der Build ist durch."                # danach die Claude-Code-Meldung
    assert len(_acks(caplog)) == 1


@pytest.mark.asyncio
async def test_no_second_hold_line_for_same_turn(caplog) -> None:  # noqa: ANN001
    caplog.set_level(logging.INFO)
    agent, session, h, clock = await _mk(mode=None)
    assert await _turn(agent, session, ASK)
    session.handles[-1].finish()
    _state(session, "listening")
    n = len(session.said)
    with pytest.raises(StopResponse):          # derselbe Turn nochmal (kein neues Sprechen)
        await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(text_content=ASK))
    assert len(session.said) == n
    assert len(_acks(caplog)) == 1


@pytest.mark.asyncio
async def test_next_turn_gets_new_varied_ack() -> None:
    agent, session, h, clock = await _mk(mode=None)
    assert await _turn(agent, session, ASK)
    first = session.handles[-1]
    first.finish()
    _state(session, "listening")
    clock.t += 3
    assert await _turn(agent, session, ASK)
    second = session.handles[-1]
    assert second is not first and second.text != first.text   # nie zweimal gleich
    assert _clean(second.text)


@pytest.mark.parametrize("text", ["ja", "mhm", "stopp", "ja okay danke"])
@pytest.mark.asyncio
async def test_filler_and_stop_get_no_ack(text: str, caplog) -> None:  # noqa: ANN001
    caplog.set_level(logging.INFO)
    agent, session, h, clock = await _mk(mode=None)
    await _turn(agent, session, text)
    assert not _acks(caplog)


@pytest.mark.asyncio
async def test_status_question_is_answered_by_delta_not_acked(caplog) -> None:  # noqa: ANN001
    caplog.set_level(logging.INFO)
    agent, session, h, clock = await _mk(mode=None)
    stopped = await _turn(agent, session, "Was ist der aktuelle Stand bei Claude?")
    assert not _acks(caplog)
    assert not stopped                       # normaler Delta-Turn (Antwort aus dem Status)


@pytest.mark.asyncio
async def test_ack_never_cuts_running_operator_say() -> None:
    agent, session, h, clock = await _mk(mode=None)
    await h.on_say(_pkt({"text": "Ich erkläre dir gerade den Plan im Detail.", "seq": 3}))
    running = session.handles[-1]
    _state(session, "speaking")
    await h.on_say(_pkt({"text": "Zweite Meldung.", "seq": 4}))      # eingereiht
    assert await _turn(agent, session, ASK)
    await asyncio.sleep(0.05)
    assert not running.done() and not running.interrupted            # läuft weiter
    assert session.said[-1] == "Ich erkläre dir gerade den Plan im Detail."
    running.finish()
    _state(session, "listening")
    await asyncio.sleep(0.05)
    assert _clean(session.said[-1])                                   # Bestätigung als Nächstes
    session.handles[-1].finish()
    _state(session, "listening")
    await asyncio.sleep(0.05)
    assert session.said[-1] == "Zweite Meldung."


@pytest.mark.asyncio
async def test_urgent_cuts_running_ack() -> None:      # Positivkontrolle
    agent, session, h, clock = await _mk(mode=None)
    assert await _turn(agent, session, ASK)
    ack = session.handles[-1]
    assert _clean(ack.text)
    await h.on_say(_pkt({"text": "Stopp, falscher Branch.", "seq": 5, "priority": "urgent"}))
    await asyncio.sleep(0.05)
    assert ack.done() and ack.interrupted
    assert session.said[-1] == "Stopp, falscher Branch."


@pytest.mark.asyncio
async def test_solo_ack_names_the_agent(monkeypatch) -> None:  # noqa: ANN001
    # Produktentscheidung 23.10.: auch im Solo ehrlich, wer es macht ("das übernimmt Router"), nie "ich kümmer mich"
    monkeypatch.setattr(solo_mode, "first_person", lambda: True)
    agent, session, h, clock = await _mk(mode=None)
    assert await _turn(agent, session, ASK)
    assert _clean(session.handles[-1].text)


@pytest.mark.asyncio
async def test_no_ack_without_agent() -> None:
    agent, session, h, clock = await _mk(mode=None, present=False)
    assert not await _turn(agent, session, ASK)                      # Delta antwortet selbst
    assert session.said == []


# ── #539: Claude-Code-Meldungen vor allem anderen Eingereihten (nicht vor laufender Rede) ──
@pytest.mark.asyncio
async def test_operator_say_before_takt_and_recall(monkeypatch) -> None:  # noqa: ANN001
    # Reihenfolge-Test mit 120-s-Sprüngen: Veraltungs-Grenze hoch (eigene Tests in test_say_stale.py)
    monkeypatch.setenv("VOICEHOOK_SAY_STALE_S", "600")
    agent, session, h, clock = await _mk(mode="minute")
    own = session.generate_reply(user_input="Deltas eigene Erklärung")
    session.current_speech = own
    _state(session, "speaking")
    agent.unsaid_note("Der Deploy auf Staging ist fertig und wartet auf dich.", "operator", None)
    await h.on_say(_pkt({"text": "Claude hier: Tests sind grün.", "seq": 6}))
    clock.t += 120                                   # Takt und Nachholen wären fällig
    h.status_takt_tick()
    assert session.said[-1] == "Deltas eigene Erklärung"   # laufende Rede bleibt
    own.finish()
    session.current_speech = None
    _state(session, "listening")
    await asyncio.sleep(0.05)
    assert session.said[-1] == "Claude hier: Tests sind grün."   # vor Takt und Nachholen
    n = len(session.said)
    session.handles[-1].finish()
    _state(session, "listening")
    clock.t += 120
    h.status_takt_tick()
    assert len(session.said) > n   # Positivkontrolle: Takt/Nachholen kommt danach wirklich


@pytest.mark.parametrize("text", ["Moment, was heißt Staging?", "Wie spät ist es gerade bei dir"])
@pytest.mark.asyncio
async def test_question_goes_to_delta_not_acked(text: str, caplog) -> None:  # noqa: ANN001
    caplog.set_level(logging.INFO)
    agent, session, h, clock = await _mk(mode=None)
    assert not await _turn(agent, session, text)      # normaler Delta-Turn (LLM)
    assert not _acks(caplog)


# ── Live-Bug 21.10. (Inhaber, Raum cobalt-solar-brisk-CS5W): Echo-Bestätigungen ─────────
# Beschwerden, Feststellungen, Ausrufe und Diktat-Fragmente sind keine Aufträge: keine
# Bestätigung, schon gar kein wörtliches Echo ("Notiert: dauert sehr lange. Mach ich.").
NO_TASK = [
    "Das dauert aber sehr lange.",
    "Ja, aber es gibt dort glaube ich ... Nachrichten Option besorg ...",
    "Alter, das gibt's doch nicht.",
    "Tilga will mich doch verarschen.",
    "At Mail Punkt d e.",
    "Das ist p2 ai.",
    "Das ist doch genau das, was er in seinen Kontext steckt.",   # Nachtrag Live 21.10.
    "Wieder dumme Meldungen von Delta",                            # Kritik an Delta selbst
]
REAL_TASKS = [
    ("Bau bitte den Blur raus und mach die Qualität höher", "Blur raus und Qualität höher"),
    ("Kannst du die Mail an Samuel schicken", "Mail an Samuel schicken"),
    ("Prüf mal den Build", None),   # nur ein Stichwort: neutraler Satz, kein "Prüf Build"
]


@pytest.mark.parametrize("solo", [False, True])
@pytest.mark.parametrize("text", NO_TASK)
@pytest.mark.asyncio
async def test_no_ack_for_comments_and_fragments(text: str, solo: bool, monkeypatch, caplog) -> None:  # noqa: ANN001
    monkeypatch.setattr(solo_mode, "first_person", lambda: solo)
    caplog.set_level(logging.INFO)
    agent, session, h, clock = await _mk(mode=None)
    await _turn(agent, session, text)
    assert not _acks(caplog)
    for said in session.said:   # nie ein Echo und nie "mach ich"/"bin dran"
        assert not any(k in said.lower() for k in ("mach ich", "bin dran", "kümmer", "notiert"))


@pytest.mark.parametrize("solo", [False, True])
@pytest.mark.parametrize(("text", "gist"), REAL_TASKS)
@pytest.mark.asyncio
async def test_real_task_still_acked_without_fragments(text: str, gist: str | None, solo: bool,
                                                       monkeypatch, caplog) -> None:  # noqa: ANN001
    monkeypatch.setattr(solo_mode, "first_person", lambda: solo)
    caplog.set_level(logging.INFO)
    agent, session, h, clock = await _mk(mode=None)
    assert await _turn(agent, session, text)
    assert len(_acks(caplog)) == 1
    said = session.handles[-1].text
    assert "Claude" in said and "ich kümmer" not in said.lower()   # der Zuständige, kein Ich
    for w in (gist or "Prüf Build").split():                          # kein Inhaltswort aus dem Nutzersatz
        assert len(w) <= 3 or w not in said


@pytest.mark.parametrize("text", [
    "Schick die Mail an inhaber at mail punkt de",   # Diktat im Auftrag: kein Fragment-Echo
    "Schau mal, das dauert ewig hier",              # "schau mal" ist kein Auftrag
    "Bitte nicht schon wieder",                     # "bitte" ohne Auftragsverb
])
def test_command_detection_dictation_and_comments(text: str) -> None:
    if text.startswith("Schick"):
        assert is_command(text)
    else:
        assert not is_command(text)


@pytest.mark.asyncio
async def test_logs_stay_delta_source_not_acked(caplog) -> None:  # noqa: ANN001
    # "Prüf mal die Logs": Protokoll ist Deltas Quelle (conversation.asks_sources, 19.10.),
    # Delta antwortet selbst; schon auf main keine Bestätigung, bleibt so
    caplog.set_level(logging.INFO)
    agent, session, h, clock = await _mk(mode=None)
    assert not await _turn(agent, session, "Prüf mal die Logs")
    assert not _acks(caplog)


@pytest.mark.parametrize("text", [
    "Schreib bitte die Tests für den Parser", "Kannst du mal die Mail an Samuel schicken",
    "Okay, dann deploy das auf Staging", "Lösch den alten Branch", "Could you send the report to Samuel",
    "Please fix the login page", "Ich will, dass du den Ring langsamer machst",
])
def test_is_command_positive(text: str) -> None:
    from agent.turnack import is_command
    assert is_command(text)


@pytest.mark.parametrize("text", NO_TASK + [
    "Mail ist raus", "Hör zu, das ist alles Mist", "Okay, das passt so", "Stell dir vor, es klappt",
    "That takes way too long", "Gibt's doch nicht",
])
def test_is_command_negative(text: str) -> None:
    from agent.turnack import is_command
    assert not is_command(text, ["Claude"])


# ── Live-Bug 23.10.2026 (Call ember-vivid-spark-JAKG, gemini-3.5-flash-lite): Bruchstück-Echo ──
# Delta gab Bruchstücke aus Inhabers Satz als Pseudo-Bestätigung zurück. Die Bestätigung kommt
# aus dem festen Pool und teilt nie drei aufeinanderfolgende Wörter mit dem Nutzersatz; die
# Prompt-Schichten verlangen ganze Sätze ohne Echo und Schweigen statt Füllsatz.
_ECHO_TURNS = [
    "Schau dir bitte jetzt den Fehler im Deploy an und sag mir dann Bescheid.",
    "Kannst du mir das Dashboard mal schnell öffnen und die Zahlen vorlesen?",
    "Mach bitte den Pull Request fertig und merge ihn danach in main.",
    "Prüf mal, warum der Anruf nach zehn Minuten einfach abbricht.",
]


def _trigrams(text: str) -> set[tuple[str, ...]]:
    w = [x.lower() for x in re.findall(r"\w+", text)]
    return {tuple(w[i:i + 3]) for i in range(len(w) - 2)}


@pytest.mark.parametrize("text", _ECHO_TURNS)
@pytest.mark.parametrize("label", [None, "Router", "Claude Code"])
def test_ack_never_echoes_user_fragments(text: str, label: str | None) -> None:
    assert is_command(text)
    for en in (False, True):
        pool = AckPool(rng=lambda n: 0)
        for _ in range(8):
            line = pool.line(label, en=en)
            assert not (_trigrams(line) & _trigrams(text))
            assert "..." not in line and line.rstrip().endswith((".", "!"))
            assert len(line.split()) >= 3  # ganzer Satz, kein Bruchstück


# ── Delta-Strom + Knotenpunkt: Quittung unter 1 s für jede echte Äußerung (Produktentscheidung 10.11.) ──────────────
@pytest.mark.asyncio
async def test_stream_ack_jede_aeusserung_einmal_ohne_llm(monkeypatch, caplog) -> None:  # noqa: ANN001
    from agent import relay as relay_mod
    monkeypatch.setenv(relay_mod.ENV_DELTA_HUB, "1")
    monkeypatch.setenv(relay_mod.ENV_STREAM_ACK, "1")
    caplog.set_level(logging.INFO)
    agent, session, h, clock = await _mk(mode=None)
    await h.on_say(_pkt({"text": "Ich bin da.", "seq": 1}))     # ein Agent im Call
    session.handles[-1].finish()
    _state(session, "listening")
    _user(session, "speaking")
    _user(session, "listening")
    t0 = time.monotonic()
    assert agent.operator_stream_ack("Ich verstehe die Frage zu den Coaches-Mails nicht.", 1.0) is True
    assert time.monotonic() - t0 < 1.0
    assert session.said[-1] == "Verstanden."                          # nie ein Name, nie „gebe ich an“
    # zweites Commit-Stück desselben Strom-Turns: keine zweite Quittung, Grund im Log
    assert agent.operator_stream_ack("Und dann noch die Sache mit den Coaches.", 1.0) is False
    assert any("grund=schon_quittiert" in r.getMessage() for r in caplog.records)
    assert agent.operator_stream_ack("Ja.", 2.0) is False                                        # zu kurz, mit Grund
    assert any("grund=zu_kurz" in r.getMessage() for r in caplog.records)
    assert agent.operator_stream_ack("Frag Timo mal.", 3.0) is True                              # kurzer echter Auftrag
    assert agent.operator_stream_ack("Timo, schick die Mail an Moritz.", 4.0) is True
    assert session.said[-1] == "Verstanden."


@pytest.mark.asyncio
async def test_stream_ack_aus_ohne_knotenpunkt(monkeypatch) -> None:  # noqa: ANN001
    from agent import relay as relay_mod
    monkeypatch.delenv(relay_mod.ENV_DELTA_HUB, raising=False)
    agent, session, h, clock = await _mk(mode=None)
    assert agent.operator_stream_ack("Halt mich auf dem Laufenden zum Thema Feedback.") is False


@pytest.mark.asyncio
async def test_stream_ack_nach_eigener_delta_ausgabe_wieder(monkeypatch) -> None:  # noqa: ANN001
    """Re-Review AGT-R36 (N1): Delta antwortet mit [kurz] und der Strom-Turn bleibt offen; die nächste echte
    Äußerung im selben Turn bekommt trotzdem eine Quittung."""
    from agent import relay as relay_mod
    monkeypatch.setenv(relay_mod.ENV_DELTA_HUB, "1")
    monkeypatch.setenv(relay_mod.ENV_STREAM_ACK, "1")
    agent, session, h, clock = await _mk(mode=None)
    await h.on_say(_pkt({"text": "Ich bin da.", "seq": 1}))
    session.handles[-1].finish()
    _state(session, "listening")
    assert agent.operator_stream_ack("Ich erzähle dir mal was zu den Kampagnen.", 7.0) is True
    session.current_speech = session.say("Mhm.")            # Deltas eigene Ausgabe ([kurz])
    _state(session, "speaking")
    _state(session, "listening")
    assert agent.operator_stream_ack("Und jetzt schick bitte die Mail an Moritz.", 7.0) is True



@pytest.mark.asyncio
async def test_stream_ack_standard_aus(monkeypatch, caplog) -> None:  # noqa: ANN001
    """Produktentscheidung 10.11. (orbit-solar-calm): „dieses verstanden … sofort rausnehmen“. Ohne Schalter keine Quittung,
    mit Grund im Log; mit VOICEHOOK_DELTA_STREAM_ACK=1 wieder an."""
    import logging

    from agent import relay as relay_mod
    caplog.set_level(logging.INFO, logger="voicehook.relay")
    monkeypatch.setenv(relay_mod.ENV_DELTA_HUB, "1")
    monkeypatch.delenv(relay_mod.ENV_STREAM_ACK, raising=False)
    agent, session, h, clock = await _mk(mode=None)
    assert agent.operator_stream_ack("Ich verstehe die Frage zu den Coaches-Mails nicht.", 1.0) is False
    assert any("grund=aus" in r.getMessage() for r in caplog.records)
    for v in ("1", "true", "on"):
        monkeypatch.setenv(relay_mod.ENV_STREAM_ACK, v)
        assert relay_mod.stream_ack_on() is True
    monkeypatch.setenv(relay_mod.ENV_STREAM_ACK, "0")
    assert relay_mod.stream_ack_on() is False
