#!/usr/bin/env python3
"""Statische Sprach-Hinweise der Call-Seite erzeugen (web/audio/cues/*.mp3), einmalig.

Vorfall 19.10.2026: ein Deploy beendete Delta mitten im Call, der Mensch sprach ins Leere,
weil jede Ansage über Delta läuft. Die Call-Seite spielt deshalb selbst kurze, fest
aufgenommene Clips (web/voice-cues.js), auch wenn Delta weg ist. Nur diese Clips, keine
Browser-Stimme (Produktentscheidung 19.10.: "grässlich"). Kurz und Englisch, für jede Call-Sprache gleich.
Stimme wie Delta: Google Chirp3-HD-Charon (apps/agent/voice.py DEFAULT_TTS_VOICE, en-US).
Danach ffmpeg: Stille vorn/hinten weg, Lautheit normalisiert (EBU R128, -20 LUFS), Mono-MP3.

Lauf (braucht gcloud mit Zugriff auf die Cloud-TTS-API und ffmpeg, nicht in CI):
  python3 scripts/gen_voice_cues.py            alle Clips neu schreiben
  python3 scripts/gen_voice_cues.py --check    Exit 1, wenn ein Clip fehlt
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "web" / "audio" / "cues"
VOICE = ("en-US", "en-US-Chirp3-HD-Charon")
# Schlüssel = Dateiname <key>.mp3 (KEYS in web/voice-cues.js)
PHRASES = {
    "delta-left": "Delta left.",
    "delta-back": "Delta back.",
    "agent-left": "Agent left.",
    "agent-joined": "Agent joined.",
}
# Stille kappen, auf -20 LUFS normalisieren (leise Hinweise, Lautstärke 0.5 im Browser), 48 kbit/s mono
FILTER = ("silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.04,areverse,"
          "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.04,areverse,"
          "apad=pad_dur=0.08,loudnorm=I=-20:TP=-2:LRA=7")


def _gcloud(*args: str) -> str:
    r = subprocess.run(["gcloud", *args], capture_output=True, text=True, check=False)
    return r.stdout.strip() if r.returncode == 0 else ""


def synth(text: str, token: str, project: str) -> bytes:
    code, name = VOICE
    body = {"input": {"text": text}, "voice": {"languageCode": code, "name": name},
            "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": 24000}}
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if project and project != "(unset)":
        headers["x-goog-user-project"] = project
    req = urllib.request.Request("https://texttospeech.googleapis.com/v1/text:synthesize",
                                 data=json.dumps(body).encode(), method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return base64.b64decode(json.loads(r.read())["audioContent"])


def to_mp3(wav: bytes, out: Path) -> None:
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        f.write(wav)
        f.flush()
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", f.name, "-af", FILTER, "-ac", "1",
                        "-ar", "24000", "-c:a", "libmp3lame", "-b:a", "48k", "-map_metadata", "-1", str(out)],
                       check=True)


def main(argv: list[str]) -> int:
    files = [OUT / f"{key}.mp3" for key in PHRASES]
    if "--check" in argv:
        missing = [str(f.relative_to(ROOT)) for f in files if not f.is_file() or f.stat().st_size < 1000]
        for m in missing:
            print(f"fehlt: {m}")
        return 1 if missing else 0
    token, project = _gcloud("auth", "print-access-token"), _gcloud("config", "get-value", "project")
    if not token:
        print("gcloud: kein Access-Token (gcloud auth login / Service-Account)", file=sys.stderr)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    for key, text in PHRASES.items():
        f = OUT / f"{key}.mp3"
        to_mp3(synth(text, token, project), f)
        print(f"{f.relative_to(ROOT)}  {f.stat().st_size} B  {text}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
