"""Besuchslernen (besuchslernen.py, web/besuch.js, docs/kundenlernen.md): feste Browser-Ereignisse
kommen am eigenen Server an, werden hart geprüft und über den Sender von kundenlernen an PostHog
weitergegeben. Geprüft wird echtes Verhalten über die HTTP-Routen:

  - Stufen off / consent / all (Env VOICEHOOK_BESUCH, nur mit kundenlernen an), Antwort der Stufe
    ohne Token; off für Ausnahme-Konto, Ausnahme-Merkmal, Widerspruch, internen Browser, Bots
  - Whitelist: unbekanntes Ereignis, fremder Schlüssel, zu langer oder URL-artiger Wert verworfen
  - distinct_id: ohne Kennung Zufalls-ID je Ereignis, mit Kennung die Kennung, mit Kennung und
    Konto die Konto-ID; `$identify` genau einmal; Konflikt (anderes Konto, abgemeldet) verbindet
    nicht und weist den Browser zum Erneuern an
  - Body-Grenze, Ratenbegrenzung, Antwort immer 204/200 ohne Auskunft
  - nie IP, User-Agent, Cookie, Token, Adresse in dem, was an den PostHog-Sender geht
  - Browser-Teil: tests/js/besuch.test.cjs (Säuberung) und besuch_ablauf.test.cjs (Ablauf)
  - Verdrahtung, Doku-Tabelle, Datenschutztext

Der einzige Netzaufruf (kundenlernen._post) ist in jedem Test ersetzt, nichts geht ins Netz.
"""

from __future__ import annotations

import json
import queue
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent import admin_funnel, besuchslernen, freetier, kundenlernen, server
from agent.billing import db
from agent.server import app

from .billing_helpers import make_account

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / "web"
JS_TESTS = (Path(__file__).parent / "js" / "besuch.test.cjs", Path(__file__).parent / "js" / "besuch_ablauf.test.cjs")
KEY = "phc_test_do_not_use_besuch"
CONFIG, EVENT = "/api/besuch/config", "/api/besuch/e"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
UA_PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
VID = "11111111-2222-4333-8444-555555555555"
VID2 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
IP = "203.0.113.77"
PAGES = ("voice.html", "en.html", "setup.html", "login.html", "aufladen.html", "account.html",
         "datenschutz.html", "privacy.html", "impressum.html", "imprint.html", "docs/mcp.html")
NOT_PAGES = ("admin-funnel.html", "oauth-authorize.html", "device.html", "404.html")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in ("VH_FREE_EXEMPT_ACCOUNTS", "VH_FREE_EXEMPT_KEYS", kundenlernen.ENV_HOST, kundenlernen.ENV_OPTOUT,
                 kundenlernen.ENV_DISABLED, besuchslernen.ENV_STAGE):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(kundenlernen, "LINGER_S", 0.01)
    monkeypatch.setattr(server, "_client_ip", lambda _r: IP)
    kundenlernen.reset_for_tests()
    besuchslernen.reset_for_tests()
    yield
    kundenlernen.reset_for_tests()
    besuchslernen.reset_for_tests()


@pytest.fixture
def sent(monkeypatch):
    """Schaltet kundenlernen ein und fängt jeden Sendeaufruf ab -> Liste (url, payload)."""
    calls: list[tuple[str, dict]] = []
    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    monkeypatch.setattr(kundenlernen, "_post", lambda url, payload: calls.append((url, payload)))
    return calls


def _events(calls) -> list[dict]:
    assert kundenlernen.flush(5.0)
    return [e for _url, p in calls for e in p["batch"]]


def _client(cookies: dict | None = None) -> TestClient:
    c = TestClient(app)
    for k, v in (cookies or {}).items():
        c.cookies.set(k, v)
    return c


def _post(e="cta_clicked", p=None, vid=None, headers=None, cookies=None, ua=UA, raw=None):
    body = {"e": e, "p": {"name": "login", "group": "home"} if p is None else p}
    if vid is not None:
        body["id"] = vid
    h = {"content-type": "application/json", "user-agent": ua, **(headers or {})}
    return _client(cookies).post(EVENT, content=raw if raw is not None else json.dumps(body), headers=h)


def _stage(headers=None, cookies=None, ua=UA) -> dict:
    r = _client(cookies).get(CONFIG, headers={"user-agent": ua, **(headers or {})})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    return r.json()


# ----- 1. Stufe ------------------------------------------------------------------------------
def test_stage_off_without_key_and_answer_never_carries_a_token():
    assert _stage() == {"stage": "off"}
    r = _post()
    assert r.status_code == 204 and r.content == b""
    assert besuchslernen.counts()["dropped_stage"] == 1


@pytest.mark.parametrize(("value", "want"), [(None, "all"), ("", "all"), ("all", "all"), (" ALL ", "all"),
                                              ("consent", "consent"), ("off", "off"), ("an", "off"), ("1", "off")])
