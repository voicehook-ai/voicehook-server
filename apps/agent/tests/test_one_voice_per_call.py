"""Eine Stimme je Sprecher ab dem ersten Wort (Bug Produktentscheidung 19.10.2026).

Im Solo-Call grüßte der Voicebot mit Männerstimme ("Hallo, hier ist Claude Code") und sprach
danach mit Frauenstimme weiter. Ursache: zwei Stimmen im selben Call. Der Agent ohne `voice`
bekam automatisch Leda, Deltas Session-TTS (Füllsätze, Ansagen, alles vor dem Beitritt) war
Charon, bis worker._solo_voice sie umstellte; ein say ohne vergebene Operator-Stimme (Gruß
vor der Vergabe) lief über die Session-TTS. Jetzt:
- Solo: alles über Deltas Session-TTS, ohne Wunsch in Deltas eigener Stimme (kein Wechsel
  beim Beitritt), mit Wunsch in der Wunschstimme; geht der Agent, bleibt sie.
- Ohne Solo: Gruß und spätere says des Agenten in derselben Operator-Stimme, auch wenn der
  Gruß vor der Vergabe ankommt.
"""

from __future__ import annotations

import pytest

from agent import solo
from agent.opvoice import OperatorVoices
from agent.tests.test_multi_operator import CL, _build, _finish_all, _pkt


@pytest.fixture(autouse=True)
def _eigene_stimmen_je_agent(monkeypatch):
    """Diese Tests prüfen den bewussten Weg "eigene Stimme je Agent" (seit 28.10. nur per Schalter)."""
    monkeypatch.setenv("VOICEHOOK_OPERATOR_OWN_VOICES", "1")

DELTA = "de-DE-Chirp3-HD-Charon"
GREET = "Hallo, hier ist Claude Code. Worum geht es?"


class _Stream:
    def __init__(self, tts: _TTS) -> None:
        self.voice, self.text = tts.voice, []   # Stimme beim Start der Synthese (wie Google)

    def push_text(self, t: str) -> None:
        self.text.append(t)

    def end_input(self) -> None:
        pass

    def __aiter__(self):  # noqa: ANN204
        async def gen():  # noqa: ANN202
            from types import SimpleNamespace

            yield SimpleNamespace(frame=(self.voice, "".join(self.text)))
        return gen()

    async def aclose(self) -> None:
        pass


class _TTS:
    """Google-TTS-Ersatz: update_options stellt die Stimme um (wie solo.apply_voice)."""

    def __init__(self, voice: str) -> None:
        self.voice = voice

    def on(self, *_a) -> None:  # noqa: ANN002
        pass

    def update_options(self, *, voice_name: str, language: str) -> None:
        self.voice = voice_name

    def stream(self) -> _Stream:
        return _Stream(self)


def _voices() -> tuple[OperatorVoices, _TTS]:
    voices = OperatorVoices(tts_factory=_TTS, warm=False, delta=DELTA)
    session_tts = _TTS(DELTA)
    voices.default_tts = session_tts
    return voices, session_tts


def _worker_solo_voice(voices: OperatorVoices, session_tts: _TTS, present: bool, cur: str | None) -> str:
    """worker._solo_voice: Deltas Session-TTS auf die Stimme des Calls stellen."""
    want = solo.call_voice(voices.voice_for(CL) if present else None, cur, voices.delta)
    return solo.apply_voice(session_tts, want, cur or voices.delta)


async def _spoken(session, session_tts: _TTS) -> list[str]:
    """Stimme jeder gesprochenen Zeile: Operator-Frames oder (audio=None) Deltas Session-TTS."""
    out = []
    for audio in session.audio:
        if audio is None:
            out.append(session_tts.voice)
        else:
            out.extend([f[0] async for f in audio])
    return out


