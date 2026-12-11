"""Activity-Relay für Helfer-Sessions (Produktentscheidung 18.10.2026): eine gejointe Session mintet ein
raumgebundenes Token; wer es hat, hängt ohne Join Zeilen an DEREN Feed ("Helfer <Label>: ...").
Positivkontrolle: auf origin/main rot (Route, tokens.mint_relay_token und relay_line fehlen)."""

from __future__ import annotations

import json
import time

import pytest

from agent import activity, bridge, statustakt, tokens
from agent import server as srv
from agent.tests import test_bridge as tb
from agent.tests.test_bridge import FakeRoom, _h, _join

from .test_bridge import _env  # noqa: F401  (Fixture)

client = tb.client


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)
    monkeypatch.setattr(bridge, "ACTIVITY_PUBLISH_S", 0)


def _mint(c, j, label="Mac") -> dict:
    r = c.post("/api/bridge/activity/relay-token", headers=_h(j["session"]), json={"label": label})
    assert r.status_code == 200, r.text
    return r.json()


def _relay(c, tok, text="Ring-Design fertig", **kw):
    return c.post("/api/activity/relay", headers=_h(tok), json={"text": text}, **kw)


def _feed(room) -> list[str]:
    acts = [p for t, p in room.local_participant.published if t == "operator.activity"]
    return acts[-1]["lines"] if acts else []


def test_mint_relay_line_lands_in_minting_feed_with_label(client):
    j = _join(client)
    m = _mint(client, j)
    assert m["url"].endswith("/api/activity/relay") and m["expires_in"] > 0 and m["label"] == "Mac"
    assert j["session"] not in m["token"]
    r = _relay(client, m["token"])
    assert r.status_code == 200, r.text
    assert r.json()["line"].endswith(" relay: Helfer Mac: Ring-Design fertig")
    tb._wait(lambda: any(x.endswith("Helfer Mac: Ring-Design fertig") for x in _feed(FakeRoom.instances[-1])))
    s = next(iter(bridge.REGISTRY.sessions.values()))
    assert s.activity_own is False   # zählt nicht als eigene Aktivität des Agenten
    # nie gesprochen: kein say-Paket
    assert not [t for t, _ in FakeRoom.instances[-1].local_participant.published if t == "operator.say"]


def test_relay_token_is_not_an_invite(client):
    j = _join(client)
    tok = _mint(client, j)["token"]
    assert not tokens.verify_invite(tok, tb.ROOM).valid
    assert client.get("/api/bridge/next", headers=_h(tok), params={"timeout": 0}).status_code == 404


def test_relay_label_too_long_422(client):
    j = _join(client)
    r = client.post("/api/bridge/activity/relay-token", headers=_h(j["session"]), json={"label": "x" * 23})
    assert r.status_code == 422


def test_relay_after_session_end_is_410(client):
    j = _join(client)
    tok = _mint(client, j)["token"]
    assert client.post("/api/bridge/leave", headers=_h(j["session"]), json={}).status_code == 200
    assert _relay(client, tok).status_code == 410
    bridge.REGISTRY.sessions.clear()   # aus dem Speicher gefallen: weiterhin 410
    assert _relay(client, tok).status_code == 410


def test_relay_expired_token_410(client):
    j = _join(client)
    s = next(iter(bridge.REGISTRY.sessions.values()))
    tok = tokens.mint_relay_token(tb.ROOM, int(time.time()) - 5, tokens.relay_sid(s.token_hash), "Mac")
    assert _relay(client, tok).status_code == 410
    assert j