def test_stage_values(sent, monkeypatch, value, want):
    if value is not None:
        monkeypatch.setenv(besuchslernen.ENV_STAGE, value)
    j = _stage()
    assert j == {"stage": want}
    assert KEY not in json.dumps(j) and "posthog" not in json.dumps(j)   # kein Token, kein Host an den Browser


@pytest.mark.parametrize("key_value", ["off", "0", "sk_live_privat"])
def test_stage_follows_kundenlernen_switch(monkeypatch, key_value):
    monkeypatch.setenv(kundenlernen.ENV_KEY, key_value)
    monkeypatch.setenv(besuchslernen.ENV_STAGE, "all")
    assert _stage() == {"stage": "off"}
    monkeypatch.setenv(kundenlernen.ENV_KEY, KEY)
    monkeypatch.setenv(kundenlernen.ENV_DISABLED, "1")
    assert _stage() == {"stage": "off"}


def test_stage_all_counts_without_id_consent_needs_id_off_takes_nothing(sent, monkeypatch):
    monkeypatch.setenv(besuchslernen.ENV_STAGE, "consent")
    assert _post().status_code == 204                    # ohne Kennung: nicht angenommen
    assert _post(vid=VID).status_code == 204
    monkeypatch.setenv(besuchslernen.ENV_STAGE, "off")
    assert _post(vid=VID).status_code == 204
    monkeypatch.setenv(besuchslernen.ENV_STAGE, "all")
    assert _post().status_code == 204
    evs = _events(sent)
    assert [e["distinct_id"] == VID for e in evs] == [True, False]
    assert besuchslernen.counts()["dropped_stage"] == 2


# ----- 2. Wer ist es -------------------------------------------------------------------------
def test_anonymous_gets_fresh_random_id_per_event_and_no_person(sent):
    for _ in range(3):
        assert _post("page_viewed", {"group": "home", "lang": "de", "source": "reddit", "ref_host": "reddit.com"}).status_code == 204
    evs = _events(sent)
    ids = [e["distinct_id"] for e in evs]
    assert len(set(ids)) == 3 and all(re.fullmatch(r"[0-9a-f]{32}", i) for i in ids)   # nicht verknüpfbar
    for e in evs:
        assert e["event"] == "page_viewed"
        assert e["properties"] == {"group": "home", "lang": "de", "source": "reddit", "ref_host": "reddit.com",
                                   "device": "desktop", "$lib": "voicehook-besuch", "$process_person_profile": False,
                                   "$geoip_disable": True}
    assert sent[0][0] == kundenlernen.DEFAULT_HOST + "/batch/" and sent[0][1]["api_key"] == KEY


def test_visitor_id_is_distinct_id_without_person_and_without_identify(sent):
    assert _post("room_joined", {"group": "room", "mode": "invite"}, vid=VID, ua=UA_PHONE).status_code == 204
    assert _post("first_speech", {"group": "room"}, vid=VID).status_code == 204
    evs = _events(sent)
    assert [(e["event"], e["distinct_id"]) for e in evs] == [("room_joined", VID), ("first_speech", VID)]
    assert evs[0]["properties"]["device"] == "mobile" and evs[0]["properties"]["$process_person_profile"] is False
    assert besuchslernen.counts()["with_id"] == 2


def test_account_with_id_identifies_exactly_once(sent):
    acc, wallet = make_account("kundin@example.com")
    h = {"x-wallet-token": wallet}
    r1 = _post(vid=VID, headers=h)
    assert r1.status_code == 200 and r1.json() == {"linked": True}      # der Browser merkt sich ":k"
    r2 = _post("page_viewed", {"group": "setup", "lang": "de"}, vid=VID, headers=h)
    assert r2.json() == {"linked": True}                                 # Antwort ging verloren: wieder, ohne zweites $identify
    r3 = _post("page_viewed", {"group": "home", "lang": "de"}, vid=VID + ":k", headers=h)
    assert r3.status_code == 204
    evs = _events(sent)
    assert [(e["event"], e["distinct_id"]) for e in evs] == [("$identify", acc), ("cta_clicked", acc),
                                                              ("page_viewed", acc), ("page_viewed", acc)]
    assert evs[0]["properties"] == {"$anon_distinct_id": VID, "$lib": "voicehook-besuch", "$geoip_disable": True}
    assert "$process_person_profile" not in evs[1]["properties"]         # Konto: Personenprofil wie kundenlernen
    assert kundenlernen._ACCOUNT_RE.match(acc) and "kundin" not in json.dumps(evs)
    assert besuchslernen.counts()["identified"] == 1


def test_account_without_id_stays_pure_counting(sent):
    """Ohne Kennung (keine Einwilligung) wird auch ein angemeldeter Browser nicht dem Konto zugeordnet."""
    acc, wallet = make_account()
    assert _post(headers={"x-wallet-token": wallet}).status_code == 204
    evs = _events(sent)
    assert len(evs) == 1 and evs[0]["distinct_id"] != acc and evs[0]["properties"]["$process_person_profile"] is False
    assert acc not in json.dumps(evs)


