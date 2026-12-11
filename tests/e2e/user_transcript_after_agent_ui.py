"""E2E: Inhaber spricht im selben Turn weiter, nachdem Delta gesprochen hat (Live-Bug 29.10.,
flux-onyx-bold-FEUA: 34 von 140 Finals erschienen weder unten in der Mitschrift noch in der
Live-Zeile). Die Pakete erzeugt der echte TranscriptSegments(hold_turn=True) des Workers in der
Reihenfolge des Logs: Nutzer interim+final, Delta spricht, Nutzer spricht weiter (interim+final).
Geprüft: der neue Satz steht in der LETZTEN Mitschrift-Zeile und in der Live-Zeile (#vh-tr-ticker),
Positivkontrolle: der erste Satz bleibt in seiner Zeile vor Delta. Normal, minimiert, Ring aus;
1280 und 390; 0 Console-Errors.
Lauf: uv run --python <venv>/bin/python --with playwright python tests/e2e/user_transcript_after_agent_ui.py  (Exit 0 = grün)"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps"))

import std_voice_picker as base_t  # noqa: E402
from operator_alive_ui import _serve  # noqa: E402

from agent.worker import TranscriptSegments  # noqa: E402

WORKER, ROOM, ck = base_t.WORKER, base_t.ROOM, base_t.ck
ONE, TWO = "Bitte prüf den Build", "und schick mir danach den Link"


def packets() -> list[dict]:
    import time
    t0 = time.time() - 20
    now = [t0]
    ts = TranscriptSegments(clock=lambda: now[0], hold_turn=True)
    out = []

    def user(final: bool, text: str) -> None:
        out.append({"role": "user", "speaker": "Inhaber", "text": text, **ts.user(None, final, text)})

    ts.user_speaking(t0)
    user(False, "Bitte prüf")
    user(True, ONE)
    now[0] = t0 + 3
    ts.agent_speaking(t0 + 3)
    out.append({"role": "agent", "speaker": "Delta", "text": "Ich gebe es weiter.", "id": "a-1",
                "t": round(t0 + 3, 3), "final": True})
    now[0] = t0 + 5
    ts.user_speaking(t0 + 5)
    user(False, "und schick mir")
    user(True, TWO)
    return out


def run_case(br, base: str, name: str, kw: dict, mode: str, ring_off: bool) -> None:
    print(f"[{name} {mode}{' ring-aus' if ring_off else ''}]")
    st = {"logged_in": False, "live": False, "acct": "", "puts": []}
    ctx = br.new_context(locale="de-DE", permissions=["microphone"], **kw)
    ctx.add_init_script("try { localStorage.setItem('vh-purpose-dismissed-v1', '1');"
                        + (" localStorage.setItem('vh-ring-off-v1', '1');" if ring_off else "") + " } catch (_) {}")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    base_t._route(page, st)
    page.route("**/api/room/watch-sessions*", lambda r: r.fulfill(status=200, content_type="application/json",
                                                                  body='{"owner": false, "machines": []}'))
    page.goto(base + f"/r/{ROOM}?go=1")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    page.evaluate(f"() => window.lkRoom._agentJoin('{WORKER}')")
    page.evaluate(f"() => window.vhTranscriptSet('{mode}')")
    seen = []
    for p in packets():
        page.evaluate(f"(o) => window.lkRoom._data('{WORKER}', 'transcript', o)", p)
        page.wait_for_timeout(120)
        seen.append(page.evaluate("() => (document.getElementById('vh-tr-ticker') || {}).textContent || ''"))
    page.wait_for_timeout(300)
    rows = page.eval_on_selector_all(
        "#vh-transcript .vh-tr-row:not(.system) .vh-tr-txt", "ts => ts.map(t => t.textContent)")
    ck(f"{name} {mode} new sentence in last row", bool(rows) and TWO in rows[-1], str(rows))
    ck(f"{name} {mode} new sentence in live line", TWO in seen[-1], str(seen))
    ck(f"{name} {mode} control: first sentence before Delta",
       len(rows) >= 3 and ONE in rows[-3] and "Ich gebe" in rows[-2] and TWO not in rows[-3], str(rows))
    if ring_off:
        ck(f"{name} ring really off", page.evaluate("() => document.documentElement.classList.contains('vh-ring-off')"))
    ck(f"{name} no h-scroll", page.evaluate("() => document.documentElement.scrollWidth <= innerWidth"))
    ck(f"{name} console", not errs, "; ".join(errs[:3]))
    ctx.close()


def main() -> int:
    srv, base = _serve()
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            try:
                for name, kw in (("1280", {"viewport": {"width": 1280, "height": 800}}),
                                 ("390", {"viewport": {"width": 390, "height": 740}, "is_mobile": True,
                                          "has_touch": True})):
                    run_case(br, base, name, kw, "bottom", False)
                    run_case(br, base, name, kw, "min", False)
                    run_case(br, base, name, kw, "bottom", True)
            finally:
                br.close()
    finally:
        srv.shutdown()
    print(f"{'OK' if not base_t.fails else 'FAILED'}: {len(base_t.fails)} failed check(s)")
    return 1 if base_t.fails else 0


if __name__ == "__main__":
    sys.exit(main())
