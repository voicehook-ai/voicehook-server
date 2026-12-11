"""POST /api/csp-report: CSP-Berichte als anonyme Tageszähler (09.10.2026).

Beide Browser-Formate, immer 204, Größen- und Rate-Limit, Kürzung (keine Query, kein
script-sample, keine IP, kein User-Agent in Datei, Antwort oder Log) und das Aggregat
im Admin-Funnel."""

from __future__ import annotations

import json
import logging
import os
import stat
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from agent import admin_funnel, csp_report
from agent.server import app

IP = "203.0.113.91"
UA = "Mozilla/5.0 CspTestBrowser/1.0"
SAMPLE = "SCRIPTSAMPLE-9c1e"
SLUG = "secretslug42"
LEGACY = {"content-type": "application/csp-report", "x-forwarded-for": IP, "user-agent": UA}
MODERN = {"content-type": "application/reports+json", "x-forwarded-for": IP, "user-agent": UA}


def _legacy(blocked="inline", doc=f"https://voicehook.ai/r/{SLUG}?invite=INVSECRET#frag", **extra):
    r = {"document-uri": doc, "referrer": "https://ref.example/?q=REFSECRET",
         "violated-directive": "script-src-elem", "effective-directive": "script-src-elem",
         "original-policy": "default-src 'self'", "disposition": "report", "blocked-uri": blocked,
         "line-number": 49, "column-number": 7, "source-file": "https://voicehook.ai/?token=TOKSECRET",
         "status-code": 200, "script-sample": SAMPLE}
    r.update(extra)
    return json.dumps({"csp-report": r})


def _modern(n=1, blocked="https://evil.example:8443/x.js?k=QSECRET"):
    item = {"type": "csp-violation", "age": 10, "url": "https://voicehook.ai/login?next=%2F",
            "user_agent": UA,
            "body": {"documentURL": "https://voicehook.ai/login?next=%2Fsecret", "blockedURL": blocked,
                     "effectiveDirective": "script-src-elem", "disposition": "report",
                     "sample": SAMPLE, "lineNumber": 3, "columnNumber": 9,
                     "sourceFile": "https://voicehook.ai/login", "statusCode": 200,
                     "originalPolicy": "x", "referrer": ""}}
    return json.dumps([item] * n)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    csp_report._hits.clear()
    csp_report._last_prune[0] = ""
    return tmp_path


def _today_file(env):
    return env / "csp" / f"{datetime.now(UTC).date().isoformat()}.json"


def _counts(env):
    return json.loads(_today_file(env).read_text())["counts"]


def test_legacy_report_counted_and_trimmed(env, caplog):
    caplog.set_level(logging.DEBUG)
    r = TestClient(app).post("/api/csp-report", content=_legacy(), headers=LEGACY)
    assert r.status_code == 204 and r.content == b""
    assert _counts(env) == {"script-src-elem\tinline\t/r/*\treport": 1}
    assert stat.S_IMODE(os.stat(_today_file(env)).st_mode) == 0o640
    blob = _today_file(env).read_text() + caplog.text
    for needle in (SAMPLE, SLUG, "INVSECRET", "frag", "REFSECRET", "TOKSECRET", IP, UA, "CspTest", "49"):
        assert needle not in blob, needle
    assert any("[csp]" in r.getMessage() for r in caplog.records)  # Positivkontrolle: es wurde geloggt


def test_reporting_api_batch_counted_origin_only(env, caplog):
    caplog.set_level(logging.DEBUG)
    r = TestClient(app).post("/api/csp-report", content=_modern(3), headers=MODERN)
    assert r.status_code == 204
    assert _counts(env) == {"script-src-elem\thttps://evil.example:8443\t/login\treport": 3}
    blob = _today_file(env).read_text() + caplog.text
    for needle in (SAMPLE, "QSECRET", "x.js", "secret", "next", IP, UA):
        assert needle not in blob, needle


@pytest.mark.parametrize(("raw", "want"), [
    ("eval", "eval"), ("inline", "inline"), ("data", "data:"), ("data:image/png;base64,AAAA", "data:"),
    ("blob:https://voicehook.ai/uuid", "blob:"), ("wss://rtc.voicehook.ai/rtc?access_token=T", "wss://rtc.voicehook.ai"),
    ("https://user:pw@cdn.example/a?b=c", "https://cdn.example"), ("", "none"), ("chrome-extension://abc/x.js", "other"),
])
def test_blocked_normalised(raw, want):
    assert csp_report.norm_blocked(raw) == want


@pytest.mark.parametrize(("raw", "want"), [
    ("https://voicehook.ai/", "/"), ("https://voicehook.ai/?utm_source=x", "/"),
    ("https://voicehook.ai/aufladen?embed=1#x", "/aufladen"), ("https://voicehook.ai/r/abc/def", "/r/*"),
    ("https://voicehook.ai/%3Cscript%3E", "/other"), ("", "/"),
])
def test_path_normalised(raw, want):
    assert csp_report.norm_path(raw) == want


