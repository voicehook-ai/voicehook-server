"""Update zu einem Thema bzw. Helfer (updateask.py, Live-Bug 21.10.2026 vivid-ivory-spark-JSZ3).

Repro (rot vor dem Fix): Inhabers Satz ging dreimal per Kontext an den Router, das Delta-Gate
(Operator aktiv) liess nur den Wartesatz, Delta schwieg. Erwartet: Delta liest aus dem
passenden Helfer-Board vor (mit Alter), ohne Board ehrliche Absage plus Weiterleitung, "weitergeben
an die Voicehook Session" geht zusätzlich an diesen Helfer. Positivkontrolle: echter Auftrag
("bau X") bleibt beim Router, Fragen nach einem Agenten laufen über die bisherigen Wege."""

from __future__ import annotations

import pytest

from agent import updateask

from .test_address_priority import _world
from .test_boardread import _items
from .test_multi_operator import CL, _drain, _pkt

INHABER = ("Delta, du sollst mir Update geben zur Produkt, hab ich jetzt schon dreimal gesagt. "
          "Direkt weitergeben auch an die Voicehook Session.")
OLIVER_NO_NAME = ("du sollst mir Update geben zur Produkt, hab ich jetzt schon dreimal gesagt. "
                  "Direkt weitergeben auch an die Voicehook Session.")


# ---- Regel ---------------------------------------------------------------------------- #
@pytest.mark.parametrize("text,topic", [
    (INHABER, "Produkt"),
    (OLIVER_NO_NAME, "Produkt"),
    ("Update zur Produkt", "Produkt"),
    ("gib mir ein Update zu Produkt", "Produkt"),
    ("was macht Steuern", "Steuern"),
    ("Stand bei Lager-Box", "Lager-Box"),
    ("Was gibt es Neues bei Steuern?", "Steuern"),
    ("give me an update on the produkt", "produkt"),
])
def test_topic(text, topic):
    assert updateask.update_topic(text) == topic


@pytest.mark.parametrize("text", ["Bau mir das Update für die Produkt", "Bau X", "ok danke",
                                  "Wie ist der Stand?", "Was macht das?", "was macht ihr da",
                                  "Wann ist der Deploy fertig", "Was ist noch offen?"])
def test_no_topic(text):   # Positivkontrolle: Aufträge und allgemeine Fragen nie
    assert updateask.update_topic(text) is None


def test_forward_target_and_tolerant_names():
    assert updateask.forward_target(INHABER) == "Voicehook"
    assert updateask.forward_target("Update zur Produkt") is None
    assert updateask.name_matches("Voicehook", "voicehook-dev")
    assert updateask.name_matches("Produkt", "produkt")
    assert updateask.name_matches("Lager Box", "Lager-Box")
    assert not updateask.name_matches("Steuern", "Lager-Box")


# ---- Relay: Delta liest selbst vor, trotz aktivem Operator ---------------------------- #
async def _with_helpers(*, sales: bool):
    session, agent, room, h = _world()
    doing = "Produkt: Refill für drei Kampagnen läuft" if sales else "Belege sortieren"
    await h.on_status(_pkt(CL, {"sub": "Mac: Steuern", "doing": doing, "open": [], "done": []}))
    await h.on_status(_pkt(CL, {"sub": "devbox: voicehook-dev", "doing": "PR 559 testen", "open": [], "done": []}))
    await _drain()
    agent.operator_active = lambda: "say_vor_7s"
    return session, agent, room, h


async def _reply(agent, text: str) -> str:
    out = []
    ctx = type("Ctx", (), {"items": _items(text), "copy": lambda self: type("C", (), {"items": []})()})()
    async for chunk in agent.llm_node(ctx, [], None):
        out.append(chunk if isinstance(chunk, str) else str(getattr(chunk, "delta", chunk)))
    return "".join(out)


