"""Live-Modus: Deltas Zeilen kommen in der Mitschrift an, Englisch wie Deutsch (Produktentscheidung 10.10.2026).

Befund (EN-Live-Testcalls, gemini-3.8-live): Delta spricht den Gruß, im Browser kommt aber
keine Mitschrift-Zeile an; der Worker loggt jedes Mal `_SegmentSynchronizerImpl.
playback_finished called before text/audio input is done` (text_done false), auf Deutsch nie.

Echt: livekit-server --dev, der Live-Worker aus `--repo` (VOICEHOOK_PIPELINE=live, echtes
Gemini Live), je Sprache EIN Raum mit Metadaten {"vh.lang": lang}: Gruß (#290) abwarten, dann
EIN Nutzer-Satz in der Sprache (Google-TTS über GOOGLE_API_KEY, Cache), Antwort abwarten.
Gemessen NUR Metadaten: Anzahl und Länge der transcript-Zeilen role=agent, Audio des Workers
beim Menschen (RMS-Segmente), Warnungen im Worker-Log (Zählung). Kein Inhalt im Output.
Kosten: je Call höchstens CALL_CAP_S, Teardown (Raum löschen, Worker beenden) im finally.

  GOOGLE_API_KEY=… LIVEKIT_SERVER=/pfad/livekit-server \\
    .venv/bin/python tests/e2e/live_transcript_lang.py --repo . --out /tmp/ltl
Exit 0 = je Sprache Gruß und Antwort als Delta-Zeile in der Mitschrift, Audio angekommen.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
import wave
from pathlib import Path

from livekit import api, rtc

sys.path.insert(0, str(Path(__file__).parent))
import fragments_call as fc  # noqa: E402

CALL_CAP_S = 60          # je Call ab Beitritt des Workers (Kosten)
WAIT_CAP_S = 60          # Warten auf den Worker-Job (kostenfrei)
SR = 48000
UTTER = {"en": ("What is the capital of France? Answer in one short sentence.", "en-US", "en-US-Chirp3-HD-Charon"),
         "de": ("Was ist die Hauptstadt von Frankreich? Antworte in einem kurzen Satz.", "de-DE", "de-DE-Chirp3-HD-Fenrir")}
WARN = "playback_finished called before text/audio input is done"


def tts_wav(cache: Path, lang: str) -> bytes:
    """Nutzer-Satz einmal per Cloud-TTS (REST, X-Goog-Api-Key), danach aus dem Cache."""
    text, code, voice = UTTER[lang]
    p = cache / f"ltl-{lang}.wav"
    if not p.exists():
        cache.mkdir(parents=True, exist_ok=True)
        body = json.dumps({"input": {"text": text}, "voice": {"languageCode": code, "name": voice},
                           "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": SR}}).encode()
        req = urllib.request.Request("https://texttospeech.googleapis.com/v1/text:synthesize", data=body,
                                     headers={"Content-Type": "application/json",
                                              "X-Goog-Api-Key": os.environ["GOOGLE_API_KEY"]})
        audio = base64.b64decode(json.loads(urllib.request.urlopen(req, timeout=20).read())["audioContent"])
        p.write_bytes(audio)
    with wave.open(str(p), "rb") as w:
        return w.readframes(w.getnframes())


def _free_port() -> int:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start_lk(out: Path) -> subprocess.Popen:
    """Eigener livekit-server mit freien Ports (parallele E2E/Agenten belegen 7880-7882)."""
    port, tcp, udp = _free_port(), _free_port(), _free_port()
    fc.PORT, fc.KEY, fc.SECRET = port, "devkey", "secret-secret-secret-secret-secret"
    fc.URL = f"ws://127.0.0.1:{port}"
    cfg = out / "lk.yaml"
    cfg.write_text(f"port: {port}\nbind_addresses: ['127.0.0.1']\n"
                   f"rtc:\n  tcp_port: {tcp}\n  udp_port: {udp}\n  use_external_ip: false\n  node_ip: 127.0.0.1\n"
                   f"keys:\n  {fc.KEY}: {fc.SECRET}\nlogging:\n  level: warn\n")
    p = subprocess.Popen([os.environ.get("LIVEKIT_SERVER", "livekit-server"), "--config", str(cfg)],
                         stdout=open(out / "lk.log", "w"), stderr=subprocess.STDOUT,  # noqa: SIM115
                         start_new_session=True)
    import socket
    for _ in range(100):
        with contextlib.suppress(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        time.sleep(0.1)
    return p


def start_worker(repo: Path, out: Path) -> subprocess.Popen:
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "PYTHONPATH": str(repo / "apps"), "LIVEKIT_URL": fc.URL, "LIVEKIT_API_KEY": fc.KEY,
        "LIVEKIT_API_SECRET": fc.SECRET, "VOICEHOOK_HTTP_DISABLED": "1",
        "VOICEHOOK_STATE_DIR": str(out / "state"), "VH_FREE_EUR_PER_DAY": "0",
        "VH_MAX_CALL_SECONDS": str(CALL_CAP_S), "VH_IDLE_NO_HUMAN_SECONDS": "15",
        "VH_WORKER_LOAD_THRESHOLD": "0.99", "VH_WORKER_IDLE_PROCS": "1", "VH_DRAIN_TIMEOUT": "5",
        "VOICEHOOK_AGENT_NAME": "voice-ai", "VOICEHOOK_PIPELINE": "live",
    })
    (out / "state").mkdir(parents=True, exist_ok=True)
    log = open(out / "worker.log", "w")  # noqa: SIM115
    return subprocess.Popen([sys.executable, "-m", "agent", "start"], cwd=repo / "apps", env=env,
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)


async def one_call(lang: str, pcm: bytes) -> dict:
    room_name = f"ltl-{lang}-{int(time.time())}"
    t0 = time.monotonic()
    t = lambda: round(time.monotonic() - t0, 2)  # noqa: E731
    agent_lines: list[dict] = []
    voiced: list[list[float]] = []
    user = rtc.Room()
    stop = asyncio.Event()

    @user.on("data_received")
    def _d(pkt: rtc.DataPacket) -> None:
        if pkt.topic != "transcript":
            return
        with contextlib.suppress(ValueError):
            d = json.loads(pkt.data.decode())
            if d.get("role") in ("agent", "operator") and d.get("final") is not False:
                agent_lines.append({"t": t(), "role": d.get("role"), "len": len(d.get("text") or "")})

    @user.on("track_subscribed")
    def _sub(track, _pub, part) -> None:  # noqa: ANN001
        if track.kind != rtc.TrackKind.KIND_AUDIO:
            return

        async def listen() -> None:
            import array
            seg = None
            async for e in rtc.AudioStream(track, sample_rate=SR, num_channels=1):
                a = array.array("h", bytes(e.frame.data))
                rms = (sum(x * x for x in a) / max(1, len(a))) ** 0.5
                if rms > 150:
                    if seg is None or t() - seg[1] > 0.4:
                        seg = [t(), t()]
                        voiced.append(seg)
                    seg[1] = t()
        asyncio.create_task(listen())

    async with api.LiveKitAPI(fc.URL.replace("ws", "http"), fc.KEY, fc.SECRET) as lkapi:
        await lkapi.room.create_room(api.CreateRoomRequest(
            name=room_name, empty_timeout=30, metadata=json.dumps({"vh.lang": lang})))
        try:
            await user.connect(fc.URL, fc.token("gast-ltl", room_name))
            src = rtc.AudioSource(SR, 1, queue_size_ms=50)
            track = rtc.LocalAudioTrack.create_audio_track("mic", src)
            await user.local_participant.publish_track(
                track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
            queue: list[bytes] = []

            async def pump() -> None:
                silence, buf, nxt = bytes(960), b"", time.monotonic()
                while not stop.is_set():
                    if not buf and queue:
                        buf = queue.pop(0)
                    chunk, buf = (buf[:960], buf[960:]) if buf else (silence, b"")
                    if len(chunk) < 960:
                        chunk += bytes(960 - len(chunk))
                    await src.capture_frame(rtc.AudioFrame(chunk, SR, 1, 480))
                    nxt += 0.01
                    await asyncio.sleep(max(0.0, nxt - time.monotonic()))
            pumper = asyncio.create_task(pump())
            await lkapi.agent_dispatch.create_dispatch(
                api.CreateAgentDispatchRequest(agent_name="voice-ai", room=room_name))
            # Worker-Job abwarten (ausgelastete Maschine: Worker meldet sich zeitweise voll),
            # erst ab da laufen Kosten; dann den Gruß (~1 s nach dem Menschen)
            end = time.monotonic() + 60
            while time.monotonic() < end and not any(
                    p.identity.startswith("agent-") for p in user.remote_participants.values()):
                await asyncio.sleep(0.2)
            end = time.monotonic() + 20
            while time.monotonic() < end and not agent_lines:
                await asyncio.sleep(0.2)
            greet_line = bool(agent_lines)
            greet_audio = bool(voiced)
            await asyncio.sleep(3)
            n_before, user_at = len(agent_lines), t()
            queue.append(pcm)
            end = time.monotonic() + 20
            while time.monotonic() < end and len(agent_lines) <= n_before:
                await asyncio.sleep(0.2)
            await asyncio.sleep(1.5)
            reply_audio = any(s[0] > user_at + 0.5 for s in voiced)
            stop.set()
            pumper.cancel()
        finally:
            with contextlib.suppress(Exception):
                await user.disconnect()
            with contextlib.suppress(Exception):
                await lkapi.room.delete_room(api.DeleteRoomRequest(room=room_name))
    return {"lang": lang, "agent_lines": agent_lines, "greet_line": greet_line, "greet_audio": greet_audio,
            "reply_line": len(agent_lines) > n_before, "reply_audio": reply_audio,
            "voiced_segments": len(voiced), "secs": t()}


async def run(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()   # der Worker läuft mit cwd apps/: relative Pfade landeten im Repo
    out.mkdir(parents=True, exist_ok=True)
    pcms = {lang: tts_wav(Path(args.cache), lang) for lang in args.langs}
    lk = worker = None
    res: list[dict] = []
    try:
        lk = start_lk(out)
        for lang in args.langs:   # je Sprache ein frischer Worker (ausgelastete Maschine: der
            # Worker meldete sich nach dem ersten Job zeitweise voll und bekam keinen zweiten)
            worker = start_worker(Path(args.repo).resolve(), out / lang)
            assert fc.wait_log(out / lang / "worker.log", "registered worker", 60), "worker nicht registriert"
            r = await asyncio.wait_for(one_call(lang, pcms[lang]), CALL_CAP_S + WAIT_CAP_S)
            r["sync_warnings"] = sum(1 for ln in (out / lang / "worker.log").read_text(errors="ignore").splitlines()
                                     if WARN in ln and not ln.startswith("{"))
            r["notice_text_used"] = sum(1 for ln in (out / lang / "worker.log").read_text(errors="ignore").splitlines()
                                        if "Ansage-Text eingesetzt" in ln and not ln.startswith("{"))
            res.append(r)
            with contextlib.suppress(Exception):
                os.killpg(worker.pid, signal.SIGTERM)
            with contextlib.suppress(Exception):
                worker.wait(10)
            worker = None
    finally:
        for p in (worker, lk):
            if p is not None:
                with contextlib.suppress(Exception):
                    os.killpg(p.pid, signal.SIGTERM)
                with contextlib.suppress(Exception):
                    p.wait(10)
    ok = True
    for r in res:
        good = r["greet_line"] and r["reply_line"] and r["greet_audio"] and r["reply_audio"]
        ok = ok and good
        print(f"{'PASS' if good else 'FAIL'} {r['lang']}: Delta-Zeilen {len(r['agent_lines'])} "
              f"(Längen {[a['len'] for a in r['agent_lines']]}), Gruß Zeile={r['greet_line']} Audio={r['greet_audio']}, "
              f"Antwort Zeile={r['reply_line']} Audio={r['reply_audio']}, Audio-Segmente {r['voiced_segments']}, "
              f"Sync-Warnungen {r['sync_warnings']}, Ansage-Text eingesetzt {r['notice_text_used']}, {r['secs']} s")
    (out / "result.json").write_text(json.dumps(res, indent=1))
    return 0 if ok and len(res) == len(args.langs) else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--out", default="/tmp/ltl")
    ap.add_argument("--cache", default=os.path.expanduser("~/.cache/vh-e2e-frags"))
    ap.add_argument("--langs", nargs="+", default=["en", "de"])
    return asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
