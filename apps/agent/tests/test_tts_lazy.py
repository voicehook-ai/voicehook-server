"""Kosten-Hebel 3 (22.10.2026): TTS nur für Gehörtes, satzweise, plus Satz-Cache.

Positivkontrolle je Messung: derselbe Ablauf mit VOICEHOOK_TTS_LAZY=0 und
VOICEHOOK_TTS_CACHE=0 (alter Pfad) synthetisiert die verworfenen Zeichen, der neue nicht.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent.opvoice import OperatorVoices, SpeechAudio, split_sentences
from agent.relay import RelayAgent, build_relay_handlers
from agent.tests.test_multi_operator import Session
from agent.ttscache import AudioCache, TtsMeter

CL = "claude-x"
DELTA = "de-DE-Chirp3-HD-Charon"
QUIET = 0.05

S1 = "Erster Satz ist fertig gebaut."
S2 = "Zweiter Satz erklärt die Tests."
S3 = "Dritter Satz nennt das Risiko."
S4 = "Vierter Satz bittet um Freigabe."
LONG = f"{S1} {S2} {S3} {S4}"


class _Stream:
    FRAMES = 3
    PAUSE = 0.001   # Pause je Frame; 0 = nur an die Schleife abgeben (eingefrorene Uhr)

    def __init__(self, tts: _TTS) -> None:
        self.tts, self.text = tts, []

    def push_text(self, t: str) -> None:
        self.text.append(t)
        self.tts.pushed.append(t)

    def end_input(self) -> None:
        pass

    def __aiter__(self):  # noqa: ANN204
        async def gen():  # noqa: ANN202
            for k in range(self.FRAMES):
                await asyncio.sleep(self.PAUSE)
                yield SimpleNamespace(frame=("f", "".join(self.text), k))
        return gen()

    async def aclose(self) -> None:
        pass


class _TTS:
    def __init__(self, voice: str = "v") -> None:
        self.voice, self.pushed = voice, []
        self.on = MagicMock()

    def stream(self) -> _Stream:
        return _Stream(self)

    @property
    def chars(self) -> int:
        return sum(len(t) for t in self.pushed)


@pytest.fixture
def legacy(monkeypatch):  # noqa: ANN001, ANN201
    def _set(on: bool) -> None:
        monkeypatch.setenv("VOICEHOOK_TTS_LAZY", "0" if on else "1")
        monkeypatch.setenv("VOICEHOOK_TTS_CACHE", "0" if on else "1")
    return _set


# ── Satzteilung ───────────────────────────────────────────────────────────────────
def test_split_sentences_merges_short_pieces():
    assert split_sentences(LONG) == [S1, S2, S3, S4]
    assert split_sentences("Ja. Fertig. Das Deploy lief durch.") == ["Ja. Fertig. Das Deploy lief durch."]
    assert split_sentences("z. B. das hier ist ein Satz. Ok.") == ["z. B. das hier ist ein Satz. Ok."]
    assert split_sentences("") == []


def test_split_sentences_legacy_is_one_piece(legacy):
    legacy(True)
    assert split_sentences(LONG) == [LONG]


# ── SpeechAudio: Abbruch nach Satz 1 kostet höchstens Satz 2 (Lookahead) ──────────
async def _play_first_sentence_then_cut() -> tuple[_TTS, TtsMeter]:
    tts, meter = _TTS(), TtsMeter()
    sa = SpeechAudio(tts, LONG, meter=meter, cache=AudioCache())
    gen = sa.audio()
    got = [await gen.__anext__() for _ in range(_Stream.FRAMES)]   # Satz 1 ganz gehört
    assert {g[1] for g in got} == {split_sentences(LONG)[0]}
    await asyncio.sleep(0.02)
    await gen.aclose()                                              # Barge-in: livekit schließt
    await asyncio.sleep(0.02)
    return tts, meter


async def test_cut_after_sentence_one_costs_only_lookahead(legacy):
    tts, meter = await _play_first_sentence_then_cut()
    assert tts.pushed == [S1, S2]                    # Satz 3 und 4 nie an die TTS
    assert meter.synth == len(S1) + len(S2) and meter.requested == len(LONG) - 3
    assert meter.heard == len(S1)
    legacy(True)                                     # Positivkontrolle: alter Pfad
    tts_old, _m = await _play_first_sentence_then_cut()
    assert tts_old.chars == len(LONG)


async def test_full_playback_is_gapless_and_complete():
    tts, meter = _TTS(), TtsMeter()
    frames = [f async for f in SpeechAudio(tts, LONG, meter=meter).audio()]
    assert [f[1] for f in frames[::_Stream.FRAMES]] == [S1, S2, S3, S4]
    assert len(frames) == 4 * _Stream.FRAMES
    assert meter.heard == meter.synth == len(S1 + S2 + S3 + S4)


# ── Cache: gleicher Satz im Call nur einmal synthetisiert ───────────────────────────
async def test_cache_reuses_sentence_audio(legacy):
    tts, meter, cache = _TTS(), TtsMeter(), AudioCache()
    a = [f async for f in SpeechAudio(tts, S1, meter=meter, cache=cache).audio()]
    b = [f async for f in SpeechAudio(tts, f"{S1} {S2}", meter=meter, cache=cache).audio()]
    assert b[:len(a)] == a
    assert tts.pushed == [S1, S2] and meter.cached == len(S1)
    legacy(True)                                     # Positivkontrolle: ohne Cache doppelt
    tts2 = _TTS()
    [f async for f in SpeechAudio(tts2, S1, meter=TtsMeter(), cache=None).audio()]
    [f async for f in SpeechAudio(tts2, S1, meter=TtsMeter(), cache=None).audio()]
    assert tts2.pushed == [S1, S1]


def test_cache_bounded():
    c = AudioCache(max_entries=2)
    for k in range(3):
        c.put(("v", k), [b"x"])
    assert len(c) == 2 and c.get(("v", 0)) is None and c.get(("v", 2)) == [b"x"]


def test_cache_key_separates_voice_and_rate():
    from agent.ttscache import tts_key

    def g(name: str, rate: float):  # noqa: ANN202
        return SimpleNamespace(_opts=SimpleNamespace(voice=SimpleNamespace(name=name, language_code="de-DE"),
                                                     speaking_rate=rate, sample_rate=24000))
    assert tts_key(g("de-DE-Chirp3-HD-Leda", 1.0)) != tts_key(g("de-DE-Chirp3-HD-Orus", 1.0))
    assert tts_key(g("de-DE-Chirp3-HD-Leda", 1.0)) != tts_key(g("de-DE-Chirp3-HD-Leda", 1.1))


# ── Relay: Warteschlange voller verfallender Ansagen ────────────────────────────────
def _pkt(who: str, payload: dict):  # noqa: ANN202
    p = MagicMock()
    p.data = json.dumps(payload).encode()
    p.participant = SimpleNamespace(identity=who)
    return p


def _build():  # noqa: ANN202
    tts_by: dict[str, _TTS] = {}

    def factory(v: str) -> _TTS:
        tts_by[v] = _TTS(v)
        return tts_by[v]
    voices = OperatorVoices(tts_factory=factory, warm=False, delta=DELTA)
    voices.sync({CL: None})
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    session = Session()
    h = build_relay_handlers(session, RelayAgent(instructions="x"), room=room, live=False,
                             say_quiet=QUIET, hold_s=30, voices=voices)
    return session, h, tts_by[voices.voice_for(CL)], voices


async def _until(cond, steps: int = 500) -> None:  # noqa: ANN001
    """Ereignis statt Zeit: so lange an die Schleife abgeben, bis cond() gilt."""
    for _ in range(steps):
        if cond():
            return
        await asyncio.sleep(0)
    raise AssertionError("Bedingung nie erreicht")


async def _settle(steps: int = 50) -> None:
    """Alle bereiten Tasks (TTS-Streams, Prefetch, Lookahead) laufen bis zum Stillstand;
    gezählte Schleifenrunden statt Wartezeit."""
    for _ in range(steps):
        await asyncio.sleep(0)


async def _queue_of_replaced_says() -> tuple[int, int, int]:
    """Aussage 1 spielt (Satz 1 von 4); fünfmal wird die wartende nächste Aussage ersetzt
    (overwrite), danach bricht der Nutzer Aussage 1 nach Satz 1 ab, alles Wartende verfällt.
    -> (synthetisierte Zeichen, eingereichte Zeichen, davon gehört)."""
    session, h, tts, voices = _build()
    await h.on_say(_pkt(CL, {"text": LONG, "seq": 1}))
    await _until(lambda: session.audio)                  # Aussage 1 an livekit übergeben
    gen = session.audio[0]
    for _ in range(_Stream.FRAMES):                      # livekit spielt Satz 1
        await gen.__anext__()
    submitted = len(LONG)
    for k in range(5):
        text = f"Neue Meldung {k} ist da. {S2} {S3}"
        submitted += len(text)
        await h.on_say(_pkt(CL, {"text": text, "seq": 10 + k, "mode": "overwrite" if k else "append"}))
        await _settle()                                  # Prefetch/Lookahead laufen sich aus
    await gen.aclose()                                   # Abbruch nach Satz 1
    await _settle()
    return tts.chars, submitted, voices.meter.heard


async def test_replaced_queue_costs_nothing_measured(legacy, monkeypatch):
    # overwrite während der EIGENEN laufenden say (seit 29.10., relay._supersede_running):
    # gleicher Inhalt wird verworfen, neuer beendet die laufende am Satzende. Hier geht es nur
    # um die Wartenden: nie "abgedeckt" (Schwelle > 1) und das Satzende weit weg.
    # Deterministisch (05.11., Bodos CI-Messung): die Uhr der Schleife steht (keine Frist,
    # kein Wecker der Relay feuert, egal wie langsam der Runner ist), die Fake-TTS gibt nur
    # an die Schleife ab, gewartet wird auf Ereignisse bzw. gezählte Schleifenrunden.
    from agent import relay as relay_mod

    loop = asyncio.get_running_loop()
    t0 = loop.time()
    monkeypatch.setattr(loop, "time", lambda: t0)
    monkeypatch.setattr(_Stream, "PAUSE", 0)
    monkeypatch.setenv("VOICEHOOK_LIVE_SAY_COVERED", "2")
    monkeypatch.setattr(relay_mod, "SAY_CHARS_PER_S", 0.001)
    new, submitted, heard = await _queue_of_replaced_says()
    legacy(True)
    old, _s, _h = await _queue_of_replaced_says()
    # Messung vorher/nachher (gleicher Ablauf): alter Pfad synthetisiert jede ersetzte
    # wartende Aussage ganz vorab plus Aussage 1 ganz; neu nur Satz 1 + Lookahead Satz 2.
    assert new == len(S1) + len(S2)
    assert old >= len(LONG) + 5 * len(f"Neue Meldung 0 ist da. {S2} {S3}")
    assert heard == len(S1)
    print(f"\n[tts-mess] eingereicht={submitted} alt_synth={old} neu_synth={new} gehoert={heard}")


async def test_next_say_prefetched_when_current_reaches_last_sentence():
    session, h, tts, voices = _build()
    await h.on_say(_pkt(CL, {"text": f"{S1} {S2}", "seq": 1}))
    await h.on_say(_pkt(CL, {"text": f"{S3} {S4}", "seq": 2}))
    await asyncio.sleep(QUIET * 3)
    gen = session.audio[0]
    await gen.__anext__()                                # Satz 1 klingt: noch kein Prefetch
    await asyncio.sleep(0.01)
    assert S3 not in tts.pushed
    for _ in range(_Stream.FRAMES):                      # Satz 2 (letzter) beginnt
        await gen.__anext__()
    await asyncio.sleep(0.01)
    assert S3 in tts.pushed and S4 not in tts.pushed     # nur der erste Satz der nächsten
