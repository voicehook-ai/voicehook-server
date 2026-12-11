"""Nutzer-Stopp (Produktentscheidung 07.10.2026, Normal-Modus): "Die eingereihten Nachrichten laufen immer
weiter, das nervt, auch wenn man sagt erledigt." Ursache: ein Nutzer-Turn brach die laufende
say ab, der Rest kam vorne wieder in die Queue, und solange die Queue voll war, gab es keine
eigene Antwort (StopResponse): "erledigt" wurde nie ausgewertet. Dazu kam ein abgebrochener
Rest bei jedem weiteren Einwurf wieder (Schleife)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from livekit.agents import StopResponse

from agent.bridge import revise_event
from agent.relay import STOP_ACK, TOPIC_REVISE, TOPIC_SAY_STATUS, RelayAgent, build_relay_handlers
from agent.tests.test_say_queue import LONG, QUIET, FakeSession, _drain, _room
from agent.userstop import stop_intent

# ── 1. Erkennung (deterministisch) ──────────────────────────────────────────────────
SHORT_STOPS = [
    "erledigt", "Erledigt.", "passt", "Passt schon.", "reicht", "Das reicht.", "Genug!",
    "genug jetzt", "stopp", "Stop.", "Hör auf.", "Hör jetzt auf!", "Aufhören bitte.",
    "Schon gut.", "Ist gut.", "Danke, reicht.", "Alles klar, danke.", "Nicht mehr.",
    "Brauch ich nicht mehr.", "Ok danke.", "Okay, danke!", "That's enough.", "Done.",
    "Stop it.", "Ihr könnt aufhören.", "Kannst du bitte aufhören?", "Das ist erledigt.",
    "Okay, das reicht jetzt.", "Ja passt, danke.", "All done, thanks.",
    "Danke, das reicht für heute.", "Okay, alles klar, danke, das reicht jetzt für heute.",
]
LEAD_STOPS = [
    "Erledigt, wir machen morgen weiter mit dem Rest.",
    "Stopp, ich will kurz was anderes fragen.",
    "Okay danke, und jetzt erzähl mir was über das Wetter.",
    "erledigt danke wir machen morgen weiter mit dem rest",
]
NO_STOPS = [
    "Ist das erledigt?", "ist das erledigt", "Ist das schon erledigt oder nicht?",
    "Passt das so?", "passt das so", "Reicht das?", "Hast du genug Zeit?",
    "Wir haben genug Zeit.", "Das passt zu meinem Plan.", "Nicht aufhören!", "Hör nicht auf.",
    "Das ist noch nicht erledigt.", "Danke.", "Alles klar.", "Das ist gut.",
    "Was ist erledigt?", "Is it done?", "Don't stop.", "Ich kann nicht mehr",
    "Das Deployment ist erledigt und jetzt schauen wir uns die Logs an",
    "Passt, aber erzähl weiter.", "Done with the tests, now let's look at the deploy.",
    "Ich habe eine Frage zum Stopp der Pipeline", "Und wie geht es weiter?",
    "Danke, das war super erklärt, kannst du mir noch mehr sagen?", "", "   ",
]


@pytest.mark.parametrize("text", SHORT_STOPS)
def test_short_stop(text: str) -> None:
    assert stop_intent(text) == "short"


@pytest.mark.parametrize("text", LEAD_STOPS)
def test_lead_stop(text: str) -> None:
    assert stop_intent(text) == "lead"


@pytest.mark.parametrize("text", NO_STOPS)
def test_no_stop(text: str) -> None:
    assert stop_intent(text) is None


def test_non_text_is_no_stop() -> None:
    assert stop_intent(None) is None
    assert stop_intent(MagicMock()) is None  # type: ignore[arg-type]


# ── 2. Verwerfen, Meldung an den Besitzer, knappe Antwort ───────────────────────────
def _pkt(who: str, payload: dict):  # noqa: ANN202
    p = MagicMock()
    p.data = json.dumps(payload).encode()
    p.participant = SimpleNamespace(identity=who)
    return p


def _pub(room: MagicMock, topic: str) -> list[tuple[dict, list | None]]:
    out = []
    for c in room.local_participant.publish_data.await_args_list:
        if c.kwargs.get("topic") == topic:
            out.append((json.loads(c.kwargs["payload"].decode()), c.kwargs.get("destination_identities")))
    return out


def _states(room: MagicMock) -> list[tuple]:
    return [(d["seq"], d["state"], d.get("reason")) for d, _to in _pub(room, TOPIC_SAY_STATUS)]


def _build(live: bool = False, strict: bool = False, quiet: float = QUIET):  # noqa: ANN202
    session, agent, room = FakeSession(), RelayAgent(instructions="x", strict=strict), _room()
    h = build_relay_handlers(session, agent, room=room, live=live, say_quiet=quiet, hold_s=30)
    return session, agent, room, h


def _msg(text: str):  # noqa: ANN202
    return SimpleNamespace(text_content=text)


async def _settle(cond, timeout_s: float = 10.0) -> None:  # noqa: ANN001
    """Warten, bis `cond()` gilt (Ereignis statt fester Schlafzeit), dann QUIET * 4 wie bisher,
    damit ein zusätzliches (falsches) Nachspielen noch auffällt. Vorher fest QUIET * 4: unter
    CI-Last verschob sich jeder Takt der Queue, die Ausgabe kam erst danach."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout_s
    while not cond():
        assert loop.time() < end, "Bedingung nicht erreicht"
        await asyncio.sleep(0.005)
    await asyncio.sleep(QUIET * 4)


