"""Wartesatz bei mehreren Operatoren (Live-Bug 06.10.2026, Raum quartz-calm-pulse-Y2JB).

Claude per CLI, OpenCode per Bridge später beigetreten: Delta sagte bei JEDEM Nutzer-Turn
"Moment, Opencode schaut.", auch wenn Olli Claude ansprach (Name = zuletzt beigetretener
Agent, worker.operator_agent_name). Regel: beim Namen genannt > zuletzt mit dem Nutzer
gesprochen > neutral "Moment, ich frage nach."; bei genau einem Agenten wie bisher.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import Agent, llm

from agent.core import (
    NEUTRAL_WAIT_LINE,
    FirstLine,
    addressed_operators,
    is_wait_line,
    turn_wait_line,
)
from agent.outfilter import WaitThrottle
from agent.relay import WAIT_HINT_ID, RelayAgent, build_relay_handlers
from agent.tests.test_say_queue import FakeSession

CL, OC = "claude-x", "opencode-y"
NAMES = ["Claude", "Opencode"]


# ----- Wer ist gemeint (core.turn_wait_line) -----------------------------------------
@pytest.mark.parametrize("text,want", [
    ("Claude, wie weit bist du?", "Claude"),
    ("claude mach mal weiter", "Claude"),
    ("Cloud, wie weit bist du?", "Claude"),             # STT-Hörfehler
    ("Was sagt Open Code dazu?", "Opencode"),
    ("open-code, bitte prüfen", "Opencode"),
    ("OPENCODE?", "Opencode"),
    ("Hat Claudes Fix geklappt?", "Claude"),
])
def test_named_operator_wins(text, want):
    line, who = turn_wait_line(text, NAMES, last="Opencode" if want == "Claude" else "Claude")
    assert (line, who) == (f"Moment, {want} schaut.", want)


def test_unnamed_turn_goes_to_last_speaker():
    assert turn_wait_line("Und wie lange dauert das?", NAMES, "Claude") == \
        ("Moment, Claude schaut.", "Claude")


@pytest.mark.parametrize("text,last", [
    ("Und wie lange dauert das?", None),                 # niemand hat gesprochen
    ("Und wie lange dauert das?", "DeepSeek"),           # Letzter ist nicht mehr im Raum
    ("Claude und Opencode, wer macht das?", "Claude"),   # beide genannt
])
def test_ambiguous_is_neutral(text, last):
    assert turn_wait_line(text, NAMES, last) == (NEUTRAL_WAIT_LINE, None)


def test_single_operator_as_before():
    assert turn_wait_line("Opencode?", ["Claude"], None) == ("Moment, Claude schaut.", "Claude")


def test_no_false_mentions():
    assert addressed_operators("Das Cloudflare-Deploy und der Code", NAMES) == []


# ----- FirstLine erzwingt den Wartesatz ----------------------------------------------
@pytest.mark.parametrize("pieces,want", [
    (["Moment, Opencode schaut."], "Moment, Claude schaut."),
    (["Mom", "ent, Open", "code schaut.\nNoch was."], "Moment, Claude schaut."),
    (["Ich frag Opencode kurz."], "Moment, Claude schaut."),
    (["Claude baut gerade den Login.\n", "Offen: Tests."],
     "Claude baut gerade den Login. Offen: Tests."),                     # echte Antwort bleibt
    (["Moment, das steht im Status: der Login ist fertig und die Tests laufen."],
     "Moment, das steht im Status: der Login ist fertig und die Tests laufen."),
    (["[Opencode] Ich bin dran."], "Moment, Claude schaut."),          # spricht als Agent
])
def test_first_line_swaps_wait_line(pieces, want):
    f = FirstLine("[Opencode]", "Moment, Claude schaut.", wait="Moment, Claude schaut.")
    assert "".join(f.feed(p) for p in pieces) + f.flush() == want


# ----- Ende zu Ende im Normal-Modus (relay) ------------------------------------------
def _op(identity: str, name: str):  # noqa: ANN202
    return SimpleNamespace(identity=identity, name=identity,
                           attributes={"vh.role": "agent", "vh.name": name})


def _pkt(who: str, payload: dict):  # noqa: ANN202
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=who))


async def _two_ops():  # noqa: ANN202
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {CL: _op(CL, "Claude"), OC: _op(OC, "Opencode")}
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    session = FakeSession()
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30)
    # wie worker._sync_role: Name = zuletzt beigetretener Agent (Opencode)
    await h.on_agent_presence(True, "Opencode", operators=[CL, OC])
    return agent, session, h


async def _reply(agent, monkeypatch, user: str, model_says: str):  # noqa: ANN001, ANN202
    seen = {}

    async def fake_llm_node(_agent, ctx, _tools, _ms):
        seen["items"] = list(ctx.items)
        yield model_says

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    # Hier geht es um den Namen im Wartesatz; die Drossel (wer bearbeitet, 20 s, neuer
    # Inhalt) prüft test_wait_throttle.py. Beide Agenten bearbeiten, Drossel frisch.
    agent.operator_handling = lambda: True
    agent.wait_throttle = WaitThrottle()
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content=user)
    out = "".join([c async for c in agent.llm_node(ctx, [], None)])
    # Delta-Gate (Operator sprach gerade): kein LLM-Aufruf, der Wartesatz kommt direkt
    hint = [i.text_content for i in seen.get("items", []) if getattr(i, "id", None) == WAIT_HINT_ID]
    return out, hint


async def test_e2e_named_claude_not_last_joined(monkeypatch):
    agent, _s, _h = await _two_ops()
    out, hint = await _reply(agent, monkeypatch, "Claude, ist der Fix live?",
                             "Moment, Opencode schaut.")
    assert out == "Moment, Claude schaut."
    assert hint and '"Moment, Claude schaut."' in hint[0]


async def test_e2e_last_speaker_then_follow_up(monkeypatch):
    agent, session, h = await _two_ops()
    await h.on_say(_pkt(CL, {"text": "Der Fix ist gebaut.", "seq": 1}))
    for _ in range(20):
        await asyncio.sleep(0.02)
        if session.said:
            break
    assert session.said == ["Der Fix ist gebaut."]
    out, _ = await _reply(agent, monkeypatch, "Und wann ist er live?", "Moment, Opencode schaut.")
    # Claude hat eben gesprochen: seit 22.10. kein Schweigen mehr, Delta antwortet (hier: Wartesatz
    # mit dem laufenden Gesprächspartner Claude, auf main: "")
    assert out == "Moment, Claude schaut."
    # Nutzer spricht Open Code an: ab jetzt laufender Gesprächspartner
    out, _ = await _reply(agent, monkeypatch, "Open Code, was machst du gerade?",
                          "Moment, Claude schaut.")
    # nur llm_node: der Wartesatz nennt jetzt Opencode (im echten Ablauf schweigt Delta hier schon
    # in on_user_turn_completed, Agent beim Namen angesprochen, test_delta_gate_address)
    # Produktentscheidung 09.12.: nie zweimal derselbe Wartesatz hintereinander (varied_wait_line), der Name stimmt weiter
    assert "Opencode" in out and is_wait_line(out) and out != "Moment, Claude schaut."
    prev = out
    out, _ = await _reply(agent, monkeypatch, "Und wie lange noch?", "Moment, Claude schaut.")
    assert "Opencode" in out and is_wait_line(out) and out != prev   # Folge-Turn: laufender Gesprächspartner
    assert agent.last_operator == "Opencode"


async def test_e2e_unclear_is_neutral(monkeypatch):
    agent, _s, _h = await _two_ops()
    out, hint = await _reply(agent, monkeypatch, "Wie weit seid ihr?", "Moment, Opencode schaut.")
    assert out == NEUTRAL_WAIT_LINE
    assert hint and NEUTRAL_WAIT_LINE in hint[0]


async def test_e2e_single_operator_unchanged(monkeypatch):
    agent, _s, h = await _two_ops()
    await h.on_agent_presence(True, "Claude", operators=[CL])
    out, hint = await _reply(agent, monkeypatch, "Opencode?", "Moment, Claude schaut.")
    assert out == "Moment, Claude schaut." and hint == []


# ----- Verlauf: jede Agenten-Zeile mit dem Namen des echten Sprechers ----------------
async def _spoken(session, n: int) -> None:  # noqa: ANN001
    for _ in range(50):
        await asyncio.sleep(0.02)
        for x in session.handles:
            if not x.done():
                x.finish()
        if len(session.said) >= n and all(x.done() for x in session.handles):
            return


async def test_history_marks_each_line_with_real_speaker(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_DELTA_OPERATOR_WAIT_S", "0")  # Kontext prüfen, nicht das Warten
    agent, session, h = await _two_ops()          # agent_name = Opencode (zuletzt beigetreten)
    claude, opencode = "Der Fix ist gebaut.", "Ich prüfe die Tests."
    await h.on_say(_pkt(CL, {"text": claude, "seq": 1}))
    await h.on_say(_pkt(OC, {"text": opencode, "seq": 1}))
    await _spoken(session, 2)
    assert session.said == [claude, opencode]
    seen = {}

    async def fake_llm_node(_agent, ctx, _tools, _ms):
        seen["items"] = list(ctx.items)
        yield "ok"

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content="Wie weit seid ihr?")
    ctx.add_message(role="assistant", content=claude)
    ctx.add_message(role="assistant", content=opencode)
    ctx.add_message(role="user", content="Und jetzt?")
    [c async for c in agent.llm_node(ctx, [], None)]
    convo = [i.text_content for i in seen["items"] if i.role in ("user", "assistant")]
    note = "(Agent, nicht die Person im Call)"   # Agent/Person getrennt (Live-Bug 10.11.)
    assert convo == ["Wie weit seid ihr?", f"[Claude] {note} {claude}", f"[Opencode] {note} {opencode}",
                     "Die Person im Call: Und jetzt?"]
    # Zusammenfassung (history.who) nennt ebenfalls den echten Sprecher
    assert agent.history.who(ctx.items[1]) == "[Claude]"
    assert agent.history.who(ctx.items[2]) == "[Opencode]"
