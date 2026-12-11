"""E2E (headless Chromium, gemockter LiveKit-Raum): Kostenzeile mit eigener Stimme (22.10.2026).

Spricht im Call die eigene Stimme (Pod-Zeit statt Google-Zeichen, apps/agent/selfhost_cost.py),
schickt der Worker auf `cost` zusätzlich selfvoice: true. Die Kostenzeile hängt dann
"· Stimme (eigener Server)" an (en "· voice (own server)"; unter 400 px Kurzform
"· eigener Server" / "· own server"), ohne Anbieternamen, Design unverändert.
Je Viewport 320, 390 und 1280 (de, dazu en bei 320):
  google     Payload ohne selfvoice -> kein Zusatz (Positivkontrolle)
  selfvoice  {eur 0.30, secs 600, selfvoice} -> "0,30 € · 3,0 ct/min · Stimme (eigener Server)"
             (320/390: "0,30 € · 3,0 ct/min · eigener Server")
             Zeile bleibt in einer Zeile und im Viewport, keine horizontale Scrollbar
0 Console-Errors. Lauf: python3 tests/e2e/cost_selfvoice.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cost_rate_reload import _cost, _route, _serve, _shot, _start_call, _tag  # noqa: E402

LABEL = {"de-DE": "Stimme (eigener Server)", "en-US": "voice (own server)"}
SHORT = {"de-DE": "eigener Server", "en-US": "own server"}  # unter 400 px


def _fits(page) -> dict:
    return page.evaluate("""() => { const t = document.getElementById('tagline'); const r = t.getBoundingClientRect();
      return { left: r.left, right: r.right, h: r.height, lh: parseFloat(getComputedStyle(t).fontSize) * 1.6,
               vw: document.documentElement.clientWidth, sw: document.documentElement.scrollWidth }; }""")


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    results = []
    cases = [(320, 640, "de-DE"), (390, 844, "de-DE"), (1280, 800, "de-DE"), (320, 640, "en-US")]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, loc in cases:
            ctx = browser.new_context(permissions=["microphone"], locale=loc, viewport={"width": w, "height": h})
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            # vom Gerüst cost_rate_reload nicht gemockt (dort 404 = Console-Error)
            page.route("**/api/version", lambda r: r.fulfill(status=200, body='{"version":"e2e"}',
                                                               content_type="application/json"))
            page.route("**/api/voice/experimental", lambda r: r.fulfill(status=200, body='{"voices":[]}',
                                                                         content_type="application/json"))
            try:
                if loc == "en-US":
                    page.add_init_script("try { localStorage.setItem('vh.lang', 'en'); } catch (_) {}")
                _start_call(page, base)
                _cost(page, {"eur": 0.10, "mode": "pipeline", "secs": 120})
                t = _tag(page)
                assert "ct/min" in t and LABEL["de-DE"] not in t and LABEL["en-US"] not in t, ("google", t)
                _cost(page, {"eur": 0.30, "mode": "pipeline", "secs": 600, "selfvoice": True})
                t = _tag(page)
                lab = SHORT[loc] if w < 400 else LABEL[loc]
                assert t.endswith(" · " + lab), ("selfvoice", t)
                assert "3,0 ct/min" in t or "3.0 ct/min" in t, ("rate", t)
                low = t.lower()
                assert all(x not in low for x in ("google", "qwen", "runpod", "chirp")), ("anbieter", t)
                f = _fits(page)
                assert f["left"] >= 0 and f["right"] <= f["vw"] and f["sw"] <= f["vw"], ("overflow", f)
                assert f["h"] <= f["lh"] * 1.2, ("zweizeilig", f, t)
                _shot(page, shot_dir, f"{w}_{loc}_selfvoice.png")
                assert not errors, f"Console-Errors: {errors}"
                results.append((f"{w}px {loc}", True, f"'{t}' ok, 0 Console-Errors"))
            except Exception as e:  # noqa: BLE001
                results.append((f"{w}px {loc}", False, f"{e} | console={errors}"))
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
