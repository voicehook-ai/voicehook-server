"""Artefakt-Karten und dauerhafte Bilder (Produktentscheidung 22.10.2026).

Diagnose "Bildkarten erscheinen teils nicht":
  A  Bilder lagen nur im Speicher von voicehook-http (cards.ImageStore): nach Deploy oder
     Neustart lieferte /api/card/<room>/<id> 404, die Seite zeigte "Bild nicht mehr verfügbar"
     (VH-E109), auch für Karten, die der Worker nach einem Reload wieder ausspielt.
  B  Helfer-Karten in einem Raum, dessen Haupt-Agent die CLI per WebRTC ist, reichte der Server an
     die CLI weiter (Pump kind card) und wartete auf ihr Ergebnis: alte oder beschäftigte CLI =
     503 "main agent did not confirm the card". Jetzt legt der Server sie selbst in den Raum
     (LiveKit SendData) und bestätigt sie selbst (Seite hat die Datei geholt).
Neu: Karten kind pdf, csv, md (Datei als base64 mit Name), Download per ?dl=1, Board-Anhänge.
Positivkontrolle: auf origin/main rot (Persistenz, FILE_KINDS, server_card, attach fehlen)."""

from __future__ import annotations

import base64
import threading

import pytest

from agent import bridge, callstate, cards
from agent import bridge_routes as br
from agent import helper_hub as helpers

from .test_bridge import FakeRoom, _env, _h, _join, _wait, client  # noqa: F401
from .test_helper_access import _cli_hub, _cli_jwt, _pump
from .test_relay_decide_status import _mint

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
CSV = b"name;wert\nAlpha;1\nBeta;2\n"
MD = b"# Bericht\n\n<script>window.__x=1</script>\n\n- eins\n- zwei\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


@pytest.fixture(autouse=True)
def _iso(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)
    monkeypatch.setattr(bridge, "ACTIVITY_PUBLISH_S", 0)
    monkeypatch.setattr(helpers, "HUBS", helpers.Hubs())
    monkeypatch.setattr(helpers, "_room_ended", lambda room: None)
    monkeypatch.setattr(cards, "ACKS", cards.AckWaiter())
    monkeypatch.setattr(cards, "FETCHES", cards.FetchWaiter())
    monkeypatch.setattr(cards, "IMAGES", cards.ImageStore())
    monkeypatch.setattr(cards, "ACK_WAIT_S", 1.0)
    br._CARD_IMAGE_SENDS.clear()


def _cards(room) -> list[dict]:
    return [p for t, p in room.local_participant.published if t == cards.TOPIC]


# ---- Prüfung -------------------------------------------------------------------------- #
def test_make_card_file_kinds_and_limits():
    c, blob, ctype = cards.make_card(seq=1, text=None, title="Bericht", kind="pdf", data=_b64(PDF),
                                     name="/home/x/shots/bericht.pdf")
    assert blob == PDF and ctype == "application/pdf"
    assert c["name"] == "bericht.pdf" and c["size"] == len(PDF) and c["kind"] == "pdf"
    c, _, ctype = cards.make_card(seq=1, text=None, title=None, kind="csv", data=_b64(CSV), name="t")
    assert ctype.startswith("text/csv") and c["name"] == "t.csv"
    c, _, _ = cards.make_card(seq=1, text=None, title=None, kind="md", data=_b64(MD), name="r.markdown")
    assert c["name"] == "r.markdown"
    bad = [dict(kind="pdf", data=_b64(b"not a pdf"), name="x.pdf"),
           dict(kind="pdf", name="x.pdf"),
           dict(kind="csv", data=_b64(b"\xff\xfe\x00bad"), name="x.csv"),
           dict(kind="md", data=_b64(b"   "), name="x.md"),
           dict(kind="pdf", image=_b64(PDF), name="x.pdf"),
           dict(kind="text", data=_b64(CSV), name="x.csv")]
    for kw in bad:
        with pytest.raises(ValueError):
            cards.make_card(seq=1, text="x" if kw["kind"] == "text" else None, title=None, **kw)
    big = _b64(b"%PDF-" + b"0" * cards.PDF_MAX)
    with pytest.raises(ValueError, match="10 MB"):
        cards.make_card(seq=1, text=None, title=None, kind="pdf", data=big, name="x.pdf")


