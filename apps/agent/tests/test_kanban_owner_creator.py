"""Inhaber eines Raums = sein ERSTELLER (Produktentscheidung 26.10.), auch wenn ein Gast mit eigenem Guthaben
zahlt. Das Guthaben-Konto bestimmt weder die Inhaberschaft (vh.owner=1, voiceauth) noch das
Kanban-Konto (vh.owner_acct, kanban_account.account_for_room).

Echter Weg: POST /api/host-call (Ersteller A angemeldet), Gast G tritt per Einladung bei und
bindet sein Wallet (POST /api/room/pay), beide laden neu (POST /api/token). Anonym erstellte
Raeume: kein Kanban-Konto, kein Owner per Konto (fail-closed); das Erstell-Token traegt vh.owner=1
wie auf origin/main vor K2 (voiceauth: Ersteller per Stimme)."""

from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from agent import freetier, voiceauth
from agent import kanban_account as ka
from agent import server as srv
from agent.billing import db
from agent.server import app

from .billing_helpers import make_account, paid_account
from .test_freetier import ANON_A, ANON_B, _env  # noqa: F401  (Fixture _env wirkt autouse ueber den Import)


def _claims(token: str) -> dict:
    p = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("VH_FREE_EXEMPT_ACCOUNTS", raising=False)
    monkeypatch.delenv("VH_FREE_EXEMPT_KEYS", raising=False)
    monkeypatch.setattr(srv, "_require_active_room", lambda room: None)
    monkeypatch.setattr(srv, "_ensure_room", lambda room: None)
    monkeypatch.setattr(srv, "_lk_participants", lambda room: [{"identity": "gast-g", "kind": "STANDARD"}])
    return TestClient(app)


def _h(wallet: str | None, anon: str = ANON_A, ip: str = "1.1.1.1") -> dict:
    h = {"x-forwarded-for": ip, "x-anon-id": anon}
    if wallet:
        h["x-wallet-token"] = wallet
    return h


def _host(client, wallet: str | None) -> tuple[str, str, dict]:
    r = client.post("/api/host-call", json={"identity": "host-a"}, headers=_h(wallet))
    assert r.status_code == 200, r.text
    body = r.json()
    invite = parse_qs(urlparse(body["invite_url"]).query)["invite"][0]
    return body["room"], invite, _claims(body["token"]).get("attributes") or {}


def _join(client, room: str, invite: str, ident: str, wallet: str | None, anon: str) -> dict:
    r = client.post("/api/token", json={"room": room, "identity": ident, "invite": invite},
                    headers=_h(wallet, anon=anon, ip="2.2.2.2"))
    assert r.status_code == 200, r.text
    return _claims(r.json()["token"]).get("attributes") or {}


def test_gast_zahlt_mit_eigenem_wallet_ersteller_bleibt_inhaber_und_kanban_konto(client):
    acc_a, tok_a = make_account("ersteller@example.com")
    room, invite, created = _host(client, tok_a)
    assert created == {"vh.owner": "1", ka.ATTR_OWNER_ACCT: ka.tag(acc_a)}
    assert ka.account_for_room(room) == acc_a
    acc_g, tok_g = paid_account(1000, email="gast@example.com")
    r = client.post("/api/room/pay", headers={"x-wallet-token": tok_g},
                    json={"room": room, "identity": "gast-g"})
    assert r.json() == {"ok": True, "kind": "wallet"}
    assert db.room_wallet(room)[0] == acc_g                       # G zahlt wirklich
    assert ka.account_for_room(room) == acc_a                     # Kanban-Konto bleibt der Ersteller
    g = _join(client, room, invite, "gast-g", tok_g, ANON_B)
    a = _join(client, room, invite, "host-a", tok_a, ANON_A)
    assert "vh.owner" not in g and ka.ATTR_OWNER_ACCT not in g    # zahlender Gast ist nie Inhaber
    assert a == {"vh.owner": "1", ka.ATTR_OWNER_ACCT: ka.tag(acc_a)}
    assert srv._is_room_owner(room, _Req(tok_a)) and not srv._is_room_owner(room, _Req(tok_g))
    # voiceauth: Bestaetigen per Stimme nur der Ersteller
    humans = [("host-a", a), ("gast-g", g)]
    assert voiceauth.check(humans, "host-a") == (True, voiceauth.OK)
    assert voiceauth.check(humans, "gast-g") == (False, voiceauth.NOT_OWNER)


