"""Delta sucht selbst im Wissen des Inhabers (wissen.py, wissen_routes.py, Produktentscheidung 09.12.2026).

Auflagen Bodo: Quelle aus dem Schlüssel, Löschen je Eintrag / je Quelle seit T / alles, Secret-Filter mit
Grund, echtes Löschen, nur Inhaber und seine Agenten. Logs nur Anzahlen und ms."""

from __future__ import annotations

import asyncio
import logging

import pytest

from agent import agent_keys, style_routes, wissen
from agent import kanban_store as ks

from .billing_helpers import make_account
from .test_bridge import _env, client  # noqa: F401

ACC = "acc-wissen"
KID = "k1"


def _items():
    return [
        {"kennung": "R12", "typ": "regel", "thema": "Deploy", "text": "Deploy nur ohne laufenden Call, Kette bei Ilka."},
        {"kennung": "F3", "typ": "fakt", "thema": "Box", "text": "Die Box läuft auf Hetzner, Logs 6 Tage."},
        {"kennung": "E7", "typ": "erkenntnis", "thema": "Kunden", "text": "Frau Wendt hat am Termin abgesagt."},
    ]


def _reader(guest=False, account=ACC):
    return wissen.WissenRead(account=lambda: account, guest=lambda: guest)


# ----- Speicher und Suche ----------------------------------------------------------------------

def test_import_and_ranking_title_first():
    res = wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="werkbank")
    assert res == {"neu": 3, "aktualisiert": 0, "abgelehnt": []}
    hits = wissen.suchen(ACC, "Wann darf ich deployen?")
    assert [h["kennung"] for h in hits][:1] == ["R12"]
    # Thema wiegt mehr als Text: "box" steht als Thema in F3
    assert wissen.suchen(ACC, "box")[0]["kennung"] == "F3"
    assert wissen.suchen(ACC, "Raumschiff") == []


def test_query_with_fts_syntax_is_harmless():
    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    for q in ('deploy" OR "x', "NEAR(a b)", "*", "deploy AND -box", "^box:"):
        assert isinstance(wissen.suchen(ACC, q), list)


def test_other_account_never_sees_entries():
    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    assert wissen.suchen("acc-fremd", "Deploy") == []
    assert wissen.anzahl("acc-fremd") == 0 and wissen.anzahl(ACC) == 3


def test_update_same_kennung_replaces_text_in_index():
    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    res = wissen.importieren(ACC, [{"kennung": "F3", "thema": "Box", "text": "Die Box läuft jetzt in Falkenstein."}],
                             quelle_key=KID, quelle_label="w")
    assert res["aktualisiert"] == 1
    assert wissen.suchen(ACC, "Hetzner") == []
    assert wissen.suchen(ACC, "Falkenstein")[0]["kennung"] == "F3"


def test_secret_rejected_with_reason_and_not_stored():
    bad = [{"kennung": "X1", "text": "Schlüssel vhak_abcdefghijklmnop zum Testen"},
           {"kennung": "X2", "text": "token=geheim123"},
           {"kennung": "X3", "text": "ghp_ABCDEFGHIJKLMNOPQRSTUV"}]
    res = wissen.importieren(ACC, [*bad, _items()[0]], quelle_key=KID, quelle_label="w")
    assert res["neu"] == 1
    assert sorted(a["kennung"] for a in res["abgelehnt"]) == ["X1", "X2", "X3"]
    assert all(a["grund"] for a in res["abgelehnt"])
    assert wissen.anzahl(ACC) == 1


def test_field_limits():
    res = wissen.importieren(ACC, [{"kennung": "L", "text": "x " * (wissen.TEXT_MAX)},
                                   {"kennung": "", "text": "ohne Kennung"}], quelle_key=KID, quelle_label="w")
    assert res["neu"] == 0 and len(res["abgelehnt"]) == 2
    with pytest.raises(wissen.WissenError) as e:
        wissen.importieren(ACC, [{"kennung": str(i), "text": "t"} for i in range(wissen.IMPORT_MAX + 1)],
                           quelle_key=KID, quelle_label="w")
    assert e.value.code == 422
    with pytest.raises(wissen.WissenError):
        wissen.importieren(ACC, "kein Array", quelle_key=KID, quelle_label="w")


