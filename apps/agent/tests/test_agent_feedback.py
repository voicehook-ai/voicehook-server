"""Agenten-Feedback über MCP (Variante A): Maskierung, Grenzen, Ratenlimit, Tool registriert."""

from __future__ import annotations

import asyncio
import datetime as dt
import sqlite3
import time

import pytest

from agent import agent_feedback, mcp_server, style_routes


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(style_routes, "_HITS", type(style_routes._HITS)())
    return tmp_path


def _rows(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "agent_feedback.sqlite"))
    try:
        return conn.execute(
            "SELECT kind, text, client, masked FROM agent_feedback ORDER BY id"
        ).fetchall()
    finally:
        conn.close()


INVITE = "https://voicehook.ai/r/abc?invite=SECRETINVITE123"
SK = "sk_live_" + "A1b2C3d4E5f6G7h8"
VHAK = "vhak_" + "Zz9Yy8Xx7Ww6Vv5"
MAIL = "inhaber.test@example.org"


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        (f"join failed with {INVITE}", "SECRETINVITE123"),
        (f"key {SK} rejected", SK),
        (f"agent key {VHAK} 403", VHAK),
        (f"mail me at {MAIL} please", MAIL),
    ],
)
def test_sanitize_masks_and_reports(raw, secret):
    clean, masked = agent_feedback.sanitize(raw)
    assert masked is True
    assert secret not in clean


def test_sanitize_plain_text_unchanged():
    assert agent_feedback.sanitize("next returns empty after 50 s") == (
        "next returns empty after 50 s",
        False,
    )


def test_email_masked_with_mask_email():
    clean, _ = agent_feedback.sanitize(f"from {MAIL}")
    assert clean == "from i***@e***.org"


def test_store_saves_masked_text_only(_state):
    out = agent_feedback.store(
        "bug", f"say broke, invite {INVITE}, key {SK}, mail {MAIL}", "claude-ai 1.0"
    )
    assert out == {"status": "stored", "masked": True}
    rows = _rows(_state)
    assert len(rows) == 1
    kind, text, client, masked = rows[0]
    assert (kind, client, masked) == ("bug", "claude-ai 1.0", 1)
    for secret in ("SECRETINVITE123", SK, MAIL):
        assert secret not in text


def test_store_columns_are_exactly_the_allowed_ones(_state):
    agent_feedback.store("wish", "a tool to list rooms", "x")
    conn = sqlite3.connect(str(_state / "agent_feedback.sqlite"))
    cols = [r[1] for r in conn.execute("PRAGMA table_info(agent_feedback)")]
    conn.close()
    assert cols == ["id", "ts", "kind", "text", "client", "masked"]


def test_too_long_text_is_refused_not_cut(_state):
    with pytest.raises(agent_feedback.FeedbackError, match="too long"):
        agent_feedback.store("bug", "x" * (agent_feedback.TEXT_MAX + 1), "c")
    assert not (_state / "agent_feedback.sqlite").exists() or _rows(_state) == []
    agent_feedback.store("bug", "x" * agent_feedback.TEXT_MAX, "c")  # genau an der Grenze ok


def test_unknown_kind_is_refused():
    with pytest.raises(agent_feedback.FeedbackError, match="kind"):
        agent_feedback.store("praise", "great", "c")


def test_client_default_and_cap_stored(_state):
    agent_feedback.store("unclear", "a", "")
    long_client = "Claude Code 2.1 " * 10
    agent_feedback.store("unclear", "b", long_client)
    clients = [r[2] for r in _rows(_state)]
    assert clients == ["unknown", long_client.strip()[: agent_feedback.CLIENT_MAX]]


def test_rate_limit_per_client():
    for i in range(agent_feedback.RATE_LIMIT):
        agent_feedback.store("bug", f"report {i}", "same-client")
    with pytest.raises(agent_feedback.RateLimited):
        agent_feedback.store("bug", "one too many", "same-client")
    assert agent_feedback.store("bug", "other client", "other-client")["status"] == "stored"


def test_tool_registered_without_session():
    tools = {t.name: t for t in asyncio.run(mcp_server.build().list_tools())}
    t = tools["feedback"]
    assert set(t.input_schema["required"]) == {"kind", "text"}
    assert "session" not in t.input_schema["properties"]
    assert t.annotations.read_only_hint is False and t.annotations.destructive_hint is False
    assert "Never include the user's content, invite links, keys or emails." in " ".join(
        t.description.split()
    )


