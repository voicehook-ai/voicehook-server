"""E2E (headless Chromium, gemockter LiveKit-Raum): Mitschrift als EIN Block je Turn und Sprecher.

Produktentscheidung 17.10. (Vorschau abgenommen): ein Satz kam in drei Nutzer-Zeilen ("Ich hab s in die Gruppe
gezogen bei mir auf" / "n" / "Browser."), Operator-Reste nach Abbruch als eigene Zeilen.

Erwartet:
  turn      Worker hält die id je livekit-Turn, Text wächst: genau EINE Nutzer-Zeile mit dem Endtext
  box       Nutzer-Zeile hat den Kasten wie die Operator-Blöcke (1px Rahmen, Radius 6px, Hintergrund
            in Nutzerfarbe, padding 5px 9px, margin 4px 0), links
  fallback  neue id desselben Sprechers < 8 s nach seinem letzten Stück: dieselbe Zeile; >= 8 s: neue
  speaker   anderer Mensch (speaker) bzw. anderer Agent direkt danach: eigene Zeile in eigener Farbe
  oprest    Operator-say abgebrochen, Rest neu gesprochen: EINE Zeile, gesprochener Text ohne
            durchgestrichene Doppelung
  delta     Deltas Antworten werden nie zusammengelegt
  0 Console-Errors.
Lauf: python3 tests/e2e/transcript_block_ui.py   (Exit 0 = grün; SHOTS=<dir> für Screenshots)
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
DEEPSEEK = ("deepseek-xy-cd34", "DeepSeek", "deepseek-v4")

ROWS_JS = """() => [...document.querySelectorAll('#vh-transcript .vh-tr-row')].filter(r => !r.classList.contains('system'))
  .map(r => { const cs = getComputedStyle(r); return {
    role: ['user', 'agent', 'operator', 'senior'].find(c => r.classList.contains(c)) || '?',
    op: r.dataset.op || '', text: r.querySelector('.vh-tr-txt').innerText.trim(),
    cut: !!r.querySelector('.vh-tr-cut'), color: cs.color, bg: cs.backgroundColor, bw: cs.borderTopWidth,
    bc: cs.borderTopColor, rad: cs.borderTopLeftRadius, pad: cs.paddingTop + ' ' + cs.paddingLeft,
    mar: cs.marginTop + ' ' + cs.marginBottom, left: Math.round(r.getBoundingClientRect().left) }; })"""


def _emit(page, topic: str, obj: dict) -> None:
    page.evaluate("""([topic, obj]) => { const r = window.lkRoom; const p = r.remoteParticipants.get('agent-AJ_test1');
      r.emit('DataReceived', new TextEncoder().encode(JSON.stringify(obj)), p, 0, topic); }""", [topic, obj])
    time.sleep(0.12)


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _rows(page) -> list[dict]:
    return page.evaluate(ROWS_JS)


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
        axis._join(page, *DEEPSEEK)
        time.sleep(0.4)
        t0 = time.time()
        page.evaluate("() => { document.querySelectorAll('#vh-transcript .vh-tr-row').forEach(r => r.remove()); }")

        # turn: Worker hält die id je livekit-Turn, Text wächst (Inhabers Beispiel)
        for txt, fin in (("Ich hab s in die Gruppe gezogen bei mir auf", False),
                         ("Ich hab s in die Gruppe gezogen bei mir auf", True),
                         ("Ich hab s in die Gruppe gezogen bei mir auf n", True),
                         ("Ich hab s in die Gruppe gezogen bei mir auf n Browser.", True)):
            _emit(page, "transcript", {"role": "user", "text": txt, "id": "u-1", "t": t0, "final": fin, "speaker": "Inhaber"})
        r = _rows(page)
        assert [x["text"] for x in r] == ["Inhaber: Ich hab s in die Gruppe gezogen bei mir auf n Browser."], ("turn", r)
        u = r[0]
        assert u["bw"] == "1px" and u["rad"] == "6px" and u["pad"] == "5px 9px" and u["mar"] == "4px 4px", ("box", u)
        assert u["bg"] not in ("rgba(0, 0, 0, 0)", "transparent"), ("box bg", u)
        notes.append("turn+box ok")

        # fallback: neue id desselben Sprechers 3 s später -> gleiche Zeile; Platz/Uhrzeit bleiben
        _emit(page, "transcript", {"role": "user", "text": "Nur für die Optik halt.", "id": "u-2", "t": t0 + 3, "final": True,
                                   "speaker": "Inhaber"})
        r = _rows(page)
        assert len(r) == 1 and r[0]["text"].endswith("Browser. Nur für die Optik halt."), ("fallback <8s", r)
        _emit(page, "transcript", {"role": "user", "text": "Und noch was.", "id": "u-2", "t": t0 + 3, "final": True,
                                   "speaker": "Inhaber"})  # spätere Fassung derselben id ersetzt nur ihren Teil
        r = _rows(page)
        assert len(r) == 1 and r[0]["text"].endswith("Browser. Und noch was."), ("fallback update", r)

        # speaker: anderer Mensch direkt danach -> eigene Zeile
        _emit(page, "transcript", {"role": "user", "text": "Hallo zusammen.", "id": "u-3", "t": t0 + 4, "final": True,
                                   "speaker": "Anna"})
        r = _rows(page)
        assert [x["text"] for x in r][-1] == "Anna: Hallo zusammen." and len(r) == 2, ("speaker", r)

        # >= 8 s: neue Zeile, auch beim selben Sprecher
        _emit(page, "transcript", {"role": "user", "text": "Später.", "id": "u-4", "t": t0 + 20, "final": True,
                                   "speaker": "Anna"})
        assert len(_rows(page)) == 3, ("fallback >=8s", _rows(page))
        notes.append("fallback+speaker ok")

        # oprest: Claude-say abgebrochen, Rest neu gesprochen -> EINE Zeile ohne durchgestrichene Doppelung
        _emit(page, "transcript.live", {"phase": "start", "role": "operator", "id": "h1", "op": CLAUDE[0],
                                        "text": "Deploy ist durch, Healthcheck grün."})
        _emit(page, "transcript.live", {"phase": "end", "role": "operator", "id": "h1", "op": CLAUDE[0], "interrupted": True})
        _emit(page, "transcript", {"role": "operator", "op": CLAUDE[0], "text": "Deploy ist durch,", "id": "m1",
                                   "t": time.time(), "speaker": "Claude"})
        time.sleep(0.3)
        _emit(page, "transcript.live", {"phase": "start", "role": "operator", "id": "h2", "op": CLAUDE[0],
                                        "text": "Healthcheck grün."})
        _emit(page, "transcript.live", {"phase": "end", "role": "operator", "id": "h2", "op": CLAUDE[0], "interrupted": False})
        time.sleep(0.4)
        r = _rows(page)
        ops = [x for x in r if x["role"] == "operator"]
        assert len(ops) == 1 and ops[0]["text"].endswith("Deploy ist durch, Healthcheck grün.") and not ops[0]["cut"], ("oprest", r)

        # anderer Agent direkt danach: eigene Zeile, eigene Farbe
        _emit(page, "transcript.live", {"phase": "start", "role": "operator", "id": "h3", "op": DEEPSEEK[0], "text": "Index steht."})
        _emit(page, "transcript.live", {"phase": "end", "role": "operator", "id": "h3", "op": DEEPSEEK[0], "interrupted": False})
        time.sleep(0.4)
        ops = [x for x in _rows(page) if x["role"] == "operator"]
        assert len(ops) == 2 and ops[0]["color"] != ops[1]["color"] and ops[0]["op"] != ops[1]["op"], ("op getrennt", ops)
        notes.append("oprest+agent ok")

        # delta: zwei Antworten direkt hintereinander bleiben zwei Zeilen
        _emit(page, "transcript", {"role": "agent", "text": "Alles klar.", "id": "a1", "t": time.time()})
        _emit(page, "transcript", {"role": "agent", "text": "Mache ich.", "id": "a2", "t": time.time()})
        assert len([x for x in _rows(page) if x["role"] == "agent"]) == 2, ("delta", _rows(page))
        notes.append("delta getrennt")
        r = _rows(page)
        users = [x for x in r if x["role"] == "user"]
        assert all(x["left"] == users[0]["left"] for x in users), ("links", users)
        _shot(page, f"block-{w}-{theme}")
        if SHOTS:  # ganzer Verlauf von oben
            page.evaluate("() => { document.getElementById('vh-transcript').scrollTop = 0; }")
            time.sleep(0.2)
            page.locator("#vh-transcript").screenshot(path=str(Path(SHOTS) / f"block-{w}-{theme}-top.png"))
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
        for w, hgt, theme in [(1280, 800, "dark"), (1280, 800, "light"), (700, 768, "dark")]:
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
