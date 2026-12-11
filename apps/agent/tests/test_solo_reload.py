"""Solo-Raum über create_call, Live-Befund 18.10.: Delta sprach die Beitritts-Ansage in
dritter Person ("<Label> ist jetzt im Call und hört zu.") und in seiner eigenen Stimme.

Kette: create_call(solo) -> Mensch öffnet (_mint "ac") -> Raum-Metadaten vh.solo (neuer Raum
UND schon bestehender Raum, Reload) -> Worker-Zustand -> Ansage in Ich-Form; Join-Antwort mit
`solo`. Positivkontrolle: auf origin/main d443c06 rot (kein UpdateRoomMetadata für einen
bestehenden Raum, kein Nachziehen im Worker, Ansage in dritter Person, kein `solo`-Feld)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agent import agent_call, bridge, solo, worker
from agent import lang as call_lang
from agent import server as srv

from .test_bridge import (  # noqa: F401  (_env ist autouse, client Fixture)
    ROOM,
    _env,
    _join,
    client,
    live_server,
)

_REAL_ENSURE_ROOM = srv._ensure_room  # vor dem autouse-Stub (conftest: no-op) gemerkt



class _LK:
    """Twirp-Aufrufe des Servers mitschreiben (CreateRoom, UpdateRoomMetadata)."""

    def __init__(self, monkeypatch, *, exists: bool, metadata: str = ""):
        self.calls: list[tuple[str, dict]] = []
        self.metadata = metadata
        monkeypatch.setattr(srv, "_ensure_room", _REAL_ENSURE_ROOM)
        monkeypatch.setattr(srv, "_lk_room_exists", lambda room: exists)
        monkeypatch.setattr(srv, "_lk_room_metadata", lambda room: self.metadata if exists else None)
        monkeypatch.setattr(srv.urllib.request, "urlopen", self._open)

    def _open(self, req, timeout=None):  # noqa: ANN001
        name = req.full_url.rsplit("/", 1)[-1]
        body = json.loads(req.data or b"{}")
        self.calls.append((name, body))
        if name == "CreateRoom" and "metadata" in body:
            self.metadata = body["metadata"]
        if name == "UpdateRoomMetadata":
            self.metadata = body["metadata"]
        return SimpleNamespace(read=lambda: b"{}")

    def names(self) -> list[str]:
        return [n for n, _ in self.calls]


@pytest.fixture
def ac_room(tmp_path, monkeypatch):
    """create_call(solo=true): agent_call-Zeile; _mint "ac" bis zum _ensure_room."""
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    room = "solo-reload-raum-AB12"
    agent_call.create(room, "de", solo=True)
    srv._ROOM_SOLO.pop(room, None)
    monkeypatch.setattr(srv, "verify_invite", lambda inv, r: SimpleNamespace(valid=True, kind="ac", role="h"))
    monkeypatch.setattr(agent_call, "before_human_join", lambda r, role, request: "de")
    monkeypatch.setattr(srv, "_adopt_operator_room", lambda r: None)
    monkeypatch.setattr(srv, "_issue", lambda r, ident, ttl, **kw: srv._ensure_room(r))
    yield room
    srv._ROOM_SOLO.pop(room, None)
    srv._AGENT_CALL_ROOMS.discard(room)


def _open_human(room: str) -> None:
    srv._mint(room, "gast-1", "inv", 3600)


def test_new_room_gets_vh_solo_and_worker_starts_solo(ac_room, monkeypatch):
    lk = _LK(monkeypatch, exists=False)
    _open_human(ac_room)
    assert lk.names() == ["CreateRoom"]
    assert json.loads(lk.metadata)["vh.solo"] == 1
    solo.set_current(solo.from_room_metadata(lk.metadata))   # wie worker.entrypoint beim Start
    assert solo.is_solo() is True


@pytest.mark.parametrize("before", ["", '{"vh.lang":"en","vh.ac":1}'])
def test_existing_room_reload_writes_vh_solo_and_worker_follows(ac_room, monkeypatch, before):
    """Raum bestand schon ohne Schlüssel (Reload, früh geöffnet): vh.solo wird nachgetragen,
    andere Schlüssel bleiben; der laufende Worker (Start ohne Solo) zieht nach."""
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")          # Betrieb mit Default aus
    lk = _LK(monkeypatch, exists=True, metadata=before)
    solo.set_current(solo.from_room_metadata(before))         # Worker lief schon, ohne Solo
    assert solo.is_solo() is False
    _open_human(ac_room)
    assert lk.names() == ["CreateRoom", "UpdateRoomMetadata"]
    assert "metadata" not in lk.calls[0][1]                     # Rejoin: CreateRoom ohne Metadaten
    meta = json.loads(lk.metadata)
    assert meta["vh.solo"] == 1
    assert {k: v for k, v in meta.items() if k != "vh.solo"} == json.loads(before or "{}")
    assert worker.solo_metadata_changed(lk.metadata, live=False, present=True) is True
    assert solo.is_solo() is True and solo.first_person() is True
    monkeypatch.setattr(call_lang, "is_en", lambda: False)
    assert worker.join_announce_text(["Claude Mojibake-Fix"]) == "Ich bin jetzt im Call und höre zu."
    # idempotent: zweiter Reload schreibt nichts mehr, Worker bleibt
    lk.calls.clear()
    _open_human(ac_room)
    assert lk.names() == ["CreateRoom"]
    assert worker.solo_metadata_changed(lk.metadata, live=False, present=True) is False


def test_room_without_flag_is_left_alone(monkeypatch):
    """Positivkontrolle ohne Solo-Angabe: bestehender Raum, kein Eintrag -> kein Update."""
    room = "ohne-flag-raum-CD34"
    srv._ROOM_SOLO.pop(room, None)
    lk = _LK(monkeypatch, exists=True, metadata="")
    srv._ensure_room(room)
    assert lk.names() == ["CreateRoom"]


def test_worker_metadata_change_ignores_missing_key():
    """Seit 20.10. gilt Solo auch im Live-Modus (test_live_solo): live=True zieht genauso nach."""
    assert worker.solo_metadata_changed('{"vh.lang":"en"}', live=False, present=True) is False
    assert solo.is_solo() is False
    assert worker.solo_metadata_changed('{"vh.lang":"en"}', live=True, present=True) is False
    assert solo.is_solo() is False
    assert worker.solo_metadata_changed('{"vh.solo":1}', live=False, present=False) is True
    assert solo.is_solo() is True and solo.first_person() is False   # Agent noch nicht da
    assert worker.solo_metadata_changed('{"vh.solo":0}', live=False, present=True) is True
    assert solo.is_solo() is False


def test_join_announce_first_person_in_solo_third_person_otherwise(monkeypatch):
    monkeypatch.setattr(call_lang, "is_en", lambda: False)
    assert worker.join_announce_text(["Claude"]) == "Claude ist jetzt im Call und hört zu."
    solo.set_current(True)
    solo.set_present(True)
    assert worker.join_announce_text(["Claude"]) == "Ich bin jetzt im Call und höre zu."
    monkeypatch.setattr(call_lang, "is_en", lambda: True)
    assert worker.join_announce_text(["Claude"]) == "I'm in the call now and listening."
    solo.reset()
    assert worker.join_announce_text(["Claude"]) == "Claude is in the call now and listening."


def test_bridge_join_answer_reports_solo(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(srv, "_room_is_solo", lambda room: False)
    assert _join(client)["solo"] is False
    monkeypatch.setattr(bridge, "REGISTRY", bridge.Registry())  # frischer Raum, keine Session
    monkeypatch.setattr(srv, "_room_is_solo", lambda room: room == ROOM)
    assert _join(client)["solo"] is True


def test_mcp_join_answer_reports_solo(live_server, monkeypatch):  # noqa: F811
    from mcp import Client

    from .test_mcp_server import _join as _mcp_join
    from .test_mcp_server import _run

    monkeypatch.setattr(srv, "_room_is_solo", lambda room: True)

    async def go():
        async with Client(f"{live_server}/mcp", mode="legacy") as c:
            j = await _mcp_join(c)
            await c.call_tool("leave", {"session": j["session"]})
            return j
    assert _run(go())["solo"] is True
