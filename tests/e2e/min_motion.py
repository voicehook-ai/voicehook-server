"""E2E (headless Chromium): Mindestbewegung des Rings ohne Audio.

Produktentscheidung 07.10. im Call: "Manche Styles sind sehr aktiv, andere komplett inaktiv." Regel:
wenn es keine Animation der losen Punkte gibt, zumindest ein wenig Leuchten, damit der
Ring nie völlig stillsteht (Idle-Atmung, siehe VH_IDLE_* in web/voice.html).

Endgültige Regel (Produktentscheidung 07.10.): Bewegung und Leuchten wirken nie unter 15 % der
Regleranzeige (VH_MIN_* in web/voice.html), nur als wirksamer Wert im Simulationsschritt.
Keine Idle-Atmung (nicht nötig, siehe unten "idle").

Alle eingebauten Kacheln + Inhabers 12 vorbelegte "Meine Styles", 1280x800, frischer Kontext:
  floor   ohne Ton: wirksame Werte (vhRingPerf.fxEff/ringEff) >= Untergrenze; Styles darüber
          exakt ihr eigener Wert; bei prefers-reduced-motion = eigener Wert (keine Anhebung)
  audio   Musikmodus mit Fake-Mikrofon (sprachähnliches Rauschen, 4 Silben/s, WAV), danach
          Style-Klick (eigene Styles setzen ihre Regler). Bewegung = mittlere absolute
          Pixeländerung (RGB, 0..255) im Ring-Rechteck zwischen zwei Bildern im Abstand von
          0,5 s, gemittelt über VH_PAIRS Paare (Standard 3). Jeder Style >= MIN_MOTION.
  idle    (nur mit VH_IDLE=1) dieselbe Messung ohne Ton
  perf    Bildzeit (vhRingPerf.ms, Median) auf Normal und Eco
0 Console-Errors (404 /api ausgenommen).

Lauf: python3 tests/e2e/min_motion.py                 (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main python3 tests/e2e/min_motion.py
      (Positivkontrolle: main hat keine Untergrenze, Exit 0 heißt "wie erwartet rot")
Bildpaare: VH_SHOTS=/verzeichnis (optional). Messwerte: VH_OUT=/datei.json (optional).
"""

from __future__ import annotations

import http.server
import io
import json
import os
import sys
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright

WEB = Path(os.environ.get("VH_WEB") or Path(__file__).resolve().parents[2] / "web")
EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
SHOTS = os.environ.get("VH_SHOTS")
OUT = os.environ.get("VH_OUT")
PAIRS = int(os.environ.get("VH_PAIRS") or 3)
ONLY = [s for s in (os.environ.get("VH_ONLY") or "").split(",") if s]

# Untergrenzen wie in web/voice.html (Anzeige = Wert / max): Bewegung 15 % von 1,732
# (wirkt quadratisch), Leuchten 15 % von 2,5.
MIN_INTENSITY = (0.15 * 1.732) ** 2
MIN_RINGFX = 0.15 * 2.5
# Mindestbewegung mit Ton (mittlere Pixeländerung je 0,5 s, 0..255), kalibriert 07.10.:
# stillste Styles (ultron, stars: feine Punkte) liegen bei 5..7, Musterstyles bei 15..55.
MIN_MOTION = float(os.environ.get("VH_MIN_MOTION") or 4.0)
IDLE = os.environ.get("VH_IDLE") == "1"
WAV = Path(os.environ.get("VH_WAV") or "/tmp/vh-min-motion-speech.wav")


def _speech_wav(path: Path) -> None:
    """Sprachähnliches Signal: Rauschen 150..3500 Hz, 4 Silben/s mit Pausen, 12 s."""
    import wave

    sr, sec = 48000, 12
    rng = np.random.default_rng(7)
    n = sr * sec
    spec = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / sr)
    spec[(f < 150) | (f > 3500)] = 0
    spec[f > 0] /= np.sqrt(f[f > 0] / 150)  # rosa-ish
    x = np.fft.irfft(spec, n)
    t = np.arange(n) / sr
    syl = np.clip(np.sin(2 * np.pi * 4 * t), 0, None) ** 1.5
    phrase = (np.sin(2 * np.pi * 0.35 * t) > -0.6).astype(float)
    x = x / np.abs(x).max() * syl * phrase * 0.8
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((x * 32767).astype(np.int16).tobytes())


API = {
    "/api/me": {
        "free": {"eur_left": 0.67, "eur_per_day": 0.3},
        "balance_eur": None,
        "email_masked": None,
    },
    "/api/free/remaining": {"enabled": True, "eur_left": 0.67, "eur_per_day": 0.3},
    "/api/live/status": {"available": False},
    "/api/billing/config": {"normal": 1.0, "live": 2.0},
}
DESK = {"viewport": {"width": 1280, "height": 800}}


class _H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(WEB), **k)

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.split("?")[0] == "/":
            self.path = "/voice.html"
        return super().do_GET()


