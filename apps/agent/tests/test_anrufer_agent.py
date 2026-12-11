"""Anrufer-Agent: der Agent, der einen Call ohne Konto selbst angelegt hat, bekommt Deltas Weitergaben.

Befund 08.12. (test_erstkontakt_ohne_konto.py). Gate nach AGT-R36: hier stehen die Gegenproben, die
unverändert bleiben müssen (Raum mit Konto, zweiter Agent, gewählte Identität, fremde Einladung, HTTP-Weg).
"""

from __future__ import annotations

import threading
import time

import pytest

from agent import agent_call, bridge_routes, deltaroute, tokens
from agent import server as srv

ROOM = "tide-bright-calm-AB12"


@pytest.fixture
def call(monkeypatch, tmp_path):  # noqa: ANN001
    """Geöffneter agent_call ohne Konto des Aufrufers."""
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("INVITE_SECRET", "test-secret")
    agent_call.create(ROOM, "de", now=1000.0)
    _open(ROOM)
    return ROOM


def _open(room: str) -> None:
    conn = agent_call.connect()
    try:
        conn.execute("UPDATE agent_calls SET opened_at = ? WHERE room = ?", (1001.0, room))
    finally:
        conn.close()


def _invite(room: str = ROOM, role: str = "o") -> str:
    return tokens.mint_agent_call_invite(room, int(time.time()) + 600, role)


# ---- ein Platz je Raum (Auflagen Bodo) ------------------------------------------------------------------------ #
def test_erster_bekommt_den_platz_zweiter_nicht(call):
    assert agent_call.claim_caller(call, "a-bridge-1111", present=set(), now=2000.0) is True
    assert agent_call.claim_caller(call, "b-bridge-2222", present={"a-bridge-1111"}, now=2100.0) is False


def test_frisch_vergebener_platz_haelt_auch_ohne_teilnehmer_eintrag(call):
    """Zwischen Vergabe und LiveKit-Verbindung steht der Halter noch nicht in der Liste."""
    assert agent_call.claim_caller(call, "a-bridge-1111", present=set(), now=2000.0)
    assert agent_call.claim_caller(call, "b-bridge-2222", present=set(),
                                   now=2000.0 + agent_call.CALLER_GRACE_S) is False


def test_halter_weg_dann_bekommt_der_naechste(call):
    assert agent_call.claim_caller(call, "a-bridge-1111", present=set(), now=2000.0)
    later = 2000.0 + agent_call.CALLER_GRACE_S + 1
    assert agent_call.claim_caller(call, "b-bridge-2222", present={"mensch"}, now=later) is True
    assert agent_call.claim_caller(call, "a-bridge-1111", present={"b-bridge-2222"}, now=later + 100) is False


def test_vom_server_ersetzte_sitzung_gibt_den_platz_sofort_weiter(call):
    """Wiederbeitritt mit gleichem Label: der Server beendet die alte Sitzung selbst, keine Wartefrist."""
    assert agent_call.claim_caller(call, "a-bridge-1111", present=set(), now=2000.0)
    assert agent_call.claim_caller(call, "a-bridge-9999", present={"a-bridge-1111"},
                                   replaced=["a-bridge-1111"], now=2001.0) is True


def test_teilnehmerliste_nicht_lesbar_gehaltener_platz_bleibt(call):
    assert agent_call.claim_caller(call, "a-bridge-1111", present=None, now=2000.0) is True   # frei: ja
    assert agent_call.claim_caller(call, "b-bridge-2222", present=None, now=9000.0) is False  # gehalten: nein


def test_zwei_gleichzeitige_joins_genau_einer(call):
    got: list[bool] = []
    start = threading.Barrier(8)

    def go(i: int) -> None:
        start.wait()
        got.append(agent_call.claim_caller(call, f"x-bridge-{i:04d}", present=set(), now=2000.0))

    ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(got) == [False] * 7 + [True]


