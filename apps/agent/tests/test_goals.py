"""Ziele je Konto (goals.py, Neue Oberfläche Variante B): Speicher, Rechte, Vorrang der Zuordnung,
Reihenfolge, Pakete, Migration und Log ohne Inhalte. Jede Regel mit Positivkontrolle."""

from __future__ import annotations

import logging
import sqlite3

import pytest

from agent import goals
from agent import kanban_store as ks

ACC = "acc-ziele"
OWNER = ks.Actor("owner", "inhaber", "Inhaber", "click")
DELTA = ks.Actor("delta_voice", "", "Delta", "voice")
DEV2 = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True)
DEV3 = ks.Actor("agent", "dev-3", "dev-3", "cli", owner_agent=True)
HELP = ks.Actor("helper", "h\nstrategie", "Strategie", "relay", owner_agent=True)
FREMD = ks.Actor("agent", "gast-bot", "gast-bot", "cli")           # Agent eines Gastes, owner_agent=False
GUEST = ks.Actor("guest", "gast", "Gast", "click")
GEHEIM = "Geheimer Zielsatz Kunde Müller Rabatt 40 Prozent"


@pytest.fixture(autouse=True)
def _clean():
    yield
    ks.unsubscribe_all()


def _g(title="Preisseite online bringen", actor=OWNER, **kw) -> int:
    return goals.create_goal(ACC, title, actor=actor, **kw)["goal"]["nr"]


def _code(exc) -> tuple[int, str]:
    return exc.value.code, exc.value.error


def _seed(title: str, actor: ks.Actor) -> int:
    """Ziel mit created_by eines Agenten/Delta (Altbestand vor der Klick-Pflicht): Inhaber legt an, Herkunft per SQL."""
    import json  # noqa: PLC0415

    n = _g(title)
    with ks._tx() as c:
        c.execute("UPDATE kanban_goal SET created_by = ? WHERE account = ? AND nr = ?",
                  (json.dumps(goals._created_by(actor)), ACC, n))
    return n


# --- Datenmodell, Anlegen, Dubletten ------------------------------------------------------------

def test_ziel_felder_nummern_und_standardwerte():
    r = goals.create_goal(ACC, "Preisseite online bringen", actor=OWNER, done_when="Seite live, Test grün",
                          project="Produkt", now=100.0)
    g = r["goal"]
    assert r["result"] == "created"
    assert set(g) == {"id", "nr", "title", "done_when", "project", "state", "pinned", "created_by", "created_at",
                      "updated_at", "closed_at"}
    assert (g["nr"], g["state"], g["project"], g["done_when"]) == (1, "offen", "produkt", "Seite live, Test grün")
    assert g["created_by"] == {"kind": "owner", "key": "inhaber", "label": "Inhaber"}
    assert (g["created_at"], g["closed_at"], g["pinned"]) == (100.0, None, False)
    g2 = goals.create_goal(ACC, "Zweites Ziel", actor=OWNER)["goal"]
    assert g2["nr"] == 2 and g2["project"] == "sonstiges" and g2["done_when"] == ""
    for actor in (DEV2, DELTA, HELP):   # Klick-Pflicht (Leitsterne): Agenten und Delta schlagen nur vor
        with pytest.raises(ks.KanbanError) as e:
            goals.create_goal(ACC, "Drittes Ziel", actor=actor)
        assert _code(e) == (403, "owner_only")
    assert goals.create_goal("acc-zwei", "Anderes Konto", actor=OWNER)["goal"]["nr"] == 1   # Nummer je Konto


def test_dublette_ueber_normalisierten_titel_nur_solange_offen():
    a = goals.create_goal(ACC, "Preisseite online bringen", actor=OWNER)["goal"]
    r = goals.create_goal(ACC, "  online   bringen: Preisseite ", actor=OWNER)   # Wortmenge wie topic_key
    assert r["result"] == "same" and r["goal"]["nr"] == a["nr"]
    assert len(goals.list_goals(ACC)) == 1
    goals.update_goal(ACC, a["nr"], {"state": "erreicht"}, actor=OWNER)
    assert goals.create_goal(ACC, "Preisseite online bringen", actor=OWNER)["result"] == "created"   # Positivkontrolle


