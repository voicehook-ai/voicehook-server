"""Anrufer-Platz für den Standardweg der Startseite (Karte XXXXXXXX, Befund/Team 08.12.).

Der Besucher startet den Call auf der Startseite OHNE Konto, die Seite kopiert "Kannst du bitte meinem
Voice-Call beitreten? {url}", er fügt das bei seinem Agenten ein, der Agent tritt mit diesem Link bei. Die
Einladung ist dann die klassische (weder "ow" noch "ac"): der Agent war Gast und bekam im Knotenpunkt keinen
Satz ohne Namen und keine Weitergabe (test_erstkontakt_ohne_konto.py hält das für jeden Gast fest).
Jetzt: der erste solche Agent mit einer vom Server gewürfelten Identität bekommt den einen Anrufer-Platz.
"""

from __future__ import annotations

import threading
import time

import pytest
from fastapi import HTTPException

from agent import agent_call, bridge_routes, deltaroute, tokens
from agent import server as srv

ROOM = "blau-tiger-wald-AB12"


@pytest.fixture
def env(monkeypatch, tmp_path):  # noqa: ANN001
    from agent.billing import db

    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("INVITE_SECRET", "test-secret")
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    state = {"creator": None, "parts": [{"identity": "mensch"}], "minted": []}
    monkeypatch.setattr(db, "room_creator", lambda room: state["creator"])
    monkeypatch.setattr(srv, "_lk_participants", lambda room: state["parts"])
    for fn in ("_require_active_room", "_require_human_for_operator", "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    monkeypatch.setattr(srv, "owner_agent_account", lambda *a, **k: None)
    monkeypatch.setattr(srv, "mint_livekit_token", lambda **kw: state["minted"].append(kw) or "tok")
    agent_call.allow_plain(ROOM)   # wie host-call für einen Besucher ohne Konto
    return state


def _classic(room: str = ROOM) -> str:
    return tokens.mint_invite(room, 600)


def _join(identity: str = "", op_invite: str | None = None, room: str = ROOM):  # noqa: ANN202
    return srv.issue_token_get(room=room, identity=identity, invite="1",
                               op_invite=_classic(room) if op_invite is None else op_invite, request=None,
                               label="Claude")


def _art(identity: str = "claude-bridge-1111", invite: str | None = None, **kw) -> str:
    kw.setdefault("own_identity", False)
    kw.setdefault("replaced", [])
    return bridge_routes._caller_agent(ROOM, identity, _classic() if invite is None else invite, **kw)


def _holder(room: str = ROOM):  # noqa: ANN202
    conn = agent_call.connect()
    try:
        row = conn.execute("SELECT caller_identity FROM plain_seats WHERE room = ?", (room,)).fetchone()
    finally:
        conn.close()
    return row[0] if row else None


# ---- der Befund: vorher Gast, jetzt Anrufer ------------------------------------------------------------------- #
def test_klassische_einladung_ist_weder_ow_noch_ac(env):
    """Positivkontrolle für den Befund: was die Startseite einem Besucher ohne Konto gibt."""
    v = tokens.verify_invite(tokens.mint_invite(ROOM, 600), ROOM)
    assert v.valid and v.kind == ""


def test_startseite_ohne_konto_erster_agent_bekommt_den_platz_bridge_und_mcp(env):
    assert _art() == "ohne" and _holder() == "claude-bridge-1111"


def test_startseite_ohne_konto_cli_weg_ohne_identity(env):
    r = _join()
    assert r.caller_agent is True and r.owner_agent is False and r.guest is False
    assert r.caller_scope == "question" and r.identity.startswith("claude-bridge-") and r.identity == _holder()
    a = env["minted"][-1]["attributes"]
    assert a[deltaroute.CALLER_ATTR] == "1" and deltaroute.CALLER_KONTO_ATTR not in a
    assert deltaroute.OWNER_ATTR not in a and deltaroute.gets_routes(a)


# ---- Gegenproben: was Gast bleiben muss ------------------------------------------------------------------------ #
def test_raum_mit_konto_bleibt_gast(env):
    """Der angemeldete Inhaber gibt seinem Agenten die Einladung "ow"; die klassische gibt dort nie einen Platz."""
    env["creator"] = "acc_1"
    assert _art() == "" and _holder() is None
    r = _join()
    assert r.caller_agent is False and r.guest is True and r.hint == srv.GUEST_HINT


def test_create_call_raum_nimmt_die_klassische_einladung_nie(env):
    agent_call.create(ROOM, "de", now=time.time())
    conn = agent_call.connect()
    try:
        conn.execute("UPDATE agent_calls SET opened_at = ? WHERE room = ?", (time.time(), ROOM))
    finally:
        conn.close()
    assert _art() == "" and _holder() is None
    assert agent_call.claim_plain(ROOM, "x-bridge-0001", present=set()) is False


def test_zweiter_agent_ist_gast_und_gewaehlte_identitaet_nie(env):
    assert _art() == "ohne"
    env["parts"] = [{"identity": "mensch"}, {"identity": "claude-bridge-1111"}]
    assert _art("zweiter-bridge-2222") == ""
    assert _art("ich-wars-0001", own_identity=True) == ""                 # Bridge: mitgebrachte Identität nie
    r = _join(identity="ich-wars-0001")                                     # CLI: fremde mitgebrachte nie
    assert r.caller_agent is False and _holder() == "claude-bridge-1111"


def test_einladung_eines_anderen_raums_oder_kaputt_nie(env):
    assert _art(invite=_classic("anderer-raum-AB12")) == ""
    assert _art(invite="kaputt") == "" and _art(invite="") == "" and _holder() is None


def test_zwei_gleichzeitige_joins_genau_einer(env):
    got: list = []
    start = threading.Barrier(8)

    def go(i: int) -> None:
        start.wait()
        got.append(agent_call.claim_plain(ROOM, f"x-bridge-{i:04d}", present={"mensch"}, now=2000.0))

    ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert got.count(True) == 1


def test_halter_weg_frist_und_wiederbeitritt(env):
    assert agent_call.claim_plain(ROOM, "a-bridge-1111", present={"mensch"}, now=2000.0)
    assert agent_call.claim_plain(ROOM, "b-bridge-2222", present={"mensch"}, now=2000.0 + agent_call.CALLER_GRACE_S) is False
    assert agent_call.claim_plain(ROOM, "a-bridge-1111", present={"mensch"}, now=2010.0, rejoin=True) is True
    assert agent_call.claim_plain(ROOM, "a-bridge-1111", present={"a-bridge-1111"}, now=2011.0, rejoin=True) is False
    assert agent_call.claim_plain(ROOM, "c-bridge-3333", present={"mensch"}, now=2012.0, rejoin=True) is False
    assert agent_call.claim_plain(ROOM, "a-bridge-1111", present=None, now=2013.0, rejoin=True) is False
    later = 2010.0 + agent_call.CALLER_GRACE_S + 1
    assert agent_call.claim_plain(ROOM, "b-bridge-2222", present={"mensch"}, now=later) is True
    assert agent_call.claim_plain(ROOM, "c-bridge-3333", present=None, now=later + 999) is False   # Liste nicht lesbar


def test_gast_antwort_bleibt_gleich_ob_konto_oder_platz_vergeben(env):
    """Ein Gast liest aus der Antwort nicht, WARUM er Gast ist (Konto vorhanden oder Platz schon vergeben)."""
    _art()                                                                  # Platz vergeben, Raum ohne Konto
    env["parts"] = [{"identity": "mensch"}, {"identity": "claude-bridge-1111"}]
    ohne = _join(identity="gast-0001").model_dump_json(exclude={"server_commit"})
    env["creator"] = "acc_1"
    mit = _join(identity="gast-0001").model_dump_json(exclude={"server_commit"})
    assert ohne == mit and '"guest":true' in ohne


def test_ohne_identity_und_ohne_gueltige_einladung_weiter_422(env):
    for inv in ("", "kaputt", _classic("anderer-raum-AB12")):
        with pytest.raises(HTTPException) as e:
            _join(op_invite=inv)
        assert e.value.status_code == 422
    assert env["minted"] == []


def test_alte_ablage_wird_aufgeraeumt(env):
    agent_call.allow_plain("alt-raum-AB12", now=1000.0)
    assert agent_call.claim_plain("alt-raum-AB12", "a-bridge-1111", present=set(), now=1000.0)
    agent_call.allow_plain("neu-raum-AB12", now=1000.0 + agent_call.KEEP_OPENED_S + 5)
    assert _holder("alt-raum-AB12") is None
    assert agent_call.claim_plain("alt-raum-AB12", "a-bridge-1111", present=set()) is False   # Zeile weg: nie


# ---- Auflage #1115: Operator-Räume und alles, was die Seite nicht ohne Konto angelegt hat ----------------- #
def test_operator_raum_ohne_ersteller_konto_bekommt_nie_den_platz(env):
    """Inhabers interne Calls: per HMAC-Einladung übernommener Raum, kein Ersteller-Konto, nie über die Seite
    angelegt. Der erste Agent ohne Schlüssel bleibt dort Gast und wird nicht bei jedem Satz geweckt."""
    room = "operator-raum-AB12"
    inv = tokens.mint_invite(room, 600)
    assert bridge_routes._caller_agent(room, "claude-bridge-1111", inv, own_identity=False, replaced=[]) == ""
    r = srv.issue_token_get(room=room, identity="", invite="1", op_invite=inv, request=None, label="Claude")
    assert r.caller_agent is False and r.guest is True and _holder(room) is None
    assert deltaroute.CALLER_ATTR not in env["minted"][-1]["attributes"]
    assert agent_call.claim_plain(room, "x-bridge-0001", present=set()) is False


def test_seite_gibt_den_raum_nur_ohne_konto_frei():
    """Die drei Stellen, an denen die Seite einen Raum anlegt, rufen allow_plain nur, wenn kein Konto angemeldet
    ist (Quelltext-Prüfung: die Routen selbst brauchen LiveKit und Zahler)."""
    import inspect

    src = inspect.getsource(srv)
    assert src.count("if not acc:   # Raum ohne Konto: der erste Agent mit dem kopierten Link") == 3
    assert src.count("agent_call.allow_plain(room)") == 3


def test_allow_plain_aendert_einen_vergebenen_platz_nicht(env):
    assert agent_call.claim_plain(ROOM, "a-bridge-1111", present={"mensch"}, now=2000.0)
    agent_call.allow_plain(ROOM, now=2001.0)
    assert _holder() == "a-bridge-1111"


@pytest.mark.asyncio
async def test_weitergabe_an_den_startseiten_anrufer_ohne_gespraechsausschnitt(env, monkeypatch):
    """Berichtigung Bodo #1115: der Anrufer bekommt Frage und Begründung, NIE „Gespräch dazu“ (seit #1085; der
    Ausschnitt kann Gespräch von vor seinem Beitritt enthalten). Hier mit genau den Attributen, die das Token
    dieses Weges trägt."""
    from agent import relay
    from agent import solo as solo_mode
    from agent.delta_tools import make_tools
    from agent.tests.test_delta_route import TALK, _relay, _talk, agent_room_published

    _join()
    attrs = {k: v for k, v in env["minted"][-1]["attributes"].items() if k.startswith("vh.caller")}
    assert attrs == {deltaroute.CALLER_ATTR: "1"}
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    monkeypatch.setattr(solo_mode, "first_person", lambda: True)
    agent, _h, cl = await _relay(owner=False)
    agent._test_room.remote_participants[cl].attributes.update(attrs)
    _talk(agent, TALK)
    tools = {t.id: t for t in make_tools({"agent": agent})}
    await tools["ask_agent"](question="Wann ist es auf PyPI?", to="Claude", why="Frage zum Release")
    pub = agent_room_published(agent)
    assert len(pub) == 1
    text = pub[0][0]["text"]
    assert "Wann ist es auf PyPI?" in text and "Frage zum Release" in text
    assert "Gespräch dazu" not in text and "Claude baut noch" not in text


# ---- Zähler: als was kommt der Agent auf dem Standardweg der Startseite? -------------------------------------- #
def test_zaehler_startseite_ohne_konto_anrufer_und_gast(env, tmp_path):
    from datetime import UTC, datetime

    from agent import admin_funnel, funnel_store

    t = datetime(2026, 12, 8, 12, 0, tzinfo=UTC).timestamp()
    for room, kinds in (("room-pg01", ("page_none", "agent_caller")), ("room-pg02", ("page_none", "agent_guest")),
                        ("room-pg03", ("page_none",)), ("room-pg04", ("page_account", "agent_owner"))):
        funnel_store.label(room, "github", None, now=t)
        for k in kinds:
            assert funnel_store.mark(room, k, now=t) is True
    rooms = ["room-pg01", "room-pg02", "room-pg03", "room-pg04"]
    st = {"room-pg01": {"page_none", "agent_caller"}, "room-pg02": {"page_none", "agent_guest"},
          "room-pg03": {"page_none"}, "room-pg04": {"page_account", "agent_owner"}}
    co = admin_funnel._call_owner(rooms, st, {"room-pg02"}, set(), {})
    assert co["page_none"] == {"total": 3, "internal": 1} and co["page_account"] == {"total": 1, "internal": 0}
    assert co["page_none_agent_caller"] == {"total": 1, "internal": 0}
    assert co["page_none_agent_guest"] == {"total": 1, "internal": 1}
    assert set(funnel_store.PAGE_STAGES) <= set(funnel_store.STAGES)
