"""Versions-Hinweis (version.py, Produktentscheidung 18.10.): Server-Stand und CLI-Update-Lage in
GET /api/version, Join-Antwort (/api/token, /api/bridge/join) und GET /api/bridge/info;
CLI-Version als Teilnehmer-Attribut vh.cli fürs Decision Board."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent import server, version
from agent.server import app
from agent.tokens import mint_invite

from .test_bridge import ROOM, SECRET, _env, live_server  # noqa: F401
from .test_cli_version_gate import _bridge, _token

SHA = "fa816db0123456789abcdef0123456789abcdef0"


@pytest.fixture(autouse=True)
def _versions(monkeypatch, tmp_path):
    monkeypatch.delenv("VOICEHOOK_CLI_MIN", raising=False)
    monkeypatch.delenv("VOICEHOOK_CLI_LATEST", raising=False)
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")
    monkeypatch.setenv("VOICEHOOK_COMMIT", SHA)
    monkeypatch.setenv("VOICEHOOK_DEPLOYED_SHA_FILE", str(tmp_path / "keins"))
    version.commit.cache_clear()
    yield
    version.commit.cache_clear()


# ----- Logik --------------------------------------------------------------------

def test_update_state_against_min_and_latest(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_CLI_MIN", "0.14.1")
    monkeypatch.setenv("VOICEHOOK_CLI_LATEST", "0.14.3")
    assert version.update_state("0.14.0") == version.REQUIRED
    assert version.update_state("0.14.2") == version.RECOMMENDED
    assert version.update_state("0.14.3") == version.CURRENT
    assert version.update_state("0.15.0") == version.CURRENT
    assert version.update_state(None) == version.UNKNOWN
    assert version.update_state("kaputt") == version.UNKNOWN


def test_commit_sources_in_order(monkeypatch, tmp_path):
    assert version.commit() == SHA
    monkeypatch.delenv("VOICEHOOK_COMMIT")
    version.commit.cache_clear()
    f = tmp_path / ".deployed-sha"
    f.write_text("d443c06ff9b7+webonly\n")
    monkeypatch.setenv("VOICEHOOK_DEPLOYED_SHA_FILE", str(f))
    assert version.commit() == "d443c06ff9b7"   # Suffix wie +webonly/+rollback fällt weg
    version.commit.cache_clear()
    monkeypatch.setenv("VOICEHOOK_DEPLOYED_SHA_FILE", str(tmp_path / "fehlt"))
    assert version.commit() == version.UNKNOWN  # Positivkontrolle: ohne Quelle nichts erfunden


def test_commit_from_release_dir():
    p = Path("/opt/voicehook/releases/d443c06ff9b7-20261018140800/apps/agent/version.py")
    assert version._from_release_dir(p) == "d443c06ff9b7"
    assert version._from_release_dir(Path("/home/x/voicehook-v4/apps/agent/version.py")) is None
    assert version._clean("nicht-hex") is None and version._clean("") is None


def test_info_names_upgrade_only_when_needed(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_CLI_LATEST", "0.14.3")
    old = version.info("0.14.2")
    assert old["cli_update"] == "recommended" and old["cli_upgrade"].startswith("uv tool")
    new = version.info("0.14.3")
    assert new["cli_update"] == "current" and "cli_upgrade" not in new
    none = version.info(None)
    assert none["cli_update"] == "unknown" and "cli_version" not in none
    assert none["server_commit"] == SHA and none["server_version"] == version.SERVER_VERSION


# ----- Routen --------------------------------------------------------------------

def test_api_version_is_public():
    r = TestClient(app).get("/api/version")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["server_commit"] == SHA and d["cli_latest"] and d["cli_min"]
    assert d["cli_update"] == "unknown"


def test_token_join_carries_server_stand_and_vh_cli(monkeypatch):
    seen: dict = {}
    real = server.mint_livekit_token

    def spy(**kw):
        seen.update(kw.get("attributes") or {})
        return real(**kw)

    monkeypatch.setattr(server, "mint_livekit_token", spy)
    r = _token({"X-VH-CLI": "0.14.2"})
    assert r.status_code == 200, r.text
    assert r.json()["server_commit"] == SHA
    assert seen.get("vh.cli") == "0.14.2"
    seen.clear()
    assert _token().status_code == 200
    assert "vh.cli" not in seen                  # ohne CLI-Header kein Attribut


def test_bridge_join_and_info_report_versions(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_CLI_LATEST", "0.14.3")
    body = {"invite_url": f"https://voicehook.ai/r/{ROOM}", "name": "Claude", "model": "opus-5.5",
            "invite": mint_invite(ROOM, 600, secret=SECRET)}
    with TestClient(app) as c:
        r = c.post("/api/bridge/join", json=body, headers={"X-VH-CLI": "0.14.2"})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["server_commit"] == SHA and d["cli_update"] == "recommended"
        info = c.get("/api/bridge/info", headers={"Authorization": f"Bearer {d['session']}"}).json()
        assert info["server_commit"] == SHA
        assert info["cli_version"] == "0.14.2" and info["cli_update"] == "recommended"


def test_bridge_join_without_cli_header_unknown():
    r = _bridge()
    assert r.status_code == 200, r.text
    assert r.json()["cli_update"] == "unknown" and r.json()["server_commit"] == SHA
