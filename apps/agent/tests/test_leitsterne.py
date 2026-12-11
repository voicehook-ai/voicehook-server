"""Leitsterne (Produktentscheidung 10.11.: "goals ... die als leitsterne gelten ... in der datenbank der calls fixieren").

goals.for_room ist die einzige Quelle: Raum-Ziele vor angepinnten Konto-Zielen, nur offene, höchstens 3; Ebenen per
VOICEHOOK_GOALS_LEVELS abschaltbar. Klick-Pflicht für Anlegen, erreicht und verworfen (Vorschlag -> decide-Karte,
Wirkung nur mit Herkunft Inhaber/Klick). Auslieferung: Delta-Block, context.goals im Join, next-Ereignis goals,
GET/PUT /api/bridge/goals, MCP goals. Jede Regel mit Positivkontrolle."""

from __future__ import annotations

import logging

import pytest

from agent import agent_keys, goals, kanban_delta, voiceauth
from agent import kanban_store as ks

from .test_bridge import ROOM, FakePacket, FakeRoom, _call, _env, _h, client  # noqa: F401
from .test_kanban_routes import _bridge_join, _err, _lk, acc, make_account, sent  # noqa: F401

ACC = "acc-leit"
OWNER = ks.Actor("owner", "inhaber", "Inhaber", "click")
DELTA = ks.Actor("delta_voice", "delta", "Delta", "voice")
DEV2 = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True)
HELP = ks.Actor("helper", "h\nscout", "Scout", "relay", owner_agent=True)
FREMD = ks.Actor("agent", "gast-bot", "gast-bot", "cli")
GUEST = ks.Actor("guest", "gast", "Gast", "click")
CLICK = ks.origin("owner", "click", "Inhaber")
VOICE = ks.origin("delta_voice", "voice")
GEHEIM = "Geheimer Leitstern Kunde Müller Rabatt"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv(goals.LEVELS_ENV, raising=False)
    yield
    ks.unsubscribe_all()


def _g(title: str, account: str = ACC, **kw) -> int:
    return goals.create_goal(account, title, actor=OWNER, **kw)["goal"]["nr"]


def _code(exc) -> tuple[int, str]:
    return exc.value.code, exc.value.error


def _decide(pending: dict, did: str = "d1", number: int = 5, account: str = ACC, room: str = "raum-1") -> None:
    ks.link_pending(account, pending["pending_id"], did, number=number, room=room)


# --- Ebenen -----------------------------------------------------------------------------------

@pytest.mark.parametrize("raw,want", [
    (None, ("room", "pinned")), ("", ("room", "pinned")), ("room,pinned", ("room", "pinned")),
    ("room", ("room",)), ("Raum", ("room",)), ("pinned", ("pinned",)), ("konto", ("pinned",)),
    ("off", ()), ("0", ()), ("aus", ()), ("quatsch", ("room", "pinned")),
])
def test_ebenen_aus_env_standard_beide(monkeypatch, raw, want):
    if raw is None:
        monkeypatch.delenv(goals.LEVELS_ENV, raising=False)
    else:
        monkeypatch.setenv(goals.LEVELS_ENV, raw)
    assert goals.levels() == want


# --- for_room -----------------------------------------------------------------------------------

