"""Review-Demo-Raum (review_room.py): fester Slug, langlebige Einladungen, Widerruf per
Generation, eigener Kostentopf mit Monats-/Tagesdeckel, Tageslimits, ein Call zugleich,
keine Einladungen im Log."""

from __future__ import annotations

import logging
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from agent import bridge, freetier, review_room
from agent import server as srv
from agent.billing import ledger, pricing
from agent.server import app
from agent.tokens import mint_invite, mint_review_invite, verify_invite

from .test_bridge import FakePart, FakeRoom
from .test_wallet_worker import _run
from .test_worker import _metric

SECRET = "test-secret-do-not-use"
KEY = "admin-key-test"
ADMIN = {"Authorization": f"Bearer {KEY}"}
ROOM = review_room.DEFAULT_SLUG


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    """Ein-Agent-Modus (solo.py) ist seit 17.10. Default; diese Tests prüfen mehrere Agenten
    bzw. Sessions je Raum und schalten ihn ausdrücklich ab (VOICEHOOK_SOLO_DEFAULT=0)."""
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("INVITE_SECRET", SECRET)
    monkeypatch.setenv("VOICEHOOK_LIVE_KEY", KEY)
    monkeypatch.setenv("LIVEKIT_API_KEY", "API_TEST")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "secret_test_value")
    monkeypatch.setenv("LIVEKIT_URL", "wss://rtc.test")
    monkeypatch.setenv("VOICEHOOK_PUBLIC_URL", "https://voicehook.test")
    monkeypatch.setenv("VH_REQUIRE_OPERATOR_INVITE", "1")
    for k in ("VH_REVIEW_ROOM_SLUG", "VH_REVIEW_EUR_MONTH", "VH_REVIEW_EUR_DAY",
              "VH_REVIEW_CALLS_PER_DAY", "VH_REVIEW_JOINS_PER_DAY", "VOICEHOOK_BRIDGE_LIVEKIT_URL"):
        monkeypatch.delenv(k, raising=False)
    dispatched: list[str] = []
    monkeypatch.setattr(srv, "_ensure_agent_dispatched", lambda room, *a, **k: dispatched.append(room))
    monkeypatch.setattr(review_room, "_delete_lk_room", lambda room: None)
    monkeypatch.setattr(bridge, "REGISTRY", bridge.Registry())
    monkeypatch.setattr(bridge, "ROOM_FACTORY", FakeRoom)
    monkeypatch.setattr(bridge, "ROOM_OPTIONS", lambda: None)
    monkeypatch.setattr(bridge, "ALIVE_EVERY_S", 0)
    FakeRoom.instances = []
    FakeRoom.fail_connect = False
    FakeRoom.peers = [FakePart("voice-ai-1", kind=4), FakePart("reviewer", kind=0)]
    srv._ROOM_LANG.clear()
    yield dispatched


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _inv(url: str) -> str:
    return parse_qs(urlparse(url).query)["invite"][0]


def _create(c: TestClient, **body) -> dict:
    r = c.post("/api/admin/review-room", headers=ADMIN, json=body or None)
    assert r.status_code == 200, r.text
    return r.json()


def _human(c: TestClient, url: str, identity: str = "gast-1"):
    return c.get("/api/token", params={"room": ROOM, "identity": identity, "invite": _inv(url)})


def _agent_join(c: TestClient, url: str):
    return c.post("/api/bridge/join", json={"invite_url": url, "name": "Claude", "model": "opus-5.5"})


# ----- Einladungsformat -----------------------------------------------------------------

