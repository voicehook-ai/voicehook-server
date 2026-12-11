"""show image: tolerante base64-Eingabe und Bild per file_id (Produktentscheidung 21.10.2026).

Live: ein ca. 21 KB base64-JPEG bekam 422 "image must be svg text or base64 png/jpeg/webp",
ein 7,5 KB JPEG direkt danach ging. Es gibt keine größenabhängige Prüfung unter dem
1-MB-Deckel; abgelehnt wurde jede Abweichung vom strikten base64 (Zeilenumbrüche wie aus
`base64 datei`, data:-Präfix, URL-safe Alphabet, fehlendes Padding, ein verlorenes oder
verändertes Zeichen beim Abschreiben). Die Repro-Tests unten waren auf origin/main rot.

Positivkontrolle: gültige kleine und große Bilder gehen weiter, Magic Bytes und SVG-Prüfung
bleiben streng, zu groß bleibt 422. file_id: nur Dateien aus POST /api/bridge/upload im
eigenen Raum, keine fremden URLs."""

from __future__ import annotations

import base64
import logging
import os
import re

import pytest

from agent import cards, datachannel

from .test_bridge import (  # noqa: F401  (_env ist autouse, client Fixture)
    ROOM,
    _env,
    _h,
    _join,
    client,
)

JPEG = b"\xff\xd8\xff\xe0" + os.urandom(21_001) + b"\xff\xd9"   # wie der Live-Fall: ~28 K Zeichen base64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>'


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _wrap(s: str, n: int = 76, sep: str = "\n") -> str:
    return sep.join(s[i:i + n] for i in range(0, len(s), n))


# ----- Diagnose: welche Abweichungen wurden abgelehnt (auf main alle 422) ---------------

@pytest.mark.parametrize("raw", [
    pytest.param(_wrap(_b64(JPEG)), id="newlines-76"),           # `base64 datei` (GNU, Standard)
    pytest.param(_wrap(_b64(JPEG), 64, "\r\n"), id="crlf-64"),     # PEM/MIME-Stil
    pytest.param(_b64(JPEG)[:9000] + " " + _b64(JPEG)[9000:], id="inner-space"),
    pytest.param("data:image/jpeg;base64," + _b64(JPEG), id="data-url"),
    pytest.param("DATA:image/jpg;base64," + _b64(JPEG), id="data-url-jpg-upper"),
    pytest.param(base64.urlsafe_b64encode(JPEG).decode(), id="urlsafe"),
    pytest.param(_b64(JPEG).rstrip("="), id="no-padding"),
])
def test_tolerated_variants_decode_to_the_same_bytes(raw):
    assert _b64(JPEG).endswith("=")   # sonst prüft no-padding nichts
    data, ctype = cards.sniff_image(raw)
    assert ctype == "image/jpeg" and data == JPEG


def test_positive_control_strict_base64_small_and_large():
    small = b"\xff\xd8\xff\xe0" + os.urandom(7_500)
    assert cards.sniff_image(_b64(small)) == (small, "image/jpeg")
    big = b"\x89PNG\r\n\x1a\n" + os.urandom(cards.RASTER_MAX - 16)
    assert cards.sniff_image(_b64(big)) == (big, "image/png")
    assert cards.sniff_image(_wrap(_b64(big))) == (big, "image/png")


def test_size_limit_counts_decoded_bytes_not_whitespace():
    """Zeilenumbrüche dürfen ein Bild knapp unter 1 MB nicht über den Deckel heben."""
    big = b"\x89PNG\r\n\x1a\n" + os.urandom(cards.RASTER_MAX - 16)
    assert cards.sniff_image(_wrap(_b64(big), 40, "\r\n"))[0] == big
    too = b"\x89PNG\r\n\x1a\n" + b"\x00" * cards.RASTER_MAX
    with pytest.raises(ValueError, match=re.escape("image max 1024 KB decoded")):
        cards.sniff_image(_b64(too))


# ----- präzise Fehlermeldungen (welcher Grund) -----------------------------------------

@pytest.mark.parametrize(("raw", "msg"), [
    # ein Zeichen verloren (Abschreibfehler): Länge mod 4 == 1 ist nie gültiges base64
    (_b64(JPEG)[:-4] + _b64(JPEG)[-3:], "base64 is cut or garbled"),
    ("/9j/4AAQ" + "*" * 8, "invalid character"),
    ("data:text/html;base64," + _b64(b"<svg/>"), "data: URL must be data:image/"),
    ("data:image/png," + _b64(PNG), "data: URL must be data:image/"),
    (_b64(PNG + b"\x00") + _b64(PNG), "padding"),
], ids=["cut", "invalid-char", "data-non-image", "data-no-base64", "padding-middle"])
# feste ids: JPEG/PNG enthalten Zufallsbytes, sonst sammeln xdist-Worker verschiedene Test-IDs (CI 21.10.)
def test_rejections_name_the_reason(raw, msg):
    with pytest.raises(ValueError, match=re.escape(msg)):
        cards.sniff_image(raw)


def test_tolerance_does_not_weaken_type_checks():
    with pytest.raises(ValueError, match="png, jpeg, webp"):
        cards.sniff_image("data:image/png;base64," + _b64(b"GIF89a" + b"\x00" * 10))
    # SVG im data:-Präfix wie SVG als base64: gleiche Sanitizer-Prüfung
    with pytest.raises(ValueError, match=r"no on\* event attributes"):
        cards.sniff_image("data:image/svg+xml;base64," + _b64(b"<svg onload=alert(1)>"))
    assert cards.sniff_image("data:image/svg+xml;base64," + _b64(SVG)) == (SVG, "image/svg+xml")