def test_for_room_raum_vor_pin_nur_offen_hoechstens_drei(monkeypatch):
    a, b, c, d, e = (_g(t) for t in ("Preisseite live", "Onboarding reparieren", "CLI 0.36 raus",
                                      "Kunden versorgt", "Rechnung bauen"))
    assert goals.for_room(ACC, "raum-1") == []                                    # leer ohne Bindung und Pin
    goals.update_goal(ACC, d, {"pinned": True}, actor=OWNER)
    goals.update_goal(ACC, a, {"pinned": True}, actor=OWNER)
    assert [(x["nr"], x["source"]) for x in goals.for_room(ACC, "raum-1")] == [(a, "pinned"), (d, "pinned")]
    goals.set_room_goals(ACC, "raum-1", [c, a], actor=OWNER, now=10.0)
    rows = goals.for_room(ACC, "raum-1")
    assert [(x["nr"], x["source"]) for x in rows] == [(c, "room"), (a, "room"), (d, "pinned")]   # a nur einmal
    assert set(rows[0]) == {"nr", "title", "done_when", "source", "pinned"}
    assert (rows[0]["pinned"], rows[1]["pinned"]) == (False, True)   # a ist Raum-Ziel und zugleich angepinnt
    goals.update_goal(ACC, b, {"pinned": True}, actor=OWNER)
    assert len(goals.for_room(ACC, "raum-1")) == goals.LEIT_MAX == 3               # höchstens drei
    kept, over = goals.for_room_split(ACC, "raum-1")                               # Deckel sichtbar, mit Grund
    assert [x["nr"] for x in kept] == [c, a, b] and over == [
        {"nr": d, "title": "Kunden versorgt", "source": "pinned", "reason": "max 3 Leitsterne je Call"}]
    goals.update_goal(ACC, c, {"state": "erreicht"}, actor=OWNER)                  # nur offene
    assert [x["nr"] for x in goals.for_room(ACC, "raum-1")] == [a, b, d]
    assert [x["nr"] for x in goals.for_room(ACC, "raum-2")] == [a, b, d]           # Pins gelten in jedem Call
    assert goals.for_room("acc-anders", "raum-1") == [] and goals.for_room(None, "raum-1") == []
    assert e not in [x["nr"] for x in goals.for_room(ACC, "raum-1")]


def test_ebene_einzeln_abschaltbar(monkeypatch):
    r, p = _g("Raum Ziel hier"), _g("Pin Ziel hier")
    goals.set_room_goals(ACC, "raum-1", [r], actor=OWNER)
    goals.update_goal(ACC, p, {"pinned": True}, actor=OWNER)
    assert [x["nr"] for x in goals.for_room(ACC, "raum-1")] == [r, p]              # Positivkontrolle: beide
    monkeypatch.setenv(goals.LEVELS_ENV, "room")
    assert [x["nr"] for x in goals.for_room(ACC, "raum-1")] == [r]
    monkeypatch.setenv(goals.LEVELS_ENV, "pinned")
    assert [x["nr"] for x in goals.for_room(ACC, "raum-1")] == [p]
    monkeypatch.setenv(goals.LEVELS_ENV, "off")
    assert goals.for_room(ACC, "raum-1") == []


def test_raum_ziele_setzen_rechte_und_grenzen():
    a, b, c, d = (_g(t) for t in ("Eins hier", "Zwei hier", "Drei hier", "Vier hier"))
    for actor, err in ((FREMD, (403, "not_owner_agent")), (GUEST, (403, "owner_only")), (HELP, (403, "owner_only"))):
        with pytest.raises(ks.KanbanError) as e:
            goals.set_room_goals(ACC, "raum-1", [a], actor=actor)
        assert _code(e) == err
    assert goals.room_goals(ACC, "raum-1") == []
    for nrs, err in (([a, b, c, d], (422, "invalid_value")), ([99], (404, "unknown_goal")), (["1"], (422, "invalid_value")),
                     ([True], (422, "invalid_value")), ("1", (422, "invalid_value"))):
        with pytest.raises(ks.KanbanError) as e:
            goals.set_room_goals(ACC, "raum-1", nrs, actor=OWNER)
        assert _code(e) == err, nrs
    goals.update_goal(ACC, d, {"state": "verworfen"}, actor=OWNER)
    with pytest.raises(ks.KanbanError) as e:
        goals.set_room_goals(ACC, "raum-1", [d], actor=OWNER)
    assert _code(e) == (409, "goal_closed")
    assert [x["nr"] for x in goals.set_room_goals(ACC, "raum-1", [a, b, c], actor=DEV2)] == [a, b, c]   # eigener Agent
    assert [x["nr"] for x in goals.set_room_goals(ACC, "raum-1", [b], actor=DELTA)] == [b]              # ersetzt
    assert goals.set_room_goals(ACC, "raum-1", [], actor=OWNER) == []                                   # leert
    goals.set_room_goals(ACC, "raum-1", [a, a], actor=OWNER)                                            # doppelt = einmal
    assert goals.room_goals(ACC, "raum-1") == [a]


