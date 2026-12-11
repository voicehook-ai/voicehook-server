"""E2E: ein Bridge-Agent NUR mit den curl-Zeilen aus skills/voicehook-join/SKILL.md
(Produktentscheidung 10.10.2026, für Nicht-MCP-Agenten wie opencode, Codex, curl).

Die beiden bash-Blöcke des Quickstarts werden aus dem Skill gelesen und wörtlich per bash
ausgeführt; ersetzt werden nur die Platzhalter, die der Skill selbst nennt ({{INVITE_URL}},
<your-label>, <your-model>), und jede spätere Zeile beginnt wie im Skill vorgeschrieben mit
`D=... B=...;`. Ausgelassen wird nur `next` (wartet bis 50 s); `leave` läuft am Schluss.
Echter livekit-server, echter API-Server (in-process), Worker-Ersatz mit echtem
decisions.Hub, Chromium als Mensch. Geprüft im Browser: Board (doing), Activity-Zeile,
Emoji am Chip, show-Code-Karte und show-Bild aus einer Datei (SVG per base64, Bild lädt),
zwei Entscheidungen (Ja/Nein und Optionen mit Empfehlung), info (GET) mit peers;
0 Console-Errors.

Lauf: python3 tests/e2e/bridge_curl_skill.py [shot_dir]   (Exit 0 = grün)
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).parent))

import decision_board as db  # noqa: E402  (setzt Env, Logging, API-Start, Worker-Ersatz)
import mobile_board_sheet as mb  # noqa: E402
import multi_operator_ui as mo  # noqa: E402

SKILL = ROOT / "skills" / "voicehook-join" / "SKILL.md"
PLAN_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500" font-family="system-ui, sans-serif">'
            '<rect width="800" height="500" fill="#ffffff"/><rect x="60" y="180" width="240" height="140" rx="16" '
            'fill="#e8f6f8" stroke="#1f7f90" stroke-width="5"/><text x="180" y="262" font-size="40" '
            'text-anchor="middle">Heute</text><rect x="500" y="180" width="240" height="140" rx="16" fill="#e8f6f8" '
            'stroke="#1f7f90" stroke-width="5"/><text x="620" y="262" font-size="40" text-anchor="middle">Morgen</text>'
            '<path d="M310 250h170" stroke="#1f7f90" stroke-width="6"/></svg>\n')


def blocks() -> tuple[str, list[str]]:
    text = SKILL.read_text(encoding="utf-8")
    bash = re.findall(r"```bash\n(.*?)\n```", text, re.S)
    assert len(bash) >= 2, "Quickstart-Blöcke fehlen"
    return bash[0], [ln for ln in bash[1].splitlines() if ln.strip()]


def sh(cmd: str, cwd: str, timeout: float = 60) -> str:
    r = subprocess.run(["bash", "-c", cmd], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    return r.stdout + r.stderr


def run(shots: str | None) -> int:
    from playwright.sync_api import sync_playwright

    from agent.tokens import mint_invite

    if shots:
        os.makedirs(shots, exist_ok=True)
    proc, lk_url, _tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    api = db.start_api(lk_url)
    worker = db.Worker(lk_url)
    ck = db.Check()
    work = tempfile.mkdtemp(prefix="vh-curl-")
    Path(work, "plan.svg").write_text(PLAN_SVG, encoding="utf-8")
    ok = True
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            ctx = mb._context(browser, 1280, 800, "de", "dark", False)
            page = ctx.new_page()
            errs = db._errors(page)
            db._route(page, lk_url, mo.HOST, db.HUMAN)

            def card_proxy(route):   # Kartenbilder kommen vom echten API-Server
                path = route.request.url.split("://", 1)[1].split("/", 1)[1]
                resp = route.fetch(url=f"{api}/{path}")
                route.fulfill(response=resp)
            page.route("**/api/card/**", card_proxy)
            db._join_page(page, base)
            worker.run(worker.start())

            first, lines = blocks()
            inv = mint_invite(mo.ROOM, 900, secret=db.INVITE_SECRET)
            invite_url = f"{api}/r/{mo.ROOM}?invite={inv}"
            q1 = (first.replace("{{INVITE_URL}}", invite_url).replace("<your-label>", "opencode")
                  .replace("<your-model>", "gpt-5"))
            out = sh(q1, work)
            m = re.search(r"D=(\S+) B=(\S+) ready", out)
            ck("join (Block 1 wörtlich)", bool(m), out[-300:])
            prefix = f"D={m.group(1)} B={m.group(2)};"
            ran: dict[str, str] = {}
            for ln in lines:
                if "/api/bridge/next" in ln or "/api/bridge/leave" in ln:
                    continue
                name = re.search(r"/api/bridge/(\w+)", ln).group(1)
                key = name if name not in ran else f"{name}2"
                ran[key] = sh(prefix + " " + ln, work)
                time.sleep(0.4)   # Sendelimit (20 / 10 s) und Reihenfolge im Browser
            ck("curl-Antworten", all(('"ok":true' in v.replace(" ", "")) or k.startswith("info") for k, v in ran.items())
               and '"type":"status"' in ran["info"].replace(" ", "") and '"peers"' in ran["info"],
               json.dumps({k: v[:120] for k, v in ran.items()}, ensure_ascii=False))
            # Browser: Board, Activity, Emoji am Chip (Lebenszeichen der Brücke alle 10 s)
            page.wait_for_function("() => !document.getElementById('btn-vh-board').hidden", timeout=25000)
            if page.evaluate("() => document.getElementById('vh-opp-board').hidden"):   # erster Status öffnet es selbst (Einblendung)
                page.click("#btn-vh-board")
            page.wait_for_function("() => (document.querySelector('#vh-opp-board .vh-opp-doing') || {}).textContent"
                                   " === 'baut den Fix, ETA 2 min'", timeout=10000)
            page.click("#btn-vh-log")
            page.wait_for_function("() => [...document.querySelectorAll('#vh-opp-log .vh-opp-l')]"
                                   ".some(e => e.textContent.includes('Tests laufen'))", timeout=10000)
            chip = page.evaluate("() => document.getElementById('vh-presence').textContent")
            ck("board+activity+emoji", "🛠" in chip and "opencode" in chip, chip)
            if shots:
                page.screenshot(path=os.path.join(shots, "curl-board-log.png"))
            # show: Code-Karte + Bild aus Datei
            page.wait_for_function("() => { const e = document.getElementById('vh-cards-pv'); return e && !e.hidden; }",
                                   timeout=10000)
            # seit #293: Pill öffnet die Liste aller Karten; ein Eintrag öffnet die Karte groß
            page.click("#vh-cards-pv")
            page.wait_for_function("() => document.querySelectorAll('#vh-cards .vh-card-row').length === 2", timeout=10000)
            rows = page.evaluate("() => [...document.querySelectorAll('#vh-cards .vh-card-row')].map(r => r.dataset.kind)")
            page.click("#vh-cards .vh-card-row[data-kind=code]")
            page.wait_for_selector("#vh-cards .vh-card-big pre", timeout=10000)
            code = page.evaluate("() => document.querySelector('#vh-cards .vh-card-big').textContent")
            page.click("#vh-cards .vh-card-back")
            page.click("#vh-cards .vh-card-row[data-kind=image]")
            page.wait_for_function("() => { const i = document.querySelector('#vh-cards .vh-card-big .vh-card-img');"
                                   " return i && i.complete && i.naturalWidth > 0; }", timeout=10000)
            big = page.evaluate("() => document.querySelector('#vh-cards .vh-card-big').textContent")
            ck("show code + bild aus datei", sorted(rows) == ["code", "image"] and "git push origin main" in code
               and "Plan" in big, f"{rows} {code[:80]!r} {big[:40]!r}")
            if shots:
                page.screenshot(path=os.path.join(shots, "curl-cards.png"))
            page.keyboard.press("Escape")
            # decide: Ja/Nein und Optionen
            db._open_panel(page)
            p = db._until(lambda: (lambda x: x if x and len(x["items"]) == 2 else None)(db._panel(page)), "2 Entscheidungen")
            ck("decide ja/nein + optionen", p["items"][0]["q"] == "#1 · opencode: Soll ich den Fix jetzt deployen?"
               and p["items"][0]["yn"] == ["Ja", "Nein"]
               and [o["rec"] for o in p["items"][1]["opts"]] == [True, False], json.dumps(p, ensure_ascii=False))
            if shots:
                page.screenshot(path=os.path.join(shots, "curl-decide.png"))
            # leave (letzte Zeile des Skills, wörtlich)
            leave = next(ln for ln in lines if "/api/bridge/leave" in ln)
            out = sh(prefix + " " + leave, work)
            ck("leave", '"type":"leaving"' in out.replace(" ", "") and not Path(m.group(1), "h").exists(), out[:200])
            ck("console", not errs, str(errs[:5]))
            ctx.close()
            browser.close()
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"FAIL {type(e).__name__}: {str(e)[:300]}")
    finally:
        with contextlib.suppress(Exception):
            worker.run(worker.room.disconnect(), 5)
        srv.shutdown()
        proc.terminate()
    for name, good, detail in ck.rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if ok and all(g for _n, g, _d in ck.rows) else 1


if __name__ == "__main__":
    code = run(sys.argv[1] if len(sys.argv) > 1 else None)
    sys.stdout.flush()
    os._exit(code)