# ---- A: dauerhaft je Raum ---------------------------------------------------------------- #
def test_image_survives_http_restart_and_ends_with_call(client, monkeypatch):  # noqa: F811
    j = _join(client)
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"kind": "image", "context": "Text im Bild", "image": _b64(PNG)})
    assert r.status_code == 200, r.text
    card = _cards(FakeRoom.instances[-1])[-1]
    assert client.get(card["url"]).status_code == 200
    monkeypatch.setattr(cards, "IMAGES", cards.ImageStore())   # neuer Prozess: Speicher leer
    g = client.get(card["url"])
    assert g.status_code == 200 and g.content == PNG, "Bild nach Neustart weg (VH-E109)"
    callstate.delete(j["room"])   # Call vorbei
    monkeypatch.setattr(cards, "IMAGES", cards.ImageStore())
    assert client.get(card["url"]).status_code == 404


def test_persist_off_keeps_memory_only(monkeypatch):
    monkeypatch.setenv("VH_BRIDGE_PERSIST", "0")
    st = cards.ImageStore()
    st.put("r1", "a" * 16, PNG, "image/png")
    assert st.get("r1", "a" * 16) == (PNG, "image/png")
    assert cards.ImageStore().get("r1", "a" * 16) is None


# ---- Datei-Karten über die Bridge (REST und MCP) -------------------------------------- #
def test_bridge_show_pdf_card_with_download(client):  # noqa: F811
    j = _join(client)
    r = client.post("/api/bridge/show", headers=_h(j["session"]),
                    json={"kind": "pdf", "title": "Bericht", "data": _b64(PDF), "name": "Bericht Q3.pdf"})
    assert r.status_code == 200, r.text
    card = _cards(FakeRoom.instances[-1])[-1]
    assert card["kind"] == "pdf" and card["name"] == "Bericht Q3.pdf" and card["size"] == len(PDF)
    assert card["mime"] == "application/pdf" and card["url"].startswith(f"/api/card/{j['room']}/{card['id']}?")
    assert "data" not in card
    g = client.get(card["url"])
    assert g.status_code == 200 and g.content == PDF and "sandbox" in g.headers["content-security-policy"]
    d = client.get(card["url"] + "&dl=1")
    assert d.status_code == 200 and d.headers["content-disposition"].startswith("attachment;")
    assert 'filename="Bericht Q3.pdf"' in d.headers["content-disposition"]
    # CSV/MD immer als Download (nie als Dokument im Browser), Inhalt bleibt Daten
    r = client.post("/api/bridge/show", headers=_h(j["session"]),
                    json={"kind": "md", "data": _b64(MD), "name": "bericht.md"})
    md = _cards(FakeRoom.instances[-1])[-1]
    g = client.get(md["url"])
    assert g.content == MD and g.headers["content-type"].startswith("text/markdown")
    assert g.headers["content-disposition"].startswith("attachment;")


def test_bridge_show_file_errors(client):  # noqa: F811
    j = _join(client)
    h = _h(j["session"])
    assert client.post("/api/bridge/show", headers=h,
                       json={"kind": "pdf", "data": _b64(b"hello"), "name": "x.pdf"}).status_code == 422
    big = _b64(b"x" * (cards.TEXTFILE_MAX + 1))
    r = client.post("/api/bridge/show", headers=h, json={"kind": "csv", "data": big, "name": "x.csv"})
    assert r.status_code == 413 and "2 MB" in r.json()["detail"]


# ---- CLI-Join: Upload über /api/card/file -------------------------------------------------- #
def test_cli_file_upload(client, monkeypatch):  # noqa: F811
    jwt = _cli_jwt(client, monkeypatch)
    r = client.post("/api/card/file", headers=_h(jwt), json={"kind": "csv", "name": "zahlen.csv", "data": _b64(CSV)})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["kind"] == "csv" and out["name"] == "zahlen.csv" and out["size"] == len(CSV)
    assert client.get(out["url"]).content == CSV
    assert client.post("/api/card/file", headers=_h(jwt),
                       json={"kind": "exe", "data": _b64(CSV)}).status_code == 422
    assert client.post("/api/card/file", json={"kind": "csv", "data": _b64(CSV)}).status_code == 401


# ---- B: Helfer-Karte im CLI-Raum, Server bestätigt selbst --------------------------------- #
def _send_data_capture(monkeypatch) -> list[tuple[str, str, dict]]:
    sent: list[tuple[str, str, dict]] = []

    def fake(room: str, topic: str, payload: dict) -> bool:
        sent.append((room, topic, payload))
        return True
    monkeypatch.setattr(br, "lk_send_data", fake)
    monkeypatch.setattr(br, "_room_humans", lambda room: 1)
    return sent


