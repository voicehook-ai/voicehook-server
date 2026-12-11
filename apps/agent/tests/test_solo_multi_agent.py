# ruff: noqa: F811  (client/_env: Fixtures aus test_bridge)
"""Solo mit mehreren Agenten (Produktentscheidung 20.10.2026, Korrektur der Produktsemantik).

"Solo" heißt: JEDER Agent, der dem Call beitritt, bekommt SEINE eigene Stimme, Delta spricht
für ihn in der Ich-Form. Ein zweiter Agent (z. B. OpenCode/DeepSeek neben Claude Code) darf
einem Solo-Call beitreten; vorher bekam er 409 ("only one agent per call"), das war ein Bug.

- Join: zweiter Agent im Solo-Raum über Bridge/MCP und CLI-Token-Pfad -> kein 409.
- Stimmen: der erste Agent (Lead) spricht über Deltas Session-TTS (Wunsch oder Deltas eigene,
  kein Wechsel beim Beitritt, Bug 19.10.), jeder weitere bekommt eine eigene, freie Stimme
  (nie Deltas, nie eine belegte); Rejoin desselben Agenten (neues Zufallssuffix) bekommt
  seine Stimme zurück.
- say von Agent B läuft in B's Stimme, say von A weiter in der Stimme des Calls.
- Datenkanal: send_data von A erreicht B's next auch im Solo-Raum.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agent import bridge, datachannel, solo, worker
from agent import lang as call_lang
from agent import server as srv
from agent.server import app
from agent.tests.test_bridge import (  # noqa: F401
    ROOM,
    FakePacket,
    FakePart,
    FakeRoom,
    _call,
    _env,
    _h,
    _join,
    client,
)
from agent.tests.test_multi_operator import _build, _finish_all, _pkt
from agent.tests.test_one_voice_per_call import DELTA, _spoken, _voices


@pytest.fixture(autouse=True)
def _eigene_stimmen_je_agent(monkeypatch):
    """Diese Tests prüfen den bewussten Weg "eigene Stimme je Agent" (seit 28.10. nur per Schalter)."""
    monkeypatch.setenv("VOICEHOOK_OPERATOR_OWN_VOICES", "1")

A = "claude-bridge-1a2b"
B = "opencode-bridge-3c4d"
WORKER = FakePart("voice-ai-1", kind=4, attributes={"vh.role": "agent"})
HUMAN = FakePart("host-user", kind=0)


@pytest.fixture(autouse=True)
def _solo_on(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "1")
    srv._ROOM_SOLO.pop(ROOM, None)


@pytest.fixture
def lk_lists_sessions(monkeypatch):
    """LiveKit-Liste: voice-ai, der Mensch und jede verbundene Bridge-Session als Agent."""
    def parts(room):
        return ([{"identity": "voice-ai-1", "kind": 4, "attributes": {}},
                 {"identity": "host-user", "kind": 0, "attributes": {}}]
                + [{"identity": s.identity, "kind": 0, "attributes": {"vh.role": "agent"}}
                   for s in bridge.REGISTRY.active() if s.room_name == room])
    monkeypatch.setattr(srv, "_lk_participants", parts)


# ----- Join -----------------------------------------------------------------------------

def test_second_agent_joins_solo_call_ok(client, lk_lists_sessions):
    assert srv._room_is_solo(ROOM) is True
    a = _join(client, label="Claude Code", model="opus-5.5")
    b = _join(client, label="OpenCode", model="deepseek-v3")          # vorher 409 SOLO_TAKEN
    assert b["solo"] is True
    labels = sorted(s.label for s in bridge.REGISTRY.active() if s.room_name == ROOM)
    assert labels == ["Claude Code", "OpenCode"]
    for j in (a, b):                                                   # beide bleiben aktiv
        r = client.post("/api/bridge/say", headers=_h(j["session"]), json={"text": "x"})
        assert r.status_code == 200, r.text


def test_third_agent_also_joins_solo_call(client, lk_lists_sessions):
    for label in ("Claude Code", "OpenCode", "Codex"):
        _join(client, label=label)
    assert len([s for s in bridge.REGISTRY.active() if s.room_name == ROOM]) == 3


def test_cli_token_second_agent_in_solo_room_not_refused(monkeypatch):
    """GET /api/token?invite=1 (voicehook-agent CLI): ein anderer Agent sitzt schon im
    Solo-Raum -> trotzdem Token (kein 409)."""
    for fn in ("_operator_invite_gate", "_require_active_room", "_require_human_for_operator",
               "_ensure_room"):
        monkeypatch.setattr(srv, fn, lambda *a, **k: None)
    monkeypatch.setattr(srv, "_room_has_payer", lambda room: False)
    monkeypatch.setattr(srv, "_room_is_solo", lambda room: True)
    monkeypatch.setattr(srv, "_lk_participants", lambda room: [
        {"identity": "claude-bridge-9f9f", "kind": 0, "attributes": {"vh.role": "agent"}}])
    with TestClient(app) as c:
        r = c.get(f"/api/token?room={ROOM}&identity=opencode-cli-1&invite=1&name=OpenCode")
    assert r.status_code == 200, r.text


# ----- Stimmen --------------------------------------------------------------------------

def test_two_agents_in_solo_get_different_voices():
    solo.set_current(True)
    voices, _tts = _voices()
    voices.sync({A: None})
    voices.sync({A: None, B: None})
    va, vb = voices.voice_for(A), voices.voice_for(B)
    assert va == DELTA                       # Lead: Deltas eigene (kein Wechsel beim Beitritt)
    assert vb and vb != va and vb != DELTA   # zweiter Agent: eigene Stimme
    assert voices.lead == A


def test_solo_second_agent_wish_used_unless_taken():
    solo.set_current(True)
    voices, _tts = _voices()
    voices.sync({A: "Puck", B: "Puck"})
    assert voices.voice_for(A) == "de-DE-Chirp3-HD-Puck"
    assert voices.voice_for(B) not in (None, "de-DE-Chirp3-HD-Puck", DELTA)
    voices.sync({A: "Puck", B: "Puck", "codex-bridge-5e6f": "Kore"})
    assert voices.voice_for("codex-bridge-5e6f") == "de-DE-Chirp3-HD-Kore"


def test_solo_voice_stable_per_agent_across_rejoin():
    """Rejoin mit neuer Bridge-Identität (Zufallssuffix je Beitritt): dieselbe Stimme."""
    solo.set_current(True)
    voices, _tts = _voices()
    voices.sync({A: None, B: None})
    vb = voices.voice_for(B)
    assert vb != DELTA
    voices.sync({A: None})                                   # B geht
    voices.sync({A: None, "opencode-bridge-7a7a": None})     # B kommt mit neuer Identität
    assert voices.voice_for("opencode-bridge-7a7a") == vb


def test_solo_lead_leaves_next_agent_leads_with_own_voice():
    solo.set_current(True)
    voices, _tts = _voices()
    voices.sync({A: None, B: None})
    vb = voices.voice_for(B)
    voices.sync({B: None})                                   # Lead geht
    assert voices.lead == B and voices.voice_for(B) == vb    # B behält seine Stimme


async def test_say_from_agent_b_uses_b_voice_a_keeps_call_voice():
    solo.set_current(True)
    voices, session_tts = _voices()
    voices.sync({A: None, B: None})
    vb = voices.voice_for(B)
    assert vb != DELTA
    session, _a, _r, h = _build(voices=voices)
    await h.on_say(_pkt(A, {"text": "Ich bin Claude.", "seq": 1}))
    await _finish_all(session)
    await h.on_say(_pkt(B, {"text": "Ich bin OpenCode.", "seq": 1}))
    await _finish_all(session)
    await h.on_say(_pkt(A, {"text": "Weiter mit mir.", "seq": 2}))
    await _finish_all(session)
    assert await _spoken(session, session_tts) == [DELTA, vb, DELTA]
    assert session_tts.voice == DELTA                        # Deltas Session-TTS unverändert


async def test_say_from_b_before_assignment_still_b_voice():
    """B's Gruß kommt vor sync (Attribute später): schon B's eigene Stimme, nicht die des Leads."""
    solo.set_current(True)
    voices, session_tts = _voices()
    voices.sync({A: None})
    session, _a, _r, h = _build(voices=voices)
    await h.on_say(_pkt(B, {"text": "Hallo, hier ist OpenCode.", "seq": 1}))
    await _finish_all(session)
    voices.sync({A: None, B: None})
    await h.on_say(_pkt(B, {"text": "Ich schau mir das an.", "seq": 2}))
    await _finish_all(session)
    spoken = await _spoken(session, session_tts)
    assert len(set(spoken)) == 1 and spoken[0] not in (DELTA,)


async def test_join_announce_solo_second_agent_in_own_voice(monkeypatch):
    """Solo: "Ich bin jetzt im Call" des zweiten Agenten kommt in SEINER Stimme, nicht in der
    des ersten (sonst klingt es, als wäre A neu beigetreten)."""
    solo.set_current(True)
    monkeypatch.setattr(worker, "JOIN_ANNOUNCE_S", 0.05)
    monkeypatch.setattr(call_lang, "is_en", lambda: False)
    notices: list[str] = []
    monkeypatch.setattr(worker, "speak_notice", lambda s, text, live=False: notices.append(text))
    voices, session_tts = _voices()

    class Room:
        def __init__(self):
            import datetime as dt
            self.remote_participants = {"gast-1": SimpleNamespace(identity="gast-1", attributes={}, kind=0, name="g")}
            self.handlers: dict = {}
            self.creation_time = dt.datetime.now(dt.UTC)

        def on(self, ev, cb):
            self.handlers.setdefault(ev, []).append(cb)

        def join(self, p):
            self.remote_participants[p.identity] = p
            for cb in self.handlers.get("participant_connected", []):
                cb(p)

    def ag(i, label):
        return SimpleNamespace(identity=i, attributes={"vh.role": "agent", "vh.name": label}, kind=0, name=label)

    said: list = []
    session = SimpleNamespace(user_state="listening", agent_state="listening",
                              say=lambda text, audio=None, allow_interruptions=True: said.append((text, audio)))
    room = Room()
    worker.wire_join_announce(session, room, live=False, voices=voices)
    room.join(ag(A, "Claude Code"))
    voices.sync({A: None})
    await asyncio.sleep(0.2)
    assert notices == ["Ich bin jetzt im Call und höre zu."] and said == []   # Lead: wie bisher
    room.join(ag(B, "OpenCode"))
    voices.sync({A: None, B: None})
    await asyncio.sleep(0.2)
    assert len(notices) == 1 and len(said) == 1
    text, audio = said[0]
    assert text == "Ich bin jetzt im Call und höre zu."
    assert [f[0] async for f in audio] == [voices.voice_for(B)]


# ----- Datenkanal Agent -> Agent im Solo-Raum -------------------------------------------

def test_agent_to_agent_data_reaches_other_next_in_solo(client, monkeypatch):
    FakeRoom.peers = [WORKER, HUMAN]
    monkeypatch.setattr(datachannel, "FILES", datachannel.FileStore())
    a = _join(client, name="Claude Code", model="opus-5.5")
    b = _join(client, name="OpenCode", model="deepseek-v3")               # Solo: jetzt erlaubt
    _, b_attrs = srv.operator_attrs(name="OpenCode", model="deepseek-v3")
    _, a_attrs = srv.operator_attrs(name="Claude Code", model="opus-5.5")
    ra, rb = FakeRoom.instances[-2], FakeRoom.instances[-1]
    ra.remote_participants[b["identity"]] = FakePart(b["identity"], attributes=b_attrs)
    rb.remote_participants[a["identity"]] = FakePart(a["identity"], attributes=a_attrs)
    r = client.post("/api/bridge/data", headers=_h(a["session"]),
                    json={"to": datachannel.op_label(ra.remote_participants[b["identity"]]),
                          "kind": "json", "payload": {"task": "review PR"}})
    assert r.status_code == 200, r.text
    lp = ra.local_participant
    [(pkt, dest)] = [(p, d) for (t, p), d in zip(lp.published, lp.dest, strict=True) if t == datachannel.TOPIC]
    assert dest == [b["identity"]]                                       # nie an Delta/Menschen
    _call(client, rb.emit, "data_received", FakePacket(datachannel.TOPIC, pkt, a["identity"]))
    out = client.get("/api/bridge/next", headers=_h(b["session"]), params={"timeout": 1}).json()
    assert out["type"] == "data" and out["payload"] == {"task": "review PR"}
    assert out["from_identity"] == a["identity"]
