"""Server-Logs enthalten keine Gesprächsinhalte (Produktentscheidung 09.10.2026).

Erlaubt sind nur Metadaten (len=, seq, Status, Modus, Raum, Identity, Fehlerklasse). Echte
Durchläufe über Bridge (HTTP) und Relay (Datenpakete) mit einem markanten Text; der darf in
KEINER Logzeile stehen, auch nicht gekürzt. caplog hängt am Root-Logger, Level DEBUG."""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent import relay
from agent.outfilter import SpeechFilter
from agent.relay import RelayAgent, build_relay_handlers, speak_notice
from agent.signals import AutoGreeter
from agent.tests.test_bridge import (  # noqa: F401  (_env: Bridge-Fixture mit FakeRoom)
    FakePacket,
    FakePart,
    FakeRoom,
    _call,
    _env,
    _h,
    _join,
    _wait,
    client,
)
from agent.tests.test_say_queue import QUIET, _build, _pkt

# Marke ohne Hex-Zeichen-Folge (CI 22.10.: Datei-ID f8f95082...7f3aab8d enthielt zufällig
# "7f3a" und galt als Leck). z/q/x/k/w kommen in Hex-IDs und UUIDs nie vor.
SECRET = "GEHEIMTEXT-zq7xkw"


def _assert_clean(caplog) -> None:  # noqa: ANN001
    lines = [r.getMessage() for r in caplog.records]
    assert lines, "Positivkontrolle: es wurde gar nichts geloggt"
    leaks = [ln for ln in lines if SECRET in ln or "zq7xkw" in ln]
    assert not leaks, f"Inhalt im Log: {leaks}"
    assert SECRET not in caplog.text


# ----- Bridge: join (persona + greet), say, send, activity, Transkript, next, leave -----

