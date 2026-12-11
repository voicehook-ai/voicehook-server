"""Fähigkeiten der Teilnehmer je Konto über Calls hinweg (Inhabers Ja 27.10.2026), account_abilities.py.

Alle Namen/Konten erfunden. Jeder Test hat eine Positivkontrolle (derselbe Aufbau ohne die geprüfte Wirkung)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from agent import account_abilities as aa
from agent import lang as call_lang
from agent import style_routes
from agent.abilities import AbilityLog
from agent.billing import db
from agent.server import app
from agent.tests.billing_helpers import make_account

URL = "/api/me/abilities"
OPEN = "Öffne RunPod in Inhabers Chrome"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(call_lang, "_current", "de")
    style_routes._HITS.clear()
    yield
    style_routes._HITS.clear()


@pytest.fixture
def client():
    return TestClient(app)


def _h(w: str) -> dict:
    return {"X-Wallet-Token": w}


def _call(account: str | None, *texts: str, who: str = "Router") -> AbilityLog:
    """Ein Call: Log anhängen (Vorladen + Schreiben), Texte als Agent-Aktivität."""
    log = AbilityLog()
    aa.attach(log, account)
    for t in texts:
        log.note(who, t)
    return log


# ----- Schreiben + Vorladen --------------------------------------------------------------
def test_schreiben_am_call_ende_und_vorladen_mit_datum():
    acc, _w = make_account("a@example.com")
    _call(acc, OPEN)
    rows = aa.load(acc)
    assert [(r["who"], r["kind"], r["source"]) for r in rows] == [("Router", "browser", "detected")]
    assert rows[0]["ability"] == "steuert den Browser (Chrome) des Nutzers"
    # Call 2: ab Sekunde 0 bekannt, klar getrennt, mit Datum
    log2 = _call(acc)
    blk = log2.block(en=False)
    day = rows[0]["last_seen"][:10]
    assert "Bekannt aus früheren Calls" in blk and "Router: steuert den Browser" in blk
    assert f"{day[8:10]}.{day[5:7]}.{day[:4]}" in blk
    assert "Fähigkeiten im Call (gemerkt" not in blk   # nichts als im Call bestätigt ausgegeben
    assert "Known from earlier calls" in log2.block(en=True)
    # Positivkontrolle: anderes Konto kennt nichts
    other, _ = make_account("b@example.com")
    assert _call(other).block(en=False) == ""


def test_live_fall_router_chrome_call2_kennt_es_ab_sekunde_0():
    acc, _w = make_account("a@example.com")
    _call(acc, OPEN)                       # Call 1: Router-Activity
    log2 = _call(acc)                      # Call 2 beginnt
    e = log2.match("ich habe keinen Zugriff auf den Browser")
    assert e is not None and e["who"] == "Router" and e["known"]
    assert "Soweit ich aus früheren Calls weiß" in log2.sentence(e, en=False)


def test_erneute_erwaehnung_bestaetigt_und_last_seen_neu():
    acc, _w = make_account("a@example.com")
    _call(acc, OPEN)
    old = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    conn = db.connect()
    conn.execute("UPDATE account_abilities SET last_seen = ?, first_seen = ?", (old, old))
    conn.close()
    log = _call(acc)
    assert log.entries()[0]["known"] is True
    assert log.note("Router", "Zapmail im Browser geöffnet") == 1      # bestätigt
    assert log.entries()[0]["known"] is False
    blk = log.block(en=False)
    assert "Fähigkeiten im Call (gemerkt" in blk and "Bekannt aus früheren Calls" not in blk
    row = aa.load(acc)[0]
    assert row["last_seen"] > old and row["first_seen"] == old          # first_seen bleibt
    # Positivkontrolle: Idempotenz, ein zweiter Eintrag derselben Art legt keine zweite Zeile an
    log.note("Router", "Tab geöffnet in Chrome")
    assert len(aa.load(acc)) == 1


def test_90_tage_grenze():
    acc, _w = make_account("a@example.com")
    _call(acc, OPEN, "SSH auf devbox: Logs gelesen")
    conn = db.connect()
    old = (datetime.now(UTC) - timedelta(days=91)).isoformat()
    conn.execute("UPDATE account_abilities SET last_seen = ? WHERE kind = 'browser'", (old,))
    fresh = (datetime.now(UTC) - timedelta(days=89)).isoformat()
    conn.execute("UPDATE account_abilities SET last_seen = ? WHERE kind LIKE 'ssh%'", (fresh,))
    conn.close()
    log = _call(acc)
    kinds = {e["kind"] for e in log.entries()}
    assert kinds == {"ssh"}                                          # 89 Tage ja, 91 Tage nein
    conn = db.connect()
    n = conn.execute("SELECT COUNT(*) FROM account_abilities WHERE kind = 'browser'").fetchone()[0]
    conn.close()
    assert n == 0                                                    # beim Laden aufgeräumt


def test_gast_raum_ohne_konto_schreibt_nichts():
    log = _call(None, OPEN)
    assert len(log) == 1 and log.on_account is None                  # im Call gemerkt, nicht im Konto
    conn = db.connect()
    n = conn.execute("SELECT COUNT(*) FROM account_abilities").fetchone()[0]
    conn.close()
    assert n == 0
    # Positivkontrolle: mit Konto entsteht eine Zeile
    acc, _w = make_account("a@example.com")
    _call(acc, OPEN)
    assert len(aa.load(acc)) == 1


def test_label_nie_menschenname_telefon_oder_mail():
    acc, _w = make_account("a@example.com")
    assert aa.clean_who("+49 151 2345 6789") is None and aa.clean_who("max@example.com") is None
    assert aa.clean_who("Helfer voicehook-dev") == "Helfer voicehook-dev"
    _call(acc, OPEN, who="+49 151 23456789")
    assert aa.load(acc) == []


def test_ssh_hosts_getrennt_und_explizit():
    acc, _w = make_account("a@example.com")
    log = AbilityLog()
    aa.attach(log, acc)
    log.note("Helfer voicehook-dev", "SSH auf devbox: Logs gelesen")
    log.note("Helfer voicehook-dev", "SSH auf hetzner: Logs gelesen")
    log.note_explicit("Router", ["kann Mails lesen"])
    rows = aa.load(acc)
    assert {(r["kind"], r["source"]) for r in rows} == {
        ("ssh:devbox", "detected"), ("ssh:hetzner", "detected"), ("x:kann mails lesen", "declared")}
    log2 = _call(acc)
    blk = log2.block(en=False)
    assert "hat SSH auf devbox" in blk and "hat SSH auf hetzner" in blk and "kann Mails lesen" in blk


def test_callstate_bestaetigt_schlaegt_bekannt():
    acc, _w = make_account("a@example.com")
    _call(acc, OPEN)
    a = AbilityLog()
    a.note("Router", OPEN)
    snap = a.to_dict()
    b = AbilityLog()
    aa.attach(b, acc)
    assert b.entries()[0]["known"] is True
    assert b.restore(snap) == 1 and b.entries()[0]["known"] is False


# ----- API --------------------------------------------------------------------------------
def test_api_guest_401_und_liste(client):
    for h in ({}, {"X-Wallet-Token": "vhw_bogus"}):
        assert client.get(URL, headers=h).status_code == 401
        assert client.post(URL + "/delete", headers=h, json={"kind": "browser"}).status_code == 401
    acc, w = make_account("a@example.com")
    assert client.get(URL, headers=_h(w)).json()["items"] == []        # leer
    _call(acc, OPEN)                                                    # Positivkontrolle
    j = client.get(URL, headers=_h(w)).json()
    assert [i["who"] for i in j["items"]] == ["Router"] and j["retention_days"] == 90
    assert set(j["items"][0]) == {"id", "who", "ability", "kind", "source", "first_seen", "last_seen"}


def test_api_loeschen_per_ids_und_kind(client):
    acc, w = make_account("a@example.com")
    _call(acc, OPEN, "SSH auf devbox: Logs gelesen", "PR #12 gemergt")
    items = client.get(URL, headers=_h(w)).json()["items"]
    assert len(items) == 3
    ssh = next(i for i in items if i["kind"] == "ssh:devbox")
    r = client.post(URL + "/delete", headers=_h(w), json={"ids": [ssh["id"]]})
    assert r.status_code == 200 and r.json()["removed"] == 1 and len(r.json()["items"]) == 2
    r = client.post(URL + "/delete", headers=_h(w), json={"kind": "browser", "who": "Router"})
    assert r.json()["removed"] == 1
    r = client.post(URL + "/delete", headers=_h(w), json={"kind": "code"})
    assert r.json()["removed"] == 1 and r.json()["items"] == []
    assert client.post(URL + "/delete", headers=_h(w), json={}).status_code == 422
    assert client.post(URL + "/delete", headers=_h(w), json={"ids": ["x"]}).status_code == 422
    # nach dem Löschen lädt der nächste Call nichts mehr vor
    assert len(_call(acc)) == 0


def test_api_nur_eigenes_konto(client):
    a, wa = make_account("a@example.com")
    b, wb = make_account("b@example.com")
    _call(a, OPEN)
    assert client.get(URL, headers=_h(wb)).json()["items"] == []        # fremdes Konto: leer
    iid = client.get(URL, headers=_h(wa)).json()["items"][0]["id"]
    r = client.post(URL + "/delete", headers=_h(wb), json={"ids": [iid]})
    assert r.status_code == 200 and r.json()["removed"] == 0            # fremde id: nichts gelöscht
    r = client.post(URL + "/delete", headers=_h(wb), json={"kind": "browser"})
    assert r.json()["removed"] == 0
    assert len(client.get(URL, headers=_h(wa)).json()["items"]) == 1    # Positivkontrolle: bleibt bei a
    assert b != a
