"""Join hint (E8): POST /api/bridge/join answers with `share` {text, url}, one line the
agent passes to its OWN user. Never spoken, never published into the call. Off per
request with `quiet: true`; every existing answer field stays as it was."""

from __future__ import annotations

import json
import re

from agent import bridge_routes
from agent.tests import test_bridge as tb
from agent.tests.test_bridge import FakeRoom, _h, _join

_env = tb._env        # autouse: Fake-LiveKit, frische Registry (wie test_bridge)
client = tb.client    # TestClient-Fixture

TEXT = "joined via voicehook.ai · Talk with your agents"
URL = "https://voicehook.ai/?utm_source=agent-join&utm_campaign=viral"
OLD_KEYS = {"session", "expires_in", "room", "identity", "idle_timeout_s", "peers", "notes", "lang",
            "cli_min", "cli_latest",  # CLI-Versions-Tor (cliversion.py)
            "instructions", "context",  # Call-Kontext (context.py), immer dabei
            "humans_present",  # Menschen im Raum (12.10.)
            "solo",  # Ein-Agent-Modus (solo.py), Join-Antwort seit #409
            "owner_agent",  # eigener Agent des Raum-Kontos oder Gast (#1084)
            "caller_agent",  # Anrufer-Agent eines Raums ohne Konto (#1085)
            "server_version", "server_commit", "cli_update",  # Versions-Hinweis (version.py)
            "voice",  # eindeutig vergebene Stimme je Agent (#684)
            "read_every_s", "read_rule"}  # Lese-Regel im laufenden Call (lesewache.py, Produktentscheidung 08.12.)
# voice_wish + voice_reassigned kommen optional hinzu (nur bei Stimm-Neuvergabe)
_VOICE_EXTRA = {"voice_wish", "voice_reassigned"}
assert "caller_scope" not in OLD_KEYS   # steht nur beim Anrufer-Agenten (test_agent_call), nie bei einem normalen Join


def test_join_answer_carries_share(client):
    j = _join(client)
    assert j["share"] == {"text": TEXT, "url": URL}
    assert (OLD_KEYS | {"share", "notice"}).issubset(set(j))   # Pflichtfelder vorhanden
    assert set(j) - _VOICE_EXTRA == OLD_KEYS | {"share", "notice"}  # keine unbekannten Extras


def test_quiet_drops_share_and_keeps_every_other_field(client):
    j = _join(client, quiet=True)
    assert "share" not in j
    assert OLD_KEYS.issubset(set(j)) and j["session"]     # positive control: joined normally
    assert set(j) - _VOICE_EXTRA == OLD_KEYS              # keine unbekannten Extras


def test_quiet_false_keeps_share(client):
    assert _join(client, quiet=False)["share"]["url"] == URL


def test_share_is_never_published_into_the_call(client):
    j = _join(client, persona="P", greet="Hallo, hier ist Claude.")
    assert j["share"]                                      # positive control: hint present
    sent = json.dumps(FakeRoom.instances[-1].local_participant.published, ensure_ascii=False)
    assert "operator.say" in sent                          # the greet did go out
    assert "utm_source" not in sent and "Talk with your agents" not in sent


def test_share_only_in_the_join_answer(client):
    j = _join(client)
    r = client.get("/api/bridge/next?timeout=0", headers=_h(j["session"]))
    assert r.status_code == 200 and "share" not in r.json()
    r = client.get("/api/bridge/status", headers=_h(j["session"]))
    assert "share" not in r.json()


def test_share_answer_is_a_copy():
    assert bridge_routes.SHARE == {"text": TEXT, "url": URL}
    line = f"{TEXT} {URL}"
    assert not re.search("[–—]", line)                         # no en/em dash
    assert not re.search("[\U0001F000-\U0001FAFF☀-➿]", line)    # no emoji
