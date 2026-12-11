"""Bild-Karte für den direkt verbundenen CLI-Agenten (Produktentscheidung 19.10.2026).

`voicehook-agent show --card image --file plan.svg` per WebRTC: die CLI legt das Bild über
POST /api/card/image ab (Bearer = ihr LiveKit-Token oder der Pump-Token ihres Helfer-Hubs,
keine neuen Zugangsdaten) und publiziert die Karte mit der signierten URL selbst. Geprüft:
nur CLI-Operator-Tokens, gleiche Bild-Grenzen wie show, URL lädt das Bild, Rate-Limit, Call
beendet = 410. Positivkontrolle: auf origin/main rot (Route fehlt)."""

from __future__ import annotations

import base64

from agent import bridge_routes, cards
from agent import helper_hub as helpers
from agent.tokens import mint_livekit_token

from .test_bridge import ROOM, _env, _h  # noqa: F401
from .test_helper_access import _claims, _cli_hub, _cli_jwt, _iso, client  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>'
PATH = "/api/card/image"


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def test_cli_token_stores_image_and_url_serves_it(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bridge_routes, "_CARD_IMAGE_SENDS", {})
    jwt = _cli_jwt(client, monkeypatch)
    r = client.post(PATH, headers=_h(jwt), json={"image": _b64(PNG)})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] is True and out["mime"] == "image/png" and len(out["id"]) == 16
    assert out["url"].startswith(f"/api/card/{ROOM}/{out['id']}?e=")
    g = client.get(out["url"])
    assert g.status_code == 200 and g.content == PNG and "sandbox" in g.headers["content-security-policy"]
    # SVG als Text wie bei show
    s = client.post(PATH, headers=_h(jwt), json={"image": SVG}).json()
    assert s["mime"] == "image/svg+xml"


def test_pump_token_works_too(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bridge_routes, "_CARD_IMAGE_SENDS", {})
    _, keys = _cli_hub(client, monkeypatch)
    r = client.post(PATH, headers=_h(keys["pump"]), json={"image": SVG})
    assert r.status_code == 200 and r.json()["url"].startswith(f"/api/card/{ROOM}/")
    next(iter(helpers.HUBS.hubs.values())).end_now("left")
    assert client.post(PATH, headers=_h(keys["pump"]), json={"image": SVG}).status_code == 410


def test_only_cli_operator_tokens(client, monkeypatch):  # noqa: F811
    jwt = _cli_jwt(client, monkeypatch)
    secret = "secret_test_value"
    human = mint_livekit_token(api_key="API_TEST", api_secret=secret, room=ROOM, identity="host",
                               agent_name=None)
    bridge_tok = mint_livekit_token(api_key="API_TEST", api_secret=secret, room=ROOM, identity="x-bridge",
                                    agent_name=None, attributes={"vh.role": "agent", "vh.transport": "bridge"})
    forged = mint_livekit_token(api_key="API_TEST", api_secret="wrong", room=ROOM, identity="claude-cli-ab12",
                                agent_name=None, attributes=_claims(jwt)["attributes"])
    for tok, want in ((human, 403), (bridge_tok, 403), (forged, 404), ("x.y.z", 404)):
        assert client.post(PATH, headers=_h(tok), json={"image": SVG}).status_code == want
    assert client.post(PATH, json={"image": SVG}).status_code == 401


def test_same_image_limits_as_show(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bridge_routes, "_CARD_IMAGE_SENDS", {})
    h = _h(_cli_jwt(client, monkeypatch))
    big_svg = "<svg>" + "x" * cards.SVG_MAX + "</svg>"
    for img, msg in ((big_svg, "svg max 300 KB"), (_b64(b"GIF89a" + b"\x00" * 10), "image must be png"),
                     ("<html><script>alert(1)</script></html>", "must be an <svg>")):
        r = client.post(PATH, headers=h, json={"image": img})
        assert r.status_code == 422 and msg in r.json()["detail"]
    big_png = _b64(b"\x89PNG\r\n\x1a\n" + b"\x00" * cards.RASTER_MAX)
    assert client.post(PATH, headers=h, json={"image": big_png}).status_code == 422


def test_rate_limit_and_ended_call(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bridge_routes, "_CARD_IMAGE_SENDS", {})
    h = _h(_cli_jwt(client, monkeypatch))
    codes = [client.post(PATH, headers=h, json={"image": SVG}).status_code
             for _ in range(bridge_routes.CARD_IMAGE_LIMIT + 1)]
    assert codes[:-1] == [200] * bridge_routes.CARD_IMAGE_LIMIT and codes[-1] == 429
    monkeypatch.setattr(helpers, "_room_ended", lambda room: "ended")
    assert client.post(PATH, headers=h, json={"image": SVG}).status_code == 410
