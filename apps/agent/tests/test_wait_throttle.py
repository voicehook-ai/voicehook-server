"""Wartesatz-Drossel und Filter erfundener Handlungen (outfilter.py), Produktentscheidung 07.10.2026.

Live (Normal, Inhaber + Claude über die Bridge): Delta sagte ständig "Moment, Claude
schaut.", auch wenn nichts passierte, und erfand "Ich leite das an dein Team weiter".
Code entscheidet, kein Modellurteil:
- Wartesatz nur, wenn ein Operator den Turn bearbeitet (Aktivität/Status/say seit dem
  Nutzer-Turn oder er wartet in `next`), höchstens 1 je 20 s, nie zweimal ohne neuen
  Inhalt, nie auf Füllwörter oder Stopp.
- Erfundene Handlungen fallen satzweise weg, außer ein Operator hat sie per say gesagt.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import Agent, llm

from agent.core import is_wait_line
from agent.outfilter import SpeechFilter, WaitThrottle, invented_kinds, wait_allowed
from agent.relay import RelayAgent, build_relay_handlers
from agent.tests.test_say_queue import FakeSession
from agent.userstop import is_filler

CL = "claude-x"
WAIT = "Moment, Claude schaut."


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _pkt(payload: dict, who: str = CL):  # noqa: ANN202
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=who))


async def _setup(present: bool = True):  # noqa: ANN202
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {CL: SimpleNamespace(
        identity=CL, name=CL, attributes={"vh.role": "agent", "vh.name": "Claude"})}
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    clock = Clock()
    agent.wait_throttle = WaitThrottle(clock=clock)
    session = FakeSession()
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30)
    if present:
        await h.on_agent_presence(True, "Claude", operators=[CL])
    return agent, session, h, clock


async def _reply(agent, monkeypatch, user: str, *chunks: str) -> str:  # noqa: ANN001
    async def fake_llm_node(_agent, ctx, _tools, _ms):
        for c in chunks:
            yield c

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content=user)
    out = [c async for c in agent.llm_node(ctx, [], None)]
    return "".join(c if isinstance(c, str) else (c.delta.content or "") for c in out)


async def _until_said(session, timeout: float = 10.0) -> None:  # noqa: ANN001
    """Wartet, bis der Relay-Say angekommen ist (statt fester 0,4 s, CI unter Last 22.10.)."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not session.said:
        assert asyncio.get_running_loop().time() < deadline, "Operator-Say kam nicht an"
        await asyncio.sleep(0.01)


async def _new_turn(h, agent) -> None:  # noqa: ANN001
    """Nutzer spricht und beendet den Turn (wie livekit: speaking -> listening -> done)."""
    h.on_user_state("speaking")
    await asyncio.sleep(0.002)
    h.on_user_state("listening")
    agent.operator_turn_done()



# ===== Einheit: Drossel ================================================================
def test_throttle_once_per_20s_and_needs_new_content():
    c = Clock()
    t = WaitThrottle(clock=c)
    assert t.allowed()
    t.waited()
    assert not t.allowed()               # sofort danach: nein
    c.t += 25
    assert not t.allowed()               # 25 s, aber kein neuer Inhalt dazwischen: nein
    t.content()
    assert t.allowed()                   # neuer Inhalt + > 20 s: ja
    t.waited()
    c.t += 5
    t.content()
    assert not t.allowed()               # neuer Inhalt, aber erst 5 s: nein
    c.t += 15
    assert t.allowed()                   # 20 s erreicht


def test_wait_allowed_needs_handling_and_real_turn():
    t = WaitThrottle(clock=Clock())
    assert wait_allowed(t, True, "Ist der Fix schon live?")
    assert not wait_allowed(t, False, "Ist der Fix schon live?")   # niemand bearbeitet
    for filler in ("ähm", "Ja, okay.", "hm, gut", "Mhm.", "", "  "):
        assert is_filler(filler), filler
        assert not wait_allowed(t, True, filler), filler
    for stop in ("erledigt", "Stopp!", "Erledigt, wir machen morgen weiter."):
        assert not wait_allowed(t, True, stop), stop
    for real in ("Kannst du das?", "Ist das so?", "ja und was ist mit den Tests"):
        assert not is_filler(real), real


