"""show (Produktentscheidung 10.10.2026): Karten in die Call-Seite, nie vorgelesen. Grenzen, Sicherheit
(XSS bleibt Text, javascript:/data: abgelehnt, Bilder per Magic Bytes, raumgebundene URL mit
sandbox-CSP), Panels über delta.ui, Wiederholung der letzten 20 Karten, kein Inhalt im Log.
REST (/api/bridge/show) und MCP (/mcp); LiveKit gemockt wie test_bridge."""

from __future__ import annotations

import base64
import json
import logging
import re
import time

import pytest
from mcp import Client

from agent import bridge, cards
from agent.boardcache import BoardCache

from .test_bridge import (  # noqa: F401  (_env ist autouse, client/live_server Fixtures)
    ROOM,
    FakeRoom,
    _env,
    _h,
    _join,
    client,
    live_server,
)
from .test_mcp_server import _data, _invite_url, _run

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 64
SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>'
SECRET_TEXT = "geheimer-kartentext-4711"


def _pub(topic: str) -> list[tuple[dict, list | None]]:
    loc = FakeRoom.instances[-1].local_participant
    return [(p, d) for (t, p), d in zip(loc.published, loc.dest, strict=True) if t == topic]


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


# ----- cards.make_card: Grenzen und Sicherheit -----------------------------------------

def test_limits_text_title_never_cut():
    c, _, _ = cards.make_card(seq=1, text="x" * cards.TEXT_MAX, title="t" * cards.TITLE_MAX, kind="text")
    assert len(c["text"]) == cards.TEXT_MAX and len(c["title"]) == cards.TITLE_MAX
    with pytest.raises(ValueError, match="text max 4000 characters"):
        cards.make_card(seq=1, text="x" * (cards.TEXT_MAX + 1), title=None, kind="text")
    with pytest.raises(ValueError, match="title max 80 characters"):
        cards.make_card(seq=1, text="x", title="t" * 81, kind="text")
    with pytest.raises(ValueError, match="kind must be one of"):
        cards.make_card(seq=1, text="x", title=None, kind="html")
    with pytest.raises(ValueError, match="text is empty"):
        cards.make_card(seq=1, text="  ", title=None, kind="code")


def test_packet_byte_limit_for_4_byte_characters():
    """4000 Emojis = 16 KB UTF-8: über dem LiveKit-Paket -> 422 statt still kürzen."""
    with pytest.raises(ValueError, match="card too large"):
        cards.make_card(seq=1, text="🔨" * 4000, title=None, kind="text")


def test_xss_payload_stays_text_and_code_keeps_layout():
    xss = '<img src=x onerror="alert(1)"><script>alert(2)</script>'
    c, _, _ = cards.make_card(seq=1, text=xss, title="<b>t</b>", kind="text")
    assert c["text"] == xss and c["title"] == "<b>t</b>"   # unverändert: der Browser setzt textContent
    code = "def f():\n\treturn 1\n"
    c, _, _ = cards.make_card(seq=2, text=code, title=None, kind="code")
    assert c["text"] == code


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,<b>x</b>", "JaVaScRiPt:alert(1)",
                                 "ftp://x.org/f", "https://", "https://a.org/x y", "//evil.org"])
def test_link_only_http_https(url):
    with pytest.raises(ValueError, match="link must be one http"):
        cards.make_card(seq=1, text=url, title=None, kind="link")


def test_link_ok():
    c, _, _ = cards.make_card(seq=1, text=" https://voicehook.ai/docs/mcp?x=1#y ", title=None, kind="link")
    assert c["text"] == "https://voicehook.ai/docs/mcp?x=1#y"


@pytest.mark.parametrize(("raw", "ctype"), [(_b64(PNG), "image/png"), (_b64(JPEG), "image/jpeg"),
                                            (_b64(WEBP), "image/webp"), (SVG, "image/svg+xml")])
