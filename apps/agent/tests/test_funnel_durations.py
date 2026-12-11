"""Funnel-Schrittdauern (23.10., Inhaber Variante A): GET /api/admin/funnel liefert "durations"
je Übergang (n, median_s, p75_s, drop_rate, by_source), Landing-Zeit als Abstand beim Anlegen,
Stufe login/signup/topup am Raum ohne jeden Kontobezug in funnel.sqlite, Backfill idempotent.
Auf origin/main fehlen durations, landing_s, mark_login und funnel_backfill: rot (Positivkontrolle)."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent import admin_funnel, funnel_backfill, funnel_store
from agent.server import app

KEY = "funnel-dur-key"
AUTH = {"Authorization": f"Bearer {KEY}"}
DAY = date(2026, 10, 8)
UA = "Mozilla/5.0 (X11; Linux x86_64) FunnelTestBrowser/1.0"


def _ts(day: date, hour: int = 12, minute: int = 0, sec: int = 0) -> float:
    return datetime(day.year, day.month, day.day, hour, minute, sec, tzinfo=UTC).timestamp()


def _iso_t(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).isoformat()


def _line(uri: str, ts: float) -> str:
    prefix = datetime.fromtimestamp(ts, UTC).strftime("%Y/%m/%d %H:%M:%S.000")
    d = {"level": "info", "ts": ts, "msg": "handled request", "status": 200,
         "request": {"method": "GET", "uri": uri, "headers": {"User-Agent": [UA]}}}
    return f"{prefix}\tINFO\thttp.log.access.log0\thandled request\t{json.dumps(d)}\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    log = tmp_path / "access.log"
    log.write_text("")
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(state))
    monkeypatch.setenv("VOICEHOOK_CADDY_LOG", str(log))
    monkeypatch.setenv("VOICEHOOK_LIVE_KEY", KEY)
    monkeypatch.delenv("VH_FREE_EXEMPT_KEYS", raising=False)
    monkeypatch.delenv("VH_FREE_EXEMPT_ACCOUNTS", raising=False)
    funnel_store.reset_for_tests()
    return {"state": state, "log": log}


def _dbs(state: Path, free_rows=(), wallet_rows=(), topups=(), accounts=(), ledger=()):
    f = sqlite3.connect(state / "freetier.sqlite")
    f.execute("CREATE TABLE IF NOT EXISTS free_rooms (room TEXT PRIMARY KEY, mode TEXT NOT NULL, keys TEXT NOT NULL,"
              " created_at REAL NOT NULL, exempt INTEGER NOT NULL DEFAULT 0, account TEXT)")
    f.executemany("INSERT INTO free_rooms VALUES (?, ?, ?, ?, ?, ?)", free_rows)
    f.commit()
    f.close()
    b = sqlite3.connect(state / "billing.sqlite")
    b.executescript(
        "CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, email TEXT NOT NULL, balance_ueur INTEGER,"
        " debt_ueur INTEGER, created_at TEXT, updated_at TEXT, email_verified_at TEXT);"
        "CREATE TABLE IF NOT EXISTS oauth_identities (provider TEXT, subject TEXT, email TEXT, created_at TEXT,"
        " last_login_at TEXT, PRIMARY KEY (provider, subject));"
        "CREATE TABLE IF NOT EXISTS room_wallets (room TEXT PRIMARY KEY, account_id TEXT NOT NULL, mode TEXT NOT NULL,"
        " created_at TEXT NOT NULL, expires_at REAL, closed_at TEXT);"
        "CREATE TABLE IF NOT EXISTS stripe_sessions (session_id TEXT PRIMARY KEY, account_id TEXT NOT NULL,"
        " amount_cents INTEGER NOT NULL, processed_at TEXT NOT NULL, claimed_at TEXT, payment_intent TEXT);"
        "CREATE TABLE IF NOT EXISTS call_ledger (id INTEGER PRIMARY KEY, room TEXT, job TEXT, account_id TEXT,"
        " started_at TEXT, duration_s REAL);"
    )
    b.executemany("INSERT INTO room_wallets (room, account_id, mode, created_at) VALUES (?, ?, 'normal', ?)", wallet_rows)
    b.executemany("INSERT INTO stripe_sessions (session_id, account_id, amount_cents, processed_at) VALUES (?, ?, ?, ?)",
                  topups)
    b.executemany("INSERT INTO accounts (id, email, created_at, email_verified_at) VALUES (?, ?, ?, ?)", accounts)
    b.executemany("INSERT INTO call_ledger (room, job, account_id, started_at, duration_s) VALUES (?, ?, ?, ?, ?)",
                  ledger)
    b.commit()
    b.close()


def _scenario(env) -> float:
    """Drei Reddit-Räume, ein GitHub-Raum, ein create-call-Raum, ein interner Raum."""
    t0 = _ts(DAY, 10)
    rooms = [("room-rd01", "reddit", t0, 30), ("room-rd02", "reddit", t0 + 600, 90),
             ("room-rd03", "reddit", t0 + 1200, 150), ("room-gh01", "github", t0 + 1800, 60),
             ("room-cc01", "create-call", t0 + 2400, None), ("room-int1", "reddit", t0 + 3000, 10)]
    for room, src, t, land in rooms:
        funnel_store.label(room, src, "", device="desktop", landing_s=land, now=t)
    # rd01: Einladung nach 60 s, Agent nach 120 s, 5 min Call; Login nach 400 s, Konto neu, Aufladung nach 1000 s
    funnel_store.mark("room-rd01", "invite", now=t0 + 60)
    funnel_store.mark("room-rd01", "agent", now=t0 + 120)
    funnel_store.mark_login("room-rd01", "acc_new", account_created=t0 + 390, now=t0 + 400)
    # rd02: Einrichtung nach 30 s, Agent nach 330 s, Call 40 s (keine Minute)
    funnel_store.mark("room-rd02", "setup", tab="claude", now=t0 + 630)
    funnel_store.mark("room-rd02", "agent", now=t0 + 930)
    # rd03: nur Call gestartet; gh01: Einladung nach 100 s, Agent nach 200 s, Call 2 min
    funnel_store.mark("room-gh01", "invite", now=t0 + 1900)
    funnel_store.mark("room-gh01", "agent", now=t0 + 2000)
    funnel_store.mark("room-cc01", "agent", now=t0 + 2450)
    funnel_store.mark("room-int1", "invite", now=t0 + 3010)
    funnel_store.mark("room-rd01", "topup", now=t0 + 1000)      # beim Bezahlen zugeordnet
    _dbs(env["state"],
         free_rows=[(r, "normal", f"k{i}", t, 1 if r == "room-int1" else 0, None)
                    for i, (r, _s, t, _l) in enumerate(rooms) if r != "room-cc01"],
         wallet_rows=[("room-cc01", "acc_old", _iso_t(t0 + 2400))],
         accounts=[("acc_new", "n@x.org", _iso_t(t0 + 390), _iso_t(t0 + 390)),
                   ("acc_old", "o@x.org", _iso_t(t0 - 30 * 86400), _iso_t(t0 - 30 * 86400))],
         topups=[("cs_1", "acc_new", 1000, _iso_t(t0 + 1000)), ("cs_x", "acc_unbekannt", 500, _iso_t(t0 + 50))],
         ledger=[("room-rd01", "j1", None, _iso_t(t0 + 5), 300.0), ("room-rd02", "j2", None, _iso_t(t0 + 905), 40.0),
                 ("room-gh01", "j3", None, _iso_t(t0 + 1990), 120.0), ("room-cc01", "j4", "acc_old", _iso_t(t0 + 2440), 30.0)])
    env["log"].write_text("".join(_line("/?utm_source=reddit", t0 - 100) for _ in range(6))
                          + _line("/?utm_source=github", t0) + _line("/?utm_source=github", t0) + _line("/", t0))
    return t0


def test_durations_per_transition_and_source(env):
    _scenario(env)
    out = admin_funnel.durations(DAY, _ts(DAY + timedelta(days=1), 6), 7,
                                 landing_by_source={"reddit": 6, "github": 2, "direct": 1},
                                 landing_days={DAY.isoformat()})
    tr = out["transitions"]
    assert list(tr) == ["landing->call_started", "call_started->setup_invite", "setup_invite->agent_joined",
                        "agent_joined->call_1min_agent", "call_1min_agent->login", "login->topup"]
    assert out["rooms"] == 5                                  # interner Raum zählt nicht
    lc = tr["landing->call_started"]
    assert lc["base"] == 9 and lc["n"] == 4 and lc["n_timed"] == 4 and lc["median_s"] == 75.0  # 30,60,90,150
    assert lc["drop_rate"] == round(1 - 4 / 9, 3)
    assert lc["by_source"]["reddit"] == {"base": 6, "n": 3, "n_timed": 3, "median_s": 90.0, "p75_s": 120.0,
                                         "drop_rate": 0.5}
    assert "create-call" not in lc["by_source"]               # Produkt-Quelle hat keine Landing
    assert lc["by_source"]["direct"] == {"base": 1, "n": 0, "n_timed": 0, "median_s": None, "p75_s": None,
                                         "drop_rate": 1.0}
    cs = tr["call_started->setup_invite"]
    assert cs["base"] == 5 and cs["n"] == 3 and cs["median_s"] == 60.0 and cs["p75_s"] == 80.0  # 30, 60, 100
    assert cs["drop_rate"] == 0.4
    sa = tr["setup_invite->agent_joined"]
    assert sa["n"] == 3 and sa["median_s"] == 100.0 and sa["p75_s"] == 200.0  # 60, 100, 300
    am = tr["agent_joined->call_1min_agent"]
    assert am["base"] == 4 and am["n"] == 2 and am["median_s"] == 60.0 and am["drop_rate"] == 0.5
    ml = tr["call_1min_agent->login"]
    assert ml["base"] == 2 and ml["n"] == 1 and ml["n_timed"] == 1 and ml["median_s"] == 220.0   # 400 - 180
    lt = tr["login->topup"]
    assert lt["base"] == 2 and lt["n"] == 1 and lt["median_s"] == 600.0                # create-call: login, kein topup
    assert lt["by_source"]["reddit"]["drop_rate"] == 0.0
    assert out["signups"] == 1
    blob = json.dumps(out)
    for needle in ("room-", "acc_", "cs_"):
        assert needle not in blob


def test_endpoint_returns_durations_not_cached(env, monkeypatch):
    _scenario(env)
    now = _ts(DAY + timedelta(days=1), 6)
    monkeypatch.setattr(admin_funnel.time, "time", lambda: now)
    c = TestClient(app)
    r = c.get(f"/api/admin/funnel?day={DAY.isoformat()}", headers=AUTH)
    assert r.status_code == 200, r.text
    d = r.json()["durations"]
    # Landing-Tage: der Tag selbst plus die Vortage, deren Logs noch da sind (wie stages_7d)
    assert d["days"] == 7 and d["from"] == (DAY - timedelta(days=6)).isoformat() and d["landing_days"] == 6
    lc = d["transitions"]["landing->call_started"]
    assert lc["by_source"]["reddit"]["base"] == 6 and lc["n"] == 4
    assert c.get(f"/api/admin/funnel?day={DAY.isoformat()}&dur_days=36", headers=AUTH).status_code == 400
    assert c.get(f"/api/admin/funnel?day={DAY.isoformat()}&dur_days=1", headers=AUTH).json()["durations"]["days"] == 1
    cached = json.loads((env["state"] / "funnel" / f"{DAY.isoformat()}.json").read_text())
    assert "durations" not in cached                          # immer frisch, nie in der Tagesdatei


def test_exempt_account_room_excluded(env, monkeypatch):
    """Ausnahme-Konto: beim Lesen über das Konto am Raum (free_rooms) raus; meldet es sich nur
    während des Calls an (kein Konto in den Tabellen), steht am Raum nur "internal"."""
    t = _ts(DAY, 9)
    funnel_store.label("room-own1", "github", "", landing_s=5, now=t)
    funnel_store.label("room-own2", "github", "", landing_s=5, now=t)
    _dbs(env["state"], free_rows=[("room-own1", "normal", "k1", t, 0, "acc_owner"),
                                  ("room-own2", "normal", "k2", t, 0, None)],
         accounts=[("acc_owner", "o@x.org", _iso_t(t - 86400), _iso_t(t - 86400))])
    b = sqlite3.connect(env["state"] / "billing.sqlite")
    b.execute("INSERT INTO oauth_identities VALUES ('github', '42', 'o@x.org', '', '')")
    b.commit()
    b.close()
    assert admin_funnel.durations(DAY, t + 86400, 7)["rooms"] == 2          # Positivkontrolle
    monkeypatch.setenv("VH_FREE_EXEMPT_ACCOUNTS", "github:42")
    assert admin_funnel.durations(DAY, t + 86400, 7)["rooms"] == 1          # own1 über free_rooms raus
    funnel_store.mark_login("room-own2", "acc_owner", now=t + 10)
    assert funnel_store.timeline(0, 2e10)["room-own2"]["stages"] == {"internal": t + 10}
    assert admin_funnel.durations(DAY, t + 86400, 7)["rooms"] == 0


def test_label_landing_offset_and_no_account_in_file(env):
    t = _ts(DAY, 9)
    funnel_store.label("room-ab01", "reddit", "", landing_s=42, account="acc_plain_id", now=t)
    funnel_store.label("room-ab02", "reddit", "", landing_s=90000, now=t)    # > 24 h: keine Landing-Zeit
    funnel_store.label("room-ab03", "reddit", "", landing_s=-1, now=t)
    funnel_store.mark_login("room-ab02", "acc_other_id", account_created=t + 1, now=t + 2)
    tl = funnel_store.timeline(0, 2e10)
    assert tl["room-ab01"]["landing_at"] == t - 42 and tl["room-ab01"]["stages"] == {"login": t}
    assert tl["room-ab02"]["landing_at"] is None and tl["room-ab03"]["landing_at"] is None
    assert "acct" not in tl["room-ab01"]
    conn = sqlite3.connect(env["state"] / "funnel.sqlite")
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    cols = {r[1] for r in conn.execute("PRAGMA table_info(room_source)")}
    dump = "\n".join(conn.iterdump())
    conn.close()
    assert tables == {"room_source", "room_stage", "unassigned", "pre_stage", "mcp_stage"}               # kein Salz, keine Schlüssel
    assert cols == {"room", "source", "campaign", "created_at", "device", "landing_at"}
    assert "acc_" not in dump                                                  # kein Konto im Klartext
    import hashlib  # noqa: PLC0415
    for acc in ("acc_plain_id", "acc_other_id"):                               # und nicht gehasht
        assert hashlib.sha256(acc.encode()).hexdigest()[:16] not in dump


def test_signup_only_when_account_newer_than_room(env):
    t = _ts(DAY, 9)
    funnel_store.label("room-su01", "x", "", now=t)
    funnel_store.label("room-su02", "x", "", now=t)
    funnel_store.mark_login("room-su01", "acc_a", account_created=t + 5, now=t + 6)
    funnel_store.mark_login("room-su02", "acc_b", account_created=t - 5, now=t + 6)
    funnel_store.mark_login("room-su02", "acc_c", account_created=t + 9, now=t + 9)   # zweite Anmeldung: nichts
    tl = funnel_store.timeline(0, 2e10)
    assert tl["room-su01"]["stages"] == {"login": t + 6, "signup": t + 5}
    assert tl["room-su02"]["stages"] == {"login": t + 6}
    assert funnel_store.mark_login("room-none", "acc_a") is False           # nicht etikettiert


def test_login_event_needs_logged_in_account(env, monkeypatch):
    t = _ts(DAY, 9)
    funnel_store.label("room-ev01", "github", "", now=t)
    _dbs(env["state"], accounts=[("acc_ev", "e@x.org", _iso_t(t + 30), _iso_t(t + 30))])
    c = TestClient(app)
    assert c.post("/api/funnel/event", json={"room": "room-ev01", "stage": "login"}).status_code == 204
    assert funnel_store.timeline(0, 2e10)["room-ev01"]["stages"] == {}     # ohne Konto: nichts
    from agent import billing_routes
    monkeypatch.setattr(billing_routes, "logged_in_account", lambda request: "acc_ev")
    assert c.post("/api/funnel/event", json={"room": "room-ev01", "stage": "login"}).status_code == 204
    st = funnel_store.timeline(0, 2e10)["room-ev01"]["stages"]
    assert set(st) == {"login", "signup"} and st["signup"] == t + 30


def test_host_call_passes_landing_offset_and_account(env, monkeypatch):
    from agent import server
    seen = {}
    monkeypatch.setattr(server.funnel_store, "label", lambda room, src, cmp, **kw: seen.update(kw))
    monkeypatch.setattr(server.billing_routes, "payer_for_call", lambda *a, **k: (None, ["k"]))
    monkeypatch.setattr(server.billing_routes, "register_new_room", lambda *a, **k: None)
    monkeypatch.setattr(server.billing_routes, "request_account", lambda request: "acc_host")
    monkeypatch.setattr(server, "_issue", lambda room, identity, ttl, **k: server.TokenResponse(
        token="t", url="wss://x", room=room, identity=identity))
    monkeypatch.setenv("INVITE_SECRET", "s" * 32)
    r = TestClient(app).post("/api/host-call", json={"identity": "host-1", "src": "reddit", "lt": 37})
    assert r.status_code == 200, r.text
    assert seen["landing_s"] == 37 and seen["account"] == "acc_host"


def test_page_sends_landing_offset_and_login_stage():
    root = Path(__file__).resolve().parents[3]
    for page in ("voice.html", "en.html"):
        html = (root / "web" / page).read_text()
        assert html.count("lt: vhLandingS() }") == 3, page        # host-call, invite-room, live-room
        assert "stage: 'login'" in html and "vhFunnelLogin();" in html
        # Login nach dem Call (Weiterleitung, gleicher Tab): letzter Raum nur im sessionStorage
        assert "|| vhFunnelRoomGet();" in html and "sessionStorage.setItem(VH_FUNNEL_ROOM_KEY" in html
        assert "localStorage.setItem(VH_FUNNEL_ROOM_KEY" not in html and "room: vhFunnelRoomGet() }" in html
    auf = (root / "web" / "aufladen.html").read_text()
    assert "headers:checkoutHeaders()" in auf and "room:funnelRoom()" in auf


def test_backfill_idempotent_and_dry_run_writes_nothing(env):
    t = _ts(DAY, 9)
    for r in ("room-bf01", "room-bf02", "room-bf03"):
        funnel_store.label(r, "github", "", now=t)
    _dbs(env["state"], free_rows=[("room-bf01", "normal", "k", t, 0, "acc_f")],
         wallet_rows=[("room-bf02", "acc_w", _iso_t(t + 120))],
         accounts=[("acc_f", "f@x.org", _iso_t(t - 99), None), ("acc_w", "w@x.org", _iso_t(t + 60), None)],
         ledger=[("room-bf03", "j", "acc_l", _iso_t(t + 7), 10.0)])
    dump = lambda: sorted(sqlite3.connect(env["state"] / "funnel.sqlite").execute(  # noqa: E731
        "SELECT room, stage, created_at FROM room_stage").fetchall())
    assert funnel_backfill.run(apply=False) == {"rooms": 3, "new": 3}
    assert dump() == []
    assert funnel_backfill.run(apply=True) == {"rooms": 3, "new": 3}
    first = dump()
    assert first == [("room-bf01", "login", t), ("room-bf02", "login", t + 120), ("room-bf02", "signup", t + 60),
                     ("room-bf03", "login", t + 7)]
    assert funnel_backfill.run(apply=True) == {"rooms": 3, "new": 0}
    assert dump() == first


def test_old_db_without_new_columns_migrates(env):
    p = env["state"] / "funnel.sqlite"
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE room_source (room TEXT PRIMARY KEY, source TEXT NOT NULL, campaign TEXT NOT NULL"
                    " DEFAULT '', created_at REAL NOT NULL, device TEXT NOT NULL DEFAULT 'unknown');"
                    "CREATE TABLE room_stage (room TEXT NOT NULL, stage TEXT NOT NULL, created_at REAL NOT NULL,"
                    " PRIMARY KEY (room, stage));")
    c.execute("INSERT INTO room_source VALUES ('room-old1', 'reddit', '', 100.0, 'desktop')")
    c.commit()
    c.close()
    assert funnel_store.timeline(0, 2e10)["room-old1"]["landing_at"] is None   # lesend vor Migration
    funnel_store.label("room-new1", "reddit", "", landing_s=3, now=200.0)
    tl = funnel_store.timeline(0, 2e10)
    assert tl["room-old1"]["landing_at"] is None and tl["room-new1"]["landing_at"] == 197.0


def test_landing_to_call_only_rooms_of_days_with_landing_numbers(env, monkeypatch):
    """dur_days 14/35: Landing-Zahlen gibt es nur für die Tage mit Logs bzw. Tage mit
    Tagesdatei. Räume älterer Tage zählen in Landing -> Call weder in n noch in den Dauern, in den
    übrigen Übergängen aber schon."""
    now = _ts(DAY + timedelta(days=1), 6)
    monkeypatch.setattr(admin_funnel.time, "time", lambda: now)
    old_day = DAY - timedelta(days=10)
    rooms = [("room-new1", DAY, 20), ("room-new2", DAY, 40), ("room-old1", old_day, 500), ("room-old2", old_day, 700)]
    for r, d, land in rooms:
        funnel_store.label(r, "reddit", "", landing_s=land, now=_ts(d, 10))
        funnel_store.mark(r, "invite", now=_ts(d, 10, 1))
    _dbs(env["state"], free_rows=[(r, "normal", f"k{i}", _ts(d, 10), 0, None) for i, (r, d, _l) in enumerate(rooms)])
    env["log"].write_text("".join(_line("/?utm_source=reddit", _ts(DAY, 9)) for _ in range(5)))
    c = TestClient(app)
    for days in (14, 35):
        d = c.get(f"/api/admin/funnel?day={DAY.isoformat()}&dur_days={days}", headers=AUTH).json()["durations"]
        assert d["days"] == days and d["rooms"] == 4 and d["landing_days"] == 6
        lc = d["transitions"]["landing->call_started"]
        assert lc["base"] == 5 and lc["n"] == 2 and lc["n_timed"] == 2 and lc["median_s"] == 30.0, lc
        assert lc["drop_rate"] == 0.6 and lc["by_source"]["reddit"]["n"] == 2
        assert d["transitions"]["call_started->setup_invite"]["base"] == 4         # alte Räume zählen hier
    # Tagesdatei für den alten Tag -> dessen Räume zählen wieder mit (Basis aus der Datei)
    cache = env["state"] / "funnel" / f"{old_day.isoformat()}.json"
    cache.write_text(json.dumps({"day": old_day.isoformat(), "landing": [{"utm_source": "reddit", "views": 3}]}))
    d = c.get(f"/api/admin/funnel?day={DAY.isoformat()}&dur_days=14", headers=AUTH).json()["durations"]
    lc = d["transitions"]["landing->call_started"]
    assert d["landing_days"] == 7 and lc["base"] == 8 and lc["n"] == 4 and lc["n_timed"] == 4


def test_day_table_login_signup_from_room_stage(env, monkeypatch):
    """Tagestabelle (stages, stages_7d): Anmeldung, die nur als Stufe am Raum steht (Konto in
    keiner Tabelle), zählt als login (und signup); mit Konto in free_rooms wie bisher je Konto."""
    t = _ts(DAY, 9)
    for r in ("room-dt01", "room-dt02", "room-dt03"):
        funnel_store.label(r, "reddit", "", now=t)
    funnel_store.mark_login("room-dt01", "acc_x", account_created=t + 5, now=t + 6)     # login + signup
    funnel_store.mark_login("room-dt02", "acc_y", account_created=t - 86400, now=t + 6)  # nur login
    _dbs(env["state"], free_rows=[("room-dt01", "normal", "k1", t, 0, None), ("room-dt02", "normal", "k2", t, 0, None),
                                  ("room-dt03", "normal", "k3", t, 0, "acc_z")],
         accounts=[("acc_z", "z@x.org", _iso_t(t - 9 * 86400), _iso_t(t - 9 * 86400))])
    now = _ts(DAY + timedelta(days=1), 6)
    monkeypatch.setattr(admin_funnel.time, "time", lambda: now)
    data = TestClient(app).get(f"/api/admin/funnel?day={DAY.isoformat()}", headers=AUTH).json()
    row = data["stages"]["reddit"]
    assert row["login"] == 3 and row["signup"] == 1
    assert data["stages_7d"]["stages"]["reddit"]["login"] == 3


def test_backfill_exempt_account_internal_counts_as_done(env, monkeypatch):
    # Prod 27.10.: alle 92 Räume gehörten Ausnahme-Konten -> Stufe internal; der zweite Lauf
    # meldete trotzdem 92 als neu
    from agent import freetier

    monkeypatch.setattr(freetier, "account_exempt", lambda acc: acc == "acc_x")
    t = _ts(DAY, 9)
    funnel_store.label("room-bfx1", "github", "", now=t)
    _dbs(env["state"], free_rows=[("room-bfx1", "normal", "k", t, 0, "acc_x")],
         accounts=[("acc_x", "x@x.org", _iso_t(t - 99), None)])
    assert funnel_backfill.run(apply=True) == {"rooms": 1, "new": 1}
    stages = sqlite3.connect(env["state"] / "funnel.sqlite").execute(
        "SELECT stage FROM room_stage WHERE room = 'room-bfx1'").fetchall()
    assert stages == [("internal",)]
    assert funnel_backfill.run(apply=False) == {"rooms": 1, "new": 0}
