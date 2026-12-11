"""Live-say ohne Audio darf die Queue nie anhalten (Integration r11, S2 in
tests/e2e/live_user_priority.py, auch auf #162 reproduziert): Gemini nahm ein generate_reply
an, erzeugte aber kein Audio; der Status blieb bis zu 57 s offen, die ganze Say-Queue stand.

Fix (relay.py): Audio-Start-Frist (VOICEHOOK_LIVE_SAY_START_S, Default 4 s) -> no_audio,
EIN Wiederholversuch ("Sprich jetzt wörtlich"), dann dropped mit Hinweis; Notbremse ab
Audiobeginn (seit 08.10.2026 längenabhängig, test_long_say.py). Gleiches im Normal-Modus
(Frist 10 s).
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent import relay
from agent.relay import TOPIC_SAY_STATUS, say_max_s, say_start_s
from agent.tests.test_say_queue import QUIET, _build, _pkt, _status

START = 0.3
STEP = START + 0.08  # eine Frist plus etwas Luft, kürzer als zwei


def _payloads(room) -> list[dict]:  # noqa: ANN001
    return [json.loads(c.kwargs["payload"].decode())
            for c in room.local_participant.publish_data.await_args_list
            if c.kwargs.get("topic") == TOPIC_SAY_STATUS]


def _audio(session, h) -> None:  # noqa: ANN001
    """Wie livekit: erster Audio-Frame der say -> agent_state speaking, current_speech = say."""
    session.agent_state, session.current_speech = "speaking", h
    session.listeners["agent_state_changed"](SimpleNamespace(new_state="speaking"))


@pytest.fixture
def fast_start(monkeypatch):  # noqa: ANN201
    monkeypatch.setenv("VOICEHOOK_LIVE_SAY_START_S", str(START))
    monkeypatch.setattr(relay, "NORMAL_SAY_START_S", START)


def test_defaults(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_LIVE_SAY_START_S", raising=False)
    assert say_start_s(True) == 4.0
    assert say_start_s(False) == relay.NORMAL_SAY_START_S == 10.0
    monkeypatch.setenv("VOICEHOOK_LIVE_SAY_START_S", "2.5")
    assert say_start_s(True) == 2.5
    monkeypatch.setenv("VOICEHOOK_LIVE_SAY_START_S", "quatsch")
    assert say_start_s(True) == 4.0
    assert say_max_s("x" * 10) == pytest.approx(8.0)       # Mindestwert
    assert say_max_s("x" * 140) == pytest.approx(20.0)     # 5 + 1,5 x 10 s
    assert say_max_s("x" * 1000) > 100.0                   # keine feste Obergrenze mehr


@pytest.mark.asyncio
async def test_live_no_audio_retry_then_dropped_queue_continues(fast_start):
    session, _agent, room, h = _build(live=True)
    await h.on_say(_pkt({"text": "Der Pull Request ist offen.", "seq": 1}))
    await h.on_say(_pkt({"text": "Zweite Aussage.", "seq": 2}))
    assert len(session.said) == 1
    await asyncio.sleep(STEP)                 # kein Audio: Wiederholversuch
    assert session.handles[0].interrupted is True
    assert len(session.said) == 2
    assert "Sprich jetzt wörtlich" in session.said[1]
    assert "Der Pull Request ist offen." in session.said[1]
    await asyncio.sleep(STEP)                 # wieder nichts: dropped, weiter
    assert session.handles[1].interrupted is True
    assert len(session.said) >= 3 and "Zweite Aussage." in session.said[2]
    assert [s for s in _status(room) if s[1] != "speaking"][:4] == [(1, "queued"), (2, "queued"), (1, "no_audio"), (1, "no_audio")]
    assert (1, "speaking") in _status(room)
    assert (1, "dropped") in _status(room)
    dropped = next(p for p in _payloads(room) if p["state"] == "dropped")
    assert dropped["reason"] == "no_audio"
    assert dropped["text"] == "Der Pull Request ist offen."
    assert dropped["hint"]
    assert (1, "spoken") not in _status(room)


@pytest.mark.asyncio
async def test_live_retry_succeeds_no_dropped(fast_start):
    session, _agent, room, h = _build(live=True)
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    await asyncio.sleep(STEP)
    assert len(session.said) == 2
    _audio(session, session.handles[1])                    # zweiter Versuch spricht
    await asyncio.sleep(STEP)                 # Frist vorbei: kein Abbruch
    assert session.handles[1].done() is False
    session.handles[1].finish("Info.")
    await asyncio.sleep(0)
    assert _status(room) == [(1, "queued"), (1, "speaking"), (1, "no_audio"), (1, "speaking"), (1, "spoken")]


@pytest.mark.asyncio
async def test_live_audio_started_never_no_audio(fast_start):
    session, _agent, room, h = _build(live=True)
    await h.on_say(_pkt({"text": "Eine längere Aussage mit Inhalt.", "seq": 1}))
    await asyncio.sleep(QUIET)
    _audio(session, session.handles[0])
    await asyncio.sleep(START * 1.5)
    assert len(session.said) == 1 and session.handles[0].done() is False
    session.handles[0].finish()
    await asyncio.sleep(0)
    assert _status(room) == [(1, "queued"), (1, "speaking"), (1, "spoken")]


@pytest.mark.asyncio
async def test_brake_releases_queue_when_status_never_comes(fast_start, monkeypatch):
    monkeypatch.setattr(relay, "say_max_s", lambda text: 0.2)
    session, _agent, room, h = _build(live=True)
    await h.on_say(_pkt({"text": "Hängt nach Audiobeginn.", "seq": 1}))
    await h.on_say(_pkt({"text": "Nächste.", "seq": 2}))
    _audio(session, session.handles[0])
    await asyncio.sleep(0.1)
    assert len(session.said) == 1                          # läuft noch
    session.agent_state, session.current_speech = "listening", None
    await asyncio.sleep(0.15)                              # livekit meldet nie "fertig"
    assert session.handles[0].interrupted is True
    assert len(session.said) >= 2 and "Nächste." in session.said[1]
    brake = next(p for p in _payloads(room) if p["seq"] == 1 and p["state"] == "interrupted")
    assert brake["reason"] == "max_duration"


@pytest.mark.asyncio
async def test_waits_while_delta_speaks_other_speech(fast_start):
    """livekit spielt noch Deltas eigene Antwort, unsere say steht dahinter: kein no_audio."""
    session, _agent, room, h = _build(live=True)
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    session.agent_state, session.current_speech = "speaking", object()
    await asyncio.sleep(START * 2 + QUIET)
    assert len(session.said) == 1 and session.handles[0].done() is False
    assert (1, "no_audio") not in _status(room)


@pytest.mark.asyncio
async def test_normal_mode_same_guard(fast_start, monkeypatch):
    """Normal-Modus: hängt die TTS (Prefetch-/Operator-Stimme ohne Frames), gleiche Regel."""
    session, _agent, room, h = _build(live=False)
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    await h.on_say(_pkt({"text": "Zweite.", "seq": 2}))
    await asyncio.sleep(STEP)
    assert session.said[:2] == ["Info.", "Info."]          # Wiederholversuch, gleicher Text
    await asyncio.sleep(STEP)
    assert session.said[2] == "Zweite."
    assert (1, "dropped") in _status(room)
    monkeypatch.setattr(relay, "say_max_s", lambda text: 0.1)
    _audio(session, session.handles[2])                    # Notbremse ab Audiobeginn
    await asyncio.sleep(0.2)
    assert session.handles[2].interrupted is True
    assert (2, "interrupted") in _status(room)


# ── Live: Nutzer-Turn, den Gemini nie schließt (E2E r11 S4: say 57 s in queued) ──────
def _tr(text: str, final: bool) -> SimpleNamespace:
    return SimpleNamespace(transcript=text, is_final=final, item_id="GI_1")


def _live(monkeypatch):  # noqa: ANN001, ANN202
    """Live-Handler mit echter Stille-/Antwortfenster-Logik (Env statt say_quiet)."""
    from unittest.mock import AsyncMock

    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_say_queue import FakeSession, _room

    monkeypatch.setenv("VOICEHOOK_SAY_QUIET_MS", "100")
    monkeypatch.setenv("VOICEHOOK_LIVE_REPLY_GRACE_MS", "300")
    session, room = FakeSession(), _room()
    agent = RelayAgent(instructions="x")
    agent.update_chat_ctx = AsyncMock()
    return session, room, build_relay_handlers(session, agent, room=room, live=True)


@pytest.mark.asyncio
async def test_live_delta_silent_gemini_never_closes_turn_say_goes_after_window(monkeypatch):
    """Nutzer: "Okay. Ich überleg kurz." Delta schweigt (Persona), Gemini schickt kein
    finales Transkript, livekits user_state-Attribut bleibt "speaking" (ohne Bestätigung der
    VAD). Die say geht nach Stille + Antwortfenster raus (hier 0,3 s), nicht nach 57 s."""
    session, room, h = _live(monkeypatch)
    session.user("speaking")
    h.on_user_transcript(_tr("Okay.", False))               # Gemini-Turn offen, nie final
    await h.on_say(_pkt({"text": "Der Pull Request ist offen.", "seq": 4}))
    # VAD: Sprachende; das Attribut hängt (Gemini-getriebener user_state)
    session.listeners["user_state_changed"](SimpleNamespace(new_state="listening"))
    assert session.user_state == "speaking"
    await asyncio.sleep(0.15)
    assert session.said == []                              # Stille + Antwortfenster läuft
    await asyncio.sleep(0.4)
    assert len(session.said) == 1 and "Der Pull Request ist offen." in session.said[0]


@pytest.mark.asyncio
async def test_live_speaking_without_end_is_capped(monkeypatch):
    """Kein "listening" kommt je (user_state von Gemini, Delta schweigt): höchstens
    LIVE_TURN_OPEN_MAX_S, dann gilt der Nutzer-Turn als beendet."""
    monkeypatch.setattr(relay, "LIVE_TURN_OPEN_MAX_S", 0.3)
    session, room, h = _live(monkeypatch)
    session.user("speaking")
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    await asyncio.sleep(0.2)
    assert session.said == []                              # spricht noch (< Obergrenze)
    await asyncio.sleep(0.6)                               # Obergrenze + Antwortfenster
    assert len(session.said) == 1


@pytest.mark.asyncio
async def test_normal_mode_still_trusts_user_state_attribute():
    session, _agent, _room_, h = _build(live=False)
    session.user("speaking")
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    session.listeners["user_state_changed"](SimpleNamespace(new_state="listening"))
    await asyncio.sleep(QUIET * 3)
    assert session.said == []                              # Attribut speaking: wartet


# ── Live: stumme Delta-Antwort (agent_state speaking ohne hörbare Frames) ─────────────
class FakeOut:
    """Lokaler Audio-Ausgang (session.output.audio): capture_frame wie livekit."""

    def __init__(self) -> None:
        self.frames = 0

    async def capture_frame(self, frame) -> None:  # noqa: ANN001
        self.frames += 1


def _frame(loud: bool, dur: float = 0.1) -> SimpleNamespace:
    import numpy as np

    data = (np.full(160, 3000 if loud else 0, dtype=np.int16)).tobytes()
    return SimpleNamespace(data=data, duration=dur)


def _delta_speaks(session):  # noqa: ANN001, ANN202
    from agent.tests.test_say_queue import FakeHandle

    dh = FakeHandle("Delta")
    session.agent_state, session.current_speech = "speaking", dh
    session.listeners["agent_state_changed"](SimpleNamespace(new_state="speaking"))
    return dh


# Wanduhr-Marge (CI-Rotlauf 44051493337 auf #988): Deltas Stille zählt ab _delta_speaks, also VOR on_say und
# capture_frame. Mit 0,3 s Grenze und Prüfung nach 0,15 s reichte ein Runner-Hänger > 150 ms für ein falsches Rot.
# Jetzt liegt jede Prüfung mindestens 0,5 s von ihrer Grenze entfernt.
SILENT_S = 1.0


@pytest.mark.asyncio
async def test_live_silent_delta_reply_released(monkeypatch):
    monkeypatch.setattr(relay, "DELTA_SILENT_S", SILENT_S)
    session, _agent, room, h = _build(live=True)
    session.output = SimpleNamespace(audio=FakeOut())
    dh = _delta_speaks(session)                            # Gemini-Generation, kein Audio
    await h.on_say(_pkt({"text": "Der Pull Request ist offen.", "seq": 4}))
    await session.output.audio.capture_frame(_frame(loud=False))  # nur Stille-Frames
    await asyncio.sleep(0.15)                              # weit unter der Grenze (Marge 0,85 s)
    assert session.said == [] and dh.interrupted is False
    await asyncio.sleep(SILENT_S)                          # sicher über der Grenze
    assert dh.interrupted is True                          # stumm: abgebrochen
    assert len(session.said) == 1 and "Der Pull Request ist offen." in session.said[0]
    assert session.output.audio.frames == 1                # Tap reicht Frames weiter


@pytest.mark.asyncio
async def test_live_audible_long_delta_reply_never_cut(monkeypatch):
    monkeypatch.setattr(relay, "DELTA_SILENT_S", SILENT_S)   # Lücke zwischen Frames 0,1 s, Marge 0,9 s
    session, _agent, _room_, h = _build(live=True)
    session.output = SimpleNamespace(audio=FakeOut())
    dh = _delta_speaks(session)
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    for _ in range(24):                                    # 2,4 s hörbare Antwort, klar über SILENT_S
        await session.output.audio.capture_frame(_frame(loud=True))
        await asyncio.sleep(0.1)
    assert dh.interrupted is False and session.said == []
    dh.finish()                                            # Delta fertig
    session.agent_state, session.current_speech = "listening", None
    session.listeners["agent_state_changed"](SimpleNamespace(new_state="listening"))
    await asyncio.sleep(QUIET * 3)
    assert dh.interrupted is False
    assert len(session.said) == 1


@pytest.mark.asyncio
async def test_live_buffered_audio_counts_as_audible(monkeypatch):
    """Frames schneller als Echtzeit (Puffer 1 s): bis der Puffer abgespielt ist, hörbar."""
    monkeypatch.setattr(relay, "DELTA_SILENT_S", 0.6)
    session, _agent, _room_, h = _build(live=True)
    session.output = SimpleNamespace(audio=FakeOut())
    dh = _delta_speaks(session)
    await h.on_say(_pkt({"text": "Info.", "seq": 1}))
    await session.output.audio.capture_frame(_frame(loud=True, dur=1.0))
    await asyncio.sleep(1.0)
    assert dh.interrupted is False                         # Puffer spielt noch (+ 0,6 s), Marge 0,6 s
    await asyncio.sleep(1.1)
    assert dh.interrupted is True and len(session.said) == 1
