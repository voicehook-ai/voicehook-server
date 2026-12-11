"""E2E (headless Chromium, gemockter LiveKit-Raum wie panel_max_ui.py): Fenster-Raster (Produktentscheidung 19.10.2026, Layout A + B,
web/tiles.js).

Zustand wie panel_max_ui (Agent + Helfer, 5 offene Entscheidungen, Board/Aktivität/Entscheidungen offen).
Desktop 1440 x 900 und 1280 x 800, dunkel und hell:
  default   Groß Mitte: Aktivität links, Entscheidungen Mitte, Status rechts, Mitschrift unten minimiert; Fenster
            überlappen nicht, liegen im Fenster; Ring klein oben links (Canvas-Box < 80 px, über keinem Fenster)
  presets   Knopf "Layout" öffnet die Auswahl (5 Vorlagen, 4 Zeilen Fenster -> Slot); jede Vorlage per Klick:
            Zustand, keine Überlappung, Screenshot layout-<vorlage>-<w>-<theme>.png
  assign    Fenster -> Slot in Groß Mitte: Status nach links tauscht mit Aktivität
  (Kachel-Menü je Fenster entfernt, Produktentscheidung 28.10.: Fensterknöpfe Minimieren/Größe/Schließen, Ziehen am Titel; siehe window_controls_ui.py)
  max       Groß (#467) im Raster: nur das große Fenster, alle anderen ausgeblendet (Produktentscheidung 19.10.)
  ring      Ring bleibt groß in der Mitte hinter den Fenstern (Produktentscheidung 19.10. abends, kein kleiner Ring); verdecken
            Fenster den größten Teil, rendert er wie Eco; Mitte frei (Entscheidungen zu): volle Stufe
  glass     Panels dunkles Glas: Fläche 78-86 % deckend, Weichzeichner
  persist   vh-tiles-v1; neuer Tab im selben Profil zeigt dieselbe Vorlage und Zuordnung
Handy 390 x 844: kein Layout-Knopf, keine Kachel-Knöpfe, Sheet wie bisher. Je Lauf 0 Console-Errors, kein h-Scroll.
Lauf: uv run --with playwright python tests/e2e/window_layout_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import HELPERS, OP, SECS_JS, _data, _dec, _items  # noqa: E402

PRESETS = ["halves", "quarters", "thirds", "bigmid", "bar"]
BOX = """(sel) => { const e = document.querySelector(sel); if (!e || e.hidden) return null;
  const cs = getComputedStyle(e); if (cs.display === 'none') return null;
  const r = e.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height }; }"""
RECTS = """() => { const o = {}; ['log', 'dec', 'board'].forEach(k => { const p = document.getElementById('vh-opp-' + k);
  if (p && !p.hidden) { const r = p.getBoundingClientRect(); o[k] = [r.left, r.top, r.right, r.bottom]; } });
  const w = document.getElementById('vh-transcript-wrap'), r = w.getBoundingClientRect(); o.wrap = [r.left, r.top, r.right, r.bottom];
  return o; }"""


def _ov(a, b) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _clean(rects: dict, w: int, h: int) -> tuple[bool, str]:
    ks = list(rects)
    for i, a in enumerate(ks):
        r = rects[a]
        if r[0] < 0 or r[1] < 0 or r[2] > w + 0.5 or r[3] > h + 0.5:
            return False, f"{a} outside {r}"
        for b in ks[i + 1:]:
            if _ov(r, rects[b]) > 1:
                return False, f"{a}/{b} overlap"
    return True, ""


def _setup(page, base: str) -> None:
    _start_call(page, base)
    page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
    _data(page, "operator.alive", {"alive": True, "idle_s": 1})
    _data(page, "operator.status", {"doing": "Koordiniert die Helfer", "open": ["PR 460 reviewen", "Raster planen"], "done": ["Relay live"]})
    for i, hname in enumerate(HELPERS[:2]):
        _data(page, "operator.status", {"sub": f"laptop-01: {hname}", "doing": f"{hname}: Schritt {i + 1}",
                                        "open": ["Tests"], "done": ["Setup"] if i else []})
    lines = [f"10:00:{i:02d} " + (f"relay: Helfer laptop-01: Produkt Review: Arbeitsschritt {i}" if i % 2 else f"Bash: Tests Lauf {i}")
             for i in range(24)]
    _data(page, "operator.activity", {"lines": lines[-15:], "op": OP})
    for it in _items():
        _dec(page, it)


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:500]))

    def shot(page, name: str) -> None:
        if shot_dir:
            if not any(x in name for x in ("menu", "pick", "drag")):
                page.mouse.move(2, 2)
            page.screenshot(path=str(Path(shot_dir) / f"layout-{name}.png"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme in ((1440, 900, "dark"), (1440, 900, "light"), (1280, 800, "dark"), (1280, 800, "light"), (390, 844, "dark")):
            tag = f"{w}-{theme}"
            phone = w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-wl')) {{ sessionStorage.setItem('vhx-wl', '1');"
                                f" if (!localStorage.getItem('vhx-keep')) localStorage.clear(); }} localStorage.setItem('vh-mode-v1', 'speech');"
                                f" localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []

            def watch(pg, errors=errors):
                pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                pg.on("pageerror", lambda e: errors.append(str(e)))
                _route(pg)
                pg.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

            watch(page)
            try:
                _setup(page, base)
                if phone:
                    page.evaluate("() => window.vhOppSet('dec', true)")
                    page.wait_for_timeout(1200)
                    st = page.evaluate("""() => ({ btn: !!document.getElementById('btn-vh-layout') && document.getElementById('btn-vh-layout').getClientRects().length > 0,
                      tiles: [...document.querySelectorAll('.vh-tile-btn')].some(b => b.getClientRects().length > 0),
                      on: window.vhTiles.on(), cls: document.documentElement.classList.contains('vh-tiles'), m: window.vhmState && window.vhmState() })""")
                    ck(f"{tag} phone unchanged", not st["btn"] and not st["tiles"] and not st["on"] and not st["cls"]
                       and bool(st["m"] and st["m"].get("open") and st["m"].get("tab") == "dec"), json.dumps(st))
                    shot(page, f"phone-{tag}")
                else:
                    for k in ("board", "log", "dec"):
                        page.evaluate(f"() => window.vhOppSet('{k}', true)")
                    page.wait_for_timeout(1300)
                    info = page.evaluate("() => window.vhTiles.info()")
                    ck(f"{tag} default preset", bool(info) and info["preset"] == "bigmid"
                       and info["map"] == {"log": "l", "dec": "m", "board": "r", "wrap": "b"}, json.dumps(info))
                    trmin = page.evaluate("() => document.body.classList.contains('vh-transcript-min')")
                    ck(f"{tag} transcript bottom minimized", trmin)
                    R = page.evaluate(RECTS)
                    ok, why = _clean(R, w, h)
                    ck(f"{tag} default clean", ok and R["log"][2] < R["dec"][0] and R["dec"][2] < R["board"][0]
                       and R["wrap"][1] > R["dec"][3] and R["wrap"][2] - R["wrap"][0] > w * 0.9, why + json.dumps(R))
                    cv = page.evaluate(BOX, "body > canvas")
                    ring = info.get("ring")
                    ck(f"{tag} ring stays in background, eco when covered", bool(ring and ring["cover"] >= 0.5) and bool(cv and cv["w"] >= w - 1)
                       and page.evaluate("() => !document.querySelector('body > canvas').style.transform"), json.dumps([ring, cv]))
                    gl = page.evaluate("""() => { const cs = getComputedStyle(document.getElementById('vh-opp-dec'));
                      const m = /rgba?\\(([^)]+)\\)/.exec(cs.backgroundColor), a = m ? (m[1].split(',')[3] || '1').trim() : '1';
                      return [parseFloat(a), cs.backdropFilter || cs.webkitBackdropFilter || '']; }""")
                    ck(f"{tag} panels dark glass", 0.78 <= gl[0] <= 0.86 and "blur" in gl[1], json.dumps(gl))
                    # kein Slot-Etikett neben dem Titel (Produktentscheidung 19.10.: "Links · schmal" usw. sind überflüssig)
                    chips = page.evaluate("() => document.querySelectorAll('.vh-tile-chip').length")
                    ck(f"{tag} no slot labels", chips == 0, str(chips))
                    shot(page, f"bigmid-{tag}")

                    # A: Auswahl
                    page.click("#btn-vh-layout")
                    page.wait_for_timeout(250)
                    pop = page.evaluate("""() => { const p = document.getElementById('vh-tiles-pop');
                      return { open: !p.hidden, pre: p.querySelectorAll('.vh-tile-pb').length, rows: p.querySelectorAll('.vh-tile-row').length,
                      focus: document.activeElement && document.activeElement.dataset.v, exp: document.getElementById('btn-vh-layout').getAttribute('aria-expanded') }; }""")
                    ck(f"{tag} picker opens", pop == {"open": True, "pre": 5, "rows": 4, "focus": "bigmid", "exp": "true"}, json.dumps(pop))
                    shot(page, f"pick-{tag}")
                    for p in PRESETS:
                        page.click(f"#vh-tiles-pop .vh-tile-pb[data-v='{p}']")
                        page.wait_for_timeout(450)
                        info = page.evaluate("() => window.vhTiles.info()")
                        R = page.evaluate(RECTS)
                        ok, why = _clean(R, w, h)
                        ck(f"{tag} preset {p}", info["preset"] == p and ok and len(R) == 4, why + json.dumps([info["map"], R]))
                        still = page.evaluate("() => !document.getElementById('vh-tiles-pop').hidden")
                        ck(f"{tag} picker stays open {p}", still)
                        page.evaluate("() => window.vhTiles.open(false)")
                        page.wait_for_timeout(150)
                        shot(page, f"{p}-{tag}")
                        page.click("#btn-vh-layout")
                        page.wait_for_timeout(200)
                    # Esc schließt die Auswahl
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(200)
                    st = page.evaluate("""() => [document.getElementById('vh-tiles-pop').hidden, document.activeElement && document.activeElement.id,
                      document.body.classList.contains('vh-transcript-expanded')]""")
                    ck(f"{tag} esc closes picker", st == [True, "btn-vh-layout", False], json.dumps(st))

                    # Fenster -> Slot (Groß Mitte): Status nach links tauscht mit Aktivität
                    page.click("#btn-vh-layout")
                    page.wait_for_timeout(200)
                    page.click("#vh-tiles-pop .vh-tile-pb[data-v='bigmid']")
                    page.wait_for_timeout(300)
                    page.click("#vh-tiles-pop .vh-tile-sb[data-k='board'][data-v='l']")
                    page.wait_for_timeout(400)
                    info = page.evaluate("() => window.vhTiles.info()")
                    ck(f"{tag} assign swaps", info["map"] == {"log": "r", "dec": "m", "board": "l", "wrap": "b"}, json.dumps(info["map"]))
                    page.click("#vh-tiles-pop .vh-tile-sb[data-k='board'][data-v='r']")
                    page.wait_for_timeout(300)
                    page.keyboard.press("Escape")

                    # B (entfernt, Produktentscheidung 28.10.): kein Kachel-Menü je Fenster mehr; Anordnen per Ziehen am Titel und Layout-Knopf
                    ck(f"{tag} no tile buttons per window", page.evaluate("() => !document.querySelector('.vh-tile-btn, #vh-tile-wbtn')"))

                    # Groß (#467) in Groß Mitte
                    page.evaluate("() => window.vhTiles.setPreset('bigmid')")
                    page.evaluate("() => { const s = window.vhTiles.state(); if (s.a.bigmid.dec !== 'm') window.vhTiles.assign('dec', 'm'); }")
                    page.click("#vh-opp-dec .vh-wc-size")   # bottom -> expanded
                    page.wait_for_timeout(450)
                    R = page.evaluate(RECTS)
                    info = page.evaluate("() => window.vhTiles.info()")
                    hid = page.evaluate("""() => ['vh-opp-log', 'vh-opp-board', 'vh-transcript-wrap'].map(id => getComputedStyle(document.getElementById(id)).visibility)""")
                    ok = info["max"] == "dec" and sorted(info["hidden"]) == ["board", "log", "wrap"] and hid == ["hidden"] * 3
                    ck(f"{tag} max alone", ok and R["dec"][2] - R["dec"][0] >= 560, json.dumps([R, info["hidden"], hid]))
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(300)
                    ck(f"{tag} esc restores max", page.evaluate("() => window.vhPanMax()") is None)

                    # Groß: gleiche Schrift wie die Seiten (Produktentscheidung 19.10.)
                    page.evaluate("() => window.vhPanSet('dec', 'expanded')")
                    page.wait_for_timeout(300)
                    fs = page.evaluate("""() => ['dec', 'log'].map(k => { const p = document.getElementById('vh-opp-' + k);
                      return [getComputedStyle(p).fontSize, getComputedStyle(p.querySelector('.vh-opp-ttl')).fontSize, getComputedStyle(p.querySelector('.vh-opp-age')).fontSize]; })""")
                    ck(f"{tag} max same font", fs[0] == fs[1], json.dumps(fs))
                    shot(page, f"max-{tag}")
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(300)
                    # Sektionsköpfe in Stilfarbe, nicht in Chip-Farbe
                    heads = page.evaluate("""() => { const t = document.createElement('i'); t.style.color = 'var(--vh-pan-acc)'; document.querySelector('#vh-opp-log').appendChild(t);
                      const teal = getComputedStyle(t).color; t.remove();
                      const who = [...document.querySelectorAll('#vh-opp-log .vh-opp-who, #vh-opp-dec .vh-opp-who')];
                      const chip = getComputedStyle(document.querySelector('#vh-presence .vh-pres-chip[data-slot="agent"] .vh-pres-label')).color;
                      return { teal, chip, cols: who.map(x => getComputedStyle(x).color), inl: who.map(x => x.style.color || getComputedStyle(x.parentNode).getPropertyValue('--vh-grp-ink')) }; }""")
                    ck(f"{tag} section heads style colour", bool(heads["cols"]) and heads["cols"][0] == heads["teal"]
                       and all("--vh-sec-" in x or "color-mix" in x for x in heads["inl"]) and heads["chip"] not in heads["cols"], json.dumps(heads))

                    # Ziehen: Aktivität am Kopf auf den Slot rechts -> tauscht mit Status; Ziele = Slots der Vorlage
                    page.evaluate("() => { window.vhTiles.setPreset('bigmid'); }")
                    page.wait_for_timeout(300)
                    m0 = page.evaluate("() => window.vhTiles.info().map")
                    slots = page.evaluate("() => window.vhTiles.slots()")
                    tgt = [x for x in slots if x["s"] == m0["board"]][0]
                    hb = page.evaluate(BOX, "#vh-opp-log .vh-opp-ttl")
                    R0 = page.evaluate(RECTS)
                    page.mouse.move(hb["l"] + 10, hb["t"] + hb["h"] / 2)
                    page.mouse.down()
                    page.mouse.move(hb["l"] + 40, hb["t"] + 30, steps=4)
                    page.mouse.move(tgt["l"] + tgt["w"] / 2, tgt["t"] + tgt["h"] / 2, steps=8)
                    page.wait_for_timeout(150)
                    ov = page.evaluate("""() => [[...document.querySelectorAll('#vh-tile-ov .vh-tile-tgt')].map(d => d.dataset.s),
                      (document.querySelector('#vh-tile-ov .vh-tile-tgt.hot') || {}).dataset]""")
                    R1 = page.evaluate(RECTS)
                    still = all(R0[k] == R1[k] for k in ("dec", "board", "wrap"))
                    shot(page, f"drag-{tag}")
                    page.mouse.up()
                    page.wait_for_timeout(450)
                    m1 = page.evaluate("() => window.vhTiles.info().map")
                    ck(f"{tag} drag targets = preset slots", sorted(ov[0]) == sorted(["l", "m", "r", "b"]) and ov[1] and ov[1].get("s") == m0["board"]
                       and still, json.dumps([ov, still]))
                    ck(f"{tag} drag drop swaps", m1["log"] == m0["board"] and m1["board"] == m0["log"], json.dumps([m0, m1]))
                    # Mitschrift am Titel (Chip-Zeile) in die Mitte ziehen -> tauscht mit Entscheidungen
                    wb = page.evaluate(BOX, "#vh-presence")
                    mid = [x for x in slots if x["s"] == "m"][0]
                    page.mouse.move(wb["l"] + 5, wb["t"] + 5)
                    page.mouse.down()
                    page.mouse.move(mid["l"] + mid["w"] / 2, mid["t"] + mid["h"] / 2, steps=10)
                    page.mouse.up()
                    page.wait_for_timeout(500)
                    m2 = page.evaluate("() => window.vhTiles.info().map")
                    R = page.evaluate(RECTS)
                    ok, why = _clean(R, w, h)
                    ck(f"{tag} drag transcript", m2["wrap"] == "m" and m2["dec"] == "b" and ok, json.dumps([m2, why]))
                    shot(page, f"drag-transcript-{tag}")
                    page.evaluate("() => { window.vhTiles.drop('dec', 'm'); window.vhTiles.drop('log', 'l'); }")
                    page.wait_for_timeout(400)

                    # Ring: Mitte frei (Entscheidungen zu) -> nicht verdeckt, volle Stufe; ohne Panels ebenso
                    page.evaluate("() => window.vhOppSet('dec', false)")
                    page.wait_for_timeout(500)
                    st = page.evaluate("() => [window.vhTiles.info().ring, window.vhRingMiniOn()]")
                    ck(f"{tag} ring free when middle empty", st == [None, False], json.dumps(st))
                    for k in ("board", "log"):
                        page.evaluate(f"() => window.vhOppSet('{k}', false)")
                    page.wait_for_timeout(600)
                    info = page.evaluate("() => window.vhTiles.info()")
                    cv = page.evaluate(BOX, "body > canvas")
                    ck(f"{tag} ring big without panels", info["ring"] is None and bool(cv and cv["w"] >= w - 1)
                       and page.evaluate("() => window.vhRingMiniOn()") is False, json.dumps([info["ring"], cv]))
                    for k in ("board", "log", "dec"):
                        page.evaluate(f"() => window.vhOppSet('{k}', true)")
                    page.wait_for_timeout(500)

                    # Verdeckter Ring sparsam (Eco)
                    eco = page.evaluate("() => window.vhRingMiniOn()")
                    ck(f"{tag} covered ring eco", eco is True, str(eco))

                    # Aktualität: Aktivität und Status, neueste oben (Produktentscheidung 19.10.: "Board-Test Mac" blieb unten)
                    page.mouse.move(2, 2)
                    stamp = int(time.time()) % 86400
                    hh = f"{stamp // 3600:02d}:{stamp // 60 % 60:02d}:{stamp % 60:02d}"
                    _data(page, "operator.activity", {"lines": [f"{hh} relay: Helfer laptop-01: Board-Test Mac: Neueste Zeile {tag}"], "op": OP})
                    _data(page, "operator.status", {"sub": "laptop-01: Board-Test Mac", "doing": "Board-Test", "open": ["x"], "done": []})
                    page.wait_for_timeout(6200)
                    ls = page.evaluate(SECS_JS, "vh-opp-log")
                    bs = page.evaluate(SECS_JS, "vh-opp-board")
                    ck(f"{tag} activity newest on top", bool(ls) and ls[0] == "Board-Test Mac", json.dumps(ls, ensure_ascii=False))
                    ck(f"{tag} status newest on top", bool(bs) and bs[0] == "Board-Test Mac", json.dumps(bs, ensure_ascii=False))
                    if tag == "1440-dark":
                        # Maus ruht über der Aktivität: hält nur kurz, nach 10 s Leerlauf wird trotzdem sortiert
                        lb = page.evaluate(BOX, "#vh-opp-log")
                        page.mouse.move(lb["l"] + 40, lb["t"] + lb["h"] * 0.7)
                        _data(page, "operator.activity", {"lines": [f"{hh} relay: Helfer laptop-01: Produkt Review: Ganz neu"], "op": OP})
                        page.wait_for_timeout(3000)
                        held = page.evaluate(SECS_JS, "vh-opp-log")
                        page.wait_for_timeout(9500)
                        ls = page.evaluate(SECS_JS, "vh-opp-log")
                        ck(f"{tag} resting pointer holds briefly, then sorts", held[0] == "Board-Test Mac" and ls[0] == "Produkt Review",
                           json.dumps([held, ls], ensure_ascii=False))
                        page.mouse.move(2, 2)

                    # Köpfe immer im Fenster: je Panel 60 Einträge, alle Größen, Inhalt bis ganz unten gescrollt
                    lines = [f"10:{i // 60:02d}:{i % 60:02d} Bash: Lauf {i} mit etwas längerem Text" for i in range(60)]
                    _data(page, "operator.activity", {"lines": lines, "op": OP})
                    _data(page, "operator.status", {"doing": "Voll", "open": [f"Punkt {i}" for i in range(60)], "done": []})
                    for i in range(60):
                        _dec(page, {"id": f"f{i}", "n": 100 + i, "op": OP, "agent": "Claude Code", "q": f"Frage {i}?", "options": [],
                                    "state": "open", "created": time.time()})
                    page.wait_for_timeout(1200)
                    bad = []
                    for mode in ("bottom", "min", "expanded"):
                        for k in ("log", "board", "dec"):
                            page.evaluate(f"() => window.vhPanSet('{k}', '{mode}')")
                            page.wait_for_timeout(350)
                            page.evaluate(f"() => {{ const p = document.getElementById('vh-opp-{k}'); p.scrollTop = p.scrollHeight; }}")
                            page.wait_for_timeout(120)
                            for kk in ("log", "board", "dec"):
                                hd = page.evaluate(BOX, f"#vh-opp-{kk} > .vh-opp-hd")
                                pn = page.evaluate(BOX, f"#vh-opp-{kk}")
                                if not hd or hd["t"] < 0 or hd["b"] > h or hd["l"] < 0 or hd["r"] > w or (pn and hd["t"] < pn["t"] - 1):
                                    bad.append([mode, k, kk, hd])
                            if mode == "expanded" and k == "dec":
                                shot(page, f"full-{tag}")
                        page.evaluate("() => ['log', 'board', 'dec'].forEach(k => window.vhPanSet(k, 'bottom'))")
                    doc = page.evaluate("() => [document.documentElement.scrollHeight, document.body.scrollHeight, window.scrollY]")
                    ck(f"{tag} headers always visible (60 entries)", not bad and doc[0] <= h and doc[1] <= h and doc[2] == 0, json.dumps([bad[:4], doc]))

                    # Persistenz: zweiter Tab im selben Profil
                    page.evaluate("() => { window.vhTiles.setPreset('quarters'); localStorage.setItem('vhx-keep', '1'); }")
                    saved = page.evaluate("() => JSON.parse(localStorage.getItem('vh-tiles-v1'))")
                    ck(f"{tag} persist stored", saved.get("p") == "quarters" and saved["a"]["bigmid"]["dec"] == "m", json.dumps(saved))
                    p2 = ctx.new_page()
                    watch(p2)
                    _setup(p2, base)
                    for k in ("board", "log", "dec"):
                        p2.evaluate(f"() => window.vhOppSet('{k}', true)")
                    p2.wait_for_timeout(1200)
                    i2 = p2.evaluate("() => window.vhTiles.info()")
                    ck(f"{tag} persist reload", bool(i2) and i2["preset"] == "quarters" and i2["map"] == saved["a"]["quarters"], json.dumps(i2))
                    p2.close()
                hs = page.evaluate("() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
                ck(f"{tag} no h-scroll", hs <= 0, str(hs))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"layout-FAIL-{tag}.png"))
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
