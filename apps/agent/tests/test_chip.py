"""Agenten-Chip "[Emoji ]Label" (Produktentscheidung 09.10.2026): Emoji-Liste, Ablehnung außerhalb der
Liste, Label-Limit in Graphemen, Alias name -> label, Modellname als Default.
Über REST (/api/bridge/*), /api/token und MCP (/mcp); LiveKit gemockt wie test_bridge."""

from __future__ import annotations

import base64
import json

import pytest
from mcp import Client

from agent import bridge, chip, mcp_server

from .test_bridge import (  # noqa: F401  (_env ist autouse, client/live_server Fixtures)
    ROOM,
    FakeRoom,
    _env,
    _h,
    client,
    live_server,
)
from .test_mcp_server import _data, _invite_url, _run


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    """Ein-Agent-Modus (solo.py) ist seit 17.10. Default; diese Tests prüfen mehrere Agenten
    bzw. Sessions je Raum und schalten ihn ausdrücklich ab (VOICEHOOK_SOLO_DEFAULT=0)."""
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")


def _claims() -> dict:
    token = FakeRoom.instances[-1].connected_with[1]
    return json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))


def _join(c, **body) -> object:
    return c.post("/api/bridge/join", json={"invite_url": f"https://voicehook.ai/r/{ROOM}", **body})


def _boards() -> list[dict]:
    return [p for t, p in FakeRoom.instances[-1].local_participant.published if t == "operator.status"]


# ----- Liste und Zählung ------------------------------------------------------------

def test_emoji_list_is_about_150_unique_single_graphemes_with_many_moods():
    assert len(chip.EMOJIS) == 150 and len(set(chip.EMOJIS)) == 150
    assert all(chip.grapheme_len(e) == 1 for e in chip.EMOJIS)
    for mood in "😊🤔😅😤🥱🤯😎🙃":
        assert mood in chip.EMOJIS
    for work in ("🔨", "✅", "❓", "🔥", "⏳", "🚀", "⚠️", "🎉", "👍", "👀", "💡"):
        assert work in chip.EMOJIS


def test_normalize_emoji_canonical_clear_and_reject():
    assert chip.normalize_emoji("🔨") == "🔨"
    assert chip.normalize_emoji("⚠") == "⚠️"           # ohne Variantenselektor -> kanonisch
    assert chip.normalize_emoji(" ✅ ") == "✅"
    assert chip.normalize_emoji("") == "" and chip.normalize_emoji(None) == ""
    for bad in ("🦩", "x", "🔨🔨", "👍🏽"):
        with pytest.raises(ValueError, match="not in the allowed list"):
            chip.normalize_emoji(bad)


@pytest.mark.parametrize(("s", "n"), [
    ("voicehook-dev2-staging", 22), ("✅ voicehook-dev2-staging", 24), ("🔨", 1),
    ("👍🏽", 1), ("👨‍👩‍👧", 1), ("🇩🇪🇺🇸", 2), ("é", 1), ("Grüße", 5), ("", 0),
])
def test_grapheme_len(s, n):
    assert chip.grapheme_len(s) == n


def test_check_label_limit_in_graphemes():
    assert chip.check_label("a" * 22) == "a" * 22
    assert chip.check_label("👨‍👩‍👧" * 22)                 # 22 Grapheme, aber 110 Codepoints
    with pytest.raises(ValueError, match=r"label max 22 characters \(chip max 24 incl\. emoji\)"):
        chip.check_label("a" * 23)


# ----- Bridge: join(label) ----------------------------------------------------------

def test_bridge_join_label_goes_to_chip_name(client):  # noqa: F811
    r = _join(client, label="Promo-Agent", model="claude-opus-5-5")
    assert r.status_code == 200, r.text
    a = _claims()["attributes"]
    assert a["vh.name"] == "Promo-Agent" and a["vh.model"] == "claude-opus-5-5"


def test_bridge_join_name_is_alias_of_label(client):  # noqa: F811
    assert _join(client, name="Produkt Chat", model="m").status_code == 200
    assert _claims()["attributes"]["vh.name"] == "Produkt Chat"
    assert _join(client, label="Neu", name="Alt", model="m").status_code == 200
    assert _claims()["attributes"]["vh.name"] == "Neu"   # label gewinnt


def test_bridge_join_without_label_keeps_model_for_the_chip(client):  # noqa: F811
    r = _join(client, model="claude-opus-5-5")
    assert r.status_code == 200, r.text
    a = _claims()["attributes"]
    assert "vh.name" not in a and a["vh.model"] == "claude-opus-5-5"   # Browser zeigt "Opus 5.5"
    assert r.json()["identity"].startswith("claudeopus55-bridge-")


def test_bridge_join_label_22_ok_23_rejected_never_cut(client):  # noqa: F811
    assert _join(client, label="voicehook-dev2-staging", model="m").status_code == 200
    assert _claims()["attributes"]["vh.name"] == "voicehook-dev2-staging"
    n = len(FakeRoom.instances)
    for body in ({"label": "voicehook-dev2-staging1"}, {"name": "x" * 23}):
        r = _join(client, model="m", **body)
        assert r.status_code == 422 and r.json()["detail"] == chip.LABEL_TOO_LONG
    assert len(FakeRoom.instances) == n   # abgelehnt vor jedem LiveKit-Join