def test_n3_second_account_never_gets_linked_to_the_first_accounts_id(sent):
    acc_a, w_a = make_account("a@example.com")
    acc_b, w_b = make_account("b@example.com")
    assert _post(vid=VID, headers={"x-wallet-token": w_a}).json() == {"linked": True}
    # Konto B mit derselben Kennung, mit und ohne Vermerk: nicht verbinden, Browser soll erneuern
    for vid in (VID + ":k", VID):
        r = _post(vid=vid, headers={"x-wallet-token": w_b})
        assert r.status_code == 200 and r.json() == {"renew": True}
    # der Browser kommt mit einer neuen Kennung wieder: jetzt wird B verbunden
    assert _post(vid=VID2, headers={"x-wallet-token": w_b}).json() == {"linked": True}
    evs = _events(sent)
    ident = [(e["distinct_id"], e["properties"]["$anon_distinct_id"]) for e in evs if e["event"] == "$identify"]
    assert ident == [(acc_a, VID), (acc_b, VID2)]
    conflict = [e for e in evs if e["event"] == "cta_clicked"][1:3]
    assert all(e["distinct_id"] not in (acc_a, acc_b, VID) and e["properties"]["$process_person_profile"] is False
               for e in conflict)
    assert besuchslernen.counts()["renew"] == 2


def test_n3_after_restart_a_linked_id_is_never_linked_again(sent):
    """Merker weg (Neustart): die Kennung trägt ":k", also kein neues $identify, auch nicht für Konto B."""
    acc_b, w_b = make_account("b@example.com")
    assert _post(vid=VID + ":k", headers={"x-wallet-token": w_b}).status_code == 204
    evs = _events(sent)
    assert [(e["event"], e["distinct_id"]) for e in evs] == [("cta_clicked", acc_b)]
    assert VID not in json.dumps(evs)


def test_logged_out_browser_with_linked_id_is_told_to_renew(sent):
    r = _post(vid=VID + ":k")
    assert r.status_code == 200 and r.json() == {"renew": True}
    evs = _events(sent)
    assert len(evs) == 1 and evs[0]["distinct_id"] != VID and VID not in json.dumps(evs)


def test_links_memory_is_capped(sent, monkeypatch):
    monkeypatch.setattr(besuchslernen, "LINKS_MAX", 3)
    monkeypatch.setattr(besuchslernen, "RATE_LIMIT", 1000)
    _acc, wallet = make_account()
    for i in range(6):
        assert _post(vid=f"{i:08x}-2222-4333-8444-555555555555", headers={"x-wallet-token": wallet}).status_code == 200
    assert len(besuchslernen._LINKS) == 3


# ----- 3. Whitelist --------------------------------------------------------------------------
@pytest.mark.parametrize("event", ["evil", "$identify", "$pageview", "", None, 5, "page_viewed ", "PAGE_VIEWED", "x" * 500])
def test_unknown_event_is_dropped(sent, event):
    assert _post(event, {"group": "home"}, vid=VID).status_code == 204
    assert _events(sent) == []
    assert besuchslernen.counts()["dropped_event"] == 1


@pytest.mark.parametrize(("event", "props", "kept"), [
    ("cta_clicked", {"name": "login", "room": "geheim-slug-123", "invite": "ABCDEF"}, {"name": "login"}),          # fremde Schlüssel
    ("cta_clicked", {"name": "https://voicehook.ai/r/geheim-slug-123?invite=ABCDEF"}, {}),                       # URL-artig
    ("cta_clicked", {"name": "login" * 40}, {}),                                                                 # zu lang
    ("page_viewed", {"lang": "de", "source": "x" * 65, "campaign": "zwei worte", "ref_host": "203.0.113.9"}, {"lang": "de"}),
    ("page_viewed", {"source": "erika@example.com", "ref_host": "voicehook.ai/r/geheim", "lang": "fr"}, {}),
    ("page_viewed", {"source": "reddit", "campaign": "launch_1", "ref_host": "news.ycombinator.com", "url": "/r/x"},
     {"source": "reddit", "campaign": "launch_1", "ref_host": "news.ycombinator.com"}),
    ("mic_denied", {"reason": "Permission denied by Erika"}, {}),
    ("mic_denied", {"reason": "hangup"}, {}),                                                                    # Wert eines anderen Ereignisses
    ("call_left", {"reason": "hangup", "dur_bucket": "1-5m"}, {"reason": "hangup", "dur_bucket": "1-5m"}),
    ("call_left", {"reason": "NotAllowedError", "dur_bucket": "7 Minuten"}, {}),
    ("checkout_clicked", {"amount_cents": 2000}, {"amount_cents": 2000}),
    ("checkout_clicked", {"amount_cents": "2000"}, {}),
    ("checkout_clicked", {"amount_cents": True}, {}),
    ("checkout_clicked", {"amount_cents": 10**9}, {}),
    ("room_joined", {"mode": {"a": "geheim"}, "group": ["room"]}, {}),
    ("first_speech", {"text": "das habe ich gesagt", "email": "erika@example.com", "name": "Erika"}, {}),
])
def test_foreign_keys_and_values_are_dropped(sent, event, props, kept):
    assert _post(event, props, vid=VID).status_code == 204
    evs = _events(sent)
    assert len(evs) == 1 and evs[0]["event"] == event
    own = {k: v for k, v in evs[0]["properties"].items() if not k.startswith("$") and k != "device"}
    assert own == {"group": "other", **kept}
    assert not re.search(r"geheim|ABCDEF|Erika|erika|example\.com|203\.0\.113|voicehook\.ai|gesagt", json.dumps(evs))
    assert besuchslernen.counts()["dropped_props"] == len([k for k in props if k not in kept])


