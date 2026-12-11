"""E2E (headless Chromium, gemockter LiveKit-Raum): Sprach-Umschalter oben zeigt die AKTUELLE
Sprache und der Wechsel im Call sperrt die Eingabe mit Drehkreis (Produktentscheidung 28.10.2026).

Bug: "Ich habe auf 'de' gestellt, landete aber im Englisch-Modus". Der Knopf zeigte das ZIEL
(EN auf deutscher Seite), nicht den Zustand. Jetzt: Beschriftung = aktuelle Sprache, Tooltip = Ziel.

Je Viewport (1280, 390 Handy, 320, 1280 auf /en.html):
  label    Beschriftung = aktuelle Sprache (DE auf deutscher, EN auf englischer Seite), data-lang = Ziel
  call     Klick im Call -> delta.lang {lang: Ziel} NUR an den Worker, Beschriftung = neue Sprache,
           Overlay sichtbar mit Text in der ZIELSPRACHE, Mikrofon gesperrt, Knopf unter dem Overlay
  ready    Paket für die falsche Sprache gibt NICHT frei (Positivkontrolle); {lang: Ziel, ready:true}
           gibt frei: Overlay weg, Mikrofon wieder an
  timeout  keine Bestätigung -> nach 15 s frei, Hinweis, nie hängen
  nocall   außerhalb eines Calls kein Overlay
Keine horizontale Scrollbar, 0 Console-Errors. Screenshots lang-busy-*.png in shot_dir.
Lauf: uv run -q --with playwright python tests/e2e/lang_toggle_busy_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import FAKE_LK, _serve  # noqa: E402

WORKER = "agent-AJ_test1"
ROOM = "calm-ember-tide-XTWQ"
fails: list[str] = []

SENT = """() => { window.__sent = []; const lp = window.lkRoom.localParticipant;
  lp.publishData = async (data, opts) => { window.__sent.push({ topic: opts && opts.topic,
    dest: opts && opts.destinationIdentities, obj: JSON.parse(new TextDecoder().decode(data)) }); }; }"""
TOGGLE_ID = {"desk": "btn-vh-lang", "phone": "vhm-lang"}
TEXT = {"de": "Ich wechsle gerade die Sprache auf Deutsch…", "en": "Switching language to English…"}


def ck(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  {detail}" if detail and not ok else ""), flush=True)
    if not ok:
        fails.append(name)


def _route(page) -> None:
    def api(route):
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        if path == "/api/funnel/event":
            return route.fulfill(status=204, body="")
        body = {
            "/api/me": {"free": {"eur_left": 0.67, "eur_per_day": 0.3}, "balance_eur": None, "email_masked": None},
            "/api/free/remaining": {"enabled": True, "eur_left": 0.67, "eur_per_day": 0.3},
            "/api/host-call": {"token": "t", "url": "wss://rtc.test", "room": ROOM, "identity": "host-x"},
            "/api/live/status": {"available": False}, "/api/billing/config": {"normal": 1.0, "live": 2.0},
            "/api/voice/experimental": {"voices": []}, "/api/voices": {"groups": [], "default": {}}, "/api/version": {"server_commit": "unknown"},
        }.get(path)
        if body is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(status=200, body=json.dumps(body), content_type="application/json")
    page.route("**/api/**", api)
    page.route("**/livekit-client*", lambda r: r.fulfill(status=200, body=FAKE_LK, content_type="application/javascript"))


def _label(page, tid: str) -> dict:
    return page.evaluate("""(id) => { const b = document.getElementById(id); const r = b.getBoundingClientRect();
      return { t: b.textContent, cur: b.dataset.cur, to: b.dataset.lang, tip: b.title,
               vis: r.width > 0 && r.right <= innerWidth && r.left >= 0 }; }""", tid)


def _overlay(page) -> dict:
    return page.evaluate("""() => { const o = document.getElementById('vh-lang-busy');
      const r = o.getBoundingClientRect(); const cs = getComputedStyle(o);
      const t = o.querySelector('.vh-lang-busy-t'), sp = o.querySelector('.vh-lang-busy-spin');
      const sr = sp.getBoundingClientRect(), tr = t.getBoundingClientRect();
      return { shown: !o.hidden && cs.display !== 'none', text: t.textContent, tl: t.getAttribute('lang'),
               full: r.width >= innerWidth - 1 && r.height >= innerHeight - 1,
               spinOk: sr.width > 20 && sr.left >= 0 && sr.right <= innerWidth,
               textIn: tr.left >= 0 && tr.right <= innerWidth, anim: getComputedStyle(sp).animationName }; }""")


def run_case(br, base: str, name: str, kw: dict, locale: str, path: str, phone: bool, shot_dir: str | None) -> None:
    print(f"[{name}]")
    cur = "en" if path.endswith("en.html") else "de"
    other = "de" if cur == "en" else "en"
    tid = TOGGLE_ID["phone" if phone else "desk"]
    ctx = br.new_context(locale=locale, permissions=["microphone"], **kw)
    ctx.add_init_script("try { localStorage.setItem('vh-purpose-dismissed-v1', '1'); localStorage.removeItem('vh.lang'); } catch (_) {}")
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.on("response", lambda r: errs.append("404 " + r.url) if r.status == 404 else None)
    _route(page)
    page.goto(base + path)
    page.wait_for_timeout(1500)

    # label
    lab = _label(page, tid)
    ck(f"{name} label = current language", lab["t"] == cur.upper() and lab["cur"] == cur, str(lab))
    ck(f"{name} click target = other, tooltip names it", lab["to"] == other
       and ("English" if other == "en" else "Deutsch") in lab["tip"], str(lab))
    ck(f"{name} toggle visible", lab["vis"], str(lab))
    ck(f"{name} no overlay outside call", not _overlay(page)["shown"])
    if shot_dir:
        page.screenshot(path=str(Path(shot_dir) / f"lang-busy-{name}-1-label.png"))

    # Call
    if cur == "de":
        page.goto(base + f"/r/{ROOM}?go=1")
        page.wait_for_timeout(500)
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
    else:
        page.click("#btn-vh-delta")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    page.evaluate(SENT)
    # Raum-Sprache wie vom Server angelegt (host-call schreibt vh.lang in die Metadaten)
    page.evaluate(f"""() => {{ const r = window.lkRoom; r.metadata = JSON.stringify({{ 'vh.lang': '{cur}' }});
      r.emit('RoomMetadataChanged', r.metadata); }}""")
    page.evaluate(f"() => window.lkRoom._agentJoin('{WORKER}')")
    page.wait_for_timeout(500)
    ck(f"{name} call: mic on before", page.evaluate("() => window.lkRoom.micOn") is True)
    page.clock.install()

    page.click("#" + tid)
    page.wait_for_timeout(200)
    sent = [s for s in page.evaluate("() => window.__sent") if s["topic"] == "delta.lang"]
    ck(f"{name} call: delta.lang goes to worker with target language",
       len(sent) == 1 and sent[0]["obj"] == {"lang": other} and sent[0]["dest"] == [WORKER], str(sent))
    lab = _label(page, tid)
    ck(f"{name} call: label shows the new language at once", lab["t"] == other.upper(), str(lab))
    ov = _overlay(page)
    ck(f"{name} call: overlay shown, text in TARGET language", ov["shown"] and ov["text"] == TEXT[other]
       and ov["tl"] == other, str(ov))
    ck(f"{name} call: overlay full screen, spinner + text inside, spinner animates",
       ov["full"] and ov["spinOk"] and ov["textIn"] and ov["anim"] != "none", str(ov))
    ck(f"{name} call: mic locked", page.evaluate("() => window.lkRoom.micOn") is False
       and page.evaluate("() => document.getElementById('btn-mute').classList.contains('held')"))
    covered = page.evaluate("""(id) => { const b = document.getElementById(id), r = b.getBoundingClientRect();
      const e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return !!e && !!e.closest('#vh-lang-busy'); }""", tid)
    ck(f"{name} call: overlay swallows clicks (input locked)", covered)
    n = len(page.evaluate("() => window.__sent"))
    page.mouse.click(5, 5)
    ck(f"{name} call: no further packets while locked", len(page.evaluate("() => window.__sent")) == n)
    if shot_dir:
        page.screenshot(path=str(Path(shot_dir) / f"lang-busy-{name}-2-busy.png"))

    # ready: falsche Sprache gibt nicht frei (Positivkontrolle), richtige schon
    page.evaluate(f"() => window.lkRoom._data('{WORKER}', 'delta.lang', {{ lang: '{cur}', via: 'switch', ready: true }})")
    page.wait_for_timeout(150)
    ck(f"{name} ready: wrong language does not release", _overlay(page)["shown"])
    page.evaluate(f"() => window.lkRoom._data('{WORKER}', 'delta.lang', {{ lang: '{other}', via: 'switch' }})")
    page.wait_for_timeout(150)
    ck(f"{name} ready: packet without ready does not release", _overlay(page)["shown"])
    page.evaluate(f"""() => {{ window.lkRoom.metadata = JSON.stringify({{ 'vh.lang': '{other}' }});
      window.lkRoom.emit('RoomMetadataChanged', window.lkRoom.metadata); }}""")
    page.wait_for_timeout(150)
    ck(f"{name} ready: metadata change alone does not release", _overlay(page)["shown"])
    page.evaluate(f"() => window.lkRoom._data('{WORKER}', 'delta.lang', {{ lang: '{other}', via: 'switch', ready: true }})")
    page.wait_for_timeout(300)
    ck(f"{name} ready: overlay gone", not _overlay(page)["shown"])
    ck(f"{name} ready: mic back on", page.evaluate("() => window.lkRoom.micOn") is True
       and not page.evaluate("() => document.getElementById('btn-mute').classList.contains('held')"))
    lab = _label(page, tid)
    ck(f"{name} ready: label = new language", lab["t"] == other.upper() and lab["to"] == cur, str(lab))
    ck(f"{name} ready: page language follows", page.evaluate("() => window.VH_LANG") == other)
    if shot_dir:
        page.screenshot(path=str(Path(shot_dir) / f"lang-busy-{name}-3-ready.png"))

    # Zurück + Zeitüberschreitung: ohne Bestätigung nach 15 s frei (Uhr angehalten: deterministisch)
    page.clock.pause_at(page.evaluate("() => Date.now()") + 500)
    page.evaluate("(id) => document.getElementById(id).click()", tid)   # Uhr steht: kein rAF für page.click
    page.wait_for_timeout(150)
    ov = _overlay(page)
    ck(f"{name} timeout: overlay again, text for {cur}", ov["shown"] and ov["text"] == TEXT[cur], str(ov))
    page.clock.fast_forward(14000)
    page.wait_for_timeout(100)
    ck(f"{name} timeout: still locked after 14 s", _overlay(page)["shown"])
    page.clock.fast_forward(1500)
    page.wait_for_timeout(300)
    ck(f"{name} timeout: released after 15 s", not _overlay(page)["shown"])
    ck(f"{name} timeout: mic back on", page.evaluate("() => window.lkRoom.micOn") is True
       and not page.evaluate("() => document.getElementById('btn-mute').classList.contains('held')"))
    ck(f"{name} timeout: short notice shown", page.evaluate(
        "() => { const t = document.getElementById('vh-tuo-toast'); return !!t && !t.hidden && t.textContent.length > 5; }"))
    if shot_dir:
        page.screenshot(path=str(Path(shot_dir) / f"lang-busy-{name}-4-timeout.png"))

    ck(f"{name} no h-scroll", page.evaluate("() => document.documentElement.scrollWidth <= innerWidth"))
    ck(f"{name} console", not errs, "; ".join(errs[:3]))
    ctx.close()


def main() -> int:
    shot_dir = sys.argv[1] if len(sys.argv) > 1 else None
    only = sys.argv[2] if len(sys.argv) > 2 else ""   # Fall allein laufen lassen (Fehlersuche)
    if shot_dir:
        Path(shot_dir).mkdir(parents=True, exist_ok=True)
    srv, base = _serve()
    ph = {"is_mobile": True, "has_touch": True}
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            try:
                cases = [
                    ("1280", {"viewport": {"width": 1280, "height": 800}}, "de-DE", "/", False),
                    ("390", {"viewport": {"width": 390, "height": 844}, "screen": {"width": 390, "height": 844}, **ph}, "de-DE", "/", True),
                    ("320", {"viewport": {"width": 320, "height": 640}, "screen": {"width": 320, "height": 640}, **ph}, "de-DE", "/", True),
                    ("1280-en", {"viewport": {"width": 1280, "height": 800}}, "en-US", "/en.html", False),
                    ("390-en", {"viewport": {"width": 390, "height": 844}, "screen": {"width": 390, "height": 844}, **ph}, "en-US", "/en.html", True),
                ]
                for name, kw, loc, path, phone in cases:
                    if not only or only == name:
                        run_case(br, base, name, kw, loc, path, phone, shot_dir)
            finally:
                br.close()
    finally:
        srv.shutdown()
    print(f"{'OK' if not fails else 'FAILED'}: {len(fails)} failed check(s)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
