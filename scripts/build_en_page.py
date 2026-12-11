#!/usr/bin/env python3
"""Erzeugt web/en.html (englische Startseite unter /en) aus web/voice.html.

Warum: Link-Vorschau-Crawler (LinkedIn, Slack, X, Show HN, Product Hunt) führen kein JS
aus und lesen nur die Tags im ausgelieferten HTML. voice.html trägt die deutschen Tags,
/en braucht feste englische. Keine handgepflegte Kopie: dieses Skript ersetzt nur
  1. den Block zwischen <!-- vh-meta:start --> und <!-- vh-meta:end --> (Titel, Meta, OG,
     Twitter, hreflang, canonical, JSON-LD) und html lang,
  2. die Start-Sprache: Englisch wie ?lang=en (ein ?lang= im Link gilt weiter),
  3. die Sprachwahl "Deutsch" außerhalb eines Calls führt nach / statt /en neu zu laden.
Alles andere ist byte-gleich. apps/agent/tests/test_en_page.py schlägt fehl, wenn
web/en.html nicht dem Ergebnis entspricht.

Lauf:  python3 scripts/build_en_page.py            web/en.html neu schreiben
       python3 scripts/build_en_page.py --check    Exit 1 bei Drift
       python3 scripts/build_en_page.py --og-image [--lang de|en|both]
                web/img/og-en.png (/en.html) bzw. web/img/og.png (/voice.html, deutsch)
                neu aufnehmen, Standard both (1200x630 Screenshot, dunkel;
                 braucht playwright + Chromium, nicht in CI)
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "web" / "voice.html"
OUT = ROOT / "web" / "en.html"
OG_EN = ROOT / "web" / "img" / "og-en.png"
OG_DE = ROOT / "web" / "img" / "og.png"

DESC = "One place for all your coding agents: status, tasks, open decisions. You answer by voice."
TITLE = "voicehook: one board for all your coding agents"
IMG = "https://voicehook.ai/img/og-en.png"
ALT = "voicehook: a glowing ring that pulses as you speak. Buttons: Talk to Delta, Add your AI"

# JSON-LD der EN-Seite (agent#18): wie voice.html, Text englisch, url /en.
LD_EN = ('{"@context":"https://schema.org","@type":"WebApplication","name":"voicehook.ai",'
         '"url":"https://voicehook.ai/en","description":"' + DESC + '",'
         '"applicationCategory":"CommunicationApplication","operatingSystem":"Web","inLanguage":"en",'
         '"offers":{"@type":"Offer","price":"0","priceCurrency":"EUR",'
         '"description":"Free minutes every day, then prepaid credit from 10 EUR, no subscription."}}')

META_EN = f"""<!-- vh-meta:start  GENERIERT von scripts/build_en_page.py aus web/voice.html, nicht von Hand ändern -->
<title>voicehook · One board for all your coding agents</title>
<meta name="description" content="{DESC}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="voicehook">
<meta property="og:title" content="{TITLE}">
<meta property="og:description" content="{DESC}">
<meta property="og:url" content="https://voicehook.ai/en">
<meta property="og:image" content="{IMG}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="{ALT}">
<meta property="og:locale" content="en_US">
<meta property="og:locale:alternate" content="de_DE">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{TITLE}">
<meta name="twitter:description" content="{DESC}">
<meta name="twitter:image" content="{IMG}">
<link rel="alternate" hreflang="de" href="https://voicehook.ai/">
<link rel="alternate" hreflang="en" href="https://voicehook.ai/en">
<link rel="alternate" hreflang="x-default" href="https://voicehook.ai/">
<link rel="canonical" href="https://voicehook.ai/en">
<script type="application/ld+json">{LD_EN}</script>
"""

DE_SWITCH = """<script>
/* /en: Sprachwahl "Deutsch" außerhalb eines Calls geht auf die deutsche Startseite. */
document.addEventListener('click', function (e) {
  var b = e.target && e.target.closest && e.target.closest('#vh-foot-lang [data-lang="de"]');
  if (!b || (window.lkRoom && window.lkRoom.state === 'connected')) return;
  e.stopPropagation(); e.preventDefault();
  try { localStorage.setItem('vh.lang', 'de'); } catch (_) {}
  var u = new URL(location.href); u.searchParams.delete('lang');
  location.href = '/' + u.search + u.hash;
}, true);
</script>
<!-- vh-meta:end -->
"""

LANG_ANCHOR = "  try { var q = norm(new URLSearchParams(location.search).get('lang')); if (q) lang = q; } catch (_) {}\n"
LANG_EN = "  lang = 'en';  // /en (web/en.html): Englisch wie ?lang=en\n"


def _one(s: str, needle: str) -> int:
    n = s.count(needle)
    if n != 1:
        raise SystemExit(f"build_en_page: Anker {needle[:60]!r} {n}x in voice.html (erwartet 1)")
    return s.index(needle)


def build(src: str) -> str:
    a = _one(src, "<!-- vh-meta:start")
    end = "<!-- vh-meta:end -->\n"
    b = _one(src, end) + len(end)
    out = src[:a] + META_EN + DE_SWITCH + src[b:]
    _one(out, '<html lang="de">')
    out = out.replace('<html lang="de">', '<html lang="en">')
    i = _one(out, LANG_ANCHOR)
    return out[:i] + LANG_EN + out[i:]


def og_image(langs: tuple[str, ...] = ("de", "en")) -> None:
    import functools
    import http.server
    import threading

    from playwright.sync_api import sync_playwright

    h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT / "web"))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            for lang in langs:
                page, out, loc = ("en.html", OG_EN, "en-US") if lang == "en" else ("voice.html", OG_DE, "de-DE")
                ctx = b.new_context(viewport={"width": 1200, "height": 630}, locale=loc)
                ctx.add_init_script(f"try {{ localStorage.setItem('vh.lang', '{lang}'); }} catch (_) {{}}")
                pg = ctx.new_page()
                pg.goto(f"http://127.0.0.1:{srv.server_port}/{page}", wait_until="load")
                pg.wait_for_timeout(9000)
                pg.screenshot(path=str(out))
                ctx.close()
                print(f"geschrieben: {out.relative_to(ROOT)}")
            b.close()
    finally:
        srv.shutdown()


def main(argv: list[str]) -> int:
    if "--og-image" in argv:
        lang = argv[argv.index("--lang") + 1] if "--lang" in argv else "both"
        if lang not in ("de", "en", "both"):
            raise SystemExit("--lang de|en|both")
        og_image(("de", "en") if lang == "both" else (lang,))
        return 0
    want = build(SRC.read_text())
    if "--check" in argv:
        if not OUT.is_file() or OUT.read_text() != want:
            print("web/en.html veraltet: python3 scripts/build_en_page.py", file=sys.stderr)
            return 1
        return 0
    OUT.write_text(want)
    print(f"geschrieben: {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
