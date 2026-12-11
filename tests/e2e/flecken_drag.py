"""E2E (headless Chromium): Regler "Flecken" beim Ziehen, kein Flackern, kein Pendeln.

Produktentscheidung 07.10.: Beim Ziehen des Reglers "Flecken" (früher Cluster) flackert die Optik
links, rechts, links, rechts; die Farben springen ständig die Position (Erde: die
Landinsel pendelt). Nach einmal Bewegen bleibt die Sortierung durcheinander.

Je Style wird der Regler wie von Hand in 20 Schritten hin und her gezogen
(0,2 -> 0,9 in 10 Schritten, zurück auf 0,3 in 10 Schritten, je 80 ms ein
input-Event, am Ende change wie beim Loslassen). Gemessen wird die Farbe von 1500
Partikeln in JEDEM Bild:
  rate     größte Farbänderung (Summe RGB) je Partikel pro 16,7 ms (weich statt Sprung)
  flip     Anteil Partikel, die innerhalb EINER Zugrichtung hin und her springen
           (in 500 ms viel Weg, kaum Nettoänderung): muss ~0 sein (monoton)
  steps    je Schritt: Anteil Partikel, deren Farbe sich gegenüber dem vorigen Schritt
           deutlich ändert (Ausgabe, zur Kontrolle der Monotonie)
  end      Nach dem Loslassen: Anteil Partikel mit anderer Farbe als bei frischem
           Setzen desselben Werts (Style neu gewählt, Regler direkt auf 0,3)

Styles: earth, tiger, mars, jupiter und Inhabers "watermelon" (Meine Styles, Inseln).
Styles mit fester Geometrie (Planeten mit Bändern) zeigen den Regler ausgegraut mit
Hinweis "Bei diesem Style fest"; dort prüft der Test: Regler gesperrt, Hinweis
sichtbar, ein dennoch ausgelöstes input-Event ändert keine Farbe.

Interne Werte liest der Test über einen nur im Test eingespritzten eval-Haken
(ring_optics.ANCHOR), die Seite selbst bekommt keinen Test-Code.

Lauf: python3 tests/e2e/flecken_drag.py                    (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main python3 tests/e2e/flecken_drag.py
      (Positivkontrolle: auf main rot, Exit 0 heißt "wie erwartet rot")
      VH_SHOTS=/verzeichnis  Bildserie beim Ziehen (Erde, Tiger) als Kontaktbogen.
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
import ring_optics as ro  # noqa: E402  (Seite mit eval-Haken, Server, Stubs)
import ring_visibility as rv  # noqa: E402

WEB = Path(os.environ.get("VH_WEB") or Path(__file__).resolve().parents[2] / "web")
rv.WEB = WEB
ro.WEB = WEB
EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
SHOTS = os.environ.get("VH_SHOTS")
OUT = os.environ.get("VH_OUT")
MY = "def-muxb03s6j"   # Inhabers "watermelon" (web/default-styles.js, Inseln; seit 08.10. eingebaut)
STYLES = ["earth", "tiger", "mars", "jupiter", MY]
FIXED = {"mars", "jupiter"}   # Bänder: Regler hat keine Wirkung -> ausgegraut
FWD = [round(0.2 + 0.07 * k, 2) for k in range(1, 11)]   # 0,27 .. 0,9
BACK = [round(0.9 - 0.06 * k, 2) for k in range(1, 11)]  # 0,84 .. 0,3
END = BACK[-1]
STEP_MS = 80
# Grenzen aus Messung 07.10. (headless, 10..25 Bilder/s): main earth/watermelon Sprung
# 0,70..1,58, Pendeln 0,22..0,95, Ende 0,17..0,35. Mit Fix in Ruhe (Regler steht)
# Sprung 0,14..0,41 (Gleiten kontrastreicher Inseln bei wenigen Bildern/s), Pendeln 0.
# Rest-Pendeln beim Ziehen (Rang 0,2..3,2 %, main 86..100 %): die Inselgröße ändert sich (Rauschfeld
# skaliert) und die Inseln driften weiter, Kanten wandern dabei über einzelne Partikel.
RATE_MAX = 0.50    # Summe RGB je Partikel pro 16,7 ms; harter Sprung (main) 0,7..1,6
FLIP_MAX = 0.06    # Partikel, deren Rang innerhalb einer Zugrichtung pendelt (Fell: Farbe)
END_MAX = 0.01     # Partikel mit anderem Rang (> 20 von 1024) als frisch gesetzt

SET_JS = """([c, ev]) => { const el = document.getElementById('cluster');
  el.value = String(c); el.dispatchEvent(new Event(ev || 'input', { bubbles: true })); }"""

SNAP_JS = """() => { const E = window.__vhEval, col = E('geo.attributes.color.array'), n = E('vhEffectiveN()');
  const fb = E('freqBin'), out = [], rk = [];
  for (let k = 0; k < 1500; k++) { const i = (k * 7919) % n; if (E('lift')[i] > E('SAT_LIFT')) continue;
    out.push(col[i*3], col[i*3+1], col[i*3+2]); rk.push(fb[i]); } return [out, rk]; }"""

DRAG_JS = """async ([fwd, back, stepMs]) => {
  const E = window.__vhEval, col = E('geo.attributes.color.array'), n = E('vhEffectiveN()'), el = document.getElementById('cluster');
  const idx = []; for (let k = 0; k < 1500; k++) { const i = (k * 7919) % n; if (!(E('lift')[i] > E('SAT_LIFT'))) idx.push(i); }
  const snap = () => { const c = new Float32Array(idx.length * 3); idx.forEach((i, k) => { c[k*3] = col[i*3]; c[k*3+1] = col[i*3+1]; c[k*3+2] = col[i*3+2]; }); return c; };
  const D = (a, b, k) => Math.abs(a[k*3]-b[k*3]) + Math.abs(a[k*3+1]-b[k*3+1]) + Math.abs(a[k*3+2]-b[k*3+2]);
  const fb = E('freqBin'), ranks = [];
  const snaps = [], ts = [], seg = [], stepEnd = [];
  let segCur = 0, rate = 0, tp = performance.now(), prev = null, done = false;
  const f = () => { const tn = performance.now(), st = Math.max(1, (tn - tp) / 16.7); tp = tn; const cur = snap();
    if (prev) for (let k = 0; k < idx.length; k++) { const d = D(cur, prev, k) / st; if (d > rate) rate = d; }
    ranks.push(Int16Array.from(idx, (i) => fb[i])); snaps.push(cur); ts.push(tn); seg.push(segCur); prev = cur; if (!done) requestAnimationFrame(f); };
  requestAnimationFrame(f);
  const wait = (ms) => new Promise(r => setTimeout(r, ms));
  await wait(100);
  while (snaps.length < 3) await wait(20);
  const disabled = el.disabled;
  for (const [s, vals] of [[1, fwd], [2, back]]) {
    segCur = s;
    for (const v of vals) { el.value = String(v); el.dispatchEvent(new Event('input', { bubbles: true }));
      await wait(stepMs); stepEnd.push(snaps.length - 1); }
  }
  el.dispatchEvent(new Event('change', { bubbles: true }));
  segCur = 3; await wait(900); done = true; await wait(50);
  // Pendeln je Zugrichtung (Segment 1 vor, 2 zurück): in 500 ms Weg > 0,3, Nettoänderung < 30 % davon
  let flip = 0;
  for (let k = 0; k < idx.length; k++) {
    let fl = false;
    for (let a = 0; a + 1 < snaps.length && !fl; a++) { if (seg[a] < 1 || seg[a] > 2) continue;
      let path = 0; for (let b = a + 1; b < snaps.length && ts[b] - ts[a] <= 500 && seg[b] === seg[a]; b++) { path += D(snaps[b], snaps[b - 1], k);
        if (path > 0.3 && D(snaps[b], snaps[a], k) < 0.3 * path) { fl = true; break; } } }
    if (fl) flip++;
  }
  // dasselbe auf dem Rang (freqBin = Platz in der Insel-Ordnung, Farbe = Bucket des Rangs):
  // Paletten mit abwechselnden Farben (rot, grün, rot) wechseln bei monoton wanderndem Rang
  // mehrfach die Farbe, das ist kein Pendeln. Rang-Weg > 100 von 1024, Netto < 30 %.
  let flipR = 0;
  for (let k = 0; k < idx.length; k++) {
    let fl = false;
    for (let a = 0; a + 1 < ranks.length && !fl; a++) { if (seg[a] < 1 || seg[a] > 2) continue;
      let path = 0; for (let b = a + 1; b < ranks.length && ts[b] - ts[a] <= 500 && seg[b] === seg[a]; b++) { path += Math.abs(ranks[b][k] - ranks[b - 1][k]);
        if (path > 100 && Math.abs(ranks[b][k] - ranks[a][k]) < 0.3 * path) { fl = true; break; } } }
    if (fl) flipR++;
  }
  // je Schritt: Anteil deutlich geänderter Partikel gegenüber dem vorigen Schritt
  const steps = []; let p0 = snaps[0];
  for (const e of stepEnd) { if (e < 0 || !snaps[e]) { steps.push(-1); continue; } let ch = 0; for (let k = 0; k < idx.length; k++) if (D(snaps[e], p0, k) > 0.15) ch++; steps.push(ch / idx.length); p0 = snaps[e]; }
  return { rate, flip: flip / idx.length, flipRank: flipR / idx.length, steps, frames: snaps.length, disabled, secs: (ts[ts.length - 1] - ts[0]) / 1000 };
}"""

# Sortierung: Rang je Partikel (freqBin), synchron neu gebaut an einer festen Drift-
# Phase, damit nur die Vorgeschichte (Ziehen vs. frisch) einen Unterschied machen kann.
RANK_JS = """() => { const E = window.__vhEval, n = E('vhEffectiveN()'); E('rebuildFreqBins')(1.234);
  const fb = E('freqBin'), rk = []; for (let k = 0; k < 1500; k++) { const i = (k * 7919) % n; if (E('lift')[i] > E('SAT_LIFT')) continue; rk.push(fb[i]); }
  return rk; }"""

FIX_JS = """() => { const el = document.getElementById('cluster'), row = el.closest('.vh-dp-row');
  const h = row && row.querySelector('[data-i18n="dp.cluster.fixed"]');
  return { disabled: el.disabled, hint: h && !h.hidden ? h.textContent : null }; }"""


def _sel(page, style: str) -> None:
    page.evaluate("(p) => { const b = document.querySelector('#vh-design-panel .vh-dp-sw[data-pal=\"' + p + '\"]');"
                  " if (!b) throw new Error('kein Style ' + p); b.click(); }", style)
    time.sleep(1.0)


def _diff(a: list, b: list) -> float:
    n = len(a) // 3
    return sum(1 for k in range(n) if abs(a[3*k]-b[3*k]) + abs(a[3*k+1]-b[3*k+1]) + abs(a[3*k+2]-b[3*k+2]) > 0.15) / max(1, n)


def run_style(page, errs: list, style: str) -> dict:
    _sel(page, style)
    page.evaluate(SET_JS, [0.2, "input"])
    page.evaluate(SET_JS, [0.2, "change"])
    time.sleep(1.0)
    fx = page.evaluate(FIX_JS)
    r = page.evaluate(DRAG_JS, [FWD, BACK, STEP_MS])
    dc, dr = page.evaluate(SNAP_JS), page.evaluate(RANK_JS)
    _sel(page, style)
    page.evaluate(SET_JS, [END, "input"])
    page.evaluate(SET_JS, [END, "change"])
    time.sleep(1.0)
    fc, fr = page.evaluate(SNAP_JS), page.evaluate(RANK_JS)
    end_col = _diff(dc[0], fc[0])
    end = sum(1 for a, b in zip(dr, fr, strict=True) if abs(a - b) > 20) / max(1, len(dr))
    if style == "tiger":   # Fell: Farbe kommt aus dem festen Muster, nicht aus dem Rang
        end = end_col
    if style in FIXED:
        good = fx["disabled"] and bool(fx["hint"]) and r["rate"] < 1e-6 and r["flip"] == 0 and not errs
    else:
        flip = r["flip"] if style == "tiger" else r["flipRank"]
        good = (not fx["disabled"]) and r["rate"] <= RATE_MAX and flip <= FLIP_MAX and end <= END_MAX and not errs
    return {**r, "end": end, "end_color": end_col, "fixed": fx, "ok": good, "errors": errs[:3]}


def shots(browser, outdir: Path) -> None:
    from PIL import Image
    outdir.mkdir(parents=True, exist_ok=True)
    for w in (1280,):
        ctx, page, errs = ro._page(browser, w)
        for style in ("earth", "tiger", MY):
            _sel(page, style)
            page.evaluate(SET_JS, [0.2, "input"])
            time.sleep(1.0)
            frames = []
            for v in FWD[:6]:
                page.evaluate(SET_JS, [v, "input"])
                for _ in range(2):
                    frames.append(Image.open(io.BytesIO(page.screenshot())).convert("RGB"))
                    time.sleep(0.04)
            tw, th = 320, 200
            sheet = Image.new("RGB", (tw * 4, th * 3), "black")
            for k, im in enumerate(frames[:12]):
                W, H = im.size
                crop = im.crop((int(W * 0.18), int(H * 0.12), int(W * 0.82), int(H * 0.88))).resize((tw, th))
                sheet.paste(crop, ((k % 4) * tw, (k // 4) * th))
            name = style.replace("def-", "my_")
            sheet.save(outdir / f"drag_{name}_{w}.png")
        ctx.close()


def main() -> int:
    srv, base = rv._serve()
    ro.BASE = base
    res, ok = {}, True
    with sync_playwright() as p:
        b = p.chromium.launch(args=ro.ARGS)
        for w in (1280, 390):
            ctx, page, errs = ro._page(b, w)
            for style in (STYLES if w == 1280 else ["earth", MY]):
                r = run_style(page, errs, style)
                res[f"{w}/{style}"] = r
                ok &= r["ok"]
                print(f"  {w}px {style:14s} {r['frames']} Bilder, Sprung/16,7 ms {r['rate']:.3f} (Grenze {RATE_MAX}), "
                      f"Pendeln Rang {r['flipRank']:.4f} Farbe {r['flip']:.4f} (Grenze {FLIP_MAX}), Ende anders als frisch Rang {r['end']:.4f} "
                      f"(Grenze {END_MAX}) Farbe {r['end_color']:.4f}, "
                      f"gesperrt {r['fixed']['disabled']} Hinweis {r['fixed']['hint']!r} -> {'ok' if r['ok'] else 'ROT'}")
                print("      je Schritt geändert: " + " ".join(f"{x:.2f}" for x in r["steps"]))
            ctx.close()
        if SHOTS:
            shots(b, Path(SHOTS))
        b.close()
    srv.shutdown()
    if OUT:
        Path(OUT).write_text(json.dumps(res, indent=1, default=str))
    if EXPECT_MAIN:
        print("Positivkontrolle main: " + ("rot wie erwartet" if not ok else "GRUEN (Test misst nichts!)"))
        return 0 if not ok else 1
    print("GRUEN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
