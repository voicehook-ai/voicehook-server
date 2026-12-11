"""Live: Fehl-Barge-in durch Echo/Lärm direkt nach Sprechbeginn (Produktentscheidung 12.10.2026,
Raum onyx-ivory-ivory-NQQX, Auto, Handy-Lautsprecher).

Log (nur Metadaten): seq=3 len=443, agent-state speaking 17:14:00.386, user-state speaking
0,056 s später, [live-barge-in] 0,6 s nach diesem Sprechbeginn (VAD-Pfad ohne Transkript,
live_barge_confirm_s), say_status interrupted spoken_chars=17 reason=no_user_speech.
Die Relay hat selbst abgebrochen, obwohl kein Wort erkannt war, und der Grund widersprach dem.

Fix: (a) beginnt die Nutzersprache innerhalb live_echo_guard_s() nach dem eigenen
Sprechbeginn, reicht die lokale VAD allein nie, nur ein Transkript, das nicht die say selbst
wiedergibt; (b) Live meldet reason=barge_in, wenn Nutzersprache die say abgebrochen hat.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent import relay
from agent.tests.test_say_queue import QUIET, FakeSession, _pkt, _room

SAY = "Der Deploy ist fertig, alle Tests sind grün und der Pull Request wartet."


def _tr(text: str, final: bool = False) -> SimpleNamespace:
    return SimpleNamespace(transcript=text, is_final=final, item_id="GI_1")


def _full_status(room) -> list[dict]:  # noqa: ANN001
    out = []
    for c in room.local_participant.publish_data.await_args_list:
        if c.kwargs.get("topic") == relay.TOPIC_SAY_STATUS:
            out.append(json.loads(c.kwargs["payload"].decode()))
    return out


async def _speaking_say(monkeypatch, guard_ms: str | None = None, live: bool = True):  # noqa: ANN202
    monkeypatch.setenv("VOICEHOOK_LIVE_BARGE_IN_MS", "50")
    monkeypatch.setenv("VOICEHOOK_LIVE_BARGE_CONFIRM_MS", "100")
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0")  # VAD-Bestätigung allein prüfen (Mindestdauer: test_barge_background)
    if guard_ms is None:
        monkeypatch.delenv("VOICEHOOK_LIVE_ECHO_GUARD_MS", raising=False)
    else:
        monkeypatch.setenv("VOICEHOOK_LIVE_ECHO_GUARD_MS", guard_ms)
    from agent.relay import RelayAgent, build_relay_handlers

    session, room = FakeSession(), _room()
    agent = RelayAgent(instructions="x")
    agent.update_chat_ctx = AsyncMock()
    h = build_relay_handlers(session, agent, room=room, live=live, say_quiet=QUIET, hold_s=30)
    await h.on_say(_pkt({"text": SAY, "seq": 3}))
    await asyncio.sleep(QUIET * 3)
    hd = session.handles[0]
    hd.cut_at = "Der Deploy ist f"
    session.agent_state, session.current_speech = "speaking", hd
    session.listeners["agent_state_changed"](
        SimpleNamespace(old_state="listening", new_state="speaking"))  # Audiobeginn
    return session, room, h, hd


@pytest.mark.asyncio
async def test_live_vad_60ms_after_own_speech_start_does_not_cut(monkeypatch):
    """Repro onyx-ivory-ivory-NQQX: VAD meldet 60 ms nach Sprechbeginn Sprache, durchgehend
    länger als live_barge_confirm_s, aber kein Transkript: Echo/Lärm, kein Abbruch."""
    session, room, _h, hd = await _speaking_say(monkeypatch)
    await asyncio.sleep(0.06)
    session.user("speaking")
    await asyncio.sleep(0.4)                       # 4x confirm (100 ms), ohne Transkript
    assert hd.interrupted is False
    session.user("listening")
    await asyncio.sleep(0.05)
    assert hd.interrupted is False
    assert all(s["state"] != "interrupted" for s in _full_status(room))


@pytest.mark.asyncio
async def test_live_echo_transcript_in_guard_does_not_cut(monkeypatch):
    """Gemini transkribiert die eigene Stimme (Wörter der say): zählt nicht als Nutzer."""
    session, _room_, h, hd = await _speaking_say(monkeypatch)
    await asyncio.sleep(0.06)
    session.user("speaking")
    h.on_user_transcript(_tr("der deploy ist fertig"))
    await asyncio.sleep(0.3)
    assert hd.interrupted is False


@pytest.mark.asyncio
async def test_live_real_words_in_guard_cut_with_reason_barge_in(monkeypatch):
    """Echte Nutzerwörter (kein Echo) brechen auch im Schutzfenster ab: reason=barge_in."""
    session, room, h, hd = await _speaking_say(monkeypatch)
    await asyncio.sleep(0.06)
    session.user("speaking")
    h.on_user_transcript(_tr("Moment warte mal"))
    await asyncio.sleep(0.15)
    assert hd.interrupted is True
    await asyncio.sleep(QUIET)
    cut = [s for s in _full_status(room) if s["state"] == "interrupted"]
    assert len(cut) == 1 and cut[0]["reason"] == "barge_in"


@pytest.mark.asyncio
async def test_live_long_user_speech_after_guard_cuts_with_reason_barge_in(monkeypatch):
    """Echte längere Nutzersprache nach dem Schutzfenster: VAD allein reicht (wie bisher,
    live_barge_confirm_s) und der Grund ist barge_in, nicht no_user_speech."""
    session, room, _h, hd = await _speaking_say(monkeypatch, guard_ms="150")
    await asyncio.sleep(0.2)                       # eigene Sprache läuft > Schutzfenster
    session.user("speaking")
    await asyncio.sleep(0.05)
    assert hd.interrupted is False                 # Mindestdauer Nutzersprache noch nicht
    await asyncio.sleep(0.15)
    assert hd.interrupted is True
    await asyncio.sleep(QUIET)
    cut = [s for s in _full_status(room) if s["state"] == "interrupted"]
    assert len(cut) == 1 and cut[0]["reason"] == "barge_in"
    assert len(session.handles) == 1               # Live: kein Nachsprechen


@pytest.mark.asyncio
async def test_live_cut_without_user_speech_keeps_no_user_speech(monkeypatch):
    """Abbruch von außen (Gemini/livekit) ohne Nutzersprache: no_user_speech bleibt."""
    _session, room, _h, hd = await _speaking_say(monkeypatch)
    hd.finish("Der Deploy", interrupted=True)
    await asyncio.sleep(QUIET)
    cut = [s for s in _full_status(room) if s["state"] == "interrupted"]
    assert len(cut) == 1 and cut[0]["reason"] == relay.NO_USER_SPEECH


@pytest.mark.asyncio
async def test_normal_mode_reasons_unchanged(monkeypatch):
    """Normalmodus: bestätigter Abbruch = interrupted reason barge_in, Endzustand ohne Nachsprechen
    (Live-Bug Produktentscheidung 19.10. abends "Unterbrechung geht nicht"), sonst no_user_speech."""
    session, room, h, hd = await _speaking_say(monkeypatch, live=False)
    session.user("speaking")
    await asyncio.sleep(0.2)
    assert hd.interrupted is False                 # Normal: livekit-VAD bricht selbst ab
    h.on_user_transcript(_tr("Moment warte mal", True))
    hd.finish("Der Deploy", interrupted=True)
    await asyncio.sleep(QUIET)
    st = _full_status(room)
    cut = [s for s in st if s["state"] == "interrupted"]
    assert len(cut) == 1 and cut[0]["reason"] == "barge_in"
    assert not any(s["state"] == "requeued" for s in st)


def test_live_echo_guard_env(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_LIVE_ECHO_GUARD_MS", raising=False)
    assert relay.live_echo_guard_s() == relay.LIVE_ECHO_GUARD_S_DEFAULT
    monkeypatch.setenv("VOICEHOOK_LIVE_ECHO_GUARD_MS", "250")
    assert relay.live_echo_guard_s() == 0.25
    monkeypatch.setenv("VOICEHOOK_LIVE_ECHO_GUARD_MS", "x")
    assert relay.live_echo_guard_s() == relay.LIVE_ECHO_GUARD_S_DEFAULT
