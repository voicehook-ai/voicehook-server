"""Claude-Directory-Checkliste (17.10.): Tool-Beschreibungen und Server-Text beschreiben nur,
was ein Tool tut; keine Verhaltensbefehle an den Agenten, keine Werbung in Antworten. Die
Verhaltensregeln stehen im MCP-Skill (skills/voicehook-join-mcp/SKILL.md)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from agent import mcp_server

# Formulierungen, die den Agenten steuern statt das Tool zu beschreiben (Stand vor dem Umbau).
_COMMANDS = re.compile(
    r"\b(MUST|never delegate|do the first_actions|acknowledge (every|within)|call (it|next|join) "
    r"again|keep calling|never stop|end (your|this) turn|your user|call it on every step|"
    r"send the whole board|change it whenever|do not leave)\b", re.IGNORECASE)


def _tools():
    return asyncio.run(mcp_server.build().list_tools())


def test_descriptions_and_instructions_have_no_behavior_commands():
    texts = {"INSTRUCTIONS": mcp_server.INSTRUCTIONS}
    for t in _tools():
        texts[t.name] = t.description
        for arg, prop in t.input_schema.get("properties", {}).items():
            texts[f"{t.name}.{arg}"] = prop.get("description", "")
    rule = mcp_server.JOIN_STAY_RULE
    for name, text in texts.items():
        flat = " ".join(text.split())
        if name in _RULE_TOOLS:  # einzige Ausnahme: genau dieser Satz, nur in diesen drei Tools
            assert rule in flat, name
            flat = flat.replace(rule, "")
        hit = _COMMANDS.search(flat)
        assert hit is None, (name, hit.group(0) if hit else None)


# Ausnahme (Produktentscheidung 21.10., Auftrag B): die harte Regel "nach create_call join wiederholen bis
# connected, Turn nie vorher beenden, dann next in Schleife" steht in create_call, join und next.
# Risiko für die Directory-Prüfung, bewusst in Kauf genommen (PR-Text). Sonst gilt die Liste.
_RULE_TOOLS = ("create_call", "join", "next")


def test_rule_exception_is_exactly_one_sentence_and_still_a_command():
    rule = mcp_server.JOIN_STAY_RULE
    assert _COMMANDS.search(rule)  # Positivkontrolle: ohne Ausnahme würde der Test anschlagen
    texts = [mcp_server.INSTRUCTIONS] + [t.description for t in _tools() if t.name not in _RULE_TOOLS]
    assert not any(rule in " ".join(x.split()) for x in texts)


def test_positive_control_old_wording_is_caught():
    old = "share_text MUST be the very last thing you output; never stop calling next."
    assert _COMMANDS.search(old)


def test_server_text_names_voice_channel_and_skill():
    text = mcp_server.INSTRUCTIONS
    assert "voice channel" in text and "audio" not in text
    assert "https://voicehook.ai/agent/mcp/SKILL.md" in text


def test_server_text_opens_with_harness_and_says_when_a_call_helps():
    """27.11.: Einstieg = Harness-Linie; wann ein Call hilft, beschreibend und nur mit
    Zustimmung des Menschen; Kosten mit den Werten aus freetier.py und web/llms.txt."""
    from agent import freetier  # noqa: PLC0415

    text = " ".join(mcp_server.INSTRUCTIONS.split())
    assert text.startswith("voicehook.ai is a productivity harness for coding agents: the person "
                           "sees which of their coding agents is waiting on a decision and answers it.")
    assert "One board for status, tasks and open decisions across sessions" in text
    assert "A call is useful when" in text and "a call starts only if the person agrees" in text
    assert f"(about {freetier.DISPLAY_MIN['normal']})" in text
    assert "prepaid credit from 10 EUR, no subscription" in text
    llms = (Path(__file__).resolve().parents[3] / "web" / "llms.txt").read_text(encoding="utf-8")
    assert "prepaid credit from 10 EUR, no subscription" in llms


def test_annotations_mark_replacing_tools_destructive():
    a = {t.name: t.annotations for t in _tools()}
    assert a["next"].read_only_hint is True
    for name in ("say", "status", "decide", "leave"):
        assert a[name].destructive_hint is True, name
    for name in ("create_call", "join", "show", "activity"):
        assert a[name].destructive_hint is False, name


def test_facts_drop_behavior_texts_from_context():
    ctx = {"lang": "de", "mode": "normal", "instructions": "x", "first_actions": ["y"],
           "functions": ["next"], "rules": "z", "skill_url": "u"}
    assert mcp_server._facts(ctx) == {"lang": "de", "mode": "normal", "functions": ["next"],
                                      "skill_url": "u"}


def test_waiting_message_follows_reason():
    assert mcp_server._waiting_fact("not_opened") == mcp_server.WAITING_FACT
    left = mcp_server._waiting_fact("left")
    assert left.startswith("The person left the call") and "join" not in left


def test_annotations_carry_tool_title():
    for t in _tools():
        assert t.title and t.annotations.title == t.title, t.name


def test_every_parameter_has_a_type():
    # Directory-Portal (17.10.): send_data.payload ohne type im inputSchema abgelehnt.
    for t in _tools():
        for arg, prop in t.input_schema.get("properties", {}).items():
            assert {"type", "anyOf", "$ref", "enum"} & prop.keys(), (t.name, arg)
    sd = next(t for t in _tools() if t.name == "send_data")
    types = {p["type"] for p in sd.input_schema["properties"]["payload"]["anyOf"]}
    assert {"object", "array", "string", "number", "boolean"} <= types


def test_positive_control_untyped_parameter_is_caught():
    assert not {"type", "anyOf", "$ref", "enum"} & {"description": "x", "default": None}.keys()


def test_favicon_files_are_real_images():
    web = Path(__file__).resolve().parents[3] / "web"
    assert (web / "favicon.ico").read_bytes()[:4] == b"\x00\x00\x01\x00"
    assert (web / "favicon.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