def test_migration_additiv_und_idempotent(tmp_path, monkeypatch):
    import sqlite3

    db = tmp_path / "alt.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript("CREATE TABLE kanban_goal (id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL,"
                       " nr INTEGER NOT NULL, title TEXT NOT NULL, title_key TEXT NOT NULL, done_when TEXT,"
                       " project TEXT NOT NULL DEFAULT 'sonstiges', state TEXT NOT NULL DEFAULT 'offen',"
                       " created_by TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL, closed_at REAL,"
                       " UNIQUE(account, nr));"
                       "INSERT INTO kanban_goal(account, nr, title, title_key, created_by, created_at, updated_at)"
                       " VALUES ('a', 1, 'Alt', 'alt', '{}', 1, 1);")
    conn.row_factory = sqlite3.Row
    ks.init_schema(conn)
    ks.init_schema(conn)                                                     # zweimal: kein Fehler
    cols = {r[1] for r in conn.execute("PRAGMA table_info(kanban_goal)")}
    assert "pinned" in cols
    assert tuple(conn.execute("SELECT pinned, title FROM kanban_goal").fetchone()) == (0, "Alt")   # Bestand bleibt
    assert {r[1] for r in conn.execute("PRAGMA table_info(kanban_room_goal)")} == {
        "account", "room", "goal_nr", "call_id", "set_by", "set_at"}


# --- Vorschlag und Klick ----------------------------------------------------------------------------

def test_vorschlag_legt_nichts_an_erst_der_klick_des_inhabers():
    p = goals.propose(ACC, "raum-1", actor=DEV2, title="Leitsterne live", done_when="zwei Agenten sehen es")
    assert goals.list_goals(ACC) == [] and p["ask"]["question"] == "Leitstern setzen: Leitsterne live?"
    assert p["ask"]["options"] == ["Ja, setzen", "Nein"] and "Fertig, wenn zwei Agenten sehen es." in p["ask"]["context"]
    _decide(p)
    with pytest.raises(ks.KanbanError) as e:                                 # Stimme (Delta) wirkt nie
        ks.resolve_pending(ACC, "d1", "option", 0, VOICE)
    assert _code(e) == (403, "owner_only") and goals.list_goals(ACC) == []
    res = ks.resolve_pending(ACC, "d1", "option", 0, CLICK)                  # Klick des Inhabers
    assert (res["result"], res["bound"]) == ("goal_created", True)
    g = goals.get_goal(ACC, res["goal_nr"])
    assert (g["title"], g["done_when"], g["created_by"]["kind"]) == ("Leitsterne live", "zwei Agenten sehen es", "owner")
    assert [x["nr"] for x in goals.for_room(ACC, "raum-1")] == [g["nr"]]     # im Raum fixiert
    assert ks.resolve_pending(ACC, "d1", "option", 0, CLICK)["result"] == "already_resolved"
    assert goals.call_id("raum-1") is None                                   # ohne Ledger-Zeile: None, kein Fehler


def test_vorschlag_nein_und_vorhandenes_ziel_wird_nur_gebunden():
    n = _g("Preisseite live")
    p = goals.propose(ACC, "raum-1", actor=DELTA, title="preisseite  LIVE")
    _decide(p, "d1")
    assert ks.resolve_pending(ACC, "d1", "option", 1, CLICK)["result"] == "goal_discarded"
    assert goals.room_goals(ACC, "raum-1") == []
    _decide(goals.propose(ACC, "raum-1", actor=DELTA, title="preisseite  LIVE"), "d2", 6)
    res = ks.resolve_pending(ACC, "d2", "option", 0, CLICK)
    assert (res["result"], res["goal_nr"], len(goals.list_goals(ACC))) == ("goal_bound", n, 1)


def test_raum_voll_ziel_steht_dann_nur_im_konto():
    goals.set_room_goals(ACC, "raum-1", [_g("Eins hier"), _g("Zwei hier"), _g("Drei hier")], actor=OWNER)
    _decide(goals.propose(ACC, "raum-1", actor=DEV2, title="Vier hier"))
    res = ks.resolve_pending(ACC, "d1", "option", 0, CLICK)
    assert (res["result"], res["bound"]) == ("goal_created", False)
    assert res["reason"] == "room_full (max 3 Leitsterne je Call)"
    assert len(goals.room_goals(ACC, "raum-1")) == 3
    s = kanban_delta.resolution_sentence(res, False)
    assert s.startswith(f"Leitstern {res['goal_nr']} ist gesetzt.") and "drei Leitsterne" in s


