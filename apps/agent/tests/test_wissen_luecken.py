"""Wissenslücken (Karte XXXXXXXX, Produktentscheidung 09.12.2026: "wenn sich herausstellen sollte, dass ich irgendwelche Fragen
habe, die der nicht beantworten kann, dann sind das Wissenslücken. Und die müssen dann beim Digest abends gefüllt
werden.").

Auflagen Ilka:
  1. Lesen nur Inhaber (Sitzung) bzw. Agenten-Schlüssel des Kontos, sonst 403 (Gast, ohne Konto, ungültiger Schlüssel);
     ein fremdes Konto sieht nie fremde Lücken.
  2. Nur der Fragetext, Secret-Filter (Treffer: nicht gespeichert, nur gezählt), nach 30 Tagen weg.
  3. Der Satz zum Speichern fällt nur nach geglücktem Insert, sonst der bisherige ehrliche Satz.
  4. SQLite nur im Thread.
Dazu: einmal je Kette (Nachfragen sind keine neue Frage), nie bei Gast, nie mit passendem Treffer."""

from __future__ import annotations

import asyncio
import threading

import pytest

from agent import agent_keys, deltaroute, style_routes, wissen
from agent.tests.test_wissen_vor_notiz import (
    ABSAGE,
    ANNOUNCE,
    FRAGE,
    GUT,
    SCHWACH,
    SIEBEN,
    Fake,
    _settle,
    _setup,
    _turn,
)
from agent.tests.test_wissen_vor_notiz import _after as _after_handles

from .billing_helpers import make_account
from .test_bridge import _env, client  # noqa: F401

ACC = "acc-luecke"
TAG = 86400.0
GAP_LINE = deltaroute.NO_AGENT_GAP_LINE
NO_AGENT_LINE = deltaroute.NO_AGENT_LINE


# ----- Speicher ---------------------------------------------------------------------------------------------------

def test_speichert_nur_die_frage_und_zaehlt_gleiche_hoch(_env):  # noqa: F811
    assert wissen.luecke_merken(ACC, "Wie heißt mein Zahnarzt?", now=1000.0)
    assert wissen.luecke_merken(ACC, "  wie heißt   mein Zahnarzt ", now=2000.0)   # gleiche Inhaltswörter
    assert wissen.luecke_merken(ACC, "Wann ist der Termin beim TÜV?", now=3000.0)
    rows = wissen.luecken(ACC, now=3000.0)
    assert [r["frage"] for r in rows] == ["Wann ist der Termin beim TÜV?", "wie heißt mein Zahnarzt"]
    assert rows[1]["anzahl"] == 2 and rows[1]["erste"] == 1000.0 and rows[1]["zuletzt"] == 2000.0
    assert set(rows[0]) == {"id", "frage", "anzahl", "erste", "zuletzt"}   # keine Antwort, kein Verlauf
    assert wissen.luecken("anderes-konto", now=3000.0) == []


@pytest.mark.parametrize("frage,grund", [
    ("Wie lautet das Passwort: hunter2xyz für den Server?", "secret"),
    ("Was ist ghp_ABCDEFGHIJKLMNOPQRSTUV?", "secret"),
    ("Zahnarzt " * 40, "zu_lang"),
    ("", "leer"),
    ("und die der", "leer"),   # keine Inhaltswörter
])
def test_secret_zu_lang_leer_nicht_gespeichert_nur_gezaehlt(_env, frage, grund):  # noqa: F811
    vorher = dict(wissen.LUECKE_ZAHL)
    assert wissen.luecke_merken(ACC, frage) is False
    assert wissen.luecken(ACC) == []
    assert wissen.LUECKE_ZAHL[grund] == vorher[grund] + 1


