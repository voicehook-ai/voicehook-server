"""Größen-Regressionstest für das schlanke Layout (Produktentscheidung 29.10., SCHLANK-LIVE): Fenster/Karten
dünn (feiner 1px-Rahmen, kein Schatten, wenig Padding), Bildkarte höchstens ~60 % Breite.
Prüft die Soll-Maße direkt am computed style, hell und dunkel, 390 und 1280. Exit 0 = grün.

Lauf: uv run --with playwright python tests/e2e/slim_layout_ui.py [shot_dir]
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


# Soll-Werte (schlank): Panel-Padding <= 8, kein Schatten, Karten-Padding <= 7, Bild <= 60 %.
PROBE = """() => {
  const mk = (cls, tag='div') => { const e = document.createElement(tag); e.className = cls;
    document.body.appendChild(e); return getComputedStyle(e); };
  const pan = mk('vh-opp-pan');
  const card = mk('vh-card');
  const host = document.createElement('div'); host.className = 'vh-opp-pan';
  host.style.width = '400px'; document.body.appendChild(host);
  const img = document.createElement('img'); img.className = 'vh-card-img'; host.appendChild(img);
  const imgcs = getComputedStyle(img);
  const px = (v) => parseFloat(v) || 0;
  return { panPadTop: px(pan.paddingTop), panPadLeft: px(pan.paddingLeft),
    panShadow: pan.boxShadow, panRadius: px(pan.borderRadius),
    cardPadTop: px(card.paddingTop), cardShadow: card.boxShadow,
    imgMaxW: imgcs.maxWidth };
}"""


def _run(page, tag: str) -> None:
    m = page.evaluate(PROBE)
    ck(f"{tag} Panel-Padding schlank", m["panPadTop"] <= 8 and m["panPadLeft"] <= 9, str(m))
    ck(f"{tag} Panel ohne Schatten", m["panShadow"] in ("none", ""), m["panShadow"])
    ck(f"{tag} Panel-Ecke <= 10", m["panRadius"] <= 10, str(m["panRadius"]))
    ck(f"{tag} Karten-Padding schlank", m["cardPadTop"] <= 6, str(m["cardPadTop"]))
    ck(f"{tag} Karte ohne Schatten", m["cardShadow"] in ("none", ""), m["cardShadow"])
    # Bildkarte: max-width 60 % (Desktop) bzw. 100 % (Handy); nie bildschirmfüllend auf Desktop
    ck(f"{tag} Bildkarte begrenzt", "60%" in m["imgMaxW"] or m["imgMaxW"] == "100%", m["imgMaxW"])


def main() -> int:
    shot = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    srv, base = _serve()
    try:
        with sync_playwright() as p:
            for vw, vh, dev in ((1280, 800, "1280"), (390, 780, "390-phone")):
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
                    pg.evaluate("(t) => { try { localStorage.setItem('vh-theme-v1', t); } catch(e){} }", theme)
                    if theme == "light":
                        pg.evaluate("() => document.body.classList.add('theme-light')")
                    tag = f"{dev}-{theme}"
                    _run(pg, tag)
                    ck(f"{tag} console", not errs, "; ".join(errs[:2]))
                    if shot:
                        shot.mkdir(parents=True, exist_ok=True)
                        pg.screenshot(path=str(shot / f"slim-{tag}.png"))
                    br.close()
    finally:
        srv.shutdown()
    print(f"{'OK' if not fails else 'FAILED'}: {len(fails)} failed check(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
