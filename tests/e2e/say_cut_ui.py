"""E2E (headless Chromium, gemockter LiveKit-Raum): abgebrochene Aussage endet in der Mitschrift
an der Abbruchstelle (Produktentscheidung 20.10.2026, keen-flux-orbit-T5MM: Stimme brach mitten im Satz ab,
die Mitschrift zeigte weiter den vollen Text).

Erwartet:
  cut      Operator-say abgebrochen, `transcript` bringt den gesprochenen Teil: Zeile = gesprochener
           Teil + leise Marke "…" (.vh-tr-cutmark), kein Rest (auch nicht durchgestrichen), Ticker gleich
  cut0     abgebrochen ohne gesprochenes Stück: nur "Name: …"
  pause    transcript.live pause: Aufdecken steht; resume: geht weiter
  delta    Deltas Final mit interrupted: Marke; leeres Final nach Zwischenfassung: nur "Delta: …"
  ok       Positivkontrolle: nicht abgebrochen = ganzer Text, keine Marke
  0 Console-Errors, keine Querlaufleiste. Viewports 320/390/1280 (1280 hell und dunkel).
Lauf: python3 tests/e2e/say_cut_ui.py   (Exit 0 = grün; SHOTS=<dir> für Screenshots)
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_end_ui as h  # noqa: E402  (lokaler Server, /api-Stubs, Fake-LiveKit)
import chip_row_axis as axis  # noqa: E402  (_join externer Agent)

SHOTS = os.environ.get("SHOTS")
CLAUDE = ("claude-mbp-ab12", "Claude", "opus-5-5")
LONG = ("Deploy ist durch, der Healthcheck ist grün und die Vorschau läuft. Ich schaue mir jetzt noch "
        "die Logs vom Wochenende an und melde mich gleich mit einer kurzen Zusammenfassung.")

ROWS_JS = """() => [...document.querySelectorAll('#vh-transcript .vh-tr-row')].filter(r => !r.classList.contains('system'))
  .map(r => ({ role: ['user', 'agent', 'operator', 'senior'].find(c => r.classList.contains(c)) || '?',
    text: r.querySelector('.vh-tr-txt').innerText.trim(), strike: !!r.querySelector('.vh-tr-cut'),
    mark: !!r.querySelector('.vh-tr-cutmark'), pend: !!r.querySelector('.vh-tr-pend'),
    markOp: (() => { const m = r.querySelector('.vh-tr-cutmark'); return m ? getComputedStyle(m).opacity : null; })(),
    markTitle: (r.querySelector('.vh-tr-cutmark') || {}).title || '' }))"""
SHOWN_JS = """() => { const r = [...document.querySelectorAll('#vh-transcript .vh-tr-row.operator')].pop(); if (!r) return -1;
  const t = r.querySelector('.vh-tr-txt'); const p = t.querySelector('.vh-tr-pend');
  return t.innerText.replace(p ? p.innerText : '', '').trim().split(/\\s+/).length; }"""


def _emit(page, topic: str, obj: dict) -> None:
    page.evaluate("""([topic, obj]) => { const r = window.lkRoom; const p = r.remoteParticipants.get('agent-AJ_test1');
      r.emit('DataReceived', new TextEncoder().encode(JSON.stringify(obj)), p, 0, topic); }""", [topic, obj])
    time.sleep(0.12)


def _rows(page) -> list[dict]:
    return page.evaluate(ROWS_JS)


def _clear(page) -> None:
    page.evaluate("() => { document.querySelectorAll('#vh-transcript .vh-tr-row').forEach(r => r.remove()); }")


def _op(page, phase: str, sid: str, **kw) -> None:
    _emit(page, "transcript.live", {"phase": phase, "role": "operator", "id": sid, "op": CLAUDE[0], **kw})


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def run_case(browser, base: str, w: int, hgt: int, theme: str) -> tuple[str, bool, str]:
    tag = f"{w}x{hgt}/{theme}"
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": hgt})
    ctx.add_init_script(f"try{{localStorage.setItem('vh-theme-v1','{theme}');localStorage.setItem('vh.lang','de');}}catch(_){{}}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    h._route(page)
    notes = []
    try:
        h._start_call(page, base)
        axis._join(page, *CLAUDE)
        time.sleep(0.4)
        _clear(page)

        # cut: gesprochener Teil + Marke, kein (durchgestrichener) Rest; Ticker endet gleich
        _op(page, "start", "c1", text=LONG, speaker="Claude")
        time.sleep(0.6)
        _op(page, "end", "c1", interrupted=True)
        _emit(page, "transcript", {"role": "operator", "op": CLAUDE[0], "text": "Deploy ist durch,", "id": "m1",
                                   "t": time.time(), "speaker": "Claude", "interrupted": True})
        time.sleep(0.2)
        r = _rows(page)
        assert len(r) == 1 and r[0]["text"] == "Claude: Deploy ist durch, …", ("cut text", r)
        assert r[0]["mark"] and not r[0]["strike"] and not r[0]["pend"], ("cut marks", r)
        assert r[0]["markOp"] == "0.45" and r[0]["markTitle"] == "abgebrochen", ("cut mark style", r)
        tick = page.evaluate("() => { const t = document.getElementById('vh-tr-ticker'); return [t.textContent, t._vhFull]; }")
        assert tick[0] == "Claude: Deploy ist durch, …" and tick[1] == tick[0], ("ticker", tick)
        _shot(page, f"cut-{w}-{theme}")
        notes.append("cut ok")

        # cut0: abgebrochen ohne gesprochenes Stück -> nur die Marke
        _clear(page)
        _op(page, "start", "c2", text="Kurzer Zwischenstand zur Migration.", speaker="Claude")
        _op(page, "end", "c2", interrupted=True)
        time.sleep(1.8)
        r = _rows(page)
        assert len(r) == 1 and r[0]["text"] == "Claude: …" and r[0]["mark"] and not r[0]["strike"], ("cut0", r)
        notes.append("cut0 ok")

        # pause: Aufdecken steht, resume geht weiter
        _clear(page)
        _op(page, "start", "c3", text=LONG, speaker="Claude")
        time.sleep(0.4)
        _op(page, "pause", "c3")
        n1 = page.evaluate(SHOWN_JS)
        time.sleep(1.2)
        n2 = page.evaluate(SHOWN_JS)
        assert n1 == n2 and n1 < len(LONG.split()), ("pause steht", n1, n2)
        _op(page, "resume", "c3")
        time.sleep(1.0)
        n3 = page.evaluate(SHOWN_JS)
        assert n3 > n2, ("resume", n2, n3)
        _op(page, "end", "c3", interrupted=False)
        time.sleep(0.2)
        r = _rows(page)
        assert r[-1]["text"] == "Claude: " + LONG and not r[-1]["mark"], ("ok nach pause", r)
        notes.append(f"pause {n1}={n2}<{n3} ok")

        # delta: Final mit interrupted -> Marke; leeres Final nach Zwischenfassung -> nur Marke
        _clear(page)
        _emit(page, "transcript", {"role": "agent", "text": "Ich schau mir den Build an und melde mich gleich.",
                                   "id": "d1", "t": time.time(), "final": False, "speaker": "Delta"})
        _emit(page, "transcript", {"role": "agent", "text": "", "id": "d1", "t": time.time(), "final": True,
                                   "speaker": "Delta", "interrupted": True})
        _emit(page, "transcript", {"role": "agent", "text": "Das dauert noch", "id": "d2", "t": time.time() + 1,
                                   "final": True, "speaker": "Delta", "interrupted": True})
        r = _rows(page)
        assert [x["text"] for x in r] == ["Delta: …", "Delta: Das dauert noch …"], ("delta", r)
        assert all(x["mark"] for x in r), ("delta mark", r)
        notes.append("delta ok")

        # ok: Positivkontrolle ohne Abbruch
        _op(page, "start", "c4", text="Index steht.", speaker="Claude")
        _op(page, "end", "c4", interrupted=False)
        time.sleep(0.2)
        r = _rows(page)
        assert r[-1]["text"] == "Claude: Index steht." and not r[-1]["mark"], ("ok", r)
        notes.append("ok ok")
        _shot(page, f"all-{w}-{theme}")
        if SHOTS:
            page.locator("#vh-transcript").screenshot(path=str(Path(SHOTS) / f"transcript-{w}-{theme}.png"))
        sw = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert sw <= 0, ("hscroll", sw)
        assert not errors, f"Console-Errors {errors[:5]}"
        return (tag, True, "; ".join(notes))
    except Exception as e:  # noqa: BLE001
        return (tag, False, f"{e!r}"[:700] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def run() -> int:
    srv, base = h._serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, hgt, theme in [(320, 640, "dark"), (390, 844, "dark"), (1280, 800, "dark"), (1280, 800, "light")]:
            results.append(run_case(browser, base, w, hgt, theme))
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(f"{'OK  ' if good else 'FAIL'} {name}: {detail}")
    print("GRÜN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