async def _greet_then_says(h, session) -> None:
    await h.on_say(_pkt(CL, {"text": GREET, "seq": 1}))
    await _finish_all(session)
    await h.on_say(_pkt(CL, {"text": "Ich schau mir das an.", "seq": 2}))
    await _finish_all(session)
    await h.on_say(_pkt(CL, {"text": "Fertig, drei Punkte.", "seq": 3}))
    await _finish_all(session)


async def test_solo_without_voice_one_voice_from_first_word():
    solo.set_current(True)
    voices, session_tts = _voices()
    before = session_tts.voice                               # "Dein Agent kommt gleich dazu"
    voices.sync({CL: None})
    cur = _worker_solo_voice(voices, session_tts, present=True, cur=None)
    session, _a, _r, h = _build(voices=voices)
    await _greet_then_says(h, session)
    spoken = await _spoken(session, session_tts)
    assert len(spoken) == 3
    assert set(spoken) == {before} == {DELTA}               # Gruß, says, Delta: eine Stimme
    assert session_tts.voice == DELTA                        # Füllsätze/Ansagen (Session-TTS)
    assert _worker_solo_voice(voices, session_tts, present=False, cur=cur) == DELTA  # Agent weg


async def test_solo_greet_before_voice_assigned_uses_call_voice():
    """Gruß kommt an, bevor sync den Agenten kennt (Attribute später): trotzdem die Stimme
    des Calls, nie eine zweite."""
    solo.set_current(True)
    voices, session_tts = _voices()
    session, _a, _r, h = _build(voices=voices)
    await h.on_say(_pkt(CL, {"text": GREET, "seq": 1}))
    await _finish_all(session)
    voices.sync({CL: None})
    _worker_solo_voice(voices, session_tts, present=True, cur=None)
    await h.on_say(_pkt(CL, {"text": "Ich schau mir das an.", "seq": 2}))
    await _finish_all(session)
    assert set(await _spoken(session, session_tts)) == {DELTA}


async def test_solo_with_wish_voice_greet_says_and_delta_lines_match():
    solo.set_current(True)
    voices, session_tts = _voices()
    voices.sync({CL: "Puck"})
    cur = _worker_solo_voice(voices, session_tts, present=True, cur=None)
    session, _a, _r, h = _build(voices=voices)
    await _greet_then_says(h, session)
    puck = "de-DE-Chirp3-HD-Puck"
    assert set(await _spoken(session, session_tts)) == {puck}
    assert session_tts.voice == puck                         # Deltas eigene Zeilen ebenso
    assert _worker_solo_voice(voices, session_tts, present=False, cur=cur) == puck  # bleibt


async def test_solo_agent_may_ask_for_deltas_voice():
    solo.set_current(True)
    voices, _tts = _voices()
    assert voices.assign(CL, "Charon") == DELTA


async def test_non_solo_greet_and_says_same_operator_voice():
    voices, session_tts = _voices()
    voices.sync({CL: None})
    session, _a, _r, h = _build(voices=voices)
    await _greet_then_says(h, session)
    spoken = await _spoken(session, session_tts)
    assert len(spoken) == 3 and len(set(spoken)) == 1
    assert spoken[0] != DELTA                                # Agent klingt nicht wie Delta


async def test_non_solo_greet_before_assignment_keeps_operator_voice():
    """Gruß vor der Vergabe in sync: früher Deltas Stimme (Charon), dann die Operator-Stimme."""
    voices, session_tts = _voices()
    voices.wish_of = {CL: "Puck"}.get
    session, _a, _r, h = _build(voices=voices)
    await h.on_say(_pkt(CL, {"text": GREET, "seq": 1}))
    await _finish_all(session)
    voices.sync({CL: "Puck"})                                 # Attribute kommen nach
    await h.on_say(_pkt(CL, {"text": "Ich schau mir das an.", "seq": 2}))
    await _finish_all(session)
    assert await _spoken(session, session_tts) == ["de-DE-Chirp3-HD-Puck"] * 2
