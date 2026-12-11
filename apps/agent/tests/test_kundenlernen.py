"""Kundenlernen (kundenlernen.py, docs/kundenlernen.md): Produkt-Ereignisse serverseitig an
PostHog. Geprüft werden die festen Grenzen:

  - aus ohne VOICEHOOK_POSTHOG_KEY: kein Thread, kein Aufruf
  - Whitelist je Ereignis verwirft fremde Schlüssel und zählt sie
  - nie E-Mail/IP/Raum/Token im serialisierten Batch
  - Ausnahme-Konto und Ausnahme-Merkmal senden nichts
  - volle Schlange verwirft und zählt, Sendefehler wirft nicht
  - die Aufrufstellen (Login, Checkout, Webhook, Call-Ende) liefern die Ereignisse

Der HTTP-Aufruf (kundenlernen._post) ist in jedem Test ersetzt, nichts geht ins Netz.
"""

from __future__ import annotations

import json
import logging
import queue
import threading

import pytest
from fastapi.testclient import TestClient

from agent import freetier, kundenlernen
from agent.billing import db
from agent.billing.ledger import CallLedger
from agent.server import app

from .billing_helpers import make_account, paid_account
from .test_topup_requires_login import _env, _webhook, stripe_calls  # noqa: F401

KEY = "phc_test_do_not_use"
MAIL = "geheim.kundin@example.com"
IP = "203.0.113.77"
ROOM = "prime-orbit-vivid-Z9ZG"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("VH_FREE_EXEMPT_ACCOUNTS", raising=False)
    monkeypatch.delenv("VH_FREE_EXEMPT_KEYS", raising=False)
    monkeypatch.delenv(kundenlernen.ENV_HOST, raising=False)
    monkeypatch.setattr(kundenlernen, "LINGER_S", 0.01)
    kundenlernen.reset_for_tests()
    yield
    kundenlernen.reset_for_tests()


@pytest.fixture
def sent(monkeypatch):
    """Schaltet ein und fängt jeden Sendeaufruf ab -> Liste (url, payload)."""
    calls: list[tuple[str, dict]] = []
    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    monkeypatch.setattr(kundenlernen, "_post", lambda url, payload: calls.append((url, payload)))
    return calls


def _events(calls) -> list[dict]:
    assert kundenlernen.flush(5.0)
    return [e for _url, p in calls for e in p["batch"]]


def _names(calls) -> list[str]:
    return [e["event"] for e in _events(calls)]


# ----- Standard aus ------------------------------------------------------------------------
def test_off_without_key_no_thread_no_call(monkeypatch):
    calls = []
    monkeypatch.setattr(kundenlernen, "_post", lambda *a: calls.append(a))
    started = []
    monkeypatch.setattr(kundenlernen, "_ensure_thread", lambda: started.append(1))
    acc, _ = make_account()
    assert kundenlernen.enabled() is False
    assert kundenlernen.capture(acc, "logged_in", {"method": "email"}) is False
    kundenlernen.logged_in(acc, True, "vhl_x")
    kundenlernen.note_login_method("vhl_x", "google")
    kundenlernen.call_started(acc, "normal", acc, None, "web")
    kundenlernen.agent_joined(ROOM, kind="cli", owner_agent=True, has_owner_key=True)
    kundenlernen.call_ended({"payer_category": "wallet", "account_id": acc, "end_reason": "wallet_empty"})
    assert calls == [] and started == []
    assert kundenlernen._Q.empty() and not kundenlernen._METHODS
    assert all(v == 0 for v in kundenlernen.counts().values())


def test_no_thread_named_kundenlernen_started_when_off():
    before = {t.ident for t in threading.enumerate() if t.name == "kundenlernen"}
    acc, _ = make_account()
    kundenlernen.capture(acc, "agent_key_created")
    after = {t.ident for t in threading.enumerate() if t.name == "kundenlernen"}
    assert after == before


# ----- Payload -----------------------------------------------------------------------------
def test_payload_shape_and_host(sent, monkeypatch):
    acc, _ = make_account(MAIL)
    assert kundenlernen.capture(acc, "checkout_started", {"amount_cents": 2000}) is True
    (ev,) = _events(sent)
    url, payload = sent[0]
    assert url == "https://eu.i.posthog.com/batch/"
    assert payload["api_key"] == KEY
    assert ev["event"] == "checkout_started" and ev["distinct_id"] == acc
    assert ev["properties"] == {"amount_cents": 2000, "$geoip_disable": True, "$lib": "voicehook-server"}
    assert "$ip" not in ev["properties"] and "timestamp" in ev
    monkeypatch.setenv(kundenlernen.ENV_HOST, "https://ph.example.test/")
    kundenlernen.capture(acc, "agent_key_created")
    _events(sent)
    assert sent[-1][0] == "https://ph.example.test/batch/"
    monkeypatch.setenv(kundenlernen.ENV_HOST, "http://unverschluesselt.test")   # nie ohne TLS
    kundenlernen.capture(acc, "agent_key_created")
    _events(sent)
    assert sent[-1][0] == "https://eu.i.posthog.com/batch/"


def test_whitelist_drops_foreign_keys_and_counts(sent, caplog):
    acc, _ = make_account(MAIL)
    with caplog.at_level(logging.WARNING, logger="voicehook.kundenlernen"):
        kundenlernen.capture(acc, "call_started", {
            "pay": "free", "mode": "normal", "entry": "web",
            "email": MAIL, "ip": IP, "room": ROOM, "user_agent": "Mozilla/5.0", "name": "Erika",
        })
    (ev,) = _events(sent)
    assert set(ev["properties"]) == {"pay", "mode", "entry", "$geoip_disable", "$lib"}
    assert kundenlernen.counts()["dropped_props"] == 5
    assert "5 Property verworfen" in caplog.text and "gesamt=5" in caplog.text
    assert MAIL not in caplog.text and IP not in caplog.text


def test_allowed_key_with_unsafe_value_is_dropped(sent):
    """Auch unter einem erlaubten Schlüssel geht nur bool/Zahl/kurzes Wort durch."""
    acc, _ = make_account(MAIL)
    kundenlernen.capture(acc, "logged_in", {"method": MAIL})
    kundenlernen.capture(acc, "call_started", {"mode": "Hallo Welt, was kostet das?", "entry": IP + "/x",
                                               "pay": {"a": 1}, "has_balance": True})
    evs = _events(sent)
    assert [set(e["properties"]) - {"$geoip_disable", "$lib"} for e in evs] == [set(), {"has_balance"}]
    assert kundenlernen.counts()["dropped_props"] == 4


def test_unknown_event_dropped(sent):
    acc, _ = make_account()
    assert kundenlernen.capture(acc, "transcript_line", {"text": "hallo"}) is False
    assert _events(sent) == [] and kundenlernen.counts()["dropped_event"] == 1


