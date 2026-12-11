"""Aktivität immer dem Absender zuordnen, nie dem zuletzt beigetretenen Agenten (Raum TYKM, 12.10.).

Befund (Koordinator-Bericht, Worker-Log nur Metadaten): drei Operatoren im Raum, Delta nannte
Aktivitäten unter "Koordinator devbox". Geprüft wird jeder Pfad, der eine Aktivitätszeile mit
einem Namen zusammenbringt: Status in den Instruktionen (Normal), Status-Takt, fresh_update
("arbeitet dran"-Fallback), Stand-Nachfrage bei veraltetem Stand (stale_answer) und der
Live-Kontext-Turn. Der stille Operator (keine operator.activity) bekommt nirgends eine
Aktivität zugeschrieben, auch nicht als zuletzt beigetretener Agent (role["name"]).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import llm

from agent import lang as call_lang
from agent.relay import RelayAgent, build_relay_handlers
from agent.statustakt import TAKT_MARK
from agent.tests.test_status_takt import Clock, TaktSession

K, A, M = "koordinatorcrown-devbox-2b91", "claudecrown-bridge-a3c4", "macbookagent-bridge-87b3"
LABELS = {K: "Koordinator devbox", A: "Claude devbox", M: "MacBook-Agent"}
LINE_A = "07:29:40 Bash: Ruff und Pytest laufen lassen"
LINE_M = "07:35:10 Edit: Ende-zu-Ende-Test angelegt"


def _room() -> MagicMock:
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {
        i: SimpleNamespace(identity=i, name="", attributes={"vh.role": "agent", "vh.name": n})
        for i, n in LABELS.items()
    }
    room.remote_participants["gast-x"] = SimpleNamespace(identity="gast-x", name="Inhaber", attributes={})
    return room


def _pkt(op: str, lines: list[str]) -> SimpleNamespace:
    return SimpleNamespace(data=json.dumps({"lines": lines}).encode(), participant=SimpleNamespace(identity=op))


async def _three_ops(agent, *, live: bool = False):  # noqa: ANN001, ANN202
    clock = Clock()
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=_room(), live=live, clock=clock,
                             say_quiet=0.01, activity_interval=0.0)
    # Join-Reihenfolge wie TYKM: A, M, dann K; role["name"] = zuletzt beigetretener (K)
    await h.on_agent_presence(True, LABELS[K], operators=[A, M, K])
    return h, clock, session


def _live_agent() -> MagicMock:
    agent = MagicMock()
    agent.chat_ctx = llm.ChatContext.empty()

    async def _upd(ctx):  # noqa: ANN001, ANN202
        agent.chat_ctx = ctx

    agent.update_chat_ctx = AsyncMock(side_effect=_upd)
    agent.update_instructions = AsyncMock()
    return agent


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")


@pytest.mark.asyncio
async def test_status_in_instructions_names_the_sender() -> None:
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _three_ops(agent)
    await h.on_activity(_pkt(A, [LINE_A]))
    clock.t += 1
    await h.on_activity(_pkt(M, [LINE_M]))
    instr = agent.update_instructions.await_args.args[0]
    assert "Zuletzt hat Claude devbox gemacht" in instr and "Zuletzt hat MacBook-Agent gemacht" in instr
    assert "Zuletzt hat Koordinator devbox" not in instr
    a_part = instr.split("Zuletzt hat Claude devbox gemacht", 1)[1].split("Zuletzt hat", 1)[0]
    m_part = instr.split("Zuletzt hat MacBook-Agent gemacht", 1)[1].split("Zuletzt hat", 1)[0]
    assert "Ruff und Pytest" in a_part and "Ende-zu-Ende" not in a_part
    assert "Ende-zu-Ende" in m_part and "Ruff und Pytest" not in m_part


@pytest.mark.asyncio
async def test_fresh_update_and_takt_never_credit_the_silent_operator() -> None:
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _three_ops(agent)
    await h.on_activity(_pkt(A, [LINE_A]))
    assert h.fresh_update(K) is None                         # K hat nichts geschickt
    s = h.fresh_update(None)                                 # "aller Agenten": Label des Absenders
    assert s and "Ruff und Pytest" in s and "Claude devbox" in s and "Koordinator" not in s
    clock.t += 1
    await h.on_activity(_pkt(M, [LINE_M]))
    s = h.fresh_update(M)
    assert s and "Ende-zu-Ende" in s and "MacBook-Agent" in s and "Koordinator" not in s


@pytest.mark.asyncio
async def test_stale_answer_names_the_sender_not_the_last_joined() -> None:
    """Stand-Nachfrage bei veraltetem Stand: die neueste Feed-Zeile stammt von A, also
    beginnt der Satz mit A, nie mit dem zuletzt beigetretenen, stillen K."""
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _three_ops(agent)
    await h.on_activity(_pkt(A, [LINE_A]))
    clock.t += 400                                           # > STALE_VISIBLE_S (180 s)
    ans = agent.stale_answer()
    assert ans is not None and ans[0] == "instruct"
    assert "Ruff und Pytest" in ans[1]
    assert "Claude devbox" in ans[1] and "Koordinator" not in ans[1]


@pytest.mark.asyncio
async def test_live_activity_turn_names_the_sender() -> None:
    agent = _live_agent()
    h, clock, _s = await _three_ops(agent, live=True)
    await h.on_activity(_pkt(A, [LINE_A]))
    turns = [i for i in agent.chat_ctx.items if str(i.id).startswith("vh-activity-")]
    assert len(turns) == 1
    text = turns[0].text_content
    assert "Ruff und Pytest" in text and "Claude devbox" in text and "Koordinator" not in text


@pytest.mark.asyncio
async def test_live_status_turn_names_the_sender() -> None:
    agent = _live_agent()
    h, _c, _s = await _three_ops(agent, live=True)
    board = {"doing": "wartet auf den CI-Lauf", "open": ["Review"], "done": []}
    await h.on_status(SimpleNamespace(data=json.dumps(board).encode(), participant=SimpleNamespace(identity=M)))
    turns = [i for i in agent.chat_ctx.items if str(i.id).startswith("vh-status-")]
    assert turns, [str(i.id) for i in agent.chat_ctx.items]
    text = turns[-1].text_content
    assert "CI-Lauf" in text and "MacBook-Agent" in text and "Koordinator" not in text


# ----- Prüfer-Runde 1 (12.10.): Name und Text immer vom selben Absender -----------------

def _board_pkt(op: str, board: dict) -> SimpleNamespace:
    return SimpleNamespace(data=json.dumps(board).encode(), participant=SimpleNamespace(identity=op))


@pytest.mark.asyncio
async def test_status_answer_from_feed_names_the_line_sender_not_the_board_sender() -> None:
    """A) Nachfrage, Board von K ohne doing, neueste Feed-Zeile von A: der Satz nennt A."""
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, session = await _three_ops(agent)
    await h.on_activity(_pkt(A, [LINE_A]))
    await h.on_user_text("Was macht Claude devbox gerade?")
    clock.t += 3
    await h.on_status(_board_pkt(K, {"open": ["Review"], "done": []}))
    instr = [r.instructions for r in session.replies if r.instructions and "Ruff und Pytest" in r.instructions]
    assert instr, [r.instructions for r in session.replies]
    assert "Claude devbox" in instr[-1] and "Koordinator" not in instr[-1]


@pytest.mark.asyncio
async def test_status_answer_prefers_own_lines_of_the_board_sender() -> None:
    """A) Hat der Board-Absender eigene Zeilen, antwortet seine Zeile mit seinem Namen."""
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, session = await _three_ops(agent)
    await h.on_activity(_pkt(M, [LINE_M]))
    clock.t += 1
    await h.on_activity(_pkt(A, [LINE_A]))
    await h.on_user_text("Wie ist der Stand?")
    clock.t += 3
    await h.on_status(_board_pkt(M, {"open": ["Review"], "done": []}))
    instr = [r.instructions for r in session.replies if r.instructions and "Ende-zu-Ende" in r.instructions]
    assert instr and "MacBook-Agent" in instr[-1] and "Claude devbox" not in instr[-1]
    assert not any("Ruff und Pytest" in (r.instructions or "") for r in session.replies)


@pytest.mark.asyncio
async def test_live_say_context_names_the_owner() -> None:
    """B) Live-Kontext-Turn einer say nennt den Absender der say, nicht den zuletzt beigetretenen."""
    agent = _live_agent()
    h, _c, session = await _three_ops(agent, live=True)
    session.user("speaking")
    await h.on_say(SimpleNamespace(data=json.dumps({"text": "Der Deploy ist fertig.", "seq": 1}).encode(),
                                   participant=SimpleNamespace(identity=M)))
    texts = [i.text_content for i in agent.chat_ctx.items if "Der Deploy ist fertig." in (i.text_content or "")]
    assert texts, [i.text_content for i in agent.chat_ctx.items]
    assert "MacBook-Agent-Info" in texts[-1] and "Koordinator" not in texts[-1]


@pytest.mark.asyncio
async def test_label_of_departed_sender_is_neutral_not_last_joined() -> None:
    """C) Absender schon weg (kein Teilnehmer mehr): neutral, nie der zuletzt beigetretene."""
    agent = _live_agent()
    h, _c, _s = await _three_ops(agent, live=True)
    gone = "geisteragent-bridge-0000"
    await h.on_activity(_pkt(gone, [LINE_A]))
    turns = [i for i in agent.chat_ctx.items if str(i.id).startswith("vh-activity-")]
    text = turns[-1].text_content
    assert "Ruff und Pytest" in text and "Koordinator" not in text
    assert "Dein Agent" in text


@pytest.mark.asyncio
async def test_label_single_agent_keeps_its_name() -> None:
    """C) Gegenprobe: genau ein Agent im Raum, Absender unbekannt: dessen Name bleibt."""
    agent = _live_agent()
    clock = Clock()
    session = TaktSession()
    h = build_relay_handlers(session, agent, room=_room(), live=True, clock=clock,
                             say_quiet=0.01, activity_interval=0.0)
    await h.on_agent_presence(True, LABELS[A], operators=[A])
    await h.on_activity(SimpleNamespace(data=json.dumps({"lines": [LINE_A]}).encode(), participant=None))
    text = [i for i in agent.chat_ctx.items if str(i.id).startswith("vh-activity-")][-1].text_content
    assert "Claude devbox" in text


@pytest.mark.asyncio
async def test_stale_sentence_without_line_is_neutral_when_nobody_reported() -> None:
    """D) Niemand hat Board/Log geschickt: kein Name (schon gar nicht der zuletzt beigetretene)."""
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _three_ops(agent)
    clock.t += 400
    ans = agent.stale_answer()
    assert ans is not None and ans[0] == "say"
    assert "Koordinator" not in ans[1] and ans[1].startswith("Dein Agent hat seit")


@pytest.mark.asyncio
async def test_stale_sentence_without_line_names_the_board_sender() -> None:
    """D) Board ohne doing von M (Zeitstempel zählt): der Satz nennt M."""
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _three_ops(agent)
    await h.on_status(_board_pkt(M, {"open": ["Review"], "done": []}))
    clock.t += 400
    ans = agent.stale_answer()
    assert ans is not None and ans[0] == "say"
    assert ans[1].startswith("MacBook-Agent hat seit") and "Koordinator" not in ans[1]


@pytest.mark.asyncio
async def test_activity_log_line_carries_sender_identity(caplog) -> None:  # noqa: ANN001
    """E) Log-Zeile mit Absender-Identität, ohne Inhalt der Zeilen."""
    import logging

    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, _c, _s = await _three_ops(agent)
    with caplog.at_level(logging.INFO):
        await h.on_activity(_pkt(A, [LINE_A]))
    recs = [r.getMessage() for r in caplog.records if "[operator.activity]" in r.getMessage()]
    assert recs and f"by={A}" in recs[-1] and "1 Zeilen" in recs[-1]
    assert "Ruff" not in recs[-1]


# ----- Prüfer-Runde 2 (12.10.): Stand eines gegangenen Agenten fällt nie auf andere -----

async def _a_leaves(agent, *, live: bool = False):  # noqa: ANN001, ANN202
    """A schickt Board und Feed, dann geht A; K (zuletzt beigetreten) bleibt mit M."""
    h, clock, session = await _three_ops(agent, live=live)
    await h.on_status(_board_pkt(A, {"doing": "baut den Ruff-Fix", "open": ["Review"], "done": []}))
    clock.t += 1
    await h.on_activity(_pkt(A, [LINE_A]))
    await h.on_agent_presence(True, LABELS[K], operators=[M, K])
    return h, clock, session


@pytest.mark.asyncio
async def test_departed_agent_line_not_in_stale_answer() -> None:
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _a_leaves(agent)
    clock.t += 400
    ans = agent.stale_answer()
    assert ans is None or ("Ruff" not in ans[1] and "Claude devbox" not in ans[1])


@pytest.mark.asyncio
async def test_departed_agent_line_not_in_instructions() -> None:
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    await _a_leaves(agent)
    instr = agent.update_instructions.await_args.args[0]
    assert "Ruff" not in instr and "Review" not in instr


@pytest.mark.asyncio
async def test_departed_agent_line_not_in_status_answer() -> None:
    """Nachfrage, K schickt ein Board ohne doing: A's Zeile kommt nicht mehr, sondern die
    Zeile des anwesenden M mit M's Namen."""
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, session = await _three_ops(agent)
    await h.on_activity(_pkt(M, [LINE_M]))
    clock.t += 1
    await h.on_activity(_pkt(A, [LINE_A]))
    await h.on_agent_presence(True, LABELS[K], operators=[M, K])
    await h.on_user_text("Wie ist der Stand?")
    clock.t += 3
    await h.on_status(_board_pkt(K, {"open": ["Deploy"], "done": []}))
    instr = [r.instructions for r in session.replies if r.instructions and "Ende-zu-Ende" in r.instructions]
    assert instr and "MacBook-Agent" in instr[-1]           # Positivkontrolle: Antwort kommt
    assert not any("Ruff" in (r.instructions or "") for r in session.replies)