def test_relay_forged_or_wrong_room_403(client):
    _join(client)
    s = next(iter(bridge.REGISTRY.sessions.values()))
    sid = tokens.relay_sid(s.token_hash)
    exp = int(time.time()) + 600
    wrong_room = tokens.mint_relay_token("anderer-raum-XY99", exp, sid, "Mac")
    assert _relay(client, wrong_room).status_code == 403
    forged = tokens.mint_relay_token(tb.ROOM, exp, sid, "Mac", secret="not-the-secret")
    assert _relay(client, forged).status_code == 403
    good = tokens.mint_relay_token(tb.ROOM, exp, sid, "Mac")
    parts = good.split(".")
    parts[3] = tokens._b64u(b"Boss")   # Label getauscht -> Signatur passt nicht
    assert _relay(client, ".".join(parts)).status_code == 403
    assert _relay(client, "garbage").status_code == 403
    assert client.post("/api/activity/relay", json={"text": "x"}).status_code == 401
    assert _relay(client, good).status_code == 200   # Positivkontrolle


def test_relay_token_never_in_query(client):
    j = _join(client)
    tok = _mint(client, j)["token"]
    r = client.post(f"/api/activity/relay?token={tok}", json={"text": "x"})
    assert r.status_code == 400
    r = client.post("/api/activity/relay?x=1", headers=_h(tok), json={"text": "x"})
    assert r.status_code == 400


def test_relay_rate_limit_429_per_token(client, monkeypatch):
    monkeypatch.setattr(bridge, "ACTIVITY_LIMIT", 3)
    j = _join(client)
    a = _mint(client, j, "Mac")["token"]
    b = _mint(client, j, "Ring")["token"]
    codes = [_relay(client, a, f"schritt {i}").status_code for i in range(4)]
    assert codes == [200, 200, 200, 429]
    assert _relay(client, b, "eigenes Fenster").status_code == 200


def test_relay_text_is_scrubbed_and_capped(client):
    j = _join(client)
    tok = _mint(client, j)["token"]
    line = _relay(client, tok, "deploy mit token=supergeheim123 " + "a " * 200).json()["line"]
    assert "supergeheim123" not in line and len(line) <= activity.LINE_MAX


def test_solo_room_second_join_ok_and_relay_works(client, monkeypatch):
    """Solo mit mehreren Agenten (Produktentscheidung 20.10.): zweiter Agent tritt bei, Relay läuft weiter."""
    j = _join(client)
    monkeypatch.setattr(srv, "_room_is_solo", lambda room: True)
    r = client.post("/api/bridge/join", json={"invite_url": f"https://voicehook.ai/r/{tb.ROOM}",
                                              "name": "Zweiter", "model": "m"})
    assert r.status_code == 200, r.text
    tok = _mint(client, j)["token"]
    assert _relay(client, tok, "Mac baut den Ring").status_code == 200
    assert len(bridge.REGISTRY.active()) == 2


def test_relay_line_english_room(client, monkeypatch):
    monkeypatch.setattr(FakeRoom, "metadata", json.dumps({"vh.lang": "en"}), raising=False)
    j = _join(client)
    tok = _mint(client, j)["token"]
    assert _relay(client, tok, "ring done").json()["line"].endswith(" relay: helper Mac: ring done")


def test_activity_block_relay_rule_only_with_relay_lines(monkeypatch):
    from agent import solo

    plain = activity.activity_block(["10:00:00 Bash: Tests"], "Claude")
    assert "Helfer" not in plain
    blk = activity.activity_block(["10:00:00 relay: Helfer Mac: Ring fertig"], "Claude")
    assert "Helfer-Session" in blk and "mein Helfer" not in blk
    monkeypatch.setattr(solo, "first_person", lambda: True)
    blk = activity.activity_block(["10:00:00 relay: Helfer Mac: Ring fertig"], "Claude")
    assert "Ich-Form" in blk and "(\"<Name> ...\")" in blk and "mein Helfer" not in blk
    assert activity.activity_desc("10:00:00 relay: Helfer Mac: Ring fertig") == "Helfer Mac: Ring fertig"


def test_stream_instruction_names_helper():
    out = statustakt.stream_instruction([("activity", "Helfer Mac: Ring fertig")])
    assert "sag \"<Name> ...\"" in out and "mein Helfer" not in out
    assert "Helfer <Name>" not in statustakt.stream_instruction([("activity", "Tests laufen")])
