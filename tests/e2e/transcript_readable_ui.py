"""E2E (headless Chromium, gemockter LiveKit-Raum): neueste Mitschrift-Nachricht ab ihrer Oberkante lesbar.

Produktentscheidung 10.10. (Desktop, nach dem Auflegen): "readability of the messages below is cropped cut off".
Die Mitschrift im Panel "normal" schlug immer ganz unten an. Passt die neueste Nachricht nicht
ganz hinein (kleines Panel nach dem Auflegen, lange Agenten-Nachricht), war nur ihre letzte Zeile
zu sehen, die Blase oben angeschnitten.

Erwartet (Panelhöhe unverändert, Design-Freeze):
  - nach jeder neuen Nachricht und nach dem Auflegen beginnt die neueste Nachricht (keine
    System-Zeile) sichtbar an ihrer Oberkante; passt sie ganz hinein, ist sie ganz sichtbar
  - jede Nachricht ist per Scroll ganz erreichbar (Oberkante oben, Unterkante im Scrollbereich)
  - wer selbst hochscrollt, wird bei einer Höhenänderung nicht zurückgerissen
  - Panelhöhe nach dem Auflegen = --vh-wrap-h wie bisher
  - Handy (320/390): Mitschrift-Sheet geöffnet, neueste Nachricht ab Oberkante
  - 0 Console-Errors
Lauf: python3 tests/e2e/transcript_readable_ui.py   (Exit 0 = grün; SHOTS=<dir> für Screenshots)
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_end_ui as h  # noqa: E402  (lokaler Server, /api-Stubs, Fake-LiveKit)
import chip_row_axis as axis  # noqa: E402  (_join externer Agent, DISC_JS)

SHOTS = os.environ.get("SHOTS")
CLAUDE = ("claude-mbp-ab12", "Claude", "opus-5-5")
SHORT = "Ok."
MID = "Can you check the staging deploy and tell me if the health check is green?"
LONG = ("Alright, here is the full picture before I go. The deploy went through on staging, the health check "
        "is green and the rollback path is tested. Two open items remain: the invoice webhook still retries "
        "twice on timeouts, and the mobile sheet needs one more pass at 320 px. I will hand both to the agents "
        "now, keep the agents moving and report back in the chat. If anything breaks in the meantime, ping me "
        "here and I will pick it up first thing tomorrow morning. Bye!")

NEWEST = """() => { const tr = document.getElementById('vh-transcript');
  const rows = [...tr.querySelectorAll('.vh-tr-row:not(.system)')]; const row = rows[rows.length - 1];
  const r = tr.getBoundingClientRect(), b = row.getBoundingClientRect(), cs = getComputedStyle(tr);
  const inTop = r.top + parseFloat(cs.borderTopWidth), inBot = inTop + tr.clientHeight;
  return { top: b.top - inTop, bot: b.bottom - inBot, h: b.height, view: tr.clientHeight,
           fits: b.height <= tr.clientHeight - parseFloat(cs.paddingTop), cls: row.className }; }"""

REACH = """() => { const tr = document.getElementById('vh-transcript'); const bad = [];
  const rows = [...tr.querySelectorAll('.vh-tr-row')];
  rows.forEach((row, i) => { row.scrollIntoView({ block: 'start' });
    const r = tr.getBoundingClientRect(), b = row.getBoundingClientRect();
    const topOk = b.top >= r.top - 1 && b.top < r.bottom;
    const below = b.bottom - r.bottom;   // was unter der Kante liegt, muss per Scroll erreichbar sein
    const room = tr.scrollHeight - tr.clientHeight - tr.scrollTop;
    if (!topOk || below > room + 1) bad.push({ i, top: Math.round(b.top - r.top), below: Math.round(below), room: Math.round(room) }); });
  return { n: rows.length, bad }; }"""


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _send(page, role: str, text: str) -> None:
    page.evaluate("""([role, text]) => { const r = window.lkRoom; const p = r.remoteParticipants.get('agent-AJ_test1');
      r.emit('DataReceived', new TextEncoder().encode(JSON.stringify(role === 'senior'
        ? { role: 'agent', text: '[SAY] ' + text, op: 'claude-mbp-ab12' } : { role, text })), p, 0, 'transcript'); }""",
                  [role, text])
    time.sleep(0.25)


def _newest_ok(page, where: str) -> str:
    n = page.evaluate(NEWEST)
    assert n["top"] >= -1, f"{where}: neueste Nachricht oben angeschnitten (top {n['top']:.1f}px, Höhe {n['h']:.0f}, Sicht {n['view']})"
    assert n["top"] < n["view"], f"{where}: neueste Nachricht nicht im Bild (top {n['top']:.1f}, Sicht {n['view']})"
    if n["fits"]:
        assert n["bot"] <= 1, f"{where}: neueste Nachricht passt, ist aber unten abgeschnitten ({n['bot']:.1f}px)"
    return f"{where}: top {n['top']:.0f}/{n['view']}px{' ganz' if n['fits'] and n['bot'] <= 1 else ' ab Oberkante'}"


def _reach_ok(page, where: str) -> str:
    r = page.evaluate(REACH)
    assert not r["bad"], f"{where}: nicht ganz erreichbar {r['bad']}"
    return f"{where}: {r['n']} Zeilen erreichbar"


def run_desktop(browser, base: str, w: int, hgt: int, theme: str, lang: str) -> tuple[str, bool, str]:
    tag = f"desktop/{w}x{hgt}/{theme}/{lang}"
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE" if lang == "de" else "en-US",
                              viewport={"width": w, "height": hgt})
    ctx.add_init_script(f"try{{localStorage.setItem('vh-theme-v1','{theme}');localStorage.setItem('vh.lang','{lang}');}}catch(_){{}}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    h._route(page)
    notes = []
    try:
        h._start_call(page, base)
        axis._join(page, *CLAUDE)   # externer Agent: Einladung zu, Panel in Standardhöhe
        time.sleep(0.4)
        for i, (role, text) in enumerate([("user", MID), ("agent", SHORT), ("user", "And the invoice webhook?"), ("senior", LONG)]):
            _send(page, role, text)
            notes.append(_newest_ok(page, f"call#{i + 1}"))
        n = page.evaluate(NEWEST)
        assert n["h"] >= 8 * 15, f"{tag}: lange Nachricht hat nur {n['h']:.0f}px (< 8 Zeilen)"
        _shot(page, f"tr-{w}-{theme}-{lang}-a-call")
        notes.append(_reach_ok(page, "call"))
        page.evaluate(axis.DISC_JS["lk"])
        page.click("#btn-vh-call")  # Auflegen
        page.wait_for_function("() => !window.lkRoom || window.lkRoom.state !== 'connected'", timeout=5000)
        time.sleep(1.0)
        notes.append(_newest_ok(page, "ended"))
        g = page.evaluate("""() => ({ wrap: document.getElementById('vh-transcript-wrap').getBoundingClientRect().height,
          std: parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--vh-wrap-h')),
          sys: !!document.querySelector('#vh-transcript .vh-tr-row.system') })""")
        assert abs(g["wrap"] - g["std"]) <= 1, f"{tag}: Panelhöhe nach dem Auflegen {g['wrap']:.0f} statt {g['std']:.0f}"
        assert g["sys"], f"{tag}: keine System-Zeile nach dem Auflegen"
        notes.append(f"Panel {g['wrap']:.0f}px = --vh-wrap-h")
        _shot(page, f"tr-{w}-{theme}-{lang}-b-ended")
        notes.append(_reach_ok(page, "ended"))
        # Selbst hochgescrollt: Höhenänderung reisst nicht zurück
        page.evaluate("() => { document.getElementById('vh-transcript').scrollTop = 0; }")
        time.sleep(0.2)
        page.set_viewport_size({"width": w, "height": hgt - 60})
        time.sleep(0.5)
        st = page.evaluate("() => document.getElementById('vh-transcript').scrollTop")
        assert st <= 1, f"{tag}: nach Hochscrollen und Resize zurückgerissen (scrollTop {st})"
        # wieder ganz nach unten gescrollt: Höhenänderung setzt die neueste Nachricht an die Oberkante
        page.evaluate("() => { const tr = document.getElementById('vh-transcript'); tr.scrollTop = tr.scrollHeight; }")
        time.sleep(0.2)
        page.set_viewport_size({"width": w, "height": hgt})
        time.sleep(0.5)
        notes.append(_newest_ok(page, "resize"))
        assert not errors, f"Console-Errors {errors[:5]}"
        return (tag, True, "; ".join(notes))
    except Exception as e:  # noqa: BLE001
        return (tag, False, f"{e!r}"[:600] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def run_phone(browser, base: str, w: int, hgt: int, theme: str, lang: str) -> tuple[str, bool, str]:
    tag = f"phone/{w}x{hgt}/{theme}/{lang}"
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE" if lang == "de" else "en-US",
                              viewport={"width": w, "height": hgt}, is_mobile=True, has_touch=True)
    ctx.add_init_script(f"try{{localStorage.setItem('vh-theme-v1','{theme}');localStorage.setItem('vh.lang','{lang}');}}catch(_){{}}")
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
        for role, text in [("user", MID), ("agent", SHORT), ("user", "And the invoice webhook?"), ("senior", LONG)]:
            _send(page, role, text)
        page.evaluate(axis.DISC_JS["lk"])
        page.click("#btn-vh-call")
        page.wait_for_function("() => !window.lkRoom || window.lkRoom.state !== 'connected'", timeout=5000)
        time.sleep(1.0)
        _shot(page, f"tr-{w}-{theme}-{lang}-b-ended")
        page.click("#vhm-tog")   # Mitschrift-Sheet auf (Pfeil im Kopf)
        time.sleep(0.8)
        notes.append(_newest_ok(page, "sheet"))
        _shot(page, f"tr-{w}-{theme}-{lang}-c-sheet")
        notes.append(_reach_ok(page, "sheet"))
        assert not errors, f"Console-Errors {errors[:5]}"
        return (tag, True, "; ".join(notes))
    except Exception as e:  # noqa: BLE001
        return (tag, False, f"{e!r}"[:600] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def run() -> int:
    srv, base = h._serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        only = os.environ.get("ONLY", "")
        for w, hgt, theme, lang in [(1280, 800, "dark", "de"), (1440, 900, "light", "en"),
                                    (1280, 800, "light", "en"), (1440, 900, "dark", "de"), (700, 768, "dark", "de")]:
            if only != "phone":
                results.append(run_desktop(browser, base, w, hgt, theme, lang))
        for w, hgt, theme, lang in [(320, 568, "dark", "en"), (390, 844, "light", "de")]:
            results.append(run_phone(browser, base, w, hgt, theme, lang))
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(f"{'OK  ' if good else 'FAIL'} {name}: {detail}")
    print("GRÜN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
