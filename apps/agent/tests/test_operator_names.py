"""P1 (Produktentscheidung 10.10.2026, Call FHQL): dev2 joint per Bridge mit name+label "dev2", Delta nannte
ihn "bridge". Ursache: guide.agent_display_name("dev2") -> None (Wörter mit Ziffern fielen
raus), dann wurde der Name aus der Identität "dev2-bridge-0ad4" abgeleitet.
Erwartet überall (Chip, Statusboard, /api/bridge/status, Delta, Transkript): label -> name
-> Modellname, nie aus der Identität."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import pytest

from agent import participants
from agent.bridge import peer_info
from agent.worker import operator_agent_name, operator_speaker

from .test_bridge import ROOM, FakeRoom, _env, client  # noqa: F401


def _attrs_after_join(c, body: dict) -> tuple[str, dict]:
    r = c.post("/api/bridge/join", json={"invite_url": f"https://voicehook.ai/r/{ROOM}", "model": "claude-opus-5-5", **body})
    assert r.status_code == 200, r.text
    tok = FakeRoom.instances[-1].connected_with[1]
    claims = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "=="))
    return r.json()["identity"], claims["attributes"], claims.get("name")


@pytest.mark.parametrize(("body", "want"), [
    ({"name": "dev2", "label": "dev2"}, "dev2"),
    ({"label": "dev2"}, "dev2"),
    ({"name": "dev2"}, "dev2"),
    ({"label": "voicehook-dev2-staging"}, "voicehook-dev2-staging"),
    ({}, "Opus 5.5"),
])
def test_name_chain_everywhere(client, body, want):  # noqa: F811
    ident, attrs, lk_name = _attrs_after_join(client, body)
    p = SimpleNamespace(identity=ident, name=lk_name or ident, attributes=attrs, kind=0, track_publications={})
    assert participants.operator_name(p) == want                        # Teilnehmerliste/Transkript
    room = SimpleNamespace(remote_participants={ident: p})
    assert operator_agent_name(room) == want                            # Delta-Sprechname
    assert operator_speaker(room, ident) == want                        # Transkript-Sprecher
    assert peer_info(p)["label"] == want                                 # /api/bridge/status
    assert "bridge" not in participants.operator_name(p).lower() or "bridge" in want


def test_never_derived_from_identity():
    p = SimpleNamespace(identity="dev2-bridge-0ad4", name="dev2-bridge-0ad4", attributes={"vh.role": "agent"})
    assert participants.operator_spoken_name(p) is None and participants.operator_name(p) == "Agent"
    room = SimpleNamespace(remote_participants={p.identity: p})
    assert operator_agent_name(room) is None   # Delta sagt "dein Agent"


@pytest.mark.parametrize(("model", "want"), [
    ("claude-opus-5-5", "Opus 5.5"), ("anthropic/claude-sonnet-4-5-20250929", "Sonnet 4.5"),
    ("deepseek-v4", "DeepSeek V4"), ("gpt-5", "GPT 5"), ("unbekannt", None), ("", None),
])
def test_model_name(model, want):
    assert participants.model_name(model) == want


def test_old_names_still_clean():
    for raw, want in (("Claude (opus-4.6)", "Claude"), ("Promo-Agent", "Promo-Agent"), ("4711", None)):
        p = SimpleNamespace(identity="x-1", name="x-1", attributes={"vh.role": "agent", "vh.name": raw})
        assert participants.operator_spoken_name(p) == want, raw
