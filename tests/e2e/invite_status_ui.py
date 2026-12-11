"""E2E (headless Chromium, Fake-LiveKit und /api-Stubs wie delta_button.py): Wartezeile im Einladungs-Panel.

Fehler (gefunden in #440): die Statuszeile im Einladungs-Panel ("Warte auf deine KI …") blieb leer.
Ursache: zwei Elemente mit id="vh-invite-status" (Modal-Schritt "Agent einladen" im statischen
Markup und die Zeile im Panel); document.getElementById traf das frühere Modal-<p>, Text und
Delta-bereit-Meldung landeten unsichtbar im Modal. Erwartet: ids eindeutig, Zeile im Panel zeigt
"Warte auf deine KI …" nach "Deine KI hinzufügen" und nach "Mit Delta sprechen". Je 320 / 390 (Handy) und 1280, 0 Console-Errors.

Lauf: python3 tests/e2e/invite_status_ui.py                        (Exit 0 = grün)
      VH_WEB=/pfad/zu/altem/web python3 tests/e2e/invite_status_ui.py   (Positivkontrolle: ROT)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delta_button as base  # noqa: E402  (Server, Fake-LiveKit, /api-Stubs)

base.API.setdefault("/api/invite-room", {**base.API["/api/host-call"], "invite_url": f"http://x/r/{base.SLUG}"})

STATUS_JS = """() => {
  const ids = [...document.querySelectorAll('[id]')].map((e) => e.id);
  const dup = ids.filter((x, i) => ids.indexOf(x) !== i);
  const b = document.getElementById('vh-invite-banner');
  const st = b && b.querySelector('.vh-invite-status');
  return { dup: [...new Set(dup)], text: st ? st.textContent : null,
           shown: !!st && st.getClientRects().length > 0 && getComputedStyle(st).display !== 'none' };
}"""


def _ctx_args(w: int) -> dict:
    if w <= 480:
        return {"viewport": {"width": w, "height": 640 if w == 320 else 844}, "device_scale_factor": 2, "is_mobile": True,
                "has_touch": True, "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                                                 "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"}
    return {"viewport": {"width": w, "height": 860}}


def _wait(fn, limit_s: float = 5.0, what: str = ""):  # noqa: ANN202
    t0 = time.monotonic()
    last = None
    while time.monotonic() - t0 < limit_s:
        last = fn()
        if last:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Timeout: {what} (zuletzt {last})")


def case(browser, srv: str, w: int, path: str) -> tuple[str, bool, str]:
    tag = f"{w}/{path}"
    ctx = browser.new_context(locale="de-DE", permissions=["microphone", "clipboard-read", "clipboard-write"], **_ctx_args(w))
    ctx.add_init_script("try { localStorage.setItem('vh-seen-v1', '1'); localStorage.setItem('vh.lang', 'de'); } catch (_) {}")
    base._route(ctx, {"logged_in": False})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(srv + "/")
        page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
        time.sleep(0.5)
        page.click("#btn-vh-call" if path == "ki" else "#btn-vh-delta")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
        want = "Warte auf deine KI"
        s = _wait(lambda: (x := page.evaluate(STATUS_JS))["text"] and want in x["text"] and x, what=f"{tag}: Wartezeile")
        assert not s["dup"], f"doppelte ids {s['dup']}"
        assert s["shown"], f"Wartezeile nicht sichtbar {s}"
        assert not errors, f"Console-Errors {errors[:5]}"
        return (tag, True, f"{s['text']!r}, ids eindeutig")
    except Exception as e:  # noqa: BLE001
        return (tag, False, f"{e!r}"[:500] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def main() -> int:
    srv, srv_base = base._serve()
    res = []
    with sync_playwright() as pw:
        b = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w in (320, 390, 1280):
            for path in ("ki", "delta"):
                res.append(case(b, srv_base, w, path))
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