def _raw_contains(needle: str) -> bool:
    """Rohbytes von wissen.sqlite UND wissen.sqlite-wal (ohne vorher selbst zu checkpointen)."""
    p = wissen.db_path()
    wal = p.with_name(p.name + "-wal")
    data = p.read_bytes() + (wal.read_bytes() if wal.exists() else b"")
    return needle.encode() in data


def test_delete_is_real_per_source_since_and_entry():
    wissen.importieren(ACC, _items()[:2], quelle_key=KID, quelle_label="w", now=100.0)
    wissen.importieren(ACC, _items()[2:], quelle_key=KID, quelle_label="w", now=200.0)
    wissen.importieren(ACC, [{"kennung": "Z9", "text": "Zweite Quelle Notiz"}], quelle_key="k2", quelle_label="x")
    assert _raw_contains("Wendt")                                          # Positivkontrolle
    assert wissen.loeschen(ACC, quelle_key=KID, seit=150.0) == 1          # nur E7
    assert wissen.suchen(ACC, "Wendt") == []
    assert wissen.loeschen(ACC, kennung="R12") == 1
    assert wissen.loeschen(ACC, alles=True) == 2
    assert wissen.anzahl(ACC) == 0
    assert not _raw_contains("Wendt") and not _raw_contains("Falkenstein")
    with pytest.raises(wissen.WissenError):
        wissen.loeschen(ACC)


def test_delete_account_takes_knowledge():
    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    ks.delete_account(ACC)
    assert wissen.anzahl(ACC) == 0 and wissen.suchen(ACC, "Deploy") == []


def test_own_file_kanban_untouched():
    """Wissen liegt in wissen.sqlite (nicht in den kanban.sqlite-Kopien, Karte XXXXXXXX): kanban.sqlite bekommt
    keine Tabelle und keine Spalte dazu."""
    con = ks.connect()
    before = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
    uv = con.execute("PRAGMA user_version").fetchone()[0]
    con.close()
    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    con = ks.connect()
    try:
        assert {r[0] for r in con.execute("SELECT name FROM sqlite_master")} == before
        assert con.execute("PRAGMA user_version").fetchone()[0] == uv
    finally:
        con.close()
    assert wissen.db_path().name == "wissen.sqlite" and wissen.db_path().parent == ks.db_path().parent
    assert oct(wissen.db_path().stat().st_mode & 0o777) == "0o600"
    assert b"Wendt" not in ks.db_path().read_bytes()


def test_foreign_source_cannot_overwrite():
    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="a")
    res = wissen.importieren(ACC, [{"kennung": "R12", "text": "überschrieben"}], quelle_key="k-b", quelle_label="b")
    assert res["aktualisiert"] == 0 and res["abgelehnt"][0]["grund"] == "kennung gehört einer anderen Quelle"
    assert wissen.loeschen(ACC, quelle_key="k-b") == 0 and wissen.anzahl(ACC) == 3


# ----- Delta: Werkzeug, Zeile, Gast, Logs ------------------------------------------------------

def test_search_tool_answers_and_logs_counts_only(caplog):
    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    caplog.set_level(logging.INFO, logger="voicehook.wissen")
    out = _reader().search("Frau Wendt Termin")
    assert "[E7] (passt gut)" in out and "Wendt" in out
    line = [r.getMessage() for r in caplog.records if "search" in r.getMessage()][-1]
    assert "treffer=" in line and "gut=" in line and "ms=" in line and "Wendt" not in caplog.text


def test_nothing_found_says_so_honestly():
    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    out = _reader().search("Raumschiff Enterprise")
    assert out == wissen.NOTHING[0]


def test_guest_gets_refusal_and_no_content():
    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    out = _reader(guest=True).search("Deploy")
    assert out == wissen.GUEST_LINE[0]

    def boom():
        raise RuntimeError

    assert wissen.WissenRead(account=lambda: ACC, guest=boom).search("Deploy") == wissen.GUEST_LINE[0]


