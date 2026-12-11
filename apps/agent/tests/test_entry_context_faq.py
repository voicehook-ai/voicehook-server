"""Kontext und Folgefragen je Eintrag (Produktentscheidung 20.10.2026, CLI voicehook-agent 0.21.4).

Die CLI schickt `meta` {context, faq[{q, a}]} an Board-Einträgen (operator.status meta {doing,
open[], done[]}) und Aktivitätszeilen (operator.activity meta[] parallel zu lines) und `faq` an
Entscheidungen. Der Server nimmt die Felder an (Bridge, MCP, Relay-Helfer, Datenkanal), zeigt sie
dem Menschen nie, gibt sie Delta als Hintergrund und warnt den Agenten (warnings), wenn context
oder die drei faq fehlen. Nie im Log.

Positivkontrolle: auf origin/main (421b3f3) rot (kein entrymeta, meta/faq werden verworfen, keine
warnings, keine Regel in den Kernen)."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent import bridge, decisions, mcp_server
from agent import lang as call_lang
from agent.board import board_block, normalize_board
from agent.boardcache import BoardCache
from agent.core import core_live, core_normal
from agent.decisions import Board, DecisionError, explain_block
from agent.relay import RelayAgent

from .test_activity_attribution import LABELS, M, _three_ops
from .test_bridge import FakeRoom, _env, _h, _join, client, live_server  # noqa: F401  (Fixtures)
from .test_decide_bridge import worker  # noqa: F401  (Fixture)

CTX = "Login-Umbau fuer Kunde Nord, weil Sessions ablaufen; Tests laufen, PR folgt."
FAQ = [{"q": "Wann fertig?", "a": "In Arbeit bei Claude, Ergebnis ca. 10 Min"},
       {"q": "Was ist das Risiko?", "a": "Gering, nur Login betroffen"},
       {"q": "Wer reviewt?", "a": "Inhaber nach dem PR"}]
FULL = {"context": CTX, "faq": FAQ}


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)
    monkeypatch.setattr(bridge, "ACTIVITY_PUBLISH_S", 0)


# ---- Board: annehmen, ausrichten, für Delta rendern -------------------------------- #
def test_board_keeps_meta_aligned_with_surviving_items():
    b = normalize_board({"doing": "baut Login", "open": ["", "Review"], "done": ["Tests"],
                         "meta": {"doing": FULL, "open": [{"context": "leer"}, {"context": "R-Kontext"}],
                                  "done": [{"faq": FAQ[:1]}]}})
    assert b["open"] == ["Review"]
    kinds = [(e["kind"], e["item"]) for e in b["meta"]]
    assert kinds == [("doing", "baut Login"), ("open", "Review"), ("done", "Tests")]
    assert b["meta"][1]["context"] == "R-Kontext"
    # ohne meta bleibt das Board wie bisher
    assert "meta" not in normalize_board({"doing": "x"})


def test_board_meta_capped_like_the_cli():
    b = normalize_board({"doing": "x", "meta": {"doing": {"context": "Wort " * 500,
                                                        "faq": FAQ + [{"q": "4?", "a": "vier"}]}}})
    m = b["meta"][0]
    assert 1990 < len(m["context"]) <= 2000 and len(m["faq"]) == 3


def test_board_block_carries_context_and_prepared_answers():
    b = normalize_board({"doing": "baut Login", "meta": {"doing": FULL}})
    blk = board_block(b, "Claude")
    assert "Kontext: " + CTX.rstrip(".") in blk
    assert "Frage: Wann fertig? Antwort: In Arbeit bei Claude, Ergebnis ca. 10 Min." in blk
    assert "nie wörtlich vorlesen" in blk


def test_meta_is_hidden_change_for_the_board_sort():
    """Nur meta neu: keine echte Änderung (Sortierung/Abblenden im Statusboard, #518)."""
    t = [100.0]
    c = BoardCache(clock=lambda: t[0])
    c.note("operator.status", "op", json.dumps({"doing": "x"}).encode())
    t[0] = 200.0
    c.note("operator.status", "op", json.dumps({"doing": "x", "meta": {"doing": FULL}}).encode())
    assert c._last[("op", "operator.status")][2] == 100.0


# ---- Kerne: Folgefragen sofort aus dem Eintrag -------------------------------------- #
def test_core_rule_follow_up_from_entry(monkeypatch):
    for core in (core_normal("Claude"), core_live("Claude")):
        assert "Folgefragen beantwortest du sofort aus dem Kontext und den vorbereiteten Antworten" in core
        assert "in Arbeit bei X, Ergebnis ca. Y" in core
    from agent import solo
    monkeypatch.setattr(solo, "first_person", lambda: True)
    assert "Folgefragen beantwortest du sofort" in core_normal("Claude")
    monkeypatch.setattr(call_lang, "_current", "en")
    monkeypatch.setattr(solo, "first_person", lambda: False)
    for core in (core_normal("Claude"), core_live("Claude")):
        assert "Answer follow-up questions right away from the context and prepared answers" in core


# ---- Worker: Datenkanal (CLI WebRTC) ------------------------------------------------ #
def _pkt(payload: dict, op: str = M) -> SimpleNamespace:
    return SimpleNamespace(data=json.dumps(payload).encode(), participant=SimpleNamespace(identity=op))


@pytest.mark.asyncio
async def test_worker_status_activity_and_helper_meta_reach_delta(caplog):
    caplog.set_level(logging.DEBUG)
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _three_ops(agent)
    await h.on_status(_pkt({"doing": "baut Login", "open": ["Review"], "done": [],
                            "meta": {"doing": FULL, "open": [{"context": "Review durch Inhaber heute"}]}}))
    instr = agent.update_instructions.await_args.args[0]
    assert CTX.rstrip(".") in instr and "Review durch Inhaber heute" in instr
    assert "Antwort: Gering, nur Login betroffen" in instr
    clock.t += 30
    await h.on_activity(_pkt({"lines": ["07:35:10 Edit: Ende-zu-Ende-Test angelegt"],
                              "meta": [{"context": "E2E fuer den Ring", "faq": FAQ[:1]}]}))
    instr = agent.update_instructions.await_args.args[0]
    assert "E2E fuer den Ring" in instr and "Hintergrund je Protokollzeile" in instr
    clock.t += 30
    await h.on_status(_pkt({"doing": "Ring-Test", "open": [], "done": [], "sub": "Mac: A",
                            "meta": {"doing": {"context": "Helfer prueft den Ring", "faq": FAQ[2:]}}}))
    instr = agent.update_instructions.await_args.args[0]
    assert "Helfer prueft den Ring" in instr and "Antwort: Inhaber nach dem PR" in instr
    assert LABELS[M] in instr
    # Datenschutz: nichts davon im Log
    for secret in (CTX, "Review durch Inhaber", "E2E fuer den Ring", "Helfer prueft", "Wann fertig"):
        assert secret not in caplog.text


# ---- Entscheidungen ----------------------------------------------------------------- #
def test_decision_faq_stored_hidden_and_explained():
    b = Board()
    it, out, _ = b.apply("op1", "dev2", {"question": "Deploy?", "context": CTX, "faq": FAQ})
    assert it.faq == FAQ
    pub = it.public()
    assert pub["faq"] == FAQ and pub["context"] == CTX   # seit 21.10. aufklappbar (test_decision_page_details.py)
    blk = explain_block([it], en=False)
    assert "Frage: Wer reviewt? Antwort: Inhaber nach dem PR." in blk
    # ändern ersetzt, [] leert
    b.apply("op1", "dev2", {"id": it.id, "faq": FAQ[:1]})
    assert it.faq == FAQ[:1]
    b.apply("op1", "dev2", {"id": it.id, "faq": []})
    assert it.faq is None
    # Persistenz
    b2 = Board()
    b2.load_dict(json.loads(json.dumps(b.to_dict())))
    assert b2.items[it.id].question == "Deploy?"


@pytest.mark.parametrize("faq", [FAQ + [{"q": "4?", "a": "vier"}], [{"q": "Frage " * 41, "a": "a"}],
                                 [{"q": "nur frage"}], "kaputt"])
def test_decision_faq_invalid_is_422(faq):
    with pytest.raises(DecisionError) as e:
        Board().apply("op1", "dev2", {"question": "Deploy?", "faq": faq})
    assert e.value.status == 422


def test_explain_block_faq_counts_as_background():
    it, _, _ = Board().apply("op1", "dev2", {"question": "Deploy?", "faq": FAQ[:1]})
    assert "Kein Hintergrund" not in explain_block([it], en=False)


# ---- HTTP: Bridge, Relay-Helfer, Warnungen ------------------------------------------ #
def test_bridge_status_warns_without_context_and_faq(client):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    r = client.post("/api/bridge/status", headers=_h(j["session"]),
                    json={"doing": "baut Login", "open": ["Review"]})
    assert r.status_code == 200, r.text
    w = r.json()["warnings"]
    assert len(w) == 1 and "baut Login" in w[0] and "Review" in w[0] and "faq" in w[0]
    full = {"doing": "baut Login", "open": ["Review"], "meta": {"doing": FULL, "open": [FULL]}}
    r = client.post("/api/bridge/status", headers=_h(j["session"]), json=full)
    assert r.status_code == 200 and "warnings" not in r.json()
    topic, payload = FakeRoom.instances[-1].local_participant.published[-1]
    assert topic == "operator.status" and payload["meta"]["doing"]["context"] == CTX
    # leeres Board: keine Pflicht
    r = client.post("/api/bridge/status", headers=_h(j["session"]), json={"doing": ""})
    assert "warnings" not in r.json()
    # ungültig: 422 ohne Inhalte
    bad = {"doing": "x", "meta": {"doing": {"context": "geheim " * 300}}}
    r = client.post("/api/bridge/status", headers=_h(j["session"]), json=bad)
    assert r.status_code == 422 and "geheim" not in r.text


def test_bridge_decide_faq_and_warning(client, worker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    r = client.post("/api/bridge/decide", headers=_h(j["session"]), json={"question": "Deploy?"})
    assert r.status_code == 200, r.text
    assert "Deploy?" in r.json()["warnings"][0]
    r = client.post("/api/bridge/decide", headers=_h(j["session"]),
                    json={"question": "Merge?", "context": CTX, "faq": FAQ})
    one = r.json()
    assert one == {"ok": True, "id": one["id"], "number": 2, "rev": 1}
    assert worker.hub.board.items[one["id"]].faq == FAQ
    r = client.post("/api/bridge/decide", headers=_h(j["session"]),
                    json={"question": "Zu viel?", "faq": FAQ + FAQ[:1]})
    assert r.status_code == 422


def test_bridge_activity_meta_published_aligned(client):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    r = client.post("/api/bridge/activity", headers=_h(j["session"]),
                    json={"text": "Login Tests laufen", "context": CTX, "faq": FAQ[:2]})
    assert r.status_code == 200, r.text
    assert "warnings" not in r.json()            # Aktivität: keine Pflicht
    pubs = [p for t, p in FakeRoom.instances[-1].local_participant.published if t == "operator.activity"]
    payload = pubs[-1]
    i = next(k for k, ln in enumerate(payload["lines"]) if ln.endswith("Login Tests laufen"))
    assert payload["meta"][i] == {"context": CTX, "faq": FAQ[:2]}
    assert all(m == {} for k, m in enumerate(payload["meta"]) if k != i)


def _mint(c, j, label="Mac") -> str:  # noqa: ANN001
    r = c.post("/api/bridge/activity/relay-token", headers=_h(j["session"]), json={"label": label})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def test_relay_status_and_decide_carry_meta_and_warn(client, worker):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    r = client.post("/api/activity/relay/status", headers=_h(tok),
                    json={"from": "Produkt To-dos", "doing": "Ring-Test", "open": ["Review"],
                          "meta": {"doing": FULL}})
    assert r.status_code == 200, r.text
    assert "Review" in r.json()["warnings"][0] and "Ring-Test" not in r.json()["warnings"][0]
    topic, payload = FakeRoom.instances[-1].local_participant.published[-1]
    assert topic == "operator.status" and payload["sub"] == "Mac: Produkt To-dos"
    assert payload["meta"] == {"doing": FULL}
    r = client.post("/api/activity/relay/decide", headers=_h(tok),
                    json={"from": "Produkt To-dos", "question": "Deploy?", "context": CTX, "faq": FAQ})
    one = r.json()
    assert r.status_code == 200 and "warnings" not in one
    assert worker.hub.board.items[one["id"]].faq == FAQ
    r = client.post("/api/activity/relay", headers=_h(tok),
                    json={"from": "Produkt To-dos", "text": "prueft Ring", "context": "Helfer-Kontext"})
    assert r.status_code == 200, r.text
    pubs = [p for t, p in FakeRoom.instances[-1].local_participant.published if t == "operator.activity"]
    i = next(k for k, ln in enumerate(pubs[-1]["lines"]) if ln.endswith("prueft Ring"))
    assert pubs[-1]["meta"][i] == {"context": "Helfer-Kontext"}


# ---- MCP: Schema sachlich beschrieben ----------------------------------------------- #
def test_mcp_tools_take_the_new_fields():
    tools = {t.name: t for t in asyncio.run(mcp_server.build().list_tools())}
    props = {n: t.input_schema.get("properties", {}) for n, t in tools.items()}
    for name in ("status", "helper_status"):
        assert "meta" in props[name], name
    for name in ("decide", "helper_decide"):
        assert "faq" in props[name] and "context" in props[name], name
    for name in ("activity", "helper_activity"):
        assert "faq" in props[name] and "context" in props[name], name
    assert "warnings" in tools["status"].description and "warnings" in tools["decide"].description


def test_mcp_status_meta_reaches_the_room(live_server):  # noqa: F811
    from mcp import Client

    from .test_mcp_server import _data
    from .test_mcp_server import _join as mcp_join

    async def go():  # noqa: ANN202
        async with Client(f"{live_server}/mcp", mode="legacy") as c:
            h = (await mcp_join(c, greet=False))["session"]
            bare = _data(await c.call_tool("status", {"session": h, "doing": "baut"}))
            full = _data(await c.call_tool("status", {"session": h, "doing": "baut", "meta": {"doing": FULL}}))
            act = _data(await c.call_tool("activity", {"session": h, "text": "Tests laufen", "context": CTX}))
            return bare, full, act
    bare, full, act = asyncio.run(go())
    assert bare["warnings"] and "baut" in bare["warnings"][0]
    assert full == {"ok": True, "humans_present": 1}
    assert act["ok"]
    pub = FakeRoom.instances[-1].local_participant.published
    assert [p for t, p in pub if t == "operator.status"][-1]["meta"] == {"doing": FULL}


def test_decisions_hub_rpc_returns_warnings(client, worker):  # noqa: F811
    """CLI WebRTC: vh.decide direkt an den Worker, warnings im RPC-Ergebnis."""
    _join(client, name="dev2", identity="dev2-bridge")

    def rpc(body: dict) -> dict:
        return json.loads(asyncio.run(worker.rpc("dev2-bridge", decisions.RPC_METHOD, json.dumps(body))))
    out = rpc({"question": "Deploy?"})
    assert out["ok"] and "Deploy?" in out["warnings"][0]
    out = rpc({"question": "Merge?", "context": CTX, "faq": FAQ})
    assert out["ok"] and "warnings" not in out


# ---- Skill-Texte: Pflicht und listen guard, ausgelieferte Kopien byte-gleich -------- #
def test_skills_explain_context_faq_duty_and_listen_guard():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    pairs = (("skills/voicehook-join/SKILL.md", "web/agent/SKILL.md"),
             ("skills/voicehook-join/REFERENCE.md", "web/agent/REFERENCE.md"),
             ("skills/voicehook-join-mcp/SKILL.md", "web/agent/mcp/SKILL.md"))
    for src, served in pairs:
        text = (root / src).read_text(encoding="utf-8")
        assert text.encode() == (root / served).read_bytes(), src
        flat = " ".join(text.split())
        assert "listen guard" in flat.lower(), src
        assert "`warnings`" in flat and "faq" in flat and "mandatory" in flat.lower(), src
