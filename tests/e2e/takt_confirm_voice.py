"""E2E (echter lokaler livekit-server + echter livekit-client im Browser): Update-Frequenz im
Regler bestätigt Delta sofort per Stimme (Produktentscheidung 20.10.2026: "30 Sekunden eingestellt, keine
Voice-Bestätigung").

Worker-Ersatz wie status_takt_regler_ui.py: ECHTE relay-Handler (build_relay_handlers,
statustakt.StatusTakt) an einem echten rtc.Room, nur die Sprachausgabe ist eine Attrappe.
Geprüft je Viewport (DE 1280/390/320, EN 1280/390):
  join     gemerkter Wert beim Join (localStorage) gilt beim Worker, Delta bleibt still
  30s      Klick "30 s": Worker sec:30 sofort, Delta sagt einen Satz mit "30 Sekunden"
  5min     Klick "5 Min": Worker 5min, Delta sagt einen anderen Satz mit "fünf Minuten"
  30s-2    Klick "30 s" erneut: wieder bestätigt, nie derselbe Satz wie direkt davor
  layout   kein horizontaler Scroll, Bestätigungstext sichtbar; 0 Console-Errors (404 der
           /api-Attrappe ausgenommen, jede andere fehlgeschlagene Ressource zählt)
Lauf: python3 tests/e2e/takt_confirm_voice.py [shot_dir]   (Exit 0 = grün)
Env: LIVEKIT_SERVER_BIN. Positivkontrolle: gegen origin/main rot (kein gesprochener Satz).
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import status_takt_regler_ui as base  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

mo = base.mo


def _spoken(peers) -> list[str]:  # noqa: ANN001
    s = peers.session
    return [hd.text for hd in s.handles if hd not in s.replies]


def _one(browser, url: str, lk_url: str, lang: str, w: int, h: int, shot_dir: str | None) -> list[str]:
    tag = f"{lang}_{w}"
    en = lang == "en"
    notes: list[str] = []
    ctx = browser.new_context(permissions=["microphone"], locale="en-US" if en else "de-DE",
                              viewport={"width": w, "height": h}, device_scale_factor=2)
    page = ctx.new_page()
    page.set_default_timeout(90000)
    errors: list[str] = []
    bad: list[str] = []   # 404 nur von der /api-Attrappe (mo._route) zählt nicht, alles andere schon
    page.on("response", lambda r: bad.append(r.url) if r.status >= 400 and "/api/" not in r.url else None)
    page.on("console", lambda m: errors.append(m.text) if m.type == "error"
            and not m.text.startswith("Failed to load resource") else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    shot = (lambda n: page.screenshot(path=os.path.join(shot_dir, f"{tag}_{n}.png"))) if shot_dir else (lambda n: None)
    page.add_init_script("try { localStorage.setItem('vh-takt-v2', '1min'); } catch (_) {}")
    from agent import lang as call_lang  # Call-Sprache des Workers (worker.py setzt sie je Call)

    call_lang.set_current("en" if en else "de")
    peers = base.Peers(lk_url)
    try:
        base._open(page, url, lang)
        peers.run(peers.join_worker())
        peers.run(peers.join_claude())
        base._shown(page, "Agent kommt", timeout=30000)
        base._poll(lambda: peers._takt_state()["user_set"], limit=15, what="gemerkter Wert beim Worker")
        time.sleep(1.0)
        assert _spoken(peers) == [], f"{tag}: Satz beim Join {_spoken(peers)}"
        base._expand(page)
        shot("0_join_still")
        notes.append("Join: gemerkter Wert gilt, still")

        def click(stage: str, mode: str, words: str, n: int, name: str) -> str:
            # vorige Bestätigung abwarten (6 s, danach klappt der Regler ein), dann aufklappen
            base._poll(lambda: page.evaluate("() => document.getElementById('vh-takt-ok').hidden"),
                       limit=20, what="Bestätigung weg")
            base._tap(page, stage)
            o = page.evaluate(base.BOX)
            assert o["ok"] and o["ok"]["svg"], f"{tag}: Bestätigung im Panel fehlt {o['ok']}"
            base._poll(lambda: peers._takt_state()["mode"] == mode, limit=10, what=f"Worker {mode}")
            time.sleep(0.4)
            shot(name)
            said = base._poll(lambda: len(_spoken(peers)) >= n and _spoken(peers), limit=10,
                              what=f"Stimm-Bestätigung {stage}")
            assert len(said) == n and words in said[-1], f"{tag}: {said}"
            assert not page.evaluate(base.BOX)["hscroll"], f"{tag}: horizontaler Scroll"
            return said[-1]

        a = click("30s", "sec:30", "30 seconds" if en else "30 Sekunden", 1, "1_klick_30s")
        b = click("5min", "5min", "five minutes" if en else "fünf Minuten", 2, "2_klick_5min")
        c = click("30s", "sec:30", "30 seconds" if en else "30 Sekunden", 3, "3_klick_30s_nochmal")
        assert a != c, f"{tag}: zweimal derselbe Satz {a!r}"
        notes.append(f"Delta: {a!r} / {b!r} / {c!r}")
        assert not errors, f"{tag}: Console-Errors {errors[:5]}"
        assert not bad, f"{tag}: fehlgeschlagene Ressourcen {bad[:5]}"
    finally:
        peers.run(peers.close())
        ctx.close()
    return notes


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    srv, url = base._serve()
    results = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for lang, w, h in (("de", 1280, 800), ("de", 390, 844), ("de", 320, 640), ("en", 1280, 800), ("en", 390, 844)):
                try:
                    results.append((f"{lang} {w}", True, "; ".join(_one(browser, url, lk_url, lang, w, h, shot_dir))))
                except Exception as e:  # noqa: BLE001
                    results.append((f"{lang} {w}", False, repr(e)[:600]))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    print(json.dumps({"pass": sum(r[1] for r in results), "total": len(results)}))
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
