"""E2E (headless Chromium, gemockter LiveKit-Raum wie window_layout_ui.py): veraltete Sektionen und neue
Entscheidungen (Produktentscheidung 19.10.2026 abends).

1280 x 800, dunkel und hell; Agent + Helfer Produkt Review, Ring-Lab; Board, Aktivität, Entscheidungen offen.
  board     Stand älter als 3 Min.: Sektion gedämpft (vh-sec-old), Alter "vor 4 min" in --vh-pan-stale (stale);
            ab 15 Min. zugeklappt (Klick öffnet trotzdem); ab 60 Min. weg; neuer Stand: wieder da, frisch
  activity  letzte Zeile älter als 3 Min.: gedämpft; ab 15 Min. weg (nur die letzten 15 Min.); neue Zeile: wieder da
  decision  Sektion zugeklappt und Panel minimiert, Zeiger über dem Panel: neue offene Frage ändert nichts;
            2 s nach dem Verlassen: Sektion auf, Panel mittel, Frage sichtbar
Je Lauf 0 Console-Errors. Lauf: uv run --with playwright python tests/e2e/panel_stale_ui.py [shot_dir]
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import OP, SECS_JS, _data, _dec, _items  # noqa: E402
from window_layout_ui import BOX, _setup  # noqa: E402

SE, RL = "laptop-01: Produkt Review", "laptop-01: Ring-Lab"
SEC = """([pid, name]) => { const b = document.querySelector('#' + pid + ' .vh-opp-body');
  const s = [...b.children].find(x => x.classList.contains('vh-opp-sec') && ((x.querySelector('.vh-opp-nm') || {}).textContent || '').replace(/^[▾▸]/, '') === name);
  if (!s) return null; const a = s.querySelector('.vh-opp-age');
  return { old: s.classList.contains('vh-sec-old'), shut: s.classList.contains('vh-sec-shut'), age: a ? a.textContent : null,
           stale: !!(a && a.classList.contains('stale')), c: a ? getComputedStyle(a).color : null }; }"""
AGE_BOARD = "([key, ms]) => window.vhSecAgeShift('board', key, ms)"
AGE_LOG = "([key, ms]) => window.vhSecAgeShift('log', key, ms)"


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:500]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for theme in ("dark", "light"):
            tag = f"1280-{theme}"
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800})
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-st')) {{ sessionStorage.setItem('vhx-st', '1'); localStorage.clear(); }}"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            try:
                _setup(page, base)
                for k in ("board", "log", "dec"):
                    page.evaluate(f"() => window.vhOppSet('{k}', true)")
                page.mouse.move(200, 30)
                page.wait_for_timeout(1300)
                acc = page.evaluate("""() => { const t = document.createElement('i'); t.style.color = 'var(--vh-pan-stale)';
                  document.getElementById('vh-opp-board').appendChild(t); const c = getComputedStyle(t).color; t.remove(); return c; }""")

                # Statusboard: Ring-Lab ohne offene Frage (wer auf den Menschen wartet, wird nie gedämpft, 20.10.)
                d5 = next(i for i in _items() if i["id"] == "d5")
                _dec(page, {**d5, "state": "decided", "option": 0, "verdict": "option", "by": "Inhaber", "by_id": "host-x", "at": time.time()})
                page.wait_for_timeout(5600)
                s0 = page.evaluate(SEC, ["vh-opp-board", "Ring-Lab"])
                page.evaluate(AGE_BOARD, [RL, 4 * 60000])
                page.wait_for_timeout(1200)
                s1 = page.evaluate(SEC, ["vh-opp-board", "Ring-Lab"])
                ck(f"{tag} board stale 3 min", bool(s0 and not s0["old"]) and bool(s1 and s1["old"] and s1["stale"] and s1["age"] == "vor 4 min"
                   and s1["c"] == acc and not s1["shut"]), json.dumps([s0, s1, acc]))
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"stale-board-{tag}.png"))
                page.evaluate(AGE_BOARD, [RL, 12 * 60000])
                page.wait_for_timeout(1200)
                s2 = page.evaluate(SEC, ["vh-opp-board", "Ring-Lab"])
                page.evaluate(f"() => window.vhSecToggle('board|{RL}')")
                page.wait_for_timeout(300)
                s3 = page.evaluate(SEC, ["vh-opp-board", "Ring-Lab"])
                ck(f"{tag} board collapses 15 min, click opens", bool(s2 and s2["shut"]) and bool(s3 and not s3["shut"]), json.dumps([s2, s3]))
                page.evaluate(AGE_BOARD, [RL, 45 * 60000])
                page.wait_for_timeout(1200)
                gone = page.evaluate(SECS_JS, "vh-opp-board")
                _data(page, "operator.status", {"sub": RL, "doing": "Wieder da", "open": ["Tests"], "done": []})
                page.wait_for_timeout(6000)
                back = page.evaluate(SEC, ["vh-opp-board", "Ring-Lab"])
                ck(f"{tag} board hidden 60 min, back on update", "Ring-Lab" not in gone and bool(back and not back["old"] and not back["shut"]),
                   json.dumps([gone, back], ensure_ascii=False))

                # Aktivität
                page.evaluate(AGE_LOG, [SE, 4 * 60000])
                page.wait_for_timeout(1200)
                a1 = page.evaluate(SEC, ["vh-opp-log", "Produkt Review"])
                page.evaluate(AGE_LOG, [SE, 12 * 60000])
                page.wait_for_timeout(1200)
                names = page.evaluate(SECS_JS, "vh-opp-log")
                stamp = int(time.time()) % 86400
                hh = f"{stamp // 3600:02d}:{stamp // 60 % 60:02d}:{stamp % 60:02d}"
                _data(page, "operator.activity", {"lines": [f"{hh} relay: Helfer {SE}: frisch"], "op": OP})
                page.wait_for_timeout(6000)
                a2 = page.evaluate(SEC, ["vh-opp-log", "Produkt Review"])
                ck(f"{tag} activity stale 3 min, gone 15 min, back", bool(a1 and a1["old"] and a1["stale"]) and "Produkt Review" not in names
                   and bool(a2 and not a2["old"]), json.dumps([a1, names, a2], ensure_ascii=False))

                # Neue Entscheidung: Sektion und Panel klappen auf, nie unter dem Zeiger
                page.evaluate(f"() => window.vhSecToggle('dec|{SE}')")
                page.evaluate("() => window.vhPanSet('dec', 'min')")
                page.wait_for_timeout(400)
                db = page.evaluate(BOX, "#vh-opp-dec")
                page.mouse.move(db["l"] + 60, db["t"] + 14)
                page.mouse.move(db["l"] + 70, db["t"] + 16)
                _dec(page, {"id": "dn", "n": 9, "op": OP, "agent": "Claude Code", "sender": SE, "q": "Neue Frage?", "options": [],
                            "state": "open", "created": time.time()})
                page.wait_for_timeout(1200)
                held = page.evaluate("() => [window.vhPanMode('dec'), document.querySelector('#vh-opp-dec .vh-dec-it[data-id=\"dn\"]') ? 1 : 0]")
                page.mouse.move(200, 30)
                page.wait_for_timeout(2900)
                d = page.evaluate(SEC, ["vh-opp-dec", "Produkt Review"])
                after = page.evaluate("() => [window.vhPanMode('dec'), !!document.querySelector('#vh-opp-dec .vh-dec-it[data-id=\"dn\"]')]")
                ck(f"{tag} new decision expands after leave", held == ["min", 0] and after == ["bottom", True] and bool(d and not d["shut"]),
                   json.dumps([held, after, d]))
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"stale-dec-{tag}.png"))

                # Eigene Antwort: Textfeld klein neben Ja/Nein, beim Fokus breit; Entwurf übersteht Neuzeichnen;
                # Esc leert (Mitschrift bleibt), Enter sendet delta.decide {verdict: other, text}
                page.evaluate("""() => { window._sent = []; window.lkRoom.localParticipant.publishData = async (d, o) => {
                  window._sent.push({ topic: o && o.topic, d: JSON.parse(new TextDecoder().decode(d)) }); }; }""")
                _dec(page, {"id": "dx", "n": 12, "op": OP, "agent": "Claude Code", "q": "Wann releasen?", "options": [],
                            "state": "open", "created": time.time()})
                page.wait_for_timeout(500)
                sel = "#vh-opp-dec .vh-dec-own-in[data-id='dx']"
                page.mouse.move(200, 30)
                w0 = page.evaluate(BOX, sel)
                page.click(sel)
                page.keyboard.type("lieber morgen")
                page.wait_for_timeout(250)
                w1 = page.evaluate(BOX, sel)
                _dec(page, {"id": "dy", "n": 13, "op": OP, "agent": "Claude Code", "q": "Noch eine?", "options": [],
                            "state": "open", "created": time.time()})
                page.wait_for_timeout(500)
                kept = page.evaluate(f"() => {{ const i = document.querySelector(\"{sel}\"); return [i.value, document.activeElement === i]; }}")
                page.keyboard.press("Escape")
                cleared = page.evaluate(f"() => [document.querySelector(\"{sel}\").value, document.body.classList.contains('vh-transcript-expanded')]")
                page.keyboard.type("Lieber morgen")
                page.keyboard.press("Enter")
                page.wait_for_timeout(5600)   # Sende-Countdown (decision_undo_ui.py)
                sent = page.evaluate("() => window._sent.filter(x => x.topic === 'delta.decide').map(x => x.d)")
                ck(f"{tag} own answer field", bool(w0 and w1 and w0["w"] < 200 and w1["w"] > w0["w"] + 60) and kept == ["lieber morgen", True]
                   and cleared == ["", False] and {"id": "dx", "verdict": "other", "text": "Lieber morgen"} in sent,
                   json.dumps([w0 and w0["w"], w1 and w1["w"], kept, cleared, sent], ensure_ascii=False))
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"own-answer-{tag}.png"))

                # Zwei Blöcke: oben offene je Absender, unten "Beantwortet (n)" zugeklappt, aufgeklappt je Absender;
                # beim Halten bleibt eine gerade beantwortete Frage oben, bis der Zeiger weg ist
                for did in ("dx", "dy", "dn"):
                    _dec(page, {"id": did, "n": 50, "op": OP, "agent": "Claude Code", "q": "weg", "state": "decided", "verdict": "yes",
                                "by": "Inhaber", "by_id": "host-x", "at": time.time(), "locked": True, "created": time.time() - 9})
                _dec(page, {"id": "d1", "n": 1, "op": OP, "agent": "Claude Code", "q": "Heute noch deployen?", "options": [],
                            "state": "decided", "verdict": "no", "by": "Inhaber", "by_id": "host-x", "at": time.time(), "locked": True,
                            "created": time.time() - 300})
                page.mouse.move(200, 30)
                page.wait_for_timeout(2600)
                BLK = """() => [...document.querySelector('#vh-opp-dec .vh-opp-body').children].map(x =>
                  x.classList.contains('vh-dec-done-hd') ? 'HD:' + x.textContent.replace(/^[▾▸]/, '') :
                  x.classList.contains('vh-opp-sec') ? (x.classList.contains('vh-dec-done-sec') ? 'D:' : 'O:')
                    + ((x.querySelector('.vh-opp-nm') || {}).textContent || '').replace(/^[▾▸]/, '') + '=' + [...x.querySelectorAll('.vh-dec-it')].map(i => i.dataset.id).join(',') : '')
                  .filter(Boolean)"""
                b0 = page.evaluate(BLK)
                page.click("#vh-opp-dec .vh-dec-done-hd")
                page.wait_for_timeout(300)
                b1 = page.evaluate(BLK)
                ok0 = b0 and b0[-1].startswith("HD:Beantwortet (") and not any(x.startswith("D:") for x in b0) \
                    and any(x.startswith("O:Claude Code=d2") for x in b0) and not any("d1" in x for x in b0[:-1])
                hd_i = next((i for i, x in enumerate(b1) if x.startswith("HD:")), -1)
                ok1 = hd_i > 0 and all(x.startswith("O:") for x in b1[:hd_i]) and all(x.startswith("D:") for x in b1[hd_i + 1:]) \
                    and any(x.startswith("D:Claude Code=") and "d1" in x for x in b1) and any(x.startswith("D:Docs") for x in b1)
                ck(f"{tag} decisions two blocks", bool(ok0 and ok1), json.dumps([b0, b1], ensure_ascii=False))
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"dec-blocks-{tag}.png"))
                db = page.evaluate(BOX, "#vh-opp-dec")
                page.mouse.move(db["l"] + 80, db["t"] + 60)
                page.mouse.move(db["l"] + 90, db["t"] + 64)
                _dec(page, {"id": "d2", "n": 2, "op": OP, "agent": "Claude Code", "q": "Welche Variante für das Decision Board?",
                            "options": ["Raster 3 Spalten", "2 Spalten", "so lassen"], "state": "decided", "verdict": "option", "option": 0,
                            "by": "Inhaber", "by_id": "host-x", "at": time.time(), "locked": True, "created": time.time() - 240})
                page.wait_for_timeout(1000)
                h1 = page.evaluate(BLK)
                page.mouse.move(200, 30)
                page.wait_for_timeout(2700)
                h2 = page.evaluate(BLK)
                ck(f"{tag} answered stays while hovered", any(x.startswith("O:Claude Code=d2") for x in h1)
                   and not any(x.startswith("O:Claude Code") for x in h2) and any(x.startswith("D:Claude Code") and "d2" in x for x in h2),
                   json.dumps([h1, h2], ensure_ascii=False))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"stale-FAIL-{tag}.png"))
                ck(f"{tag} run", False, f"{e} | console={errors[:3]}")
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    for name, good, detail in rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if rows and all(r[1] for r in rows) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