@pytest.mark.parametrize("kw,err", [
    ({"title": "x" * 81}, (422, "invalid_value")),
    ({"title": "   "}, (400, "bad_request")),
    ({"title": "!!!"}, (422, "invalid_value")),
    ({"title": "Ok", "done_when": "y" * 201}, (422, "invalid_value")),
    ({"title": "Ok", "project": "mars"}, (422, "invalid_value")),
])
def test_eingaben_werden_geprueft(kw, err):
    with pytest.raises(ks.KanbanError) as e:
        goals.create_goal(ACC, actor=OWNER, **kw)
    assert _code(e) == err
    assert goals.list_goals(ACC) == []
    assert goals.create_goal(ACC, "x" * 80, actor=OWNER)["result"] == "created"   # Grenze genau 80


def test_ref_pruefung():
    assert goals.check_ref(2) == 2 and goals.check_ref("3") == 3 and goals.check_ref(" Preis  Seite ") == "Preis Seite"
    assert goals.check_ref(None) is None and goals.check_ref(0) is None and goals.check_ref("") is None
    for bad in (True, -1, 1.5, [1], {"a": 1}, "x" * 81, 100_000):
        with pytest.raises(ValueError):
            goals.check_ref(bad)


def test_resolve_nr_titel_unbekannt_verworfen():
    a, b = _g("Preisseite online bringen"), _g("Onboarding Chat reparieren")
    assert goals.resolve(ACC, a) == a and goals.resolve(ACC, str(b)) == b
    assert goals.resolve(ACC, "onboarding chat reparieren") == b
    assert goals.resolve(ACC, 99) is None and goals.resolve(ACC, "gibt es nicht") is None
    assert goals.resolve(ACC, {"x": 1}) is None and goals.resolve("acc-anders", a) is None   # kein Fehler, kein Anlegen
    goals.update_goal(ACC, b, {"state": "verworfen"}, actor=OWNER)
    assert goals.resolve(ACC, b) is None                      # verworfene Ziele nimmt kein Element mehr auf
    assert len(goals.list_goals(ACC)) == 2


# --- Rechte: Inhaber, Delta, eigene Agenten; nie fremde Agenten oder Gäste ----------------------

def test_fremder_agent_wird_abgelehnt_eigener_darf():
    for actor in (FREMD, ks.Actor("helper", "h\ngast", "Gast-Helfer", "relay")):
        with pytest.raises(ks.KanbanError) as e:
            goals.create_goal(ACC, "Fremdes Ziel", actor=actor)
        assert _code(e) == (403, "not_owner_agent")
    assert goals.list_goals(ACC) == []
    n = _seed("Eigenes Ziel", DEV2)                                           # Positivkontrolle: eigener Agent
    assert goals.update_goal(ACC, n, {"title": "Eigenes Ziel neu"}, actor=DEV2)["title"] == "Eigenes Ziel neu"
    n = _g("Anderes")
    with pytest.raises(ks.KanbanError) as e:
        goals.update_goal(ACC, n, {"title": "Gekapert"}, actor=FREMD)
    assert _code(e) == (403, "not_owner_agent")
    with pytest.raises(ks.KanbanError) as e:
        goals.tag_card(ACC, ks.create_card(ACC, "Karte für das Ziel hier.", actor=OWNER)["nr"], n, "agent", actor=FREMD)
    assert _code(e) == (403, "not_owner_agent")


def test_gast_darf_nichts():
    n = _g()
    for fn in (lambda: goals.create_goal(ACC, "Gast Ziel", actor=GUEST),
               lambda: goals.update_goal(ACC, n, {"title": "Gast Titel"}, actor=GUEST),
               lambda: goals.delete_goal(ACC, n, actor=GUEST),
               lambda: goals.assign(ACC, "card", 1, n, actor=GUEST)):
        with pytest.raises(ks.KanbanError) as e:
            fn()
        assert _code(e) == (403, "owner_only")


