"""GET /api/admin/funnel: anonyme UTM-Tageszahlen aus Caddy-Log + SQLite (09.10.2026).
Auf origin/main gibt es den Endpoint nicht: diese Datei schlägt dort fehl (Positivkontrolle)."""

from __future__ import annotations

import gzip
import json
import os
import re
import sqlite3
import stat
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent import admin_funnel
from agent.server import app

KEY = "funnel-test-key"
AUTH = {"Authorization": f"Bearer {KEY}"}
DAY = date(2026, 10, 8)
IP = "203.0.113.77"
UA = "Mozilla/5.0 (X11; Linux x86_64) FunnelTestBrowser/1.0"
ROOM = "secret-room-slug"
INVITE = "INVITESECRET"
ACCOUNT = "acc_secret_123"


def _ts(day: date, hour: int = 12) -> float:
    return datetime(day.year, day.month, day.day, hour, tzinfo=UTC).timestamp()


def _line(uri: str, *, ua: str | None = UA, status: int = 200, method: str = "GET",
          ts: float | None = None, internal: bool = False, referer: str | None = None) -> str:
    ts = _ts(DAY) if ts is None else ts
    prefix_time = datetime.fromtimestamp(ts, UTC).strftime("%Y/%m/%d %H:%M:%S.000")
    headers = {"Accept": ["*/*"]}
    if ua is not None:
        headers["User-Agent"] = [ua]
    if referer is not None:
        headers["Referer"] = [referer]
    d = {
        "level": "info", "ts": ts, "logger": "http.log.access.log0", "msg": "handled request",
        "request": {"remote_ip": IP, "remote_port": "4242", "proto": "HTTP/2.0", "method": method,
                    "host": "voicehook.ai", "uri": uri, "headers": headers},
        "status": status, "size": 1234,
    }
    if internal:  # Caddy: Cookie vh_int=1 -> Antwort-Header (Cookies selbst loggt Caddy nicht)
        d["resp_headers"] = {"X-Vh-Internal": ["1"], "Content-Type": ["text/html"]}
    return (f"{prefix_time}\t\x1b[34mINFO\x1b[0m\thttp.log.access.log0\thandled request\t"
            + json.dumps(d) + "\n")


@pytest.fixture
def env(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    logdir = tmp_path / "caddy"
    logdir.mkdir()
    log = logdir / "access.log"
    log.write_text("")
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(state))
    monkeypatch.setenv("VOICEHOOK_CADDY_LOG", str(log))
    monkeypatch.setenv("VOICEHOOK_LIVE_KEY", KEY)
    monkeypatch.delenv("VH_FREE_EXEMPT_KEYS", raising=False)
    monkeypatch.delenv("VH_FREE_EXEMPT_ACCOUNTS", raising=False)
    return {"state": state, "log": log, "logdir": logdir}


def _dbs(state, free_rows=(), wallet_rows=(), topups=()):
    f = sqlite3.connect(state / "freetier.sqlite")
    f.execute("CREATE TABLE free_rooms (room TEXT PRIMARY KEY, mode TEXT NOT NULL, keys TEXT NOT NULL,"
              " created_at REAL NOT NULL, exempt INTEGER NOT NULL DEFAULT 0, account TEXT)")
    f.executemany("INSERT INTO free_rooms VALUES (?, ?, ?, ?, ?, ?)", free_rows)
    f.commit()
    f.close()
    b = sqlite3.connect(state / "billing.sqlite")
    b.executescript(
        "CREATE TABLE accounts (id TEXT PRIMARY KEY, email TEXT NOT NULL, balance_ueur INTEGER,"
        " debt_ueur INTEGER, created_at TEXT, updated_at TEXT, email_verified_at TEXT);"
        "CREATE TABLE oauth_identities (provider TEXT, subject TEXT, email TEXT, created_at TEXT,"
        " last_login_at TEXT, PRIMARY KEY (provider, subject));"
        "CREATE TABLE room_wallets (room TEXT PRIMARY KEY, account_id TEXT NOT NULL, mode TEXT NOT NULL,"
        " created_at TEXT NOT NULL, expires_at REAL, closed_at TEXT);"
        "CREATE TABLE stripe_sessions (session_id TEXT PRIMARY KEY, account_id TEXT NOT NULL,"
        " amount_cents INTEGER NOT NULL, processed_at TEXT NOT NULL, claimed_at TEXT, payment_intent TEXT);"
    )
    b.executemany("INSERT INTO room_wallets (room, account_id, mode, created_at) VALUES (?, ?, ?, ?)",
                  wallet_rows)
    b.executemany("INSERT INTO stripe_sessions (session_id, account_id, amount_cents, processed_at)"
                  " VALUES (?, ?, ?, ?)", topups)
    b.commit()
    b.close()


def _iso(day: date, hour: int = 12) -> str:
    return datetime.fromtimestamp(_ts(day, hour), UTC).isoformat()


def _fixture_day(env):
    lines = [
        _line("/?utm_source=LinkedIn&utm_campaign=d1-comment"),
        _line("/?utm_source=linkedin&utm_campaign=d1-comment&fbclid=x"),
        _line("/?utm_source=linkedin&utm_campaign=d1-comment", ua="LinkedInBot/1.0 (compatible)"),
        _line("/?utm_source=linkedin&utm_campaign=d1-comment", ua="Slackbot-LinkExpanding 1.0"),
        _line("/?utm_source=bad source!&utm_campaign=" + "x" * 41),
        _line("/"),
        _line("/", ua=None),
        _line("/", ua="curl/8.7.1"),
        _line("/?rest_route=/wp/v2/users"),
        _line(f"/r/{ROOM}?invite={INVITE}"),
        _line("/?utm_source=newsletter", method="HEAD"),
        _line("/?utm_source=newsletter", status=304),
        _line("/?utm_source=yesterday", ts=_ts(DAY - timedelta(days=1), 23)),
        _line("/?utm_source=tomorrow", ts=_ts(DAY + timedelta(days=1), 0)),
        "garbage line without json\n",
    ]
    env["log"].write_text("".join(lines), encoding="utf-8")
    # Rotierte, gezippte Datei mit einem weiteren Aufruf des Tages.
    with gzip.open(env["logdir"] / "access-2026-10-08T23-00-00.000.log.gz", "wt") as f:
        f.write(_line("/?utm_source=x.com&utm_campaign=launch"))
    _dbs(
        env["state"],
        free_rows=[
            (ROOM, "normal", "k1,k2", _ts(DAY, 9), 0, None),
            ("free-and-wallet", "normal", "k3", _ts(DAY, 10), 0, ACCOUNT),
            ("admin-live", "live", "", _ts(DAY, 11), 1, None),
            ("other-day", "normal", "k4", _ts(DAY - timedelta(days=1), 11), 0, None),
        ],
        wallet_rows=[
            ("free-and-wallet", ACCOUNT, "normal", _iso(DAY, 10)),
            ("wallet-only", ACCOUNT, "live", _iso(DAY, 13)),
            ("wallet-old", ACCOUNT, "normal", _iso(DAY - timedelta(days=1), 13)),
        ],
        topups=[
            ("cs_live_1", ACCOUNT, 1000, _iso(DAY, 8)),
            ("cs_live_2", ACCOUNT, 2550, _iso(DAY, 20)),
            ("cs_live_3", ACCOUNT, 500, _iso(DAY + timedelta(days=1), 1)),
        ],
    )


def _now_after(day: date) -> float:
    return _ts(day + timedelta(days=1), 6)


def test_counts_landing_calls_topups(env):
    _fixture_day(env)
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["day"] == "2026-10-08" and out["tz"] == "UTC"
    assert out["landing"] == [
        {"utm_source": "linkedin", "utm_campaign": "d1-comment", "views": 2},
        {"utm_source": "direct", "utm_campaign": "", "views": 1},
        {"utm_source": "other", "utm_campaign": "other", "views": 1},
        {"utm_source": "x", "utm_campaign": "launch", "views": 1},  # x.com -> x (Quellen-Tags)
    ]
    assert out["landing_total"] == 5
    assert out["bot_views_excluded"] == 4  # LinkedInBot, Slackbot, leerer UA, curl
    assert out["probe_views_excluded"] == 1
    assert out["calls_started"] == {"free": 2, "wallet": 1, "total": 3}
    assert out["calls_complete"] is True
    assert out["calls_excluded_internal"] == 1
    assert out["topups"] == {"count": 2, "sum_eur": 35.5}
    assert out["attribution"].startswith("none:")


def test_no_personal_data_in_output_or_file(env):
    _fixture_day(env)
    out = admin_funnel.funnel_for(DAY, _now_after(DAY))
    blob = json.dumps(out) + (env["state"] / "funnel" / "2026-10-08.json").read_text()
    for needle in (IP, UA, "FunnelTestBrowser", "LinkedInBot", "curl", ROOM, INVITE, ACCOUNT,
                   "free-and-wallet", "wallet-only", "admin-live", "k1", "cs_live", "rest_route"):
        assert needle not in blob, needle


def test_exempt_account_not_counted(env, monkeypatch):
    _fixture_day(env)
    b = sqlite3.connect(env["state"] / "billing.sqlite")
    b.execute("INSERT INTO accounts (id, email, email_verified_at) VALUES (?, 'o@example.org', 'x')",
              (ACCOUNT,))
    b.execute("INSERT INTO oauth_identities VALUES ('github', '42', 'o@example.org', 'x', 'x')")
    b.commit()
    b.close()
    monkeypatch.setenv("VH_FREE_EXEMPT_ACCOUNTS", "github:42")
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["calls_started"] == {"free": 1, "wallet": 0, "total": 1}
    assert out["calls_excluded_internal"] == 3


def test_databases_opened_read_only(env):
    _fixture_day(env)
    before = {p.name: p.read_bytes() for p in env["state"].iterdir()}
    log_before = env["log"].read_bytes()
    admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert {p.name: p.read_bytes() for p in env["state"].iterdir()} == before
    assert env["log"].read_bytes() == log_before


def test_auth_404_without_key(env, monkeypatch):
    monkeypatch.delenv("VOICEHOOK_LIVE_KEY")
    r = TestClient(app).get("/api/admin/funnel", headers=AUTH)
    assert r.status_code == 404


