"""E2E (headless Chromium, gemockter LiveKit-Raum wie leitsterne_ui.py): Abschnitt "Gefiltert · n" im
Aktivitätslog (Topic delta.filtered von Remo #924, stille Caps Produktentscheidung 10.11.).

Je 1280x900 und 390x844, hell und dunkel:
  guest    ohne eigenes vh.owner=1: Paket vom Worker wird verworfen, kein Abschnitt
  forged   Paket von einem Agenten (nicht vom Worker) wird verworfen
  owner    Besitzer: Abschnitt mit Zähler, Standard zu; 1 Klick klappt auf; Uhrzeit, Grund-Label, Text
  unknown  unbekannter Grund steht als Rohwert da
  long     langer Satz gekürzt, Klick zeigt ihn ganz
  more     keine Obergrenze: "mehr anzeigen" lädt die nächste Portion
  console  0 Console-Errors
Lauf: python tests/e2e/delta_filtered_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve, _start_call  # noqa: E402
from per_session_sections_ui import _data  # noqa: E402

OP = "claude-devbox-eb67"
WORKER = "agent-AJ_test1"
LONG = "Ich habe die Datenbank geprüft und alle Einträge der letzten Woche mit dem Stand im Board verglichen, es fehlt nichts."

SEC_JS = """() => { const s = document.querySelector('#vh-opp-log .vh-filt'); if (!s) return null;
  const h = s.querySelector('.vh-opp-who'), r = s.getBoundingClientRect();
  return { head: h.textContent, exp: h.getAttribute('aria-expanded'), rows: [...s.querySelectorAll('li')].map(li => ({
    t: li.querySelector('.vh-opp-t').textContent, why: (li.querySelector('b') || {}).textContent || '',
    text: li.querySelector('.vh-opp-l').textContent })), more: (s.querySelector('.vh-opp-more') || {}).textContent || '',
    btn: !document.getElementById('btn-vh-log').hidden, l: r.left, r: r.right, vw: innerWidth,
    sw: document.documentElement.scrollWidth }; }"""


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:300]))
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{detail[:300]}]"))

    def shot(page, name: str) -> None:
        if shot_dir:
            page.mouse.move(2, 2)
            page.screenshot(path=str(Path(shot_dir) / f"gefiltert-{name}.png"))

    def filt(page, reason: str, text: str, at: float, sender: str = WORKER) -> None:
        _data(page, "delta.filtered", {"reason": reason, "text": text, "at": at}, sender=sender)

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
                if page.evaluate("() => document.body.classList.contains('theme-light')") != (theme == "light"):
                    page.evaluate("() => document.getElementById('btn-theme').click()")
                page.evaluate(f"() => window.lkRoom._opJoin('{OP}', 'Claude Code')")
                _data(page, "operator.alive", {"alive": True, "idle_s": 1}, sender=OP)
                _data(page, "operator.activity", {"lines": [time.strftime("%H:%M:%S") + " Bash: pytest gezielt"]}, sender=OP)
                page.evaluate("() => document.getElementById('btn-vh-log').click()")
                page.wait_for_timeout(500)
                now = time.time()

                filt(page, "dedupe", "Milan trägt die Daten ein.", now - 60)        # Gast: eigenes vh.owner fehlt
                page.wait_for_timeout(200)
                ck(f"{tag} guest: nichts sichtbar", page.evaluate(SEC_JS) is None)

                page.evaluate("() => { window.lkRoom.localParticipant.attributes['vh.owner'] = '1'; }")
                filt(page, "dedupe", "gefälscht", now, sender=OP)                   # vom Agenten, nicht vom Worker
                page.wait_for_timeout(200)
                ck(f"{tag} forged: Agent-Paket verworfen", page.evaluate(SEC_JS) is None)

                filt(page, "dedupe", "Milan trägt die Daten ein.", now - 120)
                filt(page, "ganz_neuer_grund", "Satz mit neuem Grund.", now - 60)
                filt(page, "invented:ticket", LONG + " Siehe https://example.invalid/x", now - 30)
                filt(page, "leak", "", now - 10)
                page.wait_for_timeout(300)
                s = page.evaluate(SEC_JS) or {}
                ck(f"{tag} owner: Zähler im Kopf, Standard zu", s.get("head", "").endswith("Gefiltert · 4") and s.get("exp") == "false"
                   and s.get("rows") == [], json.dumps(s, ensure_ascii=False))
                shot(page, f"{tag}-zu")
                page.evaluate("() => document.querySelector('#vh-opp-log .vh-filt .vh-opp-who').click()")
                page.wait_for_timeout(200)
                s = page.evaluate(SEC_JS) or {}
                whys = [r["why"] for r in s.get("rows", [])]
                ck(f"{tag} owner: 1 Klick auf, neueste oben", s.get("exp") == "true"
                   and whys == ["Prompt geschützt", "erfunden (ticket)", "ganz_neuer_grund", "Wiederholung"], json.dumps(s, ensure_ascii=False))
                ck(f"{tag} owner: Uhrzeit HH:MM", all(len(r["t"]) == 5 and r["t"][2] == ":" for r in s.get("rows", [])), json.dumps(s.get("rows"), ensure_ascii=False))
                ck(f"{tag} links: im Gefiltert-Abschnitt nie klickbar (Review #926)",
                   page.evaluate("() => document.querySelectorAll('#vh-opp-log .vh-filt a').length") == 0)
                ck(f"{tag} unknown: Rohwert sichtbar", "ganz_neuer_grund: Satz mit neuem Grund." in [r["text"] for r in s.get("rows", [])])
                lt = (s.get("rows") or [{}, {}])[1].get("text", "")
                ck(f"{tag} long: gekürzt", lt.endswith("…") and len(lt) < len(LONG), lt)
                ck(f"{tag} layout: im Fenster, keine waagerechte Scrollleiste", bool(s) and s["r"] <= s["vw"] + 0.5 and s["sw"] <= s["vw"], json.dumps(s))
                shot(page, f"{tag}-auf")
                page.evaluate("() => document.querySelector('#vh-opp-log .vh-filt .vh-filt-tx').click()")
                page.wait_for_timeout(200)
                s = page.evaluate(SEC_JS) or {}
                ck(f"{tag} long: Klick zeigt ganz", LONG in (s.get("rows") or [{}, {}])[1].get("text", ""), json.dumps(s, ensure_ascii=False))

                for i in range(8):
                    filt(page, "wait", f"Moment {i}.", now + i)
                page.wait_for_timeout(300)
                s = page.evaluate(SEC_JS) or {}
                ck(f"{tag} more: Portion + mehr anzeigen", len(s.get("rows", [])) == 5 and s.get("more") == "mehr anzeigen (7)", json.dumps(s, ensure_ascii=False))
                page.evaluate("() => document.querySelector('#vh-opp-log .vh-filt .vh-opp-more').click()")
                page.evaluate("() => document.querySelector('#vh-opp-log .vh-filt .vh-opp-more').click()")
                page.wait_for_timeout(200)
                s = page.evaluate(SEC_JS) or {}
                ck(f"{tag} more: alle 12 erreichbar", len(s.get("rows", [])) == 12 and s.get("more") == "", json.dumps(s.get("more")))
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
