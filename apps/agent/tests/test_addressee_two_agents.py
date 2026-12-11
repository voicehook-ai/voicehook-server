"""Wer ist gemeint? Zwei Agenten im Call (Produktentscheidung 20.10.2026, Claude Code + Copilot im Solo-Call):
"Agents wissen nicht, wann sie nicht zuständig sind". Der Worker bestimmt den Adressaten EINMAL
je Turn (addressing.resolve), jede Bridge-Session liest daraus addressed_to_you; Delta sagt beim
Weiterleiten, wer übernimmt."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent import addressing, bridge, delta_turn
from agent import lang as call_lang
from agent.addressing import AddressContext, label_aliases, resolve

CC, CP = "claude-bridge-1a2b", "copilot-bridge-3c4d"
AG = {CC: "Claude Code", CP: "Copilot"}


@pytest.fixture
def ctx():
    return AddressContext()


@pytest.mark.parametrize("text,want", [
    ("Copilot, du sollst rausgehen, es ist fertig.", [CP]),
    ("Claude Code, mach bitte den PR fertig.", [CC]),
    ("Cloud Code, mach bitte den PR fertig.", [CC]),          # STT: Claude -> Cloud
    ("Klaud Code: schau dir das an", [CC]),
    ("Claude, kannst du das deployen?", [CC]),                 # erstes Wort reicht
    ("kannst du das prüfen, Klaud?", [CC]),
    ("Co-Pilot, bist du fertig?", [CP]),                       # STT: Bindestrich
    ("Co Pilot bitte geh raus", [CP]),
    ("copy lot, raus jetzt", [CP]),
    ("Hey Kopilot, fertig?", [CP]),
    ("Claude Code und Copilot, hört mal zu.", [CC, CP]),
    ("ich glaube Copilot ist fertig", [CP]),                   # Erwähnung
])
def test_name_and_asr_variants(ctx, text, want):
    r = resolve(text, AG, ctx=ctx, now=0)
    assert r["ids"] == want, r
    assert r["by"] in ("name", "mention")


def test_cloud_mid_sentence_is_not_claude(ctx):
    """STT-Varianten nur in Anrede-Position: "in die Cloud" meint niemanden."""
    r = resolve("lad das bitte in die Cloud hoch", AG, ctx=ctx, now=0)
    assert r["by"] == "all" and set(r["ids"]) == {CC, CP}


def test_followup_goes_to_last_addressed_then_expires(ctx, monkeypatch):
    resolve("Copilot, du bist fertig.", AG, ctx=ctx, now=0)
    r = resolve("du sollst rausgehen, es ist fertig", AG, ctx=ctx, now=10)   # Inhaber's Fall
    assert r["ids"] == [CP] and r["by"] == "context" and r["to"] == ["Copilot"]
    r = resolve("und jetzt?", AG, ctx=ctx, now=10 + addressing.followup_s() + 50)
    assert r["by"] == "all" and set(r["ids"]) == {CC, CP}


def test_followup_to_last_speaker(ctx):
    ctx.spoke(CC, 5)
    r = resolve("mach weiter", AG, ctx=ctx, now=8)
    assert r["ids"] == [CC] and r["by"] == "context"


def test_nobody_named_no_context_is_all(ctx):
    r = resolve("wie sieht es aus?", AG, ctx=ctx, now=0)
    assert r["by"] == "all" and r["to"] == ["Claude Code", "Copilot"]


def test_human_addressed_no_agent(ctx):
    ctx.spoke(CC, 0)
    r = resolve("Anna, was meinst du?", AG, ["Anna"], ctx=ctx, now=1)
    assert r["ids"] == [] and r["by"] == "human" and r["to"] == ["Anna"]


def test_delta_question_no_agent_but_routed_task_goes_to_context(ctx):
    r = resolve("Delta, wie ist der Stand?", AG, ctx=ctx, now=0)
    assert r["ids"] == [] and r["delta"] and r["by"] == "delta"
    ctx.spoke(CP, 1)
    r = resolve("Delta, bau mir den Export", AG, ctx=ctx, now=2, routed=True)
    assert r["ids"] == [CP] and r["by"] == "context" and r["to"] == ["Delta", "Copilot"]


def test_shared_first_word_is_ambiguous():
    ag = {"a": "Claude Code", "b": "Claude Desktop"}
    r = resolve("Claude, mach mal", ag, ctx=AddressContext(), now=0)
    assert r["by"] == "all"                                    # nie raten
    assert resolve("Claude Desktop, mach mal", ag, ctx=AddressContext(), now=0)["ids"] == ["b"]


def test_label_aliases():
    assert "cloud code" in [a.lower() for a in label_aliases("Claude Code")]
    assert "co-pilot" in [a.lower() for a in label_aliases("Copilot")]


# ----- Bridge: jede Session liest ihr addressed_to_you aus der Worker-Entscheidung ---------

def _session(ident, label):
    room = SimpleNamespace(remote_participants={})
    return SimpleNamespace(identity=ident, label=label, room=room)


@pytest.mark.parametrize("ids,by,cc,cp", [
    ([CP], "name", False, True),
    ([CC], "context", True, False),
    ([CC, CP], "all", True, True),
    ([], "human", False, False),
])
def test_bridge_uses_worker_decision_for_every_agent(ids, by, cc, cp):
    payload = {"role": "user", "final": True, "text": "x", "addressed_ids": ids,
               "addressed_to": [AG[i] for i in ids], "addressed_by": by}
    a = bridge.address_fields(_session(CC, "Claude Code"), "x", payload=payload)
    b = bridge.address_fields(_session(CP, "Copilot"), "x", payload=payload)
    assert (a["addressed_to_you"], b["addressed_to_you"]) == (cc, cp)
    assert a["addressed_to"] == b["addressed_to"] and a["addressed_by"] == by


def test_bridge_routed_only_for_the_target():
    payload = {"addressed_ids": [CP], "addressed_to": ["Delta", "Copilot"], "addressed_by": "context",
               "routed_by_delta": True}
    assert bridge.address_fields(_session(CP, "Copilot"), "x", payload=payload)["routed_by_delta"] is True
    assert "routed_by_delta" not in bridge.address_fields(_session(CC, "Claude Code"), "x", payload=payload)


# ----- Delta sagt, wer übernimmt ------------------------------------------------------------

def test_route_line_names_the_agent():
    call_lang.set_current("de")
    addressing.CONTEXT.reset()
    import time
    addressing.CONTEXT.spoke(CP, time.monotonic())
    who = delta_turn.route_who(AG)
    assert who == "Copilot" and delta_turn.route_line(who) == "Copilot übernimmt das."
    assert delta_turn.route_who(AG, lead=CP, solo=True) is None          # Delta spricht als Copilot
    assert delta_turn.route_who({CC: "Claude Code"}) is None             # ein Agent: wie bisher
    assert delta_turn.route_line() == "Ich prüfe das gerade."
    call_lang.set_current("en")
    assert delta_turn.route_line("Copilot") == "Copilot is taking that."
    call_lang.set_current("de")
    addressing.CONTEXT.reset()