def test_agent_aendert_nur_eigene_ziele_inhaber_und_delta_jedes():
    mine = _seed("Ziel von dev-2", DEV2)
    other = _g("Ziel vom Inhaber")
    assert goals.update_goal(ACC, mine, {"title": "Ziel von dev-2 neu"}, actor=DEV2)["title"] == "Ziel von dev-2 neu"
    for fields in ({"state": "erreicht"}, {"pinned": True}):   # Klick-Pflicht: Zustand und Pin nur der Inhaber
        for actor in (DEV2, DELTA):
            with pytest.raises(ks.KanbanError) as e:
                goals.update_goal(ACC, mine, fields, actor=actor)
            assert _code(e) == (403, "owner_only")
    assert goals.update_goal(ACC, mine, {"state": "erreicht", "pinned": True}, actor=OWNER)["pinned"] is True
    with pytest.raises(ks.KanbanError) as e:
        goals.update_goal(ACC, other, {"title": "Gekapert vom Agenten"}, actor=DEV3)
    assert _code(e) == (403, "not_yours")
    assert goals.get_goal(ACC, other)["title"] == "Ziel vom Inhaber"
    assert goals.update_goal(ACC, mine, {"done_when": "Inhaber setzt Kriterium"}, actor=OWNER)["done_when"]
    assert goals.update_goal(ACC, mine, {"project": "kunden"}, actor=DELTA)["project"] == "kunden"


def test_loeschen_nur_inhaber_und_raeumt_zuordnungen_auf():
    n = _g()
    card = ks.create_card(ACC, "Karte am Ziel hier.", actor=OWNER)["nr"]
    goals.assign(ACC, "card", card, n, actor=OWNER)
    for actor in (DELTA, DEV2):
        with pytest.raises(ks.KanbanError) as e:
            goals.delete_goal(ACC, n, actor=actor)
        assert _code(e) == (403, "owner_only")
    gone = goals.delete_goal(ACC, n, actor=OWNER)
    assert gone == {"cards": [card], "decisions": []}
    c = ks.get_card(ACC, card)
    assert c["goal"] is None and c["goal_by"] is None
    with pytest.raises(ks.KanbanError) as e:
        goals.get_goal(ACC, n)
    assert _code(e) == (404, "unknown_goal")
    assert _g("Neues Ziel danach") == n + 1                     # Nummern werden nie wiederverwendet


def test_update_pruefungen():
    a, b = _g("Preisseite online bringen"), _g("Onboarding reparieren")
    for fields, err in (({}, (400, "bad_request")), ({"nope": 1}, (400, "bad_request")),
                        ({"state": "fertig"}, (422, "invalid_value")), ({"project": "mars"}, (422, "invalid_value")),
                        ({"title": "online Preisseite bringen"}, (409, "duplicate_goal"))):
        with pytest.raises(ks.KanbanError) as e:
            goals.update_goal(ACC, b, fields, actor=OWNER)
        assert _code(e) == err, fields
    with pytest.raises(ks.KanbanError) as e:
        goals.update_goal(ACC, 99, {"title": "Nix"}, actor=OWNER)
    assert _code(e) == (404, "unknown_goal")
    g = goals.update_goal(ACC, a, {"state": "erreicht"}, actor=OWNER, now=500.0)
    assert (g["state"], g["closed_at"]) == ("erreicht", 500.0)
    g = goals.update_goal(ACC, a, {"state": "offen", "done_when": ""}, actor=OWNER)
    assert (g["state"], g["closed_at"], g["done_when"]) == ("offen", None, "")


# --- Zuordnungsvorrang: Mensch/Delta > Agent > geerbt > ohne -------------------------------------

def _card(title="Karte fuer die Zuordnung hier.") -> int:
    return ks.create_card(ACC, title, actor=OWNER)["nr"]


