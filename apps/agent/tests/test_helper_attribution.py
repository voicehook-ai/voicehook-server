"""Helfer-Aktivität nie als Ich-Aussage (Inhaber, Call 20.10.2026).

Befund: Delta las Activity-Zeilen von Helfer-Sessions ("HH:MM:SS relay: Helfer <Rechner>:
<Session>: <Text>") in der Ich-Form vor, als wären sie vom Haupt-Agenten, samt Zweifeln
("..., aber ich sehe keine explizite Erwähnung"). Vertrag:
(1) Helfer-Zeilen stehen getrennt und mit Label (Session-Name, nie der Rechner) in dritter
    Person in Deltas Kontext und in Takt-/Stream-Ansagen: Solo-Normal, Solo-Live, Normal.
(2) Code-Filter (Inhaber präzisiert 20.10.: Board-Arbeit vorlesen ist gewollt, raus nur):
    (a) rohe Werkzeugschritte ohne Inhalt ("Anrufereignis gelesen", "lese das Call-Event",
    "Datei geöffnet", Tool-Name allein), (b) Gedanken und Zweifel (Zweifelwort im Hauptteil:
    ganze Zeile weg; nur ein klar abgetrennter Nachsatz fällt allein weg, wenn der Rest ein
    vollständiges Ergebnis ist), (c) abgehackte Fragmente, Pfade und Dateinamen. Ergebnisse,
    Fortschritt und Werkzeugschritte mit Ergebnis bleiben. Der Feed der Seite bleibt unberührt.
Positivkontrollen: eigene Zeilen des Haupt-Agenten bleiben Ich-Form (Solo) bzw. dritte Person
mit seinem Namen (Normal); Ergebniszeilen von Helfern werden mit Label vorgelesen.
Auf origin/main rot: Helfer-Zeilen landen im Ich-Stream bzw. im "Dein Arbeitsprotokoll"."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent import lang as call_lang
from agent import solo
from agent.activity import speakable, speakable_lines
from agent.helpers import helper_item
from agent.relay import DEFAULT_PERSONA, RelayAgent, build_relay_handlers
from agent.statustakt import say_instruction

from .test_activity_faq import _live_agent

OWN = "12:00:00 Edit: Fix im Router"
H_MIX = ("12:01:00 relay: Helfer Mac: Doku: Ich habe Zitate in der VOICE_LAYER.md umschrieben, "
         "aber ich sehe keine explizite Erwähnung des Pfads")
H_DOUBT = "12:01:05 relay: Helfer Mac: Doku: Ich bin nicht sicher, ob das reicht"
H_DONE = "12:01:10 relay: Helfer Mac: Doku: PR 458 gemergt"
LINES = [OWN, H_MIX, H_DOUBT, H_DONE]
# Werkzeugschritte des Haupt-Agenten (Hook-Zeilen) ohne und mit Inhalt
TOOL_RAW = ["12:00:05 Read: relay.py", "12:00:06 Bash: Ich lese gerade das Call-Event",
            "12:00:07 note: Ich habe gerade ein Anrufereignis gelesen", "12:00:08 Grep",
            "12:00:09 Edit: Datei geöffnet"]
TOOL_OK = ["12:00:10 Bash: Logs geprüft: Fehler im Login gefunden", "12:00:11 note: baue den Login-Fix",
           "12:00:12 Bash: Tests gelaufen, 12 rot"]
TOOLS = TOOL_RAW + TOOL_OK
# an Delta ohne Tool-Namen als Kopf (selfcheck.py, Live-Call 21.10.)
TOOL_OK_SPOKEN = [x.replace("Bash: ", "") for x in TOOL_OK]
TOOL_GONE = ("Call-Event", "Anrufereignis", "Grep", "relay.py", "Datei geöffnet")
TOOL_KEPT = ("Fehler im Login gefunden", "baue den Login-Fix", "12 rot")
THOUGHTS = ("ich sehe keine", "nicht sicher", "VOICE_LAYER", "Helfer Mac")


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")
    yield
    solo.set_current(False)


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _pkt(payload, ident="claude-1"):  # noqa: ANN001, ANN202
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=ident, attributes={}))


def _handlers(clock, live=False):  # noqa: ANN001, ANN202
    session = MagicMock()
    session.agent_state, session.user_state = "listening", "listening"
    if live:
        agent = _live_agent()
    else:
        agent = RelayAgent(instructions=DEFAULT_PERSONA, speakers=None)
        agent.update_instructions = AsyncMock()
    h = build_relay_handlers(session, agent, clock=clock, live=live)
    return session, agent, h


def _spoken(session) -> list[str]:  # noqa: ANN001
    return [c.kwargs.get("instructions", "") for c in session.generate_reply.call_args_list]


def _tick(h, clock, seconds: float) -> None:  # noqa: ANN001
    end = clock.t + seconds
    while clock.t < end:
        clock.t += 1.0
        h.status_takt_tick()


# ===== (2) Code-Filter ====================================================================
def test_speakable_drops_thoughts_keeps_results():
    assert speakable("PR 458 gemergt") == "PR 458 gemergt"                      # Positivkontrolle
    assert speakable("Tests grün, Deploy läuft") == "Tests grün, Deploy läuft"
    assert speakable("Ich habe Zitate in der VOICE_LAYER.md umschrieben, aber ich sehe keine "
                     "explizite Erwähnung") == "Ich habe Zitate umschrieben"
    for t in ("Ich bin nicht sicher, ob das reicht", "Vielleicht liegt es am Cache", "Mal schauen.",
              "Hmm, das ist seltsam", "Soll ich das mergen?", "Let me check the logs",
              "I'm not sure this is right", "Maybe it is the cache", "I don't see any mention"):
        assert speakable(t) is None, t
    assert speakable("Fixed the ring. But I don't see the label yet") == "Fixed the ring."
    assert speakable("Updated apps/agent/relay.py for the stream") == "Updated for the stream"
    assert speakable_lines(["10:00 Bash: run tests", "10:01 relay: Helfer Mac: A: Mal schauen"]) \
        == ["10:00 run tests"]          # Tool-Name als Kopf fällt weg (selfcheck)


def test_doubt_in_main_part_drops_whole_line_only_clean_tail_is_cut():
    assert speakable("Ursache unklar") is None                                   # nie "Ursache"
    assert speakable("Tests laufen wahrscheinlich durch") is None
    assert speakable("PR 458 gemergt, aber ich sehe keine Release-Notes") == "PR 458 gemergt"
    assert speakable("Habe den, aber ich sehe keine Tests") is None              # Rest unvollständig


def test_tool_steps_without_content_drop_with_content_stay():
    for t in ("Ich habe gerade ein Anrufereignis gelesen", "Ich lese gerade das Call-Event", "Datei geöffnet",
              "Grep", "Read", "Fehler bei Bash", "Befehl ausführen", "Reading the call event", "Checked the logs"):
        assert speakable(t) is None, t
    for t in ("PR 458 gemergt", "Deploy durch", "Tests grün", "Logs geprüft: Fehler im Login gefunden",
              "Tests gelaufen, 12 rot", "baue den Login-Fix", "Running migrations", "PR 451 geöffnet",
              "Tests laufen lassen"):                                             # Positivkontrollen
        assert speakable(t) == t, t
    assert speakable("Ich habe Zitate in der") is None                           # Fragment
    assert speakable("Schritt A") == "Schritt A" and speakable("Login an") == "Login an" \
        and speakable("User logged in") == "User logged in"
    assert speakable_lines(TOOLS) == TOOL_OK_SPOKEN
    from agent.activity import normalize_activity  # Seite: alles bleibt
    assert normalize_activity({"lines": TOOLS}) == TOOLS


def test_helper_item_label_is_session():
    assert helper_item(H_DONE) == ("Doku", "PR 458 gemergt")
    assert helper_item("Helfer Mac: Doku: PR 458 gemergt") == ("Doku", "PR 458 gemergt")
    assert helper_item(H_DOUBT) == ("Doku", "")                                 # nur Gedanke
    assert helper_item(OWN) is None


# ===== (1) Solo-Normal: Stream und Status ==================================================
def test_solo_normal_stream_helper_third_person_own_first_person():
    async def go():
        solo.set_current(True)
        solo.set_present(False)
        clock = _Clock()
        session, agent, h = _handlers(clock)
        await h.on_agent_presence(True, "Claude")
        await h.on_activity(_pkt({"lines": LINES}))
        h.status_takt_tick()
        _tick(h, clock, 61.0)
        return _spoken(session), agent.update_instructions.await_args_list

    spoken, calls = asyncio.run(go())
    assert len(spoken) == 1
    s = spoken[0]
    assert "Ich-Form" in s and 'Protokoll: "Edit: Fix im Router"' not in s and "Fix im Router" in s
    assert 'Helfer Doku: "PR 458 gemergt"' in s and 'Helfer Doku: "Ich habe Zitate umschrieben"' in s
    assert '"<Name> ..."' in s and "mein Helfer" not in s and "nie in der Ich-Form" in s
    assert 'Protokoll: "Helfer' not in s                       # nie im Ich-Stream
    assert not any(x in s for x in THOUGHTS)
    first = calls[1].args[0]                                     # Status nach dem Feed (vor Lesen)
    log = first.split("Dein Arbeitsprotokoll", 1)[1].split("Erzähl daraus", 1)[0]
    assert "Fix im Router" in log and "PR 458" not in log and "Zitate" not in log
    assert "Helfer Doku" in first and "PR 458 gemergt" in first
    assert not any(x in first for x in THOUGHTS)


# ===== (1) Solo-Live: Activity-Turn ========================================================
def test_solo_live_activity_turn_helpers_separate():
    async def go():
        solo.set_current(True)
        solo.set_present(False)
        clock = _Clock()
        _session, agent, h = _handlers(clock, live=True)
        await h.on_agent_presence(True, "Claude")
        clock.t += 21
        await h.on_activity(_pkt({"lines": LINES}))
        return [i for i in agent.chat_ctx.items if str(i.id).startswith("vh-activity-")]

    turns = asyncio.run(go())
    assert len(turns) == 1
    t = turns[0].text_content
    log = t.split("Dein Arbeitsprotokoll", 1)[1].split("Erzähl daraus", 1)[0]
    assert "Fix im Router" in log and "PR 458" not in log and "Zitate" not in log
    assert "Helfer Doku" in t and "PR 458 gemergt" in t and '"<Name> ..."' in t and "mein Helfer" not in t
    assert not any(x in t for x in THOUGHTS)


# ===== (1) Normal: Takt-Zusammenfassung und Einzelsatz ====================================
def test_normal_takt_names_helper_and_drops_thoughts():
    async def go(lines):
        solo.set_current(False)
        clock = _Clock()
        session, _agent, h = _handlers(clock)
        await h.on_agent_presence(True, "Claude")
        clock.t += 1.0                            # erster Worker-Tick kurz nach dem Beitritt
        h.status_takt_tick()
        await h.on_activity(_pkt({"lines": lines}))
        _tick(h, clock, 61.0)
        return _spoken(session)

    s = " ".join(asyncio.run(go(LINES)))
    assert "Fix im Router" in s                                         # eigene Zeile bleibt
    assert 'Helfer Doku: "PR 458 gemergt"' in s and '"<Name> ..."' in s and "der Helfer" not in s
    assert 'Protokoll: "Helfer' not in s
    assert not any(x in s for x in THOUGHTS)
    one = " ".join(asyncio.run(go([H_DONE])))                          # nur Helfer: Einzelsatz
    assert "was Doku gerade macht" in one and "Helfer Doku gerade" not in one and "PR 458 gemergt" in one
    assert "was Claude gerade macht" not in one


def test_say_instruction_helper_never_first_person_in_solo():
    solo.set_current(True)
    solo.set_present(True)
    t = say_instruction("helper", "PR 458 gemergt", "Doku")
    assert "was Doku gerade macht" in t and "mein Helfer" not in t and "dritten Person" in t and "was du gerade machst" not in t
    own = say_instruction("activity", "Fix im Router", "Claude")         # Positivkontrolle
    assert "Ich-Form" in own


# ===== Werkzeugschritte des Haupt-Agenten: Solo, Live, Normal ==============================
def _no_tool_steps(text: str) -> None:
    assert not any(x in text for x in TOOL_GONE), text
    assert all(x in text for x in TOOL_KEPT), text


def test_tool_steps_solo_stream_and_status():
    async def go():
        solo.set_current(True)
        solo.set_present(False)
        clock = _Clock()
        session, agent, h = _handlers(clock)
        await h.on_agent_presence(True, "Claude")
        await h.on_activity(_pkt({"lines": TOOLS}))
        queued = " ".join(t for _k, t in h.solo_stream())
        status = agent.update_instructions.await_args_list[1].args[0]
        h.status_takt_tick()
        _tick(h, clock, 61.0)
        return queued, status, _spoken(session)

    queued, status, spoken = asyncio.run(go())
    _no_tool_steps(queued)
    _no_tool_steps(status.split("Dein Arbeitsprotokoll", 1)[1])
    assert len(spoken) == 1 and "Ich-Form" in spoken[0]
    _no_tool_steps(spoken[0])


def test_tool_steps_live_turn():
    async def go(solo_on: bool):
        solo.set_current(solo_on)
        solo.set_present(False)
        clock = _Clock()
        _session, agent, h = _handlers(clock, live=True)
        await h.on_agent_presence(True, "Claude")
        clock.t += 21
        await h.on_activity(_pkt({"lines": TOOLS}))
        turns = [i for i in agent.chat_ctx.items if str(i.id).startswith("vh-activity-")]
        return turns[-1].text_content

    _no_tool_steps(asyncio.run(go(True)))
    _no_tool_steps(asyncio.run(go(False)))


def test_tool_steps_normal_takt_and_instructions():
    async def go():
        solo.set_current(False)
        clock = _Clock()
        session, agent, h = _handlers(clock)
        await h.on_agent_presence(True, "Claude")
        clock.t += 1.0
        h.status_takt_tick()
        await h.on_activity(_pkt({"lines": TOOLS}))
        instr = agent.update_instructions.await_args.args[0]
        _tick(h, clock, 61.0)
        return instr, " ".join(_spoken(session))

    instr, spoken = asyncio.run(go())
    _no_tool_steps(instr.split("Zuletzt hat Claude gemacht", 1)[1])
    _no_tool_steps(spoken)


def test_loop_meta_lines_never_reach_delta():
    """Produktentscheidung 20.10. (Root Cause): Delta las die per Hook gemeldeten Schritte der eigenen Schleife
    vor ("Read call event", "Wait for next call event"). Nie an Delta, Feed der Seite unberührt."""
    from agent.activity import speakable

    for s in ("Read call event", "Wait for next call event", "Ich lese gerade ein Call-Ereignis",
              "Ich schaue gerade, ob die Anruferereignisse korrekt gelesen werden",
              "Listening for the next event", "Warte auf das nächste Ereignis", "Poll-Schleife läuft",
              "Zuhör-Schleife läuft"):
        assert speakable(s) is None, s
    for s in ("PR 458 gemergt", "Tests gelaufen, 12 rot", "baue den Login-Fix",   # Positivkontrollen
              "Deploy durch, Healthcheck 200", "Warteschlange für Mails gebaut", "Retry-Loop repariert"):
        assert speakable(s) == s, s
