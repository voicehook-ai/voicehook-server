"""E2E (gemockter LiveKit-Raum wie decision_details_ui.py): Entscheidungs-Panel haengt neue Karten UNTEN an
(Produktentscheidung 29.10.2026: "neue Karten oben, meine Ansicht rutscht weg").

  order     gemischte Ankunft (12, 9, 15, 10) -> Anzeige 9, 10, 12, 15 (strikt nach Nummer aufsteigend);
            Karte ohne Nummer (n fehlt/0) steht hinter denen mit Nummer, nach Eintreffzeit
  stable    Leser steht bei Karte #9; 5 neue Karten (hoehere Nummern) kommen: Lage der Karte #9 im Panel
            unveraendert (+-1 px), Reihenfolge aelteste oben
  anchor    eine Karte OBEN verschwindet (delete): Karte #9 bleibt an ihrer Stelle
  hint      "N neue unten" nur bei neuen Karten ausserhalb des sichtbaren Bereichs, richtige Zahl;
            Klick scrollt hin und blendet aus; Scrollen bis unten blendet ebenfalls aus
  reload    Replay in anderer Reihenfolge nach Reset -> gleiche Anzeige
  layout    0 Console-Errors, kein horizontaler Scroll
Lauf: python tests/e2e/decision_append_bottom_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

B = {"op": OP, "agent": "Claude Code", "options": [], "state": "open"}
IDS = "() => [...document.querySelectorAll('#vh-opp-dec .vh-opp-body > .vh-opp-sec:not(.vh-dec-done-sec) .vh-dec-it')].map(e => e.dataset.id)"
POS = """(id) => { const p = document.querySelector('#vh-opp-dec'), e = p.querySelector(".vh-dec-it[data-id='" + id + "']");
  return e ? e.getBoundingClientRect().top - p.getBoundingClientRect().top : null; }"""
HINT = """() => { const h = document.querySelector('#vh-opp-dec .vh-dec-newb'); return h && !h.hidden ? h.textContent : null; }"""
PAN = "() => { const p = document.querySelector('#vh-opp-dec'); return { st: p.scrollTop, sh: p.scrollHeight, ch: p.clientHeight }; }"


def _card(page, n: int, **kw) -> None:
    _dec(page, {**B, "id": f"d{n}", "n": n, "q": f"Frage Nummer {n} mit etwas Text, damit sie Platz braucht?",
                "created": time.time(), **kw})


def case(br, base: str, name: str, kw: dict, locale: str, shot_dir: str | None, rows: list) -> None:
    def ck(label: str, ok: bool, detail: str = "") -> None:
        rows.append((f"{name} {label}", bool(ok), detail[:300]))
        print(("ok   " if ok else "FAIL ") + f"{name} {label} {detail[:200] if not ok else ''}")

    en = locale.startswith("en")
    ctx = br.new_context(locale=locale, permissions=["microphone"], **kw)
    ctx.add_init_script("try { localStorage.setItem('vh-purpose-dismissed-v1', '1'); } catch (_) {}")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    _route(page)
    page.vh_base = base
    _setup(page, base)
    _data(page, "delta.decisions", {"op": "reset"}, sender="agent-AJ_test1")
    page.wait_for_timeout(200)
    # order: gemischte Ankunft
    for n in (12, 9, 15, 10):
        _card(page, n)
    _card(page, 0, id="dnone", q="Ohne Nummer")
    page.wait_for_timeout(300)
    ids = page.evaluate(IDS)
    ck("order 9,10,12,15,ohne", ids == ["d9", "d10", "d12", "d15", "dnone"], str(ids))
    # Lesesituation: viele Karten
    _data(page, "delta.decisions", {"op": "reset"}, sender="agent-AJ_test1")
    for n in range(1, 13):
        _card(page, n)
    page.wait_for_timeout(300)
    pan = page.evaluate(PAN)
    ck("panel scrolls", pan["sh"] > pan["ch"] + 100, str(pan))
    page.evaluate("() => { const p = document.querySelector('#vh-opp-dec'); p.scrollTop = p.scrollHeight; }")   # Leser hat alles gesehen
    page.wait_for_timeout(200)
    ck("hint: nach Durchlesen keiner", page.evaluate(HINT) is None, str(page.evaluate(HINT)))
    page.evaluate("(id) => document.querySelector(\"#vh-opp-dec .vh-dec-it[data-id='\" + id + \"']\").scrollIntoView({block: 'center'})", "d9")
    page.wait_for_timeout(200)
    before = page.evaluate(POS, "d9")
    st0 = page.evaluate(PAN)["st"]
    for n in range(13, 18):
        _card(page, n)
    page.wait_for_timeout(500)
    after = page.evaluate(POS, "d9")
    ck("stable: Karte #9 bleibt", after is not None and abs(after - before) <= 1, f"{before} -> {after}")
    ck("stable: scrollTop gleich", abs(page.evaluate(PAN)["st"] - st0) <= 1, f"{st0} -> {page.evaluate(PAN)['st']}")
    ids = page.evaluate(IDS)
    ck("stable: aelteste oben", ids == [f"d{n}" for n in range(1, 18)], str(ids))
    h = page.evaluate(HINT)
    below = page.evaluate("""() => { const p = document.querySelector('#vh-opp-dec'), pb = p.getBoundingClientRect().bottom;
      return [13, 14, 15, 16, 17].filter(n => p.querySelector(".vh-dec-it[data-id='d" + n + "']").getBoundingClientRect().top >= pb - 4).length; }""")
    exp = f"{below} new below" if en else f"{below} neue unten"
    ck("hint: Zahl = Karten ausserhalb", h is not None and 0 < below <= 5 and h == exp, f"{h!r} erwartet {exp!r}")
    # Karte oben verschwindet
    _data(page, "delta.decisions", {"op": "delete", "id": "d1"}, sender="agent-AJ_test1")
    _data(page, "delta.decisions", {"op": "delete", "id": "d2"}, sender="agent-AJ_test1")
    page.wait_for_timeout(400)
    a2 = page.evaluate(POS, "d9")
    ck("anchor: Karte oben weg, #9 bleibt", a2 is not None and abs(a2 - before) <= 1, f"{before} -> {a2}")
    ck("anchor: Hinweis bleibt", page.evaluate(HINT) == exp, str(page.evaluate(HINT)))
    if shot_dir:
        page.screenshot(path=f"{shot_dir}/dec-append-{name}.png")
    # Klick scrollt hin und blendet aus
    if page.query_selector("#vh-opp-dec .vh-dec-newb"):
        bb = page.eval_on_selector("#vh-opp-dec .vh-dec-newb", "e => { const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }")
        page.mouse.click(bb[0], bb[1])
    page.wait_for_timeout(700)
    ck("hint: Klick blendet aus", page.evaluate(HINT) is None, str(page.evaluate(HINT)))
    vis = page.evaluate("""() => { const p = document.querySelector('#vh-opp-dec'), e = p.querySelector(".vh-dec-it[data-id='d13']");
      const a = e.getBoundingClientRect(), b = p.getBoundingClientRect(); return [a.top - b.top, b.height]; }""")
    ck("hint: Klick scrollt zur ersten neuen", 0 <= vis[0] < vis[1] - 20, str(vis))
    # neu unten, schon am Ende: kein Hinweis
    page.evaluate("() => { const p = document.querySelector('#vh-opp-dec'); p.scrollTop = p.scrollHeight; }")
    page.wait_for_timeout(200)
    _card(page, 18)
    page.wait_for_timeout(400)
    ck("hint: am Ende kein Hinweis", page.evaluate(HINT) is None, str(page.evaluate(HINT)))
    # Hinweis, dann selbst bis unten scrollen -> weg
    page.evaluate("() => { const p = document.querySelector('#vh-opp-dec'); p.scrollTop = 0; }")
    page.wait_for_timeout(200)
    _card(page, 19)
    page.wait_for_timeout(400)
    ck("hint: 1 neue", ("1 new below" if en else "1 neue unten") == (page.evaluate(HINT) or ""), str(page.evaluate(HINT)))
    page.evaluate("() => { const p = document.querySelector('#vh-opp-dec'); p.scrollTop = p.scrollHeight; p.dispatchEvent(new Event('scroll')); }")
    page.wait_for_timeout(400)
    ck("hint: Scrollen bis unten blendet aus", page.evaluate(HINT) is None, str(page.evaluate(HINT)))
    # reload: Replay in anderer Reihenfolge
    _data(page, "delta.decisions", {"op": "reset"}, sender="agent-AJ_test1")
    for n in (7, 3, 9, 4):
        _card(page, n)
    page.wait_for_timeout(300)
    ck("reload: gleiche Reihenfolge", page.evaluate(IDS) == ["d3", "d4", "d7", "d9"], str(page.evaluate(IDS)))
    ck("no h-scroll", page.evaluate("() => document.documentElement.scrollWidth <= innerWidth"))
    ck("console", not [e for e in errs if "404" not in e], "; ".join(errs[:3]))
    ctx.close()


def main() -> int:
    shot = sys.argv[1] if len(sys.argv) > 1 else None
    if shot:
        Path(shot).mkdir(parents=True, exist_ok=True)
    srv, base = _serve()
    rows: list = []
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            try:
                case(br, base, "1280", {"viewport": {"width": 1280, "height": 800}}, "de-DE", shot, rows)
                case(br, base, "390", {"viewport": {"width": 390, "height": 740}, "is_mobile": True, "has_touch": True}, "de-DE", shot, rows)
                case(br, base, "320", {"viewport": {"width": 320, "height": 640}, "is_mobile": True, "has_touch": True}, "de-DE", shot, rows)
                case(br, base, "1280-en", {"viewport": {"width": 1280, "height": 800}}, "en-US", shot, rows)
            finally:
                br.close()
    finally:
        srv.shutdown()
    bad = [r for r in rows if not r[1]]
    print(f"{'OK' if not bad else 'FAILED'}: {len(bad)} failed of {len(rows)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
