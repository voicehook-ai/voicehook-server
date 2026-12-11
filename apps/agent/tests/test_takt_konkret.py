"""Takt konkret statt Floskel (Produktentscheidung 10.10.2026, Raum 89WL: "Promo-Agent macht Fixes").

Befund (Worker-Log 89WL, nur Metadaten): Stufe Laufend; 9 Aktivitäts-Updates (1 -> 10 Zeilen),
aber nur 2 Board-Wechsel, und Laufend reagierte nur auf Board-Wechsel: 2 Ansagen, beide aus
`doing`, danach 5 min Stille trotz 7 neuer Zeilen. Die Instruktion verlangte "fasse sinngemäß
und bündig zusammen" -> Floskel. Jetzt: neueste, noch nicht gesprochene Zeile je Agent,
konkret mit Inhalt; ohne Neues keine Ansage; mehrere Agenten: jeder ungesagte Punkt mit Label.
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent import lang as call_lang
from agent.relay import RelayAgent, _OneSentence, build_relay_handlers
from agent.statustakt import (
    TAKT_MARK2,
    multi_instruction,
    say_instruction,
    takt_sentences,
)
from agent.tests.test_status_takt import Clock, TaktSession, _takt

A, B, C = "promo-cli-1", "dev2-bridge-2", "oc-3"


def _upd(t, name: str = "x"):  # noqa: ANN001, ANN202
    a = t.poll(pause=True, name=name)
    return a.text if a is not None and a.kind == "update" else None


def test_instruction_asks_for_content_not_filler(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")
    t = say_instruction("activity", "Ursache fürs Schweigen gefunden: Begrüßung flog am 8.10. raus", "Promo-Agent")
    assert "Ursache fürs Schweigen gefunden" in t and "Nenne konkret den Inhalt" in t
    assert "arbeitet an Fixes" in t and "Nicht verallgemeinern" in t and "Fasse es sinngemäß" not in t
    monkeypatch.setattr(call_lang, "_current", "en")
    t = say_instruction("activity", "Found the cause", "Promo-Agent")
    assert "Say the actual content" in t and "Do not generalize" in t


def test_activity_sequence_newest_once_then_silence() -> None:
    t, c = _takt("minute")
    c.t += 5
    t.on_activity(["12:00:01 Bash: Ursache gefunden, Begrüßung flog raus"], op=A, who="Promo-Agent")
    c.t += 55
    s1 = _upd(t)
    assert s1 and "Ursache gefunden, Begrüßung flog raus" in s1 and "Promo-Agent" in s1
    c.t += 60
    assert _upd(t) is None                       # nichts Neues: schweigen
    c.t += 5
    t.on_activity(["12:00:01 Bash: Ursache gefunden, Begrüßung flog raus", "12:01:30 Edit: Begrüßung wieder drin"],
                  op=A, who="Promo-Agent")
    c.t += 55
    s2 = _upd(t)
    assert s2 and "Begrüßung wieder drin" in s2 and "Ursache gefunden" not in s2


def test_per_agent_memory_no_repeat() -> None:
    t, c = _takt("minute")
    c.t += 5
    t.on_activity(["a1 erledigt"], op=A, who="Promo-Agent")
    c.t += 55
    assert "a1 erledigt" in _upd(t)
    c.t += 5
    t.on_activity(["b1 gebaut"], op=B, who="dev2")
    c.t += 55
    s = _upd(t)
    assert "b1 gebaut" in s and "a1 erledigt" not in s and "Promo-Agent" not in s


def test_agents_all_unsaid_points_with_labels() -> None:
    # seit 23.10. kein Frische-Fenster: auch die 60 s alte Zeile ist noch ungesagt und kommt mit
    t, c = _takt("minute")
    t.on_activity(["c1 alt"], op=C, who="opencode")
    c.t += 10
    t.on_activity(["b1 gebaut"], op=B, who="dev2")
    c.t += 10
    t.on_activity(["a1 Ursache gefunden"], op=A, who="Promo-Agent")
    c.t += 40
    s = _upd(t)
    assert s.startswith(TAKT_MARK2)
    assert "Promo-Agent" in s and "a1 Ursache gefunden" in s and "dev2" in s and "b1 gebaut" in s
    assert "opencode" in s and "c1 alt" in s
    assert s.index("opencode") < s.index("dev2") < s.index("Promo-Agent")   # in Eingangsfolge
    c.t += 60
    assert _upd(t) is None    # alles gesagt: nichts wiederholt


def test_fresh_update_for_fallback() -> None:
    t, c = _takt("ereignis")
    assert t.fresh_update(A) is None                      # nichts da: keine Floskel
    t.on_activity(["12:00:01 Bash: Login-Fix deployed"], op=A, who="Promo-Agent")
    t.on_activity(["12:00:02 Bash: Tests grün"], op=B, who="dev2")
    s = t.fresh_update(A, name="Promo-Agent")
    assert s and "Login-Fix deployed" in s and "Promo-Agent" in s and "Tests grün" not in s
    assert t.fresh_update(A) is None                      # gesprochen: nicht wiederholen
    c.t += 61
    nxt = _upd(t)
    assert nxt is None or "Login-Fix deployed" not in nxt  # auch der Takt wiederholt es nicht
    t2, _c2 = _takt("aus")
    t2.on_activity(["x fertig"], op=A, who="P")
    assert t2.fresh_update(A, consume=False) and t2.fresh_update(A, consume=False)


def test_two_sentence_cap() -> None:
    s = _OneSentence(2)
    assert s.feed("dev2 hat den Login gebaut. Promo-Agent fand die Ursache. Mehr.") == \
        "dev2 hat den Login gebaut. Promo-Agent fand die Ursache."
    assert takt_sentences(multi_instruction([("doing", "a", "x"), ("doing", "b", "y")])) == 2
    assert takt_sentences(say_instruction("doing", "a", "x")) == 1


def test_no_content_in_logs(caplog) -> None:  # noqa: ANN001
    caplog.set_level(logging.INFO)
    t, c = _takt("ereignis")
    t.on_activity(["GEHEIMER-INHALT-123"], op=A, who="Promo-Agent")
    c.t += 5
    _upd(t)
    t.fresh_update(A)
    assert "GEHEIMER-INHALT-123" not in caplog.text


@pytest.mark.asyncio
async def test_relay_fresh_update_and_activity_event() -> None:
    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {
        A: SimpleNamespace(identity=A, name="", attributes={"vh.role": "agent", "vh.name": "Promo-Agent"}),
        "user-x": SimpleNamespace(identity="user-x", name="Inhaber", attributes={}),
    }
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    clock = Clock()
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30, clock=clock,
                             activity_interval=0.0)
    await h.on_agent_presence(True, "Promo-Agent", operators=[A])
    h.status_takt_tick()
    pkt = SimpleNamespace(data=json.dumps({"lines": ["12:00:01 Bash: Ursache gefunden"]}).encode(),
                          participant=SimpleNamespace(identity=A))
    await h.on_activity(pkt)
    s = h.fresh_update(A)
    assert s and "Ursache gefunden" in s and "Promo-Agent" in s
    assert agent.delta_fresh_update(A) is None             # schon gesprochen
    await h.on_takt(SimpleNamespace(data=b'{"stage": "live"}', participant=SimpleNamespace(identity="user-x")))
    pkt2 = SimpleNamespace(data=json.dumps({"lines": ["12:00:01 Bash: Ursache gefunden", "12:01:00 Edit: Fix drin"]}).encode(),
                           participant=SimpleNamespace(identity=A))
    clock.t += 1
    await h.on_activity(pkt2)
    clock.t += 3
    h.status_takt_tick()
    upd = [r.instructions for r in session.replies if (r.instructions or "").startswith("[Status-Takt")]
    assert upd and "Fix drin" in upd[-1] and "Ursache gefunden" not in upd[-1]
