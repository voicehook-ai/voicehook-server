"""Meine Styles am Konto + geteilte Styles (Produktentscheidung 08.10.2026), apps/agent/style_routes.py.

GET/PUT /api/me/styles: nur angemeldet, nur das eigene Konto, Form und Größe geprüft,
optimistisch (base_version, 409), idempotent. POST /api/styles/share nur angemeldet,
GET /api/styles/share/<id> öffentlich, nur Style-Daten.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from agent import style_routes
from agent.server import app
from agent.tests.billing_helpers import make_account

URL = "/api/me/styles"


@pytest.fixture(autouse=True)
def _fresh_limits():
    style_routes._HITS.clear()
    yield
    style_routes._HITS.clear()


def _style(i: int | str, **kw) -> dict:
    it = {"id": f"s{i}", "name": f"style {i}", "t": 1000, "u": 1000, "pal": "ice", "palette": None,
          "vals": {"size": "0.155", "brightness": "1.02"}, "n": 4000, "zoom": 0.5, "hd": True,
          "akku": "normal", "akkuCustom": False, "img": "data:image/webp;base64,AAAA"}
    it.update(kw)
    return it


def _h(wallet: str) -> dict:
    return {"X-Wallet-Token": wallet}


@pytest.fixture
def client():
    return TestClient(app)


# ----- Anmeldung / eigenes Konto ---------------------------------------------------
def test_guest_and_bogus_token_401(client):
    for h in ({}, {"X-Wallet-Token": "vhw_bogus"}):
        assert client.get(URL, headers=h).status_code == 401
        assert client.put(URL, headers=h, json={"items": [], "base_version": 0}).status_code == 401
        assert client.post("/api/styles/share", headers=h, json={"style": _style(1)}).status_code == 401


def test_empty_for_new_account(client):
    _acc, w = make_account("a@example.com")
    r = client.get(URL, headers=_h(w))
    assert r.status_code == 200
    j = r.json()
    assert j["items"] == [] and j["version"] == 0
    assert isinstance(j["owner"], str) and len(j["owner"]) == 16
    assert _acc not in json.dumps(j)


def test_other_user_sees_only_own(client):
    _a, wa = make_account("a@example.com")
    _b, wb = make_account("b@example.com")
    assert client.put(URL, headers=_h(wa), json={"items": [_style("live")], "base_version": 0}).status_code == 200
    rb = client.get(URL, headers=_h(wb)).json()
    assert rb["items"] == [] and rb["version"] == 0
    assert rb["owner"] != client.get(URL, headers=_h(wa)).json()["owner"]
    # B schreibt seine eigene Liste, A bleibt unberührt
    assert client.put(URL, headers=_h(wb), json={"items": [_style("x")], "base_version": 0}).status_code == 200
    assert [i["id"] for i in client.get(URL, headers=_h(wa)).json()["items"]] == ["slive"]


def test_second_device_same_account_sees_styles(client):
    _acc, w1 = make_account("o@example.com")
    _acc2, w2 = make_account("o@example.com")  # zweites Gerät: neues Token, gleiches Konto
    assert _acc == _acc2
    client.put(URL, headers=_h(w1), json={"items": [_style("live"), _style("wild")], "base_version": 0})
    assert [i["name"] for i in client.get(URL, headers=_h(w2)).json()["items"]] == ["style live", "style wild"]


# ----- Roundtrip / Idempotenz / Versionen ------------------------------------------------
def test_roundtrip_and_idempotent(client):
    _acc, w = make_account()
    items = [_style(1), _style(2, palette={"v": 1, "origin": "forest", "discrete": {"hues": [0.1, 0.2]}}, pal=None),
             {"id": "gone", "del": True, "u": 1500}]
    r1 = client.put(URL, headers=_h(w), json={"items": items, "base_version": 0})
    assert r1.status_code == 200 and r1.json()["version"] == 1
    g = client.get(URL, headers=_h(w)).json()
    assert g["items"] == items and g["version"] == 1
    # gleicher Inhalt noch einmal (auch mit altem base_version): 200, keine neue Version
    for base in (1, 0):
        r = client.put(URL, headers=_h(w), json={"items": items, "base_version": base})
        assert r.status_code == 200 and r.json()["version"] == 1


def test_stale_base_version_409_returns_current(client):
    _acc, w = make_account()
    client.put(URL, headers=_h(w), json={"items": [_style(1)], "base_version": 0})
    r = client.put(URL, headers=_h(w), json={"items": [_style(2)], "base_version": 0})
    assert r.status_code == 409
    j = r.json()
    assert j["version"] == 1 and [i["id"] for i in j["items"]] == ["s1"]
    # mit aktuellem Stand klappt es
    r = client.put(URL, headers=_h(w), json={"items": [_style(1), _style(2)], "base_version": 1})
    assert r.status_code == 200 and r.json()["version"] == 2


# ----- Prüfung ---------------------------------------------------------------------------
def test_limit_100_styles(client):
    _acc, w = make_account()
    ok = [_style(i, img="") for i in range(100)]
    assert client.put(URL, headers=_h(w), json={"items": ok, "base_version": 0}).status_code == 200
    r = client.put(URL, headers=_h(w), json={"items": [*ok, _style(100, img="")], "base_version": 1})
    assert r.status_code == 422
    assert style_routes.MAX_LIVE == 100
    # Tombstones zählen nicht als Styles
    tombs = [{"id": f"d{i}", "del": True, "u": 1} for i in range(50)]
    assert client.put(URL, headers=_h(w), json={"items": ok + tombs, "base_version": 1}).status_code == 200


def test_body_too_large_413(client):
    _acc, w = make_account()
    body = json.dumps({"items": [], "base_version": 0, "pad": "x" * (style_routes.MAX_BODY + 1)})
    r = client.put(URL, headers={**_h(w), "content-type": "application/json"}, content=body)
    assert r.status_code == 413


def test_unknown_fields_dropped_name_capped(client):
    _acc, w = make_account()
    it = _style(1, name="  " + "n" * 40 + "  ", evil="<script>", email="x@y.z")
    r = client.put(URL, headers=_h(w), json={"items": [it], "base_version": 0})
    assert r.status_code == 200
    got = client.get(URL, headers=_h(w)).json()["items"][0]
    assert "evil" not in got and "email" not in got
    assert got["name"] == "n" * 24


@pytest.mark.parametrize("bad", [
    {"id": "../x"},
    {"id": ""},
    {"name": ""},
    {"name": 5},
    {"vals": "x"},
    {"vals": {"Bad Key": "1"}},
    {"vals": {"size": "1" * 40}},
    {"hd": "yes"},
    {"pal": "ice; drop"},
    {"palette": [1, 2]},
    {"palette": {"x": "y" * 9000}},
    {"img": "javascript:alert(1)"},
    {"img": 'data:image/png;base64,AAAA") ; background:url(x'},
    {"img": "data:image/svg+xml;base64,AAAA"},
    {"img": "data:image/png;base64," + "A" * 60000},
    {"zoom": float("inf")},
    {"u": -1},
    {"t": True},
])
def test_invalid_fields_422(client, bad):
    _acc, w = make_account()
    it = _style(1)
    it.update(bad)
    body = json.dumps({"items": [it], "base_version": 0}, allow_nan=True)
    r = client.put(URL, headers={**_h(w), "content-type": "application/json"}, content=body)
    assert r.status_code == 422, bad


def test_invalid_list_shapes_422(client):
    _acc, w = make_account()
    for body in ({"items": "x", "base_version": 0}, {"items": [], "base_version": "0"}, {"items": []},
                 {"items": [_style(1), _style(1)], "base_version": 0}, [], {"items": [1], "base_version": 0}):
        assert client.put(URL, headers=_h(w), json=body).status_code == 422, body


def test_rate_limit(client, monkeypatch):
    monkeypatch.setattr(style_routes, "ME_LIMIT", 3)
    _acc, w = make_account()
    codes = [client.get(URL, headers=_h(w)).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_tables_created_idempotently(client):
    _acc, w = make_account()
    client.put(URL, headers=_h(w), json={"items": [_style(1)], "base_version": 0})
    style_routes._INIT_PATHS.clear()   # wie ein Neustart: Schema noch einmal anwenden
    conn = style_routes._connect()
    conn.close()
    assert [i["id"] for i in client.get(URL, headers=_h(w)).json()["items"]] == ["s1"]


# ----- Teilen ----------------------------------------------------------------------------
def test_share_roundtrip_public_and_only_style_data(client):
    acc, w = make_account("sender@example.com")
    r = client.post("/api/styles/share", headers=_h(w), json={"style": _style("live", name="live")})
    assert r.status_code == 200
    sid = r.json()["id"]
    assert r.json()["url"].endswith("/?style=" + sid)
    g = client.get(f"/api/styles/share/{sid}")   # Gast, kein Token
    assert g.status_code == 200
    st = g.json()["style"]
    assert st["name"] == "live" and st["pal"] == "ice" and st["vals"]["size"] == "0.155"
    assert set(st) <= set(style_routes.SHARE_FIELDS)
    raw = json.dumps(g.json())
    for leak in (acc, "sender", "example.com", '"t"', '"u"', "slive"):
        assert leak not in raw


def test_share_is_immutable_snapshot(client):
    _acc, w = make_account()
    client.put(URL, headers=_h(w), json={"items": [_style(1, name="orig")], "base_version": 0})
    sid = client.post("/api/styles/share", headers=_h(w), json={"style": _style(1, name="orig")}).json()["id"]
    client.put(URL, headers=_h(w), json={"items": [_style(1, name="umbenannt", u=2000)], "base_version": 1})
    assert client.get(f"/api/styles/share/{sid}").json()["style"]["name"] == "orig"


def test_share_unknown_and_bad_ids_404(client):
    assert client.get("/api/styles/share/nichtda1").status_code == 404
    assert client.get("/api/styles/share/x").status_code == 404


def test_share_validates_and_limits(client, monkeypatch):
    _acc, w = make_account()
    assert client.post("/api/styles/share", headers=_h(w), json={"style": {"name": "x"}}).status_code == 422
    assert client.post("/api/styles/share", headers=_h(w), json={"style": _style(1, img="javascript:1")}).status_code == 422
    monkeypatch.setattr(style_routes, "SHARE_LIMIT", 2)
    style_routes._HITS.clear()
    codes = [client.post("/api/styles/share", headers=_h(w), json={"style": _style(1)}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_share_get_rate_limited_per_ip(client, monkeypatch):
    monkeypatch.setattr(style_routes, "SHARE_GET_LIMIT", 2)
    codes = [client.get("/api/styles/share/nichtda1").status_code for _ in range(3)]
    assert codes == [404, 404, 429]
