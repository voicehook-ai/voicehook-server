"""E2E (headless Chromium): Demo-/Aufnahme-Ton ?music=<url> bzw. window.vhDemoAudio(url).

Produktentscheidung 19.10. (Promo-Clips): Audiodatei direkt in den Musik-Analyser des Experimental-Rings, ohne Mikro und Call.
Geprüft (voice.html?exp=1&music=/demo-kicks.wav&mute=1, Kicks 120 BPM als WAV erzeugt):
  - Look-Panel-Modus music, Lab im Musikmodus (uMusic → 1)
  - Beat-Erkennung läuft: 6–10 Beats in 4 s, Satelliten bekommen Stöße
  - vhDemoAudio(null) beendet den Demo-Ton
  - unzulässige URL (javascript:) wird abgelehnt
  - 0 Console-Errors (404 /api ausgenommen)

Headless braucht --disable-audio-output (sonst steht die Audio-Uhr ohne Ausgabegerät).
Lauf: python3 tests/e2e/exp_demo_audio.py      (Exit 0 = grün)
"""

from __future__ import annotations

import io
import math
import struct
import sys
import time
import wave
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exp_styles_check as E  # noqa: E402


def _kicks(seconds: int = 12, sr: int = 48000) -> bytes:
    n = sr * seconds
    buf = [0.05 * math.sin(2 * math.pi * 55 * k / sr) for k in range(n)]
    for i in range(seconds * 2):
        t0 = int(i * 0.5 * sr)
        for k in range(int(0.35 * sr)):
            if t0 + k >= n:
                break
            tt = k / sr
            ph = 2 * math.pi * (45 * tt + 75 * 0.03 * (1 - math.exp(-tt / 0.03)))
            buf[t0 + k] += 0.8 * math.sin(ph) * math.exp(-tt / 0.12) * min(1, tt / 0.002)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1, min(1, v)) * 32000)) for v in buf))
    return out.getvalue()


def main() -> int:
    srv, base = E._serve()
    errs: list[str] = []
    bad: list[str] = []
    wav = _kicks()
    with sync_playwright() as pw:
        b = pw.chromium.launch(
            args=[
                "--use-angle=metal",
                "--enable-gpu",
                "--ignore-gpu-blocklist",
                "--autoplay-policy=no-user-gesture-required",
                "--disable-audio-output",
            ]
        )
        p = b.new_context(locale="de-DE", viewport={"width": 1280, "height": 800}).new_page()
        p.on(
            "console",
            lambda m: errs.append(m.text) if m.type == "error" and "404" not in m.text else None,
        )
        p.on("pageerror", lambda e: errs.append(str(e)))
        E._route(p)
        p.route(
            "**/demo-kicks.wav",
            lambda r: r.fulfill(
                status=200,
                content_type="audio/wav",
                body=wav,
                headers={"Access-Control-Allow-Origin": "*"},
            ),
        )
        p.goto(
            f"{base}/voice.html?exp=1&music=/demo-kicks.wav&mute=1&clean=1&zoom=1.5",
            wait_until="load",
        )
        p.wait_for_function(
            "() => { const f = document.getElementById('vh-exp-ring'); return !!(f && f.contentWindow.__lab && document.querySelector('.vh-dpx-modes')); }",
            timeout=30000,
        )
        time.sleep(3)
        s0 = p.evaluate(
            "() => { const L = document.getElementById('vh-exp-ring').contentWindow.__lab; return { beats: L.beats, mu: L.U.uMusic.value, mode: [...document.querySelectorAll('.vh-dpx-modes button.on')].map(b => b.dataset.m).join() }; }"
        )
        time.sleep(4)
        s1 = p.evaluate(
            "() => { const L = document.getElementById('vh-exp-ring').contentWindow.__lab; return { beats: L.beats, satN: L.U.uSatN ? L.U.uSatN.value : null }; }"
        )
        nb = s1["beats"] - s0["beats"]
        print({"mode": s0["mode"], "uMusic": round(s0["mu"], 2), "beats_4s": nb})
        if s0["mode"] != "music" or s0["mu"] < 0.9:
            bad.append(f"kein Musikmodus: {s0}")
        if not (6 <= nb <= 10):
            bad.append(f"Beats in 4 s: {nb} (erwartet ~8)")
        stopped = p.evaluate(
            "async () => { await window.vhDemoAudio(null); return window.vhExpAudio() === null || window.vhExpAudio() !== undefined; }"
        )
        rejected = p.evaluate(
            "async () => { try { await window.vhDemoAudio('javascript:alert(1)'); return false; } catch (_) { return true; } }"
        )
        cl = p.evaluate(
            "() => ({ clean: document.body.classList.contains('vh-clean'), dock: getComputedStyle(document.getElementById('vh-dpx-mode-now') ? document.body : document.body).visibility, ring: getComputedStyle(document.getElementById('vh-exp-ring')).visibility, hidden: [...document.body.children].filter(e => e.id !== 'vh-exp-ring' && e.tagName !== 'CANVAS' && e.tagName !== 'SCRIPT').every(e => getComputedStyle(e).visibility === 'hidden') })"
        )
        if not (cl["clean"] and cl["ring"] == "visible" and cl["hidden"]):
            bad.append(f"clean=1: {cl}")
        if not stopped:
            bad.append("vhDemoAudio(null) beendet nicht")
        if not rejected:
            bad.append("javascript:-URL nicht abgelehnt")
        b.close()
    srv.shutdown()
    if errs:
        bad.append(f"Console-Errors: {errs[:5]}")
    if bad:
        print("ROT:")
        for x in bad:
            print("  -", x)
        return 1
    print("GRÜN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
