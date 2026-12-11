"""E2E (headless Chromium, /api gestubbt): Kampagnen-Quelle nur im Arbeitsspeicher, Etikett am Raum.

Produktentscheidung 10.10. (Variante A): Landing /?utm_source=..&utm_campaign=.. -> "Deine KI hinzufügen"
schickt src/cmp einmal im Body von /api/invite-room bzw. /api/host-call mit; die beim Start
kopierte Einladung meldet einmal POST /api/funnel/event {room, stage: "invite"}. Nichts landet
im Browser: kein Cookie, nichts mit utm in localStorage/sessionStorage. Ohne UTM: src leer.
1280 und 390, 0 Console-Errors. Lauf: python3 tests/e2e/funnel_source_ui.py   (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_end_ui as h  # noqa: E402  (lokaler Server, Fake-LiveKit, /api-Stubs)

ROOM = "calm-ember-tide-XTWQ"
STORE_JS = """() => { const all = [];
  for (const s of [localStorage, sessionStorage]) for (let i = 0; i < s.length; i++) { const k = s.key(i); all.push(k + '=' + s.getItem(k)); }
  return { utm: all.filter(x => /utm|linkedin|d4-video/i.test(x)), cookie: document.cookie }; }"""


def run_case(browser, base: str, w: int, query: str, want_src: str, want_cmp: str) -> tuple[str, bool, str]:
    tag = f"{w}/{query or 'ohne-utm'}"
    mob = w <= 640
    ctx = browser.new_context(permissions=["microphone", "clipboard-read", "clipboard-write"],
                              viewport={"width": w, "height": 800}, is_mobile=mob, has_touch=mob)
    ctx.add_init_script("try{localStorage.setItem('vh-seen-v1','1');}catch(_){}")
    page = ctx.new_page()
    errors: list[str] = []
    posts: list[tuple[str, dict]] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    stub = {"token": "t", "url": "wss://rtc.test", "room": ROOM, "identity": "host-x",
            "invite_url": f"http://x/r/{ROOM}?invite=abc", "expires_in": 3600}

    def api(route):
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        if route.request.method == "POST":
            try:
                posts.append((path, json.loads(route.request.post_data or "{}")))
            except ValueError:
                posts.append((path, {}))
        if path in ("/api/invite-room", "/api/host-call"):
            return route.fulfill(status=200, body=json.dumps(stub), content_type="application/json")
        if path == "/api/funnel/event":
            return route.fulfill(status=204, body="")
        body = h.API.get(path)
        if body is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    page.route("**/api/**", api)
    page.route("**/livekit-client*", lambda r: r.fulfill(status=200, body=h.FAKE_LK, content_type="application/javascript"))
    try:
        page.goto(base + "/" + query)
        page.wait_for_function("() => window.vhMeReady === true", timeout=15000)
        time.sleep(0.4)
        page.evaluate("() => document.getElementById('btn-vh-call').click()")   # "Deine KI hinzufügen"
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        time.sleep(1.0)
        starts = [b for p, b in posts if p in ("/api/invite-room", "/api/host-call")]
        assert len(starts) == 1, f"Raum-Anlage {posts}"
        assert starts[0].get("src") == want_src and starts[0].get("cmp") == want_cmp, starts[0]
        lt = starts[0].get("lt")   # Schrittdauern: Sekunden seit dem Laden, nur als Abstand
        assert isinstance(lt, int) and 0 <= lt < 120, starts[0]
        evs = [b for p, b in posts if p == "/api/funnel/event" and b.get("room")]
        assert evs == [{"room": ROOM, "stage": "invite"}], f"Einladungs-Stufe {evs}"
        pre = [b for p, b in posts if p == "/api/funnel/event" and not b.get("room")]   # Vor-Raum-Stufen: nur Stufe + utm_source
        assert sorted(b["stage"] for b in pre) == ["setup_auto", "setup_open", "start"], f"Vor-Raum-Stufen {pre}"
        assert all(set(b) == {"stage", "src"} and b["src"] == want_src for b in pre), pre
        st = page.evaluate(STORE_JS)
        assert not st["utm"] and "utm" not in st["cookie"], f"Quelle im Browser gespeichert: {st}"
        assert not errors, f"Console-Errors {errors[:5]}"
        return (tag, True, f"src={want_src!r} cmp={want_cmp!r} im Body, 1x invite-Stufe, nichts gespeichert")
    except Exception as e:  # noqa: BLE001
        return (tag, False, f"{e!r}"[:500] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def run() -> int:
    srv, base = h._serve()
    res = []
    with sync_playwright() as pw:
        b = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w in (1280, 390):
            res.append(run_case(b, base, w, "?utm_source=LinkedIn&utm_campaign=d4-video", "LinkedIn", "d4-video"))
            res.append(run_case(b, base, w, "", "", ""))
        b.close()
    srv.shutdown()
    for n, ok, d in res:
        print(f"{'OK  ' if ok else 'FAIL'} {n}: {d}")
    ok = all(r[1] for r in res)
    print("GRÜN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