def test_nach_30_tagen_weg_beim_schreiben_und_lesen(_env):  # noqa: F811
    assert wissen.luecke_merken(ACC, "Alte Frage zu Hamburg", now=0.0)
    assert wissen.luecke_merken(ACC, "Mittlere Frage zu Bremen", now=10 * TAG)
    assert [r["frage"] for r in wissen.luecken(ACC, now=30 * TAG)] == ["Mittlere Frage zu Bremen",
                                                                        "Alte Frage zu Hamburg"]
    # Lesen räumt auf
    assert [r["frage"] for r in wissen.luecken(ACC, now=31 * TAG)] == ["Mittlere Frage zu Bremen"]
    # Schreiben räumt auf (auch fremde Konten: Aufbewahrung gilt für alle)
    assert wissen.luecke_merken("acc-b", "Frage von B zu Kiel", now=11 * TAG)
    assert wissen.luecke_merken(ACC, "Neue Frage zu Köln", now=42 * TAG)
    assert [r["frage"] for r in wissen.luecken(ACC, now=42 * TAG)] == ["Neue Frage zu Köln"]
    assert wissen.luecken("acc-b", now=42 * TAG) == []


def test_loeschen_und_konto_loeschung(_env):  # noqa: F811
    for f in ("Frage eins Hamburg", "Frage zwei Bremen", "Frage drei Kiel"):
        assert wissen.luecke_merken(ACC, f)
    assert wissen.luecke_merken("acc-b", "Frage von B")
    ids = [r["id"] for r in wissen.luecken(ACC)]
    other = wissen.luecken("acc-b")[0]["id"]
    assert wissen.luecken_loeschen(ACC, ids=[ids[0], other]) == 1    # fremde id zählt nicht
    assert len(wissen.luecken(ACC)) == 2 and len(wissen.luecken("acc-b")) == 1
    with pytest.raises(wissen.WissenError):
        wissen.luecken_loeschen(ACC)
    wissen.delete_account(ACC)
    assert wissen.luecken(ACC) == [] and len(wissen.luecken("acc-b")) == 1


def test_log_ohne_frage(_env, caplog):  # noqa: F811
    import logging

    caplog.set_level(logging.INFO, logger="voicehook.wissen")
    assert wissen.luecke_merken(ACC, "Wie heißt mein Zahnarzt Doktor Brömmel?")
    wissen.luecken(ACC)
    assert "Brömmel" not in caplog.text and "Zahnarzt" not in caplog.text
    assert "luecke gespeichert" in caplog.text


# ----- WissenRead.luecke: fail-closed ---------------------------------------------------------------------------

def _reader(*, guest=False, account=ACC, gap=None):
    return wissen.WissenRead(account=lambda: account, guest=lambda: guest, gap_fn=gap)


def test_reader_luecke_nie_bei_gast_ohne_konto_ohne_schalter_oder_fehler():
    seen: list = []

    def gap(a, q):
        seen.append((a, q))
        return True

    def boom(a, q):
        raise RuntimeError

    def guest_boom():
        raise RuntimeError

    assert _reader(gap=gap).luecke("Frage") is True and seen == [(ACC, "Frage")]
    assert _reader(gap=gap, guest=True).luecke("Frage") is False
    assert _reader(gap=gap, account=None).luecke("Frage") is False
    assert _reader(gap=None).luecke("Frage") is False
    assert _reader(gap=boom).luecke("Frage") is False
    r = _reader(gap=gap)
    r.guest = guest_boom   # Fehler zählt als Gast
    assert r.luecke("Frage") is False
    assert len(seen) == 1


def test_worker_verdrahtet_luecke_merken():
    from pathlib import Path

    src = (Path(wissen.__file__).parent / "worker.py").read_text()
    assert "gap_fn=_wissen.luecke_merken" in src


# ----- Satz -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line", [deltaroute.NO_AGENT_GAP_LINE, deltaroute.NO_AGENT_GAP_LINE_EN])
def test_satz_passiert_die_ausgabefilter(line):
    from agent.core import is_wait_line
    from agent.outfilter import invented_kinds
    from agent.selfcheck import results_only

    assert results_only(line) == line and not is_wait_line(line)
    assert invented_kinds(line) == set()
    assert deltaroute.no_agent_line(False, True) == deltaroute.NO_AGENT_GAP_LINE
    assert deltaroute.no_agent_line(True) == deltaroute.NO_AGENT_LINE_EN