def test_never_email_ip_room_token_in_batch(sent, stripe_calls):  # noqa: F811
    """Ganze Kundenreise über die echten Routen; der serialisierte Batch enthält weder "@"
    noch einen der Testwerte."""
    client = TestClient(app)
    token, nonce = db.create_login_link(MAIL)
    r = client.post("/api/login/verify", json={"token": token, "nonce": nonce},
                    headers={"x-forwarded-for": IP, "user-agent": "GeheimerBrowser/1.0"})
    assert r.status_code == 200, r.text
    wallet = r.json()["wallet_token"]
    acc = db.verified_account_for_token(wallet)
    h = {"x-wallet-token": wallet, "x-forwarded-for": IP, "user-agent": "GeheimerBrowser/1.0"}
    r = client.post("/api/checkout", json={"amount_eur": 20, "room": ROOM}, headers=h)
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    assert _webhook(client, sid, email=MAIL).json()["credited"] is True
    freetier.register_room(ROOM, "normal", ["k" * 64], account=acc)
    kundenlernen.agent_joined(ROOM, kind="cli", owner_agent=True, has_owner_key=False)
    kundenlernen.call_started(acc, "normal", acc, ["k" * 64], "web")

    evs = _events(sent)
    assert [e["event"] for e in evs] == ["account_created", "logged_in", "checkout_started", "topup_paid",
                                         "agent_joined", "call_started"]
    assert {e["distinct_id"] for e in evs} == {acc}
    blob = json.dumps([p for _u, p in sent])
    assert "@" not in blob
    for secret in (MAIL, "geheim", IP, ROOM, "GeheimerBrowser", token, nonce, wallet, sid, "pi_" + sid, "cs_",
                   "vhl_", "vhw_", "$ip"):
        assert secret not in blob, secret
    assert all(e["properties"]["$geoip_disable"] is True for e in evs)
    topup = evs[3]["properties"]
    assert (topup["amount_cents"], topup["nth_topup"], topup["balance_before_ueur"]) == (2000, 1, 0)
    assert evs[0]["properties"]["method"] == "email"


def test_second_topup_counts_and_balance_before(sent, stripe_calls):  # noqa: F811
    client = TestClient(app)
    acc, wallet = paid_account(500)
    r = client.post("/api/checkout", json={"amount_eur": 20}, headers={"x-wallet-token": wallet})
    sid = r.json()["session_id"]
    assert _webhook(client, sid).json()["credited"] is True
    assert _webhook(client, sid).json()["duplicate"] is True   # Wiederzustellung: kein zweites Ereignis
    evs = [e for e in _events(sent) if e["event"] == "topup_paid"]
    assert len(evs) == 1
    assert evs[0]["properties"]["nth_topup"] == 2
    assert evs[0]["properties"]["balance_before_ueur"] == 500 * 10_000


def test_oauth_method_is_remembered_by_link(sent):
    token = db.create_login_link_for_nonce(MAIL, nonce_hash="n" * 64, requester_hash=None)
    kundenlernen.note_login_method(token, "google")
    acc, _wallet, created = db.login_verified_email_ex(MAIL)
    kundenlernen.logged_in(acc, created, token)
    kundenlernen.logged_in(acc, False, token)   # Eintrag ist verbraucht: Rückfall email
    evs = _events(sent)
    assert [(e["event"], e["properties"]["method"]) for e in evs] == [
        ("account_created", "google"), ("logged_in", "google"), ("logged_in", "email")]
    assert token not in json.dumps(sent) and not kundenlernen._METHODS


# ----- Ausnahmen ---------------------------------------------------------------------------
def test_exempt_account_sends_nothing(sent, monkeypatch):
    db.record_oauth_identity("github", "424242", "owner@example.com")
    owner, _ = make_account("owner@example.com")
    kunde, _ = make_account("kunde@example.com")
    monkeypatch.setenv("VH_FREE_EXEMPT_ACCOUNTS", "github:424242")
    assert freetier.account_exempt(owner) and not freetier.account_exempt(kunde)
    kundenlernen.capture(owner, "logged_in", {"method": "github"})
    kundenlernen.capture(owner, "topup_paid", {"amount_cents": 2000})
    kundenlernen.capture(kunde, "logged_in", {"method": "email"})
    evs = _events(sent)
    assert [e["distinct_id"] for e in evs] == [kunde]
    assert kundenlernen.counts()["skipped_exempt"] == 2


def test_exempt_key_and_internal_room_send_nothing(sent, monkeypatch):
    acc, _ = make_account()
    key = "anon:" + "a" * 64
    monkeypatch.setenv("VH_FREE_EXEMPT_KEYS", key)
    kundenlernen.call_started(acc, "normal", None, [key, "b" * 64], "web")
    freetier.register_room(ROOM, "normal", [key], account=acc)
    kundenlernen.agent_joined(ROOM, kind="mcp", owner_agent=False, has_owner_key=False)
    assert _events(sent) == []
    assert kundenlernen.counts()["skipped_exempt"] == 2


def test_no_account_sends_nothing(sent):
    kundenlernen.call_started(None, "normal", None, ["c" * 64], "web")   # anonymer Gratis-Call
    freetier.register_room(ROOM, "normal", ["c" * 64])                   # Gast-Raum ohne Konto
    kundenlernen.agent_joined(ROOM, kind="cli", owner_agent=False, has_owner_key=False)
    kundenlernen.call_ended({"payer_category": "anonymous", "account_id": None, "end_reason": "idle"})
    assert _events(sent) == []
    assert kundenlernen.counts()["no_account"] == 3


def test_call_ended_only_for_customers(sent):
    acc, _ = make_account()
    for pay in ("review", "operator", "owner"):
        kundenlernen.call_ended({"payer_category": pay, "account_id": acc, "end_reason": "idle"})
    assert _events(sent) == []


# ----- Call-Ende über das Ledger -----------------------------------------------------------
class _Meter:
    basis: dict = {}
    usd = 0.0123


def _write(room, acc, payer, reason, *, free=0, wallet=0):
    led = CallLedger(room, "normal", job="job1")
    return led.write(lambda: led.row(meter=_Meter(), payer=payer, account_id=acc, human_speech_s=1.0,
                                     charged_free_ueur=free, charged_wallet_ueur=wallet,
                                     billed_ueur=free + wallet, end_reason=reason))