@pytest.mark.parametrize("text", [INHABER, OLIVER_NO_NAME])
async def test_oliver_sentence_reads_helper_board(text, monkeypatch):
    from livekit.agents import Agent

    async def fake_llm(self, ctx, tools, settings):  # noqa: ANN001, ANN202
        yield "Darauf habe ich keinen Zugriff."

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm)
    _s, agent, _r, _h = await _with_helpers(sales=True)
    said = await _reply(agent, text)
    assert said.startswith("Zur Produkt:")
    assert "Refill" in said and "Helfer Steuern" in said and "Stand" in said   # mit Altershinweis
    assert "Die Frage geht auch an voicehook-dev." in said                                    # Weiterleitung genannt
    assert "keinen Zugriff" not in said                                       # kein Modell, keine Absage
    # zusätzlich an den genannten Helfer (to aus #572)
    assert agent.operator_update_route(text)["name"] == "voicehook-dev"


async def test_no_board_honest_and_forwarded(monkeypatch):
    from livekit.agents import Agent

    async def fake_llm(self, ctx, tools, settings):  # noqa: ANN001, ANN202
        yield "x"

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm)
    _s, agent, _r, _h = await _with_helpers(sales=False)
    said = await _reply(agent, "Gib mir ein Update zur Produkt")
    assert said.startswith("Zur Produkt habe ich keinen Stand auf dem Board.")
    assert "Die Frage geht an" in said
    assert agent.operator_update_route("Gib mir ein Update zur Produkt") is None   # geht an den Router
    # Thema ist ein Helfer-Name ohne Board-Treffer im Inhalt: Label passt -> Board wird gelesen
    assert "Belege sortieren" in agent.update_answer("Update zu Steuern")
    # wiederholt: nie verweigert
    assert agent.update_answer("Update zur Produkt") == agent.update_answer("Update zur Produkt")


async def test_real_task_stays_with_router(monkeypatch):   # Positivkontrolle
    from livekit.agents import Agent

    replies = {"Bau mir den Refill für die Produkt": "Claude ist dafür zuständig.",
               "bau X": "Den Bau von X übernimmt Claude im Hintergrund."}
    current = {"t": ""}

    async def fake_llm(self, ctx, tools, settings):  # noqa: ANN001, ANN202
        # je Auftrag eine eigene Antwort: seit 09.11. sagt Delta denselben Satz nie zweimal (Inhaber,
        # ember-orbit-pulse-BBJ6), ein fester Doppelsatz wäre beim zweiten Auftrag still
        yield replies[current["t"]]

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm)
    monkeypatch.setenv("VOICEHOOK_DELTA_OPERATOR_WAIT_S", "0")
    _s, agent, _r, _h = await _with_helpers(sales=True)
    for t in ("Bau mir den Refill für die Produkt", "bau X"):
        current["t"] = t
        assert agent.update_answer(t) is None
        assert agent.operator_update_route(t) is None
        assert agent._operator_gate(_items(t)) == "say_vor_7s"
        # seit 22.10. antwortet Delta auch hier selbst (LLM-Turn, nach dem Operator), nie mit
        # dem festen Board-Satz der Update-Frage
        assert await _reply(agent, t) == replies[t]


async def test_agent_topic_keeps_existing_paths():
    _s, agent, _r, _h = await _with_helpers(sales=True)
    assert agent.update_answer("Was macht Claude?") is None   # Agent: Stand-/Board-Frage wie bisher


async def test_turn_completed_no_ack_no_queue_wait_for_update_ask():
    """Update-Bitte: on_user_turn_completed lässt den Turn zu Delta durch (kein StopResponse
    durch Sofort-Bestätigung bzw. wartende Operator-say)."""
    from .test_address_helper import _Msg

    _s, agent, _r, _h = await _with_helpers(sales=True)
    agent.operator_turn_ack = lambda _t: True
    agent.operator_say_pending = lambda: True
    await agent.on_user_turn_completed(None, _Msg(OLIVER_NO_NAME))   # kein StopResponse