def test_auth_401_wrong_or_missing_bearer(env):
    c = TestClient(app)
    assert c.get("/api/admin/funnel").status_code == 401
    assert c.get("/api/admin/funnel", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get(f"/api/admin/funnel?key={KEY}").status_code == 401  # nie über die URL


def test_endpoint_caches_past_day(env):
    _fixture_day(env)
    c = TestClient(app)
    r = c.get("/api/admin/funnel?day=2026-10-08", headers=AUTH)
    assert r.status_code == 200, r.text
    first = r.json()
    path = env["state"] / "funnel" / "2026-10-08.json"
    assert path.exists()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o640
    live = ("stages_7d", "durations")   # 7d und Schrittdauern nie gespeichert, jede Antwort frisch
    assert json.loads(path.read_text()) == {k: v for k, v in first.items() if k not in live}
    # Quelle ändert sich danach: Antwort kommt unverändert aus der Datei.
    env["log"].write_text("")
    again = c.get("/api/admin/funnel?day=2026-10-08", headers=AUTH).json()
    assert {k: v for k, v in again.items() if k not in live} == {k: v for k, v in first.items() if k not in live}
    assert again["landing_total"] == 5


def test_today_is_live_and_not_persisted(env):
    today = datetime.now(UTC).date()
    _dbs(env["state"])
    env["log"].write_text(_line("/?utm_source=newsletter", ts=datetime.now(UTC).timestamp()))
    r = TestClient(app).get(f"/api/admin/funnel?day={today.isoformat()}", headers=AUTH)
    assert r.status_code == 200, r.text
    assert r.json()["landing"] == [{"utm_source": "newsletter", "utm_campaign": "", "views": 1}]
    assert not (env["state"] / "funnel" / f"{today.isoformat()}.json").exists()  # heute nie gespeichert


def test_default_day_is_yesterday(env):
    _dbs(env["state"])
    r = TestClient(app).get("/api/admin/funnel", headers=AUTH)
    assert r.status_code == 200, r.text
    assert r.json()["day"] == (datetime.now(UTC).date() - timedelta(days=1)).isoformat()


@pytest.mark.parametrize("day", ["2999-01-01", "2026-13-01", "yesterday", "../../etc/passwd", "2026-1-1"])
def test_bad_or_future_day_400(env, day):
    r = TestClient(app).get("/api/admin/funnel", params={"day": day}, headers=AUTH)
    assert r.status_code == 400


def test_old_day_beyond_free_rooms_retention(env):
    _fixture_day(env)
    out = admin_funnel.funnel_for(DAY, _ts(DAY + timedelta(days=30)), persist=False)
    assert out["calls_complete"] is False
    assert out["calls_started"] == {"free": None, "wallet": 1, "total": None}


def test_missing_log_is_503_and_not_cached(env):
    _dbs(env["state"])
    env["log"].unlink()
    r = TestClient(app).get("/api/admin/funnel?day=2026-10-08", headers=AUTH)
    assert r.status_code == 503
    assert not (env["state"] / "funnel" / "2026-10-08.json").exists()


# ----- Interne Aufrufe (Cookie vh_int=1 -> X-Vh-Internal im Log), Produktentscheidung 10.10. -----------

def test_internal_views_excluded_and_counted(env):
    _fixture_day(env)
    with env["log"].open("a", encoding="utf-8") as f:
        f.write(_line("/", internal=True))
        f.write(_line("/?utm_source=agent-join&utm_campaign=viral", internal=True))
        f.write(_line("/", internal=True, ua="Mozilla/5.0 HeadlessChrome/129"))  # intern vor Bot
        f.write(_line(f"/r/{ROOM}?go=1", internal=True))                          # kein Landing
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["views_excluded_internal"] == 3
    assert out["landing_total"] == 5 and out["bot_views_excluded"] == 4  # unverändert
    assert all(r["utm_source"] != "agent-join" for r in out["landing"])


def test_internal_header_value_must_be_1(env):
    _dbs(env["state"])
    line = _line("/").replace('"size": 1234', '"size": 1234, "resp_headers": {"X-Vh-Internal": ["0"]}')
    env["log"].write_text(line)
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["views_excluded_internal"] == 0 and out["landing_total"] == 1


def test_old_cache_without_internal_field_reads_none(env):
    _dbs(env["state"])
    d = env["state"] / "funnel"
    d.mkdir()
    (d / "2026-10-08.json").write_text(json.dumps({"day": "2026-10-08", "landing_total": 7, "csp_reports": {}}))
    out = admin_funnel.funnel_for(DAY, _now_after(DAY))
    assert out["views_excluded_internal"] is None and out["landing_total"] == 7


def _mark_token() -> str:
    import hmac
    return hmac.new(KEY.encode(), b"vh-internal-mark", "sha256").hexdigest()


def test_internal_mark_sets_cookie(env):
    c = TestClient(app)
    r = c.get(f"/api/internal-mark?token={_mark_token()}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    sc = r.headers["set-cookie"].lower()
    for part in ("vh_int=1", "max-age=34560000", "path=/", "secure", "httponly", "samesite=lax"):
        assert part in sc, sc
    assert r.headers["cache-control"] == "no-store"
    off = c.get(f"/api/internal-mark?token={_mark_token()}&off=1", follow_redirects=False)
    assert off.status_code == 303 and 'vh_int=""' in off.headers["set-cookie"] and "max-age=0" in off.headers["set-cookie"].lower()


@pytest.mark.parametrize("q", ["", "?token=", "?token=nope", f"?token={KEY}"])
def test_internal_mark_wrong_token_404(env, q):
    r = TestClient(app).get("/api/internal-mark" + q, follow_redirects=False)
    assert r.status_code == 404 and "set-cookie" not in r.headers


def test_internal_mark_404_without_key(env, monkeypatch):
    tok = _mark_token()
    monkeypatch.delenv("VOICEHOOK_LIVE_KEY")
    r = TestClient(app).get(f"/api/internal-mark?token={tok}", follow_redirects=False)
    assert r.status_code == 404 and "set-cookie" not in r.headers


def test_caddy_marks_internal_browser_without_logging_cookie():
    from pathlib import Path
    cf = (Path(__file__).resolve().parents[3] / "infra" / "caddy" / "Caddyfile.tmpl").read_text()
    assert '@vhint header_regexp vhint Cookie "(^|[; ])vh_int=1(;| |$)"' in cf
    assert "header @vhint X-Vh-Internal 1" in cf
    assert "request>headers>Cookie replace REDACTED" in cf  # Cookie selbst nie im Log


@pytest.mark.parametrize("ua", ["sr-malware-detection/1.0", "Mozilla/5.0 (compatible; Google-Safety)",
                                "Hello World", "Hello, world", "Mozilla/5.0", "Mozilla/5.0 "])
def test_scanner_user_agents_are_bots(env, ua):
    _dbs(env["state"])
    env["log"].write_text(_line("/", ua=ua))
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["bot_views_excluded"] == 1 and out["landing_total"] == 0, ua


def test_real_browsers_are_not_bots(env):
    _dbs(env["state"])
    uas = ["Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15",
           "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0 Safari/537.36 Edg/129.0",
           "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148",
           "Mozilla/5.0 (X11; Linux x86_64; rv:131.0) Gecko/20100101 Firefox/131.0 Hello"]
    env["log"].write_text("".join(_line("/", ua=u) for u in uas))
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["landing_total"] == 4 and out["bot_views_excluded"] == 0


# ----- Teil 1: Headless, Review-Raum, Selbst-Markierung (Produktentscheidung 10.10.) -------------------

def test_headless_counts_internal_not_bot(env):
    _dbs(env["state"])
    env["log"].write_text(_line("/", ua="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko)"
                                     " HeadlessChrome/129.0.0.0 Safari/537.36"))
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["views_excluded_internal"] == 1 and out["bot_views_excluded"] == 0 and out["landing_total"] == 0


def test_review_room_calls_are_internal(env):
    _fixture_day(env)
    r = sqlite3.connect(env["state"] / "review.sqlite")
    r.execute("CREATE TABLE review_usage (day TEXT PRIMARY KEY, month TEXT NOT NULL, real_ueur INTEGER NOT NULL"
              " DEFAULT 0, calls INTEGER NOT NULL DEFAULT 0, joins INTEGER NOT NULL DEFAULT 0)")
    r.execute("INSERT INTO review_usage VALUES ('2026-10-08', '2026-10', 5, 2, 3)")
    r.execute("INSERT INTO review_usage VALUES ('2026-10-07', '2026-10', 5, 9, 9)")
    r.commit()
    r.close()
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["calls_excluded_internal"] == 1 + 2
    assert out["calls_started"] == {"free": 2, "wallet": 1, "total": 3}  # unverändert


def test_review_db_without_table_is_ok(env):
    _fixture_day(env)
    sqlite3.connect(env["state"] / "review.sqlite").close()
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["calls_excluded_internal"] == 1


def test_internal_mark_self_only_for_exempt(env, monkeypatch):
    anon = "a" * 32
    c = TestClient(app)
    r = c.post("/api/internal-mark/self", headers={"X-Anon-Id": anon})
    assert r.status_code == 404 and "set-cookie" not in r.headers
    from agent import freetier
    monkeypatch.setenv("VH_FREE_EXEMPT_KEYS", freetier._hash("anon", anon))
    r = c.post("/api/internal-mark/self", headers={"X-Anon-Id": anon})
    assert r.status_code == 204, r.text
    sc = r.headers["set-cookie"].lower()
    assert "vh_int=1" in sc and "httponly" in sc and "secure" in sc and r.headers["cache-control"] == "no-store"



# ----- Teil 5: Quellen-Tags (Produktentscheidung 10.10.) ---------------------------------------------

@pytest.mark.parametrize("raw,want", [
    ("LinkedIn", "linkedin"), ("linkedin_post", "linkedin-post"), ("LinkedIn Post", "linkedin-post"),
    ("linkedin.com", "linkedin"), ("lnkd.in", "linkedin"), ("Presse-Heise", "presse-heise"),
    ("presse_t3n", "presse-t3n"), ("presse-", "other"), ("presse-" + "x" * 31, "other"),
    ("create-call", "create-call"), ("CreateCall", "create-call"), ("invite", "invite"),
    ("agent-join", "agent-join"), ("Agent_Join", "agent-join"), ("GitHub", "github"), ("gh", "github"),
    ("x.com", "x"), ("Twitter", "x"), ("YT", "youtube"), ("hn", "hackernews"),
    ("facebook", "other"), ("bad source!", "other"), ("", "other"), (None, "other"), ("AITMPL", "aitmpl"), ("mcpso", "mcpso"), ("MCPRegistry", "mcpregistry"),
])
def test_norm_source(raw, want):
    assert admin_funnel.norm_source(raw) == want


def test_extra_sources_from_env(monkeypatch):
    assert admin_funnel.norm_source("mastodon") == "other"
    monkeypatch.setenv("VH_FUNNEL_SOURCES", "Mastodon, bluesky ,kaputt!")
    assert admin_funnel.norm_source("mastodon") == "mastodon"
    assert admin_funnel.norm_source("BlueSky") == "bluesky"
    assert admin_funnel.norm_source("kaputt!") == "other"


def test_landing_uses_source_tags(env):
    _dbs(env["state"])
    env["log"].write_text("".join([
        _line("/?utm_source=x.com&utm_campaign=launch"), _line("/?utm_source=Twitter&utm_campaign=launch"),
        _line("/?utm_source=facebook"), _line("/?utm_source=presse_heise"),
    ]))
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["landing"] == [
        {"utm_source": "x", "utm_campaign": "launch", "views": 2},
        {"utm_source": "other", "utm_campaign": "", "views": 1},
        {"utm_source": "presse-heise", "utm_campaign": "", "views": 1},
    ]


def test_other_sources_listed(env):
    _dbs(env["state"])
    env["log"].write_text("".join([_line("/?utm_source=Facebook"), _line("/?utm_source=facebook_ads"),
                                   _line("/?utm_source=facebook"), _line("/?utm_source=bad source!")]))
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["landing_other_sources"] == [{"utm_source": "facebook", "views": 2},
                                            {"utm_source": "facebook-ads", "views": 1},
                                            {"utm_source": "other", "views": 1}]  # ungültiger Tag bleibt "other"


def test_e15_sources_create_call_and_invite_counted_once(env):
    """E15 (Produktentscheidung 10.10.): share_text von create_call und der Einladungstext tragen je einen
    UTM-Link. Beide sind eigene Quellen; wer danach in einen Call oder auf /en weiterklickt
    oder die Seite Assets und APIs laden lässt, zählt nicht noch einmal."""
    lines = [
        _line("/?utm_source=create-call&utm_campaign=e15"),
        _line("/r/calm-ember-tide-XTWQ?go=1"), _line("/api/me"), _line("/decisions.js"),
        _line("/?utm_source=invite&utm_campaign=e15"),
        _line("/en?utm_source=invite&utm_campaign=e15"),
        _line("/?utm_source=invite&utm_campaign=e15", ua="LinkedInBot/1.0"),   # Link-Vorschau
    ]
    with open(os.environ["VOICEHOOK_CADDY_LOG"], "a") as f:
        f.writelines(lines)
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    got = {(r["utm_source"], r["utm_campaign"]): r["views"] for r in out["landing"]}
    assert got[("create-call", "e15")] == 1 and got[("invite", "e15")] == 1
    assert out["landing_total"] == 2 and out["bot_views_excluded"] == 1


# ----- Teil 2/3: Raum-Etikett und Stufen je Quelle (Variante A) ----------------------------

from agent import funnel_store  # noqa: E402


def test_label_and_marks(env):
    funnel_store.reset_for_tests()
    t = _ts(DAY, 9)
    funnel_store.label("room-lnk1", "LinkedIn_Post", "D4-Video", now=t)
    funnel_store.label("room-dir1", None, "egal", now=t)
    funnel_store.label("room-lnk1", "github", "x", now=t)            # zweites Etikett ändert nichts
    assert funnel_store.mark("room-lnk1", "invite", now=t) is True
    assert funnel_store.mark("room-unbekannt", "invite", now=t) is False  # nur etikettierte Räume
    assert funnel_store.mark("room-lnk1", "kaputt", now=t) is False
    labels, stages = funnel_store.read(t - 1, t + 1)
    assert labels["room-lnk1"][:2] == ("linkedin-post", "d4-video")
    assert labels["room-dir1"][:2] == ("direct", "")
    assert stages == {"room-lnk1": {"invite"}}


def test_label_purge_after_35_days(env):
    funnel_store.reset_for_tests()
    old = _ts(DAY) - 40 * 86400
    funnel_store.label("room-old1", "github", "", now=old)
    funnel_store.label("room-new1", "github", "", now=_ts(DAY))
    labels, _ = funnel_store.read(0, _ts(DAY) + 1)
    assert set(labels) == {"room-new1"}


def test_event_endpoint_only_invite_and_always_204(env):
    funnel_store.reset_for_tests()
    funnel_store.label("room-ev01", "github", "")
    c = TestClient(app)
    assert c.post("/api/funnel/event", json={"room": "room-ev01", "stage": "invite"}).status_code == 204
    assert c.post("/api/funnel/event", json={"room": "room-ev01", "stage": "agent"}).status_code == 204
    assert c.post("/api/funnel/event", json={"room": "room-none", "stage": "invite"}).status_code == 204
    _, stages = funnel_store.read(0, 2e10)
    assert stages == {"room-ev01": {"invite"}}   # "agent" darf nur der Server setzen


def test_event_endpoint_setup_copied_only_allowlisted_tab(env):
    funnel_store.reset_for_tests()
    funnel_store.label("room-ev02", "github", "")
    c = TestClient(app)
    assert c.post("/api/funnel/event", json={"room": "room-ev02", "stage": "setup", "tab": "codex"}).status_code == 204
    assert c.post("/api/funnel/event", json={"room": "room-ev02", "stage": "setup", "tab": "codex"}).status_code == 204
    assert c.post("/api/funnel/event", json={"room": "room-ev02", "stage": "setup", "tab": "evil"}).status_code == 204
    assert c.post("/api/funnel/event", json={"room": "room-ev02", "stage": "setup"}).status_code == 204
    assert c.post("/api/funnel/event", json={"room": "room-ev02", "stage": "setup:claude"}).status_code == 204
    assert c.post("/api/funnel/event", json={"room": "room-ev02", "stage": "setup", "tab": "x" * 17}).status_code == 422
    _, stages = funnel_store.read(0, 2e10)
    assert stages == {"room-ev02": {"setup:codex"}}   # nur Tab aus der Allowlist, sonst nichts


def test_stages_count_setup_copied_once_per_room(env):
    funnel_store.reset_for_tests()
    t = _ts(DAY, 9)
    _dbs(env["state"], free_rows=[("room-gh02", "normal", "k1", t, 0, None), ("room-gh03", "normal", "k2", t, 0, None)])
    funnel_store.label("room-gh02", "github", "", now=t)
    funnel_store.label("room-gh03", "github", "", now=t)
    funnel_store.mark("room-gh02", "setup", tab="claude", now=t)
    funnel_store.mark("room-gh02", "setup", tab="opencode", now=t)
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    gh = out["stages"]["github"]
    assert gh["call_started"] == 2 and gh["setup_copied"] == 1 and gh["invite_copied"] == 0


def _ledger(state, rows):
    b = sqlite3.connect(state / "billing.sqlite")
    b.execute("CREATE TABLE IF NOT EXISTS call_ledger (id INTEGER PRIMARY KEY, room TEXT, job TEXT, account_id TEXT,"
              " started_at TEXT, duration_s REAL)")
    b.executemany("INSERT INTO call_ledger (room, job, account_id, started_at, duration_s) VALUES (?, ?, ?, ?, ?)", rows)
    b.commit()
    b.close()


def test_stage_matrix_per_source(env, monkeypatch):
    funnel_store.reset_for_tests()
    t = _ts(DAY, 10)
    _dbs(env["state"],
         free_rows=[("room-lnk1", "normal", "k1", t, 0, "acc1"), ("room-dir1", "normal", "k2", t, 0, None),
                    ("room-int1", "normal", "", t, 1, None), ("room-gh01", "normal", "k3", t - 10 * 86400, 0, None)],
         wallet_rows=[("room-gh01", "acc2", "normal", _iso(DAY - timedelta(days=10)))],
         topups=[("cs_1", "acc2", 1500, _iso(DAY, 14)), ("cs_2", "acc-ohne-raum", 999, _iso(DAY, 15))])
    b = sqlite3.connect(env["state"] / "billing.sqlite")
    b.execute("INSERT INTO accounts (id, email, created_at) VALUES ('acc1', 'a@x.org', ?)", (_iso(DAY, 8),))
    b.execute("INSERT INTO accounts (id, email, created_at) VALUES ('acc2', 'b@x.org', ?)", (_iso(DAY - timedelta(days=20)),))
    b.commit()
    b.close()
    _ledger(env["state"], [("room-lnk1", "j1", "acc1", _iso(DAY, 10), 95.0),
                           ("room-old9", "j0", "acc1", _iso(DAY - timedelta(days=3)), 30.0),
                           ("room-dir1", "j2", None, _iso(DAY, 10), 300.0)])
    funnel_store.label("room-lnk1", "linkedin", "d4", now=t)
    funnel_store.label("room-dir1", "", "", now=t)
    funnel_store.label("room-int1", "github", "", now=t)                 # intern: zählt nicht
    funnel_store.label("room-cc01", "create-call", "", now=t)            # nie geöffnet: kein Call
    funnel_store.label("room-gh01", "github", "", now=t - 10 * 86400)    # früherer Raum von acc2
    funnel_store.mark("room-lnk1", "invite", now=t)
    funnel_store.mark("room-lnk1", "agent", now=t)
    funnel_store.mark("room-dir1", "agent", now=t)
    env["log"].write_text(_line("/?utm_source=linkedin&utm_campaign=d4") + _line("/"))
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    st = out["stages"]
    assert st["linkedin"] == {"landing": 1, "call_started": 1, "setup_copied": 0, "invite_copied": 1, "agent_joined": 1,
                              "call_1min_agent": 1, "login": 1, "signup": 1, "returning": 1,
                              "topup_count": 0, "topup_eur": 0}
    assert st["direct"]["call_started"] == 1 and st["direct"]["landing"] == 1
    assert st["direct"]["call_1min_agent"] == 1 and st["direct"]["login"] == 0
    assert st["github"]["call_started"] == 0 and st["github"]["topup_count"] == 1 and st["github"]["topup_eur"] == 15.0
    assert "create-call" not in st
    blob = json.dumps(out)
    for needle in ("room-lnk1", "acc1", "acc2", "cs_1"):
        assert needle not in blob


def test_host_call_body_labels_room(env, monkeypatch):
    funnel_store.reset_for_tests()
    from agent import server
    seen = {}
    monkeypatch.setattr(server.funnel_store, "label",
                        lambda room, src, cmp, **kw: seen.update(room=room, src=src, cmp=cmp, **kw))
    monkeypatch.setattr(server.billing_routes, "payer_for_call", lambda *a, **k: (None, ["k"]))
    monkeypatch.setattr(server.billing_routes, "register_new_room", lambda *a, **k: None)
    monkeypatch.setattr(server, "_issue", lambda room, identity, ttl, **k: server.TokenResponse(
        token="t", url="wss://x", room=room, identity=identity))
    monkeypatch.setenv("INVITE_SECRET", "s" * 32)
    r = TestClient(app).post("/api/host-call", json={"identity": "host-1", "src": "LinkedIn", "cmp": "d4"})
    assert r.status_code == 200, r.text
    assert seen["src"] == "LinkedIn" and seen["cmp"] == "d4" and seen["room"] == r.json()["room"]



# ----- Teil 4: 7-Tage-Summe, Aufbewahrung der Tageszähler (25 Monate) -----------------------

def _cache_day(env, day: date, stages: dict | None) -> None:
    d = env["state"] / "funnel"
    d.mkdir(exist_ok=True)
    data = {"day": day.isoformat(), "landing_total": 0, "csp_reports": {}}
    if stages is not None:
        data["stages"] = stages
    (d / f"{day.isoformat()}.json").write_text(json.dumps(data))


def _row(**kw):
    r = dict.fromkeys(admin_funnel.STAGE_KEYS, 0)
    r.update(kw)
    return r


def test_stages_7d_sums_cached_days(env):
    _cache_day(env, DAY, {"github": _row(landing=2, call_started=1, topup_eur=10.1)})
    _cache_day(env, DAY - timedelta(days=1), {"github": _row(landing=3, topup_count=1, topup_eur=5.25),
                                               "linkedin": _row(landing=1)})
    _cache_day(env, DAY - timedelta(days=6), {"x": _row(landing=4)})
    _cache_day(env, DAY - timedelta(days=7), {"x": _row(landing=99)})        # außerhalb
    _cache_day(env, DAY - timedelta(days=3), None)                             # alter Cache ohne Stufen
    out = admin_funnel.stages_7d(DAY, _ts(DAY + timedelta(days=30)))
    assert out["from"] == "2026-10-02" and out["to"] == "2026-10-08" and out["days"] == 3
    assert out["stages"]["github"] == _row(landing=5, call_started=1, topup_count=1, topup_eur=15.35)
    assert out["stages"]["linkedin"]["landing"] == 1 and out["stages"]["x"]["landing"] == 4
    assert not (env["state"] / "funnel" / "2026-10-05.json").read_text().count("stages")  # nichts nachberechnet


def test_endpoint_returns_stages_7d_not_cached(env):
    _fixture_day(env)
    r = TestClient(app).get("/api/admin/funnel?day=2026-10-08", headers=AUTH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stages_7d"]["to"] == "2026-10-08" and "stages" in body["stages_7d"]
    cached = json.loads((env["state"] / "funnel" / "2026-10-08.json").read_text())
    assert "stages_7d" not in cached and "stages" in cached


def test_cache_kept_25_months_then_purged(env):
    now = _ts(date(2026, 10, 10))
    for d in (date(2024, 9, 9), date(2024, 9, 10), date(2024, 9, 11), date(2026, 10, 9)):
        _cache_day(env, d, {})
    (env["state"] / "funnel" / "notes.json").write_text("{}")
    assert admin_funnel.purge_cache(now, force=True) == 1      # Grenze: 2024-09-10 (25 Monate)
    left = sorted(p.name for p in (env["state"] / "funnel").iterdir())
    assert left == ["2024-09-10.json", "2024-09-11.json", "2026-10-09.json", "notes.json"]
    assert admin_funnel.KEEP_MONTHS == 25


def test_months_before_end_of_month():
    assert admin_funnel._months_before(date(2026, 3, 31), 1) == date(2026, 2, 28)
    assert admin_funnel._months_before(date(2026, 10, 10), 25) == date(2024, 9, 10)



def test_purge_all_one_run_labels_and_daily_files(env):
    funnel_store.reset_for_tests()
    now = _ts(date(2026, 10, 10))
    funnel_store.label("room-new2", "github", "", now=now - 2 * 86400)
    funnel_store.label("room-old2", "github", "", now=now - 40 * 86400)   # Schreibpfad löscht heute nicht mehr
    for d in (date(2024, 9, 9), date(2026, 10, 9)):
        _cache_day(env, d, {})
    assert funnel_store.purge_all(now) == (1, 1)
    labels, _ = funnel_store.read(0, now + 1)
    assert set(labels) == {"room-new2"}
    assert sorted(p.name for p in (env["state"] / "funnel").iterdir()) == ["2026-10-09.json"]
    assert funnel_store.purge_all(now) == (0, 0)   # idempotent


def test_purge_all_without_files_is_quiet(env):
    funnel_store.reset_for_tests()
    assert funnel_store.purge_all(_ts(DAY)) == (0, 0)


def test_server_runs_funnel_retention_on_startup(env, monkeypatch):
    from agent import server
    calls = []
    monkeypatch.setattr(server.funnel_store, "purge_all", lambda *a, **k: calls.append(1) or (0, 0))
    with TestClient(app):
        for _ in range(50):
            if calls:
                break
            import time as _t
            _t.sleep(0.02)
    assert calls, "Löschlauf beim Start nicht gelaufen"



# ----- recompute=1 (Tage aus der Zeit vor den Stufen neu berechnen) ------------------------

def _yesterday() -> date:
    return datetime.now(UTC).date() - timedelta(days=1)


def test_recompute_overwrites_cache_with_fresh_numbers(env):
    y = _yesterday()
    _dbs(env["state"])
    _cache_day(env, y, None)                       # alter Cache ohne Stufen, landing_total 0
    env["log"].write_text(_line("/?utm_source=github", ts=_ts(y, 12)))
    c = TestClient(app)
    old = c.get(f"/api/admin/funnel?day={y.isoformat()}", headers=AUTH).json()
    assert old["stages"] is None and old["landing_total"] == 0
    r = c.get(f"/api/admin/funnel?day={y.isoformat()}&recompute=1", headers=AUTH)
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["landing_total"] == 1 and new["stages"]["github"]["landing"] == 1
    cached = json.loads((env["state"] / "funnel" / f"{y.isoformat()}.json").read_text())
    assert cached["stages"]["github"]["landing"] == 1 and "stages_7d" not in cached


def test_recompute_refused_beyond_log_retention(env):
    _dbs(env["state"])
    old_day = datetime.now(UTC).date() - timedelta(days=admin_funnel.RECOMPUTE_MAX_AGE_DAYS + 1)
    _cache_day(env, old_day, {"github": _row(landing=7)})
    r = TestClient(app).get(f"/api/admin/funnel?day={old_day.isoformat()}&recompute=1", headers=AUTH)
    assert r.status_code == 409 and "log retention" in r.json()["detail"]
    cached = json.loads((env["state"] / "funnel" / f"{old_day.isoformat()}.json").read_text())
    assert cached["stages"]["github"]["landing"] == 7          # unverändert


def test_recompute_today_400_and_needs_admin(env):
    _dbs(env["state"])
    today = datetime.now(UTC).date().isoformat()
    c = TestClient(app)
    assert c.get(f"/api/admin/funnel?day={today}&recompute=1", headers=AUTH).status_code == 400
    assert c.get(f"/api/admin/funnel?day={_yesterday().isoformat()}&recompute=1").status_code == 401



# ----- Rotierte Logs (logrotate .1/.N.gz) und Plausibilitäts-Guard (11.10.) -----------------

def test_reads_logrotate_copies(env):
    _dbs(env["state"])
    env["log"].write_text(_line("/?utm_source=github", ts=_ts(DAY + timedelta(days=1), 1)))   # nach der Rotation
    (env["logdir"] / "access.log.1").write_text(_line("/?utm_source=github") + _line("/", ua="curl/8"))
    with gzip.open(env["logdir"] / "access.log.2.gz", "wt") as f:
        f.write(_line("/?utm_source=linkedin"))
    (env["logdir"] / "access.log.bak").write_text(_line("/?utm_source=x"))   # kein logrotate-Name
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    got = {r["utm_source"]: r["views"] for r in out["landing"]}
    assert got == {"github": 1, "linkedin": 1} and out["bot_views_excluded"] == 1


def test_empty_recent_day_not_cached(env):
    y = _yesterday()
    _dbs(env["state"])
    env["log"].write_text(_line("/", ts=_ts(y + timedelta(days=1), 0)))   # nur heute
    out = admin_funnel.funnel_for(y, time.time())
    assert out["landing_total"] == 0
    assert not (env["state"] / "funnel" / f"{y.isoformat()}.json").exists()
    r = TestClient(app).get(f"/api/admin/funnel?day={y.isoformat()}&recompute=1", headers=AUTH)
    assert r.status_code == 503 and "cache kept" in r.json()["detail"]


def test_empty_old_day_still_cached(env):
    _dbs(env["state"])
    old = datetime.now(UTC).date() - timedelta(days=admin_funnel.RECOMPUTE_MAX_AGE_DAYS + 3)
    admin_funnel.funnel_for(old, time.time())
    assert (env["state"] / "funnel" / f"{old.isoformat()}.json").exists()


# ----- direct-Landings je Referrer-Host (20.10.) -----------------------------------------

def test_direct_referrers_count_host_only(env):
    """Repro 10.-20.10.: 175 direct-Landings, 171 ohne Referrer, Herkunft unsichtbar. Jetzt je
    Host gezählt; Pfad/Query des Referrers tauchen nirgends auf. Auf origin/main fehlt das Feld."""
    lines = [
        _line("/"),                                                              # kein Referrer
        _line("/", referer=""),                                                  # leer = kein Referrer
        _line("/", referer="https://www.LinkedIn.com/feed/update/urn:li:activity:123?trk=SECRETPATH"),
        _line("/", referer="https://linkedin.com/"),
        _line("/", referer="https://t.co:443/AbCdEf"),
        _line("/", referer="android-app://com.slack/"),
        _line("/", referer="not a url"),
        _line("/?utm_source=github&utm_campaign=33300", referer="https://github.com/x/y"),  # nicht direct
        _line("/", referer="https://evil.example/", ua="LinkedInBot/1.0"),        # Bot zählt nicht
    ]
    with open(os.environ["VOICEHOOK_CADDY_LOG"], "a") as f:
        f.writelines(lines)
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["landing_direct_referrers"] == {
        "(none)": 2, "linkedin.com": 2, "(invalid)": 1, "com.slack": 1, "t.co": 1,
    }
    assert sum(out["landing_direct_referrers"].values()) == sum(
        r["views"] for r in out["landing"] if r["utm_source"] == "direct")
    blob = json.dumps(out)
    for leak in ("SECRETPATH", "urn:li", "AbCdEf", "/feed", "evil.example", "github.com/x"):
        assert leak not in blob


def test_own_domain_referrer_is_no_direct_landing(env):
    """Promo 20.10.: 12x "voicehook.ai" in landing_direct_referrers = interne Navigation zurück
    auf "/". Eigene Domain (auch Subdomains) zählt nicht als Landing, nur views_excluded_self_nav."""
    lines = [
        _line("/", referer="https://voicehook.ai/r/abc-def-ghi"),
        _line("/", referer="https://www.voicehook.ai/"),
        _line("/", referer="https://app.voicehook.ai/x"),
        _line("/", referer="https://notvoicehook.ai/"),      # Positivkontrolle: fremde Domain zählt
        _line("/"),                                          # Positivkontrolle: ohne Referrer zählt
        # Regel c (24.11.): auch mit UTM kein Einstieg (vorher zählte die Kampagne; 18.-23.11.: 0 Fälle)
        _line("/?utm_source=github&utm_campaign=33300", referer="https://voicehook.ai/"),
        _line("/?utm_source=github&utm_campaign=33300", referer="https://github.com/voicehook-ai"),  # zählt
    ]
    with open(os.environ["VOICEHOOK_CADDY_LOG"], "a") as f:
        f.writelines(lines)
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["landing_direct_referrers"] == {"(none)": 1, "notvoicehook.ai": 1}
    assert out["views_excluded_self_nav"] == 4
    assert out["landing_total"] == 3
    assert {(r["utm_source"], r["views"]) for r in out["landing"]} >= {("github", 1)}


def test_old_cache_without_direct_referrers_reads_none(env):
    path = admin_funnel._cache_path(DAY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"day": DAY.isoformat(), "landing": [], "csp_reports": {}}))
    out = admin_funnel.funnel_for(DAY, _now_after(DAY))
    assert out["landing_direct_referrers"] is None
    assert out["views_excluded_self_nav"] is None


def test_caddy_routes_go_to_api():
    caddy = (Path(__file__).resolve().parents[3] / "infra/caddy/Caddyfile.tmpl").read_text()
    assert re.search(r"@api path [^\n]*\s/go/\*(\s|$)", caddy)


# ----- Geräteklasse (21.10., Handy-These): nur aus dem User-Agent -----------------------------

UA_IPHONE_SAFARI = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_6 like Mac OS X) AppleWebKit/605.1.15"
                    " (KHTML, like Gecko) Version/18.6 Mobile/15E148 Safari/604.1")