def test_tool_call_returns_stored_and_maps_errors(_state):
    server = mcp_server.build()

    async def call(**args):
        return await server.call_tool("feedback", args)

    res = asyncio.run(call(kind="bug", text=f"broken {SK}"))
    assert "stored" in str(res) and SK not in str(res)
    with pytest.raises(Exception, match="422"):
        asyncio.run(call(kind="bug", text="x" * 1001))


# ----- /r/<slug> im Text und in Access-Logs (Team 11.11.) ---------------------------
def test_room_slug_masked_in_feedback():
    clean, masked = agent_feedback.sanitize("join https://voicehook.ai/r/blue-fox-tree-ab12 failed")
    assert masked is True and clean == "join https://voicehook.ai/r/<raum> failed"
    clean, _ = agent_feedback.sanitize("/r/blue-fox-tree-ab12?invite=INV.sig")
    assert clean == "/r/<raum>?invite=…"


def test_access_log_keeps_room_slug(caplog):
    import logging

    from agent import logredact

    line = "GET /r/abc-def-ghi?invite=XYZ"
    assert logredact.redact_query(line) == "GET /r/abc-def-ghi?invite=…"
    lg = logging.getLogger("uvicorn.access")
    logredact.install()
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        lg.info("%s", line)
    assert "/r/abc-def-ghi?invite=…" in caplog.text and "XYZ" not in caplog.text


# ----- Speicherdauer 90 Tage ---------------------------------------------------------
def _insert(tmp_path, ts, kind="bug", masked=0):
    conn = agent_feedback._connect()
    conn.execute(
        "INSERT INTO agent_feedback (ts, kind, text, client, masked) VALUES (?, ?, 't', 'c', ?)",
        (ts, kind, masked),
    )
    conn.close()


def test_purge_on_store_drops_older_than_90_days(_state):
    old = agent_feedback._iso(time.time() - (agent_feedback.KEEP_DAYS + 1) * 86400)
    fresh = agent_feedback._iso(time.time() - (agent_feedback.KEEP_DAYS - 1) * 86400)
    _insert(_state, old)
    _insert(_state, fresh)
    agent_feedback.store("wish", "new", "c")
    assert [r[0] for r in _rows(_state)] == ["bug", "wish"]
    conn = sqlite3.connect(str(_state / "agent_feedback.sqlite"))
    ts = [r[0] for r in conn.execute("SELECT ts FROM agent_feedback ORDER BY id")]
    conn.close()
    assert old not in ts and fresh in ts


def test_purge_on_first_connect(_state):
    old = agent_feedback._iso(time.time() - 100 * 86400)
    _insert(_state, old)
    agent_feedback._INIT_PATHS.clear()  # neuer Prozess
    agent_feedback._connect().close()
    assert _rows(_state) == []


# ----- Admin list / stats ------------------------------------------------------------
def test_stats_by_week_kind_and_masked_share(_state):
    monday = dt.date.today() - dt.timedelta(days=dt.date.today().weekday() + 7)  # Montag Vorwoche
    days = [
        (monday, "bug", 1),
        (monday + dt.timedelta(days=1), "wish", 0),
        (monday + dt.timedelta(days=7), "bug", 0),
        (monday + dt.timedelta(days=7), "unclear", 1),
    ]
    for d, kind, masked in days:
        _insert(_state, f"{d.isoformat()}T10:00:00Z", kind, masked)

    def week(d):
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"

    st = agent_feedback.stats()
    assert st["total"] == 4 and st["masked_share"] == 0.5
    assert st["by_kind"] == {"bug": 2, "unclear": 1, "wish": 1}
    assert st["by_week"] == {week(monday): 2, week(monday + dt.timedelta(days=7)): 2}


def test_cli_list_since_and_stats(_state, capsys):
    now = time.time()
    _insert(_state, agent_feedback._iso(now - 10 * 86400), "bug", 1)
    _insert(_state, agent_feedback._iso(now - 1 * 86400), "wish", 0)
    since = time.strftime("%Y-%m-%d", time.gmtime(now - 5 * 86400))
    assert agent_feedback.main(["list", "--since", since]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and "\twish\t" in out[0]
    assert agent_feedback.main(["stats"]) == 0
    out = capsys.readouterr().out
    assert "total\t2" in out and "masked\t50%" in out and "kind\tbug\t1" in out
    with pytest.raises(SystemExit):
        agent_feedback.main(["list", "--since", "11.11.2026"])