def test_token_endpoint_label_limit(client, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VH_REQUIRE_OPERATOR_INVITE", "0")
    r = client.get("/api/token", params={"room": ROOM, "identity": "cli-x", "invite": "1",
                                         "label": "y" * 23, "model": "m"})
    assert r.status_code == 422 and r.json()["detail"] == chip.LABEL_TOO_LONG


# ----- Bridge: status(emoji) ----------------------------------------------------------

def test_bridge_status_emoji_set_keep_clear_reject(client):  # noqa: F811
    j = _join(client, label="Promo-Agent", model="m").json()
    h = _h(j["session"])
    r = client.post("/api/bridge/status", headers=h, json={"doing": "Fix", "emoji": "🔨"})
    assert r.status_code == 200, r.text
    b1 = _boards()[-1]
    assert b1["emoji"] == "🔨" and b1["emoji_at"] > 0 and b1["doing"] == "Fix"
    # Feld fehlt: Emoji bleibt, Zeitpunkt der Änderung auch
    client.post("/api/bridge/status", headers=h, json={"doing": "weiter"})
    b2 = _boards()[-1]
    assert b2["emoji"] == "🔨" and b2["emoji_at"] == b1["emoji_at"]
    # außerhalb der Liste: 422 mit klarer Meldung, nichts publiziert
    n = len(_boards())
    r = client.post("/api/bridge/status", headers=h, json={"doing": "x", "emoji": "🦩"})
    assert r.status_code == 422 and "not in the allowed list" in r.json()["detail"]
    assert len(_boards()) == n
    # Wechsel über /send (gleicher Weg), dann leerer String löscht
    client.post("/api/bridge/send", headers=h, json={"topic": "operator.status",
                                                     "payload": {"doing": "y", "emoji": "✅"}})
    assert _boards()[-1]["emoji"] == "✅" and _boards()[-1]["emoji_at"] >= b1["emoji_at"]
    client.post("/api/bridge/status", headers=h, json={"doing": "z", "emoji": ""})
    assert _boards()[-1]["emoji"] == "" and "emoji_at" not in _boards()[-1]
    client.post("/api/bridge/status", headers=h, json={"doing": "z2"})
    assert "emoji" not in _boards()[-1]


# ----- MCP --------------------------------------------------------------------------

@pytest.fixture
def mcp_url(live_server):  # noqa: F811
    return f"{live_server}/mcp"


@pytest.fixture(autouse=True)
def _egress_localhost(monkeypatch):
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")
    monkeypatch.setattr(bridge, "DRAINING", False)


def test_mcp_schema_label_and_emoji_enum(mcp_url):
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return {t.name: t for t in (await c.list_tools()).tools}
    tools = _run(go())
    js = tools["join"].input_schema
    assert js["required"] == ["invite_url"] and "label" in js["properties"] and "name" in js["properties"]
    assert "max 22 characters" in tools["join"].description
    em = tools["status"].input_schema["properties"]["emoji"]
    enum = em.get("enum") or next(x for x in em.get("anyOf", []) if "enum" in x)["enum"]
    assert enum[0] == "" and enum[1:] == list(chip.EMOJIS)
    desc = em.get("description", "")
    assert desc.startswith("An emoji shown on the agent's chip in the call")   # sachlich (17.10.)
    assert mcp_server.EMOJI_FACT in tools["status"].description   # sachlich (17.10.)


def test_mcp_join_label_alias_limit_and_status_emoji(mcp_url):
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            out = {}
            out["long"] = _data(await c.call_tool("join", {"invite_url": _invite_url(),
                                                           "label": "voicehook-dev2-staging1"}))
            j = _data(await c.call_tool("join", {"invite_url": _invite_url(),
                                                 "label": "voicehook-dev2-staging",
                                                 "model": "claude-opus-5-5"}))
            out["attrs"] = _claims()["attributes"]
            h = j["session"]
            out["ok"] = _data(await c.call_tool("status", {"session": h, "doing": "x", "emoji": "✅"}))
            out["board"] = _boards()[-1]
            out["bad"] = _data(await c.call_tool("status", {"session": h, "doing": "x", "emoji": "🦩"}))
            out["alias"] = _data(await c.call_tool("join", {"invite_url": _invite_url(), "name": "Claude"}))
            out["alias_attrs"] = _claims()["attributes"]
            return out
    o = _run(go())
    assert o["long"]["_error"].endswith("422: " + chip.LABEL_TOO_LONG)
    assert o["attrs"]["vh.name"] == "voicehook-dev2-staging"
    assert {k: v for k, v in o["ok"].items() if k != "warnings"} == {"ok": True, "humans_present": 1}  # Menschen im Raum (12.10.)
    assert o["board"]["emoji"] == "✅" and o["board"]["emoji_at"] > 0
    assert "422: emoji not in the allowed list" in o["bad"]["_error"]
    assert "session" in o["alias"] and o["alias_attrs"]["vh.name"] == "Claude"
