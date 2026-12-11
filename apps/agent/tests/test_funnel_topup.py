"""Funnel (23.10., Korrektur nach Prüfung): Aufladung und Anmeldung beim Schreiben als Stufe am
Raum, ohne Kontobezug in funnel.sqlite. Aufladung: mitgeschickter Raum, sonst letzter Raum dieses
Browsers (X-Anon-Id), sonst nur als Tagessumme "nicht zugeordnet". /api/room/pay: ein Fehler in
der Funnel-Markierung nach dem Binden des Wallets gibt nie 500.
Positivkontrolle: auf dem Stand vor der Korrektur fehlen funnel_store.unassigned/is_labeled und
CheckoutRequest.room (rot)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from agent import admin_funnel, freetier, funnel_store
from agent import server as srv
from agent.billing import db
from agent.server import app

from .billing_helpers import make_account, paid_account
from .test_topup_requires_login import _env, _webhook, stripe_calls  # noqa: F401

ANON = "anon-funnel-0001"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("VH_FREE_EXEMPT_ACCOUNTS", raising=False)
    monkeypatch.delenv("VH_FREE_EXEMPT_KEYS", raising=False)
    funnel_store.reset_for_tests()


def _room(room: str, anon: str = ANON) -> None:
    funnel_store.label(room, "reddit", "")
    freetier.register_room(room, "normal", freetier.identity_keys(anon, "9.9.9.9"))


def _topup(client, wallet, sid, *, room=None, anon=None):
    h = {"x-wallet-token": wallet}
    if anon:
        h["x-anon-id"] = anon
    body = {"amount_eur": 20}
    if room:
        body["room"] = room
    r = client.post("/api/checkout", json=body, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["session_id"] == sid
    assert _webhook(client, sid).json()["credited"] is True


def _stages(room):
    return set(funnel_store.timeline(0, 2e10)[room]["stages"])


def _unassigned():
    return funnel_store.unassigned("2000-01-01", "2999-12-31").get("topup", 0)


def test_topup_marked_at_current_room_then_browser_room_else_unassigned(stripe_calls):  # noqa: F811
    _acc, wallet = make_account("t@example.com")
    _room("room-tp01")
    _room("room-tp02")                                  # jüngster Raum dieses Browsers
    c = TestClient(app)
    _topup(c, wallet, "cs_login_1", room="room-tp01")   # aktueller Raum (Bonus-Karte im Call)
    assert "topup" in _stages("room-tp01") and "topup" not in _stages("room-tp02")
    _topup(c, wallet, "cs_login_2", anon=ANON)          # /aufladen ohne Raum: letzter Raum des Browsers
    assert "topup" in _stages("room-tp02")
    assert _unassigned() == 0
    _topup(c, wallet, "cs_login_3", anon="anon-fremd-9999")   # Browser ohne Raum
    _topup(c, wallet, "cs_login_4", room="room-unbekannt")    # Raum ohne Etikett, kein Anon
    assert _unassigned() == 2
    assert db.checkout_room("cs_login_3") is None and db.checkout_room("cs_login_1") == "room-tp01"
    # Doppelzustellung zählt nicht doppelt
    assert _webhook(c, "cs_login_3").json()["duplicate"] is True
    assert _unassigned() == 2
    raw = (funnel_store.db_path()).read_bytes()
    assert b"acc_" not in raw and b"cs_login" not in raw


def test_topup_of_exempt_account_counts_nowhere(stripe_calls, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VH_FREE_EXEMPT_ACCOUNTS", "github:880001")
    db.record_oauth_identity("github", "880001", "own@example.com")
    _acc, wallet = db.login_verified_email("own@example.com")
    _room("room-tp09")
    c = TestClient(app)
    _topup(c, wallet, "cs_login_1", room="room-tp09")
    _topup(c, wallet, "cs_login_2", anon="anon-fremd-9999")
    assert "topup" not in _stages("room-tp09") and _unassigned() == 0


def test_durations_topup_from_stage_and_unassigned_sum(stripe_calls):  # noqa: F811
    _acc, wallet = make_account("d@example.com")
    _room("room-tp05")
    c = TestClient(app)
    _topup(c, wallet, "cs_login_1", room="room-tp05")
    _topup(c, wallet, "cs_login_2")
    from datetime import UTC, datetime  # noqa: PLC0415
    day = datetime.now(UTC).date()
    d = admin_funnel.durations(day, None, 7)
    assert d["topups_unassigned"] == 1


@pytest.fixture
def pay_client(monkeypatch):
    monkeypatch.setattr(srv, "_lk_participants", lambda room: [{"identity": "gast-abcd", "kind": "STANDARD"}])
    return TestClient(app)


def _pay(client, token, room):
    return client.post("/api/room/pay", headers={"x-wallet-token": token},
                       json={"room": room, "identity": "gast-abcd"})


def test_room_pay_marks_login_and_never_500_on_funnel_error(pay_client, monkeypatch):
    _acc, tok = paid_account(1000)
    _room("room-pay1", "anon-pay-00000001")
    r = _pay(pay_client, tok, "room-pay1")
    assert r.status_code == 200 and r.json() == {"ok": True, "kind": "wallet"}
    assert "login" in _stages("room-pay1")                                    # Positivkontrolle
    _acc2, tok2 = paid_account(1000)
    _room("room-pay2", "anon-pay-00000002")

    def boom(_acc):
        raise RuntimeError("billing db locked")

    monkeypatch.setattr(admin_funnel, "account_created_ts", boom)
    r = _pay(pay_client, tok2, "room-pay2")
    assert r.status_code == 200 and r.json() == {"ok": True, "kind": "wallet"}
    assert db.room_binding("room-pay2")[0] == _acc2                           # Wallet gebunden
    assert "login" not in _stages("room-pay2")
