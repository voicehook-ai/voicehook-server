"""E2E (headless Chromium): Style-Isolation, ein Style sieht nach dem Anklicken immer gleich aus.

Produktentscheidung 07.10.: (1) Nach Pluto bleibt ein heller, dichter Fleck im Ring (rechts unten),
auch auf "eye" (Meine Styles, weiß-grau). (2) Pluto nach Fire verhält sich anders als
Pluto nach einem anderen Style: Regler und interne Werte des Vorgängers blieben hängen.

Für jedes Paar A -> B: B nach A gegen frisch geladenes B (neuer Kontext, nur B geklickt):
  - alle Regler (Design-Panel, Inseln, Fellmuster, Farbton) gleich
  - interne Werte (vhStyleState: Partikelzahl, Punktgröße, Bewegung, Leuchten, Satelliten,
    Cluster, Helligkeit, Zoom, Drehung, Muster, Wellen, Dichte, Fell) gleich
  - Partikel-Dichteverteilung über 36 Ringsektoren (lokale Koordinaten, ohne Drehung)
    gleich: Abweichung je Sektor < DENS_TOL
  - Pluto -> eye: Helligkeit über 12 Ringsektoren im Screenshot so gleichmäßig wie bei
    frischem eye (max/median höchstens FLECK_TOL x frisch), kein heller Fleck
0 Console-Errors (404 /api ausgenommen).

Lauf: python3 tests/e2e/style_isolation.py   (Exit 0 = grün)
      VH_SHOTS=/verzeichnis (optional: pluto->eye, fire->pluto, frische Gegenstücke)
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main  (Positivkontrolle: main ist rot)
"""

from __future__ import annotations

import io
import os
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from default_styles import VIEWPORTS, _errors, _route, _serve  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
SHOTS = os.environ.get("VH_SHOTS")
GL_ARGS = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]

# (A, B): eingebaute Styles per data-pal, eigene ("my:") per Name aus Meine Styles
PAIRS = [
    ("fire", "pluto"),
    ("my:fire", "pluto"),
    ("pluto", "my:eye"),
    ("jupiter", "my:eye"),
    ("ocean", "ice"),
    ("my:crockodile", "mars"),
    ("my:eye", "pluto"),
    ("my:wild", "earth"),
    ("my:ultron", "jupiter"),
]
DENS_TOL = 0.004  # Anteil je Sektor (1/36 = 0,028); Pluto-Rest lag bei > 0,01
FLECK_TOL = 1.07  # frisch gegen frisch 0,99 bis 1,01; main pluto->eye 1,13

PICK_JS = """(nm) => {
  const t = nm.startsWith('my:')
    ? [...document.querySelectorAll('#vh-design-panel .vh-dp-sw[data-def]')].find(b => (b.textContent || '').trim() === nm.slice(3))
    : (document.querySelector('#vh-design-panel .vh-dp-sw[data-pal="' + nm + '"]:not([data-my]):not([data-def])')
       // fire/earth: seit 08.10. Inhabers Versionen an Stelle der Grund-Kachel
       || document.querySelector('#vh-design-panel .vh-dp-sw[data-def][data-pal="' + nm + '"]'));
  if (!t) return null; t.click(); return t.dataset.pal; }"""

STATE_JS = """() => {
  const st = window.vhStyleState();
  const ranges = {};
  document.querySelectorAll('#vh-design-panel input[type="range"], #island, #pattern-density, #hue-shift')
    .forEach(el => { ranges[el.id] = parseFloat(el.value); });
  const keys = ['spatial', 'litMul', 'colorBoost', 'n', 'drawN', 'size', 'intensity', 'ringFx', 'ringPulse', 'satFraction',
    'cluster', 'zoom', 'zoomUser', 'hd', 'akku', 'akkuCustom', 'spin', 'island', 'pd', 'hue', 'wave', 'dense',
    'jitter', 'fur', 'scale', 'myZoom', 'pal'];
  const s = {}; keys.forEach(k => { s[k] = st[k] === undefined ? null : st[k]; });
  s.pal = st.palette;
  // Ruhepositionen (orig) statt bewegter Positionen; main kennt B.o nicht -> p
  const B = window.vhRingBuffers(), p = B.o || B.p;
  const n = Math.min(B.n, p.length / 3), K = 36, cnt = new Array(K).fill(0);
  for (let i = 0; i < n; i++) {
    const th = Math.atan2(p[3*i+1], p[3*i]);
    cnt[Math.min(K - 1, Math.floor((th + Math.PI) / (2 * Math.PI) * K))]++;
  }
  return { ranges, s, dens: cnt.map(c => c / n), palette: st.palette };
}"""


def _pick(page, nm: str, ms: int = 900) -> None:
    if page.evaluate(PICK_JS, nm) is None:
        raise AssertionError(f"Kachel {nm} fehlt")
    page.wait_for_timeout(ms)


def _shot(page, name: str) -> bytes:
    """Sichtbares Bild speichern (optional), Messbild nur mit der Ring-Canvas zurückgeben."""
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))
    page.evaluate(
        "() => document.querySelectorAll('body *').forEach(e => { e.style.visibility = e.tagName === 'CANVAS' ? 'visible' : 'hidden'; })"
    )
    return page.screenshot()


