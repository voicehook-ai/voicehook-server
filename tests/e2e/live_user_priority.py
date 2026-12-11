"""Live-Modus: der Nutzer-Turn hat immer Vorrang (fix/live-user-priority, Produktentscheidung 06.10.2026).

Echt: livekit-server --dev, der Live-Worker aus `--repo` (VOICEHOOK_PIPELINE=live, echtes
Gemini Live), Nutzer-Stimme aus vorab erzeugten Google-TTS-Stücken (Cache wie fragments_call).
Nachgestellt: "Nutzer" (inhaber-e2e) und "Operator" (claude-e2e, vh.role=agent).

Szenarien (ein Call, nacheinander):
  S1 say_mid_user: Nutzer stellt eine Frage in Stücken, 0,8 s nach Beginn kommt ein
     operator.say. Gemessen: startet die Wiedergabe der say erst nach dem Nutzer-Turn
     (transcript.live phase=start bzw. Audio des Workers), antwortet Delta zuerst auf IHN
     (Antwort mit "Paris" vor der say).
  S2 barge_in_say: lange say läuft, 2,5 s nach Audiobeginn spricht der Nutzer. Gemessen:
     Nutzer-Audiobeginn -> Ende des Worker-Audios (Energie), say_status interrupted, kein
     Nachsprechen, Delta antwortet auf die Frage danach ("Rom").
  S3 barge_in_delta: Deltas eigene lange Antwort, Nutzer spricht nach 2,5 s. Gleiche Messung.
Zusätzlich je Nutzer-Turn: Latenz Sprechbeginn -> erstes Nutzer-Transkript (transcript.live
interim, neu; sonst transcript final) und die Segment-IDs (transcript + lk.transcription).

Credentials nur aus der Env (nie ausgegeben): GOOGLE_API_KEY (Live-Worker),
VH_E2E_GCP_SA_B64 nur, falls Stücke fehlen (TTS einmalig, Cache).

  # GOOGLE_API_KEY (und ggf. VH_E2E_GCP_SA_B64) vorher in der Env setzen
  env LIVEKIT_SERVER=/pfad/livekit-server .venv/bin/python tests/e2e/live_user_priority.py \\
      --repo . --label neu --out /tmp/lup-neu
  # Positivkontrolle: --repo <worktree auf origin/main> --label alt
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from livekit import api, rtc

sys.path.insert(0, str(Path(__file__).parent))
import fragments_call as fc  # noqa: E402

CAP_S = 200  # harte Obergrenze (Kosten)

S1_USER = ["Sag mal,", "was ist eigentlich", "die Hauptstadt", "von Frankreich?"]
S1_SAY = "Der Deploy ist fertig, alle Tests sind grün."
S2_SAY = ("Ich erkläre kurz den Stand. Der Login-Bug ist gefixt, der Pull Request ist offen, "
          "die Tests laufen gerade durch, danach deploye ich auf die Testbox, prüfe dort die "
          "Anmeldung mit zwei Konten und melde mich dann wieder bei dir mit dem Ergebnis.")
S2_USER = ["Moment,", "warte mal kurz.", "Was ist", "die Hauptstadt", "von Italien?"]
S3_USER = ["Zähl bitte langsam", "von eins bis zwanzig."]
S3_CUT = ["Moment,", "warte mal kurz."]
# S4 (b): Nutzer sagt etwas, worauf Delta laut Persona schweigt; say kommt mitten hinein
S4_USER = ["Okay.", "Ich überleg kurz."]
S4_SAY = "Der Pull Request ist offen und wartet auf deine Freigabe."
PERSONA = ("Du bist die Stimme von Claude. Sagt dein Gegenüber nur Okay oder Ich überleg kurz, "
           "dann antwortest du gar nicht und bleibst still. Fragen beantwortest du kurz.")


def ensure(cache: Path) -> None:
    texts = [*S1_USER, *S2_USER, *S3_USER, *S3_CUT, *S4_USER]
    orig = fc.frag_texts
    fc.frag_texts = lambda: texts  # gleiche TTS-Stimme/Caching wie fragments_call
    try:
        if any(not fc.frag_path(cache, t).exists() for t in texts):
            fc.ensure_fragments(cache)
    finally:
        fc.frag_texts = orig


def start_worker(repo: Path, out: Path) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if k != "VH_E2E_GCP_SA_B64"}
    env.update({
        "PYTHONPATH": str(repo / "apps"), "LIVEKIT_URL": fc.URL, "LIVEKIT_API_KEY": fc.KEY,
        "LIVEKIT_API_SECRET": fc.SECRET, "VOICEHOOK_HTTP_DISABLED": "1",
        "VOICEHOOK_STATE_DIR": str(out / "state"), "VH_FREE_EUR_PER_DAY": "0",
        "VH_MAX_CALL_SECONDS": str(CAP_S), "VH_IDLE_NO_HUMAN_SECONDS": "20",
        "VH_WORKER_LOAD_THRESHOLD": "0.99", "VH_WORKER_IDLE_PROCS": "1", "VH_DRAIN_TIMEOUT": "5",
        "VOICEHOOK_AGENT_NAME": "voice-ai", "VOICEHOOK_PIPELINE": "live",
    })
    (out / "state").mkdir(parents=True, exist_ok=True)
    log = open(out / "worker.log", "w")  # noqa: SIM115
    return subprocess.Popen([sys.executable, "-m", "agent", "start"], cwd=repo / "apps", env=env,
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)


class Probe(fc.Call):
    def __init__(self, cache: Path) -> None:
        super().__init__(cache, "standard")
        self.user_tr: list[dict] = []   # {t, id, text, final, via}
        self.agent_tr: list[dict] = []  # transcript role agent/operator
        self.lk_segments: list[dict] = []
        self.wall0 = time.time() - (fc.now() - self.t0)  # Call-Zeit t -> Wanduhr

    def on_data(self, pkt: rtc.DataPacket) -> None:
        super().on_data(pkt)
        try:
            d = json.loads(pkt.data.decode())
        except ValueError:
            return
        if pkt.topic == "transcript":
            row = {"t": self.t(), "role": d.get("role"), "id": d.get("id"), "text": d.get("text")}
            if d.get("role") == "user":
                if d.get("final") is not False:
                    self.user_tr.append({**row, "final": True, "via": "transcript"})
            else:
                self.agent_tr.append(row)
        elif pkt.topic == "transcript.live" and d.get("role") == "user":
            self.user_tr.append({"t": self.t(), "id": d.get("id"), "text": d.get("text"),
                                 "final": d.get("phase") == "final", "via": "transcript.live"})

    async def on_lk_text(self, reader, ident: str) -> None:  # noqa: ANN001
        a = reader.info.attributes or {}
        text = await reader.read_all()
        self.lk_segments.append({"t": self.t(), "from": ident, "seg": a.get("lk.segment_id"),
                                 "final": a.get("lk.transcription_final"),
                                 "track": a.get("lk.transcribed_track_id"), "text": text[:80]})

    async def user_turn(self, frs: list[str], gap: float = 0.3, tag: str = "") -> tuple[float, float]:
        start = None
        for i, text in enumerate(frs):
            f = await self.speak(0, i, text)
            start = f["start"] if start is None else start
            if i < len(frs) - 1:
                await asyncio.sleep(gap)
        end = self.t()
        self.log("user_turn", tag=tag, start=start, end=end)
        return start, end

    async def wait_agent_done(self, max_s: float = 20, quiet: float = 1.5) -> None:
        end = fc.now() + max_s
        started = False
        while fc.now() < end:
            if self.agent_speaking(0.3):
                started = True
            elif started and not self.agent_speaking(quiet):
                return
            await asyncio.sleep(0.05)

    async def wait_agent_audio(self, after: float, max_s: float = 15) -> float | None:
        end = fc.now() + max_s
        while fc.now() < end:
            seg = next((s for s in self.agent_seg if s[0] >= after), None)
            if seg:
                return seg[0]
            await asyncio.sleep(0.02)
        return None

    def audio_stop_after(self, t: float) -> float | None:
        """Ende des Worker-Audios, das zum Zeitpunkt t lief (Energie-Segment)."""
        for s in self.agent_seg:
            if s[0] <= t <= s[1] + 0.4:
                return s[1]
        return None

    async def run_scenarios(self) -> dict:
        res: dict = {}
        # S1: say mitten im Nutzersatz
        self.log("S1")
        t_say = {}

        async def _say_soon() -> None:
            await asyncio.sleep(0.8)
            t_say["t"] = self.t()
            await self.say(S1_SAY, mode="append")
        task = asyncio.create_task(_say_soon())
        s1_start, s1_end = await self.user_turn(S1_USER, tag="S1")
        await task
        await self.wait_agent_done(25)
        await asyncio.sleep(6)
        await self.wait_agent_done(15)
        res["S1"] = {"user_start": s1_start, "user_end": s1_end, "say_sent": t_say.get("t"),
                     "seq": self.seq}
        await asyncio.sleep(2)
        # S4: Delta schweigt (Persona), say mitten im Nutzersatz -> Start nach Satzende?
        self.log("S4")

        async def _say4() -> None:
            await asyncio.sleep(0.4)
            t_say["t4"] = self.t()
            await self.say(S4_SAY, mode="append")
        task = asyncio.create_task(_say4())
        s4_start, s4_end = await self.user_turn(S4_USER, gap=0.6, tag="S4")
        await task
        seq4 = self.seq
        a4 = await self.wait_agent_audio(s4_end, 12)
        await self.wait_agent_done(15)
        await asyncio.sleep(3)
        res["S4"] = {"user_start": s4_start, "user_end": s4_end, "say_sent": t_say.get("t4"),
                     "seq": seq4, "first_audio_after_end_s": None if a4 is None else round(a4 - s4_end, 2)}
        # S2: lange say, Nutzer unterbricht
        self.log("S2")
        t0 = self.t()
        await self.say(S2_SAY, mode="append")
        seq2 = self.seq
        a0 = await self.wait_agent_audio(t0, 15)
        await asyncio.sleep(2.5)
        s2_start, s2_end = await self.user_turn(S2_USER, tag="S2")
        stop = self.audio_stop_after(s2_start)
        await self.wait_agent_done(20)
        await asyncio.sleep(3)
        res["S2"] = {"say_audio_start": a0, "user_start": s2_start, "user_end": s2_end,
                     "audio_stop": stop, "stop_latency_ms": None if stop is None or a0 is None
                     else round((stop - s2_start) * 1000), "seq": seq2}
        # S3: Deltas eigene Antwort, Nutzer unterbricht
        self.log("S3")
        _s, s3_end = await self.user_turn(S3_USER, tag="S3")
        a3 = await self.wait_agent_audio(s3_end, 15)
        stop3 = None
        if a3 is not None:
            await asyncio.sleep(1.0)
            c_start, _ce = await self.user_turn(S3_CUT, tag="S3cut")
            stop3 = self.audio_stop_after(c_start)
            res["S3"] = {"delta_audio_start": a3, "user_start": c_start, "audio_stop": stop3,
                         "stop_latency_ms": None if stop3 is None else round((stop3 - c_start) * 1000)}
        await self.wait_agent_done(15)
        await asyncio.sleep(2)
        return res


def say_calls(log: Path, wall0: float) -> list[float]:
    """Zeitpunkte (Call-Zeit t), an denen der Worker eine Operator-say an Gemini gab
    (Log-Zeile "[operator.say] (live)", Live hat kein transcript.live start)."""
    from datetime import datetime

    out = []
    for ln in log.read_text(errors="replace").splitlines():
        if ln.startswith("20") and "[operator.say] (live) " in ln and "Kontext" not in ln \
                and "schon in Deltas" not in ln:
            with contextlib.suppress(ValueError):
                ts = datetime.strptime(ln[:23], "%Y-%m-%d %H:%M:%S,%f").timestamp()
                out.append(round(ts - wall0, 3))
    return out


def analyse(d: dict, res: dict, log: Path) -> dict:
    out: dict = {}
    ev, says_l, agent_tr, user_tr = d["events"], d["says"], d["agent_tr"], d["user_tr"]
    says = {s["seq"]: s for s in says_l}
    calls = say_calls(log, d["wall0"])
    out["say_calls_t"] = calls
    # S1: Operator-say geht an Gemini erst nach dem Nutzer-Turn; Antwort auf Nutzer zuerst
    s1 = res.get("S1", {})
    first = next((t for t in calls if t >= (s1.get("say_sent") or 1e9) - 0.05), None)
    out["S1_say_to_gemini_after_user_end_s"] = (None if first is None
                                                else round(first - s1["user_end"], 2))
    out["S1_say_states"] = [x[1] for x in says.get(s1.get("seq"), {}).get("states", [])]
    paris = next((a for a in agent_tr if "paris" in (a["text"] or "").lower()), None)
    deploy = next((a for a in agent_tr if "deploy" in (a["text"] or "").lower()), None)
    out["S1_delta_answered_user"] = paris is not None
    # Delta antwortet bei Agent im Raum per Wartesatz ("Moment, Claude schaut"): Reihenfolge
    # = erste Eigenantwort (role agent) nach dem Nutzer-Turn vor der Operator-Zeile
    reply = next((a for a in agent_tr if a["role"] == "agent" and a["t"] >= s1.get("user_end", 0)), None)
    out["S1_order_user_answer_first"] = (reply is not None and deploy is not None
                                         and reply["t"] < deploy["t"])
    out["S1_say_spoken"] = deploy is not None
    out["S1_user_text_complete"] = any("frankreich" in (u["text"] or "").lower()
                                       for u in user_tr if u["final"])
    # S2
    s2 = res.get("S2", {})
    out["S2_stop_latency_ms"] = s2.get("stop_latency_ms")
    out["S2_say_states"] = [x[1] for x in says.get(s2.get("seq"), {}).get("states", [])]
    out["S2_respoken"] = sum(1 for a in agent_tr if "login" in (a["text"] or "").lower()) > 1
    out["S2_delta_answered_rom"] = any(
        w.strip(".,!?") == "rom" for a in agent_tr for w in (a["text"] or "").lower().split())
    out["S3_stop_latency_ms"] = (res.get("S3") or {}).get("stop_latency_ms")
    # (a) Info beim Nutzer: erstes Audio-Segment, dessen Zeile "deploy" enthält (Deltas
    # Antwort mit Kontext oder die gesprochene say), relativ zum Satzende; doppelt = beide
    segs = d.get("agent_seg") or []

    def _seg_for(row: dict) -> list | None:
        cand = [g for g in segs if g[1] <= row["t"] + 0.5]
        return cand[-1] if cand else None
    dep = [a for a in agent_tr if "deploy" in (a["text"] or "").lower()
           and a["t"] >= s1.get("user_start", 0) and a["t"] < s1.get("user_end", 0) + 25]
    if dep:
        g = _seg_for(dep[0])
        out["S1_info_at_user_after_end_s"] = None if g is None else round(g[0] - s1["user_end"], 2)
        out["S1_info_via"] = dep[0]["role"]
    out["S1_info_double"] = len(dep) > 1
    out["S1_say_states"] = [x[1] for x in says.get(s1.get("seq"), {}).get("states", [])]
    s4 = res.get("S4") or {}
    if s4:
        call4 = next((t for t in calls if t >= (s4.get("say_sent") or 1e9) - 0.05), None)
        out["S4_say_to_gemini_after_user_end_s"] = None if call4 is None else round(call4 - s4["user_end"], 2)
        out["S4_first_audio_after_end_s"] = s4.get("first_audio_after_end_s")
        out["S4_delta_replied"] = any(a["role"] == "agent" and s4["user_end"] <= a["t"] <= s4["user_end"] + 10
                                      for a in agent_tr)
        out["S4_say_states"] = [x[1] for x in says.get(s4.get("seq"), {}).get("states", [])]
    lat = {}
    for e in [x for x in ev if x["kind"] == "user_turn"]:
        first_u = next((u for u in user_tr if u["t"] >= e["start"]), None)
        interim = next((u for u in user_tr if u["t"] >= e["start"] and not u["final"]), None)
        lat[e["tag"]] = {"first_any_s": None if first_u is None else round(first_u["t"] - e["start"], 2),
                         "first_via": None if first_u is None else first_u["via"],
                         "first_interim_s": None if interim is None else round(interim["t"] - e["start"], 2),
                         "turn_len_s": round(e["end"] - e["start"], 2)}
    out["user_transcript_latency"] = lat
    out["user_interims"] = sum(1 for u in user_tr if not u["final"])
    uids = [u["id"] for u in user_tr if u["final"] and u["id"]]
    out["user_final_ids"] = {"n": sum(1 for u in user_tr if u["final"] and u["via"] == "transcript"),
                             "with_id": len(uids)}
    ids = [a["id"] for a in agent_tr if a["id"]]
    out["agent_transcript_ids"] = {"n": len(agent_tr), "with_id": len(ids), "unique": len(set(ids))}
    agent_lk = [s for s in d["lk_segments"] if (s["from"] or "").startswith("agent-")]
    segs = [s["seg"] for s in agent_lk if s["seg"]]
    out["lk_transcription_agent"] = {"n": len(agent_lk), "unique_segment_ids": len(set(segs))}
    return out


async def run(args: argparse.Namespace) -> dict:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cache = Path(args.frag_dir)
    ensure(cache)
    p = Probe(cache)
    res: dict = {"label": args.label}
    res["sha"] = subprocess.run(["git", "-C", str(args.repo), "rev-parse", "--short", "HEAD"],
                                capture_output=True, text=True).stdout.strip()
    lk = worker = None
    try:
        lk = subprocess.Popen([os.environ.get("LIVEKIT_SERVER", "livekit-server"), "--dev", "--bind",
                               "127.0.0.1", "--port", str(fc.PORT)], stdout=open(out / "lk.log", "w"),  # noqa: SIM115
                              stderr=subprocess.STDOUT, start_new_session=True)
        worker = start_worker(Path(args.repo).resolve(), out)
        assert fc.wait_log(out / "worker.log", "registered worker", 60), "worker nicht registriert"
        room_name = f"lup-{int(time.time())}"
        user, op = rtc.Room(), rtc.Room()
        p.op = op

        @user.on("track_subscribed")
        def _sub(track, _pub, part) -> None:  # noqa: ANN001
            if track.kind == rtc.TrackKind.KIND_AUDIO and part.identity != "claude-e2e":
                asyncio.create_task(p.listen(track))

        def _lk_text(reader, ident) -> None:  # noqa: ANN001
            asyncio.create_task(p.on_lk_text(reader, ident))

        user.register_text_stream_handler("lk.transcription", _lk_text)
        op.on("data_received", p.on_data)

        def _user_data(pkt) -> None:  # noqa: ANN001  Nutzer-Zwischenfassungen gehen nur an Menschen
            if pkt.topic != "transcript":
                return
            with contextlib.suppress(ValueError):
                d = json.loads(pkt.data.decode())
                if d.get("role") == "user" and d.get("final") is False:
                    p.user_tr.append({"t": p.t(), "id": d.get("id"), "text": d.get("text"),
                                      "final": False, "via": "transcript-interim"})
        user.on("data_received", _user_data)
        async with api.LiveKitAPI(fc.URL.replace("ws", "http"), fc.KEY, fc.SECRET) as lkapi:
            await lkapi.room.create_room(api.CreateRoomRequest(name=room_name, empty_timeout=60))
            await user.connect(fc.URL, fc.token("inhaber-e2e", room_name))
            src = rtc.AudioSource(fc.SR, 1, queue_size_ms=50)
            track = rtc.LocalAudioTrack.create_audio_track("mic", src)
            await user.local_participant.publish_track(
                track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
            pump = asyncio.create_task(p.pump(src))
            await lkapi.agent_dispatch.create_dispatch(
                api.CreateAgentDispatchRequest(agent_name="voice-ai", room=room_name))
            end = fc.now() + 30
            while fc.now() < end and not any(x.identity.startswith("agent-") for x in user.remote_participants.values()):
                await asyncio.sleep(0.2)
            await asyncio.sleep(2)
            await op.connect(fc.URL, fc.token("claude-e2e", room_name,
                                              {"vh.role": "agent", "vh.name": "Claude", "vh.model": "e2e",
                                               "vh.user": "Inhaber"}))
            alive = asyncio.create_task(p.alive())
            await asyncio.sleep(1)
            await p.send(op, "operator.persona", {"text": PERSONA})
            await asyncio.sleep(3)
            await p.wait_agent_done(8)  # evtl. Begrüßung abwarten
            res["scenarios"] = await asyncio.wait_for(p.run_scenarios(), timeout=CAP_S - 40)
            p.stop = True
            alive.cancel()
            await asyncio.sleep(0.3)
            pump.cancel()
            with contextlib.suppress(Exception):
                await lkapi.room.delete_room(api.DeleteRoomRequest(room=room_name))
        with contextlib.suppress(Exception):
            await op.disconnect()
            await user.disconnect()
    finally:
        p.stop = True
        fc.kill_group(worker)
        fc.kill_group(lk, wait=5)
    data = {"events": p.ev, "says": p.says, "agent_seg": p.agent_seg, "ops": p.ops,
            "user_tr": p.user_tr, "agent_tr": p.agent_tr, "lk_segments": p.lk_segments,
            "wall0": p.wall0}
    (out / "events.json").write_text(json.dumps(data, ensure_ascii=False, indent=1))
    res.update(analyse(data, res.get("scenarios", {}), out / "worker.log"))
    cost = [ln for ln in (out / "worker.log").read_text(errors="replace").splitlines() if "[live-cost]" in ln]
    res["live_cost_last"] = cost[-1].split("[live-cost]")[-1].strip() if cost else None
    (out / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--label", default="neu")
    ap.add_argument("--out", required=True)
    ap.add_argument("--frag-dir", default=os.environ.get("VH_FRAG_DIR", "/tmp/vh-frag-cache"))
    ap.add_argument("--reanalyse", action="store_true", help="nur --out neu auswerten")
    args = ap.parse_args()
    if args.reanalyse:
        out = Path(args.out)
        res = json.loads((out / "result.json").read_text())
        res.update(analyse(json.loads((out / "events.json").read_text()), res.get("scenarios", {}),
                           out / "worker.log"))
        (out / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0
    if not os.environ.get("GOOGLE_API_KEY"):
        print("GOOGLE_API_KEY fehlt (in der Env setzen)")
        return 2
    res = asyncio.run(run(args))
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
