"""Delta antwortet auf jeden Menschen-Turn (Produktentscheidung 22.10.2026, "Was habt ihr dem gestern für
einen Maulkorb verpasst?").

Live-Beleg Raum orbit-prime-brisk-57DM: 12 Menschen-Turns, nur 1 enthielt "Delta", nur dort
antwortete er. Die übrigen liefen als by=all bzw. by=context an den einzigen Agenten (eine
MCP-Bridge, die nach ihrem Zug nicht mehr lauscht), dazu 3x "[delta-gate] Operator aktiv
(say_vor_Ns): Delta schweigt". Code entscheidet:
  1. Delta schweigt nur, wenn der Turn einen Agenten oder den Router beim Namen bzw. per Rolle
     anspricht (by=name, role) oder ihn in einer Aussage erwähnt (by=mention). Eine Frage, die
     einen Agenten nur erwähnt ("Ist Claude fertig?"), beantwortet Delta selbst.
  2. Kein Zeitfenster-Schweigen nach einer Operator-say; Delta wartet nur, solange eine say
     gerade gesprochen wird bzw. in der Queue wartet (test_delta_no_repeat).
  3. Dedupe (selfcheck.repeats_peer): nur fast wörtliche Wiederholung EINER fremden Aussage fällt.
  4. Kontextregel: antwortet ein Agent gerade selbst, ergänzt Delta nur Mehrwert.
  5. Gezieltes Wecken: jeder Nutzer-Final trägt "wake" (scope/ids/helper) für die CLI.
Jeder Fall mit Positivkontrolle. Synthetische Texte, keine Transkript-Inhalte.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from livekit.agents import StopResponse

from agent import awareness, bridge, relay
from agent import lang as call_lang
from agent.addressing import AddressContext, named_agents, resolve, wake_fields
from agent.outfilter import SpeechFilter
from agent.selfcheck import PEER_SIMILAR, peer_similar, repeats_peer
from agent.tests.test_address_priority import CL, DS, _Msg, _part, _world

CC, CP = "claude-bridge-1a2b", "copilot-bridge-3c4d"
AG = {CC: "Claude Code", CP: "Copilot"}


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")
    monkeypatch.delenv("VOICEHOOK_DELTA_PEER_WINDOW_S", raising=False)
    monkeypatch.delenv("VOICEHOOK_DELTA_PEER_SIMILAR", raising=False)


def _one_agent():
    session, agent, room, h = _world()
    room.remote_participants = {CL: _part(CL, "VH-Promo"), "gast-1": _part("gast-1", human_name="Inhaber")}
    return session, agent, room, h


async def _stopped(agent, text: str) -> bool:  # noqa: ANN001
    agent.on_delta_addressed = lambda _t: False
    try:
        await agent.on_user_turn_completed(None, _Msg(text))
    except StopResponse:
        return True
    return False


# ===== 1. Nur Anrede bzw. Erwähnung in einer Aussage lässt Delta schweigen ==================
@pytest.mark.parametrize("text", [
    "Wie ist der Stand?", "Was ist offen?", "Und dann?", "Okay, und die Kunden?",
])
async def test_unaddressed_turn_single_agent_delta_answers(text: str, caplog) -> None:  # noqa: ANN001
    """by=all mit einem Agenten (Live-Beleg): Delta antwortet selbst, keine StopResponse."""
    _s, agent, _r, _h = _one_agent()
    caplog.set_level(logging.INFO)
    assert not await _stopped(agent, text)
    assert "Delta schweigt" not in caplog.text


@pytest.mark.parametrize("text,by", [
    ("Router, siehst du Deltas Output?", "role"),
    ("VH-Promo, mach den PR fertig.", "name"),
    ("ich glaube VH-Promo ist fertig", "mention"),
])
async def test_agent_addressed_delta_silent(text: str, by: str, caplog) -> None:  # noqa: ANN001
    _s, agent, _r, _h = _one_agent()
    caplog.set_level(logging.INFO)
    assert await _stopped(agent, text)
    assert f"Agent angesprochen (by={by}): Delta schweigt" in caplog.text


@pytest.mark.parametrize("text", ["Ist VH-Promo schon fertig?", "Was macht VH-Promo gerade?",
                                  "Wie ist der Stand bei VH-Promo"])
async def test_question_mentioning_agent_delta_answers(text: str) -> None:
    """Frage, die einen Agenten nur erwähnt: Delta antwortet aus dem Kontext."""
    _s, agent, _r, _h = _one_agent()
    assert not await _stopped(agent, text)


async def test_mention_two_agents_statement_silent_question_answers() -> None:
    _s, agent, _r, _h = _world()
    assert await _stopped(agent, "ich glaube DeepSeek ist fertig")
    assert not await _stopped(agent, "Ist DeepSeek fertig?")
    assert not await _stopped(agent, "Wie weit seid ihr?")          # niemand genannt (by=all)


def test_named_agents_no_side_effect_on_followup_context() -> None:
    ctx = AddressContext()
    assert named_agents("ich glaube Copilot ist fertig", AG) == {"ids": [CP], "by": "mention"}
    assert named_agents("Cloud Code, mach weiter", AG) == {"ids": [CC], "by": "name"}
    assert named_agents("Wie weit seid ihr?", AG) == {"ids": [], "by": None}
    assert ctx.ids == []                                              # kein Folge-Kontext gesetzt
    assert resolve("ich glaube Copilot ist fertig", AG, ctx=ctx, now=0)["by"] == "mention"   # unverändert


async def test_followup_context_turn_delta_answers() -> None:
    """by=context (Folge-Kontext nach einer Anrede): Delta antwortet selbst."""
    _s, agent, _r, _h = _world()
    assert await _stopped(agent, "Claude, wie ist der Stand?")       # Anrede: Delta schweigt
    assert not await _stopped(agent, "Und wie lange dauert das noch?")


async def test_queue_waiting_no_stop_response(caplog) -> None:  # noqa: ANN001
    """Wartende Operator-say: früher "Queue hat Vorrang, keine eigene Antwort" (StopResponse),
    jetzt spielt die Queue zuerst und Delta antwortet danach."""
    from agent.tests.test_multi_operator import _pkt

    _s, agent, _r, h = _world()
    caplog.set_level(logging.INFO)
    await h.on_say(_pkt(DS, {"text": "DeepSeek redet.", "seq": 1}))
    await h.on_say(_pkt(DS, {"text": "DeepSeek zwei.", "seq": 2}))
    assert not await _stopped(agent, "Und was jetzt?")
    assert "Queue hat Vorrang" not in caplog.text


# ===== 2. Operator-Gate: nur noch Warten, nie Schweigen =====================================
def test_operator_gate_reason_passed_through_no_window() -> None:
    agent = relay.RelayAgent(instructions="x", speakers=None)
    agent.operator_active = lambda: None
    assert agent._operator_gate([]) is None
    assert not hasattr(relay, "OPERATOR_RECENT_S_DEFAULT")            # 20-s-Fenster entfernt


# ===== 3. Dedupe nur bei fast wörtlicher Wiederholung EINER Aussage =========================
ROUTER = "Calendly läuft wieder."


def _filter(peer: list[str]) -> SpeechFilter:
    return SpeechFilter(allow_wait=lambda: True, on_wait=lambda: None, on_content=lambda: None,
                        allow_route=lambda: False, solo=lambda: False, prompt_texts=lambda: (),
                        peer_repeats=lambda s: repeats_peer(s, peer))


def _run(f: SpeechFilter, text: str) -> str:
    return (f.feed(text + " ") + f.flush()).strip()


def test_pflicht_calendly_router_said_delta_adds_value() -> None:
    out = _run(_filter([ROUTER]), "Calendly läuft wieder. 4 Kunden grün, einer abgelaufen.")
    assert out == "4 Kunden grün, einer abgelaufen."
    assert _run(_filter([ROUTER]), "4 Kunden grün, einer abgelaufen.") == "4 Kunden grün, einer abgelaufen."


def test_spread_over_two_peer_texts_is_no_repeat() -> None:
    """Auf main verworfen (Kernbegriffe aus mehreren Aussagen zusammengesucht), jetzt nicht."""
    peers = ["Der Export nach Google Drive läuft.", "Die Videos landen im Ordner Rohschnitt."]
    s = "Der Export landet im Ordner Rohschnitt bei Google Drive."
    assert not repeats_peer(s, peers)
    assert repeats_peer("Die Videos landen im Ordner Rohschnitt.", peers)   # Positivkontrolle


def test_partial_overlap_below_similar_is_kept() -> None:
    """Zwei Drittel gleich ist nicht fast identisch (auf main ab 60 % verworfen)."""
    peer = ["Der Export läuft über Google Drive, die Videos landen im Ordner Rohschnitt."]
    s = "Die Videos landen morgen im Ordner Archiv."
    assert not repeats_peer(s, peer)
    assert repeats_peer("Die Videos landen im Ordner Rohschnitt.", peer)


def test_peer_similar_env(monkeypatch) -> None:  # noqa: ANN001
    assert peer_similar() == PEER_SIMILAR == 0.8
    monkeypatch.setenv("VOICEHOOK_DELTA_PEER_SIMILAR", "0.9")
    assert peer_similar() == 0.9
    monkeypatch.setenv("VOICEHOOK_DELTA_PEER_SIMILAR", "kaputt")
    assert peer_similar() == PEER_SIMILAR


# ===== 4. Kontextregel: nur Mehrwert, wenn ein Agent gerade selbst antwortet =================
async def _ctx_seen(agent, monkeypatch, user: str) -> list:  # noqa: ANN001
    from livekit.agents import Agent, llm

    seen: dict = {}

    async def fake_llm_node(_agent, ctx, _tools, _ms):  # noqa: ANN001, ANN202
        seen["items"] = list(ctx.items)
        yield "Vier Kunden sind grün."

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content=user)
    _ = [c async for c in agent.llm_node(ctx, [], None)]
    return [i for i in seen["items"] if getattr(i, "id", None) == relay.PEER_HINT_ID]


async def test_peer_hint_after_router_say(monkeypatch) -> None:  # noqa: ANN001
    from agent.tests.test_delta_no_repeat import _new_turn, _operator_says, _setup

    agent, session, h = await _setup()
    await _operator_says(h, session, ROUTER)
    await _new_turn(h, agent)
    hint = await _ctx_seen(agent, monkeypatch, "Okay, und die Kunden?")
    assert len(hint) == 1 and "ergänzt du nur, was neu ist" in hint[0].text_content
    assert awareness.PEER_ANSWER_DE in awareness.prompt_texts()        # Prompt-Leak-Sperre kennt ihn
    assert awareness.peer_answer_rule(en=True) == awareness.PEER_ANSWER_EN


async def test_no_peer_hint_without_recent_say(monkeypatch) -> None:  # noqa: ANN001  Positivkontrolle
    from agent.tests.test_delta_no_repeat import _new_turn, _setup

    agent, _session, h = await _setup()
    await _new_turn(h, agent)
    assert await _ctx_seen(agent, monkeypatch, "Okay, und die Kunden?") == []


# ===== 5. Gezieltes Wecken ==================================================================
def test_wake_named_mention_context_all() -> None:
    ctx = AddressContext()
    r = resolve("Copilot, bist du fertig?", AG, ctx=ctx, now=0)
    assert wake_fields(r) == {"wake": {"scope": "agents", "ids": [CP], "helper": ""}}
    r = resolve("Und wie lange noch?", AG, ctx=ctx, now=1)              # Folge-Kontext
    assert r["by"] == "context" and wake_fields(r)["wake"] == {"scope": "agents", "ids": [CP], "helper": ""}
    r = resolve("Wie weit seid ihr?", AG, ctx=AddressContext(), now=0)  # niemand genannt
    assert wake_fields(r)["wake"] == {"scope": "main", "ids": [CC, CP], "helper": ""}
    r = resolve("Delta, was ist offen?", AG, ctx=AddressContext(), now=0)
    assert wake_fields(r)["wake"] == {"scope": "none", "ids": [], "helper": ""}


def test_wake_helper_only_that_helper() -> None:
    res = {"addressed_ids": [], "addressed_by": "helper", "to": ["Steuern"], "to_kind": "helper",
           "to_key": "Mac: Steuern", "to_op": CC}
    assert wake_fields(res) == {"wake": {"scope": "helper", "ids": [CC], "helper": "Mac: Steuern"}}
    amb = {"addressed_ids": [], "to_kind": "helper_ambiguous", "to": []}
    assert wake_fields(amb) == {"wake": {"scope": "none", "ids": [], "helper": ""}}


def test_bridge_passes_wake_and_wake_you() -> None:
    def sess(ident: str, label: str):  # noqa: ANN202
        return SimpleNamespace(identity=ident, label=label, room=SimpleNamespace(remote_participants={}))

    payload = {"role": "user", "final": True, "text": "x", "addressed_ids": [CP],
               "addressed_to": ["Copilot"], "addressed_by": "name",
               "wake": {"scope": "agents", "ids": [CP], "helper": ""}}
    a = bridge.address_fields(sess(CC, "Claude Code"), "x", payload=payload)
    b = bridge.address_fields(sess(CP, "Copilot"), "x", payload=payload)
    assert a["wake"] == b["wake"] == payload["wake"]
    assert (a["wake_you"], b["wake_you"]) == (False, True)
    old = {k: v for k, v in payload.items() if k != "wake"}          # alter Worker: kein Feld
    assert "wake" not in bridge.address_fields(sess(CP, "Copilot"), "x", payload=old)


def test_worker_writes_wake_into_user_final() -> None:
    """Der Worker hängt wake_fields an jedes Nutzer-Final an die Agenten (_address_fields)."""
    import inspect

    from agent import worker

    src = inspect.getsource(worker)
    assert src.count("_addressing.wake_fields(res)") >= 2   # Agenten-Turn und Helfer-Turn
