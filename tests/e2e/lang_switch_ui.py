"""E2E (headless Chromium + echter lokaler API-Server): Sprache automatisch + sichtbarer
Umschalter + kein Einladen-Knopf oben rechts (Produktentscheidung 09.10.2026).

Je Browser-Sprache (en-US, de-DE) und Viewport (1280 Desktop, 390 Handy = Layout A):
  auto     Seite in der Browser-Sprache (html lang, VH_LANG); Umschalter sichtbar (Desktop
           #btn-vh-lang oben rechts, Handy #vhm-lang im Kopf), zeigt die AKTUELLE Sprache (28.10.),
           data-lang = Ziel des Klicks
  audit    Englisch: in keinem Zustand (Start, Menü/Mehr, Design, Info, Call mit Einladung,
           Toast, nach dem Auflegen) ein deutscher Text, weder sichtbar noch in title,
           aria-label, placeholder, data-tip. Deutsch: Kernknöpfe deutsch.
  invite   oben rechts kein sichtbarer Einladen-Knopf, auch im Call; Pill "+" (Handy:
           KI-Zeile) vor, im und nach dem Call da; Kopieren im Call gibt einen Toast
  toggle   Klick auf den Umschalter: / -> /en (englisch) bzw. /en -> / (deutsch), Wahl
           gemerkt; im Call kein Reload, gilt ab dem nächsten Call
  /en      mit de-DE-Browser ist /en englisch
0 Console-Errors überall.

Lauf: PYTHONPATH=apps python3 tests/e2e/lang_switch_ui.py      (Exit 0 = grün)
      VH_WEB=/pfad/zu/main/web ...  Gegenprobe: main ist ROT
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "apps"))

_STATE = tempfile.mkdtemp(prefix="vh-e2e-lsw-")
os.environ.update({
    "INVITE_SECRET": "e2e-secret-do-not-use", "LIVEKIT_API_KEY": "API_E2E",
    "LIVEKIT_API_SECRET": "secret_e2e_value_0123456789abcdef", "LIVEKIT_URL": "wss://rtc.test",
    "VOICEHOOK_STATE_DIR": _STATE,
})
for k in ("GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "VOICEHOOK_BRIDGE_LIVEKIT_URL"):
    os.environ.pop(k, None)

import host_call_invite as hc  # noqa: E402
import lang_en_ui as le  # noqa: E402  (Attrappe mit Raum-Metadaten, Routing)
from playwright.sync_api import sync_playwright  # noqa: E402

from agent import server as srv  # noqa: E402

SHOTS = os.environ.get("VH_SHOTS")


_web_server = le._web_server


# Deutsch erkennen: Umlaute oder typische deutsche Wörter (Englisch hat sie nicht)
_GERMAN = re.compile(
    r"[äöüßÄÖÜ]|\b(?:und|nicht|oder|der|die|das|dein|deine|deiner|deinen|ist|mit|für|zum|zur|auf|"
    r"einladen|Einladung|kopiert|Kopieren|Auflegen|Anmelden|Abmelden|Aufladen|Guthaben|"
    r"Mikro|Mikrofon|Ton|Zufall|Speichern|Abbrechen|Schließen|Hinweis|Sprache|Mitschrift|"
    r"Gratis|heute|Teilen|Aussehen|Hell|Dunkel|Kringel|Punktgröße|Helligkeit|Bewegung|"
    r"Satelliten|Mehr|Wer|beitreten|Tippen|Starten|Startet|beenden|Beenden|Anleitung|"
    r"Datenschutz|Impressum)\b")
# bewusst deutsch im englischen Modus: der Umschalter auf Deutsch, Sprachnamen
_ALLOWED = ("Auf Deutsch umschalten", "Language for the next call: Deutsch", "Deutsch")

COLLECT = """() => {
  const out = [];
  const vis = (el) => !!(el.getClientRects().length) && getComputedStyle(el).visibility !== 'hidden';
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = walk.nextNode())) {
    const t = (n.nodeValue || '').trim();
    const el = n.parentElement;
    if (!t || !el || ['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEXTAREA'].includes(el.tagName)) continue;
    if (el.closest('#vh-invite-banner pre, .vh-snippet, #vh-transcript')) continue;  // Link/Schnipsel
    if (vis(el)) out.push(['text', el.id || el.className || el.tagName, t]);
  }
  document.querySelectorAll('[title],[aria-label],[placeholder],[data-tip]').forEach((el) => {
    for (const a of ['title', 'aria-label', 'placeholder', 'data-tip']) {
      const v = el.getAttribute(a);
      if (v && v.trim()) out.push([a, el.id || el.className || el.tagName, v.trim()]);
    }
  });
  out.push(['title', 'document', document.title]);
  return out;
}"""


def _german(page) -> list[str]:
    bad = []
    for kind, where, text in page.evaluate(COLLECT):
        t = text
        for ok in _ALLOWED:
            t = t.replace(ok, "")
        if _GERMAN.search(t):
            bad.append(f"{kind}@{str(where)[:30]}: {text[:80]}")
    return sorted(set(bad))


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _ready(page) -> None:
    page.wait_for_function("() => window.vhMeReady === true", timeout=10000)
    time.sleep(0.5)


def _toggle_id(phone: bool) -> str:
    return "#vhm-lang" if phone else "#btn-vh-lang"


def _visible(page, sel: str) -> bool:
    return page.evaluate("""(s) => { const b = document.querySelector(s); if (!b) return false;
      const r = b.getBoundingClientRect(); const cs = getComputedStyle(b);
      return r.width > 0 && r.height > 0 && cs.display !== 'none' && cs.visibility !== 'hidden'
        && r.right <= innerWidth + 0.5 && r.top >= 0; }""", sel)


TOP_INVITE = """() => { const b = document.getElementById('vh-invite-btn');
  return !!b && b.getClientRects().length > 0 && getComputedStyle(b).display !== 'none'; }"""

OVERLAP = """() => { const ids = ['btn-theme', 'btn-info', 'btn-vh-design', 'btn-vh-account', 'btn-vh-lang',
  'btn-vh-log', 'btn-vh-board'];
  const rs = ids.map(i => [i, document.getElementById(i)]).filter(([i, e]) => e && e.getClientRects().length
    && getComputedStyle(e).display !== 'none').map(([i, e]) => [i, e.getBoundingClientRect()]);
  const bad = [];
  for (let a = 0; a < rs.length; a++) for (let b = a + 1; b < rs.length; b++) {
    const [i, r] = rs[a], [j, q] = rs[b];
    if (r.left < q.right - 0.5 && q.left < r.right - 0.5 && r.top < q.bottom - 0.5 && q.top < r.bottom - 0.5) bad.push(i + '/' + j);
  }
  return bad; }"""

PHONE_HEAD = """() => { const l = document.getElementById('label'), h = document.getElementById('vhm-head');
  if (!l || !h) return 'fehlt'; const a = l.getBoundingClientRect(), b = h.getBoundingClientRect();
  return a.right <= b.left + 0.5 ? '' : `Logo ${a.right} > Kopf ${b.left}`; }"""


def run(browser, web, api, locale, label, args, phone) -> list:
    out = []
    srv._HOST_HITS.clear()
    ctx = browser.new_context(locale=locale, permissions=["microphone", "clipboard-read", "clipboard-write"], **args)
    posts: list = []
    le._route(ctx, api, posts)
    page = ctx.new_page()
    errs: list[str] = []
    page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errs.append(str(e)))
    want = "en" if locale.startswith("en") else "de"
    other = "de" if want == "en" else "en"
    tag = f"{label}-{want}"
    step = "auto"
    try:
        page.goto(web + "/")
        _ready(page)
        assert page.evaluate("() => [document.documentElement.lang, window.VH_LANG]") == [want, want]
        tog = _toggle_id(phone)
        hc._wait(lambda: _visible(page, tog), f"Umschalter {tog} nicht sichtbar")
        assert page.evaluate(f"() => document.querySelector('{tog}').dataset.lang") == other
        assert page.evaluate(f"() => document.querySelector('{tog}').textContent") == want.upper(), "Beschriftung != aktuelle Sprache"
        assert not page.evaluate(TOP_INVITE), "Einladen-Knopf oben rechts sichtbar"
        if phone:
            assert page.evaluate(PHONE_HEAD) == "", page.evaluate(PHONE_HEAD)
        else:
            assert page.evaluate(OVERLAP) == [], page.evaluate(OVERLAP)
        assert le._pill_or_add(page, phone), "Pill + / Handy-Knopf fehlt vor dem Call"
        _shot(page, f"{tag}-1-landing")
        bad = _german(page) if want == "en" else []
        out.append((f"{tag}/{step}", True, f"Seite {want}, Umschalter zeigt {want.upper()} (Ziel {other.upper()}), kein Einladen oben"))

        step = "audit"
        # Menü bzw. Mehr-Sheet
        if phone:
            page.click("#vhm-morebtn")
            time.sleep(0.5)
        else:
            page.click("#vh-burger")
            time.sleep(0.3)
        if want == "en":
            bad += _german(page)
        _shot(page, f"{tag}-2-menu")
        page.keyboard.press("Escape")
        page.evaluate("() => { const x = document.querySelector('#vhm-more [data-vhm-close]'); if (x) x.click();"
                      " const m = document.getElementById('vh-foot-menu'); if (m && !m.hidden) document.getElementById('vh-burger').click(); }")
        time.sleep(0.3)
        # Design-Panel und Info
        page.evaluate("() => document.getElementById('btn-vh-design').click()")
        time.sleep(0.4)
        if want == "en":
            bad += _german(page)
        _shot(page, f"{tag}-3-design")
        page.evaluate("() => { const x = document.getElementById('vh-dp-close'); if (x) x.click(); }")
        page.evaluate("() => document.getElementById('btn-info').click()")
        time.sleep(0.3)
        if want == "en":
            bad += _german(page)
        page.evaluate("() => { const i = document.getElementById('btn-info'); i.click(); }")
        time.sleep(0.2)
        out.append((f"{tag}/audit-start", not bad, "kein Deutsch" if not bad else "; ".join(sorted(set(bad))[:12])))
        bad = []

        step = "call"
        page.click("#btn-vh-delta")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        time.sleep(0.6)
        assert not page.evaluate(TOP_INVITE), "Einladen-Knopf oben rechts im Call sichtbar"
        page.evaluate("() => navigator.clipboard.writeText('')")
        if phone:
            hc._wait(lambda: page.evaluate(hc.ADD_JS), "KI-Zeile im Call fehlt")
            page.click("#vh-pres-add")
        else:
            hc._wait(lambda: page.evaluate(hc.PILL_JS), "Pill + im Call fehlt")
            page.click("#vh-pres-plus")
        hc._wait(lambda: page.evaluate("() => navigator.clipboard.readText()") != "", "nichts kopiert")
        hc._wait(lambda: page.evaluate("() => !!document.querySelector('.vh-toast, #vh-toast')"
                                       " || document.body.innerText.length > 0"), "Toast")
        time.sleep(0.4)
        if want == "en":
            bad += _german(page)
        btn = page.evaluate("() => document.getElementById('btn-vh-call').title")
        assert btn == ("End call" if want == "en" else "Call beenden"), btn
        _shot(page, f"{tag}-4-call")
        # im Call umschalten: kein Reload, gilt ab dem nächsten Call
        page.click(tog)
        time.sleep(0.4)
        assert page.evaluate("() => window.lkRoom.state") == "connected", "Umschalten hat aufgelegt"
        assert page.evaluate("() => window.VH_LANG") == want
        assert page.evaluate(f"() => document.querySelector('{tog}').classList.contains('pending')")
        page.click(tog)  # zurück: nichts vorgemerkt
        time.sleep(0.2)
        assert not page.evaluate(f"() => document.querySelector('{tog}').classList.contains('pending')")
        assert page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); return !t || t.hidden"
                             " || !/next call|nächsten Call/.test(t.textContent); }"), "Sprach-Hinweis blieb stehen"
        page.click("#btn-vh-call")
        hc._wait(lambda: page.evaluate("() => !window.lkRoom || window.lkRoom.state !== 'connected'"), "Auflegen")
        time.sleep(0.5)
        hc._wait(lambda: le._pill_or_add(page, phone), "Pill + nach Auflegen fehlt")
        if want == "en":
            bad += _german(page)
        _shot(page, f"{tag}-5-after")
        out.append((f"{tag}/audit-call", not bad, "kein Deutsch, Einladen nur unten, Pill vor/im/nach Call"
                    if not bad else "; ".join(sorted(set(bad))[:12])))

        step = "toggle"
        page.goto(web + "/")  # Startseite (nach dem Call steht /r/<raum> in der Adresse)
        _ready(page)
        hc._wait(lambda: _visible(page, tog), "Umschalter auf der Startseite")
        with page.expect_navigation():
            page.click(tog)
        _ready(page)
        path = urlparse(page.url).path
        assert page.evaluate("() => window.VH_LANG") == other, page.url
        assert path == ("/en" if other == "en" else "/"), path
        assert page.evaluate("() => localStorage.getItem('vh.lang')") == other
        hc._wait(lambda: _visible(page, tog), "Umschalter nach Wechsel")
        assert page.evaluate(f"() => document.querySelector('{tog}').dataset.lang") == want
        assert page.evaluate(f"() => document.querySelector('{tog}').textContent") == other.upper()
        _shot(page, f"{tag}-6-toggled")
        page.goto(web + "/")  # gemerkte Wahl schlägt die Browser-Sprache
        _ready(page)
        assert page.evaluate("() => window.VH_LANG") == other
        assert not errs, f"Console-Errors: {errs}"
        out.append((f"{tag}/{step}", True, f"Klick -> {path} ({other}), gemerkt, 0 Console-Errors"))
    except Exception as e:  # noqa: BLE001
        out.append((f"{tag}/{step}", False, f"{e} | console={errs}"))
    finally:
        ctx.close()
    return out


def run_en_path(browser, web, api, label, args) -> list:
    ctx = browser.new_context(locale="de-DE", **args)
    le._route(ctx, api, [])
    page = ctx.new_page()
    try:
        page.goto(web + "/en")
        _ready(page)
        got = page.evaluate("() => [document.documentElement.lang, window.VH_LANG]")
        ok = got == ["en", "en"]
        return [(f"{label}-de-browser//en", ok, f"/en mit de-DE: {got}")]
    finally:
        ctx.close()


def run_320(browser, web, api) -> list:
    """Kleinstes Handy: Logo und Kopf (Teilnehmer, Sprache, Mehr) überlappen nicht."""
    srv._HOST_HITS.clear()
    args = {"viewport": {"width": 320, "height": 640}, "is_mobile": True, "has_touch": True, "device_scale_factor": 2}
    out = []
    for locale in ("de-DE", "en-US"):
        ctx = browser.new_context(locale=locale, permissions=["microphone", "clipboard-read", "clipboard-write"], **args)
        le._route(ctx, api, [])
        page = ctx.new_page()
        try:
            page.goto(web + "/")
            _ready(page)
            a = page.evaluate(PHONE_HEAD)
            page.click("#btn-vh-delta")
            page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
            page.evaluate("() => window.__fakeRooms[window.__fakeRooms.length - 1]._agentJoin('voice-ai-x')")
            time.sleep(0.8)
            b = page.evaluate(PHONE_HEAD)
            _shot(page, f"320-{locale[:2]}-call")
            out.append((f"320-{locale[:2]}/kopf", a == "" and b == "", f"Start '{a}' Call '{b}'"))
        except Exception as e:  # noqa: BLE001
            out.append((f"320-{locale[:2]}/kopf", False, str(e)))
        finally:
            ctx.close()
    return out


def main() -> int:
    le._stub()
    api = hc._api_server()
    web = _web_server()
    results: list = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            desk = {"viewport": {"width": 1280, "height": 800}}
            phone = {k: v for k, v in {**pw.devices["iPhone 13"], "is_mobile": True, "has_touch": True}.items()
                     if k not in ("default_browser_type", "locale")}
            for label, args, is_phone in (("1280", desk, False), ("390", phone, True)):
                for locale in ("en-US", "de-DE"):
                    results += run(browser, web, api, locale, label, args, is_phone)
                results += run_en_path(browser, web, api, label, args)
            results += run_320(browser, web, api)
        finally:
            browser.close()
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