async def _three_says(session: FakeSession, h) -> None:  # noqa: ANN001
    await h.on_say(_pkt("claude-1", {"text": LONG, "seq": 1}))
    await h.on_say(_pkt("claude-1", {"text": "Zweitens: die Tests sind grün.", "seq": 2}))
    await h.on_say(_pkt("deepseek-1", {"text": "Ich habe noch drei Punkte.", "seq": 3}))
    assert session.said == [LONG]


@pytest.mark.asyncio
async def test_stop_drops_running_and_queued_and_acks():
    session, agent, room, h = _build()
    await _three_says(session, h)
    session.handles[0].cut_at = "Der Fix ist gebaut und getestet."
    msg = _msg("Erledigt.")
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(MagicMock(), new_message=msg)
    assert agent._chat_ctx.items[-1] is msg               # Nutzeräußerung bleibt im Verlauf
    await _settle(lambda: len(session.said) >= 2)
    assert session.said == [LONG, STOP_ACK]              # nichts mehr vom Agenten, nur "Alles klar."
    await _drain()
    st = _states(room)
    assert (1, "dropped", "user_stop") in st
    assert (2, "dropped", "user_stop") in st
    assert (3, "dropped", "user_stop") in st
    assert not any(s == "requeued" for _q, s, _r in st)
    # jeder Besitzer genau EIN revise, nur an ihn, mit Grund user_stop
    rev = _pub(room, TOPIC_REVISE)
    assert sorted(to[0] for _d, to in rev) == ["claude-1", "deepseek-1"]
    by = {to[0]: d for d, to in rev}
    assert by["claude-1"]["reason"] == "user_stop"
    assert by["claude-1"]["unspoken"] == ["Der Pull Request wartet auf deine Freigabe.",
                                          "Zweitens: die Tests sind grün."]
    assert by["deepseek-1"]["unspoken"] == ["Ich habe noch drei Punkte."]
    assert "Nicht erneut senden" in by["claude-1"]["text"]


@pytest.mark.asyncio
async def test_prod_order_livekit_cut_first_then_stop():
    """livekit bricht die say beim Turn-Ende ab (Rest -> requeued), DANN läuft der Hook."""
    # Stille vor der nächsten say 2 s statt QUIET (0,05 s): livekit ruft den Hook direkt nach
    # dem Turn-Ende. Unter CI-Last lagen zwischen "listening" und dem Hook-Aufruf im Test mehr
    # als 0,05 s, die Queue spielte dann schon die nächste say (CI-Wackler, Load ~130).
    session, agent, room, h = _build(quiet=2.0)
    await _three_says(session, h)
    session.user("speaking")
    session.handles[0].finish("Der Fix ist gebaut und getestet.", interrupted=True)
    session.user("listening")
    await _drain()
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(MagicMock(), new_message=_msg("passt, danke"))
    await _settle(lambda: len(session.said) >= 2)
    assert session.said == [LONG, STOP_ACK]
    await _drain()
    st = _states(room)
    assert (1, "requeued", None) in st and (1, "dropped", "user_stop") in st
    assert {q for q, s, _r in st if s == "dropped"} == {1, 2, 3}


@pytest.mark.asyncio
async def test_queue_accepts_new_says_after_stop():
    session, agent, room, h = _build()
    await _three_says(session, h)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(MagicMock(), new_message=_msg("Stopp."))
    session.handles[-1].finish()                         # "Alles klar." fertig
    await h.on_say(_pkt("claude-1", {"text": "Neue Frage beantwortet.", "seq": 4}))
    await _settle(lambda: session.said[-1] == "Neue Frage beantwortet.")
    assert session.said[-1] == "Neue Frage beantwortet."
    session.handles[-1].finish()
    await _drain()
    assert (4, "spoken", None) in _states(room)


@pytest.mark.asyncio
async def test_question_is_no_stop_queue_keeps_playing():
    session, agent, room, h = _build()
    await _three_says(session, h)
    session.handles[0].finish("Der Fix ist gebaut und getestet.", interrupted=True)
    # Queue spielt zuerst; seit 22.10. keine StopResponse, Delta antwortet danach selbst
    await agent.on_user_turn_completed(MagicMock(), new_message=_msg("Ist das erledigt?"))
    await _settle(lambda: session.said[-1] == "Der Pull Request wartet auf deine Freigabe.")
    assert session.said[-1] == "Der Pull Request wartet auf deine Freigabe."
    await _drain()
    assert not any(s == "dropped" for _q, s, _r in _states(room))
    assert _pub(room, TOPIC_REVISE) == []


