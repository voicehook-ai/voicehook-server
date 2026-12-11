"""Karten von Helfer-Sessions (Produktentscheidung 21.10.2026, Live-Befund B): ein Helfer ohne eigenen Join
legt per Relay-Token Text, Code, Link oder ein Bild (Screenshot) in den Call, die Karte nennt
ihn als Absender. Gleiche Prüfung und Grenzen wie show, Bild nur als Daten, nie als URL.
Ein Bild ist erst ok, wenn eine Call-Seite es geladen hat (vh.card_ack, cards.AckWaiter);
sonst 409 mit Grund, nie ein falsches ok (Live-Befund A: CLI meldete ok, Inhaber sah nichts).
Positivkontrolle: auf origin/main rot (Route relay/show und cards.AckWaiter fehlen)."""

from __future__ import annotations

import asyncio
import base64
import threading

import pytest

from agent import bridge, cards
from agent import bridge_routes as br
from agent import helper_hub as helpers

from .test_bridge import FakePacket, FakePart, FakeRoom, _env, _h, _join, _wait, client  # noqa: F401
from .test_relay_decide_status import _mint

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200
B64 = base64.b64encode(PNG).decode()


@pytest.fixture(autouse=True)
def _iso(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)
    monkeypatch.setattr(bridge, "ACTIVITY_PUBLISH_S", 0)
    monkeypatch.setattr(helpers, "HUBS", helpers.Hubs())
    monkeypatch.setattr(helpers, "_room_ended", lambda room: None)
    monkeypatch.setattr(cards, "ACKS", cards.AckWaiter())
    monkeypatch.setattr(cards, "ACK_WAIT_S", 1.0)
    br._CARD_IMAGE_SENDS.clear()


def _cards(room) -> list[dict]:
    return [p for t, p in room.local_participant.published if t == cards.TOPIC]


def _ack(c, room, cid: str, ok: bool, who: str = "inhaber") -> None:
    def go() -> None:
        for h in room.handlers.get("data_received", []):
            h(FakePacket(cards.ACK_TOPIC, {"id": cid, "ok": ok}, who))
    c.portal.call(go)


def _post_bg(c, tok: str, body: dict) -> tuple[threading.Thread, list]:
    out: list = []
    th = threading.Thread(target=lambda: out.append(c.post("/api/activity/relay/show", headers=_h(tok), json=body)))
    th.start()
    return th, out


def test_text_card_with_helper_as_sender(client):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    r = client.post("/api/activity/relay/show", headers=_h(tok),
                    json={"from": "Scout", "kind": "code", "title": "Fix", "text": "git push"})
    assert r.status_code == 200, r.text
    assert r.json()["from"] == "Mac: Scout" and r.json()["kind"] == "code"
    card = _cards(FakeRoom.instances[-1])[-1]
    assert card["from"] == "Mac: Scout" and card["kind"] == "code" and card["text"] == "git push"


def test_same_checks_as_show_and_no_urls(client):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    bad = [{"from": "Scout", "kind": "image", "url": "https://evil.example/x.png"},   # fremde URL: Feld gibt es nicht
           {"from": "Scout", "kind": "image", "image": "https://evil.example/x.png"},
           {"from": "Scout", "kind": "image", "image": base64.b64encode(b"GIF89a....").decode()},
           {"from": "Scout", "kind": "image", "image": '<svg xmlns="http://www.w3.org/2000/svg"><script>x</script></svg>'},
           {"from": "Scout", "kind": "link", "text": "javascript:alert(1)"},
           {"from": "Scout", "kind": "text", "text": "x" * (cards.TEXT_MAX + 1)},
           {"from": "Scout", "kind": "text", "text": "ok", "panel": "board"},
           {"kind": "text", "text": "ohne from"}]
    for body in bad:
        assert client.post("/api/activity/relay/show", headers=_h(tok), json=body).status_code == 422, body
    big = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * (cards.RASTER_MAX + 1)).decode()
    assert client.post("/api/activity/relay/show", headers=_h(tok),
                       json={"from": "Scout", "kind": "image", "image": big}).status_code == 422
    assert client.post("/api/activity/relay/show", json={"from": "Scout", "text": "x"}).status_code == 401
    assert client.post("/api/activity/relay/show", headers=_h("x.y.z"),
                       json={"from": "Scout", "text": "x"}).status_code == 403
    assert _cards(FakeRoom.instances[-1]) == []