def test_vorrang_mensch_ueberstimmt_agent_und_geerbt():
    g1, g2, g3 = _g("Erstes Ziel"), _g("Zweites Ziel"), _g("Drittes Ziel")
    nr = _card()
    assert goals.tag_card(ACC, nr, g1, "inherit", actor=DEV2) is True       # geerbt auf leere Karte
    assert goals.tag_card(ACC, nr, g2, "inherit", actor=DEV2) is False      # geerbt überschreibt nie
    assert (ks.get_card(ACC, nr)["goal"], ks.get_card(ACC, nr)["goal_by"]) == (g1, "inherit")
    assert goals.tag_card(ACC, nr, g2, "agent", actor=DEV2) is True         # ausdrücklich schlägt geerbt
    assert goals.tag_card(ACC, nr, g3, "agent", actor=DEV3) is True         # Agent ersetzt Agent
    r = goals.assign(ACC, "card", nr, g1, actor=OWNER)                      # Mensch gewinnt
    assert r["changed"] is True and r["goal_by"] == "owner"
    for by in ("agent", "inherit"):
        assert goals.tag_card(ACC, nr, g2, by, actor=DEV2) is False          # und bleibt
    c = ks.get_card(ACC, nr)
    assert (c["goal"], c["goal_by"]) == (g1, "owner")
    assert goals.assign(ACC, "card", nr, g2, actor=DELTA)["goal_by"] == "delta"     # Delta ordnet um, auch Mensch-Wahl
    assert ks.get_card(ACC, nr)["goal"] == g2
    assert goals.assign(ACC, "card", nr, g2, actor=DELTA)["changed"] is False       # gleiche Zuordnung ändert nichts


def test_mensch_ohne_ziel_bleibt_ohne_ziel():
    g = _g()
    nr = _card()
    goals.tag_card(ACC, nr, g, "agent", actor=DEV2)
    assert goals.assign(ACC, "card", nr, None, actor=OWNER)["goal"] is None
    assert goals.tag_card(ACC, nr, g, "agent", actor=DEV2) is False
    c = ks.get_card(ACC, nr)
    assert (c["goal"], c["goal_by"]) == (None, "owner")


def test_zuordnung_schreibt_version_und_ereignis_ohne_inhalt():
    g = _g()
    nr = _card()
    v = ks.get_card(ACC, nr)["version"]
    got: list[dict] = []
    ks.subscribe(ACC, got.append)
    goals.assign(ACC, "card", nr, g, actor=OWNER)
    assert ks.get_card(ACC, nr)["version"] == v + 1
    assert [(e["action"], e["note"], e["nr"]) for e in got] == [("goal", f"goal {g}", nr)]


def test_unbekanntes_ziel_ordnet_nie_zu():
    nr = _card()
    assert goals.tag_card(ACC, nr, 99, "agent", actor=DEV2) is False
    assert ks.get_card(ACC, nr)["goal"] is None
    with pytest.raises(ks.KanbanError) as e:
        goals.assign(ACC, "card", nr, 99, actor=OWNER)
    assert _code(e) == (404, "unknown_goal")
    for kind, ref in (("quatsch", 1), ("card", 999), ("decision", "dxx")):
        with pytest.raises(ks.KanbanError):
            goals.assign(ACC, kind, ref, None, actor=OWNER)


def test_spiegel_neue_karte_bekommt_ziel_bestehende_nach_vorrang():
    g1, g2 = _g("Erstes Ziel"), _g("Zweites Ziel")
    r = ks.mirror(ACC, DEV2, "doing", "dev-2 baut die Preisseite neu.", goal=g1, goal_by="agent")
    assert r["result"] == "created"
    assert (ks.get_card(ACC, r["nr"])["goal"], ks.get_card(ACC, r["nr"])["goal_by"]) == (g1, "agent")
    # dieselbe Zeile mit anderem ausdrücklichen Ziel: Karte zieht um
    r2 = ks.mirror(ACC, DEV2, "doing", "dev-2 baut die Preisseite neu.", goal=g2, goal_by="agent")
    assert r2["nr"] == r["nr"] and ks.get_card(ACC, r["nr"])["goal"] == g2
    # Mensch hat umgeordnet: Spiegel (auch ausdrücklich) ändert nichts mehr
    goals.assign(ACC, "card", r["nr"], g1, actor=OWNER)
    ks.mirror(ACC, DEV2, "doing", "dev-2 baut die Preisseite neu.", goal=g2, goal_by="agent")
    assert ks.get_card(ACC, r["nr"])["goal"] == g1
    # ohne Ziel: Karte ohne Ziel (Positivkontrolle für das Feld)
    r3 = ks.mirror(ACC, DEV3, "doing", "dev-3 repariert den Onboarding Chat.")
    assert ks.get_card(ACC, r3["nr"])["goal"] is None


