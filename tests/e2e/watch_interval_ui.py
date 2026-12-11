"""E2E (headless Chromium, gemockter LiveKit-Raum wie board_state_pill_ui.py): Takt der Status-Updates
des Watchers im Statusboard-Panel (Produktentscheidung 28.10.2026).

  owner     Owner sieht "Takt der Status-Updates", Standard 15 Min, genau 4 Optionen (1, 5, 10, 15), kein Kostenhinweis
  guest     Gast (owner:false) sieht die Auswahl nicht
  persist   Wahl 5 Min geht als POST {room, interval_min:5} raus und kommt nach Neuladen aus dem Server zurück
  layout    390 und 1280 px: kein horizontaler Überlauf, Auswahl im Panel; 0 Console-Errors
Lauf: uv run --with playwright python tests/e2e/watch_interval_ui.py [shot_dir]  (Exit 0 = grün)
Browser nur unter flock /tmp/vh-browser.lock.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from window_layout_ui import _setup  # noqa: E402


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:500]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        store = {"owner": True, "v": None, "posts": []}

        def watch(route):
            req = route.request
            if req.method == "POST":
                body = json.loads(req.post_data or "{}")
                store["posts"].append(body)
                store["v"] = body.get("interval_min")
                return route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))
            data = {"owner": store["owner"]}
            if store["owner"]:
                data["interval_min"] = store["v"]
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(data))

        def open_page(width: int, height: int, tag: str):
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": width, "height": height})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-sp')) { sessionStorage.setItem('vhx-sp', '1'); localStorage.clear(); }"
                                " localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', 'dark'); } catch (_) {}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            _route(page)
            page.route("**/api/room/watch-interval*", watch)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            _setup(page, base)
            page.evaluate("() => window.vhOppSet('board', true)")
            page.mouse.move(200, 30)
            page.wait_for_timeout(1500)
            return page, errors

        for width, height in ((1280, 800), (390, 844), (320, 700)):
            tag = str(width)
            store.update(owner=True, v=None, posts=[])
            page, errors = open_page(width, height, tag)
            try:
                vis = page.is_visible("#vh-watch-set")
                label = page.inner_text("#vh-watch-set label") if vis else ""
                opts = page.eval_on_selector_all("#vh-watch-sel option", "o => o.map(x => x.value)")
                txt = page.inner_text("#vh-opp-board")
                ck(f"{tag} owner sees setting", vis and label == "Takt der Status-Updates" and page.input_value("#vh-watch-sel") == "15", label)
                ck(f"{tag} options 1/5/10/15", opts == ["1", "5", "10", "15"], str(opts))
                ck(f"{tag} no cost hint", not any(w in txt.lower() for w in ("gemessen", "token", "kosten", "$", "€")), txt[:200])
                ov = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                inb = page.evaluate("() => { const a = document.getElementById('vh-watch-sel').getBoundingClientRect(), p = document.getElementById('vh-opp-board').getBoundingClientRect(); return a.left >= p.left - 1 && a.right <= p.right + 1; }")
                ck(f"{tag} layout", ov <= 0 and inb, f"{ov} {inb}")
                if width == 1280:
                    page.select_option("#vh-watch-sel", "5")
                    page.wait_for_timeout(500)
                    posts = store["posts"]
                    ck("post 5 min", len(posts) == 1 and posts[0].get("interval_min") == 5 and posts[0].get("room"), json.dumps(posts))
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"watch-{tag}.png"))
                ck(f"{tag} console", not errors, json.dumps(errors)[:300])
            finally:
                page.context.close()

        # Persistenz: Neuladen (neuer Kontext) holt 5 vom Server
        store.update(owner=True, v=5)
        page, errors = open_page(1280, 800, "reload")
        ck("persist after reload", page.input_value("#vh-watch-sel") == "5", page.input_value("#vh-watch-sel"))
        page.context.close()

        store.update(owner=False, v=5)
        page, errors = open_page(1280, 800, "guest")
        ck("guest hidden", not page.is_visible("#vh-watch-set"), "")
        ck("guest console", not errors, json.dumps(errors)[:300])
        if shot_dir:
            page.screenshot(path=str(Path(shot_dir) / "watch-guest-1280.png"))
        page.context.close()
        browser.close()
    srv.shutdown()
    for n, ok, d in rows:
        print(("PASS " if ok else "FAIL ") + n + ("" if ok else "  " + d))
    return 0 if all(ok for _, ok, _ in rows) else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