@pytest.mark.asyncio
async def test_lead_stop_drops_then_delta_answers_rest():
    session, agent, room, h = _build()
    await _three_says(session, h)
    # kein Raise: Queue leer, Delta beantwortet den Rest des Turns selbst
    await agent.on_user_turn_completed(
        MagicMock(), new_message=_msg("Erledigt, und wie wird morgen das Wetter?"))
    await asyncio.sleep(QUIET * 4)
    assert session.said == [LONG]                        # kein "Alles klar.", nichts nachgespielt
    await _drain()
    assert {q for q, s, _r in _states(room) if s == "dropped"} == {1, 2, 3}


@pytest.mark.asyncio
async def test_stop_with_empty_queue_is_normal_turn():
    session, agent, room, h = _build()
    await agent.on_user_turn_completed(MagicMock(), new_message=_msg("Passt."))  # kein Raise
    assert session.said == []
    assert _pub(room, TOPIC_REVISE) == []


@pytest.mark.asyncio
async def test_strict_stop_drops_without_ack():
    session, agent, room, h = _build(strict=True)
    await _three_says(session, h)
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(MagicMock(), new_message=_msg("reicht"))
    await asyncio.sleep(QUIET * 4)
    assert session.said == [LONG]
    await _drain()
    assert {q for q, s, _r in _states(room) if s == "dropped"} == {1, 2, 3}


@pytest.mark.asyncio
async def test_live_stop_from_transcript():
    """Live: Realtime-Turnerkennung ruft on_user_turn_completed nicht, darum über das
    Transkript (on_user_text)."""
    session, _agent, room, h = _build(live=True)
    await h.on_say(_pkt("claude-1", {"text": "Eins.", "seq": 1}))
    await h.on_say(_pkt("claude-1", {"text": "Zwei.", "seq": 2}))
    await h.on_user_text("Okay, hör auf.")
    await asyncio.sleep(QUIET * 4)
    assert len(session.said) == 1
    await _drain()
    assert {q for q, s, _r in _states(room) if s == "dropped"} == {1, 2}


# ── 3. Requeue-Grenze: höchstens einmal neu, dann dropped/stale ─────────────────────
@pytest.mark.asyncio
async def test_requeue_at_most_once_then_stale():
    """Echte Nutzersprache bricht ab: nie nachsprechen (Live-Bug 19.10. abends), Endzustand."""
    session, _agent, room, h = _build()
    await h.on_say(_pkt("claude-1", {"text": LONG, "seq": 1}))
    # echte Nutzersprache (Transkript, kein Echo der say)
    h.on_user_transcript(SimpleNamespace(transcript="Moment mal kurz", is_final=True))
    session.handles[0].finish("", interrupted=True)       # vor dem ersten Wort abgebrochen
    await asyncio.sleep(QUIET * 3)
    assert session.said == [LONG]                         # kein Nachsprechen
    await _drain()
    assert _states(room) == [(1, "queued", None), (1, "speaking", None), (1, "interrupted", "barge_in")]


@pytest.mark.asyncio
async def test_requeued_rest_spoken_to_end_is_spoken():
    # Positivkontrolle: einmal nachsprechen bleibt, läuft der Rest durch, ist er spoken
    session, _agent, room, h = _build()
    await h.on_say(_pkt("claude-1", {"text": LONG, "seq": 1}))
    session.handles[0].finish("Der Fix ist gebaut und getestet.", interrupted=True)
    await _settle(lambda: len(session.handles) >= 2)
    session.handles[1].finish()
    await _drain()
    assert _states(room)[-1] == (1, "spoken", None)


def test_bridge_forwards_reason() -> None:
    ev = revise_event({"text": "STOP", "unspoken": ["a"], "new": "", "reason": "user_stop"})
    assert ev["type"] == "revise" and ev["reason"] == "user_stop"


@pytest.mark.asyncio
async def test_stop_cuts_rest_that_already_replays():
    """Stille-Fenster vor dem Hook um: der Rest spielt schon wieder, Stopp bricht ihn ab."""
    session, agent, room, h = _build()
    await _three_says(session, h)
    session.handles[0].finish("Der Fix ist gebaut und getestet.", interrupted=True)
    await _drain()
    assert session.said[-1] == "Der Pull Request wartet auf deine Freigabe."
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(MagicMock(), new_message=_msg("Hör auf."))
    await _settle(lambda: len(session.said) >= 3)
    assert session.said[-1] == STOP_ACK and len(session.said) == 3
    assert session.handles[1].interrupted is True
    await _drain()
    assert {q for q, s, _r in _states(room) if s == "dropped"} == {1, 2, 3}