def test_image_magic_bytes(raw, ctype):
    c, blob, ct = cards.make_card(seq=1, text=None, title="Bild", kind="image", image=raw)
    assert ct == ctype and blob and c["kind"] == "image"


@pytest.mark.parametrize(("raw", "msg"), [
    (_b64(b"GIF89a" + b"\x00" * 10), "png, jpeg, webp"),
    (_b64(b"<html><svg onload=alert(1)>"), "png, jpeg, webp"),  # base64 ohne SVG-Kopf: kein Bild
    ("<html><script>alert(1)</script></html>", "<svg> document"),
    ("not base64 !!", "base64 has an invalid character"),  # 21.10.: Grund statt Sammeltext
    ("<svg>" + "x" * cards.SVG_MAX + "</svg>", "svg max 300 KB"),
    (_b64(b"\x89PNG\r\n\x1a\n" + b"\x00" * cards.RASTER_MAX), "image max 1024 KB"),
])
def test_image_rejected(raw, msg):
    with pytest.raises(ValueError, match=re.escape(msg)):
        cards.make_card(seq=1, text=None, title=None, kind="image", image=raw)


def test_svg_as_base64_is_svg_like_text():
    """Bild aus einer Datei (base64 < plan.svg, curl-Quickstart): SVG als base64 wird wie SVG-
    Text behandelt (image/svg+xml, gleiche 300-KB-Grenze, ausgeliefert mit sandbox-CSP)."""
    card, blob, ctype = cards.make_card(seq=1, text=None, title=None, kind="image",
                                        image=_b64(SVG.encode()))
    assert ctype == "image/svg+xml" and blob == SVG.encode()
    with pytest.raises(ValueError, match="no on\\* event attributes"):
        cards.make_card(seq=1, text=None, title=None, kind="image", image=_b64(b"<svg onload=alert(1)>"))


@pytest.mark.parametrize("bad, what", [
    ('<svg><script>alert(1)</script></svg>', "no <script>"),
    ('<svg><foreignObject><div>x</div></foreignObject></svg>', "no <foreignObject>"),
    ('<svg><rect onclick="x()"/></svg>', "no on* event attributes"),
    ('<svg><image href="https://evil.example/x.png"/></svg>', "nothing external"),
    ('<svg><use xlink:href="http://evil.example/a.svg#x"/></svg>', "nothing external"),
    ('<svg><rect style="fill:url(https://evil.example/p)"/></svg>', "nothing external"),
    ("<svg><rect style=\"fill:url( ' https://evil.example/p' )\"/></svg>", "nothing external"),
    ('<svg><image href=" https://evil.example/x.png"/></svg>', "nothing external"),
    ('<svg><style>@import "x.css";</style></svg>', "no @import"),
    ('<svg><!ENTITY a "b"><text>&a;</text></svg>', "no entities"),
    ('<svg><a href="javascript:alert(1)"><text>x</text></a></svg>', "no javascript:"),
])
def test_svg_must_be_a_plain_drawing(bad, what):
    with pytest.raises(ValueError, match=re.escape(what)):
        cards.sniff_image(bad)


def test_full_diagram_svg_accepted():
    """19.10.: volle Diagramme (Swimlanes mit Pfeilen, Markern, Verläufen, internen Verweisen)."""
    lanes = "".join(f'<rect x="0" y="{i * 150}" width="1600" height="150" fill="url(#g)"/>'
                    f'<text x="20" y="{i * 150 + 80}" font-size="28">Lane {i}</text>' for i in range(4))
    steps = "".join(f'<rect x="{200 + j * 300}" y="{(j % 4) * 150 + 40}" width="220" height="70" rx="12"/>'
                    f'<path d="M{420 + j * 300},{(j % 4) * 150 + 75} L{500 + j * 300},{((j + 1) % 4) * 150 + 75}" '
                    f'marker-end="url(#arr)" stroke="#333"/>' for j in range(5))
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
           'viewBox="0 0 1600 600"><defs><linearGradient id="g"><stop offset="0" stop-color="#eef"/>'
           '</linearGradient><marker id="arr" markerWidth="10" markerHeight="10"><path d="M0,0 L10,5 L0,10z"/>'
           f'</marker></defs>{lanes}{steps}<use href="#arr"/><use xlink:href="#arr"/>'
           '<image href="data:image/png;base64,iVBORw0KGgo=" width="1" height="1"/></svg>')
    data, ctype = cards.sniff_image(svg)
    assert ctype == "image/svg+xml" and data == svg.encode()
    assert cards.SVG_MAX == 300 * 1024


