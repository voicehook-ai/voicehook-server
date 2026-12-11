"""voicebot_left / voicebot_back in `next` (REST und MCP): Delta (kind AGENT) fällt weg, z.B.
ein Deploy stoppt den Worker hart, der neue Delta kommt nach ~5-20 s. Der Operator-Agent sagt
es seinem Nutzer im Chat (say hört dann niemand). Übernahme (neuer Delta vor dem Gehen des
alten da) meldet nichts.

Zeit steuert der Test (PresenceClock): die Neuprüfung und der Wächter aus wire_presence laufen
nur, wenn der Test die Uhr vorschiebt. Vorher hingen die Fenster (0,05 bis 0,6 s) an der
Wanduhr, unter CI-Last (devbox, Load 70 bis 140) kamen Ereignisse zu spät oder zu früh (22.10.)."""

from __future__ import annotations

import concurrent.futures

import pytest
from mcp import Client

from agent import bridge
from agent import bridge_routes as br
from agent.bridge_routes import _is_voicebot

from .frozen_clock import FrozenMonotonic
from .test_bridge import (  # noqa: F401  (_env ist autouse, live_server/client Fixtures)
    FakePart,
    _env,
    _h,
    _join,
    client,
    live_server,
)
from .test_mcp_server import _data, _run
from .test_mcp_server import _join as _mcp_join

WAIT = 30.0  # obere Grenze für erwartete Ereignisse: next kehrt sofort zurück, sobald es da ist


class _Timer:
    def __init__(self, due: float, cb, args: tuple) -> None:
        self.due, self.cb, self.args, self._cancelled = due, cb, args, False

    def cancel(self) -> None:
        self._cancelled = True

    def cancelled(self) -> bool:
        return self._cancelled


class PresenceClock:
    """Ersetzt s.loop für wire_presence: call_later (Neuprüfung VOICEBOT_LEFT_CONFIRM_S,
    Wächter VOICEBOT_WATCH_S) wird nur vorgemerkt und feuert erst bei advance(); alles andere
    (create_task, call_soon_threadsafe) geht an den echten Loop. Mit `frozen` (bridge_routes.time)
    rückt auch time.monotonic genau um die vorgeschobene Zeit vor (seconds in voicebot_back)."""

    def __init__(self, loop, frozen: FrozenMonotonic | None = None) -> None:
        self._loop, self.frozen, self.now, self.timers = loop, frozen, 0.0, []

    def __getattr__(self, name: str):  # noqa: ANN204
        return getattr(self._loop, name)

    def call_later(self, delay: float, cb, *args, context=None) -> _Timer:  # noqa: ANN001
        t = _Timer(self.now + float(delay), cb, args)
        self.timers.append(t)
        return t

    def pending(self) -> int:
        return sum(1 for t in self.timers if not t.cancelled())

    def _advance(self, dt: float) -> None:
        end = self.now + dt
        while True:  # in Fälligkeitsreihenfolge, auch Timer, die ein Callback neu setzt
            due = sorted((t for t in self.timers if not t.cancelled() and t.due <= end), key=lambda t: t.due)
            if not due:
                break
            t = due[0]
            self.timers.remove(t)
            if self.frozen is not None:
                self.frozen.t += t.due - self.now
            self.now = t.due
            t.cb(*t.args)
        if self.frozen is not None:
            self.frozen.t += end - self.now
        self.now = end
        self.timers = [t for t in self.timers if not t.cancelled()]

    def advance(self, dt: float) -> None:
        """Uhr um dt vorschieben, fällige Timer im Loop-Thread ausführen (von außen aufrufen)."""
        done: concurrent.futures.Future = concurrent.futures.Future()

        def go() -> None:
            try:
                self._advance(dt)
                done.set_result(None)
            except BaseException as e:  # noqa: BLE001
                done.set_exception(e)
        self._loop.call_soon_threadsafe(go)  # FIFO: nach allen vorher eingereihten emits
        done.result(timeout=WAIT)


@pytest.fixture
def clock(monkeypatch):
    """clock(s) -> PresenceClock für die Session s (REST: auch bridge_routes.time steht)."""
    def attach(s) -> PresenceClock:  # noqa: ANN001
        frozen = FrozenMonotonic()
        monkeypatch.setattr(br, "time", frozen)
        c = PresenceClock(s.loop, frozen)
        monkeypatch.setattr(s, "loop", c)
        return c
    return attach


def _next(c, h, timeout: float = WAIT) -> dict:
    return c.get("/api/bridge/next", params={"timeout": timeout}, headers=h).json()


def _nothing(c, h) -> None:
    """Kein Ereignis da (und keins unterwegs: ohne advance feuert kein Presence-Timer)."""
    assert _next(c, h, 0)["type"] == "timeout"


def _drop(s, identity: str):
    def go():
        p = s.room.remote_participants.pop(identity)
        s.room.emit("participant_disconnected", p)
    return go


