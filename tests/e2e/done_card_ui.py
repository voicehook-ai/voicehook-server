"""E2E (headless Chromium, gemockter LiveKit-Raum wie decision_undo_ui.py): Kartentyp "Arbeit abgeschlossen"
(Produktentscheidung 23.10.2026: "eigener KARTENTYP, sichtbar anders gefärbt im Session-Theme, zeigt nur Abschluss + Kurzbericht
+ Beleg, keine Pflicht-Entscheidung, nur gesehen/abhaken, optional Rückfrage").

Zustand: Agent "Claude Code" mit einer offenen Frage (#1) und zwei Abschlussmeldungen (#2 mit Belegen und live,
#3 vom Helfer Produkt Review mit Rückfrage), dazu ein Beleg mit javascript:-Link und ein Label mit HTML.
Je Lauf (1280 dunkel/hell, 390 dunkel/hell, 320 dunkel; dazu 1280 dunkel in zwei weiteren Stilfarben):
  look      Karte #2 hat eigene Form: Kopf "Arbeit abgeschlossen", Titel, Kurzbericht, Belege, live; Rand links und
            Hintergrund in der Stilfarbe (--vh-pan-acc), eine normale Frage hat keinen Hintergrund
  theme     andere Stilfarbe -> Rand der Karte folgt (Session-Theme, keine festen Farben)
  count     Knopf-Zähler zählt nur die offene Frage (1), nie die Abschlussmeldungen
  safe      Links nur http(s) als <a rel=noopener>, javascript: als Text, HTML im Label als Text (kein <img>)
  seen      Klick "Gesehen" -> nach dem Countdown geht {id, verdict: seen} raus; Server-Stand gesehen -> Karte im
            Block "Beantwortet", ausgegraut, "gesehen"
  reply     Rückfrage beantworten (Enter) -> {id, verdict: seen, text} geht raus (an den Absender)
  panel     offene Frage entschieden, Abschlussmeldung noch ungesehen -> Panel bleibt sichtbar
  layout    Karte im Panel, kein horizontaler Scroll; 0 Console-Errors
Screenshots done-card-*.png in shot_dir.
Lauf: uv run --with playwright python tests/e2e/done_card_ui.py [shot_dir]   (Exit 0 = grün)
      Positivkontrolle: mit web/ von origin/main ROT (keine Karte .vh-dec-fin).
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from panel_max_ui import OP, _data, _dec  # noqa: E402

IT = "#vh-opp-dec .vh-dec-it[data-id='{}']"
SENT = "(id) => window._sent.filter(x => x.topic === 'delta.decide' && x.d.id === id).map(x => x.d)"
STYLE = """(sel) => { const e = document.querySelector(sel); if (!e) return null; const cs = getComputedStyle(e);
  const acc = getComputedStyle(document.querySelector('#vh-opp-dec')).getPropertyValue('--vh-pan-acc').trim();
  const p = document.createElement('i'); p.style.color = acc; document.body.appendChild(p);
  const accRgb = getComputedStyle(p).color; p.remove();
  const r = e.getBoundingClientRect(), pr = document.querySelector('#vh-opp-dec').getBoundingClientRect();
  return { bl: cs.borderLeftColor, blw: cs.borderLeftWidth, bg: cs.backgroundColor, acc: accRgb,
    inside: r.left >= pr.left - 0.5 && r.right <= pr.right + 0.5, w: r.width }; }"""
SEEN_TITLE = "Die Anmeldung der Produkt ist repariert und live."
ASK_TITLE = "Die Anleitung für neue Kunden ist neu geschrieben."


def _items(now: float) -> list[dict]:
    base = {"op": OP, "agent": "Claude Code", "options": []}
    return [
        {**base, "id": "d1", "n": 1, "q": "Soll ich die Datenbank heute Nacht aufräumen?", "state": "open", "created": now - 200},
        {**base, "id": "f2", "n": 2, "card_type": "done", "state": "unseen", "options": ["Gesehen"], "q": SEEN_TITLE,
         "summary": "Der Fehler beim Login mit Google ist behoben.\nAlle Tests laufen grün, der Fix ist ausgerollt.",
         "evidence": [{"label": "Pull Request mit dem Login-Fix", "url": "https://github.com/example/repo/pull/1"},
                      {"label": "412 Tests grün"},
                      {"label": "böser Link", "url": "javascript:alert(1)"},
                      {"label": "<img src=x onerror=window._xss=1>"}],
         "live": True, "created": now - 120},
        {**base, "id": "f3", "n": 3, "card_type": "done", "state": "unseen", "options": ["Gesehen"], "q": ASK_TITLE,
         "sender": "laptop-01: Produkt Review", "summary": "Drei Abschnitte ergänzt, Bilder aktualisiert.",
         "ask": "Soll ich die alte Seite löschen?", "created": now - 60},
    ]


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:600]))

    runs = [(1280, 800, "dark", None), (1280, 800, "light", None), (1280, 800, "dark", "#ff8a3d"),
            (1280, 800, "dark", "#6fdc8c"), (390, 844, "dark", None), (390, 844, "light", None), (320, 640, "dark", None)]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        accents: dict[str, str] = {}
        for w, h, theme, color in runs:
            tag = f"{w}-{theme}" + (f"-{color[1:]}" if color else "")
            phone = w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                      has_touch=phone, is_mobile=phone)
            ctx.add_init_script(f"try {{ if (!sessionStorage.getItem('vhx-dc')) {{ sessionStorage.setItem('vhx-dc', '1'); localStorage.clear(); }}"
                                f" localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            try:
                _start_call(page, base)
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                if color:   # andere Stilfarbe (wie ein anderer Style: vhApplySpeakerColorsToTranscript setzt sie)
                    page.evaluate(f"() => document.documentElement.style.setProperty('--vh-delta-color', '{color}')")
                page.evaluate("""() => { window._sent = []; window.lkRoom.localParticipant.publishData = async (d, o) => {
                  window._sent.push({ topic: o && o.topic, d: JSON.parse(new TextDecoder().decode(d)) }); }; }""")
                now = time.time()
                for it in _items(now):
                    _dec(page, it)
                page.evaluate("() => window.vhOppSet('dec', true)")
                page.mouse.move(2, 2)
                page.wait_for_timeout(1300)
                if not phone:   # Panel groß genug für den Screenshot, wie ein Nutzer es aufzieht
                    page.evaluate("() => { try { window.vhPanSet && window.vhPanSet('dec', 'bottom'); } catch (_) {} }")
                    page.wait_for_timeout(300)

                fin = page.evaluate(f"""() => {{ const b = document.querySelector("{IT.format('f2')}"); if (!b) return null;
                  return {{ cls: b.className, hd: (b.querySelector('.vh-dec-fin-hd') || {{}}).textContent || '',
                    t: (b.querySelector('.vh-dec-fin-t') || {{}}).textContent || '', s: [...b.querySelectorAll('.vh-dec-fin-s')].map(x => x.textContent),
                    live: !!b.querySelector('.vh-dec-live'), seen: (b.querySelector('.vh-dec-seen') || {{}}).textContent || '',
                    yesno: b.querySelectorAll('.vh-dec-th, .vh-dec-opt').length,
                    a: [...b.querySelectorAll('.vh-dec-ev a')].map(a => [a.textContent, a.getAttribute('href'), a.rel, a.target]),
                    li: [...b.querySelectorAll('.vh-dec-ev li')].map(x => x.textContent), img: b.querySelectorAll('img').length }}; }}""")
                ck(f"{tag} look: own card form", bool(fin) and "vh-dec-fin" in fin["cls"] and "Arbeit abgeschlossen" in fin["hd"]
                   and "#2" in fin["hd"] and fin["t"] == SEEN_TITLE and len(fin["s"]) == 2 and fin["live"]
                   and fin["seen"] == "Gesehen" and fin["yesno"] == 0, json.dumps(fin, ensure_ascii=False))
                ck(f"{tag} safe: links via DOM, http(s) only", bool(fin) and fin["a"] == [["Pull Request mit dem Login-Fix",
                   "https://github.com/example/repo/pull/1", "noopener noreferrer", "_blank"]] and fin["img"] == 0
                   and "böser Link" in fin["li"] and "<img src=x onerror=window._xss=1>" in fin["li"]
                   and not page.evaluate("() => !!window._xss"), json.dumps(fin and [fin["a"], fin["li"]], ensure_ascii=False))
                st_fin = page.evaluate(STYLE, IT.format("f2"))
                st_q = page.evaluate(STYLE, IT.format("d1"))
                ck(f"{tag} look: tinted in style colour", bool(st_fin and st_q) and st_fin["bl"] == st_fin["acc"]
                   and st_fin["blw"] == "3px" and st_fin["bg"] not in ("rgba(0, 0, 0, 0)", "transparent")
                   and st_q["bg"] in ("rgba(0, 0, 0, 0)", "transparent") and st_fin["inside"],
                   json.dumps([st_fin, st_q]))
                if st_fin:
                    accents[tag] = st_fin["acc"]
                n = page.evaluate("() => { const b = document.querySelector('#btn-vh-dec .vh-dec-n'); return b && !b.hidden ? b.textContent : null; }")
                ck(f"{tag} count: only open questions", n == "1" and page.evaluate("() => window.vhDecOpenN()") == 1, str(n))
                ask = page.evaluate(f"""() => {{ const b = document.querySelector("{IT.format('f3')}"); return b ? [
                  (b.querySelector('.vh-dec-fin-ask') || {{}}).textContent || '', !!b.querySelector('.vh-dec-own-in'),
                  (b.querySelector('.vh-dec-own-in') || {{}}).placeholder || ''] : null; }}""")
                ck(f"{tag} ask: reply field", bool(ask) and "Soll ich die alte Seite löschen?" in ask[0] and ask[1]
                   and ask[2] == "Antwort …", json.dumps(ask, ensure_ascii=False))
                hs = page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")
                ck(f"{tag} layout: no horizontal scroll", hs)
                if shot_dir:
                    page.locator("#vh-opp-dec").screenshot(path=str(Path(shot_dir) / f"done-card-{tag}.png"))
                    page.screenshot(path=str(Path(shot_dir) / f"done-card-page-{tag}.png"))

                # seen: Klick, Countdown, Paket
                page.click(IT.format("f2") + " .vh-dec-seen")
                page.wait_for_timeout(400)
                pend = page.evaluate(f"() => {{ const u = document.querySelector(\"{IT.format('f2')} .vh-dec-undo\"); return u ? u.textContent : null; }}")
                page.wait_for_timeout(5600)
                sent = page.evaluate(SENT, "f2")
                ck(f"{tag} seen: sends verdict seen after countdown", sent == [{"id": "f2", "verdict": "seen"}]
                   and bool(pend and "sendet in" in pend), json.dumps([pend, sent], ensure_ascii=False))
                me = page.evaluate("() => window.lkRoom.localParticipant.identity")
                _dec(page, {**_items(now)[1], "state": "decided", "verdict": "seen", "by": "Inhaber", "by_id": me, "at": time.time(),
                            "locked": True, "answered_by": "owner", "answered_via": "click"})
                # panel: offene Frage entschieden, f3 noch ungesehen -> Panel bleibt
                _dec(page, {**_items(now)[0], "state": "decided", "verdict": "yes", "by": "Inhaber", "by_id": me, "at": time.time(),
                            "locked": True})
                page.mouse.move(2, 2)
                page.wait_for_timeout(2600)
                vis = page.evaluate("() => { const p = document.getElementById('vh-opp-dec'); return !!p && !p.hidden; }")
                ck(f"{tag} panel: stays while a done card is unseen", vis and page.evaluate("() => window.vhDecOpenN()") == 0)
                still = page.evaluate(f"() => !!document.querySelector(\"{IT.format('f2')}.vh-dec-fin\")")
                page.click("#vh-opp-dec .vh-dec-done-hd")
                page.wait_for_timeout(300)
                done = page.evaluate(f"""() => {{ const b = document.querySelector("{IT.format('f2')}"); if (!b) return null;
                  return [b.className, (b.querySelector('.vh-dec-res') || {{}}).textContent || '', getComputedStyle(b).opacity,
                    !!b.querySelector('.vh-dec-editb')]; }}""")
                ck(f"{tag} seen: greyed in answered block", not still and bool(done) and "done" in done[0] and "vh-dec-fin" not in done[0]
                   and done[1].startswith("gesehen") and float(done[2]) < 0.9 and not done[3], json.dumps(done, ensure_ascii=False))
                if shot_dir:
                    page.locator("#vh-opp-dec").screenshot(path=str(Path(shot_dir) / f"done-card-seen-{tag}.png"))

                # reply: Rückfrage beantworten, Enter
                page.click(IT.format("f3") + " .vh-dec-own-in")
                page.keyboard.type("Ja, bitte löschen")
                page.keyboard.press("Enter")
                page.wait_for_timeout(5800)
                sent3 = page.evaluate(SENT, "f3")
                ck(f"{tag} reply: goes out with seen", sent3 == [{"id": "f3", "verdict": "seen", "text": "Ja, bitte löschen"}],
                   json.dumps(sent3, ensure_ascii=False))
                ck(f"{tag} console", not errors, str(errors[:5]))
            except Exception as e:  # noqa: BLE001
                if shot_dir:
                    page.screenshot(path=str(Path(shot_dir) / f"done-card-FAIL-{tag}.png"))
                ck(f"{tag} run", False, f"{e} | console={errors[:3]}")
            finally:
                ctx.close()
        a = [accents.get("1280-dark"), accents.get("1280-dark-ff8a3d"), accents.get("1280-dark-6fdc8c")]
        ck("theme: card follows the style colour", all(a) and len(set(a)) == 3, json.dumps(a))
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
