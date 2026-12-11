"""Auftrag Produktentscheidung 21.10. (B+C): MCP-Agenten traten nach create_call nicht selbst bei. join
wartete 50 s, lieferte waiting_for_human, der Agent beendete den Turn und schlief ein.

B) Harte Regel in create_call/join/next, waiting_for_human mit `next_action`, join wartet in
   Claude-Clients länger (unter dem 240-s-Limit von claude.ai/Desktop), sonst 50 s
   (Cursor/ChatGPT brechen nach ~60 s ab).
C) Lokaler Claude Code (User-Agent "claude-code/<ver> (cli)" oder clientInfo "claude-code")
   bekommt `local_cli_hint` mit Installationsbefehl; claude.ai und Cloud nicht."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp_types import Implementation

from agent import agent_call, bridge, mcp_server
from agent.agent_call import join_wait_claude_s as REAL_JOIN_WAIT_CLAUDE_S

from .test_agent_call import _agent_call_env, _create, mcp_url  # noqa: F401
from .test_bridge import _env, live_server  # noqa: F401
from .test_mcp_server import _data, _run

ROOT = Path(__file__).resolve().parents[3]
CC_LOCAL_UA = "claude-code/2.1.200 (cli)"


def _client(url: str, ua: str | None = None, **kw) -> Client:
    if ua is None:
        return Client(url, mode="legacy", **kw)
    http = create_mcp_http_client(headers={"User-Agent": ua})
    return Client(streamable_http_client(url, http_client=http), mode="legacy", **kw)


async def _create_and_wait(c: Client) -> tuple[dict, dict, float]:
    call = await _create(c)
    t0 = time.monotonic()
    r = _data(await c.call_tool("join", {"invite_url": call["operator_invite_url"], "label": "C"}))
    return call, r, time.monotonic() - t0


# ----- Erkennung des Clients ---------------------------------------------------------------

@pytest.mark.parametrize(("kw", "kind"), [
    ({"user_agent": "claude-code/2.1.200 (cli)"}, "claude_code_local"),
    ({"user_agent": "claude-code/2.1.200"}, "claude_code_local"),
    ({"user_agent": "claude-code/2.1.200 (claude-vscode, agent-sdk/0.2)"}, "claude_code_local"),
    ({"user_agent": "claude-code/2.1.200 (remote)"}, "claude_code_cloud"),
    ({"user_agent": "claude-code/2.1.200 (sdk-py)"}, "claude_code_cloud"),
    ({"user_agent": "claude-code/2.1.200 (claude-code-github-action)"}, "claude_code_cloud"),
    ({"user_agent": "claude-code/2.1.200 (github-action)"}, "claude_code_cloud"),
    ({"client_name": "claude-code"}, "claude_code_local"),
    ({"client_name": "claude-ai", "ip": "203.0.113.9"}, "claude_ai"),
    ({"user_agent": "python-httpx/0.28", "ip": "160.79.105.7"}, "claude_ai"),
    ({"user_agent": "Cursor/1.7", "ip": "203.0.113.9"}, "other"),
    ({"user_agent": "openai-mcp/1.0.0", "ip": "203.0.113.9"}, "other"),
    ({}, "other"),
])
def test_client_kind(monkeypatch, kw, kind):
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "160.79.104.0/21")
    assert mcp_server.client_kind(**kw) == kind


def test_join_wait_per_client_stays_under_known_limits(monkeypatch):
    monkeypatch.setattr(agent_call, "join_wait_claude_s", REAL_JOIN_WAIT_CLAUDE_S)
    monkeypatch.setattr(agent_call, "JOIN_WAIT_S", 50.0)
    monkeypatch.delenv("VH_MCP_JOIN_WAIT_CLAUDE_S", raising=False)
    # claude.ai/Desktop: 240 s Wanduhr je Remote-Tool-Aufruf; Cursor/ChatGPT: ~60 s
    for kind in ("claude_ai", "claude_code_local", "claude_code_cloud"):
        assert mcp_server.join_wait_s(kind) == 200.0 < 240.0
    assert mcp_server.join_wait_s("other") == 50.0 < 60.0
    monkeypatch.setenv("VH_MCP_JOIN_WAIT_CLAUDE_S", "120")
    assert mcp_server.join_wait_s("claude_ai") == 120.0
    monkeypatch.setenv("VH_MCP_JOIN_WAIT_CLAUDE_S", "999")
    assert mcp_server.join_wait_s("claude_ai") == agent_call.JOIN_WAIT_CLAUDE_MAX_S == 230.0
    for bad in ("x", "-5", "0", "nan"):
        monkeypatch.setenv("VH_MCP_JOIN_WAIT_CLAUDE_S", bad)
        assert mcp_server.join_wait_s("claude_ai") == 200.0, bad


# ----- B: Wartezeit, next_action, Regel in den Beschreibungen --------------------------------

def test_join_waits_longer_for_claude_and_says_join_again(mcp_url, monkeypatch):  # noqa: F811
    """Claude-Client (Egress-Netz, hier 127.0.0.0/8) wartet länger als JOIN_WAIT_S; die Antwort
    sagt ausdrücklich: join sofort erneut aufrufen. Positivkontrolle: anderer Client = JOIN_WAIT_S."""
    monkeypatch.setattr(agent_call, "join_wait_claude_s", REAL_JOIN_WAIT_CLAUDE_S)
    monkeypatch.setattr(agent_call, "JOIN_WAIT_S", 0.3)
    monkeypatch.setattr(agent_call, "JOIN_PROGRESS_S", 0.2)
    monkeypatch.setenv("VH_MCP_JOIN_WAIT_CLAUDE_S", "1.5")
    seen: list[float] = []

    async def on_progress(p, t, m):
        seen.append(t)

    async def go():
        async with _client(mcp_url) as c:
            call = await _create(c)
            t0 = time.monotonic()
            r = await c.call_tool("join", {"invite_url": call["operator_invite_url"], "label": "C"},
                                  progress_callback=on_progress)
            return _data(r), time.monotonic() - t0
    r, took = _run(go())
    assert r["status"] == "waiting_for_human" and took >= 1.4
    assert seen and seen[0] == 1.5                       # Progress-Keepalive mit der echten Dauer
    na = r["next_action"]
    assert na == agent_call.NEXT_ACTION and "Call join again right now" in na
    assert "do not end your turn" in na and "next in a loop" in na
    assert "local_cli_hint" not in r                     # claude.ai: kein CLI-Hinweis

    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "")      # Positivkontrolle: unbekannter Client
    monkeypatch.setattr(bridge, "egress_trusted", lambda ip: False)
    _, r2, took2 = _run(_go_plain(mcp_url))
    assert r2["status"] == "waiting_for_human" and took2 < 1.0
    assert r2["next_action"] == agent_call.NEXT_ACTION


async def _go_plain(url: str):
    async with _client(url, ua="Cursor/1.7") as c:
        return await _create_and_wait(c)


def test_rest_bridge_waiting_also_has_next_action(live_server):  # noqa: F811
    out = agent_call.waiting(_new_room(), "not_opened", 100.0)
    assert out["next_action"] == agent_call.NEXT_ACTION and out["retry"] is True


def _new_room() -> str:
    room = "join-stay-room-AB12"
    agent_call.create(room, "de")
    return room


def test_hard_rule_in_create_call_join_next_only():
    tools = {t.name: " ".join(t.description.split())
             for t in asyncio.run(mcp_server.build().list_tools())}
    rule = mcp_server.JOIN_STAY_RULE
    for name in ("create_call", "join", "next"):
        assert rule in tools[name], name
    assert sorted(n for n, d in tools.items() if rule in d) == ["create_call", "join", "next"]
    assert rule not in mcp_server.INSTRUCTIONS
    assert "show share_text to your user as text first" in rule and "until it returns `session`" in rule
    assert "never end your turn before" in rule and "keep calling next in a loop" in rule
    assert "–" not in rule and "—" not in rule


# ----- C: lokaler Claude Code bekommt den CLI-Hinweis --------------------------------------

def test_local_claude_code_gets_cli_hint_cloud_and_claude_ai_not(mcp_url):  # noqa: F811
    async def go(ua):
        async with _client(mcp_url, ua=ua) as c:
            return await _create_and_wait(c)
    call, r, _ = _run(go(CC_LOCAL_UA))
    for out in (call, r):
        assert out["local_cli_hint"] == mcp_server.LOCAL_CLI_HINT
    assert mcp_server.CLI_INSTALL in r["local_cli_hint"] and "voicehook-agent" in r["local_cli_hint"]
    for ua in ("claude-code/2.1.200 (remote)", None):   # Cloud-Sandbox und claude.ai: MCP ohne Hinweis
        call, r, _ = _run(go(ua))
        assert "local_cli_hint" not in call and "local_cli_hint" not in r, ua


def test_fake_client_info_claude_code_gets_hint(mcp_url):  # noqa: F811
    """clientInfo aus dem MCP-Envelope (Protokoll 2026-07-28, auch stateless je Anfrage)."""
    async def go(name):
        info = Implementation(name=name, version="2.1.200")
        async with Client(mcp_url, mode="2026-07-28", client_info=info) as c:
            return await _create(c)
    assert _run(go("claude-code"))["local_cli_hint"] == mcp_server.LOCAL_CLI_HINT
    assert "local_cli_hint" not in _run(go("some-other-client"))  # Positivkontrolle


# ----- C erweitert: weitere lokale Clients mit Shell (clientInfo.name, Quellen in mcp_server) --

LOCAL_SHELL_NAMES = (
    "cursor-vscode", "windsurf-client", "Windsurf", "Visual Studio Code",
    "Visual Studio Code - Insiders", "Visual-Studio-Code", "Cline", "Roo Code", "Roo-Code",
    "continue-client", "continue-cli-client", "Zed", "codex-mcp-client", "gemini-cli-mcp-client",
    "opencode", "kilo", "Kilo-Code", "goose-cli", "goose-desktop", "goose",
    "github-copilot-developer", "Q-DEV-CLI",
)
# Kein Hinweis: claude.ai/Claude Desktop (Remote über Anthropic), ChatGPT, Le Chat, unklare Namen
NO_HINT_NAMES = ("claude-ai", "ChatGPT", "openai-mcp", "Mistral", "Codex", "cursor", "some-other-client", "")


@pytest.mark.parametrize("name", LOCAL_SHELL_NAMES)
def test_local_shell_clients_by_client_info(monkeypatch, name):
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "160.79.104.0/21")
    kind = mcp_server.client_kind(client_name=name, ip="203.0.113.9")
    assert kind == "local_shell" and mcp_server.wants_cli_hint(kind)
    # Positivkontrolle: derselbe Name aus dem Anthropic-Egress = Remote-Connector, kein Hinweis
    kind = mcp_server.client_kind(client_name=name, ip="160.79.105.7")
    assert kind == "claude_ai" and not mcp_server.wants_cli_hint(kind)


@pytest.mark.parametrize("name", NO_HINT_NAMES)
def test_remote_and_unknown_clients_get_no_hint(monkeypatch, name):
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "160.79.104.0/21")
    assert not mcp_server.wants_cli_hint(mcp_server.client_kind(client_name=name, ip="203.0.113.9"))


def test_codex_user_agent_and_join_wait_for_local_shell(monkeypatch):
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "")
    assert mcp_server.client_kind(user_agent="codex-mcp-client/0.50.0") == "local_shell"
    assert mcp_server.client_kind(user_agent="Cursor/1.7") == "other"
    # Nicht-Claude-Clients behalten die kurze Wartezeit (~60-s-Limits, z. B. Cursor)
    assert mcp_server.join_wait_s("local_shell") == agent_call.JOIN_WAIT_S


def test_fake_client_info_local_clients_get_hint_remote_not(mcp_url, monkeypatch):  # noqa: F811
    """Ende zu Ende: Fake-clientInfo je Client über den MCP-Envelope, create_call und join.
    Positivkontrolle: claude-ai und ein unbekannter Client ohne Hinweis."""
    monkeypatch.setattr(agent_call, "JOIN_WAIT_S", 0.2)
    monkeypatch.setattr(bridge, "egress_trusted", lambda ip: False)
    monkeypatch.setattr(agent_call, "rate_error", lambda ip, **kw: None)  # 25 Calls von einer IP

    async def go(names):
        out = {}
        for name in names:
            info = Implementation(name=name, version="1.0.0")
            async with Client(mcp_url, mode="2026-07-28", client_info=info) as c:
                call = await _create(c)
                r = _data(await c.call_tool("join", {"invite_url": call["operator_invite_url"],
                                                     "label": "C"}))
                out[name] = (call, r)
        return out
    res = _run(go(LOCAL_SHELL_NAMES + ("claude-ai", "ChatGPT", "some-other-client")))
    for name in LOCAL_SHELL_NAMES:
        call, r = res[name]
        assert r["status"] == "waiting_for_human", name
        assert call["local_cli_hint"] == r["local_cli_hint"] == mcp_server.LOCAL_CLI_HINT, name
    for name in ("claude-ai", "ChatGPT", "some-other-client"):
        call, r = res[name]
        assert "local_cli_hint" not in call and "local_cli_hint" not in r, name


def test_hint_text_neutral_and_pinned():
    h = mcp_server.LOCAL_CLI_HINT
    assert mcp_server.CLI_INSTALL in h and "Claude Code" in h and "Cursor" in h
    assert "–" not in h and "—" not in h
    from agent.tests.test_mcp_directory import _COMMANDS  # noqa: PLC0415
    assert _COMMANDS.search(h) is None  # kein "your user" o. ä. im Hinweis


def test_cli_pin_matches_reference_doc():
    """Installationsbefehl im Hinweis = gepinnter, geprüfter Commit aus der öffentlichen Doku."""
    ref = (ROOT / "web/agent/REFERENCE.md").read_text()
    pins = set(re.findall(r"voicehook-agent@([0-9a-f]{40})", ref))
    assert pins == {mcp_server.CLI_PIN}, pins


def test_hint_never_logged(mcp_url, caplog):  # noqa: F811
    async def go():
        async with _client(mcp_url, ua=CC_LOCAL_UA) as c:
            return await _create_and_wait(c)
    with caplog.at_level("DEBUG"):
        _run(go())
    assert "claude-code/" not in caplog.text and "local_cli_hint" not in caplog.text



def test_skills_carry_the_hard_rule_and_new_order():
    """MCP-Skill, curl-Skill, REFERENCE und Protokoll: Link als Text ZUERST, dann join bis
    session, Turn nie vorher beenden; Claude-Code-Pfad mit Hintergrund-Watcher bleibt."""
    mcp = (ROOT / "skills/voicehook-join-mcp/SKILL.md").read_text()
    assert mcp == (ROOT / "web/agent/mcp/SKILL.md").read_text()
    for f in ("SKILL.md", "REFERENCE.md"):
        assert (ROOT / "skills/voicehook-join" / f).read_text() == (ROOT / "web/agent" / f).read_text()
    flat = " ".join(mcp.split())
    assert "HARD RULE after `create_call`: join again until connected, never end your turn before" in flat
    assert "FIRST write `share_text`, verbatim, as text" in flat and "THEN call `join`" in flat
    assert "Never end your turn while the answer is `waiting_for_human`" in flat
    assert "`local_cli_hint`" in flat and "FIRST start the background watcher" in flat
    # alter Ablauf ohne Hintergrund-Befehle (Turn mit Link beenden, auf "offen" warten) ist weg
    assert "when your user says the link is open" not in flat
    for f in ("skills/voicehook-join/SKILL.md", "skills/voicehook-join/REFERENCE.md",
              "web/agent/OPERATOR-PROTOCOL.md"):
        t = " ".join((ROOT / f).read_text().split())
        assert "again until connected" in t and "never end" in t.lower(), f
        assert "when your user says the link is open" not in t and "joins when the user says" not in t, f
    for f in ("skills/voicehook-join-mcp/SKILL.md", "skills/voicehook-join/SKILL.md",
              "web/agent/OPERATOR-PROTOCOL.md"):  # REFERENCE.md hat Alt-Striche außerhalb dieses PRs
        assert "–" not in (ROOT / f).read_text() and "—" not in (ROOT / f).read_text(), f