def _add(s, p):
    def go():
        s.room.remote_participants[p.identity] = p
        s.room.emit("participant_connected", p)
    return go


def _setup(client, clock):  # noqa: F811
    j = _join(client)
    h = _h(j["session"])
    s = bridge.REGISTRY.get(j["session"])
    return h, s, clock(s)


def test_voicebot_left_then_back_with_seconds(client, clock):  # noqa: F811
    h, s, ck = _setup(client, clock)
    client.portal.call(_drop(s, "voice-ai-1"))
    ck.advance(br.VOICEBOT_LEFT_CONFIRM_S)
    left = _next(client, h)
    assert left["type"] == "voicebot_left" and left["role"] == "system" and left["room"] == s.room_name
    assert "chat" in left["text"] and "keep calling next" in left["text"] and left["ts"] > 0
    assert left["humans_present"] == 1  # Mensch noch da, nur Delta weg
    ck.advance(7)  # 7 s Lücke (der Wächter sieht in der Zeit nach und findet keinen Delta)
    _nothing(client, h)
    client.portal.call(_add(s, FakePart("agent-AJ_new", kind=4)))
    back = _next(client, h)
    assert back["type"] == "voicebot_back" and back["seconds"] == 7 and back["room"] == s.room_name
    assert "7 s" in back["text"] and "say works again" in back["text"]
    assert "bot_left_at" not in s.presence
    ck.advance(60)
    _nothing(client, h)
    assert ck.pending() == 0  # Wächter nach voicebot_back beendet
    client.post("/api/bridge/leave", headers=h)


def test_takeover_new_voicebot_before_old_leaves_no_event(client, clock):  # noqa: F811
    h, s, ck = _setup(client, clock)
    client.portal.call(_add(s, FakePart("agent-AJ_new", kind=4)))
    client.portal.call(_drop(s, "voice-ai-1"))
    ck.advance(60)
    _nothing(client, h)
    assert "bot_left_at" not in s.presence
    client.post("/api/bridge/leave", headers=h)


def test_only_one_left_per_gap(client, clock):  # noqa: F811
    h, s, ck = _setup(client, clock)
    client.portal.call(_drop(s, "voice-ai-1"))

    def ghost():  # zweiter Disconnect desselben Deltas (Doppelmeldung) in derselben Lücke
        s.room.emit("participant_disconnected", FakePart("voice-ai-1", kind=4))
    client.portal.call(ghost)
    ck.advance(br.VOICEBOT_LEFT_CONFIRM_S)
    client.portal.call(ghost)  # auch nach voicebot_left: kein zweites
    ck.advance(60)
    assert _next(client, h)["type"] == "voicebot_left"
    _nothing(client, h)
    client.post("/api/bridge/leave", headers=h)


def test_human_events_unaffected(client, clock):  # noqa: F811
    h, s, ck = _setup(client, clock)
    human = s.room.remote_participants["host-user"]
    client.portal.call(_drop(s, "voice-ai-1"))
    client.portal.call(_drop(s, "host-user"))
    ck.advance(br.VOICEBOT_LEFT_CONFIRM_S)
    first, second = _next(client, h), _next(client, h)  # 22.10.: voicebot_left nach Neuprüfung
    assert {first["type"], second["type"]} == {"voicebot_left", "human_left"}
    left = first if first["type"] == "human_left" else second
    assert left["humans_present"] == 0
    client.portal.call(_add(s, human))
    assert _next(client, h)["type"] == "human_rejoined"  # Mensch zurück: kein voicebot_back
    client.portal.call(_add(s, FakePart("agent-AJ_new", kind=4)))
    back = _next(client, h)
    assert back["type"] == "voicebot_back" and back["humans_present"] == 1  # Delta zählt nie als Mensch
    ck.advance(60)
    _nothing(client, h)
    client.post("/api/bridge/leave", headers=h)


def test_human_join_without_voicebot_gap_is_no_voicebot_back(client, clock):  # noqa: F811
    h, s, ck = _setup(client, clock)
    client.portal.call(_add(s, FakePart("agent-AJ_extra", kind=4)))  # weiterer Delta ohne Lücke
    client.portal.call(_add(s, FakePart("gast", kind=0)))
    ck.advance(60)
    _nothing(client, h)
    client.post("/api/bridge/leave", headers=h)


