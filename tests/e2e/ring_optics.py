"""E2E (headless Chromium): Ring-Optik, Regressionstest für drei wiederkehrende Bugs.

Produktentscheidung 06.10.:
  1  Fell -> Normal: Ring wieder überblendet (zu hell, Punkte fließen ineinander).
     Prüft je Normal-Style (Verlauf "ice", Inseln "lagoon") und je Fell (Zebra,
     Giraffe, Leopard, Tiger): Render-Zustand nach Normal -> Fell -> Normal ist
     IDENTISCH mit dem frisch geladenen Normal-Style (alle renderrelevanten Werte,
     auch interne: Blending, Punktgröße, Fell-LUTs, Korn-Jitter, laufender
     Farb-Übergang), dazu mittlere Luminanz und Anteil gesättigter Pixel des
     Canvas innerhalb einer Toleranz. Plus Wechsel mitten im Zufalls-Übergang
     (Fell -> Zufall -> sofort Normal).
  2  Zufallsfarben: harte Farbinseln statt Verläufe. 50 feste Seeds, mittleres
     Delta E (CIE76, Lab) zwischen räumlich benachbarten Partikeln im Ring.
  3  Farbbewegung ruckelt ("tack tack tack"). 10 s rAF-Deltas, Long Tasks und die
     Farbe von 600 Partikeln je Bild, bei 1280 px und 390 px (Handy-Emulation):
     die Farbe muss sich JEDES Bild ändern (keine stehenden Bilder mit Sprung alle
     ~200 ms) und der größte Sprung je Bild klein und proportional zu dt sein.
  4  Cluster-Regler "diffus <-> gruppiert" wirkt nach Zufall und bei Paletten-Inseln
     nicht (Produktentscheidung 06.10.). Sweep 0..1 je Style (Verlauf, Inseln, Gletscher, Felle)
     und nach Zufall (Inseln und Fell), bei 1280 und 390 px: Regler = Renderer-Wert
     (vhCluster) = Anzeige, mittleres Delta E benachbarter Partikel fällt monoton
     (Rangkorrelation, kein Anstieg je Schritt über DE_STEP_UP) und deutlich
     (Spanne >= SPAN_MIN je Style-Art).
  5  Inseln springen beim Wandern (Produktentscheidung 06.10., gruppiert): Cluster 1, 90 Bilder.
     Größte Farbänderung je Partikel pro 16,7 ms (Inselwechsel blendet über statt
     umzuspringen) und Partikel, die zwischen zwei Inseln hin und her springen
     (Weg viel länger als Nettoänderung).

Interne Werte liest der Test über einen nur im Test eingespritzten eval-Haken im
Modul (gleicher Anker auf main und Zweig), die Seite selbst bekommt keinen Test-Code.

Lauf: python3 tests/e2e/ring_optics.py                    (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main python3 tests/e2e/ring_optics.py
      (Positivkontrolle: auf main sind 3, 4 und 5 rot, Exit 0 heißt "wie erwartet rot")
      VH_ONLY=1,2,3,4,5 wählt Teile aus. Werte: VH_OUT=/datei.json (optional).
"""

from __future__ import annotations

import io
import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ring_visibility as rv  # noqa: E402  (Server + API-Stubs wiederverwenden)

WEB = Path(os.environ.get("VH_WEB") or Path(__file__).resolve().parents[2] / "web")
rv.WEB = WEB
EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
# Standard 2,3,4,5: Teil 2 prüft die Zufalls-Verläufe aus #161 (vhBlend, seit fix/ring-optik
# auf main). Teil 1 ersetzt ring_roundtrip.py (Inhabers earth/fire, 320/390/1280 px).
ONLY = set((os.environ.get("VH_ONLY") or "2,3,4,5").split(","))
OUT = os.environ.get("VH_OUT")
FURS = ["zebra", "giraffe", "leopard", "tiger"]
NORMALS = ["ice", "lagoon"]
ARGS = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
ANCHOR = "window.vhRandomPalette = vhRandomPalette;"
HOOK = ANCHOR + "\nwindow.__vhEval = (s) => eval(s);"

