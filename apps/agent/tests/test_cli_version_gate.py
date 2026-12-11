"""CLI-Versions-Tor (cliversion.py): nur Aufrufer mit X-VH-CLI unterliegen dem Tor.
X-VH-CLI kleiner als cli_min -> 426 mit Update-Befehl; aktuell -> 200 mit cli_min/cli_latest.
curl-Bridge-Join ohne Header, Browser-/Gast-Token und Remote-MCP (/mcp) werden nie abgewiesen,
auch wenn cli_min über jeder denkbaren Version liegt."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from agent import cliversion
from agent.server import app
from agent.tokens import mint_invite

from .test_bridge import (  # noqa: F401  (_env ist autouse, live_server eine Fixture)
    ROOM,
    SECRET,
    FakeRoom,
    _env,
    live_server,
)

UPGRADE = "uv tool install --upgrade voicehook-agent"


@pytest.fixture(autouse=True)
def _versions(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_CLI_MIN", raising=False)
    monkeypatch.delenv("VOICEHOOK_CLI_LATEST", raising=False)
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")  # kein IP-Limit über Tests hinweg


def _token(headers: dict | None = None):
    params = {"room": ROOM, "identity": "claude-devbox-cv01", "invite": "1", "name": "Claude",
              "model": "opus-5.5", "op_invite": mint_invite(ROOM, 600, secret=SECRET)}
    return TestClient(app).get("/api/token", params=params, headers=headers or {})


def _bridge(headers: dict | None = None):
    body = {"invite_url": f"https://voicehook.ai/r/{ROOM}", "name": "Claude", "model": "opus-5.5",
            "invite": mint_invite(ROOM, 600, secret=SECRET)}
    with TestClient(app) as c:
        return c.post("/api/bridge/join", json=body, headers=headers or {})


JOINS = pytest.mark.parametrize("join", [_token, _bridge], ids=["token", "bridge"])


# ----- reine Logik -------------------------------------------------------------

def test_parse_version_numeric_not_lexical():
    assert cliversion.parse_version("0.14.1") == (0, 14, 1)
    assert cliversion.parse_version("0.15") == (0, 15, 0)
    assert cliversion.parse_version("0.14.2.dev1") == (0, 14, 2)
    assert cliversion.parse_version("curl/8.5") is None
    assert cliversion.parse_version("") is None
    assert cliversion.parse_version("0.14.10") > cliversion.parse_version("0.14.9")


def test_only_the_header_counts():
    assert cliversion.client_version({"x-vh-cli": "0.14.1"}) == "0.14.1"
    assert cliversion.client_version({"user-agent": "voicehook-agent/0.1.0"}) is None
    assert cliversion.client_version({"x-vh-cli": "kaputt"}) is None
    assert cliversion.client_version(None) is None


def test_defaults_and_env(monkeypatch):
    assert cliversion.info() == {"cli_min": "0.14.1", "cli_latest": "0.36.3"}
    monkeypatch.setenv("VOICEHOOK_CLI_MIN", "0.15.0")
    monkeypatch.setenv("VOICEHOOK_CLI_LATEST", "0.16.0")
    assert cliversion.info() == {"cli_min": "0.15.0", "cli_latest": "0.16.0"}
    monkeypatch.setenv("VOICEHOOK_CLI_LATEST", "kaputt")  # unlesbar -> Default, nie unter min
    assert cliversion.info() == {"cli_min": "0.15.0", "cli_latest": "0.36.3"}


# ----- Routen --------------------------------------------------------------------

@JOINS
def test_cli_below_min_is_426_with_update_command(join):
    r = join({"X-VH-CLI": "0.14.0"})
    assert r.status_code == 426, r.text
    d = r.json()["detail"]
    assert d["error"] == "cli_outdated" and d["cli_version"] == "0.14.0"
    assert d["cli_min"] == "0.14.1" and d["cli_latest"] == "0.36.3"
    assert d["upgrade"] == UPGRADE
    assert d["upgrade_alternatives"] == ["pip install -U voicehook-agent",
                                         "uvx voicehook-agent@latest"]
    # ohne neue CLI lesbar: Befehl steht in den ersten 200 Zeichen des Bodys
    assert UPGRADE in r.text[:200]
    assert not FakeRoom.instances  # nichts verbunden


@JOINS
@pytest.mark.parametrize("ver", ["0.14.1", "0.14.2", "0.15.0"])
def test_current_cli_ok_and_gets_versions(join, ver):
    r = join({"X-VH-CLI": ver})
    assert r.status_code == 200, r.text
    assert r.json()["cli_min"] == "0.14.1" and r.json()["cli_latest"] == "0.36.3"


@JOINS
@pytest.mark.parametrize("headers", [{}, {"User-Agent": "curl/8.5.0"},
                                     {"User-Agent": "voicehook-agent/0.11.0"},
                                     {"X-VH-CLI": "kaputt"}],
                         ids=["none", "curl", "old-cli-ua-only", "garbage"])
def test_without_cli_header_never_blocked(join, headers, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_CLI_MIN", "99.0.0")
    r = join(headers)
    assert r.status_code == 200, r.text
    assert r.json()["cli_min"] == "99.0.0"


@JOINS
def test_min_from_env_positive_control(join, monkeypatch):
    """Dieselbe CLI fällt durch, sobald VOICEHOOK_CLI_MIN steigt."""
    assert join({"X-VH-CLI": "0.14.1"}).status_code == 200
    monkeypatch.setenv("VOICEHOOK_CLI_MIN", "0.14.2")
    r = join({"X-VH-CLI": "0.14.1"})
    assert r.status_code == 426 and r.json()["detail"]["cli_min"] == "0.14.2"


def test_guest_token_not_gated(monkeypatch):
    """Browser-/Gast-Token (kein invite=1) bleibt unberührt, auch mit altem Header."""
    monkeypatch.setenv("VOICEHOOK_CLI_MIN", "99.0.0")
    params = {"room": ROOM, "identity": "web-user", "invite": mint_invite(ROOM, 600, secret=SECRET)}
    r = TestClient(app).get("/api/token", params=params, headers={"X-VH-CLI": "0.1.0"})
    assert r.status_code == 200, r.text


def test_remote_mcp_join_not_gated(live_server, monkeypatch):  # noqa: F811
    """/mcp (Tool join) läuft nie durch das Tor, auch mit X-VH-CLI weit unter cli_min."""
    monkeypatch.setenv("VOICEHOOK_CLI_MIN", "99.0.0")
    url = f"{live_server}/mcp"
    h = {"accept": "application/json, text/event-stream", "X-VH-CLI": "0.1.0"}
    with httpx.Client(timeout=10, headers=h) as c:
        r = c.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"}}})
        assert r.status_code == 200, r.text
        sid = r.headers.get("mcp-session-id")
        if sid:
            c.headers["mcp-session-id"] = sid
        c.post(url, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        inv = mint_invite(ROOM, 600, secret=SECRET)
        r = c.post(url, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "join", "arguments": {"invite_url": f"https://voicehook.ai/r/{ROOM}?invite={inv}",
                                          "name": "Claude", "model": "opus-5.5"}}})
    assert r.status_code == 200, r.text
    assert '"session"' in r.text and "426" not in r.text and "isError\":true" not in r.text
    assert FakeRoom.instances  # wirklich verbunden (Positivkontrolle)