def test_ausnahmekonto_gast_bindet_still_bleibt_trotzdem_gast(client, monkeypatch):
    """/api/room/pay mit Ausnahme-Konto schreibt free_rooms.account, wenn der Raum anonym
    erstellt wurde. Das macht den Gast weder zum Inhaber noch zum Kanban-Konto."""
    room, invite, created = _host(client, None)                   # anonym erstellt
    assert created == {"vh.owner": "1"}                           # wie origin/main: Erstell-Token ist Owner
    assert ka.account_for_room(room) is None                      # kein Kanban-Konto (fail-closed)
    monkeypatch.setenv("VH_FREE_EXEMPT_ACCOUNTS", "github:9001")
    db.record_oauth_identity("github", "9001", "exempt@example.com")
    acc_g, tok_g = db.login_verified_email("exempt@example.com")
    r = client.post("/api/room/pay", headers={"x-wallet-token": tok_g},
                    json={"room": room, "identity": "gast-g", "exempt_only": True})
    assert r.json()["kind"] == "exempt" and freetier.room_account(room) == acc_g
    assert ka.account_for_room(room) is None
    g = _join(client, room, invite, "gast-g", tok_g, ANON_B)
    assert g == {}
    assert not srv._is_room_owner(room, _Req(tok_g))


def test_anonymer_raum_gast_mit_wallet_wird_kein_owner(client):
    room, invite, created = _host(client, None)
    assert created == {"vh.owner": "1"}
    acc_g, tok_g = paid_account(1000, email="gast2@example.com")
    assert client.post("/api/room/pay", headers={"x-wallet-token": tok_g},
                       json={"room": room, "identity": "gast-g"}).json()["kind"] == "wallet"
    assert ka.account_for_room(room) is None                      # Zahler ist kein Kanban-Konto
    assert _join(client, room, invite, "gast-g", tok_g, ANON_B) == {}
    # anonymer Ersteller laedt neu: ohne Konto kein Owner per Konto (wie origin/main)
    assert _join(client, room, invite, "host-a", None, ANON_A) == {}


def test_creator_erste_zuordnung_gewinnt_und_lesefehler_none(monkeypatch):
    assert db.set_room_creator("r-c", "acc-1") is True
    assert db.set_room_creator("r-c", "acc-2") is False
    assert db.room_creator("r-c") == "acc-1" and ka.account_for_room("r-c") == "acc-1"
    assert db.room_creator("r-unbekannt") is None

    def boom(room):
        raise RuntimeError("db")
    monkeypatch.setattr(db, "room_creator", boom)
    assert ka.account_for_room("r-c") is None                     # nie raten


class _Req:
    """Minimaler Request fuer billing_routes.logged_in_account (liest nur den Wallet-Header)."""

    def __init__(self, token: str) -> None:
        self.headers = {"x-wallet-token": token}
        self.cookies: dict = {}


def test_invite_room_ersteller_token_traegt_konto_tag(client):
    acc_a, tok_a = make_account("ersteller3@example.com")
    r = client.post("/api/invite-room", json={"identity": "host-a"}, headers=_h(tok_a))
    assert r.status_code == 200, r.text
    assert _claims(r.json()["token"])["attributes"] == {"vh.owner": "1", ka.ATTR_OWNER_ACCT: ka.tag(acc_a)}
    r2 = client.post("/api/invite-room", json={"identity": "host-b"}, headers=_h(None, anon=ANON_B, ip="3.3.3.3"))
    assert _claims(r2.json()["token"])["attributes"] == {"vh.owner": "1"}     # anonym: kein Kanban-Tag
