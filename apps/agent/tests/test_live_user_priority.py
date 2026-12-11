"""Live-Modus: der Nutzer-Turn hat immer Vorrang (Produktentscheidung 06.10.2026, "Agents reden mir rein").

E2E gegen main (tests/e2e/live_user_priority.py): operator.say ging 0,01 s nach Ankunft an
Gemini, 3,2 s BEVOR der Nutzer fertig war; sein Satz kam nur halb im Transkript an
("Sag mal, was ist eigentlich"), der Rest war weg. Ursache: in Live meldet livekit
user_state "speaking" erst mit Geminis Input-Transkription (4,9 bis 9,2 s nach
Sprechbeginn) und "listening" erst nach Deltas Antwort. Fix: lokale VAD (worker) +
Geminis offener Nutzer-Turn (Interim bis final) halten die Operator-Queue an.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent import relay
from agent.tests.test_say_queue import QUIET, _build, _pkt, _status


def _tr(text: str, final: bool) -> SimpleNamespace:
    return SimpleNamespace(transcript=text, is_final=final, item_id="GI_1")


@pytest.mark.asyncio
async def test_live_say_waits_while_user_speaks_vad():
    session, _agent, _room, h = _build(live=True)
    session.user("speaking")                               # lokale VAD
    await h.on_say(_pkt({"text": "Deploy fertig.", "seq": 1}))
    await asyncio.sleep(QUIET * 3)
    assert session.said == []
    session.user("listening")
    await asyncio.sleep(QUIET * 3)
    assert len(session.said) == 1 and "Deploy fertig." in session.said[0]


@pytest.mark.asyncio
async def test_live_say_waits_for_gemini_turn_to_close_not_just_vad_pause(monkeypatch):
    """Pause im Satz (VAD listening) oder Gemini antwortet gerade: Turn ist offen, bis
    Gemini das finale Nutzer-Transkript schickt (höchstens Notfall-Frist). Dann + Stille."""
    monkeypatch.setenv("VOICEHOOK_LIVE_REPLY_GRACE_MS", "1000")
    monkeypatch.setenv("VOICEHOOK_SAY_QUIET_MS", "50")
    from unittest.mock import AsyncMock

    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_say_queue import FakeSession, _room

    session, room = FakeSession(), _room()
    agent = RelayAgent(instructions="x")
    agent.update_chat_ctx = AsyncMock()
    h = build_relay_handlers(session, agent, room=room, live=True)
    session.user("speaking")
    h.on_user_transcript(_tr("Sag mal,", False))           # Gemini hört ihn
    await h.on_say(_pkt({"text": "Deploy fertig.", "seq": 1}))
    session.user("listening")                              # Pause im Satz
    await asyncio.sleep(0.3)
    assert session.said == []                              # Turn offen: warten
    h.on_user_transcript(_tr("Sag mal, was ist die Hauptstadt von Frankreich?", True))
    await asyncio.sleep(0.1)
    assert session.said == []                              # 300-ms-Fenster nach dem Finale
    await asyncio.sleep(0.4)
    assert len(session.said) == 1
    assert _status(room)[0] == (1, "queued")


@pytest.mark.asyncio
async def test_live_say_after_delta_reply_to_user():
    """Reihenfolge: zuerst Deltas Antwort auf den Nutzer, dann die Queue."""
    session, _agent, _room, h = _build(live=True)
    h.on_user_transcript(_tr("Wie spät ist es?", False))
    await h.on_say(_pkt({"text": "Info von Claude.", "seq": 1}))
    session.agent_state, session.current_speech = "speaking", object()  # Delta antwortet
    h.on_user_transcript(_tr("Wie spät ist es?", True))    # Gemini schließt den Turn
    await asyncio.sleep(QUIET * 3)
    assert session.said == []                              # Delta spricht noch
    session.agent_state = "listening"
    session.listeners["agent_state_changed"](SimpleNamespace(new_state="listening"))
    await asyncio.sleep(QUIET * 3)
    assert len(session.said) == 1 and "Info von Claude." in session.said[0]


@pytest.mark.asyncio
async def test_live_turn_open_has_upper_bound(monkeypatch):
    monkeypatch.setattr(relay, "LIVE_TURN_OPEN_MAX_S", QUIET)
    session, _agent, _room, h = _build(live=True)
    h.on_user_transcript(_tr("Hallo", False))
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    await asyncio.sleep(QUIET * 6)                         # Finale bleibt aus
    assert len(session.said) == 1


@pytest.mark.asyncio
async def test_live_barge_in_stops_say_not_repeated_queue_continues():
    """Nutzer fällt in die say: livekit/Gemini brechen ab (interrupted), Live spricht nicht
    nach (#149); die nächste say wartet, bis sein Turn zu ist."""
    session, _agent, room, h = _build(live=True)
    await h.on_say(_pkt({"text": "Lange Aussage. Noch ein Satz.", "seq": 1}))
    await h.on_say(_pkt({"text": "Zweite.", "seq": 2}))
    assert len(session.said) == 1
    session.user("speaking")
    h.on_user_transcript(_tr("Moment", False))
    session.handles[0].finish("Lange", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    assert len(session.said) == 1                          # nichts nachgesprochen, Nutzer dran
    session.user("listening")
    h.on_user_transcript(_tr("Moment, warte mal.", True))
    await asyncio.sleep(QUIET * 3)
    assert len(session.said) == 2 and "Zweite." in session.said[1]
    assert (1, "interrupted") in _status(room)


@pytest.mark.asyncio
async def test_normal_mode_ignores_gemini_turn_signal_vad_rules():
    """Normal-Modus: Deepgram-Finals kommen mitten im Turn, dort zählt nur VAD/user_state
    (#141/#157). Interim ohne VAD hält nichts an."""
    session, _agent, _room, h = _build(live=False)
    h.on_user_transcript(_tr("Hallo", False))
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    assert session.said == ["Info."]
    session2, _a, _r, h2 = _build(live=False)
    session2.user("speaking")
    await h2.on_say(_pkt({"text": "Info.", "seq": 1}))
    await asyncio.sleep(QUIET * 3)
    assert session2.said == []                             # Nutzer spricht: wartet
    session2.user("listening")
    await asyncio.sleep(QUIET * 3)
    assert session2.said == ["Info."]


@pytest.mark.asyncio
async def test_live_say_waits_while_gemini_prepares_reply_thinking():
    """Gemini erzeugt schon die Antwort auf den Nutzer (agent_state thinking): say wartet."""
    session, _agent, _room, h = _build(live=True)
    session.agent_state, session.current_speech = "thinking", object()
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    await asyncio.sleep(QUIET * 3)
    assert session.said == []
    session.agent_state = "listening"
    session.listeners["agent_state_changed"](SimpleNamespace(new_state="listening"))
    await asyncio.sleep(QUIET * 3)
    assert len(session.said) == 1


@pytest.mark.asyncio
async def test_pipeline_thinking_does_not_block():
    """Normal-Modus unverändert: nur speaking hält an (#141/#157)."""
    session, _agent, _room, h = _build(live=False)
    session.agent_state, session.current_speech = "thinking", object()
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    assert session.said == ["Info."]


def test_live_reply_grace_env(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_LIVE_REPLY_GRACE_MS", raising=False)
    assert relay.live_reply_grace_s() == relay.LIVE_REPLY_GRACE_S_DEFAULT == 3.0
    monkeypatch.setenv("VOICEHOOK_LIVE_REPLY_GRACE_MS", "1500")
    assert relay.live_reply_grace_s() == 1.5
    monkeypatch.setenv("VOICEHOOK_LIVE_REPLY_GRACE_MS", "kaputt")
    assert relay.live_reply_grace_s() == 3.0


@pytest.mark.asyncio
async def test_live_default_waits_reply_grace_after_user(monkeypatch):
    """Ohne Test-Override: nach Nutzersprache wartet Live die Antwort-Frist (nicht 600 ms)."""
    monkeypatch.setenv("VOICEHOOK_LIVE_REPLY_GRACE_MS", "200")
    monkeypatch.setenv("VOICEHOOK_SAY_QUIET_MS", "20")
    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_say_queue import FakeSession, _room

    session = FakeSession()
    loop = asyncio.get_running_loop()
    spoke_at: list[float] = []
    orig_say = session.say

    def say_with_time(text, allow_interruptions=True):  # noqa: ANN001, ANN202
        spoke_at.append(loop.time())     # echte Sprechzeit, unabhängig davon, wann der Test wieder dran ist
        return orig_say(text, allow_interruptions)

    session.say = say_with_time
    h = build_relay_handlers(session, RelayAgent(instructions="x"), room=_room(), live=True)
    session.user("speaking")
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    session.user("listening")
    t0 = loop.time()
    # CI unter Last (06.11., zweimal rot): feste Schlafzeiten des Tests verschoben sich über die Frist
    # hinaus. Geprüft wird jetzt der echte Zeitpunkt der Ansage: genau einmal und nie vor der
    # Antwort-Frist (200 ms); die 600-ms-Regel allein (Ruhe 20 ms) hätte nach ~20 ms gesprochen.
    for _ in range(300):
        if spoke_at:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert len(session.said) == 1
    assert spoke_at[0] - t0 >= 0.18                         # Frist eingehalten, kleine Toleranz der Uhr


@pytest.mark.asyncio
async def test_live_final_without_reply_releases_after_300ms_not_grace(monkeypatch):
    """Gemini schließt den Turn (final) und antwortet nicht: say nach LIVE_NO_REPLY_S
    (0,3 s), nicht erst nach der Notfall-Frist (2 s)."""
    monkeypatch.setenv("VOICEHOOK_LIVE_REPLY_GRACE_MS", "2000")
    monkeypatch.setenv("VOICEHOOK_SAY_QUIET_MS", "50")
    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_say_queue import FakeSession, _room

    session = FakeSession()
    h = build_relay_handlers(session, RelayAgent(instructions="x"), room=_room(), live=True)
    h.on_user_transcript(_tr("Hallo", False))
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    h.on_user_transcript(_tr("Hallo Delta.", True))
    await asyncio.sleep(0.15)
    assert session.said == []                              # 300-ms-Fenster: antwortet Gemini?
    await asyncio.sleep(0.3)
    assert len(session.said) == 1                          # nicht erst nach 2 s


# ── Kontext sofort, Sprechen nur wenn nötig (Produktentscheidung 06.10.2026) ─────────────────────────
from unittest.mock import AsyncMock  # noqa: E402


def _ctx_build():  # noqa: ANN202
    session, agent, room, h = _build(live=True)
    agent.update_chat_ctx = AsyncMock()
    return session, agent, room, h


def _reply(session, text: str) -> None:  # noqa: ANN001
    session.listeners["conversation_item_added"](
        SimpleNamespace(item=SimpleNamespace(role="assistant", text_content=text)))


def _ctx_texts(agent) -> list[str]:  # noqa: ANN001
    out = []
    for c in agent.update_chat_ctx.await_args_list:
        out.append(c.args[0].items[-1].text_content)
    return out


@pytest.mark.asyncio
async def test_live_say_while_user_speaks_goes_in_as_context_immediately():
    session, agent, _room, h = _ctx_build()
    session.user("speaking")
    await h.on_say(_pkt({"text": "Der Deploy ist fertig.", "seq": 1}))
    texts = _ctx_texts(agent)
    assert len(texts) == 1 and "Der Deploy ist fertig." in texts[0]
    assert "-Info, bitte in deiner Antwort aufgreifen, falls passend]" in texts[0]
    assert session.said == []                              # nicht gesprochen, Nutzer dran


@pytest.mark.asyncio
async def test_live_idle_say_is_spoken_without_context_turn():
    session, agent, _room, h = _ctx_build()
    await h.on_say(_pkt({"text": "Der Deploy ist fertig.", "seq": 1}))
    assert agent.update_chat_ctx.await_count == 0
    assert len(session.said) == 1


@pytest.mark.asyncio
async def test_live_context_covered_by_delta_reply_is_not_spoken():
    session, agent, room, h = _ctx_build()
    session.user("speaking")
    await h.on_say(_pkt({"text": "Der Deploy ist fertig, alle Tests sind grün.", "seq": 1}))
    session.user("listening")
    session.agent_state, session.current_speech = "speaking", object()
    await asyncio.sleep(QUIET * 3)
    _reply(session, "Paris. Und Claude sagt, der Deploy ist fertig und alle Tests sind grün.")
    session.agent_state = "listening"
    session.listeners["agent_state_changed"](SimpleNamespace(new_state="listening"))
    await asyncio.sleep(QUIET * 3)
    assert session.said == []                              # Delta hat es schon gesagt
    assert (1, "covered") in _status(room)


@pytest.mark.asyncio
async def test_live_context_not_covered_is_spoken_after_reply():
    session, agent, room, h = _ctx_build()
    session.user("speaking")
    await h.on_say(_pkt({"text": "Der Deploy ist fertig, alle Tests sind grün.", "seq": 1}))
    session.user("listening")
    session.agent_state, session.current_speech = "speaking", object()
    await asyncio.sleep(QUIET * 3)
    assert session.said == []                              # Delta antwortet: warten
    _reply(session, "Die Hauptstadt von Frankreich ist Paris.")
    session.agent_state = "listening"
    session.listeners["agent_state_changed"](SimpleNamespace(new_state="listening"))
    await asyncio.sleep(QUIET * 3)
    assert len(session.said) == 1 and "Deploy" in session.said[0]
    assert (1, "covered") not in _status(room)


def test_say_covered_heuristic():
    say = "Der Deploy ist fertig, alle Tests sind grün."
    assert relay.say_covered(say, ["Claude meldet: Deploy fertig, Tests grün."])
    assert not relay.say_covered(say, ["Moment, Claude schaut."])
    assert not relay.say_covered(say, [])
    assert not relay.say_covered("ja", ["ja"])             # keine Kernbegriffe: sprechen
    assert not relay.say_covered(say, ["Deploy fertig, Tests grün."], threshold=1.5)  # aus


@pytest.mark.asyncio
async def test_live_open_turn_without_turn_complete_released_by_emergency_limit(monkeypatch):
    """E2E 06.10. (Stand b76c1e3): Gemini antwortete nicht und schickte 46 s kein
    turn_complete, die say hing so lange. Jetzt: spätestens Notfall-Frist nach dem letzten
    Wort (VAD), auch wenn das Interim die Frist-Uhr erst danach öffnet."""
    monkeypatch.setenv("VOICEHOOK_LIVE_REPLY_GRACE_MS", "300")
    monkeypatch.setenv("VOICEHOOK_SAY_QUIET_MS", "50")
    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_say_queue import FakeSession, _room

    session = FakeSession()
    agent = RelayAgent(instructions="x")
    agent.update_chat_ctx = AsyncMock()
    h = build_relay_handlers(session, agent, room=_room(), live=True)
    session.user("speaking")
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    session.user("listening")
    await asyncio.sleep(0.15)
    h.on_user_transcript(_tr("Okay.", False))              # Interim kommt spät, kein Finale
    await asyncio.sleep(0.1)
    assert session.said == []
    await asyncio.sleep(0.3)
    assert len(session.said) == 1                          # ~0,3 s nach VAD-Ende, nicht 20 s


# ── Barge-in per lokaler VAD (Produktentscheidung 07.10.2026: "Ich bekomme öfter reingesprochen") ──
# livekit 1.8.3 ignoriert die lokale VAD als Unterbrecher, sobald das Realtime-Modell
# selbst Turns erkennt (agent_activity._interrupt_by_audio_activity: _rt_turn_detection).
# Laufende Ausgabe (Operator-say wie Deltas eigene Antwort) stoppte erst mit Geminis
# Server-VAD. Jetzt: spricht der Nutzer BARGE_IN lang (lokale VAD), wird sie abgebrochen.


def _barge_build(monkeypatch, live: bool = True):  # noqa: ANN202
    monkeypatch.setenv("VOICEHOOK_LIVE_BARGE_IN_MS", "50")
    monkeypatch.setenv("VOICEHOOK_LIVE_BARGE_CONFIRM_MS", "100")  # ohne Transkript
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0")  # VAD-Bestätigung allein prüfen (Mindestdauer: test_barge_background)
    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_say_queue import FakeSession, _room

    session, room = FakeSession(), _room()
    agent = RelayAgent(instructions="x")
    agent.update_chat_ctx = AsyncMock()
    h = build_relay_handlers(session, agent, room=room, live=live, say_quiet=QUIET, hold_s=30)
    return session, room, h


@pytest.mark.asyncio
async def test_live_user_speech_cuts_running_operator_say(monkeypatch):
    session, room, h = _barge_build(monkeypatch)
    await h.on_say(_pkt({"text": "Der Deploy ist fertig, alle Tests sind grün.", "seq": 1}))
    await asyncio.sleep(QUIET * 3)
    assert len(session.handles) == 1
    hd = session.handles[0]
    session.agent_state, session.current_speech = "speaking", hd
    session.user("speaking")
    await asyncio.sleep(0.15)
    assert hd.interrupted is True
    assert (1, "interrupted") in _status(room)
    session.user("listening")
    await asyncio.sleep(QUIET * 3)
    assert len(session.handles) == 1                       # Live: kein Nachsprechen
    assert (1, "requeued") not in _status(room)


@pytest.mark.asyncio
async def test_live_user_speech_cuts_delta_own_reply(monkeypatch):
    from agent.tests.test_say_queue import FakeHandle

    session, _room, _h = _barge_build(monkeypatch)
    delta = FakeHandle("Die Hauptstadt von Frankreich ist Paris, und ...")
    delta.allow_interruptions = True
    session.agent_state, session.current_speech = "speaking", delta
    session.user("speaking")
    await asyncio.sleep(0.15)
    assert delta.interrupted is True


@pytest.mark.asyncio
async def test_live_short_noise_does_not_cut(monkeypatch):
    from agent.tests.test_say_queue import FakeHandle

    session, _room, _h = _barge_build(monkeypatch)
    delta = FakeHandle("Antwort")
    session.agent_state, session.current_speech = "speaking", delta
    session.user("speaking")
    session.user("listening")                              # kürzer als BARGE_IN
    await asyncio.sleep(0.15)
    assert delta.interrupted is False


@pytest.mark.asyncio
async def test_live_barge_in_respects_no_interruptions(monkeypatch):
    from agent.tests.test_say_queue import FakeHandle

    session, _room, _h = _barge_build(monkeypatch)
    notice = FakeHandle("Das Live-Budget ist aufgebraucht.")
    notice.allow_interruptions = False                      # Systemansage
    session.agent_state, session.current_speech = "speaking", notice
    session.user("speaking")
    await asyncio.sleep(0.15)
    assert notice.interrupted is False


@pytest.mark.asyncio
async def test_pipeline_barge_in_left_to_livekit(monkeypatch):
    from agent.tests.test_say_queue import FakeHandle

    session, _room, _h = _barge_build(monkeypatch, live=False)
    delta = FakeHandle("Antwort")
    session.agent_state, session.current_speech = "speaking", delta
    session.user("speaking")
    await asyncio.sleep(0.15)
    assert delta.interrupted is False                      # livekit-VAD macht das selbst


def test_live_barge_in_s_env(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_LIVE_BARGE_IN_MS", raising=False)
    assert relay.live_barge_in_s() == relay.LIVE_BARGE_IN_S_DEFAULT
    monkeypatch.setenv("VOICEHOOK_LIVE_BARGE_IN_MS", "120")
    assert relay.live_barge_in_s() == 0.12
    monkeypatch.setenv("VOICEHOOK_LIVE_BARGE_IN_MS", "x")
    assert relay.live_barge_in_s() == relay.LIVE_BARGE_IN_S_DEFAULT
