"""Mail-Login mit Rückkehrziel (Team 06.11.2026): wer auf /login?next=/oauth/authorize…
den Mail-Link anfordert, muss nach "Jetzt anmelden" dorthin zurück, nicht auf /aufladen.

POST /api/login {next}: geprüft mit oauth_routes.safe_next (Open-Redirect). Gültig ->
Link /login?next=<urlencoded>#login=<token>; ungültig oder fehlend -> bisheriges Ziel
/aufladen#login=<token>. Token nur im Fragment. Mails nur über einen Fake-Mailer.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from agent.billing import mail
from agent.server import app

from .test_billing import _env as _billing_env  # noqa: F401  (Stripe/LiveKit-Env)
from .test_billing_r4 import _r4_env  # noqa: F401

WEB = Path(__file__).resolve().parents[3] / "web"
NEXT = "/oauth/authorize?response_type=code&client_id=agents&redirect_uri=https%3A%2F%2Fa.example%2Fcb&state=s1"


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def outbox(monkeypatch):
    sent: list[tuple[str, dict]] = []
    monkeypatch.setenv("RESEND_SENDING_API_KEY", "re_test_sending_do_not_use")
    monkeypatch.setattr(mail, "send", lambda to, msg, **k: sent.append((to, msg)))
    return sent


def _post(client, body, ip="6.6.6.6"):
    return client.post("/api/login", json=body, headers={"x-forwarded-for": ip})


def _link(msg) -> str:
    return re.search(r"https?://\S+#login=\S+", msg["text"]).group(0)


def test_allowed_next_links_via_login_with_next(client, outbox):
    r = _post(client, {"email": "agents@example.org", "next": NEXT})
    assert r.status_code == 200 and r.json()["sent"] is True
    msg = outbox[-1][1]
    parts = urlsplit(_link(msg))
    assert parts.path == "/login"
    assert parse_qs(parts.query) == {"next": [NEXT]}
    assert parts.fragment.startswith("login=") and "login=" not in parts.query
    assert "/aufladen#login=" not in msg["text"]
    assert "/login?next=" in msg["html"]


@pytest.mark.parametrize("bad", ["https://evil.example/", "//evil.example/", "/\\evil.example/",
                                 "javascript:alert(1)", "/login?next=/x", "", "/a\nb"])
def test_bad_next_keeps_old_target(client, outbox, bad):
    assert _post(client, {"email": "agents@example.org", "next": bad}).status_code == 200
    text = outbox[-1][1]["text"]
    assert "/aufladen#login=" in text and "/login?next=" not in text and "evil" not in text


def test_without_next_old_target(client, outbox):
    assert _post(client, {"email": "agents@example.org"}).status_code == 200
    text = outbox[-1][1]["text"]
    assert "/aufladen#login=" in text and "/login?next=" not in text


def test_desk_wins_over_next(client, outbox):
    assert _post(client, {"email": "agents@example.org", "desk": True, "next": NEXT}).status_code == 200
    assert re.search(r"/login\?next=/#login=\S+", outbox[-1][1]["text"])


def test_next_link_redeems_like_any_login(client, outbox):
    r = _post(client, {"email": "agents2@example.org", "next": NEXT})
    token = urlsplit(_link(outbox[-1][1])).fragment.removeprefix("login=")
    v = client.post("/api/login/verify", json={"token": token, "nonce": r.json()["login_nonce"]})
    assert v.status_code == 200 and v.json()["email_verified"] is True


def test_login_page_sends_next():
    """login.html gibt NEXT (nur wenn nicht Standard) an auth.js, auth.js schickt es mit."""
    html = (WEB / "login.html").read_text(encoding="utf-8")
    js = (WEB / "auth.js").read_text(encoding="utf-8")
    assert "sendLink(email, NEXT !== DEFAULT_NEXT ? { next: NEXT } : undefined)" in html
    assert "body.next = opts.next" in js
