"""Lange says und Fehl-Barge-in (Produktentscheidung 08.10.2026, Raum spark-lumen-clear-4BYC, Normal-Modus).

Befund im Log: 7 von 25 says (300 bis 600 Zeichen) endeten exakt 30 s nach Audiobeginn mit
`interrupted reason=max_duration spoken_chars=0` (feste Notbremse, Zeichenzählung vor dem
Ende der Wiedergabe immer 0). 4 says landeten als `dropped reason=stale`, nachdem sie zweimal
kurz nach Beginn abgebrochen wurden, ohne dass er sprach.

Fix (relay.py): Notbremse skaliert mit der Länge und kappt nie, solange hörbares Audio
läuft; spoken_chars kommt aus dem synchronisierten Transkript nach dem Abbruch; ein Abbruch
zählt für die Requeue-Grenze nur mit bestätigter Nutzersprache (Transkript >= 2 Wörter,
kein Echo der say); Live-Barge-in ohne Transkript erst nach 600 ms durchgehender Sprache.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent import relay
from agent.relay import TOPIC_SAY_STATUS, barge_words, is_echo, say_max_s, say_speech_s
from agent.tests.test_say_no_audio import FakeOut, _audio, _frame
from agent.tests.test_say_queue import LONG, QUIET, _build, _pkt, _status

LONG_600 = ("Die Anreicherung läuft in Stufen, erst die Webseite, dann die Kontaktperson, "
            "dann die Mailadresse. ") * 6


def _payloads(room) -> list[dict]:  # noqa: ANN001
    return [json.loads(c.kwargs["payload"].decode())
            for c in room.local_participant.publish_data.await_args_list
            if c.kwargs.get("topic") == TOPIC_SAY_STATUS]


def _tr(text: str, final: bool = True, speaker: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(transcript=text, is_final=final, speaker_id=speaker)


# ── 1. Notbremse skaliert mit der Länge ───────────────────────────────────────────────
def test_max_duration_scales_with_length():
    assert len(LONG_600) >= 590
    est = say_speech_s(LONG_600)                         # ~43 s bei ~14 Zeichen/s
    assert est > 35.0
    assert say_max_s(LONG_600) > 30.0                    # alte feste Grenze kappte hier
    assert say_max_s(LONG_600) >= 1.5 * est              # Sicherheitsfaktor + Puffer
    assert say_max_s("x" * 1200) > say_max_s(LONG_600)   # monoton, ohne Deckel


@pytest.mark.asyncio
async def test_audible_long_say_not_cut_at_max(monkeypatch):
    """Audio läuft über say_max_s hinaus: die Bremse verlängert, statt mitten im Satz zu kappen."""
    monkeypatch.setattr(relay, "say_max_s", lambda text: 0.2)
    monkeypatch.setattr(relay, "SAY_STALL_S", 0.15)
    monkeypatch.setattr(relay, "SAY_MAX_CEIL_FACTOR", 10.0)  # absolute Grenze hier 2 s
    session, _agent, room, h = _build(live=False)
    session.output = SimpleNamespace(audio=FakeOut())
    await h.on_say(_pkt({"text": LONG_600, "seq": 1}))
    hd = session.handles[0]
    _audio(session, hd)
    for _ in range(8):                                   # 0,8 s hörbar, Bremse stand bei 0,2 s
        await session.output.audio.capture_frame(_frame(loud=True, dur=0.1))
        await asyncio.sleep(0.1)
    assert hd.interrupted is False
    assert (1, "interrupted") not in _status(room)
    hd.finish()
    await asyncio.sleep(0)
    assert _status(room) == [(1, "queued"), (1, "speaking"), (1, "spoken")]


@pytest.mark.asyncio
async def test_paused_by_livekit_not_braked(monkeypatch):
    """livekit pausiert die Ausgabe (Nutzer spricht, false interruption): kein Hänger."""
    monkeypatch.setattr(relay, "say_max_s", lambda text: 0.15)
    monkeypatch.setattr(relay, "SAY_STALL_S", 0.1)
    session, _agent, _room_, h = _build(live=False)
    session.output = SimpleNamespace(audio=FakeOut())
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    hd = session.handles[0]
    _audio(session, hd)
    await session.output.audio.capture_frame(_frame(loud=True, dur=0.05))
    session.agent_state = "listening"                   # pausiert, current_speech bleibt hd
    await asyncio.sleep(0.4)
    assert hd.interrupted is False


# ── 2. Echter Hänger ohne Audio wird weiter erkannt ───────────────────────────────────
@pytest.mark.asyncio
async def test_real_hang_without_audio_is_braked(monkeypatch):
    monkeypatch.setattr(relay, "say_max_s", lambda text: 0.15)
    monkeypatch.setattr(relay, "SAY_STALL_S", 0.1)
    session, _agent, room, h = _build(live=False)
    session.output = SimpleNamespace(audio=FakeOut())
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    await h.on_say(_pkt({"text": "Nächste.", "seq": 2}))
    hd = session.handles[0]
    _audio(session, hd)                                  # "speaking", aber keine Frames
    await asyncio.sleep(0.3)
    assert hd.interrupted is True
    assert "Nächste." in session.said[1]                 # Queue läuft weiter
    brake = next(p for p in _payloads(room) if p["seq"] == 1 and p["state"] == "interrupted")
    assert brake["reason"] == "max_duration"


# ── 3. spoken_chars aus dem synchronisierten Transkript ───────────────────────────────
@pytest.mark.asyncio
async def test_brake_reports_spoken_chars_after_playout(monkeypatch):
    """livekit füllt chat_items erst am Ende der Wiedergabe: vorher gelesen = 0 Zeichen."""
    monkeypatch.setattr(relay, "say_max_s", lambda text: 0.15)
    session, _agent, room, h = _build(live=False)        # ohne Tap: Bremse wie bisher
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    hd = session.handles[0]
    hd.cut_at = "Der Fix ist gebaut und getestet."
    _audio(session, hd)
    await asyncio.sleep(0.25)
    assert hd.interrupted is True
    brake = [p for p in _payloads(room) if p["seq"] == 1 and p["state"] == "interrupted"]
    assert len(brake) == 1
    assert brake[0]["reason"] == "max_duration"
    assert brake[0]["spoken_chars"] == len("Der Fix ist gebaut und getestet.")


# ── 4. Fehl-Barge-in: Abbruch ohne Nutzersprache zählt nicht ──────────────────────────
@pytest.mark.asyncio
async def test_interrupt_without_transcript_requeues_without_counting():
    session, _agent, room, h = _build(live=False)
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    session.handles[0].finish("Der Fix", interrupted=True)        # kein Transkript
    await asyncio.sleep(QUIET * 3)
    session.handles[1].finish("", interrupted=True)               # wieder nur Geräusch
    await asyncio.sleep(QUIET * 3)
    assert len(session.said) == 3                                  # Rest läuft weiter
    assert (1, "dropped") not in _status(room)
    cut = [p for p in _payloads(room) if p["state"] == "interrupted"]
    assert all(p.get("reason") == "no_user_speech" for p in cut)
    session.handles[2].finish()
    await asyncio.sleep(0)
    assert _status(room)[-1] == (1, "spoken")


@pytest.mark.asyncio
async def test_echo_of_own_say_does_not_count():
    session, _agent, room, h = _build(live=False)
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    h.on_user_transcript(_tr("der fix ist gebaut"))               # eigene Stimme im Mikro
    session.handles[0].finish("Der Fix ist", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    h.on_user_transcript(_tr("getestet der pull request"))
    session.handles[1].finish("", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    assert (1, "dropped") not in _status(room) and len(session.said) == 3


@pytest.mark.asyncio
async def test_side_speaker_transcript_does_not_count():
    session, agent, room, h = _build(live=False)
    agent.speakers = SimpleNamespace(primary="S0")
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    h.on_user_transcript(_tr("ganz andere Unterhaltung hier", speaker="S1"))
    session.handles[0].finish("", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    h.on_user_transcript(_tr("immer noch nebenan", speaker="S1"))
    session.handles[1].finish("", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    assert (1, "dropped") not in _status(room)


@pytest.mark.asyncio
async def test_false_barges_are_capped_no_endless_loop():
    session, _agent, room, h = _build(live=False)
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    for i in range(relay.MAX_FALSE_BARGES + 1):
        session.handles[i].finish("", interrupted=True)
        await asyncio.sleep(QUIET * 3)
    st = _payloads(room)
    assert st[-1]["state"] == "interrupted" and st[-1]["reason"] == "barge_in"   # dann zählt es: Ende
    assert len(session.said) == relay.MAX_FALSE_BARGES + 1


# ── 5. Echte Nutzersprache bricht ab und zählt ────────────────────────────────────────
@pytest.mark.asyncio
async def test_real_user_speech_counts_then_stale():
    """Echte Nutzersprache: Endzustand interrupted (barge_in), kein Nachsprechen; wer unterbricht,
    will selbst reden (Live-Bug Produktentscheidung 19.10. abends). Der Rest kommt auf die Merkliste."""
    session, _agent, room, h = _build(live=False)
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    h.on_user_transcript(_tr("Moment, warte mal", final=False))
    session.handles[0].finish("Der Fix ist gebaut und getestet.", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    assert len(session.said) == 1                       # der Rest läuft NICHT sofort weiter
    st = _payloads(room)
    assert [p["state"] for p in st] == ["queued", "speaking", "interrupted"] and st[-1]["reason"] == "barge_in"


def test_barge_words_helpers():
    say = "Der Fix ist gebaut und getestet."
    assert is_echo("der fix ist gebaut", say) is True
    assert is_echo("moment warte mal", say) is False
    heard = [(1.0, "Moment", False), (1.1, "Moment warte", False), (0.5, "alt alt alt", True)]
    assert barge_words(heard, 0.9, say) == 2           # vor Beginn der say zählt nicht
    assert barge_words([(1.0, "gebaut getestet", True)], 0.0, say) == 0


# ── 6. Live: Barge-in gegen Fehlauslöser abgesichert ─────────────────────────────────
def _live_barge(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setenv("VOICEHOOK_LIVE_BARGE_IN_MS", "50")
    monkeypatch.setenv("VOICEHOOK_LIVE_BARGE_CONFIRM_MS", "400")
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0")  # VAD-Bestätigung allein prüfen (Mindestdauer: test_barge_background)
    from agent.tests.test_say_queue import FakeHandle

    session, _agent, room, h = _build(live=True)
    delta = FakeHandle("Eine längere Antwort von Delta")
    session.agent_state, session.current_speech = "speaking", delta
    return session, h, delta


@pytest.mark.asyncio
async def test_live_vad_without_transcript_waits_for_confirm(monkeypatch):
    session, _h, delta = _live_barge(monkeypatch)
    session.user("speaking")
    await asyncio.sleep(0.2)                             # > 50 ms, < 400 ms, kein Transkript
    assert delta.interrupted is False
    session.user("listening")                            # war nur ein Geräusch
    await asyncio.sleep(0.4)
    assert delta.interrupted is False


@pytest.mark.asyncio
async def test_live_vad_long_speech_without_transcript_cuts(monkeypatch):
    session, _h, delta = _live_barge(monkeypatch)
    session.user("speaking")
    await asyncio.sleep(0.5)                             # >= 400 ms durchgehend
    assert delta.interrupted is True


@pytest.mark.asyncio
async def test_live_transcript_confirms_fast(monkeypatch):
    session, h, delta = _live_barge(monkeypatch)
    session.user("speaking")
    h.on_user_transcript(_tr("Moment", final=False))
    await asyncio.sleep(0.12)                            # 50 ms + Transkript: sofort
    assert delta.interrupted is True