UA_X_INAPP = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15"
              " (KHTML, like Gecko) Mobile/15E148 Twitter for iPhone/10.98")
UA_ANDROID_CHROME = ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko)"
                     " Chrome/141.0.0.0 Mobile Safari/537.36")
UA_MAC_CHROME = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko)"
                 " Chrome/141.0.0.0 Safari/537.36")
UA_WIN_EDGE = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko)"
               " Chrome/141.0.0.0 Safari/537.36 Edg/141.0.0.0")


@pytest.mark.parametrize(("ua", "want"), [
    (UA_IPHONE_SAFARI, "mobile"), (UA_X_INAPP, "mobile"), (UA_ANDROID_CHROME, "mobile"),
    (UA_MAC_CHROME, "desktop"), (UA_WIN_EDGE, "desktop"), (UA, "desktop"),
    ("", "unknown"), (None, "unknown"), ("SomeApp/1.0", "unknown"),
])
def test_device_class_from_real_user_agents(ua, want):
    assert admin_funnel.device_class(ua) == want


def test_landing_by_device_counts_only_real_views(env):
    lines = [
        _line("/?utm_source=x&utm_campaign=post", ua=UA_X_INAPP),
        _line("/", ua=UA_IPHONE_SAFARI),
        _line("/?utm_source=github", ua=UA_ANDROID_CHROME),
        _line("/?utm_source=linkedin", ua=UA_MAC_CHROME),
        _line("/", ua=UA_WIN_EDGE),
        _line("/", ua="SomeApp/1.0"),
        _line("/", ua="Twitterbot/1.0"),                                      # Bot: nicht gezählt
        _line("/", ua=UA_IPHONE_SAFARI, internal=True),                       # intern: nicht gezählt
        _line("/?rest_route=/x", ua=UA_IPHONE_SAFARI),                        # Probe: nicht gezählt
        _line("/", ua=UA_IPHONE_SAFARI, referer="https://voicehook.ai/r/abc"),  # eigene Navigation
    ]
    env["log"].write_text("".join(lines))
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["landing_total"] == 6
    assert out["by_device"]["landing"] == {"mobile": 3, "desktop": 2, "unknown": 1}
    assert sum(out["by_device"]["landing"].values()) == out["landing_total"]
    assert out["bot_views_excluded"] == 1 and out["views_excluded_internal"] == 1
    blob = json.dumps(out)
    for needle in ("iPhone", "Android", "Macintosh", "Edg/", "Twitter", "SomeApp", IP):
        assert needle not in blob, needle


