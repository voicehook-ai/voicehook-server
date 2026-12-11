"""E2E Mitschrift-Punchlist (Produktentscheidung 18.10.2026), headless Chromium, gemockter LiveKit-Raum.

Desktop (1280 x 800 und schmal 600 x 800, beides ohne html.vh-phone):
  p1  Vollbild: Knöpfe oben rechts (Konto, Sprache, Design, Info, Theme) und das
      Konto-Popover liegen oben (elementFromPoint in der Mitte trifft sie)
  p2  Vollbild: Einblendung (Toast nach operator.status) überlappt nichts der oberen Leiste
      (Knöpfe, Board/Log, Logo #label) und nicht die Chip-Reihe der Mitschrift
  p3  Minimiert: Ticker während Zwischenfassungen + Final + gesprochener Delta-Antwort alle
      50 ms abgetastet: Höhe und Lage konstant, keine Ellipse, letzte Textzeile im Kasten,
      scrollTop konstant 0
  p4  Normal: nach jeder neuen Zeile und jeder wachsenden Zwischenfassung ganz unten
      (scrollTop == max); wer hochscrollt, bleibt oben
  p5  Normal: Statusupdates (Regler #vh-takt + Bestätigung #vh-takt-ok) unter der Mitschrift
  p6  Normal: Panelhöhe wächst mit dem Text (wenig < viel), höchstens max(--vh-wrap-h, 50vh)
Handy (320 x 568, 390 x 844, html.vh-phone): eigenes Layout ohne Desktop-Vollbild/-Normal;
  geprüft: Knöpfe oben klickbar, Mini-Zeile zeigt die neueste Zeile, Sheet offen am Ende,
  kein Seiten-Overflow. Punkte 1, 2, 5, 6 dort n/a.
0 Console-Errors. Lauf: python3 tests/e2e/transcript_punchlist.py   (Exit 0 = grün)
WEB=<dir> liefert eine andere web/-Kopie aus (Positivkontrolle gegen origin/main),
SHOTS=<dir> speichert Screenshots.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_end_ui as h  # noqa: E402
import chip_row_axis as axis  # noqa: E402

if os.environ.get("WEB"):
    h.WEB = Path(os.environ["WEB"])
SHOTS = os.environ.get("SHOTS")
CLAUDE = ("claude-mbp-ab12", "Claude", "opus-5-5")
TOP_BTNS = ["btn-vh-account", "btn-vh-lang", "btn-vh-design", "btn-info", "btn-theme"]
TOP_BAR = TOP_BTNS + ["btn-vh-board", "btn-vh-log", "btn-vh-dec", "label"]   # ganze obere Leiste inkl. Logo
LONG = ("Alright, here is the full picture before I go. The deploy went through on staging, the health check "
        "is green and the rollback path is tested. Two open items remain: the invoice webhook still retries "
        "twice on timeouts, and the mobile sheet needs one more pass at 320 px.")


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _data(page, ident: str, topic: str, obj: dict) -> None:
    page.evaluate("""([id, topic, obj]) => { const r = window.lkRoom; const p = r.remoteParticipants.get(id);
      r.emit('DataReceived', new TextEncoder().encode(JSON.stringify(obj)), p, 0, topic); }""", [ident, topic, obj])


def _tr(page, obj: dict, wait: float = 0.15) -> None:
    _alive(page)
    _data(page, "agent-AJ_test1", "transcript", obj)
    time.sleep(wait)


def _hit(page, sel: str) -> bool:
    return page.evaluate("""(sel) => { const el = document.querySelector(sel); if (!el) return null;
      const r = el.getBoundingClientRect(); if (!r.width) return null;
      const t = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return !!t && (t === el || el.contains(t)); }""", sel)


def _rect(page, sel: str):
    return page.evaluate("""(sel) => { const el = document.querySelector(sel); if (!el) return null;
      const r = el.getBoundingClientRect(); return r.width ? { l: r.left, t: r.top, r: r.right, b: r.bottom } : null; }""", sel)


def _ov(a, b) -> bool:
    return bool(a and b and a["l"] < b["r"] - 0.5 and b["l"] < a["r"] - 0.5 and a["t"] < b["b"] - 0.5 and b["t"] < a["b"] - 0.5)


TICK_JS = """() => { const t = document.getElementById('vh-tr-ticker'); const r = t.getBoundingClientRect();
  const cs = getComputedStyle(t); let last = null; const n = t.firstChild;
  if (n) { const rg = document.createRange(); rg.selectNodeContents(n);
    const rs = [...rg.getClientRects()].filter(b => b.width > 0); if (rs.length) last = rs[rs.length - 1].bottom; }
  return { h: Math.round(r.height * 10) / 10, top: Math.round(r.top * 10) / 10, bot: r.bottom, last,
           st: t.scrollTop, ell: cs.textOverflow === 'ellipsis' && cs.whiteSpace === 'nowrap' && t.scrollWidth > t.clientWidth + 1,
           text: t.textContent, wh: Math.round(document.getElementById('vh-transcript-wrap').getBoundingClientRect().height),
           cls: document.body.className }; }"""

END_JS = """() => { const tr = document.getElementById('vh-transcript');
  return { st: tr.scrollTop, max: tr.scrollHeight - tr.clientHeight }; }"""


def _alive(page) -> None:
    # Lebenszeichen wie der echte Agent: ohne frisches alive gilt er nach 20 s als weg und die
    # Einladung klappt wieder auf (Panelhöhe ändert sich, hat mit dem Ticker nichts zu tun)
    _data(page, CLAUDE[0], "operator.alive", {"alive": True})


def _sample(page, secs: float, out: list) -> None:
    t0 = time.monotonic()
    _alive(page)
    while time.monotonic() - t0 < secs:
        out.append(page.evaluate(TICK_JS))
        time.sleep(0.05)


def _new_page(browser, w: int, hgt: int, phone: bool):
    kw = {"is_mobile": True, "has_touch": True} if phone else {}
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": hgt}, **kw)
    ctx.add_init_script("try{localStorage.setItem('vh-theme-v1','dark');localStorage.setItem('vh.lang','de');}catch(_){}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "404" not in m.text else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    h._route(page)
    return ctx, page, errors


def run_desktop(browser, w: int, hgt: int) -> list[tuple[str, bool, str]]:
    tag = f"desktop/{w}"
    res: list[tuple[str, bool, str]] = []
    ctx, page, errors = _new_page(browser, w, hgt, False)

    def check(name, fn):
        try:
            res.append((f"{tag} {name}", True, fn() or ""))
        except Exception as e:  # noqa: BLE001
            res.append((f"{tag} {name}", False, f"{e}"[:400]))

    try:
        srv_base = BASE
        h._start_call(page, srv_base)
        axis._join(page, *CLAUDE)
        time.sleep(0.4)

        # ---- p6 (Teil 1) + p4 + p5: Normal ----
        page.evaluate("() => window.vhTranscriptSet('bottom')")
        _tr(page, {"role": "user", "text": "Hallo, kannst du kurz den Stand sagen?"})
        h_few = page.evaluate("() => document.getElementById('vh-transcript-wrap').getBoundingClientRect().height")
        _shot(page, f"{w}-normal-few")
        end_bad = []
        for i in range(8):
            _tr(page, {"role": "agent" if i % 2 else "user", "text": f"Zeile {i + 1}: " + "etwas Text " * (3 + i)})
            e = page.evaluate(END_JS)
            if e["st"] < e["max"] - 1:
                end_bad.append(("neu", i, round(e["st"]), round(e["max"])))
        _tr(page, {"role": "agent", "text": "[SAY] " + LONG, "op": CLAUDE[0]})
        e = page.evaluate(END_JS)
        if e["st"] < e["max"] - 1:
            end_bad.append(("lang", round(e["st"]), round(e["max"])))
        words = LONG.split()
        for k in (8, 20, 40, len(words)):
            _tr(page, {"role": "user", "text": " ".join(words[:k]), "id": "u-grow", "t": time.time(), "final": k == len(words)}, 0.12)
            e = page.evaluate(END_JS)
            if e["st"] < e["max"] - 1:
                end_bad.append(("wächst", k, round(e["st"]), round(e["max"])))
        _shot(page, f"{w}-normal-many")

        def p4():
            assert not end_bad, f"nicht unten: {end_bad[:4]}"
            page.evaluate("() => { const tr = document.getElementById('vh-transcript'); tr.scrollTop = 0; tr.dispatchEvent(new Event('scroll')); }")
            time.sleep(0.1)
            _tr(page, {"role": "agent", "text": "Noch eine Zeile, während ich oben lese."})
            st = page.evaluate("() => document.getElementById('vh-transcript').scrollTop")
            assert st <= 1, f"hochgescrollt, aber zurückgerissen (scrollTop {st})"
            page.evaluate("() => { const tr = document.getElementById('vh-transcript'); tr.scrollTop = tr.scrollHeight; }")
            time.sleep(0.1)
            return "nach 13 Updates unten; hochgescrollt bleibt oben"
        check("p4 normal unten", p4)

        def p6():
            g = page.evaluate("""() => ({ h: document.getElementById('vh-transcript-wrap').getBoundingClientRect().height,
              std: parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--vh-wrap-h')) })""")
            cap = max(g["std"], hgt * 0.5)
            assert g["h"] > h_few + 20, f"Panel wächst nicht: wenig {h_few:.0f}px, viel {g['h']:.0f}px"
            assert g["h"] <= cap + 1, f"Panel {g['h']:.0f}px > Deckel {cap:.0f}px"
            return f"wenig {h_few:.0f}px -> viel {g['h']:.0f}px (Deckel {cap:.0f})"
        check("p6 Panel wächst", p6)

        def p5():
            _data(page, "agent-AJ_test1", "delta.takt", {"active": True, "stage": "ask", "user_set": True})
            page.evaluate("() => { const o = document.getElementById('vh-takt-ok'); o.hidden = false; o.textContent = 'Delta gibt jetzt laufend Statusupdates.'; }")
            time.sleep(0.3)
            tr, tk, ok = _rect(page, "#vh-transcript"), _rect(page, "#vh-takt"), _rect(page, "#vh-takt-ok")
            assert tk and ok, f"Regler/Bestätigung nicht sichtbar ({tk}, {ok})"
            _shot(page, f"{w}-normal-takt")
            assert tk["t"] >= tr["b"] - 0.5 and ok["t"] >= tr["b"] - 0.5, \
                f"Status über der Mitschrift: Mitschrift unten {tr['b']:.0f}, Regler oben {tk['t']:.0f}, Bestätigung oben {ok['t']:.0f}"
            e = page.evaluate(END_JS)
            assert e["st"] >= e["max"] - 1, f"Mitschrift nach Einblenden nicht mehr unten {e} pin={page.evaluate('() => document.getElementById(`vh-transcript`)._vhPin')}"
            return f"Mitschrift unten {tr['b']:.0f} <= Regler {tk['t']:.0f}, Bestätigung {ok['t']:.0f}"
        check("p5 Status unten", p5)

        # ---- p1 + p2: Vollbild ----
        page.evaluate("() => window.vhTranscriptSet('expanded')")
        time.sleep(0.3)

        def p1():
            bad = [b for b in TOP_BTNS if _rect(page, "#" + b) and not _hit(page, "#" + b)]
            assert not bad, f"verdeckt im Vollbild: {bad}"
            page.evaluate("() => { const p = document.getElementById('vh-acct-pop'); p.hidden = false; }")
            ok = _hit(page, "#vh-acct-pop")
            page.evaluate("() => { document.getElementById('vh-acct-pop').hidden = true; }")
            assert ok, "Konto-Popover im Vollbild verdeckt"
            page.click("#btn-theme")   # echter Klick (Playwright prüft Verdeckung)
            page.click("#btn-theme")
            return f"{len([b for b in TOP_BTNS if _rect(page, '#' + b)])} Knöpfe + Popover oben"
        check("p1 Knöpfe klickbar", p1)

        def p2():
            _data(page, CLAUDE[0], "operator.status", {"doing": "Baut den Fix, ETA 2 min", "open": ["Login-Redirect testen"], "done": []})
            time.sleep(0.2)
            _data(page, CLAUDE[0], "operator.status", {"doing": "Tests laufen, 42 von 60 grün", "open": ["PR zur Review stellen"], "done": ["Fix gebaut"]})
            page.wait_for_function("() => !document.getElementById('vh-tuo-toast').hidden", timeout=3000)
            time.sleep(0.3)
            _shot(page, f"{w}-full-toast")
            t = _rect(page, "#vh-tuo-toast")
            hits = [b for b in TOP_BAR if _ov(t, _rect(page, "#" + b))]
            pres = _rect(page, "#vh-presence")
            assert not hits, f"Toast {t} überlappt obere Leiste: {hits}"
            assert not _ov(t, pres), f"Toast unten {t['b']:.0f} überlappt Chip-Reihe oben {pres['t']:.0f}"
            return f"Toast {t['t']:.0f}-{t['b']:.0f}px, Knöpfe frei, Chips ab {pres['t']:.0f}"
        check("p2 Toast frei", p2)

        # ---- p3: Minimiert ----
        page.evaluate("() => window.vhTranscriptSet('min')")
        time.sleep(0.3)

        def p3():
            s: list = []
            words = LONG.split()
            t = time.time()
            for k in (3, 9, 16, 26, len(words)):
                _tr(page, {"role": "user", "text": " ".join(words[:k]), "id": "u-min", "t": t, "final": False}, 0)
                _sample(page, 0.3, s)
            _tr(page, {"role": "user", "text": LONG, "id": "u-min", "t": t, "final": True}, 0)
            _sample(page, 0.6, s)
            _shot(page, f"{w}-min-user")
            _tr(page, {"role": "agent", "text": "Kurz: alles grün, ich melde mich."}, 0)
            _sample(page, 3.2, s)
            _shot(page, f"{w}-min-agent")
            s = [x for x in s if x["text"]]
            hs, tops = sorted({x["h"] for x in s}), sorted({x["top"] for x in s})
            ell = sum(1 for x in s if x["ell"])
            cut = [x for x in s if x["last"] is not None and x["last"] > x["bot"] + 1]
            scr = sorted({x["st"] for x in s})
            assert len(hs) == 1 and len(tops) == 1, f"Höhe/Lage schwankt: Höhen {hs}, Oberkanten {tops}, Panel {sorted({x['wh'] for x in s})} {[(i, x['top'], x['wh'], x['cls']) for i, x in enumerate(s) if i == 0 or x['top'] != s[i-1]['top']][:4]}"
            # Fenster-Raster (Produktentscheidung 19.10.): minimiert genau EINE Zeile, zu lang -> Ellipse links, das Ende (neueste
            # Worte) bleibt sichtbar; ohne Raster weiter zwei Zeilen ohne Ellipse (18.10.)
            tiles = page.evaluate("() => document.documentElement.classList.contains('vh-tiles')")
            assert tiles or not ell, f"Ellipse in {ell}/{len(s)} Proben"
            assert not cut, f"letzte Zeile unter dem Kasten in {len(cut)}/{len(s)} Proben"
            assert scr == [0], f"Ticker scrollt: scrollTop {scr}"
            return f"{len(s)} Proben, Höhe {hs[0]}px, keine Ellipse, letzte Zeile sichtbar"
        check("p3 Ticker ruhig", p3)

        res.append((f"{tag} console", not errors, f"{errors[:3]}" if errors else "0 Errors"))
    except Exception as e:  # noqa: BLE001
        res.append((f"{tag} setup", False, f"{e!r}"[:400]))
    finally:
        ctx.close()
    return res


def run_phone(browser, w: int, hgt: int) -> list[tuple[str, bool, str]]:
    tag = f"phone/{w}"
    ctx, page, errors = _new_page(browser, w, hgt, True)
    try:
        h._start_call(page, BASE)
        axis._join(page, *CLAUDE)
        time.sleep(0.4)
        for i in range(6):
            _tr(page, {"role": "agent" if i % 2 else "user", "text": f"Zeile {i + 1}: " + "etwas Text " * (3 + i)})
        notes = []
        bad = [b for b in TOP_BTNS if _rect(page, "#" + b) and not _hit(page, "#" + b)]
        assert not bad, f"Knöpfe verdeckt: {bad}"
        last = page.evaluate("""() => { const rows = [...document.querySelectorAll('#vh-transcript .vh-tr-row')];
          const r = rows[rows.length - 1].getBoundingClientRect(), t = document.getElementById('vh-transcript').getBoundingClientRect();
          return r.height > 0 && r.top >= t.top - 1 && r.bottom <= t.bottom + 1; }""")
        assert last, "Mini-Zeile zeigt die neueste Zeile nicht"
        notes.append("Mini-Zeile = neueste Zeile")
        _shot(page, f"{w}-phone-mini")
        page.click("#vhm-tog")
        time.sleep(0.8)
        _shot(page, f"{w}-phone-sheet")
        ov = page.evaluate("() => document.documentElement.scrollWidth - innerWidth")
        assert ov <= 0, f"Seite {ov}px breiter als Viewport"
        assert not errors, f"Console-Errors {errors[:3]}"
        notes.append("Knöpfe oben frei, kein Overflow, 0 Errors; p1/p2/p5/p6 n/a (Handy-Layout)")
        return [(f"{tag} handy", True, "; ".join(notes))]
    except Exception as e:  # noqa: BLE001
        return [(f"{tag} handy", False, f"{e}"[:400] + f" | console={errors[:3]}")]
    finally:
        ctx.close()


BASE = ""


def run() -> int:
    global BASE
    srv, BASE = h._serve()
    results: list = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, hgt in [(1280, 800), (600, 800)]:
            results += run_desktop(browser, w, hgt)
        for w, hgt in [(320, 568), (390, 844)]:
            results += run_phone(browser, w, hgt)
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(f"{'OK  ' if good else 'FAIL'} {name}: {detail}")
    print("GRÜN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