def test_cli_hub_helper_card_published_by_server_without_cli(client, monkeypatch):  # noqa: F811
    sent = _send_data_capture(monkeypatch)
    out, keys = _cli_hub(client, monkeypatch)
    res: list = []
    th = threading.Thread(target=lambda: res.append(client.post(
        "/api/activity/relay/show", headers=_h(out["token"]),
        json={"from": "Scout", "kind": "pdf", "title": "Bericht", "data": _b64(PDF), "name": "bericht.pdf"})))
    th.start()
    _wait(lambda: bool(sent))
    room, topic, pkt = sent[-1]
    assert topic == cards.TOPIC and pkt["via"] == "server" and pkt["from"] == "Mac: Scout"
    assert pkt["kind"] == "pdf" and pkt["name"] == "bericht.pdf"
    assert client.get(pkt["url"]).status_code == 200   # die Call-Seite holt die Datei
    th.join(5)
    assert res and res[0].status_code == 200, res and res[0].text
    assert res[0].json()["shown"] >= 1 and res[0].json()["name"] == "bericht.pdf"
    # die CLI (Pump) bekam nichts zu bestätigen
    assert [i for i in _pump(client, keys["pump"], 0) if i["kind"] == "card"] == []


def test_cli_hub_text_card_ok_without_cli_and_image_409_when_nobody_loads(client, monkeypatch):  # noqa: F811
    sent = _send_data_capture(monkeypatch)
    monkeypatch.setattr(helpers, "CARD_WAIT_S", 0.3)   # alte CLI würde nie antworten
    out, _keys = _cli_hub(client, monkeypatch)
    r = client.post("/api/activity/relay/show", headers=_h(out["token"]), json={"from": "Scout", "text": "Notiz"})
    assert r.status_code == 200 and sent[-1][2]["text"] == "Notiz"
    r = client.post("/api/activity/relay/show", headers=_h(out["token"]),
                    json={"from": "Scout", "kind": "image", "context": "Text im Bild", "image": _b64(PNG)})
    assert r.status_code == 409 and "no call page confirmed" in r.json()["detail"]
    assert len(r.headers["x-card-id"]) == 16   # Karte liegt im Call: id für status --attach


def test_cli_hub_send_failure_is_503(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(br, "lk_send_data", lambda room, topic, payload: False)
    out, _keys = _cli_hub(client, monkeypatch)
    r = client.post("/api/activity/relay/show", headers=_h(out["token"]), json={"from": "Scout", "text": "x"})
    assert r.status_code == 503


# ---- Board-Anhänge ---------------------------------------------------------------------- #
def test_relay_status_attach_links_cards(client):  # noqa: F811
    j = _join(client, name="dev2", identity="dev2-bridge")
    tok = _mint(client, j)
    room = FakeRoom.instances[-1]
    r = client.post("/api/bridge/show", headers=_h(j["session"]),
                    json={"kind": "pdf", "data": _b64(PDF), "name": "plan.pdf"})
    cid = r.json()["id"]
    r = client.post("/api/activity/relay/status", headers=_h(tok),
                    json={"from": "Scout", "doing": "Bericht fertig, siehe plan.pdf",
                          "attach": [{"id": cid, "name": "plan.pdf", "kind": "pdf"}]})
    assert r.status_code == 200, r.text
    st = [p for t, p in room.local_participant.published if t == "operator.status" and p.get("sub")][-1]
    assert st["attach"] == [{"id": cid, "name": "plan.pdf", "kind": "pdf"}]
    for bad in ([{"id": "0" * 16, "name": "x.pdf", "kind": "pdf"}],     # keine Karte dieses Calls
                [{"id": "nope", "kind": "pdf"}], "x",
                [{"id": cid, "name": "x", "kind": "pdf"}] * (cards.ATTACH_MAX + 1)):
        r = client.post("/api/activity/relay/status", headers=_h(tok),
                        json={"from": "Scout", "doing": "x", "attach": bad})
        assert r.status_code == 422, bad


def test_no_file_content_in_logs(client, caplog):  # noqa: F811
    import logging

    caplog.set_level(logging.DEBUG)
    j = _join(client)
    secret = b"name;geheim\nGEHEIM-WERT-4711;1\n"
    client.post("/api/bridge/show", headers=_h(j["session"]),
                json={"kind": "csv", "data": _b64(secret), "name": "geheim-name.csv"})
    logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "kind=csv" in logs and "GEHEIM-WERT-4711" not in logs and _b64(secret) not in logs
