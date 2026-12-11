"""Default "eine Stimme" (Produktentscheidung 21.10.2026): "Beides soll möglich sein, die CLI ist aber der
gewohnte Weg. Wir wollen in der Regel mit einem Agent reden, der als Router arbeitet, und mit den
anderen über CLI connected sein. Sonst wird das zu wild hier."

Kernsatz-Check wie test_which_path: der Rollentext steht wörtlich (ohne Markdown-Fett) in
Bridge-Skill, MCP-Skill, REFERENCE.md und MULTI-AGENT.md, jeweils auch in der ausgelieferten
Kopie unter web/agent/. Die Solo-Semantik im Code (#522, mehrere Stimmen möglich) bleibt.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CORE = ("Default: one voice. One agent joins with voice and acts as the router; it talks to the human "
        "and routes work. Every other session on the machine connects as a silent helper through the "
        "CLI relay (board, activity, decide), never with voice. Several voiced agents in one call are "
        "possible (each gets its own voice, #522) but only when the human asks for it; otherwise it "
        "gets too noisy.")
CHANNELS = ["skills/voicehook-join/SKILL.md", "skills/voicehook-join/REFERENCE.md",
            "skills/voicehook-join/MULTI-AGENT.md", "skills/voicehook-join-mcp/SKILL.md",
            "web/agent/SKILL.md", "web/agent/REFERENCE.md", "web/agent/MULTI-AGENT.md",
            "web/agent/mcp/SKILL.md"]


def _flat(text: str) -> str:
    return " ".join(text.replace("**", "").split())


def test_one_voice_default_in_every_skill_channel():
    for rel in CHANNELS:
        assert CORE in _flat((ROOT / rel).read_text(encoding="utf-8")), rel


def test_no_dash_in_role_text():
    assert "–" not in CORE and "—" not in CORE