def test_ledger_write_sends_call_ended_and_limits(sent):
    acc, _ = make_account(MAIL)
    assert _write(ROOM, acc, "free", "free_limit", free=300_000) is True
    assert _write(ROOM + "2", acc, "wallet", "wallet_empty", free=10, wallet=990) is True
    assert _write(ROOM + "3", acc, "wallet", "shutdown:Job Done!", wallet=5) is True
    evs = _events(sent)
    assert [e["event"] for e in evs] == ["call_ended", "free_limit_reached", "call_ended", "balance_empty",
                                         "call_ended"]
    p = evs[0]["properties"]
    assert (p["pay"], p["mode"], p["end_reason"], p["cost_ueur"], p["free_ueur"], p["wallet_ueur"]) == (
        "free", "normal", "free_limit", 300_000, 300_000, 0)
    assert isinstance(p["duration_s"], int)
    assert evs[1]["properties"]["at"] == "call"
    assert evs[4]["properties"]["end_reason"] == "shutdown"
    assert ROOM not in json.dumps(sent) and "job1" not in json.dumps(sent)


def test_free_limit_at_start_for_logged_in_account(sent, monkeypatch):
    monkeypatch.setenv("VH_FREE_EUR_PER_DAY", "1.0")
    client = TestClient(app)
    acc, wallet = make_account(MAIL)
    h = {"x-wallet-token": wallet, "x-forwarded-for": IP, "x-anon-id": "anon-kl-0001"}
    keys = freetier.identity_keys("anon-kl-0001", IP, account=acc)
    freetier.add_ueur(keys, freetier.limit_ueur())
    r = client.post("/api/host-call", json={"identity": "human-kl1"}, headers=h)
    assert r.status_code == 402, r.text
    evs = _events(sent)
    assert [(e["event"], e["properties"].get("at")) for e in evs] == [("free_limit_reached", "start")]


# ----- Schlange und Fehler -----------------------------------------------------------------
def test_full_queue_drops_counts_and_logs(sent, monkeypatch, caplog):
    acc, _ = make_account()
    monkeypatch.setattr(kundenlernen, "_Q", queue.Queue(maxsize=3))
    monkeypatch.setattr(kundenlernen, "_ensure_thread", lambda: None)   # niemand leert
    with caplog.at_level(logging.WARNING, logger="voicehook.kundenlernen"):
        res = [kundenlernen.capture(acc, "agent_key_created") for _ in range(8)]
    assert res == [True] * 3 + [False] * 5
    c = kundenlernen.counts()
    assert (c["queued"], c["dropped_full"]) == (3, 5)
    assert "Warteschlange voll" in caplog.text and "verworfen gesamt=1" in caplog.text
    assert sent == []


def test_send_error_never_raises_and_is_counted(monkeypatch, caplog):
    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    tries = []

    def boom(url, payload):
        tries.append(1)
        raise OSError(f"netz weg {MAIL}")

    monkeypatch.setattr(kundenlernen, "_post", boom)
    acc, _ = make_account(MAIL)
    with caplog.at_level(logging.WARNING, logger="voicehook.kundenlernen"):
        assert kundenlernen.capture(acc, "logged_in", {"method": "email"}) is True
        assert kundenlernen.flush(5.0)
    assert len(tries) == kundenlernen.SEND_TRIES
    assert kundenlernen.counts()["send_failed"] == 1 and kundenlernen.counts()["sent"] == 0
    line = [r.getMessage() for r in caplog.records if "send failed" in r.getMessage()]
    assert line == ["[kundenlernen] send failed: OSError n=1, verloren gesamt=1"]
    assert MAIL not in caplog.text and acc not in caplog.text
    # der Sender lebt weiter: das nächste Ereignis geht durch
    ok = []
    monkeypatch.setattr(kundenlernen, "_post", lambda url, payload: ok.append(payload))
    kundenlernen.capture(acc, "agent_key_created")
    assert kundenlernen.flush(5.0) and len(ok) == 1


def test_capture_never_raises_on_internal_error(sent, monkeypatch):
    def boom():
        raise RuntimeError("kaputt")

    monkeypatch.setattr(kundenlernen, "_ensure_thread", boom)
    acc, _ = make_account()
    assert kundenlernen.capture(acc, "agent_key_created") is False


def test_docs_table_matches_events():
    """docs/kundenlernen.md nennt jedes Ereignis und jede erlaubte Property."""
    from pathlib import Path

    text = (Path(__file__).resolve().parents[3] / "docs" / "kundenlernen.md").read_text()
    for event, props in kundenlernen.EVENTS.items():
        assert f"`{event}`" in text, event
        for p in props:
            assert f"`{p}`" in text, (event, p)


# ----- Quelle und Kampagne aus dem Funnel-Etikett (nur lesend, im Sender-Thread) -----------
def test_source_and_campaign_from_room_label(sent, stripe_calls):  # noqa: F811
    from agent import funnel_store

    funnel_store.reset_for_tests()
    client = TestClient(app)
    acc, wallet = make_account(MAIL)
    funnel_store.label(ROOM, "reddit", "Launch-1")
    freetier.register_room(ROOM, "normal", ["anon:" + "d" * 64], account=acc)
    kundenlernen.call_started(acc, "normal", None, ["anon:" + "d" * 64], "web", ROOM)
    kundenlernen.agent_joined(ROOM, kind="cli", owner_agent=False, has_owner_key=False)
    assert _write(ROOM, acc, "free", "free_limit", free=5) is True
    r = client.post("/api/checkout", json={"amount_eur": 20, "room": ROOM}, headers={"x-wallet-token": wallet})
    assert r.status_code == 200, r.text
    assert _webhook(client, r.json()["session_id"]).json()["credited"] is True
    evs = _events(sent)
    got = {e["event"]: (e["properties"].get("source"), e["properties"].get("campaign")) for e in evs}
    assert got == {
        "call_started": ("reddit", "launch-1"),
        "agent_joined": ("reddit", "launch-1"),
        "call_ended": ("reddit", "launch-1"),
        "free_limit_reached": (None, None),   # Whitelist erlaubt dort keine Quelle
        "checkout_started": ("reddit", "launch-1"),
        "topup_paid": ("reddit", "launch-1"),
    }
    blob = json.dumps(sent)
    assert ROOM not in blob and "@" not in blob and "cs_" not in blob
    assert kundenlernen.counts()["dropped_props"] == 0


def test_source_missing_label_or_direct(sent):
    from agent import funnel_store

    funnel_store.reset_for_tests()
    acc, _ = make_account()
    kundenlernen.call_started(acc, "normal", acc, None, "web", ROOM)        # kein Etikett
    kundenlernen.call_started(acc, "normal", acc, None, "web", None)        # kein Raum
    funnel_store.label(ROOM + "2", None, "egal")                            # direct, ohne Kampagne
    kundenlernen.call_started(acc, "normal", acc, None, "web", ROOM + "2")
    kundenlernen.capture(acc, "checkout_started", {"amount_cents": 500}, src_checkout="cs_unbekannt")
    evs = _events(sent)
    src = [(e["properties"].get("source"), "campaign" in e["properties"]) for e in evs]
    assert src == [(None, False), (None, False), ("direct", False), (None, False)]


