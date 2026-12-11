"""Handy-Weiche (Paket A, Conversion 22.10.2026): auf dem Handy statt "Deine KI hinzufügen"
"Link an mich schicken" (bestehender Login-Mail-Pfad), "Am Rechner öffnen" (Kurzlink /go/desk)
und "Probier die Stimme".

Server:
  1. POST /api/login {desk: true}: gleicher Mailversand, Text sagt "am Rechner öffnen", Link
     führt über /login zurück auf die Startseite. Ohne desk unverändert (Positivkontrolle).
  2. /go/desk -> "/" mit utm_source=desk, utm_campaign=mobile-gate; der Funnel zählt "desk"
     als eigene Quelle (Positivkontrolle: unbekannter Code bleibt "other").
Seite (statisch an web/voice.html, en.html ist daraus generiert; Rendering prüft
tests/e2e/mobile_gate.py im Browser):
  3. Texte DE/EN wörtlich, ohne Gedankenstriche.
  4. Erkennung html.vh-handheld nur im Handy-Layout; die Weiche blendet "Deine KI hinzufügen"
     nur unter html.vh-handheld aus; auth.js schickt desk mit.
Jede Prüfung der Seite hat eine Positivkontrolle auf einer verdorbenen Kopie.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from agent import admin_funnel, golinks
from agent.billing import mail
from agent.server import app

from .test_billing import _env as _billing_env  # noqa: F401  (Stripe/LiveKit-Env)
from .test_billing_r4 import _r4_env  # noqa: F401

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / "web"
HTML = (WEB / "voice.html").read_text(encoding="utf-8")
AUTH_JS = (WEB / "auth.js").read_text(encoding="utf-8")
DASHES = ("–", "—")

DESK_DE = "Du hast diesen Link am Handy angefordert. Öffne ihn am Rechner: dort fügst du deine KI zum Call hinzu."
DESK_EN = "You asked for this link on your phone. Open it on your computer: that is where you add your AI to the call."


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def outbox(monkeypatch):
    sent: list[tuple[str, dict]] = []
    monkeypatch.setenv("RESEND_SENDING_API_KEY", "re_test_sending_do_not_use")
    monkeypatch.setattr(mail, "send", lambda to, msg, **k: sent.append((to, msg)))
    return sent


def _post(client, body, ip="5.5.5.5"):
    return client.post("/api/login", json=body, headers={"x-forwarded-for": ip})


# ----- 1. Login-Mail mit desk ------------------------------------------------------
@pytest.mark.parametrize(("lang", "sentence"), [("de", DESK_DE), ("en", DESK_EN)])
def test_desk_mail_says_open_on_computer_and_links_home(client, outbox, lang, sentence):
    r = _post(client, {"email": "hand@example.org", "lang": lang, "desk": True})
    assert r.status_code == 200 and r.json()["sent"] is True and r.json()["login_nonce"]
    msg = outbox[-1][1]
    assert sentence in msg["text"] and sentence.split(":")[0] in msg["html"]
    assert re.search(r"/login\?next=/#login=\S+", msg["text"]), msg["text"]
    assert "/aufladen#login=" not in msg["text"]
    assert not any(d in msg["text"] for d in DASHES)


def test_without_desk_mail_unchanged(client, outbox):
    """Positivkontrolle: ohne desk weder Satz noch anderes Ziel."""
    assert _post(client, {"email": "hand@example.org", "lang": "de"}).status_code == 200
    text = outbox[-1][1]["text"]
    assert "/aufladen#login=" in text and "/login?next=" not in text
    assert DESK_DE not in text


def test_desk_mail_link_redeems_like_any_login(client, outbox):
    """Gleicher Token-Pfad: der Link aus der desk-Mail lässt sich wie jeder Login einlösen."""
    r = _post(client, {"email": "hand2@example.org", "desk": True})
    token = re.search(r"#login=(\S+)", outbox[-1][1]["text"]).group(1)
    v = client.post("/api/login/verify", json={"token": token, "nonce": r.json()["login_nonce"]})
    assert v.status_code == 200 and v.json()["email_verified"] is True


def test_desk_flag_must_be_bool(client, outbox):
    assert _post(client, {"email": "hand@example.org", "desk": "ja bitte"}).status_code == 422
    assert not outbox


# ----- 2. Kurzlink /go/desk ----------------------------------------------------------
def test_go_desk_redirects_with_own_source():
    r = TestClient(app).get("/go/desk", follow_redirects=False)
    assert r.status_code == 302
    parts = urlsplit(r.headers["location"])
    assert parts.path == "/" and not parts.netloc
    assert parse_qs(parts.query) == {"utm_source": ["desk"], "utm_campaign": ["mobile-gate"]}
    assert golinks.target("DESK") == r.headers["location"]


def test_funnel_counts_desk_as_source():
    assert admin_funnel.norm_source("desk") == "desk"
    assert admin_funnel.norm_source("deskx") == "other"   # Positivkontrolle


# ----- 3./4. Seite --------------------------------------------------------------------
WANT = {
    "de": {"desk.hint": "Deine KI fügst du am Rechner hinzu.", "desk.mail": "Link an mich schicken",
           "desk.open": "Am Rechner öffnen", "delta.try": "Probier die Stimme"},
    "en": {"desk.hint": "You add your AI on your computer.", "desk.mail": "Email me the link",
           "desk.open": "Open on computer", "delta.try": "Try the voice"},
}


def desk_texts(html: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {"de": {}, "en": {}}
    for lang, body in re.findall(r"Object\.assign\(D\.(de|en), \{(.*?)\n  \}\);", html, re.S):
        for k, v in re.findall(r"'((?:desk|delta)\.[a-zA-Z]+)': '((?:[^'\\]|\\.)*)'", body):
            out[lang][k] = v
    return out


def text_problems(html: str) -> list[str]:
    got = desk_texts(html)
    bad = [f"{lang} {k}: {got[lang].get(k)!r}" for lang, want in WANT.items() for k, v in want.items() if got[lang].get(k) != v]
    for lang in ("de", "en"):
        for k, v in got[lang].items():
            if k.startswith("desk.") and (any(d in v for d in DASHES) or "firmenname" in v.lower()):
                bad.append(f"{lang} {k}: Gedankenstrich/Firmenname")
        if "Öffne" not in got[lang].get("desk.mailText", "Öffne") and "Open it on your computer" not in got[lang].get("desk.mailText", ""):
            bad.append(f"{lang} desk.mailText erklärt den Rechner nicht")
    return bad


def gate_problems(html: str, auth_js: str) -> list[str]:
    bad = []
    head = html[: html.find("</head>")]
    m = re.search(r"classList\.add\('vh-phone'\);(.*?)\n  \} catch", head, re.S)
    if not m or "classList.add('vh-handheld')" not in m.group(1):
        bad.append("vh-handheld nicht innerhalb der Handy-Erkennung gesetzt")
    if "iPhone|iPod|Android.+Mobile" not in head:
        bad.append("Handy-User-Agent fehlt in der Erkennung")
    hides = re.findall(r"^(.*)#btn-vh-call:not\(\.on\)\{display:none !important;\}", html, re.M)
    if not hides or any("html.vh-handheld" not in h for h in hides):
        bad.append("'Deine KI hinzufügen' wird nicht (nur) unter html.vh-handheld ausgeblendet")
    if not re.search(r"\.vh-desk-only[^{]*\{display:none !important;\}", html):
        bad.append("Weichen-Knöpfe ohne Handy nicht verborgen")
    for i in ('id="btn-vh-mail"', 'id="btn-vh-desk"', 'id="vh-desk-sheet"', "'/go/desk'", "sendLink(email, { desk: true })"):
        if i not in html:
            bad.append(f"fehlt: {i}")
    if "body.desk = true" not in auth_js:
        bad.append("auth.js schickt desk nicht mit")
    return bad


def test_texts_de_en():
    assert text_problems(HTML) == []


def test_texts_positive_control():
    broken = HTML.replace("'desk.mail': 'Link an mich schicken'", "'desk.mail': 'Link an mich – schicken'")
    assert text_problems(broken)


def test_gate_wiring():
    assert gate_problems(HTML, AUTH_JS) == []


@pytest.mark.parametrize("corrupt", [
    lambda h, a: (h.replace("document.documentElement.classList.add('vh-handheld');", ""), a),
    lambda h, a: (h.replace("html.vh-handheld:not(.vhm-call) body.vh-first-visit #btn-vh-call:not(.on){display:none !important;}",
                            "body.vh-first-visit #btn-vh-call:not(.on){display:none !important;}"), a),
    lambda h, a: (h, a.replace("body.desk = true", "body.x = 1")),
    lambda h, a: (h.replace("'/go/desk'", "'/go/x'"), a),
])
def test_gate_wiring_positive_control(corrupt):
    assert gate_problems(*corrupt(HTML, AUTH_JS))


def test_en_page_generated_from_voice():
    en = (WEB / "en.html").read_text(encoding="utf-8")
    assert 'id="btn-vh-mail"' in en and "classList.add('vh-handheld')" in en
