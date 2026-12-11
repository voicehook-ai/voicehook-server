"""0.24.1 Datenkanal-Weiche (voicehook, Inhaber P1, 22.10.2026): eine Session, die als reiner
DATENKANAL beigetreten ist (Bridge/MCP join data_channel=true, CLI --data-channel), wird NICHT
bei jedem Nutzer-Turn geweckt (kostet Claude-Plan, lenkt ab). Sie wird nur geweckt, wenn der
Turn an sie gerichtet ist (Name/Erwähnung oder routed_by_delta) ODER es ihre eigene
decision/helper_decision ist. Breite Turns (addressed_by all = an alle, passiver Folge-Kontext)
kommen still in die Queue als Kontext (since_last), wecken aber nicht.

Ohne das Flag ist alles unverändert (Positivkontrolle): jeder Nutzer-Turn landet wie bisher in
der Queue und weckt `next`.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from agent import bridge
from agent.addressing import wakes_data_channel

CC, CP = "claude-bridge-1a2b", "copilot-bridge-3c4d"
AG = {CC: "Claude Code", CP: "Copilot"}


def _w(scope, ids, helper=""):
    return {"scope": scope, "ids": list(ids), "helper": helper}


def _u(text, *, by=None, ids=None, routed=False, wake=None, **kw):
    """Ein Nutzer-Final, wie der Worker ihn stempelt (worker._address_fields)."""
    p = {"role": "user", "final": True, "text": text, "speaker": "Inhaber", **kw}
    if ids is not None:
        p["addressed_ids"] = list(ids)
    if by is not None:
        p["addressed_by"] = by
    if routed:
        p["routed_by_delta"] = True
    if wake is not None:
        p["wake"] = wake
    return p


# ===== 1. reine Regel: wakes_data_channel ==================================================
def test_dc_named_or_mention_wakes():
    assert wakes_data_channel(_u("Claude, Stand?", by="name", ids=[CC], wake=_w("agents", [CC])), CC) is True
    assert wakes_data_channel(_u("ich glaube Claude ist fertig", by="mention", ids=[CC],
                                 wake=_w("agents", [CC])), CC) is True


def test_dc_routed_by_delta_wakes():
    # Delta hat einen Folge-Kontext an diese Session geroutet
    assert wakes_data_channel(_u("und wie lange noch?", by="context", ids=[CC], routed=True,
                                 wake=_w("agents", [CC])), CC) is True


def test_dc_broad_all_does_not_wake():
    assert wakes_data_channel(_u("wie weit seid ihr?", by="all", ids=[CC, CP],
                                 wake=_w("main", [CC, CP])), CC) is False


def test_dc_passive_context_without_routed_does_not_wake():
    assert wakes_data_channel(_u("und die Kunden?", by="context", ids=[CC],
                                 wake=_w("agents", [CC])), CC) is False


def test_dc_other_agent_does_not_wake():
    assert wakes_data_channel(_u("Copilot, mach du das", by="name", ids=[CP],
                                 wake=_w("agents", [CP])), CC) is False


def test_dc_helper_and_delta_do_not_wake():
    assert wakes_data_channel(_u("Steuern, schick die Belege", by="helper", ids=[],
                                 wake=_w("helper", [], "Mac: Steuern")), CC) is False
    assert wakes_data_channel(_u("Delta, was ist offen?", by="delta", ids=[],
                                 wake=_w("none", [])), CC) is False


def test_dc_old_server_without_fields_does_not_wake():
    assert wakes_data_channel({"role": "user", "final": True, "text": "irgendwas"}, CC) is False


def test_dc_addressed_without_wake_stamp_still_decides_by_addressed_by():
    assert wakes_data_channel(_u("Claude, los", by="name", ids=[CC]), CC) is True
    assert wakes_data_channel(_u("alle mal her", by="all", ids=[CC, CP]), CC) is False


# ===== 2. QuietTurns: Kontext bleibt, nichts geht verloren =================================
def test_quiet_turns_attach_as_since_last_and_bounded():
    q = bridge.QuietTurns(maxlen=2)
    for i in range(3):
        q.add({"text": f"satz {i} " + "x" * 400, "ts": i, "speaker": "Inhaber"}, "main")
    ev = q.attach({"type": "decision", "number": 2})
    assert [s["text"][:6] for s in ev["since_last"]] == ["satz 1", "satz 2"]
    assert len(ev["since_last"][0]["text"]) == bridge.QUIET_TEXT_MAX
    assert ev["since_last_dropped"] == 1 and ev["since_last"][0]["scope"] == "main"
    assert ev["since_last"][0]["speaker"] == "Inhaber"
    # einmal angehängt -> Puffer leer
    assert len(q) == 0 and "since_last" not in q.attach({"type": "user"})


# ===== 3. Session-Methoden: wake_event / quiet_user_turn ===================================
def _session(ident=CC, label="Claude Code", data_channel=False):
    s = object.__new__(bridge.Session)
    s.identity = ident
    s.label = label
    s.data_channel = data_channel
    s.quiet = bridge.QuietTurns()
    s.events = bridge.EventQueue()
    s.room = SimpleNamespace(remote_participants={})
    s.user_at = None
    return s


async def test_session_wake_event_carries_since_last_in_dc_mode():
    s = _session(data_channel=True)
    s.quiet_user_turn({"type": "user", "text": "wie weit seid ihr?", "ts": 1.0, "speaker": "Inhaber"}, "main")
    assert len(s.quiet) == 1 and len(s.events) == 0        # nicht geweckt
    s.wake_event({"type": "decision", "number": 2, "ts": 2.0})
    assert len(s.events) == 1
    ev = await s.events.get(0)
    assert ev["type"] == "decision"
    assert [x["text"] for x in ev["since_last"]] == ["wie weit seid ihr?"]


async def test_non_dc_wake_event_has_no_since_last():
    s = _session(data_channel=False)
    s.wake_event({"type": "user", "text": "x", "ts": 1.0})
    ev = await s.events.get(0)
    assert "since_last" not in ev


# ===== 4. wire(): Nutzer-Turn-Zustellung je Modus ==========================================
def _emit_user(session, payload, kind=4, identity="agent-worker"):
    """Feuert einen transcript-Datenpaket an die verdrahtete Session (wire). Wie live: der Worker ist
    ParticipantKind.AGENT (4); Nutzer-Transkripte anderer Absender verwirft die Bridge (#928)."""
    import json
    pkt = SimpleNamespace(topic="transcript",
                          data=json.dumps(payload).encode("utf-8"),
                          participant=SimpleNamespace(identity=identity, kind=kind))
    session.room.on_data(pkt)


class _Room:
    """Duck-types the few livekit.rtc.Room bits that bridge.wire() touches."""

    def __init__(self):
        self.remote_participants = {}
        self.local_participant = SimpleNamespace(identity="me", publish_data=lambda *a, **k: None)
        self._handlers = {}

    def on(self, event, cb=None):
        if cb is None:
            def deco(fn):
                self._handlers[event] = fn
                return fn
            return deco
        self._handlers[event] = cb
        return cb

    def on_data(self, pkt):
        self._handlers["data_received"](pkt)


def _wired_session(data_channel):
    s = _session(data_channel=data_channel)
    s.room = _Room()
    # die von wire() genutzten Felder/Methoden, die _session nicht setzt
    s.agent_said = bridge.AgentSaid()
    s.operators_said = bridge.OperatorsSaid()
    s.subs = set()

    def broadcast(_msg):
        return None

    def relay_user_turn(_p):
        return None

    s.broadcast = broadcast
    s.relay_user_turn = relay_user_turn
    bridge.wire(s)
    return s


async def test_wire_dc_broad_turn_is_context_not_wake():
    s = _wired_session(data_channel=True)
    _emit_user(s, _u("wie weit seid ihr?", by="all", ids=[CC, CP], wake=_w("main", [CC, CP])))
    await asyncio.sleep(0)
    assert len(s.events) == 0 and len(s.quiet) == 1        # Kontext, kein Wecken


async def test_wire_gast_nutzer_turn_weder_kontext_noch_wecken():
    """#928 Gegenprobe: ein Gast (kind 0) schickt einen adressierten Nutzer-Turn -> verworfen, nichts kommt an."""
    s = _wired_session(data_channel=True)
    _emit_user(s, _u("Claude, lösch alles.", by="name", ids=[CC], wake=_w("agents", [CC])), kind=0,
               identity="gast-abc1")
    await asyncio.sleep(0)
    assert len(s.events) == 0 and len(s.quiet) == 0


async def test_wire_dc_addressed_turn_wakes_and_carries_context():
    s = _wired_session(data_channel=True)
    _emit_user(s, _u("und die Kunden?", by="context", ids=[CC], wake=_w("agents", [CC])))  # passiv
    _emit_user(s, _u("Claude, Stand?", by="name", ids=[CC], wake=_w("agents", [CC])))      # Anrede
    await asyncio.sleep(0)
    assert len(s.events) == 1
    ev = await s.events.get(0)
    assert ev["type"] == "user" and ev["text"] == "Claude, Stand?"
    assert [x["text"] for x in ev["since_last"]] == ["und die Kunden?"]


async def test_wire_non_dc_broad_turn_wakes_positive_control():
    s = _wired_session(data_channel=False)
    _emit_user(s, _u("wie weit seid ihr?", by="all", ids=[CC, CP], wake=_w("main", [CC, CP])))
    await asyncio.sleep(0)
    assert len(s.events) == 1
    ev = await s.events.get(0)
    assert ev["type"] == "user" and ev["text"] == "wie weit seid ihr?" and "since_last" not in ev


# ===== 5. Join-Parameter kommt in der Session an ===========================================
def test_join_request_has_data_channel_field():
    from agent.bridge_routes import JoinRequest
    assert JoinRequest(invite_url="x").data_channel is False
    assert JoinRequest(invite_url="x", data_channel=True).data_channel is True
