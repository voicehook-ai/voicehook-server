"""Satz nachholen nach dem Handover (Karte 135, Vorfall 22.10.2026 13:27:58 orbit-prime-brisk-57DM).

Ein Deploy stoppte den Worker hart, während Delta eine operator.say sprach: der neue Delta saß
im Raum, die Aussage war mitten im Satz abgerissen und kam nie wieder. Jetzt sichert der
sprechende Delta die laufende say (seq, Text, Besitzer, gesprochene Zeichen bis zum letzten
Satzanfang) in callstate ("say_inflight"); der übernehmende Delta liest sie, sobald der alte weg
ist, und spricht sie ab dem Anfang des abgebrochenen Satzes nach (relay.resume_rest), nie als
Fragment. Kein Inhalt im Log.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent import sayresume
from agent.sayresume import Inflight, arm, resume_from
from agent.tests.test_say_no_audio import FakeOut, _audio, _frame
from agent.tests.test_say_queue import QUIET, _build, _pkt, _status

S1 = "Der Fix ist gebaut und getestet."                       # 32 Zeichen
S2 = "Alle Sessions formulieren ihre offenen Einträge jetzt in ganzen Sätzen um."
S3 = "Danach geht der Pull Request raus."
TEXT = f"{S1} {S2} {S3}"
FRAGMENT = "ihre offenen Einträge jetzt in ganzen Sätzen um."


class _Store:
    def __init__(self) -> None:
        self.puts: list = []

    def put(self, snap) -> None:  # noqa: ANN001
        self.puts.append(snap)

    @property
    def last(self):  # noqa: ANN201
        return self.puts[-1] if self.puts else None


# ── 1. Fortschritt: konservativ, nur Satzanfänge ─────────────────────────────────────
def test_progress_snaps_to_sentence_start():
    st, clock = _Store(), [1000.0]
    t = Inflight(st.put, wall=lambda: clock[0])
    t.start(7, "claude-1", TEXT)
    assert st.last == {"seq": 7, "owner": "claude-1", "text": TEXT, "spoken": 0, "at": 1000.0}
    t.audio(1.0)                                   # mitten in Satz 1: kein neuer Satzanfang
    assert len(st.puts) == 1
    t.audio(4.0)                                   # 5 s * Rate liegt in Satz 2 -> Satzanfang von S2
    assert st.last["spoken"] == len(S1) + 1
    assert TEXT[st.last["spoken"]:].startswith(S2)
    t.done()
    assert st.last is None


def test_rate_is_conservative():
    # lieber einen gehörten Satz doppelt als einen ungehörten verlieren: Rate unter der
    # Sprechrate, die relay für die Notbremse schätzt (~14 Zeichen/s)
    from agent.relay import say_speech_s

    assert len(TEXT) / say_speech_s(TEXT) > sayresume.CHARS_PER_S
    # Positivkontrolle: bei 2,5 s ist S1 (32 Zeichen) noch nicht sicher gehört
    assert sayresume.spoken_estimate(TEXT, 2.5) < len(S1)


def test_no_writes_without_start_and_after_done():
    st = _Store()
    t = Inflight(st.put, wall=lambda: 0.0)
    t.audio(10.0)
    t.done()
    assert st.puts == []                           # nichts lief: nichts schreiben


# ── 2. Nachholen: ab Satzanfang, nie Fragment, nie Veraltetes ────────────────────────
def test_resume_from_sentence_start_never_fragment():
    snap = {"seq": 7, "owner": "claude-1", "text": TEXT, "spoken": len(S1) + 1, "at": 1000.0}
    got = resume_from(snap, now=1010.0)
    assert got == (f"{S2} {S3}", 7, "claude-1")
    assert not got[0].startswith(FRAGMENT)


def test_resume_mid_sentence_offset_goes_back_to_sentence_start():
    # alter Stand mit Zeichen mitten im Satz (z. B. aus einer anderen Quelle): trotzdem Satzanfang
    mid = TEXT.index(FRAGMENT)
    got = resume_from({"seq": 1, "owner": None, "text": TEXT, "spoken": mid, "at": 5.0}, now=6.0)
    assert got is not None and got[0] == f"{S2} {S3}"


@pytest.mark.parametrize("snap", [
    None, {}, {"text": "", "spoken": 0, "at": 1.0}, {"text": TEXT, "spoken": len(TEXT), "at": 1.0},
    {"text": TEXT, "spoken": "x", "at": 1.0}, {"text": TEXT, "spoken": 0},
    "kaputt",
])
def test_resume_nothing_for_empty_or_bad(snap):
    assert resume_from(snap, now=2.0) is None


def test_resume_nothing_when_stale():
    snap = {"seq": 1, "owner": None, "text": TEXT, "spoken": 0, "at": 0.0}
    assert resume_from(snap, now=sayresume.MAX_AGE_S + 1) is None
    assert resume_from(snap, now=sayresume.MAX_AGE_S - 1) is not None   # Positivkontrolle


# ── 3. relay: laufende say wird gesichert, Fortschritt aus dem Audio-Ausgang ─────────
@pytest.mark.asyncio
async def test_relay_tracks_running_say_and_clears_when_done():
    session, _agent, _room, h = _build(live=False)
    session.output = SimpleNamespace(audio=FakeOut())
    st = _Store()
    h.set_say_tracker(Inflight(st.put, wall=lambda: 50.0))
    await h.on_say(_pkt({"text": TEXT, "seq": 3}))
    assert st.last["seq"] == 3 and st.last["text"] == TEXT and st.last["spoken"] == 0
    hd = session.handles[0]
    _audio(session, hd)
    for _ in range(50):                                 # 5 s hörbar
        await session.output.audio.capture_frame(_frame(loud=True, dur=0.1))
    assert TEXT[st.last["spoken"]:].startswith(S2)
    hd.finish()
    await asyncio.sleep(0)
    assert st.last is None                              # fertig gesprochen: nichts nachzuholen


@pytest.mark.asyncio
async def test_relay_without_tracker_unchanged():
    session, _agent, room, h = _build(live=False)
    await h.on_say(_pkt({"text": TEXT, "seq": 3}))
    session.handles[0].finish()
    await asyncio.sleep(0)
    assert _status(room) == [(3, "queued"), (3, "speaking"), (3, "spoken")]


@pytest.mark.asyncio
async def test_relay_resume_say_speaks_rest_with_old_seq():
    session, _agent, room, h = _build(live=False)
    h.resume_say(f"{S2} {S3}", 9, "claude-1")
    await asyncio.sleep(QUIET * 3)
    assert session.said == [f"{S2} {S3}"]
    session.handles[0].finish()
    await asyncio.sleep(0)
    assert _status(room) == [(9, "queued"), (9, "speaking"), (9, "spoken")]


# ── 4. Übernahme: erst nachholen, wenn der alte Delta weg ist ────────────────────────
class _Room:
    def __init__(self, agents: list[str]) -> None:
        self.remote_participants = {a: SimpleNamespace(identity=a, kind=4) for a in agents}
        self.cbs: dict = {}

    def on(self, ev: str, cb) -> None:  # noqa: ANN001
        self.cbs.setdefault(ev, []).append(cb)

    def leave(self, ident: str) -> None:
        p = self.remote_participants.pop(ident)
        for cb in self.cbs.get("participant_disconnected", []):
            cb(p)


SNAP = {"seq": 4, "owner": "claude-1", "text": TEXT, "spoken": len(S1) + 1, "at": 100.0}


def test_arm_resumes_at_once_when_no_old_delta():
    said, enabled = [], []
    arm(_Room([]), "", load=lambda: SNAP, resume=lambda *a: said.append(a),
        enable=lambda: enabled.append(1), now=lambda: 110.0)
    assert said == [(f"{S2} {S3}", 4, "claude-1")] and enabled == [1]


def test_arm_waits_for_the_old_delta_to_leave():
    room, said, enabled, loads = _Room(["agent-old"]), [], [], []

    def load():  # noqa: ANN202
        loads.append(1)
        return SNAP
    arm(room, "agent-old", load=load, resume=lambda *a: said.append(a),
        enable=lambda: enabled.append(1), now=lambda: 110.0)
    assert said == [] and enabled == [] and loads == []   # alter Delta spricht evtl. noch
    room.leave("agent-old")
    assert said == [(f"{S2} {S3}", 4, "claude-1")] and enabled == [1]
    room.cbs["participant_disconnected"][0](SimpleNamespace(identity="agent-old", kind=4))
    assert len(said) == 1                                  # nur einmal


def test_arm_nothing_to_resume_still_enables_tracking():
    said, enabled = [], []
    arm(_Room([]), "", load=lambda: None, resume=lambda *a: said.append(a),
        enable=lambda: enabled.append(1), now=lambda: 0.0)
    assert said == [] and enabled == [1]


# ── 5. Ende zu Ende: alter Delta stirbt mitten in Satz 2, neuer holt Satz 2 ganz nach ─
@pytest.mark.asyncio
async def test_handover_old_delta_killed_new_delta_repeats_from_sentence_start(tmp_path, monkeypatch):
    from agent import callstate
    from agent import worker as worker_mod

    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("VH_BRIDGE_PERSIST", "1")
    name = "orbit-prime-brisk-57DM"

    # alter Delta (Slot, der gleich hart gestoppt wird): spricht, 5 s Audio = mitten in Satz 2
    s_old, _a, room_old, h_old = _build(live=False)
    room_old.name, room_old.remote_participants = name, {}
    s_old.output = SimpleNamespace(audio=FakeOut())
    savers_old: dict = {}
    worker_mod._arm_say_resume(room_old, "", h_old, savers_old, False)
    await h_old.on_say(_pkt({"text": TEXT, "seq": 12}))
    _audio(s_old, s_old.handles[0])
    for _ in range(50):
        await s_old.output.audio.capture_frame(_frame(loud=True, dur=0.1))
    await savers_old[sayresume.PART].drain()
    # SIGKILL: kein done, kein Flush mehr. Der neue Delta kam vorher (takeover), alter noch im Raum.
    s_new, _b, room_new, h_new = _build(live=False)
    room_new.name = name
    room = _Room(["agent-old"])
    room.name = name
    room_new.remote_participants = room.remote_participants
    room_new.on = room.on
    savers_new: dict = {}
    worker_mod._arm_say_resume(room_new, "agent-old", h_new, savers_new, False)
    await asyncio.sleep(QUIET * 3)
    assert s_new.said == []                          # alter Delta noch da: nichts doppelt
    room.leave("agent-old")
    await asyncio.sleep(QUIET * 3)
    assert s_new.said == [f"{S2} {S3}"]              # ab Satzanfang von S2, nie das Fragment
    await savers_new[sayresume.PART].drain()
    snap = callstate.load(name, sayresume.PART)       # neuer Delta sichert jetzt selbst
    assert snap["seq"] == 12 and snap["text"] == f"{S2} {S3}" and snap["spoken"] == 0


@pytest.mark.asyncio
async def test_handover_live_mode_does_nothing(tmp_path, monkeypatch):
    from agent import worker as worker_mod

    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    _s, _a, room, h = _build(live=True)
    savers: dict = {}
    worker_mod._arm_say_resume(room, "", h, savers, True)
    assert savers == {}
