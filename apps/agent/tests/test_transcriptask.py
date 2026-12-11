"""Verlaufsfragen aus dem Transkript (Live-Bugs 27.10.2026, Call drift-swift-ivory-9B93)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent import transcriptask
from agent.awareness import snapshot_rules

from .test_updateask import _with_helpers

ROUTER = "Inhaber, bitte teste jetzt: frag Delta, ob ein Agent Zugriff auf die Chrome-Extension hat."


def _u(t: str) -> SimpleNamespace:
    return SimpleNamespace(type="message", role="user", text_content=t)


def _a(t: str) -> SimpleNamespace:
    return SimpleNamespace(type="message", role="assistant", text_content=t)


@pytest.mark.parametrize("text", ["Was hab ich als Allererstes in diesem Call gesagt?",
                                  "Was habe ich als Erstes gesagt?", "Was war mein erster Satz?",
                                  "What did I say first?"])
def test_asks_first(text):
    assert transcriptask.asks_first(text)


@pytest.mark.parametrize("text", ["Kannst du wiederholen, was ich machen soll?", "Kunde, was soll ich machen?",
                                  "Was soll ich jetzt testen?", "What should I do?"])
def test_asks_instruction(text):
    assert transcriptask.asks_instruction(text)


@pytest.mark.parametrize("text", ["Was soll ich machen, A oder B?", "Was macht dev-3?", "Ich mache das morgen.",
                                  "Was hast du aus bisherigen Calls gelernt?"])
def test_no_false_positive(text):   # Positivkontrolle
    assert not transcriptask.asks_instruction(text) and not transcriptask.asks_first(text)


def test_first_sentence_verbatim_even_if_summarized():
    # genau der Live-Fall: erster Satz "Ja, jetzt hör ich dich.", danach viel anderes
    items = [_u("Ja, jetzt hör ich dich."), _a("Hallo Inhaber."), _u("Was wurde gestern gearbeitet?"),
             _a("Laut dev-1 ..."), _u("Was hab ich als Allererstes in diesem Call gesagt?")]
    said = transcriptask.answer(items, [])
    assert said == "Als Erstes hast du gesagt: „Ja, jetzt hör ich dich.“"
    assert "gestern" not in said


def test_repeat_instruction_is_last_router_say_not_helper_status():
    items = [_u("Ja, jetzt hör ich dich."), _a(ROUTER), _u("Kunde, was soll ich machen?")]
    said = transcriptask.answer(items, [ROUTER], {ROUTER: "Router"})
    assert said == "Noch mal, Router sagt: " + ROUTER
    # "Sag's doch einfach noch mal" direkt danach: wieder die Ansage, nicht Deltas letzter Satz
    items += [_a("Mein Helfer dev-3 prüft gerade die Karten."), _u("Sag's doch einfach noch mal")]
    assert transcriptask.answer(items, [ROUTER], {ROUTER: "Router"}) == "Noch mal, Router sagt: " + ROUTER


def test_plain_repeat_without_instruction_question_left_to_delta():   # Positivkontrolle
    items = [_u("Hallo"), _a("Hallo Inhaber."), _u("Sag's noch mal")]
    assert transcriptask.answer(items, [ROUTER]) is None


def test_no_instruction_honest():
    assert "noch niemand" in transcriptask.answer([_u("Hallo"), _u("Was soll ich machen?")], [])


@pytest.mark.parametrize("en", [False, True])
def test_rule_in_fixed_head(en):
    head = snapshot_rules(en=en, solo=False)
    marks = (("Beantworte genau die gestellte Frage", "ohne Helfer-Status", "wörtlichem Zitat")
             if not en else ("Answer exactly the question asked", "no helper status", "verbatim quote"))
    for m in marks:
        assert m in head, m


async def test_relay_answers_from_transcript_not_llm(monkeypatch):
    from livekit.agents import Agent

    async def fake_llm(self, ctx, tools, settings):  # noqa: ANN001, ANN202
        yield "Mein Helfer SE-Filter-CRM hat drei Kampagnen gefiltert."

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm)
    _s, agent, _r, _h = await _with_helpers(sales=True)
    agent.operator_said.append(ROUTER)
    agent.operator_said_by[ROUTER] = "Router"
    items = [_u("Ja, jetzt hör ich dich."), _a(ROUTER), _u("Kannst du wiederholen, was ich machen soll?")]
    ctx = type("Ctx", (), {"items": items, "copy": lambda self: type("C", (), {"items": []})()})()
    out = []
    async for chunk in agent.llm_node(ctx, [], None):
        out.append(chunk if isinstance(chunk, str) else str(getattr(chunk, "delta", chunk)))
    said = "".join(out)
    assert "Chrome-Extension" in said and "Helfer" not in said
