"""Owner-delegierte Einladung "ow" (Produktentscheidung 28.10.): der Agent, den der angemeldete Call-Inhaber
über den Agenten-Link SEINER Call-Seite holt, ist automatisch sein eigener Agent (owner_agent,
Konto-Kanban), ohne Agenten-Schlüssel. Gemintet nur für den angemeldeten Raum-Inhaber; Gäste,
anonyme Besucher und klassische Einladungen geben das nie. Helfer-Credentials erben es.
Jede Regel mit Positivkontrolle."""

from __future__ import annotations

import time

import pytest

from agent import agent_keys, kanban_routes
from agent import kanban_account as ka
from agent import server as srv
from agent.tokens import (
    _b64u,
    _b64u_decode,
    mint_agent_call_invite,
    mint_invite,
    mint_owner_invite,
    verify_invite,
    verify_livekit_token,
)

from .billing_helpers import make_account
from .test_bridge import ROOM, SECRET, _env, _h, client  # noqa: F401
from .test_kanban_routes import _iso, _new, acc, sent  # noqa: F401

LK = {"api_key": "API_TEST", "api_secret": "secret_test_value"}
EXP = lambda: int(time.time()) + 600  # noqa: E731


@pytest.fixture
def gates(monkeypatch):
    for fn in ("_require_active_room", "_require_human_for_operator", "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)


# ----- tokens: Form, Raum, Ablauf, Signatur ---------------------------------------------------

def test_owner_invite_verify_room_expiry_signature():
    inv = mint_owner_invite(ROOM, 2000, secret=SECRET)
    v = verify_invite(inv, ROOM, secret=SECRET, now=1000)
    assert v.valid and v.kind == "ow" and v.exp == 2000 and v.role == ""
    assert verify_invite(inv, "anderer-raum-1", secret=SECRET, now=1000).reason == "room mismatch"
    assert verify_invite(inv, ROOM, secret=SECRET, now=2001).reason == "expired"
    assert verify_invite(inv, ROOM, secret="falsch", now=1000).reason == "bad signature"
    p = inv.split(".")
    longer = ".".join((p[0], _b64u(b"9999"), p[2], p[3]))   # Ablauf verlängert, Signatur alt
    assert verify_invite(longer, ROOM, secret=SECRET, now=1000).reason == "bad signature"
    as_ac = ".".join((p[0], p[1], _b64u(b"ac:o"), p[3]))      # Tag getauscht: nie austauschbar
    assert verify_invite(as_ac, ROOM, secret=SECRET, now=1000).reason == "bad signature"
    assert _b64u_decode(p[2]) == b"ow"
    # Positivkontrolle der anderen Formen: klassisch und ac:o sind nie "ow"
    assert verify_invite(mint_invite(ROOM, 600, secret=SECRET), ROOM, secret=SECRET).kind == ""
    assert verify_invite(mint_agent_call_invite(ROOM, EXP(), "o", secret=SECRET), ROOM, secret=SECRET).kind == "ac"


def test_owner_invite_account_only_for_ow(acc):  # noqa: F811
    a, _h0 = acc
    assert srv.owner_invite_account(mint_owner_invite(ROOM, EXP()), ROOM) == a
    assert srv.owner_invite_account(mint_invite(ROOM, 600), ROOM) is None
    assert srv.owner_invite_account(mint_owner_invite("anderer-raum-1", EXP()), ROOM) is None
    assert srv.owner_invite_account("", ROOM) is None
    assert srv.owner_invite_account(mint_owner_invite("anderer-raum-1", EXP()), "anderer-raum-1") is None  # kein Konto


# ----- Mint nur für den angemeldeten Inhaber --------------------------------------------------

def _human(client, headers=None, invite=None):  # noqa: F811
    r = client.post("/api/token", json={"room": ROOM, "identity": "gast-ab12cd",
                                        "invite": invite or mint_invite(ROOM, 600)}, headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()


def test_agent_invite_only_for_logged_in_owner(client, acc, gates):  # noqa: F811
    _a, owner_h = acc
    inv = _human(client, owner_h)["agent_invite"]
    assert verify_invite(inv, ROOM).kind == "ow"
    _b, tok_b = make_account("gast@example.com")
    assert _human(client, {"X-Wallet-Token": tok_b})["agent_invite"] is None   # anderes Konto
    assert _human(client)["agent_invite"] is None                              # anonym


def test_guest_with_owner_link_passes_on_only_classic(client, acc, gates):  # noqa: F811
    """Ein Mensch darf den Inhaber-Link öffnen; seine Seite teilt aber nur klassisch weiter."""
    _a, owner_h = acc
    ow = mint_owner_invite(ROOM, EXP())
    share = _human(client, invite=ow)["agent_invite"]
    v = verify_invite(share, ROOM)
    assert v.valid and v.kind == ""
    assert verify_invite(_human(client, owner_h, invite=ow)["agent_invite"], ROOM).kind == "ow"   # Positivkontrolle


@pytest.mark.parametrize("path", ["/api/host-call", "/api/invite-room"])
def test_room_creation_agent_invite_only_for_owner(client, gates, monkeypatch, path):  # noqa: F811
    monkeypatch.setattr(srv, "_host_rate_ok", lambda ip: True)
    monkeypatch.setattr(srv.billing_routes, "payer_for_call", lambda *a: (None, ["k"]))
    monkeypatch.setattr(srv.billing_routes, "register_new_room", lambda *a, **k: None)
    for owner in (False, True):
        monkeypatch.setattr(srv, "_is_room_owner", lambda room, req, o=owner: o)
        r = client.post(path, json={"identity": "host-a"})
        assert r.status_code == 200, r.text
        j = r.json()
        if owner:
            assert verify_invite(j["agent_invite"], j["room"]).kind == "ow"
        else:
            assert j["agent_invite"] is None
        assert verify_invite(j["invite_url"].split("invite=")[1].split("&")[0], j["room"]).kind == ""  # Menschen-Link klassisch


# ----- (d) Operator-Join: vh.owner_agent im LiveKit-Token ------------------------------------

def _op_token(client, op_invite: str, ident: str = "claude-own-1") -> str:  # noqa: F811
    r = client.get("/api/token", params={"room": ROOM, "identity": ident, "invite": "1",
                                          "op_invite": op_invite, "name": "dev-2", "model": "opus-5.5"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def test_operator_join_owner_attr_for_ow_not_classic(client, acc, gates):  # noqa: F811
    a, _h0 = acc
    attrs = verify_livekit_token(_op_token(client, mint_owner_invite(ROOM, EXP())), **LK)["attributes"]
    assert attrs.get(agent_keys.OWNER_ATTR) == "1" and attrs.get(ka.ATTR_OWNER_ACCT) == ka.tag(a)
    attrs = verify_livekit_token(_op_token(client, mint_invite(ROOM, 600), "gast-agent-1"), **LK)["attributes"]
    assert agent_keys.OWNER_ATTR not in attrs
    # ow eines anderen Raums: 403 am Tor, nie Inhaber
    r = client.get("/api/token", params={"room": ROOM, "identity": "x-1", "invite": "1",
                                          "op_invite": mint_owner_invite("anderer-raum-1", EXP())})
    assert r.status_code == 403


def test_room_of_other_account_ow_gives_nothing(client, acc, gates, monkeypatch):  # noqa: F811
    """Konto des Raums gewechselt/fehlt: (d) gibt das Ersteller-Konto, nie ein geratenes."""
    monkeypatch.setattr(ka, "account_for_room", lambda room: None)
    attrs = verify_livekit_token(_op_token(client, mint_owner_invite(ROOM, EXP())), **LK)["attributes"]
    assert agent_keys.OWNER_ATTR not in attrs


# ----- Ende zu Ende: Helfer erben, Kanban-Relay 200 vs 403 -----------------------------------

def _bridge(client, ident: str, invite: str) -> dict:  # noqa: F811
    r = client.post("/api/bridge/join", json={"invite_url": f"https://voicehook.ai/r/{ROOM}?invite={invite}",
                                              "name": ident, "identity": ident, "model": "opus-5.5"})
    assert r.status_code == 200, r.text
    return r.json()


def _relay_tok(client, bearer: str) -> str:  # noqa: F811
    r = client.post("/api/helper/credential", headers=_h(bearer), json={"label": "Mac"})
    assert r.status_code == 200, r.text
    return r.json()


def test_bridge_ow_join_helper_kanban_200_classic_403(client, acc, sent):  # noqa: F811
    a, _h0 = acc
    _new(a)
    own = _relay_tok(client, _bridge(client, "haupt", mint_owner_invite(ROOM, EXP()))["session"])["token"]
    guest = _relay_tok(client, _bridge(client, "gast", mint_invite(ROOM, 600))["session"])["token"]
    assert kanban_routes  # Modul geladen (Relay-Routen)
    r = client.get("/api/activity/relay/tasks?scope=all&from=Scout", headers=_h(own))
    assert r.status_code == 200 and len(r.json()["cards"]) == 1
    r = client.get("/api/activity/relay/tasks?scope=all&from=Scout", headers=_h(guest))
    assert (r.status_code, r.json().get("error")) == (403, "not_owner_agent")


def test_cli_ow_join_helper_kanban_200_classic_403(client, acc, sent, gates):  # noqa: F811
    a, _h0 = acc
    _new(a)
    out = {}
    for who, inv in (("own", mint_owner_invite(ROOM, EXP())), ("guest", mint_invite(ROOM, 600))):
        cred = _relay_tok(client, _op_token(client, inv, f"claude-{who}-1"))
        assert client.get("/api/helper/pump?timeout=0", headers=_h(cred["pump"]["token"])).status_code == 200
        out[who] = cred
    r = client.get("/api/activity/relay/tasks?scope=all&from=Scout", headers=_h(out["own"]["token"]))
    assert r.status_code == 200 and len(r.json()["cards"]) == 1
    assert client.get("/api/cli/tasks?scope=open", headers=_h(out["own"]["pump"]["token"])).status_code == 200
    r = client.get("/api/activity/relay/tasks?scope=all&from=Scout", headers=_h(out["guest"]["token"]))
    assert (r.status_code, r.json().get("error")) == (403, "not_owner_agent")


def test_agent_call_ac_o_stays_foreign(client, acc, sent, gates, monkeypatch):  # noqa: F811
    """ac:o (create_call) bleibt fremd: der Agent-Call speichert kein Ersteller-Konto (MCP ohne
    Anmeldung), Inhaber wird erst, wer den Menschen-Link öffnet."""
    from agent import agent_call

    monkeypatch.setattr(agent_call, "before_operator_join", lambda room: None)
    attrs = verify_livekit_token(_op_token(client, mint_agent_call_invite(ROOM, EXP(), "o")), **LK)["attributes"]
    assert agent_keys.OWNER_ATTR not in attrs


# ----- Kontoseite: Agenten-Schlüssel nur für Entwickler-Konten -------------------------------

def test_agent_keys_list_developer_flag(client, acc, monkeypatch):  # noqa: F811
    _a, h = acc
    r = client.get("/api/account/agent-keys", headers=h)
    assert r.status_code == 200 and r.json()["developer"] is False
    from agent import freetier

    monkeypatch.setattr(freetier, "account_exempt", lambda account: True)
    assert client.get("/api/account/agent-keys", headers=h).json()["developer"] is True
