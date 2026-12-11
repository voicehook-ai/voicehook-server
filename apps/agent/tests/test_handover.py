"""Deploy-Hard-Stop behält Delta (Vorfall 19.10.2026 cobalt-bold-drift-5Z7D).

Nach dem SIGKILL der draining Farbe kam nie ein neuer Delta: LiveKit führte den Job des toten
Workers weiter als JS_RUNNING, _dispatch_plan hielt ihn für lebend, der Redispatch-Wächter
loggte "-> voice-ai", ohne dass je ein CreateDispatch lief (LiveKit-Log: nur ListDispatch).
"""

from __future__ import annotations

import json
import logging
import time

import pytest

from agent import handover
from agent import server as srv
from agent.handover import (
    Target,
    after,
    before,
    find_targets,
    takeover_from_metadata,
    with_takeover,
)
from agent.redispatch import GRACE_S, Redispatcher

HUMAN = {"identity": "gast-ednirt", "kind": "STANDARD"}
OLD = {"identity": "agent-AJ_old", "kind": "AGENT"}
NEW = {"identity": "agent-AJ_new", "kind": "AGENT"}
NOW = 2_000_000_000 * 10**9


def _running(ident="agent-AJ_old", age_s=2280.0, worker="AW_old", now_ns=NOW):
    t = str(now_ns - int(age_s * 1e9))
    return {"id": ident.removeprefix("agent-"), "state": {
        "status": "JS_RUNNING", "started_at": t, "updated_at": t, "ended_at": "0",
        "participant_identity": ident, "worker_id": worker}}


def _dispatch(jobs, name="voice-ai", age_s=2300.0, now_ns=NOW, meta=""):
    return {"id": f"AD_{name}", "agent_name": name, "metadata": meta,
            "state": {"created_at": str(now_ns - int(age_s * 1e9)), "jobs": jobs}}


# ----- Wurzel: toter JS_RUNNING-Job blockierte jeden neuen Dispatch -----------------------
def test_dispatch_plan_dead_running_job_is_stale_when_its_participant_is_gone():
    d = _dispatch([_running()])
    keep, stale = srv._dispatch_plan([d], "voice-ai", NOW, present={"gast-ednirt"})
    assert not keep and stale == ["AD_voice-ai"]


def test_dispatch_plan_running_job_with_participant_in_room_is_kept():
    keep, _ = srv._dispatch_plan([_dispatch([_running()])], "voice-ai", NOW,
                                 present={"gast-ednirt", "agent-AJ_old"})
    assert keep


def test_dispatch_plan_fresh_running_job_still_joining_is_kept():   # #47-Rennen bleibt zu
    keep, _ = srv._dispatch_plan([_dispatch([_running(age_s=5)], age_s=6)], "voice-ai", NOW,
                                 present={"gast-ednirt"})
    assert keep


def test_dispatch_plan_without_present_keeps_old_behaviour():
    assert srv._dispatch_plan([_dispatch([_running()])], "voice-ai", NOW)[0]


class _Resp:
    def __init__(self, b: bytes) -> None:
        self._b = b

    def read(self) -> bytes:
        return self._b


def _lk(monkeypatch, participants, dispatches):
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    monkeypatch.setenv("LIVEKIT_URL", "http://127.0.0.1:7880")
    calls: list[tuple[str, dict]] = []

    def fake(req, timeout=None):  # noqa: ANN001
        m = req.full_url.rsplit("/", 1)[-1]
        calls.append((m, json.loads(req.data or b"{}")))
        if m == "ListParticipants":
            return _Resp(json.dumps({"participants": participants}).encode())
        if m == "ListDispatch":
            return _Resp(json.dumps({"agent_dispatches": dispatches}).encode())
        return _Resp(b"{}")

    monkeypatch.setattr(srv.urllib.request, "urlopen", fake)
    return calls


def test_incident_replay_dispatch_now_recreates_after_hard_stop(monkeypatch):
    now = time.time_ns()
    calls = _lk(monkeypatch, [HUMAN], [_dispatch([_running(now_ns=now)], now_ns=now)])
    assert srv._dispatch_now("cobalt-bold-drift-5Z7D", "voice-ai") == "created"
    names = [m for m, _ in calls]
    assert names.index("DeleteDispatch") < names.index("CreateDispatch")


def test_dispatch_now_reports_kept_when_delta_present(monkeypatch):
    calls = _lk(monkeypatch, [HUMAN, OLD], [])
    assert srv._dispatch_now("r", "voice-ai") == "kept"
    assert "CreateDispatch" not in [m for m, _ in calls]


def test_redispatch_log_tells_the_dispatch_outcome(caplog):
    rd = Redispatcher(list_rooms=lambda: ["r"], list_participants=lambda r: [HUMAN],
                      dispatch=lambda r, a: "kept", mode_of=lambda r: "normal", clock=lambda: 100.0)
    rd.missing_since["r"] = 100.0 - GRACE_S
    with caplog.at_level(logging.INFO, logger="voicehook.redispatch"):
        rd.scan()
    assert "Versuch 1): kept" in caplog.text