def test_skill_example_svgs_are_accepted():
    """Die Beispiel-SVGs im Skill bestehen die eigene Prüfung."""
    from pathlib import Path  # noqa: PLC0415

    text = (Path(__file__).resolve().parents[3] / "skills" / "voicehook-join-mcp" / "SKILL.md").read_text()
    svgs = re.findall(r"```svg\n(.*?)\n```", text, re.S)
    assert len(svgs) == 3
    for s in svgs:
        _, _, ct = cards.make_card(seq=1, text=None, title=None, kind="image", image=s)
        assert ct == "image/svg+xml"


# ----- REST /api/bridge/show --------------------------------------------------------

def test_show_text_is_preview_only_cards_panel_opens_for_humans(client):  # noqa: F811
    j = _join(client)
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"text": "Hallo\nWelt", "title": "Notiz"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] and out["seq"] == 1 and re.fullmatch(r"[0-9a-f]{16}", out["id"]) and "panel" not in out
    (card, dest), = _pub("operator.card")
    assert card["kind"] == "text" and card["title"] == "Notiz" and card["text"] == "Hallo\nWelt" and dest is None
    assert not _pub("delta.ui")   # nur Vorschau; Großansicht erst mit panel cards (10.10.)
    client.post("/api/bridge/show", headers=_h(j["session"]), json={"text": "groß", "panel": "cards"})
    (ui, udest), = _pub("delta.ui")
    assert ui == {"panel": "cards", "open": True, "via": "agent"} and udest == ["host-user"]


def test_show_panel_alone_and_none_and_explicit_panel(client):  # noqa: F811
    j = _join(client)
    h = _h(j["session"])
    assert client.post("/api/bridge/show", headers=h, json={"panel": "board"}).json() == {"ok": True, "panel": "board"}
    assert client.post("/api/bridge/show", headers=h, json={"panel": "none"}).status_code == 200
    ui = [p for p, _ in _pub("delta.ui")]
    assert ui == [{"panel": "board", "open": True, "via": "agent"},
                  {"panel": "board", "open": False, "via": "agent"}, {"panel": "log", "open": False, "via": "agent"},
                  {"panel": "cards", "open": False, "via": "agent"},
                  {"panel": "decisions", "open": False, "via": "agent"}]   # Decision Board (#270)
    # Inhalt mit panel none: Karte ja, Ansicht nicht öffnen
    client.post("/api/bridge/show", headers=h, json={"text": "leise", "panel": "none"})
    assert _pub("operator.card")[-1][0]["text"] == "leise"
    assert [p["open"] for p, _ in _pub("delta.ui")][-4:] == [False, False, False, False]


def test_show_large_opens_cards_big_with_this_card(client):  # noqa: F811
    """19.10.: large -> delta.ui {panel: cards, open, large, id}; ohne panel = cards."""
    j = _join(client)
    h = _h(j["session"])
    r = client.post("/api/bridge/show", headers=h, json={"kind": "image", "context": "Text im Bild", "image": SVG, "large": True}).json()
    assert r["ok"] and r["panel"] == "cards" and r["large"] is True
    ui = [p for p, _ in _pub("delta.ui")]
    assert ui[-1] == {"panel": "cards", "open": True, "via": "agent", "large": True, "id": r["id"]}
    assert client.post("/api/bridge/show", headers=h, json={"panel": "cards", "large": True}).status_code == 200
    assert [p for p, _ in _pub("delta.ui")][-1] == {"panel": "cards", "open": True, "via": "agent", "large": True}
    bad = client.post("/api/bridge/show", headers=h, json={"text": "x", "panel": "board", "large": True})
    assert bad.status_code == 422 and "large only with panel cards" in bad.text