def test_garbage_wrong_type_and_oversize_are_204_and_not_stored(env):
    c = TestClient(app)
    assert c.post("/api/csp-report", content="not json", headers=LEGACY).status_code == 204
    assert c.post("/api/csp-report", content=_legacy(), headers={**LEGACY, "content-type": "text/plain"}).status_code == 204
    big = _legacy(**{"script-sample": "A" * (csp_report.MAX_BODY + 10)})
    assert c.post("/api/csp-report", content=big, headers=LEGACY).status_code == 204
    assert c.post("/api/csp-report", content=json.dumps([{"type": "deprecation", "body": {}}]),
                  headers=MODERN).status_code == 204
    assert not _today_file(env).exists()
    assert c.post("/api/csp-report", content=_legacy(), headers=LEGACY).status_code == 204  # Positivkontrolle
    assert sum(_counts(env).values()) == 1


def test_oversize_without_content_length_is_dropped(env):
    def gen():  # chunked, ohne Content-Length
        yield _legacy(**{"script-sample": "A" * (csp_report.MAX_BODY + 10)}).encode()
    r = TestClient(app).post("/api/csp-report", content=gen(), headers=LEGACY)
    assert r.status_code == 204 and not _today_file(env).exists()


def test_rate_limit_per_ip(env):
    c = TestClient(app)
    for _ in range(csp_report.RATE_LIMIT + 5):
        assert c.post("/api/csp-report", content=_legacy(), headers=LEGACY).status_code == 204
    assert sum(_counts(env).values()) == csp_report.RATE_LIMIT
    other = {**LEGACY, "x-forwarded-for": "198.51.100.7"}
    c.post("/api/csp-report", content=_legacy(), headers=other)
    assert sum(_counts(env).values()) == csp_report.RATE_LIMIT + 1
    assert IP not in _today_file(env).read_text()


def test_rate_window_slides():
    csp_report._hits.clear()
    t = 1000.0
    assert all(csp_report._rate_ok("a", t) for _ in range(csp_report.RATE_LIMIT))
    assert not csp_report._rate_ok("a", t + 1)
    assert csp_report._rate_ok("a", t + csp_report.RATE_WINDOW + 0.1)


def test_key_cap_and_retention(env):
    now = datetime(2026, 10, 9, 12, tzinfo=UTC).timestamp()
    old = env / "csp" / "2026-09-01.json"
    old.parent.mkdir(parents=True)
    old.write_text("{}")
    keep = env / "csp" / "2026-09-20.json"
    keep.write_text("{}")
    keys = [csp_report._key("script-src", f"https://h{i}.example", "/", "report") for i in range(csp_report._MAX_KEYS + 5)]
    csp_report.record(keys, now)
    counts = json.loads((env / "csp" / "2026-10-09.json").read_text())["counts"]
    assert len(counts) == csp_report._MAX_KEYS + 1 and counts["other\tother\tother\tother"] == 5
    assert not old.exists() and keep.exists()


def test_funnel_has_csp_aggregate_top20(env, tmp_path, monkeypatch):
    log = tmp_path / "access.log"
    # eine Bot-Zeile des Tages: ein Tag ganz ohne Logzeilen wird seit 11.10. nicht gespeichert
    log.write_text('2026/10/08 12:00:00.000\tINFO\thttp.log.access.log0\thandled request\t'
                   + json.dumps({"request": {"method": "GET", "uri": "/", "headers": {"User-Agent": ["curl/8"]}},
                                 "status": 200}) + "\n")
    monkeypatch.setenv("VOICEHOOK_CADDY_LOG", str(log))
    day = date(2026, 10, 8)
    now = datetime(2026, 10, 8, 12, tzinfo=UTC).timestamp()
    keys = []
    for i in range(25):
        keys += [csp_report._key("script-src-elem", f"https://h{i}.example", "/", "report")] * (i + 1)
    keys += [csp_report._key("script-src-elem", "inline", "/login", "report")] * 100
    csp_report.record(keys, now)
    out = admin_funnel.funnel_for(day, now + 86400)
    agg = out["csp_reports"]
    assert agg["total"] == 100 + sum(range(1, 26)) and agg["distinct"] == 26
    assert len(agg["top"]) == 20
    assert agg["top"][0] == {"directive": "script-src-elem", "blocked": "inline", "path": "/login",
                             "disposition": "report", "count": 100}
    assert [r["count"] for r in agg["top"]] == sorted((r["count"] for r in agg["top"]), reverse=True)
    cached = json.loads((tmp_path / "funnel" / "2026-10-08.json").read_text())
    assert cached["csp_reports"] == agg
    # Ältere Cache-Datei ohne Feld: wird beim Lesen ergänzt
    other = date(2026, 10, 7)
    (tmp_path / "funnel" / "2026-10-07.json").write_text(json.dumps({"day": "2026-10-07"}))
    assert admin_funnel.funnel_for(other, now)["csp_reports"] == {"total": 0, "distinct": 0, "top": []}
    assert out["day"] == day.isoformat()
