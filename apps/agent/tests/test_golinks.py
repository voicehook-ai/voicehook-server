"""Promo-Kurzlinks GET /go/<code> (20.10.2026): 302 auf "/" mit UTM aus golinks.GOLINKS.
Auf origin/main gibt es die Route nicht: diese Datei schlägt dort fehl (Positivkontrolle)."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from agent import golinks
from agent.server import app

client = TestClient(app)


def _go(path: str):
    r = client.get(path, follow_redirects=False)
    assert r.status_code == 302
    return r.headers["location"]


@pytest.mark.parametrize(("code", "src", "cmp"), [
    ("li-demo5", "linkedin", "demo5"), ("x-demo5", "x", "demo5"), ("gh-33300", "github", "33300"),
])
def test_known_code_redirects_with_utm(code, src, cmp):
    loc = _go(f"/go/{code}")
    parts = urlsplit(loc)
    assert parts.scheme == "" and parts.netloc == "" and parts.path == "/"
    assert parse_qs(parts.query) == {"utm_source": [src], "utm_campaign": [cmp]}


def test_uppercase_code_is_normalised():
    assert _go("/go/LI-DEMO5") == "/?utm_source=linkedin&utm_campaign=demo5"


@pytest.mark.parametrize("path", ["/go", "/go/"])
def test_empty_code_redirects_home_without_utm(path):
    assert _go(path) == "/"


@pytest.mark.parametrize(("path", "src"), [("/go/hn", "hn"), ("/go/Reddit", "reddit"), ("/go/li-demo6", "li-demo6")])
def test_unknown_valid_code_becomes_channel(path, src):
    """Promo 21.10.: /go/<kanal> ohne Tabelleneintrag traegt den Kanal als utm_source."""
    parts = urlsplit(_go(path))
    assert parts.path == "/"
    assert parse_qs(parts.query) == {"utm_source": [src], "utm_medium": ["go"], "utm_campaign": ["go"]}


@pytest.mark.parametrize("path", [
    "/go/" + "a" * 41,                       # zu lang
    "/go/li_demo5",                          # Unterstrich nicht erlaubt
    "/go/li.demo5",
    "/go/%2F%2Fevil.example",                # //evil.example als Code
    "/go/https:%2F%2Fevil.example",
    "/go/li-demo5?next=https://evil.example",  # Query wird ignoriert
    "/go/%5Cevil.example",
])
def test_bad_code_or_open_redirect_attempt_goes_home(path):
    loc = _go(path)
    assert loc in ("/", "/?utm_source=linkedin&utm_campaign=demo5")
    assert "evil" not in loc and "\r" not in loc and "\n" not in loc
    if "li-demo5?" not in path:
        assert loc == "/"


def test_header_injection_never_redirects_elsewhere():
    """CR/LF im Code: der Router nimmt den Pfad gar nicht an (404), es entsteht kein Location."""
    r = client.get("/go/li-demo5%0d%0aLocation:%20https:%2F%2Fevil.example", follow_redirects=False)
    assert r.status_code in (302, 404)
    assert r.headers.get("location") in (None, "/")
    assert "evil" not in "".join(f"{k}:{v}" for k, v in r.headers.items())


def test_redirect_not_cached():
    r = client.get("/go/li-demo5", follow_redirects=False)
    assert r.headers.get("cache-control") == "no-store"


def test_target_always_root_path():
    for code in [*golinks.GOLINKS, "", "x" * 100, "//a", "/\\b", "?", "#"]:
        assert golinks.target(code).split("?", 1)[0] == "/"


def test_table_sources_are_known_funnel_sources():
    from agent.admin_funnel import norm_source
    for src, _cmp in golinks.GOLINKS.values():
        assert norm_source(src) == src  # sonst zählt die Landing als "other"