@pytest.mark.parametrize(("body", "detail"), [
    ({}, "nothing to show"),
    ({"panel": "everything"}, "panel must be one of"),
    ({"text": "javascript:alert(1)", "kind": "link"}, "link must be one http"),
    ({"text": "x" * 4001}, "text max 4000"),
    ({"text": "x", "title": "t" * 81}, "title max 80"),
    ({"kind": "image", "image": "<html></html>"}, "<svg> document"),
])
def test_show_rejects_with_422(client, body, detail):  # noqa: F811
    j = _join(client)
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json=body)
    assert r.status_code == 422 and detail in r.json()["detail"], r.text
    assert not _pub("operator.card")


def test_show_image_url_room_bound_with_sandbox_headers(client):  # noqa: F811
    j = _join(client)
    r = client.post("/api/bridge/show", headers=_h(j["session"]),
                    json={"kind": "image", "context": "Text im Bild", "title": "Ablauf", "image": SVG.replace("/>", "/><script>alert(1)</script>")})
    assert r.status_code == 422 and "no <script>" in r.text   # 19.10.: Skript klar abgelehnt
    assert not _pub("operator.card")
    r = client.post("/api/bridge/show", headers=_h(j["session"]),
                    json={"kind": "image", "context": "Text im Bild", "title": "Ablauf", "image": SVG})
    assert r.status_code == 200, r.text
    (card, _), = _pub("operator.card")
    url = card["url"]
    assert url.startswith(f"/api/card/{ROOM}/{card['id']}?e=") and card["mime"] == "image/svg+xml"
    assert "image" not in card and "<svg" not in json.dumps(card)   # Bytes nie im Datenkanal
    g = client.get(url)
    assert g.status_code == 200 and g.content.startswith(b"<svg")
    assert g.headers["content-type"].startswith("image/svg+xml")
    assert g.headers["content-security-policy"].startswith("sandbox")
    assert g.headers["x-content-type-options"] == "nosniff"
    # anderer Raum mit derselben Signatur, falsche Signatur, abgelaufen: 403
    other = url.replace(f"/api/card/{ROOM}/", "/api/card/fremder-raum-XY12/")
    assert client.get(other).status_code == 403
    assert client.get(re.sub(r"s=[0-9a-f]+", "s=" + "0" * 32, url)).status_code == 403
    exp = int(time.time()) - 5
    old = f"/api/card/{ROOM}/{card['id']}?e={exp}&s={cards.sign(ROOM, card['id'], exp)}"
    assert client.get(old).status_code == 403
    # gültige Signatur, aber Bild weg (anderer Prozess, abgelaufen): 404
    gone = "0123456789abcdef"
    e2 = int(time.time()) + 60
    assert client.get(f"/api/card/{ROOM}/{gone}?e={e2}&s={cards.sign(ROOM, gone, e2)}").status_code == 404


def test_show_raster_image(client):  # noqa: F811
    j = _join(client)
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"kind": "image", "context": "Text im Bild", "image": _b64(PNG)})
    assert r.status_code == 200
    g = client.get(_pub("operator.card")[-1][0]["url"])
    assert g.status_code == 200 and g.content == PNG and g.headers["content-type"] == "image/png"


