"""Verlauf des Calls für eigene Agenten (calltranscript.py, Produktentscheidung 06.11.2026: "Wieso kann Timo nicht
den ganzen Call lesen?", "Delta kann auf Bitte den Verlauf an einen Agenten per Datenkanal schicken").

Geprüft: Puffer nur mit Finals (gehaltene Zeile am Platz), Deckel, Abruf nur für eigene Agenten und
nur an den Absender, Zeilen vor dem Beitritt, Teilung großer Antworten, Delta-Werkzeug an den
richtigen Agenten, nichts auf Platte, Log ohne Text. Jeweils mit Positivkontrolle."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent import calltranscript as ct
from agent import kanban_delta
from agent import lang as call_lang
from agent.delta_tools import make_tools

SECRET = "Kundennummer 4711 Geheimprojekt Zebra"


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")


class Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _agent(ident: str, owner: bool) -> SimpleNamespace:
    attrs = {"vh.role": "agent", **({"vh.owner_agent": "1"} if owner else {})}
    return SimpleNamespace(identity=ident, attributes=attrs)


def _is_owner(p) -> bool:  # noqa: ANN001  wie worker._on_data
    return (getattr(p, "attributes", None) or {}).get("vh.role") == "agent" and kanban_delta.is_owner_agent(p)


def _sent(pub: AsyncMock) -> list[tuple[dict, dict]]:
    return [(json.loads(c.kwargs["payload"].decode()), c.kwargs) for c in pub.await_args_list]


# ----- Puffer -----------------------------------------------------------------------------------
def test_buffer_only_finals_and_held_line_in_place():
    clk = Clock()
    b = ct.CallTranscript(clock=clk)
    b.note({"role": "user", "id": "u1", "t": 1.0, "final": False, "text": "Hallo De"})   # Zwischenfassung
    assert len(b) == 0
    b.note({"role": "user", "id": "u1", "t": 1.0, "final": True, "text": "Hallo Delta,", "speaker": "Inhaber"})
    b.note({"role": "user", "id": "u1", "t": 1.5, "final": True, "text": "Hallo Delta, wie geht's?",
            "speaker": "Inhaber"})                                                      # hold_turn: ganze Fassung
    b.note({"role": "agent", "id": "a1", "t": 2.0, "final": True, "text": "Gut.", "speaker": "Delta"})
    b.note({"role": "operator", "id": "a2", "t": 3.0, "final": True, "text": "Build grün.", "speaker": "Timo"})
    b.note({"phase": "start", "role": "operator", "id": "x", "text": "live"})          # transcript.live: nie
    b.note({"role": "user", "id": "u2", "final": True, "text": "   "})                   # leer: nie
    lines, trunc = b.lines()
    assert [(x["speaker"], x["text"]) for x in lines] == [
        ("Inhaber", "Hallo Delta, wie geht's?"), ("Delta", "Gut."), ("Timo", "Build grün.")]
    assert lines[0]["t"] == 1.0 and lines[0]["role"] == "user" and trunc is False
    assert b.chars == len("Hallo Delta, wie geht's?Gut.Build grün.")


def test_buffer_caps_and_window():
    clk = Clock(1000.0)
    b = ct.CallTranscript(max_lines=3, max_chars=10_000, clock=clk)
    for i in range(5):
        b.note({"role": "user", "id": f"u{i}", "t": 900.0 + i * 60, "final": True, "text": f"Satz {i}"})
    lines, trunc = b.lines()
    assert [x["text"] for x in lines] == ["Satz 2", "Satz 3", "Satz 4"] and trunc is True
    clk.t = 900.0 + 4 * 60 + 1
    lines, trunc = b.lines(since_s=90)                           # nur die letzten 90 s
    assert [x["text"] for x in lines] == ["Satz 3", "Satz 4"] and trunc is False
    lines, trunc = b.lines(max_lines=1)
    assert [x["text"] for x in lines] == ["Satz 4"] and trunc is True
    c = ct.CallTranscript(max_chars=10)
    c.note({"role": "user", "id": "a", "final": True, "text": "123456"})
    c.note({"role": "user", "id": "b", "final": True, "text": "abcdef"})
    assert [x["text"] for x in c.lines()[0]] == ["abcdef"] and c.chars == 6
    c.clear()
    assert len(c) == 0 and c.lines() == ([], False)


# ----- Abruf ------------------------------------------------------------------------------------
def _filled() -> ct.CallTranscript:
    b = ct.CallTranscript()
    b.note({"role": "user", "id": "u1", "t": 10.0, "final": True, "text": SECRET, "speaker": "Inhaber"})
    b.note({"role": "agent", "id": "a1", "t": 11.0, "final": True, "text": "Notiert.", "speaker": "Delta"})
    return b


@pytest.mark.asyncio
async def test_guest_gets_not_allowed_only_to_itself(caplog):  # noqa: ANN001
    b = _filled()
    pub = AsyncMock()
    guest = _agent("gast-1", owner=False)
    with caplog.at_level(logging.INFO):
        res = await ct.on_request(b, pub, guest, json.dumps({"id": "r1"}).encode(), _is_owner)
    assert res == "not_allowed"
    (payload, kw), = _sent(pub)
    assert payload == {"id": "r1", "error": "not_allowed"}
    assert kw["topic"] == ct.TOPIC and kw["destination_identities"] == ["gast-1"]
    assert SECRET not in caplog.text
    # Mensch mit selbst gesetztem owner-Attribut ohne vh.role=agent: ebenfalls nicht
    pub2 = AsyncMock()
    human = SimpleNamespace(identity="mensch", attributes={"vh.owner_agent": "1"})
    assert await ct.on_request(b, pub2, human, b"{}", _is_owner) == "not_allowed"
    assert SECRET not in json.dumps([p for p, _ in _sent(pub2)])


@pytest.mark.asyncio
async def test_owner_agent_gets_lines_from_before_join_only_to_itself(caplog):  # noqa: ANN001
    b = _filled()                                     # Zeilen fielen, bevor Timo im Raum war
    pub = AsyncMock()
    timo = _agent("timo-1", owner=True)
    with caplog.at_level(logging.INFO, logger="voicehook.calltranscript"):
        res = await ct.on_request(b, pub, timo, json.dumps({"id": "r2"}).encode(), _is_owner)
    assert res == "ok"
    (payload, kw), = _sent(pub)
    assert kw["destination_identities"] == ["timo-1"] and kw["topic"] == "operator.transcript"
    assert kw["reliable"] is True
    assert payload["id"] == "r2" and payload["part"] == 1 and payload["parts"] == 1
    assert payload["truncated"] is False and payload["total"] == 2
    assert [(x["speaker"], x["role"], x["text"]) for x in payload["lines"]] == [
        ("Inhaber", "user", SECRET), ("Delta", "agent", "Notiert.")]
    # Log: nur Metadaten
    assert "zeilen=2" in caplog.text and SECRET not in caplog.text and "Inhaber" not in caplog.text
    assert "timo-1" not in caplog.text
    # Positivkontrolle: max_lines greift
    pub2 = AsyncMock()
    await ct.on_request(b, pub2, timo, json.dumps({"id": "r3", "max_lines": 1}).encode(), _is_owner)
    (p2, _), = _sent(pub2)
    assert [x["text"] for x in p2["lines"]] == ["Notiert."] and p2["truncated"] is True


@pytest.mark.asyncio
async def test_bad_request_values_ignored_and_server_packet_ignored():
    b = _filled()
    pub = AsyncMock()
    timo = _agent("timo-1", owner=True)
    await ct.on_request(b, pub, timo, b"kein json", _is_owner)
    (p, _), = _sent(pub)
    assert p["id"] == "" and len(p["lines"]) == 2
    pub2 = AsyncMock()
    await ct.on_request(b, pub2, timo, json.dumps({"since_s": "viel", "max_lines": True}).encode(), _is_owner)
    assert len(_sent(pub2)[0][0]["lines"]) == 2
    pub3 = AsyncMock()
    assert await ct.on_request(b, pub3, SimpleNamespace(identity=""), b"{}", _is_owner) == "ignored"
    assert pub3.await_count == 0


def test_large_answer_split_in_parts():
    lines = [{"id": f"u{i}", "t": float(i), "speaker": "Inhaber", "role": "user", "text": "ä" * 900}
             for i in range(60)]
    lines.append({"id": "big", "t": 99.0, "speaker": "Inhaber", "role": "user", "text": "x" * 50_000})
    parts = ct.packets({"id": "r9"}, lines, False)
    assert len(parts) > 1 and all(len(p) <= ct.PART_BYTES for p in parts)
    objs = [json.loads(p) for p in parts]
    assert [o["part"] for o in objs] == list(range(1, len(objs) + 1))
    assert {o["parts"] for o in objs} == {len(objs)} and {o["id"] for o in objs} == {"r9"}
    got = [ln for o in objs for ln in o["lines"]]
    assert [x["id"] for x in got] == [x["id"] for x in lines]        # nichts fehlt, Reihenfolge bleibt
    assert got[-1]["cut"] is True and len(got[-1]["text"]) < 50_000  # Riesenzeile gekürzt, markiert
    assert "cut" not in got[0]
    assert len(ct.packets({"id": "e"}, [], False)) == 1                # leer: ein Teil


# ----- Delta-Werkzeug ---------------------------------------------------------------------------
async def _relay(peers: dict):  # noqa: ANN202
    from unittest.mock import MagicMock

    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_status_takt import Clock as TClock
    from agent.tests.test_status_takt import TaktSession

    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = peers
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    agent.call_transcript = _filled()
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30, clock=TClock())
    await h.on_agent_presence(True, "Timo", operators=list(peers))
    return agent, room


def _peer(ident: str, name: str, owner: bool) -> SimpleNamespace:
    attrs = {"vh.role": "agent", "vh.name": name, **({"vh.owner_agent": "1"} if owner else {})}
    return SimpleNamespace(identity=ident, name=ident, attributes=attrs)


def _tx(room) -> list[tuple[dict, dict]]:  # noqa: ANN001
    return [(json.loads(c.kwargs["payload"].decode()), c.kwargs)
            for c in room.local_participant.publish_data.await_args_list if c.kwargs.get("topic") == ct.TOPIC]


@pytest.mark.asyncio
async def test_send_transcript_tool_goes_to_named_own_agent(caplog):  # noqa: ANN001
    agent, room = await _relay({"timo-1": _peer("timo-1", "Timo", True), "ilka-1": _peer("ilka-1", "Ilka", True)})
    tools = {t.id: t for t in make_tools({"agent": agent})}
    with caplog.at_level(logging.INFO):
        out = await tools["send_transcript"](agent="Timo")
    assert out == "Ich habe Timo den Verlauf des Calls geschickt."
    (payload, kw), = _tx(room)
    assert kw["destination_identities"] == ["timo-1"]                 # nur Timo, nicht Ilka
    assert payload["by"] == "delta" and "id" not in payload and payload["parts"] == 1
    assert [x["text"] for x in payload["lines"]] == [SECRET, "Notiert."]
    assert SECRET not in caplog.text
    assert agent._handoff_fresh(out)                                   # Ausgabefilter lässt ihn durch
    out = await tools["send_transcript"](agent="Ilka", minutes=10)
    assert out == "Ich habe Ilka die letzten 10 Minuten des Calls geschickt."
    assert _tx(room)[-1][1]["destination_identities"] == ["ilka-1"] and _tx(room)[-1][0]["minutes"] == 10
    # Positivkontrolle: zwei Agenten, keiner genannt -> nichts gesendet, Namen zurück
    out = await tools["send_transcript"]()
    assert out.startswith("Kein eindeutiges Ziel") and "Timo" in out and len(_tx(room)) == 2


@pytest.mark.asyncio
async def test_send_transcript_never_to_guest_and_single_agent_default():
    agent, room = await _relay({"gast-1": _peer("gast-1", "Copilot", False)})
    tools = {t.id: t for t in make_tools({"agent": agent})}
    out = await tools["send_transcript"](agent="Copilot")
    assert out.startswith("Nicht gesendet") and _tx(room) == []
    agent2, room2 = await _relay({"timo-1": _peer("timo-1", "Timo", True)})
    tools2 = {t.id: t for t in make_tools({"agent": agent2})}
    out = await tools2["send_transcript"]()                            # ein Agent: der
    assert "Timo" in out and _tx(room2)[0][1]["destination_identities"] == ["timo-1"]


def test_tool_listed_and_prompt_names_it(monkeypatch):  # noqa: ANN001
    from agent.core import handoff_rule

    assert "send_transcript" in [t.id for t in make_tools({})]
    assert [t.id for t in make_tools({})][:3] == ["ui", "decision_unclear", "ask_agent"]
    assert "send_transcript" in handoff_rule("Timo", en=False) and "Verlauf" in handoff_rule("Timo", en=False)
    assert "send_transcript" in handoff_rule("Timo", en=True)


def test_sent_line_passes_output_filter():
    from agent.outfilter import SpeechFilter

    line = "Ich habe Timo den Verlauf des Calls geschickt."
    f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                     handoff_ok=lambda s: s == line)
    assert (f.feed(line + " ") + f.flush()).strip() == line


# ----- nie auf Platte ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_nothing_written_to_disk(monkeypatch, tmp_path):  # noqa: ANN001
    import builtins
    import os

    writes: list = []
    real_open = builtins.open

    def spy_open(file, mode="r", *a, **k):  # noqa: ANN001, ANN002, ANN003
        if any(c in str(mode) for c in "wax+"):
            writes.append(str(file))
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.chdir(tmp_path)
    before = set(os.listdir(tmp_path))
    b = _filled()
    pub = AsyncMock()
    await ct.on_request(b, pub, _agent("timo-1", owner=True), b'{"id":"r"}', _is_owner)
    await ct.send_to(b, pub, "timo-1", minutes=5)
    assert writes == [] and set(os.listdir(tmp_path)) == before
    src = real_open(ct.__file__, encoding="utf-8").read()
    for bad in ("open(", "write_text", "write_bytes", "sqlite", "pickle", "tempfile"):
        assert bad not in src, bad
