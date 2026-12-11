"""E2E (headless Chromium, /api gestubbt): Inhabers Browser markiert sich selbst als intern.

Meldet /api/me exempt=true, ruft die Seite genau einmal POST /api/internal-mark/self (mit
X-Anon-Id); danach merkt sie sich das (localStorage vh-int-v1) und fragt beim nächsten Laden
nicht erneut. Ohne exempt nie. 1280 und 390, 0 Console-Errors.
Lauf: python3 tests/e2e/internal_mark_ui.py   (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_end_ui as h  # noqa: E402  (lokaler Server, /api-Stubs)


def run_case(browser, base: str, w: int, exempt: bool) -> tuple[str, bool, str]:
    tag = f"{w}/{'exempt' if exempt else 'normal'}"
    mob = w <= 640
    ctx = browser.new_context(viewport={"width": w, "height": 800}, is_mobile=mob, has_touch=mob)
    page = ctx.new_page()
    errors: list[str] = []
    posts: list[dict] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    me = json.loads(json.dumps(h.API["/api/me"]))
    if exempt:
        me["free"]["exempt"] = True

    def api(route):
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        if path == "/api/internal-mark/self":
            posts.append({"method": route.request.method, "anon": bool(route.request.headers.get("x-anon-id"))})
            return route.fulfill(status=204, body="")
        body = me if path == "/api/me" else h.API.get(path)
        if body is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    page.route("**/api/**", api)
    try:
        for _ in range(2):
            page.goto(base + "/")
            page.wait_for_function("() => window.vhMeReady === true", timeout=15000)
            time.sleep(0.6)
        want = 1 if exempt else 0
        assert len(posts) == want, f"{len(posts)} Aufrufe statt {want}: {posts}"
        if exempt:
            assert posts[0] == {"method": "POST", "anon": True}, posts
            assert page.evaluate("() => localStorage.getItem('vh-int-v1')") == "1"
        assert not errors, f"Console-Errors {errors[:5]}"
        return (tag, True, f"{len(posts)} Markierung(en) über 2 Ladevorgänge")
    except Exception as e:  # noqa: BLE001
        return (tag, False, f"{e!r}"[:400] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def run() -> int:
    srv, base = h._serve()
    res = []
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        for w in (1280, 390):
            for ex in (True, False):
                res.append(run_case(b, base, w, ex))
        b.close()
    srv.shutdown()
    for n, ok, d in res:
        print(f"{'OK  ' if ok else 'FAIL'} {n}: {d}")
    ok = all(r[1] for r in res)
    print("GRÜN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
