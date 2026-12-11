"""Agentensatz nie als Nutzer-Turn lesbar (Live-Bug 10.11.2026, Call drift-flux-nova-W9NN).

Ilka trat bei, ihre Beitrittsansage verfiel ungesprochen. Ihre Sätze landeten als user-Turn
"[Ilka] ..." im Kontext; der Google-Formatierer legt aufeinanderfolgende user-Items zu EINEM
Gemini-Turn zusammen, Ilka' Satz und die Frage des Menschen lasen sich wie ein Sprecher. Delta
fragte den Menschen "Worum geht es bei dir heute?" und nannte Inhaber später "Ilka".

Messung (AGT-R36): Replay der Sequenz durch den echten llm_node und den echten Gemini-Formatierer
(livekit _provider_format.google). Vorher: Gemini-Turn "[Ilka] ...\\nWarum nennst du mich Ilka?"
ohne Kennung der Person. Nachher: Ilka als Agent markiert, "Die Person im Call:" davor.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import Agent, llm
from livekit.agents.llm._provider_format import google as gfmt

from agent import lang as call_lang
from agent.core import MARK_SYSTEM, mark_agent_items
from agent.participants import join_event
from agent.relay import DEFAULT_PERSONA, RelayAgent, build_relay_handlers

ILKA = "Hallo, hier ist Ilka. Ich kümmere mich um die Lead-Pause."
ASK = "Warum nennst du mich Ilka?"


def _pkt(payload: dict):
    return SimpleNamespace(data=json.dumps(payload).encode())


async def _replay(monkeypatch, user: str | None) -> list:
    agent = RelayAgent(instructions=DEFAULT_PERSONA, speakers=None)
    agent.update_instructions = AsyncMock()
    session = MagicMock()
    session.say = MagicMock(return_value=None)
    h = build_relay_handlers(session, agent)
    await h.on_agent_presence(True, "Ilka", user)
    await h.on_say(_pkt({"text": ILKA}))
    seen = {}

    async def fake_llm_node(_agent, ctx, _tools, _ms):
        seen["items"] = list(ctx.items)
        yield "ok"

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="assistant", content=ILKA)   # Ilka via operator.say
    ctx.add_message(role="user", content=ASK)         # der Mensch
    [c async for c in agent.llm_node(ctx, [], None)]
    return seen["items"]


def _gemini_user_turn(items: list) -> str:
    """Der Gemini-Turn, in dem Ilka' Satz steht (so, wie das Modell ihn bekommt)."""
    msgs = [i for i in items if getattr(i, "type", None) == "message" and i.role in ("user", "assistant")]
    turns, _ = gfmt.to_chat_ctx(llm.ChatContext(items=msgs), inject_dummy_user_message=False)
    return next("\n".join(p["text"] for p in t["parts"]) for t in turns
                if any(ILKA in p.get("text", "") for p in t["parts"]))


@pytest.mark.asyncio
async def test_drift_flux_replay_agent_and_person_separate(monkeypatch):
    turn = _gemini_user_turn(await _replay(monkeypatch, "Inhaber"))
    # eine Gemini-Nachricht (zusammengelegt), aber zwei klar getrennte Sprecher; kein vh.user im Kontext
    assert turn == (f"[Ilka] (Agent, nicht die Person im Call) {ILKA}\n"
                    f"Die Person im Call: {ASK}")


def _gemini_turns(ctx: llm.ChatContext) -> list:
    out = mark_agent_items(list(ctx.items), [ILKA], "Ilka")
    turns, _ = gfmt.to_chat_ctx(llm.ChatContext(items=out), inject_dummy_user_message=False)
    return [(t["role"], [p["text"] for p in t["parts"]]) for t in turns]


def test_join_event_after_agent_no_label_and_keeps_state():
    """Review #943: Beitritt/Abgang sind user-Items "[System] ..."; direkt nach einem Agentensatz
    bekommen sie keine Kennung, und der Menschensatz danach (selber Gemini-Turn) behält sie."""
    ev = join_event("Max", "guest")
    assert ev.startswith(MARK_SYSTEM)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="assistant", content=ILKA)
    ctx.add_message(role="user", content=ev)
    ctx.add_message(role="user", content=ASK)
    assert _gemini_turns(ctx) == [("user", [f"[Ilka] (Agent, nicht die Person im Call) {ILKA}", ev,
                                            f"Die Person im Call: {ASK}"])]


def test_mid_conversation_system_item_keeps_state():
    """Review #943: convert_mid_conversation_instructions macht ein system-Item mitten im Verlauf zum
    user-Item, der Gemini-Turn läuft weiter; der Menschensatz danach braucht die Kennung trotzdem."""
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="system", content="Du bist Delta.")             # Präambel
    ctx.add_message(role="assistant", content=ILKA)
    ctx.add_message(role="system", content="Kurz antworten.")            # mitten im Verlauf
    ctx.add_message(role="user", content=ASK)
    turns = _gemini_turns(ctx)
    assert len(turns) == 1 and turns[0][0] == "user"
    parts = turns[0][1]
    assert parts[0] == f"[Ilka] (Agent, nicht die Person im Call) {ILKA}"
    assert "Kurz antworten." in parts[1] and not parts[1].startswith("Die Person")
    assert parts[2] == f"Die Person im Call: {ASK}"


def test_old_format_merged_speakers_negative_control():
    """Negativkontrolle: ohne Kennung (alter Stand) steht die Frage unmarkiert hinter "[Ilka]"."""
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content=f"[Ilka] {ILKA}")
    ctx.add_message(role="user", content=ASK)
    turns, _ = gfmt.to_chat_ctx(ctx, inject_dummy_user_message=False)
    assert len(turns) == 1 and [p["text"] for p in turns[0]["parts"]] == [f"[Ilka] {ILKA}", ASK]


def test_only_turns_after_agent_get_label():
    """Positivkontrolle: Menschensätze ohne Agentensatz im selben Turn bleiben wörtlich (Cache-Präfix)."""
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content="Hallo Delta.")
    ctx.add_message(role="assistant", content="Hallo, worum geht es?")   # Deltas eigener Satz
    ctx.add_message(role="assistant", content=ILKA)
    ctx.add_message(role="user", content=ASK)
    ctx.add_message(role="user", content="Ich bin Inhaber.")
    ctx.add_message(role="assistant", content="Verstanden, Inhaber.")
    ctx.add_message(role="user", content="Gut.")
    out = mark_agent_items(list(ctx.items), [ILKA], "Ilka")
    assert [(i.role, i.text_content) for i in out] == [
        ("user", "Hallo Delta."),
        ("assistant", "Hallo, worum geht es?"),
        ("user", f"[Ilka] (Agent, nicht die Person im Call) {ILKA}"),
        ("user", f"Die Person im Call: {ASK}"),
        ("user", "Die Person im Call: Ich bin Inhaber."),   # selber Gemini-Turn
        ("assistant", "Verstanden, Inhaber."),
        ("user", "Gut."),
    ]
    assert ctx.items[3].text_content == ASK   # gespeicherter Verlauf unverändert


def test_english_labels(monkeypatch):
    monkeypatch.setattr(call_lang, "_current", call_lang.EN)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="assistant", content=ILKA)
    ctx.add_message(role="user", content=ASK)
    out = mark_agent_items(list(ctx.items), [ILKA], "Ilka")
    assert out[0].text_content == f"[Ilka] (agent, not the person in the call) {ILKA}"
    assert out[1].text_content == f"The person in the call: {ASK}"
