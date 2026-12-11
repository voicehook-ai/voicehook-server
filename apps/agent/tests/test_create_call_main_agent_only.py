"""16.10. (Inhaber, "ihr macht das immer falsch"): create_call erzeugt IMMER der Haupt-Agent der
Session, in der der Mensch sitzt, nie ein Subagent, Fork oder Hintergrund-Job; sonst bleibt der
Link in einem Subthread und kommt nie beim Menschen an. Die Regel steht im REST/CLI-join-Kontext
und in jeder öffentlichen Skill-/Doku-Kopie (MCP-Tools seit 17.10. nur sachlich) (Regel: jede Protokolländerung überall)."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from agent import context, mcp_server

ROOT = Path(__file__).resolve().parents[3]
RULE = "never delegate create_call to a subagent"
PUBLIC_COPIES = (
    "skills/voicehook-join/SKILL.md", "skills/voicehook-join/REFERENCE.md",
    "skills/voicehook-join/MULTI-AGENT.md", "skills/voicehook-join-mcp/SKILL.md",
    "web/agent/SKILL.md", "web/agent/REFERENCE.md", "web/agent/MULTI-AGENT.md",
    "web/agent/mcp/SKILL.md", "web/agent/OPERATOR-PROTOCOL.md", "web/docs/mcp.html",
)


def _plain(text: str) -> str:
    text = re.sub(r"</?code>|`|\*\*", "", text)
    return " ".join(text.lower().split())


@pytest.mark.parametrize("path", PUBLIC_COPIES)
def test_public_copy_names_main_agent_only(path):
    text = _plain((ROOT / path).read_text())
    assert RULE in text, path
    # 19.10.: Link = letzte Zeile der Chat-Nachricht ("last line"), danach join im selben Turn
    assert "main thread" in text and ("last message" in text.replace("final message", "last message")
                                      or "last line" in text), path


def test_skill_pairs_stay_identical():
    for a, b in (("skills/voicehook-join/SKILL.md", "web/agent/SKILL.md"),
                 ("skills/voicehook-join/REFERENCE.md", "web/agent/REFERENCE.md"),
                 ("skills/voicehook-join/MULTI-AGENT.md", "web/agent/MULTI-AGENT.md"),
                 ("skills/voicehook-join-mcp/SKILL.md", "web/agent/mcp/SKILL.md")):
        assert (ROOT / a).read_bytes() == (ROOT / b).read_bytes(), (a, b)


def test_join_context_names_main_agent_only():
    # REST/CLI-Kontext; MCP liefert nur Fakten (Directory-Checkliste 17.10., Regel im Skill)
    for lang in ("de", "en"):
        for mode in ("normal", "live"):
            rule = RULE if lang == "en" else "delegiere create_call nie an einen subagenten"
            assert rule in _plain(context.instructions(lang, mode)), (lang, mode)


def test_create_call_rule_lives_in_skill_not_in_tool_description():
    # Directory-Checkliste (17.10.): Beschreibung sagt, was das Tool tut; die Regel steht im Skill
    tools = asyncio.run(mcp_server.build().list_tools())
    desc = next(t for t in tools if t.name == "create_call").description
    assert RULE not in _plain(desc) and RULE not in _plain(mcp_server.INSTRUCTIONS)
    assert RULE in _plain((ROOT / "skills/voicehook-join-mcp/SKILL.md").read_text())