def test_source_read_error_does_not_lose_event(sent, monkeypatch):
    from agent import funnel_store

    acc, _ = make_account()
    monkeypatch.setattr(funnel_store, "db_path", lambda: 1 / 0)
    kundenlernen.call_started(acc, "normal", acc, None, "web", ROOM)
    (ev,) = _events(sent)
    assert ev["event"] == "call_started" and "source" not in ev["properties"]


# ===== Zweitprüfung PR #1007 (jeder Test ist ohne die Korrektur rot) ========================
ROOT = __import__("pathlib").Path(__file__).resolve().parents[3]


# ----- 1. Call-Ende: synchron gesendet, ohne atexit ---------------------------------------
def test_call_end_is_sent_before_write_returns(monkeypatch):
    """Der Worker-Job endet direkt nach write(); atexit läuft dort nicht. Also muss das
    Ereignis schon gesendet sein, wenn write() zurückkehrt (hier ohne flush() im Test)."""
    import time as _time

    calls = []

    def slow(url, payload):
        _time.sleep(0.2)
        calls.append(payload)

    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    monkeypatch.setattr(kundenlernen, "_post", slow)
    monkeypatch.setattr(kundenlernen, "_at_exit", lambda: None)
    acc, _ = make_account()
    assert _write(ROOM, acc, "wallet", "wallet_empty", wallet=7) is True
    names = [e["event"] for p in calls for e in p["batch"]]
    assert names == ["call_ended", "balance_empty"]


def test_call_end_flush_is_bounded_and_never_raises(monkeypatch):
    import time as _time

    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    monkeypatch.setattr(kundenlernen, "CALL_END_FLUSH_S", 0.1)
    monkeypatch.setattr(kundenlernen, "_post", lambda url, payload: _time.sleep(0.6))
    acc, _ = make_account()
    t0 = _time.monotonic()
    assert _write(ROOM, acc, "wallet", "idle_no_human", wallet=7) is True
    assert _time.monotonic() - t0 < 0.5
    assert kundenlernen.flush(5.0)


def test_http_paths_stay_async(sent, monkeypatch):
    """Nur call_ended(sync_s>0) wartet; capture() und die anderen Helfer rufen flush nie."""
    waited = []
    real = kundenlernen.flush
    monkeypatch.setattr(kundenlernen, "flush", lambda *a, **k: waited.append(a) or real(*a, **k))
    acc, _ = make_account()
    kundenlernen.capture(acc, "checkout_started", {"amount_cents": 500})
    kundenlernen.logged_in(acc, False, None)
    kundenlernen.call_started(acc, "normal", acc, None, "web", ROOM)
    kundenlernen.free_limit_at_start(acc, "normal")
    kundenlernen.call_ended({"payer_category": "wallet", "account_id": acc, "end_reason": "idle"})
    assert waited == []


# ----- 2. Ausnahme-Prüfung fail-closed -----------------------------------------------------
def test_exempt_check_error_fails_closed_and_is_not_cached(sent, monkeypatch, caplog):
    db.record_oauth_identity("github", "424242", "owner@example.com")
    owner, _ = make_account("owner@example.com")
    monkeypatch.setenv("VH_FREE_EXEMPT_ACCOUNTS", "github:424242")
    real = db.connect

    def boom():
        raise OSError("database is locked")

    monkeypatch.setattr(db, "connect", boom)
    assert freetier.account_exempt(owner) is False   # die schluckende Funktion sagt "nicht ausgenommen"
    with caplog.at_level(logging.WARNING, logger="voicehook.kundenlernen"):
        kundenlernen.capture(owner, "logged_in", {"method": "github"})
        kundenlernen.capture(owner, "agent_key_created")
        assert _events(sent) == []
    assert kundenlernen.counts()["skipped_error"] == 2
    lines = [r.getMessage() for r in caplog.records if "nicht lesbar" in r.getMessage()]
    assert len(lines) == 1 and "NICHT gesendet" in lines[0] and owner not in lines[0]
    monkeypatch.setattr(db, "connect", real)   # DB wieder da: das Fehlergebnis lag nicht im Cache
    kundenlernen.capture(owner, "logged_in", {"method": "github"})
    assert _events(sent) == []
    assert kundenlernen.counts()["skipped_exempt"] == 1


def test_room_read_error_fails_closed(sent, monkeypatch):
    acc, _ = make_account()
    freetier.register_room(ROOM, "normal", ["anon:" + "e" * 64], account=acc)

    def boom():
        raise OSError("disk I/O error")

    monkeypatch.setattr(freetier, "connect", boom)
    kundenlernen.agent_joined(ROOM, kind="cli", owner_agent=False, has_owner_key=False)
    assert _events(sent) == []
    assert kundenlernen.counts()["skipped_error"] == 1 and kundenlernen.counts()["send_failed"] == 0


# ----- 3. Aus-Schalter ---------------------------------------------------------------------
@pytest.mark.parametrize("value", ["off", "OFF", "0", "false", "False", "aus", "Aus", "-", "", "  off  "])
def test_off_values_mean_off(monkeypatch, value):
    calls, started = [], []
    monkeypatch.setenv(kundenlernen.ENV_KEY, value)
    monkeypatch.setattr(kundenlernen, "_post", lambda *a: calls.append(a))
    monkeypatch.setattr(kundenlernen, "_ensure_thread", lambda: started.append(1))
    acc, _ = make_account()
    assert kundenlernen.enabled() is False
    assert kundenlernen.capture(acc, "logged_in", {"method": "email"}) is False
    assert calls == [] and started == [] and kundenlernen._Q.empty()


def test_disabled_env_wins_over_key(monkeypatch):
    started = []
    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    monkeypatch.setenv(kundenlernen.ENV_DISABLED, "1")
    monkeypatch.setattr(kundenlernen, "_ensure_thread", lambda: started.append(1))
    acc, _ = make_account()
    assert kundenlernen.enabled() is False
    assert kundenlernen.capture(acc, "agent_key_created") is False and started == []
    monkeypatch.setenv(kundenlernen.ENV_DISABLED, "0")
    assert kundenlernen.enabled() is True


def test_abnahme_units_never_send():
    """Abnahme-HTTP und Abnahme-Worker tragen den Aus-Schalter. Der Name darf in keiner
    EnvironmentFile stehen (die gewinnt gegen Environment=), also auch nie in der Allowlist."""
    for name in ("voicehook-http-abnahme.service", "voicehook-agent-abnahme.service"):
        unit = (ROOT / "infra" / "systemd" / name).read_text()
        assert f"\nEnvironment={kundenlernen.ENV_DISABLED}=1\n" in unit, name
    for name in ("voicehook-http.service", "voicehook-agent@.service", "voicehook-agent-live@.service",
                 "voicehook-agent-d2.service"):
        assert kundenlernen.ENV_DISABLED not in (ROOT / "infra" / "systemd" / name).read_text(), name
    assert kundenlernen.ENV_DISABLED not in (ROOT / "deploy" / "box_env.py").read_text()