def _serve():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _route(page) -> None:
    def api(route):
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        body = API.get(path)
        if body is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")

    page.route("**/api/**", api)


def _errors(page) -> list[str]:
    errs: list[str] = []
    page.on(
        "console",
        lambda m: errs.append(m.text) if m.type == "error" and "404" not in m.text else None,
    )
    page.on("pageerror", lambda e: errs.append(str(e)))
    return errs


# Ring-Rechteck in Seitenkoordinaten (wie vhRingCoverCheck: vhRingScreen auf die Canvas).
CLIP_JS = """() => {
  const cv = document.querySelector('canvas'); const cb = cv.getBoundingClientRect();
  const r = window.vhRingScreen(); const W = innerWidth, H = innerHeight;
  const x0 = Math.max(0, cb.left + r.left / W * cb.width), x1 = Math.min(W, cb.left + r.right / W * cb.width);
  const y0 = Math.max(0, cb.top + r.top / H * cb.height), y1 = Math.min(H, cb.top + r.bottom / H * cb.height);
  return { x: Math.floor(x0), y: Math.floor(y0), width: Math.max(8, Math.floor(x1 - x0)), height: Math.max(8, Math.floor(y1 - y0)) };
}"""

TILES_JS = """() => {
  const b = [...document.querySelectorAll('#vh-design-panel .vh-dp-sw')].filter(b => !b.hidden && b.dataset.pal);
  return b.map(x => ({ pal: x.dataset.pal, my: x.dataset.my || null, name: x.dataset.my ? x.title : x.dataset.pal }));
}"""

CLICK_JS = """(t) => {
  const sel = t.my ? '#vh-dp-my .vh-dp-sw[data-my="' + t.my + '"]'
                   : '#vh-design-panel .vh-dp-sw[data-pal="' + t.pal + '"]:not([data-my])';
  document.querySelector(sel).click();
  const v = (id) => parseFloat(document.getElementById(id).value);
  return { fx: v('fx-intensity'), ring: v('ring-fx'), sat: v('sat-amount') };
}"""


def _grab(page, clip) -> np.ndarray:
    png = page.screenshot(clip=clip)
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGB"), dtype=np.int16)


def measure(page, name: str) -> float:
    vals = []
    for k in range(PAIRS):
        clip = page.evaluate(CLIP_JS)
        t0 = time.monotonic()
        a = _grab(page, clip)
        time.sleep(max(0.0, 0.5 - (time.monotonic() - t0)))
        b = _grab(page, clip)
        vals.append(float(np.abs(a - b).mean()))
        if SHOTS and k == 0:
            d = Path(SHOTS)
            d.mkdir(parents=True, exist_ok=True)
            pair = np.concatenate([a, b], axis=1).clip(0, 255).astype(np.uint8)
            Image.fromarray(pair).save(d / f"{name}.png")
        time.sleep(0.8)
    return sum(vals) / len(vals)


def _open(browser, base: str, **ctx_args):
    ctx = browser.new_context(locale="de-DE", **DESK, **ctx_args)
    page = ctx.new_page()
    errs = _errors(page)
    _route(page)
    page.goto(base + "/")
    page.wait_for_function(
        "() => window.vhRingPerf && window.vhRingPerf.n > 10 && window.vhMyStyles", timeout=20000
    )
    time.sleep(0.8)
    return ctx, page, errs


FLOOR_JS = """() => ({ fxEff: window.vhRingPerf.fxEff, ringEff: window.vhRingPerf.ringEff })"""


def run_floor(browser, base: str, tag: str, **ctx_args) -> tuple[list[dict], list[str]]:
    ctx, page, errs = _open(browser, base, **ctx_args)
    rows = []
    for t in page.evaluate(TILES_JS):
        vals = page.evaluate(CLICK_JS, t)
        time.sleep(0.25)
        eff = page.evaluate(FLOOR_JS)
        rows.append({"style": ("my:" if t["my"] else "") + t["name"], **vals, **eff})
    ctx.close()
    return rows, errs


def check_floor(rows: list[dict], reduced: bool) -> list[str]:
    bad = []
    for r in rows:
        fx_raw, ring_raw = r["fx"] ** 2, r["ring"]
        fe, re_ = r.get("fxEff"), r.get("ringEff")
        if fe is None or re_ is None:
            bad.append(f"{r['style']}: keine wirksamen Werte (vhRingPerf.fxEff/ringEff)")
            continue
        want_fx = fx_raw if reduced else max(fx_raw, MIN_INTENSITY)
        want_ring = ring_raw if reduced else max(ring_raw, MIN_RINGFX)
        if abs(fe - want_fx) > 1e-6 or abs(re_ - want_ring) > 1e-6:
            tag = "reduced-motion " if reduced else ""
            bad.append(
                f"{tag}{r['style']}: wirksam fx={fe} ring={re_}, erwartet {want_fx} {want_ring}"
            )
    return bad


