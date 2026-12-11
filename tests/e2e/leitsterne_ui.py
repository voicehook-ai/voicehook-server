"""E2E (headless Chromium, gemockter LiveKit-Raum wie ziele_web_ui.py): Leitsterne als schmale Lese-Leiste
(goals.js renderLeit, Produktentscheidung 10.11.), auch in der alten Oberfläche (Beta aus).

Je 1280x900 und 390x844, hell und dunkel:
  none     ohne delta.leitsterne keine Leiste
  forged   delta.leitsterne von einem Agenten (nicht vom Worker) wird verworfen (Negativkontrolle)
  guest    Paket für Gäste (nur nr, title): Leiste mit Titeln, kein Pin-Knopf, kein Fertig-Kriterium
  owner    Paket für den Inhaber (source, done_when, pinned): Pin-Knopf je Leitstern, Fertig-Kriterium als Tooltip
  pin      Klick auf den Pin sendet delta.goals {op: update, nr, pinned} an den Worker
  limit    höchstens 3 Leitsterne, HTML im Titel bleibt Text (window.__xss leer)
  layout   Leiste unter der Kopfzeile, innerhalb des Fensters, keine waagerechte Scrollleiste der Seite
  beta     Beta an + delta.goals: Ziel-Leiste der Neuen Oberfläche statt Lese-Leiste (keine doppelte Anzeige)
  console  0 Console-Errors
Lauf: python tests/e2e/leitsterne_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from per_session_sections_ui import _data as _data0  # noqa: E402

OP = "claude-devbox-eb67"
WORKER = "agent-AJ_test1"
XSS = '<img src=x onerror="window.__xss=1">'
OWNER_ROWS = [
    {"nr": 2, "title": "Preisseite live", "done_when": "Seite antwortet 200, Test grün", "source": "room", "pinned": False},
    {"nr": 5, "title": "Produkt-Kunden ohne Lücke versorgt", "done_when": "QA um 12 Uhr ohne rote Punkte",
     "source": "pinned", "pinned": True},
    {"nr": 7, "title": XSS + " Titel mit HTML", "done_when": "", "source": "pinned", "pinned": True},
    {"nr": 9, "title": "Vierter fällt weg", "done_when": "", "source": "pinned", "pinned": True},
]
GUEST_ROWS = [{"nr": g["nr"], "title": g["title"]} for g in OWNER_ROWS[:2]]

BAR_JS = """() => { const b = document.getElementById('vh-leit'); if (!b) return null;
  const r = b.getBoundingClientRect(), chips = [...b.querySelectorAll('.vh-leit-i')];
  const hd = document.querySelector('header, .vh-hdr, #vh-head, .top, #topbar');
  return { l: r.left, t: r.top, r: r.right, b: r.bottom, vw: innerWidth, sw: document.documentElement.scrollWidth,
    chips: chips.map(c => c.dataset.goal), texts: chips.map(c => c.querySelector('.vh-gct').textContent),
    tips: chips.map(c => c.title || ''), pins: b.querySelectorAll('.vh-leit-pin').length,
    pressed: [...b.querySelectorAll('.vh-leit-pin')].map(p => p.getAttribute('aria-pressed')),
    ttl: (b.querySelector('.vh-leit-ttl') || {}).textContent || '',
    chipBox: chips.map(c => { const x = c.getBoundingClientRect(); return [Math.round(x.left), Math.round(x.right), Math.round(x.height)]; }),
    xss: !!window.__xss, hdB: hd ? hd.getBoundingClientRect().bottom : null,
    over: [...document.querySelectorAll('.vh-opp-pan, #vh-focus-pick, #vh-ss-abox')].filter(p => p !== b && !p.hidden
      && getComputedStyle(p).display !== 'none').map(p => [p.id, p.getBoundingClientRect()]).filter(([id, x]) => x.width > 2
      && chips.some(c => { const y = c.getBoundingClientRect(); return y.left < x.right - 1 && y.right > x.left + 1 && y.top < x.bottom - 1 && y.bottom > x.top + 1
        && y.right <= r.right + 1; })).map(([id]) => id) }; }"""


def _data(page, topic: str, obj: dict, sender: str = OP) -> None:
    _data0(page, topic, obj, sender=sender)


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:300]))
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{detail[:300]}]"))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.mouse.move(2, 2)
            page.screenshot(path=str(Path(shot_dir) / f"leitsterne-{name}.png"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h, theme in ((1280, 900, "dark"), (1280, 900, "light"), (390, 844, "dark"), (390, 844, "light")):
            tag = f"{w}-{theme}"
            phone = w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h},
                                      has_touch=phone, is_mobile=phone)
            ctx.add_init_script(f"try {{ localStorage.setItem('vh-theme-v1', '{theme}'); "
                                f"localStorage.setItem('vh-beta-ui-v1', '0'); }} catch (_) {{}}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" and "404" not in m.text else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps({"server_commit": "e2e"})))
            try:
                _start_call(page, base)
                want_light = theme == "light"
                if page.evaluate("() => document.body.classList.contains('theme-light')") != want_light:
                    page.evaluate("() => document.getElementById('btn-theme').click()")
                ck(f"{tag} theme: {theme}", page.evaluate("() => document.body.classList.contains('theme-light')") == want_light)
                page.evaluate("""() => { window.__sent = []; window.lkRoom.localParticipant.publishData = (data, opts) => {
                    try { window.__sent.push({ t: opts && opts.topic, b: new TextDecoder().decode(data), d: opts && opts.destinationIdentities }); } catch (e) {} }; }""")
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1})
                _data(page, "operator.status", {"doing": "Baut die Leitsterne", "open": ["Tests"], "done": ["Spec gelesen"]})
                page.wait_for_timeout(800)

                ck(f"{tag} none: ohne Paket keine Leiste", page.evaluate(BAR_JS) is None)
                _data(page, "delta.leitsterne", {"goals": OWNER_ROWS}, sender=OP)          # gefälscht: vom Agenten
                page.wait_for_timeout(200)
                ck(f"{tag} forged: Paket eines Agenten verworfen", page.evaluate(BAR_JS) is None)

                _data(page, "delta.leitsterne", {"goals": GUEST_ROWS}, sender=WORKER)    # Gast-Stand
                page.wait_for_timeout(300)
                g = page.evaluate(BAR_JS) or {}
                ck(f"{tag} guest: Titel sichtbar", g.get("chips") == ["2", "5"] and g.get("texts", [None])[0] == "Preisseite live", json.dumps(g, ensure_ascii=False))
                ck(f"{tag} guest: kein Pin, kein Fertig-Kriterium", g.get("pins") == 0 and g.get("tips") == ["", ""], json.dumps(g, ensure_ascii=False))
                shot(page, f"{tag}-gast")

                _data(page, "delta.leitsterne", {"goals": OWNER_ROWS}, sender=WORKER)    # Inhaber-Stand
                page.wait_for_timeout(300)
                o = page.evaluate(BAR_JS) or {}
                ck(f"{tag} limit: höchstens 3", o.get("chips") == ["2", "5", "7"], json.dumps(o.get("chips")))
                ck(f"{tag} limit: HTML bleibt Text", not o.get("xss") and XSS in (o.get("texts") or ["", "", ""])[2], json.dumps(o.get("texts"), ensure_ascii=False))
                ck(f"{tag} owner: Pin je Leitstern, Stand", o.get("pins") == 3 and o.get("pressed") == ["false", "true", "true"], json.dumps(o))
                ck(f"{tag} owner: Fertig-Kriterium als Tooltip", "Seite antwortet 200" in (o.get("tips") or [""])[0], json.dumps(o.get("tips"), ensure_ascii=False))
                ck(f"{tag} owner: Überschrift Leitsterne", o.get("ttl") == "Leitsterne", o.get("ttl", ""))
                inside = o and o["l"] >= 0 and o["r"] <= o["vw"] + 0.5 and o["sw"] <= o["vw"]
                ck(f"{tag} layout: im Fenster, keine waagerechte Scrollleiste", bool(inside), json.dumps(o))
                ck(f"{tag} layout: unter der Kopfzeile", bool(o) and o["t"] >= 40 and o["t"] < 140, json.dumps(o))
                ck(f"{tag} layout: verdeckt kein Panel und nicht 'Alle Projekte'", bool(o) and o["over"] == [], json.dumps(o.get("over")))
                ck(f"{tag} layout: Chips sind schmal (eine Zeile)", bool(o) and all(c[2] <= 34 for c in o["chipBox"]), json.dumps(o.get("chipBox")))
                shot(page, f"{tag}-inhaber")

                page.evaluate("() => document.querySelector('#vh-leit .vh-leit-pin').click()")
                page.wait_for_timeout(200)
                sent = page.evaluate("() => (window.__sent || []).filter(x => x.t === 'delta.goals').map(x => ({ b: JSON.parse(x.b), d: x.d }))")
                ok = bool(sent) and sent[-1]["b"].get("op") == "update" and sent[-1]["b"].get("nr") == 2 \
                    and sent[-1]["b"].get("pinned") is True and sent[-1]["d"] == [WORKER]
                ck(f"{tag} pin: delta.goals update an den Worker", ok, json.dumps(sent, ensure_ascii=False))
                ck(f"{tag} pin: Knopf zeigt angepinnt", (page.evaluate(BAR_JS) or {}).get("pressed", [None])[0] == "true")

                page.evaluate("() => { localStorage.setItem('vh-beta-ui-v1', '1'); window.vhGoals.sync(); }")
                _data(page, "delta.goals", {"op": "reset", "goals": [{"nr": 2, "title": "Preisseite live", "state": "offen"}]}, sender=WORKER)
                page.wait_for_timeout(400)
                beta = page.evaluate("() => ({ bar: !!document.getElementById('vh-leit'), rail: !!(document.getElementById('vh-goal-rail') || document.getElementById('vh-goal-chips')) })")
                ck(f"{tag} beta: Ziel-Leiste statt Lese-Leiste", not beta["bar"] and beta["rail"], json.dumps(beta))
                page.evaluate("() => { localStorage.setItem('vh-beta-ui-v1', '0'); window.vhGoals.sync(); }")
                page.wait_for_timeout(300)
                ck(f"{tag} beta: aus = Lese-Leiste zurück", page.evaluate(BAR_JS) is not None)
                ck(f"{tag} console: 0 Errors", not errors, " | ".join(errors))
            except Exception as e:  # noqa: BLE001
                ck(f"{tag} run", False, repr(e))
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    bad = [r for r in rows if not r[1]]
    print(f"\n{len(rows) - len(bad)}/{len(rows)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else None))