# ----- 4. Widerspruch je Konto --------------------------------------------------------------
def test_optout_account_sends_nothing(sent, monkeypatch):
    weg, _ = make_account("weg@example.com")
    bleibt, _ = make_account("bleibt@example.com")
    freetier.register_room(ROOM, "normal", ["anon:" + "f" * 64], account=weg)
    other = "acc_" + "0" * 24
    monkeypatch.setenv(kundenlernen.ENV_OPTOUT, f" {weg} ,, kaputt@x ,{other}")
    assert kundenlernen.optout_accounts() == frozenset({weg, other})
    kundenlernen.capture(weg, "topup_paid", {"amount_cents": 2000})
    kundenlernen.agent_joined(ROOM, kind="cli", owner_agent=True, has_owner_key=True)   # Konto über den Raum
    kundenlernen.call_ended({"payer_category": "wallet", "account_id": weg, "end_reason": "wallet_empty"})
    kundenlernen.capture(bleibt, "logged_in", {"method": "email"})
    evs = _events(sent)
    assert [e["distinct_id"] for e in evs] == [bleibt]
    assert kundenlernen.counts()["skipped_optout"] == 4
    assert kundenlernen.ENV_OPTOUT in (ROOT / "deploy" / "box_env.py").read_text()
    assert kundenlernen.ENV_OPTOUT in (ROOT / "docs" / "DEPLOY.md").read_text()


# ----- 5. Datenschutztext nennt alles, was gesendet wird ------------------------------------
PRIVACY_TERMS = {
    # Whitelist-Schlüssel -> Begriff im Abschnitt 7.6 (DE, EN)
    "method": ("Art der\n    Anmeldung", "type of sign-in"),
    "pay": ("ob er über das Gratis-Kontingent oder das\n    Guthaben läuft", "whether it runs on the free allowance or the\n    balance"),
    "mode": ("der Modus", "the mode"),
    "entry": ("die Art des\n    Einstiegs", "type of entry"),
    "has_balance": ("ob Guthaben vorhanden ist", "whether a balance is available"),
    "duration_s": ("die Dauer", "the duration"),
    "cost_ueur": ("die Kosten", "the cost"),
    "free_ueur": ("aufgeteilt nach\n    Gratis-Kontingent und Guthaben", "split\n    into free allowance and balance"),
    "wallet_ueur": ("aufgeteilt nach\n    Gratis-Kontingent und Guthaben", "split\n    into free allowance and balance"),
    "end_reason": ("der Grund des Call-Endes", "the reason the call ended"),
    "at": ("ob das beim Start oder im laufenden Call geschah",
           "whether that happened at the start or during the call"),
    "kind": ("die Art des Agenten", "the type of agent"),
    "owner_agent": ("ob es dein eigener\n    Agent ist", "whether it is your own\n    agent"),
    "has_owner_key": ("ob er einen Besitzer-Schlüssel hat", "whether it has an owner key"),
    "amount_cents": ("der Betrag", "the amount"),
    "nth_topup": ("wievielte Aufladung des Kontos", "which top-up of the\n    account"),
    "balance_before_ueur": ("der Guthabenstand vor der Aufladung", "the balance before the top-up"),
    "source": ("Kampagnen-Quelle", "campaign\n    source"),
    "campaign": ("samt Kampagne", "and campaign"),
}


def _section_76(name: str) -> str:
    html = (ROOT / "web" / name).read_text()
    start = html.index("<h3>7.6 ")
    return html[start:html.index("</p>", start)]


def test_privacy_text_names_every_sent_value():
    keys = set().union(*kundenlernen.EVENTS.values())
    assert set(PRIVACY_TERMS) == keys   # neuer Schlüssel im Code -> hier und im Text ergänzen
    de, en = _section_76("datenschutz.html"), _section_76("privacy.html")
    norm = lambda s: " ".join(s.split())   # noqa: E731  Zeilenumbrüche im HTML sind egal
    for key, (t_de, t_en) in PRIVACY_TERMS.items():
        assert norm(t_de) in norm(de), key
        assert norm(t_en) in norm(en), key
    for word in ("PostHog", "Art. 6", "pseudonym"):
        assert word in de and word in en


# ----- 6. Fluten und volle Schlange ---------------------------------------------------------
def test_free_limit_at_start_once_per_account_per_hour(sent, monkeypatch):
    acc, _ = make_account()
    andere, _ = make_account("andere@example.com")
    for _ in range(5):
        kundenlernen.free_limit_at_start(acc, "normal")
    kundenlernen.free_limit_at_start(andere, "normal")
    evs = _events(sent)
    assert [e["distinct_id"] for e in evs] == [acc, andere]
    assert kundenlernen.counts()["skipped_repeat"] == 4
    monkeypatch.setattr(kundenlernen, "START_LIMIT_S", 0.0)   # Stunde vorbei
    kundenlernen.free_limit_at_start(acc, "normal")
    assert len(_events(sent)) == 3


def test_free_limit_route_does_not_flood(sent, monkeypatch):
    monkeypatch.setenv("VH_FREE_EUR_PER_DAY", "1.0")
    client = TestClient(app)
    acc, wallet = make_account(MAIL)
    h = {"x-wallet-token": wallet, "x-forwarded-for": IP, "x-anon-id": "anon-kl-0002"}
    freetier.add_ueur(freetier.identity_keys("anon-kl-0002", IP, account=acc), freetier.limit_ueur())
    for _ in range(4):
        assert client.post("/api/host-call", json={"identity": "human-kl2"}, headers=h).status_code == 402
    assert _names(sent) == ["free_limit_reached"]
    assert kundenlernen.counts()["skipped_repeat"] == 3


def test_memo_is_bounded(sent, monkeypatch):
    monkeypatch.setattr(kundenlernen, "MEMO_MAX", 5)
    for i in range(40):
        kundenlernen.free_limit_at_start(f"acc_{i:04d}", "normal")
        kundenlernen._seen(kundenlernen._JOIN_SEEN, (f"raum-{i:04d}", "cli"))
        kundenlernen.call_started_pending(f"raum-{i:04d}", None, "normal", None, [], "mcp")
    assert len(kundenlernen._START_SEEN) == 5 and len(kundenlernen._JOIN_SEEN) == 5
    assert len(kundenlernen._PENDING) == 5
    kundenlernen.flush(5.0)


