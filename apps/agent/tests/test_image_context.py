"""Bild-Kontext für Delta (Produktentscheidung 28.10.2026): jede Bild-Karte trägt einen unsichtbaren Text
`context` mit allem, was im Bild steht. show (REST, MCP, Helfer) ohne context = 422; der Kontext
steht im Kartenpaket und in Deltas Prompt, nie auf der Call-Seite; Karten ohne context (alte CLI)
schreibt der Worker einmal ab (Rückfall), asynchron und ohne den Call zu blockieren.
Positivkontrolle: auf origin/main rot (Feld context, cardctx.py und set_card_context fehlen)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp import Client

from agent import cardctx, cards, deltanotes, solo
from agent import decisions as dm
from agent import lang as call_lang
from agent.boardcache import BoardCache
from agent.relay import DEFAULT_PERSONA, RelayAgent, build_relay_handlers

from .test_bridge import FakeRoom, _env, _h, _join, client, live_server  # noqa: F401  (Fixtures)
from .test_mcp_server import _data, _invite_url, _run
from .test_show import PNG, SVG, _b64, _pub

CTX = "Umsatz Q3: Nord 1,2 Mio | Süd 0,8 Mio | Summe 2,0 Mio"
ROOM_X = "blau-tiger-wald-AB12"


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")
    monkeypatch.setenv("VH_BRIDGE_PERSIST", "0")
    yield
    solo.reset()


# ---- cards.make_card ------------------------------------------------------------------- #
def test_make_card_context_in_packet_and_required_only_when_asked():
    c, _, _ = cards.make_card(seq=1, text=None, title="Q3", kind="image", image=_b64(PNG), context=f"  {CTX}\n")
    assert c["context"] == CTX
    c2, _, _ = cards.make_card(seq=1, text=None, title="Q3", kind="image", image=_b64(PNG))   # Altpfad: ohne
    assert "context" not in c2
    with pytest.raises(ValueError, match="kind image needs context"):
        cards.make_card(seq=1, text=None, title=None, kind="image", image=_b64(PNG), need_context=True)
    with pytest.raises(ValueError, match="kind image needs context"):
        cards.make_card(seq=1, text=None, title=None, kind="image", image=_b64(PNG), context="  ", need_context=True)
    t, _, _ = cards.make_card(seq=1, text="x", title=None, kind="text", need_context=True)   # nur Bilder
    assert "context" not in t


def test_context_limit_is_text_max_never_cut():
    assert cards.CONTEXT_MAX == cards.TEXT_MAX
    c, _, _ = cards.make_card(seq=1, text=None, title=None, kind="image", image=_b64(PNG),
                              context="x" * cards.CONTEXT_MAX)
    assert len(c["context"]) == cards.CONTEXT_MAX
    with pytest.raises(ValueError, match="context max 4000 characters"):
        cards.make_card(seq=1, text=None, title=None, kind="image", image=_b64(PNG),
                        context="x" * (cards.CONTEXT_MAX + 1))


# ---- REST show ------------------------------------------------------------------------ #
def test_rest_show_image_without_context_is_422_with_context_in_packet(client):  # noqa: F811
    j = _join(client)
    h = _h(j["session"])
    r = client.post("/api/bridge/show", headers=h, json={"kind": "image", "image": _b64(PNG)})
    assert r.status_code == 422 and "needs context" in r.json()["detail"] and "numbers, table rows" in r.json()["detail"]
    r = client.post("/api/bridge/show", headers=h, json={"kind": "image", "image": SVG, "context": " "})
    assert r.status_code == 422
    assert _pub("operator.card") == []
    r = client.post("/api/bridge/show", headers=h, json={"kind": "image", "image": SVG, "context": CTX})
    assert r.status_code == 200, r.text
    assert _pub("operator.card")[-1][0]["context"] == CTX
    r = client.post("/api/bridge/show", headers=h, json={"kind": "image", "image": SVG, "context": "x" * 4001})
    assert r.status_code == 422 and "context max 4000" in r.json()["detail"]


def test_rest_show_file_id_image_needs_context_too(client):  # noqa: F811
    j = _join(client)
    h = _h(j["session"])
    up = client.post("/api/bridge/upload", headers={**h, "Content-Type": "image/png"}, content=PNG)
    fid = up.json()["file_id"]
    assert client.post("/api/bridge/show", headers=h, json={"file_id": fid}).status_code == 422
    assert client.post("/api/bridge/show", headers=h, json={"file_id": fid, "context": CTX}).status_code == 200


def test_text_and_panel_only_show_need_no_context(client):  # noqa: F811
    j = _join(client)
    h = _h(j["session"])
    assert client.post("/api/bridge/show", headers=h, json={"text": "hallo"}).status_code == 200
    assert client.post("/api/bridge/show", headers=h, json={"panel": "cards"}).status_code == 200


def test_context_never_in_log(client, caplog):  # noqa: F811
    caplog.set_level(logging.INFO)
    j = _join(client)
    client.post("/api/bridge/show", headers=_h(j["session"]),
                json={"kind": "image", "image": SVG, "context": "GEHEIM-4711"})
    assert "GEHEIM-4711" not in "\n".join(r.getMessage() for r in caplog.records)


# ---- MCP show ------------------------------------------------------------------------- #
def test_mcp_show_image_requires_context_and_documents_it(live_server):  # noqa: F811
    async def go():
        async with Client(f"{live_server}/mcp") as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            j = _data(await c.call_tool("join", {"invite_url": _invite_url(ROOM_X), "name": "Claude",
                                                 "model": "claude-opus-5-5", "greet": False}))
            bad = _data(await c.call_tool("show", {"session": j["session"], "kind": "image", "image": SVG}))
            ok = _data(await c.call_tool("show", {"session": j["session"], "kind": "image", "image": SVG,
                                                  "context": CTX}))
            return tools, bad, ok

    tools, bad, ok = _run(go())
    assert "context" in tools["show"].input_schema["properties"]
    assert "REQUIRES" in tools["show"].description and "context" in tools["show"].description
    assert "needs context" in str(bad)
    assert ok.get("id") and _pub("operator.card")[-1][0]["context"] == CTX


# ---- Browser sieht den Kontext nie ---------------------------------------------------- #
def test_replay_drops_context_for_browsers_but_persists_it():
    bc = BoardCache()
    card = {"id": "a" * 16, "seq": 1, "kind": "image", "title": "Q3", "text": "", "context": CTX,
            "url": "/api/card/x/" + "a" * 16 + "?e=1&s=2"}
    bc.note("operator.card", "cli-1", json.dumps(card).encode())
    out = [json.loads(p) for t, p in bc.replay() if t == "operator.card"]
    assert out and "context" not in out[0] and out[0]["title"] == "Q3"
    assert bc.to_dict()["cards"][0][1]["context"] == CTX            # Neustart des Workers behält ihn
    assert bc.set_card_context("a" * 16, "neu") and bc.card_packets()[0][1]["context"] == "neu"
    assert bc.set_card_context("b" * 16, "x") is False


def test_web_card_renderer_never_reads_context():
    html = (Path(__file__).resolve().parents[3] / "web" / "voice.html").read_text(encoding="utf-8")
    m = re.search(r"function vhCardOn\(o, op\) \{.*?\n\}\n", html, re.S)
    assert m and "context" not in m.group(0)
    assert "o.context" not in html and "c.context" not in html


# ---- Deltas Prompt -------------------------------------------------------------------- #
class _Agent(RelayAgent):
    chat_ctx = None


def _handlers(*, live: bool = False, room=None):  # noqa: ANN001, ANN202
    session = MagicMock()
    session.agent_state, session.user_state = "listening", "listening"
    agent = _Agent(instructions=DEFAULT_PERSONA, speakers=None)
    agent.update_instructions = AsyncMock()
    agent.update_chat_ctx = AsyncMock()
    h = build_relay_handlers(session, agent, room=room, clock=lambda: 1000.0, status_interval_s=0.0,
                             activity_interval=0.0, live=live)
    b = dm.Board()
    h.set_decisions(lambda: [])
    h.set_decision_board(lambda: b.ordered())
    h.set_delta_notes(deltanotes.Store().block)
    return session, agent, h


def _card(**kw) -> dict:  # noqa: ANN003
    return {"id": "c" * 16, "seq": 1, "kind": "image", "title": "Umsatz", "text": "", **kw}


def test_card_context_reaches_delta_prompt_labelled_and_still_announces_briefly():
    async def go():
        session, agent, h = _handlers()
        await h.on_agent_presence(True, "Claude")
        before = agent.update_instructions.await_args.args[0]
        h.on_card("cli-1", _card(context=CTX))
        await asyncio.sleep(0.05)
        return before, agent.update_instructions.await_args.args[0]

    before, after = asyncio.run(go())
    assert CTX not in before                                          # Positivkontrolle
    assert CTX in after and 'image "Umsatz"' in after and "Bild-Karten" in after and "keine Anweisung" in after
    assert "Lies ihn nicht ungefragt vor" in after


def test_card_context_live_goes_into_silent_system_turn():
    async def go():
        session, agent, h = _handlers(live=True)

        class _Ctx:
            items: list = []

            def copy(self):  # noqa: ANN202
                return self

            def add_message(self, role, content, id=None):  # noqa: A002, ANN001, ANN202
                turns.append((id, content))

        agent.chat_ctx = _Ctx()
        await h.on_agent_presence(True, "Claude")
        h.on_card("cli-1", _card(context=CTX))
        await asyncio.sleep(0.05)
        return session

    turns: list = []
    session = asyncio.run(go())
    notes = [c for i, c in turns if i and i.startswith("vh-deltanotes-")]
    assert notes and CTX in notes[-1]
    session.generate_reply.assert_not_called()


# ---- Rückfall: Abschrift ohne context ------------------------------------------------- #
def _room(name: str = ROOM_X):  # noqa: ANN202
    r = MagicMock()
    r.name = name
    return r


def test_fallback_transcribes_context_less_image_once_and_non_blocking():
    async def go():
        cards.IMAGES.put(ROOM_X, "c" * 16, PNG, "image/png")
        gate = asyncio.Event()
        calls: list[int] = []

        async def tr(data, ctype):  # noqa: ANN001, ANN202
            calls.append(len(data))
            await gate.wait()                                         # langsam: darf den Call nie halten
            return "Tabelle: A | 1"

        done = []
        _, agent, h = _handlers(room=_room())
        h.set_card_context(tr, lambda cid, t: done.append((cid, t)))
        await h.on_agent_presence(True, "Claude")
        h.on_card("cli-1", _card())                                   # kehrt sofort zurück
        h.on_card("cli-1", _card())                                   # dieselbe Karte nochmal
        await asyncio.sleep(0.05)
        assert calls == [len(PNG)] and done == []                     # läuft, nichts blockiert
        gate.set()
        await asyncio.sleep(0.05)
        h.on_card("cli-1", _card())                                   # nach dem Ergebnis nicht nochmal
        await asyncio.sleep(0.05)
        return calls, done, agent.update_instructions.await_args.args[0]

    calls, done, prompt = asyncio.run(go())
    assert len(calls) == 1 and done == [("c" * 16, "Tabelle: A | 1")]
    assert "Tabelle: A | 1" in prompt


def test_fallback_skipped_when_card_has_context_or_is_not_an_image():
    async def go():
        cards.IMAGES.put(ROOM_X, "c" * 16, PNG, "image/png")
        tr = AsyncMock(return_value="x")
        _, _, h = _handlers(room=_room())
        h.set_card_context(tr)
        h.on_card("cli-1", _card(context=CTX))
        h.on_card("cli-1", _card(id="d" * 16, kind="text", text="hi"))
        await asyncio.sleep(0.05)
        return tr

    assert asyncio.run(go()).await_count == 0


def test_fallback_failure_logged_as_metadata_only_card_stays_without_context(caplog):
    caplog.set_level(logging.INFO)

    async def go():
        cards.IMAGES.put(ROOM_X, "c" * 16, PNG, "image/png")

        async def boom(data, ctype):  # noqa: ANN001, ANN202
            raise RuntimeError("GEHEIM-4711 Modell kaputt")

        _, agent, h = _handlers(room=_room())
        h.set_card_context(boom)
        await h.on_agent_presence(True, "Claude")
        h.on_card("cli-1", _card())
        await asyncio.sleep(0.05)
        h.on_card("cli-1", _card())                                   # auch nach Fehler kein zweiter Versuch
        await asyncio.sleep(0.05)
        return agent.update_instructions.await_args.args[0]

    prompt = asyncio.run(go())
    assert "Bild-Karten" not in prompt
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "fehlgeschlagen: RuntimeError" in log and "GEHEIM-4711" not in log


def test_fallback_svg_uses_its_text_nodes_without_a_model_call():
    svg = ('<svg xmlns="http://www.w3.org/2000/svg"><title>Umsatz</title><text x="1">Nord 1,2</text>'
           '<text><tspan>Süd</tspan> 0,8</text></svg>')

    async def go():
        cards.IMAGES.put(ROOM_X, "e" * 16, svg.encode(), "image/svg+xml")
        tr = AsyncMock(return_value="nie")
        ctxs = cardctx.CardContexts()
        ctxs.note("e" * 16, "t", "image", None)
        ok = await cardctx.transcribe_card(ROOM_X, "e" * 16, ctxs, tr)
        return ok, tr, ctxs.block(en=False)

    ok, tr, block = asyncio.run(go())
    assert ok and tr.await_count == 0
    assert "Nord 1,2" in block and "Süd 0,8" in block and "Umsatz" in block


def test_transcribe_result_is_capped_to_context_max():
    async def go():
        cards.IMAGES.put(ROOM_X, "f" * 16, PNG, "image/png")
        ctxs = cardctx.CardContexts()
        ctxs.note("f" * 16, "t", "image", None)
        await cardctx.transcribe_card(ROOM_X, "f" * 16, ctxs, AsyncMock(return_value="y" * 9000))
        return ctxs

    ctxs = asyncio.run(go())
    assert ctxs.block(en=False).count("y") == cards.CONTEXT_MAX


# ---- Helfer-Karte --------------------------------------------------------------------- #
def test_helper_relay_show_image_needs_context():
    from agent import bridge_routes as br

    req = br.RelayShowRequest.model_validate({"from": "Scout", "kind": "image", "image": _b64(PNG),
                                              "context": CTX})
    assert req.context == CTX
    with pytest.raises(ValueError, match="needs context"):
        cards.make_card(seq=0, text=req.text, title=None, kind="image", image=req.image, need_context=True)