@pytest.mark.parametrize("raw", [b"", b"kein json", b"[]", b'"x"', b"null", b'{"e":"cta_clicked","p":{},"extra":1}',
                                 b'{"e":"cta_clicked","p":{},"distinct_id":"acc_0123456789abcdef01234567"}', b"\xff\xfe"])
def test_garbage_bodies_are_dropped_silently(sent, raw):
    r = _post(raw=raw)
    assert r.status_code == 204 and r.content == b""
    assert _events(sent) == []


@pytest.mark.parametrize("vid", ["acc_0123456789abcdef01234567", "erika@example.com", "geheim-slug-123", "x" * 300, 5,
                                 VID2.upper(), VID + ":x", {"a": 1}])
def test_invalid_id_counts_as_no_id(sent, monkeypatch, vid):
    assert _post(vid=vid).status_code == 204
    evs = _events(sent)
    assert len(evs) == 1 and re.fullmatch(r"[0-9a-f]{32}", evs[0]["distinct_id"])
    assert evs[0]["properties"]["$process_person_profile"] is False
    monkeypatch.setenv(besuchslernen.ENV_STAGE, "consent")
    assert _post(vid=vid).status_code == 204
    assert len(_events(sent)) == 1   # in Stufe consent zählt das nicht als Einwilligung


# ----- 4. Grenzen: Body, Rate, nie Besucher-Daten weiter ---------------------------------------
def test_body_limit(sent):
    big = json.dumps({"e": "cta_clicked", "p": {"name": "login", "group": "home"}, "id": VID, "x": "a" * 3000})
    r = _post(raw=big)
    assert r.status_code == 204
    ok = json.dumps({"e": "cta_clicked", "p": {"name": "login", "group": "home"}, "id": VID}) + " " * 1900
    assert len(ok) <= besuchslernen.BODY_MAX and _post(raw=ok).status_code == 204
    assert [e["event"] for e in _events(sent)] == ["cta_clicked"]
    assert besuchslernen.counts()["dropped_body"] == 1 and besuchslernen.BODY_MAX == 2048


def test_rate_limit_per_client_in_memory(sent, monkeypatch):
    monkeypatch.setattr(besuchslernen, "RATE_LIMIT", 5)
    codes = [_post().status_code for _ in range(9)]
    assert codes == [204] * 9                                           # keine Auskunft nach außen
    monkeypatch.setattr(server, "_client_ip", lambda _r: "198.51.100.9")
    assert _post().status_code == 204                                   # anderer Client: eigenes Fenster
    assert len(_events(sent)) == 6
    assert besuchslernen.counts()["dropped_rate"] == 4
    # nach Ablauf des Fensters räumt die nächste Meldung alte IPs weg: nur die aktuelle bleibt im Speicher
    assert set(besuchslernen._HITS) == {IP, "198.51.100.9"}
    assert besuchslernen._rate_ok("192.0.2.1", besuchslernen._SWEPT_AT + besuchslernen.RATE_WINDOW + 1) == ""
    assert set(besuchslernen._HITS) == {"192.0.2.1"}


def test_f1_ipv6_addresses_of_one_64_net_share_one_limit(sent, monkeypatch):
    ip = {"v": ""}
    monkeypatch.setattr(server, "_client_ip", lambda _r: ip["v"])
    for i in range(300):
        ip["v"] = f"2001:db8:1:2::{i + 1:x}"
        assert _post().status_code == 204
    ip["v"] = "2001:db8:1:3::1"                                          # anderes /64: eigener Zähler
    assert _post().status_code == 204
    assert len(_events(sent)) == besuchslernen.RATE_LIMIT + 1
    assert besuchslernen.counts()["dropped_rate"] == 300 - besuchslernen.RATE_LIMIT
    assert set(besuchslernen._HITS) == {"2001:db8:1:2::/64", "2001:db8:1:3::/64"}


