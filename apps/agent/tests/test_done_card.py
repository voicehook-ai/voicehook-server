"""Kartentyp "Arbeit abgeschlossen" (Produktentscheidung 23.10.2026): decide mit card_type "done" legt eine
Abschlussmeldung aufs Decision Board, ohne Pflicht-Entscheidung. Nur "Gesehen" (abhaken), optional
eine Rückfrage mit Antwortfeld. Zählt nie als offene Entscheidung (Zähler, Delta-Runde, Grenzen),
Dedup je Absender und Titel, Abhaken-Ereignis mit Herkunft an den Absender; alle drei Wege
(REST /api/bridge/decide, Relay /api/activity/relay/decide, MCP decide/helper_decide).
Positivkontrolle: auf origin/main rot (card_type unbekannt, kein verdict seen)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from mcp import Client

from agent import awareness, bridge, decisions
from agent import lang as call_lang
from agent.decisions import Board, DecisionError

from .test_bridge import ROOM, _env, _h, _join, client, live_server  # noqa: F401  (Fixtures)
from .test_decide_bridge import _multi_agent_opt_out, worker  # noqa: F401  (Fixtures)
from .test_decisions import _PEERS, _hub, _rpc, _vote
from .test_mcp_server import _data, _invite_url

TITLE = "Die Anmeldung der Produkt ist repariert und live."
SUMMARY = "Der Fehler beim Login mit Google ist behoben. Tests laufen grün, der Fix ist ausgerollt."
EVID = [{"label": "Pull Request mit dem Login-Fix", "url": "https://github.com/x/y/pull/1"},
        {"label": "Alle Tests grün"}]


def _done(**kw) -> dict:
    return {"card_type": "done", "title": TITLE, "summary": SUMMARY, **kw}


def _board() -> Board:
    return Board(wall=lambda: 1_760_000_000.0)


# ---- Typ und Validierung ------------------------------------------------------------ #
def test_card_type_default_decision_and_unknown_is_422():
    b = _board()
    it, _, _ = b.apply("op", "dev2", {"question": "Soll ich das jetzt deployen?"})
    assert it.card_type == "decision" and it.state == "open" and "card_type" not in it.public()
    it2, _, _ = b.apply("op", "dev2", {"question": "Noch eine Frage dazu?", "card_type": "decision"})
    assert it2.card_type == "decision"
    for bad in ("info", "", "DONE", 3):
        with pytest.raises(DecisionError) as e:
            b.apply("op", "dev2", _done(card_type=bad))
        assert e.value.status == 422 and "card_type" in e.value.detail


@pytest.mark.parametrize("extra,detail", [
    ({"title": None}, "title: required"),
    ({"title": "   "}, "title: required"),
    ({"title": "x" * 161}, "title: max 160"),
    ({"title": "Fertig."}, "title: a whole sentence"),
    ({"title": "SE gate 519 95 ist jetzt fertig geworden."}, "digit chain"),
    ({"title": "PR #96 ist fertig gemerged."}, "'PR #96' without a description"),
    ({"summary": None}, "summary: required"),
    ({"summary": "x" * 601}, "summary: max 600"),
    ({"evidence": "link"}, "evidence: a list"),
    ({"evidence": [{"label": f"Beleg {i}"} for i in range(6)]}, "evidence: max 5"),
    ({"evidence": [{"url": "https://a.b"}]}, "evidence[0].label: required"),
    ({"evidence": [{"label": "Bild", "url": "javascript:alert(1)"}]}, "evidence[0].url"),
    ({"evidence": [{"label": "Bild", "url": "data:text/html,x"}]}, "evidence[0].url"),
    ({"evidence": ["nur Text"]}, "evidence[0]: {label, url?}"),
    ({"live": "ja"}, "live: true or false"),
    ({"ask": "Passt das so"}, "ask: one question ending with ?"),
    ({"ask": "x" * 158 + " ok?"}, "ask: max 160"),
    ({"question": "Soll ich?"}, "card_type done: no question"),
    ({"options": ["a", "b"]}, "card_type done: no question"),
    ({"recommend": 0}, "card_type done: no question"),
    ({"context": "Hintergrund"}, "card_type done: no question"),
])
def test_done_validation_is_422_never_cut(extra, detail):
    b = _board()
    req = {k: v for k, v in _done(**extra).items() if v is not None}
    with pytest.raises(DecisionError) as e:
        b.apply("op", "dev2", req)
    assert e.value.status == 422 and detail in e.value.detail, e.value.detail
    assert not b.items


def test_existing_decide_checks_unchanged():
    b = _board()
    with pytest.raises(DecisionError) as e:
        b.apply("op", "dev2", {"question": "x" * 161})
    assert "max 160 characters (got 161)" in e.value.detail
    with pytest.raises(DecisionError):
        b.apply("op", "dev2", {"question": "q", "options": ["nur eine"]})
    # Titelfelder an einer normalen Frage sind ein Fehler, keine stille Umdeutung
    with pytest.raises(DecisionError) as e:
        b.apply("op", "dev2", {"question": "Soll ich deployen?", "summary": "x"})
    assert "card_type" in e.value.detail


def test_done_card_fields_and_public(monkeypatch):
    monkeypatch.setattr(call_lang, "_current", "de")
    b = _board()
    it, out, _ = b.apply("op", "dev2", _done(evidence=EVID, live=True, ask="Soll ich die alte Anleitung löschen?"))
    assert out == {"id": it.id, "number": 1}
    assert it.card_type == "done" and it.state == "unseen" and it.question == TITLE
    p = it.public()
    assert p["card_type"] == "done" and p["q"] == TITLE and p["summary"] == SUMMARY
    assert p["evidence"] == EVID and p["live"] is True and p["ask"] == "Soll ich die alte Anleitung löschen?"
    assert p["options"] == ["Gesehen"] and p["state"] == "unseen"
    monkeypatch.setattr(call_lang, "_current", "en")
    assert it.public()["options"] == ["Seen"]
    row = it.listing("op", 1_760_000_100.0)
    assert row["card_type"] == "done" and row["summary"] == SUMMARY and row["options"] == ["Seen"]


def test_done_not_counted_as_open_and_not_in_explain():
    b = _board()
    for i in range(5):
        b.apply("op", "dev2", {"question": f"Frage Nummer {i} an dich?"})
    it, _, _ = b.apply("op", "dev2", _done())
    assert it not in b.open_items() and len(b.open_items()) == 5
    assert it in b.visible()
    assert TITLE not in decisions.explain_block(b.open_items(), en=False)
    assert not b.has_open_from("op2", None)
    b2 = _board()
    b2.apply("op2", "x", _done())
    assert not b2.has_open_from("op2", None) and not b2.open_listing("op2")


# ---- Dedup ---------------------------------------------------------------------------- #
def test_dedup_same_source_same_title_updates_unseen_card():
    b = _board()
    it, out, _ = b.apply("op", "dev2", _done(sender="Mac: SE"))
    again, out2, _ = b.apply("op", "dev2", _done(sender="Mac: SE", title="  die anmeldung der Produkt "
                                                                          "ist repariert   und live. ",
                                                 summary="Neuer Stand: auch Microsoft-Login geht.", live=True))
    assert again is it and out2["id"] == out["id"] and out2["number"] == 1 and len(b.items) == 1
    assert it.summary == "Neuer Stand: auch Microsoft-Login geht." and it.live is True
    other, _, _ = b.apply("op", "dev2", _done(sender="Mac: Docs"))           # anderer Absender: neue Karte
    main, _, _ = b.apply("op", "dev2", _done())                               # Haupt-Agent: eigene Quelle
    assert len({it.id, other.id, main.id}) == 3
    got, kind = b.seen(it.id, "h1", "Inhaber", "click")
    assert kind == "seen"
    fresh, _, _ = b.apply("op", "dev2", _done(sender="Mac: SE"))              # gesehen: neue Karte
    assert fresh.id != it.id and fresh.number == 4


def test_update_and_delete_by_id():
    b = _board()
    it, _, _ = b.apply("op", "dev2", _done())
    b.apply("op", "dev2", {"id": it.id, "card_type": "done", "summary": "Kürzer."})
    assert it.summary == "Kürzer." and it.question == TITLE
    with pytest.raises(DecisionError) as e:   # ändern ohne card_type: die Karte ist keine Frage
        b.apply("op", "dev2", {"id": it.id, "question": "Doch eine Frage?"})
    assert e.value.status == 422 and "card_type" in e.value.detail
    with pytest.raises(DecisionError) as e:
        b.apply("op2", "x", {"id": it.id, "delete": True})
    assert e.value.status == 403
    q, _, _ = b.apply("op", "dev2", {"question": "Eine echte Frage an dich?"})
    with pytest.raises(DecisionError) as e:
        b.apply("op", "dev2", {"id": q.id, "card_type": "done", "summary": "x"})
    assert e.value.status == 422
    assert b.apply("op", "dev2", {"id": it.id, "delete": True})[1]["deleted"]


# ---- Abhaken ---------------------------------------------------------------------------- #
def test_seen_only_verdict_and_reply_only_with_ask():
    b = _board()
    it, _, _ = b.apply("op", "dev2", _done())
    for v in ("yes", "no", "option", "other"):
        assert b.decide(it.id, v, 0, "h1", "Inhaber", "click", "x")[1] == "invalid"
    assert b.seen(it.id, "h1", "Inhaber", "click", text="Danke")[1] == "invalid"   # ohne ask keine Antwort
    got, kind = b.seen(it.id, "h1", "Inhaber", "click")
    assert kind == "seen" and got.state == "decided" and got.verdict == "seen" and got.locked
    assert b.seen(it.id, "h2", "Anna", "click")[1] == "taken"
    q, _, _ = b.apply("op", "dev2", {"question": "Soll ich deployen?"})
    assert b.seen(q.id, "h1", "Inhaber", "click")[1] == "invalid"            # Frage: kein Gesehen
    asked, _, _ = b.apply("op", "dev2", _done(title="Die Doku der Produkt ist neu geschrieben.",
                                              ask="Soll ich die alte Seite löschen?"))
    assert b.seen(asked.id, "h1", "Inhaber", "click", text="x" * 201)[1] == "invalid"
    got, kind = b.seen(asked.id, "h1", "Inhaber", "click", text="  ja,   bitte löschen ")
    assert kind == "seen" and got.answer == "ja, bitte löschen"


def test_hub_seen_event_with_origin_only_to_sender():
    async def go():
        # owner nur mit signiertem vh.owner=1 (Sicherheitsreview 11.11.): Inhaber trägt es hier
        peers = {k: (SimpleNamespace(**{**vars(v), "attributes": {**v.attributes, "vh.owner": "1"}})
                     if k == "inhaber" else v) for k, v in _PEERS.items()}
        hub, lp = _hub(*peers.values())

        def _vote(who, obj):  # noqa: ANN001, ANN202  wie test_decisions._vote, mit signiertem Inhaber
            return SimpleNamespace(participant=peers[who], data=json.dumps(obj).encode())
        a = await _rpc(hub, "dev2-bridge", _done(evidence=EVID, ask="Soll ich die alte Anleitung löschen?"))
        assert a == {"ok": True, "id": a["id"], "number": 1}      # keine warnings (kein context/faq nötig)
        up = [o["item"] for o, _ in lp.sent.topics(decisions.TOPIC_STATE) if o.get("op") == "upsert"]
        assert up[-1]["card_type"] == "done" and up[-1]["state"] == "unseen"
        lp.sent.clear()
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "yes"}))     # falscher Weg: nichts
        assert not lp.sent.topics(decisions.TOPIC_EVENT)
        await hub.on_vote(_vote("inhaber", {"id": a["id"], "verdict": "seen", "text": "Ja, weg damit."}))
        await hub.on_vote(_vote("anna", {"id": a["id"], "verdict": "seen"}))       # zu spät: kein zweites
        ev = lp.sent.topics(decisions.TOPIC_EVENT)
        assert len(ev) == 1 and ev[0][1] == ["dev2-bridge"]
        e = ev[0][0]
        assert {k: e[k] for k in ("type", "card_type", "id", "number", "verdict", "by", "title", "answer")} == {
            "type": "decision", "card_type": "done", "id": a["id"], "number": 1, "verdict": "seen",
            "by": "Inhaber", "title": TITLE, "answer": "Ja, weg damit."}
        assert (e["answered_by"], e["answered_via"], e["answered_by_label"], e["answered_role"]) == (
            "owner", "click", "", "owner")
        assert e["answered_owner_signed"] is True
        st = [o["item"] for o, _ in lp.sent.topics(decisions.TOPIC_STATE) if o.get("op") == "upsert"]
        assert st[-1]["state"] == "decided" and st[-1]["verdict"] == "seen" and st[-1]["locked"] is True
        # bridge macht daraus das next-Ereignis
        nxt = bridge.decision_event(e)
        assert nxt["verdict"] == "seen" and nxt["card_type"] == "done" and nxt["title"] == TITLE
        assert nxt["text"] == "Ja, weg damit." and nxt["answered_by"] == "owner" and nxt["answered_via"] == "click"
    asyncio.run(go())


def test_hub_guest_role_when_not_owner():
    async def go():
        hub, lp = _hub(*_PEERS.values())
        hub.voice_auth = lambda ident: (ident == "inhaber", "ok" if ident == "inhaber" else "gast")
        a = await _rpc(hub, "dev2-bridge", _done())
        await hub.on_vote(_vote("anna", {"id": a["id"], "verdict": "seen"}))
        e = lp.sent.topics(decisions.TOPIC_EVENT)[-1][0]
        assert e["answered_by"] == "guest" and e["answered_role"] == "guest" and "answer" not in e
    asyncio.run(go())


def test_voice_on_done_card_never_decides(monkeypatch):
    monkeypatch.setattr(call_lang, "_current", "de")

    async def go():
        hub, lp = _hub(*_PEERS.values())
        a = await _rpc(hub, "dev2-bridge", _done())
        s = hub.voice("Nummer eins Daumen hoch")
        assert s and "Abschlussmeldung" in s
        s2 = hub.answer(1, "yes", None, None, utterance="Nummer eins Daumen hoch", speaker="inhaber", utterance_age_s=1.0)
        assert "Abschlussmeldung" in s2
        await asyncio.sleep(0)
        assert hub.board.items[a["id"]].state == "unseen" and not lp.sent.topics(decisions.TOPIC_EVENT)
        assert hub.voice("Daumen hoch") is None       # keine offene Frage: normaler Turn
    asyncio.run(go())


def test_restore_keeps_done_cards():
    b = _board()
    it, _, _ = b.apply("op", "dev2", _done(evidence=EVID, live=False))
    b2 = _board()
    assert b2.load_dict(json.loads(json.dumps(b.to_dict()))) == 1
    got = b2.items[it.id]
    assert got.card_type == "done" and got.state == "unseen" and got.evidence == EVID and got.live is False


# ---- Delta liest sie als Information ------------------------------------------------------ #
def test_delta_reads_done_as_information(monkeypatch):
    monkeypatch.setattr(call_lang, "_current", "de")
    b = _board()
    b.apply("op", "dev2", {"question": "Soll ich heute noch deployen?"})
    it, _, _ = b.apply("op", "dev2", _done())
    ov = awareness.decisions_overview(b.visible(), lambda i: False, en=False)
    assert "Offen insgesamt: 1." in ov
    assert "Abschlussmeldung" in ov and "nur Information" in ov and TITLE.rstrip(".") in ov
    assert f"{TITLE.rstrip('.')}?" not in ov
    assert "Abschlussmeldung" in awareness.number_sentence(b.visible(), 2, en=False)
    b.seen(it.id, "h1", "Inhaber", "click")
    ov = awareness.decisions_overview(b.visible(), lambda i: False, en=False)
    assert "gesehen" in ov
    en = awareness.decisions_overview(b.visible(), lambda i: False, en=True)
    assert "seen" in en


# ---- alle drei Wege ------------------------------------------------------------------------ #
def _vote_seen(w, s, did, text=None):  # noqa: ANN001
    from types import SimpleNamespace

    d = {"id": did, "verdict": "seen"}
    if text:
        d["text"] = text
    pkt = SimpleNamespace(participant=w.humans["host-user"], data=json.dumps(d).encode())
    s.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(w.hub.on_vote(pkt)))


def test_rest_done_card_and_seen_event(client, worker):  # noqa: F811
    a = _join(client, name="dev2", identity="dev2-bridge")["session"]
    r = client.post("/api/bridge/decide", headers=_h(a), json=_done(evidence=EVID, live=True))
    assert r.status_code == 200, r.text
    one = r.json()
    assert one == {"ok": True, "id": one["id"], "number": 1}
    r = client.post("/api/bridge/decide", headers=_h(a), json=_done(card_type="info"))
    assert r.status_code == 422
    r = client.post("/api/bridge/decide", headers=_h(a), json=_done(summary="x" * 601))
    assert r.status_code == 422 and "summary: max 600" in r.json()["detail"]
    r = client.post("/api/bridge/decide", headers=_h(a), json=_done(evidence=[{"label": "x", "url": "javascript:1"}]))
    assert r.status_code == 422
    dup = client.post("/api/bridge/decide", headers=_h(a), json=_done(summary="Neu."))
    assert dup.json()["id"] == one["id"]
    s = bridge.REGISTRY.get(a)
    _vote_seen(worker, s, one["id"])
    n = client.get("/api/bridge/next?timeout=3", headers=_h(a)).json()
    assert {k: n.get(k) for k in ("type", "card_type", "id", "number", "verdict", "by", "answered_via")} == {
        "type": "decision", "card_type": "done", "id": one["id"], "number": 1, "verdict": "seen", "by": "Inhaber",
        "answered_via": "click"}
    assert "text" not in n


def test_relay_done_card_seen_goes_to_helper_inbox(client, worker):  # noqa: F811
    from .test_relay_decide_status import _mint

    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    r = client.post("/api/activity/relay/decide", headers=_h(tok),
                    json={"from": "Produkt To-dos", **_done(ask="Soll ich die alte Seite löschen?")})
    assert r.status_code == 200, r.text
    one = r.json()
    assert worker.hub.board.items[one["id"]].sender == "Mac: Produkt To-dos"
    s = bridge.REGISTRY.get(j["session"])
    _vote_seen(worker, s, one["id"], text="Ja, bitte.")
    got = []
    for _ in range(30):
        got = client.get("/api/activity/relay/next", headers=_h(tok),
                         params={"from": "Produkt To-dos", "timeout": 0.2}).json()["events"]
        if got:
            break
    assert got and got[0]["verdict"] == "seen" and got[0]["card_type"] == "done" and got[0]["text"] == "Ja, bitte."
    hd = s.helper_decision_event("Mac: Produkt To-dos", got[0])
    assert hd["question"] == TITLE and hd["card_type"] == "done"


def test_mcp_decide_and_helper_decide_take_done_cards(live_server, worker, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")
    monkeypatch.setattr(bridge, "DRAINING", False)
    url = f"{live_server}/mcp"

    async def go():
        async with Client(url, mode="legacy") as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            j = _data(await c.call_tool("join", {"invite_url": _invite_url(ROOM), "label": "dev2",
                                                 "model": "claude-opus-5-5"}))
            h = j["session"]
            made = _data(await c.call_tool("decide", {"session": h, "card_type": "done", "title": TITLE,
                                                      "summary": SUMMARY, "evidence": EVID, "live": True}))
            bad = _data(await c.call_tool("decide", {"session": h, "card_type": "done", "title": TITLE}))
            s = bridge.REGISTRY.get(h)
            _vote_seen(worker, s, made["id"])
            ev = _data(await c.call_tool("next", {"session": h, "timeout": 5}))
            cred = _data(await c.call_tool("helper_credential", {"session": h, "label": "Mac"}))
            hm = _data(await c.call_tool("helper_decide", {
                "credential": cred["token"], "helper_name": "Produkt Review", "card_type": "done",
                "title": "Das Review der Produkt ist abgeschlossen.", "summary": "Keine Befunde."}))
            return tools, made, bad, ev, hm
    tools, made, bad, ev, hm = asyncio.run(go())
    for name in ("decide", "helper_decide"):
        props = set(tools[name].input_schema["properties"])
        assert {"card_type", "title", "summary", "evidence", "live", "ask"} <= props, name
        assert "done" in tools[name].description
    assert made == {"id": made["id"], "number": 1}
    assert "422" in bad["_error"] and "summary: required" in bad["_error"]
    assert ev["type"] == "decision" and ev["verdict"] == "seen" and ev["card_type"] == "done"
    assert hm.get("number") == 2, hm