def test_erreicht_und_verworfen_nur_per_klick():
    n = _g("Preisseite live", done_when="Seite antwortet 200")
    goals.set_room_goals(ACC, "raum-1", [n], actor=OWNER)
    p = goals.propose(ACC, "raum-1", actor=DEV2, nr=n, state="erreicht")
    assert p["ask"]["question"] == f"Leitstern {n} erreicht: Preisseite live?"
    _decide(p)
    with pytest.raises(ks.KanbanError):
        ks.resolve_pending(ACC, "d1", "yes", None, VOICE)
    assert goals.get_goal(ACC, n)["state"] == "offen"
    assert ks.resolve_pending(ACC, "d1", "option", 0, CLICK)["result"] == "goal_reached"
    assert goals.get_goal(ACC, n)["state"] == "erreicht" and goals.for_room(ACC, "raum-1") == []
    m = _g("Altes Ziel hier")
    _decide(goals.propose(ACC, "raum-1", actor=DELTA, nr=m, state="verworfen"), "d2", 6)
    assert ks.resolve_pending(ACC, "d2", "option", 1, CLICK)["result"] == "goal_unchanged"
    _decide(goals.propose(ACC, "raum-1", actor=DELTA, nr=m, state="verworfen"), "d3", 7)
    assert ks.resolve_pending(ACC, "d3", "option", 0, CLICK)["result"] == "goal_dropped"
    for kw, err in (({"nr": m, "state": "erreicht"}, (409, "goal_closed")), ({"nr": 99, "state": "erreicht"}, (404, "unknown_goal")),
                    ({"nr": n + 5, "state": "offen"}, (422, "invalid_value")), ({"nr": "1", "state": "erreicht"}, (422, "invalid_value"))):
        with pytest.raises(ks.KanbanError) as e:
            goals.propose(ACC, "raum-1", actor=DEV2, **kw)
        assert _code(e) == err, kw


@pytest.mark.parametrize("kw,err", [
    ({"title": "x" * 81}, (422, "invalid_value")), ({"title": "Ok", "done_when": "y" * 201}, (422, "invalid_value")),
    ({"title": "  "}, (400, "bad_request")), ({"title": "!!!"}, (422, "invalid_value")),
])
def test_vorschlag_laengengrenzen(kw, err):
    with pytest.raises(ks.KanbanError) as e:
        goals.propose(ACC, "raum-1", actor=DEV2, **kw)
    assert _code(e) == err
    assert ks.pending(ACC) == []
    assert goals.propose(ACC, "raum-1", actor=DEV2, title="x" * 80, done_when="y" * 200)["pending_id"]   # Grenzen genau


def test_vorschlag_rechte():
    for actor, err in ((FREMD, (403, "not_owner_agent")), (GUEST, (403, "owner_only")), (HELP, (403, "owner_only"))):
        with pytest.raises(ks.KanbanError) as e:
            goals.propose(ACC, "raum-1", actor=actor, title="Fremder Vorschlag")
        assert _code(e) == err
    assert goals.propose(ACC, "raum-1", actor=OWNER, title="Eigener Vorschlag")["pending_id"]   # Positivkontrolle


def test_klick_karte_nie_per_stimme():
    class It:
        question, options, click_only = "Leitstern setzen: Preisseite live?", ["Ja, setzen", "Nein"], True
    assert voiceauth.is_sensitive(It()) is True
    It.click_only = False
    assert voiceauth.is_sensitive(It()) is False                              # Positivkontrolle: harmloser Text
    assert "nur mit deinem Klick" in voiceauth.sensitive_refusal(4, en=False, click_only=True)


def test_hub_karte_click_only_und_stimme_abgelehnt():
    from agent import decisions

    b = decisions.Board()
    it = b.create_kanban("Leitstern setzen: Preisseite live?", ["Ja, setzen", "Nein"], None, "acc", click_only=True)
    assert it.click_only and it.kanban
    b2 = decisions.Board()
    assert b2.load_dict(b.to_dict()) == 1 and b2.items[it.id].click_only is True   # überlebt den Neustart
    assert decisions.Board().create_kanban("Frage?", ["Ja", "Nein"], None, "acc").click_only is False


# --- Delta-Block, Hinweis, Ereignis -------------------------------------------------------------------

