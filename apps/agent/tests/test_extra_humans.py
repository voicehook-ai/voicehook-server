"""Zweiter Mensch im Call (Produktentscheidung 20.10.2026): RoomIO hört genau EINEN Menschen (worker.
follow_live_input), ein weiterer Mensch wurde weder transkribiert noch an die Agenten gegeben.
extrahumans.ExtraHumans transkribiert jeden weiteren hörbaren Browser-Menschen mit eigenem
STT-Strom: Mitschrift mit eigenem Sprecher-Label, Finals auch an die Agenten (next).
Telefon-Leg (call_me, dieselbe Person) und der verknüpfte Mensch werden nie doppelt
transkribiert. Namenlose Gäste bekommen "Gast 2", "Gast 3" ... statt alle "Gast"."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from livekit.agents import stt as lk_stt

from agent import extrahumans
from agent import lang as call_lang
from agent.extrahumans import ExtraHumans, extra_label


def _pub(muted=False, track=True):
    return SimpleNamespace(kind=1, muted=muted, track=object() if track else None, sid="TR")


def human(ident, name="", *, muted=False, kind=0, attrs=None, track=True):
    return SimpleNamespace(identity=ident, name=name, kind=kind, attributes=attrs or {},
                           track_publications={"TR": _pub(muted, track)})


class Room:
    def __init__(self, *ps):
        self.remote_participants = {p.identity: p for p in ps}


class FakeStream:
    def __init__(self, events):
        self._events = list(events)
        self.frames = 0

    def push_frame(self, _f):
        self.frames += 1

    def end_input(self):
        pass

    def __aiter__(self):
        async def gen():
            for ev in self._events:
                await asyncio.sleep(0)
                yield ev
            await asyncio.sleep(3600)
        return gen()

    async def aclose(self):
        pass


def _ev(text, final=True):
    t = lk_stt.SpeechEventType.FINAL_TRANSCRIPT if final else lk_stt.SpeechEventType.INTERIM_TRANSCRIPT
    return lk_stt.SpeechEvent(type=t, alternatives=[lk_stt.SpeechData(language="de", text=text)])


class FakeSTT:
    def __init__(self, events):
        self.events = events
        self.streams: list[FakeStream] = []

    def stream(self):
        s = FakeStream(self.events)
        self.streams.append(s)
        return s

    def on(self, *_a):
        pass


async def _no_audio(_track):
    if False:
        yield None
    await asyncio.sleep(3600)


def _hub(events, out, linked="host"):
    stt_obj = FakeSTT(events)
    hub = ExtraHumans(stt_factory=lambda: stt_obj, on_text=lambda *a: out.append(a),
                      audio_frames=_no_audio, linked=lambda: linked)
    return hub, stt_obj


def test_is_human_filter_skips_linked_phone_muted_and_agents():
    room = Room(human("host", "Inhaber"), human("gast-2"),
                human("phone-1", kind=extrahumans.SIP_KIND),
                human("gast-3", muted=True),
                human("claude-bridge-1a2b", attrs={"vh.role": "agent"}),
                human("voice-ai-1", kind=4))
    assert extrahumans.targets(room, linked="host") == ["gast-2"]


async def test_second_human_transcribed_with_label_final_and_interim():
    out: list = []
    hub, stt_obj = _hub([_ev("hallo", final=False), _ev("Hallo zusammen.")], out)
    room = Room(human("host", "Inhaber"), human("gast-2", "Anna"))
    hub.sync(room)
    await asyncio.sleep(0.05)
    assert hub.active() == ["gast-2"]
    assert out == [("gast-2", "hallo", False), ("gast-2", "Hallo zusammen.", True)]
    await hub.aclose()
    assert hub.active() == []


async def test_stops_when_human_leaves_or_becomes_linked():
    out: list = []
    hub, _ = _hub([], out)
    room = Room(human("host", "Inhaber"), human("gast-2"))
    hub.sync(room)
    assert hub.active() == ["gast-2"]
    del room.remote_participants["gast-2"]
    hub.sync(room)
    await asyncio.sleep(0)
    assert hub.active() == []
    await hub.aclose()


async def test_off_switch(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_EXTRA_HUMAN_STT", "0")
    out: list = []
    hub, _ = _hub([], out)
    hub.sync(Room(human("host", "Inhaber"), human("gast-2")))
    assert hub.active() == []


def test_labels_nameless_guests_numbered(monkeypatch):
    monkeypatch.setattr(call_lang, "is_en", lambda: False)
    room = Room(human("host"), human("gast-2"), human("gast-3", "Anna"), human("gast-4"))
    assert extra_label(room, "gast-3") == "Anna"
    assert extra_label(room, "gast-2") == "Gast 2"
    assert extra_label(room, "gast-4") == "Gast 4"
    monkeypatch.setattr(call_lang, "is_en", lambda: True)
    assert extra_label(room, "gast-2") == "Guest 2"


def test_segment_ids_stable_until_final():
    seg = extrahumans.Segments(clock=lambda: 100.0)
    a = seg.next("gast-2", final=False)
    b = seg.next("gast-2", final=True)
    c = seg.next("gast-2", final=True)
    assert a["id"] == b["id"] != c["id"] and a["t"] == 100.0
    assert seg.next("gast-3", final=True)["id"] != c["id"]


def test_human_token_name_param_for_guest(monkeypatch):
    """GET /api/token (Mensch per Einladung): `name` wird der LiveKit-Name, wenn das Konto
    keinen hat (Gäste mit eigenem Label); bereinigt, zu lang -> gekürzt."""
    from agent import server as srv

    seen = {}
    monkeypatch.setattr(srv, "verify_invite", lambda inv, room: SimpleNamespace(valid=True, kind="std", role=""))
    monkeypatch.setattr(srv, "_adopt_operator_room", lambda room: None)
    monkeypatch.setattr(srv, "_human_name", lambda req: None)
    monkeypatch.setattr(srv, "_issue", lambda room, ident, ttl, **kw: seen.update(kw) or "tok")
    srv._mint("r1", "gast-x", "inv", 3600, request=None, guest_name="  Anna  ")
    assert seen["name"] == "Anna"
    srv._mint("r1", "gast-x", "inv", 3600, request=None, guest_name="")
    assert seen["name"] is None
    monkeypatch.setattr(srv, "_human_name", lambda req: "Inhaber")
    srv._mint("r1", "gast-x", "inv", 3600, request=None, guest_name="Anna")
    assert seen["name"] == "Inhaber"                     # Konto-Name gewinnt