def test_f1_many_addresses_never_unblock_a_limited_client(sent, monkeypatch):
    monkeypatch.setattr(besuchslernen, "RATE_LIMIT", 3)
    monkeypatch.setattr(besuchslernen, "GLOBAL_LIMIT", 10**6)           # hier geht es um den Zähler je Client
    ip = {"v": "203.0.113.1"}
    monkeypatch.setattr(server, "_client_ip", lambda _r: ip["v"])
    for _ in range(5):
        _post()                                                         # 3 angenommen, dann gedeckelt
    assert besuchslernen.counts()["dropped_rate"] == 2
    now = besuchslernen.time.monotonic()
    for i in range(5200):                                               # Flut fremder Adressen (direkt, ohne HTTP)
        besuchslernen._rate_ok(f"10.{i // 65536}.{(i // 256) % 256}.{i % 256}", now)
    assert len(besuchslernen._HITS) == 5000                             # voll: Neue abgelehnt, nichts geleert
    assert "203.0.113.1" in besuchslernen._HITS
    before = besuchslernen.counts()["dropped_rate"]
    assert _post().status_code == 204
    assert besuchslernen.counts()["dropped_rate"] == before + 1         # der Gedeckelte bleibt gedeckelt
    assert len(_events(sent)) == 3


def test_f1_global_cap_over_all_clients(sent, monkeypatch, caplog):
    monkeypatch.setattr(besuchslernen, "GLOBAL_LIMIT", 10)
    ip = {"v": ""}
    monkeypatch.setattr(server, "_client_ip", lambda _r: ip["v"])
    with caplog.at_level("WARNING", logger="voicehook.besuchslernen"):
        for i in range(16):
            ip["v"] = f"198.51.100.{i + 1}"
            assert _post(vid=VID).status_code == 204
    assert len(_events(sent)) == 10
    assert besuchslernen.counts()["dropped_global"] == 6
    lines = [r.getMessage() for r in caplog.records if "Gesamt-Deckel" in r.getMessage()]
    assert len(lines) == 1 and "198.51.100" not in lines[0] and VID not in lines[0]   # eine Zeile je Fenster, ohne Nutzdaten
    assert besuchslernen.GLOBAL_LIMIT == 10 and besuchslernen.RATE_WINDOW == 60.0


def test_default_limits():
    assert (besuchslernen.RATE_LIMIT, besuchslernen.GLOBAL_LIMIT, besuchslernen._MAX_IPS) == (120, 600, 5000)


@pytest.mark.parametrize(("origin", "ok"), [(None, True), ("https://voicehook.ai", True), ("https://voicehook.ai/", True),
                                             ("http://testserver", True), ("https://evil.example", False), ("null", False),
                                             ("https://voicehook.ai.evil.example", False), ("https://www.voicehook.ai", False), ("", False)])
def test_f2_foreign_origin_is_dropped(sent, origin, ok):
    r = _post(vid=VID, headers={} if origin is None else {"origin": origin})
    assert r.status_code == 204 and r.content == b""
    assert len(_events(sent)) == (1 if ok else 0)
    assert besuchslernen.counts()["dropped_origin"] == (0 if ok else 1)