ROWS = [{"nr": 2, "title": "Preisseite live.", "done_when": "Seite antwortet 200", "source": "room"},
        {"nr": 5, "title": "Kunden versorgt", "done_when": "", "source": "pinned"}]


def test_delta_block_mit_und_ohne_ziele():
    assert goals.delta_block([]) == ""
    text = goals.delta_block(ROWS)
    lines = text.split("\n")
    assert lines[0].startswith("Leitsterne dieses Calls")
    assert lines[1:3] == ["Leitstern 2: Preisseite live. Fertig, wenn Seite antwortet 200.", "Leitstern 5: Kunden versorgt."]
    assert len(lines) == 4                                                    # Kopf, höchstens 3 Ziele, Regel
    for part in ("Begrüßung", "einzeln", "einmal", "Am Ende", "goal_propose", "Klick"):
        assert part in lines[3], part
    guest = goals.delta_block(ROWS, guest=True)
    assert "Seite antwortet 200" not in guest and "nur die Titel" in guest
    en = goals.delta_block(ROWS, en=True)
    assert "Guiding star 2: Preisseite live. Done when Seite antwortet 200." in en
    four = goals.delta_block(ROWS + [dict(ROWS[1], nr=6), dict(ROWS[1], nr=7)])
    assert len(four.split("\n")) == 2 + goals.LEIT_MAX