# ----- Absage-Netz ohne Agent (relay._no_agent) -------------------------------------------------------------------

class Gap:
    def __init__(self, ok: bool = True, boom: bool = False) -> None:
        self.ok, self.boom = ok, boom
        self.calls: list[tuple[str, str]] = []
        self.threads: list[int] = []

    def __call__(self, account: str, frage: str) -> bool:
        self.calls.append((account, frage))
        self.threads.append(threading.get_ident())
        if self.boom:
            raise RuntimeError("db weg")
        return self.ok


async def _mit_luecke(hits, gap: Gap, **kw):  # noqa: ANN001, ANN003, ANN202
    fake = Fake(hits)
    agent, room, session = await _setup(fake, **kw)
    agent.operator_wissen_reader.gap_fn = gap
    return agent, room, session, fake


@pytest.mark.asyncio
@pytest.mark.parametrize("hits", [[SCHWACH], []], ids=["schwach", "keine"])
async def test_ohne_treffer_frage_gespeichert_satz_nennt_es(hits):  # noqa: ANN001
    gap = Gap()
    agent, _room, session, _f = await _mit_luecke(hits, gap)
    n0 = len(session.handles)
    assert await _turn(agent, FRAGE, ABSAGE) == ANNOUNCE
    await _settle(session, n0)
    assert _after_handles(session, n0) == [GAP_LINE]
    assert gap.calls == [("acc-1", FRAGE)]
    assert threading.get_ident() not in gap.threads   # im Thread, nie auf der Schleife


@pytest.mark.asyncio
@pytest.mark.parametrize("gap", [Gap(ok=False), Gap(boom=True)], ids=["insert_false", "insert_wirft"])
async def test_insert_scheitert_bisheriger_satz(gap):  # noqa: ANN001
    agent, _room, session, _f = await _mit_luecke([], gap)
    n0 = len(session.handles)
    assert await _turn(agent, FRAGE, ABSAGE) == ANNOUNCE
    await _settle(session, n0)
    assert _after_handles(session, n0) == [NO_AGENT_LINE]
    assert len(gap.calls) == 1


@pytest.mark.asyncio
async def test_sieben_nachfragen_eine_luecke_ein_satz_nie_still():
    gap = Gap()
    agent, _room, session, fake = await _mit_luecke([SCHWACH], gap)
    n0 = len(session.handles)
    for u, m in SIEBEN:
        await _turn(agent, u, m)
        await asyncio.sleep(0.05)
    await _settle(session, n0)
    spoken = _after_handles(session, n0)
    assert spoken == [GAP_LINE] + [m for _u, m in SIEBEN[1:]], spoken
    assert gap.calls == [("acc-1", SIEBEN[0][0])]   # nur die erste Frage der Kette
    assert len(fake.calls) == 7


@pytest.mark.asyncio
async def test_passender_treffer_keine_luecke():
    gap = Gap()
    agent, _room, session, _f = await _mit_luecke([GUT], gap)
    n0 = len(session.handles)
    assert await _turn(agent, FRAGE, ABSAGE) == ANNOUNCE
    await _settle(session, n0)
    assert gap.calls == [] and len(session.replies) == 1


@pytest.mark.asyncio
async def test_gast_keine_luecke():
    gap = Gap()
    agent, _room, _s, _f = await _mit_luecke([], gap, guest=True)
    assert await _turn(agent, FRAGE, ABSAGE) == NO_AGENT_LINE
    await asyncio.sleep(0.05)
    assert gap.calls == []