def test_f2_own_origin_follows_public_url(sent, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_PUBLIC_URL", "https://staging.voicehook.example/")
    assert _post(headers={"origin": "https://staging.voicehook.example"}).status_code == 204
    assert _post(headers={"origin": "https://voicehook.ai"}).status_code == 204
    assert len(_events(sent)) == 1 and besuchslernen.counts()["dropped_origin"] == 1


def test_f3_link_is_only_remembered_when_identify_was_queued(sent, monkeypatch):
    acc, wallet = make_account("kundin@example.com")
    real, full = kundenlernen.enqueue_ready, {"on": True}
    monkeypatch.setattr(kundenlernen, "enqueue_ready",
                        lambda ev: False if full["on"] and ev["event"] == "$identify" else real(ev))
    r1 = _post(vid=VID, headers={"x-wallet-token": wallet})
    assert r1.status_code == 204                                        # nicht verbunden: kein {"linked": true}
    assert VID not in besuchslernen._LINKS and besuchslernen.counts()["identified"] == 0
    full["on"] = False                                                  # Schlange wieder frei: es kommt nach
    assert _post(vid=VID, headers={"x-wallet-token": wallet}).json() == {"linked": True}
    assert _post(vid=VID, headers={"x-wallet-token": wallet}).json() == {"linked": True}
    evs = _events(sent)
    assert [(e["event"], e["distinct_id"]) for e in evs] == [("cta_clicked", acc), ("$identify", acc), ("cta_clicked", acc),
                                                              ("cta_clicked", acc)]
    assert besuchslernen._LINKS[VID] == acc and besuchslernen.counts()["identified"] == 1
    assert IP not in json.dumps(sent) and "198.51.100.9" not in json.dumps(sent)


def test_nothing_about_the_visitor_reaches_the_sender(sent):
    acc, wallet = make_account("kundin@example.com")
    h = {"x-wallet-token": wallet, "x-anon-id": "51b5c45db3cdfc3605cdef41d3ea3783", "x-forwarded-for": "198.51.100.7",
         "referer": "https://voicehook.ai/r/geheim-slug-123?invite=ABCDEF&name=Erika", "accept-language": "de-DE",
         "cookie": "geheim_cookie=wert123"}
    assert _post("room_joined", {"group": "room", "mode": "invite"}, vid=VID, headers=h, ua=UA_PHONE).status_code == 200
    assert _post("page_viewed", {"group": "room", "lang": "de"}, headers={k: v for k, v in h.items() if k != "x-wallet-token"}, ua=UA_PHONE).status_code == 204
    evs = _events(sent)
    blob = json.dumps(sent)
    for secret in (IP, "198.51.100", "Mozilla", "iPhone", "AppleWebKit", wallet, "51b5c45d", "geheim", "ABCDEF", "Erika",
                   "wert123", "kundin", "example.com", "de-DE", "$ip", "user_agent", "$current_url", "$pathname", "$referrer"):
        assert secret not in blob, secret
    allowed = {"group", "lang", "source", "campaign", "ref_host", "name", "state", "reason", "mode", "kind", "dur_bucket",
               "amount_cents", "device", "$lib", "$geoip_disable", "$process_person_profile", "$anon_distinct_id"}
    for e in evs:
        assert set(e) == {"event", "distinct_id", "timestamp", "properties"}
        assert set(e["properties"]) <= allowed and e["properties"]["$geoip_disable"] is True
    assert {e["properties"].get("device") for e in evs if e["event"] != "$identify"} == {"mobile"}
    assert [e["distinct_id"] for e in evs][:2] == [acc, acc]


# ----- 5. Wer nichts sendet --------------------------------------------------------------------
@pytest.mark.parametrize("ua", ["", "curl/8.5.0", "python-requests/2.32", "Mozilla/5.0 (compatible; Googlebot/2.1)",
                                "LinkedInBot/1.0", "node", "undici", "Mozilla/5.0",
                                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 HeadlessChrome/141.0 Safari/537.36"])
def test_bots_and_programs_send_nothing(sent, ua):
    assert _stage(ua=ua) == {"stage": "off"}
    assert _post(vid=VID, ua=ua).status_code == 204
    assert _events(sent) == [] and besuchslernen.counts()["dropped_bot"] == 1


def test_internal_browser_exempt_key_exempt_account_and_optout_send_nothing(sent, monkeypatch):
    # intern markierter Browser (Cookie vh_int, geht auch ohne Kennung und ohne Kopfzeilen mit)
    assert _stage(cookies={admin_funnel.INTERNAL_COOKIE: "1"}) == {"stage": "off"}
    assert _post(cookies={admin_funnel.INTERNAL_COOKIE: "1"}).status_code == 204
    # Ausnahme-Merkmal: Browser-ID, wie web/besuch.js sie nach einem Ja mitschickt (K6), und Gast-IP
    anon = "51b5c45db3cdfc3605cdef41d3ea3783"
    monkeypatch.setenv("VH_FREE_EXEMPT_KEYS", freetier.identity_keys(anon, None)[0])
    assert _stage({"X-Anon-Id": anon}) == {"stage": "off"}
    assert _post(vid=VID, headers={"X-Anon-Id": anon}).status_code == 204
    assert _stage() == {"stage": "all"}                                 # ohne die Kopfzeile nicht erkannt
    monkeypatch.setenv("VH_FREE_EXEMPT_KEYS", freetier.identity_keys(None, IP)[0])
    assert _stage() == {"stage": "off"} and _post().status_code == 204
    monkeypatch.delenv("VH_FREE_EXEMPT_KEYS")
    # Ausnahme-Konto und Widerspruchsliste
    db.record_oauth_identity("github", "424242", "owner@example.com")
    owner, w_owner = make_account("owner@example.com")
    weg, w_weg = make_account("weg@example.com")
    monkeypatch.setenv("VH_FREE_EXEMPT_ACCOUNTS", "github:424242")
    monkeypatch.setenv(kundenlernen.ENV_OPTOUT, weg)
    assert freetier.account_exempt(owner)
    for w in (w_owner, w_weg):
        assert _stage({"x-wallet-token": w}) == {"stage": "off"}
        assert _post(vid=VID, headers={"x-wallet-token": w}).status_code == 204
    assert _events(sent) == []
    assert besuchslernen.counts()["skipped_internal"] == 5
    # Gegenprobe: ein normales Konto sendet
    _acc, w_ok = make_account("ok@example.com")
    assert _stage({"x-wallet-token": w_ok}) == {"stage": "all"}
    assert _post(vid=VID, headers={"x-wallet-token": w_ok}).status_code == 200
    assert len(_events(sent)) == 2


def test_read_error_sends_nothing(sent, monkeypatch):
    _acc, wallet = make_account()

    def _boom(_acc):
        raise kundenlernen._ReadError("Ausnahme-Konto")

    monkeypatch.setattr(kundenlernen, "_exempt", _boom)
    assert _stage({"x-wallet-token": wallet}) == {"stage": "off"}
    assert _post(vid=VID, headers={"x-wallet-token": wallet}).status_code == 204
    assert _events(sent) == [] and besuchslernen.counts()["skipped_error"] == 1


def test_visitor_events_never_crowd_out_account_events(sent, monkeypatch):
    """Besuchs-Ereignisse füllen höchstens die halbe Schlange; Konto-Ereignisse behalten Platz."""
    q = queue.Queue(maxsize=kundenlernen.QUEUE_MAX + kundenlernen.RESERVE)   # eigene Schlange, niemand leert sie
    monkeypatch.setattr(kundenlernen, "_Q", q)
    monkeypatch.setattr(kundenlernen, "_ensure_thread", lambda: None)
    ok = [kundenlernen.enqueue_ready({"event": "page_viewed", "distinct_id": "x", "properties": {"$ip": "203.0.113.9"}})
          for _ in range(kundenlernen.READY_MAX + 5)]
    assert ok.count(True) == kundenlernen.READY_MAX and not ok[-1]
    acc, _ = make_account()
    assert kundenlernen.capture(acc, "logged_in", {"method": "email"}) is True
    item = q.get_nowait()
    assert item[0] == kundenlernen._READY and "$ip" not in item[1]["properties"]
    assert item[1]["properties"]["$geoip_disable"] is True and item[1]["properties"]["$lib"] == "voicehook-server"
    assert kundenlernen.enqueue_ready({"event": "", "distinct_id": "x"}) is False
    assert kundenlernen.enqueue_ready({"event": "x"}) is False
    # Schlange bis zur festen Obergrenze mit Wiederholbarem füllen: topup_paid kommt trotzdem rein
    while q.qsize() < kundenlernen.QUEUE_MAX:
        assert kundenlernen.capture(acc, "logged_in", {"method": "email"}) is True
    assert kundenlernen.capture(acc, "logged_in", {"method": "email"}) is False
    assert kundenlernen.enqueue_ready({"event": "page_viewed", "distinct_id": "x", "properties": {}}) is False
    assert kundenlernen.capture(acc, "topup_paid", {"amount_cents": 2000}) is True
    assert q.qsize() == kundenlernen.QUEUE_MAX + 1


# ----- 6. Browser-Skript -----------------------------------------------------------------------
@pytest.mark.parametrize("js_test", JS_TESTS, ids=lambda p: p.name)
def test_besuch_js(js_test):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    r = subprocess.run([node, "--test", str(js_test)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    assert "# fail 0" in r.stdout or "ℹ fail 0" in r.stdout
    assert "# pass 0" not in r.stdout and "ℹ pass 0" not in r.stdout


def _js_api() -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    code = ("const b = require(process.argv[1]);"
            "console.log(JSON.stringify({events: b.EVENTS, groups: b.GROUPS, text: b.TEXT, id_key: b.ID_KEY,"
            " store_key: b.STORE_KEY, event_url: b.EVENT_URL, config_url: b.CONFIG_URL}))")
    r = subprocess.run([node, "-e", code, str(WEB / "besuch.js")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


def test_browser_and_server_whitelists_are_the_same():
    api = _js_api()
    assert (api["event_url"], api["config_url"]) == (EVENT, CONFIG)
    assert set(api["groups"]) == set(besuchslernen.GROUPS)
    assert set(api["events"]) == set(besuchslernen.EVENTS)
    for event, props in api["events"].items():
        assert set(props) | {"group"} == set(besuchslernen.EVENTS[event]), event
        for key, rule in props.items():
            if isinstance(rule, list):
                assert set(rule) == set(besuchslernen.VALUES.get(f"{event}.{key}") or besuchslernen.VALUES[key]), (event, key)
            else:
                assert key in besuchslernen.PATTERNS or key == "amount_cents", (event, key)


# ----- 7. Verdrahtung --------------------------------------------------------------------------
def test_pages_include_script_and_admin_pages_do_not():
    tag = '<script src="/besuch.js" defer></script>'
    for name in PAGES:
        assert (WEB / name).read_text().count(tag) == 1, name
    for d in ("guides", "anleitung"):
        for f in (WEB / d).glob("*.html"):
            assert f.read_text().count(tag) == 1, f.name
    for name in NOT_PAGES:
        assert "besuch.js" not in (WEB / name).read_text(), name


def test_no_third_party_script_token_or_host_in_web_code():
    """Im Browser läuft kein Skript eines Dritten mehr: kein posthog-js im Repo, kein Token, kein Host."""
    assert not list((WEB / "vendor").glob("posthog*"))
    for f in WEB.rglob("*"):
        if not f.is_file() or "vendor" in f.parts or f.suffix not in (".html", ".js", ".txt", ".md", ".json"):
            continue
        text = f.read_text(errors="replace")
        assert not re.search(r"phc_[A-Za-z0-9]{16,}", text), f.name
        assert "posthog.com" not in text and "posthog-js" not in text, f.name
    js = (WEB / "besuch.js").read_text()
    for gone in ("posthog.init", "window.posthog", "W.posthog", "createElement('script')", "document.cookie", "D.cookie"):
        assert gone not in js, gone
    code = "\n".join(line for line in js.splitlines() if not line.lstrip().startswith("//"))
    assert "sessionStorage" not in code and "cookie" not in code.lower()   # nur in Kommentaren genannt, nie benutzt
    assert "globalPrivacyControl === true" in js and "keepalive: true" in js


def test_caddy_is_untouched_by_besuchslernen():
    """Kein eigener Caddy-Weg mehr: /api/besuch/* läuft über den vorhandenen @api-Block, kein Reload beim Deploy."""
    cf = (ROOT / "infra" / "caddy" / "Caddyfile.tmpl").read_text()
    assert "besuch" not in cf.lower() and "posthog" not in cf.lower()
    assert "@api path /api/*" in cf


def test_call_hooks_are_wired_and_never_awaited():
    html = (WEB / "voice.html").read_text()
    for needle in ("try { vhBesuchWire(room, RoomEvent); } catch (_) {}", "vhBesuchLeft(fromEvent ? 'ended' : 'hangup');",
                   "vhBesuchMic('prompted');", "vhBesuchMic('denied', e);", "vhBesuchEv('first_speech')",
                   "vhBesuchEv('checkout_clicked'"):
        assert needle in html, needle
    assert html.count("vhBesuchMic('granted')") == 2   # Erfolg sofort und Erfolg nach der Frist
    assert "await vhBesuch" not in html and "await window.vhBesuch" not in html
    i = html.index("function vhBesuchEv(")
    body = html[i:html.index("function vhAgentSnippet(", i)]
    for word in ("room.name", "identity)", "textContent", "vhGuestName", "location."):
        assert word not in body.replace("p.identity === me.identity", ""), word   # nie Raum, Name, Text, Adresse
    assert "checkout_clicked" in (WEB / "aufladen.html").read_text()


def test_deploy_knows_the_stage_switch():
    assert besuchslernen.ENV_STAGE in (ROOT / "deploy" / "box_env.py").read_text()
    assert besuchslernen.ENV_STAGE in (ROOT / "docs" / "DEPLOY.md").read_text()


# ----- 8. Doku und Datenschutztext -------------------------------------------------------------
def test_docs_table_matches_events():
    text = (ROOT / "docs" / "kundenlernen.md").read_text()
    part = text[text.index("## Besuchslernen"):]
    for event, props in besuchslernen.EVENTS.items():
        assert f"`{event}`" in part, event
        for p in props:
            assert f"`{p}`" in part, (event, p)
    for values in besuchslernen.VALUES.values():
        for v in values:
            assert v in part, v
    for word in ("`off`", "`consent`", "`all`", besuchslernen.ENV_STAGE, "`device`", "`$identify`", "POST /api/besuch/e"):
        assert word in part, word
    assert "posthog-js" not in part.replace("kein posthog-js", "") and "Caddy reicht" not in part
    assert "bleibt wahr" not in text   # alter Satz "kein Browser-Skript bleibt wahr" ist weg


def _section_77(name: str) -> str:
    html = (WEB / name).read_text()
    start = html.index('<h3 id="besuch">7.7 ')
    return html[start:html.index("<h2>8. ", start)]


def test_privacy_text_is_true_about_browser_part():
    api = _js_api()
    de, en = (" ".join(_section_77(n).split()) for n in ("datenschutz.html", "privacy.html"))   # Zeilenumbrüche egal
    for word in ("Art. 6 Abs. 1 lit. a DSGVO", "§ 25 Abs. 1 TDDDG", "Art. 6 Abs. 1 lit. f DSGVO", "Global Privacy Control",
                 "PostHog", "Frankfurt", "Auswahl ändern", "data-besuch-open", "12 Monate", "vh-besuch-v1", "vh_besuch_id",
                 "IP-Adresse", "unseren Server", "ohne Kennung", "anderen offenen Fenstern", "neuen Kennung"):
        assert word in de, word
    for word in ("Art. 6(1)(a) GDPR", "section 25(1) TDDDG", "Art. 6(1)(f) GDPR", "Global Privacy Control", "PostHog",
                 "Frankfurt", "Change choice", "data-besuch-open", "12 months", "vh-besuch-v1", "vh_besuch_id",
                 "IP address", "our server", "without an identifier", "new identifier"):
        assert word in en, word
    for text in (de, en):
        assert "–" not in text and "—" not in text and " - " not in text   # keine Gedankenstriche
        assert "Skript des Dienstes" not in text and "script of the service" not in text and "Probewert" not in text
    for name, old in (("datenschutz.html", "keine Analyse-, Tracking- oder Werbedienste"),
                      ("privacy.html", "no analytics, tracking or advertising services")):
        full = (WEB / name).read_text()
        assert old not in full, name   # der alte Satz wäre jetzt falsch
        assert "(Abschnitt 7.7)" in full or "(section 7.7)" in full
        assert api["store_key"] in full and api["id_key"] in full and "ph_" not in full, name
        assert "jsdelivr" not in full.lower(), name
    for lang in ("de", "en"):
        t = api["text"][lang]
        assert set(t) == {"msg", "more", "short", "moreShort", "msgAll", "shortAll", "yes", "no", "close", "aria", "gpc"}
        assert all("–" not in v and "—" not in v for v in t.values())
    assert (api["text"]["de"]["yes"], api["text"]["de"]["no"]) == ("Einverstanden", "Nein danke")
    assert (api["text"]["en"]["yes"], api["text"]["en"]["no"]) == ("OK", "No thanks")