def test_stages_by_device_from_room_label(env):
    funnel_store.reset_for_tests()
    t = _ts(DAY, 10)
    _dbs(env["state"],
         free_rows=[("room-mob1", "normal", "k1", t, 0, "acc1"), ("room-mob2", "normal", "k2", t, 0, None),
                    ("room-dsk1", "normal", "k3", t, 0, None), ("room-unk1", "normal", "k4", t, 0, None)],
         topups=[("cs_1", "acc1", 1000, _iso(DAY, 14))])
    _ledger(env["state"], [("room-dsk1", "j1", None, _iso(DAY, 10), 120.0)])
    funnel_store.label("room-mob1", "x", "post", device=admin_funnel.device_class(UA_X_INAPP), now=t)
    funnel_store.label("room-mob2", "", "", device="mobile", now=t)
    funnel_store.label("room-dsk1", "github", "", device=admin_funnel.device_class(UA_WIN_EDGE), now=t)
    funnel_store.label("room-unk1", "github", "", device="tablet-xyz", now=t)   # Unsinn -> unknown
    funnel_store.mark("room-mob1", "invite", now=t)
    funnel_store.mark("room-dsk1", "setup", tab="claude", now=t)
    funnel_store.mark("room-dsk1", "agent", now=t)
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    bd = out["by_device"]
    assert set(bd) == set(admin_funnel.DEVICE_STAGES)
    assert bd["call_started"] == {"mobile": 2, "desktop": 1, "unknown": 1}
    assert bd["invite_copied"] == {"mobile": 1, "desktop": 0, "unknown": 0}
    assert bd["setup_copied"] == {"mobile": 0, "desktop": 1, "unknown": 0}
    assert bd["agent_joined"] == {"mobile": 0, "desktop": 1, "unknown": 0}
    assert bd["call_1min_agent"] == {"mobile": 0, "desktop": 1, "unknown": 0}
    assert bd["topup_count"] == {"mobile": 1, "desktop": 0, "unknown": 0}
    # Rückwärtskompatibel: Matrix je Quelle unverändert, Summen passen zueinander
    assert out["stages"]["x"]["call_started"] == 1 and out["stages"]["x"]["topup_count"] == 1
    assert out["stages"]["github"]["call_started"] == 2 and set(out["stages"]["github"]) == set(admin_funnel.STAGE_KEYS)
    assert sum(bd["call_started"].values()) == sum(r["call_started"] for r in out["stages"].values())
    assert out["calls_started"] == {"free": 4, "wallet": 0, "total": 4}


