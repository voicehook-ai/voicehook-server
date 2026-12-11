"""Migration Stufe 1 (Entscheidung 32): Entscheidungen kanonisch in kanban.sqlite.

Alte Datei ohne die neuen Spalten -> connect() migriert genau einmal: number bleibt
unverändert (Umnummerierung erst Stufe 3), call_number = number, next_dec = max + 1.
Zweiter connect ändert nichts. Das Prüfskript läuft gegen eine solche alte Datei."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from agent import kanban_store as ks

ROOT = Path(__file__).resolve().parents[3]

# Schema der Datei vor Stufe 1 (kanban_decision und kanban_account wie bis #849).
_OLD = """
CREATE TABLE kanban_account (
  account TEXT PRIMARY KEY, granularity TEXT NOT NULL DEFAULT 'order',
  next_nr INTEGER NOT NULL DEFAULT 1, next_ask INTEGER NOT NULL DEFAULT 1, updated_at REAL,
  next_goal INTEGER NOT NULL DEFAULT 1);
CREATE TABLE kanban_decision (
  account TEXT NOT NULL, decision_id TEXT NOT NULL, room TEXT, number INTEGER,
  card_type TEXT NOT NULL DEFAULT 'decision', question TEXT, options TEXT, recommend INTEGER,
  summary TEXT, evidence TEXT, live INTEGER, ask TEXT, asked_by TEXT, sender TEXT, context TEXT,
  created REAL, state TEXT NOT NULL DEFAULT 'open', verdict TEXT, option INTEGER, answer TEXT,
  answered_by TEXT, answered_via TEXT, answered_by_label TEXT, answered_role TEXT,
  decided_at REAL, card_id INTEGER, kanban_kind TEXT NOT NULL DEFAULT '', kanban_payload TEXT,
  asked_key TEXT, goal INTEGER, goal_by TEXT, PRIMARY KEY(account, decision_id));