def test_full_queue_keeps_room_for_topup_and_new_account(sent, monkeypatch):
    acc, _ = make_account()
    monkeypatch.setattr(kundenlernen, "QUEUE_MAX", 3)
    monkeypatch.setattr(kundenlernen, "_Q", queue.Queue(maxsize=3 + 2))
    monkeypatch.setattr(kundenlernen, "_ensure_thread", lambda: None)   # niemand leert
    assert [kundenlernen.capture(acc, "logged_in", {"method": "email"}) for _ in range(5)] == [True] * 3 + [False] * 2
    assert kundenlernen.capture(acc, "topup_paid", {"amount_cents": 2000}) is True
    assert kundenlernen.capture(acc, "account_created", {"method": "email"}) is True
    assert kundenlernen.capture(acc, "call_started", {"mode": "normal"}) is False
    assert kundenlernen.capture(acc, "topup_paid", {"amount_cents": 500}) is False   # auch die Reserve ist endlich
    c = kundenlernen.counts()
    assert (c["queued"], c["dropped_full"]) == (5, 4)
    assert [i[2] for i in list(kundenlernen._Q.queue)][-2:] == ["topup_paid", "account_created"]


# ----- 7. Werte-Filter ----------------------------------------------------------------------
def test_value_filter_rejects_ip_newline_and_slug(sent):
    acc, _ = make_account()
    kundenlernen.capture(acc, "call_started", {
        "pay": "203.0.113.77",              # nackte IP
        "entry": "web\n",                   # Zeilenumbruch am Ende ($ ließe ihn durch)
        "mode": "prime-orbit-vivid-fe5n",   # Raum-Slug unter einem Schlüssel mit festen Wörtern
        "has_balance": "ja",                # Schlüssel ohne Textwerte
    })
    kundenlernen.capture(acc, "logged_in", {"method": "saml"})
    kundenlernen.capture(acc, "agent_joined", {"kind": "cli", "owner_agent": True})
    evs = _events(sent)
    assert [{k: v for k, v in e["properties"].items() if not k.startswith("$")} for e in evs] == [
        {}, {}, {"kind": "cli", "owner_agent": True}]
    assert kundenlernen.counts()["dropped_props"] == 5


@pytest.mark.parametrize(("key", "value"), [
    ("source", "203.0.113.77"), ("campaign", "10.0.0.1"), ("campaign", "2001:db8::1"),
    ("source", "a@b.de"), ("source", "reddit\n"), ("end_reason", "idle\n"),
    ("end_reason", "prime-orbit-vivid-fe5n"), ("end_reason", "1.2.3.4"), ("mode", "normal\n"),
    ("at", "anywhere"), ("amount_cents", "2000"),
])
def test_text_filter_rejects(key, value):
    assert kundenlernen._text_ok(key, value) is False


@pytest.mark.parametrize(("key", "value"), [
    ("source", "reddit"), ("source", "linkedin-post.1"), ("campaign", "launch-1"),
    ("end_reason", "delta2_not_allowed_or_duplicate_voice_agent"), ("end_reason", "free_limit"),
    ("mode", "live"), ("kind", "bridge"), ("pay", "none"),
])
def test_text_filter_accepts(key, value):
    assert kundenlernen._text_ok(key, value) is True


def test_every_text_key_has_a_rule():
    """Jeder Whitelist-Schlüssel ist entweder Zahl/bool oder hat eine feste Menge bzw. ein Muster."""
    numeric = {"has_balance", "owner_agent", "has_owner_key", "duration_s", "cost_ueur", "free_ueur",
               "wallet_ueur", "amount_cents", "nth_topup", "balance_before_ueur"}
    keys = set().union(*kundenlernen.EVENTS.values())
    assert keys == numeric | set(kundenlernen.VALUES) | set(kundenlernen.PATTERNS)


def test_slug_like_end_reason_becomes_other(sent):
    acc, _ = make_account()
    assert _write(ROOM, acc, "wallet", ROOM.lower(), wallet=5) is True
    (ev,) = _events(sent)
    assert ev["properties"]["end_reason"] == "other" and ROOM.lower() not in json.dumps(sent)


# ----- 8. Interne Räume ---------------------------------------------------------------------
def test_agent_joined_not_sent_for_operator_room(sent):
    acc, _ = make_account()
    freetier.register_room(ROOM, "normal", [], exempt=True, account=acc)   # Admin-/Operator-Raum
    kundenlernen.agent_joined(ROOM, kind="cli", owner_agent=True, has_owner_key=True)
    assert _events(sent) == []
    assert kundenlernen.counts()["skipped_exempt"] == 1


def test_agent_joined_not_sent_for_review_room(sent, monkeypatch):
    from agent import review_room

    acc, _ = make_account()
    freetier.register_room(ROOM, "normal", ["anon:" + "1" * 64], account=acc)
    monkeypatch.setattr(review_room, "is_review_room", lambda room, **k: room == ROOM)
    kundenlernen.agent_joined(ROOM, kind="mcp", owner_agent=False, has_owner_key=False)
    assert _events(sent) == []
    assert kundenlernen.counts()["skipped_exempt"] == 1


# ----- 9. Datenqualität ---------------------------------------------------------------------
def test_agent_joined_once_per_room_and_kind(sent):
    acc, _ = make_account()
    freetier.register_room(ROOM, "normal", ["anon:" + "2" * 64], account=acc)
    for _ in range(3):
        kundenlernen.agent_joined(ROOM, kind="cli", owner_agent=True, has_owner_key=True)
    kundenlernen.agent_joined(ROOM, kind="mcp", owner_agent=False, has_owner_key=False)
    evs = _events(sent)
    assert [e["properties"]["kind"] for e in evs] == ["cli", "mcp"]
    assert kundenlernen.counts()["skipped_repeat"] == 2


def _host_env(monkeypatch):
    from agent import server as srv

    monkeypatch.setenv("INVITE_SECRET", "test-secret-do-not-use")
    monkeypatch.setenv("LIVEKIT_API_KEY", "API_TEST")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "secret_test_value")
    monkeypatch.setenv("LIVEKIT_URL", "wss://rtc.test")
    monkeypatch.setattr(srv, "_ensure_agent_dispatched", lambda *a, **k: None)
    return srv


