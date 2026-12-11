"""Anrede (addressing.py), addressed_to in next, Weckung bei Anrede (type operator) und der
Call-Kontext (context.py) in join/next. Produktentscheidung 10.10.2026: nur der Angesprochene antwortet;
voicehook liefert Sprache, Modus, Funktionen und Regeln selbst."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
from mcp import Client

from agent import addressing, bridge, context
from agent.addressing import addressed

from .test_bridge import FakePacket, FakePart, FakeRoom, _env, _wait, live_server  # noqa: F401
from .test_mcp_server import _data, _invite_url
from .test_operators_said_e2e import Worker, _rest_join, _rest_say, _sess

NAMES = ["opencode", "Promo-Agent", "Inhaber"]


# ----- addressing.py ----------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    """Ein-Agent-Modus (solo.py) ist seit 17.10. Default; diese Tests prüfen mehrere Agenten
    bzw. Sessions je Raum und schalten ihn ausdrücklich ab (VOICEHOOK_SOLO_DEFAULT=0)."""
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")


@pytest.mark.parametrize("text,to", [
    ("opencode, mach X", ["opencode"]),
    ("Hey opencode can you check", ["opencode"]),
    ("Promo agent: are you there?", ["Promo-Agent"]),
    ("can you do that, opencode?", ["opencode"]),
    ("Inhaber, should I deploy? Yes or no", ["Inhaber"]),
    ("Should I deploy, Inhaber?", ["Inhaber"]),
    ("Ask opencode about it", []),                       # Erwähnung, keine Anrede
    ("Yes to both", []),
    ("Promo-Agent und opencode, bitte beide", ["Promo-Agent", "opencode"]),
    ("Delta, keep me updated on the board and activity", ["Delta"]),
    ("Data, keep me updated on the board and activity", ["Delta"]),   # STT schreibt Delta als Data
    ("Hallo Delta, wie geht's", ["Delta"]),
    ("Della: what's the status", ["Delta"]),
    ("I need the data from the board", []),              # Alias mitten im Satz zählt nie
    ("the delta is small", []),
])
def test_addressed(text, to):
    a = addressed(text, NAMES)
    assert a["to"] == to and a["delta"] == ("Delta" in to)


def test_same_or_similar_labels_are_never_guessed():
    assert addressed("opencode, hi", ["opencode", "OpenCode"])["to"] == []
    assert addressed("Claude, hi", ["Claude", "Claude Code"])["to"] == []
    assert addressed("Delta, hi", ["Delta"])["to"] == ["Delta"]  # Teilnehmer namens Delta: nur Delta selbst


def test_roster_names_humans_only_when_unique():
    agent = FakePart("oc-bridge-1", attributes={"vh.role": "agent", "vh.name": "opencode", "vh.user": "Inhaber"})
    human = FakePart("gast-ab12")
    r = addressing.roster([agent, human, FakePart("voice-ai-1", kind=4)])
    assert r == {"agents": {"oc-bridge-1": "opencode"}, "humans": ["Inhaber"]}
    r2 = addressing.roster([agent, human, FakePart("gast-cd34")])  # zwei Menschen: nicht raten
    assert r2["humans"] == []


# ----- next: addressed_to, to_human, Weckung ------------------------------------------------

@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")
    monkeypatch.setattr(bridge, "DRAINING", False)
    human = FakePart("gast-mensch", kind=0)
    human.name = "Inhaber"
    FakeRoom.peers = [FakePart("voice-ai-1", kind=4), human]
    return Worker()


def _user(s: bridge.Session, text: str) -> None:
    s.loop.call_soon_threadsafe(s.room.emit, "data_received",
                                FakePacket("transcript", {"role": "user", "text": text}, "voice-ai-1"))


async def _two(c: httpx.AsyncClient, m: Client, world: Worker, b_label: str = "opencode",
               m_label: str = "Promo-Agent"):
    hb, b = await _rest_join(c, b_label, "deepseek-v4")
    world.admit(_sess(hb))
    j = _data(await m.call_tool("join", {"invite_url": _invite_url(), "label": m_label, "model": "claude"}))
    hm = j["session"]
    world.admit(_sess(hm))
    return hb, b, hm


def test_user_addresses_one_agent_only_that_one_is_addressed(live_server, world):  # noqa: F811
    async def go():
        async with httpx.AsyncClient(base_url=live_server, timeout=10) as c, \
                Client(f"{live_server}/mcp", mode="legacy") as m:
            hb, b, hm = await _two(c, m, world)
            for s in (_sess(hb), _sess(hm)):
                _user(s, "opencode, check the logs please")
            rb = (await c.get("/api/bridge/next", headers=b, params={"timeout": 3})).json()
            rm = _data(await m.call_tool("next", {"session": hm, "timeout": 3}))
            for s in (_sess(hb), _sess(hm)):
                _user(s, "Data, keep me updated on the board and activity")
            rb2 = (await c.get("/api/bridge/next", headers=b, params={"timeout": 3})).json()
            rm2 = _data(await m.call_tool("next", {"session": hm, "timeout": 3}))
            return rb, rm, rb2, rm2
    rb, rm, rb2, rm2 = asyncio.run(go())
    assert rb["type"] == rm["type"] == "user"
    assert rb["addressed_to"] == rm["addressed_to"] == ["opencode"]
    assert rb["addressed_to_you"] is True and rm["addressed_to_you"] is False
    assert rb2["addressed_to"] == rm2["addressed_to"] == ["Delta"]          # nur Delta gemeint
    assert rb2["addressed_to_you"] is False and rm2["addressed_to_you"] is False


def test_agent_question_to_human_does_not_wake_the_other_agent(live_server, world):  # noqa: F811
    """Live-Test FHQL: Promo-Agent fragte Inhaber, opencode antwortete "Yes to both"."""
    async def go():
        async with httpx.AsyncClient(base_url=live_server, timeout=10) as c, \
                Client(f"{live_server}/mcp", mode="legacy") as m:
            hb, b, hm = await _two(c, m, world)
            assert _data(await m.call_tool("say", {"session": hm, "text": "Inhaber, should I deploy both? Yes or no"}))["ok"]
            world.pump()
            t0 = time.monotonic()
            rb = (await c.get("/api/bridge/next", headers=b, params={"timeout": 1.5})).json()
            return rb, time.monotonic() - t0
    rb, took = asyncio.run(go())
    assert rb["type"] == "timeout" and took >= 1.4               # nicht geweckt
    [line] = rb["operators_said"]
    assert line["addressed_to"] == ["Inhaber"] and line["addressed_to_you"] is False
    assert line["to_human"] is True


def test_agent_addresses_other_agent_wakes_it_once_per_window(live_server, world):  # noqa: F811
    async def go():
        async with httpx.AsyncClient(base_url=live_server, timeout=10) as c, \
                Client(f"{live_server}/mcp", mode="legacy") as m:
            hb, b, hm = await _two(c, m, world)
            await m.call_tool("say", {"session": hm, "text": "opencode, can you check the logs?"})
            world.pump()
            t0 = time.monotonic()
            r1 = (await c.get("/api/bridge/next", headers=b, params={"timeout": 5})).json()
            took = time.monotonic() - t0
            await m.call_tool("say", {"session": hm, "text": "opencode, and the tests too"})
            world.pump()
            r2 = (await c.get("/api/bridge/next", headers=b, params={"timeout": 1})).json()
            await _rest_say(c, b, "Promo-Agent, logs are clean")
            world.pump()
            rm = _data(await m.call_tool("next", {"session": hm, "timeout": 5}))
            return r1, took, r2, rm
    r1, took, r2, rm = asyncio.run(go())
    assert r1["type"] == "operator" and took < 3                  # sofort geweckt
    assert r1["addressed_to"] == ["opencode"] and r1["addressed_to_you"] is True
    assert addressing.norm(r1["speaker"]) == "promoagent" and r1["text"] == "opencode, can you check the logs?"
    assert r2["type"] == "timeout"                                # Drossel: 5 s je Empfänger
    assert r2["operators_said"][0]["addressed_to_you"] is True    # nicht verloren
    assert rm["type"] == "operator" and rm["addressed_to"] == ["Promo-Agent"]


def test_same_labels_nobody_is_addressed(live_server, world):  # noqa: F811
    async def go():
        async with httpx.AsyncClient(base_url=live_server, timeout=10) as c, \
                Client(f"{live_server}/mcp", mode="legacy") as m:
            hb, b, hm = await _two(c, m, world, b_label="opencode", m_label="OpenCode")
            for s in (_sess(hb), _sess(hm)):
                _user(s, "opencode, check the logs please")
            return (await c.get("/api/bridge/next", headers=b, params={"timeout": 3})).json()
    r = asyncio.run(go())
    assert r["type"] == "user" and r["addressed_to"] == [] and r["addressed_to_you"] is False


# ----- context-Block ------------------------------------------------------------------------

def test_join_context_block_bridge_and_mcp(live_server, world, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VH_MULTI_AGENT_RULES", "/nonexistent")
    context.rules.cache_clear()

    async def go():
        async with httpx.AsyncClient(base_url=live_server, timeout=10) as c, \
                Client(f"{live_server}/mcp", mode="legacy") as m:
            r = await c.post("/api/bridge/join", json={"invite_url": _invite_url(), "label": "opencode", "model": "m"})
            j = _data(await m.call_tool("join", {"invite_url": _invite_url(), "label": "Promo-Agent", "model": "m"}))
            tools = [t.name for t in (await m.list_tools()).tools]
            return r.json(), j, tools
    rb, jm, tools = asyncio.run(go())
    # MCP (Directory-Checkliste 17.10.): nur Fakten, keine Verhaltenstexte vom Server
    assert set(jm["context"]) == {"lang", "mode", "functions", "skill_url", "status_every"} and "instructions" not in jm
    assert jm["context"]["status_every"] == 60  # Takt der Statusansagen (Default 1 Min, 19.10.)
    for j in (rb,):
        ctx = j["context"]
        assert set(ctx) == {"lang", "mode", "instructions", "first_actions", "functions", "rules", "skill_url",
                            "status_every", "goals", "goals_hint"}          # Leitsterne des Calls (#913)
        assert ctx["lang"] == "de" and ctx["mode"] == "normal"
        assert j["instructions"] == ctx["instructions"]
        assert ctx["instructions"].startswith("Sprich in diesem Call Deutsch. Erledige sofort die "
                                              "first_actions im context, in dieser Reihenfolge. Modus normal")
        assert "operators_said" in ctx["instructions"] and "addressed_to_you" in ctx["instructions"]
        assert ctx["rules"] == context.RULES_FALLBACK
    assert jm["context"]["skill_url"].endswith("/agent/mcp/SKILL.md")
    assert [f.split("(")[0] for f in jm["context"]["functions"]] == tools  # aus der Registry
    assert "status(+emoji)" in jm["context"]["functions"]
    # first_actions (89WL): geordnet, nur vorhandene Funktionen; MCP grüßt per Default (greet)
    assert rb["context"]["first_actions"][0] == "say: jetzt kurz begrüßen"
    assert rb["context"]["skill_url"].endswith("/agent/SKILL.md")
    assert {"next", "say", "status(+emoji)", "activity", "leave"} <= set(rb["context"]["functions"])
    assert "join" not in rb["context"]["functions"] and "events" not in rb["context"]["functions"]
    context.rules.cache_clear()


def test_rules_read_from_file_at_runtime(tmp_path, monkeypatch):
    f = tmp_path / "multi-agent-rules.txt"
    f.write_text("1. Only the addressed one answers.\n", encoding="utf-8")
    monkeypatch.setenv("VH_MULTI_AGENT_RULES", str(f))
    context.rules.cache_clear()
    try:
        assert context.rules() == "1. Only the addressed one answers."
        b = context.block(lang="en", mode="live", surface="cli")
        assert b["instructions"].startswith("Speak English in this call. Do the first_actions in "
                                            "context at once, in this order. Mode live")
        assert b["functions"] == context.CLI_FUNCTIONS
        assert b["first_actions"] == ["say: a short greeting now", "status: fill doing, open, done",
                                      "activity: your first line"]          # CLI: kein decide/show
    finally:
        context.rules.cache_clear()


def test_language_change_in_call_sends_context_event(live_server, world):  # noqa: F811
    async def go():
        async with httpx.AsyncClient(base_url=live_server, timeout=10) as c:
            hb, b = await _rest_join(c, "opencode", "m")
            s = _sess(hb)

            def _switch():
                s.room.metadata = json.dumps({"vh.lang": "en"})
                s.room.emit("room_metadata_changed", "", s.room.metadata)
            s.loop.call_soon_threadsafe(_switch)
            r = (await c.get("/api/bridge/next", headers=b, params={"timeout": 3})).json()
            s.loop.call_soon_threadsafe(_switch)   # gleiche Sprache: kein zweites Ereignis
            r2 = (await c.get("/api/bridge/next", headers=b, params={"timeout": 0.5})).json()
            return r, r2
    r, r2 = asyncio.run(go())
    assert r["type"] == "context" and r["context"]["lang"] == "en"
    assert r["context"]["instructions"].startswith("Speak English in this call.")
    assert r2["type"] == "timeout"


def test_stale_error_repeats_the_language_line():
    class _R:
        metadata = json.dumps({"vh.lang": "en"})
    s = bridge.Session.__new__(bridge.Session)
    s.room, s.surface, s.ended = _R(), "mcp", False
    s.created = s.status_at = s.activity_at = time.monotonic() - 999
    s.board_seen, s.board_working, s.said_at = False, False, None
    s.activity_own, s.activity_reminded_at, s.first_check = False, None, True
    err = s.stale_error()
    assert err and err["message"].endswith("Speak English in this call.")


def test_rules_reload_on_mtime_change_and_no_truncation(tmp_path, monkeypatch, caplog):
    import os
    f = tmp_path / "multi-agent-rules.txt"
    f.write_text("A" * 10, encoding="utf-8")
    monkeypatch.setenv("VH_MULTI_AGENT_RULES", str(f))
    context.rules.cache_clear()
    assert context.rules() == "A" * 10
    long = "B" * (context.RULES_MAX_CHARS + 50)
    f.write_text(long, encoding="utf-8")
    st = f.stat()
    os.utime(f, (st.st_atime, st.st_mtime + 5))          # web-only-Deploy: neue mtime
    caplog.set_level("WARNING")
    assert context.rules() == long                        # komplett, nie abgeschnitten
    assert f"{context.RULES_MAX_CHARS + 50} Zeichen" in caplog.text and "BBBB" not in caplog.text
    monkeypatch.setenv("VH_MULTI_AGENT_RULES", str(tmp_path / "fehlt.txt"))   # nur diese Datei
    assert context.rules() == context.RULES_FALLBACK
    context.rules.cache_clear()


def test_shipped_rules_file_within_limit():
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    files = [p for p in (root / "web" / "agent" / context.RULES_FILE,
                         root / "skills" / "voicehook-join" / context.RULES_FILE) if p.exists()]
    for p in files:
        assert len(p.read_text(encoding="utf-8").strip()) <= context.RULES_MAX_CHARS, p


def test_instructions_tell_to_retry_after_2_s_on_5xx():
    from agent import context
    assert "On 5xx, 503 or a network error call join or next again after 2 s: the session stays valid." \
        in context.instructions("en", "normal")
    assert "Bei 5xx, 503 oder Netzfehler join bzw. next nach 2 s erneut aufrufen" in context.instructions("de", "live")


def test_faden_mit_delta_haelt_auch_wenn_agent_spricht() -> None:
    """Live 28.10. (prime-lumen): Mensch spricht Delta an, Folgesätze ohne Namen (Smalltalk) gingen
    an den Router, weil der kurz vorher gesprochen hatte. Jetzt gehört der Faden Delta."""
    from agent.addressing import AddressContext

    c = AddressContext()
    agents = {"router-1": "Router"}
    c.note(["router-1"], 100.0)            # Mensch spricht Router an
    assert c.followup(agents, 110.0) == ["router-1"]
    c.delta(120.0)                          # Mensch spricht Delta an
    assert c.followup(agents, 125.0) == []
    c.spoke("router-1", 130.0)              # Router sagt etwas: Faden bleibt bei Delta
    assert c.followup(agents, 135.0) == []
    c.note(["router-1"], 140.0)             # Positivkontrolle: Mensch spricht Router wieder an
    assert c.followup(agents, 145.0) == ["router-1"]
    # ohne Delta-Anrede: Agent, der spricht, bekommt den Faden wie bisher
    d = AddressContext()
    d.spoke("router-1", 10.0)
    assert d.followup(agents, 20.0) == ["router-1"]