def test_relay_prompt_mit_und_ohne_leitsterne_direkt_nach_dem_kern():
    """Prompt-Snapshot: ohne Leitsterne kein Block; mit Leitsternen steht der Block nach dem Kern (vor Rolle und
    Status), still neu gesetzt über kanban_changed (kein generate_reply)."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from agent import decisions as dm
    from agent.relay import DEFAULT_PERSONA, RelayAgent, build_relay_handlers

    rows: list[dict] = []

    class _Agent(RelayAgent):
        chat_ctx = None

    async def go():
        session = MagicMock()
        session.agent_state, session.user_state = "listening", "listening"
        agent = _Agent(instructions=DEFAULT_PERSONA, speakers=None)
        agent.update_instructions = AsyncMock()
        h = build_relay_handlers(session, agent, clock=lambda: 1000.0, status_interval_s=0.0, activity_interval=0.0)
        b = dm.Board()
        h.set_decisions(lambda: [])
        h.set_decision_board(lambda: b.ordered())
        h.set_goals_context(lambda: goals.delta_block(rows))
        await h.on_agent_presence(True, "Claude")
        without = agent.update_instructions.await_args.args[0]
        rows.extend(ROWS)
        await h.kanban_changed()
        return session, without, agent.update_instructions.await_args.args[0]

    session, without, with_ = asyncio.run(go())
    assert "Leitstern" not in without                                               # ohne Ziele kein Block
    assert "Leitstern 2: Preisseite live. Fertig, wenn Seite antwortet 200." in with_   # Positivkontrolle
    core_end = without.split("\n\n")[0]
    assert with_.startswith(core_end) and with_.split("\n\n")[1].startswith("Leitsterne dieses Calls")
    session.generate_reply.assert_not_called()


def test_hinweis_und_ereignis():
    assert "#2 Preisseite live; #5 Kunden versorgt" in goals.hint_line(ROWS)
    assert "never required" in goals.hint_line(ROWS)
    ev = goals.event(ROWS)
    assert (ev["type"], ev["role"], [g["nr"] for g in ev["goals"]]) == ("goals", "system", [2, 5])
    assert goals.titles_only(ROWS) == [{"nr": 2, "title": "Preisseite live."}, {"nr": 5, "title": "Kunden versorgt"}]


def test_saetze_zur_aufloesung():
    s = kanban_delta.resolution_sentence
    assert s({"result": "goal_created", "goal_nr": 3, "bound": True}, False) == "Leitstern 3 ist gesetzt."
    assert s({"result": "goal_reached", "goal_nr": 3}, False) == "Leitstern 3 ist erreicht."
    assert s({"result": "goal_dropped", "goal_nr": 3}, True) == "Guiding star 3 is dropped."
    assert s({"result": "goal_discarded"}, False) == "Gut, kein neuer Leitstern."


def test_log_ohne_inhalte(caplog):
    with caplog.at_level(logging.DEBUG):
        n = _g(GEHEIM, done_when=GEHEIM)
        goals.set_room_goals(ACC, "raum-1", [n], actor=OWNER)
        _decide(goals.propose(ACC, "raum-1", actor=DEV2, title=GEHEIM + " zwei", done_when=GEHEIM))
        ks.resolve_pending(ACC, "d1", "option", 0, CLICK)
        goals.for_room(ACC, "raum-1")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "goal propose" in text and "goal room set" in text                # Positivkontrolle
    for wort in ("Geheimer", "Müller", "Rabatt"):
        assert wort not in text


# --- HTTP und Brücke ------------------------------------------------------------------------------------

def _pings(sent_):
    return [room for room, t, _p, ids in sent_ if t == goals.PING_TOPIC and ids is None]


def test_bridge_goals_lesen_setzen_fremder_agent_403(client, acc, sent):  # noqa: F811
    a, h = acc
    n1, n2 = _g("Preisseite live", a), _g("Kunden versorgt", a)
    goals.update_goal(a, n2, {"pinned": True}, actor=OWNER)
    _v, key = agent_keys.create(a, "werkbank")
    own, guest = _lk("own-1", "dev-2", owner=True), _lk("gast-1", "dev-2", owner=False)
    r = client.get("/api/bridge/goals", headers=_h(own))
    assert r.status_code == 200 and [g["nr"] for g in r.json()["goals"]] == [n2] and r.json()["room"] == ROOM
    assert r.json()["levels"] == ["room", "pinned"] and "#" in r.json()["hint"]
    for hh in (_h(guest),):
        assert _err(client.get("/api/bridge/goals", headers=hh)) == (403, "not_owner_agent")
        assert _err(client.put("/api/bridge/goals", headers=hh, json={"goals": [n1]})) == (403, "not_owner_agent")
    b, _t = make_account("fremd@example.com")
    _v2, foreign = agent_keys.create(b, "fremd")
    assert _err(client.get("/api/bridge/goals", headers=_h(foreign), params={"room": ROOM}))[0] == 403
    assert _err(client.get("/api/bridge/goals", headers=_h(key))) == (400, "bad_request")      # Schlüssel: room Pflicht
    assert client.get("/api/bridge/goals", headers=_h(key), params={"room": ROOM}).status_code == 200
    assert client.get("/api/bridge/goals", headers=h, params={"room": ROOM}).status_code == 200  # Inhaber-Anmeldung
    assert _err(client.get("/api/bridge/goals", params={"room": ROOM}))[0] == 401                # ohne Anmeldung
    assert goals.room_goals(a, ROOM) == [] and _pings(sent) == []
    r = client.put("/api/bridge/goals", headers=_h(own), json={"goals": [n1]})
    assert r.status_code == 200 and [g["nr"] for g in r.json()["goals"]] == [n1, n2]
    assert _pings(sent) == [ROOM]                                                                # Ping ohne Inhalt
    assert _err(client.put("/api/bridge/goals", headers=_h(own), json={"goals": [1, 2, 3, 4]})) == (422, "invalid_value")
    assert _err(client.put("/api/bridge/goals", headers=_h(own), json={})) == (400, "bad_request")


def test_pin_per_patch_und_ping(client, acc, sent):  # noqa: F811
    a, h = acc
    n = _g("Preisseite live", a)
    r = client.patch(f"/api/account/goals/{n}", headers=h, json={"pinned": True})
    assert r.status_code == 200 and r.json()["goal"]["pinned"] is True
    assert ROOM in _pings(sent) and [g["nr"] for g in goals.for_room(a, ROOM)] == [n]
    assert _err(client.patch(f"/api/account/goals/{n}", headers=h, json={"pinned": "ja"})) == (400, "bad_request")


def test_join_context_goals_und_next_ereignis_nach_put(client, acc, sent):  # noqa: F811
    a, _h0 = acc
    n1, n2 = _g("Preisseite live", a, done_when="Seite antwortet 200"), _g("Kunden versorgt", a)
    goals.update_goal(a, n1, {"pinned": True}, actor=OWNER)
    _v, key = agent_keys.create(a, "Haupt")
    j = _bridge_join(client, "haupt", key)
    ctx = j["context"]
    assert [g["nr"] for g in ctx["goals"]] == [n1] and ctx["goals"][0]["done_when"] == "Seite antwortet 200"
    assert "Preisseite live" in ctx["goals_hint"]
    gj = _bridge_join(client, "gast")                                           # Agent ohne Schlüssel: keine Ziele
    assert gj["context"]["goals"] == [] and gj["context"]["goals_hint"] == ""
    hh = _h(j["session"])
    while client.get("/api/bridge/next", headers=hh, params={"timeout": 0.1}).json()["type"] != "timeout":
        pass
    r = client.put("/api/bridge/goals", headers=hh, json={"goals": [n2]})
    assert r.status_code == 200
    ev = client.get("/api/bridge/next", headers=hh, params={"timeout": 1}).json()
    assert ev["type"] == "goals" and [g["nr"] for g in ev["goals"]] == [n2, n1] and "never required" in ev["text"]
    # Ping vom Worker (vh.goals im Raum) ohne Änderung: kein zweites Ereignis
    room = FakeRoom.instances[-2]
    _call(client, room.emit, "data_received", FakePacket(goals.PING_TOPIC, {"v": 1}, "voice-ai-1"))
    assert client.get("/api/bridge/next", headers=hh, params={"timeout": 0.2}).json()["type"] == "timeout"
    goals.update_goal(a, n2, {"state": "erreicht"}, actor=OWNER)                # Änderung über einen anderen Weg
    _call(client, room.emit, "data_received", FakePacket(goals.PING_TOPIC, {"v": 1}, "voice-ai-1"))
    ev = client.get("/api/bridge/next", headers=hh, params={"timeout": 1}).json()
    assert ev["type"] == "goals" and [g["nr"] for g in ev["goals"]] == [n1]
    gh = _h(gj["session"])                                                       # Gast-Agent bekommt nie ein goals
    seen = [client.get("/api/bridge/next", headers=gh, params={"timeout": 0.1}).json()["type"] for _ in range(4)]
    assert "goals" not in seen


# --- Worker (kanban_live): Verteilung und Vorschlag eines Agenten -------------------------------------

def test_worker_verteilt_inhaber_voll_gast_nur_titel_ping_und_delta_hook():
    import asyncio
    import json

    from agent import kanban_live as kl

    from .test_kanban_live import ACC as KACC
    from .test_kanban_live import GAST, MINE, INHABER, _settle, _setup

    async def go():
        live, _hub, lp, room, _acc = _setup(INHABER, GAST, MINE)
        n = goals.create_goal(KACC, "Preisseite live", actor=OWNER, done_when="Seite antwortet 200")["goal"]["nr"]
        goals.set_room_goals(KACC, room.name, [n], actor=OWNER)
        seen: list = []
        live.on_leitsterne = seen.append
        rows = await live.leitsterne()
        await _settle(live)
        leit = lp.topic(kl.TOPIC_LEIT)
        full = [o for o, d in leit if d == ["inhaber"]]
        titles = [o for o, d in leit if d == ["gast"]]
        assert full[-1]["goals"][0]["done_when"] == "Seite antwortet 200" and full[-1]["goals"][0]["source"] == "room"
        assert titles[-1]["goals"] == [{"nr": n, "title": "Preisseite live"}]          # Gast: nur Titel
        assert [d for _o, d in lp.topic(kl.TOPIC_GOALS_PING)] == [[]]                 # Ping an alle, ohne Inhalt
        assert lp.topic(kl.TOPIC_GOALS_PING)[0][0] == {"v": 1}
        assert seen == [rows] and live.leitsterne_rows() == rows
        before = len(lp.sent)
        await live.leitsterne()                                                     # unverändert: nichts
        assert len(lp.sent) == before
        # Agent schlägt vor: fremder Agent wird abgelehnt, eigener bekommt eine Karte nur per Klick
        from .test_kanban_live import FREMD
        live.on_goal_packet(FREMD, json.dumps({"op": "propose", "title": "Fremdes Ziel", "req": 1}).encode())
        live.on_goal_packet(MINE, json.dumps({"op": "propose", "title": "Leitsterne live", "done_when": "zwei Agenten",
                                               "req": "a"}).encode())
        await _settle(live)
        await asyncio.sleep(0.05)
        acks = lp.topic(kl.TOPIC_GOAL_STATUS)
        by = {tuple(d): o for o, d in acks}
        assert by[(FREMD.identity,)] == {"op": "propose", "ok": False, "req": 1, "error": "not_owner_agent"}
        ok = by[(MINE.identity,)]
        assert ok["ok"] is True and ok["req"] == "a" and isinstance(ok["number"], int)
        it = next(i for i in _hub.board.items.values() if i.number == ok["number"])
        assert it.click_only and it.kanban and it.question == "Leitstern setzen: Leitsterne live?"
        assert [p["kind"] for p in ks.pending(KACC, open_only=True)] == ["goal_set"]
        res = ks.resolve_pending(KACC, it.id, "option", 0, CLICK)                   # Klick des Inhabers
        assert res["result"] == "goal_created"
        rows = await live.leitsterne()
        assert [g["title"] for g in rows] == ["Preisseite live", "Leitsterne live"]
    asyncio.run(go())


# --- Klick pinnt ans Konto (Karte XXXXXXXX DoD 3: Folgecall liest die Ziele) ------------------------

def test_klick_pinnt_ziel_folgecall_sieht_es():
    _decide(goals.propose(ACC, "raum-1", actor=DEV2, title="Onboarding unter fuenf Minuten"))
    res = ks.resolve_pending(ACC, "d1", "option", 0, CLICK)
    assert (res["result"], res["bound"], res["pinned"]) == ("goal_created", True, True) and "reason" not in res
    assert goals.get_goal(ACC, res["goal_nr"])["pinned"] is True
    assert [g["nr"] for g in goals.for_room(ACC, "raum-2")] == [res["goal_nr"]]    # neuer Call, gleiches Konto
    assert kanban_delta.resolution_sentence(res, False) == (
        f"Leitstern {res['goal_nr']} ist gesetzt. Er gilt auch in den nächsten Calls.")


def test_klick_pin_ueber_drei_sichtbar_mit_grund():
    for t in ("Eins dort", "Zwei dort", "Drei dort"):
        goals.update_goal(ACC, _g(t), {"pinned": True}, actor=OWNER)
    _decide(goals.propose(ACC, "raum-1", actor=DEV2, title="Vier dort"))
    res = ks.resolve_pending(ACC, "d1", "option", 0, CLICK)
    assert (res["result"], res["bound"], res["pinned"], res["pinned_open"]) == ("goal_created", True, True, 4)
    assert res["reason"] == "pinned_over (4 angepinnt, in Folgecalls gelten die 3 ältesten)"
    rows, omitted = goals.for_room_split(ACC, "raum-2")
    assert len(rows) == 3 and res["goal_nr"] in [o["nr"] for o in omitted]   # nie still: omitted mit Grund
    assert "die drei ältesten" in kanban_delta.resolution_sentence(res, False)


def test_kartentext_nennt_folgecalls(monkeypatch):
    p = goals.propose(ACC, "raum-1", actor=DEV2, title="Text hier")
    assert "Gilt für diesen und die nächsten Calls." in p["ask"]["context"]
    monkeypatch.setenv(goals.PIN_ENV, "0")
    assert "Gilt für diesen Call." in goals.propose(ACC, "raum-1", actor=DEV2, title="Text dort")["ask"]["context"]
    monkeypatch.delenv(goals.PIN_ENV)
    monkeypatch.setenv(goals.LEVELS_ENV, "room")                 # ohne Ebene pinned: kein Pin, alter Text
    assert not goals.pin_on_click()
    assert "Gilt für diesen Call." in goals.propose(ACC, "raum-1", actor=DEV2, title="Text da")["ask"]["context"]


def test_klick_pin_abschaltbar(monkeypatch):
    monkeypatch.setenv(goals.PIN_ENV, "0")
    _decide(goals.propose(ACC, "raum-1", actor=DEV2, title="Nur dieser Call"))
    res = ks.resolve_pending(ACC, "d1", "option", 0, CLICK)
    assert "pinned" not in res and goals.get_goal(ACC, res["goal_nr"])["pinned"] is False
    assert goals.for_room(ACC, "raum-2") == []


def test_nein_pinnt_nichts():
    _decide(goals.propose(ACC, "raum-1", actor=DEV2, title="Abgelehnt hier"))
    assert ks.resolve_pending(ACC, "d1", "option", 1, CLICK)["result"] == "goal_discarded"
    assert goals.list_goals(ACC) == []