# Alle renderrelevanten Werte (fehlt einer auf main, steht null).
STATE_JS = """() => {
  const E = window.__vhEval, g = (k) => { try { const v = E(k); return v === undefined ? null : v; } catch (_) { return null; } };
  const arr = (v) => v ? Array.from(v).map(x => Math.round(x * 1e4) / 1e4) : null;
  const sum = (v) => v ? Array.from(v).reduce((a, b) => a + b, 0) : null;
  const sh = g('mat.userData.shader');
  return {
    palette: g('lastPaletteForSpatial'), spatial: g('spatialMode'),
    spatialLUT: !!g('spatialBucketLUT'), litJitter: !!g('spatialLitJitter'), furSoft: g('spatialFurSoftness'),
    hues: arr(g('discreteHues')), sats: arr(g('discreteSats')), lits: arr(g('discreteLits')),
    bucketLUT: sum(g('discreteBucketLUT')), dScale: g('discreteScale'), blend: g('vhBlendOn'),
    tween: !!g('vhPalTween'),
    blending: g('mat.blending'), size: g('mat.size'), sizeMul: sh ? Math.round(sh.uniforms.uSizeMul.value * 1e4) / 1e4 : null,
    colorBoost: g('colorBoost'), litMul: g('litMul'), hueStart: g('hueStart'), hueRange: g('hueRange'),
    satFloor: g('satFloor'), satH: g('satColorH'), satS: g('satColorS'), satL: g('satColorL'), hueShift: g('hueShift'),
    activeN: g('activeN'), drawN: g('vhEffectiveN()'), pcPalette: g('vhPcPalette'), akku: g('vhAkku'), custom: g('vhAkkuCustomOn'),
    intensity: g('intensity'), ringFx: g('ringFx'), sat: g('satFraction'), cluster: g('vhCluster'),
    island: g('islandStrength'), density: g('patternDensity'), pc: document.getElementById('particle-count').value,
  };
}"""


def _lum_stats(page) -> dict:
    import numpy as np
    from PIL import Image

    vals = []
    for _ in range(5):
        a = np.asarray(Image.open(io.BytesIO(page.screenshot())).convert("RGB")).astype("float32") / 255
        lum = 0.2126 * a[..., 0] + 0.7152 * a[..., 1] + 0.0722 * a[..., 2]
        vals.append((float(lum.mean()), float((a.max(-1) > 0.97).mean()), float((lum > 0.85).mean())))
        time.sleep(0.2)
    m = [sum(v[k] for v in vals) / len(vals) for k in range(3)]
    return {"lum": round(m[0], 5), "sat_px": round(m[1], 5), "white_px": round(m[2], 5)}


def _page(browser, w: int):
    ctx = browser.new_context(viewport={"width": w, "height": 800}, is_mobile=w < 500, has_touch=w < 500)
    page = ctx.new_page()
    rv._route(page)
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)

    def inject(route):
        r = route.fetch()
        body = r.text()
        if ANCHOR not in body:
            raise SystemExit("eval-Anker fehlt in voice.html")
        route.fulfill(response=r, body=body.replace(ANCHOR, HOOK))

    page.route("**/", inject)
    page.route("**/voice.html", inject)
    page.goto(BASE + "/")
    page.wait_for_function("() => window.__vhEval && window.vhRingPerf && window.vhRingPerf.n > 20")
    time.sleep(1.0)
    return ctx, page, errs


def _click(page, pal: str, wait: float = 1.2) -> None:
    page.evaluate("(p) => document.querySelector('.vh-dp-sw[data-pal=\"' + p + '\"]').click()", pal)
    time.sleep(wait)


def _diff(a: dict, b: dict) -> dict:
    return {k: (a.get(k), b.get(k)) for k in a if a.get(k) != b.get(k)}


