"""/api/host-call ("Mit Delta sprechen") liefert wie /api/invite-room eine invite_url mit
HMAC-Einladung. Ohne sie war der Einladungslink der Plus-Pill nur /r/<slug> und ein
Agent bekam mit VH_REQUIRE_OPERATOR_INVITE=1 ein 403 "operator invite required"."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from agent import bridge
from agent import server as srv
from agent.server import CALL_LEASE_S, app
from agent.tokens import verify_invite

from .test_bridge import FakePart, FakeRoom

SECRET = "test-secret-do-not-use"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("INVITE_SECRET", SECRET)
    monkeypatch.setenv("LIVEKIT_API_KEY", "API_TEST")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "secret_test_value")
    monkeypatch.setenv("LIVEKIT_URL", "wss://rtc.test")
    monkeypatch.setenv("VOICEHOOK_PUBLIC_URL", "https://voicehook.test")
    monkeypatch.delenv("VH_REQUIRE_OPERATOR_INVITE", raising=False)
    monkeypatch.delenv("VOICEHOOK_BRIDGE_LIVEKIT_URL", raising=False)
    monkeypatch.setattr(srv, "_ensure_agent_dispatched", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "REGISTRY", bridge.Registry())
    monkeypatch.setattr(bridge, "ROOM_FACTORY", FakeRoom)
    monkeypatch.setattr(bridge, "ROOM_OPTIONS", lambda: None)
    monkeypatch.setattr(bridge, "ALIVE_EVERY_S", 0)
    FakeRoom.instances = []
    FakeRoom.fail_connect = False
    FakeRoom.peers = [FakePart("voice-ai-1", kind=4), FakePart("host-user", kind=0)]
    yield


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _host_call(c: TestClient, ip: str) -> dict:
    r = c.post("/api/host-call", json={"identity": "host-1"}, headers={"x-forwarded-for": ip})
    assert r.status_code == 200, r.text
    return r.json()


def _invite_of(url: str) -> str:
    return parse_qs(urlparse(url).query)["invite"][0]


def test_host_call_returns_invite_url_with_valid_op_invite(client):
    body = _host_call(client, "10.9.0.1")
    room = body["room"]
    assert body["invite_url"].startswith(f"https://voicehook.test/r/{room}?invite=")
    assert body["expires_in"] == CALL_LEASE_S
    verdict = verify_invite(_invite_of(body["invite_url"]), room)
    assert verdict.valid, verdict.reason
    # token/url/room/identity bleiben wie bisher (Web-Client liest sie unverändert)
    assert body["identity"] == "host-1" and body["url"] == "wss://rtc.test"
    assert body["token"].count(".") == 2


def test_host_call_invite_is_bound_to_its_room(client):
    a = _host_call(client, "10.9.0.2")
    b = _host_call(client, "10.9.0.2")
    assert not verify_invite(_invite_of(a["invite_url"]), b["room"]).valid


def test_flag1_cli_join_with_host_call_link_ok_without_invite_403(client, monkeypatch):
    monkeypatch.setenv("VH_REQUIRE_OPERATOR_INVITE", "1")
    body = _host_call(client, "10.9.0.3")
    room, inv = body["room"], _invite_of(body["invite_url"])
    base = {"room": room, "identity": "claude-op-1", "invite": "1"}
    ok = client.get("/api/token", params={**base, "op_invite": inv})
    assert ok.status_code == 200, ok.text
    assert ok.json()["room"] == room
    bare = client.get("/api/token", params=base)  # alter Link /r/<slug>: Gegenprobe
    assert bare.status_code == 403
    assert bare.json()["detail"] == "operator invite required"


def test_flag1_bridge_join_with_host_call_link_ok_without_invite_403(client, monkeypatch):
    monkeypatch.setenv("VH_REQUIRE_OPERATOR_INVITE", "1")
    body = _host_call(client, "10.9.0.4")
    ok = client.post("/api/bridge/join", json={"invite_url": body["invite_url"],
                                              "name": "Claude", "model": "opus-5.5"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["room"] == body["room"]
    bare = client.post("/api/bridge/join", json={
        "invite_url": f"https://voicehook.test/r/{body['room']}", "name": "Claude", "model": "opus-5.5"})
    assert bare.status_code == 403
    assert bare.json()["detail"] == "operator invite required"


def test_voice_html_normal_call_link_carries_invite():
    """vhStartCall: Einladung aus tok.invite_url gilt im Normal- UND Live-Modus."""
    html = (Path(__file__).resolve().parents[3] / "web" / "voice.html").read_text(encoding="utf-8")
    body = html[html.index("async function vhStartCall()"):]
    body = body[:body.index("\n}\n")]
    # 28.10.: agent_invite des Servers (Inhaber "ow", Gast mit "ow"-Link klassisch) zuerst
    assert re.search(r"const inv = tok\.agent_invite \|\| VH_INVITE \|\| vhLiveInviteParam\(tok\);", body)
    assert "tok.vhLive ? vhLiveInviteParam(tok)" not in body