def test_block_only_with_entries_and_contains_rule(monkeypatch):
    r = _reader()
    assert r.sync() == 0 and r.block() == ""
    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    assert r.sync() == 3
    b = r.block()
    assert "3 Einträge" in b and "macht das System" in b and "erfinden" in b and "Deploy" not in b
    monkeypatch.setenv(wissen.FLAG, "0")
    assert r.sync() == 0 and r.block() == ""


def test_tool_calls_operator_and_never_answers_itself():
    from types import SimpleNamespace

    holder: dict = {}
    tool = wissen.make_tool(holder)
    seen = []
    holder["agent"] = SimpleNamespace(operator_wissen_search=lambda q: seen.append(q) or "ok")
    assert asyncio.run(tool("Deploy")) == "ok" and seen == ["Deploy"]
    holder["agent"] = SimpleNamespace()
    assert asyncio.run(tool("Deploy")) == ""


# ----- HTTP ------------------------------------------------------------------------------------

@pytest.fixture
def keyed():
    style_routes._HITS.clear()
    a, wallet = make_account("inhaber@example.com")
    _view, tok = agent_keys.create(a, "werkbank")
    b, _w2 = make_account("fremd@example.com")
    _v2, foreign = agent_keys.create(b, "fremd")
    return a, tok, foreign, {"X-Wallet-Token": wallet}