def bug1(browser) -> tuple[bool, dict]:
    ok, res = True, {}
    for normal in NORMALS:
        ctx, page, errs = _page(browser, 1280)
        if normal != "ice":
            _click(page, normal)
        # frischer Ladezustand des Normal-Styles: Reload mit gespeichertem Style
        page.reload()
        page.wait_for_function("() => window.__vhEval && window.vhRingPerf && window.vhRingPerf.n > 20")
        time.sleep(1.5)
        s0, c0 = page.evaluate(STATE_JS), _lum_stats(page)
        res[f"{normal}/fresh"] = c0
        for fur in FURS + ["race"]:
            if fur == "race":   # Fell -> Zufall (Übergang läuft 450 ms) -> sofort Normal
                _click(page, "tiger")
                page.evaluate("(p) => { window.vhApplyRandom(); document.querySelector('.vh-dp-sw[data-pal=\"' + p + '\"]').click(); }", normal)
                time.sleep(1.5)
            else:
                _click(page, fur)
                _click(page, normal, 1.5)
            s1, c1 = page.evaluate(STATE_JS), _lum_stats(page)
            d = _diff(s0, s1)
            dl = abs(c1["lum"] - c0["lum"])
            ds = abs(c1["sat_px"] - c0["sat_px"])
            tol_l = 0.003 + 0.12 * c0["lum"]
            tol_s = 0.002 + 0.25 * c0["sat_px"]
            good = not d and dl <= tol_l and ds <= tol_s and not errs
            res[f"{normal}/{fur}"] = {"state_diff": d, **c1, "errors": errs[:3], "ok": good}
            print(f"  [1] {normal} -> {fur:7s} -> {normal}: {'ok ' if good else 'ROT'} lum {c1['lum']:.4f} (frisch {c0['lum']:.4f}) "
                  f"sat_px {c1['sat_px']:.4f} ({c0['sat_px']:.4f}) diff={d} err={errs[:1]}")
            ok &= good
            if errs:   # Folgefehler nicht in den nächsten Fall tragen
                page.reload()
                page.wait_for_function("() => window.__vhEval && window.vhRingPerf && window.vhRingPerf.n > 20")
                time.sleep(1.5)
                errs.clear()
        ctx.close()
    return ok, res


DE_JS = """async (seeds) => {
  const E = window.__vhEval;
  const mul = (a) => () => { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
  const lab = (r, g, b) => { const L = (c) => { c = Math.max(0, Math.min(1, c)); return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); };
    r = L(r); g = L(g); b = L(b);
    const x = (r * 0.4124 + g * 0.3576 + b * 0.1805) / 0.95047, y = r * 0.2126 + g * 0.7152 + b * 0.0722, z = (r * 0.0193 + g * 0.1192 + b * 0.9505) / 1.08883;
    const f = (t) => t > 0.008856 ? Math.cbrt(t) : 7.787 * t + 16 / 116;
    return [116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))]; };
  const frames = (n) => new Promise(res => { const s = () => (--n <= 0 ? res() : requestAnimationFrame(s)); requestAnimationFrame(s); });
  const measure = () => {
    const col = E('geo.attributes.color.array'), o = E('orig'), lift = E('lift'), SL = E('SAT_LIFT'), n = E('vhEffectiveN()');
    const R = 0.20, RMIN = 0.05, C = R / 2, grid = new Map(), key = (x, y, z) => Math.floor(x / C) + ',' + Math.floor(y / C) + ',' + Math.floor(z / C);
    const ids = []; for (let i = 0; i < n; i++) if (!(lift[i] > SL)) { ids.push(i); const k = key(o[i*3], o[i*3+1], o[i*3+2]); (grid.get(k) || grid.set(k, []).get(k)).push(i); }
    const labs = new Map(), lb = (i) => labs.get(i) || labs.set(i, lab(col[i*3], col[i*3+1], col[i*3+2])).get(i);
    let s = 0, m = 0, hard = 0;
    for (let q = 0; q < 1500; q++) {
      const i = ids[(q * 7919) % ids.length], x = o[i*3], y = o[i*3+1], z = o[i*3+2];
      // Nachbar = Partikel im Sichtabstand (RMIN..R Welteinheiten, wenige Punktbreiten)
      const cand = [];
      for (let a = -2; a <= 2; a++) for (let b = -2; b <= 2; b++) for (let c = -2; c <= 2; c++) {
        const L = grid.get((Math.floor(x / C) + a) + ',' + (Math.floor(y / C) + b) + ',' + (Math.floor(z / C) + c)); if (!L) continue;
        for (const j of L) { const d = (o[j*3]-x)**2 + (o[j*3+1]-y)**2 + (o[j*3+2]-z)**2; if (d >= RMIN * RMIN && d <= R * R) cand.push(j); }
      }
      if (!cand.length) continue;
      const best = cand[(q * 31) % cand.length];
      const A = lb(i), B = lb(best), de = Math.hypot(A[0]-B[0], A[1]-B[1], A[2]-B[2]);
      s += de; m++; if (de > 25) hard++;
    }
    return [s / m, hard / m];
  };
  const out = [];
  for (const seed of seeds) {
    const pal = window.vhRandomPalette('ice', mul(seed), 'islands');
    E('vhRegisterPalette')('rnd', pal); E('applyPalette')('rnd');
    await frames(3);
    const [de, hard] = measure();
    out.push({ seed, de: Math.round(de * 100) / 100, hard: Math.round(hard * 1000) / 1000, scheme: pal.scheme });
  }
  E('applyPalette')('ice'); await frames(3);
  const [deIce, hardIce] = measure();
  return { seeds: out, ice: { de: deIce, hard: hardIce } };
}"""