def test_image_without_human_is_409_never_ok(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(FakeRoom, "peers", [])
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    r = client.post("/api/activity/relay/show", headers=_h(tok), json={"from": "Scout", "kind": "image", "context": "Text im Bild", "image": B64})
    assert r.status_code == 409 and "no human" in r.json()["detail"]


def test_image_ok_only_after_page_loaded_it(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(FakeRoom, "peers", [FakePart("inhaber")])
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    room = FakeRoom.instances[-1]
    th, out = _post_bg(client, tok, {"from": "Scout", "kind": "image", "context": "Text im Bild", "title": "Shot", "image": B64})
    _wait(lambda: bool(_cards(room)))
    card = _cards(room)[-1]
    assert card["from"] == "Mac: Scout" and card["url"].startswith(f"/api/card/{j['room']}/{card['id']}?")
    assert cards.IMAGES.get(j["room"], card["id"]) == (PNG, "image/png")
    _ack(client, room, card["id"], True)
    th.join(5)
    assert out[0].status_code == 200 and out[0].json()["shown"] == 1
    # Seite konnte es nicht laden (Server neu gestartet): 409
    th, out = _post_bg(client, tok, {"from": "Scout", "kind": "image", "context": "Text im Bild", "image": B64})
    _wait(lambda: len(_cards(room)) == 2)
    _ack(client, room, _cards(room)[-1]["id"], False)
    th.join(5)
    assert out[0].status_code == 409 and "did not load" in out[0].json()["detail"]
    # keine Seite antwortet (alte Seite): 409 nach ACK_WAIT_S
    r = client.post("/api/activity/relay/show", headers=_h(tok), json={"from": "Scout", "kind": "image", "context": "Text im Bild", "image": B64})
    assert r.status_code == 409 and "no call page confirmed" in r.json()["detail"]


def test_image_rate_limit_per_helper(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(FakeRoom, "peers", [])
    monkeypatch.setattr(br, "CARD_IMAGE_LIMIT", 2)
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    codes = [client.post("/api/activity/relay/show", headers=_h(tok),
                         json={"from": "Scout", "kind": "image", "context": "Text im Bild", "image": B64}).status_code for _ in range(3)]
    assert codes == [409, 409, 429]
    other = client.post("/api/activity/relay/show", headers=_h(tok), json={"from": "Lab", "kind": "image", "context": "Text im Bild", "image": B64})
    assert other.status_code == 409   # eigenes Kontingent je Helfer


# CLI-Hub: Helfer-Karten legt seit 22.10. der Server selbst in den Raum (test_artifact_cards.py,
# server_card); die CLI muss nichts mehr bestätigen (alte CLI = 503 war Befund B).


def test_ack_waiter_counts_only_humans_and_returns_early():
    async def go():
        w = cards.AckWaiter()
        w.expect("a" * 16)
        loop = asyncio.get_running_loop()
        loop.call_later(0.05, w.note, {"id": "a" * 16, "ok": True}, "h1")
        loop.call_later(0.05, w.note, {"id": "a" * 16, "ok": True}, "fremd")
        loop.call_later(0.1, w.note, {"id": "a" * 16, "ok": False}, "h2")
        t0 = loop.time()
        got = await w.wait("a" * 16, {"h1", "h2"}, timeout=5.0, grace=3.0)
        none = await w.wait("b" * 16, {"h1"}, timeout=0.1)   # nie erwartet
        w.expect("c" * 16)
        empty = await w.wait("c" * 16, set(), timeout=5.0)    # kein Mensch: sofort
        return got, loop.time() - t0, none, empty
    (loaded, failed), took, none, empty = asyncio.run(go())
    assert loaded == {"h1"} and failed == {"h2"} and took < 1.0
    assert none == (set(), set()) and empty == (set(), set())
    assert cards.ack_result({"h1"}, {"h2"}, 2) == {"ok": True, "shown": 1, "not_loaded": 1}
    assert cards.ack_result(set(), set(), 0)["type"] == "no_human"
    assert cards.ack_result(set(), {"h"}, 1)["type"] == "not_shown"
