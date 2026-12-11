"""Ein Call lebt, bis er endet (Produktentscheidung 05.10.), statt fest 1 h ab Anlage.

Drei Grenzen hingen an 3600 s: Einladungslink (Reload / neuer Teilnehmer), Wallet-Bindung
(room_wallets) und Live-Zuordnung Raum -> Worker. Jetzt gelten sie, solange der Raum läuft;
nach call_end gibt jeder Join 410 und die Bindung ist zu.

Uhr: time.time wird für den ganzen Test um > 1 h vorgestellt (alle Module lesen time.time).
Positivkontrolle: auf dem alten Stand (integ/r9 vor diesem Commit) fallen die "nach 1 h"-
Tests durch (403 invite expired / Bindung expired / Live-Zuordnung weg), die 410-Tests nicht.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

import agent.server as srv
from agent import freetier, redispatch
from agent.billing import db, pricing
from agent.server import app

from .billing_helpers import paid_account
from .test_billing import _env as _billing_env  # noqa: F401  (Stripe/LiveKit-Env, kein LiveKit)
from .test_wallet_worker import _run as _run_worker
from .test_worker import _metric


def _paid_wallet(client=None, session_id: str | None = None, amount_cents: int = 1000,
                 email: str | None = None) -> dict:
    """Angemeldetes Konto mit Guthaben (seit 05.10. nur über Login + eigene Checkout-Session)."""
    _acc, tok = paid_account(amount_cents, email=email, session_id=session_id)
    return {"wallet_token": tok}


LATER_S = 3601 + 600  # gut eine Stunde nach Anlage (alter Deckel 3600 s)


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def clock(monkeypatch):
    real = time.time
    state = {"off": 0.0}
    monkeypatch.setattr(time, "time", lambda: real() + state["off"])
    return state


def _invite(url: str) -> str:
    return url.split("invite=", 1)[1]


# -- 1. Delta-Neustart nach > 1 h: Raum angenommen, dieselbe Wallet zahlt ----------------
def test_delta_restart_after_1h_accepts_room_and_charges_same_wallet(client, clock, monkeypatch):
    monkeypatch.setenv("VH_FREE_EUR_PER_DAY", "0")              # Wallet zahlt ab der ersten Sekunde
    w = _paid_wallet(client)
    acc = db.account_for_token(w["wallet_token"])
    r = client.post("/api/host-call", json={"identity": "host"}, headers={"x-wallet-token": w["wallet_token"]})
    room = r.json()["room"]
    assert db.room_wallet(room) == (acc, "normal")
    clock["off"] = LATER_S
    assert db.room_binding(room)[2] == "active"                 # alt: "expired"
    assert redispatch.room_mode(room) == "normal"               # Janitor besetzt den Raum neu
    before = db.balance_ueur(acc)
    ctx, session, built = _run_worker(monkeypatch, live_mode=False, room=room,
                                      metrics=[_metric("STTMetrics", audio_duration=60.0)])
    assert built == [1]                                         # Worker nimmt den Raum an
    ctx.shutdown.assert_not_called()
    expected = round(0.0097 * pricing.DEFAULT_USD_EUR * 3 * 1.19 * 1_000_000)
    assert db.balance_ueur(acc) == before - expected            # dieselbe Wallet belastet


# -- 2. Reload / neuer Teilnehmer nach > 1 h: Einladung gilt weiter -----------------------
def test_reload_after_1h_with_invite_link_connects(client, clock):
    r = client.post("/api/invite-room", json={"identity": "host"},
                    headers={"x-anon-id": "anon-lease-0000001", "x-forwarded-for": "8.8.4.4"})
    assert r.status_code == 200
    room, inv = r.json()["room"], _invite(r.json()["invite_url"])
    clock["off"] = LATER_S
    t = client.get("/api/token", params={"room": room, "identity": "gast-2", "invite": inv})
    assert t.status_code == 200, t.text                         # alt: 403 invalid invite: expired
    assert t.json()["room"] == room
    assert r.json()["expires_in"] == srv.CALL_LEASE_S


def test_live_room_keeps_live_worker_after_1h(client, clock, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_LIVE_KEY", "live-key-test")
    r = client.post("/api/admin/live-room", json={}, headers={"authorization": "Bearer live-key-test"})
    assert r.status_code == 200
    room, inv = r.json()["room"], _invite(r.json()["url"])
    clock["off"] = LATER_S
    assert srv._agent_for(room) == srv.LIVE_AGENT_NAME          # alt: zurück auf voice-ai
    t = client.get("/api/token", params={"room": room, "identity": "gast-2", "invite": inv})
    assert t.status_code == 200, t.text


# -- 3. Nach call_end: 410, Bindung geschlossen ------------------------------------------
def test_after_call_end_join_is_410_and_binding_closed(client, clock):
    w = _paid_wallet(client)
    r = client.post("/api/invite-room", json={"identity": "host"},
                    headers={"x-wallet-token": w["wallet_token"], "x-forwarded-for": "8.8.4.5"})
    room, inv = r.json()["room"], _invite(r.json()["invite_url"])
    assert db.room_binding(room)[2] == "active"
    redispatch._mark_ended(room, "idle_no_human")               # Janitor: Call vorbei
    assert db.room_binding(room)[2] == "closed"
    assert client.get("/api/token", params={"room": room, "identity": "g", "invite": inv}).status_code == 410
    clock["off"] = LATER_S
    assert client.get("/api/token", params={"room": room, "identity": "g", "invite": inv}).status_code == 410


def test_after_worker_call_end_free_room_is_410(client):
    r = client.post("/api/invite-room", json={"identity": "host"},
                    headers={"x-anon-id": "anon-lease-0000002", "x-forwarded-for": "8.8.4.6"})
    room, inv = r.json()["room"], _invite(r.json()["invite_url"])
    assert client.get("/api/token", params={"room": room, "identity": "g", "invite": inv}).status_code == 200
    freetier.mark_room_ended(room, "hangup")                   # Worker: call_end
    assert client.get("/api/token", params={"room": room, "identity": "g", "invite": inv}).status_code == 410


def test_lease_is_a_backstop_not_forever(client, clock):
    """Notdeckel: ein nie gemeldetes Ende läuft nach CALL_LEASE_S aus (kein Endlos-Call)."""
    w = _paid_wallet(client)
    r = client.post("/api/host-call", json={"identity": "host"}, headers={"x-wallet-token": w["wallet_token"]})
    room = r.json()["room"]
    clock["off"] = srv.CALL_LEASE_S + 60
    assert db.room_binding(room)[2] == "expired"
