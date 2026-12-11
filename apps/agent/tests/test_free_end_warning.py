"""Gratis-Ende ohne Überraschung (Produktentscheidung 10.10., Raum vivid-tide-bright-VEZC).

- Vorwarnung ca. 60 s vor dem Ende, Text je Grund (Gratis-Minuten bzw. Guthaben), Verbrauch
  konservativ (der höhere aus 3 min und 1 min).
- Es zahlt, wer den Link öffnet. Ein später beitretender angemeldeter Mensch wird NIE still
  belastet; erst sein Klick (POST /api/room/pay) bindet sein Wallet, dann geht es nahtlos
  weiter. Ausnahme-Konten binden still (kostet niemanden etwas).
- Vor jedem free_limit-Ende liest der Worker die Bindung neu (DB = Wahrheit)."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

import agent.worker as w
from agent import freetier, relay
from agent import server as srv
from agent.billing import db
from agent.server import app

from .billing_helpers import make_account, paid_account
from .test_billing_r4 import _Clock
from .test_freetier import ANON_A, ANON_B, _env, _metric, _rt, _run_free  # noqa: F401

EXEMPT_ENV = "VH_FREE_EXEMPT_ACCOUNTS"
OWNER_GH = "777001"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv(EXEMPT_ENV, raising=False)
    monkeypatch.delenv("VH_FREE_EXEMPT_KEYS", raising=False)
    monkeypatch.delenv("VH_LOW_BALANCE_WARN_SECONDS", raising=False)


def _exempt_login(monkeypatch, email="owner2@example.com"):
    monkeypatch.setenv(EXEMPT_ENV, f"github:{OWNER_GH}")
    db.record_oauth_identity("github", OWNER_GH, email)
    return db.login_verified_email(email)


# ----- Schwellenrechnung ------------------------------------------------------------

def test_default_warns_60_s_before_and_burn_is_conservative():
    assert w.DEFAULT_LOW_BALANCE_WARN_SECONDS == 60.0
    clock = _Clock()
    watch = w.LowBalanceWatch(None, w.WalletCharger("x", "normal"), clock=clock)
    clock.t += 180
    watch._costs.append((clock.t - 170, 10_000))                     # früh im Fenster wenig
    watch._costs.append((clock.t - 10, 120_000))                     # in der letzten Minute viel
    long = 130_000 / 180
    assert watch.burn_ueur_per_s() == pytest.approx(max(long, 120_000 / 60))


def test_payload_reason_free_vs_wallet():
    free = w.FreeBudget("r1", "normal")
    free.counting, free.left_ueur = True, 30_000
    clock = _Clock()
    watch = w.LowBalanceWatch(free, w.WalletCharger("r1", "normal"), clock=clock)
    clock.t += 30
    watch._costs.append((clock.t, 30_000))                          # 1 000 µEUR/s -> 30 s
    p = asyncio.run(watch.check())
    assert p["reason"] == "free" and p["text"] == relay.FREE_END_ANNOUNCEMENT
    acc, _tok = paid_account(1000)
    db.bind_room("r2", acc, "normal")
    wc = w.WalletCharger("r2", "normal")
    wc.lookup()
    clock2 = _Clock()
    watch2 = w.LowBalanceWatch(None, wc, clock=clock2)
    clock2.t += 30
    watch2._costs.append((clock2.t, 9_990_000))                     # 10 EUR in 30 s verbraucht
    p2 = asyncio.run(watch2.check())
    assert p2["reason"] == "wallet" and p2["text"] == relay.LOW_BALANCE_ANNOUNCEMENT


def test_wallet_with_balance_behind_free_never_warns():
    acc, _tok = paid_account(1000)
    db.bind_room("r3", acc, "normal")
    wc = w.WalletCharger("r3", "normal")
    wc.lookup()
    free = w.FreeBudget("r3", "normal")
    free.counting, free.left_ueur = True, 1_000                     # Gratis fast leer
    clock = _Clock()
    watch = w.LowBalanceWatch(free, wc, clock=clock)
    clock.t += 30
    watch._costs.append((clock.t, 30_000))
    assert asyncio.run(watch.check()) is None                       # 10 EUR dahinter: keine Warnung


# ----- Ende bzw. nahtlos weiter --------------------------------------------------------

def _empty_free_room(room: str, anon: str = ANON_B) -> list[str]:
    keys = freetier.identity_keys(anon, "9.9.9.9")
    freetier.register_room(room, "normal", keys)
    freetier.add_ueur(keys, 10_000_000)                             # Topf heute leer
    return keys


@pytest.mark.parametrize("live_mode", [False, True])
def test_logged_in_opener_with_balance_never_kicked_wallet_books(monkeypatch, live_mode):
    acc, _tok = paid_account(1000)
    room = f"pay-open-{live_mode}"
    _empty_free_room(room)
    db.bind_room(room, acc, "live" if live_mode else "normal")      # erster Öffner angemeldet
    metrics = [_rt(2000, 500)] * 3 if live_mode else [_metric("STTMetrics", audio_duration=60.0)] * 3
    ctx, session = _run_free(monkeypatch, room=room, humans=1, wait_s=0.3, live_mode=live_mode,
                             metrics=metrics, gap_s=0.05)
    ctx.shutdown.assert_not_called()
    assert db.balance_ueur(acc) < 10_000_000                         # Wallet wurde gebucht
    said = [c.args[0] for c in session.say.call_args_list] + [
        str(c.kwargs.get("user_input", "")) for c in session.generate_reply.call_args_list]
    assert not any(w.FREE_LIMIT_ANNOUNCEMENT in s for s in said)


def test_later_logged_in_guest_without_click_is_not_charged(monkeypatch):
    acc, _tok = paid_account(1000)                                  # sitzt im Call, klickt nicht
    _empty_free_room("pay-noclick")
    ctx, session = _run_free(monkeypatch, room="pay-noclick", humans=2, wait_s=0.3, live_mode=False,
                             metrics=[_metric("STTMetrics", audio_duration=60.0)], gap_s=0.05)
    said = [c.args[0] for c in session.say.call_args_list]
    assert w.FREE_LIMIT_ANNOUNCEMENT in said                         # Gast-Topf leer: Ende
    assert db.balance_ueur(acc) == 10_000_000                        # nie still belastet


def test_settle_cost_rereads_binding_click_continues_with_wallet():
    keys = freetier.identity_keys(ANON_A, "7.7.7.7")
    freetier.register_room("pay-click", "normal", keys)
    free = w.FreeBudget("pay-click", "normal")
    assert free.load()
    free._read_state()
    free._set_left(1)
    wallet = w.WalletCharger("pay-click", "normal")
    wallet.lookup()                                                  # beim Start: kein Wallet
    freetier.add_ueur(keys, 10_000_000)
    acc, _tok = paid_account(1000)
    db.bind_room("pay-click", acc, "normal")                         # Klick im Call
    assert w.settle_cost(free, wallet, 0.05) is None                 # nahtlos weiter
    assert wallet.account == acc and free.done


def test_settle_cost_exempt_bound_later_never_kicks(monkeypatch):
    acc, _tok = _exempt_login(monkeypatch)
    keys = freetier.identity_keys(ANON_A, "6.6.6.6")
    freetier.register_room("pay-exempt", "normal", keys)
    free = w.FreeBudget("pay-exempt", "normal")
    assert free.load() and not free.unlimited
    wallet = w.WalletCharger("pay-exempt", "normal")
    wallet.lookup()
    freetier.add_ueur(keys, 10_000_000)
    assert freetier.set_room_account("pay-exempt", acc)              # still gebunden
    assert w.settle_cost(free, wallet, 0.05) is None
    assert free.unlimited and free.counting


def test_settle_cost_guest_still_ends():
    keys = freetier.identity_keys(ANON_A, "5.5.5.5")
    freetier.register_room("pay-guest", "normal", keys)
    free = w.FreeBudget("pay-guest", "normal")
    assert free.load()
    wallet = w.WalletCharger("pay-guest", "normal")
    freetier.add_ueur(keys, 10_000_000)
    assert w.settle_cost(free, wallet, 0.05) == "free_limit"          # Positivkontrolle


# ----- POST /api/room/pay --------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(srv, "_lk_participants", lambda room: [
        {"identity": "gast-abcd", "kind": "STANDARD"}, {"identity": "agent-AJ_x", "kind": "AGENT"}])
    return TestClient(app)


def _pay(client, token, room, identity="gast-abcd", exempt_only=False):
    h = {"x-wallet-token": token} if token else {}
    return client.post("/api/room/pay", headers=h, json={"room": room, "identity": identity,
                                                          "exempt_only": exempt_only})


def test_room_pay_rules(client, monkeypatch):
    _empty_free_room("pay-api-room")
    acc, tok = paid_account(1000)
    assert _pay(client, None, "pay-api-room").status_code == 401
    assert _pay(client, tok, "pay-api-room", identity="gast-weg").status_code == 403
    assert _pay(client, tok, "pay-api-room", identity="agent-AJ_x").status_code == 403
    assert _pay(client, tok, "unknown-room-XXXX").status_code == 404
    r = _pay(client, tok, "pay-api-room", exempt_only=True)         # stiller Aufruf: nicht belasten
    assert r.json() == {"ok": True, "kind": "none"} and db.room_binding("pay-api-room") is None
    r = _pay(client, tok, "pay-api-room")                            # Klick
    assert r.json() == {"ok": True, "kind": "wallet"} and db.room_binding("pay-api-room")[0] == acc
    acc2, tok2 = paid_account(1000)
    assert _pay(client, tok2, "pay-api-room").status_code == 409      # zahlt schon jemand
    _empty_acc, empty_tok = make_account("leer@example.com")
    _empty_free_room("pay-api-room2")
    assert _pay(client, empty_tok, "pay-api-room2").status_code == 402


def test_room_pay_exempt_binds_silently(client, monkeypatch):
    acc, tok = _exempt_login(monkeypatch)
    _empty_free_room("pay-api-ex")
    r = _pay(client, tok, "pay-api-ex", exempt_only=True)
    assert r.json() == {"ok": True, "kind": "exempt"}
    assert freetier.room_account("pay-api-ex") == acc and db.room_binding("pay-api-ex") is None
