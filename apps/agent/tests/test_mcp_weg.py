"""MCP-Weg zählen (01.12.2026): Werkzeugaufrufe über /mcp als Tageszähler je Aufrufer-Art,
Programmklasse und Stufe (funnel_store.count_mcp / read_mcp, admin_funnel "mcp_stages").

Zweck: sehen, ob fremde Agenten (ohne Schlüssel oder mit eigenem Schlüssel) Calls anlegen,
beitreten und sprechen, getrennt von unseren eigenen (Ausnahme-Konto). Nur Zähler, nie Raum,
Konto, User-Agent oder Inhalt."""

from __future__ import annotations

import json
import time

import pytest
from mcp import Client

from agent import freetier, funnel_store

from .test_agent_call import _create_with  # noqa: F401
from .test_mcp_server import (  # noqa: F401  (Fixtures)
    _data,
    _egress_localhost,
    _env,
    _join,
    _multi_agent_opt_out,
    _run,
    live_server,
    mcp_url,
)


def _now_window() -> tuple[float, float]:
    return time.time() - 60, time.time() + 60


def test_count_and_read_only_known_values():
    funnel_store.reset_for_tests()
    t = time.time()
    assert funnel_store.count_mcp("create_call", "c-claude-ai", "anon", now=t)
    assert funnel_store.count_mcp("create_call", "c-claude-ai", "anon", now=t)
    assert funnel_store.count_mcp("join_ok", "ua-opencode", "key", now=t)
    assert not funnel_store.count_mcp("bogus", "c-claude-ai", "anon", now=t)        # unbekannte Stufe
    assert not funnel_store.count_mcp("say", "c-claude-ai", "admin", now=t)         # unbekannte Art
    assert funnel_store.count_mcp("say", "Mozilla/5.0 (geheim)", "anon", now=t)     # Freitext nie gespeichert
    assert funnel_store.count_mcp("say", None, "exempt", now=t)
    got = funnel_store.read_mcp(t - 60, t + 60)
    assert got == {"anon": {"c-claude-ai": {"create_call": 2}, "c-unknown": {"say": 1}},
                   "exempt": {"c-unknown": {"say": 1}},
                   "key": {"ua-opencode": {"join_ok": 1}}}
    assert "geheim" not in json.dumps(got) and "Mozilla" not in json.dumps(got)


def test_old_rows_are_purged():
    funnel_store.reset_for_tests()
    old = time.time() - (funnel_store.KEEP_DAYS + 2) * 86400
    funnel_store.count_mcp("next", "c-claude-ai", "anon", now=old)
    assert funnel_store.read_mcp(old - 60, old + 60) == {"anon": {"c-claude-ai": {"next": 1}}}
    funnel_store._last_purge = 0.0          # nächster Schreibzugriff räumt wieder auf
    funnel_store.count_mcp("next", "c-claude-ai", "anon")
    assert funnel_store.read_mcp(old - 60, old + 60) == {}
    assert funnel_store.read_mcp(*_now_window()) == {"anon": {"c-claude-ai": {"next": 1}}}


def _stages(who: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for st in funnel_store.read_mcp(*_now_window()).get(who, {}).values():
        for k, v in st.items():
            out[k] = out.get(k, 0) + v
    return out


def test_anonymous_tool_calls_are_counted(mcp_url):  # noqa: F811
    funnel_store.reset_for_tests()

    async def go():
        async with Client(mcp_url, mode="auto") as c:
            h = (await _join(c, greet=False))["session"]
            assert _data(await c.call_tool("say", {"session": h, "text": "Kurz: fertig."}))["ok"]
            _data(await c.call_tool("next", {"session": h, "timeout": 0.2}))
            _data(await c.call_tool("decide", {"session": h, "question": "Jetzt migrieren?"}))
            _data(await c.call_tool("status", {"session": h, "now": "prüft"}))   # nicht gezählt
    _run(go())
    got = funnel_store.read_mcp(*_now_window())
    assert set(got) == {"anon"}
    assert _stages("anon") == {"join_ok": 1, "say": 1, "next": 1, "decide": 1}
    for client in got["anon"]:
        assert client.startswith(("c-", "ua-"))


def test_create_call_counted_by_caller_kind(mcp_url, monkeypatch):  # noqa: F811
    from agent import agent_keys

    from .billing_helpers import make_account

    funnel_store.reset_for_tests()
    acc_own, _ = make_account("eigen@example.com")
    acc_ext, _ = make_account("fremd@example.com")
    _, key_own = agent_keys.create(acc_own, "Head")
    _, key_ext = agent_keys.create(acc_ext, "Kunde")
    monkeypatch.setattr(freetier, "account_exempt", lambda a: a == acc_own)
    _create_with(mcp_url, None)
    _create_with(mcp_url, key_ext)
    _create_with(mcp_url, key_own)
    _create_with(mcp_url, key_own)
    assert _stages("anon") == {"create_call": 1}
    assert _stages("key") == {"create_call": 1}
    assert _stages("exempt") == {"create_call": 2}
    dump = json.dumps(funnel_store.read_mcp(*_now_window()))
    assert acc_own not in dump and acc_ext not in dump and "vhak_" not in dump


def test_waiting_join_is_its_own_stage(mcp_url, monkeypatch):  # noqa: F811
    from agent import agent_call

    funnel_store.reset_for_tests()
    monkeypatch.setattr(agent_call, "JOIN_WAIT_S", 0.3)
    monkeypatch.setattr(agent_call, "JOIN_WAIT_CLAUDE_S", 0.3)
    call = _create_with(mcp_url, None)

    async def go():
        async with Client(mcp_url, mode="auto") as c:
            return _data(await c.call_tool("join", {"invite_url": call["operator_invite_url"], "name": "Claude"}))
    out = _run(go())
    assert out.get("status") == "waiting_for_human"
    assert _stages("anon") == {"create_call": 1, "join_wait": 1}


def test_counting_never_breaks_a_tool(mcp_url, monkeypatch):  # noqa: F811
    def boom(*a, **k):
        raise RuntimeError("kaputt")
    monkeypatch.setattr(funnel_store, "count_mcp", boom)
    assert "human_url" in _create_with(mcp_url, None)


@pytest.mark.parametrize("stage", funnel_store.MCP_STAGES)
def test_every_stage_is_wired(stage):
    """Positivkontrolle: jede Stufe aus MCP_STAGES wird im Werkzeug-Code auch gezählt."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "mcp_server.py").read_text()
    assert f'"{stage}"' in src.split("async def _count_mcp")[1]