def _fleck(png: bytes) -> float:
    """Helligkeit je Ringsektor im Bild: max/median über 12 Sektoren (drehunabhängig)."""
    a = np.asarray(Image.open(io.BytesIO(png)).convert("L"), dtype=np.float32)
    if np.median(a[:8, :8]) > 128:  # helles Theme: dunkle Punkte auf hellem Grund
        a = 255.0 - a
    ys, xs = np.nonzero(a > 40)
    if len(xs) < 200:
        return 0.0
    cx, cy = np.median(xs), np.median(ys)
    yy, xx = np.mgrid[0 : a.shape[0], 0 : a.shape[1]]
    r = np.hypot(xx - cx, yy - cy)
    dd = np.hypot(xs - cx, ys - cy)
    dd = dd[dd < 0.4 * min(a.shape)]  # Reste der Oberfläche (Links, Knöpfe) außen vor
    rmax = np.percentile(dd, 97)
    th = np.arctan2(yy - cy, xx - cx)
    sec = ((th + np.pi) / (2 * np.pi) * 12).astype(int).clip(0, 11)
    m = (r < rmax * 1.05) & (r > rmax * 0.45)
    s = np.bincount(sec[m], weights=a[m], minlength=12)
    return float(s.max() / max(np.median(s), 1e-6))


# Partikel werden beim Laden per Math.random verteilt: fester Startwert, damit frisch
# geladenes B und B nach A dieselbe Ausgangsverteilung haben (Vergleich nur des Styles).
SEED_JS = """(() => { let a = 0x9e3779b9;
  Math.random = () => { a |= 0; a = (a + 0x6d2b79f5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; })();"""


def _new(browser, args: dict):
    ctx = browser.new_context(locale="de-DE", **args)
    ctx.add_init_script(SEED_JS)
    page = ctx.new_page()
    errs = _errors(page)
    _route(page)
    return ctx, page, errs


def _load(page, url: str) -> None:
    page.goto(url)
    page.wait_for_function(
        "() => window.vhRingPerf && window.vhRingPerf.n > 10 && window.vhMyStyles", timeout=30000
    )
    page.wait_for_timeout(600)


def _measure(browser, url: str, seq: list[str], shot: str) -> tuple[dict, float, list[str]]:
    ctx, page, errs = _new(browser, VIEWPORTS[0][1])
    _load(page, url)
    for nm in seq:
        _pick(page, nm)
    page.wait_for_timeout(600)
    st = page.evaluate(STATE_JS)
    fl = _fleck(_shot(page, shot))
    ctx.close()
    return st, fl, errs


def _diff(a: dict, b: dict) -> list[str]:
    out = []
    for k in sorted(set(a["ranges"]) | set(b["ranges"])):
        va, vb = a["ranges"].get(k), b["ranges"].get(k)
        if va is None or vb is None or abs(va - vb) > 1e-6:
            out.append(f"Regler {k}: {va} statt {vb}")
    for k, vb in b["s"].items():
        va = a["s"].get(k)
        if (
            isinstance(vb, (int, float))
            and not isinstance(vb, bool)
            and isinstance(va, (int, float))
        ):
            if abs(va - vb) > 1e-3 * max(1.0, abs(vb)):
                out.append(f"{k}: {va} statt {vb}")
        elif va != vb:
            out.append(f"{k}: {va} statt {vb}")
    dd = max(abs(x - y) for x, y in zip(a["dens"], b["dens"], strict=True))
    if dd > DENS_TOL:
        out.append(f"Dichte je Sektor weicht um {dd:.4f} ab (Grenze {DENS_TOL})")
    return out


def _sect24(dens: list[float]) -> float:
    """Dichte-Gleichmäßigkeit: max/median über 12 Sektoren (je 30 Grad)."""
    s = [dens[k] + dens[k + 1] + dens[k + 2] for k in range(0, 36, 3)]
    return max(s) / sorted(s)[len(s) // 2]


def _slug(nm: str) -> str:
    return nm.replace("my:", "my-")


def main() -> int:
    srv, url = _serve()
    bad: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=GL_ARGS)
        try:
            fresh: dict[str, tuple[dict, float]] = {}
            only = os.environ.get("VH_PAIRS")  # optional: "pluto>my:eye,fire>pluto"
            pairs = [tuple(x.split(">")) for x in only.split(",")] if only else PAIRS
            for a, b in pairs:
                if b not in fresh:
                    st, fl, errs = _measure(browser, url, [b], f"frisch-{_slug(b)}")
                    fresh[b] = (st, fl)
                    if errs:
                        bad.append(f"frisch {b}: Console-Errors {errs[:3]}")
                st, fl, errs = _measure(browser, url, [a, b], f"{_slug(a)}-nach-{_slug(b)}")
                ref, fl0 = fresh[b]
                d = _diff(st, ref)
                dd = max(abs(x - y) for x, y in zip(st["dens"], ref["dens"], strict=True))
                print(
                    f"{a:>14} -> {b:<8} Abweichungen {len(d):2}  Dichte {dd:.4f}  Fleck {fl:.2f} (frisch {fl0:.2f})"
                )
                for x in d[:8]:
                    print("      ", x)
                if d:
                    bad.append(f"{a} -> {b}: {len(d)} Abweichungen: {d[:4]}")
                if b == "my:eye" and fl > fl0 * FLECK_TOL:
                    bad.append(
                        f"{a} -> eye: heller Fleck im Bild, max/median {fl:.2f} (frisch {fl0:.2f})"
                    )
                d24, d24f = _sect24(st["dens"]), _sect24(ref["dens"])
                if b == "my:eye" and d24 > d24f * 1.05:
                    bad.append(
                        f"{a} -> eye: dichter Fleck, max/median Dichte {d24:.3f} (frisch {d24f:.3f})"
                    )
                if errs:
                    bad.append(f"{a} -> {b}: Console-Errors {errs[:3]}")
        finally:
            browser.close()
            srv.shutdown()
    for b in bad:
        print("FAIL", b)
    if EXPECT_MAIN:
        print("Positivkontrolle main:", "rot wie erwartet" if bad else "UNERWARTET GRÜN")
        return 0 if bad else 1
    print("GRÜN" if not bad else f"ROT ({len(bad)})")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
