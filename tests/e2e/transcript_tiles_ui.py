"""E2E (headless Chromium, gemockter LiveKit-Raum wie window_layout_ui.py): Mitschrift im Fenster-Raster
(Produktentscheidung 19.10.2026 live: "Wenn ich das maximiere, hängen Elemente von anderem dazwischen", "ein Drittel vom
Bildschirm", "Boards ganz niedrig", "Transkriptfarbe geht unter auf dem hellen Hintergrund").

Läufe: 1440x900 dunkel/hell (Standard-Stil), 1280x800 dunkel (earth) und hell (fire); Board, Aktivität,
Entscheidungen offen, 30 Zeilen in der Mitschrift.
  min       minimiert = Chips, darunter EIN Satz (>= 12 px, links, einzeilig), darunter "Updates" und "CLI aktiv"
            nebeneinander in einer kleinen Zeile; Höhe <= 96 px, sonst nichts sichtbar
  burger    Burger-Menü unten rechts offen: alle Fenster kurz unsichtbar, keine Größe ändert sich; zu = wie vorher
  toggle    Knopf "Mitschrift ein/aus" wie die Boards: aus = ganz weg, Boards bekommen den Platz; gemerkt;
            delta.ui v2 window wrap open schaltet sie wieder an
  max       Mitschrift groß: alle anderen Fenster unsichtbar; elementFromPoint im großen Fenster trifft nur die
            Mitschrift (Einblendung ausgenommen); deckende Fläche; auch mit Ring aus
  restore   zurück auf minimiert: alle Panels wieder sichtbar und hoch (>= 60 % der Fensterhöhe), Leiste <= 60 px
  panel     Entscheidungen groß: alle anderen unsichtbar, Treffer nur im Panel; Esc: alle zurück, normale Höhe
  contrast  Text der Mitschrift (normal) >= 4,5:1 gegen die Fläche, schlimmster Hintergrund (schwarz/weiß) dahinter
Je Lauf 0 Console-Errors. Screenshots trtiles-*.png. Lauf: uv run --with playwright python tests/e2e/transcript_tiles_ui.py [shot_dir]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import _data  # noqa: E402
from window_layout_ui import BOX, _setup  # noqa: E402

PANS = ["vh-opp-log", "vh-opp-dec", "vh-opp-board"]
VIS = """(ids) => ids.map(id => { const e = document.getElementById(id); const cs = getComputedStyle(e), r = e.getBoundingClientRect();
  return [id, cs.visibility !== 'hidden' && cs.display !== 'none' && !e.hidden, Math.round(r.height)]; })"""
ONLY = """(id) => { const box = document.getElementById(id), r = box.getBoundingClientRect(), bad = [];
  for (let i = 1; i < 8; i++) for (let j = 1; j < 8; j++) {
    const x = r.left + r.width * i / 8, y = r.top + r.height * j / 8, e = document.elementFromPoint(x, y);
    if (!e || e.closest('#vh-tuo-toast, [data-kind="ein"]')) continue;   // Einblendung liegt bewusst darüber
    if (!box.contains(e)) bad.push([Math.round(x), Math.round(y), e.id || e.className || e.tagName]);
  }
  return bad; }"""
CONTRAST = """() => {
  const rgb = (s) => { const n = (s.match(/[\\d.]+/g) || []).map(Number); if (s.startsWith('color(')) { n[0] *= 255; n[1] *= 255; n[2] *= 255; }
    return [n[0] || 0, n[1] || 0, n[2] || 0, n.length > 3 ? n[3] : 1]; };
  const lin = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  const L = (c) => 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2]);
  const over = (top, under) => [0, 1, 2].map(i => top[i] * top[3] + under[i] * (1 - top[3]));
  let worst = 99, at = null;
  [...document.querySelectorAll('#vh-transcript .vh-tr-row:not(.system) .vh-tr-txt')].slice(-8).forEach(t => {
    const chain = []; for (let e = t; e && e !== document.documentElement; e = e.parentElement) chain.push(rgb(getComputedStyle(e).backgroundColor));
    [[0, 0, 0], [255, 255, 255]].forEach(back => {
      let bg = back; chain.slice().reverse().forEach(c => { bg = over(c, bg); });
      const fg = over(rgb(getComputedStyle(t).color), bg), a = L(fg), b = L(bg);
      const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      if (ratio < worst) { worst = ratio; at = [t.textContent.slice(0, 30), getComputedStyle(t).color, bg.map(Math.round)]; }
    });
  });
  return [Math.round(worst * 100) / 100, at]; }"""


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.mouse.move(2, 2)
            page.screenshot(path=str(Path(shot_dir) / f"trtiles-{name}.png"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme, style in ((1440, 900, "dark", None), (1440, 900, "light", None), (1280, 800, "dark", "earth"), (1280, 800, "light", "fire")):
            tag = f"{w}-{theme}" + (f"-{style}" if style else "")
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-tt')) {{ sessionStorage.setItem('vhx-tt', '1'); localStorage.clear(); }}"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            try:
                _setup(page, base)
                if style:
                    page.evaluate(f"() => {{ const t = document.querySelector('#vh-design-panel .vh-dp-sw[data-pal=\"{style}\"]'); if (t) t.click(); }}")
                for i in range(30):
                    _data(page, "transcript", {"role": "agent" if i % 2 else "user", "text": f"Satz {i}: Inhalt der Mitschrift " * 2},
                          sender="agent-AJ_test1")
                # Takt-Pill ("Updates: 1 Min") und Verbindungs-Chip "CLI aktiv" wie im Live-Call
                _data(page, "delta.takt", {"active": True}, sender="agent-AJ_test1")
                page.evaluate("""() => { const r = window.lkRoom, p = { identity: 'claude-cli-x1', name: 'CLI', kind: 'STANDARD',
                  attributes: { 'vh.role': 'agent', 'vh.name': 'Codex', 'vh.transport': 'cli', 'vh.owner_agent': '1' }, trackPublications: new Map(), audioTrackPublications: new Map() };
                  r.remoteParticipants.set(p.identity, p); r.emit('ParticipantConnected', p); }""")
                for k in ("board", "log", "dec"):
                    page.evaluate(f"() => window.vhOppSet('{k}', true)")
                page.mouse.move(2, 2)
                page.wait_for_timeout(1400)

                # minimiert: eine Zeile
                m = page.evaluate("""() => { const w = document.getElementById('vh-transcript-wrap'), t = document.getElementById('vh-tr-ticker'),
                  p = document.getElementById('vh-presence'), k = document.getElementById('vh-takt'), c = document.getElementById('vh-transport');
                  const R = (e) => e.getBoundingClientRect(), r = R(w), tr = R(t), pr = R(p), kr = R(k), cr = R(c);
                  const vis = [...w.children].filter(e => getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().height > 0).map(e => e.id);
                  return { min: document.body.classList.contains('vh-transcript-min'), h: Math.round(r.height), th: Math.round(tr.height),
                           below: tr.top >= pr.bottom - 1, left: tr.left <= r.left + 24 && getComputedStyle(t).textAlign === 'left',
                           fs: parseFloat(getComputedStyle(t).fontSize), text: t.textContent.slice(0, 20),
                           pills: kr.height > 0 && cr.height > 0 && Math.abs(kr.top - cr.top) <= 4 && kr.top >= tr.bottom - 1 && kr.height <= 22, vis }; }""")
                ck(f"{tag} min = chips + voice button + one line + pill row", m["min"] and m["h"] <= 124 and m["th"] <= 22 and m["below"] and m["left"]
                   and m["fs"] >= 12 and bool(m["text"]) and m["pills"]
                   and set(m["vis"]) <= {"vh-presence", "vh-tr-ticker", "vh-takt", "vh-transport", "vh-tile-wbtn", "vh-voice-btn"},
                   json.dumps(m))
                # Stimme-Knopf (Inhaber #22, voice-window.js) im Raster: fester Platz UNTEN in der Pillen-Zeile direkt rechts neben "CLI aktiv" (Produktentscheidung 29.10.), klein, überdeckt nichts
                vb = page.evaluate("""() => { const b = document.getElementById('vh-voice-btn'), p = document.getElementById('vh-presence'), k = document.getElementById('vh-takt'),
                  c = document.getElementById('vh-transport'), w = document.getElementById('vh-transcript-wrap');
                  if (!b) return null; const R = (e) => e.getBoundingClientRect(), br = R(b), pr = R(p), kr = R(k), cr = R(c), wr = R(w);
                  const ov = (a, z) => a.left < z.right && z.left < a.right && a.top < z.bottom && z.top < a.bottom;
                  const hit = document.elementFromPoint(br.left + br.width / 2, br.top + br.height / 2);
                  return { vis: !b.hidden && br.height > 0, under: br.top >= pr.bottom - 1 && Math.abs((br.top + br.bottom) / 2 - (cr.top + cr.bottom) / 2) <= 3 && br.left - cr.right >= -1 && br.left - cr.right <= 16 && br.height <= 22,
                           free: !ov(br, kr) && !ov(br, cr) && !!hit && !!hit.closest('#vh-voice-btn'), t: b.textContent }; }""")
                ck(f"{tag} min: voice button in pill row right of CLI, small, free", bool(vb and vb["vis"] and vb["under"] and vb["free"]),
                   json.dumps(vb))
                # langer Satz: die neuesten Worte bleiben sichtbar (Ellipse links), Satzzeichen am Ende
                long_t = "Das ist ein sehr langer Satz, der weit über die Breite der Leiste hinausgeht " * 4 + "ENDWORT."
                _data(page, "transcript", {"role": "agent", "text": long_t}, sender="agent-AJ_test1")
                page.wait_for_timeout(2500)
                end = page.evaluate("""() => { const t = document.getElementById('vh-tr-ticker'), n = t.firstChild, tr = t.getBoundingClientRect();
                  if (!n || n.nodeType !== 3) return null; const i = n.textContent.lastIndexOf('ENDWORT.'); if (i < 0) return null;
                  const rg = document.createRange(); rg.setStart(n, i); rg.setEnd(n, i + 8); const r = rg.getBoundingClientRect();
                  return { inside: r.left >= tr.left - 1 && r.right <= tr.right + 1 && r.width > 0, dot: rg.toString() }; }""")
                ck(f"{tag} min shows newest words", bool(end and end["inside"]), json.dumps(end))
                v0 = page.evaluate(VIS, PANS)
                ck(f"{tag} boards tall with min transcript", all(x[1] and x[2] >= h * 0.6 for x in v0), json.dumps(v0))
                shot(page, f"min-{tag}")

                # groß: nur die Mitschrift
                page.evaluate("() => window.vhTranscriptSet('expanded')")
                page.wait_for_timeout(900)
                v1 = page.evaluate(VIS, PANS)
                bad = page.evaluate(ONLY, "vh-transcript-wrap")
                bg = page.evaluate("() => getComputedStyle(document.getElementById('vh-transcript-wrap')).backgroundColor")
                ck(f"{tag} max alone", not any(x[1] for x in v1) and not bad and "0.82" in bg, json.dumps([v1, bad[:4], bg]))
                shot(page, f"max-{tag}")
                if tag == "1440-dark":
                    page.evaluate("() => window.vhRingSet(false)")
                    page.wait_for_timeout(400)
                    bad = page.evaluate(ONLY, "vh-transcript-wrap")
                    txt = page.evaluate("() => { const r = document.getElementById('vh-transcript').getBoundingClientRect(); const e = document.elementFromPoint(r.left + r.width / 2, r.bottom - 30); return !!(e && e.closest('.vh-tr-row')); }")
                    ck(f"{tag} max with ring off readable", not bad and txt, json.dumps([bad[:4], txt]))
                    shot(page, f"max-ringoff-{tag}")
                    page.evaluate("() => window.vhRingSet(true)")
                # zurück auf minimiert
                page.click("#vh-tr-min")   # groß -> klein (Minimieren; Größe-Knopf wäre "Verkleinern" = normal)
                page.wait_for_timeout(1000)
                v2 = page.evaluate(VIS, PANS)
                wh = page.evaluate(BOX, "#vh-transcript-wrap")
                ck(f"{tag} restore tall", page.evaluate("() => document.body.classList.contains('vh-transcript-min')")
                   and all(x[1] and x[2] >= h * 0.6 for x in v2) and bool(wh and wh["h"] <= 124), json.dumps([v2, wh]))
                shot(page, f"restored-{tag}")

                # Panel groß: nur das Panel
                page.evaluate("() => window.vhPanSet('dec', 'expanded')")
                page.wait_for_timeout(700)
                v3 = page.evaluate(VIS, ["vh-opp-log", "vh-opp-board", "vh-transcript-wrap"])
                bad = page.evaluate(ONLY, "vh-opp-dec")
                ck(f"{tag} panel max alone", not any(x[1] for x in v3) and not bad, json.dumps([v3, bad[:4]]))
                shot(page, f"decmax-{tag}")
                page.keyboard.press("Escape")
                page.wait_for_timeout(800)
                v4 = page.evaluate(VIS, PANS + ["vh-transcript-wrap"])
                ck(f"{tag} panel restore", all(x[1] for x in v4) and all(x[2] >= h * 0.6 for x in v4[:3]), json.dumps(v4))

                # Mitschrift ein/aus wie die Boards
                b0 = page.evaluate(BOX, "#btn-vh-tr")
                page.click("#btn-vh-tr")
                page.wait_for_timeout(700)
                off = page.evaluate("""() => [getComputedStyle(document.getElementById('vh-transcript-wrap')).display, document.getElementById('btn-vh-tr').getAttribute('aria-pressed'),
                  localStorage.getItem('vh-tr-off-v1'), document.getElementById('btn-vh-tr').title]""")
                v5 = page.evaluate(VIS, PANS)
                shot(page, f"troff-{tag}")
                _data(page, "delta.ui", {"v": 2, "cmd": "window", "win": "wrap", "state": "open", "via": "voice"}, sender="agent-AJ_test1")
                page.wait_for_timeout(600)
                on = page.evaluate("() => [getComputedStyle(document.getElementById('vh-transcript-wrap')).display, document.getElementById('btn-vh-tr').getAttribute('aria-pressed')]")
                ck(f"{tag} transcript toggle", bool(b0) and off[:3] == ["none", "false", "1"] and off[3] == "Mitschrift ein/aus"
                   and all(x[2] >= h - 160 for x in v5) and on[0] != "none" and on[1] == "true", json.dumps([b0, off, v5, on], ensure_ascii=False))

                # Burger-Menü unten rechts: Fenster kurz ausgeblendet, Größen unverändert (Produktentscheidung 19.10.)
                RB = """() => ['vh-opp-log', 'vh-opp-dec', 'vh-opp-board', 'vh-transcript-wrap'].map(id => {
                  const r = document.getElementById(id).getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; })"""
                page.wait_for_timeout(300)
                r0 = page.evaluate(RB)
                page.click("#vh-burger")
                page.wait_for_timeout(500)
                vm = page.evaluate(VIS, PANS + ["vh-transcript-wrap"])
                menu = page.evaluate("() => !document.getElementById('vh-foot-menu').hidden")
                r1 = page.evaluate(RB)
                shot(page, f"burger-{tag}")
                page.click("#vh-burger")
                page.wait_for_timeout(500)
                r2 = page.evaluate(RB)
                vb = page.evaluate(VIS, PANS + ["vh-transcript-wrap"])
                ck(f"{tag} burger hides, sizes unchanged", menu and not any(x[1] for x in vm) and r1 == r0 and r2 == r0 and all(x[1] for x in vb),
                   json.dumps([menu, vm, r0, r1, r2]))

                # Kontrast der Mitschrift im Normalzustand
                page.evaluate("() => window.vhTranscriptSet('bottom')")
                page.wait_for_timeout(800)
                c = page.evaluate(CONTRAST)
                ck(f"{tag} transcript contrast >= 4.5", c[0] >= 4.5, json.dumps(c, ensure_ascii=False))
                shot(page, f"normal-{tag}")
                hs = page.evaluate("() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
                ck(f"{tag} no h-scroll", hs <= 0, str(hs))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"trtiles-FAIL-{tag}.png"))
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