def test_call_started_only_after_room_exists(sent, monkeypatch):
    from fastapi import HTTPException

    srv = _host_env(monkeypatch)
    client = TestClient(app)
    acc, wallet = paid_account(500)
    h = {"x-wallet-token": wallet, "x-forwarded-for": IP, "x-anon-id": "anon-kl-0003"}

    def no_room(*a, **k):
        raise HTTPException(status_code=503, detail="livekit down")

    monkeypatch.setattr(srv, "_issue", no_room)
    assert client.post("/api/host-call", json={"identity": "human-kl3"}, headers=h).status_code == 503
    monkeypatch.setattr(srv, "_ensure_room", no_room)
    assert client.post("/api/invite-room", json={"identity": "human-kl3"}, headers=h).status_code == 503
    assert _events(sent) == []

    seen = []

    def ok_room(room, identity, ttl, **k):
        seen.append(_names(sent))   # bis hierher darf nichts gesendet sein
        return srv.TokenResponse(token="t", url="wss://rtc.test", room=room, identity=identity)

    monkeypatch.setattr(srv, "_issue", ok_room)
    r = client.post("/api/host-call", json={"identity": "human-kl3"}, headers=h)
    assert r.status_code == 200, r.text
    assert seen == [[]] and _names(sent) == ["call_started"]


def test_call_started_pending_is_sent_on_commit_only(sent):
    acc, _ = make_account()
    kundenlernen.call_started_pending(ROOM, acc, "normal", acc, None, "mcp")
    assert _events(sent) == []
    kundenlernen.call_started_commit("anderer-raum")
    assert _events(sent) == []
    kundenlernen.call_started_commit(ROOM)
    kundenlernen.call_started_commit(ROOM)   # Reload: nichts mehr gemerkt
    evs = _events(sent)
    assert [(e["event"], e["properties"]["entry"]) for e in evs] == [("call_started", "mcp")]


def test_agent_call_sends_call_started_via_commit_not_directly():
    """agent_call merkt nur vor; gesendet wird in server.py hinter _issue."""
    src = (ROOT / "apps" / "agent" / "agent_call.py").read_text()
    assert "kundenlernen.call_started_pending(" in src and "kundenlernen.call_started(" not in src
    srv_src = (ROOT / "apps" / "agent" / "server.py").read_text()
    i = srv_src.index("tok = _issue(room, identity, ttl_seconds, agent_name=agent_name")
    assert "kundenlernen.call_started_commit(room)" in srv_src[i:i + 300]
    for fn in ("def host_call(", "def invite_room(", "def public_live_room("):
        body = srv_src[srv_src.index(fn):]
        body = body[:body.index("\n@app.", 10)] if "\n@app." in body[10:] else body
        made = max(body.find("_issue(room"), body.find("_ensure_room(room)"))
        assert 0 < body.index("funnel_store.label(") < made < body.index("kundenlernen.call_started("), fn


# ----- 10. Ledger-Rückgabewert ---------------------------------------------------------------
def test_ledger_write_result_survives_kundenlernen_error(monkeypatch):
    def boom(*a, **k):
        raise ImportError("kundenlernen kaputt")

    monkeypatch.setattr(kundenlernen, "call_ended", boom)
    acc, _ = make_account()
    assert _write(ROOM, acc, "wallet", "idle_no_human", wallet=3) is True


# ===== Nachprüfung e98b3e66 (N1 bis N5, jeder Test ist ohne die Korrektur rot) ===============
# ----- N1. Call-Ende: Sender sofort wecken, höchstens 1 s, Logzeile vor der Rückkehr ----------
def test_call_end_fast_sender_returns_quickly(monkeypatch):
    import time as _time

    calls = []
    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    monkeypatch.setattr(kundenlernen, "LINGER_S", 0.5)   # echte Sammelzeit: flush darf sie nicht abwarten
    monkeypatch.setattr(kundenlernen, "_post", lambda url, payload: calls.append(payload))
    acc, _ = make_account()
    kundenlernen.capture(acc, "agent_key_created")
    assert kundenlernen.flush(5.0)   # Thread läuft, Konto-Prüfung ist warm
    t0 = _time.monotonic()
    assert _write(ROOM, acc, "wallet", "wallet_empty", wallet=7) is True
    took = _time.monotonic() - t0
    assert took < 0.3, took
    assert [e["event"] for p in calls[1:] for e in p["batch"]] == ["call_ended", "balance_empty"]
    assert len(calls) == 2   # beide Ereignisse des Call-Endes in EINEM Batch


def test_call_end_hanging_sender_waits_at_most_one_second_and_logs(monkeypatch, caplog):
    import threading as _threading
    import time as _time

    release = _threading.Event()
    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    monkeypatch.setattr(kundenlernen, "_post", lambda url, payload: release.wait(10))
    acc, _ = make_account()
    assert kundenlernen.CALL_END_FLUSH_S == 1.0
    try:
        with caplog.at_level(logging.WARNING, logger="voicehook.kundenlernen"):
            t0 = _time.monotonic()
            assert _write(ROOM, acc, "wallet", "idle_no_human", wallet=7) is True
            took = _time.monotonic() - t0
        assert 0.9 < took < 1.4, took
        lines = [r.getMessage() for r in caplog.records if "Call-Ende" in r.getMessage()]
        assert len(lines) == 1 and "nach 1.0 s nicht gesendet" in lines[0] and "offen=1" in lines[0]
        assert acc not in lines[0] and ROOM not in lines[0]
    finally:
        release.set()
        assert kundenlernen.flush(5.0)


def test_http_timeout_not_longer_than_the_wait(monkeypatch):
    """Der echte _post: solange jemand synchron wartet, ist der HTTP-Timeout <= dessen Warten."""
    import urllib.request as _ur

    seen = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return b""

    def fake_urlopen(req, timeout=None):
        seen.append((timeout, kundenlernen._WAKE.is_set()))
        return _Resp()

    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    monkeypatch.setattr(_ur, "urlopen", fake_urlopen)   # nur urlopen ersetzt: der echte _post läuft, nichts geht ins Netz
    monkeypatch.setattr(kundenlernen, "LINGER_S", 0.01)
    acc, _ = make_account()
    kundenlernen.capture(acc, "agent_key_created")
    _time = __import__("time")
    for _ in range(200):   # asynchroner Weg: voller Timeout
        if seen:
            break
        _time.sleep(0.01)
    assert seen == [(kundenlernen.HTTP_TIMEOUT_S, False)]
    assert _write(ROOM, acc, "wallet", "idle_no_human", wallet=7) is True
    assert seen[1] == (kundenlernen.CALL_END_FLUSH_S, True)
    assert kundenlernen.CALL_END_FLUSH_S <= 1.0 < kundenlernen.HTTP_TIMEOUT_S
    assert not kundenlernen._WAKE.is_set()   # nach flush wieder normal