def test_old_label_db_without_device_column_migrates(env):
    funnel_store.reset_for_tests()
    t = _ts(DAY, 10)
    c = sqlite3.connect(funnel_store.db_path())
    c.executescript("CREATE TABLE room_source (room TEXT PRIMARY KEY, source TEXT NOT NULL,"
                    " campaign TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL);")
    c.execute("INSERT INTO room_source VALUES ('room-old1', 'github', '', ?)", (t,))
    c.commit()
    c.close()
    assert funnel_store.devices(t - 1, t + 1) == {}                    # alte Datei lesbar, nur ohne Klasse
    funnel_store.label("room-new1", "github", "", device="mobile", now=t)
    assert funnel_store.devices(t - 1, t + 1) == {"room-old1": "unknown", "room-new1": "mobile"}


def test_host_call_labels_device_from_user_agent_only(env, monkeypatch):
    from agent import server
    seen = {}
    monkeypatch.setattr(server.funnel_store, "label",
                        lambda room, src, cmp, **kw: seen.update(room=room, src=src, cmp=cmp, **kw))
    monkeypatch.setattr(server.billing_routes, "payer_for_call", lambda *a, **k: (None, ["k"]))
    monkeypatch.setattr(server.billing_routes, "register_new_room", lambda *a, **k: None)
    monkeypatch.setattr(server, "_issue", lambda room, identity, ttl, **k: server.TokenResponse(
        token="t", url="wss://x", room=room, identity=identity))
    monkeypatch.setenv("INVITE_SECRET", "s" * 32)
    cl = TestClient(app)
    for ua, want in ((UA_ANDROID_CHROME, "mobile"), (UA_MAC_CHROME, "desktop"), ("", "unknown")):
        r = cl.post("/api/host-call", json={"identity": "host-1", "src": "x"}, headers={"User-Agent": ua})
        assert r.status_code == 200, r.text
        assert seen["device"] == want