# ===== Einheit: Filter erfundener Handlungen ===========================================
INVENTED_DE_EN = [
    "Ich leite das an dein Team weiter.",
    "Alles klar, ich gebe das weiter.",
    "Das geht an dein Team.",
    "Ich schicke dir gleich eine Zusammenfassung.",
    "Ich melde mich, sobald ich mehr weiß.",
    "Ich sag Claude Bescheid.",
    "Ich lege dir ein Ticket an.",
    "Ich habe dir die E-Mail geschickt.",
    "Die Zusammenfassung lasse ich dir zukommen.",
    "Ich habe das notiert.",
    "I'll forward this to your team.",
    "I'll send you a summary.",
    "I'll get back to you shortly.",
    "I'll let Claude know.",
    "I've created a ticket for that.",
]
HARMLESS = [
    "Claude baut gerade den Fix.",
    "Claude hat die Mail an den Kunden geschickt.",   # Auskunft aus dem Board
    "Im Status steht gerade nichts.",
    "Sag Bescheid, wenn du noch was brauchst.",
    "Das Ticket 42 steht im Status als offen.",
    "Ich sehe im Status kein Ticket.",
    "Weitere Infos hat Claude gleich.",
    "Dein Team hat das gestern gebaut.",
    "The tests are green.",
    "I have no information on that.",
    "Moment, Claude schaut.",
]


@pytest.mark.parametrize("sentence", INVENTED_DE_EN)
def test_invented_detected(sentence):
    assert invented_kinds(sentence), sentence


@pytest.mark.parametrize("sentence", HARMLESS)
def test_harmless_passes(sentence):
    assert not invented_kinds(sentence), sentence


def _filter(said=(), allow=True):  # noqa: ANN001, ANN202
    t = WaitThrottle(clock=Clock())
    return SpeechFilter(allow_wait=lambda: allow, on_wait=t.waited, on_content=t.content,
                        operator_said=lambda: said)


def test_filter_sentence_across_chunks():
    f = _filter()
    out = f.feed("Der Fix ist live. Ich lei") + f.feed("te das an dein Te")
    out += f.feed("am weiter. Sonst noch") + f.feed(" was?") + f.flush()
    assert out == "Der Fix ist live. Sonst noch was?"
    assert f.dropped == ["Ich leite das an dein Team weiter."]


def test_filter_allows_what_operator_said():
    f = _filter(said=["Ich leite das an dein Team weiter, morgen kommt die Antwort."])
    assert f.feed("Ich leite das an dein Team weiter. ") == "Ich leite das an dein Team weiter. "
    # andere Art Handlung bleibt verboten
    assert f.feed("Ich schicke dir eine Mail. ") == ""


def test_filter_drops_wait_line_when_not_allowed():
    f = _filter(allow=False)
    assert f.feed(WAIT) + f.flush() == ""
    g = _filter(allow=True)
    assert g.feed(WAIT) + g.flush() == WAIT


# ===== End-to-end über RelayAgent + Handler ============================================
async def test_e2e_no_wait_when_nobody_handles(monkeypatch):
    agent, _s, h, _c = await _setup()
    await h.on_alive(_pkt({"alive": True, "idle_s": 45.0}))   # lebt, steckt aber nicht in next
    await _new_turn(h, agent)
    assert await _reply(agent, monkeypatch, "Ist der Fix live?", WAIT) == ""


async def test_e2e_no_wait_without_operator(monkeypatch):
    agent, _s, _h, _c = await _setup(present=False)
    assert await _reply(agent, monkeypatch, "Ist der Fix live?", WAIT) == ""


async def test_e2e_wait_when_operator_waits_in_next(monkeypatch):
    agent, _s, h, _c = await _setup()
    await h.on_alive(_pkt({"alive": True, "idle_s": 0.0}))    # Bridge: `next` läuft
    await _new_turn(h, agent)
    assert await _reply(agent, monkeypatch, "Ist der Fix live?", WAIT) == WAIT


async def test_e2e_activity_since_turn_counts_older_not(monkeypatch):
    agent, _s, h, _c = await _setup()
    await h.on_activity(_pkt({"lines": ["Tests laufen"]}))     # vor dem Turn
    await asyncio.sleep(0.002)
    await _new_turn(h, agent)
    assert await _reply(agent, monkeypatch, "Ist der Fix live?", WAIT) == ""
    await _new_turn(h, agent)
    await h.on_status(_pkt({"doing": "baut den Fix", "open": [], "done": []}))  # seit dem Turn
    assert await _reply(agent, monkeypatch, "Und jetzt?", WAIT) == WAIT


