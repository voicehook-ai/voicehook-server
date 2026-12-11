"""Öffentliche MCP-Konnektor-Doku /docs/mcp (09.10.2026): Seite da, Caddy-Route da,
keine Drittanbieter-Ressourcen, keine Gedankenstriche/Emojis, alle Tools aus mcp_server."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PAGE = ROOT / "web" / "docs" / "mcp.html"
ALLOWED = ("https://voicehook.ai", "https://github.com/voicehook-ai/")
HELPER_TOOLS = ("helper_credential", "helper_status", "helper_activity", "helper_show", "helper_decide", "helper_next")


def _html() -> str:
    return PAGE.read_text(encoding="utf-8")


def test_page_exists_and_is_routed():
    assert PAGE.is_file()
    cf = (ROOT / "infra" / "caddy" / "Caddyfile.tmpl").read_text()
    assert "rewrite /docs/mcp /docs/mcp.html" in cf


def test_no_external_resources():
    html = _html()
    for url in re.findall(r'(?:href|src)="(https?://[^"]+)"', html):
        assert url.startswith(ALLOWED), url
    # Keine nachgeladenen Ressourcen von außen (Fonts, Skripte, Styles, Bilder)
    assert not re.search(r'<(script|img|iframe)[^>]+src="https?://', html)
    # canonical lädt nichts nach (Prüfung #1010, Punkt 3), nur auf die eigene Adresse
    assert not re.search(r'<link(?![^>]*rel="canonical")[^>]+href="https?://', html)
    assert re.findall(r'<link rel="canonical" href="([^"]+)"', html) == ["https://voicehook.ai/docs/mcp"]
    assert "@import" not in html and "url(http" not in html


def test_no_dashes_no_emojis():
    html = _html()
    assert "—" not in html and "–" not in html
    assert not re.search(r"[\U0001F300-\U0001FAFF☀-➿]", html)


def test_lists_every_mcp_tool():
    src = (ROOT / "apps" / "agent" / "mcp_server.py").read_text()
    html = _html()
    for name in ("create_call", "join", "next", "say", "status", "activity", "show", "ui", "decide", "decisions", "send_data",
                 "add_vocab", "leave", "tasks", "task", "goals", "feedback", *HELPER_TOOLS):
        assert re.search(rf"^    async def {name}_?\(", src, re.M), name  # Tool gibt es noch
        assert f"<code>{name}</code></h3>" in html, name
    # Kein Tool im Server, das die Seite nicht nennt (Funktionen direkt unter build()).
    defs = {n.rstrip("_") for n in re.findall(r"^    async def (\w+)\(", src, re.M)
            if not n.startswith("_") and n not in ("startup", "shutdown")}
    assert defs == {"create_call", "join", "next", "say", "status", "activity", "show", "ui", "decide", "decisions", "send_data",
                    "add_vocab", "leave", "tasks", "task", "goals", "feedback", *HELPER_TOOLS}, defs


def test_create_call_section_matches_code():
    """Abschnitt "Your agent can call you": Wartezeit, Ablauf und Limits wie in agent_call."""
    from agent import agent_call  # noqa: PLC0415

    html = _html()
    assert "<h2>Your agent can call you</h2>" in html
    assert f"waits up to {int(agent_call.JOIN_WAIT_S)} seconds" in html
    assert f"expires after {int(agent_call.DEFAULT_TTL_S // 60)} minutes" in html
    d = agent_call.DEFAULTS
    assert f"{d['VH_AGENT_CALL_PER_IP_H']} per hour per IP address" in html
    assert f"{d['VH_AGENT_CALL_EGRESS_H']} per hour per egress network" in html
    assert f"{d['VH_AGENT_CALL_TOTAL_H']} per hour overall" in html
    for code in ("402", "409", "410"):
        assert f"<code>{code}</code>" in html, code


def test_tool_limits_and_values_match_code():
    """Grenzen und Werte aus dem Code stehen auf der Seite (Abgleich mit tools/list, 10.10.)."""
    from agent import cards, chip, mcp_server  # noqa: PLC0415

    html = _html()
    for p in cards.PANELS:
        assert f"<code>{p}</code>" in html, p
    assert f"max {chip.LABEL_MAX} characters" in html
    assert f"default {int(mcp_server.NEXT_DEFAULT_S)}, max {int(mcp_server.NEXT_MAX_S)}" in html
    for s in ("<code>share_text</code>", "<code>503</code>", "/agent/MULTI-AGENT.md",
              "max 160 characters", "max 40 characters", "max 80 characters", "max 400 characters"):
        assert s in html, s