def test_old_cache_without_by_device_reads_none_and_7d_sums(env):
    _cache_day(env, DAY - timedelta(days=1), {"github": _row(landing=1)})          # vor dem 21.10.
    d = env["state"] / "funnel" / f"{DAY.isoformat()}.json"
    data = {"day": DAY.isoformat(), "landing_total": 3, "csp_reports": {}, "stages": {"x": _row(landing=3)},
            "by_device": {"landing": {"mobile": 2, "desktop": 1, "unknown": 0}}}
    d.write_text(json.dumps(data))
    now = _ts(DAY + timedelta(days=30))
    assert admin_funnel.funnel_for(DAY - timedelta(days=1), now)["by_device"] is None
    out = admin_funnel.stages_7d(DAY, now)
    assert out["by_device"]["landing"] == {"mobile": 2, "desktop": 1, "unknown": 0}
    assert out["by_device"]["topup_count"] == {"mobile": 0, "desktop": 0, "unknown": 0}
    assert out["device_days"] == 1 and out["days"] == 2


# ── Vor-Raum-Stufen (Landing-Funnel): Klick auf Start, Setup offen, Setup kopiert ─────────────
PRE = ("start", "start_delta", "setup_open", "setup_auto", "setup_copy")


def test_pre_stages_accepted_without_room_and_counted(env):
    funnel_store.reset_for_tests()
    c = TestClient(app)
    for st in PRE:
        assert c.post("/api/funnel/event", json={"stage": st, "src": "linkedin"}).status_code == 204
    assert c.post("/api/funnel/event", json={"stage": "start"}).status_code == 204          # direct
    assert c.post("/api/funnel/event", json={"stage": "agent"}).status_code == 204          # nur Server
    assert c.post("/api/funnel/event", json={"stage": "start", "src": "x" * 81}).status_code == 422
    n = funnel_store.read_pre(time.time() - 60, time.time() + 60)
    assert n["linkedin"] == dict.fromkeys(PRE, 1)
    assert n["direct"] == {"start": 1}
    assert "agent" not in json.dumps(n)


def test_pre_stages_in_admin_day_without_pii(env):
    funnel_store.reset_for_tests()
    t = _ts(DAY, 11)
    _dbs(env["state"])
    env["log"].write_text(_line("/?utm_source=linkedin") + _line("/"))
    funnel_store.count_pre("start", "linkedin", now=t)
    funnel_store.count_pre("start", "linkedin", now=t)
    funnel_store.count_pre("setup_copy", "linkedin", now=t)
    funnel_store.count_pre("bogus", "linkedin", now=t)
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["pre_stages"] == {"linkedin": {"start": 2, "setup_copy": 1}}


def test_mcp_stages_in_admin_day(env):
    """MCP-Weg (01.12.): Tageszähler der Werkzeugaufrufe je Aufrufer-Art und Programmklasse."""
    funnel_store.reset_for_tests()
    t = _ts(DAY, 11)
    _dbs(env["state"])
    env["log"].write_text(_line("/"))
    funnel_store.count_mcp("create_call", "ua-opencode", "anon", now=t)
    funnel_store.count_mcp("join_ok", "ua-opencode", "anon", now=t)
    funnel_store.count_mcp("create_call", "c-claude-ai", "exempt", now=t)
    funnel_store.count_mcp("bogus", "c-claude-ai", "anon", now=t)
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["mcp_stages"] == {"anon": {"ua-opencode": {"create_call": 1, "join_ok": 1}},
                                 "exempt": {"c-claude-ai": {"create_call": 1}}}


def test_public_config_model_is_server_source(monkeypatch):
    from agent import llm
    c = TestClient(app)
    monkeypatch.delenv("VOICEHOOK_LLM_MODEL", raising=False)
    assert c.get("/api/billing/config").json()["llm_model"] == llm.DEFAULT_MODEL
    monkeypatch.setenv("VOICEHOOK_LLM_MODEL", "gemini-9.9-test")
    assert c.get("/api/billing/config").json()["llm_model"] == "gemini-9.9-test"


def test_landing_html_names_no_model_and_no_soon_promise():
    root = Path(__file__).resolve().parents[3] / "web"
    for name in ("voice.html", "en.html"):
        html = (root / name).read_text(encoding="utf-8")
        assert not re.search(r"gemini-\d", html, re.I) and "Gemini 2" not in html, name
        assert not re.search(r'data-i18n="auth\.soon" hidden>[^<]', html), name   # kein Roh-Text "bald verfügbar"


@pytest.mark.parametrize("raw,tag", [
    ("chatgpt.com", "chatgpt"), ("www.chatgpt.com", "chatgpt"), ("chat.openai.com", "chatgpt"),
    ("cursor-plugins", "cursor-plugins"), ("cursor.directory", "cursor-plugins"),
    ("awesome-remote-mcp", "awesome-remote-mcp"), ("glama.ai", "glama"), ("PyPI", "pypi"),
    ("skill", "skill"), ("llms", "llms"), ("opencode", "opencode"), ("perplexity.ai", "perplexity"),
    # exakt verglichen, nichts Breites (Zweitprüfung #1008, Punkt 9)
    ("openai", "other"), ("copilot", "other"), ("awesome-", "other"), ("tensorblock", "other"),
    ("deploy-check", "other"),
])
def test_new_sources_and_aliases_24_11(raw, tag):
    assert admin_funnel.norm_source(raw) == tag


@pytest.mark.parametrize("raw,tag", [
    ("claude-plugins", "claude-plugins"), ("claude_plugins", "claude-plugins"),
    ("reddit-claudeai", "reddit-claudeai"), ("reddit-claudecode", "reddit-claudecode"),
    ("reddit-mcp", "reddit-mcp"), ("reddit", "reddit"), ("hn", "hackernews"), ("x", "x"),
    ("reddit-", "reddit"), ("reddit-foo bar!", "other"), ("claude-plugin", "other"),
])
def test_harness_sources_28_11(raw, tag):
    assert admin_funnel.norm_source(raw) == tag


# ── PR B (Karte XXXXXXXX): Unterseiten als eigener Zähler, Mitnahme zur Startseite ───────────
UA_NODE = "node"
UA_UNDICI = "undici"
UA_BUN = "Bun/1.2.3"
UA_OPENCODE = "opencode/0.9.1 ai-sdk/provider-utils/3.0.3 runtime/bun/1.2.3"
UA_CHROME = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
             "Chrome/131.0.0.0 Safari/537.36")


def _write(lines):
    with open(os.environ["VOICEHOOK_CADDY_LOG"], "a") as f:
        f.writelines(lines)


@pytest.mark.parametrize("path,group", [
    ("/guides/talk-to-claude-code-by-voice", "guides"), ("/anleitung/ki-ruft-dich-an", "guides"),
    ("/docs/mcp", "docs"), ("/setup", "setup"), ("/datenschutz", "legal"), ("/privacy", "legal"),
    ("/impressum", "legal"), ("/imprint.html", "legal"),
    # .html-Form jeder Seite gleich (Prüfung #1010, Punkt 7)
    ("/guides/talk-to-claude-code-by-voice.html", "guides"), ("/anleitung/ki-ruft-dich-an.html", "guides"),
    ("/docs/mcp.html", "docs"), ("/setup.html", "setup"), ("/mcp.html", None),
    # keine Unterseite: Startseite, MCP-Endpunkt, Produkt, Dateien
    ("/", None), ("/en", None), ("/mcp", None), ("/r/abc", None), ("/account", None), ("/login", None),
    ("/device", None), ("/agent/SKILL.md", None), ("/llms.txt", None), ("/guides/", None),
    ("/guides/a/b", None), ("/docs/other", None),
])
def test_page_group(path, group):
    assert admin_funnel.page_group(path) == group


@pytest.mark.parametrize("ua,cls", [
    (UA, "browser"), (UA_CHROME, "browser"), (UA_NODE, "agent"), (UA_UNDICI, "agent"), (UA_BUN, "agent"),
    (UA_OPENCODE, "agent"), ("Mozilla/5.0", "other"), ("SomeTool/1.0", "other"),
])
def test_ua_class(ua, cls):
    assert admin_funnel.ua_class(ua) == cls


def test_subpages_count_separately_never_as_landing(env):
    """Zweitprüfung #1008 Punkt 1/2: Unterseiten nie im Trichter; Crawl ohne Referer, Agenten-UAs
    und Produkt-/Statusfälle (404/304/301/HEAD) sind sichtbar getrennt."""
    _write([
        _line("/docs/mcp?utm_source=github&utm_campaign=d43-cc110541", ua=UA_CHROME, referer="https://github.com/a/b"),
        _line("/guides/talk-to-claude-code-by-voice"),                    # Browser ohne Referer: direct
        _line("/guides/talk-to-claude-code-by-voice", ua=UA_NODE),        # Agent: nur als agent-Zeile
        _line("/guides/talk-to-claude-code-by-voice", ua=UA_OPENCODE),
        _line("/setup", ua="Googlebot/2.1"),                              # Bot
        _line("/setup?rest_route=/x"),                                    # Probe
        _line("/setup", internal=True),                                   # intern
        _line("/datenschutz", referer="https://voicehook.ai/"),           # interner Klick
        _line("/datenschutz", referer="https://voicehook.ai"),            # linkify: referrerPolicy origin
        _line("/guides/talk-to-claude-code-by-voice", status=404),
        _line("/guides/talk-to-claude-code-by-voice", status=304),
        _line("/setup", status=301),
        _line("/docs/mcp", method="HEAD"),
        _line("/mcp", method="GET"),                                      # MCP-Endpunkt, keine Seite
    ])
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["landing_total"] == 0 and out["landing"] == []
    assert out["page_views_by_group"] == {"guides": 1, "docs": 1, "setup": 0, "legal": 0}
    assert out["page_views_excluded"] == {"bots": 1, "probes": 1, "internal": 1, "self_nav": 2}
    rows = {(r["group"], r["utm_source"], r["utm_campaign"], r["referrer_host"], r["ua_class"]): r["views"]
            for r in out["page_views"]}
    assert rows == {
        ("docs", "github", "d43-cc110541", "github.com", "browser"): 1,
        ("guides", "direct", "", "(none)", "browser"): 1,
        ("guides", "direct", "", "(none)", "agent"): 2,
    }
    # Landing-Ausschlüsse unverändert (Unterseiten zählen dort nicht mit)
    assert out["bot_views_excluded"] == 0 and out["probe_views_excluded"] == 0
    assert out["landing_rule"] == "home-v2"
    blob = json.dumps(out)
    assert "talk-to-claude" not in blob and "/docs/mcp" not in blob and "datenschutz" not in blob