def test_image_store_keeps_room_files_max_per_room():
    st = cards.ImageStore()
    n = cards.ROOM_FILES_MAX + 5
    for i in range(n):
        st.put("r1", f"{i:016x}", b"x", "image/png")
    st.put("r2", "f" * 16, b"y", "image/png")
    assert st.get("r1", f"{0:016x}") is None and st.get("r1", f"{n - 1:016x}") is not None
    assert cards.ImageStore().get("r1", f"{0:016x}") is None   # auch auf Platte aufgeräumt
    assert cards.ImageStore().get("r1", f"{n - 1:016x}") == (b"x", "image/png")
    assert st.get("r2", "f" * 16) == (b"y", "image/png")


def test_no_card_content_in_logs(client, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    j = _join(client)
    h = _h(j["session"])
    client.post("/api/bridge/show", headers=h, json={"text": SECRET_TEXT, "title": SECRET_TEXT + "-t"})
    client.post("/api/bridge/show", headers=h, json={"kind": "image", "context": "Text im Bild", "image": SVG.replace("10", "11"),
                                                      "title": SECRET_TEXT + "-img"})
    client.post("/api/bridge/show", headers=h, json={"kind": "link", "text": "javascript:" + SECRET_TEXT})
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "show room=" in logs and "kind=text" in logs   # Metadaten ja
    assert SECRET_TEXT not in logs and "<svg" not in logs


# ----- Wiederholung (Worker-Cache) --------------------------------------------------------

def test_board_cache_keeps_last_20_cards_and_replays_them():
    clock = [100.0]
    bc = BoardCache(clock=lambda: clock[0])
    for i in range(25):
        clock[0] += 1
        bc.note("operator.card", "agent-a", json.dumps({"id": f"{i:016x}", "kind": "text", "text": str(i)}).encode())
    bc.note("operator.card", "agent-a", json.dumps({"id": f"{24:016x}", "kind": "text", "text": "24b"}).encode())
    bc.note("operator.status", "agent-a", json.dumps({"doing": "x"}).encode())
    out = bc.replay()
    cards_out = [json.loads(p) for t, p in out if t == "operator.card"]
    assert len(cards_out) == 20 and cards_out[0]["text"] == "5" and cards_out[-1]["text"] == "24b"
    assert all(c["replay"] is True and c["op"] == "agent-a" for c in cards_out)
    bc.forget("agent-a")   # Karten gehören dem Call, nicht dem Agenten
    assert len([t for t, _ in bc.replay() if t == "operator.card"]) == 20


# ----- MCP ------------------------------------------------------------------------------

@pytest.fixture
def mcp_url(live_server):  # noqa: F811
    return f"{live_server}/mcp"


@pytest.fixture(autouse=True)
def _egress_localhost(monkeypatch):
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")
    monkeypatch.setattr(bridge, "DRAINING", False)


def test_mcp_show_schema_and_call(mcp_url):
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            j = _data(await c.call_tool("join", {"invite_url": _invite_url(), "label": "Claude"}))
            ok = _data(await c.call_tool("show", {"session": j["session"], "text": "print(1)", "kind": "code"}))
            bad = _data(await c.call_tool("show", {"session": j["session"], "text": "data:text/html,x", "kind": "link"}))
            return tools, ok, bad
    tools, ok, bad = _run(go())
    t = tools["show"]
    a = t.annotations
    assert (a.read_only_hint, a.destructive_hint, a.idempotent_hint, a.open_world_hint) == (False, False, False, True)
    props = t.input_schema["properties"]
    assert set(props) >= {"session", "text", "title", "kind", "panel", "image"}
    assert t.input_schema["required"] == ["session"]
    assert "never spoken" in t.description and "tappable link" in t.description
    assert ok["ok"] and ok["seq"] == 1 and "panel" not in ok
    assert "422: link must be one http" in bad["_error"]
    assert _pub("operator.card")[-1][0]["kind"] == "code"
    assert "preview top left" in t.description and "panel cards opens the cards view" in t.description
    assert "large" in props and "large: true opens the cards view big" in t.description
