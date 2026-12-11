"""Bridge-mode notice: POST /api/bridge/join answers with `notice` {kind: "bridge_mode",
text}, advice to the AGENT on what the optional CLI adds. Once in the join answer, once
in the first `next` (for agents that never read the join answer), never again, never
published into the call. Off with `quiet: true`, like `share`; `notes` stays as it was."""

from __future__ import annotations

import json
import re

from agent import bridge_routes
from agent.tests import test_bridge as tb
from agent.tests.test_bridge import FakeRoom, _h, _join

_env = tb._env        # autouse: Fake-LiveKit, frische Registry (wie test_bridge)
client = tb.client    # TestClient-Fixture


def _next(client, session):
    r = client.get("/api/bridge/next?timeout=0", headers=_h(session))
    assert r.status_code == 200
    return r.json()


def test_notice_in_join_and_only_the_first_next(client):
    j = _join(client)
    assert j["notice"] == bridge_routes.NOTICE and j["notice"]["kind"] == "bridge_mode"
    assert j["notes"] == []                                # notes unchanged
    first, second = _next(client, j["session"]), _next(client, j["session"])
    assert first["notice"] == bridge_routes.NOTICE
    assert "notice" not in second
    assert "notice" not in _next(client, j["session"])


def test_quiet_drops_notice_in_join_and_next(client):
    j = _join(client, quiet=True)
    assert j["session"] and "notice" not in j             # positive control: joined normally
    assert "notice" not in _next(client, j["session"])


def test_notice_is_never_published_into_the_call(client):
    j = _join(client, persona="P", greet="Hallo, hier ist Claude.")
    assert j["notice"]                                     # positive control: notice present
    _next(client, j["session"])
    sent = json.dumps(FakeRoom.instances[-1].local_participant.published, ensure_ascii=False)
    assert "operator.say" in sent                          # the greet did go out
    assert "bridge_mode" not in sent and "voicehook-agent CLI" not in sent


def test_notice_text_is_plain_and_true():
    t = bridge_routes.NOTICE["text"]
    assert not re.search("[–—]", t)                        # no en/em dash
    assert not re.search("[\U0001F000-\U0001FAFF☀-➿]", t)  # no emoji
    assert "REFERENCE.md" in t and "OK" in t
    # The bridge has persona/interrupt (send) and the status board: never claim otherwise.
    assert "operator.persona" in bridge_routes.bridge.SEND_TOPICS
    assert "operator.interrupt" in bridge_routes.bridge.SEND_TOPICS
    assert "persona" not in t.lower() and "interrupt" not in t.lower() and "board" not in t.lower()