@pytest.mark.asyncio
async def test_gast_kommt_waehrend_der_suche_keine_luecke():
    gap = Gap()
    fake = Fake([], block_s=0.1)
    agent, _room, session = await _setup(fake)
    agent.operator_wissen_reader.gap_fn = gap
    n0 = len(session.handles)
    assert await _turn(agent, FRAGE, ABSAGE) == ANNOUNCE
    agent.operator_wissen_reader.guest = lambda: True
    await _settle(session, n0)
    assert gap.calls == []
    assert _after_handles(session, n0) == [NO_AGENT_LINE]


# ----- HTTP -------------------------------------------------------------------------------------------------------

@pytest.fixture
def konten():
    style_routes._HITS.clear()
    a, wallet = make_account("inhaber-luecke@example.com")
    _view, tok = agent_keys.create(a, "digest")
    b, wallet_b = make_account("fremd-luecke@example.com")
    _v2, foreign = agent_keys.create(b, "fremd")
    wissen.luecke_merken(a, "Wie heißt mein Zahnarzt?")
    wissen.luecke_merken(b, "Frage von B zu Kiel")
    return a, tok, foreign, {"X-Wallet-Token": wallet}, {"X-Wallet-Token": wallet_b}


def test_route_inhaber_und_eigener_schluessel_lesen(client, konten):  # noqa: F811
    _a, tok, _f, h_owner, _hb = konten
    for h in (h_owner, {"Authorization": f"Bearer {tok}"}):
        r = client.get("/api/wissen/luecken", headers=h)
        assert r.status_code == 200, r.text
        assert [x["frage"] for x in r.json()["luecken"]] == ["Wie heißt mein Zahnarzt?"]
        assert r.json()["tage"] == 30 and r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("headers", [
    {},                                                    # ohne Konto
    {"X-Wallet-Token": "gast-ohne-bestaetigtes-konto"},     # Gast (Browser ohne angemeldetes Konto)
    {"Authorization": "Bearer vhak_unbekannt0000"},        # ungültiger Schlüssel
    {"Authorization": "Bearer irgendwas"},                 # kein Agenten-Schlüssel
], ids=["ohne_konto", "gast", "falscher_schluessel", "kein_schluessel"])
def test_route_403_ohne_inhaberrecht(client, konten, headers):  # noqa: F811
    assert client.get("/api/wissen/luecken", headers=headers).status_code == 403
    assert client.delete("/api/wissen/luecken?all=1", headers=headers).status_code == 403


def test_route_fremdes_konto_sieht_und_loescht_nie_fremde_luecken(client, konten):  # noqa: F811
    a, _tok, foreign, _ho, h_b = konten
    hf = {"Authorization": f"Bearer {foreign}"}
    for h in (hf, h_b):
        r = client.get("/api/wissen/luecken", headers=h)
        assert r.status_code == 200 and [x["frage"] for x in r.json()["luecken"]] == ["Frage von B zu Kiel"]
    aid = wissen.luecken(a)[0]["id"]
    r = client.delete(f"/api/wissen/luecken?id={aid}", headers=hf)
    assert r.status_code == 200 and r.json()["deleted"] == 0
    assert len(wissen.luecken(a)) == 1


def test_route_loeschen_id_und_all(client, konten):  # noqa: F811
    a, tok, _f, h_owner, _hb = konten
    wissen.luecke_merken(a, "Zweite Frage zu Bremen")
    hk = {"Authorization": f"Bearer {tok}"}
    ids = [x["id"] for x in wissen.luecken(a)]
    assert client.delete("/api/wissen/luecken", headers=hk).status_code == 400
    assert client.delete("/api/wissen/luecken?id=abc", headers=hk).status_code == 422
    r = client.delete(f"/api/wissen/luecken?id={ids[0]}", headers=hk)
    assert r.json()["deleted"] == 1 and len(wissen.luecken(a)) == 1
    r = client.delete("/api/wissen/luecken?all=1", headers=h_owner)
    assert r.json()["deleted"] == 1 and wissen.luecken(a) == []
