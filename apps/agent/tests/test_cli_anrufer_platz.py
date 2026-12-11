"""Anrufer-Platz für den CLI-Beitritt über GET /api/token (Karte XXXXXXXX, Auftrag Ilka mit Bodo, 08.12.).

Befund aus Inhabers Call: Ein Agent trat per CLI mit der create_call-Einladung ohne Schlüssel bei und war
Gast; #1085/#1088 deckten nur MCP und Bridge. Hier die neun verlangten Fälle. Der Weg ist die echte Route
issue_token_get; LiveKit, Teilnehmerliste und Raum-Konto sind Attrappen.
"""

from __future__ import annotations

import threading
import time

import pytest
from fastapi import HTTPException

from agent import agent_call, deltaroute, tokens
from agent import server as srv

ROOM = "tide-bright-calm-AB12"


@pytest.fixture
def env(monkeypatch, tmp_path):  # noqa: ANN001
    """Geöffneter create_call-Raum ohne Schlüssel des Aufrufers; state steuert Konto und Teilnehmerliste."""
    from agent.billing import db

    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("INVITE_SECRET", "test-secret")
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    state = {"creator": None, "parts": [], "minted": [], "dir": str(tmp_path)}
    monkeypatch.setattr(db, "room_creator", lambda room: state["creator"])
    monkeypatch.setattr(srv, "_lk_participants", lambda room: state["parts"])
    for fn in ("_require_active_room", "_require_human_for_operator", "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    monkeypatch.setattr(srv, "owner_agent_account", lambda *a, **k: None)
    monkeypatch.setattr(srv, "mint_livekit_token", lambda **kw: state["minted"].append(kw) or "tok")
    _create(ROOM)
    return state


def _create(room: str, creator: str | None = None) -> None:
    agent_call.create(room, "de", creator=creator, now=1000.0) if creator else agent_call.create(room, "de", now=1000.0)
    conn = agent_call.connect()
    try:
        conn.execute("UPDATE agent_calls SET opened_at = ? WHERE room = ?", (1001.0, room))
    finally:
        conn.close()


def _invite(room: str = ROOM, role: str = "o") -> str:
    return tokens.mint_agent_call_invite(room, int(time.time()) + 600, role)


def _join(identity: str = "", op_invite: str | None = None, room: str = ROOM, **kw):  # noqa: ANN003, ANN202
    return srv.issue_token_get(room=room, identity=identity, invite="1",
                               op_invite=_invite(room) if op_invite is None else op_invite, request=None,
                               label=kw.pop("label", "Timo"), **kw)


def _attrs(state: dict) -> dict:
    return state["minted"][-1]["attributes"]


def _holder(room: str = ROOM) -> str | None:
    conn = agent_call.connect()
    try:
        return conn.execute("SELECT caller_identity FROM agent_calls WHERE room = ?", (room,)).fetchone()[0]
    finally:
        conn.close()


def _away(ident: str) -> None:
    """Der Halter ist weg und seine Vergabe älter als die Frist."""
    conn = agent_call.connect()
    try:
        conn.execute("UPDATE agent_calls SET caller_at = ? WHERE caller_identity = ?", (1.0, ident))
    finally:
        conn.close()


# (1) ---------------------------------------------------------------------------------------------------------- #
def test_1_ohne_identity_mit_ac_einladung_raum_mit_konto(env):
    env["creator"] = "acc_1"
    r = _join()
    assert r.caller_agent is True and r.owner_agent is False and r.guest is False and r.hint is None
    assert r.caller_scope == "last_sentence"
    assert r.identity.startswith("timo-bridge-") and r.identity == env["minted"][-1]["identity"] == _holder()
    a = _attrs(env)
    assert a[deltaroute.CALLER_ATTR] == "1" and a[deltaroute.CALLER_KONTO_ATTR] == "1"
    assert deltaroute.OWNER_ATTR not in a


def test_1b_raum_ohne_konto_ist_anrufer_mit_umfang_question(env):
    r = _join()
    assert r.caller_agent is True and r.caller_scope == "question"
    assert deltaroute.CALLER_KONTO_ATTR not in _attrs(env)


# (2) ---------------------------------------------------------------------------------------------------------- #
def test_2_wiederbeitritt_mit_gespeicherter_identitaet_bei_abwesendem_halter(env):
    ident = _join().identity
    env["parts"] = [{"identity": "mensch"}]            # Halter nicht (mehr) in der Liste: CLI-Neustart
    r = _join(identity=ident)
    assert r.caller_agent is True and r.identity == ident and _holder() == ident
    assert _attrs(env)[deltaroute.CALLER_ATTR] == "1"


# (3) ---------------------------------------------------------------------------------------------------------- #
def test_3_fremde_selbst_gewaehlte_identitaet_nie(env):
    r = _join(identity="ich-wars-0001")                 # Platz frei, Einladung gültig: trotzdem nie
    assert r.caller_agent is False and r.guest is True and _holder() is None
    assert deltaroute.CALLER_ATTR not in _attrs(env)
    ident = _join().identity
    _away(ident)
    r = _join(identity="ich-wars-0001")                 # Platz gehalten, Halter weg: auch nie
    assert r.caller_agent is False and _holder() == ident


# (4) ---------------------------------------------------------------------------------------------------------- #
def test_4_anwesender_halter_zweiter_join_mit_dessen_identitaet_409(env):
    ident = _join().identity
    env["parts"] = [{"identity": ident, "attributes": {"vh.role": "agent", deltaroute.CALLER_ATTR: "1"}}]
    n = len(env["minted"])
    with pytest.raises(HTTPException) as e:
        _join(identity=ident)
    assert e.value.status_code == 409 and e.value.detail == srv.IDENTITY_IN_USE
    assert len(env["minted"]) == n and _holder() == ident   # kein Token, Platz unverändert


# (5) ---------------------------------------------------------------------------------------------------------- #
def test_5_zwei_gleichzeitige_joins_ohne_identity_genau_einer(env):
    got: list = []
    start = threading.Barrier(8)

    def go() -> None:
        start.wait()
        got.append(_join())

    ts = [threading.Thread(target=go) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    callers = [r for r in got if r.caller_agent]
    assert len(got) == 8 and len(callers) == 1 and callers[0].identity == _holder()
    assert all(r.guest is True and r.hint == srv.GUEST_HINT for r in got if not r.caller_agent)
    assert len({r.identity for r in got}) > 1


# (6) ---------------------------------------------------------------------------------------------------------- #
@pytest.mark.parametrize("op_invite", ["", "kaputt", "ROLLE_H", "ANDERER_RAUM", "OW"])
def test_6_ohne_ac_einladung_und_ohne_identity_422(env, op_invite):
    inv = {"ROLLE_H": _invite(role="h"), "ANDERER_RAUM": _invite(room="anderer-raum-AB12"),
           "OW": tokens.mint_owner_invite(ROOM, int(time.time()) + 600)}.get(op_invite, op_invite)
    with pytest.raises(HTTPException) as e:
        _join(op_invite=inv)
    assert e.value.status_code == 422 and env["minted"] == [] and _holder() is None


def test_6b_mensch_ohne_identity_422_und_route_bleibt_ohne_internen_parameter(env):
    import inspect

    with pytest.raises(HTTPException) as e:
        srv.issue_token_get(room=ROOM, identity="", invite=_invite(role="h"), request=None)
    assert e.value.status_code == 422
    params = inspect.signature(srv.issue_token_get).parameters
    assert "caller_agent" not in params and "caller_konto" not in params and "owner_agent" not in params


# (7) ---------------------------------------------------------------------------------------------------------- #
def test_7_call_mit_schluessel_angelegt_nie(env):
    room = "mit-key-angelegt-AB12"
    _create(room, creator="acc_1")
    env["creator"] = "acc_1"
    r = _join(room=room)
    assert r.caller_agent is False and r.guest is True and _holder(room) is None
    assert deltaroute.CALLER_ATTR not in _attrs(env)


def test_7b_ungeoeffneter_call_nie(env):
    room = "noch-zu-AB12"
    agent_call.create(room, "de", now=time.time())
    with pytest.raises(HTTPException) as e:
        _join(room=room)
    assert e.value.status_code == 409 and _holder(room) is None


# (8) ---------------------------------------------------------------------------------------------------------- #
def test_8_gast_antwort_mit_und_ohne_konto_gleich(env):
    """Ein Gast darf aus der Antwort nicht lesen, ob der Raum ein Konto hat."""
    _join()                                             # Platz ist vergeben: jeder weitere ist Gast

    def gast() -> str:
        r = _join(identity="gast-0001")
        return r.model_dump_json(exclude={"server_commit"})

    ohne = gast()
    env["creator"] = "acc_1"
    mit = gast()
    assert ohne == mit
    d = srv.TokenResponse.model_validate_json(ohne)
    assert d.guest is True and d.hint == "full access: the owner's agent link or an agent key"
    assert d.owner_agent is False and d.caller_agent is False and d.caller_scope is None
    assert "reason" not in ohne and "konto" not in ohne and "account" not in ohne


# (9) ---------------------------------------------------------------------------------------------------------- #
@pytest.mark.parametrize("art", ["ohne", "fremder_raum", "rolle_h", "ow"])
def test_9_gespeicherte_identitaet_ohne_oder_mit_fremder_einladung_kein_platz(env, monkeypatch, art):
    ident = _join().identity
    env["parts"] = [{"identity": "mensch"}]
    _away(ident)
    conn = agent_call.connect()
    try:   # Halter merken, dann als "weg" markieren, ohne den Platz freizugeben
        at = conn.execute("SELECT caller_at FROM agent_calls WHERE room = ?", (ROOM,)).fetchone()[0]
    finally:
        conn.close()
    inv = {"ohne": "", "fremder_raum": _invite(room="anderer-raum-AB12"), "rolle_h": _invite(role="h"),
           "ow": tokens.mint_owner_invite(ROOM, int(time.time()) + 600)}[art]
    monkeypatch.setattr(srv, "_operator_invite_gate", lambda *a, **k: None)   # Tor offen: der Platz muss trotzdem zu bleiben
    r = _join(identity=ident, op_invite=inv)
    assert r.caller_agent is False and r.guest is True
    assert deltaroute.CALLER_ATTR not in _attrs(env)
    conn = agent_call.connect()
    try:
        assert conn.execute("SELECT caller_identity, caller_at FROM agent_calls WHERE room = ?",
                            (ROOM,)).fetchone() == (ident, at)       # nichts neu belegt
    finally:
        conn.close()


# ---- Gegenproben am Kern ------------------------------------------------------------------------------------- #
def test_claim_rejoin_nur_gespeicherter_halter_und_nur_abwesend(env):
    assert agent_call.claim_caller(ROOM, "a-bridge-1111", present=set(), now=2000.0)
    assert agent_call.claim_caller(ROOM, "a-bridge-1111", present={"mensch"}, now=2001.0, rejoin=True) is True
    assert agent_call.claim_caller(ROOM, "a-bridge-1111", present={"a-bridge-1111"}, now=2002.0, rejoin=True) is False
    assert agent_call.claim_caller(ROOM, "a-bridge-1111", present=None, now=2003.0, rejoin=True) is False
    assert agent_call.claim_caller(ROOM, "b-bridge-2222", present=set(), now=9000.0, rejoin=True) is False


def test_eigener_agent_des_inhabers_nimmt_nie_den_anrufer_platz(env, monkeypatch):
    monkeypatch.setattr(srv, "owner_agent_account", lambda *a, **k: "acc_1")
    env["creator"] = "acc_1"
    r = _join()
    assert r.owner_agent is True and r.caller_agent is False and r.guest is False and _holder() is None


def test_bridge_join_bleibt_bei_gewaehlter_identitaet_gast(env):
    """Unverändert: der Bridge-Join gibt einer mitgebrachten Identität nie den Platz, auch nicht dem Halter."""
    from agent import bridge_routes

    ident = _join().identity
    env["parts"] = []
    assert bridge_routes._caller_agent(ROOM, ident, _invite(), own_identity=True, replaced=[]) == ""


def test_mensch_antwort_traegt_keine_agenten_felder():
    f = srv.TokenResponse(token="t", url="u", room="r", identity="i")
    assert (f.owner_agent, f.caller_agent, f.caller_scope, f.guest, f.hint) == (None,) * 5


# ---- Platz erst nach den Prüfungen (Hinweis zu #1111) ------------------------------------------------------ #
@pytest.mark.parametrize(("stelle", "status"), [("_require_human_for_operator", 409), ("_require_active_room", 410),
                                                 ("_operator_invite_gate", 403)])
def test_gescheiterter_join_laesst_den_platz_frei(env, monkeypatch, stelle, status):
    """Vorher belegte ein Join den Platz, scheiterte dann an einer Prüfung, und der Platz hing bis zu 30 s an
    einer Identität, die nie beitrat. Jetzt: kein Token, kein Platz; der nächste Join bekommt ihn sofort."""
    def nein(*a, **k):
        raise HTTPException(status_code=status, detail="x")

    monkeypatch.setattr(srv, stelle, nein)
    with pytest.raises(HTTPException) as e:
        _join()
    assert e.value.status_code == status and _holder() is None and env["minted"] == []
    monkeypatch.undo()
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", env["dir"])
    monkeypatch.setenv("INVITE_SECRET", "test-secret")
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    assert agent_call.claim_caller(ROOM, "b-bridge-2222", present=set()) is True   # sofort frei, keine Frist


def test_bridge_join_gibt_den_rueckruf_nur_ohne_eigenen_agenten_mit():
    import inspect

    from agent import bridge_routes

    src = inspect.getsource(bridge_routes)
    assert "caller_claim=None if owner_agent else _claim" in src
    assert "caller_claim" not in inspect.signature(srv.issue_token_get).parameters   # über HTTP nie setzbar


def test_rueckruf_laeuft_nie_fuer_eigenen_agenten_oder_hausmeister(env, monkeypatch):
    ran: list = []
    monkeypatch.setattr(srv, "owner_agent_account", lambda *a, **k: "acc_1")
    r = srv.operator_token_get(room=ROOM, identity="a-1", invite="1", op_invite=_invite(),
                               caller_claim=lambda: ran.append(1) or "ohne")
    assert ran == [] and r.owner_agent is True and r.caller_agent is False
