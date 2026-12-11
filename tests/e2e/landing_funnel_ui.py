"""E2E (headless Chromium): Landing-Funnel (24.10.2026).

Je Viewport (390x844 Handy-Layout, 1280x800) und Browser-Sprache (de-DE, en-US), /api/* gemockt:
  hauptaktion   genau EINE Hauptaktion über dem Falz ("In 30 s mit deinem Agenten sprechen" /
                "Talk to your agent in 30 s"), Hinweis zum Setup darunter, "Mit Delta sprechen"
                nur noch als kleiner Link (kein Rahmen, kleiner als der Hauptknopf)
  sprache       de-DE: kein englischer Hero-/Dialogtext; en-US: kein deutscher; EN-Knopf schaltet um
  funnel        Klick Start -> 'start', Setup sichtbar -> 'setup_open', Text beim Klick kopiert ->
                'setup_auto', Kopieren-Knopf -> 'setup_copy', Delta-Link -> 'start_delta':
                je genau ein POST /api/funnel/event, ohne Raum, mit nur Stufe + utm_source
  modell        Modellname im Dialog == Server-Quelle (apps/agent/llm.py DEFAULT_MODEL über
                /api/billing/config); im ausgelieferten HTML steht kein Modellname
  versprechen   kein sichtbares "bald verfügbar" / "coming soon", wenn Google/GitHub/E-Mail laufen
  0 Console-Errors

Lauf: python3 tests/e2e/landing_funnel_ui.py          (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web python3 tests/e2e/landing_funnel_ui.py   (Positivkontrolle: main fällt durch)
Browser nur via: flock /tmp/vh-browser.lock python3 tests/e2e/landing_funnel_ui.py
Screenshots: VH_SHOTS=/verzeichnis (optional, jpg < 300 KB).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delta_button as D  # noqa: E402  (Server, Fake-LiveKit, Routen wie dort)
from playwright.sync_api import sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
LLM_SRC = (ROOT / "apps/agent/llm.py").read_text(encoding="utf-8")
MODEL = re.search(r'^DEFAULT_MODEL = "([^"]+)"', LLM_SRC, re.M).group(1)
SHOTS = os.environ.get("VH_SHOTS")

LABEL = {"de": "In 30 s mit deinem Agenten sprechen", "en": "Talk to your agent in 30 s"}
SUB = {"de": "Öffnet den Raum und kopiert das Setup für deine KI", "en": "Opens the room and copies the setup for your AI"}
WRONG_IN = {  # Schlüsseltexte der jeweils anderen Sprache (sichtbar oder in den Dialogen)
    "de": ["Talk to Delta", "Add your AI", "5 days of work", "Talk to your agent", "coming soon", "Choose your setup",
           "Continue with Google", "Top up"],
    "en": ["Mit Delta sprechen", "Deine KI hinzufügen", "Tage Arbeit", "bald verfügbar", "Wähle dein Setup",
           "Mit Google fortfahren", "Sprachmodell", "Aufladen", "Anmelden", "zurück", "Verbinden"],
}
API = {**D.API, "/api/invite-room": {"token": "t", "url": "wss://rtc.test", "room": D.SLUG, "identity": "host-x"},
       "/api/billing/config": {**D.API["/api/billing/config"], "llm_model": MODEL},
       "/api/auth/providers": {"google": True, "github": True, "email": True}}

fails: list[str] = []

_orig_get = D._H.do_GET


def _get(self):   # Sprachknopf wechselt für EN auf /en (Caddy liefert dort en.html)
    if self.path.split("?")[0] in ("/en", "/de"):
        self.path = "/en.html" if self.path.startswith("/en") else "/voice.html"
    return _orig_get(self)


D._H.do_GET = _get


def check(ok: bool, msg: str) -> None:
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)


GEO_JS = """() => { const r = (id) => { const e = document.getElementById(id); if (!e) return null;
    const b = e.getBoundingClientRect(), cs = getComputedStyle(e);
    const shown = !e.hidden && b.width > 0 && b.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
    return { shown, top: b.top, bottom: b.bottom, left: b.left, right: b.right, h: b.height,
             border: parseFloat(cs.borderTopWidth) || 0, fs: parseFloat(cs.fontSize), text: e.innerText, sub: (e.querySelector('.vh-sub') || {}).innerText, lbl: (e.querySelector('.lbl') || {}).innerText }; };
  return { vw: innerWidth, vh: innerHeight, call: r('btn-vh-call'), delta: r('btn-vh-delta') }; }"""


def mk(p, w: int, h: int, locale: str, base: str):
    ctx = p.new_context(viewport={"width": w, "height": h}, locale=locale)
    ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
    ctx.add_init_script(D.FAKE_LK)
    D._route(ctx, {"logged_in": False})

    def api(route):   # nach D._route registriert = zuerst gefragt; sonst weiter an dessen Mocks
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        if path in ("/api/invite-room", "/api/billing/config", "/api/auth/providers"):
            return route.fulfill(status=200, body=json.dumps(API[path]), content_type="application/json")
        return route.fallback()
    ctx.route("**/api/**", api)
    return ctx


def run_one(p, w: int, h: int, locale: str, base: str, tag_shots: bool) -> None:
    lg = locale[:2]
    tag = f"{w}x{h} {locale}"
    ctx = mk(p, w, h, locale, base)
    page = ctx.new_page()
    errs: list[str] = []
    events: list[dict] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.on("request", lambda r: events.append(json.loads(r.post_data or "{}"))
            if r.url.endswith("/api/funnel/event") and r.method == "POST" else None)
    page.goto(base + "/?utm_source=linkedin&utm_campaign=t1", wait_until="load")
    t0 = time.monotonic()
    while time.monotonic() - t0 < 6 and not D._visible(page):
        time.sleep(0.1)
    time.sleep(0.8)

    g = page.evaluate(GEO_JS)
    c, d = g["call"], g["delta"]
    check(bool(c and c["shown"]) and c["bottom"] <= g["vh"] and c["top"] >= 0, f"{tag}: Hauptknopf sichtbar über dem Falz")
    check(bool(c) and c["lbl"].strip() == LABEL[lg], f"{tag}: Hauptknopf = '{LABEL[lg]}' (ist: {c and c['lbl'].strip()!r})")
    sub = (c["sub"] or "").strip()
    check(sub == SUB[lg], f"{tag}: Setup-Hinweis im Hauptknopf sichtbar ({sub!r})")
    check(bool(d and d["shown"]) and d["border"] == 0 and d["h"] < c["h"] and d["fs"] <= 12.5,
          f"{tag}: Delta nur kleiner Link neben/unter dem Hauptknopf (Rahmen {d and d['border']}, h {d and d['h']} < {c and c['h']})")
    prominent = page.evaluate("""() => [...document.querySelectorAll('#vh-bottom-bar button')].filter(b => {
        const r = b.getBoundingClientRect(), cs = getComputedStyle(b);
        return r.width > 0 && r.height >= 36 && parseFloat(cs.borderTopWidth) > 0; }).map(b => b.id)""")
    check(prominent == ["btn-vh-call"], f"{tag}: genau eine Hauptaktion in der Leiste {prominent}")

    # Sprache: sichtbarer Text + Dialoge (textContent) enthalten nur die Browser-Sprache
    vis = page.evaluate("() => document.body.innerText")
    dlg = page.evaluate("() => ['vh-call-modal','vh-auth-modal'].map(i => (document.getElementById(i)||{}).textContent||'').join(' ')")
    blob = vis + " " + dlg
    bad = [t for t in WRONG_IN[lg] if t in blob]
    check(not bad, f"{tag}: kein Text der anderen Sprache {bad}")
    hero = page.evaluate("() => (document.querySelector('#vh-purpose h2, #vh-purpose .hd, #vh-purpose') || {}).innerText || ''")
    check(("5 Tage Arbeit in 2." if lg == "de" else "5 days of work in 2.") in hero, f"{tag}: Hero in Browser-Sprache")
    check(not re.search(r"bald verfügbar|coming soon", vis), f"{tag}: kein sichtbares 'bald verfügbar'")

    # Modell: Dialog == Quelle im Code, HTML ohne Modellname
    sel = page.evaluate("() => { const s = document.getElementById('vh-pick-model'); return [...s.options].map(o => [o.value, o.textContent]); }")
    ver = re.findall(r"\d+(?:[.-]\d+)*", MODEL)[0].replace("-", ".")
    fam = MODEL.split("-")[0].lower()
    check(len(sel) == 1 and sel[0][0] == MODEL and fam in sel[0][1].lower() and ver in sel[0][1],
          f"{tag}: Modell im Dialog == Server-Quelle {MODEL} ({sel})")
    html = urllib.request.urlopen(base + "/").read().decode("utf-8")
    check(not re.search(r"gemini-\d", html, re.I), f"{tag}: ausgeliefertes HTML ohne Modellname")

    if tag_shots and SHOTS:
        from PIL import Image
        im = Image.open(io.BytesIO(page.screenshot())).convert("RGB")
        out = Path(SHOTS) / f"funnel-nachher-{w}-{lg}.jpg"
        q = 80
        while True:
            im.save(out, "JPEG", quality=q)
            if out.stat().st_size < 290_000 or q < 30:
                break
            q -= 10

    # Funnel: Start -> start, setup_open, setup_auto; Kopieren -> setup_copy; je genau ein Event
    page.evaluate("() => document.getElementById('btn-vh-call').click()")
    page.wait_for_selector("#vh-invite-banner .vh-act-copy", state="attached", timeout=8000)
    time.sleep(0.5)
    page.evaluate("() => document.querySelector('#vh-invite-banner .vh-act-copy').click()")
    time.sleep(0.5)
    vis_copy = page.evaluate("() => { const b = document.querySelector('#vh-invite-banner .vh-act-copy'); const r = b.getBoundingClientRect();"
                             " return r.width > 0 && r.height > 0 && r.bottom <= innerHeight; }")
    check(vis_copy, f"{tag}: Kopieren-Knopf sichtbar im Setup-Banner")
    page.evaluate("() => document.querySelector('#vh-invite-banner .vh-act-copy').click()")   # zweiter Klick: kein zweites Event
    time.sleep(0.4)
    stages = [e.get("stage") for e in events if not e.get("room")]
    for st in ("start", "setup_open", "setup_auto", "setup_copy"):
        check(stages.count(st) == 1, f"{tag}: genau ein Event '{st}' (waren {stages.count(st)})")
    check(all(set(e) <= {"stage", "src"} and e.get("src") == "linkedin" for e in events if not e.get("room")),
          f"{tag}: Events nur Stufe + utm_source")
    check("start_delta" not in stages, f"{tag}: kein start_delta nach Hauptknopf")

    # Delta-Link in frischer Seite
    ev2: list[dict] = []
    ctx2 = mk(p, w, h, locale, base)
    p2 = ctx2.new_page()
    p2.on("request", lambda r: ev2.append(json.loads(r.post_data or "{}")) if r.url.endswith("/api/funnel/event") else None)
    p2.goto(base + "/", wait_until="load")
    t0 = time.monotonic()
    while time.monotonic() - t0 < 6 and not D._visible(p2):
        time.sleep(0.1)
    p2.evaluate("() => document.getElementById('btn-vh-delta').click()")
    t0 = time.monotonic()
    while time.monotonic() - t0 < 6 and not any(e.get("stage") == "start_delta" for e in ev2):
        time.sleep(0.1)
    check([e.get("stage") for e in ev2].count("start_delta") == 1, f"{tag}: Delta-Link sendet genau ein 'start_delta' ({[e.get('stage') for e in ev2]})")

    # EN-Knopf gewinnt über die Browser-Sprache
    ctx3 = mk(p, w, h, locale, base)
    p3 = ctx3.new_page()
    p3.goto(base + "/", wait_until="load")
    t0 = time.monotonic()
    while time.monotonic() - t0 < 6 and not D._visible(p3):
        time.sleep(0.1)
    before = p3.evaluate("() => document.querySelector('#btn-vh-call .lbl').innerText.trim()")
    p3.evaluate("() => document.getElementById('btn-vh-lang').click()")
    other_label = LABEL["en" if lg == "de" else "de"]
    with contextlib.suppress(Exception):
        p3.wait_for_function("(l) => { const b = document.querySelector('#btn-vh-call .lbl'); return b && b.innerText.trim() === l; }",
                             arg=other_label, timeout=10000)
    after = p3.evaluate("() => document.querySelector('#btn-vh-call .lbl').innerText.trim()")
    other = "en" if lg == "de" else "de"
    check(before == LABEL[lg] and after == LABEL[other], f"{tag}: Sprachknopf schaltet um ({before!r} -> {after!r})")

    check(not errs, f"{tag}: 0 Console-Errors {errs[:3]}")
    for c_ in (ctx, ctx2, ctx3):
        c_.close()


def main() -> int:
    srv, base = D._serve()
    with sync_playwright() as pw:
        br = pw.chromium.launch(args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
        for (w, h) in ((390, 844), (1280, 800)):
            for loc in ("de-DE", "en-US"):
                run_one(br, w, h, loc, base, True)
        br.close()
    srv.shutdown()
    print("\nFAILS:", len(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
