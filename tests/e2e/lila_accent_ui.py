"""LILA-STANDARD (Produktentscheidung 29.10.): zentraler Akzent-Token = Ring-Lila statt Tuerkis, ueberall.
Prueft, dass --vh-teal/--vh-delta-color/--vh-pan-acc im Lila-Bereich liegen (Blau-Violett,
B > R, nicht tuerkis mit G > R), hell und dunkel, 390 und 1280. Exit 0 = gruen.
"""
from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from operator_alive_ui import _route, _serve, _start_call  # noqa: E402

fails: list[str] = []


def ck(name: str, ok: bool, got: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{got}]"))
    if not ok:
        fails.append(name)


PROBE = """() => {
  const cv = document.createElement('canvas'); cv.width = cv.height = 1;
  const ctx = cv.getContext('2d');
  const p = (name) => { const e = document.createElement('div'); e.style.color = `var(${name})`;
    document.body.appendChild(e); ctx.fillStyle = getComputedStyle(e).color;
    ctx.clearRect(0,0,1,1); ctx.fillRect(0,0,1,1); const d = ctx.getImageData(0,0,1,1).data;
    return [ d[0], d[1], d[2] ]; };
  return { teal: p('--vh-teal'), delta: p('--vh-delta-color'), acc: p('--vh-pan-acc') };
}"""


def _lila(rgb: list) -> bool:
    r, g, b = rgb
    return b > r and b > g and b >= 120 and not (g > r and g > b)   # Blau-Violett, nicht tuerkis


def _run(page, tag: str) -> None:
    m = page.evaluate(PROBE)
    ck(f"{tag} Akzent --vh-teal lila", _lila(m["teal"]), str(m["teal"]))
    ck(f"{tag} --vh-delta-color lila", _lila(m["delta"]), str(m["delta"]))
    ck(f"{tag} --vh-pan-acc lila", _lila(m["acc"]), str(m["acc"]))


def main() -> int:
    shot = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    srv, base = _serve()
    try:
        with sync_playwright() as p:
            for vw, vh, dev in ((1280, 800, "1280"), (390, 780, "390")):
                for theme in ("dark", "light"):
                    br = p.chromium.launch()
                    pg = br.new_page(viewport={"width": vw, "height": vh})
                    errs: list[str] = []

                    def _err(m, errs=errs):
                        if m.type == "error" and "404" not in m.text:
                            errs.append(m.text)
                    pg.on("console", _err)
                    _route(pg)
                    _start_call(pg, base)
                    if theme == "light":
                        pg.evaluate("() => document.body.classList.add('theme-light')")
                    tag = f"{dev}-{theme}"
                    _run(pg, tag)
                    ck(f"{tag} console", not errs, "; ".join(errs[:2]))
                    if shot:
                        shot.mkdir(parents=True, exist_ok=True)
                        pg.screenshot(path=str(shot / f"lila-{tag}.png"))
                    br.close()
    finally:
        srv.shutdown()
    print(f"{'OK' if not fails else 'FAILED'}: {len(fails)} failed check(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
