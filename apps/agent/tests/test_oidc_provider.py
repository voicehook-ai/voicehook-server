"""voicehook.ai als OIDC-Anbieter: ein Konto für alle Produkte (oidc_provider.py)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.parse

import pytest
from fastapi.testclient import TestClient

from agent import oidc_provider
from agent.billing import db
from agent.server import app

from .billing_helpers import make_account
from .test_billing import _env as _billing_env  # noqa: F401
from .test_billing_r4 import _r4_env  # noqa: F401

CID, SECRET, CB = "vha", "s3cret-for-tests-" + "x" * 32, "https://agents.example/login/voicehook/callback"
VERIFIER = "v" * 50
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
STATE, NONCE = "s" * 32, "n" * 32


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("VH_OIDC_CLIENTS", json.dumps({CID: {"name": "voicehook Agents", "secret": SECRET, "redirect_uris": [CB]}}))
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("VOICEHOOK_PUBLIC_URL", "https://voicehook.test")


def body(**over):
    return {"client_id": CID, "redirect_uri": CB, "response_type": "code", "scope": "openid email", "state": STATE,
            "nonce": NONCE, "code_challenge": CHALLENGE, "code_challenge_method": "S256", "allow": True, **over}


def params(url):
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


def get_code(c, wallet, **over):
    r = c.post("/api/oauth/authorize", json=body(**over), headers={"X-Wallet-Token": wallet})
    assert r.status_code == 200, r.text
    assert r.json()["redirect"].startswith(CB + "?")
    return params(r.json()["redirect"])


def exchange(c, code, **over):
    return c.post("/api/oauth/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": CB,
                                            "client_id": CID, "client_secret": SECRET, "code_verifier": VERIFIER, **over})


def login(email="kunde@example.com"):
    return make_account(email)[1]


def test_full_flow_gives_signed_identity(env, _billing_env, _r4_env):  # noqa: F811
    c = TestClient(app)
    wallet = login()
    p = get_code(c, wallet)
    assert p["state"] == STATE
    r = exchange(c, p["code"])
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    head, payload, sig = r.json()["id_token"].split(".")
    want = hmac.new(SECRET.encode(), f"{head}.{payload}".encode(), hashlib.sha256).digest()
    assert base64.urlsafe_b64decode(sig + "==") == want
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    acc = db.account_for_token(wallet)
    assert (claims["sub"], claims["aud"], claims["nonce"], claims["iss"]) == (acc, CID, NONCE, "https://voicehook.test")
    assert claims["email"] == db.account(acc)["email"] and claims["email_verified"] is True
    assert wallet not in r.text


def test_code_works_once(env, _billing_env, _r4_env):  # noqa: F811
    c = TestClient(app)
    code = get_code(c, login())["code"]
    assert exchange(c, code).status_code == 200
    assert exchange(c, code).json() == {"error": "invalid_grant"}


@pytest.mark.parametrize("over,err,status", [
    ({"client_secret": "wrong"}, "invalid_client", 401),
    ({"client_id": "other"}, "invalid_client", 401),
    ({"redirect_uri": CB + "x"}, "invalid_client", 401),
    ({"code_verifier": "w" * 50}, "invalid_grant", 400),
    ({"code_verifier": "short"}, "invalid_grant", 400),
])
def test_token_rejects(env, _billing_env, _r4_env, over, err, status):  # noqa: F811
    c = TestClient(app)
    r = exchange(c, get_code(c, login())["code"], **over)
    assert (r.status_code, r.json()) == (status, {"error": err})


def test_foreign_redirect_gets_nothing(env, _billing_env, _r4_env):  # noqa: F811
    c = TestClient(app)
    w = login()
    r = c.post("/api/oauth/authorize", json=body(redirect_uri="https://evil.example/cb"), headers={"X-Wallet-Token": w})
    assert r.status_code == 400 and "redirect" not in r.json()
    assert c.get("/api/oauth/client", params={"client_id": CID, "redirect_uri": "https://evil.example/cb"}).status_code == 404


def test_not_logged_in_is_refused(env, _billing_env, _r4_env):  # noqa: F811
    c = TestClient(app)
    assert c.post("/api/oauth/authorize", json=body()).status_code == 401
    assert c.post("/api/oauth/authorize", json=body(), headers={"X-Wallet-Token": "nope"}).status_code == 401


def test_deny_and_missing_pkce_return_error_without_code(env, _billing_env, _r4_env):  # noqa: F811
    c = TestClient(app)
    w = login()
    assert get_code(c, w, allow=False) == {"error": "access_denied", "state": STATE}
    assert get_code(c, w, code_challenge_method="plain")["error"] == "invalid_request"
    assert get_code(c, w, nonce="kurz")["error"] == "invalid_request"
    assert get_code(c, w, scope="email")["error"] == "invalid_request"


OFF_ROUTES = [("get", "/.well-known/openid-configuration"), ("get", "/api/oauth/jwks"),
              ("get", "/api/oauth/client?client_id=vha&redirect_uri=x"), ("post", "/api/oauth/authorize"), ("post", "/api/oauth/token")]


@pytest.mark.parametrize("value", ["", "kein json", "[]", "{}"])
@pytest.mark.parametrize("method,path", OFF_ROUTES)
def test_without_clients_every_route_is_404(env, monkeypatch, value, method, path):
    monkeypatch.setenv("VH_OIDC_CLIENTS", value)
    assert getattr(TestClient(app), method)(path).status_code == 404


@pytest.mark.parametrize("entry", [
    {"name": "x", "secret": SECRET, "redirect_uris": CB},  # a string would become a substring check
    {"name": "x", "secret": SECRET, "redirect_uris": []},
    {"name": "x", "secret": SECRET, "redirect_uris": [CB, 7]},
    {"name": "x", "secret": SECRET, "redirect_uris": ["http://agents.example/cb"]},
    {"name": "x", "secret": SECRET, "redirect_uris": [CB + "#frag"]},
    {"name": "x", "secret": "kurz", "redirect_uris": [CB]},
    {"name": "x", "redirect_uris": [CB]},
    "kein objekt",
])
def test_wrong_client_entry_is_dropped(env, monkeypatch, caplog, entry):
    monkeypatch.setenv("VH_OIDC_CLIENTS", json.dumps({CID: entry}))
    c = TestClient(app)
    assert c.get("/.well-known/openid-configuration").status_code == 404
    assert "verworfen" in caplog.text and SECRET not in caplog.text


def test_string_redirect_list_opens_no_substring_redirect(env, monkeypatch, _billing_env, _r4_env):  # noqa: F811
    good = json.dumps({"ok": {"name": "ok", "secret": SECRET, "redirect_uris": ["https://ok.example/cb"]},
                       CID: {"name": "x", "secret": SECRET, "redirect_uris": CB}})
    monkeypatch.setenv("VH_OIDC_CLIENTS", good)
    r = TestClient(app).post("/api/oauth/authorize", json=body(redirect_uri=CB[:12]), headers={"X-Wallet-Token": login()})
    assert r.status_code == 400 and "redirect" not in r.json()


@pytest.mark.parametrize("variant", [CB[:-1], CB + "/", CB + "?x=1", CB.upper(), CB.replace("https", "http"), CB + "#f", " " + CB])
def test_redirect_uri_must_match_exactly(env, _billing_env, _r4_env, variant):  # noqa: F811
    c = TestClient(app)
    r = c.post("/api/oauth/authorize", json=body(redirect_uri=variant), headers={"X-Wallet-Token": login()})
    assert r.status_code == 400 and "redirect" not in r.json()
    good = get_code(c, login())["code"]
    assert exchange(c, good, redirect_uri=variant).json() == {"error": "invalid_client"}


def test_expired_code_is_refused(env, _billing_env, _r4_env, monkeypatch):  # noqa: F811
    c = TestClient(app)
    code = get_code(c, login())["code"]
    now = time.time()
    monkeypatch.setattr(oidc_provider.time, "time", lambda: now + oidc_provider.CODE_TTL_S + 1)
    assert exchange(c, code).json() == {"error": "invalid_grant"}


def test_code_of_one_client_fails_for_another(env, monkeypatch, _billing_env, _r4_env):  # noqa: F811
    other = "https://other.example/cb"
    monkeypatch.setenv("VH_OIDC_CLIENTS", json.dumps({CID: {"name": "a", "secret": SECRET, "redirect_uris": [CB]},
                                                      "b": {"name": "b", "secret": SECRET, "redirect_uris": [other]}}))
    c = TestClient(app)
    code = get_code(c, login())["code"]
    assert exchange(c, code, client_id="b", redirect_uri=other).json() == {"error": "invalid_grant"}
    assert exchange(c, code).json() == {"error": "invalid_grant"}  # one wrong try burns it


def test_wrong_then_right_verifier_stays_refused(env, _billing_env, _r4_env):  # noqa: F811
    c = TestClient(app)
    code = get_code(c, login())["code"]
    assert exchange(c, code, code_verifier="w" * 50).json() == {"error": "invalid_grant"}
    assert exchange(c, code).json() == {"error": "invalid_grant"}


@pytest.mark.parametrize("state", ["", "kurz", "x" * 65, "s p a c e" * 3, "a&b=c" * 5])
def test_invalid_state_gets_nothing(env, _billing_env, _r4_env, state):  # noqa: F811
    r = TestClient(app).post("/api/oauth/authorize", json=body(state=state), headers={"X-Wallet-Token": login()})
    assert r.status_code in (400, 422) and "redirect" not in r.json()


def test_wrong_response_type_gets_no_code(env, _billing_env, _r4_env):  # noqa: F811
    p = get_code(TestClient(app), login(), response_type="token")
    assert p["error"] == "invalid_request" and "code" not in p


def test_id_token_header_is_hs256(env, _billing_env, _r4_env):  # noqa: F811
    c = TestClient(app)
    tok = exchange(c, get_code(c, login())["code"]).json()["id_token"]
    assert json.loads(base64.urlsafe_b64decode(tok.split(".")[0] + "==")) == {"alg": "HS256", "typ": "JWT"}


def test_logs_hold_neither_mail_nor_code(env, _billing_env, _r4_env, caplog):  # noqa: F811
    caplog.set_level("DEBUG", logger="agent.oidc")
    c = TestClient(app)
    code = get_code(c, login("geheim@example.com"))["code"]
    tok = exchange(c, code).json()["id_token"]
    for secret in ("geheim@example.com", code, tok, SECRET, NONCE, STATE):
        assert secret not in caplog.text


def test_discovery(env):
    d = TestClient(app).get("/.well-known/openid-configuration").json()
    assert d["issuer"] == "https://voicehook.test" and d["code_challenge_methods_supported"] == ["S256"]


def test_email_only_with_scope_email(env, _billing_env, _r4_env):  # noqa: F811
    c = TestClient(app)
    tok = exchange(c, get_code(c, login(), scope="openid")["code"]).json()["id_token"]
    claims = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "=="))
    assert "email" not in claims and "email_verified" not in claims and claims["sub"]


def test_secret_rotation_accepts_old_and_signs_with_new(env, monkeypatch, _billing_env, _r4_env):  # noqa: F811
    old, new = "o" * 40, "n" * 40
    monkeypatch.setenv("VH_OIDC_CLIENTS", json.dumps({CID: {"name": "x", "secret": new, "old_secrets": [old], "redirect_uris": [CB]}}))
    c = TestClient(app)
    tok = exchange(c, get_code(c, login())["code"], client_secret=old).json()["id_token"]
    head, body_, sig = tok.split(".")
    assert base64.urlsafe_b64decode(sig + "==") == hmac.new(new.encode(), f"{head}.{body_}".encode(), hashlib.sha256).digest()
    assert exchange(c, get_code(c, login())["code"], client_secret="f" * 40).json() == {"error": "invalid_client"}


def test_refusals_are_logged_without_secrets(env, _billing_env, _r4_env, caplog):  # noqa: F811
    caplog.set_level("WARNING", logger="agent.oidc")
    c = TestClient(app)
    code = get_code(c, login())["code"]
    exchange(c, code, code_verifier="w" * 50)
    assert "token refused error=invalid_grant client=vha" in caplog.text and code not in caplog.text and "w" * 50 not in caplog.text


def test_old_table_without_scope_column_keeps_working(env, _billing_env, _r4_env):  # noqa: F811
    from agent import kanban_store as ks
    con = ks.connect()
    con.execute("DROP TABLE IF EXISTS oidc_code")
    con.execute("CREATE TABLE oidc_code (code_hash TEXT PRIMARY KEY, client_id TEXT NOT NULL, redirect_uri TEXT NOT NULL,"
                " account TEXT NOT NULL, nonce TEXT NOT NULL, challenge TEXT NOT NULL, expires_at REAL NOT NULL)")
    con.close()
    c = TestClient(app)
    tok = exchange(c, get_code(c, login())["code"]).json()["id_token"]
    assert json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "=="))["email"]
    assert exchange(c, get_code(c, login(), scope="openid")["code"]).status_code == 200


def test_rotation_new_secret_works_too(env, monkeypatch, _billing_env, _r4_env):  # noqa: F811
    old, new = "o" * 40, "n" * 40
    monkeypatch.setenv("VH_OIDC_CLIENTS", json.dumps({CID: {"name": "x", "secret": new, "old_secrets": [old], "redirect_uris": [CB]}}))
    c = TestClient(app)
    assert exchange(c, get_code(c, login())["code"], client_secret=new).status_code == 200


@pytest.mark.parametrize("old", [["kurz"], "string", [7]])
def test_wrong_old_secrets_drop_the_client(env, monkeypatch, caplog, old):
    monkeypatch.setenv("VH_OIDC_CLIENTS", json.dumps({CID: {"name": "x", "secret": SECRET, "old_secrets": old, "redirect_uris": [CB]}}))
    assert TestClient(app).get("/.well-known/openid-configuration").status_code == 404
    assert "verworfen" in caplog.text


def test_scope_is_normalised_and_invalid_client_logs_no_secret(env, _billing_env, _r4_env, caplog):  # noqa: F811
    caplog.set_level("WARNING", logger="agent.oidc")
    assert oidc_provider._scope("email openid admin email") == "openid email"
    c = TestClient(app)
    r = exchange(c, get_code(c, login())["code"], client_secret="ganz-geheim-falsch", client_id="evil\nFAKE LOG")
    assert r.json() == {"error": "invalid_client"}
    assert "ganz-geheim-falsch" not in caplog.text and "evil\n" not in caplog.text and "evil?FAKE?LOG" in caplog.text
