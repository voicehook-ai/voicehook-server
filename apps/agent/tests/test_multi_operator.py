"""Mehrere Operatoren im Call (Produktentscheidung 06.10.2026: Delta + Claude über die Bridge + DeepSeek).

Queue (relay.py): Default append, overwrite/revise/interrupt nur auf eigene ungesprochene
Aussagen, keine Unterbrechung über Operator-Grenzen außer priority "urgent", Delta redet ->
Operator-say wartet, revise/say_status nur an den Besitzer (destination_identities).
Stimmen (opvoice.py): eigene Chirp3-HD-Stimme je Operator, nie Deltas, deterministisch.
Lebenszeichen je Operator, Teilnehmer-Awareness (participants.py), Transkript-Sprecher.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent.opvoice import CHIRP3_HD_VOICES, OperatorVoices, normalize_voice, pick_voice
from agent.participants import diff_events, participants, participants_block
from agent.relay import TOPIC_REVISE, TOPIC_SAY_STATUS, RelayAgent, build_relay_handlers
from agent.tests.test_say_queue import FakeHandle, FakeSession

QUIET = 0.05
CL, DS = "claude-x", "deepseek-y"


class Session(FakeSession):
    """FakeSession + agent_state/current_speech (Delta spricht) + audio= (eigene Stimme)."""

    def __init__(self) -> None:
        super().__init__()
        self.agent_state = "listening"
        self.current_speech = None
        self.audio: list = []

    def say(self, text: str, allow_interruptions: bool = True, audio=None) -> FakeHandle:  # noqa: ANN001
        self.audio.append(audio)
        return super().say(text, allow_interruptions)

    def delta(self, state: str) -> None:
        self.agent_state = state
        self.current_speech = FakeHandle("Delta redet") if state == "speaking" else None
        self.listeners["agent_state_changed"](MagicMock(new_state=state))


def _room() -> MagicMock:
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    return room


def _pkt(who: str | None, payload: dict):  # noqa: ANN202
    p = MagicMock()
    p.data = json.dumps(payload).encode()
    p.participant = SimpleNamespace(identity=who) if who else None
    return p


def _pub(room: MagicMock, topic: str) -> list[tuple[dict, list | None]]:
    out = []
    for c in room.local_participant.publish_data.await_args_list:
        if c.kwargs.get("topic") == topic:
            out.append((json.loads(c.kwargs["payload"].decode()), c.kwargs.get("destination_identities")))
    return out


async def _drain(n: int = 6) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


def _build(voices=None, live: bool = False):  # noqa: ANN001, ANN202
    session, agent, room = Session(), RelayAgent(instructions="x"), _room()
    h = build_relay_handlers(session, agent, room=room, live=live, say_quiet=QUIET, hold_s=30,
                             voices=voices)
    return session, agent, room, h


async def _finish_all(session: Session) -> None:
    """Jede laufende Aussage zu Ende sprechen lassen, bis die Queue leer ist."""
    for _ in range(20):
        await asyncio.sleep(QUIET * 2)
        open_ = [x for x in session.handles if not x.done()]
        if not open_:
            break
        for x in open_:
            x.finish()


# ── Queue ────────────────────────────────────────────────────────────────────────
async def test_default_is_append_in_arrival_order_across_operators():
    session, _a, room, h = _build()
    await h.on_say(_pkt(CL, {"text": "C1.", "seq": 1}))
    await h.on_say(_pkt(DS, {"text": "D1.", "seq": 1}))
    await h.on_say(_pkt(CL, {"text": "C2.", "seq": 2}))
    await _finish_all(session)
    assert session.said == ["C1.", "D1.", "C2."]
    assert _pub(room, TOPIC_REVISE) == []
    assert not any(x.interrupted for x in session.handles)


async def test_say_from_other_operator_never_interrupts_running_one():
    session, _a, room, h = _build()
    await h.on_say(_pkt(DS, {"text": "DeepSeek erklärt gerade etwas Langes.", "seq": 1}))
    ds = session.handles[0]
    ds.cut_at = "DeepSeek erklärt"
    for mode in ("append", "revise", "overwrite"):                  # kein Modus bricht DeepSeek ab
        await h.on_say(_pkt(CL, {"text": f"Claude {mode}.", "seq": mode, "mode": mode}))
    await _drain()
    assert not ds.done() and session.interrupt.call_count == 0
    assert all(d == [CL] for _p, d in _pub(room, TOPIC_REVISE))      # revise nur an Claude
    await _finish_all(session)
    # revise/overwrite ersetzen nur Claudes eigene, noch nicht begonnene Aussagen
    assert session.said == ["DeepSeek erklärt gerade etwas Langes.", "Claude overwrite."]


async def test_overwrite_replaces_only_own_unspoken():
    session, _a, room, h = _build()
    await h.on_say(_pkt(DS, {"text": "D läuft.", "seq": 1}))          # spricht
    await h.on_say(_pkt(CL, {"text": "C alt.", "seq": 1}))            # wartet
    await h.on_say(_pkt(DS, {"text": "D zwei.", "seq": 2}))           # wartet
    await h.on_say(_pkt(CL, {"text": "C neu.", "seq": 2, "mode": "overwrite"}))
    await _drain()
    assert not session.handles[0].done()                              # DeepSeek läuft weiter
    await _finish_all(session)
    assert session.said == ["D läuft.", "C neu.", "D zwei."]          # an Platz der alten
    st = _pub(room, TOPIC_SAY_STATUS)
    replaced = [(p["owner"], p["seq"]) for p, _d in st if p["state"] == "replaced"]
    assert replaced == [(CL, 1)]


async def test_delta_speaking_makes_operator_say_wait():
    session, _a, _room_, h = _build()
    session.delta("speaking")
    await h.on_say(_pkt(CL, {"text": "Warte auf Delta.", "seq": 1}))
    await asyncio.sleep(QUIET * 3)
    assert session.said == [] and session.interrupt.call_count == 0
    session.delta("listening")
    await asyncio.sleep(QUIET * 3)
    assert session.said == ["Warte auf Delta."]


async def test_urgent_interrupts_delta():
    session, _a, _room_, h = _build()
    session.delta("speaking")
    await h.on_say(_pkt(CL, {"text": "Sofort!", "seq": 1, "priority": "urgent"}))
    await asyncio.sleep(QUIET * 3)
    session.interrupt.assert_called()
    assert session.said == ["Sofort!"]


async def test_urgent_interrupts_other_operator_whose_rest_follows():
    session, _a, room, h = _build()
    await h.on_say(_pkt(DS, {"text": "Erster Satz von DeepSeek. Zweiter Satz von DeepSeek.", "seq": 1}))
    session.handles[0].cut_at = "Erster Satz von DeepSeek."
    await h.on_say(_pkt(DS, {"text": "D später.", "seq": 2}))
    await h.on_say(_pkt(CL, {"text": "Achtung, wichtig.", "seq": 1, "priority": "urgent"}))
    await _drain()
    assert session.handles[0].interrupted
    await _finish_all(session)
    assert session.said[1:] == ["Achtung, wichtig.", "Zweiter Satz von DeepSeek.", "D später."]
    ds_states = [p["state"] for p, d in _pub(room, TOPIC_SAY_STATUS) if p.get("owner") == DS and p["seq"] == 1]
    assert "requeued" in ds_states


async def test_revise_goes_only_to_owner_with_owner_field():
    session, _a, room, h = _build()
    await h.on_say(_pkt(CL, {"text": "Der Fix ist gebaut.", "seq": 1}))     # läuft
    await h.on_say(_pkt(CL, {"text": "Der PR wartet.", "seq": 2}))          # wartet
    await h.on_say(_pkt(DS, {"text": "D wartet.", "seq": 1}))              # wartet
    await h.on_say(_pkt(CL, {"text": "Noch was.", "seq": 3, "mode": "revise"}))
    await _drain()
    assert not session.handles[0].done()                                    # nie abgebrochen
    rev = _pub(room, TOPIC_REVISE)
    assert len(rev) == 1
    payload, dest = rev[0]
    assert dest == [CL] and payload["owner"] == CL
    assert payload["unspoken"] == ["Der PR wartet."]                  # nie DeepSeek-Text
    assert "D wartet." not in payload["text"]
    for p, d in _pub(room, TOPIC_SAY_STATUS):                         # say_status nur an Besitzer
        assert d == [p["owner"]]
    assert {p["owner"] for p, _d in _pub(room, TOPIC_SAY_STATUS)} == {CL, DS}
    await _finish_all(session)
    assert session.said == ["Der Fix ist gebaut.", "Noch was.", "D wartet."]  # an Platz der ersetzten


async def test_operator_interrupt_stops_only_own():
    session, _a, room, h = _build()
    await h.on_say(_pkt(DS, {"text": "D läuft.", "seq": 1}))
    await h.on_say(_pkt(CL, {"text": "C wartet.", "seq": 1}))
    await h.on_interrupt(_pkt(CL, {}))
    await _drain()
    assert not session.handles[0].done() and session.interrupt.call_count == 0
    rev = _pub(room, TOPIC_REVISE)
    assert rev and rev[0][1] == [CL] and rev[0][0]["unspoken"] == ["C wartet."]
    await _finish_all(session)
    assert session.said == ["D läuft."]


async def test_transcript_owner_per_handle():
    session, _a, _room_, h = _build()
    await h.on_say(_pkt(CL, {"text": "Von Claude.", "seq": 1}))
    await _finish_all(session)
    await h.on_say(_pkt(DS, {"text": "Von DeepSeek.", "seq": 1}))
    c, d = session.handles
    assert h.operator_owner_for(c, "Von Claude.") == CL
    assert h.operator_owner_for(d, "Von DeepSeek.") == DS
    assert h.operator_owner_for(None, "Von Claude.") == CL           # Fallback über den Text


# ── Stimmen ──────────────────────────────────────────────────────────────────────
DELTA = "de-DE-Chirp3-HD-Charon"


def test_pick_voice_deterministic_unique_never_delta():
    a = pick_voice(CL, set(), delta=DELTA)
    assert a == pick_voice(CL, set(), delta=DELTA) and a != DELTA
    b = pick_voice(DS, {a}, delta=DELTA)
    assert b not in (a, DELTA) and b.startswith("de-DE-Chirp3-HD-")
    # Kollision: belegte Stimme wird übersprungen
    assert pick_voice(CL, {a}, delta=DELTA) != a


def test_pick_voice_wish_and_fallbacks():
    assert pick_voice(CL, set(), wish="puck", delta=DELTA) == "de-DE-Chirp3-HD-Puck"
    assert pick_voice(CL, set(), wish="de-DE-Chirp3-HD-Kore", delta=DELTA) == "de-DE-Chirp3-HD-Kore"
    assert pick_voice(CL, set(), wish="Charon", delta=DELTA) != DELTA       # Deltas Stimme: nein
    assert pick_voice(CL, {"de-DE-Chirp3-HD-Puck"}, wish="Puck", delta=DELTA) != "de-DE-Chirp3-HD-Puck"
    assert pick_voice(CL, set(), wish="Nonsense", delta=DELTA) == pick_voice(CL, set(), delta=DELTA)
    assert normalize_voice("en-US-Chirp3-HD-Puck", "de-DE") is None          # falsche Sprache
    assert len(CHIRP3_HD_VOICES) >= 20


class _FakeStream:
    def __init__(self, voice: str) -> None:
        self.voice, self.text = voice, []

    def push_text(self, t: str) -> None:
        self.text.append(t)

    def end_input(self) -> None:
        pass

    def __aiter__(self):  # noqa: ANN204
        async def gen():  # noqa: ANN202
            yield SimpleNamespace(frame=("frame", self.voice, "".join(self.text)))
        return gen()

    async def aclose(self) -> None:
        pass


class _FakeTTS:
    def __init__(self, voice: str) -> None:
        self.voice = voice
        self.on = MagicMock()

    def stream(self) -> _FakeStream:
        return _FakeStream(self.voice)


async def test_say_uses_the_operators_own_voice():
    built: list[str] = []

    def factory(v: str) -> _FakeTTS:
        built.append(v)
        return _FakeTTS(v)

    metrics = MagicMock()
    voices = OperatorVoices(tts_factory=factory, on_metrics=metrics, warm=False, delta=DELTA)
    voices.sync({CL: None, DS: "Puck"})
    session, _a, _room_, h = _build(voices=voices)
    await h.on_say(_pkt(CL, {"text": "Hallo von Claude.", "seq": 1}))
    await _finish_all(session)
    await h.on_say(_pkt(DS, {"text": "Hallo von DeepSeek.", "seq": 1}))
    await h.on_say(_pkt(None, {"text": "Ohne Absender.", "seq": 9}))
    await _finish_all(session)
    frames = []
    for audio in session.audio[:2]:
        frames.append([f async for f in audio])
    assert frames[0] == [("frame", voices.voice_for(CL), "Hallo von Claude.")]
    assert frames[1] == [("frame", "de-DE-Chirp3-HD-Puck", "Hallo von DeepSeek.")]
    assert session.audio[2] is None                    # unbekannter Absender: Deltas Session-TTS
    assert DELTA not in built and len(set(built)) == 2
    for t in voices._tts.values():                     # Kosten der Operator-TTS gezählt
        t.on.assert_called_with("metrics_collected", metrics)


async def test_live_mode_ignores_voices():
    voices = MagicMock()
    session, _a, _room_, h = _build(voices=voices, live=True)
    await h.on_say(_pkt(CL, {"text": "Live.", "seq": 1}))
    voices.audio_for.assert_not_called()


# ── Lebenszeichen je Operator ───────────────────────────────────────────────────
async def test_alive_false_of_one_operator_keeps_other_reachable():
    t = [0.0]
    session, agent, room = Session(), RelayAgent(instructions="x"), _room()
    agent.update_instructions = AsyncMock()
    h = build_relay_handlers(session, agent, room=room, clock=lambda: t[0])
    await h.on_agent_presence(True, "DeepSeek", None, operators=[CL, DS])
    await h.on_alive(_pkt(CL, {"alive": True}))
    await h.on_alive(_pkt(DS, {"alive": False}))
    assert "nicht erreichbar" not in agent.update_instructions.await_args.args[0]
    t[0] = 25.0                                        # beide still: jetzt unerreichbar
    await h.check_reach()
    assert "nicht erreichbar" in agent.update_instructions.await_args.args[0]
    await h.on_alive(_pkt(CL, {"alive": True}))        # Positivkontrolle: zurück
    assert "nicht erreichbar" not in agent.update_instructions.await_args.args[0]


# ── Teilnehmer-Awareness ────────────────────────────────────────────────────────
def _p(ident: str, **attrs) -> SimpleNamespace:  # noqa: ANN003
    return SimpleNamespace(identity=ident, name=attrs.pop("lkname", None), attributes=attrs, kind=None)


def _people(room) -> list:  # noqa: ANN001
    from agent.worker import is_human, is_operator_agent

    return participants(room, is_human=is_human, is_operator=is_operator_agent)


def test_block_one_human_two_agents():
    room = SimpleNamespace(remote_participants={
        "u": _p("user-abc"),
        "c": _p(CL, **{"vh.role": "agent", "vh.name": "Claude", "vh.model": "opus-5-5", "vh.user": "Inhaber"}),
        "d": _p(DS, **{"vh.role": "agent", "vh.name": "DeepSeek", "vh.model": "v3"}),
    })
    block = participants_block(_people(room))
    assert block.startswith("Im Call sind gerade: Inhaber (Mensch im Browser), Claude · opus-5-5 (Agent), "
                            "DeepSeek · v3 (Agent)")
    assert "nichts raten" in block


def test_join_and_leave_events():
    before = [("u", "Inhaber", "Mensch"), (CL, "Claude · opus-5-5", "Agent")]
    after = [("u", "Inhaber", "Mensch"), (DS, "DeepSeek · v3", "Agent")]
    ev = diff_events(before, after)
    assert ev == ["[System] Claude · opus-5-5 (Agent) hat den Call verlassen. Nicht vorlesen, nicht darauf antworten.",
                  "[System] DeepSeek · v3 (Agent) ist dem Call beigetreten. Nicht vorlesen, nicht darauf antworten."]


async def test_participants_normal_replaces_block_and_adds_event():
    session, agent, room = Session(), RelayAgent(instructions="x"), _room()
    agent.update_instructions = AsyncMock()
    ctxs: list = []

    async def _ctx(c):  # noqa: ANN001, ANN202
        ctxs.append([getattr(i, "text_content", "") for i in c.items])
    agent.update_chat_ctx = _ctx
    h = build_relay_handlers(session, agent, room=room)
    one = [("u", "Inhaber", "Mensch"), (CL, "Claude · opus-5-5", "Agent")]
    two = one + [(DS, "DeepSeek · v3", "Agent")]
    await h.on_participants(one, [])
    await h.on_participants(two, diff_events(one, two))
    instr = agent.update_instructions.await_args.args[0]
    assert instr.count("Im Call sind gerade") == 1 and "DeepSeek · v3 (Agent)" in instr
    assert any("DeepSeek · v3 (Agent) ist dem Call beigetreten" in t for t in ctxs[-1])


async def test_participants_live_single_turn_replaced():
    session, agent, room = Session(), RelayAgent(instructions="x"), _room()
    seen: list = []

    async def _ctx(c):  # noqa: ANN001, ANN202
        agent._chat_ctx = c
        seen.append([(i.id, i.text_content) for i in c.items])
    agent.update_chat_ctx = _ctx
    h = build_relay_handlers(session, agent, room=room, live=True)
    one = [("u", "Inhaber", "Mensch")]
    two = one + [(DS, "DeepSeek · v3", "Agent")]
    await h.on_participants(one, [])
    await h.on_participants(two, diff_events(one, two))
    last = seen[-1]
    lists = [t for i, t in last if str(i).startswith("vh-participants-")]
    assert len(lists) == 1 and "DeepSeek · v3 (Agent)" in lists[0]
    assert any("beigetreten" in t for _i, t in last)


def test_transcript_speaker_names():
    from agent.worker import operator_speaker, user_speaker

    room = SimpleNamespace(remote_participants={
        "user-abc": _p("user-abc"),
        CL: _p(CL, **{"vh.role": "agent", "vh.name": "Claude", "vh.model": "opus-5-5", "vh.user": "Inhaber"}),
        DS: _p(DS, **{"vh.role": "agent", "vh.name": "DeepSeek", "vh.model": "v3"}),
    })
    assert operator_speaker(room, CL) == "Claude"
    assert operator_speaker(room, DS) == "DeepSeek"
    assert operator_speaker(room, "weg") is None
    assert user_speaker(room) == "Inhaber"


# ── Prefetch: Übergang zwischen zwei says ohne TTS-Anlaufzeit ─────────────────────
class _SlowStream(_FakeStream):
    TTFB = 0.4

    def __aiter__(self):  # noqa: ANN204
        async def gen():  # noqa: ANN202
            await asyncio.sleep(self.TTFB)
            yield SimpleNamespace(frame=("frame", self.voice, "".join(self.text)))
        return gen()


class _SlowTTS(_FakeTTS):
    def stream(self) -> _SlowStream:
        return _SlowStream(self.voice)


async def _gap(prefetch: bool) -> float:
    voices = OperatorVoices(tts_factory=_SlowTTS, warm=False, delta=DELTA)
    voices.sync({CL: None})
    if not prefetch:
        voices.prefetch = None  # Gegenprobe: ohne Vorab-Synthese
    session, _a, _room_, h = _build(voices=voices)
    await h.on_say(_pkt(CL, {"text": "Satz eins.", "seq": 1}))
    await h.on_say(_pkt(CL, {"text": "Satz zwei.", "seq": 2}))
    while not session.audio:
        await asyncio.sleep(0.001)
    await session.audio[0].__anext__()               # livekit spielt Satz eins (Prefetch ab letztem Satz)
    await asyncio.sleep(0.6)                         # Satz eins spielt noch
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    session.handles[0].finish()
    while len(session.handles) < 2:
        await asyncio.sleep(0.001)
    first = await session.audio[1].__anext__()       # erster Frame von Satz zwei
    assert first == ("frame", voices.voice_for(CL), "Satz zwei.")
    return loop.time() - t0


async def test_prefetch_makes_transition_gap_under_300ms():
    assert await _gap(prefetch=True) < 0.3
    assert await _gap(prefetch=False) >= _SlowStream.TTFB   # Positivkontrolle: ohne Prefetch Lücke


# ── live_llm: echtes Gemini, "Wer ist im Call?" (Standard übersprungen) ────────────
_LIVE = pytest.mark.skipif(
    not (os.environ.get("VOICEHOOK_LIVE_LLM_TESTS") == "1" and os.environ.get("GOOGLE_API_KEY")),
    reason="live_llm: VOICEHOOK_LIVE_LLM_TESTS=1 und GOOGLE_API_KEY setzen",
)


def _who_answers(n: int) -> list[str]:
    from google import genai
    from google.genai import types

    from agent.core import compose, core_normal
    from agent.relay import agent_role

    people = [("u", "Inhaber", "Mensch"), (CL, "Claude · opus-5-5", "Agent"), (DS, "DeepSeek · v3", "Agent")]
    system = compose(core_normal("DeepSeek", "Inhaber"), agent_role("DeepSeek"), participants_block(people))
    event = diff_events(people[:2], people)[0]
    client = genai.Client(api_key=os.environ["GOOGLE_API_KEY"])
    cfg = types.GenerateContentConfig(system_instruction=system,
                                      thinking_config=types.ThinkingConfig(thinking_budget=128))
    contents = [types.Content(role="user", parts=[types.Part(text=event), types.Part(text="Wer ist im Call?")])]
    return [(client.models.generate_content(model="gemini-2.5-flash", contents=contents, config=cfg).text
             or "").strip() for _ in range(n)]


@pytest.mark.live_llm
@_LIVE
def test_live_who_is_in_the_call_n10():
    out = _who_answers(10)
    bad = [a for a in out if not all(w in a for w in ("Inhaber", "Claude", "DeepSeek"))
           or re.search(r"\b(GPT|Gemini|Hermes|Cursor)\b", a)]
    assert not bad, bad