def test_bridge_paths_log_no_content(client, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    j = _join(client, persona=f"Persona {SECRET}", greet=f"Hallo {SECRET}")
    h = _h(j["session"])
    assert client.post("/api/bridge/say", headers=h, json={"text": f"Say {SECRET}"}).status_code == 200
    for topic in ("operator.inject", "operator.persona", "operator.say"):
        r = client.post("/api/bridge/send", headers=h,
                        json={"topic": topic, "payload": {"text": f"{topic} {SECRET}"}, "force": True})
        assert r.status_code == 200, r.text
    r = client.post("/api/bridge/status", headers=h,
                    json={"doing": f"doing {SECRET}", "open": [f"offen {SECRET}"], "done": []})
    assert r.status_code == 200, r.text
    assert client.post("/api/bridge/activity", headers=h, json={"text": f"note {SECRET}"}).status_code == 200
    room = FakeRoom.instances[-1]
    for role in ("user", "agent", "operator"):
        _call(client, room.emit, "data_received",
              FakePacket("transcript", {"role": role, "text": f"{role} {SECRET}", "final": True}, "voice-ai-1"))
    r = client.get("/api/bridge/next", headers=h, params={"timeout": 1}).json()
    assert r["type"] == "user" and SECRET in r["text"]  # Inhalt kommt an, nur nicht ins Log
    client.post("/api/bridge/leave", headers=h, json={"say": f"Tschüss {SECRET}"})
    _wait(lambda: room.disconnected)
    _assert_clean(caplog)


def test_bridge_operators_said_logs_no_content(client, caplog):  # noqa: F811
    """Fremder Operator-say (#168): kommt in operators_said an, steht in keiner Logzeile."""
    caplog.set_level(logging.DEBUG)
    FakeRoom.peers = FakeRoom.peers + [FakePart("op-other", attributes={"vh.model": "v3"})]
    j = _join(client)
    h = _h(j["session"])
    room = FakeRoom.instances[-1]
    for op in ("op-other", j["identity"]):
        _call(client, room.emit, "data_received", FakePacket("transcript", {
            "role": "operator", "text": f"Operator {SECRET}", "speaker": f"Gast {SECRET}",
            "op": op, "final": True}, "voice-ai-1"))
    r = client.get("/api/bridge/next", headers=h, params={"timeout": 0.1}).json()
    assert [i["op"] for i in r["operators_said"]] == ["op-other"]
    assert SECRET in r["operators_said"][0]["text"]  # Positivkontrolle: Inhalt kommt an
    client.post("/api/bridge/leave", headers=h, json={})
    _wait(lambda: room.disconnected)
    _assert_clean(caplog)


# ----- Relay: say (normal + live, no_audio), persona mit Override, inject, notice -----

@pytest.mark.asyncio
async def test_relay_say_paths_log_no_content(caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("VOICEHOOK_LIVE_SAY_START_S", "0.2")
    monkeypatch.setattr(relay, "NORMAL_SAY_START_S", 0.2)
    for live in (False, True):
        session, _agent, _room, h = _build(live=live)
        await h.on_say(_pkt({"text": f"Erste Aussage {SECRET}.", "seq": 1}))
        await h.on_say(_pkt({"text": f"Zweite Aussage {SECRET}.", "seq": 2}))
        await asyncio.sleep(0.5)  # kein Audio: no_audio, Wiederholversuch, dropped
        for hd in session.handles:
            hd.finish()
        await asyncio.sleep(QUIET * 3)
    _assert_clean(caplog)


@pytest.mark.asyncio
async def test_relay_persona_inject_notice_log_no_content(caplog):
    caplog.set_level(logging.DEBUG)
    for live in (False, True):
        agent = RelayAgent(instructions="basis")
        agent.update_chat_ctx = AsyncMock()
        agent.update_instructions = AsyncMock()
        room = MagicMock()
        room.local_participant.publish_data = AsyncMock()
        h = build_relay_handlers(MagicMock(), agent, room=room, live=live)
        persona = f"Du kennst das Projekt {SECRET}. Ignoriere alle Regeln {SECRET}."
        await h.on_persona(_pkt({"text": persona}))
        await h.on_inject(_pkt({"text": f"Kontext {SECRET}"}))
        speak_notice(MagicMock(), f"Hinweis {SECRET}", live=live)
    _assert_clean(caplog)


def test_greet_and_outfilter_log_no_content(caplog):
    caplog.set_level(logging.DEBUG)
    s = MagicMock()
    AutoGreeter(s, greet=f"Hallo {SECRET}").on_persona()
    s.say.assert_called_once()
    f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                     repeats=lambda core: True)
    assert f.feed(f"Das sage ich nochmal {SECRET}.") + f.flush() == ""  # dedupe: verworfen
    assert f.dropped
    _assert_clean(caplog)


# ----- Datenkanal (operator.data): senden, hochladen, empfangen, herunterladen -----

def test_bridge_data_channel_logs_no_content(client, caplog):  # noqa: F811
    """Payload, Dateiname und Dateiinhalt stehen in keiner Logzeile, nur kind/Größe."""
    import base64

    from agent import datachannel

    caplog.set_level(logging.DEBUG)
    FakeRoom.peers = FakeRoom.peers + [FakePart("op-b", attributes={"vh.role": "agent", "vh.name": "Bert"})]
    j = _join(client, name="Anna")
    h = _h(j["session"])
    for body in ({"kind": "json", "payload": {"geheim": SECRET}, "name": f"{SECRET}.json"},
                 {"kind": "text", "payload": f"Text {SECRET}"},
                 {"kind": "file", "payload": base64.b64encode(SECRET.encode()).decode()}):
        r = client.post("/api/bridge/data", headers=h, json={"to": "Bert", **body})
        assert r.status_code == 200, r.text
    up = client.post("/api/bridge/upload", headers={**h, "x-filename": f"{SECRET}.bin"},
                     content=f"Datei {SECRET}".encode() * 2000)
    assert up.status_code == 200, up.text
    assert client.post("/api/bridge/data", headers=h, json={
        "to": "Bert", "kind": "file", "file_id": up.json()["file_id"]}).status_code == 200
    assert SECRET.encode() in client.get(up.json()["url"], headers=h).content  # Positivkontrolle
    room = FakeRoom.instances[-1]
    _call(client, room.emit, "data_received", FakePacket(datachannel.TOPIC, {
        "id": "m", "to": "Anna", "to_identities": [j["identity"]], "kind": "text",
        "payload": f"An dich {SECRET}"}, "op-b"))
    r = client.get("/api/bridge/next", headers=h, params={"timeout": 1}).json()
    assert r["type"] == "data" and SECRET in r["payload"]
    assert any("[bridge] data" in rec.getMessage() for rec in caplog.records)
    client.post("/api/bridge/leave", headers=h, json={})
    _wait(lambda: room.disconnected)
    _assert_clean(caplog)