def test_call_mit_konto_des_aufrufers_oder_ungeoeffnet_nie(monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    agent_call.create("mit-konto-AB12", "de", creator="acc_1", now=1000.0)
    _open("mit-konto-AB12")
    agent_call.create("zu-AB12", "de", now=1000.0)
    assert agent_call.claim_caller("mit-konto-AB12", "a-bridge-1111", present=set()) is False
    assert agent_call.claim_caller("zu-AB12", "a-bridge-1111", present=set()) is False
    assert agent_call.claim_caller("kein-agent-call", "a-bridge-1111", present=set()) is False


# ---- Entscheidung im Join -------------------------------------------------------------------------------------- #
@pytest.fixture
def lk(monkeypatch):  # noqa: ANN001
    from agent.billing import db

    state = {"creator": None, "parts": []}
    monkeypatch.setattr(db, "room_creator", lambda room: state["creator"])
    monkeypatch.setattr(srv, "_lk_participants", lambda room: state["parts"])
    return state


def _art(identity: str = "a-bridge-1111", invite: str | None = None, **kw) -> str:
    kw.setdefault("own_identity", False)
    kw.setdefault("replaced", [])
    return bridge_routes._caller_agent(ROOM, identity, _invite() if invite is None else invite, **kw)


def _ja(*a, **kw) -> bool:
    return bool(_art(*a, **kw))


def test_join_mit_agenten_einladung_in_raum_ohne_konto(call, lk):
    assert _ja() is True


def test_join_gegenproben_bleiben_gast(call, lk):
    assert _ja(own_identity=True) is False                       # Identität vom Aufrufer gewählt
    assert _ja(invite="") is False                               # ohne Einladung
    assert _ja(invite=_invite(role="h")) is False                # Link des Menschen
    assert _ja(invite=_invite(room="anderer-raum-AB12")) is False  # Einladung eines anderen Raums
    assert _ja(invite=tokens.mint_owner_invite(ROOM, int(time.time()) + 600)) is False   # "ow" ist nicht "ac"
    assert _art() == "ohne"                                      # Positivkontrolle: der Platz war noch frei
    lk["parts"] = [{"identity": "a-bridge-1111"}]
    assert _ja("b-bridge-2222") is False                         # zweiter Agent mit derselben Einladung


def test_join_fehler_heisst_nein(call, lk, monkeypatch):
    monkeypatch.setattr(agent_call, "claim_caller", lambda *a, **k: 1 / 0)
    assert _ja() is False


# ---- Token: nur der interne Aufrufer setzt das Attribut --------------------------------------------------------- #
def test_token_attribut_nur_intern_und_nie_neben_owner(monkeypatch):
    seen: dict = {}
    for fn in ("_operator_invite_gate", "_require_active_room", "_require_human_for_operator", "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    monkeypatch.setattr(srv, "mint_livekit_token", lambda **kw: seen.update(kw) or "tok")
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    monkeypatch.setattr(srv, "owner_agent_account", lambda *a, **k: None)
    srv.operator_token_get(room=ROOM, identity="a-bridge-1111", invite="1", caller_agent=True)
    assert seen["attributes"].get(deltaroute.CALLER_ATTR) == "1"
    assert deltaroute.OWNER_ATTR not in seen["attributes"]
    srv.operator_token_get(room=ROOM, identity="a-bridge-1111", invite="1")
    assert deltaroute.CALLER_ATTR not in seen["attributes"]
    monkeypatch.setattr(srv, "owner_agent_account", lambda *a, **k: "acc_1")
    srv.operator_token_get(room=ROOM, identity="a-bridge-1111", invite="1", caller_agent=True, owner_agent=True)
    assert deltaroute.CALLER_ATTR not in seen["attributes"]


def test_http_route_api_token_kennt_den_parameter_nicht():
    import inspect

    assert "caller_agent" not in inspect.signature(srv.issue_token_get).parameters
    assert "caller_agent" in inspect.signature(srv.operator_token_get).parameters


# ---- Wirkung im Worker ------------------------------------------------------------------------------------------ #
def test_zustand_ist_nicht_owner():
    a = {deltaroute.CALLER_ATTR: "1"}
    assert deltaroute.is_caller_agent(a) and deltaroute.gets_routes(a)
    assert not deltaroute.is_owner_agent(a)
    assert not deltaroute.gets_routes({}) and deltaroute.gets_routes({deltaroute.OWNER_ATTR: "1"})


# ---- Raum MIT Konto: Kunde im Browser angemeldet, Call ohne Schlüssel angelegt (Auflagen Team 08.12.) ---------- #
def test_raum_mit_konto_bekommt_den_platz_als_konto(call, lk, caplog):
    lk["creator"] = "acc_1"
    with caplog.at_level("INFO"):
        assert _art() == "konto"
    assert "konto=ja" in caplog.text and "acc_1" not in caplog.text       # nur ja/nein, nie die Konto-ID
    lk["parts"] = [{"identity": "a-bridge-1111"}]
    assert _art("b-bridge-2222") == ""                                     # weiter nur ein Platz


def test_raum_ohne_konto_loggt_konto_nein(call, lk, caplog):
    with caplog.at_level("INFO"):
        assert _art() == "ohne"
    assert "konto=nein" in caplog.text


def test_call_mit_schluessel_angelegt_nie_auch_im_raum_mit_konto(monkeypatch, tmp_path, lk):
    """Hat der Aufrufer von create_call einen Schlüssel vorgewiesen, gilt die normale Prüfung (eigener Agent
    mit Schlüssel oder Gast), nie der Anrufer-Platz."""
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("INVITE_SECRET", "test-secret")
    agent_call.create(ROOM, "de", creator="acc_1", now=1000.0)
    _open(ROOM)
    lk["creator"] = "acc_1"
    assert _art() == ""


def test_token_konto_attribut_nur_intern_und_nur_mit_anrufer(monkeypatch):
    import inspect

    seen: dict = {}
    for fn in ("_operator_invite_gate", "_require_active_room", "_require_human_for_operator", "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    monkeypatch.setattr(srv, "mint_livekit_token", lambda **kw: seen.update(kw) or "tok")
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    monkeypatch.setattr(srv, "owner_agent_account", lambda *a, **k: None)
    srv.operator_token_get(room=ROOM, identity="a-bridge-1111", invite="1", caller_agent=True, caller_konto=True)
    assert seen["attributes"].get(deltaroute.CALLER_KONTO_ATTR) == "1"
    srv.operator_token_get(room=ROOM, identity="a-bridge-1111", invite="1", caller_konto=True)   # ohne Platz: nie
    assert deltaroute.CALLER_KONTO_ATTR not in seen["attributes"]
    srv.operator_token_get(room=ROOM, identity="a-bridge-1111", invite="1", caller_agent=True)
    assert deltaroute.CALLER_KONTO_ATTR not in seen["attributes"]
    assert "caller_konto" not in inspect.signature(srv.issue_token_get).parameters


def test_konto_zustand_nur_zusammen_mit_anrufer():
    assert deltaroute.caller_in_account_room({deltaroute.CALLER_ATTR: "1", deltaroute.CALLER_KONTO_ATTR: "1"})
    assert not deltaroute.caller_in_account_room({deltaroute.CALLER_KONTO_ATTR: "1"})
    assert not deltaroute.caller_in_account_room({deltaroute.CALLER_ATTR: "1"})


def test_spalten_werden_je_einzeln_nachgeruestet(monkeypatch, tmp_path):
    """Alte Datei mit nur EINER der zwei Spalten (Abbruch zwischen beiden ALTER) und doppeltes Nachrüsten."""
    import sqlite3

    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    raw = sqlite3.connect(str(agent_call.db_path()))
    raw.execute("CREATE TABLE agent_calls (room TEXT PRIMARY KEY, lang TEXT NOT NULL DEFAULT 'de', created_at REAL "
                "NOT NULL, expires_at REAL NOT NULL, opened_at REAL, solo INTEGER, creator TEXT, caller_identity TEXT)")
    raw.commit()
    raw.close()
    for _ in range(2):
        conn = agent_call.connect()
        cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_calls)")}
        conn.close()
        assert {"caller_identity", "caller_at"} <= cols
    agent_call.create(ROOM, "de", now=1000.0)
    _open(ROOM)
    assert agent_call.claim_caller(ROOM, "a-bridge-1111", present=set(), now=2000.0) is True
