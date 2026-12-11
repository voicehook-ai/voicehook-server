"""E2E (headless Chromium, echte GPU): Kick-Latenz der Satelliten im Musikmodus.

Produktentscheidung 18.10.: "kick ist verzögert off beat bitte performance latenz / genauigkeit verbessern".
Synthetische Kicks (120 BPM, Bass-Teppich, Hi-Hats, optional Offbeat-Bassline) gehen in den Analyser des Rings;
gemessen wird in der Haupt-Seite je Bild: erstes Bild mit Satelliten-Ausschlag und dessen Spitze, bezogen auf
den Zeitpunkt, zu dem der Analyser den Kick sieht (Render-Zeit, Median vieler Zeitstempel).

Vorher (main a1caddc): Spitze ~80 ms nach dem Kick (Feder-Anlauf), mit Bassline 6–18 von 36 Kicks verpasst.
Grün: erste Reaktion median ≤ 45 ms (absolut, Fake-Audioausgabe verschiebt den Zeitbezug um ~±25 ms), Abstand
Reaktion → Spitze median ≤ 50 ms (Stoß steigt in ~12 ms an, ohne Nachschwingen; alte Feder ~65 ms), ohne Bassline ≤ 1 verpasst, mit Bassline ≤ 3 verpasst, ≤ 3 Fehlalarme.

Headless mit --disable-audio-output (sonst steht die Audio-Uhr ohne Ausgabegerät).
Lauf: python3 tests/e2e/kick_latency.py      (Exit 0 = grün; Metal, kein sichtbares Fenster)
"""

from __future__ import annotations

import statistics as S
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exp_styles_check as E  # noqa: E402

JS = r"""
async () => {
  const ctx = new AudioContext(); await ctx.resume();
  const an = ctx.createAnalyser(); an.fftSize = 2048;   // wie voice.html vhExpAudio; das Lab stellt im Musikmodus selbst auf 1024 an.smoothingTimeConstant = 0;
  const g = ctx.createGain(); g.connect(an);
  // Bass-Teppich (55 Hz leise) + Kicks + Hi-Hats
  const pad = ctx.createOscillator(); pad.frequency.value = 55; const pg = ctx.createGain(); pg.gain.value = 0.08; pad.connect(pg).connect(g); pad.start();
  const kicks = [], t0 = ctx.currentTime + 1.0;
  for (let i = 0; i < 40; i++) {
    const t = t0 + i * 0.5; kicks.push(t);
    const o = ctx.createOscillator(), kg = ctx.createGain();
    o.frequency.setValueAtTime(120, t); o.frequency.exponentialRampToValueAtTime(45, t + 0.12);
    kg.gain.setValueAtTime(0, t); kg.gain.linearRampToValueAtTime(0.9, t + 0.003); kg.gain.exponentialRampToValueAtTime(0.001, t + 0.35);
    o.connect(kg).connect(g); o.start(t); o.stop(t + 0.4);
    const n = ctx.createBufferSource(), b = ctx.createBuffer(1, 2205, 44100), d = b.getChannelData(0); for (let k = 0; k < d.length; k++) d[k] = (Math.random() * 2 - 1) * Math.exp(-k / 300);
    n.buffer = b; const hp = ctx.createBiquadFilter(); hp.type = 'highpass'; hp.frequency.value = 7000; const ng = ctx.createGain(); ng.gain.value = 0.3;
    n.connect(hp).connect(ng).connect(g); n.start(t + 0.25);
    if (window.__vhBassline) {   // Offbeat-Bassline (House): Sägezahn 55–82 Hz auf der Achtel nach dem Kick
      const bo = ctx.createOscillator(), bg = ctx.createGain(), lp = ctx.createBiquadFilter(); bo.type = 'sawtooth';
      bo.frequency.value = [55, 55, 73.4, 82.4][i % 4]; lp.type = 'lowpass'; lp.frequency.value = 400;
      bg.gain.setValueAtTime(0, t + 0.25); bg.gain.linearRampToValueAtTime(0.35, t + 0.26); bg.gain.setValueAtTime(0.35, t + 0.45); bg.gain.linearRampToValueAtTime(0, t + 0.48);
      bo.connect(lp).connect(bg).connect(g); bo.start(t + 0.25); bo.stop(t + 0.5);
    }
  }
  window.vhExpAudio = () => an;
  if (window.vhExpBassSrc !== undefined) window.vhExpBassSrc = g;   // optionaler Tiefbass-Pfad
  window.__vhTestSrc = g;
  document.body.classList.add('vh-mode-music');
  const L = document.getElementById('vh-exp-ring').contentWindow.__lab;
  const offs = [];
  const lat = (ctx.outputLatency || 0) + (ctx.baseLatency || 0);
  const wall0 = performance.now();   // Notbremse: Audio-Uhr steht (headless ohne Ausgabegerät)
  const react = [], peaks = []; let lastN = L.U.uSatN.value, pk = null;
  await new Promise(res => {
    const loop = () => {
      const ts = ctx.getOutputTimestamp(); if (ts.contextTime > 0) offs.push(performance.timeOrigin + ts.performanceTime - ts.contextTime * 1000);
      const now = performance.timeOrigin + performance.now(), k = L.satK, n = L.U.uSatN.value;
      if (n !== lastN) { if (pk) peaks.push(pk.at); react.push(now); pk = { v: k, at: now }; lastN = n; }   // neuer Kick sichtbar
      else if (pk && k > pk.v) pk = { v: k, at: now };
      if (ctx.currentTime > t0 + 40 * 0.5 + 0.5 || performance.now() - wall0 > 40000) { if (pk) peaks.push(pk.at); return res(); } requestAnimationFrame(loop);
    }; loop();
  });
  offs.sort((a, b) => a - b); const off = offs[offs.length >> 1];
  const kp = kicks.map(t => off + (t - lat) * 1000), out = { det: [], peak: [], missed: 0, extra: 0, lat: lat * 1000 };
  for (const k of kp.slice(4)) {
    const d = react.find(b => b >= k - 40 && b < k + 300); if (d === undefined) out.missed++; else out.det.push(d - k);
    const p = peaks.find(b => b >= k - 40 && b < k + 400); if (p !== undefined) out.peak.push(p - k);
  }
  out.extra = react.filter(b => !kp.some(k => b >= k - 40 && b < k + 300)).length;
  return out;
}
"""


