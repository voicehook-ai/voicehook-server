"""E2E (headless Chromium, /api-Stubs wie delta_button.py): Bedien-Hinweis überdeckt nie den Musik-Tipp.

Fund in #440: auf der Landing bei 390 px lag der Bedien-Hinweis ("Pinch = Zoom · Wischen = Style
wechseln", .vh-exp-tip) über "Probier den Musik-Modus" (.vh-exp-tip-music), für alle Besucher.
Regel: der Musik-Tipp hat Vorrang; würde der Bedien-Hinweis ihn schneiden, kommt er erst danach.
Geprüft über die ganze Tipp-Phase (alle 100 ms): Bounding-Box-Schnitt der beiden sichtbaren Hinweise
nie > 0; Positivkontrolle: beide Hinweise erscheinen irgendwann (keiner verschwindet ganz).
Je 320 / 390 (Handy) und 1280, ohne utm und mit utm_source=linkedin (Bedien-Hinweis sichtbar);
mit Dev-Herkunft ist der Bedien-Hinweis auf der Landing ohnehin aus (#440), dort nur Schnitt 0 und
Musik-Tipp da. 0 Console-Errors.

Lauf: python3 tests/e2e/exp_tip_overlap.py                         (Exit 0 = grün)
      VH_WEB=/pfad/zu/altem/web python3 tests/e2e/exp_tip_overlap.py   (Positivkontrolle: ROT bei 390)
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delta_button as base  # noqa: E402  (Server, Fake-LiveKit, /api-Stubs)

SHOTS = os.environ.get("VH_SHOTS")
PHASE_S = 24.0   # Musik-Tipp 14 s, Bedien-Hinweis 7 s (ggf. danach): ganze Phase beobachten

TIP_JS = """() => {
  const on = (e) => !!e && e.classList.contains('on') && getComputedStyle(e).display !== 'none'
    && getComputedStyle(e).visibility !== 'hidden' && e.getClientRects().length > 0;
  const ctl = [...document.querySelectorAll('.vh-exp-tip:not(.vh-exp-tip-music)')].find(on) || null;
  const mus = [...document.querySelectorAll('.vh-exp-tip-music')].find(on) || null;
  let cut = 0;
  if (ctl && mus) { const a = ctl.getBoundingClientRect(), b = mus.getBoundingClientRect();
    cut = Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) * Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top)); }
  return { ctl: !!ctl, music: !!mus, cut: Math.round(cut),
           hscroll: document.documentElement.scrollWidth > document.documentElement.clientWidth };
}"""


def _ctx_args(w: int) -> dict:
    if w <= 480:
        return {"viewport": {"width": w, "height": 640 if w == 320 else 844}, "device_scale_factor": 2, "is_mobile": True,
                "has_touch": True, "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                                                 "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"}
    return {"viewport": {"width": w, "height": 860}}


def case(browser, srv: str, w: int, query: str) -> tuple[str, bool, str]:
    tag = f"{w}/{query or 'ohne-utm'}"
    dev = "github" in query
    ctx = browser.new_context(locale="de-DE", permissions=["microphone"], **_ctx_args(w))
    ctx.add_init_script("try { localStorage.setItem('vh-theme-v1', 'dark'); localStorage.setItem('vh.lang', 'de'); } catch (_) {}")
    base._route(ctx, {"logged_in": False})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(srv + "/" + query)
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        seen_ctl = seen_music = False
        worst, shot = 0, False
        t0 = time.monotonic()
        while time.monotonic() - t0 < PHASE_S:
            t = page.evaluate(TIP_JS)
            seen_ctl |= t["ctl"]
            seen_music |= t["music"]
            worst = max(worst, t["cut"])
            assert not t["hscroll"], "horizontale Scrollbar"
            if SHOTS and t["music"] and not shot and query == "" and w == 390:
                Path(SHOTS).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(Path(SHOTS) / f"exp-tip-{w}-ohne-utm-landing.png"))
                shot = True
            if SHOTS and t["ctl"] and query == "" and w == 390 and not getattr(case, "_ctl_shot", False):
                page.screenshot(path=str(Path(SHOTS) / f"exp-tip-{w}-ohne-utm-landing-pinch.png"))
                case._ctl_shot = True
            page.wait_for_timeout(100)
        assert worst == 0, f"Bedien-Hinweis schneidet Musik-Tipp ({worst} px²)"
        assert seen_music, "Musik-Tipp nie sichtbar"
        assert seen_ctl or dev, "Bedien-Hinweis nie sichtbar"
        assert not errors, f"Console-Errors {errors[:5]}"
        return (tag, True, f"Schnitt 0, Musik-Tipp ja, Bedien-Hinweis {'ja' if seen_ctl else 'aus (Dev-Landing)'}")
    except Exception as e:  # noqa: BLE001
        return (tag, False, f"{e!r}"[:400] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def main() -> int:
    srv, srv_base = base._serve()
    res = []
    with sync_playwright() as pw:
        b = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w in (320, 390, 1280):
            for q in ("", "?utm_source=linkedin", "?utm_source=github"):
                res.append(case(b, srv_base, w, q))
        b.close()
    srv.shutdown()
    for n, ok, d in res:
        print(f"{'PASS' if ok else 'FAIL'} {n}: {d}")
    ok = all(r[1] for r in res)
    print(json.dumps({"pass": sum(r[1] for r in res), "total": len(res)}))
    print("GRUEN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
