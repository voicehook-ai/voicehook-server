"""E2E (headless Chromium, gemockter LiveKit-Raum wie operator_alive_ui.py): Silent Mode am eigenen Chip
(humanstate.py, Produktentscheidung 19.10.2026 abends).

  mic       Mikro aus -> Pill "stumm" am Chip "Du", Paket delta.human {mic_muted:true} an den Worker
  speaker   Ton aus -> Pill "hört nicht zu" (vor "stumm"), {speaker_muted:true}
  back      Ton und Mikro wieder an -> Pill weg, Zustand false an den Worker
Desktop 1280 x 900 und Handy 390 x 844, 0 Console-Errors. Screenshots silent-*.png in shot_dir.
Lauf: uv run --with playwright python tests/e2e/silent_mode_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import API, _route, _serve, _start_call  # noqa: E402

API.setdefault("/api/version", {"server_version": "test", "server_commit": "test"})
WORKER = "agent-AJ_test1"
CHIP_JS = """() => { const c = document.querySelector('#vh-presence .vh-pres-chip[data-slot="user"]');
  const s = c.querySelector('.vh-pres-hs'); return { on: c.classList.contains('hs'), text: s ? s.textContent : null,
  shown: !!s && getComputedStyle(s).display !== 'none' }; }"""


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    fails: list[str] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        print(("PASS " if ok else "FAIL ") + name + (f"  {detail}" if detail and not ok else ""))
        if not ok:
            fails.append(name)

    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for vp in ({"width": 1280, "height": 900}, {"width": 390, "height": 844}):
                tag = str(vp["width"])
                ctx = br.new_context(permissions=["microphone"], locale="de-DE", viewport=vp)
                page = ctx.new_page()
                errs: list[str] = []
                page.on("console", lambda m, errs=errs: errs.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e, errs=errs: errs.append(str(e)))
                _route(page)
                _start_call(page, base)
                page.evaluate("""() => { window.__sent = []; const lp = window.lkRoom.localParticipant;
                    lp.publishData = async (data, opts) => { window.__sent.push({ topic: opts && opts.topic,
                      dest: opts && opts.destinationIdentities, obj: JSON.parse(new TextDecoder().decode(data)) }); }; }""")

                def human(page=page) -> list[dict]:  # noqa: ANN001
                    return [s for s in page.evaluate("() => window.__sent") if s["topic"] == "delta.human"]

                page.click("#btn-mute")
                page.wait_for_timeout(200)
                c = page.evaluate(CHIP_JS)
                ck(f"{tag} mic pill", c == {"on": True, "text": "stumm", "shown": True}, str(c))
                h = human()
                ck(f"{tag} mic sent", bool(h) and h[-1]["obj"] == {"mic_muted": True, "speaker_muted": False, "away": False}
                   and h[-1]["dest"] == [WORKER], str(h))
                page.click("#btn-speaker")
                page.wait_for_timeout(200)
                c = page.evaluate(CHIP_JS)
                ck(f"{tag} speaker pill", c["on"] and c["text"] == "hört nicht zu", str(c))
                ck(f"{tag} speaker sent", human()[-1]["obj"]["speaker_muted"] is True, str(human()))
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"silent-{tag}.png"))
                page.click("#btn-speaker")
                page.click("#btn-mute")
                page.wait_for_timeout(200)
                c = page.evaluate(CHIP_JS)
                ck(f"{tag} back", not c["on"] and human()[-1]["obj"] == {"mic_muted": False, "speaker_muted": False, "away": False},
                   f"{c} {human()[-1]}")
                ck(f"{tag} no h-scroll", page.evaluate("() => document.documentElement.scrollWidth <= innerWidth"))
                ck(f"{tag} console", not errs, "; ".join(errs[:3]))
                ctx.close()
            br.close()
    finally:
        srv.shutdown()
    print("GRÜN" if not fails else f"ROT: {len(fails)} Fehler")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
