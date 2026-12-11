"""Hintergrundstimmen brechen laufende Ansagen nicht ab (Produktentscheidung 21.10.2026).

Befund: barge_words zählte Wörter aus jedem Nutzer-Transkript seit Sprechbeginn, das längste
Einzeltranskript reichte. Zwischenergebnisse (INTERIM) tragen laut speaker.py nie eine
speaker_id und zählten deshalb immer, auch wenn das zugehörige FINAL danach einem fremden
Sprecher (Fernseher) gehörte und verworfen wurde. Echos früherer says zählten mit.

Jetzt (barge_verdict): ein Abbruch zählt nur mit
- Stoppwort ("stopp", "warte", "hold on", ...) von jedem, sofort, oder
- FINAL des festgelegten Hauptsprechers mit mindestens VOICEHOOK_BARGE_MIN_WORDS echten Wörtern, oder
- mindestens VOICEHOOK_BARGE_MIN_S zusammenhängender Sprache UND VOICEHOOK_BARGE_MIN_WORDS echten
  Wörtern (keine Füllwörter, keine Echo-Wörter der laufenden oder früherer says), solange kein
  FINAL eines fremden Sprechers widerspricht.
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


def _tr(text: str, final: bool = False, spk: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(transcript=text, is_final=final, speaker_id=spk, item_id="GI_1")


def _status(room) -> list[dict]:  # noqa: ANN001
    return [json.loads(c.kwargs["payload"].decode())
            for c in room.local_participant.publish_data.await_args_list
            if c.kwargs.get("topic") == relay.TOPIC_SAY_STATUS]


def _cut(room) -> list[dict]:  # noqa: ANN001
    return [s for s in _status(room) if s["state"] == "interrupted"]


async def _speaking(monkeypatch, *, live: bool, primary: str | None = "S0", prev: str | None = None):  # noqa: ANN202
    monkeypatch.setenv("VOICEHOOK_LIVE_BARGE_IN_MS", "50")
    monkeypatch.setenv("VOICEHOOK_LIVE_BARGE_CONFIRM_MS", "100")
    monkeypatch.setenv("VOICEHOOK_LIVE_ECHO_GUARD_MS", "0")
    for k in ("VOICEHOOK_BARGE_MIN_S", "VOICEHOOK_BARGE_MIN_WORDS"):
        monkeypatch.delenv(k, raising=False)
    from agent.relay import RelayAgent, build_relay_handlers
    from agent.speaker import PrimarySpeakerFilter

    session, room = FakeSession(), _room()
    agent = RelayAgent(instructions="x", speakers=PrimarySpeakerFilter(min_primary_s=3.0))
    agent.speakers.primary = primary
    if primary:  # Hauptsprecher mit eigener Sprechzeit (sonst übernimmt ein 3,5-s-Fremder)
        agent.speakers.accept(SimpleNamespace(speaker_id=primary, start_time=0.0, end_time=4.0,
                                              words=None, text="ich rede hier schon eine Weile"))
    agent.update_chat_ctx = AsyncMock()
    h = build_relay_handlers(session, agent, room=room, live=live, say_quiet=QUIET, hold_s=30)
    n = 0
    if prev:
        await h.on_say(_pkt({"text": prev, "seq": 1}))
        await asyncio.sleep(QUIET * 3)
        session.handles[0].finish()
        await asyncio.sleep(QUIET * 3)
        n = 1
    await h.on_say(_pkt({"text": SAY, "seq": 3}))
    await asyncio.sleep(QUIET * 3)
    hd = session.handles[n]
    hd.cut_at = "Der Deploy ist f"
    session.agent_state, session.current_speech = "speaking", hd
    session.listeners["agent_state_changed"](SimpleNamespace(old_state="listening", new_state="speaking"))
    return session, agent, room, h, hd


def _drop_final(agent, spk: str, words: int) -> None:  # noqa: ANN001
    """Deepgram-FINAL eines Sprechers durch den Hauptsprecher-Filter (wie stt_node). 3,5 s:
    längere Fremdsprache, belegter Fremdsprecher (speaker.py, P1 23.10.), wird verworfen."""
    seg = SimpleNamespace(speaker_id=spk, start_time=0.0, end_time=3.5, words=None,
                          text=" ".join(["wort"] * words))
    agent.speakers.accept(seg)


# ── Repro (rot auf main) ──────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_tv_as_s1_five_words_does_not_cut(monkeypatch):
    """Fernseher (S1) spricht 5 Wörter während der say; INTERIMs ohne Sprecher, dann FINAL S1,
    das der Filter verwirft. livekit hatte die Ausgabe schon abgebrochen: kein barge_in, der
    Rest läuft weiter."""
    monkeypatch.setenv("VOICEHOOK_SPEAKER_DROP", "1")
    session, agent, room, h, hd = await _speaking(monkeypatch, live=False)
    session.user("speaking")
    h.on_user_transcript(_tr("heute abend im ersten"))
    h.on_user_transcript(_tr("heute abend im ersten programm"))
    _drop_final(agent, "S1", 5)
    await asyncio.sleep(1.1)
    hd.finish("Der Deploy", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    cut = _cut(room)
    assert cut and all(c["reason"] == relay.NO_USER_SPEECH for c in cut)
    assert any(s["state"] == "requeued" for s in _status(room))


@pytest.mark.asyncio
async def test_live_interim_one_word_short_does_not_cut(monkeypatch):
    """INTERIM ohne Sprecher mit 1 Wort nach 0,4 s: kein Abbruch (Live, Relay schneidet selbst)."""
    session, _agent, room, h, hd = await _speaking(monkeypatch, live=True)
    session.user("speaking")
    h.on_user_transcript(_tr("ja"))
    h.on_user_transcript(_tr("hallo"))
    await asyncio.sleep(0.4)
    assert hd.interrupted is False
    assert not _cut(room)


@pytest.mark.asyncio
async def test_echo_of_previous_say_does_not_cut(monkeypatch):
    """Echo einer früher gespielten say kommt verspätet als Nutzer-Transkript: kein barge_in."""
    prev = "Die Anreicherung läuft in Stufen bis zur Mailadresse."
    session, _agent, room, h, hd = await _speaking(monkeypatch, live=False, prev=prev)
    session.user("speaking")
    h.on_user_transcript(_tr("die anreicherung läuft in stufen", True))
    await asyncio.sleep(1.1)
    hd.finish("Der Deploy", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    cut = _cut(room)
    assert cut and all(c["reason"] == relay.NO_USER_SPEECH for c in cut)


# ── Positivkontrollen: der Mensch wird nie taub ───────────────────────────────────────
@pytest.mark.asyncio
async def test_primary_three_words_cuts(monkeypatch):
    """Hauptsprecher (S0) mit 3 Wörtern über 1,2 s bricht ab (barge_in, Endzustand)."""
    session, _agent, room, h, hd = await _speaking(monkeypatch, live=False)
    session.user("speaking")
    h.on_user_transcript(_tr("nein mach"))
    await asyncio.sleep(1.2)
    h.on_user_transcript(_tr("nein mach anders", True, "S0"))
    hd.finish("Der Deploy", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    cut = _cut(room)
    assert len(cut) == 1 and cut[0]["reason"] == relay.BARGE_IN
    assert not any(s["state"] == "requeued" for s in _status(room))


@pytest.mark.asyncio
async def test_live_primary_long_speech_cuts(monkeypatch):
    """Live: 3 echte Wörter, 1,2 s durchgehend: die Relay schneidet selbst ab."""
    session, _agent, room, h, hd = await _speaking(monkeypatch, live=True)
    session.user("speaking")
    h.on_user_transcript(_tr("nein mach das anders"))
    await asyncio.sleep(1.2)
    assert hd.interrupted is True
    await asyncio.sleep(QUIET)
    assert _cut(room)[0]["reason"] == relay.BARGE_IN


@pytest.mark.asyncio
@pytest.mark.parametrize("live", [False, True])
async def test_stop_word_from_s1_cuts_immediately(monkeypatch, live):
    """"Stopp" bricht sofort ab, auch von einer fremden Stimme (S1)."""
    session, _agent, room, h, hd = await _speaking(monkeypatch, live=live)
    session.user("speaking")
    h.on_user_transcript(_tr("Stopp", True, "S1"))
    await asyncio.sleep(0.01)
    assert hd.interrupted is True
    await asyncio.sleep(QUIET * 3)
    cut = _cut(room)
    assert len(cut) == 1 and cut[0]["reason"] == relay.BARGE_IN


@pytest.mark.asyncio
async def test_stop_word_in_learning_phase_cuts(monkeypatch):
    session, _agent, room, h, hd = await _speaking(monkeypatch, live=False, primary=None)
    h.on_user_transcript(_tr("warte mal"))
    await asyncio.sleep(0.01)
    assert hd.interrupted is True


def test_speaker_filter_passes_stop_word_from_foreign_voice(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SPEAKER_DROP", "1")
    from agent.speaker import PrimarySpeakerFilter

    f = PrimarySpeakerFilter(min_primary_s=3.0)
    f.primary = "S0"
    f.accept(SimpleNamespace(speaker_id="S0", start_time=0, end_time=4.0, words=None, text="ich rede hier"))
    drops: list[int] = []
    f.on_drop = lambda: drops.append(1)
    stop = SimpleNamespace(speaker_id="S1", start_time=0, end_time=0.4, words=None, text="Stopp!")
    tv = SimpleNamespace(speaker_id="S1", start_time=0, end_time=3.5, words=None, text="im Moment regnet es")
    assert f.accept(stop) is True
    assert f.accept(tv) is False
    assert drops == [1]


# ── reine Regeln ──────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("text", ["Stopp", "stop", "Halt!", "Moment", "warte", "warte mal",
                                  "hör auf", "Hör auf damit", "wait", "hold on", "äh stopp",
                                  "Delta, warte mal"])
def test_stop_words(text):
    assert relay.is_barge_stop(text)


@pytest.mark.parametrize("text", ["im Moment regnet es", "das halt ich für falsch",
                                  "wir warten auf den Build und dann", "", "ähm"])
def test_not_stop_words(text):
    assert not relay.is_barge_stop(text)


def test_verdict_fillers_and_echo_words_do_not_count():
    say = "Der Deploy ist fertig."
    prev = "Die Anreicherung läuft in Stufen."
    heard = [(10.0, "äh mhm ja", False), (10.5, "die anreicherung läuft deploy", True)]
    ok, why, n = relay.barge_verdict(heard, 9.0, say, [prev], speech_s=2.0)
    assert (ok, n) == (False, 0) and why == "zu_wenig_woerter"


def test_verdict_duration_and_words():
    heard = [(10.0, "nein", False), (10.4, "nein mach", False)]
    assert relay.barge_verdict(heard, 9.9, "x", [], speech_s=0.4)[:2] == (False, "zu_kurz")
    assert relay.barge_verdict(heard, 9.9, "x", [], speech_s=1.1)[:2] == (True, "dauer_woerter")


def test_verdict_foreign_final_vetoes_interims():
    heard = [(10.0, "heute abend im ersten programm", False)]
    ok, why, _n = relay.barge_verdict(heard, 9.9, "x", [], foreign=[10.6], speech_s=2.0)
    assert (ok, why) == (False, "fremder_sprecher")
    # FINAL des Hauptsprechers schlägt das Veto
    ok, why, _n = relay.barge_verdict(heard, 9.9, "x", [], foreign=[10.6], speech_s=2.0,
                                      primary_finals=[(10.8, "nein nicht jetzt")])
    assert (ok, why) == (True, "hauptsprecher")


def test_barge_env(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_BARGE_MIN_S", raising=False)
    assert relay.barge_min_s() == 1.0
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0.7")
    assert relay.barge_min_s() == 0.7
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "x")
    assert relay.barge_min_s() == 1.0
    monkeypatch.delenv("VOICEHOOK_BARGE_MIN_WORDS", raising=False)
    assert relay.barge_min_words() == 2


def test_normal_session_interruption_min_duration(monkeypatch):
    """Normal-Modus: livekits eigene VAD-Unterbrechung (Pause) erst ab VOICEHOOK_BARGE_MIN_S."""
    from agent.worker import interruption_options

    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "1.0")
    assert interruption_options() == {"min_duration": 1.0}
