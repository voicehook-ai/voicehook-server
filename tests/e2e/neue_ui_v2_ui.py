"""NEUE-UI V2 (Produktentscheidung 29.10., Variante 2): Beta-Schalter + Entscheidungs-Overlay.
Aus bei Beta=off (alte UI Fallback), an bei offener Entscheidung mit >=2 Optionen; Klick A
sendet delta.decide {option:0}. 390 + 1280. Exit 0 = gruen.

Lauf: uv run --with playwright python tests/e2e/neue_ui_v2_ui.py
"""
from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from operator_alive_ui import _route, _serve, _start_call  # noqa: E402

fails: list[str] = []


def ck(name: str, ok: bool, got: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{got}]"))
    if not ok:
        fails.append(name)


WORKER = "agent-AJ_test1"
DEC = {"op": "upsert", "item": {"id": "d1", "n": 1, "q": "Schlanker machen oder Ziele links lassen?",
                                "state": "open", "options": ["Schlanker machen", "Ziele links lassen"],
                                "created": 0, "verdict": "option"}}


def _push_dec(page) -> None:
    page.evaluate("(o) => window.vhDecOnPacket(o)", DEC)
    page.wait_for_timeout(150)


def _run(page, dev: str) -> None:
    # Beta aus: kein Overlay, auch mit offener Entscheidung
    page.evaluate("() => { try { localStorage.setItem('vh-beta-ui-v1','0'); } catch(e){} window.vhDecOverlaySync && window.vhDecOverlaySync(); }")
    _push_dec(page)
    ck(f"{dev} beta-aus kein Overlay", page.is_hidden("#vh-dec-ov"))
    # Beta an: Overlay mit Frage + 2 Knoepfen
    sent = page.evaluate("""() => { window.__sent = []; const r = window.lkRoom;
      r.localParticipant.publishData = (data, opts) => { try { window.__sent.push({t: opts && opts.topic, b: new TextDecoder().decode(data)}); } catch(e){} };
      try { localStorage.setItem('vh-beta-ui-v1','1'); } catch(e){}
      window.vhDecOverlaySync && window.vhDecOverlaySync(); return true; }""")
    page.wait_for_timeout(150)
    ck(f"{dev} beta-an Overlay sichtbar", page.is_visible("#vh-dec-ov"), str(sent))
    btns = page.eval_on_selector_all("#vh-dec-ov-btns .vh-dec-ov-b span:last-child", "ns => ns.map(n => n.textContent)")
    ck(f"{dev} zwei Optionen gross", btns == ["Schlanker machen", "Ziele links lassen"], str(btns))
    q = page.text_content("#vh-dec-ov-q")
    ck(f"{dev} Frage im Overlay", "Schlanker machen oder" in (q or ""), str(q))
    # Klick A -> delta.decide option 0, Overlay zu
    page.click("#vh-dec-ov-btns .vh-dec-ov-b:first-child")
    page.wait_for_timeout(150)
    s = page.evaluate("() => window.__sent || []")
    hit = any(x.get("t") == "delta.decide" and '"option":0' in x.get("b", "") and '"d1"' in x.get("b", "") for x in s)
    ck(f"{dev} Klick A sendet delta.decide option 0", hit, str(s))
    ck(f"{dev} Overlay nach Klick zu", page.is_hidden("#vh-dec-ov"))
    _run_rev(page, dev)


def _run_rev(page, dev: str) -> None:
    """Sicherheitsreview 19.11.: die Frage ändert sich bei offenem Overlay (rev 1 -> 2): das Overlay baut neu
    (neue Frage, neue Knöpfe); ein Klick auf einen Knopf des alten Overlays schickt die ANGEZEIGTE rev 1, die der
    Worker verwirft (apps/agent/tests/test_perm_card_immutable.py, stale), der neue Knopf rev 2."""
    page.evaluate("(o) => window.vhDecOnPacket(o)", {"op": "upsert", "item": {**DEC["item"], "state": "decided", "by": "Du"}})
    item = {"id": "d2", "n": 2, "state": "open", "created": 0, "options": ["Jetzt", "Morgen"],
            "q": "Deploy jetzt?", "rev": 1}
    page.evaluate("(o) => window.vhDecOnPacket(o)", {"op": "upsert", "item": item})
    page.wait_for_timeout(150)
    page.evaluate("() => { window.__sent = []; window.__oldBtn = document.querySelector('#vh-dec-ov-btns .vh-dec-ov-b'); }")
    q1 = page.text_content("#vh-dec-ov-q")
    page.evaluate("(o) => window.vhDecOnPacket(o)",
                  {"op": "upsert", "item": {**item, "q": "Alles löschen und deployen?", "options": ["Ja, alles", "Nein"], "rev": 2}})
    page.wait_for_timeout(150)
    q2 = page.text_content("#vh-dec-ov-q")
    st = page.evaluate("""() => ({ rev: document.getElementById('vh-dec-ov').dataset.rev, old: window.__oldBtn && window.__oldBtn.isConnected,
      btns: [...document.querySelectorAll('#vh-dec-ov-btns .vh-dec-ov-b span:last-child')].map(n => n.textContent) })""")
    ck(f"{dev} rev neu: Overlay neu gebaut", q1 == "Deploy jetzt?" and q2 == "Alles löschen und deployen?" and st["rev"] == "2"
       and st["old"] is False and st["btns"] == ["Ja, alles", "Nein"], f"{q1} | {q2} | {st}")
    page.evaluate("() => window.__oldBtn.click()")   # Klick, der noch auf dem alten Overlay landete
    page.wait_for_timeout(150)
    old = [x["b"] for x in page.evaluate("() => window.__sent || []") if x.get("t") == "delta.decide"]
    ck(f"{dev} alter Klick schickt die angezeigte rev 1", len(old) == 1 and '"rev":1' in old[0] and '"d2"' in old[0], str(old))
    page.evaluate("() => { window.__sent = []; window.vhDecOverlaySync(); }")
    page.wait_for_timeout(150)
    if len(sys.argv) > 1:
        Path(sys.argv[1]).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(sys.argv[1]) / f"overlay-rev2-{dev}.png"))
    page.click("#vh-dec-ov-btns .vh-dec-ov-b:first-child")
    page.wait_for_timeout(150)
    new = [x["b"] for x in page.evaluate("() => window.__sent || []") if x.get("t") == "delta.decide"]
    ck(f"{dev} neuer Klick schickt rev 2", len(new) == 1 and '"rev":2' in new[0], str(new))


def main() -> int:
    srv, base = _serve()
    try:
        with sync_playwright() as p:
            for vw, vh, dev in ((1280, 800, "1280"), (390, 780, "390")):
                br = p.chromium.launch()
                pg = br.new_page(viewport={"width": vw, "height": vh})
                errs: list[str] = []

                def _err(m, errs=errs):
                    if m.type == "error" and "404" not in m.text:
                        errs.append(m.text)
                pg.on("console", _err)
                _route(pg)
                _start_call(pg, base)
                _run(pg, dev)
                ck(f"{dev} console", not errs, "; ".join(errs[:2]))
                br.close()
    finally:
        srv.shutdown()
    print(f"{'OK' if not fails else 'FAILED'}: {len(fails)} failed check(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