# ----- N2. Widerspruchsliste --------------------------------------------------------------
def test_optout_list_separators_case_and_invalid_entries(sent, monkeypatch, caplog):
    a, _ = make_account("a@example.com")
    b, _ = make_account("b@example.com")
    c, _ = make_account("c@example.com")
    d, _ = make_account("d@example.com")
    frei, _ = make_account("frei@example.com")
    assert kundenlernen._OPTOUT_RE.match(a)   # so sehen Konto-IDs wirklich aus (billing/db.py _new_account)
    raw = f"{a};{b.upper()}  {c}\n\t{d}, acc_kurz, geheim@example.com ,,; acc_{'G' * 24}"
    monkeypatch.setenv(kundenlernen.ENV_OPTOUT, raw)
    with caplog.at_level(logging.INFO, logger="voicehook.kundenlernen"):
        assert kundenlernen.optout_accounts() == frozenset({a, b, c, d})
        kundenlernen.optout_accounts()
        for acc in (a, b, c, d, frei):
            kundenlernen.capture(acc, "logged_in", {"method": "email"})
        evs = _events(sent)
    assert [e["distinct_id"] for e in evs] == [frei]
    c_ = kundenlernen.counts()
    assert (c_["skipped_optout"], c_["optout_invalid"]) == (4, 3)
    lines = [r.getMessage() for r in caplog.records if "Widerspruchsliste" in r.getMessage()]
    assert lines == ["[kundenlernen] Widerspruchsliste: gültig=4 ungültig=3"]   # einmal, nur Zahlen
    assert "geheim" not in caplog.text and a not in caplog.text


def test_optout_list_is_logged_at_start(monkeypatch, caplog):
    acc, _ = make_account()
    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    monkeypatch.setenv(kundenlernen.ENV_OPTOUT, f"{acc} unsinn")
    monkeypatch.setattr(kundenlernen, "_PID", 0)        # wie ein frischer Prozess
    monkeypatch.setattr(kundenlernen, "_THREAD", None)
    monkeypatch.setattr(kundenlernen.atexit, "register", lambda f: None)
    monkeypatch.setattr(kundenlernen, "_run", lambda q: None)
    with caplog.at_level(logging.INFO, logger="voicehook.kundenlernen"):
        kundenlernen._ensure_thread()
    assert "Widerspruchsliste: gültig=1 ungültig=1" in caplog.text


# ----- N3. Einmal-Merker erst nach dem echten Einreihen ------------------------------------------
def test_agent_joined_not_remembered_while_room_has_no_account(sent):
    acc, _ = make_account()
    freetier.register_room(ROOM, "normal", ["anon:" + "3" * 64])   # Gast-Raum, noch kein Konto
    kundenlernen.agent_joined(ROOM, kind="cli", owner_agent=False, has_owner_key=False)
    assert _events(sent) == [] and not kundenlernen._JOIN_SEEN
    freetier.register_room(ROOM, "normal", ["anon:" + "3" * 64], account=acc)   # Konto kommt dazu
    kundenlernen.agent_joined(ROOM, kind="cli", owner_agent=False, has_owner_key=False)
    assert _names(sent) == ["agent_joined"]
    kundenlernen.agent_joined(ROOM, kind="cli", owner_agent=False, has_owner_key=False)
    assert _names(sent) == ["agent_joined"] and kundenlernen.counts()["skipped_repeat"] == 1


def test_agent_joined_not_remembered_after_read_error(sent, monkeypatch):
    acc, _ = make_account()
    freetier.register_room(ROOM, "normal", ["anon:" + "4" * 64], account=acc)
    real = freetier.connect

    def boom():
        raise OSError("database is locked")

    monkeypatch.setattr(freetier, "connect", boom)
    kundenlernen.agent_joined(ROOM, kind="mcp", owner_agent=False, has_owner_key=False)
    assert _events(sent) == [] and kundenlernen.counts()["skipped_error"] == 1
    assert not kundenlernen._JOIN_SEEN
    monkeypatch.setattr(freetier, "connect", real)
    kundenlernen.agent_joined(ROOM, kind="mcp", owner_agent=False, has_owner_key=False)
    assert _names(sent) == ["agent_joined"]


# ----- N4. Quelle/Kampagne durch denselben Filter ------------------------------------------------
def test_source_and_campaign_pass_the_same_ip_filter(sent, caplog):
    from agent import funnel_store

    funnel_store.reset_for_tests()
    acc, _ = make_account()
    funnel_store.label(ROOM, "reddit", "10.0.0.1")   # Kampagne sieht aus wie eine IP
    row = __import__("sqlite3").connect(str(funnel_store.db_path())).execute(
        "SELECT source, campaign FROM room_source WHERE room = ?", (ROOM,)).fetchone()
    assert row == ("reddit", "10.0.0.1")   # die Funnel-Normierung lässt das durch
    with caplog.at_level(logging.WARNING, logger="voicehook.kundenlernen"):
        kundenlernen.call_started(acc, "normal", acc, None, "web", ROOM)
        (ev,) = _events(sent)
    assert ev["properties"].get("source") == "reddit" and "campaign" not in ev["properties"]
    assert "10.0.0.1" not in json.dumps(sent) and "10.0.0.1" not in caplog.text
    assert kundenlernen.counts()["dropped_props"] == 1
    assert "campaign verworfen" in caplog.text


# ----- N5. Schalter ---------------------------------------------------------------------------
@pytest.mark.parametrize("value", ["sk_live_geheim", "PHC_gross", "phx_abc", "abc", "phd_token"])
def test_key_without_phc_prefix_is_off(monkeypatch, caplog, value):
    calls, started = [], []
    monkeypatch.setenv(kundenlernen.ENV_KEY, value)
    monkeypatch.setattr(kundenlernen, "_post", lambda *a: calls.append(a))
    monkeypatch.setattr(kundenlernen, "_ensure_thread", lambda: started.append(1))
    acc, _ = make_account()
    with caplog.at_level(logging.WARNING, logger="voicehook.kundenlernen"):
        assert kundenlernen.enabled() is False
        assert kundenlernen.capture(acc, "logged_in", {"method": "email"}) is False
        kundenlernen.enabled()
    assert calls == [] and started == []
    lines = [r.getMessage() for r in caplog.records if "beginnt nicht mit" in r.getMessage()]
    assert len(lines) == 1 and value not in lines[0]   # einmal, ohne den Wert


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", "ja", "an", " On "])
def test_disabled_env_on_values_switch_off(monkeypatch, value):
    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    monkeypatch.setenv(kundenlernen.ENV_DISABLED, value)
    assert kundenlernen.enabled() is False


@pytest.mark.parametrize("value", ["0", "no", "nein", "false", "", "off", "No", "NEIN"])
def test_disabled_env_off_values_keep_it_on(monkeypatch, value):
    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    monkeypatch.setenv(kundenlernen.ENV_DISABLED, value)
    assert kundenlernen.enabled() is True


def test_docs_name_the_recheck_points():
    text = (ROOT / "docs" / "kundenlernen.md").read_text()
    for needle in ("wirkt erst nach dem\nDeploy", "beginnt nicht mit phc_", "`ja`, `an`", "`nein`",
                   "nur vorgemerkt", "höchstens 1 s"):
        assert needle in text, needle