# Nachbarn im Sichtabstand 0,05..0,20 Welteinheiten, Cluster 0,5. Gemessen 09.10.
# (30 Seeds): main dE 2,0 / harte Kanten 3,3 %, fix/ring-optik dE 0,8 / 0,0 %.
# Gemessen 06.10. (50 Seeds):
# main dE 3,5 / harte Kanten 4,1 %, Fix dE 1,5 / 0,1 %. "ice" (~7) liegt höher, weil
# dort feines Korn (Ton-Jitter je Partikel) mitzählt, keine Inselkanten.
DE_MAX = 2.5     # mittleres Delta E Nachbarn über 50 Seeds
HARD_MAX = 0.01  # Anteil Nachbarpaare mit Delta E > 25 (harte Inselkante)


def bug2(browser) -> tuple[bool, dict]:
    ctx, page, errs = _page(browser, 1280)
    # Grundwert des Cluster-Reglers (0,5): Start-Style earth steht auf 0,06 (diffus,
    # Zufallsrang je Partikel), das misst Streuung statt Inselkanten
    page.evaluate(CL_JS, [0.5, 50])
    r = page.evaluate(DE_JS, list(range(1, 51)))
    ctx.close()
    de = sum(x["de"] for x in r["seeds"]) / len(r["seeds"])
    hard = sum(x["hard"] for x in r["seeds"]) / len(r["seeds"])
    worst = max(r["seeds"], key=lambda x: x["de"])
    ok = de < DE_MAX and hard < HARD_MAX and not errs
    print(f"  [2] Zufall 50 Seeds: mittleres dE Nachbarn {de:.2f} (Grenze {DE_MAX}), harte Kanten {hard:.3f} "
          f"(Grenze {HARD_MAX}), schlechtester Seed {worst}, Referenz ice dE {r['ice']['de']:.2f} -> {'ok' if ok else 'ROT'}")
    return ok, {"de_mean": de, "hard_mean": hard, "ice": r["ice"], "worst": worst, "errors": errs[:3]}


FRAME_JS = """async (secs) => {
  const E = window.__vhEval, col = E('geo.attributes.color.array');
  const idx = []; for (let k = 0; k < 600; k++) { const i = (k * 7919) % E('vhEffectiveN()'); if (!(E('lift')[i] > E('SAT_LIFT'))) idx.push(i); }
  const lt = []; try { new PerformanceObserver(l => l.getEntries().forEach(e => lt.push([e.startTime, e.duration]))).observe({ type: 'longtask' }); } catch (_) {}
  let prev = null, last = performance.now(), ck = E('clock'); const out = []; const t0 = last;
  await new Promise(res => { const f = () => { const now = performance.now();
    const cur = new Float32Array(idx.length * 3); idx.forEach((i, k) => { cur[k*3] = col[i*3]; cur[k*3+1] = col[i*3+1]; cur[k*3+2] = col[i*3+2]; });
    if (prev) { let s = 0, mx = 0; for (let k = 0; k < idx.length; k++) { const d = Math.abs(cur[k*3]-prev[k*3]) + Math.abs(cur[k*3+1]-prev[k*3+1]) + Math.abs(cur[k*3+2]-prev[k*3+2]); s += d; if (d > mx) mx = d; }
      const c2 = E('clock'); out.push([now - t0, now - last, s / idx.length, mx, c2 - ck]); ck = c2; }
    prev = cur; last = now; if (now - t0 < secs * 1000) requestAnimationFrame(f); else res(); };
    requestAnimationFrame(f); });
  return { frames: out, longtasks: lt.map(x => [x[0] - t0, x[1]]), ms: window.vhRingPerf.ms };
}"""


# Fälle für Teil 3: Startzustand und Feuer auf "fein" (07.10.: blinkt wie eine
# Lichterkette, Zufallsanteil je Partikel wurde alle 0,18 s neu gewürfelt) sowie
# Erde gruppiert (Inseln wandern "Takt-Takt-Takt").
FRAME_CASES = [("start", None, None), ("fire-fein", "fire", 0.04), ("earth-grob", "earth", 1.0)]