def test_cli_card_image_route_uses_the_same_tolerance():
    """POST /api/card/image (CLI) ruft dieselbe sniff_image: kein eigener Pfad."""
    import inspect

    from agent import bridge_routes
    assert "cards.sniff_image" in inspect.getsource(bridge_routes)


# ----- REST show: tolerante Eingabe, file_id --------------------------------------------

def _pub(topic: str) -> list[dict]:
    from .test_bridge import FakeRoom
    loc = FakeRoom.instances[-1].local_participant
    return [p for (t, p) in loc.published if t == topic]


def test_show_accepts_wrapped_base64_live_case(client):  # noqa: F811
    j = _join(client)
    r = client.post("/api/bridge/show", headers=_h(j["session"]),
                    json={"kind": "image", "context": "Text im Bild", "image": _wrap(_b64(JPEG))})
    assert r.status_code == 200, r.text
    g = client.get(_pub("operator.card")[-1]["url"])
    assert g.status_code == 200 and g.content == JPEG and g.headers["content-type"] == "image/jpeg"


def _upload(client, sess: str, data: bytes, ctype: str = "image/jpeg") -> str:  # noqa: F811
    r = client.post("/api/bridge/upload", headers={**_h(sess), "content-type": ctype}, content=data)
    assert r.status_code == 200, r.text
    return r.json()["file_id"]


def test_show_image_by_file_id_from_upload(client):  # noqa: F811
    j = _join(client)
    fid = _upload(client, j["session"], JPEG)
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"file_id": fid, "title": "Foto", "context": "Text im Bild"})
    assert r.status_code == 200, r.text
    card = _pub("operator.card")[-1]
    assert card["kind"] == "image" and card["mime"] == "image/jpeg" and fid not in card["url"]
    g = client.get(card["url"])
    assert g.status_code == 200 and g.content == JPEG and "sandbox" in g.headers["content-security-policy"]
    # SVG-Datei: gleiche Sanitizer-Prüfung wie Text
    sfid = _upload(client, j["session"], SVG, "image/svg+xml")
    assert client.post("/api/bridge/show", headers=_h(j["session"]),
                       json={"kind": "image", "context": "Text im Bild", "file_id": sfid}).status_code == 200


@pytest.mark.parametrize(("body", "status", "detail"), [
    ({"file_id": "0" * 32}, 404, "unknown or expired file_id"),
    ({"file_id": "../etc/passwd"}, 404, "unknown or expired file_id"),
    ({"kind": "text", "text": "x", "file_id": "0" * 32}, 422, "file_id only with kind image"),
])
def test_show_file_id_rejections(client, body, status, detail):  # noqa: F811
    j = _join(client)
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json=body)
    assert r.status_code == status and detail in r.json()["detail"]


def test_show_file_id_and_image_together_rejected(client):  # noqa: F811
    j = _join(client)
    fid = _upload(client, j["session"], PNG)
    r = client.post("/api/bridge/show", headers=_h(j["session"]),
                    json={"kind": "image", "file_id": fid, "image": _b64(PNG)})
    assert r.status_code == 422 and "either image or file_id" in r.json()["detail"]


def test_show_file_id_checks_content_not_declared_mime(client):  # noqa: F811
    j = _join(client)
    fid = _upload(client, j["session"], b"<html><script>alert(1)</script>", "image/png")
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"file_id": fid})
    assert r.status_code == 422 and "png, jpeg, webp" in r.json()["detail"]
    sfid = _upload(client, j["session"], b"<svg><script>alert(1)</script></svg>", "image/svg+xml")
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"file_id": sfid})
    assert r.status_code == 422 and "no <script>" in r.json()["detail"]


def test_show_file_id_too_large_for_a_card(client):  # noqa: F811
    j = _join(client)
    fid = _upload(client, j["session"], b"\x89PNG\r\n\x1a\n" + b"\x00" * cards.RASTER_MAX)
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"file_id": fid})
    assert r.status_code == 422 and "image max 1024 KB" in r.json()["detail"]


def test_show_file_id_of_another_room_is_unknown(client):  # noqa: F811
    j = _join(client)
    fid = datachannel.FILES.put("anderer-raum", PNG, name="", mime="image/png", owner="x")
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"file_id": fid})
    assert r.status_code == 404


def test_show_file_id_logs_no_id_or_content(client, caplog):  # noqa: F811
    j = _join(client)
    fid = _upload(client, j["session"], JPEG)
    with caplog.at_level(logging.DEBUG):
        assert client.post("/api/bridge/show", headers=_h(j["session"]), json={"file_id": fid, "context": "Text im Bild"}).status_code == 200
    assert fid not in caplog.text and _b64(JPEG)[:40] not in caplog.text


def test_mcp_show_has_file_id_and_describes_it():
    import asyncio

    from agent import mcp_server
    t = {x.name: x for x in asyncio.run(mcp_server.build().list_tools())}["show"]
    assert "file_id" in t.input_schema["properties"] and t.input_schema["required"] == ["session"]
    assert "POST /api/bridge/upload" in t.description and "data:image/" in t.description
    assert "/api/bridge/upload" in t.input_schema["properties"]["file_id"]["description"]
