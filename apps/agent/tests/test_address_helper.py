"""Anrede an einen Helfer (Produktentscheidung 21.10.2026, Frage 34): "Steuern, schick mir die Belege" mit
den Helfern Steuern und Lager-Box geht nur in die Relay-Inbox von Steuern (user_turn), der
Haupt-Agent bekommt eine Info-Kopie, Delta antwortet nicht selbst. Mehrdeutig: Delta fragt
"Meinst du A oder B?". Ohne Namen: wie bisher. Agenten-Satz mit Helfer-Namen: kein Routing.
Positivkontrolle: auf origin/main rot (helper_addressed, operator_helper_target,
relay_user_turn und /api/helper/pump/user_turn fehlen)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from livekit.agents import StopResponse

from agent import bridge
from agent import helper_hub as helpers
from agent import lang as call_lang
from agent.addressing import helper_addressed, helper_ask_line

from .test_address_priority import _Msg, _world
from .test_bridge import ROOM, FakePacket, _call, _env, _h, _join, _wait  # noqa: F401
from .test_helper_access import _cli_hub, _iso, client  # noqa: F401
from .test_multi_operator import CL, _drain, _pkt

H = ["Steuern", "Lager-Box", "voicehook-dev"]
OTHERS = ["Claude", "DeepSeek", "Inhaber"]


# ---- Regel (addressing.helper_addressed) --------------------------------------------- #
@pytest.mark.parametrize("text,want", [
    ("Steuern, schick mir die Belege", {"to": ["Steuern"]}),
    ("steuern: schick mir die Belege", {"to": ["Steuern"]}),
    ("Hey Lager-Box mach das Update", {"to": ["Lager-Box"]}),
    ("Lager Box, mach das Update", {"to": ["Lager-Box"]}),            # STT: Leerzeichen statt Bindestrich
    ("LAGERBOX, los", {"to": ["Lager-Box"]}),
    ("kannst du das prüfen, voice hook dev?", {"to": ["voicehook-dev"]}),
    ("Steuern.", {"to": ["Steuern"]}),
    ("Ok. Steuern, die Belege bitte", {"to": ["Steuern"]}),           # zweiter Satz zählt
    ("Steuern sind fällig", {}),                                       # Alltagswort, keine Anrede
    ("ich habe Steuern, Miete und Strom bezahlt", {}),
    ("Schick mir die Belege", {}),
    ("Steuern! Lager-Box, ihr beide", {"ambiguous": ["Steuern", "Lager-Box"]}),
])
def test_rule(text, want):
    assert helper_addressed(text, H, OTHERS) == want


def test_longer_name_wins_and_collisions_never_count():
    assert helper_addressed("Hey Lager-Box mach", ["Lager", "Lager-Box"]) == {"to": ["Lager-Box"]}
    assert helper_addressed("Lager, mach", ["Lager", "Lager-Box"]) == {"to": ["Lager"]}
    # Helfer heißt wie ein Agent oder Delta: dort gilt die Agenten-Anrede, nie raten
    assert helper_addressed("Claude, mach", ["Claude"], ["Claude Code"]) == {}
    assert helper_addressed("Delta, mach", ["Delta"]) == {}
    assert helper_addressed("ab, mach", ["ab"]) == {}                   # zu kurz


def test_ask_line_fixed_de_en():
    assert helper_ask_line(["Steuern", "Lager-Box"]) == "Meinst du Steuern oder Lager-Box?"
    assert helper_ask_line(["Steuern", "Lager-Box"], en=True) == "Do you mean Steuern or Lager-Box?"


# ---- Worker (relay.py): Ziel, Delta schweigt, Rückfrage ------------------------------ #
async def _helpers_world():
    session, agent, room, h = _world()
    for sub in ("Mac: Steuern", "devbox: Lager-Box"):
        await h.on_status(_pkt(CL, {"sub": sub, "doing": "arbeitet", "open": [], "done": []}))
    await _drain()
    return session, agent, room, h


async def test_worker_targets_helper_and_delta_stays_silent():
    session, agent, _room, _h2 = await _helpers_world()
    t = agent.operator_helper_target("Steuern, schick mir die Belege")
    assert t["helper"] == {"name": "Steuern", "key": "Mac: Steuern", "op": CL}
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Steuern, schick mir die Belege"))
    await _drain()
    assert session.said == ["Geht an Steuern."]                       # nur die kurze Bestätigung (Folge-PR)


async def test_worker_ambiguous_asks_fixed_sentence():
    call_lang.set_current("de")
    session, agent, _room, _h2 = await _helpers_world()
    assert agent.operator_helper_target("Steuern! Lager-Box, ihr beide")["helper_ambiguous"] == [
        "Steuern", "Lager-Box"]
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(None, _Msg("Steuern! Lager-Box, ihr beide"))
    await _drain()
    assert session.said == ["Meinst du Steuern oder Lager-Box?"]


async def test_worker_without_name_or_with_agent_name_unchanged():
    _session, agent, _room, _h2 = await _helpers_world()
    assert agent.operator_helper_target("Schick mir die Belege") == {}
    assert agent.operator_helper_target("Claude, frag mal, Steuern?") == {}   # Agent angesprochen
    a = agent.operator_address_turn("Claude, wie ist der Stand?")
    assert a["target"] == CL and "helper" not in a


async def test_worker_no_helpers_no_routing():
    _session, agent, _room, _h2 = _world()
    assert agent.operator_helper_target("Steuern, schick mir die Belege") == {}


# ---- Bridge-Session: Inbox des Helfers, Info-Kopie für den Haupt-Agenten ------------- #
def _stamped(text: str, to_kind: str = "helper", **kw) -> dict:
    p = {"role": "user", "final": True, "text": text, "addressed_ids": [], "addressed_by": to_kind,
         "to_kind": to_kind}
    if to_kind == "helper":
        p.update(addressed_to=["Steuern"], to=["Steuern"], to_key="Mac: Steuern")
    else:
        p.update(addressed_to=["Steuern", "Lager-Box"], to=[])
    p.update(kw)
    return p


def _bridge_with_helpers(client):  # noqa: F811
    j = _join(client, idle_timeout=0)
    s = bridge.REGISTRY.get(j["session"])
    tok = client.post("/api/bridge/activity/relay-token", headers=_h(j["session"]),
                      json={"label": "Mac"}).json()["token"]
    for frm in ("Steuern", "Lager-Box"):
        r = client.post("/api/activity/relay/status", headers=_h(tok), json={"from": frm, "doing": "x"})
        assert r.status_code == 200, r.text
    return s, tok


def _events(s) -> list[dict]:
    out = []
    while s.events._q:
        out.append(s.events._q.popleft())
    return out


def _next(client, tok, frm):  # noqa: F811
    return client.get("/api/activity/relay/next", headers=_h(tok), params={"from": frm, "timeout": 0}).json()["events"]


def test_bridge_routes_only_into_that_helpers_inbox(client):  # noqa: F811
    s, tok = _bridge_with_helpers(client)
    _events(s)
    _call(client, s.room.emit, "data_received",
          FakePacket("transcript", _stamped("Steuern, schick mir die Belege", speaker="Inhaber"), "voice-ai-1"))
    got = _next(client, tok, "Steuern")
    assert [(e["type"], e["text"], e["to"], e["to_kind"], e["speaker"]) for e in got] == [
        ("user_turn", "Steuern, schick mir die Belege", ["Steuern"], "helper", "Inhaber")]
    assert _next(client, tok, "Lager-Box") == []
    user = [e for e in _events(s) if e.get("type") == "user"]
    assert len(user) == 1 and user[0]["addressed_to_you"] is False
    assert user[0]["to"] == ["Steuern"] and user[0]["to_kind"] == "helper" and user[0]["info_only"] is True
    assert "info only" in user[0]["note"]


def test_bridge_ambiguous_and_plain_turn_go_nowhere(client):  # noqa: F811
    s, tok = _bridge_with_helpers(client)
    _events(s)
    _call(client, s.room.emit, "data_received",
          FakePacket("transcript", _stamped("Steuern! Lager-Box, ihr beide", "helper_ambiguous"), "voice-ai-1"))
    _call(client, s.room.emit, "data_received",
          FakePacket("transcript", {"role": "user", "final": True, "text": "Schick mir die Belege",
                                    "addressed_ids": [s.identity], "addressed_by": "all"}, "voice-ai-1"))
    assert _next(client, tok, "Steuern") == [] and _next(client, tok, "Lager-Box") == []
    user = [e for e in _events(s) if e.get("type") == "user"]
    assert user[0]["to_kind"] == "helper_ambiguous" and user[0]["addressed_to_you"] is False
    assert "to_kind" not in user[1] and user[1]["addressed_to_you"] is True   # wie bisher


def test_bridge_agent_line_with_helper_name_never_routed(client):  # noqa: F811
    s, tok = _bridge_with_helpers(client)
    _call(client, s.room.emit, "data_received",
          FakePacket("transcript", {"role": "operator", "op": "other-agent", "final": True,
                                    "text": "Steuern, schick mir die Belege"}, "voice-ai-1"))
    _call(client, s.room.emit, "data_received",   # auch mit (gefälschten) Feldern: nur role user zählt
          FakePacket("transcript", {**_stamped("Steuern, x"), "role": "operator", "op": "other-agent"},
                     "voice-ai-1"))
    assert _next(client, tok, "Steuern") == []


def test_bridge_foreign_helper_not_mine(client):  # noqa: F811
    s, tok = _bridge_with_helpers(client)
    _call(client, s.room.emit, "data_received",
          FakePacket("transcript", _stamped("Fremd, los", to=["Fremd"], to_key="Pc: Fremd", to_op="other"),
                     "voice-ai-1"))
    # gleicher Name, aber der Worker nennt einen anderen Haupt-Agenten als Besitzer
    _call(client, s.room.emit, "data_received",
          FakePacket("transcript", _stamped("Steuern, los", to_op="other"), "voice-ai-1"))
    assert all(not q for q in s.relay_inbox.values())
    _call(client, s.room.emit, "data_received",
          FakePacket("transcript", _stamped("Steuern, los", to_op=s.identity), "voice-ai-1"))
    assert [e["text"] for e in _next(client, tok, "Steuern")] == ["Steuern, los"]


# ---- CLI-Hub: die CLI legt den Satz per Pump in die Inbox ----------------------------- #
def test_hub_user_turn_endpoint(client, monkeypatch):  # noqa: F811
    out, keys = _cli_hub(client, monkeypatch)
    tok = out["token"]
    pump = keys["pump"]
    body = {"to": "Steuern", "to_key": "Mac: Steuern", "text": "Steuern, schick mir die Belege"}
    assert client.post("/api/helper/pump/user_turn", headers=_h(pump), json=body).status_code == 404
    client.get("/api/activity/relay/next", headers=_h(tok), params={"from": "Steuern", "timeout": 0})
    r = client.post("/api/helper/pump/user_turn", headers=_h(pump), json=body)
    assert r.status_code == 200, r.text
    got = _next(client, tok, "Steuern")
    assert [(e["type"], e["text"], e["to"]) for e in got] == [
        ("user_turn", "Steuern, schick mir die Belege", ["Steuern"])]
    # nur mit dem Pump-Token der CLI, nie mit dem Helfer-Token (Helfer adressieren sich nie selbst)
    assert client.post("/api/helper/pump/user_turn", headers=_h(tok), json=body).status_code == 404


def test_helper_user_turn_event_shape():
    ev = bridge.helper_user_turn_event("x", "Steuern", ts=1.0)
    assert ev == {"type": "user_turn", "role": "user", "text": "x", "to": ["Steuern"],
                  "to_kind": "helper", "ts": 1.0, "speaker_owner": False}   # #928: auf allen Wegen, Default False
    assert json.loads(json.dumps(ev)) == ev
    assert asyncio and SimpleNamespace and helpers   # Importe für Fixtures
