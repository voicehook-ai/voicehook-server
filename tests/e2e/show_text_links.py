"""E2E show (Produktentscheidung 12.10.2026, live im Call): URLs in Text-Karten sind klickbar.

Echter lokaler livekit-server, echter API-Server (REST-Bridge), echter livekit-client im Browser
(Aufbau wie show_cards.py). Je Breite 1280 und 390:
  link     Text-Karte "Bitte öffnen: https://example.org/x?y=1." -> genau ein a-Link,
           href https://example.org/x?y=1 (Punkt am Ende nicht im Link), target _blank,
           rel noopener noreferrer, Link liegt oben (elementFromPoint, am Handy antippbar)
  safe     javascript:alert(1) wird nicht verlinkt, HTML im Text bleibt Text, kein Skript läuft
  nokind   Karte ohne kind (Default text) verlinkt ebenso
  code     Code-Karte mit URL bleibt reiner Text (kein a)
  errors   0 Console-Errors
Screenshots nach argv[1]: <w>_textlink.png.
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import show_cards as sc  # noqa: E402

mo, ce = sc.mo, sc.ce
from playwright.sync_api import sync_playwright  # noqa: E402

SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
FAIL: list[str] = []
URL = "https://example.org/x?y=1"
TEXT = ("Bitte öffnen: " + URL + ".\n"
        "Nicht klickbar: javascript:alert(1)\n"
        '<img src=x onerror="window.__xss=1"><b>fett</b>')
SIZES = [s for s in ((1280, 800), (390, 844)) if str(s[0]) in os.environ.get("VH_SIZES", "1280,390").split(",")]

BIG = """() => { const d = document.querySelector('#vh-cards .vh-card-big .vh-card-txt');
  if (!d) return null;
  const as = [...d.querySelectorAll('a')].map(a => { const b = a.getBoundingClientRect();
    const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
    return { href: a.getAttribute('href'), text: a.textContent, target: a.target, rel: a.rel,
             top: hit === a || a.contains(hit), w: b.width, h: b.height }; });
  return { as, text: d.textContent, tags: [...d.querySelectorAll('*')].map(e => e.tagName),
           xss: window.__xss || 0 }; }"""


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        FAIL.append(what)


def open_big(page, title: str) -> dict | None:
    page.click("#vh-cards-pv")
    sc.wait(page, "() => !document.getElementById('vh-cards').hidden")
    page.click(f"#vh-cards .vh-card-row:has(.vh-card-t:text-is('{title}'))")
    sc.wait(page, "() => !!document.querySelector('#vh-cards .vh-card-big')")
    time.sleep(0.3)
    return page.evaluate(BIG)


def close_big(page) -> None:
    page.keyboard.press("Escape")
    sc.wait(page, "() => document.getElementById('vh-cards').hidden", 3000)


def run_case(browser, base, api, lk_url, w: int, h: int) -> None:
    tag = f"{w}"
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                              device_scale_factor=2, has_touch=w < 600, is_mobile=w < 600)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    agents = sc.Show(api)
    try:
        page.goto(base + f"/r/{mo.ROOM}?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
        agents.join_two()
        time.sleep(0.8)
        # 1) Text-Karte mit URL, javascript: und HTML
        agents.show(kind="text", text=TEXT, title="Linktest")
        sc.wait(page, "() => { const p = document.getElementById('vh-cards-pv'); return p && !p.hidden; }")
        st = open_big(page, "Linktest")
        check(st is not None, f"{tag} Text-Karte groß offen")
        st = st or {"as": [], "text": "", "tags": [], "xss": 0}
        a = st["as"]
        check(len(a) == 1, f"{tag} genau ein Link ({len(a)})")
        if a:
            check(a[0]["href"] == URL and a[0]["text"] == URL, f"{tag} href ohne Satzzeichen ({a[0]['href']!r})")
            check(a[0]["target"] == "_blank" and a[0]["rel"] == "noopener noreferrer",
                  f"{tag} target/rel ({a[0]['target']!r}, {a[0]['rel']!r})")
            check(a[0]["top"] and a[0]["w"] > 0 and a[0]["h"] > 0, f"{tag} Link sichtbar und obenauf (antippbar)")
        check("javascript:alert(1)" in st["text"] and not any("javascript" in (x["href"] or "") for x in a),
              f"{tag} javascript: nicht verlinkt")
        check(st["tags"] == ["A"] and '<b>fett</b>' in st["text"] and st["xss"] == 0,
              f"{tag} HTML bleibt Text (Elemente {st['tags']})")
        check(st["text"] == TEXT, f"{tag} Text vollständig unverändert")
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"{tag}_textlink.png"))
        close_big(page)
        # 2) ohne kind (Default text)
        agents.show(text="Doku unter https://voicehook.ai/docs/mcp, danke", title="Ohne kind")
        sc.wait(page, "() => document.querySelector('#vh-cards-pv .vh-cpv-t').textContent === 'Ohne kind'")
        st = open_big(page, "Ohne kind") or {"as": []}
        hrefs = [x["href"] for x in st["as"]]
        check(hrefs == ["https://voicehook.ai/docs/mcp"], f"{tag} ohne kind verlinkt, Komma nicht im Link {hrefs}")
        close_big(page)
        # 3) Code-Karte: URL bleibt Text
        agents.show(kind="code", text="curl " + URL, title="Code mit URL")
        sc.wait(page, "() => document.querySelector('#vh-cards-pv .vh-cpv-t').textContent === 'Code mit URL'")
        page.click("#vh-cards-pv")
        sc.wait(page, "() => !document.getElementById('vh-cards').hidden")
        page.click("#vh-cards .vh-card-row:has(.vh-card-t:text-is('Code mit URL'))")
        sc.wait(page, "() => !!document.querySelector('#vh-cards .vh-card-big pre')")
        n = page.evaluate("() => document.querySelectorAll('#vh-cards .vh-card-big pre a').length")
        check(n == 0, f"{tag} Code-Karte ohne Link ({n})")
        close_big(page)
        time.sleep(0.5)
        check(not errors, f"{tag} 0 Console-Errors {errors[:3]}")
    finally:
        agents.leave_all()
        ctx.close()
        time.sleep(1.0)


def main() -> int:
    proc, lk_url, _tmp = mo._start_lk()
    os.environ["LIVEKIT_URL"] = lk_url
    api_srv, api = ce._api_server()
    web, base = mo._serve(lk_url)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for w, h in SIZES:
                worker = sc.Worker(lk_url)
                worker.run(worker.join_all())
                try:
                    run_case(browser, base, api, lk_url, w, h)
                finally:
                    with contextlib.suppress(Exception):
                        worker.run(worker.close())
                    time.sleep(0.5)
            browser.close()
    finally:
        web.shutdown()
        api_srv.should_exit = True
        proc.terminate()
    print("GRÜN" if not FAIL else f"ROT: {len(FAIL)} Fehler", flush=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
