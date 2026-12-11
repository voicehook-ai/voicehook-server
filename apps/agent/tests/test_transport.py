"""Transport-Chip (Produktentscheidung 19.10.2026): der Server misst, wie ein Operator verbunden ist, und
schreibt es als LiveKit-Attribut vh.transport in den Token ("cli" | "bridge" | "mcp").
Nie Selbstauskunft: ein Query-Parameter des Aufrufers ändert es nicht, und der Token gewährt
kein canUpdateOwnMetadata (der Client kann Attribute nicht selbst setzen)."""

from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient

from agent import bridge_routes
from agent import server as srv
from agent.server import app, operator_transport
from agent.tests.test_bridge import ROOM, FakeRoom, _env, _join  # noqa: F401  (_env: autouse)


def _claims(token: str) -> dict:
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def _lk_attrs() -> dict:
    return _claims(FakeRoom.instances[-1].connected_with[1])["attributes"]


@pytest.mark.parametrize("via_http,surface,want", [
    (True, "", "cli"),
    (True, "mcp", "cli"),       # HTTP-Aufrufer verbindet sich selbst per WebRTC: immer CLI
    (True, "http", "cli"),
    (False, "http", "bridge"),
    (False, "", "bridge"),
    (False, "mcp", "mcp"),
    (False, "quatsch", "bridge"),
])
def test_operator_transport(via_http, surface, want):
    assert operator_transport(via_http=via_http, surface=surface) == want


def test_cli_token_over_http_is_cli_and_not_spoofable(monkeypatch):
    """GET /api/token?invite=1 (voicehook-agent CLI, direkter LiveKit-Teilnehmer) -> "cli",
    auch wenn der Aufrufer bridge_surface=mcp/http mitschickt."""
    for fn in ("_operator_invite_gate", "_require_active_room", "_require_human_for_operator",
               "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    with TestClient(app) as c:
        for extra in ("", "&bridge_surface=mcp", "&bridge_surface=http"):
            r = c.get(f"/api/token?room={ROOM}&identity=claude-cli-1&invite=1&name=Claude{extra}")
            assert r.status_code == 200, r.text
            claims = _claims(r.json()["token"])
            assert claims["attributes"]["vh.transport"] == "cli", extra
            assert "canUpdateOwnMetadata" not in claims["video"]  # Attribut nicht vom Client änderbar


def test_bridge_rest_join_is_bridge():
    """POST /api/bridge/join (curl, Plugin, CLI --transport bridge) -> "bridge"."""
    with TestClient(app) as c:
        _join(c)
        attrs = _lk_attrs()
        assert attrs["vh.transport"] == "bridge"
        assert attrs["vh.role"] == "agent"


def test_mcp_join_is_mcp():
    """Einstieg /mcp (Tool join -> join_session surface="mcp") -> "mcp", obwohl die Session
    intern auf der Bridge läuft."""
    with TestClient(app) as c:
        req = bridge_routes.JoinRequest(invite_url=f"https://voicehook.ai/r/{ROOM}",
                                        name="Claude", model="opus-5.5")
        c.portal.call(lambda: bridge_routes.join_session(req, "203.0.113.9", surface="mcp"))
        assert _lk_attrs()["vh.transport"] == "mcp"


def test_mcp_tool_join_uses_mcp_surface():
    import inspect

    from agent import mcp_server

    assert 'surface="mcp"' in inspect.getsource(mcp_server)
    assert "bridge_surface=surface" in inspect.getsource(bridge_routes.join_session)


@pytest.mark.parametrize("surface,want", [("http", "bridge"), ("mcp", "mcp"), ("", "bridge")])
def test_restore_keeps_transport(monkeypatch, surface, want):
    """Neustart von voicehook-http: die wiederhergestellte Session behält ihren Transport."""
    seen: dict = {}
    monkeypatch.setattr(srv, "_require_active_room", lambda room: None)
    monkeypatch.setattr(srv, "_require_human_for_operator", lambda room: None)
    monkeypatch.setattr(srv, "mint_livekit_token", lambda **kw: seen.update(kw) or "tok")
    srv.bridge_restore_token("r1", "op-bridge-1", name="Claude", surface=surface)
    assert seen["attributes"]["vh.transport"] == want


def test_restore_passes_stored_surface():
    import inspect

    from agent import bridge_restore

    assert 'surface=row.get("surface") or "http"' in inspect.getsource(bridge_restore._reconnect)