def _run(b, base, bassline: bool) -> dict:
    p = b.new_context(
        locale="de-DE", viewport={"width": 1280, "height": 800}, device_scale_factor=2
    ).new_page()
    E._route(p)
    p.goto(base + "/voice.html?exp=1", wait_until="load")
    p.wait_for_function(
        "() => { const f = document.getElementById('vh-exp-ring'); return !!(f && f.contentWindow.__lab && f.contentWindow.__lab.api && document.querySelector('.vh-dpx-modes')); }",
        timeout=30000,
    )
    time.sleep(2)
    if bassline:
        p.evaluate("() => { window.__vhBassline = true; }")
    o = p.evaluate(JS)
    p.context.close()
    return o


def main() -> int:
    srv, base = E._serve()
    bad: list[str] = []
    with sync_playwright() as pw:
        b = pw.chromium.launch(
            headless=True,
            args=[
                "--use-angle=metal",
                "--enable-gpu",
                "--ignore-gpu-blocklist",
                "--autoplay-policy=no-user-gesture-required",
                "--disable-audio-output",
            ],
        )
        for bassline in (False, True):
            o = _run(b, base, bassline)
            tag = "mit Bassline" if bassline else "ohne Bassline"
            pk = S.median(o["peak"]) if o["peak"] else 999
            rc = S.median(o["det"]) if o["det"] else 999
            print(
                f"{tag}: Reaktion median {rc:.0f} ms · Spitze median {pk:.0f} ms (n={len(o['peak'])})"
                f" · verpasst {o['missed']} · Fehlalarme {o['extra']}"
            )
            gap = pk - rc
            print(f"   Abstand Reaktion → Spitze median {gap:.0f} ms")
            if rc > 45:
                bad.append(f"{tag}: Reaktion {rc:.0f} ms nach dem Kick")
            if gap > 50:
                bad.append(f"{tag}: Spitze {gap:.0f} ms nach der Reaktion")
            if o["missed"] > (3 if bassline else 1):
                bad.append(f"{tag}: {o['missed']} Kicks verpasst")
            if o["extra"] > 3:
                bad.append(f"{tag}: {o['extra']} Fehlalarme")
        b.close()
    srv.shutdown()
    if bad:
        print("ROT:")
        for x in bad:
            print("  -", x)
        return 1
    print("GRÜN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