def test_home_v2_en_and_google_keys(env):
    """home-v2: nur srsltid/gad_source sind neu Besuchs-Schlüssel (Punkt 8); /en zählt wie bisher nie (E15)."""
    _write([
        _line("/en"), _line("/en/?utm_source=x"), _line("/?srsltid=AfmBOo"), _line("/?gad_source=1"),
        _line("/guides/x?gad_source=1"), _line("/?foo=1"), _line("/?vh_from=setup"),
    ])
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["landing_total"] == 2
    assert out["probe_views_excluded"] == 2       # foo und vh_from (keine Mitnahme, Team 25.11.)
    assert out["page_views_by_group"]["guides"] == 1


def test_subpage_noreferrer_internal_click_is_direct_known_limit(env):
    """Punkt 3: interne Links mit noreferrer kommen ohne Referer an und zählen als direct page view
    (bekannte Grenze, sichtbar). linkify.js schickt für eigene Links den Origin (s. vorheriger Test)."""
    _write([_line("/setup")])
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["page_views_by_group"]["setup"] == 1 and out["landing_total"] == 0


@pytest.mark.parametrize("rel,n", [("voice.html", 3), ("en.html", 3), ("kanban.js", 1), ("decisions.js", 1),
                                   ("linkify.js", 1)])
def test_internal_noreferrer_links_send_origin_for_own_pages(rel, n):
    """Prüfung #1010, Punkt 1: jede Stelle, die Links mit noreferrer baut, behandelt eigene Seiten
    wie linkify.js (Verhalten von linkify: js/linkify_origin.test.cjs)."""
    js = (Path(__file__).resolve().parents[3] / "web" / rel).read_text(encoding="utf-8")
    assert js.count("noopener noreferrer'") == n, rel
    assert len(re.findall(r"origin === location\.origin\) \{ \w+\.rel = 'noopener'; \w+\.referrerPolicy = 'origin'; \}", js)) == n, rel


def test_konto_board_links_use_rel_helper():
    js = (Path(__file__).resolve().parents[3] / "web/konto-board.js").read_text(encoding="utf-8")
    assert js.count("relAttr(") == 3 and 'rel="noopener noreferrer">' not in js
    assert "referrerpolicy=\"origin\"" in js


def test_chain_landing_then_internal_link_then_home_counts_once(env):
    """Prüfung #1010, Punkt 1 (Kette): Landing mit UTM, dann eigener Link aus dem Call auf /setup
    (Referer = Origin), dann Logo zur Startseite: 1 Landing, 1 Übergang Unterseite -> Startseite."""
    _write([
        _line("/?utm_source=github", referer="https://github.com/"),
        _line("/setup", referer="https://voicehook.ai/"),
        _line("/", referer="https://voicehook.ai/setup"),
    ])
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["landing_total"] == 1
    assert out["views_excluded_self_nav"] == 1 and out["page_views_excluded"]["self_nav"] == 1
    assert out["home_from_subpage_referrer"] == {"guides": 0, "docs": 0, "setup": 1, "legal": 0}


def test_page_views_fold_rare_referrer_hosts_visibly(env, monkeypatch):
    """Prüfung #1010, Punkt 6: viele Referrer-Hosts wachsen nicht unbegrenzt, Rest sichtbar."""
    monkeypatch.setattr(admin_funnel, "PV_HOSTS_MAX", 2)
    _write([_line("/setup", referer="https://a.example/")] * 3 + [_line("/setup", referer="https://b.example/")] * 2
           + [_line("/setup", referer=f"https://r{i}.example/") for i in range(5)])
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    hosts = {r["referrer_host"]: r["views"] for r in out["page_views"]}
    assert hosts == {"a.example": 3, "b.example": 2, "(weitere)": 5}
    assert out["page_views_hosts_folded"] == 5
    assert out["page_views_by_group"]["setup"] == 10


def test_cached_day_v2_and_old_day_v1_rules_flagged_in_sums(env):
    """Punkt 4: Summen über Tage mit alter und neuer Regel tragen landing_rules; alte Tagesdatei
    liest sich als home-v1, ohne still neu zu rechnen; neue Tagesdatei behält ihre Felder."""
    old = env["state"] / "funnel" / f"{(DAY - timedelta(days=1)).isoformat()}.json"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text(json.dumps({"day": (DAY - timedelta(days=1)).isoformat(), "landing": [], "csp_reports": {},
                               "stages": {"github": _row(landing=2)}}))
    _write([_line("/docs/mcp"), _line("/")])
    now = _ts(DAY + timedelta(days=30))
    first = admin_funnel.funnel_for(DAY, _now_after(DAY))          # rechnet und legt DAY ab
    assert first["landing_rule"] == "home-v2"
    stored = json.loads(admin_funnel._cache_path(DAY).read_text())
    assert stored["landing_rule"] == "home-v2" and stored["page_views_by_group"]["docs"] == 1
    o = admin_funnel.funnel_for(DAY - timedelta(days=1), now)
    assert o["landing_rule"] == "home-v1" and o["page_views"] is None and o["home_from_subpage_referrer"] is None
    assert json.loads(old.read_text()).get("landing_rule") is None    # Datei nicht neu geschrieben
    assert admin_funnel.stages_7d(DAY, now)["landing_rules"] == ["home-v1", "home-v2"]
    rules: set[str] = set()
    admin_funnel._landing_window(DAY, now, 7, None, rules)
    assert rules == {"home-v1", "home-v2"}


def test_chain_n2_account_privacy_logo_no_landing(env):
    """Prüfung #1010, N2 (Negativkontrolle): Konto (no-referrer) -> /datenschutz ohne Referer ->
    Logo "/" mit Referer der Datenschutzseite: keine Landing, nur ein Übergang im Zähler."""
    _write([
        _line("/account"),
        _line("/datenschutz"),
        _line("/", referer="https://voicehook.ai/datenschutz"),
    ])
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["landing_total"] == 0
    assert out["views_excluded_self_nav"] == 1 and out["page_views_by_group"]["legal"] == 1
    assert out["home_from_subpage_referrer"]["legal"] == 1


@pytest.mark.parametrize("ref,group", [
    ("https://voicehook.ai/docs/mcp?utm_source=github", "docs"), ("https://www.voicehook.ai/setup", "setup"),
    ("https://voicehook.ai/guides/talk-to-claude-code-by-voice", "guides"), ("https://voicehook.ai/imprint.html", "legal"),
    # kein Übergang: Startseite, /en, Raum, Konto, Subdomain, Lookalike, ohne Referer
    ("https://voicehook.ai/", None), ("https://voicehook.ai/en", None), ("https://voicehook.ai/r/abc", None),
    ("https://voicehook.ai/account", None), ("https://agents.voicehook.ai/setup", None),
    ("https://voicehook.ai.evil.example/setup", None), ("", None),
])
def test_home_from_subpage_referrer(env, ref, group):
    """Zähler Unterseite -> Startseite (Team 25.11.: Mitnahme erst, wenn er 14 Tage echte Übergänge
    zeigt). Nur Referer-Pfad auf einer Unterseite der Hauptdomain; Pfad nie in der Ausgabe."""
    _write([_line("/?utm_source=github", referer=ref or None)])
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    want = dict.fromkeys(admin_funnel.PAGE_GROUPS, 0)
    if group:
        want[group] = 1
    assert out["home_from_subpage_referrer"] == want, ref
    blob = json.dumps(out)
    assert "talk-to-claude" not in blob and "docs/mcp" not in blob


def test_page_views_fold_rare_campaigns_visibly(env, monkeypatch):
    """Prüfung #1010, N5: Kampagnen wachsen nicht unbegrenzt, Rest sichtbar als "(weitere)"."""
    monkeypatch.setattr(admin_funnel, "PV_HOSTS_MAX", 1)
    _write([_line("/setup?utm_source=github&utm_campaign=a")] * 2
           + [_line(f"/setup?utm_source=github&utm_campaign=c{i}") for i in range(3)])
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    cmps = {r["utm_campaign"]: r["views"] for r in out["page_views"]}
    assert cmps == {"a": 2, "(weitere)": 3} and out["page_views_campaigns_folded"] == 3

def test_mcp_connects_by_client_class(env):
    """07.12.: beantwortete POST /mcp je Programmklasse und Zahl verschiedener Absender; nie Freitext aus
    dem User-Agent, andere Tage, GET und Fehlerantworten zählen nicht, der Seiten-Trichter bleibt unberührt."""
    other_day = _ts(DAY) + 2 * 86400
    _write([
        _line("/mcp", method="POST", ua=UA_NODE),
        _line("/mcp", method="POST", ua=UA_NODE, status=202),
        _line("/mcp", method="POST", ua=UA_OPENCODE),
        _line("/mcp", method="POST", ua="SentinelOracle/1.0"),
        _line("/mcp", method="POST", ua="Mein Geheimer Client <b>x</b>/9"),
        _line("/mcp", method="POST", ua=None),
        _line("/mcp", method="POST", ua=UA_NODE, status=429),      # abgelehnt: zählt nicht
        _line("/mcp", method="GET", ua=UA_NODE, status=405),       # kein POST
        _line("/mcp/x", method="POST", ua=UA_NODE),                # anderer Pfad
        _line("/mcp", method="POST", ua=UA_NODE, ts=other_day),    # anderer Tag
    ])
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["mcp_connects"] == {
        "ua-node": {"requests": 2, "senders": 1},
        "c-unknown": {"requests": 1, "senders": 1},
        "ua-opencode": {"requests": 1, "senders": 1},
        "ua-other": {"requests": 1, "senders": 1},
        "ua-prober": {"requests": 1, "senders": 1},
    }
    assert "Geheimer" not in json.dumps(out)
    assert out["landing_total"] == 0


