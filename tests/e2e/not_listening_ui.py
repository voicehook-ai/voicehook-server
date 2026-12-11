"""E2E "Agent hört nicht zu" (Produktentscheidung 10.10., P0): echter lokaler livekit-server, echter
Agent-Server (REST-Bridge), echter livekit-client im Browser, Worker-Ersatz sendet
Nutzer-Turns (transcript role=user). Der Agent ruft einmal `next` und dann 30 s keins.

  chip      nach spätestens ~20 s zeigt sein Chip den Zustand "hört gerade nicht zu"
            (Klasse notlisten, oranger Punkt), direkt nach dem ersten next nicht (Kontrolle)
  missed    das nächste next bringt alle 3 verpassten Turns gebündelt (missed, away_s >= 30),
            das Ereignis ist der neueste; danach nichts doppelt
  back      der Zustand verschwindet binnen 3 s nach dem next (Lebenszeichen sofort)
0 Console-Errors.

Lauf: python3 tests/e2e/not_listening_ui.py [shot_dir]   (Exit 0 = grün, ~60 s)
"""

from __future__ import annotations

import json
import shutil
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
import activity_joined_ui as aj  # noqa: E402
import multi_operator_ui as mo  # noqa: E402

CHIP_JS = """() => [...document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot="agent"]')]
  .map(e => ({ label: (e.querySelector('.vh-pres-label') || {}).textContent, notlisten: e.classList.contains('notlisten') }))"""


def _next(api: aj.Api, sess: str, timeout: float = 0) -> dict:
    req = urllib.request.Request(api.base + f"/api/bridge/next?timeout={timeout}", headers={"authorization": f"Bearer {sess}"})
    return json.loads(urllib.request.urlopen(req, timeout=70).read())


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    web, base = mo._serve(lk_url)
    api = aj.Api(aj._start_server(lk_url))
    peers = mo.Peers(lk_url)
    errors: list[str] = []
    res: dict = {}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            page = browser.new_context(permissions=["microphone"], locale="de-DE",
                                       viewport={"width": 1280, "height": 800}).new_page()
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            mo._route(page, lk_url)
            page.goto(base + f"/r/{mo.ROOM}?go=1")
            page.wait_for_selector("#vh-join-gate", timeout=15000)
            page.click("#vh-join-gate")
            mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
            peers.run(peers._join(mo.WORKER, agent=True))
            j = api.post("/api/bridge/join", {"invite_url": api.invite_url, "label": "Claude", "model": "opus-5-5", "quiet": True})
            sess = j["session"]
            assert _next(api, sess)["type"] == "timeout"
            mo._wait(page, f"() => ({CHIP_JS})().length === 1", 15000)
            res["chip_after_next"] = page.evaluate(CHIP_JS)
            assert res["chip_after_next"][0]["notlisten"] is False, res
            t0 = time.monotonic()
            for i, t in enumerate(("Claude, wie weit bist du?", "Claude, hörst du?", "Claude, hallo?")):
                time.sleep(4)
                peers.run(peers.send(mo.WORKER, "transcript", {"role": "user", "text": t, "final": True, "id": f"u{i}"}))
            mo._wait(page, f"() => ({CHIP_JS})()[0].notlisten === true", 25000)
            res["notlisten_after_s"] = round(time.monotonic() - t0, 1)
            if shot_dir:
                page.screenshot(path=f"{shot_dir}/not_listening_1280.png")
            while time.monotonic() - t0 < 30:
                time.sleep(0.5)
            r = _next(api, sess)
            res["next"] = {"type": r["type"], "text": r.get("text"), "away_s": r.get("away_s"),
                           "missed": [m["text"] for m in r.get("missed", [])], "pending": r.get("pending")}
            assert r["type"] == "user" and r["text"] == "Claude, hallo?" and r["away_s"] >= 30, res
            assert res["next"]["missed"] == ["Claude, wie weit bist du?", "Claude, hörst du?", "Claude, hallo?"], res
            assert r["pending"] == 0 and _next(api, sess)["type"] == "timeout", res
            t1 = time.monotonic()
            mo._wait(page, f"() => ({CHIP_JS})()[0].notlisten === false", 5000)
            res["back_after_s"] = round(time.monotonic() - t1, 1)
            api.post("/api/bridge/leave", {}, sess)
            browser.close()
    except AssertionError as e:
        res["FAIL"] = str(e)[:500]
    finally:
        peers.run(peers.close())
        web.shutdown()
        proc.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    res["console_errors"] = errors
    print(json.dumps(res, ensure_ascii=False, indent=1))
    ok = "FAIL" not in res and not errors
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
