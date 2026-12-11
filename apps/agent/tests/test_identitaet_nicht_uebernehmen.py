"""Ein Agenten-Join darf nie die Identität eines anwesenden Teilnehmers übernehmen, der ihm nicht gehört
(Befund Team 08.12., Karte XXXXXXXX): LiveKit trennt bei gleicher Identität den bisherigen Teilnehmer."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from agent import kanban_account as ka
from agent import server as srv

ROOM = "tide-bright-calm-AB12"
MENSCH = {"identity": "host-ab12", "kind": "STANDARD", "attributes": {"vh.owner": "1"}}
GAST_CLI = {"identity": "claude-mac-1a2b", "attributes": {"vh.role": "agent"}}
EIGENER = {"identity": "remo-devbox-3c4d", "attributes": {"vh.role": "agent", ka.ATTR_OWNER_KID: "kid_1"}}
BRIDGE = {"identity": "claude-bridge-9f9f", "attributes": {"vh.role": "agent"}}


@pytest.fixture
def raum(monkeypatch):  # noqa: ANN001
    state = {"parts": [MENSCH, GAST_CLI, EIGENER, BRIDGE]}
    monkeypatch.setattr(srv, "_lk_participants", lambda room: state["parts"])
    return state


def _abgelehnt(identity: str, kid: str | None = None, released: tuple[str, ...] = (), **kw) -> bool:
    try:
        srv._require_identity_not_taken(ROOM, identity, kid, released, **kw)
    except HTTPException as e:
        assert e.status_code == 409 and e.detail == srv.IDENTITY_IN_USE and "retry" in e.detail
        return True
    return False


def test_identitaet_des_menschen_nie(raum):
    assert _abgelehnt("host-ab12") and _abgelehnt("host-ab12", kid="kid_1") and _abgelehnt("host-ab12", bridge=True)


def test_agent_mit_schluessel_nur_mit_demselben_schluessel(raum):
    assert _abgelehnt("remo-devbox-3c4d")                       # ohne Schlüssel
    assert _abgelehnt("remo-devbox-3c4d", kid="kid_2")          # anderer Schlüssel
    assert not _abgelehnt("remo-devbox-3c4d", kid="kid_1")      # eigener Wiederbeitritt


def test_cli_wiederbeitritt_ohne_schluessel_geht_weiter(raum):
    """Unverändert: die CLI startet mit derselben Identität neu (rejoin in place)."""
    assert not _abgelehnt("claude-mac-1a2b")


def test_freie_identitaet_geht(raum):
    assert not _abgelehnt("neu-mac-0000") and not _abgelehnt("neu-mac-0000", bridge=True)


def test_bridge_jede_anwesende_ausser_selbst_ersetzter(raum):
    assert _abgelehnt("claude-mac-1a2b", bridge=True)          # fremder Agent ohne Schlüssel
    assert _abgelehnt("claude-bridge-9f9f", bridge=True)       # nicht vom Server ersetzt: fremd
    assert not _abgelehnt("claude-bridge-9f9f", released=("claude-bridge-9f9f",), bridge=True)


def test_liste_nicht_lesbar_sperrt_niemanden_aus(raum, caplog):
    raum["parts"] = None
    with caplog.at_level("WARNING"):
        assert not _abgelehnt("host-ab12")
    assert "teilnehmerliste nicht lesbar" in caplog.text


def test_worker_und_mitschnitt_nie(raum):
    """Der Worker (Delta) ist NICHT über reservierte Identitäten geschützt (reserviert ist nur "kanban"),
    er steht mit LiveKit-Art AGENT in der Liste. Auch er und der Mitschnitt dürfen nie verdrängt werden,
    selbst wenn jemand ihnen vh.role=agent andichtet."""
    raum["parts"] = [{"identity": "agent-AJ_x1", "kind": "AGENT", "attributes": {}},
                     {"identity": "agent-AJ_x2", "kind": 4, "attributes": {"vh.role": "agent"}},
                     {"identity": "rec-devbox-1", "attributes": {}}]
    for ident in ("agent-AJ_x1", "agent-AJ_x2", "rec-devbox-1"):
        assert _abgelehnt(ident) and _abgelehnt(ident, kid="kid_1") and _abgelehnt(ident, bridge=True), ident


def test_token_weg_ruft_die_pruefung(raum, monkeypatch):
    for fn in ("_operator_invite_gate", "_require_active_room", "_require_human_for_operator", "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    monkeypatch.setattr(srv, "mint_livekit_token", lambda **kw: "tok")
    monkeypatch.setattr(srv, "owner_agent_account", lambda *a, **k: None)
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    with pytest.raises(HTTPException) as e:
        srv.operator_token_get(room=ROOM, identity="host-ab12", invite="1")
    assert e.value.status_code == 409
    with pytest.raises(HTTPException):   # Bridge-Weg (request None): auch der fremde Gast-Agent
        srv.operator_token_get(room=ROOM, identity="claude-mac-1a2b", invite="1")
    srv.operator_token_get(room=ROOM, identity="claude-mac-1a2b", invite="1", released=("claude-mac-1a2b",))
    srv.operator_token_get(room=ROOM, identity="neu-mac-0000", invite="1")


# ---- Review #1087: eigene Agenten ohne Schlüssel-Kennung und der Anrufer-Agent --------------------------- #
MCP_EIGENER = {"identity": "ilka-bridge-7a7a", "attributes": {"vh.role": "agent", ka.ATTR_OWNER_AGENT: "1"}}
ANRUFER = {"identity": "claude-bridge-5b5b", "attributes": {"vh.role": "agent", "vh.caller_agent": "1"}}


def test_eigener_mcp_agent_nur_mit_konto_nachweis(raum):
    raum["parts"] = [MENSCH, MCP_EIGENER]
    assert _abgelehnt("ilka-bridge-7a7a")                          # CLI-Gast ohne Nachweis
    assert _abgelehnt("ilka-bridge-7a7a", kid="kid_9")             # Schlüssel-Kennung allein reicht nicht
    assert not _abgelehnt("ilka-bridge-7a7a", account=True)        # Join weist das Konto des Raums nach


def test_anrufer_agent_nie_ueber_die_cli(raum):
    raum["parts"] = [MENSCH, ANRUFER]
    assert _abgelehnt("claude-bridge-5b5b")
    assert _abgelehnt("claude-bridge-5b5b", account=True)          # Raum ohne Konto: Nachweis gibt es nicht
    assert _abgelehnt("claude-bridge-5b5b", bridge=True)
    assert not _abgelehnt("claude-bridge-5b5b", released=("claude-bridge-5b5b",), bridge=True)
