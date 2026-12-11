"""Kontoseite /konto (Agent ruft mich an, Teil 1, Produktentscheidung 18.10.2026): Nummer, Bestätigung
(Stub, steckbarer Sender), Anrufregeln, Termine, E-Mail aufdecken. Kein Anbieter."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from agent import style_routes
from agent.billing import db, phone, phone_verify
from agent.server import app

from .billing_helpers import make_account

NUM = "+49 151 2345 6789"
E164 = "+4915123456789"


@pytest.fixture(autouse=True)
def _clean():
    style_routes._HITS.clear()
    phone_verify.set_sender(None)
    yield
    phone_verify.set_sender(None)


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def me():
    acc, tok = make_account("ich@example.com")
    return acc, {"X-Wallet-Token": tok}


@pytest.fixture
def outbox():
    sent: list[tuple[str, str, str]] = []
    phone_verify.set_sender(lambda ch, num, code: sent.append((ch, num, code)))
    return sent


ROUTES = [("GET", "/api/account/phone"), ("PUT", "/api/account/phone"),
          ("POST", "/api/account/phone/verify/send"), ("POST", "/api/account/phone/verify/check"),
          ("GET", "/api/account/call-prefs"), ("PUT", "/api/account/call-prefs"),
          ("GET", "/api/account/scheduled-calls"), ("POST", "/api/account/scheduled-calls"),
          ("DELETE", "/api/account/scheduled-calls/1"), ("GET", "/api/me/email"),
          ("GET", "/api/account/costs")]


@pytest.mark.parametrize("method,path", ROUTES)
def test_all_routes_require_login(client, method, path):
    assert client.request(method, path, json={}).status_code == 401
    assert client.request(method, path, json={}, headers={"X-Wallet-Token": "vhw_x"}).status_code == 401


# ----- Nummer -----------------------------------------------------------------------
def test_phone_put_stores_unverified_masked(client, me):
    acc, h = me
    r = client.put("/api/account/phone", json={"phone": NUM}, headers=h)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    b = r.json()
    assert b["phone_masked"] == "+49***89" and b["verified"] is False and b["has_phone"] is True
    assert E164 not in r.text
    conn = db.connect()
    assert conn.execute("SELECT phone_e164 FROM accounts WHERE id=?", (acc,)).fetchone()[0] == E164
    conn.close()


@pytest.mark.parametrize("bad", ["+4369912345678", "+1 202 555 0100", "015112345678", "+49 900 1234567",
                                 "+49 137 1234567", "+49 180 6123456", "+49 180 5123456", "+49 11833", "+49 118 8012345", "+490151234567", "+49abc",
                                 "+49 1", ""])
def test_phone_put_rejects(client, me, bad):
    _, h = me
    assert client.put("/api/account/phone", json={"phone": bad}, headers=h).status_code == 422


def test_phone_0049_prefix_ok(client, me):
    _, h = me
    assert client.put("/api/account/phone", json={"phone": "0049 151 23456789"}, headers=h).json()["has_phone"]


def test_phone_number_never_logged_clear(client, me, caplog, outbox):
    _, h = me
    caplog.set_level(logging.DEBUG)
    client.put("/api/account/phone", json={"phone": NUM}, headers=h)
    client.post("/api/account/phone/verify/send", json={"channel": "sms"}, headers=h)
    code = outbox[0][2]
    client.post("/api/account/phone/verify/check", json={"code": code}, headers=h)
    assert E164 not in caplog.text and "15123456789" not in caplog.text and code not in caplog.text


# ----- Bestätigung (Stub) ---------------------------------------------------------
def test_verify_without_sender_is_503_and_stores_nothing(client, me):
    acc, h = me
    client.put("/api/account/phone", json={"phone": NUM}, headers=h)
    st = client.get("/api/account/phone", headers=h).json()
    assert st["verify_available"] is False and st["sends_left_today"] == 3
    r = client.post("/api/account/phone/verify/send", json={"channel": "sms"}, headers=h)
    assert r.status_code == 503 and r.json()["detail"] == "not_available"
    assert client.get("/api/account/phone", headers=h).json()["sends_left_today"] == 3


def test_verify_sms_then_check_marks_verified(client, me, outbox):
    _, h = me
    client.put("/api/account/phone", json={"phone": NUM}, headers=h)
    r = client.post("/api/account/phone/verify/send", json={"channel": "sms"}, headers=h)
    assert r.status_code == 200 and r.json()["sends_left_today"] == 2
    assert outbox[0][:2] == ("sms", E164) and len(outbox[0][2]) == 6
    assert "code" not in r.json()
    bad = "000000" if outbox[0][2] != "000000" else "111111"
    w = client.post("/api/account/phone/verify/check", json={"code": bad}, headers=h)
    assert w.status_code == 422 and w.json()["attempts_left"] == 4
    ok = client.post("/api/account/phone/verify/check", json={"code": outbox[0][2]}, headers=h)
    assert ok.status_code == 200 and ok.json()["verified"] is True
    # neue Nummer -> wieder unbestätigt
    assert client.put("/api/account/phone", json={"phone": "+49 160 1234567"}, headers=h).json()["verified"] is False


def test_call_fallback_only_60s_after_sms(me, outbox):
    acc, _ = me
    phone.set_phone(acc, NUM)
    with pytest.raises(phone_verify.VerifyError) as e:
        phone_verify.send_code(acc, "call", now=1000.0)
    assert e.value.code == "too_early"
    phone_verify.send_code(acc, "sms", now=1000.0)
    with pytest.raises(phone_verify.VerifyError) as e:
        phone_verify.send_code(acc, "call", now=1030.0)
    assert e.value.code == "too_early" and e.value.extra["retry_in_s"] >= 30
    assert phone_verify.state(acc, now=1030.0)["call_fallback_in_s"] == 30
    phone_verify.send_code(acc, "call", now=1061.0)
    assert [c for c, _n, _c in outbox] == ["sms", "call"]


def test_max_3_sends_per_day(me, outbox):
    acc, _ = me
    phone.set_phone(acc, NUM)
    for t in (1000.0, 1100.0, 1200.0):
        phone_verify.send_code(acc, "sms", now=t)
    with pytest.raises(phone_verify.VerifyError) as e:
        phone_verify.send_code(acc, "sms", now=1300.0)
    assert e.value.code == "daily_limit" and len(outbox) == 3
    phone_verify.send_code(acc, "sms", now=1000.0 + 86401)   # 24 h später wieder


def test_check_attempts_capped(me, outbox):
    acc, _ = me
    phone.set_phone(acc, NUM)
    phone_verify.send_code(acc, "sms", now=1000.0)
    wrong = "999999" if outbox[0][2] != "999999" else "888888"
    for _ in range(5):
        with pytest.raises(phone_verify.VerifyError):
            phone_verify.check_code(acc, wrong, now=1001.0)
    with pytest.raises(phone_verify.VerifyError) as e:
        phone_verify.check_code(acc, outbox[0][2], now=1001.0)
    assert e.value.code == "too_many_attempts"


def test_code_expires(me, outbox):
    acc, _ = me
    phone.set_phone(acc, NUM)
    phone_verify.send_code(acc, "sms", now=1000.0)
    with pytest.raises(phone_verify.VerifyError) as e:
        phone_verify.check_code(acc, outbox[0][2], now=1000.0 + phone_verify.CODE_TTL_S + 1)
    assert e.value.code == "expired"


# ----- Anrufregeln -----------------------------------------------------------------
GOOD = {"mode": "daily_budget", "daily_budget_eur": 2.5, "max_calls_per_day": 5,
        "reasons": ["blocked", "done"], "quiet_from": "22:00", "quiet_to": "07:30", "tz": "Europe/Berlin"}


def test_prefs_defaults(client, me):
    _, h = me
    p = client.get("/api/account/call-prefs", headers=h).json()
    assert (p["mode"], p["max_calls_per_day"], p["quiet_from"], p["quiet_to"]) == ("always", 3, "21:00", "08:00")
    assert p["reasons"] == ["done", "blocked", "decision", "scheduled"] and p["max_calls_cap"] == 10


def test_prefs_save_and_reload(client, me):
    _, h = me
    r = client.put("/api/account/call-prefs", json=GOOD, headers=h)
    assert r.status_code == 200
    p = client.get("/api/account/call-prefs", headers=h).json()
    assert p["mode"] == "daily_budget" and p["daily_budget_eur"] == 2.5 and p["max_calls_per_day"] == 5
    assert p["reasons"] == ["done", "blocked"] and p["quiet_to"] == "07:30"


@pytest.mark.parametrize("patch", [{"mode": "sometimes"}, {"max_calls_per_day": 11}, {"max_calls_per_day": 0},
                                   {"max_calls_per_day": True}, {"reasons": ["party"]},
                                   {"quiet_from": "25:00"}, {"quiet_to": "7:30"}, {"tz": "Mars/Base"},
                                   {"daily_budget_eur": -1}, {"daily_budget_eur": 0}, {"daily_budget_eur": 101}])
def test_prefs_validation(client, me, patch):
    _, h = me
    assert client.put("/api/account/call-prefs", json={**GOOD, **patch}, headers=h).status_code == 422


def test_prefs_scoped_per_account(client, me):
    _, h = me
    client.put("/api/account/call-prefs", json=GOOD, headers=h)
    _o, otok = make_account("fremd@example.com")
    assert client.get("/api/account/call-prefs", headers={"X-Wallet-Token": otok}).json()["mode"] == "always"


# ----- Termine ------------------------------------------------------------------------
def _at(minutes: int) -> str:
    return (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()


def test_scheduled_add_list_cancel(client, me):
    _, h = me
    a = client.post("/api/account/scheduled-calls", json={"at": _at(120)}, headers=h)
    b = client.post("/api/account/scheduled-calls", json={"at": _at(30)}, headers=h)
    assert a.status_code == 201 and b.status_code == 201
    items = client.get("/api/account/scheduled-calls", headers=h).json()["items"]
    assert [i["id"] for i in items] == [b.json()["id"], a.json()["id"]]   # früheste zuerst
    assert client.delete(f"/api/account/scheduled-calls/{b.json()['id']}", headers=h).status_code == 200
    assert client.delete(f"/api/account/scheduled-calls/{b.json()['id']}", headers=h).status_code == 404
    assert [i["id"] for i in client.get("/api/account/scheduled-calls", headers=h).json()["items"]] == [a.json()["id"]]


@pytest.mark.parametrize("at", ["gestern", "2020-01-01T10:00:00+00:00", "2026-12-01T10:00:00", None, 5])
def test_scheduled_validation(client, me, at):
    _, h = me
    assert client.post("/api/account/scheduled-calls", json={"at": at}, headers=h).status_code == 422


def test_scheduled_other_account_cannot_cancel_or_see(client, me):
    _, h = me
    sid = client.post("/api/account/scheduled-calls", json={"at": _at(60)}, headers=h).json()["id"]
    _o, otok = make_account("fremd@example.com")
    oh = {"X-Wallet-Token": otok}
    assert client.get("/api/account/scheduled-calls", headers=oh).json()["items"] == []
    assert client.delete(f"/api/account/scheduled-calls/{sid}", headers=oh).status_code == 404
    assert len(client.get("/api/account/scheduled-calls", headers=h).json()["items"]) == 1


def test_scheduled_cap(me):
    acc, _ = me
    for i in range(phone.MAX_PENDING_SCHEDULED):
        phone.add_scheduled(acc, _at(10 + i))
    with pytest.raises(phone.PhoneError):
        phone.add_scheduled(acc, _at(100))


# ----- E-Mail aufdecken ---------------------------------------------------------------
def test_me_email_reveal_no_store(client, me):
    _, h = me
    r = client.get("/api/me/email", headers=h)
    assert r.status_code == 200 and r.json() == {"email": "ich@example.com"}
    assert r.headers["cache-control"] == "no-store"
    # /api/me bleibt maskiert
    assert "ich@example.com" not in client.get("/api/me", headers=h).text


def test_body_too_large_413(client, me):
    _, h = me
    r = client.put("/api/account/call-prefs", content=b"{" + b" " * 5000 + b"}",
                   headers={**h, "content-type": "application/json"})
    assert r.status_code == 413


# ----- Seite + Einstieg ---------------------------------------------------------------
def test_konto_page_linked_from_account_popover_and_routed():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    for page in ("voice.html", "en.html"):
        html = (root / "web" / page).read_text()
        pop = html.split('id="vh-acct-pop"', 1)[1].split("</div>\n<!--", 1)[0]
        assert 'href="/account"' in pop and 'target="_blank"' in pop, page   # Call läuft im alten Tab weiter
        # Menü oben rechts: direkt zum Telefon-Abschnitt (Produktentscheidung 19.10.)
        assert 'id="vh-acct-phone" target="_blank" rel="noopener" data-i18n="acct.phone"' in pop, page
        assert 'href="/account#phone"' in pop and 'id="vhm-acct-phone" href="/account#phone"' in html, page
        assert "'acct.phone': 'Telefon & Benachrichtigungen'" in html and "'acct.phone': 'Phone & notifications'" in html, page
        assert 'href="/konto"' not in html, page
        # Handy (html.vh-phone): Konto-Karte im Mehr-Sheet trägt denselben Link (Produktentscheidung 19.10.)
        assert ('id="vhm-acct-konto" href="/account" target="_blank" rel="noopener"' in html
                and "T('acct.konto')" in html), page
        assert "'acct.konto': 'Konto & Anrufe'" in html and "'acct.konto': 'Account & calls'" in html, page
    caddy = (root / "infra/caddy/Caddyfile.tmpl").read_text()
    assert "rewrite /account /account.html" in caddy and "redir /konto /account?{query} 301" in caddy
    konto = (root / "web" / "account.html").read_text()
    assert 'next=%2Faccount' in konto and 'id="quiet-sum"' in konto and "Nicht anrufen zwischen" in konto
    assert '<meta name="robots" content="noindex">' in konto
    js = (root / "web" / "konto.js").read_text()   # EN-Version (Produktentscheidung 19.10.): Wörterbuch + Sprachwahl wie aufladen
    assert "localStorage.getItem('vh.lang')" in js and "'Konto & Anrufe': 'Account & calls'" in js
    for vendor in ("Stripe", "Telnyx", "LiveKit", "Twilio"):   # keine Zulieferer kundensichtbar
        assert vendor not in konto and vendor not in (root / "web" / "konto.js").read_text()