def test_mcp_next_returns_voicebot_events(live_server, monkeypatch):  # noqa: F811
    async def go():
        async with Client(f"{live_server}/mcp", mode="legacy") as c:
            h = (await _mcp_join(c))["session"]
            s = bridge.REGISTRY.get(h)
            ck = PresenceClock(s.loop)  # bridge_routes.time bleibt echt (MCP-next tickt damit)
            monkeypatch.setattr(s, "loop", ck)
            delta = s.room.remote_participants.pop("voice-ai-1")
            s.loop.call_soon_threadsafe(s.room.emit, "participant_disconnected", delta)
            ck.advance(br.VOICEBOT_LEFT_CONFIRM_S)
            left = _data(await c.call_tool("next", {"session": h, "timeout": WAIT}))
            new = FakePart("agent-AJ_new", kind=4)
            s.room.remote_participants[new.identity] = new
            s.loop.call_soon_threadsafe(s.room.emit, "participant_connected", new)
            back = _data(await c.call_tool("next", {"session": h, "timeout": WAIT}))
            await c.call_tool("leave", {"session": h})
            return left, back
    left, back = _run(go())
    assert left["type"] == "voicebot_left" and "say would not be heard" in left["text"]
    assert left["humans_present"] == 1
    assert back["type"] == "voicebot_back" and isinstance(back["seconds"], int) and back["seconds"] >= 0


def test_is_voicebot_kind_variants():
    class _Enum:
        value = 4

    for kind in (4, "4", "AGENT", "PARTICIPANT_KIND_AGENT", _Enum()):
        assert _is_voicebot(FakePart("x", kind=kind)), kind
    for kind in (0, None, "STANDARD", 1):
        assert not _is_voicebot(FakePart("x", kind=kind)), kind


# Vorfall 22.10.2026 13:28 UTC (orbit-prime-brisk-57DM): Deploy-Handover, der neue Delta war
# laut Worker-Log 13:27:58 im Raum und sprach weiter, der Router meldete trotzdem voicebot_left
# und nie voicebot_back. Zwei Lücken: voicebot_left kam sofort beim Disconnect (ohne
# Neuprüfung), voicebot_back hing allein am participant_connected-Ereignis.

def test_handover_new_delta_within_confirm_window_sends_nothing(client, clock, monkeypatch):  # noqa: F811
    monkeypatch.setattr(br, "VOICEBOT_LEFT_CONFIRM_S", 3.0)  # Betriebswert
    h, s, ck = _setup(client, clock)
    client.portal.call(_drop(s, "voice-ai-1"))  # alter Delta weg, neuer noch nicht gemeldet
    ck.advance(1.0)
    client.portal.call(_add(s, FakePart("agent-AJ_new", kind=4)))  # neuer kommt 1 s später
    ck.advance(60)  # Fenster weit vorbei
    _nothing(client, h)  # kein voicebot_left, kein voicebot_back
    assert "bot_left_at" not in s.presence
    client.post("/api/bridge/leave", headers=h)


def test_voicebot_left_waits_for_confirm_window(client, clock, monkeypatch):  # noqa: F811
    monkeypatch.setattr(br, "VOICEBOT_LEFT_CONFIRM_S", 3.0)  # Betriebswert
    h, s, ck = _setup(client, clock)
    client.portal.call(_drop(s, "voice-ai-1"))
    ck.advance(2.9)
    _nothing(client, h)  # noch in der Neuprüfung
    assert "bot_pending" in s.presence and "bot_left_at" not in s.presence
    ck.advance(0.2)
    left = _next(client, h)  # Positivkontrolle: ohne neuen Delta kommt es nach dem Fenster doch
    assert left["type"] == "voicebot_left"
    client.post("/api/bridge/leave", headers=h)


def test_voicebot_back_without_connect_event(client, clock):  # noqa: F811
    """Neuer Delta sitzt im Raum, das participant_connected kam aber nicht (oder vor dem
    Disconnect des alten): voicebot_back kommt trotzdem, aktiv aus der Teilnehmerliste."""
    h, s, ck = _setup(client, clock)
    client.portal.call(_drop(s, "voice-ai-1"))
    ck.advance(br.VOICEBOT_LEFT_CONFIRM_S)
    assert _next(client, h)["type"] == "voicebot_left"

    def silent_join():
        s.room.remote_participants["agent-AJ_new"] = FakePart("agent-AJ_new", kind=4)
    client.portal.call(silent_join)
    _nothing(client, h)  # noch kein Wächter-Takt
    ck.advance(br.VOICEBOT_WATCH_S)
    back = _next(client, h)
    assert back["type"] == "voicebot_back" and isinstance(back["seconds"], int)
    assert "bot_left_at" not in s.presence
    ck.advance(60)
    _nothing(client, h)  # genau einmal
    client.post("/api/bridge/leave", headers=h)


def test_no_voicebot_left_after_session_ended_during_confirm(client, clock, monkeypatch):  # noqa: F811
    h, s, ck = _setup(client, clock)
    seen: list[str] = []
    put = s.events.put_nowait

    def spy(ev):
        seen.append(ev.get("type"))
        return put(ev)
    monkeypatch.setattr(s.events, "put_nowait", spy)
    client.portal.call(_drop(s, "voice-ai-1"))
    assert ck.pending() == 1  # Neuprüfung läuft
    client.post("/api/bridge/leave", headers=h)
    ck.advance(60)  # Neuprüfung feuert nach dem Ende der Session
    assert ck.pending() == 0
    assert "voicebot_left" not in seen