def test_route_import_source_from_key_not_body(client, keyed):  # noqa: F811
    a, tok, _foreign, _h = keyed
    body = {"items": [{**_items()[0], "quelle_key": "gefaelscht", "quelle_label": "gefaelscht"}]}
    r = client.post("/api/wissen/import", json=body, headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200, r.text
    kid = r.json()["quelle_key"]
    assert kid == agent_keys.key_id(tok, a) and kid != "gefaelscht"
    st = wissen.stats(a)
    assert st["anzahl"] == 1 and st["quellen"][0]["quelle_key"] == kid and st["quellen"][0]["label"] == "werkbank"


def test_route_without_or_with_wrong_key(client, keyed):  # noqa: F811
    _a, _tok, _f, _h = keyed
    r = client.post("/api/wissen/import", json={"items": _items()})
    assert r.status_code == 401
    r = client.post("/api/wissen/import", json={"items": _items()}, headers={"Authorization": "Bearer vhak_unbekannt0000"})
    assert r.status_code == 403
    r = client.post("/api/wissen/import", json={"items": _items()}, headers={"Authorization": "Bearer irgendwas"})
    assert r.status_code == 403


def test_foreign_key_writes_only_own_account(client, keyed):  # noqa: F811
    a, _tok, foreign, _h = keyed
    r = client.post("/api/wissen/import", json={"items": _items()}, headers={"Authorization": f"Bearer {foreign}"})
    assert r.status_code == 200
    assert wissen.anzahl(a) == 0


def test_route_422_and_secret_reason(client, keyed):  # noqa: F811
    _a, tok, _f, _h = keyed
    h = {"Authorization": f"Bearer {tok}"}
    assert client.post("/api/wissen/import", json={"items": "x"}, headers=h).status_code == 422
    assert client.post("/api/wissen/import", content=b"{kaputt", headers=h).status_code == 422
    r = client.post("/api/wissen/import", json={"items": [{"kennung": "S", "text": "password: hunter2xyz"}]}, headers=h)
    assert r.status_code == 200 and r.json()["abgelehnt"][0]["grund"]


def test_route_delete_agent_only_own_source_owner_all(client, keyed):  # noqa: F811
    a, tok, _f, h_owner = keyed
    hk = {"Authorization": f"Bearer {tok}"}
    client.post("/api/wissen/import", json={"items": _items()}, headers=hk)
    wissen.importieren(a, [{"kennung": "O1", "text": "Andere Quelle"}], quelle_key="anders", quelle_label="x")
    assert client.delete("/api/wissen?all=1", headers=hk).status_code == 403
    r = client.delete("/api/wissen?quelle_key=anders", headers=hk)   # Agent: quelle_key zählt nicht
    assert r.json()["deleted"] == 3 and wissen.anzahl(a) == 1
    r = client.delete("/api/wissen?all=1", headers=h_owner)
    assert r.status_code == 200 and r.json()["deleted"] == 1 and wissen.anzahl(a) == 0


@pytest.mark.parametrize("text,bad", [
    ("ghp_ABCDEFGHIJKLMNOPQRSTUV", True),
    ("Authorization: Bearer abcdefghijklmnopqrstuvwx", True),
    ("sha 3f9a1c0b2d4e6f8a0b1c2d3e4f5a6b7c8d9e0f1a", True),
    ("Rechner-Schlüssel vhdv_abcdefgh12345678", True),
    ("Bearer $TOKEN aus dem orb", False),                              # Platzhalter, kein Wert
    ("Datei apps/agent/tests/test_kanban_routes_and_more.py", False),  # Pfad (Messung 09.12.: 285 Treffer)
    ("key=$VOICEHOOK_KEY setzen", False),
])
def test_secret_filter_measured_cases(text, bad):
    assert bool(wissen.secret_grund(text)) is bad


@pytest.mark.parametrize("text", [   # Review 67ff82da, Fantasiewerte
    "api_key=Ab12Cd34Ef", "LEMLIST_API_KEY: Zz99Yy88Xx", "access_token=Qw12Er34Ty", "client_secret=Mn56Bv78Cx",
    "Passwort: Sommer2026!", "das Kennwort ist Fantasie123", "the password is Fantasie123",
    "postgresql://postgres:Fantasie1@db.example:5432/x", "https://admin:Fantasie1@host.example/",
    "-----BEGIN OPENSSH PRIVATE KEY-----", "-----BEGIN RSA PRIVATE KEY-----",
    "key=Ab12Cd34Ef", "X-KEY: Ab12Cd34Ef", "sk-ant-api03-Ab12Cd34Ef56",
])
def test_secret_filter_review_gaps(text):
    assert wissen.secret_grund(text)


def test_quality_rarest_word_decides():
    """Güte: "gut" nur, wenn das seltenste Wort der Frage im Treffer steht (Messung im PR)."""
    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    hits = wissen.suchen(ACC, "Wann war der Termin mit Frau Wendt?")
    assert hits[0]["kennung"] == "E7" and hits[0]["guete"] == "gut"
    weak = wissen.suchen(ACC, "Wann ist der Deploy-Termin mit Herrn Lissabon?")   # Lissabon steht nirgends
    assert weak and all(h["guete"] == "schwach" for h in weak)
    out = _reader().search("Wann ist der Deploy-Termin mit Herrn Lissabon?")
    assert out.startswith("Kein Treffer passt gut: ehrlich sagen") and "(schwach)" in out


# ----- Bindung im Worker-Pfad (make_tools + bind_tools + relay-Instruktionen) ------------------

def _names(tools):
    from agent import delta_tools

    return [delta_tools.tool_name(t) for t in tools]


def _instructions(reader) -> str:
    from unittest.mock import AsyncMock, MagicMock

    from agent import decisions as dm
    from agent.relay import DEFAULT_PERSONA, RelayAgent, build_relay_handlers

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
        h.set_kanban_context(wissen.context_source(None, reader))
        await h.on_agent_presence(True, "Claude")
        return agent.update_instructions.await_args.args[0]

    return asyncio.run(go())


@pytest.mark.parametrize("fall", ["mit_knoten", "ohne_knoten", "schalter_aus"])
def test_worker_binding_tool_and_line(monkeypatch, fall):
    from agent import delta_tools

    monkeypatch.delenv(wissen.FLAG, raising=False)
    if fall != "ohne_knoten":
        wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    if fall == "schalter_aus":
        monkeypatch.setenv(wissen.FLAG, "0")
    holder: dict = {}
    reader = _reader()
    tools = wissen.bind_tools(delta_tools.make_tools(holder, kanban=False), wissen.make_tool(holder), reader)
    instr = _instructions(reader)
    on = fall == "mit_knoten"
    assert ("wissen_search" in _names(tools)) is on
    assert ("Wissen: 3 Einträge" in instr) is on
    assert "ui" in _names(tools)                                           # übrige Werkzeuge bleiben
    tools2 = wissen.bind_tools(tools, next((t for t in tools if delta_tools.tool_name(t) == "wissen_search"), None),
                               reader)
    assert ("wissen_search" in _names(tools2)) is on                       # zweiter Bind: kein Duplikat
    assert _names(tools2).count("wissen_search") <= 1


def test_device_key_source_is_hash_not_token_part(client, keyed, monkeypatch):  # noqa: F811
    a, _tok, _f, h_owner = keyed
    dev = "vhdv_Fantasie0123456789abcdef"
    real = agent_keys.lookup
    monkeypatch.setattr(agent_keys, "lookup", lambda t, **kw: (a, "MacBook") if t == dev else real(t, **kw))
    r = client.post("/api/wissen/import", json={"items": _items()[:1]}, headers={"Authorization": f"Bearer {dev}"})
    assert r.status_code == 200, r.text
    kid = r.json()["quelle_key"]
    assert kid.startswith("dev:") and len(kid) == 16
    listed = client.get("/api/wissen", headers=h_owner).text
    for part in (dev, dev[5:], dev[:12], dev[5:12]):
        assert part not in r.text and part not in listed and part not in kid
    assert not _raw_contains(dev[5:12])



# ----- Review 8eb3a068: Ansage vom Code, Suche blockiert die Ereignisschleife nicht -------------------

@pytest.mark.parametrize("line", wissen.ANNOUNCE)
def test_announce_line_passes_output_filters(line):
    from agent.core import is_wait_line
    from agent.selfcheck import results_only

    assert results_only(line) == line and not is_wait_line(line)
    assert "nach" in line or "first" in line                 # mit Grund: "damit ich nichts Falsches sage"
    for bad in ("Let me look that up in your knowledge.", "Ich suche das kurz in deinem Wissen."):
        assert results_only(bad) != bad or is_wait_line(bad)   # Positivkontrolle: Modell-Varianten fallen weg


def test_tool_announces_before_search_and_survives_announce_error():
    from types import SimpleNamespace

    holder: dict = {}
    tool = wissen.make_tool(holder)
    seen: list = []
    holder["agent"] = SimpleNamespace(operator_wissen_announce=lambda: seen.append("ansage"),
                                      operator_wissen_search=lambda q: seen.append(q) or "ok")
    assert asyncio.run(tool("Deploy")) == "ok" and seen == ["ansage", "Deploy"]

    def boom():
        raise RuntimeError

    holder["agent"] = SimpleNamespace(operator_wissen_announce=boom, operator_wissen_search=lambda q: "ok")
    assert asyncio.run(tool("Deploy")) == "ok"


def test_search_during_import_does_not_block_event_loop():
    """Import hält die Schreibsperre (~1-2 s); Suche über das Werkzeug läuft parallel, die Ereignisschleife
    stockt höchstens 50 ms (alter Kopf: Suche synchron + last_touched wartet auf die Sperre)."""
    import threading
    import time
    from types import SimpleNamespace

    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    big = [{"kennung": f"B{i}", "thema": "Deploy Masse", "text": f"Deploy Eintrag Nummer {i} mit Text"}
           for i in range(wissen.IMPORT_MAX)]
    started = threading.Event()
    real_tx = wissen._tx

    import contextlib as _cl

    @_cl.contextmanager
    def slow_tx():
        with real_tx() as (c, fts):
            started.set()
            yield c, fts
            time.sleep(0.6)   # Sperre sicher länger halten als die Suche braucht

    holder: dict = {}
    tool = wissen.make_tool(holder)
    holder["agent"] = SimpleNamespace(operator_wissen_search=_reader().search)

    async def go():
        gaps: list[float] = []
        stop = asyncio.Event()

        async def ticker():
            last = time.monotonic()
            while not stop.is_set():
                await asyncio.sleep(0.005)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        tk = asyncio.create_task(ticker())
        await asyncio.sleep(0.02)
        t0 = time.monotonic()
        out = await tool("Wann deploy?")
        took = time.monotonic() - t0
        stop.set()
        await tk
        return out, max(gaps), took

    orig = wissen._tx
    wissen._tx = slow_tx
    try:
        th = threading.Thread(target=wissen.importieren, args=(ACC, big),
                              kwargs={"quelle_key": KID, "quelle_label": "w"})
        th.start()
        assert started.wait(5)
        out, gap, took = asyncio.run(go())
        th.join()
    finally:
        wissen._tx = orig
    assert "R12" in out
    assert gap < 0.05, f"Ereignisschleife stockte {gap * 1000:.0f} ms"
    assert took < 0.4, f"Suche wartete {took * 1000:.0f} ms auf die Sperre"   # Import hält sie >= 600 ms


# ----- Skalierung (fix/wissen-fts-plan): FTS zuerst, 10 000 Knoten, Secret-Filter linear -----------------

def _fill(n: int, account: str = ACC) -> list[str]:
    """n synthetische Knoten direkt in wissen.sqlite (schnell; Secret-Filter spielt hier keine Rolle)."""
    import random

    rnd = random.Random(1)
    words = ["".join(rnd.choices("abcdefghijklmnopqrstuvwxyz", k=rnd.randint(4, 10))) for _ in range(20000)]
    with wissen._tx() as (c, fts):
        for i in range(n):
            th, tx = " ".join(rnd.choices(words, k=3)), " ".join(rnd.choices(words, k=40))
            cur = c.execute("INSERT INTO wissen_knoten(account, kennung, typ, thema, text, herkunft, quelle_key,"
                            " quelle_label, created, last_touched) VALUES (?,?,?,?,?,?,?,?,0,0)",
                            (account, f"S{i}", "", th, tx, "", KID, "w"))
            if fts:
                c.execute("INSERT INTO wissen_fts(rowid, thema, text) VALUES (?,?,?)", (cur.lastrowid, th, tx))
    return words


def test_query_plan_scans_fts_first():
    """Hauptbeleg (lastfest): CROSS JOIN legt die Reihenfolge in jeder SQLite-Version fest. Box 3.45.1 wählte mit
    JOIN für die Zählung den Konto-Index und startete FTS je Zeile neu: 10 000 Knoten, Suche p95 2266 ms."""
    _fill(2000)
    with __import__("contextlib").closing(wissen._connect()) as c:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert "wissen_knoten_quelle" in names                                # echtes Schema mit Konto-Index
        c.execute("ANALYZE")                                                  # Statistik wie nach längerem Betrieb
        for sql, args in ((wissen.SQL_SEARCH, ('"deploy"*', ACC, 3)), (wissen.SQL_DF, ('"deploy"*', ACC))):
            assert "CROSS JOIN" in sql
            plan = [r[3] for r in c.execute("EXPLAIN QUERY PLAN " + sql, args)]
            assert "VIRTUAL TABLE" in plan[0] and "PRIMARY KEY" in plan[1], plan
            assert not any("wissen_knoten_quelle" in p for p in plan), plan


def test_search_10k_nodes_coarse_guard():
    """Grober Schutz, lastfest: p95 < 1000 ms bei 10 000 Knoten (alter Plan unter 3.45.1: p95 2266 ms; neuer
    Plan gemessen p95 34 ms unter 3.45.1, CI p95 79 ms). Der Plan-Test oben ist der eigentliche Beleg."""
    import statistics
    import time

    words = _fill(10000)
    _fill(2000, account="acc-andere")
    qs = [f"{words[i]} {words[i + 1]}" for i in range(0, 40, 2)] + ["Wann ist der Termin mit " + words[17]]
    ms = []
    for q in qs:
        t = time.monotonic()
        hits = wissen.suchen(ACC, q)
        ms.append((time.monotonic() - t) * 1000)
        assert all(h["kennung"].startswith("S") for h in hits)
    ms.sort()
    p95 = ms[int(len(ms) * 0.95) - 1]
    assert p95 < 1000, f"p50={statistics.median(ms):.1f} p95={p95:.1f} ms"


def test_secret_filter_linear_on_long_words():
    """Lange Wörter ohne Schlüssel: früher probierte "[A-Za-z0-9_-]*(?:token|…)" jede Startposition neu
    (quadratisch; Import 10 000 Einträge: 5,7 s von 7,4 s im Filter)."""
    import time

    text = " ".join(["a" * 2000] * 5)
    t = time.monotonic()
    assert wissen.secret_grund(text) is None
    assert (time.monotonic() - t) < 0.05
    assert wissen.secret_grund("x" * 500 + "_api_key=Ab12Cd34Ef")                # Positivkontrolle
# ----- Hotfix Prod 09.12. 17:40Z: Schema des Werkzeugs wird auf dem echten livekit-Pfad gebaut -------------------
# Der Bindungstest prüfte nur, dass wissen_search in der Liste steht, nicht, ob livekit daraus ein Schema bauen kann.
# Prod: NameError 'Annotated' in function_arguments_to_pydantic_model -> jede LLM-Runde scheiterte, Delta stumm.

def _schema_ok(tool) -> None:
    from livekit.agents.llm import utils

    schema = utils.build_legacy_openai_schema(tool, internally_tagged=True)
    assert schema["name"]
    model = utils.function_arguments_to_pydantic_model(tool)
    assert model.model_json_schema() is not None


def test_wissen_tool_schema_real_livekit_path():
    from agent import delta_tools

    wissen.importieren(ACC, _items(), quelle_key=KID, quelle_label="w")
    holder: dict = {}
    tools = wissen.bind_tools(delta_tools.make_tools(holder, kanban=False), wissen.make_tool(holder), _reader())
    tool = next(t for t in tools if delta_tools.tool_name(t) == "wissen_search")
    _schema_ok(tool)


@pytest.mark.parametrize("kanban", [False, True])
def test_all_make_tools_build_schema(kanban):
    from agent import delta_tools

    holder: dict = {}
    tools = [*delta_tools.make_tools(holder, kanban=kanban), wissen.make_tool(holder)]
    assert len(tools) > 5
    for t in tools:
        _schema_ok(t)


# ----- Review (#1143): Länge vor dem Secret-Filter, Filter außerhalb der Schreibsperre ----------------------

@pytest.mark.parametrize("feld", ["herkunft", "thema", "typ", "kennung"])
def test_overlong_field_rejected_with_reason_not_cut(feld):
    it = {"kennung": "L1", "text": "Kurzer Text", feld: "x" * 5000}
    res = wissen.importieren(ACC, [it], quelle_key=KID, quelle_label="w")
    assert res["neu"] == 0 and res["abgelehnt"][0]["grund"].startswith("zu lang: " + feld)
    assert wissen.anzahl(ACC) == 0                                          # nicht still gekürzt gespeichert


def test_huge_word_in_herkunft_fast_and_without_write_lock():
    """20 000-Zeichen-Wort in herkunft: Ablehnung wegen Länge (Filter sieht das Feld nie), und während des Filters
    ist die Schreibsperre frei (Bodo: mit dem alten Ablauf 69,6 s im Filter bei gehaltener Sperre)."""
    import sqlite3
    import time

    wissen.importieren(ACC, _items()[:1], quelle_key=KID, quelle_label="w")   # Datei existiert
    held: list[bool] = []
    real = wissen.secret_grund

    def spy(*a):
        con = sqlite3.connect(str(wissen.db_path()), timeout=0)
        try:
            con.execute("BEGIN IMMEDIATE")
            con.execute("ROLLBACK")
            held.append(False)
        except sqlite3.OperationalError:
            held.append(True)
        finally:
            con.close()
        return real(*a)

    wissen.secret_grund = spy
    try:
        big = {"kennung": "H1", "text": "Text", "herkunft": "a" * 20000}
        t = time.monotonic()
        res = wissen.importieren(ACC, [big, _items()[1]], quelle_key=KID, quelle_label="w")
        took = time.monotonic() - t
    finally:
        wissen.secret_grund = real
    assert res["abgelehnt"][0]["grund"] == f"zu lang: herkunft > {wissen.HERKUNFT_MAX}"
    assert res["neu"] == 1
    assert took < 2.0, f"{took * 1000:.0f} ms"   # grob, lastfest; Hauptbeleg: Grund und freie Sperre
    assert held and not any(held)                                           # Filter lief ohne Schreibsperre


def test_secret_in_typ_rejected():
    res = wissen.importieren(ACC, [{"kennung": "T1", "typ": "ghp_ABCDEFGHIJKLMNOP", "text": "Kurzer Text"}],
                             quelle_key=KID, quelle_label="w")
    assert res["neu"] == 0 and res["abgelehnt"][0]["grund"] == "sieht nach Schlüssel oder Token aus"


def test_block_nennt_personen_und_kein_nicht_kennen_ohne_suche():
    # Produktentscheidung 09.12.: „Er kennt Moritz nicht“ - die Anweisung nannte keine Personen, Delta suchte nicht.
    for en, wort, verbot in ((False, "Personen", "nicht kennst"), (True, "people", "don't know")):
        r = wissen.WissenRead(account=lambda: ACC, guest=lambda: False, en=lambda en=en: en, count_fn=lambda a: 5)
        assert r.sync() == 5
        line = r.block()
        assert wort in line and verbot in line and "wissen_search" in line


def test_block_frueheres_an_wissen_mit_heutigem_datum():
    # Produktentscheidung 09.12.: „was hab ich gestern gebaut?“ ging an ask_agent („Ich notiere das für deinen Agenten.“)
    for en, wort in ((False, "Früherem"), (True, "the past")):
        heute = wissen._heute(en=en)
        assert len(heute.split(", ")[1]) == 10
        r = wissen.WissenRead(account=lambda: ACC, guest=lambda: False, en=lambda en=en: en, count_fn=lambda a: 5)
        r.sync()
        line = r.block()
        assert wort in line and heute in line


def test_heute_en_englisch_und_zeitzone_fest_berlin():
    # Nit Ilka #1149: en-Zeile mit deutschem Datum; Zeitzone fest Europe/Berlin, nie Systemzeit (UTC).
    from datetime import UTC, datetime
    spaet = datetime(2026, 12, 9, 23, 30, tzinfo=UTC)   # in Berlin schon Donnerstag 10.12.
    assert wissen.ZEITZONE == "Europe/Berlin"
    assert wissen._heute(now=spaet) == "Donnerstag, 10.12.2026"
    assert wissen._heute(en=True, now=spaet) == "Thursday, 2026-12-10"
    r = wissen.WissenRead(account=lambda: ACC, guest=lambda: False, en=lambda: True, count_fn=lambda a: 5)
    r.sync()
    line = r.block()
    assert "Montag" not in line and "Dienstag" not in line and "Mittwoch" not in line and "Donnerstag" not in line
    assert "Freitag" not in line and "Samstag" not in line and "Sonntag" not in line


def test_block_frueheres_ohne_treffer_an_agent_nie_absagen():
    # Nit Ilka #1149/#1154: kein passender Treffer -> mit Agent weitergeben (nie absagen), ohne Agent der
    # ehrliche Satz; beide Anweisungen an ihre Bedingung geknüpft, nie zwei Anweisungen für denselben Fall.
    for en, mit, nie, ohne in (
            (False, "ist ein Agent verbunden, an ihn weitergeben", "nie absagen",
             "ist kein Agent verbunden, ehrlich „Dazu steht nichts in deinem Wissen“"),
            (True, "if an agent is connected, pass the question to it", "never refuse",
             "if no agent is connected, say honestly that it is not in their knowledge")):
        r = wissen.WissenRead(account=lambda: ACC, guest=lambda: False, en=lambda en=en: en, count_fn=lambda a: 5)
        r.sync()
        line = r.block()
        assert mit in line and nie in line and ohne in line
        assert line.index(mit) < line.index(ohne)
        assert "findet sie nichts, an den" not in line and "only if it finds nothing, pass" not in line
        assert "nicht an einen Agenten" not in line and "not to an agent" not in line
