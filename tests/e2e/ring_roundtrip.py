"""E2E (headless Chromium): Style-Roundtrip Normal -> jede Fellart -> Normal.

Ring-Bug "nach Fell bleibt der Ring überblendet / Fell-Reste stehen" kam 3 bis 4 Mal
zurück (Produktentscheidung 06.10. bis 09.10.). Dieser Test fährt je Breite (1280, 390, 320) und je
Normal-Style den ganzen Roundtrip wie ein Nutzer (Kachel-Klicks) und vergleicht danach
mit einem frisch geladenen Normal-Style (neuer Kontext, nur dieser Style geklickt):

  - Renderparameter (vhStyleState: Muster, Töne, Helligkeit, Punktgröße, Bewegung,
    Cluster, Zoom, Fell-Körnung, Inselgröße, Wellen, Dichte, ...) und alle Regler gleich
  - Helligkeit: mittlere Luminanz des Ring-Canvas (nur Canvas sichtbar, 5 Bilder gemittelt)
    innerhalb einer Toleranz, ebenso der Anteil gesättigter Pixel
  - earth: Style-Zoom 0,42 (Inhabers earth, ersetzt die Grund-Kachel) auch nach dem Roundtrip
  - 0 Console-Errors (lokale /api-404 ausgenommen)

Normal-Styles: earth (Start-Style, Inhabers Ersatz-Style), fire (Inhabers Ersatz-Style),
ice (Verlauf), lagoon (Inseln). Fellarten: zebra, giraffe, leopard, tiger und Inhabers "fur".
earth vergleicht gegen den Direktstart (Laden ohne Klick); dazu earth nach fire und nach
fur allein (Zoom 0,42), also 6 Fälle je Breite.

Lauf: python3 tests/e2e/ring_roundtrip.py                       (Exit 0 = grün)
      VH_SHOTS=/verzeichnis VH_TAG=fix  Screenshot-Serie je Stilwechsel (8 Bilder über 2 s,
      nur Normal earth) nach roundtrip-<breite>-<tag>-NN.png plus Kontaktblatt je Breite
      VH_WEB=/pfad/zu/main/web VH_EXPECT=main  (Positivkontrolle: main ist rot)
      VH_NORMALS=earth,ice  VH_WIDTHS=1280  schränken ein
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
from style_isolation import GL_ARGS, PICK_JS, SEED_JS, STATE_JS, _diff  # noqa: E402

EXPECT_MAIN = os.environ.get("VH_EXPECT") == "main"
SHOTS = os.environ.get("VH_SHOTS")
TAG = os.environ.get("VH_TAG", "run")
NORMALS = (os.environ.get("VH_NORMALS") or "earth,fire,ice,lagoon").split(",")
WIDTHS = (os.environ.get("VH_WIDTHS") or "1280,390,320").split(",")
FURS = ["zebra", "giraffe", "leopard", "tiger", "my:fur"]
EARTH_ZOOM = 0.42
EARTH_AFTER = [["fire"], ["my:fur"]]
SERIES_N, SERIES_MS = 8, 250   # Screenshot-Serie: 8 Bilder über 2 s je Stilwechsel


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


def _pick(page, nm: str) -> None:
    if page.evaluate(PICK_JS, nm) is None:
        raise AssertionError(f"Kachel {nm} fehlt")


SHOW_RING = "() => document.querySelectorAll('body *').forEach(e => { e.style.visibility = e.tagName === 'CANVAS' ? 'visible' : 'hidden'; })"
SHOW_ALL = "() => document.querySelectorAll('body *').forEach(e => { e.style.visibility = ''; })"


def _lum(page) -> dict:
    """Mittlere Luminanz und Anteil gesättigter Pixel, nur Ring-Canvas sichtbar."""
    page.evaluate(SHOW_RING)
    vals = []
    for _ in range(5):
        a = np.asarray(Image.open(io.BytesIO(page.screenshot())).convert("RGB")).astype("float32") / 255
        lum = 0.2126 * a[..., 0] + 0.7152 * a[..., 1] + 0.0722 * a[..., 2]
        vals.append((float(lum.mean()), float((a.max(-1) > 0.97).mean())))
        page.wait_for_timeout(200)
    page.evaluate(SHOW_ALL)
    return {"lum": sum(v[0] for v in vals) / 5, "sat_px": sum(v[1] for v in vals) / 5}


def _series(page, w: str, idx: list[int], shots: list[str]) -> None:
    for _ in range(SERIES_N):
        idx[0] += 1
        p = Path(SHOTS) / f"roundtrip-{w}-{TAG}-{idx[0]:02d}.png"
        page.screenshot(path=str(p))
        shots.append(str(p))
        page.wait_for_timeout(SERIES_MS)


def _sheet(shots: list[str], w: str) -> None:
    if not shots:
        return
    ims = [Image.open(s).convert("RGB") for s in shots]
    tw = 160
    th = int(ims[0].height * tw / ims[0].width)
    cols = SERIES_N
    rows = (len(ims) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tw, rows * th), "black")
    for k, im in enumerate(ims):
        sheet.paste(im.resize((tw, th)), ((k % cols) * tw, (k // cols) * th))
    sheet.save(Path(SHOTS) / f"roundtrip-{w}-{TAG}-sheet.png")


def _state(page) -> dict:
    st = page.evaluate(STATE_JS)
    st["s"].pop("n", None)   # Partikelzahl ist Gerätesache und in drawN enthalten
    return st


def run(browser, url: str, w: str, args: dict, normal: str, seq: list[str]) -> list[str]:
    bad: list[str] = []
    # frisch geladen, nur der Normal-Style. earth ist der Start-Style: Referenz ist der
    # Direktstart ohne Klick (so sieht ihn jeder beim ersten Laden).
    ctx, page, errs = _new(browser, args)
    _load(page, url)
    if normal != "earth":
        _pick(page, normal)
    page.wait_for_timeout(1500)
    ref, ref_l = _state(page), _lum(page)
    ctx.close()
    if errs:
        bad.append(f"{w} frisch {normal}: Console-Errors {errs[:3]}")

    # Roundtrip
    series = bool(SHOTS) and normal == "earth" and seq == FURS
    shots: list[str] = []
    idx = [0]
    ctx, page, errs = _new(browser, args)
    _load(page, url)
    _pick(page, normal)
    page.wait_for_timeout(900)
    for fur in seq + [normal]:
        _pick(page, fur)
        if series:
            _series(page, w, idx, shots)
        else:
            page.wait_for_timeout(1200)
    page.wait_for_timeout(900)
    st, lm = _state(page), _lum(page)
    ctx.close()
    if series:
        _sheet(shots, w)

    d = _diff(st, ref)
    tol_l = 0.003 + 0.12 * ref_l["lum"]
    tol_s = 0.002 + 0.25 * ref_l["sat_px"]
    dl = abs(lm["lum"] - ref_l["lum"])
    ds = abs(lm["sat_px"] - ref_l["sat_px"])
    zoom_ok = True
    if normal == "earth":
        zoom_ok = abs((st["s"].get("myZoom") or 0) - EARTH_ZOOM) < 1e-6 and abs(st["s"]["zoom"] - ref["s"]["zoom"]) < 1e-6
    ok = not d and dl <= tol_l and ds <= tol_s and zoom_ok and not errs
    print(
        f"  {w:>12} {normal:7s} -> {'>'.join(seq)} -> {normal}: {'ok ' if ok else 'ROT'} "
        f"lum {lm['lum']:.4f} (frisch {ref_l['lum']:.4f}, Toleranz {tol_l:.4f}) "
        f"sat_px {lm['sat_px']:.4f} ({ref_l['sat_px']:.4f}) zoom {st['s']['zoom']} myZoom {st['s'].get('myZoom')} "
        f"Abweichungen {len(d)}"
    )
    for x in d[:8]:
        print("        ", x)
    if d:
        bad.append(f"{w} {normal}: {len(d)} Abweichungen: {d[:4]}")
    if dl > tol_l or ds > tol_s:
        bad.append(f"{w} {normal}: Helligkeit {lm} statt {ref_l}")
    if not zoom_ok:
        bad.append(f"{w} earth: Zoom {st['s']['zoom']} / Style-Zoom {st['s'].get('myZoom')} statt {EARTH_ZOOM}")
    if errs:
        bad.append(f"{w} {normal}: Console-Errors {errs[:3]}")
    return bad


def main() -> int:
    srv, url = _serve()
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
    bad: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=GL_ARGS)
        try:
            for label, args in VIEWPORTS:
                if label.split("-")[0] not in WIDTHS:
                    continue
                for normal in NORMALS:
                    bad += run(browser, url, label, args, normal, FURS)
                if "earth" in NORMALS:   # earth nach fire bzw. fur gegen den Direktstart
                    for seq in EARTH_AFTER:
                        bad += run(browser, url, label, args, "earth", seq)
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
