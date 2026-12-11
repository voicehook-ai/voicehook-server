"""Stimme im Live-Modus (Produktentscheidung 07.10.): Wahl in der Oberfläche -> POST /api/live-room
{voice} -> geprüft -> Job-Metadaten des Live-Dispatches -> Live-Worker baut Gemini mit
dieser Stimme. Unbekannt/leer -> Server-Stimme (VOICEHOOK_LIVE_VOICE, sonst Charon)."""

from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace
from typing import get_args
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

import agent.server as srv
import agent.worker as w
from agent import freetier, live, live_voices
from agent.server import app

from .test_worker import _Emitter


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("INVITE_SECRET", "test-secret-do-not-use")
    monkeypatch.setenv("LIVEKIT_API_KEY", "API_TEST")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "secret_test_value")
    monkeypatch.setenv("LIVEKIT_URL", "wss://rtc.test")
    monkeypatch.setenv("GOOGLE_API_KEY", "test")
    for k in ("VOICEHOOK_LIVE_PUBLIC", "VOICEHOOK_LIVE_VOICE", "VOICEHOOK_REQUIRE_CREDITS_LIVE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(srv, "_HOST_LIMIT", 10_000)
    srv._HOST_HITS.clear()
    srv._ROOM_VOICE.clear()


@pytest.fixture
def dispatched(monkeypatch):
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(srv, "_dispatch_now", lambda room, name: calls.append((room, name)))
    return calls


def _claim(token: str) -> list[dict]:
    body = token.split(".")[1]
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return payload.get("roomConfig", {}).get("agents", [])


def _live_room(c, **extra):
    return c.post("/api/live-room", json={"identity": "host", **extra},
                  headers={"x-forwarded-for": "10.9.0.1", "x-anon-id": "anon-voice-1234"})


# ----- Liste + Validierung ------------------------------------------------------
def test_voice_list_matches_livekit_google_plugin():
    """Nur Stimmen, die RealtimeModel(voice=...) kennt (livekit-plugins-google 1.8.3)."""
    from livekit.plugins.google.realtime import api_proto

    assert set(live_voices.LIVE_VOICES) == set(get_args(api_proto.Voice))
    assert len(live_voices.LIVE_VOICES) == 30
    assert "Charon" in live_voices.LIVE_VOICES and "Puck" in live_voices.LIVE_VOICES


@pytest.mark.parametrize("raw,want", [
    ("Kore", "Kore"), ("kore", "Kore"), ("  PUCK ", "Puck"), ("Zubenelgenubi", "Zubenelgenubi"),
    ("", None), ("Alexa", None), ("Kore; rm -rf", None), (None, None), (42, None), (["Kore"], None),
])
def test_valid_live_voice(raw, want):
    assert live_voices.valid_live_voice(raw) == want


def test_default_is_todays_server_voice(monkeypatch):
    assert live_voices.default_live_voice() == "Charon"
    monkeypatch.setenv("VOICEHOOK_LIVE_VOICE", "aoede")
    assert live_voices.default_live_voice() == "Aoede"


def test_job_metadata_roundtrip_and_garbage():
    meta = live_voices.job_metadata("leda")
    assert json.loads(meta) == {"live_voice": "Leda"}
    assert live_voices.voice_from_job_metadata(meta) == "Leda"
    assert live_voices.job_metadata("Alexa") == "" and live_voices.job_metadata(None) == ""
    for bad in ("", "kaputt{", "[]", '{"live_voice":"Alexa"}', '{"live_voice":5}', None):
        assert live_voices.voice_from_job_metadata(bad) is None


# ----- Gemini-Modell im Worker --------------------------------------------------
def _captured_voice(monkeypatch, **kw):
    seen = {}
    monkeypatch.setattr(live, "_realtime_model_cls", lambda: (lambda **k: seen.update(k) or "M"))
    live.build_live_llm(**kw)
    return seen["voice"]


def test_build_live_llm_uses_chosen_voice_else_server_voice(monkeypatch):
    assert _captured_voice(monkeypatch) == "Charon"                  # Standard wie bisher
    assert _captured_voice(monkeypatch, voice="Kore") == "Kore"
    assert _captured_voice(monkeypatch, voice="Alexa") == "Charon"   # ungültig -> Standard
    monkeypatch.setenv("VOICEHOOK_LIVE_VOICE", "Puck")
    assert _captured_voice(monkeypatch) == "Puck"                    # Server-Stimme per Env
    assert _captured_voice(monkeypatch, voice="Fenrir") == "Fenrir"  # Wahl schlägt Env


# ----- HTTP: /api/live/voices + /api/live-room ----------------------------------
def test_voices_endpoint_lists_all_and_default(monkeypatch):
    c = TestClient(app)
    j = c.get("/api/live/voices").json()
    assert j["voices"] == list(live_voices.LIVE_VOICES) and j["default"] == "Charon"
    monkeypatch.setenv("VOICEHOOK_LIVE_VOICE", "Kore")
    assert c.get("/api/live/voices").json()["default"] == "Kore"


def test_live_room_puts_chosen_voice_into_dispatch_metadata(dispatched):
    r = _live_room(TestClient(app), voice="kore")
    assert r.status_code == 200
    agents = _claim(r.json()["token"])
    assert agents == [{"agentName": "voice-ai-live", "metadata": '{"live_voice":"Kore"}'}]
    assert srv._ROOM_VOICE[r.json()["room"]] == "Kore"


@pytest.mark.parametrize("extra", [{}, {"voice": ""}, {"voice": "Alexa"}, {"voice": None}])
def test_live_room_without_valid_voice_uses_server_voice(dispatched, extra):
    r = _live_room(TestClient(app), **extra)
    assert r.status_code == 200
    # keine Metadaten -> Worker nimmt VOICEHOOK_LIVE_VOICE / Charon wie bisher
    assert _claim(r.json()["token"]) == [{"agentName": "voice-ai-live"}]
    assert r.json()["room"] not in srv._ROOM_VOICE


def test_live_room_rejects_oversized_voice(dispatched):
    assert _live_room(TestClient(app), voice="x" * 41).status_code == 422


def test_invite_join_into_live_room_carries_same_voice(dispatched):
    c = TestClient(app)
    body = _live_room(c, voice="Leda").json()
    invite = body["invite_url"].split("invite=", 1)[1]
    t = c.get("/api/token", params={"room": body["room"], "identity": "gast", "invite": invite})
    assert _claim(t.json()["token"])[0]["metadata"] == '{"live_voice":"Leda"}'


def test_host_call_normal_room_never_gets_voice_metadata(dispatched):
    r = TestClient(app).post("/api/host-call", json={"identity": "h"},
                             headers={"x-forwarded-for": "10.9.0.2", "x-anon-id": "anon-voice-5678"})
    assert r.status_code == 200
    assert _claim(r.json()["token"]) == [{"agentName": "voice-ai"}]


class _Resp:
    def __init__(self, data: bytes):
        self._d = data

    def read(self):
        return self._d


def test_create_dispatch_carries_voice_metadata(monkeypatch):
    monkeypatch.setenv("LIVEKIT_URL", "http://127.0.0.1:7880")
    monkeypatch.setattr(srv, "_room_has_voice_agent", lambda room: False)
    sent: dict[str, dict] = {}

    def fake(req, timeout=None):  # noqa: ANN001
        method = req.full_url.rsplit("/", 1)[-1]
        sent[method] = json.loads(req.data)
        return _Resp(b'{"agent_dispatches": []}' if method == "ListDispatch" else b"{}")

    monkeypatch.setattr(srv.urllib.request, "urlopen", fake)
    srv._set_room_voice("r-voice", "orus")
    srv._dispatch_now("r-voice", srv.LIVE_AGENT_NAME)
    assert sent["CreateDispatch"] == {"room": "r-voice", "agent_name": "voice-ai-live",
                                      "metadata": '{"live_voice":"Orus"}'}
    sent.clear()
    srv._dispatch_now("r-voice", "voice-ai")   # Normal-Worker: nie Live-Metadaten
    assert sent["CreateDispatch"] == {"room": "r-voice", "agent_name": "voice-ai"}


# ----- Worker: Job-Metadaten -> build_session ----------------------------------
def _run_entry(monkeypatch, metadata, *, live_mode=True):
    if live_mode:
        monkeypatch.setenv("VOICEHOOK_PIPELINE", "live")
    else:
        monkeypatch.delenv("VOICEHOOK_PIPELINE", raising=False)
        monkeypatch.setenv("VOICEHOOK_STT_GATE", "0")
    freetier.register_room("r-lv", "live" if live_mode else "normal", [], exempt=True)
    session = _Emitter()
    session.start = AsyncMock()
    session.aclose = AsyncMock()
    seen: list[dict] = []
    monkeypatch.setattr(w, "build_session", lambda **kw: seen.append(kw) or session)
    r = _Emitter()
    r.name = "r-lv"
    r.remote_participants = {"h": SimpleNamespace(identity="user-1", kind=None)}
    r.local_participant = SimpleNamespace(identity="voice-ai", publish_data=AsyncMock())
    ctx = SimpleNamespace(connect=AsyncMock(), room=r, shutdown=MagicMock(), delete_room=AsyncMock(),
                          job=SimpleNamespace(id="j1", metadata=metadata))

    async def _go():
        await w.entrypoint(ctx)
        await asyncio.sleep(0.05)

    asyncio.run(_go())
    return seen


def test_worker_builds_live_session_with_voice_from_job_metadata(monkeypatch):
    assert _run_entry(monkeypatch, '{"live_voice":"Kore"}') == [{"live_voice": "Kore"}]


@pytest.mark.parametrize("meta", ["", '{"live_voice":"Alexa"}', "kaputt"])
def test_worker_without_valid_voice_falls_back_to_server_voice(monkeypatch, meta):
    assert _run_entry(monkeypatch, meta) == [{"live_voice": None}]


def test_worker_normal_mode_ignores_voice_metadata(monkeypatch):
    got = _run_entry(monkeypatch, '{"live_voice":"Kore"}', live_mode=False)
    assert [d.get("live_voice") for d in got] == [None]   # Keyterms (Produkt-Default) ignorieren