def test_review_invite_roundtrip_and_tamper(client):
    st = review_room.rotate(60)
    h = mint_review_invite(ROOM, st["expires_at"], st["gen"], "h")
    o = mint_review_invite(ROOM, st["expires_at"], st["gen"], "o")
    assert verify_invite(h, ROOM).valid and verify_invite(h, ROOM).role == "h"
    assert verify_invite(o, ROOM).role == "o"
    assert verify_invite(h, "other-room-name-ABCD").reason == "room mismatch"
    parts = h.split(".")
    forged = ".".join([*parts[:3], parts[3][:-2] + ("AA" if parts[3][-2:] != "AA" else "BB")])
    assert verify_invite(forged, ROOM).reason == "bad signature"
    assert verify_invite(h, ROOM, secret="other").reason == "bad signature"
    assert verify_invite(h, ROOM, now=st["expires_at"] + 1).reason == "expired"
    # klassische 3-teilige Einladung unverändert (Positivkontrolle)
    classic = verify_invite(mint_invite("fresh-signal-clear-ABCD", 60), "fresh-signal-clear-ABCD")
    assert classic.valid and classic.role == ""


def test_admin_auth(client, monkeypatch):
    assert client.post("/api/admin/review-room").status_code == 401
    assert client.get("/api/admin/review-room", headers={"Authorization": "Bearer nope"}).status_code == 401
    monkeypatch.delenv("VOICEHOOK_LIVE_KEY")
    assert client.post("/api/admin/review-room", headers=ADMIN).status_code == 404


def test_create_returns_fixed_slug_links_and_validity(client):
    body = _create(client)
    assert body["room"] == ROOM and body["active"] and body["generation"] == 1
    assert body["room_url"].startswith(f"https://voicehook.test/r/{ROOM}?invite=")
    assert "lang=en" in body["room_url"] and "go=1" in body["room_url"]
    assert body["agent_url"].startswith(f"https://voicehook.test/r/{ROOM}?invite=")
    assert verify_invite(_inv(body["room_url"]), ROOM).role == "h"
    assert verify_invite(_inv(body["agent_url"]), ROOM).role == "o"
    st = review_room.state()
    assert 59 * 86400 < st["expires_at"] - __import__("time").time() <= 60 * 86400
    assert body["budget"]["month_cap_eur"] == 15.0 and body["budget"]["day_cap_eur"] == 3.0
    assert body["limits"]["concurrent_calls"] == 1
    # reveal liefert dieselben Links (keine Rotation), ohne reveal keine Links
    again = client.get("/api/admin/review-room?reveal=1", headers=ADMIN).json()
    assert again["room_url"] == body["room_url"] and again["agent_url"] == body["agent_url"]
    plain = client.get("/api/admin/review-room", headers=ADMIN).json()
    assert "room_url" not in plain and "agent_url" not in plain


def test_rotate_invalidates_old_invites(client):
    old = _create(client)
    new = _create(client, ttl_days=30)
    assert new["generation"] == 2 and new["room"] == old["room"]
    assert verify_invite(_inv(old["room_url"]), ROOM).reason == "revoked"
    assert verify_invite(_inv(old["agent_url"]), ROOM).reason == "revoked"
    assert verify_invite(_inv(new["room_url"]), ROOM).valid
    assert _human(client, old["room_url"]).status_code == 403
    assert _human(client, new["room_url"]).status_code == 200


def test_revoke_invalidates_everything_and_ends_call(client, monkeypatch):
    deleted = []
    monkeypatch.setattr(review_room, "_delete_lk_room", lambda room: deleted.append(room))
    body = _create(client)
    assert _human(client, body["room_url"]).status_code == 200
    r = client.delete("/api/admin/review-room", headers=ADMIN)
    assert r.status_code == 200 and r.json()["revoked"] and not r.json()["active"]
    assert deleted == [ROOM] and freetier.room_ended(ROOM) == "review_revoked"
    assert verify_invite(_inv(body["room_url"]), ROOM).reason == "revoked"
    assert _human(client, body["room_url"]).status_code == 403
    assert _agent_join(client, body["agent_url"]).status_code == 403
    assert not review_room.is_review_room(ROOM)
    # reveal nach Widerruf: keine Links
    assert "room_url" not in client.get("/api/admin/review-room?reveal=1", headers=ADMIN).json()
    # neu anlegen geht wieder (Positivkontrolle)
    assert _human(client, _create(client)["room_url"]).status_code == 200