async def test_e2e_throttle_20s_and_new_content(monkeypatch):
    agent, session, h, clock = await _setup()
    await h.on_alive(_pkt({"alive": True, "idle_s": 0.0}))
    await _new_turn(h, agent)
    assert await _reply(agent, monkeypatch, "Ist der Fix live?", WAIT) == WAIT
    clock.t += 5
    await _new_turn(h, agent)
    assert await _reply(agent, monkeypatch, "Und die Tests?", WAIT) == ""      # < 20 s
    clock.t += 30
    await _new_turn(h, agent)
    assert await _reply(agent, monkeypatch, "Und die Doku?", WAIT) == ""       # kein Inhalt dazwischen
    await h.on_say(_pkt({"text": "Der Fix ist gebaut.", "seq": 1}))           # neuer Inhalt
    await _until_said(session)
    # Die say ist ausgesprochen (wie livekit nach der Wiedergabe). Ohne das hing sie 2x 10 s
    # im No-Audio-Wächter, das Delta-Gate wartete mit, und das Ergebnis der letzten Zeile hing
    # davon ab, ob das Lebenszeichen nach echten 20 s schon veraltet war (CI-Wackler 22.10.).
    session.handles[-1].finish()
    await h.on_alive(_pkt({"alive": True, "idle_s": 0.0}))
    await _new_turn(h, agent)
    # Operator hat eben gesprochen: seit 22.10. kein Schweigen mehr, neuer Inhalt -> Wartesatz
    # erlaubt (auf main: "")
    second = await _reply(agent, monkeypatch, "Und deployt?", WAIT)
    # Produktentscheidung 09.12.: nie zweimal derselbe Wartesatz hintereinander (varied_wait_line)
    assert is_wait_line(second) and "Claude" in second and second != WAIT
    clock.t += 25
    await _new_turn(h, agent)
    assert await _reply(agent, monkeypatch, "Und noch was?", WAIT) == ""   # 25 s, aber kein Inhalt
    # Deltas eigene echte Antwort zählt auch als Inhalt
    await _new_turn(h, agent)
    assert await _reply(agent, monkeypatch, "Was steht im Status?", "Claude baut den Fix.") \
        == "Claude baut den Fix."
    await _new_turn(h, agent)
    third = await _reply(agent, monkeypatch, "Und dann?", WAIT)   # Inhalt + >= 20 s: ja
    assert is_wait_line(third) and "Claude" in third and third != second


async def test_e2e_no_wait_on_filler_or_stop(monkeypatch):
    agent, _s, h, _c = await _setup()
    await h.on_alive(_pkt({"alive": True, "idle_s": 0.0}))
    for text in ("ähm ja", "okay", "stopp", "Erledigt, wir machen morgen weiter."):
        await _new_turn(h, agent)
        assert await _reply(agent, monkeypatch, text, WAIT) == "", text


async def test_e2e_answer_from_status_still_spoken(monkeypatch):
    agent, _s, h, _c = await _setup()
    await _new_turn(h, agent)
    out = await _reply(agent, monkeypatch, "Was macht Claude?", "Claude baut ", "gerade den Fix.")
    assert out == "Claude baut gerade den Fix."


async def test_e2e_invented_handoff_removed(monkeypatch):
    agent, _s, h, _c = await _setup()
    await _new_turn(h, agent)
    out = await _reply(agent, monkeypatch, "Kannst du das klären?",
                       "Klar. Ich leite das ", "an dein Team weiter. Claude ", "hat den Stand.")
    assert out == "Klar. Claude hat den Stand."


async def test_e2e_invented_allowed_after_operator_said_it(monkeypatch):
    agent, session, h, _c = await _setup()
    await h.on_say(_pkt({"text": "Ich leite das an dein Team weiter.", "seq": 1}))
    await _until_said(session)
    await _new_turn(h, agent)
    out = await _reply(agent, monkeypatch, "Was hat Claude gesagt?",
                       "Claude sagte: Ich leite das an dein Team weiter.")
    assert out == "Claude sagte: Ich leite das an dein Team weiter."


# ===== P0 10.10. (8GSV): Delta direkt angesprochen -> nie nur ein Wartesatz ==============

@pytest.mark.parametrize("user", ["Delta, bist du noch da?", "Data, was macht Claude gerade?"])
async def test_delta_addressed_wait_first_line_rest_is_spoken(monkeypatch, user):
    """Modell beginnt mit einem Wartesatz, danach die eigentliche Antwort: der Wartesatz
    fällt weg, der Rest wird gesprochen (vorher: Wartesatz verworfen, FirstLine kappte
    danach, Antwort leer)."""
    agent, session, h, _clock = await _setup()
    await h.on_say(_pkt({"text": "Ich baue gerade den Fix.", "seq": 1}))   # Operator spricht gerade
    await _new_turn(h, agent)
    out = await _reply(agent, monkeypatch, user, WAIT + "\n", "Claude baut gerade den Fix, ETA zwei Minuten.")
    assert "Moment" not in out
    assert out.strip() == "Claude baut gerade den Fix, ETA zwei Minuten."


async def test_not_addressed_wait_behaviour_unchanged(monkeypatch):
    agent, session, h, _clock = await _setup()
    await _new_turn(h, agent)
    out = await _reply(agent, monkeypatch, "Wie weit ist Claude?", WAIT + "\n", "Noch etwas.")
    assert "Noch etwas" not in out                                      # Kontrolle: wie bisher gekappt