def test_entscheidung_traegt_ziel_mensch_bleibt_und_abschlusskarte_erbt():
    g1, g2 = _g("Erstes Ziel"), _g("Zweites Ziel")
    item = {"id": "d1", "number": 1, "op": "op-dev2", "agent": "dev-2", "question": "Preisseite grün färben?",
            "options": ["Ja", "Nein"], "created": 1.0, "state": "open", "goal": g1, "goal_by": "agent"}
    ks.on_decision(ACC, "room-1", item, "created", owner_agent=True)
    assert ks.get_decision(ACC, "d1")["goal"] == g1
    goals.assign(ACC, "decision", "d1", g2, actor=OWNER)
    d = ks.get_decision(ACC, "d1")
    assert (d["goal"], d["goal_by"]) == (g2, "owner")
    # späterer Hub-Stand mit altem Agenten-Ziel (z. B. "decided") überschreibt die Menschenwahl nicht
    ks.on_decision(ACC, "room-1", {**item, "state": "decided", "verdict": "yes", "via": "click"}, "decided",
                   owner_agent=True)
    d = ks.get_decision(ACC, "d1")
    assert d["goal"] == g2 and d["goal_by"] == "owner"
    # aus der beantworteten Frage entsteht die Karte im Ziel der Frage
    cards = ks.list_cards(ACC, OWNER, "all")
    assert [c["goal"] for c in cards] == [g2]


# --- Reihenfolge ----------------------------------------------------------------------------------

def _gd(nr, state="offen"):
    return {"nr": nr, "state": state, "title": f"Ziel {nr}"}


def test_ziele_nach_kleinster_entscheidungsnummer_dann_ziel_nr_erreichte_ans_ende():
    gs = [_gd(1), _gd(2), _gd(3), _gd(4, "erreicht"), _gd(5), _gd(6, "verworfen")]
    # Ziel 3 hat #1: steht oben; Ziel 2 hat #4 (beantwortet zählt mit); 1 ohne Entscheidung; 4 erreicht klappt zu
    out = goals.order_goals(gs, {3: 1, 2: 4, 4: 2})
    assert [g["nr"] for g in out] == [3, 2, 1, 5, 4, 6]
    assert [g["nr"] for g in goals.order_goals(gs, None)] == [1, 2, 3, 5, 4, 6]          # ohne Nummern: nach Ziel-Nr
    assert [g["nr"] for g in goals.order_goals(gs, {5: 7, 1: 7})] == [1, 5, 2, 3, 4, 6]  # Gleichstand: Ziel-Nr


def test_entscheidungen_im_ziel_strikt_aufsteigend_ohne_ziel_zuletzt():
    items = [{"n": 7, "goal": 2}, {"n": 3, "goal": 1}, {"n": 9, "goal": None}, {"n": 1, "goal": 2},
             {"n": 5, "goal": 1}, {"n": 2, "goal": None}]
    groups = goals.group_decisions(items)
    assert [[i["n"] for i in g] for g in groups] == [[1, 7], [3, 5], [2, 9]]   # Ziel 2 hat #1: steht oben
    assert goals.group_decisions([]) == []


def test_pakete_reset_upsert_delete():
    a, b = _g("Preisseite online bringen"), _g("Onboarding reparieren")
    rows = goals.list_goals(ACC)
    pkg = goals.package_reset(rows, {b: 1})
    assert pkg["op"] == "reset" and [g["nr"] for g in pkg["goals"]] == [b, a]
    assert [g["min_n"] for g in pkg["goals"]] == [1, None]
    assert goals.package_upsert(rows[0], 4) == {"op": "upsert", "goal": {**rows[0], "min_n": 4}}
    assert goals.package_delete(3) == {"op": "delete", "nr": 3}


# --- Speicher: Migration, Konto löschen, Log ohne Inhalte ----------------------------------------