# ----- Make-before-break --------------------------------------------------------------------
def test_takeover_metadata_keeps_live_voice():
    meta = with_takeover('{"live_voice":"Orus"}', "agent-AJ_old")
    assert json.loads(meta) == {"live_voice": "Orus", "vh_takeover": "agent-AJ_old"}
    assert takeover_from_metadata(meta) == "agent-AJ_old"
    assert takeover_from_metadata("") == "" and takeover_from_metadata("x{") == ""
    assert takeover_from_metadata(with_takeover("", "a")) == "a"


def test_worker_takeover_job_stays_beside_the_old_delta():
    from livekit import rtc

    from agent.worker import other_voice_agent

    class P:
        def __init__(self, identity, kind):
            self.identity, self.kind = identity, kind

    class R:
        local_participant = P("agent-AJ_new", rtc.ParticipantKind.PARTICIPANT_KIND_AGENT)
        remote_participants = {"a": P("agent-AJ_old", rtc.ParticipantKind.PARTICIPANT_KIND_AGENT)}

    assert other_voice_agent(R()) == "agent-AJ_old"                   # ohne Takeover: Doppel-Schutz
    assert other_voice_agent(R(), "agent-AJ_old") is None              # Takeover: bleibt
    assert other_voice_agent(R(), "agent-AJ_other") == "agent-AJ_old"  # fremder Delta: geht


def test_worker_ids_from_logs_only_the_units_main_pids():
    lines = [json.dumps({"message": "registered worker", "id": "AW_old", "pid": 10}),
             json.dumps({"message": "registered worker", "id": "AW_prev", "pid": 3}),
             "2026-10-19 14:39:42,383 livekit.agents INFO registered worker",
             json.dumps({"message": "registered worker", "id": "AW_live", "pid": 11})]
    assert handover.worker_ids_from_logs(lines, {10, 11}) == {"AW_old", "AW_live"}


class _LK:
    """Fake-LiveKit: CreateDispatch lässt (nach `join_after` Abfragen) einen Delta beitreten."""

    def __init__(self, rooms: dict[str, list[dict]], dispatches: dict[str, list[dict]], join_after=1,
                 reject_first=0):
        self.r, self.d, self.join_after, self.log, self.pending = rooms, dispatches, join_after, [], {}
        self.reject, self.n = reject_first, 0

    def rooms(self):
        return list(self.r)

    def participants(self, room):
        n = self.pending.get(room)
        if n is not None:
            if n <= 1:
                self.r[room].append(dict(NEW))
                self.pending.pop(room)
            else:
                self.pending[room] = n - 1
        return list(self.r[room])

    def dispatches(self, room):
        return list(self.d.get(room, []))

    def create_dispatch(self, room, agent, metadata):
        self.log.append(("create", room, agent, metadata))
        self.n += 1
        did = f"AD_new{self.n}"
        self.d.setdefault(room, []).append({"id": did, "agent_name": agent, "state": {"jobs": []}})
        if self.reject:
            self.reject -= 1          # Worker voll: Dispatch bleibt ohne Job
        elif self.join_after:
            self.pending[room] = self.join_after
        return did

    def delete_dispatch(self, room, did):
        self.log.append(("delete", room, did))
        self.d[room] = [x for x in self.d.get(room, []) if x.get("id") != did]

    def remove_participant(self, room, identity):
        self.log.append(("remove", room, identity))
        self.r[room] = [p for p in self.r[room] if p.get("identity") != identity]


def _clock():
    t = [0.0]
    return (lambda: t[0]), (lambda s: t.__setitem__(0, t[0] + s))


def test_find_targets_only_jobs_of_the_draining_color():
    lk = _LK({"a": [HUMAN, OLD], "b": [HUMAN, {"identity": "agent-AJ_blue", "kind": "AGENT"}]},
             {"a": [_dispatch([_running()], meta='{"live_voice":"Orus"}', name="voice-ai-live")],
              "b": [_dispatch([_running("agent-AJ_blue", worker="AW_active")])]})
    ts = find_targets(lk, {"AW_old"}, {"AW_active"})
    assert [(t.room, t.identity, t.agent, t.metadata) for t in ts] == [
        ("a", "agent-AJ_old", "voice-ai-live", '{"live_voice":"Orus"}')]
    # alte IDs unbekannt (Log weg): alles, was nicht auf der aktiven Farbe läuft
    assert [t.room for t in find_targets(lk, set(), {"AW_active"})] == ["a"]
    assert find_targets(lk, set(), set()) == []                       # nichts bekannt: nichts anfassen


def test_before_dispatches_takeover_and_waits_for_the_new_delta():
    lk = _LK({"a": [HUMAN, OLD]}, {}, join_after=3)
    clock, sleep = _clock()
    ok = before(lk, [Target("a", "agent-AJ_old", "voice-ai", "", "AD_x")], 15, clock=clock, sleep=sleep)
    assert ok == {"a": True}
    assert lk.log == [("create", "a", "voice-ai", '{"vh_takeover":"agent-AJ_old"}')]
    assert clock() < 15                                              # nicht die volle Frist


