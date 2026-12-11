"""E2E (headless Chromium, gemockter LiveKit-Raum wie operator_alive_ui.py): Chip "Nicht zu Wort gekommen"
(Merkliste, Produktentscheidung 19.10.2026 Entscheidung #21; Chip unter dem Logo Produktentscheidung 22.10.2026).

  foreign   delta.unsaid von einem Agenten (nicht der Worker) -> ignoriert
  show      delta.unsaid vom Worker -> Chip "Nicht zu Wort gekommen" mit Anzahl, Einblendung mit neuestem Text
  place     Chip direkt unter dem Logo, links bündig (Bounding-Box); kein Schnitt mit Logo, Kartenvorschau,
            Knöpfen, Panels, Board, Mitschrift (Schnittfläche 0) bei 1280, 390 und 320 px
  layouts   Desktop: alle Fenster-Layouts (tiles.js) mit offenen Panels und Karte: Schnittfläche 0
  collapse  nach 30 s (Test-Hook window.vhUnsaidMs beschleunigt) nur noch der kleine Chip, ohne Text
  open      Klick öffnet die Liste mit allen Einträgen; zu nach 30 s; gelesen -> Chip weg
  new       neuer Eintrag -> Chip wieder da; Server-Update ohne den Eintrag (geklärt/gesagt) -> Chip weg
  dismiss   × an einem Eintrag -> Eintrag weg, {dismiss: id} geht an den Worker (Topic delta.unsaid)
  fits      kein horizontaler Scroll, Chip und Liste im Fenster
Je Lauf (dunkel und hell) 0 Console-Errors. Screenshots unsaid-*.png in shot_dir.
Lauf: uv run --with playwright python tests/e2e/unsaid_note_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

import window_layout_ui as wl  # noqa: E402
from operator_alive_ui import API, _route, _serve  # noqa: E402

API.setdefault("/api/version", {"server_version": "test", "server_commit": "test"})

WORKER = "agent-AJ_test1"
OP = "claude-devbox-eb67"
ITEMS = [{"id": "u1", "text": "Der Login-Fix ist gemergt und das Deploy auf Staging läuft gerade.", "kind": "operator"},
         {"id": "u2", "text": "Danach kommt noch der Release auf PyPI.", "kind": "delta"}]
CARD = {"id": "0123456789abcdef", "kind": "text", "title": "Karte eins", "text": "Inhalt der Karte"}
NOTE_JS = """() => { const e = document.getElementById('vh-unsaid'); if (!e) return null;
  const cs = getComputedStyle(e); const h = e.querySelector('.vh-unsaid-h'), r = h.getBoundingClientRect();
  const ul = e.querySelector('ul'), u = ul.getBoundingClientRect(), f = e.querySelector('.vh-unsaid-f');
  const lb = document.getElementById('label').getBoundingClientRect();
  return { shown: !e.hidden && cs.display !== 'none', items: [...e.querySelectorAll('li span')].map(s => s.textContent),
           head: (e.querySelector('.vh-unsaid-t') || {}).textContent, n: (e.querySelector('.vh-unsaid-n') || {}).textContent,
           first: f.textContent, firstShown: getComputedStyle(f).display !== 'none', open: !ul.hidden,
           box: [r.left, r.top, r.right, r.bottom], list: ul.hidden ? null : [u.left, u.top, u.right, u.bottom],
           label: [lb.left, lb.top, lb.right, lb.bottom], sw: document.documentElement.scrollWidth, vw: innerWidth }; }"""
# alles, was der Chip nicht verdecken darf (sichtbar, mit Fläche)
OBST_JS = """() => { const u = document.getElementById('vh-unsaid'); const out = [];
  const sel = '#label, #vh-cards-pv, .vh-opp-pan, #vh-transcript-wrap, #vh-presence, #vhm-head, #vhm-ui, button';
  document.querySelectorAll(sel).forEach(e => { if (u.contains(e)) return; const cs = getComputedStyle(e);
    if (e.closest('[hidden]') || cs.display === 'none' || cs.visibility === 'hidden' || +cs.opacity === 0) return;
    if (e.closest('.vh-tile-hidden')) return;
    const r = e.getBoundingClientRect(); if (r.width < 1 || r.height < 1) return;
    out.push({ k: e.id || e.className || e.tagName, b: [r.left, r.top, r.right, r.bottom] }); });
  return out; }"""


def _data(page, topic: str, obj: dict, sender: str = WORKER) -> None:
    page.evaluate(f"() => window.lkRoom._data({json.dumps(sender)}, {json.dumps(topic)}, {json.dumps(obj)})")


def _ov(a, b) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _hits(page, box) -> list[str]:
    return [f"{o['k']}{[round(x) for x in o['b']]}" for o in page.evaluate(OBST_JS) if _ov(box, o["b"]) > 0]


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    fails: list[str] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        print(("PASS " if ok else "FAIL ") + name + (f"  {detail}" if detail and not ok else ""))
        if not ok:
            fails.append(name)

    def shot(page, name: str) -> None:
        if shot_dir:
            page.screenshot(path=str(Path(shot_dir) / f"unsaid-{name}.png"))

    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for theme in ("dark", "light"):
                for vp in ({"width": 1280, "height": 800}, {"width": 390, "height": 844}, {"width": 320, "height": 640}):
                    w = vp["width"]
                    tag = f"{theme}-{w}"
                    ctx = br.new_context(permissions=["microphone"], locale="de-DE", viewport=vp, color_scheme=theme)
                    ctx.add_init_script("try { localStorage.clear(); localStorage.setItem('vh-mode-v1', 'speech');"
                                        f" localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
                    page = ctx.new_page()
                    errs: list[str] = []
                    page.on("console", lambda m, errs=errs: errs.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda e, errs=errs: errs.append(str(e)))
                    _route(page)
                    wl._setup(page, base)   # Agent, Helfer, Board, Aktivität, Entscheidungen
                    page.evaluate("""() => { window.__sent = []; const lp = window.lkRoom.localParticipant;
                        lp.publishData = async (data, opts) => { window.__sent.push({ topic: opts && opts.topic,
                          dest: opts && opts.destinationIdentities, obj: JSON.parse(new TextDecoder().decode(data)) }); }; }""")
                    _data(page, "delta.unsaid", {"items": ITEMS}, sender=OP)
                    n = page.evaluate(NOTE_JS)
                    ck(f"{tag} foreign", n is not None and not n["shown"], str(n))

                    _data(page, "delta.unsaid", {"items": ITEMS})
                    page.wait_for_timeout(1500)   # Fenster rücken unter den Chip (dock.js, gedrosselt)
                    n = page.evaluate(NOTE_JS)
                    ck(f"{tag} show", n["shown"] and n["items"] == [i["text"] for i in ITEMS] and not n["open"]
                       and n["head"] == "Nicht zu Wort gekommen" and n["n"] == "2" and n["first"] == ITEMS[1]["text"]
                       and n["firstShown"], str(n))
                    b, lb = n["box"], n["label"]
                    ck(f"{tag} below logo (new)", abs(b[0] - lb[0]) <= 2 and b[1] >= lb[3], f"{b} {lb}")
                    hits = _hits(page, b)
                    ck(f"{tag} no overlap (new)", not hits, "; ".join(hits[:4]))
                    ck(f"{tag} fits", b[0] >= 0 and b[2] <= n["vw"] and n["sw"] <= n["vw"], str(n))
                    shot(page, f"neu-{tag}")

                    page.evaluate("() => { window.vhUnsaidMs = 400; }")   # 30 s, beschleunigt
                    _data(page, "delta.unsaid", {"items": ITEMS + [{"id": "u0", "text": "Der Webhook für Stripe ist eingerichtet.",
                                                                    "kind": "operator"}]})
                    page.wait_for_timeout(1500)
                    n = page.evaluate(NOTE_JS)
                    b = n["box"]
                    ck(f"{tag} collapsed chip", n["shown"] and not n["firstShown"] and n["n"] == "3", str(n))
                    # direkt unter dem Logo; 320: die "+"-Pill liegt in dieser Zeile, Chip eine Zeile tiefer
                    ck(f"{tag} under logo", abs(b[0] - lb[0]) <= 2 and lb[3] <= b[1] <= lb[3] + (14 if w >= 390 else 50),
                       f"{b} {lb}")
                    hits = _hits(page, b)
                    ck(f"{tag} no overlap (collapsed)", not hits, "; ".join(hits[:4]))
                    shot(page, f"klein-{tag}")
                    page.evaluate("() => { window.vhUnsaidMs = 30000; }")
                    _data(page, "delta.unsaid", {"items": ITEMS})

                    # mit Karte (Show-Bereich): Chip bleibt unter dem Logo, nichts überlappt
                    _data(page, "operator.card", CARD, sender=OP)
                    page.wait_for_timeout(1500)
                    n = page.evaluate(NOTE_JS)
                    hits = _hits(page, n["box"])
                    ck(f"{tag} no overlap with card", not hits and n["box"][1] >= n["label"][3], "; ".join(hits[:4]))

                    page.evaluate("() => { window.vhUnsaidMs = 400; }")
                    _data(page, "delta.unsaid", {"items": ITEMS + [{"id": "u3", "text": "Die Rechnung für Oktober ist raus.",
                                                                    "kind": "operator"}]})
                    page.wait_for_timeout(1200)
                    n = page.evaluate(NOTE_JS)
                    ck(f"{tag} collapse after 30 s", n["shown"] and not n["firstShown"] and not n["open"] and n["n"] == "3", str(n))
                    hits = _hits(page, n["box"])
                    ck(f"{tag} no overlap (chip)", not hits, "; ".join(hits[:4]))
                    shot(page, f"chip-{tag}")

                    if w > 500:   # alle Fenster-Layouts mit offenen Panels
                        for k in ("board", "log", "dec"):
                            page.evaluate(f"() => window.vhOppSet('{k}', true)")
                        page.wait_for_timeout(1300)
                        for p in wl.PRESETS:
                            page.evaluate(f"() => window.vhTiles.setPreset('{p}')")
                            page.wait_for_timeout(900)
                            n = page.evaluate(NOTE_JS)
                            hits = _hits(page, n["box"])
                            ck(f"{tag} layout {p}", n["shown"] and not hits and abs(n["box"][0] - n["label"][0]) <= 2,
                               "; ".join(hits[:4]))
                            if p == "bigmid":
                                shot(page, f"layout-{tag}")

                    page.evaluate("() => { window.vhUnsaidMs = 30000; }")
                    page.click("#vh-unsaid .vh-unsaid-h")
                    n = page.evaluate(NOTE_JS)
                    ck(f"{tag} click opens list", n["open"] and len(n["items"]) == 3, str(n))
                    lst = n["list"]
                    ck(f"{tag} list fits", lst and lst[0] >= 0 and lst[2] <= n["vw"] and n["sw"] <= n["vw"], str(n))
                    shot(page, f"liste-{tag}")
                    page.click("#vh-unsaid li:first-child button")
                    n = page.evaluate(NOTE_JS)
                    sent = [s for s in page.evaluate("() => window.__sent") if s["topic"] == "delta.unsaid"]
                    ck(f"{tag} dismiss", len(n["items"]) == 2 and sent and sent[-1]["obj"] == {"dismiss": "u1"}
                       and sent[-1]["dest"] == [WORKER], f"{n} {sent}")
                    page.evaluate("() => { window.vhUnsaidMs = 400; }")
                    page.click("#vh-unsaid .vh-unsaid-h")   # zu: alles gelesen -> Chip weg
                    n = page.evaluate(NOTE_JS)
                    ck(f"{tag} close, read -> chip gone", not n["open"] and not n["shown"], str(n))
                    _data(page, "delta.unsaid", {"items": [ITEMS[1], {"id": "u5", "text": "Die Tests auf CI sind wieder grün.",
                                                                      "kind": "operator"}]})
                    page.click("#vh-unsaid .vh-unsaid-h")   # auf, schließt nach 30 s (beschleunigt) von selbst
                    page.wait_for_timeout(900)
                    n = page.evaluate(NOTE_JS)
                    ck(f"{tag} list auto-closes, read -> chip gone", not n["open"] and not n["shown"], str(n))

                    _data(page, "delta.unsaid", {"items": [ITEMS[1], {"id": "u4", "text": "Der Kalender-Sync läuft wieder.",
                                                                      "kind": "operator"}]})
                    page.wait_for_timeout(200)
                    n = page.evaluate(NOTE_JS)
                    ck(f"{tag} new item -> chip back", n["shown"] and n["n"] == "1", str(n))
                    _data(page, "delta.unsaid", {"items": [ITEMS[1]]})   # Server: u4 geklärt bzw. nachgesprochen
                    page.wait_for_timeout(200)
                    n = page.evaluate(NOTE_JS)
                    ck(f"{tag} settled by server -> chip gone", not n["shown"], str(n))
                    _data(page, "delta.unsaid", {"items": []})
                    n = page.evaluate(NOTE_JS)
                    ck(f"{tag} empty", not n["shown"], str(n))
                    ck(f"{tag} console", not errs, "; ".join(errs[:3]))
                    ctx.close()
            br.close()
    finally:
        srv.shutdown()
    print("GRÜN" if not fails else f"ROT: {len(fails)} Fehler")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