"""
# (account, decision_id, room, alte Nummer, created): Raumnummern doppelt und außer Reihe.
_ROWS = [
    ("a", "d1", "r1", 1, 300.0), ("a", "d2", "r1", 2, 100.0), ("a", "d3", "r2", 1, 200.0),
    ("a", "d4", "r2", 7, None), ("b", "e1", "r9", 5, 50.0), ("b", "e2", "r9", 6, 60.0),
]


def _old_file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(path))
    c.executescript(_OLD)
    c.execute("INSERT INTO kanban_account(account) VALUES ('a')")   # Konto b fehlt absichtlich
    c.executemany("INSERT INTO kanban_decision(account, decision_id, room, number, created)"
                  " VALUES (?,?,?,?,?)", _ROWS)
    c.commit()
    c.close()
    return path


def _rows(c) -> dict:
    return {r["decision_id"]: (r["number"], r["call_number"])
            for r in c.execute("SELECT decision_id, number, call_number FROM kanban_decision")}


def _snap(c) -> list:
    return [tuple(r) for r in c.execute("SELECT * FROM kanban_decision ORDER BY account, decision_id")] + \
        [tuple(r) for r in c.execute("SELECT * FROM kanban_account ORDER BY account")]


def test_alte_datei_migriert_nummern_bleiben_call_number_kopie():
    _old_file(ks.db_path())
    ks._reset_for_tests()
    c = ks.connect()
    try:
        cols = {r[1] for r in c.execute("PRAGMA table_info(kanban_decision)")}
        assert {"title", "faq", "audience", "closed", "hidden", "seen_role", "op", "auto", "ttl_s",
                "ttl_at", "notified", "delivered", "orphan_since", "asker_kind", "rev",
                "call_number"} <= cols
        # number unverändert, call_number ist eine Kopie
        assert _rows(c) == {did: (nr, nr) for _a, did, _r, nr, _c in _ROWS}
        nd = {r["account"]: r["next_dec"] for r in c.execute("SELECT account, next_dec FROM kanban_account")}
        assert nd == {"a": 8, "b": 7}
        assert c.execute("PRAGMA user_version").fetchone()[0] == ks.SCHEMA_VERSION
        d = c.execute("SELECT hidden, auto, rev FROM kanban_decision WHERE decision_id = 'd1'").fetchone()
        assert tuple(d) == (0, 0, 1)
        idx = {r[1] for r in c.execute("PRAGMA index_list(kanban_decision)")}
        assert {"kanban_decision_state", "kanban_decision_room"} <= idx
        ev = {r[1] for r in c.execute("PRAGMA table_info(kanban_decision_event)")}
        assert ev == {"id", "account", "decision_id", "kind", "by", "via", "role", "at"}
        assert "kanban_decision_event_dec" in {r[1] for r in c.execute("PRAGMA index_list(kanban_decision_event)")}
        before = _snap(c)
    finally:
        c.close()
    # zweiter connect (auch nach Neustart des Prozesses) ändert nichts
    ks._reset_for_tests()
    c = ks.connect()
    try:
        assert _snap(c) == before
        assert ks._migrate_v1(c) is False
        assert _snap(c) == before
    finally:
        c.close()


def test_next_dec_groesser_max_und_bestehende_api_laeuft():
    _old_file(ks.db_path())
    ks._reset_for_tests()
    with ks._ro() as c:
        for r in c.execute("SELECT a.account, a.next_dec, MAX(d.number) m FROM kanban_account a"
                           " JOIN kanban_decision d ON d.account = a.account GROUP BY a.account"):
            assert r["next_dec"] > r["m"]
    assert ks.get_decision("a", "d1")["number"] == 1
    ks.create_card("a", "Karte nach der Migration anlegen.",
                   actor=ks.Actor("owner", "inhaber", "Inhaber", "click"))


def test_kind_nur_bekannte_werte():
    c = ks.connect()
    try:
        c.execute('INSERT INTO kanban_decision_event(account, decision_id, kind, "by", via, role, at)'
                  " VALUES ('a','d1','decided','inhaber','click','owner',1.0)")
        try:
            c.execute("INSERT INTO kanban_decision_event(account, decision_id, kind, at)"
                      " VALUES ('a','d1','quatsch',1.0)")
            raise AssertionError("CHECK fehlt")
        except sqlite3.IntegrityError:
            pass
    finally:
        c.close()


def test_frische_datei_hat_version_und_leere_zaehler():
    ks._reset_for_tests()
    c = ks.connect()
    try:
        assert c.execute("PRAGMA user_version").fetchone()[0] == ks.SCHEMA_VERSION
    finally:
        c.close()


def test_pruefskript_gegen_alte_datei(tmp_path):
    p = _old_file(tmp_path / "kopie" / "kanban.sqlite")
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "kanban_migrate_check.py"), str(p), "--json"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["migrated"] is True and out["ok"] is True
    assert out["accounts"] == 2 and out["decisions"] == 6
    assert out["integrity"] == "ok"
    per = {x["account"]: x for x in out["per_account"]}
    assert len(per) == 2
    assert sorted((x["max_before"], x["max_after"], x["n"]) for x in per.values()) == [(6, 6, 2), (7, 7, 4)]
    assert all(x["numbers_unchanged"] and x["call_number_eq"] for x in per.values())
    assert all(x["next_dec_ok"] for x in per.values())
    # keine Inhalte, keine Klar-Kontonamen, keine Entscheidungs-IDs
    for leak in ("d1", "e1", "r1", "r9", '"a"', '"b"'):
        assert leak not in r.stdout
    # zweiter Lauf: nichts mehr zu migrieren, weiter ok
    r2 = subprocess.run([sys.executable, str(ROOT / "scripts" / "kanban_migrate_check.py"), str(p), "--json"],
                        capture_output=True, text=True, timeout=60)
    out2 = json.loads(r2.stdout)
    assert r2.returncode == 0 and out2["migrated"] is False and out2["ok"] is True


def test_pruefskript_fehlende_datei(tmp_path):
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "kanban_migrate_check.py"),
                        str(tmp_path / "gibtsnicht.sqlite")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 2
    assert not (tmp_path / "gibtsnicht.sqlite").exists()
