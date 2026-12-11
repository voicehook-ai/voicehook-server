#!/usr/bin/env python3
"""Hörproben der Stimmauswahl im Burger-Menü erzeugen (web/audio/voices/<lang>/<Name>.mp3), einmalig.

Produktentscheidung 19.10.2026 live: "...und dass man auch eine Preview anhören kann." Jede Stimme der
Auswahl (apps/agent/deltavoice.choices: Chirp3-HD ohne gesperrte) bekommt je Call-Sprache
einen festen Satz, genau "Hallo, ich bin <Name>." bzw. "Hi, I'm <Name>.". Der Browser spielt
ihn nur lokal (web/voice.html vhSvPreview), nie in den Call. Feste Clips statt Synthese auf
Abruf: keine Kosten je Klick, keine Credentials im Server-Pfad, sofort da.
Wie scripts/gen_voice_cues.py: Google Cloud TTS über die gcloud-Anmeldung (Token nur im
Speicher, nie ausgegeben), ffmpeg kappt Stille, -18 LUFS, Mono-MP3 48 kbit/s.

Lauf (braucht gcloud mit Zugriff auf die Cloud-TTS-API und ffmpeg, nicht in CI):
  uv run python scripts/gen_voice_previews.py            alle Clips neu schreiben
  uv run python scripts/gen_voice_previews.py --missing  nur fehlende
  uv run python scripts/gen_voice_previews.py --check    Exit 1, wenn ein Clip fehlt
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
sys.path.insert(0, str(ROOT))
OUT = ROOT / "web" / "audio" / "voices"
LANGS = {"de": ("de-DE", "Hallo, ich bin {name}."), "en": ("en-US", "Hi, I'm {name}.")}
FILTER = ("silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.04,areverse,"
          "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.04,areverse,"
          "apad=pad_dur=0.08,loudnorm=I=-18:TP=-2:LRA=7")


def voices() -> list[str]:
    from apps.agent.deltavoice import choices

    return choices()


def clip(lang: str, name: str) -> Path:
    return OUT / lang / f"{name}.mp3"


def _gcloud(*args: str) -> str:
    r = subprocess.run(["gcloud", *args], capture_output=True, text=True, check=False)
    return r.stdout.strip() if r.returncode == 0 else ""


def synth(text: str, code: str, name: str, token: str, project: str) -> bytes:
    body = {"input": {"text": text}, "voice": {"languageCode": code, "name": f"{code}-Chirp3-HD-{name}"},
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
    todo = [(lang, n) for lang in LANGS for n in voices()]
    if "--check" in argv:
        missing = [str(clip(lg, n).relative_to(ROOT)) for lg, n in todo
                   if not clip(lg, n).is_file() or clip(lg, n).stat().st_size < 1000]
        for m in missing:
            print(f"fehlt: {m}")
        return 1 if missing else 0
    if "--missing" in argv:
        todo = [(lg, n) for lg, n in todo if not clip(lg, n).is_file()]
    token, project = _gcloud("auth", "print-access-token"), _gcloud("config", "get-value", "project")
    if not token:
        print("gcloud: kein Access-Token (gcloud auth login / Service-Account)", file=sys.stderr)
        return 2
    for lang, name in todo:
        code, phrase = LANGS[lang]
        f = clip(lang, name)
        f.parent.mkdir(parents=True, exist_ok=True)
        text = phrase.format(name=name)
        to_mp3(synth(text, code, name, token, project), f)
        print(f"{f.relative_to(ROOT)}  {f.stat().st_size} B  {text}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
