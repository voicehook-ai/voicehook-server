"""Ultra-Look pixelgleich? Rendert den Experimental-Ring deterministisch aus zwei Ständen und vergleicht bitgenau.

Produktentscheidung 18.10.: "Ultra muss optisch EXAKT so bleiben" → Beleg per Pixelvergleich vorher/nachher.
Deterministisch: im Lab-Fenster frame-gekoppelte Zeit (jede rAF = 16,67 ms, Stopp nach 900 Frames),
eingefrorene Uhr (Date/performance, auch Tageszeit-Dimmung), geseedeter Math.random, Worker-Takt aus.
Ring-Bild per canvas.toDataURL (ohne UI-Overlays). Szenen: Lab allein (teal, p:aurora, style:fire) bitgenau,
voice.html?exp=1 (Standard-Look): Zielzustand (alle Lab-Parameter P, Stufe) exakt, Pixelbild nur zur Info —
die Haupt-Seite setzt Werte nach Echtzeit, das Lab zählt Frames; je nach Rechnertempo landet das einen Frame
früher oder später (main gegen main lieferte so zwei Bilder).

Lauf: python3 tests/e2e/ring_pixel_compare.py [git-ref, Standard origin/main]   (Exit 0 = alle bitgleich)
Bilder: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import base64
import hashlib
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exp_styles_check as E  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SHOTS = os.environ.get("VH_SHOTS")
INIT = r"""(() => {
  if (!location.pathname.startsWith('/lab')) return;
  let s = 12345; Math.random = () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
  let vt = 0, n = 0; const LIMIT = 900;
  performance.now = () => vt; Date.now = () => 1.7e12 + vt; const D0 = Date; window.Date = class extends D0 { constructor(...a) { if (a.length) super(...a); else super(1.7e12 + vt); } static now() { return 1.7e12 + vt; } };
  window.Worker = function () { return { postMessage() {}, terminate() {}, set onmessage(f) {} }; };
  const raf = window.requestAnimationFrame.bind(window);
  window.__vhFrames = () => n;
  window.requestAnimationFrame = cb => raf(() => { if (n >= LIMIT) return; n++; vt += 1000 / 60; cb(vt); });
  const st = window.setTimeout.bind(window);
  window.setTimeout = (f, ms, ...a) => st(f, ms, ...a);
})();"""
SCENES = [
    ("lab-teal", "/lab/", None),
    ("lab-aurora", "/lab/", "p:aurora"),
    ("lab-fire", "/lab/", "style:fire"),
    ("voice", "/voice.html?exp=1", None),
]


def _lab_route(body: str):
    return lambda r: r.fulfill(status=200, content_type="text/html", body=body)


def _render(web: Path, tag: str) -> dict[str, str]:
    E.WEB = web
    srv, base = E._serve()
    res = {}
    with sync_playwright() as pw:
        b = pw.chromium.launch(
            headless=True, args=["--use-angle=metal", "--enable-gpu", "--ignore-gpu-blocklist"]
        )
        for name, url, style in SCENES:
            ctx = b.new_context(
                locale="de-DE", viewport={"width": 1280, "height": 800}, device_scale_factor=2
            )
            p = ctx.new_page()
            E._route(p)
            body = (
                (web / "lab/index.html")
                .read_text()
                .replace("<head>", "<head><script>" + INIT + "</script>", 1)
            )
            p.route(lambda u: u.split("?")[0].endswith("/lab/"), _lab_route(body))
            p.goto(base + url, wait_until="load")
            styled = style is None
            for _ in range(900):
                if not styled:
                    styled = p.evaluate(
                        "(k) => { const a = window.__lab && window.__lab.api; if (!a) return false; a.style(k); return true; }",
                        style,
                    )
                if p.evaluate(
                    "() => { const f = document.getElementById('vh-exp-ring'); const W = f ? f.contentWindow : window; return !!(W && W.__vhFrames && W.__vhFrames() >= 900); }"
                ):
                    break
                time.sleep(0.2)
            else:
                raise SystemExit(f"Zeitüberschreitung {name}")
            time.sleep(0.5)
            url64 = p.evaluate(
                "() => { const f = document.getElementById('vh-exp-ring'); const W = f ? f.contentWindow : window; W.__lab.settle(); return W.document.querySelector('canvas').toDataURL('image/png'); }"
            )
            png = base64.b64decode(url64.split(",")[1])
            if name == "voice":
                st = p.evaluate(
                    "() => { const L = document.getElementById('vh-exp-ring').contentWindow.__lab; "
                    "return JSON.stringify({ P: L.P, tier: L.api.tier ? L.api.tier().tier : 'ultra' }); }"
                )
                res[name + "-zustand"] = hashlib.sha256(st.encode()).hexdigest()
            if SHOTS:
                (Path(SHOTS) / f"{tag}-{name}.png").write_bytes(png)
            res[name] = hashlib.sha256(png).hexdigest()
            ctx.close()
        b.close()
    srv.shutdown()
    return res


def main() -> int:
    ref = sys.argv[1] if len(sys.argv) > 1 else "origin/main"
    with tempfile.TemporaryDirectory() as td:
        tar = Path(td) / "ref.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "-o", str(tar), ref, "web"], check=True)
        with tarfile.open(tar) as t:
            t.extractall(td)
        a = _render(Path(td) / "web", "vorher")
    b = _render(ROOT / "web", "nachher")
    bad = [k for k in a if a[k] != b[k] and k != "voice"]
    for k in a:
        tag = (
            "bitgleich" if a[k] == b[k] else ("anders (nur Info)" if k == "voice" else "ABWEICHUNG")
        )
        print(f"{k:14} {tag}  {a[k][:12]} / {b[k][:12]}")
    if bad:
        print("ROT")
        return 1
    print("GRÜN")
    return 0


if __name__ == "__main__":
    sys.exit(main())