JUMP_ISL = 0.40   # Inseln: Gleiten je 16,7 ms (main: harter Wechsel 0,99..1,48 je Bild)


def bug3(browser) -> tuple[bool, dict]:
    ok, res = True, {}
    for w, (name, pal, cl) in [(w, c) for w in (1280, 390) for c in FRAME_CASES]:
        ctx, page, errs = _page(browser, w)
        if pal:
            _click(page, pal, 0.8)
            page.evaluate(CL_JS, [cl, 900])
        r = page.evaluate(FRAME_JS, 10 if name == "start" else 5)
        ctx.close()
        f = r["frames"]
        dts = sorted(x[1] for x in f)
        med = dts[len(dts) // 2]
        # nur Bilder, in denen die Simulation lief (bei 60 Bildern/s gibt es Bilder ohne Sim-Schritt)
        fs = [x for x in f if len(x) < 5 or x[4] > 0] or f
        still = sum(1 for x in fs if x[2] < 1e-7) / len(fs)
        mxj = max(x[3] for x in f)
        rate = max(x[2] / max(x[1], 1.0) for x in f)
        ch = [x[0] for x in f if x[2] > 1e-7]
        iv = sorted(b - a for a, b in zip(ch, ch[1:], strict=False)) or [0]
        lt = r["longtasks"]
        # Paletten-Inseln: Partikel wechseln die Insel und gleiten dabei (~400 ms), der
        # größte Schritt je Bild ist dort das Gleiten (harter Wechsel auf main ~1).
        # Start-Style ist Erde. Dort Sprung je 16,7 ms (Bild mit mehreren Sim-Schritten).
        isl = pal != "fire"
        mxn = max(x[3] / max(1.0, x[1] / 16.7) for x in f)
        good = still < 0.10 and (mxn < JUMP_ISL if isl else mxj < 0.02) and len(lt) <= 3 and not errs
        res[f"{w}/{name}"] = {"frames": len(f), "dt_med": med, "dt_p95": dts[int(len(dts) * 0.95)], "dt_max": dts[-1],
                  "still_frames": still, "max_jump": mxj, "rate_per_ms": rate, "change_interval_med": iv[len(iv) // 2],
                  "longtasks": lt[:5], "work_ms": r["ms"], "max_jump_per_16ms": mxn, "ok": good}
        print(f"  [3] {w}px {name}: {len(f)} Bilder, dt median {med:.1f} p95 {res[f'{w}/{name}']['dt_p95']:.1f} max {dts[-1]:.1f} ms, "
              f"Bilder ohne Farbänderung {still:.0%}, Farbwechsel alle {iv[len(iv) // 2]:.0f} ms, "
              f"größter Sprung/Partikel {mxj:.3f} (je 16,7 ms {mxn:.3f}), Long Tasks {len(lt)}, Arbeit/Bild {r['ms']:.1f} ms -> {'ok' if good else 'ROT'}")
        ok &= good
    return ok, res


# Messung je Regler-Wert: Regler wie ein Nutzer setzen (input-Event), Inselfarben
# gleiten ~400 ms, dann mittleres Delta E zu Nachbarn im Sichtabstand (wie Teil 2).
CL_JS = """async ([c, waitMs]) => {
  const E = window.__vhEval, el = document.getElementById('cluster');
  const frames = (n) => new Promise(res => { const s = () => (--n <= 0 ? res() : requestAnimationFrame(s)); requestAnimationFrame(s); });
  if (c !== null) { el.value = String(c); el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true })); }   // loslassen: Fellmuster baut erst dann neu
  await new Promise(r => setTimeout(r, waitMs)); await frames(2);
  const lab = (r, g, b) => { const L = (c) => { c = Math.max(0, Math.min(1, c)); return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); };
    r = L(r); g = L(g); b = L(b);
    const x = (r * 0.4124 + g * 0.3576 + b * 0.1805) / 0.95047, y = r * 0.2126 + g * 0.7152 + b * 0.0722, z = (r * 0.0193 + g * 0.1192 + b * 0.9505) / 1.08883;
    const f = (t) => t > 0.008856 ? Math.cbrt(t) : 7.787 * t + 16 / 116;
    return [116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))]; };
  const col = E('geo.attributes.color.array'), o = E('orig'), lift = E('lift'), SL = E('SAT_LIFT'), n = E('vhEffectiveN()');
  const R = 0.20, RMIN = 0.05, C = R / 2, grid = new Map(), key = (x, y, z) => Math.floor(x / C) + ',' + Math.floor(y / C) + ',' + Math.floor(z / C);
  const ids = []; for (let i = 0; i < n; i++) if (!(lift[i] > SL)) { ids.push(i); const k = key(o[i*3], o[i*3+1], o[i*3+2]); (grid.get(k) || grid.set(k, []).get(k)).push(i); }
  let s = 0, m = 0, sh = 0;
  for (let q = 0; q < 2000; q++) {
    const i = ids[(q * 7919) % ids.length], x = o[i*3], y = o[i*3+1], z = o[i*3+2]; const cand = [];
    for (let a = -2; a <= 2; a++) for (let b = -2; b <= 2; b++) for (let cc = -2; cc <= 2; cc++) {
      const L = grid.get((Math.floor(x / C) + a) + ',' + (Math.floor(y / C) + b) + ',' + (Math.floor(z / C) + cc)); if (!L) continue;
      for (const j of L) { const d = (o[j*3]-x)**2 + (o[j*3+1]-y)**2 + (o[j*3+2]-z)**2; if (d >= RMIN * RMIN && d <= R * R) cand.push(j); } }
    if (!cand.length) continue;
    const j = cand[(q * 31) % cand.length], A = lab(col[i*3], col[i*3+1], col[i*3+2]), B = lab(col[j*3], col[j*3+1], col[j*3+2]);
    const de = Math.hypot(A[0]-B[0], A[1]-B[1], A[2]-B[2]); s += de; m++; if (de > 8) sh++;
  }
  const out = el.parentElement.querySelector('output');
  return { c, slider: parseFloat(el.value), shown: out ? out.textContent : null, renderer: E('vhCluster'), de: s / m, sharp: sh / m,
           def: parseFloat(el.getAttribute('value')),
           palette: E('lastPalette'), blend: E('typeof vhBlendOn === "undefined" ? null : vhBlendOn') };
}"""

# Zufall reproduzierbar: fester Seed, Inseln (aus Verlaufs-Style) oder Fell.
RND_JS = """([seed, force]) => { let a = seed; const r = () => { a = (a * 16807) % 2147483647; return a / 2147483647; };
  window.vhApplyRandom(r, force); }"""
CL_STEPS = [round(k * 0.1, 1) for k in range(11)]
DE_STEP_UP = 2.0     # kein späterer Wert über einem früheren + 2 dE (Fell: Neuaufteilung der Zellen)
BLEND_DE_MAX = 4.0        # Zufalls-Verlauf bis Cluster 0,5: mittleres dE Nachbarn (feiner Verlauf bei
# Cluster 0 bis ~3; gestreute Farben auf main ~31, harte Inseln ~20)
BLEND_SHARP_RISE = 0.01   # Anteil Nachbarn dE > 8 steigt von Cluster 0,5 bis 1 mindestens so viel
SPAN_MIN = {"grad": 10.0, "isl": 10.0, "fur": 3.0}   # Leopard: Rosetten ändern nur die Größe (~4 dE)
# Fälle: (Name, Vorbereitung, Art). Zufall nach Reglerwert 0,9 gewürfelt: der
# aktuelle Reglerwert muss danach weiter gelten (Sweep startet vom Ist-Wert).
CL_CASES = [
    ("ice", ("pal", "ice"), "grad"), ("fire", ("pal", "fire"), "grad"),
    ("earth", ("pal", "earth"), "isl"), ("lagoon", ("pal", "lagoon"), "isl"),
    ("zebra", ("pal", "zebra"), "fur"),
    ("giraffe", ("pal", "giraffe"), "fur"), ("leopard", ("pal", "leopard"), "fur"), ("tiger", ("pal", "tiger"), "fur"),
    ("zufall-inseln", ("rnd", 7, "islands"), "blend"), ("zufall-inseln2", ("rnd", 4242, "islands"), "blend"),
    ("zufall-fell", ("rnd", 11, "tiger"), "fur"),
]


def _spearman(xs: list, ys: list) -> float:
    def rk(v):
        o = sorted(range(len(v)), key=lambda k: v[k])
        r = [0.0] * len(v)
        for p, k in enumerate(o):
            r[k] = float(p)
        return r
    a, b = rk(xs), rk(ys)
    n = len(xs)
    return 1 - 6 * sum((a[k] - b[k]) ** 2 for k in range(n)) / (n * (n * n - 1))


def bug4(browser) -> tuple[bool, dict]:
    ok, res = True, {}
    for w, cases in ((1280, CL_CASES), (390, [c for c in CL_CASES if c[0] in ("ice", "earth", "zufall-inseln", "tiger")])):
        ctx, page, errs = _page(browser, w)
        for name, prep, kind in cases:
            # Style-Wahl setzt den Regler auf den Grundwert (Style-Isolation #190: ein Style
            # sieht nach dem Anklicken immer gleich aus); Zufall färbt nur um und darf den
            # Regler nicht verstellen (0,9 nach der Kachel gesetzt, gilt nach dem Würfeln).
            page.evaluate(CL_JS, [0.9, 50])
            if prep[0] == "pal":
                _click(page, prep[1], 0.8)
            else:
                _click(page, "ice", 0.8)
                page.evaluate(CL_JS, [0.9, 50])
                page.evaluate(RND_JS, [prep[1], prep[2]])
                time.sleep(0.8)
            after = page.evaluate(CL_JS, [None, 50])
            want = after["def"] if prep[0] == "pal" else 0.9
            rows = [page.evaluate(CL_JS, [c, 700]) for c in CL_STEPS]
            des = [r["de"] for r in rows]
            sync = all(abs(r["slider"] - r["c"]) < 1e-9 and r["renderer"] is not None and abs(r["renderer"] - r["c"]) < 1e-9
                       and (r["shown"] is None or r["shown"] != "") for r in rows) and abs(after["renderer"] - want) < 1e-9
            if kind == "blend":
                # Zufalls-Verlauf (Produktentscheidung 09.10.): bis 0,5 weich (auch diffus, kein Streuen),
                # darüber werden die Übergänge härter: Anteil scharfer Kanten (dE > 8) steigt.
                shp = [r["sharp"] for r in rows]
                soft = max(des[:6])
                rise = shp[-1] - shp[5]
                good = sync and soft <= BLEND_DE_MAX and rise >= BLEND_SHARP_RISE and not errs
                res[f"{w}/{name}"] = {"de": [round(d, 2) for d in des], "sharp": [round(x, 4) for x in shp], "sync": sync,
                                      "after_random": after["renderer"], "ok": good, "errors": errs[:3]}
                print(f"  [4] {w}px {name:15s} dE " + " ".join(f"{d:.1f}" for d in des)
                      + f"  weich bis 0,5 max {soft:.2f} (Grenze {BLEND_DE_MAX}) scharfe Kanten 0,5 -> 1: "
                      f"{shp[5]:.3f} -> {shp[-1]:.3f} (Anstieg min {BLEND_SHARP_RISE}) Regler=Renderer {sync}"
                      f" -> {'ok' if good else 'ROT'}")
                ok &= good
                continue
            rho = _spearman(CL_STEPS, [-d for d in des])
            # monoton fallend mit Toleranz: kein späterer Wert über einem früheren + DE_STEP_UP
            up = max(max(des[k + 1:]) - des[k] for k in range(len(des) - 1))
            span = des[0] - des[-1]
            good = sync and up <= DE_STEP_UP and span >= SPAN_MIN[kind] and not errs
            res[f"{w}/{name}"] = {"de": [round(d, 2) for d in des], "rho": rho, "up": up, "span": span, "sync": sync,
                                  "after_random": after["renderer"], "ok": good, "errors": errs[:3]}
            print(f"  [4] {w}px {name:15s} dE " + " ".join(f"{d:.1f}" for d in des)
                  + f"  rho {rho:.2f} Anstieg {up:+.2f} Spanne {span:.1f} (min {SPAN_MIN[kind]}) Regler=Renderer {sync}"
                  f" -> {'ok' if good else 'ROT'}")
            ok &= good
        ctx.close()
    return ok, res


# Inselwanderung bei Cluster 1: Farbe von 1500 Partikeln je Bild.
ISL_JS = """async (nfr) => {
  const E = window.__vhEval, col = E('geo.attributes.color.array'), n = E('vhEffectiveN()');
  const idx = []; for (let k = 0; k < 1500; k++) { const i = (k * 7919) % n; if (!(E('lift')[i] > E('SAT_LIFT'))) idx.push(i); }
  const snaps = [], ts = []; let rate = 0, tp = performance.now(), prev = null;
  await new Promise(res => { const f = () => { const tn = performance.now(), st = Math.max(1, (tn - tp) / 16.7); tp = tn;
    const cur = new Float32Array(idx.length * 3); idx.forEach((i, k) => { cur[k*3] = col[i*3]; cur[k*3+1] = col[i*3+1]; cur[k*3+2] = col[i*3+2]; });
    if (prev) for (let k = 0; k < idx.length; k++) { const d = Math.abs(cur[k*3]-prev[k*3]) + Math.abs(cur[k*3+1]-prev[k*3+1]) + Math.abs(cur[k*3+2]-prev[k*3+2]); if (d / st > rate) rate = d / st; }
    snaps.push(cur); ts.push(tn); prev = cur;
    if (snaps.length < nfr) requestAnimationFrame(f); else res(); }; requestAnimationFrame(f); });
  // hin und her: innerhalb von 500 ms viel Weg (> 0,3), aber kaum Nettoänderung
  const D = (a, b, k) => Math.abs(a[k*3]-b[k*3]) + Math.abs(a[k*3+1]-b[k*3+1]) + Math.abs(a[k*3+2]-b[k*3+2]);
  let flip = 0, moved = 0;
  for (let k = 0; k < idx.length; k++) {
    let tot = 0, fl = false;
    for (let a = 0; a + 1 < snaps.length; a++) { tot += D(snaps[a + 1], snaps[a], k);
      let path = 0; for (let b = a + 1; b < snaps.length && ts[b] - ts[a] <= 500; b++) { path += D(snaps[b], snaps[b - 1], k);
        if (path > 0.3 && D(snaps[b], snaps[a], k) < 0.3 * path) { fl = true; break; } }
      if (fl) break; }
    if (tot > 0.3) moved++; if (fl) flip++;
  }
  return { rate, flip: flip / idx.length, moved: moved / idx.length, secs: (ts[ts.length - 1] - ts[0]) / 1000 };
}"""
RATE_MAX = 0.30     # größte Farbänderung (Summe RGB) je Partikel pro 16,7 ms; harter Inselwechsel ~0,5..1
# (Gleiten ~0,13 je Sim-Schritt; ein Bild kann einen Schritt mehr enthalten, als dt/16,7 sagt)
FLIP_MAX = 0.002    # Anteil Partikel, die zwischen zwei Inseln hin und her springen


def bug5(browser) -> tuple[bool, dict]:
    ok, res = True, {}
    for w in (1280, 390):
        ctx, page, errs = _page(browser, w)
        for name, prep in (("earth", ("pal", "earth")), ("lagoon", ("pal", "lagoon")), ("zufall-inseln", ("rnd", 7, "islands"))):
            if prep[0] == "pal":
                _click(page, prep[1], 0.8)
            else:
                _click(page, "ice", 0.8)
                page.evaluate(RND_JS, [prep[1], prep[2]])
            page.evaluate(CL_JS, [1.0, 900])
            r = page.evaluate(ISL_JS, 90)
            good = r["rate"] <= RATE_MAX and r["flip"] <= FLIP_MAX and not errs
            res[f"{w}/{name}"] = {**r, "ok": good, "errors": errs[:3]}
            print(f"  [5] {w}px {name:14s} {r['secs']:.1f} s, größte Änderung/16,7 ms {r['rate']:.3f} (Grenze {RATE_MAX}), "
                  f"hin und her {r['flip']:.4f} (Grenze {FLIP_MAX}), bewegt {r['moved']:.3f} -> {'ok' if good else 'ROT'}")
            ok &= good
        ctx.close()
    return ok, res


def main() -> int:
    global BASE
    srv, BASE = rv._serve()
    out, results = {}, {}
    with sync_playwright() as p:
        b = p.chromium.launch(args=ARGS)
        for k, fn in (("1", bug1), ("2", bug2), ("3", bug3), ("4", bug4), ("5", bug5)):
            if k in ONLY:
                print(f"Bug {k}:")
                results[k], out[k] = fn(b)
        b.close()
    srv.shutdown()
    if OUT:
        Path(OUT).write_text(json.dumps(out, indent=1, default=str))
    if EXPECT_MAIN:
        red = [k for k, v in results.items() if not v]
        print(f"Positivkontrolle main: rot bei {red} (erwartet: alle {sorted(results)})")
        return 0 if len(red) == len(results) else 1
    print("GRUEN" if all(results.values()) else f"ROT: {[k for k, v in results.items() if not v]}")
    return 0 if all(results.values()) else 1


BASE = ""
if __name__ == "__main__":
    sys.exit(main())
