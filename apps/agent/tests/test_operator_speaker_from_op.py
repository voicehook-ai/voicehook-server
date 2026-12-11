"""speaker einer Operator-Zeile kommt allein aus `op` (Raum FHQL, 10.10.2026).

Live: operators_said hatte op=opencode-bridge-2fc2 mit speaker="Promo Agent", die
Verabschiedung von opencode stand im Transkript als Promo. Ursache: worker.py _on_item fiel
auf operator_agent_name() ("zuletzt beigetretener Agent") zurück, sobald der Operator `op`
nicht mehr im Raum war (Abschied vor der Transkriptzeile, Rejoin mit neuer Identität).

Szenario: drei Operatoren, lange Sätze, die den Namen eines anderen enthalten, abwechselnd
und überlappend in der Queue, Zeilen als Segmente (Präfixe ohne Handle, voller Text mit
Handle), Rejoin von opencode (e0a8 -> 2fc2) mit Label-Änderung, Leave vor der Zeile.
Assertion: in jeder transcript-Zeile und jedem operators_said-Eintrag passt speaker zu op.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from agent import bridge
from agent.relay import RelayAgent, build_relay_handlers
from agent.tests.test_multi_operator import QUIET, Session, _finish_all, _pkt
from agent.worker import is_operator_agent, operator_line_speaker, operator_speaker

CL, PR = "claude-x", "mcp-promo-1"
OC1, OC2 = "opencode-bridge-e0a8", "opencode-bridge-2fc2"
OBSERVER = "bridge-observer"


def _p(ident: str, name: str) -> SimpleNamespace:
    return SimpleNamespace(identity=ident, name=None, kind=None,
                           attributes={"vh.role": "agent", "vh.name": name})


class _Room:
    """Teilnehmer wie LiveKit (Join-Reihenfolge), plus Ereignis-Haken für die Bridge."""

    def __init__(self) -> None:
        self.remote_participants: dict = {"user-abc": SimpleNamespace(identity="user-abc", name="Inhaber",
                                                                      kind=None, attributes={})}
        self.handlers: dict = {}
        self.local_participant = MagicMock()
        self.local_participant.publish_data = AsyncMock()

    def on(self, ev: str, cb=None):  # noqa: ANN001, ANN201
        if cb is None:
            return lambda f: self.handlers.setdefault(ev, []).append(f) or f
        self.handlers.setdefault(ev, []).append(cb)
        return cb


class _World:
    def __init__(self) -> None:
        self.room = _Room()
        self.known: dict[str, str] = {}   # worker.py op_names
        self.truth: dict[str, str] = {}   # erwarteter Name je Identität (zuletzt gesetzt)
        self.lines: list[dict] = []
        self.expect: dict[tuple[str, str], str] = {}  # (op, text) -> Name zur Sprechzeit

    def sync(self) -> None:
        """worker.py _sync_role (participant_connected/attributes_changed)."""
        for p in self.room.remote_participants.values():
            if is_operator_agent(p):
                operator_speaker(self.room, p.identity, self.known)

    def join(self, ident: str, name: str) -> None:
        self.room.remote_participants[ident] = _p(ident, name)
        self.truth[ident] = name
        self.sync()

    def rename(self, ident: str, name: str) -> None:
        self.room.remote_participants[ident].attributes["vh.name"] = name
        self.truth[ident] = name
        self.sync()

    def leave(self, ident: str) -> None:
        self.room.remote_participants.pop(ident)
        self.sync()

    def line(self, h, handle, text: str) -> dict:  # noqa: ANN001
        """worker.py _on_item für eine gesprochene Operator-Zeile."""
        assert h.is_operator_speech(handle, text)
        op = h.operator_owner_for(handle, text)
        msg = {"role": "operator", "text": text, "op": op,
               "speaker": operator_line_speaker(self.room, op, self.known)}
        self.lines.append(msg)
        self.expect[(op, text)] = self.truth[op]
        return msg


def _segments(text: str) -> list[str]:
    """Wachsende Satz-Präfixe (Segment-Splitting der Transkriptzeile)."""
    parts = [s.strip() + "." for s in text.split(".") if s.strip()]
    return [" ".join(parts[: i + 1]) for i in range(len(parts))]


SAYS = {
    OC1: ["Ich habe den Stand mit dem Promo Agent abgeglichen. Claude bekommt gleich die Liste. "
          "Danach schaut sich der Promo Agent die Texte an.",
          "Kurz noch: der Promo Agent und Claude sind beide im Call. Ich bleibe dran."],
    CL: ["Danke opencode. Der Promo Agent soll bitte die Kampagne pausieren. "
         "Ich fasse danach für den Inhaber zusammen.",
         "Opencode, deine Liste ist da. Der Promo Agent hat noch eine Frage."],
    PR: ["Claude, die Kampagne ist pausiert. Opencode kann jetzt die Texte schicken. "
         "Ich warte auf das Signal von Claude."],
}


async def test_speaker_always_from_op_across_rejoin_and_rename():
    w = _World()
    w.join(CL, "Claude")
    w.join(OC1, "opencode")
    w.join(PR, "Promo Agent")   # zuletzt beigetreten: das falsche Label auf main

    session, agent = Session(), RelayAgent(instructions="x")
    h = build_relay_handlers(session, agent, room=w.room, live=False, say_quiet=QUIET, hold_s=30)

    # Bridge-Beobachter (vierter Operator) sammelt operators_said aus denselben Zeilen
    bs = bridge.Session(token_hash="t", room_name="FHQL", identity=OBSERVER, ip="127.0.0.1",
                        room=w.room, idle_timeout_s=60, max_s=None)
    bridge.wire(bs)
    said: list[dict] = []

    def emit(msg: dict) -> None:
        pkt = SimpleNamespace(topic="transcript", data=json.dumps(msg).encode(),
                              participant=SimpleNamespace(identity="delta-worker"))
        for cb in w.room.handlers.get("data_received", []):
            cb(pkt)
        said.extend(bs.operators_said.take().get("operators_said", []))

    def speak_all(leave_before_line: str | None = None) -> None:
        for handle in list(session.handles):
            if getattr(handle, "_seen", False):
                continue
            handle._seen = True
            owner = h.operator_owner_for(handle, handle.text)
            if leave_before_line and owner == leave_before_line:
                w.leave(owner)   # Abschied: Operator ist weg, bevor die Zeile kommt
                leave_before_line = None
            for seg in _segments(handle.text)[:-1]:
                emit(w.line(h, None, seg))          # Segment ohne Handle: Textabgleich
            emit(w.line(h, handle, handle.text))    # Zeile mit Handle

    # abwechselnd und überlappend eingereiht
    await h.on_say(_pkt(OC1, {"text": SAYS[OC1][0], "seq": 1}))
    await h.on_say(_pkt(CL, {"text": SAYS[CL][0], "seq": 1}))
    await h.on_say(_pkt(PR, {"text": SAYS[PR][0], "seq": 1}))
    await h.on_say(_pkt(OC1, {"text": SAYS[OC1][1], "seq": 2}))
    await _finish_all(session)
    speak_all(leave_before_line=OC1)   # opencode e0a8 geht vor seiner letzten Zeile

    # Rejoin mit neuer Identität und neuem Label (#249 Emoji-Chip), Claude benennt sich um
    w.join(OC2, "opencode")
    w.rename(OC2, "opencode Fuchs")
    w.rename(CL, "Claude Code")
    farewell = "Tschüss zusammen, der Promo Agent übernimmt ab hier. Claude hat die Liste."
    await h.on_say(_pkt(OC2, {"text": farewell, "seq": 1}))
    await h.on_say(_pkt(CL, {"text": SAYS[CL][1], "seq": 2}))
    await _finish_all(session)
    speak_all(leave_before_line=OC2)   # Verabschiedung: 2fc2 ist weg, bevor die Zeile kommt

    assert {m["op"] for m in w.lines} == {CL, PR, OC1, OC2}
    assert {w.expect[(m["op"], m["text"])] for m in w.lines if m["op"] == CL} == {"Claude", "Claude Code"}
    for m in w.lines:
        assert m["speaker"] == w.expect[(m["op"], m["text"])], (m["op"], m["speaker"])
    assert said, "operators_said leer"
    assert {e["op"] for e in said} == {CL, PR, OC1, OC2}
    for e in said:
        assert e["speaker"] == w.expect[(e["op"], e["text"])], (e["op"], e["speaker"])


def test_line_speaker_never_borrows_other_operator():
    room = SimpleNamespace(remote_participants={PR: _p(PR, "Promo Agent")})
    # unbekannte, schon gegangene Identität: neutral, nie "Promo Agent"
    assert operator_line_speaker(room, OC2) == "Agent"
    assert operator_line_speaker(room, OC2, {OC2: "opencode"}) == "opencode"
    assert operator_line_speaker(room, PR) == "Promo Agent"
    assert operator_line_speaker(room, None) == "Agent"