def test_expired_room_is_inactive(client):
    review_room.rotate(1, now=1_000_000)
    assert not review_room.is_review_room(ROOM)
    assert not review_room.invite_current(ROOM, 1)


# ----- Mensch öffnet, Delta startet, Agent tritt bei ---------------------------------------

def test_human_link_starts_delta_in_english_room(client, _env):
    body = _create(client)
    r = _human(client, body["room_url"])
    assert r.status_code == 200, r.text
    assert r.json()["room"] == ROOM
    assert _env == [ROOM]                      # Delta wird dispatcht
    assert srv._ROOM_LANG.get(ROOM) == "en"    # Reviewer-Raum spricht Englisch
    assert srv._room_has_payer(ROOM)
    assert freetier.room_keys(ROOM) is None    # kein Operator-/Gratis-Eintrag (eigener Topf)


def test_agent_invite_cannot_open_the_room(client, _env):
    body = _create(client)
    r = _human(client, body["agent_url"])
    assert r.status_code == 403 and "agent invite" in r.json()["detail"]
    assert _env == []


def test_agent_join_with_agent_link_and_with_room_link(client):
    body = _create(client)
    assert _human(client, body["room_url"]).status_code == 200
    j = _agent_join(client, body["agent_url"])
    assert j.status_code == 200, j.text
    assert j.json()["room"] == ROOM
    # der Link aus dem Browser (Kopierknopf im Call) gilt auch für den Agenten
    assert _agent_join(client, body["room_url"]).status_code == 200


def test_agent_join_into_ended_room_says_open_link_first(client):
    body = _create(client)
    assert _human(client, body["room_url"]).status_code == 200
    freetier.mark_room_ended(ROOM, "idle_no_human")
    r = _agent_join(client, body["agent_url"])
    assert r.status_code == 409 and "open the room link" in r.json()["detail"]
    # Mensch öffnet erneut -> neuer Call, Raum wieder offen, Agent kommt rein
    assert _human(client, body["room_url"]).status_code == 200
    assert freetier.room_ended(ROOM) is None
    assert _agent_join(client, body["agent_url"]).status_code == 200


def test_one_call_at_a_time_second_open_joins_same_call(client):
    body = _create(client)
    assert _human(client, body["room_url"], "gast-1").status_code == 200
    assert _human(client, body["room_url"], "gast-2").json()["room"] == ROOM
    u = review_room.usage()
    assert u["calls_today"] == 1 and u["joins_today"] == 2


def test_calls_per_day_limit(client, monkeypatch):
    monkeypatch.setenv("VH_REVIEW_CALLS_PER_DAY", "2")
    body = _create(client)
    for _ in range(2):
        assert _human(client, body["room_url"]).status_code == 200
        freetier.mark_room_ended(ROOM, "idle_no_human")
    r = _human(client, body["room_url"])
    assert r.status_code == 429 and "calls" in r.json()["detail"]
    assert review_room.usage()["calls_today"] == 2


def test_joins_per_day_limit(client, monkeypatch):
    monkeypatch.setenv("VH_REVIEW_JOINS_PER_DAY", "2")
    body = _create(client)
    assert _human(client, body["room_url"]).status_code == 200
    assert _agent_join(client, body["agent_url"]).status_code == 200
    assert _human(client, body["room_url"]).status_code == 429
    assert _agent_join(client, body["agent_url"]).status_code == 429


# ----- Budget ------------------------------------------------------------------------------

def test_budget_caps_block_new_calls(client, monkeypatch):
    body = _create(client)
    review_room.book_real_ueur(3 * 1_000_000)          # Tagesdeckel 3 EUR erreicht
    r = _human(client, body["room_url"])
    assert r.status_code == 402 and "budget" in r.json()["detail"]
    monkeypatch.setenv("VH_REVIEW_EUR_DAY", "10")      # Tag frei, Monat (15) noch nicht
    assert _human(client, body["room_url"]).status_code == 200
    review_room.book_real_ueur(12 * 1_000_000)         # Monat 15 EUR erreicht
    assert review_room.usage()["reason"] == "month_cap"
    assert _human(client, body["room_url"]).status_code == 402