def test_crawler_fetches_guides_home_meta(env):
    """07.12.: Abrufe je Suchmaschine/KI-Crawler: Ratgeber, verschiedene Ratgeber, Startseite, sitemap/robots/llms.
    Nur GET 200, nur Namen aus der festen Liste, andere Tage zählen nicht."""
    g = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
    o = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot"
    _write([
        _line("/", ua=g), _line("/en", ua=g), _line("/sitemap.xml", ua=g), _line("/robots.txt", ua=g),
        _line("/guides/talk-to-claude-code-by-voice", ua=g),
        _line("/guides/talk-to-claude-code-by-voice.html", ua=g),        # derselbe Ratgeber
        _line("/anleitung/ki-ruft-dich-an", ua=g),
        _line("/guides/talk-to-claude-code-by-voice", ua=g, status=404),  # zählt nicht
        _line("/guides/talk-to-claude-code-by-voice", ua=g, ts=_ts(DAY) + 2 * 86400),
        _line("/llms.txt", ua=o), _line("/", ua=o),
        _line("/guides/talk-to-claude-code-by-voice", ua="Geheimer Crawler <x>/1"),   # nicht in der Liste
        _line("/guides/talk-to-claude-code-by-voice"),                                # Browser
    ])
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["crawler_fetches"] == {
        "google": {"guides": 3, "home": 2, "meta": 2, "guide_pages": 2},
        "openai-search": {"guides": 0, "home": 1, "meta": 1, "guide_pages": 0},
    }
    assert "Geheimer" not in json.dumps(out)


def test_accounts_and_checkouts_without_a_room(env):
    """Befund 07.12.: ein Konto vom 03.12. mit begonnenem, nicht abgeschlossenem Bezahlvorgang stand in
    keiner Stufe, weil signup nur je Raum zählt. Konten und Bezahlvorgänge zählen jetzt je Tag ohne Raum."""
    _fixture_day(env)
    b = sqlite3.connect(env["state"] / "billing.sqlite")
    # ohne die Tabelle (alter Stand): checkouts ist null, nicht 0
    assert admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)["checkouts"] is None
    b.execute("CREATE TABLE checkout_sessions (session_id TEXT PRIMARY KEY, account_id TEXT NOT NULL,"
              " amount_cents INTEGER NOT NULL, created_at TEXT NOT NULL)")
    b.executemany("INSERT INTO accounts (id, email, created_at) VALUES (?, ?, ?)", [
        ("acc-neu", "neu@example.org", _iso(DAY, 21)),               # heute, ohne Raum
        ("acc-test", "abnahme@voicehook.invalid", _iso(DAY, 9)),     # Test-Domain: nicht gezählt
        ("acc-gestern", "alt@example.org", _iso(DAY - timedelta(days=1), 9)),
    ])
    b.executemany("INSERT INTO checkout_sessions VALUES (?, ?, ?, ?)", [
        ("cs_offen", "acc-neu", 1500, _iso(DAY, 21)),                # begonnen, nie bezahlt
        ("cs_live_1", ACCOUNT, 1000, _iso(DAY, 8)),                  # begonnen und bezahlt (steht in stripe_sessions)
        ("cs_gestern", "acc-gestern", 2000, _iso(DAY - timedelta(days=1), 9)),
        ("cs_offen_2", "acc-neu", 1500, _iso(DAY, 22)),              # zweiter Klick desselben Kontos
        ("cs_test", "acc-test", 1000, _iso(DAY, 9)),                 # Test-Domain: nicht gezählt
    ])
    b.commit()
    b.close()
    out = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)
    assert out["accounts_created"] == 1
    assert out["checkouts"] == {"started": 3, "completed": 1, "open_eur": 30.0, "accounts": 2, "accounts_open": 1}
    assert out["topups"] == {"count": 2, "sum_eur": 35.5}   # unverändert


# ---- Wem gehört der geöffnete Call, als was tritt der Agent bei (08.12.) --------------------------------------- #
ALLE_KLASSEN = (*funnel_store.CREATOR_STAGES, *funnel_store.AGENT_KIND_STAGES)


@pytest.mark.parametrize("stage", ALLE_KLASSEN)
def test_jede_klasse_wird_gezaehlt(env, stage):
    """Positivkontrolle je Wert: genau diese Klasse steht mit 1 in der Auswertung, alle anderen mit 0."""
    funnel_store.reset_for_tests()
    t = _ts(DAY, 10)
    _dbs(env["state"], free_rows=[("room-kl01", "normal", "k1", t, 0, None)])
    funnel_store.label("room-kl01", "create-call", "", now=t)
    assert funnel_store.mark("room-kl01", stage, now=t) is True
    co = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)["call_owner"]
    assert co[stage] == {"total": 1, "internal": 0}
    assert all(co[k] == {"total": 0, "internal": 0} for k in ALLE_KLASSEN if k != stage)


def test_klassen_intern_getrennt_ausgewiesen(env, monkeypatch):
    """Eigene Calls zählen mit, stehen aber unter "internal": Ausnahme-Raum und Ausnahme-Konto."""
    funnel_store.reset_for_tests()
    t = _ts(DAY, 10)
    monkeypatch.setenv("VH_FREE_EXEMPT_ACCOUNTS", "github:42")
    _dbs(env["state"], free_rows=[("room-ext1", "normal", "k1", t, 0, None),
                                  ("room-int1", "normal", "", t, 1, None),
                                  ("room-wir1", "normal", "k3", t, 0, "acc-wir")])
    b = sqlite3.connect(env["state"] / "billing.sqlite")
    b.execute("INSERT INTO accounts (id, email, email_verified_at) VALUES ('acc-wir', 'wir@x.org', 'x')")
    b.execute("INSERT INTO oauth_identities VALUES ('github', '42', 'wir@x.org', 'x', 'x')")
    b.commit()
    b.close()
    for room in ("room-ext1", "room-int1", "room-wir1"):
        funnel_store.label(room, "create-call", "", now=t)
        funnel_store.mark(room, "creator_none", now=t)
        funnel_store.mark(room, "agent_guest", now=t)
    co = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)["call_owner"]
    assert co["creator_none"] == {"total": 3, "internal": 2}
    assert co["agent_guest"] == {"total": 3, "internal": 2}


def test_klassen_idempotent_und_nur_vom_server(env):
    """Neuladen zählt nicht doppelt; die Seite kann keine dieser Stufen melden; unbekannte Werte fallen weg."""
    funnel_store.reset_for_tests()
    t = _ts(DAY, 10)
    _dbs(env["state"], free_rows=[("room-kl02", "normal", "k1", t, 0, None)])
    funnel_store.label("room-kl02", "create-call", "", now=t)
    for _ in range(3):
        assert funnel_store.mark("room-kl02", "creator_browser", now=t) is True
    assert funnel_store.mark("room-kl02", "creator_admin", now=t) is False
    assert funnel_store.mark("room-kl02", "agent_root", now=t) is False
    c = TestClient(app)
    for stage in (*ALLE_KLASSEN, "creator_admin"):
        assert c.post("/api/funnel/event", json={"room": "room-kl02", "stage": stage}).status_code == 204
    _, stages = funnel_store.read(0, 2e10)
    assert stages == {"room-kl02": {"creator_browser"}}
    co = admin_funnel.funnel_for(DAY, _now_after(DAY), persist=False)["call_owner"]
    assert co["creator_browser"] == {"total": 1, "internal": 0}


def test_klassen_fallen_nach_35_tagen_weg(env):
    """Der Löschlauf erfasst die neuen Stufen wie die alten (Zeilen je Raum: 35 Tage)."""
    funnel_store.reset_for_tests()
    old, new = _ts(DAY) - 40 * 86400, _ts(DAY)
    funnel_store.label("room-alt1", "create-call", "", now=old)
    funnel_store.mark("room-alt1", "creator_none", now=old)
    funnel_store.mark("room-alt1", "agent_caller", now=old)
    funnel_store.label("room-neu1", "create-call", "", now=new)
    funnel_store.mark("room-neu1", "creator_call", now=new)
    funnel_store.purge_all(new)
    raw = sqlite3.connect(funnel_store.db_path())
    rows = raw.execute("SELECT room, stage FROM room_stage ORDER BY room, stage").fetchall()
    raw.close()
    assert rows == [("room-neu1", "creator_call")]


def test_klassen_in_der_tagesdatei_ohne_raum(env):
    """Die Tagesdatei (25 Monate) trägt nur Summen: kein Raumname, und alte Dateien lesen sich als unbekannt."""
    funnel_store.reset_for_tests()
    t = _ts(DAY, 10)
    _dbs(env["state"], free_rows=[("room-kl03", "normal", "k1", t, 0, None)])
    funnel_store.label("room-kl03", "create-call", "", now=t)
    funnel_store.mark("room-kl03", "creator_none", now=t)
    c = TestClient(app)
    first = c.get(f"/api/admin/funnel?day={DAY.isoformat()}", headers=AUTH)
    assert first.status_code == 200, first.text
    assert first.json()["call_owner"]["creator_none"] == {"total": 1, "internal": 0}
    path = env["state"] / "funnel" / f"{DAY.isoformat()}.json"
    text = path.read_text()
    assert '"call_owner"' in text and "room-kl03" not in text
    data = json.loads(text)
    data.pop("call_owner")
    path.write_text(json.dumps(data))
    assert c.get(f"/api/admin/funnel?day={DAY.isoformat()}", headers=AUTH).json()["call_owner"] is None
