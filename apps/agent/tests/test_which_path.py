"""Pfadwahl MCP / CLI / Bridge (Produktentscheidung 19.10.2026, Entscheidung "A"): jeder Kanal sagt dasselbe.

Kanon: web/agent/_snippets/which-path.md. Der Kernsatz steht wörtlich in Skills, Referenz,
Multi-Agent-Regeln, im Kontext von Bridge und CLI und im bridge_mode-Hinweis. MCP-Tool-
Beschreibungen, Server-INSTRUCTIONS und die Docs-Seite tragen die sachliche Form (Directory:
keine Befehle), geprüft über den Teilsatz "cannot see the user's local sessions".
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from agent import bridge_routes, context, mcp_server

ROOT = Path(__file__).resolve().parents[3]
SNIPPET = ROOT / "web" / "agent" / "_snippets" / "which-path.md"
CORE = ("MCP/bridge = one agent in the call; activity lines are only what that agent writes by hand. "
        "For several agents/sessions on one machine working on one call, use the voicehook-agent CLI "
        "(pro): its multi-session relay + Claude Code hook feed the live activity log, status and "
        "decisions of ALL local sessions into the call automatically. MCP/bridge run on the server "
        "and cannot see the user's local sessions.")
FACT_PART = "cannot see the user's local sessions"
TABLE_HEAD = '## Which path: MCP, CLI or bridge? (Produktentscheidung 19.10.2026, decision "A")'
CORE_CHANNELS = ["web/agent/SKILL.md", "web/agent/mcp/SKILL.md", "web/agent/REFERENCE.md",
                 "web/agent/MULTI-AGENT.md", "skills/voicehook-join/SKILL.md",
                 "skills/voicehook-join-mcp/SKILL.md", "skills/voicehook-join/REFERENCE.md",
                 "skills/voicehook-join/MULTI-AGENT.md", "web/agent/_snippets/which-path.md"]
TABLE_CHANNELS = ["web/agent/mcp/SKILL.md", "web/agent/REFERENCE.md", "web/agent/_snippets/which-path.md"]


def _flat(text: str) -> str:
    return " ".join(text.split())


def has_core(text: str) -> bool:
    return CORE in _flat(text)


def _table_rows(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.startswith(("| **MCP**", "| **CLI**", "| **Bridge**"))]


def test_constant_is_the_canonical_sentence():
    assert context.WHICH_PATH == CORE
    assert has_core(SNIPPET.read_text(encoding="utf-8"))
    assert _flat(context.WHICH_PATH_FACT) in _flat(SNIPPET.read_text(encoding="utf-8"))


def test_core_sentence_in_every_doc_channel():
    for rel in CORE_CHANNELS:
        assert has_core((ROOT / rel).read_text(encoding="utf-8")), rel


def test_table_identical_where_it_stands():
    canon = _table_rows(SNIPPET.read_text(encoding="utf-8"))
    assert len(canon) == 3
    for rel in TABLE_CHANNELS:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert TABLE_HEAD in text and _table_rows(text) == canon, rel
        assert "**Why the CLI stays:**" in text and "**Cards from the CLI (0.21.0+):**" in text, rel


def test_bridge_and_cli_context_and_notice_carry_core():
    for lang in ("de", "en"):
        for surface in ("http", "cli"):
            assert has_core(context.block(lang=lang, mode="normal", surface=surface)["instructions"])
    assert has_core(bridge_routes.NOTICE["text"])


def test_mcp_texts_carry_fact_form_without_commands():
    from agent.tests.test_mcp_directory import _COMMANDS  # noqa: PLC0415

    tools = {t.name: t for t in asyncio.run(mcp_server.build().list_tools())}
    for name, text in (("INSTRUCTIONS", mcp_server.INSTRUCTIONS), ("join", tools["join"].description)):
        assert FACT_PART in text and context.WHICH_PATH_FACT in text, name
        # einzige Ausnahme (Produktentscheidung 21.10.): die harte Regel in create_call/join/next
        assert _COMMANDS.search(_flat(text).replace(mcp_server.JOIN_STAY_RULE, "")) is None, name
    assert not re.search(r"\buse\b", context.WHICH_PATH_FACT)
    assert FACT_PART in _flat((ROOT / "web" / "docs" / "mcp.html").read_text(encoding="utf-8"))


def test_no_dashes_in_new_texts():
    for text in (CORE, context.WHICH_PATH_FACT, SNIPPET.read_text(encoding="utf-8")):
        assert not re.search("[–—]", text)


def test_positive_control_old_text_fails():
    old = ("Pro features (WebRTC direct, multi-session relay, local files, persona file, "
           "self-update) need the CLI (REFERENCE.md).")
    assert not has_core(old)
    assert FACT_PART not in old
    assert has_core("x " + CORE.replace(". ", ".\n  ") + " y")  # Zeilenumbruch zählt nicht
