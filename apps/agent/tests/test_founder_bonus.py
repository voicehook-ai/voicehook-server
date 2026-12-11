"""Gründer-Bonus (Produktentscheidung 21.10.2026): +50 % auf die erste Aufladung bis 31.10.2026 23:59 Berlin.

Webhook (einmal je Konto, idempotent, Stichtag, Env-Schalter, Erstattung), Karte nach dem
ersten Agent-Call (GET /api/bonus/offer) und Deltas Hinweis 2 Minuten vor Ende der
Gratis-Minuten (worker.LowBalanceWatch). Jede Regel mit Positivkontrolle.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

import agent.server as srv
import agent.worker as w
from agent import freetier, funnel_store, lang, relay
from agent.billing import db, founder_bonus
from agent.server import app

from .billing_helpers import make_account
from .test_billing import _charge_event, _event, _post_webhook
from .test_billing import _env as _billing_env  # noqa: F401  (Stripe/LiveKit-Env, kein Dispatch)

ANON = "anon-bonusbonus-0001"
H = {"x-anon-id": ANON, "x-forwarded-for": "8.8.4.4"}


@pytest.fixture(autouse=True)
def _bonus_on(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS", "1")
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS_UNTIL", "2099-10-31")
    monkeypatch.delenv("VOICEHOOK_FOUNDER_BONUS_PCT", raising=False)
    monkeypatch.setattr(srv, "_HOST_LIMIT", 10_000)


@pytest.fixture
def client():
    return TestClient(app)


def _topup(client, acc, sid, cents):
    db.register_checkout(sid, acc, cents)
    r = _post_webhook(client, _event(sid, amount_cents=cents))
    assert r.status_code == 200, r.text
    return r.json()


# ----- Stichtag ----------------------------------------------------------------------
def test_default_deadline_is_end_of_31_october_berlin(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_FOUNDER_BONUS_UNTIL")
    assert founder_bonus.ends_at_utc() == datetime(2026, 10, 31, 23, 0, tzinfo=UTC)   # 00:00 MEZ = 23:00 UTC
    assert founder_bonus.active(datetime(2026, 10, 31, 22, 59, 59, tzinfo=UTC))         # 23:59:59 Berlin: gilt
    assert not founder_bonus.active(datetime(2026, 10, 31, 23, 0, tzinfo=UTC))          # 00:00 Berlin: vorbei
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS_UNTIL", "kaputt")
    assert founder_bonus.last_day().isoformat() == "2026-10-31"


def test_env_switch_and_pct(monkeypatch):
    assert founder_bonus.active() and founder_bonus.pct() == 50
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS_PCT", "500")
    assert founder_bonus.pct() == 50                       # außerhalb 1..100 -> Default
    for off in ("0", "off", "aus", "false"):
        monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS", off)
        assert not founder_bonus.active() and founder_bonus.terms() is None


# ----- Webhook -----------------------------------------------------------------------
def test_first_topup_gets_bonus_once_even_if_webhook_repeats(client):
    acc, _ = make_account("erst@example.com")
    assert _topup(client, acc, "cs_fb_1", 2000)["credited"] is True
    assert db.balance_ueur(acc) == 30_000_000                       # 20 EUR + 50 % = 30 EUR
    assert _topup(client, acc, "cs_fb_1", 2000)["duplicate"] is True   # Stripe stellt erneut zu
    assert db.balance_ueur(acc) == 30_000_000                       # kein zweiter Bonus
    row = db.founder_bonus_row(acc)
    assert row["session_id"] == "cs_fb_1" and row["pct"] == 50 and row["bonus_ueur"] == 10_000_000
    _topup(client, acc, "cs_fb_2", 1000)                            # zweite Aufladung: ohne Bonus
    assert db.balance_ueur(acc) == 40_000_000


def test_bonus_off_by_env_credits_plain_amount(client, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS", "0")
    acc, _ = make_account("aus@example.com")
    _topup(client, acc, "cs_fb_off", 2000)
    assert db.balance_ueur(acc) == 20_000_000 and db.founder_bonus_row(acc) is None
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS", "1")              # Positivkontrolle: an -> Bonus
    acc2, _ = make_account("an@example.com")
    _topup(client, acc2, "cs_fb_on", 2000)
    assert db.balance_ueur(acc2) == 30_000_000


def test_checkout_after_deadline_gets_no_bonus(client, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS_UNTIL", "2020-01-31")   # längst vorbei
    acc, _ = make_account("spaet@example.com")
    _topup(client, acc, "cs_fb_late", 2000)
    assert db.balance_ueur(acc) == 20_000_000 and db.founder_bonus_row(acc) is None


def test_only_first_topup_counts_not_a_later_one(client, monkeypatch):
    """Konto lud schon VOR dem Bonus auf: spätere Aufladung bekommt keinen Bonus."""
    acc, _ = make_account("alt@example.com")
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS", "0")
    _topup(client, acc, "cs_fb_old", 1000)
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS", "1")
    _topup(client, acc, "cs_fb_new", 2000)
    assert db.balance_ueur(acc) == 30_000_000                       # 10 + 20, kein Bonus
    assert not founder_bonus.eligible(acc)


def test_full_refund_takes_bonus_back(client):
    acc, _ = make_account("erstatt@example.com")
    _topup(client, acc, "cs_fb_ref", 2000)
    assert db.balance_ueur(acc) == 30_000_000                       # Positivkontrolle: Bonus gebucht
    _post_webhook(client, _charge_event("charge.refunded", pi="pi_cs_fb_ref", oid="ch_fb", amount_refunded=1000))
    assert db.balance_ueur(acc) == 15_000_000                       # halbe Erstattung: halber Bonus mit
    _post_webhook(client, _charge_event("charge.refunded", pi="pi_cs_fb_ref", oid="ch_fb", amount_refunded=2000))
    assert db.balance_ueur(acc) == 0


# ----- Karte nach dem ersten Agent-Call --------------------------------------------
def _host_call(client, wallet=None):
    hdr = {**H, **({"x-wallet-token": wallet} if wallet else {})}
    r = client.post("/api/host-call", json={"identity": "u"}, headers=hdr)
    assert r.status_code == 200, r.text
    return r.json()["room"], hdr


def _agent_joins(client, room):
    r = client.get("/api/token", params={"room": room, "identity": "claude-mbp-ab12", "invite": "1"})
    assert r.status_code == 200, r.text


def test_offer_card_only_after_first_agent_call(client):
    acc, wallet = make_account("karte@example.com")
    room, hdr = _host_call(client, wallet)
    assert client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json() == {"show": False}  # noch kein Agent
    _agent_joins(client, room)
    o = client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json()
    assert o["show"] is True and o["pct"] == 50 and o["last_day"] == "2099-10-31" and o["logged_in"] is True
    assert o["free_min_left"] >= 0 and o["checkout_available"] is True
    ex = o["example"]
    assert ex["pay_eur"] == 20 and ex["credit_eur"] == 30.0
    assert ex["approx_hours"] == round(30 / ex["approx_eur_per_hour"], 1) and ex["approx_hours"] > 1
    room2, _ = _host_call(client, wallet)                          # zweiter Agent-Call: keine Karte mehr
    _agent_joins(client, room2)
    assert client.get("/api/bonus/offer", params={"room": room2}, headers=hdr).json() == {"show": False}
    assert db.first_agent_room(acc) == room


def test_offer_card_never_for_topped_up_account_or_when_off(client, monkeypatch):
    acc, wallet = make_account("voll@example.com")
    room, hdr = _host_call(client, wallet)
    _agent_joins(client, room)
    assert client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json()["show"] is True  # Positivkontrolle
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS", "0")
    assert client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json() == {"show": False}
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS", "1")
    _topup(client, acc, "cs_fb_card", 1000)
    assert client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json() == {"show": False}


def test_offer_card_for_guest_needs_agent_in_room(client):
    room, hdr = _host_call(client)
    assert client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json() == {"show": False}
    _agent_joins(client, room)
    o = client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json()
    assert o["show"] is True and o["logged_in"] is False
    assert client.get("/api/bonus/offer", params={"room": "x y"}).status_code == 400


# ----- Karte ohne Rabatt nach Bonus-Ende (07.12.2026) ---------------------------------------------
def test_plain_card_after_bonus_end_for_account(client, monkeypatch):
    """Stichtag vorbei: nach dem ersten Agent-Call kommt die Karte ohne Rabatt (kein pct, kein Beispiel)."""
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS_UNTIL", "2026-10-31")
    acc, wallet = make_account("ohne-rabatt@example.com")
    room, hdr = _host_call(client, wallet)
    assert client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json() == {"show": False}  # kein Agent
    _agent_joins(client, room)
    o = client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json()
    assert o["show"] is True and o["bonus"] is False and o["logged_in"] is True
    assert "pct" not in o and "example" not in o and "last_day" not in o
    assert o["min_topup_eur"] == 10 and o["free_min_left"] >= 0 and o["topup_url"]
    room2, _ = _host_call(client, wallet)                          # zweiter Agent-Call: keine Karte
    _agent_joins(client, room2)
    assert client.get("/api/bonus/offer", params={"room": room2}, headers=hdr).json() == {"show": False}
    _topup(client, acc, "cs_plain_card", 1000)                     # nach einer Aufladung: nie
    assert client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json() == {"show": False}


def test_plain_card_for_guest_and_never_when_switched_off(client, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS_UNTIL", "2026-10-31")
    room, hdr = _host_call(client)
    _agent_joins(client, room)
    o = client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json()
    assert o["show"] is True and o["bonus"] is False and o["logged_in"] is False
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS", "0")             # Schalter aus heißt weiter: keine Karte
    assert client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json() == {"show": False}


def test_running_bonus_never_falls_back_to_plain_card(client):
    """Läuft der Bonus und das Konto bekommt ihn nicht (schon aufgeladen), kommt auch keine Karte ohne Rabatt."""
    acc, wallet = make_account("laeuft@example.com")
    room, hdr = _host_call(client, wallet)
    _agent_joins(client, room)
    _topup(client, acc, "cs_plain_run", 1000)
    assert client.get("/api/bonus/offer", params={"room": room}, headers=hdr).json() == {"show": False}


def test_funnel_has_stage_reads_only_marked_rooms():
    funnel_store.label("room-fb01", None, None)
    assert not funnel_store.has_stage("room-fb01", "agent")
    funnel_store.mark("room-fb01", "agent")
    assert funnel_store.has_stage("room-fb01", "agent")
    assert not funnel_store.has_stage("room-fb02", "agent")


# ----- Deltas Hinweis 2 Minuten vor Ende ------------------------------------------------
class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _watch(room="fb-room", left_ueur=100_000, account=None):
    freetier.register_room(room, "normal", freetier.identity_keys(ANON, "8.8.4.4"), account=account)
    free = w.FreeBudget(room, "normal")
    free.counting, free.left_ueur = True, left_ueur
    clock = _Clock()
    watch = w.LowBalanceWatch(free, w.WalletCharger(room, "normal"), clock=clock)
    clock.t += 60
    watch._costs.append((clock.t, 60_000))                          # 1 000 µEUR/s -> left_ueur/1000 s
    return watch, free


def test_delta_hint_two_minutes_before_free_end_with_offer():
    watch, free = _watch(left_ueur=130_000)                          # 130 s: noch nicht
    assert asyncio.run(watch.check()) is None
    free.left_ueur = 110_000                                         # 110 s: Hinweis mit Angebot
    p = asyncio.run(watch.check())
    assert p["kind"] == "low_balance" and p["reason"] == "free" and p["bonus_pct"] == 50
    assert p["text"] == founder_bonus.announcement() and "50 Prozent" in p["text"] and "erste Aufladung" in p["text"]
    assert asyncio.run(watch.check()) is None                        # einmal pro Call


def test_delta_hint_without_bonus_keeps_60s_warning(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS", "0")
    watch, free = _watch(left_ueur=110_000)
    assert asyncio.run(watch.check()) is None                        # 110 s: ohne Bonus noch nichts
    free.left_ueur = 50_000
    p = asyncio.run(watch.check())
    assert p["text"] == relay.FREE_END_ANNOUNCEMENT and p["bonus_pct"] is None


def test_delta_hint_not_for_account_that_topped_up_before(client):
    acc, _ = make_account("hint@example.com")
    _topup(client, acc, "cs_fb_hint", 1000)
    db.charge(acc, db.balance_ueur(acc), room="x", mode="normal", usd=0.0)   # Guthaben leer, aber aufgeladen
    watch, free = _watch(room="fb-room-2", left_ueur=110_000, account=acc)
    assert asyncio.run(watch.check()) is None                        # kein früher Bonus-Hinweis
    free.left_ueur = 50_000
    assert asyncio.run(watch.check())["text"] == relay.FREE_END_ANNOUNCEMENT


def test_announcement_texts_short_no_dashes_both_languages(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_FOUNDER_BONUS_UNTIL")
    de = founder_bonus.announcement()
    assert de == ("Deine Gratis-Minuten sind in etwa zwei Minuten aufgebraucht. "
                  "Bis zum 31. Oktober gibt es 50 Prozent extra auf deine erste Aufladung.")
    lang.set_current("en")
    en = founder_bonus.announcement()
    assert en == ("Your free minutes run out in about two minutes. "
                  "Until October 31 you get 50 percent extra on your first top-up.")
    for t in (de, en):
        assert "\u2014" not in t and "\u2013" not in t and "voicehook" not in t.lower()
