"""Status-Takt (Produktentscheidung 08.10.2026, Normal-Modus): Delta sagt in Sprechpausen im gewählten
Takt, was der Agent GERADE macht. Frage einmal pro Session, Antwort per Code erkannt,
Ticker nur bei neuer + frischer Info, Ereignis-Modus nur bei Board-Wechsel, Pausen-Gating."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import StopResponse

from agent.relay import TAKT_COVERED, RelayAgent, build_relay_handlers, say_covered
from agent.statustakt import (
    CONFIRM,
    TAKT_MARK,
    TAKT_MARK2,
    StatusTakt,
    interval_s,
    parse_takt,
    question,
    say_instruction,
)
from agent.tests.test_say_queue import FakeSession

CL = "claude-1"

@pytest.fixture(autouse=True)
def _takt_frage_alt(monkeypatch):
    """Alte Takt-Frage (Default aus + einmalige Frage) bleibt per Env schaltbar und getestet;
    der neue Default (1 Min, keine Frage) steht in test_takt_minute_default.py."""
    monkeypatch.setenv("VOICEHOOK_STATUS_TAKT_ASK", "1")



class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


# ── 1. Antwort-Erkennung (deterministisch) ──────────────────────────────────────────
@pytest.mark.parametrize(("text", "mode"), [
    ("Jede Minute.", "minute"), ("jede minute bitte", "minute"), ("Minütlich.", "minute"),
    ("Ja, einmal pro Minute.", "minute"), ("Sag mir jede Minute Bescheid.", "minute"),
    ("Alle fünf Minuten.", "5min"), ("alle 5 Minuten", "5min"), ("Fünf Minuten, bitte.", "5min"),
    ("Lieber alle fünf Minuten.", "5min"), ("Updates alle fünf Minuten.", "5min"),
    ("Nur wenn etwas passiert.", "ereignis"), ("nur wenn was passiert", "ereignis"),
    ("Wenn sich was ändert.", "ereignis"), ("Nur bei Änderungen.", "ereignis"),
    ("Nur wenn es was Neues gibt.", "ereignis"),
    ("Nur wenn was passiert, sonst gar nicht.", "ereignis"),
    ("Updates aus.", "aus"), ("Keine Updates mehr.", "aus"), ("Mach die Updates aus.", "aus"),
    ("Status-Updates aus, danke.", "aus"), ("Ich brauche keine Updates.", "aus"),
    ("Updates stoppen.", "aus"),
    # Umstellen: das letzte Signal gewinnt, verneintes zählt nicht
    ("Nicht jede Minute, alle fünf Minuten.", "5min"),
    ("Doch lieber jede Minute.", "minute"),
])
def test_parse_modes(text: str, mode: str) -> None:
    assert parse_takt(text) == mode


@pytest.mark.parametrize("text", [
    "", "   ", "Ja.", "Was macht Claude gerade?", "In fünf Minuten bin ich zurück.",
    "Das dauert jede Minute länger.", "Nicht jede Minute.", "gar nicht",
    "Das stimmt gar nicht.", "Erledigt.", "Stopp.", "Was passiert, wenn der Build fehlschlägt?",
    "Ich muss alle fünf Minuten meine Mails checken, weil der Kunde wartet und es wichtig ist.",
    "Wie oft soll das laufen?", "Keine Ahnung.",
])
def test_parse_no_match(text: str) -> None:
    assert parse_takt(text) is None


@pytest.mark.parametrize(("text", "mode"), [
    ("Gar nicht.", "aus"), ("Nein, gar nicht.", "aus"), ("Nie.", "aus"),
    ("Eine Minute.", "minute"), ("Fünf.", "5min"),
])
def test_parse_short_answers_only_after_question(text: str, mode: str) -> None:
    assert parse_takt(text) is None
    assert parse_takt(text, answer=True) == mode


def test_parse_allows_agent_name() -> None:
    assert parse_takt("Sag mir jede Minute, was Claude macht.") is None
    assert parse_takt("Sag mir jede Minute, was Claude macht.", names=["Claude"]) == "minute"


def test_question_and_confirm_texts() -> None:
    assert question("Claude") == ("Wie oft soll ich dir sagen, was Claude im Hintergrund macht: "
                                  "alle 15 Sekunden, jede Minute, alle fünf Minuten, nur wenn etwas passiert, oder "
                                  "gar nicht?")
    assert "dein Agent im Hintergrund" in question(None)
    assert set(CONFIRM) == {"minute", "5min", "ereignis", "aus"}


def test_intervals_env(monkeypatch) -> None:  # noqa: ANN001
    assert interval_s("minute") == 60.0 and interval_s("5min") == 300.0
    assert interval_s("ereignis") is None and interval_s("aus") is None
    monkeypatch.setenv("VOICEHOOK_STATUS_TAKT_MINUTE_S", "5")
    monkeypatch.setenv("VOICEHOOK_STATUS_TAKT_5MIN_S", "kaputt")
    assert interval_s("minute") == 5.0 and interval_s("5min") == 300.0


# ── 2. Logik je Raum (StatusTakt, injizierte Uhr) ──────────────────────────────────
def _takt(mode: str | None = None) -> tuple[StatusTakt, Clock]:
    c = Clock()
    t = StatusTakt(c, covered=lambda i, r: say_covered(i, r, TAKT_COVERED))
    t.on_presence(True)
    t.on_operator_said("Hallo, hier ist Claude.")  # Begrüßung
    if mode is not None:
        t.set_mode(mode)
        t.asked = True
    return t, c


def _poll(t: StatusTakt, pause: bool = True):  # noqa: ANN202
    """("frage", Satz) | ("update", (Art, Info-Text)) | None"""
    a = t.poll(pause=pause, name="Claude")
    if a is None:
        return None
    if a.kind == "update":
        assert a.text == a.info.instruction("Claude")  # Delta formuliert aus genau dieser Info
        return a.kind, (a.info.kind, a.info.text)
    return a.kind, a.text


def test_default_off_never_speaks() -> None:
    t, c = _takt()
    t.asked = True                       # Frage gestellt, keine Antwort
    t.on_board({"doing": "baut den Login-Fix", "done": []})
    t.on_activity(["10:00:01 Bash: Running tests"])
    for _ in range(10):
        c.t += 61
        assert _poll(t) is None
    assert t.mode == "aus"


def test_question_once_per_session_after_greet_in_pause() -> None:
    c = Clock()
    t = StatusTakt(c)
    assert _poll(t) is None              # kein Agent im Raum
    t.on_presence(True)
    assert _poll(t) is None              # Begrüßung noch nicht da, < ASK_AFTER_S
    c.t += 9                             # spätestens nach ASK_AFTER_S
    assert _poll(t, pause=False) is None  # keine Pause: warten
    assert _poll(t) == ("frage", question("Claude"))
    c.t += 30
    assert _poll(t) is None
    t.on_presence(False)
    t.on_presence(True)                  # Agent geht und kommt: nicht noch einmal
    c.t += 30
    assert _poll(t) is None


def test_question_not_asked_when_user_already_chose() -> None:
    c = Clock()
    t = StatusTakt(c)
    t.on_presence(True)
    t.set_mode("minute")
    c.t += 20
    assert _poll(t) is None
    assert not t.asked


def test_question_reasked_after_operator_priority() -> None:
    t, c = _takt()
    c.t += 8                             # Operator seit der Begrüßung >= 8 s ruhig
    assert _poll(t)[0] == "frage"
    t.question_interrupted()             # Operator-Aussage hatte Vorrang
    assert _poll(t) is None              # nicht sofort neu (#196)
    c.t += 60
    assert _poll(t)[0] == "frage"


# ── #196: Frage erst bei Operator-Ruhe, Retry >= 60 s, höchstens 2 Versuche ──────────────
def test_question_waits_while_operator_says_in_a_row() -> None:
    t, c = _takt()                       # Begrüßung bei t0
    for _ in range(4):                   # Operator spricht in der Startphase viel
        c.t += 5
        t.on_operator_activity()         # queued / spoken
        assert _poll(t) is None
    c.t += 7.9                           # < 8 s seit der letzten Operator-Aktivität
    assert _poll(t) is None
    c.t += 0.1
    assert _poll(t) == ("frage", question("Claude"))


def test_question_quiet_window_env(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv("VOICEHOOK_STATUS_TAKT_ASK_QUIET_S", "3")
    t, c = _takt()
    c.t += 2.9
    assert _poll(t) is None
    c.t += 0.1
    assert _poll(t)[0] == "frage"


def test_question_no_retry_before_60s_and_quiet() -> None:
    t, c = _takt()
    c.t += 8
    assert _poll(t)[0] == "frage"
    t.on_operator_activity()             # Operator-Say verdrängt die Frage
    t.question_interrupted()
    for _ in range(59):
        c.t += 1
        assert _poll(t) is None
    c.t += 1                             # 60 s nach dem Abbruch, Operator >= 8 s ruhig
    assert _poll(t)[0] == "frage"


def test_question_retry_also_waits_for_operator_quiet() -> None:
    t, c = _takt()
    c.t += 8
    assert _poll(t)[0] == "frage"
    t.question_interrupted()
    c.t += 55
    t.on_operator_activity()
    c.t += 5                             # 60 s um, aber Operator erst 5 s ruhig
    assert _poll(t) is None
    c.t += 3
    assert _poll(t)[0] == "frage"


def test_question_at_most_two_tries_then_never(caplog) -> None:  # noqa: ANN001
    t, c = _takt()
    c.t += 8
    assert _poll(t)[0] == "frage"        # Versuch 1
    t.question_interrupted()             # begonnen + abgebrochen: zählt
    c.t += 60
    assert _poll(t)[0] == "frage"        # Versuch 2
    with caplog.at_level("INFO", logger="voicehook.statustakt"):
        t.question_interrupted()
    assert "[status-takt] frage aufgegeben versuche=2" in caplog.text
    for _ in range(20):                  # danach nie wieder
        c.t += 61
        assert _poll(t) is None
    assert t.mode == "aus"
    t.set_mode("minute")                 # Nutzer kann jederzeit selbst umstellen
    assert t.mode == "minute"


def test_question_finished_counts_no_retry() -> None:
    t, c = _takt()
    c.t += 8
    assert _poll(t)[0] == "frage"        # vollständig gesprochen: kein Abbruch
    for _ in range(5):
        c.t += 61
        assert _poll(t) is None


def test_ticker_speaks_only_new_info_silent_otherwise() -> None:
    t, c = _takt("minute")
    c.t += 30
    t.on_board({"doing": "baut den Login-Fix", "done": []})
    assert _poll(t) is None              # vor dem ersten Tick nichts
    c.t += 30                            # Tick nach 60 s
    assert _poll(t) == ("update", ("doing", "baut den Login-Fix"))
    c.t += 60                            # nichts Neues: still (kein "nichts Neues")
    assert _poll(t) is None
    c.t += 30
    t.on_activity(["10:02:00 Bash: Running tests"])
    c.t += 30
    assert _poll(t) == ("update", ("activity", "10:02:00 Bash: Running tests"))
    c.t += 60
    assert _poll(t) is None


def test_five_minute_interval() -> None:
    t, c = _takt("5min")
    c.t += 250
    t.on_board({"doing": "baut den Login-Fix", "done": []})
    c.t += 40
    assert _poll(t) is None              # erst nach 300 s
    c.t += 10
    assert _poll(t) == ("update", ("doing", "baut den Login-Fix"))


def test_old_but_not_superseded_info_still_spoken() -> None:
    """Seit 23.10. kein Frische-Fenster: alt, aber nicht überholt und nicht gesagt -> sagen, einmal."""
    t, c = _takt("minute")
    t.on_board({"doing": "baut den Login-Fix", "done": []})
    c.t += 60
    a = _poll(t)
    assert a is not None and "baut den Login-Fix" in str(a)
    c.t += 60
    assert _poll(t) is None                                    # nie zweimal


def test_info_ages_while_waiting_for_pause() -> None:
    """Minute: Info wartet auf eine Pause und verfällt dabei nicht (23.10.); ein neueres doing
    desselben Agenten überholt sie."""
    t, c = _takt("minute")
    c.t += 30
    t.on_board({"doing": "baut den Login-Fix", "done": []})
    c.t += 30
    assert _poll(t, pause=False) is None  # Tick, aber keine Pause
    c.t += 95                            # 125 s alt, nächster Takt
    a = _poll(t)
    assert a is not None and "baut den Login-Fix" in str(a)
    t.on_board({"doing": "baut A", "done": []})
    t.on_board({"doing": "baut B", "done": []})                # A überholt, bevor es dran war
    c.t += 60
    a = _poll(t)
    assert a is not None and "baut B" in str(a) and "baut A" not in str(a)


def test_five_min_window_is_the_interval_fhql() -> None:
    """FHQL 10.10.: bei "alle 5 Min" war jede Info am Takt älter als 60 s, Delta schwieg.
    Das Frische-Fenster ist im Takt-Modus der Takt selbst (ab der letzten Ansage neu)."""
    t, c = _takt("5min")
    c.t += 60
    t.on_board({"doing": "baut den Login-Fix", "done": []})   # 4 min vor dem Takt
    c.t += 240
    assert _poll(t) == ("update", ("doing", "baut den Login-Fix"))
    c.t += 300                                              # nächster Takt, nichts Neues
    assert _poll(t) is None
    t.on_board({"doing": "baut B", "done": []})
    c.t += 290
    assert _poll(t, pause=False) is None                    # Takt, keine Pause: wartet
    c.t += 310                                              # nächster Takt: alt, aber nicht überholt
    assert _poll(t) == ("update", ("doing", "baut B"))


def test_only_newest_single_info_per_announcement() -> None:
    t, c = _takt("minute")
    t.on_board({"doing": "baut den Login-Fix", "open": ["Tests"], "done": ["Analyse", "Plan"]})
    t.on_activity(["Read file", "Edit relay", "Running tests"])
    c.t += 60.0 - 1
    t.on_board({"doing": "baut den Login-Fix", "done": ["Analyse", "Plan"]})  # unverändert
    c.t += 1
    # seit 23.10. kein Alters-Fenster: das noch nie gesagte doing zählt weiter; je Art nur die neueste Zeile
    t.on_activity(["Read file", "Edit relay", "Running tests", "Sending deploy to JEV"])
    c.t += 1
    t.next_tick = c.t
    a = t.poll(pause=True, name="Claude")
    assert "Sending deploy to JEV" in a.text and "baut den Login-Fix" in a.text   # nichts verfällt nach Zeit


def test_doing_and_activity_in_one_summary() -> None:
    """Seit 19.10. (Inhaber: "zusammengefasst"): alles Neue seit der letzten Ansage in EINER
    Ansage, höchstens zwei Sätze, statt nur des einen Punkts."""
    t, c = _takt("minute")
    c.t += 50
    t.on_board({"doing": "testet den Deploy", "done": []})
    t.on_activity(["Bash: Running tests"])
    c.t += 10
    a = t.poll(pause=True, name="Claude")
    assert a.kind == "update" and a.text.startswith(TAKT_MARK2)
    assert "testet den Deploy" in a.text and "Running tests" in a.text
    assert [i.kind for i in a.infos] == ["doing", "activity"]


def test_already_announced_not_repeated() -> None:
    t, c = _takt("minute")
    c.t += 50
    t.on_board({"doing": "baut den Login-Fix", "done": []})
    c.t += 10
    assert _poll(t) == ("update", ("doing", "baut den Login-Fix"))
    c.t += 20
    t.on_board({"doing": "baut den Login-Fix", "open": ["Doku"], "done": []})  # gleiches doing
    c.t += 40
    assert _poll(t) is None


def test_older_unannounced_info_is_overtaken() -> None:
    """E2E-Fund 08.10.: Feed-Zeile kam vor dem Board, das Board wurde angesagt, im nächsten
    Takt kam die ältere Zeile hinterher. Nur was NACH der letzten Ansage kam, ist neu."""
    t, c = _takt("minute")
    c.t += 40
    t.on_activity(["10:00:01 Read: relay.py"])
    c.t += 1
    t.on_board({"doing": "baut den Status-Takt", "done": []})
    c.t += 19
    a = t.poll(pause=True, name="Claude")   # seit 19.10.: beide in einer Zusammenfassung
    assert "baut den Status-Takt" in a.text and "relay.py" in a.text
    c.t += 30                            # Zeile ist noch < 60 s alt, aber schon angesagt
    t.next_tick = c.t
    assert _poll(t) is None


def test_pending_dropped_without_pause_until_next_tick() -> None:
    t, c = _takt("minute")
    c.t += 50
    t.on_board({"doing": "baut den Login-Fix", "done": []})
    c.t += 10
    assert _poll(t, pause=False) is None
    c.t += 59
    assert _poll(t, pause=False) is None
    c.t += 1                             # nächster Tick: kein Verfall nach Zeit, jetzt mit Pause
    a = _poll(t)
    assert a is not None and "baut den Login-Fix" in str(a)


def test_operator_said_same_recently_skips() -> None:
    t, c = _takt("minute")
    c.t += 50
    t.on_board({"doing": "baut den Login-Fix", "done": []})
    t.on_operator_said("Ich baue gerade den Login-Fix.")
    c.t += 10 - 0.5
    t.next_tick = c.t
    assert _poll(t) is None              # < 10 s nach der gleichen Aussage des Agenten
    c.t += 60
    assert _poll(t) is None              # gilt als angesagt


def test_event_mode_activity_and_board_trigger() -> None:
    """Laufend (Produktentscheidung 10.10., 89WL): auch eine neue Aktivitäts-Zeile ist ein Ereignis; seit 23.10.
    ohne Mindestabstand (neue Info sofort), ohne Neues keine Ansage."""
    t, c = _takt("ereignis")
    t.on_activity(["Bash: Running tests"])
    c.t += 5
    assert _poll(t) == ("update", ("activity", "Bash: Running tests"))
    c.t += 5
    assert _poll(t) is None              # nichts Neues
    c.t += 25
    t.on_board({"doing": "baut den Login-Fix", "done": []})
    c.t += 3
    assert _poll(t) == ("update", ("doing", "baut den Login-Fix"))   # kein 60-s-Abstand mehr
    c.t += 70
    assert _poll(t) is None


def test_event_mode_new_done_item() -> None:
    t, c = _takt("ereignis")
    t.on_board({"doing": "", "done": ["Login-Fix"]})
    assert _poll(t) == ("update", ("done", "Login-Fix"))


def test_event_mode_no_rate_limit_newest_wins() -> None:
    """Seit 23.10.: kein Mindestabstand; jede neue Info sofort, nichts doppelt."""
    t, c = _takt("ereignis")
    t.on_board({"doing": "baut A", "done": []})
    assert _poll(t) == ("update", ("doing", "baut A"))
    c.t += 10
    t.on_board({"doing": "baut B", "done": ["A"]})
    assert _poll(t) == ("update", ("doing", "baut B"))   # sofort, kein 60-s-Abstand
    c.t += 60
    assert _poll(t) is None                               # dieselbe Info nie zweimal


def test_mode_switch_resets() -> None:
    t, c = _takt("minute")
    t.set_mode("aus")
    c.t += 30
    t.on_board({"doing": "baut A", "done": []})
    c.t += 30
    assert _poll(t) is None


# ── 3. Relay: Pausen-Gating, Barge-in, Vorrang, Umstellung ohne LLM ─────────────────
def _pkt(payload: dict, who: str = CL):  # noqa: ANN202
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=who))


class TaktSession(FakeSession):
    """Wie FakeSession, plus generate_reply(instructions=...): Delta formuliert selbst."""

    def __init__(self) -> None:
        super().__init__()
        self.replies: list = []

    def generate_reply(self, user_input: str = "", allow_interruptions: bool = True,
                       instructions: str | None = None):  # noqa: ANN201
        h = self.say(instructions if instructions is not None else user_input, allow_interruptions)
        h.instructions = instructions
        self.replies.append(h)
        return h


def _updates(session: TaktSession) -> list[str]:
    """Instruktionen der Takt-Ansagen (Delta-Turns), nie direkt gesprochene Sätze."""
    return [h.instructions for h in session.replies if (h.instructions or "").startswith(TAKT_MARK)]


def _raw_said(session: TaktSession) -> list[str]:
    """Direkt an die TTS gegebene Sätze (session.say), ohne Delta-Turns."""
    return [h.text for h in session.handles if h not in session.replies]


async def _setup(mode: str | None = "minute", present: bool = True):  # noqa: ANN202
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {CL: SimpleNamespace(
        identity=CL, name=CL, attributes={"vh.role": "agent", "vh.name": "Claude"})}
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    clock = Clock()
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30, clock=clock)
    if present:
        await h.on_agent_presence(True, "Claude", operators=[CL])
    h.status_takt_tick()                 # Startzeit
    if mode is not None:
        with pytest.raises(StopResponse):
            await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(
                text_content={"minute": "Jede Minute.", "ereignis": "Nur wenn was passiert.",
                              "5min": "Alle fünf Minuten.", "aus": "Updates aus."}[mode]))
        session.handles[-1].finish()     # Bestätigung gesprochen
    return agent, session, h, clock


async def _board(h, doing: str, done=()) -> None:  # noqa: ANN001
    await h.on_status(_pkt({"doing": doing, "done": list(done)}))


@pytest.mark.asyncio
async def test_switch_phrase_confirms_without_llm_answer():
    agent, session, h, clock = await _setup(mode=None)
    msg = SimpleNamespace(text_content="Alle fünf Minuten, bitte.")
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(MagicMock(), new_message=msg)
    assert session.said[-1] == CONFIRM["5min"]
    assert agent._chat_ctx.items[-1] is msg          # Äußerung bleibt im Verlauf
    assert h.is_takt_command("Updates aus.") is True  # Worker: nicht an Operatoren
    assert h.is_takt_command("Was macht Claude gerade?") is False


@pytest.mark.asyncio
async def test_no_switch_without_agent_in_room():
    agent, session, h, clock = await _setup(mode=None, present=False)
    await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(
        text_content="Jede Minute."))            # normaler Turn, keine StopResponse
    assert session.said == []
    assert h.is_takt_command("Jede Minute.") is False


@pytest.mark.asyncio
async def test_relay_question_once_then_answer_window():
    agent, session, h, clock = await _setup(mode=None)
    await h.on_say(_pkt({"text": "Hallo, hier ist Claude.", "seq": 1}))
    greet = session.handles[-1]
    clock.t += 5
    h.status_takt_tick()
    assert session.said == ["Hallo, hier ist Claude."]  # Begrüßung läuft: warten
    greet.finish()
    session.listeners["agent_state_changed"](SimpleNamespace(old_state="speaking",
                                                             new_state="listening"))
    clock.t += 1
    h.status_takt_tick()
    assert len(session.said) == 1                    # < 2 s nach dem Ende der Begrüßung
    clock.t += 1.5
    h.status_takt_tick()
    assert len(session.said) == 1                    # Operator erst 2,5 s ruhig (#196: 8 s)
    clock.t += 5.5
    h.status_takt_tick()
    assert session.said[-1] == question("Claude")
    session.handles[-1].finish()
    clock.t += 30
    h.status_takt_tick()
    assert session.said.count(question("Claude")) == 1
    with pytest.raises(StopResponse):                # knappe Antwort im Antwortfenster
        await agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(
            text_content="Gar nicht."))
    assert session.said[-1] == CONFIRM["aus"]


@pytest.mark.asyncio
async def test_relay_question_prod_repro_196(caplog):  # noqa: ANN001
    """Prod 08.10. 16:42-16:44: Frage dreimal begonnen, je nach 0,1-1 s abgebrochen
    (operator_say, operator_say, barge_in). Jetzt: Frage erst nach 8 s Operator-Ruhe,
    Retry frühestens nach 60 s, höchstens 2 Versuche, danach nie wieder."""
    caplog.set_level("INFO", logger="voicehook.statustakt")
    agent, session, h, clock = await _setup(mode=None)

    async def op_say(seq: int, text: str) -> None:
        await h.on_say(_pkt({"text": text, "seq": seq}))
        session.handles[-1].finish()
        session.listeners["agent_state_changed"](SimpleNamespace(old_state="speaking",
                                                                 new_state="listening"))

    def asked() -> int:
        return session.said.count(question("Claude"))

    await op_say(1, "Hallo, hier ist Claude.")
    for i in range(2, 6):                            # Operator spricht in Folge, Abstand 4 s
        clock.t += 4
        h.status_takt_tick()
        assert asked() == 0                          # nie zwischen zwei Operator-Says
        await op_say(i, f"Zwischenstand {i}.")
    clock.t += 7.5
    h.status_takt_tick()
    assert asked() == 0                              # < 8 s Operator-Ruhe
    clock.t += 0.5
    h.status_takt_tick()
    assert asked() == 1                              # Versuch 1
    q1 = session.handles[-1]
    clock.t += 1
    await h.on_say(_pkt({"text": "Noch was.", "seq": 9, "priority": "urgent"}))  # verdrängt die Frage
    assert q1.done() and q1.interrupted
    session.handles[-1].finish()
    session.listeners["agent_state_changed"](SimpleNamespace(old_state="speaking",
                                                             new_state="listening"))
    for _ in range(58):                              # kein Retry vor 60 s
        clock.t += 1
        h.status_takt_tick()
    assert asked() == 1
    clock.t += 2
    h.status_takt_tick()
    assert asked() == 2                              # Versuch 2
    session.user("speaking")                         # Nutzer fällt ins Wort (barge_in)
    assert session.handles[-1].interrupted
    session.user("listening")
    for _ in range(10):                              # danach nie wieder
        clock.t += 61
        h.status_takt_tick()
    assert asked() == 2
    assert "[status-takt] frage aufgegeben versuche=2" in caplog.text
    assert h.is_takt_command("Jede Minute.") is True  # selbst umstellen geht weiter


@pytest.mark.asyncio
async def test_relay_speaks_in_pause():
    agent, session, h, clock = await _setup("minute")
    clock.t += 50
    await _board(h, "baut den Login-Fix")
    clock.t += 10
    h.status_takt_tick()
    assert _updates(session) == [say_instruction("doing", "baut den Login-Fix", "Claude")]
    assert not any("Login-Fix" in t for t in _raw_said(session))  # nie roh an die TTS


@pytest.mark.asyncio
async def test_relay_waits_while_user_speaks():
    agent, session, h, clock = await _setup("minute")
    clock.t += 50
    await _board(h, "baut den Login-Fix")
    clock.t += 10
    session.user("speaking")
    h.status_takt_tick()
    assert session.said[-1] == CONFIRM["minute"]
    session.user("listening")
    clock.t += 1                                     # still, aber < 2 s
    h.status_takt_tick()
    assert session.said[-1] == CONFIRM["minute"]
    clock.t += 4.5                                   # Turn ohne Antwort: >= 5 s Abstand
    h.status_takt_tick()
    assert _updates(session) == [say_instruction("doing", "baut den Login-Fix", "Claude")]


@pytest.mark.asyncio
async def test_relay_waits_for_queued_operator_say_and_never_interrupts_it():
    agent, session, h, clock = await _setup("minute")
    clock.t += 50
    await _board(h, "baut den Login-Fix")
    await h.on_say(_pkt({"text": "Der Build ist durch.", "seq": 2}))
    clock.t += 10
    h.status_takt_tick()
    assert session.said[-1] == "Der Build ist durch."  # Operator-Say läuft, kein Update
    assert _updates(session) == []
    session.handles[-1].finish()
    session.listeners["agent_state_changed"](SimpleNamespace(old_state="speaking",
                                                             new_state="listening"))
    clock.t += 2.5
    h.status_takt_tick()
    assert _updates(session) == [say_instruction("doing", "baut den Login-Fix", "Claude")]


@pytest.mark.asyncio
async def test_relay_barge_in_aborts_without_requeue():
    agent, session, h, clock = await _setup("minute")
    clock.t += 50
    await _board(h, "baut den Login-Fix")
    clock.t += 10
    h.status_takt_tick()
    upd = session.handles[-1]
    assert upd.instructions == say_instruction("doing", "baut den Login-Fix", "Claude")
    session.user("speaking")                         # Nutzer fällt ins Wort
    assert upd.done() and upd.interrupted
    session.user("listening")
    for _ in range(3):
        clock.t += 30
        h.status_takt_tick()
    assert len(_updates(session)) == 1               # nie neu eingereiht


@pytest.mark.asyncio
async def test_relay_operator_say_has_priority_over_running_update():
    """Nur urgent verdrängt eine laufende Ansage; append reiht sich dahinter
    (Produktentscheidung 20.10.2026, test_say_append_resume.py)."""
    agent, session, h, clock = await _setup("minute")
    clock.t += 50
    await _board(h, "baut den Login-Fix")
    clock.t += 10
    h.status_takt_tick()
    upd = session.handles[-1]
    await h.on_say(_pkt({"text": "Kurze Frage an dich.", "seq": 3, "priority": "urgent"}))
    assert upd.done() and upd.interrupted            # Update weicht der dringenden Aussage


@pytest.mark.asyncio
async def test_relay_off_in_live_and_strict():
    for kw in ({"live": True}, {}):
        room = MagicMock()
        room.local_participant.publish_data = AsyncMock()
        agent = RelayAgent(instructions="x", speakers=None, strict=not kw)
        agent.update_instructions = AsyncMock()
        agent.update_chat_ctx = AsyncMock()
        session = FakeSession()
        h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, clock=Clock(), **kw)
        await h.on_agent_presence(True, "Claude", operators=[CL])
        assert h.is_takt_command("Jede Minute.") is False
        h.status_takt_tick()
        assert session.said == []


# ── 4. Worker: Takt-Umstellung geht nicht als Auftrag an den Agenten ────────────────
def test_worker_takt_phrase_only_to_humans(monkeypatch):  # noqa: ANN001
    from types import SimpleNamespace as N

    from agent.tests.test_worker import _entrypoint_transcripts

    ev = [("user_input_transcribed", N(transcript="Jede Minute.", is_final=True, item_id=None)),
          ("user_input_transcribed", N(transcript="Was macht Claude?", is_final=True, item_id=None)),
          ("_turn_end", None)]
    out, _seen = _entrypoint_transcripts(monkeypatch, False, ev)
    # Mitschrift: eine Zeile je Turn (Produktentscheidung 17.10.); Operator am Turn-Ende nur den normalen
    # Satz, den Befehl nie
    assert [(m["text"], d) for m, d in out] == [("Jede Minute.", ["inhaber-laptop-web"]),
                                                ("Jede Minute. Was macht Claude?", ["inhaber-laptop-web"]),
                                                ("Was macht Claude?", ["claude-cli"])]


def test_worker_live_takt_phrase_unchanged(monkeypatch):  # noqa: ANN001
    from types import SimpleNamespace as N

    from agent.tests.test_worker import _entrypoint_transcripts

    ev = [("user_input_transcribed", N(transcript="Jede Minute.", is_final=True, item_id="GI_1"))]
    out, _seen = _entrypoint_transcripts(monkeypatch, True, ev)
    assert [d for _m, d in out] == [None]      # Live: kein Status-Takt, alles wie bisher


# ── 5. Formulierung durch Delta: Regel in den Instructions, Takt-Turn im llm_node ────
def test_activity_block_has_summary_rule():
    from agent.activity import activity_block

    blk = activity_block(["10:00:01 Bash: Sending deploy to JEV"], "Claude")
    for part in ("kurz zusammengefasst und bündig", "in der Sprache des Nutzers",
                 "in der dritten Person", "keine Tool-Namen", "keine Uhrzeiten",
                 "nie eine Zeile wörtlich vorlesen"):
        assert part in blk


@pytest.mark.asyncio
async def test_normal_instructions_carry_summary_rule():
    agent, session, h, clock = await _setup(mode=None)
    await h.on_activity(SimpleNamespace(data=json.dumps({"lines": ["Bash: Sending deploy"]}).encode(),
                                        participant=SimpleNamespace(identity=CL)))
    instr = agent.update_instructions.await_args.args[0]
    assert "nie eine Zeile wörtlich vorlesen" in instr and "in der Sprache des Nutzers" in instr


def test_say_instruction_one_line_no_raw_reading():
    t = say_instruction("activity", "Sending deploy to JEV", "Claude")
    assert t.startswith(TAKT_MARK)
    assert '"Sending deploy to JEV"' in t
    assert "genau einen kurzen Satz" in t and "in der Sprache des Nutzers" in t
    assert "nie wörtlich" in t and "keine Tool-Namen" in t and "kein Wartesatz" in t
    assert "was dein Agent gerade macht" in say_instruction("doing", "baut X", None)
    assert "Arbeitsprotokoll von deinem Agenten" in say_instruction("activity", "x", None)


def test_info_instruction_strips_time_and_tool():
    from agent.statustakt import Info

    i = Info("activity", "10:00:01 Bash: Sending deploy to JEV", 0.0)
    assert '"Sending deploy to JEV"' in i.instruction("Claude")
    assert "10:00:01" not in i.instruction("Claude") and "Bash" not in i.instruction("Claude")


async def _llm_turn(monkeypatch, agent, items, *chunks):  # noqa: ANN001, ANN202
    from livekit.agents import Agent, llm

    seen = {}

    async def fake_llm_node(_agent, ctx, _tools, _ms):
        seen["ctx"] = ctx
        for c in chunks:
            yield c

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    for role, text in items:
        ctx.add_message(role=role, content=text)
    out = [c async for c in agent.llm_node(ctx, [], None)]
    return "".join(c if isinstance(c, str) else (c.delta.content or "") for c in out), seen["ctx"]


@pytest.mark.asyncio
async def test_llm_node_takt_turn_last_one_sentence_no_wait(monkeypatch):  # noqa: ANN001
    agent, session, h, clock = await _setup(mode="minute")
    instr = say_instruction("activity", "Sending deploy to JEV", "Claude")
    text, ctx = await _llm_turn(
        monkeypatch, agent,
        [("system", "Kern"), ("user", "Wie geht's?"), ("assistant", "Gut."), ("system", instr)],
        "Moment, Claude schaut. ", "Claude spielt gerade das Deployment auf JEV ein. ",
        "Das dauert noch.")
    assert ctx.items[-1].text_content == instr          # Turn-Instruktion ist der letzte Eintrag
    assert not any(getattr(i, "id", None) == "vh-wait" for i in ctx.items)
    assert text.strip() == "Claude spielt gerade das Deployment auf JEV ein."  # ein Satz, kein Wartesatz


@pytest.mark.asyncio
async def test_status_request_feed_fallback_via_delta():
    """Nachfrage ohne doing: früher sprach Delta die Feed-Zeile roh ("Zuletzt bei Claude:
    Running tests."), jetzt formuliert er sie (Produktentscheidung 08.10.2026)."""
    agent, session, h, clock = await _setup(mode=None)
    await h.on_activity(SimpleNamespace(data=json.dumps({"lines": ["17:12:03 Bash: Running tests"]}).encode(),
                                        participant=SimpleNamespace(identity=CL)))
    await h.on_user_text("Was macht Claude gerade?")
    clock.t += 3
    await h.on_status(_pkt({"open": ["Doku"]}))
    assert [r.instructions for r in session.replies] == [
        say_instruction("activity", "Running tests", "Claude")]
    assert not any("Running tests" in t for t in _raw_said(session))


# ----- Ein-Satz-Kappung: Abkürzungen sind kein Satzende -----------------------------------

def test_one_sentence_skips_abbreviations():
    from agent.relay import _OneSentence
    s = _OneSentence()
    out = s.feed("Claude prüft z. B. die Tests, d. h. die ganze Suite. Danach kommt mehr.")
    assert out == "Claude prüft z. B. die Tests, d. h. die ganze Suite."
    assert s.feed("Noch ein Satz.") == ""


def test_one_sentence_skips_numbers_and_common_abbr():
    from agent.relay import _OneSentence
    assert _OneSentence().feed("Er ist bei Schritt 3. von ca. fünf. Rest.") == \
        "Er ist bei Schritt 3. von ca. fünf."
    assert _OneSentence().feed("Fertig! Weiter.") == "Fertig!"
    assert _OneSentence().feed("Claude deployt gerade.") == "Claude deployt gerade."


def test_one_sentence_streams_until_end():
    from agent.relay import _OneSentence
    s = _OneSentence()
    assert s.feed("Claude baut ") == "Claude baut "
    assert s.feed("gerade den Fix. Und mehr") == "gerade den Fix."
    assert s.feed("weiter.") == ""
