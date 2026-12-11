"""Leerer Aktivitäts-Feed (Produktentscheidung 10.10., Raum 4QEC: Agent setzte status, nie activity, das
Panel blieb leer):
  (a) join legt "<Label> ist dazugekommen" / EN "<Label> joined" als erste Feed-Zeile an,
      zählt nicht als Aktivität des Agenten und verbraucht kein Publikationsfenster;
  (b) ohne eigene activity ACTIVITY_REMIND_S nach dem Join: stale_error mit
      activity_missing im nächsten next, höchstens alle ACTIVITY_REMIND_EVERY_S; mit
      eigener activity nie; danach nur die Veraltet-Logik;
  (c) context.instructions verlangt eine activity-Zeile bei jedem Schritt.
REST über TestClient, MCP über echtes HTTP mit dem SDK-Client (LiveKit gemockt)."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from mcp import Client

from agent import bridge, context
from agent.tests import test_bridge as tb
from agent.tests.frozen_clock import FrozenMonotonic
from agent.tests.test_bridge import FakeRoom, _h, _join

from .test_bridge import _env, live_server  # noqa: F401  (Fixtures)
from .test_mcp_server import _data, _egress_localhost, _invite_url  # noqa: F401

client = tb.client


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    """Ein-Agent-Modus (solo.py) ist seit 17.10. Default; diese Tests prüfen mehrere Agenten
    bzw. Sessions je Raum und schalten ihn ausdrücklich ab (VOICEHOOK_SOLO_DEFAULT=0)."""
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")


def _sess() -> bridge.Session:
    return next(iter(bridge.REGISTRY.sessions.values()))


def _next(c, j) -> dict:
    return c.get("/api/bridge/next", headers=_h(j["session"]), params={"timeout": 0}).json()


def _activities(room) -> list[dict]:
    return [p for t, p in room.local_participant.published if t == "operator.activity"]


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_BRIDGE_STALE_ERROR_S", raising=False)
    monkeypatch.delenv("VOICEHOOK_BRIDGE_ACTIVITY_REMIND_S", raising=False)
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)


# ----- (a) Join-Zeile -----------------------------------------------------------------

def test_join_publishes_joined_line_immediately_de(client):
    _join(client)
    room = FakeRoom.instances[-1]
    acts = _activities(room)
    assert len(acts) == 1
    line = acts[0]["lines"][0]
    assert line.endswith(" Claude ist dazugekommen") and len(acts[0]["lines"]) == 1
    assert line[:8].count(":") == 2                       # HH:MM:SS wie jede Feed-Zeile
    s = _sess()
    assert s.activity_own is False and s.activity_at == s.created   # zählt nicht


def test_joined_line_english_room(client, monkeypatch):
    monkeypatch.setattr(FakeRoom, "metadata", json.dumps({"vh.lang": "en"}), raising=False)
    _join(client, name="opencode")
    line = _activities(FakeRoom.instances[-1])[0]["lines"][0]
    assert line.endswith(" opencode joined")


def test_joined_line_does_not_delay_first_own_line(client):
    j = _join(client)
    room = FakeRoom.instances[-1]
    r = client.post("/api/bridge/activity", headers=_h(j["session"]), json={"text": "liest den Code"})
    assert r.status_code == 200
    acts = _activities(room)
    assert len(acts) == 2                                 # sofort, kein 5-s-Fenster
    assert acts[-1]["lines"][0].endswith("ist dazugekommen") and acts[-1]["lines"][1].endswith("note: liest den Code")


def test_joined_line_delayed_merges_early_own_line_and_never_after_leave(client, monkeypatch):
    """Echt (E2E 10.10.): Paket direkt nach dem Connect kennt der Browser den Absender
    noch nicht -> Join-Zeile erst nach JOINED_LINE_DELAY_S, eigene Zeilen aus dem Fenster
    gehen mit; leave vor Ablauf -> nie publiziert (kein Wiederauftauchen im Panel)."""
    monkeypatch.setattr(bridge, "JOINED_LINE_DELAY_S", 0.3)
    j = _join(client)
    room = FakeRoom.instances[-1]
    assert _activities(room) == []
    client.post("/api/bridge/activity", headers=_h(j["session"]), json={"text": "liest den Code"})
    assert _activities(room) == []                        # wartet mit der Join-Zeile
    tb._wait(lambda: len(_activities(room)) == 1)
    lines = _activities(room)[0]["lines"]
    assert lines[0].endswith("Claude ist dazugekommen") and lines[1].endswith("note: liest den Code")
    j2 = _join(client, name="Codex")
    room2 = FakeRoom.instances[-1]
    client.post("/api/bridge/leave", headers=_h(j2["session"]), json={})
    time.sleep(0.5)
    assert _activities(room2) == []                       # vor Ablauf gegangen: nie publiziert


def test_leave_never_republishes_the_joined_line(client):
    j = _join(client)
    room = FakeRoom.instances[-1]
    assert client.post("/api/bridge/leave", headers=_h(j["session"]), json={}).status_code == 200
    n = len(_activities(room))
    time.sleep(0.2)
    assert len(_activities(room)) == n == 1               # nur die eine Join-Zeile, nach leave nichts


# ----- (b) Erinnerung -----------------------------------------------------------------

def test_no_activity_after_15_s_reminds_once_per_2_min(client, monkeypatch):
    # bridge-Uhr steht (frozen_clock.py): unter CI-Last lag "14 s + Latenz" schon über 15 s
    monkeypatch.setattr(bridge, "time", FrozenMonotonic())
    j = _join(client)
    h = _h(j["session"])
    client.post("/api/bridge/status", headers=h, json={"doing": "", "done": ["Login"]})  # Board, nicht "arbeitet"
    s = _sess()
    assert "stale_error" not in _next(client, j)          # frisch: nichts
    s.created -= 14
    s.activity_at -= 14
    assert "stale_error" not in _next(client, j)          # unter 15 s: nichts
    s.created -= 2
    s.activity_at -= 2
    e = _next(client, j)["stale_error"]
    assert e["activity_missing"] is True and e["status_missing"] is False
    assert e["activity_age_s"] >= 16 and e["status_age_s"] is None
    assert e["message"].startswith('Missing since join: Send an activity line now (3 to 8 words): '
                                   'POST /api/bridge/activity {"text": "…"}')
    assert e["message"].endswith("Sprich in diesem Call Deutsch.")
    assert "stale_error" not in _next(client, j)          # höchstens 1 je 2 min
    s.activity_reminded_at -= bridge.ACTIVITY_REMIND_EVERY_S
    assert _next(client, j)["stale_error"]["activity_missing"] is True   # nach 2 min wieder


def test_own_activity_no_reminder_then_stale_logic(client):
    j = _join(client)
    h = _h(j["session"])
    client.post("/api/bridge/activity", headers=h, json={"text": "liest den Code"})
    client.post("/api/bridge/status", headers=h, json={"doing": "baut", "open": ["Tests"]})
    s = _sess()
    s.created -= 40
    s.activity_at -= 40
    s.status_at -= 40
    assert "stale_error" not in _next(client, j)          # Pflichten erledigt: keine Erinnerung
    s.created -= 70
    s.activity_at -= 70
    s.status_at = time.monotonic()
    e = _next(client, j)["stale_error"]                   # Veraltet-Logik wie bisher
    assert "activity_missing" not in e and e["activity_age_s"] >= 110
    assert e["message"].startswith("FEHLER: Aktivitätslog seit")


def test_activity_via_send_topic_counts_as_own(client):
    j = _join(client)
    client.post("/api/bridge/send", headers=_h(j["session"]),
                json={"topic": "operator.activity", "payload": {"lines": ["17:12:03 Bash: Tests"]}})
    client.post("/api/bridge/status", headers=_h(j["session"]), json={"doing": "", "done": ["x"]})
    s = _sess()
    s.created -= 30
    assert "stale_error" not in _next(client, j)


def test_reminder_combined_with_stale_board(client):
    j = _join(client)
    h = _h(j["session"])
    client.post("/api/bridge/status", headers=h, json={"doing": "baut", "open": ["Tests"]})
    s = _sess()
    for _a in ("created", "status_at", "activity_at"):
        setattr(s, _a, getattr(s, _a) - 45)
    e = _next(client, j)["stale_error"]                   # 45 s: Erinnerung, Board noch frisch
    assert e["activity_missing"] and not e["status_missing"] and e["status_age_s"] is None
    for _a in ("created", "status_at", "activity_at"):
        setattr(s, _a, getattr(s, _a) - 60)
    e2 = _next(client, j)["stale_error"]                  # gedrosselt: Veraltet-Logik übernimmt
    assert e2["status_age_s"] >= 105 and e2["activity_age_s"] >= 105
    assert "activity_missing" not in e2 and "Aktivitätslog seit" in e2["message"]
    s.activity_reminded_at -= bridge.ACTIVITY_REMIND_EVERY_S
    e3 = _next(client, j)["stale_error"]                  # nach 2 min: fehlende activity + Board veraltet
    assert e3["activity_missing"] and "Statusboard seit" in e3["message"]


def test_reminder_env_off(client, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_BRIDGE_ACTIVITY_REMIND_S", "0")
    j = _join(client)
    s = _sess()
    s.created -= 50
    assert "stale_error" not in _next(client, j)


def test_restored_session_gets_no_reminder_and_no_second_joined_line(monkeypatch):
    """Nach einem Neustart (bridge_restore) ist unbekannt, ob der Agent schon activity
    schickte: keine Erinnerung (nur Veraltet-Logik), und die Join-Zeile kommt nicht noch
    einmal (sie könnte einen gegangenen Agenten im Panel wieder auftauchen lassen)."""
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from agent.server import app  # noqa: PLC0415

    from .test_bridge_persist import _restart  # noqa: PLC0415
    with TestClient(app) as c:
        j = _join(c)
    with _restart(monkeypatch) as c2:
        assert c2.get("/api/bridge/next?timeout=0", headers=_h(j["session"])).status_code == 200
        s = _sess()
        assert s.activity_own is True
        s.created -= 50
        assert "stale_error" not in _next(c2, j)
        room = FakeRoom.instances[-1]
        assert _activities(room) == []                    # Restore schickt keine Join-Zeile


# ----- (c) instructions ---------------------------------------------------------------

def test_instructions_ask_for_activity_on_every_step():
    assert "Send an activity line on every step, starting now." in context.instructions("en", "normal")
    assert "Schick ab jetzt bei jedem Schritt eine activity-Zeile." in context.instructions("de", "live")


# ----- MCP ----------------------------------------------------------------------------

def test_mcp_without_activity_reminder_with_activity_none(live_server, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VOICEHOOK_BRIDGE_ACTIVITY_REMIND_S", "0.6")

    async def go():
        async with Client(f"{live_server}/mcp", mode="legacy") as c:
            a = _data(await c.call_tool("join", {"invite_url": _invite_url(), "name": "Claude"}))
            b = _data(await c.call_tool("join", {"invite_url": _invite_url(), "name": "Codex"}))
            await c.call_tool("activity", {"session": b["session"], "text": "liest den Code"})
            await c.call_tool("status", {"session": b["session"], "doing": "liest den Code"})
            await asyncio.sleep(0.8)
            na = _data(await c.call_tool("next", {"session": a["session"], "timeout": 0}))
            nb = _data(await c.call_tool("next", {"session": b["session"], "timeout": 0}))
            na2 = _data(await c.call_tool("next", {"session": a["session"], "timeout": 0}))
            return a, na, nb, na2
    a, na, nb, na2 = asyncio.run(go())
    assert "instructions" not in a              # MCP: keine Verhaltenstexte (Directory, 17.10.)
    e = na["stale_error"]
    assert e["activity_missing"] is True
    assert e["status_missing"] is True and e["message"].startswith(
        'Missing since join: fill your status board now: Tool status {"doing": "…", "open": […], "done": […]}; '
        'Send an activity line now (3 to 8 words): Tool activity {"text": "…"}')
    assert "stale_error" not in nb                        # mit activity: keine Erinnerung
    assert "stale_error" not in na2                       # gedrosselt
    lines = [p["lines"][0] for r in FakeRoom.instances for t, p in r.local_participant.published
             if t == "operator.activity"]
    assert any(x.endswith("Claude ist dazugekommen") for x in lines)
    assert any(x.endswith("Codex ist dazugekommen") for x in lines)


def test_agent_does_nothing_15_s_both_missing_then_done_no_reminder(client):
    """89WL: Agent joint und tut nichts -> nach 15 s fehlen status und activity; erledigt er
    beides, kommt keine Erinnerung mehr."""
    j = _join(client)
    s = _sess()
    s.created -= 16
    e = _next(client, j)["stale_error"]
    assert e["status_missing"] is True and e["activity_missing"] is True
    assert "fill your status board now" in e["message"] and "Send an activity line now" in e["message"]
    h = _h(j["session"])
    client.post("/api/bridge/status", headers=h, json={"doing": "liest", "open": ["Tests"]})
    client.post("/api/bridge/activity", headers=h, json={"text": "liest den Code"})
    s.activity_reminded_at -= bridge.ACTIVITY_REMIND_EVERY_S
    assert "stale_error" not in _next(client, j)


# ----- greet (Regression #265, 10.10.) ------------------------------------------------------

def _says(room) -> list[str]:
    return [p["text"] for t, p in room.local_participant.published if t == "operator.say"]


@pytest.mark.parametrize(("meta", "label", "want"), [
    ("", "Claude", "Hallo, hier ist Claude. Worum geht es?"),
    (json.dumps({"vh.lang": "en"}), "Codex", "Hi, this is Codex. What can I do for you?")])
def test_rest_join_greet_true_in_call_language(client, monkeypatch, meta, label, want):
    monkeypatch.setattr(FakeRoom, "metadata", meta, raising=False)
    j = _join(client, name=label, greet=True)
    assert _says(FakeRoom.instances[-1]) == [want] and "greet pushed" in j["notes"]
    assert not any(a.startswith("say:") for a in j["context"]["first_actions"])   # kein zweiter Gruß


def test_rest_greet_text_wrong_language_falls_back_and_false_is_silent(client, monkeypatch):
    monkeypatch.setattr(FakeRoom, "metadata", json.dumps({"vh.lang": "en"}), raising=False)
    _join(client, greet="Hallo, hier ist Claude, worum geht es?")              # deutsch im EN-Call
    assert _says(FakeRoom.instances[-1]) == ["Hi, this is Claude. What can I do for you?"]
    _join(client, greet="Hi there, Claude here, what can I do?")               # passt: wörtlich
    assert _says(FakeRoom.instances[-1]) == ["Hi there, Claude here, what can I do?"]
    j = _join(client, greet=False)
    assert _says(FakeRoom.instances[-1]) == [] and j["context"]["first_actions"][0].startswith("say:")


def test_mcp_join_greets_by_default(live_server):  # noqa: F811
    async def go():
        async with Client(f"{live_server}/mcp", mode="legacy") as c:
            return _data(await c.call_tool("join", {"invite_url": _invite_url(), "label": "Claude"}))
    j = asyncio.run(go())
    assert "session" in j and _says(FakeRoom.instances[-1]) == ["Hallo, hier ist Claude. Worum geht es?"]