def test_migration_alter_datei_bekommt_ziel_spalten_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    ks._reset_for_tests()
    old = sqlite3.connect(str(tmp_path / "kanban.sqlite"))
    old.executescript("""
        CREATE TABLE kanban_account (account TEXT PRIMARY KEY, granularity TEXT NOT NULL DEFAULT 'order',
          next_nr INTEGER NOT NULL DEFAULT 1, next_ask INTEGER NOT NULL DEFAULT 1, updated_at REAL);
        CREATE TABLE kanban_card (id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, nr INTEGER NOT NULL,
          title TEXT NOT NULL, state TEXT NOT NULL, marks TEXT NOT NULL DEFAULT '[]', topic_key TEXT NOT NULL DEFAULT '',
          assignee TEXT, picked TEXT, eta TEXT, last TEXT, source TEXT, origin TEXT, proof TEXT, closed TEXT,
          done_card TEXT, owner_at REAL, points TEXT NOT NULL DEFAULT '[]', version INTEGER NOT NULL DEFAULT 1,
          created_at REAL NOT NULL, updated_at REAL NOT NULL, done_at REAL, UNIQUE(account, nr));
        CREATE TABLE kanban_decision (account TEXT NOT NULL, decision_id TEXT NOT NULL, room TEXT, number INTEGER,
          card_type TEXT NOT NULL DEFAULT 'decision', question TEXT, options TEXT, recommend INTEGER, summary TEXT,
          evidence TEXT, live INTEGER, ask TEXT, asked_by TEXT, sender TEXT, context TEXT, created REAL,
          state TEXT NOT NULL DEFAULT 'open', verdict TEXT, option INTEGER, answer TEXT, answered_by TEXT,
          answered_via TEXT, answered_by_label TEXT, answered_role TEXT, decided_at REAL, card_id INTEGER,
          kanban_kind TEXT NOT NULL DEFAULT '', kanban_payload TEXT, asked_key TEXT, PRIMARY KEY(account, decision_id));
        INSERT INTO kanban_account(account, next_nr) VALUES ('alt', 2);
        INSERT INTO kanban_card(account, nr, title, state, created_at, updated_at) VALUES ('alt', 1, 'Alte Karte', 'beauftragt', 1, 1);
    """)
    old.close()
    for _ in range(2):                                          # zweimal: idempotent
        ks._reset_for_tests()
        assert ks.get_card("alt", 1)["goal"] is None
        assert goals.create_goal("alt", "Ziel nach Migration", actor=OWNER)["goal"]["nr"] in (1, 2)
    with ks._ro() as c:
        for tbl, cols in (("kanban_card", {"goal", "goal_by"}), ("kanban_decision", {"goal", "goal_by"}),
                          ("kanban_account", {"next_goal"})):
            assert cols <= {r["name"] for r in c.execute(f"PRAGMA table_info({tbl})")}
    assert len(goals.list_goals("alt")) == 1


def test_ziele_ueberleben_wie_das_kanban_und_konto_loeschen_raeumt_auf():
    n = _g()
    ks._reset_for_tests()                                       # neue Verbindung, gleiche Datei
    assert goals.get_goal(ACC, n)["title"] == "Preisseite online bringen"
    ks.delete_account(ACC)
    assert goals.list_goals(ACC) == []


def test_log_enthaelt_nie_titel_oder_fertig_kriterium(caplog):
    with caplog.at_level(logging.DEBUG):
        n = goals.create_goal(ACC, GEHEIM, actor=OWNER, done_when=GEHEIM + " fertig")["goal"]["nr"]
        goals.create_goal(ACC, GEHEIM, actor=OWNER)                      # Dublette
        goals.update_goal(ACC, n, {"title": GEHEIM + " neu", "done_when": GEHEIM + " anders"}, actor=OWNER)
        card = _card(GEHEIM + " Karte")
        goals.assign(ACC, "card", card, n, actor=OWNER)
        goals.tag_card(ACC, card, n, "agent", actor=DEV2)
        goals.resolve(ACC, GEHEIM)
        with pytest.raises(ks.KanbanError):
            goals.create_goal(ACC, "x" * 200, actor=OWNER)
        goals.delete_goal(ACC, n, actor=OWNER)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "goal created" in text and "goal deleted" in text      # Positivkontrolle: es wird geloggt
    assert "Geheimer" not in text and "Müller" not in text and "Rabatt" not in text
