"""E2E (headless Chromium, gemockter LiveKit-Raum wie transcript_tiles_ui.py): Teilnehmer bleiben in der Mitschrift
(Produktentscheidung 22.10.2026 live: "Mitschrift nach rechts geschoben und auf klein gestellt, die Teilnehmer ragen heraus").

Runde 2 (dev-3 22.10.): Stressfälle. Raum: Mensch, Delta, Operator "Claude Code" plus
  n6   5 weitere Agenten mit normalen Namen (6 Agenten)
  n8   7 weitere Agenten mit langen Namen (8 Agenten, 22 Zeichen)
  n0   kein Agent im Call (Operator hat verlassen): Einladungsbox "Füg das bei deiner KI ein" sichtbar
Board, Aktivität, Entscheidungen offen. Je 1280 x 800 und 1920 x 1080, dunkel und hell:
  ui        (n8) wie der Nutzer: Kachel-Knopf -> "Leiste rechts", Kachel-Knopf -> Größe "Minimiert"
  matrix    Lage Drittel l/m/r, Leiste l/r, Hälfte r, Viertel o. r. x Größe klein / mittel / groß
Je Zustand:
  - jede sichtbare Chip-Box (Nutzer, Delta, Agenten, Mitschrift-Knopf, Kachel-Knopf) liegt ganz in der Box von
    #vh-transcript-wrap (±0,5 px); scrollt die Chipzeile (#vh-presence scrollHeight > clientHeight, overflow-y
    auto/scroll), zählt nur ihr sichtbarer Teil (Schnitt mit der Chipzeile), und die Chipzeile selbst liegt im Panel
  - Einladungsbox (n0, falls sichtbar): sichtbarer Teil im Panel, dito
  - keine zwei sichtbaren Teile überschneiden sich (> 1 px²)
  - Pill "+" sichtbar, ganz im Panel und ganz im sichtbaren Teil der Chipzeile, elementFromPoint trifft die Pill
  - Mitschrift-Knopf: elementFromPoint trifft ihn
  - Agenten-Chips einzeilig (Höhe <= 24 px), voller Name im title
  - die Mitschrift überschneidet kein anderes sichtbares Fenster (außer groß, das liegt darüber)
  - je Lage: Höhe klein <= Höhe mittel
Handy 390 x 844 (dunkel, hell) und 320 x 640: klein / mittel / groß, sichtbare Chips liegen im Panel, Pill "+"
  (falls sichtbar) per elementFromPoint klickbar.
Runde 3 (dev-3 23.10., Gegenprüfung von Runde 2): 1024 x 800 mit n40 (4 Agenten, 40-Zeichen-Namen: Chips ragten
  seitlich aus Panel und Viewport, presOver prüfte nur die Unterkante) und n12 (12 Agenten), dazu 1024 x 640 mit
  Zoom 125 % (deviceScaleFactor, = 1280er Fenster bei 125 %); scrollt die Chipzeile, wird sie zusätzlich ans Ende
  gescrollt und erneut geprüft (kein Chip unter dem angehefteten Mitschrift-Knopf, Pill "+" ganz im Panel).
Je Lauf 0 Console-Errors, kein horizontaler Scroll.
Lauf: uv run --with playwright python tests/e2e/transcript_small_overflow_ui.py [shot_dir]
(Exit 0 = grün; auf origin/main und auf Runde 1 ROT.)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from window_layout_ui import OP, _setup  # noqa: E402

SETS = {
    "n6": [("cx-ab12", "Codex", "5.5"), ("cu-cd34", "Cursor", "2"), ("gm-ef56", "Gemini", "3"), ("ai-gh78", "Aider", "1"),
           ("hm-ij90", "Hermes", "4")],
    "n8": [("claude-mbp-ab12", "Claude Code Langername", "opus-5-5"), ("ds-box-cd34", "DeepSeek Riesenname XL", "v4"),
           ("gpt-ef56", "GPT Agent mit Namen 55", "5.5"), ("hm-gh78", "Hermes Nachtschicht 01", "4"),
           ("cu-ij90", "Cursor Frontend Helfer", "2"), ("gm-kl12", "Gemini Recherche Lang", "3"),
           ("ai-mn34", "Aider Refactoring Bot", "1")],
    "n0": [],
    # Runde 3: 40-Zeichen-Namen (Ellipse muss greifen, nichts seitlich heraus) und 12 Agenten (Chips scrollen nie
    # unter den angehefteten Mitschrift-Knopf)
    "n40": [(f"lg-{i}", f"Agent {i} mit einem sehr sehr langen Namen"[:40].ljust(40, "x"), "1") for i in range(4)],
    "n12": [(f"tw-{i}", n, "1") for i, n in enumerate(["Codex", "Cursor", "Gemini", "Aider", "Hermes", "DeepSeek", "GPT",
                                                        "Mistral", "Llama", "Qwen", "Grok"])],
}
JOIN = """([id, name, model]) => { const r = window.lkRoom;
  const p = { identity: id, name, attributes: { 'vh.role': 'agent', 'vh.name': name, 'vh.model': model },
    kind: 'STANDARD', trackPublications: new Map(), audioTrackPublications: new Map() };
  r.remoteParticipants.set(id, p); r.emit('ParticipantConnected', p);
  r.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ alive: true })), p, 0, 'operator.alive'); }"""
# Lebenszeichen wie die CLI (alle 5 s), sonst verschwinden die Chips nach 20 s
KEEP = """(ids) => { setInterval(() => { const r = window.lkRoom; if (!r) return; ids.forEach(id => { const p = r.remoteParticipants.get(id);
  if (p) r.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ alive: true, idle_s: 1 })), p, 0, 'operator.alive'); }); }, 5000); }"""
# Lage steht: Box der Mitschrift und der Chips in drei Proben hintereinander gleich (Gleiten .2 s, Neu-Legen nach ResizeObserver)
SIG = """() => JSON.stringify([...document.querySelectorAll('#vh-transcript-wrap, #vh-presence, #vh-presence .vh-pres-chip, #vh-pres-plus, #vh-tr-mode, .vh-opp-pan')]
  .map(e => { const r = e.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; })
  .concat([document.getElementById('vh-transcript-wrap').className]))"""
POS = ["third-l", "third-m", "third-r", "bar-l", "bar-r", "half-r", "q-tr"]
SIZES = ["min", "bottom", "expanded"]
GEO = """() => {
  const W = document.getElementById('vh-transcript-wrap'), P = document.getElementById('vh-presence');
  const R = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
  const shown = (e) => { if (!e || e.hidden) return false; const cs = getComputedStyle(e); const r = e.getBoundingClientRect();
    return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0 && !e.closest('[hidden]'); };
  const scrolls = (e) => { const o = getComputedStyle(e).overflowY; return (o === 'auto' || o === 'scroll') && e.scrollHeight > e.clientHeight + 1; };
  const cut = (r, c) => [Math.max(r[0], c[0]), Math.max(r[1], c[1]), Math.min(r[2], c[2]), Math.min(r[3], c[3])];
  const pr = P && shown(P) ? R(P) : null, pS = !!(P && scrolls(P));
  // sichtbarer Teil: Schnitt mit jedem scrollenden Vorfahren, der ihn beschneidet (absolut gelegte Elemente nur,
  // wenn ihr Bezugskasten in diesem Vorfahren liegt)
  const clips = (a, e) => getComputedStyle(e).position !== 'absolute' || (e.offsetParent && (e.offsetParent === a || a.contains(e.offsetParent)));
  const vis = (e) => { let r = R(e); for (let a = e.parentElement; a && a !== W; a = a.parentElement) if (scrolls(a) && clips(a, e)) r = cut(r, R(a)); return r; };
  const els = [...W.querySelectorAll('#vh-presence .vh-pres-chip, #vh-tr-mode, #vh-tile-wbtn')].filter(shown)
    .map(e => [e.id || e.dataset.slot + ':' + (e.title || e.textContent.trim()).slice(0, 24), vis(e), R(e)]);
  const ban = document.getElementById('vh-invite-banner');
  const banner = shown(ban) && W.contains(ban) ? [vis(ban), R(ban), ban.scrollHeight > ban.clientHeight + 1 && scrolls(ban)] : null;
  const plus = document.getElementById('vh-pres-plus'); let hit = null, pv = null, prr = null;
  const hitOf = (e) => { const r = e.getBoundingClientRect(), x = document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2); return !!(x && e.contains(x)); };
  if (shown(plus)) { hit = hitOf(plus); pv = vis(plus); prr = R(plus); }
  const tm = document.getElementById('vh-tr-mode'), tmHit = shown(tm) ? hitOf(tm) : null;
  const ag = [...W.querySelectorAll('#vh-presence .vh-pres-chip[data-slot="agent"]')].filter(shown)
    .map(e => [e.querySelector('.vh-pres-label').textContent, e.title.split('\\n')[0], e.getBoundingClientRect().height]);
  const pans = ['log', 'dec', 'board'].map(k => document.getElementById('vh-opp-' + k)).filter(p => p && shown(p) && !p.classList.contains('vh-tile-hidden'))
    .map(p => [p.id, R(p)]);
  return { vw: innerWidth, wrap: shown(W) ? R(W) : null, pres: pr, pS, els, banner, plus: shown(plus), hit, pv, prr, tmHit, ag, pans,
           max: document.body.classList.contains('vh-transcript-expanded'), dock: W.classList.contains('vh-dock-on'), cls: W.className,
           h: W.getBoundingClientRect().height }; }"""


def _settle(page) -> bool:
    page.mouse.move(2, 2)
    last, same = None, 0
    for _ in range(30):
        page.wait_for_timeout(150)
        cur = page.evaluate(SIG)
        same = same + 1 if cur == last else 0
        last = cur
        if same >= 2:
            return True
    return False


def _ov(a, b) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _empty(r) -> bool:
    return r[2] - r[0] <= 0.5 or r[3] - r[1] <= 0.5


def _inside(r, w, tol: float = 0.5) -> bool:
    return r[0] >= w[0] - tol and r[1] >= w[1] - tol and r[2] <= w[2] + tol and r[3] <= w[3] + tol


def _judge(g: dict, phone: bool) -> list[str]:
    bad: list[str] = []
    w = g["wrap"]
    if not w:
        return ["Mitschrift nicht sichtbar"]
    rd = lambda r: [round(x) for x in r]  # noqa: E731
    if g["pS"] and not _inside(g["pres"], w):
        bad.append(f"scrollende Chipzeile ragt heraus {rd(g['pres'])} vs Panel {rd(w)}")
    vis = []
    for name, v, _r in g["els"]:
        if _empty(v):
            continue  # weggescrollt, im Scrollbereich der Chipzeile erreichbar
        if not _inside(v, w):
            bad.append(f"{name} ragt heraus {rd(v)} vs Panel {rd(w)}")
        vis.append((name, v))
    if g["banner"]:
        v = g["banner"][0]
        if not _empty(v) and not _inside(v, w):
            bad.append(f"Einladungsbox ragt heraus {rd(v)} vs Panel {rd(w)}")
    if g["plus"] and not phone:
        if not _inside(g["prr"], w):
            bad.append(f"Pill + ragt heraus {rd(g['prr'])} vs Panel {rd(w)}")
        if abs((g["pv"][2] - g["pv"][0]) - (g["prr"][2] - g["prr"][0])) > 0.5 or abs((g["pv"][3] - g["pv"][1]) - (g["prr"][3] - g["prr"][1])) > 0.5:
            bad.append(f"Pill + angeschnitten {rd(g['pv'])} von {rd(g['prr'])}")
        vis.append(("plus", g["pv"]))
    for i, (na, ra) in enumerate(vis):
        for nb, rb in vis[i + 1:]:
            if _ov(ra, rb) > 1:
                bad.append(f"{na} überdeckt {nb}")
    if phone:
        if g["plus"] and not g["hit"]:
            bad.append("Pill + nicht getroffen")
        return bad
    if not g["plus"] or not g["hit"]:
        bad.append(f"Pill + nicht sichtbar/getroffen (plus={g['plus']}, hit={g['hit']})")
    if g["vw"] and (w[0] < -0.5 or w[2] > g["vw"] + 0.5):
        bad.append(f"Panel ragt aus dem Fenster {rd(w)} (Breite {g['vw']})")
    if g["tmHit"] is False:
        bad.append("Mitschrift-Knopf nicht getroffen")
    for label, title, h in g["ag"]:
        if h > 24.5:
            bad.append(f"Agent-Chip {label!r} {round(h)} px hoch (mehrzeilig)")
        if not title or (label not in title and not title.startswith(label.rstrip("…"))):
            bad.append(f"Agent-Chip {label!r} ohne vollen Namen im title ({title!r})")
    if not g["max"]:
        for pid, pr in g["pans"]:
            if _ov(w, pr) > 1:
                bad.append(f"Mitschrift überdeckt {pid}")
    return bad


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []
    only = os.environ.get("VH_ONLY", "")  # z. B. "1280-dark-n8" zum Eingrenzen

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:700]))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.mouse.move(2, 2)
            page.screenshot(path=str(Path(shot_dir) / f"trsmall-{name}.png"))

    runs = [(w, h, t, s) for (w, h, t) in ((1280, 800, "dark"), (1280, 800, "light"), (1920, 1080, "dark"), (1920, 1080, "light"))
            for s in ("n6", "n8", "n0")]
    runs += [(w, h, t, s) for (w, h, t) in ((390, 844, "dark"), (390, 844, "light"), (320, 640, "dark")) for s in ("n6", "n8", "n0")]
    runs += [(1024, 800, "dark", "n40"), (1024, 800, "dark", "n12"), (1024, 640, "dark-z125", "n12"), (1024, 640, "dark-z125", "n40")]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme, set_ in runs:
            tag = f"{w}-{theme}-{set_}"
            if only and only not in tag:
                continue
            phone = w < 768
            agents = SETS[set_]
            dsf = 1.25 if theme.endswith("-z125") else 1.0
            theme = theme.replace("-z125", "")
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h}, device_scale_factor=dsf)
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-ts')) {{ sessionStorage.setItem('vhx-ts', '1'); localStorage.clear(); }}"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            page.on("response", lambda r, errors=errors: errors.append(f"404 {r.url}") if r.status == 404 else None)
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            try:
                _setup(page, base)
                for a in agents:
                    page.evaluate(JOIN, list(a))
                page.evaluate(KEEP, [OP] + [a[0] for a in agents])
                if not phone:
                    for k in ("board", "log", "dec"):
                        page.evaluate(f"() => window.vhOppSet('{k}', true)")
                if set_ == "n0":
                    page.evaluate(f"() => window.lkRoom._agentLeave('{OP}')")
                page.mouse.move(2, 2)
                page.wait_for_timeout(1200)
                n = page.evaluate("() => document.querySelectorAll('#vh-presence .vh-pres-chip[data-slot=\"agent\"].in').length")
                ck(f"{tag} setup {len(agents) + (0 if set_ == 'n0' else 1)} agents", n == len(agents) + (0 if set_ == "n0" else 1), str(n))
                if set_ == "n0":
                    bn = page.evaluate("() => { const b = document.getElementById('vh-invite-banner'); return !b.hidden && b.textContent; }")
                    ck(f"{tag} setup Einladungsbox", bool(bn) and "Füg das" in bn, str(bn)[:80])

                if not phone:
                    if set_ == "n8":
                        # Kachel-Menü ist entfernt (Produktentscheidung 28.10.): Lage "Leiste rechts" und Größe Minimiert per API
                        page.evaluate("() => window.vhTiles.choose('wrap', 'bar-r')")
                        page.wait_for_timeout(700)
                        page.click("#vh-tr-min")
                        _settle(page)
                        g = page.evaluate(GEO)
                        bad = _judge(g, phone)
                        ck(f"{tag} ui bar-r klein", not bad and g["dock"], json.dumps([bad[:4], g["wrap"], g["cls"]], ensure_ascii=False))
                        shot(page, f"ui-bar-r-min-{tag}")
                    for pos in POS:
                        hs: dict[str, float] = {}
                        for z in SIZES:
                            page.evaluate("() => window.vhTranscriptSet('bottom')")
                            page.evaluate(f"() => window.vhTiles.choose('wrap', '{pos}')")
                            _settle(page)
                            page.evaluate(f"() => window.vhTranscriptSet('{z}')")
                            calm = _settle(page)
                            g = page.evaluate(GEO)
                            hs[z] = g["h"]
                            bad = _judge(g, phone) + ([] if calm else ["Lage kommt nicht zur Ruhe"])
                            if g["pS"]:
                                # Chipzeile ans Ende gescrollt: nichts unter dem angehefteten Mitschrift-Knopf, Pill ganz drin
                                page.evaluate("() => { const p = document.getElementById('vh-presence'); p.scrollTop = p.scrollHeight; }")
                                page.wait_for_timeout(120)
                                bad += [f"gescrollt: {b}" for b in _judge(page.evaluate(GEO), phone)]
                                page.evaluate("() => { document.getElementById('vh-presence').scrollTop = 0; }")
                            ck(f"{tag} {pos} {z}", not bad, json.dumps([bad[:4], g["wrap"]], ensure_ascii=False))
                            if bad or pos in ("bar-r", "third-r") and z == "min":
                                shot(page, f"{pos}-{z}-{tag}")
                        ck(f"{tag} {pos} klein <= mittel", hs["min"] <= hs["bottom"] + 0.5, f"klein {hs['min']:.0f} mittel {hs['bottom']:.0f}")
                else:
                    for z in SIZES:
                        page.evaluate(f"() => window.vhTranscriptSet('{z}')")
                        _settle(page)
                        g = page.evaluate(GEO)
                        bad = _judge(g, phone)
                        ck(f"{tag} phone {z}", not bad, json.dumps([bad[:4], g["wrap"]], ensure_ascii=False))
                        shot(page, f"phone-{z}-{tag}")
                hsc = page.evaluate("() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth")
                ck(f"{tag} no h-scroll", hsc <= 0, str(hsc))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"trsmall-FAIL-{tag}.png"))
                ck(f"{tag} run", False, f"{e} | console={errors[:3]}")
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    for name, good, detail in rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    ok = bool(rows) and all(r[1] for r in rows)
    print(f"{sum(r[1] for r in rows)}/{len(rows)} PASS")
    print("GRUEN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