def run_motion(
    browser, base: str, tag: str, audio: bool, **ctx_args
) -> tuple[list[dict], list[str]]:
    ctx, page, errs = _open(browser, base, **ctx_args)
    tiles = page.evaluate(TILES_JS)
    if audio:
        page.click('#vh-mode-row .vh-seg[data-mode="music"]')
        page.wait_for_function(
            "() => document.body.classList.contains('vh-music-on')", timeout=8000
        )
        time.sleep(1.0)
        # Musik-Look setzt alle Regler hoch; für eingebaute Styles den Startstand zurück
        # (Bewegung 1, Leuchten 1, lose Punkte 0,05 = STANDARD_PROFILE), eigene setzen ihre.
        page.evaluate(
            """() => { const set = (id, v) => { const el = document.getElementById(id); el.value = v;
              el.dispatchEvent(new Event('input', { bubbles: true })); };
              set('fx-intensity', 1); set('ring-fx', 1); set('sat-amount', 0.05); }"""
        )
        time.sleep(1.2)  # Vorschau-Puls des Leuchten-Reglers abklingen lassen
    rows = []
    for t in tiles:
        label = ("my:" if t["my"] else "") + t["name"]
        if ONLY and t["name"] not in ONLY:
            continue
        if audio and not t["my"] and t["pal"] != "earth":
            continue  # eingebaute Styles laufen mit Startwerten > Untergrenze, Erde stellvertretend
        vals = page.evaluate(CLICK_JS, t)
        time.sleep(1.6)  # Zoom-Gleiten + Federn einschwingen
        m = measure(page, f"{tag}-{'my-' if t['my'] else ''}{t['name']}")
        rows.append({"style": label, **vals, "motion": round(m, 3), **page.evaluate(FLOOR_JS)})
        print(
            f"  {tag:6s} {label:18s} fx={vals['fx']:<5} ring={vals['ring']:<5} sat={vals['sat']:<5} motion={m:6.3f}"
        )
    ctx.close()
    return rows, errs


def perf(browser, base: str, akku: str) -> dict:
    ls = {
        "origin": base,
        "localStorage": [
            {"name": "vh-akku-v1", "value": akku},
            {"name": "vh-look-v1", "value": "8"},
        ],
    }
    ctx, page, errs = _open(browser, base, storage_state={"cookies": [], "origins": [ls]})
    time.sleep(3.0)
    samples = []
    for _ in range(8):
        samples.append(page.evaluate("() => window.vhRingPerf.ms"))
        time.sleep(0.5)
    o = {
        "akku": page.evaluate("() => window.vhStyleState().akku"),
        "ms_median": round(sorted(samples)[len(samples) // 2], 2),
        "fps": round(page.evaluate("() => window.vhRingPerf.fps"), 1),
        "errors": errs,
    }
    ctx.close()
    return o


def run() -> int:
    if not WAV.exists():
        _speech_wav(WAV)
    srv, base = _serve()
    out: dict = {}
    bad: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            args=[
                "--autoplay-policy=no-user-gesture-required",
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
                "--use-fake-ui-for-media-stream",
                "--use-fake-device-for-media-stream",
                f"--use-file-for-fake-audio-capture={WAV}",
            ]
        )
        rows, errs = run_floor(browser, base, "floor")
        out["floor"] = rows
        bad += check_floor(rows, False) + ([f"Console-Errors: {errs}"] if errs else [])
        rrows, rerrs = run_floor(browser, base, "floor-rm", reduced_motion="reduce")
        out["floor_reduced"] = rrows
        bad += check_floor(rrows, True) + ([f"Console-Errors (reduced): {rerrs}"] if rerrs else [])
        arows, aerrs = run_motion(browser, base, "audio", True)
        out["audio"] = arows
        bad += [
            f"{r['style']}: Bewegung mit Ton {r['motion']} < {MIN_MOTION}"
            for r in arows
            if r["motion"] < MIN_MOTION
        ]
        if aerrs:
            bad.append(f"Console-Errors (audio): {aerrs}")
        if IDLE:
            out["idle"], _ = run_motion(browser, base, "idle", False)
        for akku in ("normal", "eco"):
            p = perf(browser, base, akku)
            out[f"perf_{akku}"] = p
            print(f"  perf {akku}: {json.dumps(p)}")
            if p["akku"] != akku:
                bad.append(f"perf: Akku {p['akku']} statt {akku}")
            if p["errors"]:
                bad.append(f"Console-Errors (perf {akku}): {p['errors']}")
        browser.close()
    srv.shutdown()
    if OUT:
        Path(OUT).write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for b in bad:
        print("  - " + b)
    if EXPECT_MAIN:
        red = any("wirksam" in b for b in bad)
        print("Positivkontrolle: main " + ("rot wie erwartet" if red else "NICHT rot"))
        return 0 if red else 1
    print("PASS" if not bad else "FAIL")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(run())