def test_broken_budget_env_blocks(client, monkeypatch):
    monkeypatch.setenv("VH_REVIEW_EUR_MONTH", "kaputt")
    body = _create(client)
    assert _human(client, body["room_url"]).status_code == 402


def test_worker_books_real_cost_into_review_pot_not_free_or_wallet(client, monkeypatch):
    review_room.rotate(60)
    stt = _metric("STTMetrics", audio_duration=60.0)
    ctx, session, built = _run(monkeypatch, live_mode=False, metrics=[stt], room=ROOM)
    assert built == [1]                                  # Raum nicht abgelehnt (fail-closed)
    ctx.shutdown.assert_not_called()
    u = review_room.usage()
    assert u["month_used_ueur"] == pricing.real_ueur(0.0097)
    assert freetier.pot_status()["month_used_ueur"] == 0  # allgemeiner Gratis-Topf unberührt


def test_worker_ends_call_with_announcement_when_cap_reached(client, monkeypatch):
    monkeypatch.setenv("VH_REVIEW_EUR_DAY", "0.005")
    review_room.rotate(60)
    stt = _metric("STTMetrics", audio_duration=60.0)       # ~0.0083 EUR echte Kosten
    ctx, session, _ = _run(monkeypatch, live_mode=False, metrics=[stt, stt], room=ROOM)
    session.say.assert_called_once()
    assert session.say.call_args.args[0] in ("Das Demo-Budget ist aufgebraucht. Ich beende den Call.",
                                             "The demo budget is used up. I'm ending the call.")
    ctx.shutdown.assert_called_once_with(reason="call_guard:review_budget")
    assert freetier.room_ended(ROOM) == "review_budget"


def test_worker_refuses_unknown_room_still(client, monkeypatch):
    # Positivkontrolle: ohne Review-Raum bleibt der fail-closed-Weg aktiv
    ctx, _, built = _run(monkeypatch, live_mode=False, metrics=[], room=ROOM)
    assert built == []
    ctx.shutdown.assert_called_once_with(reason="free_room_unknown")


def test_review_budget_fail_closed_on_db_error(monkeypatch):
    review_room.rotate(60)
    b = review_room.ReviewBudget(ROOM)
    assert b.load()

    def boom(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr(review_room, "book_real_ueur", boom)
    assert b.book(0.01) is True
    assert b.book(0.01) is False                           # nur einmal melden


def test_ledger_payer_category_review():
    assert "review" in ledger.PAYER_CATEGORIES
    assert ledger.payer_category(operator=True, owner=False, wallet=False, free=False,
                                 review=True) == "review"
    assert ledger.payer_category(operator=True, owner=False, wallet=False, free=False) == "operator"


# ----- Keine Einladungen im Log -------------------------------------------------------------

def test_no_invites_in_logs(client, caplog):
    caplog.set_level(logging.DEBUG)
    body = _create(client)
    client.get("/api/admin/review-room?reveal=1", headers=ADMIN)
    assert _human(client, body["room_url"]).status_code == 200
    j = _agent_join(client, body["agent_url"])
    assert j.status_code == 200
    session = j.json()["session"]
    freetier.mark_room_ended(ROOM, "idle_no_human")
    assert _agent_join(client, body["agent_url"]).status_code == 409
    client.delete("/api/admin/review-room", headers=ADMIN)
    assert _human(client, body["room_url"]).status_code == 403
    # Server-Logger (der httpx-Logger des Testclients steht auf Client-Seite, nicht im Server)
    text = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("httpx"))
    assert "[review] rotated" in text and "[review] revoked" in text   # Positivkontrolle
    for secret in (_inv(body["room_url"]), _inv(body["agent_url"]), session, SECRET, KEY):
        assert secret not in text
        assert secret[-12:] not in text