@pytest.mark.asyncio
async def test_departed_agent_falls_back_to_present_agent() -> None:
    """Rückfall auf den neuesten Stand eines ANWESENDEN Agenten, mit dessen Namen."""
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _three_ops(agent)
    await h.on_activity(_pkt(M, [LINE_M]))
    clock.t += 1
    await h.on_activity(_pkt(A, [LINE_A]))
    await h.on_agent_presence(True, LABELS[K], operators=[M, K])
    clock.t += 400
    ans = agent.stale_answer()
    assert ans is not None and ans[0] == "instruct"
    assert "Ende-zu-Ende" in ans[1] and "MacBook-Agent" in ans[1]
    assert "Ruff" not in ans[1] and "Koordinator" not in ans[1]


@pytest.mark.asyncio
async def test_stale_sentence_log_newer_without_line_names_the_log_sender() -> None:
    """D) Nur ein Log-Update ohne Zeile von A (kein Board): der Satz nennt A, nie K."""
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _three_ops(agent)
    await h.on_activity(_pkt(A, []))
    clock.t += 400
    ans = agent.stale_answer()
    assert ans is not None and ans[0] == "say"
    assert ans[1].startswith("Claude devbox hat seit"), ans[1]


@pytest.mark.asyncio
async def test_fresh_update_all_with_unknown_sender_is_neutral() -> None:
    """Absender unbekannt, mehrere Agenten: fresh_update(None) nennt nie den zuletzt beigetretenen."""
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, _c, _s = await _three_ops(agent)
    await h.on_activity(SimpleNamespace(data=json.dumps({"lines": [LINE_A]}).encode(), participant=None))
    s = h.fresh_update(None)
    assert s and "Ruff und Pytest" in s and "Koordinator" not in s


