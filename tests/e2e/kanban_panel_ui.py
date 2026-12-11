"""E2E (headless Chromium, gemockter LiveKit-Raum wie window_layout_ui.py): Konto-Kanban als Call-Panel (K4,
Produktentscheidung 23.10.2026; kanban-konto.md 18, kanban-schnittstellen.md 9, 10c).

320 und 390 (Touch, html.vh-phone) dunkel, 1280 dunkel und hell:
  gate      ohne delta.kanban kein Knopf/Tab; ein delta.kanban-Paket von einem Agenten (nicht vom Worker) wird
            verworfen (Negativkontrolle); erst das reset vom Worker bringt Knopf bzw. Tab (Positivkontrolle)
  full      Desktop: Knopf in der Kopfleiste, Klick öffnet das Panel groß (Standard Vollbild, vh-pan-max), Knopf an
  columns   Abschnitt "Entscheidungen" getrennt vorn, dann Beauftragt, In Arbeit, Fertig (Anzeige-Name aus 10c);
            Fertig grün (Theme-Grün, nicht die Stilfarbe), wartende Karte im Entscheidungsbereich, ungesehene
            Abschluss-Karte dort zusätzlich
  marks     verwaist (Markierung + rot), verworfen (gedimmt, durchgestrichen, unten), Punkte "1 von 2", ETA
  wording   Wortlaut aufklappen: aria-expanded, Zitat sichtbar; Verlauf aufklappen: Zeilen aus history, Hinweis
            auf gekürzten Verlauf (history_more), Punkte-Liste
  link      Abschluss-Karte-Verknüpfung an der Fertig-Karte; "Nummer 43 beantworten" öffnet die Entscheidungen
            und markiert die Frage
  slot      1280: Kanban im schmalen Slot (Groß Mitte, rechts): Spalten behalten 212 px, Zeile scrollt waagerecht,
            Karten einer Spalte senkrecht, kein Titel abgeschnitten
  phone     320/390 im Call (Layout B, mobile_pager_b.py): Tab Kanban in der Tab-Leiste, Spalten sind Seiten des
            Wisch-Pagers (scroll-snap), keine waagerechte Seiten-Scrollleiste
  xss       HTML in Titel und Wortlaut erscheint als Text (window.__xss leer)
  layout    0 Console-Errors, Screenshot je Viewport; Vollbild 1280 dunkel als Bildkarte, falls Ziel angegeben
Lauf: python tests/e2e/kanban_panel_ui.py [shot_dir] [karte.png]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

WORKER = "agent-AJ_test1"
XSS = '<img src=x onerror="window.__xss=1">'
STATES = [{"key": "beauftragt", "label": "Beauftragt", "group": "work"},
          {"key": "in_arbeit", "label": "In Arbeit", "group": "work"},
          {"key": "wartet", "label": "Wartet auf deine Entscheidung", "group": "decision"},
          {"key": "beendet", "label": "Fertig", "group": "final"}]


def _cards(now: float) -> list[dict]:
    def c(nr, title, state, **kw):
        base = {"nr": nr, "title": title, "state": state, "marks": [], "open_decisions": 0, "assignee": None, "picked": None,
                "eta": None, "last": None, "points": [], "source": None, "decisions": [], "proof": None, "closed": None,
                "done_card": None, "topic_key": f"t{nr}", "version": 1, "updated_at": now - nr * 10,
                "history": [{"at": now - 900, "by": "Delta", "kind": "delta_voice", "action": "created", "from": None,
                             "to": "beauftragt", "note": ""}], "history_more": 0}
        base.update(kw)
        return base
    dev2 = {"key": "dev-2", "label": "werkbank: tests", "kind": "agent"}
    exp = {"key": "export", "label": "werkbank: export", "kind": "agent"}
    long_t = ("Tests für den Rückruf-Plan schreiben und die Lücken beim Wochenende schließen, "
              "dabei auch die Feiertage in Nordrhein-Westfalen berücksichtigen.")
    out = [
        c(24, "Im Handymenü den Abstand unter dem letzten Punkt an die anderen Punkte angleichen.", "beauftragt",
          assignee={"key": "preis", "label": "werkbank: preisseite", "kind": "agent"}, marks=["neu"],
          source={"wording": "Und mach den Abstand im Handymenü unten gleich wie bei den anderen.", "at": now - 1200}),
        c(21, "Das Glossar um Fachbegriffe der Seefahrt ergänzen.", "beauftragt", topic_key="glossar seefahrt",
          assignee={"key": "doku", "label": "laptop: doku", "kind": "agent"}),
        c(26, "Das Glossar um Begriffe aus dem Funkverkehr ergänzen.", "beauftragt", topic_key="glossar seefahrt"),
        c(20, "Ein dunkles Logo in der Fußzeile testen.", "beauftragt", marks=["verworfen"]),
        c(17, long_t, "in_arbeit", assignee=dev2, eta="15:10",
          picked={"by_key": "dev-2", "by_label": "werkbank: tests", "at": now - 2400, "ack_via": "cli"},
          last={"text": "14 von 18 Tests grün, Wochenende fehlt noch.", "at": now - 300, "by_key": "dev-2", "by_label": "werkbank: tests"},
          points=[{"idx": 0, "text": "Rückruf an Werktagen", "done": True, "at": now - 900, "by": "dev-2",
                   "proof": {"kind": "pr", "value": "631", "at": now - 900, "by": "dev-2"}},
                  {"idx": 1, "text": "Wochenende und Feiertage", "done": False, "at": now - 900, "by": "dev-2"}],
          source={"wording": "Und schreib mir die Tests für den Rückruf, vor allem das Wochenende. " + XSS, "at": now - 3000},
          history=[{"at": now - 3000 + i * 60, "by": "werkbank: tests", "kind": "agent", "action": a, "from": f, "to": t, "note": n}
                   for i, (a, f, t, n) in enumerate([("created", None, "beauftragt", ""), ("picked", "beauftragt", "in_arbeit", ""),
                                                     ("point", "in_arbeit", "in_arbeit", "Rückruf an Werktagen"),
                                                     ("updated", "in_arbeit", "in_arbeit", "14 von 18 Tests grün")])],
          history_more=3),
        c(22, "Rechnungen als CSV exportieren, Spalten wie im Kostenlog.", "in_arbeit", assignee=exp, marks=["verwaist"],
          picked={"by_key": "export", "by_label": "werkbank: export", "at": now - 9000, "ack_via": "cli"}),
        c(23, "Darf die neue Begrüßungsmail an die drei Testkonten raus?", "wartet", open_decisions=1, assignee=dev2,
          decisions=[{"id": "d43", "number": 43, "card_type": "decision", "state": "open",
                      "question": "Darf die neue Begrüßungsmail an die drei Testkonten raus?"}]),
        c(16, "Der Theme-Schalter merkt sich die Wahl je Gerät.", "beendet",
          proof={"kind": "live", "value": "https://voicehook.ai/konto", "at": now - 600, "by": "werkbank: preisseite"},
          done_card={"decision_id": "d44", "number": 44, "state": "unseen"}),
        c(15, "Die Anleitung für die CLI auf Deutsch schreiben.", "beendet",
          proof={"kind": "pr", "value": "612", "at": now - 7000, "by": "laptop: doku"},
          closed={"at": now - 6000, "decision_id": "d40", "number": 40, "answered_by": "owner", "answered_via": "click",
                  "answered_by_label": "Inhaber"}),
        c(30, XSS + " Titel mit HTML.", "beauftragt"),
    ]
    out += [c(100 + i, f"Weitere Aufgabe {i} für die Spaltenhöhe.", "beauftragt") for i in range(6)]
    return out


def _kb(page, obj: dict, sender: str = WORKER) -> None:
    _data(page, "delta.kanban", obj, sender=sender)


GEO = """() => {
  const p = document.getElementById('vh-opp-kanban'), b = document.getElementById('btn-vh-kanban');
  const vis = (e) => !!e && !e.hidden && getComputedStyle(e).display !== 'none' && e.getBoundingClientRect().width > 0;
  const r = (e) => { const x = e.getBoundingClientRect(); return { l: x.left, t: x.top, r: x.right, b: x.bottom, w: x.width, h: x.height }; };
  const cols = [...p.querySelectorAll('.vh-kb-col')];
  const row = p.querySelector('.vh-kb');
  const titles = [...p.querySelectorAll('.vh-kb-t')];
  const clipped = titles.filter(t => t.scrollWidth > t.clientWidth + 1 || getComputedStyle(t).textOverflow === 'ellipsis').length;
  const fin = p.querySelector('.vh-kb-fin-col h3'), dech = p.querySelector('.vh-kb-dec-col h3');
  const lists = [...p.querySelectorAll('.vh-kb-list')].map(l => ({ col: l.dataset.col, sh: l.scrollHeight, ch: l.clientHeight, oy: getComputedStyle(l).overflowY }));
  return { btn: vis(b), btnOn: !!b && b.classList.contains('on'), pan: vis(p), max: p.classList.contains('vh-pan-max'),
    box: vis(p) ? r(p) : null, vw: innerWidth, vh: innerHeight,
    heads: cols.map(c => c.querySelector('h3').textContent),
    colW: cols.map(c => Math.round(c.getBoundingClientRect().width)),
    row: row ? { sw: row.scrollWidth, cw: row.clientWidth, ox: getComputedStyle(row).overflowX, snap: getComputedStyle(row).scrollSnapType } : null,
    lists, clipped, titles: titles.length,
    finColor: fin ? getComputedStyle(fin).color : '', accColor: getComputedStyle(document.body).getPropertyValue('--vh-pan-acc').trim(),
    okColor: (() => { const s = document.createElement('span'); s.style.color = 'var(--vh-kb-ok)'; document.body.appendChild(s); const c = getComputedStyle(s).color; s.remove(); return c; })(),
    decColor: dech ? getComputedStyle(dech).color : '',
    decCards: [...p.querySelectorAll('.vh-kb-dec-col .vh-kb-card')].map(e => e.dataset.nr || ('dc' + e.dataset.dc)),
    beauftragt: [...p.querySelectorAll('.vh-kb-col[data-col="beauftragt"] .vh-kb-card')].map(e => e.dataset.nr),
    cnt: (p.querySelector('.vh-kb-cnt') || {}).textContent || '',
    doc: document.documentElement.scrollWidth - innerWidth, xss: window.__xss || null }; }"""
CARD = """(nr) => { const c = document.querySelector('#vh-opp-kanban .vh-kb-card[data-nr="' + nr + '"]'); if (!c) return null;
  const cs = getComputedStyle(c);
  return { cls: c.className, marks: [...c.querySelectorAll('.vh-kb-mk')].map(e => e.textContent), text: c.textContent,
    imgs: c.querySelectorAll('img, script').length, border: cs.borderTopColor, op: +cs.opacity,
    deco: (() => { const t = c.querySelector('.vh-kb-t'); return t ? getComputedStyle(t).textDecorationLine : ''; })(),
    tg: [...c.querySelectorAll('.vh-kb-tg')].map(b => [b.textContent, b.getAttribute('aria-expanded')]),
    quote: (c.querySelector('.vh-kb-src .vh-kb-qt') || {}).textContent || null,
    hist: c.querySelectorAll('.vh-kb-hist li').length, hmore: !!c.querySelector('.vh-kb-hmore'),
    pts: c.querySelectorAll('.vh-kb-pts-l li').length, link: (c.querySelector('.vh-kb-link') || {}).textContent || null,
    whoStale: !!c.querySelector('.vh-kb-who.stale') }; }"""


def run(shot_dir: str | None, card_png: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:900]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme in ((320, 640, "dark"), (390, 844, "dark"), (1280, 800, "dark"), (1280, 800, "light")):
            tag, touch = f"{w}-{theme}", w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                      has_touch=touch, is_mobile=touch)
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-kb')) {{ sessionStorage.setItem('vhx-kb', '1'); localStorage.clear(); }}"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            page.on("response", lambda r, errors=errors: errors.append(f"404 {r.url}") if r.status == 404 else None)
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))

            def shot(name, page=page, tag=tag):
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"kanban-{tag}-{name}.png"))

            def press(sel, page=page, touch=touch):
                loc = page.locator(sel).first
                loc.scroll_into_view_if_needed()
                loc.tap() if touch else loc.click()
                page.wait_for_timeout(300)
            try:
                _setup(page, base)
                now = time.time()
                _dec(page, {"op": OP, "agent": "Claude Code", "options": [], "state": "open", "id": "d43", "n": 43,
                            "q": "Darf die neue Begrüßungsmail an die drei Testkonten raus?", "created": now - 60})
                if not touch:
                    page.mouse.move(2, 2)
                page.wait_for_timeout(600)
                # gate: ohne Paket kein Knopf; Paket vom Agenten (nicht Worker) wird verworfen
                tab = "() => { const t = document.getElementById('vhb-ti-kb'); return !!t && !t.hidden; }"
                g0 = page.evaluate(GEO)
                _kb(page, {"op": "reset", "cards": _cards(now), "states": STATES}, sender=OP)
                page.wait_for_timeout(1300)
                g1 = page.evaluate(GEO)
                t1 = page.evaluate(tab) if touch else False
                ck(f"{tag} gate: kein Knopf ohne Paket, Agent-Paket verworfen",
                   not g0["btn"] and not g1["btn"] and not t1 and not g1["pan"], json.dumps([g0["btn"], g1["btn"], t1]))
                # Gast (Server schickt ihm delta.kanban nie): keine Karte im DOM, Panel leer; die Karte eines Agenten-Pakets
                # (Fälschung) taucht nirgends auf. Positivkontrolle gleich darunter: nach dem Worker-Paket sieht der Inhaber sie.
                guest = page.evaluate("""() => { const p = document.getElementById('vh-opp-kanban');
                    return { cards: p.querySelectorAll('.vh-kb-card').length, leak: document.body.textContent.indexOf('Rückruf-Plan') >= 0 }; }""")
                ck(f"{tag} guest: Gast sieht keine Karte", guest["cards"] == 0 and not guest["leak"], json.dumps(guest))
                _kb(page, {"op": "reset", "cards": [], "states": STATES})
                for cd in _cards(now):
                    _kb(page, {"op": "upsert", "card": cd})
                page.wait_for_timeout(1300)
                g = page.evaluate(GEO)
                ck(f"{tag} gate: Worker-reset bringt Knopf bzw. Tab", page.evaluate(tab) if touch else g["btn"], json.dumps(g)[:300])
                if touch:
                    press("#vhb-tab-kb")
                else:
                    press("#btn-vh-kanban")
                    page.mouse.move(2, 2)
                page.wait_for_timeout(900)
                g = page.evaluate(GEO)
                if touch:
                    pg = page.evaluate("""() => { const p = document.getElementById('vhb-pager'), c = getComputedStyle(p);
                        const k = document.getElementById('vh-opp-kanban');
                        return { snap: c.scrollSnapType, sw: p.scrollWidth, cw: p.clientWidth, inPager: p.contains(k), idx: window.vhbState().idx }; }""")
                    ck(f"{tag} phone: Kanban im Wisch-Pager, Spalte 1 sichtbar", g["pan"] and pg["inPager"] and pg["idx"] == 1
                       and g["box"]["h"] >= 200, json.dumps([g["box"], pg]))
                    ck(f"{tag} phone: Spalten wischbar", pg["sw"] >= pg["cw"] * 5 and pg["snap"].startswith("x"), json.dumps(pg))
                else:
                    big = g["box"] and g["box"]["w"] >= min(1100, w - 40) - 2 and g["box"]["h"] >= h * 0.6
                    ck(f"{tag} full: Klick öffnet groß (Standard Vollbild)", g["pan"] and g["max"] and g["btnOn"] and big, json.dumps(g["box"]))
                    ck(f"{tag} full: vier Spalten nebeneinander ohne Scrollen", len(g["colW"]) == 4 and g["row"]["sw"] <= g["row"]["cw"] + 1,
                       json.dumps([g["colW"], g["row"]]))
                ck(f"{tag} columns: Reihenfolge", g["heads"] == ["Entscheidungen", "Beauftragt", "In Arbeit", "Fertig"], json.dumps(g["heads"]))
                ck(f"{tag} columns: Fertig grün aus dem Theme", g["finColor"] == g["okColor"] and g["finColor"] not in ("", "rgb(0, 0, 0)")
                   and g["finColor"] != g["decColor"], json.dumps([g["finColor"], g["okColor"], g["accColor"]]))
                # Entscheidungen im Kanban (kanban_decisions_ui.py): d43 steht im Board des Calls -> Karte 23 nicht doppelt,
                # Abschluss 16 (d44 nicht im Board) unter "aus früheren Calls"
                ck(f"{tag} columns: Abschluss-Karte im Entscheidungsbereich, Karte 23 nicht doppelt", g["decCards"] == ["dc16"], json.dumps(g["decCards"]))
                ck(f"{tag} columns: Zähler", g["cnt"] == f"{len(_cards(now))} Karten · 1 warten auf dich", g["cnt"])
                ck(f"{tag} columns: verworfen unten, Thema als Gruppe", g["beauftragt"][-1] == "20"
                   and page.locator("#vh-opp-kanban .vh-kb-col[data-col='beauftragt'] .vh-kb-grp .vh-kb-card").count() == 2, json.dumps(g["beauftragt"]))
                ck(f"{tag} layout: kein Titel abgeschnitten", g["clipped"] == 0 and g["titles"] >= 15, f"{g['clipped']} von {g['titles']}")
                c22, c20, c17 = page.evaluate(CARD, 22), page.evaluate(CARD, 20), page.evaluate(CARD, 17)
                ck(f"{tag} marks: verwaist", "verwaist" in c22["marks"] and c22["whoStale"] and "orph" in c22["cls"], json.dumps(c22)[:300])
                ck(f"{tag} marks: verworfen gedimmt", "verworfen" in c20["marks"] and c20["op"] < 0.7 and "line-through" in c20["deco"], json.dumps(c20)[:300])
                ck(f"{tag} marks: Punkte und ETA", "1 von 2" in c17["marks"] and "ETA 15:10" in c17["text"], json.dumps(c17)[:300])
                shot("1-open")
                own = page.evaluate("""() => ({ cards: document.querySelectorAll('#vh-opp-kanban .vh-kb-card').length,
                    seen: document.body.textContent.indexOf('Rückruf-Plan') >= 0 })""")
                ck(f"{tag} guest: Inhaber sieht die Karte (Positivkontrolle)", own["cards"] > 0 and own["seen"], json.dumps(own))
                # Wortlaut und Verlauf aufklappen
                press("#vh-opp-kanban .vh-kb-card[data-nr='17'] .vh-kb-tg[data-kbf='17:w']")
                press("#vh-opp-kanban .vh-kb-card[data-nr='17'] .vh-kb-tg[data-kbf='17:h']")
                c17 = page.evaluate(CARD, 17)
                ck(f"{tag} wording: Wortlaut aufgeklappt", c17["tg"][0][1] == "true" and c17["quote"] and "Wochenende" in c17["quote"]
                   and XSS in c17["quote"] and c17["imgs"] == 0, json.dumps(c17)[:400])
                ck(f"{tag} wording: Verlauf mit Punkten", c17["tg"][1][1] == "true" and c17["hist"] == 4 and c17["hmore"] and c17["pts"] == 2,
                   json.dumps(c17)[:400])
                c16 = page.evaluate(CARD, 16)
                ck(f"{tag} link: Abschluss-Karte an der Fertig-Karte", c16["link"] == "Abschluss-Karte Nummer 44 · noch nicht gesehen"
                   and "live: voicehook.ai/konto" in c16["text"], json.dumps(c16)[:300])
                ck(f"{tag} xss: HTML bleibt Text", page.evaluate(GEO)["xss"] is None and page.evaluate(CARD, 30)["imgs"] == 0, "")
                shot("2-expanded")
                if card_png and tag == "1280-dark":
                    page.screenshot(path=card_png, type="png")
                # Entscheidung 43 steht im Abschnitt Entscheidungen des Kanbans, kein eigenes Fenster (Produktentscheidung 06.11.)
                jump = page.evaluate("""() => { const p = document.getElementById('vh-opp-dec'), h = document.getElementById('vh-kb-dech');
                    return { dec: !!p && !p.hidden, inKb: !!h && !!h.querySelector('.vh-dec-it[data-id="d43"]') }; }""")
                ck(f"{tag} link: Entscheidung 43 im Abschnitt Entscheidungen, altes Fenster zu", jump["inKb"] and not jump["dec"], json.dumps(jump))
                shot("3-jump")
                if not touch:
                    # kleiner Slot: Groß Mitte, Kanban rechts in der schmalen Spalte
                    page.evaluate("""() => { window.vhPanSet('dec', 'bottom'); window.vhOppSet('dec', false); window.vhOppSet('kanban', true);
                        window.vhPanSet('kanban', 'bottom'); window.vhTiles.setPreset('bigmid'); window.vhTiles.assign('kanban', 'r'); }""")
                    page.mouse.move(2, 2)
                    page.wait_for_timeout(1200)
                    g = page.evaluate(GEO)
                    vert = [x for x in g["lists"] if x["col"] == "beauftragt"][0]
                    ck(f"{tag} slot: schmaler Slot, nicht groß", g["pan"] and not g["max"] and g["box"]["w"] <= 380, json.dumps(g["box"]))
                    ck(f"{tag} slot: Spalten 212 px, Zeile scrollt waagerecht", min(g["colW"]) >= 211 and g["row"]["sw"] > g["row"]["cw"]
                       and g["row"]["ox"] == "auto", json.dumps([g["colW"], g["row"]]))
                    ck(f"{tag} slot: Karten scrollen senkrecht", vert["oy"] == "auto" and vert["sh"] > vert["ch"], json.dumps(vert))
                    ck(f"{tag} slot: nichts abgeschnitten", g["clipped"] == 0 and g["box"]["r"] <= w and g["box"]["b"] <= h, json.dumps(g["box"]))
                    page.evaluate("() => { const r = document.querySelector('#vh-opp-kanban .vh-kb'); r.scrollLeft = r.scrollWidth; }")
                    page.wait_for_timeout(200)
                    shot("4-slot")
                    # Fensterknöpfe im Kopf wie bei allen Panels (Minimieren, Größe, Schließen; Kachel-Knopf entfernt, Produktentscheidung 28.10.)
                    ck(f"{tag} slot: Fensterknöpfe im Kopf", page.locator("#vh-opp-kanban .vh-opp-hd .vh-wc-min, #vh-opp-kanban .vh-opp-hd .vh-wc-size").count() == 2
                       and page.locator("#vh-opp-kanban .vh-opp-hd .vh-tile-btn").count() == 0, "")
                g = page.evaluate(GEO)
                ck(f"{tag} layout: keine waagerechte Seiten-Scrollleiste", g["doc"] <= 0, str(g["doc"]))
                errs = [e for e in errors if "favicon" not in e]
                ck(f"{tag} layout: 0 Console-Errors", not errs, json.dumps(errs)[:400])
            except Exception as e:  # noqa: BLE001
                ck(f"{tag} Ablauf", False, f"{type(e).__name__}: {e}")
                shot("error")
            ctx.close()
        browser.close()
    srv.shutdown()
    bad = [r for r in rows if not r[1]]
    for name, ok, detail in rows:
        print(("OK   " if ok else "FAIL ") + name + ("" if ok else "  " + detail))
    print(f"\n{len(rows) - len(bad)}/{len(rows)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None, sys.argv[2] if len(sys.argv) > 2 else None))
