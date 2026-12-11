"""Deltas Kontext vollständig und ohne Ballast (Produktentscheidung 23.10.2026, Messung Call lucid-vivid-nova-Z3WT,
shots/delta-kontext-anteile.md).

1. Keine starre Grenze mehr für den Hintergrund der offenen Karten (EXPLAIN_BUDGET = 4000 schnitt bei
   14 von 16 Karten Kontext und FAQ ab): ALLE offenen Karten stehen mit Kontext und FAQ drin.
2. Leere bzw. reine Leerlauf-Helfer (Geister-Boards, "kein Status") fehlen, bis sie etwas melden;
   stille Helfer mit Inhalt bleiben.
3. "Stand beim Fragen" (alte Kopie des Helfer-Boards je Karte) fehlt; der frische Stand desselben
   Helfers steht im Helfer-Block. Ist der Absender weg: "Absender nicht mehr im Call".
4. Die Regeln stehen genau einmal im festen, cachebaren Kopf (vor DYNAMIC_MARK), der wechselnde Teil
   trägt nur Daten; die Erledigt-Regel steht nicht mehr doppelt.
5. Log-Zeile [ctx-parts] mit Zeichen je Teil, nur Zahlen, nie Inhalte.
6. Kein Wissensverlust: jede Daten-Information des alten Kontexts (außer dem gestrichenen Ballast)
   steht im neuen.

Positivkontrolle: auf origin/main (deba181) rot: Kontexte ab Karte 3 fehlen, Geister-Board steht drin,
"Stand beim Fragen" steht drin, die Erledigt-Regel steht im wechselnden Teil zweimal, kein [ctx-parts].
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from livekit.agents import Agent, llm

from agent import board as board_mod
from agent import decisions as dm
from agent import lang as call_lang
from agent import solo
from agent.relay import (
    DEFAULT_PERSONA,
    DYNAMIC_MARK,
    RelayAgent,
    build_relay_handlers,
    ctx_parts_line,
)

OP = "claude-1"
LIVE_HELPER = "devbox: Ring-Fix"
QUIET_HELPER = "devbox: Migration"
GHOST_HELPER = "devbox: Leerlauf"
GONE_HELPER = "devbox: Weg"


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    # Live-Lage 23.10.: 16 offene Karten in einem Call (mehrere Absender); seit #672 gibt es
    # keine feste Höchstzahl offener Karten mehr, also nichts hochzusetzen
    yield
    solo.reset()


def _pkt(payload: dict, ident: str = OP):
    return SimpleNamespace(data=json.dumps(payload).encode(),
                           participant=SimpleNamespace(identity=ident, attributes={}))


def _ctx(n: int) -> str:
    return f"Kontext{n:02d} " + "ausführlicher Hintergrund zur Karte " * 8


def _board(n: int = 16) -> dm.Board:
    b = dm.Board()
    for k in range(1, n + 1):
        sender = GONE_HELPER if k == n else LIVE_HELPER
        it, _o, _ = b.apply(OP, "Claude", {
            "question": f"Frage {k:02d} freigeben?", "context": _ctx(k), "sender": sender,
            "faq": [{"q": f"FAQ{k:02d} Warum?", "a": f"Antwort{k:02d} weil."},
                    {"q": f"FAQ{k:02d} Risiko?", "a": f"Antwort{k:02d} gering."},
                    {"q": f"FAQ{k:02d} Danach?", "a": f"Antwort{k:02d} Deploy."}]})
        it.snapshot = f"ALTSTAND{k:02d} Session Ring-Fix; macht gerade: baute damals Version {k}"
    return b


async def _setup(n: int = 16):
    session = MagicMock()
    session.agent_state, session.user_state = "listening", "listening"
    agent = RelayAgent(instructions=DEFAULT_PERSONA, speakers=None)
    agent.update_instructions = AsyncMock()
    clock = {"t": 1000.0}
    h = build_relay_handlers(session, agent, clock=lambda: clock["t"], status_interval_s=0.0,
                             activity_interval=0.0)
    b = _board(n)
    h.set_decisions(lambda: [(i.id, i.number, i.question, list(i.options), i.sender) for i in b.open_items()])
    h.set_decision_board(lambda: b.ordered())
    await h.on_agent_presence(True, "Claude", operators=[OP])
    await h.on_status(_pkt({"doing": "baut den Haupt-Fix", "open": ["Review"], "done": ["Tests grün"]}))
    await h.on_status(_pkt({"sub": QUIET_HELPER, "doing": "prüft die Migration", "open": ["Rollback-Plan"]}))
    clock["t"] += 3600                                   # Migration wird still (älter als HELPER_STALE_S)
    await h.on_status(_pkt({"sub": LIVE_HELPER, "doing": "FRISCH baut Version 17", "done": ["Version 16"]}))
    await h.on_status(_pkt({"sub": GHOST_HELPER, "state": "leerlauf"}))
    await h.decisions_changed()
    for _ in range(5):
        await asyncio.sleep(0)
    return agent, h, b


def _instr(agent) -> str:
    return agent.update_instructions.await_args.args[0]


def _split(text: str) -> tuple[str, str]:
    head, _, dyn = text.partition(DYNAMIC_MARK)
    return head, dyn


# ----- 1. alle offenen Karten mit Kontext und FAQ ------------------------------------------ #
@pytest.mark.asyncio
async def test_all_16_open_cards_with_context_and_faq():
    agent, _h, b = await _setup(16)
    _head, dyn = _split(_instr(agent))
    assert len(b.open_items()) == 16                                      # Positivkontrolle
    for k in range(1, 17):
        assert f"Kontext{k:02d} ausführlicher Hintergrund" in dyn, k
        for q in ("Warum", "Risiko", "Danach"):
            assert f"FAQ{k:02d} {q}" in dyn, (k, q)
    assert not hasattr(dm, "EXPLAIN_BUDGET")


def test_explain_block_has_no_fixed_cap():
    b = _board(40)
    t = dm.explain_block(b.open_items(), en=False, rules=False)
    assert all(f"Kontext{k:02d}" in t for k in range(1, 41))
    assert len(t) > 4000                                                  # früher hart bei 4000 abgeschnitten


# ----- 2. Geister-Boards weg, stille mit Inhalt bleiben ------------------------------------ #
@pytest.mark.asyncio
async def test_ghost_helper_omitted_quiet_helper_kept():
    agent, h, _b = await _setup()
    _head, dyn = _split(_instr(agent))
    assert "Helfer Leerlauf" not in dyn and "kein Status" not in dyn
    assert "Helfer Migration (zuletzt aktualisiert" in dyn and "Rollback-Plan" in dyn   # still, mit Inhalt
    assert "FRISCH baut Version 17" in dyn                                # Positivkontrolle
    # meldet der Geist Inhalt, erscheint er wieder
    await h.on_status(_pkt({"sub": GHOST_HELPER, "state": "arbeitet", "doing": "WIEDER DA"}))
    _head, dyn = _split(_instr(agent))
    assert "Helfer Leerlauf" in dyn and "WIEDER DA" in dyn


def test_helper_empty_rules():
    from agent.helpers import helper_empty

    assert helper_empty({"key": "a", "board": None, "lines": []})
    assert helper_empty({"key": "a", "board": {"state": "leerlauf"}, "lines": []})
    assert not helper_empty({"key": "a", "board": {"state": "frage"}, "lines": []})
    assert not helper_empty({"key": "a", "board": {"state": "leerlauf"}, "lines": ["x"]})
    assert not helper_empty({"key": "a", "board": {"meta": [{"kind": "doing"}]}, "lines": []})


# ----- 3. kein "Stand beim Fragen", frischer Stand da, weg = Kurzangabe -------------------- #
@pytest.mark.asyncio
async def test_no_stale_snapshot_fresh_state_present_gone_sender_marked():
    agent, _h, b = await _setup()
    text = _instr(agent)
    assert "Stand beim Fragen" not in text and "ALTSTAND" not in text
    assert "FRISCH baut Version 17" in text                               # frischer Stand desselben Helfers
    _head, dyn = _split(text)
    last = dyn[dyn.index("Nummer 16 (von"):]
    assert "Absender nicht mehr im Call" in last
    assert dyn.count("Absender nicht mehr im Call") == 1                 # nur die Karte des gegangenen Helfers
    assert b.by_number(1).snapshot                                        # Feld bleibt gespeichert


# ----- 4. Regeln genau einmal im festen Kopf ----------------------------------------------- #
@pytest.mark.asyncio
async def test_rules_exactly_once_in_fixed_head():
    agent, _h, _b = await _setup()
    text = _instr(agent)
    head, dyn = _split(text)
    done = board_mod.done_rule(solo=False)
    rules = ["Fragt der Nutzer, was ein Helfer macht", "Eine Karte setzt du nur mit decide_answer",
             "Von dir aus sagst du eine neue nur in einem Satz an", done]
    for r in rules:
        assert text.count(r) == 1, r
        assert r in head and r not in dyn, r
    assert "Offene Entscheidungen mit Hintergrund:" in dyn and "Alle Entscheidungen dieses Calls:" in dyn
    assert "Stand der Helfer-Sessions (zuletzt aktive zuerst):" in dyn


# ----- 5. [ctx-parts] nur Zahlen ------------------------------------------------------------ #
@pytest.mark.asyncio
async def test_ctx_parts_log_numbers_only(monkeypatch, caplog):
    agent, _h, _b = await _setup()

    async def fake_llm_node(_agent, c, _tools, _ms):
        yield "ok"

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="system", content=_instr(agent))
    ctx.add_message(role="user", content="GEHEIM Menschensatz")
    ctx.add_message(role="assistant", content="GEHEIM Routersatz")
    ctx.add_message(role="assistant", content="GEHEIM Deltasatz")
    ctx.add_message(role="user", content="GEHEIM Frage?")
    agent.operator_said = ["GEHEIM Routersatz"]
    with caplog.at_level(logging.INFO, logger="voicehook.relay"):
        caplog.set_level(logging.INFO)
        [c async for c in agent.llm_node(ctx, [], None)]
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[ctx-parts]")]
    assert lines, "keine [ctx-parts]-Zeile"
    line = lines[-1]
    assert re.fullmatch(r"\[ctx-parts\]( [a-z]+=\d+)+ unit=chars", line), line
    vals = dict(kv.split("=") for kv in line.split()[1:])
    assert int(vals["head"]) > 0 and int(vals["snap"]) > 0
    assert int(vals["human"]) == len("GEHEIM Menschensatz") + len("GEHEIM Frage?")
    assert int(vals["router"]) == len("GEHEIM Routersatz") and int(vals["delta"]) == len("GEHEIM Deltasatz")
    assert "GEHEIM" not in line and "Kontext" not in line


def test_ctx_parts_line_format():
    assert ctx_parts_line({"head": 3, "snap": 2}) == (
        "head=3 tools=0 snap=2 changes=0 sys=0 human=0 router=0 delta=0 toolio=0 spoken=0 total=5 unit=chars")


# ----- 6. kein Wissensverlust ---------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_new_context_keeps_every_data_point():
    """Jede Daten-Information, die im alten Kontext stand (Karten, Kontext, FAQ, Haupt-Board,
    Helfer-Boards, Antworten), steht im neuen; gestrichen sind nur Geister-Boards, alte
    Schnappschüsse und doppelte Regeln."""
    agent, _h, b = await _setup()
    b.decide(b.by_number(2).id, "yes", None, "inhaber", "Inhaber", "click")
    _h.set_decision_board(lambda: b.ordered())
    await _h.decisions_changed()
    for _ in range(5):
        await asyncio.sleep(0)
    text = _instr(agent)
    data = ["baut den Haupt-Fix", "Review", "Tests grün", "prüft die Migration", "Rollback-Plan",
            "FRISCH baut Version 17", "Version 16", "Offen insgesamt: 15", "Frage 02 freigeben? Antwort: ja"]
    data += [f"Kontext{k:02d}" for k in range(1, 17) if k != 2]
    data += [f"Antwort{k:02d} Deploy" for k in range(1, 17) if k != 2]
    data += [f"Frage {k:02d} freigeben" for k in range(1, 17)]
    missing = [d for d in data if d not in text]
    assert not missing, missing


# ----- 7. Entscheidungs-Werkzeuge nur bei Bedarf (Selfhost-Messung 23.10., ~740 Token) -------- #
def test_decision_tools_bound_only_when_needed():
    from agent.delta_tools import DECISION_TOOLS, make_tools, tool_name

    agent = RelayAgent(instructions="x", speakers=None)
    tools = make_tools({"agent": agent})
    names = {tool_name(t) for t in tools}
    assert names >= DECISION_TOOLS                                       # Positivkontrolle
    assert agent.bound_tools(tools) == tools                             # ohne Prüfer: alle
    b = dm.Board()
    agent.decision_tools_needed = b.tools_needed
    assert {tool_name(t) for t in agent.bound_tools(tools)} == names - DECISION_TOOLS   # keine Karte
    it, _o, _ = b.apply(OP, "Claude", {"question": "Release?"})
    assert {tool_name(t) for t in agent.bound_tools(tools)} == names     # Karte offen: alle
    b.decide(it.id, "yes", None, "inhaber", "Inhaber", "voice")
    assert "decide_undo" in {tool_name(t) for t in agent.bound_tools(tools)}   # noch zurücknehmbar
    b.wall = lambda: (it.decided_at or 0) + dm.UNDO_S + 1
    assert not DECISION_TOOLS & {tool_name(t) for t in agent.bound_tools(tools)}
    agent.decision_tools_needed = lambda: True                           # Runde läuft
    assert agent.bound_tools(tools) == tools

    def boom() -> bool:
        raise RuntimeError

    agent.decision_tools_needed = boom                                   # Fehler: nie still verlieren
    assert agent.bound_tools(tools) == tools


# ----- 8. Liste kompakt, beantwortete ohne Optionsliste ----------------------------------- #
@pytest.mark.asyncio
async def test_overview_compact_open_numbers_answered_short():
    agent, h, b = await _setup()
    it, _o, _ = b.apply(OP, "Claude", {"question": "Welche Variante " + "sehr lang " * 12 + "?",
                                       "options": ["OPTLANG-A erste", "OPTLANG-B zweite"]})
    b.decide(it.id, "option", 1, "inhaber", "Inhaber", "click")
    h.set_decision_board(lambda: b.ordered())
    await h.decisions_changed()
    for _ in range(5):
        await asyncio.sleep(0)
    _head, dyn = _split(_instr(agent))
    overview = dyn[dyn.index("Alle Entscheidungen dieses Calls:"):dyn.index("Offene Entscheidungen mit Hintergrund:")]
    assert "Nummer 16, Nummer 15" in overview and "Frage 15 freigeben" not in overview   # nur Nummern
    assert dyn.count("Frage 15 freigeben") == 1                          # einmal, im Hintergrund-Block
    assert "Antwort: Option B OPTLANG-B zweite" in overview              # gewählte Option bleibt
    assert "OPTLANG-A" not in overview                                   # Optionsliste weg


# ----- 9. Board-/Feed-Regel einmal vorn, gleiche FAQ einmal ---------------------------------- #
def test_board_data_block_and_faq_dedupe():
    faq = [{"q": "Wann fertig?", "a": "Heute."}]
    seen: set = set()
    a = board_mod.board_block({"doing": "baut A", "open": [], "done": [], "faq": faq}, "Claude",
                              rules=False, seen=seen)
    b2 = board_mod.board_block({"doing": "baut B", "open": [], "done": [], "faq": list(faq),
                                "meta": [{"kind": "doing", "item": "baut B", "faq": list(faq)}]},
                               "Codex", rules=False, seen=seen)
    assert "Wann fertig" in a and "baut B" in b2 and "Wann fertig" not in b2
    for t in (a, b2):
        assert "dritten Person" not in t and "ersetzt jeden früheren Stand" not in t
    full = board_mod.board_block({"doing": "baut A", "open": [], "done": [], "faq": faq}, "Claude")
    assert "dritten Person" in full                                     # Default unverändert


def test_board_and_feed_rules_once_for_two_agents():
    from agent.activity import activity_block
    from agent.awareness import snapshot_rules

    head = snapshot_rules(en=False, solo=False)
    dyn = "".join(board_mod.board_block({"doing": f"baut {n}", "open": [], "done": []}, n, rules=False)
                  + activity_block([f"10:00:00 Bash: Schritt {n}"], n, rules=False) for n in ("Claude", "Codex"))
    assert "baut Codex" in dyn and "Schritt Claude" in dyn               # Positivkontrolle
    for r in ("ersetzt jeden früheren Stand", "dritten Person", "antworte aus der neuesten Zeile",
              "keine Tool-Namen"):
        assert r not in dyn, r
        assert r in head, r