@pytest.mark.asyncio
async def test_status_log_line_carries_sender_identity(caplog) -> None:  # noqa: ANN001
    import logging

    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, _c, _s = await _three_ops(agent)
    with caplog.at_level(logging.INFO):
        await h.on_status(_board_pkt(M, {"doing": "geheimer Inhalt", "open": ["x"], "done": []}))
    recs = [r.getMessage() for r in caplog.records if "[operator.status]" in r.getMessage()]
    assert recs and f"by={M}" in recs[-1] and "geheim" not in recs[-1]


@pytest.mark.asyncio
async def test_takt_unknown_sender_not_last_joined():
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, session = await _three_ops(agent)
    h.status_takt_tick()
    await h.on_takt(SimpleNamespace(data=b'{"stage": "live"}', participant=SimpleNamespace(identity="gast-x")))
    await h.on_activity(SimpleNamespace(data=json.dumps({"lines": [LINE_A]}).encode(), participant=None))
    clock.t += 3
    h.status_takt_tick()
    upd = [r.instructions for r in session.replies if (r.instructions or "").startswith(TAKT_MARK)]
    assert upd and "Ruff" in upd[-1]
    assert "Koordinator" not in upd[-1]


@pytest.mark.asyncio
async def test_takt_departed_sender_at_receipt():
    """A ist schon weg (nicht mehr Teilnehmer), Paket kommt noch an."""
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, session = await _three_ops(agent)
    h.status_takt_tick()
    await h.on_takt(SimpleNamespace(data=b'{"stage": "live"}', participant=SimpleNamespace(identity="gast-x")))
    await h.on_activity(_pkt("geist-bridge-0000", [LINE_A]))
    clock.t += 3
    h.status_takt_tick()
    upd = [r.instructions for r in session.replies if (r.instructions or "").startswith(TAKT_MARK)]
    assert upd and "Koordinator" not in upd[-1]