def test_before_gives_up_after_the_wait():
    lk = _LK({"a": [HUMAN, OLD]}, {}, join_after=0)                     # Delta kommt nie
    clock, sleep = _clock()
    assert before(lk, [Target("a", "agent-AJ_old", "voice-ai", "", "")], 5, clock=clock, sleep=sleep) == {"a": False}
    assert 5 <= clock() < 6


def test_before_retries_a_dispatch_that_got_no_worker():
    # e2e 19.10.: zwei Takeovers im selben Moment, der aktive Worker (1 Idle-Prozess) lehnt den 2.
    lk = _LK({"a": [HUMAN, OLD]}, {}, join_after=1, reject_first=1)
    clock, sleep = _clock()
    ok = before(lk, [Target("a", "agent-AJ_old", "voice-ai", "", "")], 15, clock=clock, sleep=sleep)
    assert ok == {"a": True}
    assert [e[0] for e in lk.log] == ["create", "delete", "create"] and 4 <= clock() < 6


def test_before_handles_rooms_one_after_another():
    lk = _LK({"a": [HUMAN, OLD], "b": [HUMAN, dict(OLD, identity="agent-AJ_old2")]}, {}, join_after=2)
    clock, sleep = _clock()
    ok = before(lk, [Target("a", "agent-AJ_old", "voice-ai", "", ""),
                     Target("b", "agent-AJ_old2", "voice-ai", "", "")], 15, clock=clock, sleep=sleep)
    assert ok == {"a": True, "b": True} and [e[1] for e in lk.log if e[0] == "create"] == ["a", "b"]


def test_after_removes_ghost_and_redispatches_room_without_delta():
    lk = _LK({"a": [HUMAN, OLD], "gone": [OLD]}, {"a": [_dispatch([_running()])]}, join_after=2)
    clock, sleep = _clock()
    ok = after(lk, [Target("a", "agent-AJ_old", "voice-ai", "", "AD_voice-ai"),
                    Target("gone", "agent-AJ_old", "voice-ai", "", "")], 20, clock=clock, sleep=sleep)
    assert ("remove", "a", "agent-AJ_old") in lk.log and ("remove", "gone", "agent-AJ_old") in lk.log
    assert ("delete", "a", "AD_voice-ai") in lk.log and ("create", "a", "voice-ai", "") in lk.log
    assert not any(e[0] == "create" and e[1] == "gone" for e in lk.log)   # kein Mensch: nicht besetzen
    assert ok == {"a": True} and clock() < 20                           # Delta zurück binnen Frist


def test_after_leaves_rooms_alone_where_the_takeover_delta_sits():
    lk = _LK({"a": [HUMAN, OLD, NEW]}, {"a": [_dispatch([_running()])]})
    clock, sleep = _clock()
    assert after(lk, [Target("a", "agent-AJ_old", "voice-ai", "", "")], 20, clock=clock, sleep=sleep) == {}
    assert lk.log == [("remove", "a", "agent-AJ_old")]


def test_main_never_fails_the_deploy(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICEHOOK_ROOT", str(tmp_path))
    monkeypatch.setattr(handover, "LiveKit", lambda: (_ for _ in ()).throw(RuntimeError("no lk")))
    assert handover.main(["before", "blue", "--state", str(tmp_path / "s.json")]) == 0
    assert handover.main(["after", "blue", "--state", str(tmp_path / "missing.json")]) == 0


# ----- Slot-Pool (Karte 135): bis zu 4 Slots, aktiver Slot aus .color ------------------
def test_active_slot_from_color_file(tmp_path):
    (tmp_path / ".color").write_text("violet\n")
    assert handover.active_slot(str(tmp_path), "green") == "violet"
    assert handover.active_slot(str(tmp_path), "violet") == ""         # derselbe Slot: keiner
    (tmp_path / ".color").write_text("../x\n")
    assert handover.active_slot(str(tmp_path), "green") == ""          # nie ungeprüft
    assert handover.active_slot(str(tmp_path / "nope"), "green") == ""


def test_main_takes_any_slot_and_targets_the_active_one(tmp_path, monkeypatch):
    # Vorher: choices=("blue", "green"), "amber" brach ab, aktive Farbe war immer "die andere".
    (tmp_path / ".color").write_text("violet\n")
    monkeypatch.setenv("VOICEHOOK_ROOT", str(tmp_path))
    asked: list[str] = []
    monkeypatch.setattr(handover, "color_worker_ids",
                        lambda c, **_kw: asked.append(c) or {f"AW_{c}"})
    seen: dict = {}
    monkeypatch.setattr(handover, "find_targets",
                        lambda lk, old, act: seen.update(old=old, act=act) or [])
    monkeypatch.setattr(handover, "LiveKit", lambda: object())
    st = tmp_path / "s.json"
    assert handover.main(["before", "amber", "--state", str(st)]) == 0
    assert seen == {"old": {"AW_amber"}, "act": {"AW_violet"}}
    assert sorted(asked) == ["amber", "violet"]
    assert st.read_text() == "[]"


def test_main_rejects_bad_slot_names(tmp_path):
    with pytest.raises(SystemExit):
        handover.main(["before", "../etc", "--state", str(tmp_path / "s.json")])
