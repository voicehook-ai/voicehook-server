"""E2E: Kein Stimmen- oder Engine-Name im Transkript (Produktentscheidung 06.11., ersetzt "Engine je Satz" vom 28.10.):
Pakete mit tts zeigen nur den Sprecher ("Router:", "Delta:"), nie Google/Qwen/Stimmenname. Der Hinweis
"Google statt eigener Stimme" kommt einmal je Grund als Toast. Gemockter LiveKit-Raum, Pakete vom
Worker. 1280 DE + EN, 390 DE.
Lauf: uv run --with playwright python tests/e2e/engine_label_ui.py  (Exit 0 = grün)"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

import std_voice_picker as base_t  # noqa: E402
from operator_alive_ui import _serve  # noqa: E402

WORKER, ROOM, ck = base_t.WORKER, base_t.ROOM, base_t.ck
OP = "router-x1"


def run_case(br, base: str, name: str, kw: dict, locale: str) -> None:
    print(f"[{name}]")
    en = locale.startswith("en")
    st = {"logged_in": False, "live": False, "acct": "", "puts": []}
    ctx = br.new_context(locale=locale, permissions=["microphone"], **kw)
    ctx.add_init_script("try { localStorage.setItem('vh-purpose-dismissed-v1', '1'); } catch (_) {}")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    base_t._route(page, st)
    page.goto(base + f"/r/{ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    page.evaluate(f"() => window.lkRoom._agentJoin('{WORKER}')")
    send = lambda obj: page.evaluate(f"(o) => window.lkRoom._data('{WORKER}', 'transcript', o)", obj)  # noqa: E731
    send({"role": "operator", "op": OP, "speaker": "Router", "text": "Der Build ist grün.", "id": "s1", "final": True,
          "tts": {"engine": "qwen", "voice": "Ryan"}})
    send({"role": "agent", "speaker": "Delta", "text": "Ich schaue nach.", "id": "s2", "final": True,
          "tts": {"engine": "google", "voice": "Charon", "instead": "qwen", "reason": "starting"}})
    send({"role": "agent", "speaker": "Delta", "text": "Ohne Angabe.", "id": "s3", "final": True})
    page.wait_for_timeout(600)
    who = page.eval_on_selector_all("#vh-transcript .vh-tr-row .vh-tr-who", "ws => ws.map(w => w.textContent)")
    ck(f"{name} speaker only, router", "Router:" in who, str(who))
    ck(f"{name} speaker only, delta", who.count("Delta:") >= 2, str(who))
    ck(f"{name} no voice or engine name", not any(w in " ".join(who) for w in ("Google", "Qwen", "Charon", "Ryan")),
       str(who))
    # Eigene Stimme startet nicht (Produktentscheidung 29.10.): einmal je Call ein Hinweis im Call, nicht nur im Stimmen-Fenster
    send({"role": "agent", "speaker": "Delta", "text": "Eins.", "id": "s4", "final": True,
          "tts": {"engine": "google", "voice": "Charon", "instead": "qwen", "reason": "failed"}})
    page.wait_for_timeout(300)
    toast = page.evaluate("() => (document.getElementById('vh-tuo-toast') || {}).textContent || ''")
    ck(f"{name} failed -> notice in call", ("GPU taken" if en else "Grafikkarte belegt") in toast, toast)
    page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.textContent = ''; }")
    send({"role": "agent", "speaker": "Delta", "text": "Zwei.", "id": "s5", "final": True,
          "tts": {"engine": "google", "voice": "Charon", "instead": "qwen", "reason": "failed"}})
    page.wait_for_timeout(300)
    toast2 = page.evaluate("() => (document.getElementById('vh-tuo-toast') || {}).textContent || ''")
    ck(f"{name} notice only once per reason", toast2 == "", toast2)
    ck(f"{name} no h-scroll", page.evaluate("() => document.documentElement.scrollWidth <= innerWidth"))
    ck(f"{name} console", not errs, "; ".join(errs[:3]))
    ctx.close()


def main() -> int:
    srv, base = _serve()
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            try:
                run_case(br, base, "1280", {"viewport": {"width": 1280, "height": 800}}, "de-DE")
                run_case(br, base, "390-phone", {"viewport": {"width": 390, "height": 740}, "is_mobile": True,
                                                 "has_touch": True}, "de-DE")
                run_case(br, base, "1280-en", {"viewport": {"width": 1280, "height": 800}}, "en-US")
            finally:
                br.close()
    finally:
        srv.shutdown()
    print(f"{'OK' if not base_t.fails else 'FAILED'}: {len(base_t.fails)} failed check(s)")
    return 1 if base_t.fails else 0


if __name__ == "__main__":
    sys.exit(main())
