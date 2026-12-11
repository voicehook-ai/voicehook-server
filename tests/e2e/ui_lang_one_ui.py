"""E2E (headless Chromium, gemockter LiveKit-Raum): die Oberfläche spricht EINE Sprache.

Produktentscheidung 10.10. (MacBook, Claude-Desktop-Pane mit Browser EN, Call per create_call auf DE, Raum U6AH):
"TRANSCRIPT", "Tap to join" englisch, "ENTSCHEIDUNGEN", "DELTA GIBT STATUSUPDATES" und
"Stumm/Ton/Text/Auflegen" deutsch. Ursache: create_call-Räume tragen Metadaten {"vh.ac":1};
der Beitritt schaltete bei JEDEN Metadaten auf die Raum-Sprache (ohne vh.lang = Deutsch) um,
Teile der Oberfläche zogen nicht mit.

Regel: UI-Sprache = eigene Wahl (localStorage vh.lang) > Pfad /en > Sprache des Links
(?lang=, beim Beitritt Raum-Metadaten vh.lang) > Browser. Call-Inhalte bleiben in der Call-Sprache.

Prüfung: DOM-Scan aller sichtbaren Texte (Textknoten, Handy-Knopfbeschriftungen, Platzhalter;
ohne Mitschrift, Ticker und Karten = Call-Inhalte) gegen beide Wörterbücher (VH_I18N): kein
sprachspezifischer Text der anderen Sprache. Je 1280 und 390:
  en-browser-de-link   Browser EN, create_call-Link DE (kein ?lang, Raum {"vh.ac":1}): EN, auch im Call
  de-browser-en-link   Browser DE, Link ?lang=en, Raum vh.lang en: EN
  de-browser-room-en   Browser DE, Link ohne ?lang, Raum vh.lang en: beim Beitritt live auf EN, alles EN
  saved-de-en-link     eigene Wahl DE, Link ?lang=en: DE (Call-Sprache bleibt EN)
  toggle               Browser EN, im Call auf DE umgeschaltet: im Call EN (gilt ab dem nächsten
                       Call), nach dem Auflegen alles DE
0 Console-Errors. Lauf: python3 tests/e2e/ui_lang_one_ui.py   (Exit 0 = grün; SHOTS=<dir>)
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_end_ui as h  # noqa: E402  (lokaler Server, /api-Stubs, Fake-LiveKit)
import chip_row_axis as axis  # noqa: E402  (_join externer Agent)

SHOTS = os.environ.get("SHOTS")
ROOM = "/r/calm-ember-tide-XTWQ"

SCAN = r"""(want) => {
  const D = window.VH_I18N, other = want === 'de' ? 'en' : 'de';
  const norm = (s) => String(s).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
  const pat = (s) => { const n = norm(s); if (!/[a-zäöüß]{3}/.test(n)) return null;
    return n.includes('{') ? new RegExp('^' + n.replace(/[.*+?^$()|[\]\\]/g, '\\$&').replace(/\\?\{\w+\\?\}/g, '.*') + '$') : n; };
  const mine = new Set(), wrong = [];
  for (const k in D[want]) { const p = pat(D[want][k]); if (typeof p === 'string') mine.add(p); }
  for (const k in D[other]) {
    if (D[want][k] != null && norm(D[want][k]) === norm(D[other][k])) continue;
    const p = pat(D[other][k]); if (p && !(typeof p === 'string' && mine.has(p))) wrong.push([k, p]); }
  const vis = (el) => { for (let e = el; e && e.nodeType === 1; e = e.parentElement) { if (e.hidden) return false;
      const cs = getComputedStyle(e); if (cs.display === 'none' || cs.visibility === 'hidden' || +cs.opacity === 0) return false; }
    const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth; };
  const CALL = '#vh-transcript,#vh-tr-ticker,#vh-cards,script,style';   // Call-Inhalte: Call-Sprache
  const texts = [];
  const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = tw.nextNode(); n; n = tw.nextNode()) { const t = norm(n.nodeValue), p = n.parentElement;
    if (t.length > 1 && p && !p.closest(CALL) && vis(p)) texts.push([t, p.id || p.className || p.tagName]); }
  document.querySelectorAll('[data-vhm-lbl]').forEach(e => { if (vis(e)) texts.push([norm(e.getAttribute('data-vhm-lbl')), e.id + '::lbl']); });
  document.querySelectorAll('input[placeholder],textarea[placeholder]').forEach(e => { if (vis(e)) texts.push([norm(e.placeholder), e.id + '::ph']); });
  const hits = [];
  for (const [t, where] of texts) for (const [k, p] of wrong) { if (typeof p === 'string' ? t === p : p.test(t)) { hits.push({ text: t, key: k, where }); break; } }
  return { lang: window.VH_LANG, callLang: window.VH_CALL_LANG || null, n: texts.length, hits };
}"""

CASES = {
    #  name: (browser locale, saved, query, room metadata, want gate, want call, toggle)
    "en-browser-de-link": ("en-US", None, "?go=1", {"vh.ac": 1}, "en", "en", False),
    "de-browser-en-link": ("de-DE", None, "?go=1&lang=en", {"vh.lang": "en", "vh.ac": 1}, "en", "en", False),
    "de-browser-room-en": ("de-DE", None, "?go=1", {"vh.lang": "en"}, "de", "en", False),
    "saved-de-en-link": ("en-US", "de", "?go=1&lang=en", {"vh.lang": "en", "vh.ac": 1}, "de", "de", False),
    "toggle": ("en-US", None, "?go=1", None, "en", "en", True),
}


def _shot(page, name: str) -> None:
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def _scan(page, want: str, where: str) -> str:
    r = page.evaluate(SCAN, want)
    assert not r["hits"], f"{where}: {len(r['hits'])} Texte in der falschen Sprache: " + json.dumps(r["hits"][:8], ensure_ascii=False)
    assert r["lang"] == want, f"{where}: UI-Sprache {r['lang']} statt {want}"
    return f"{where} {want} ({r['n']} Texte)"


def run_case(browser, base: str, name: str, w: int, hgt: int) -> tuple[str, bool, str]:
    loc, saved, query, meta, want_gate, want_call, toggle = CASES[name]
    tag = f"{name}/{w}"
    mob = w <= 640
    ctx = browser.new_context(permissions=["microphone"], locale=loc, viewport={"width": w, "height": hgt},
                              is_mobile=mob, has_touch=mob)
    init = "localStorage.setItem('vh-seen-v1','1');" + (f"localStorage.setItem('vh.lang','{saved}');" if saved else "")
    ctx.add_init_script(f"try{{{init}}}catch(_){{}}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    h._route(page)
    notes = []
    try:
        page.goto(base + ROOM + query)
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        time.sleep(0.5)
        notes.append(_scan(page, want_gate, "gate"))
        _shot(page, f"lang-{name}-{w}-a-gate")
        if meta:
            page.evaluate("(m) => { const P = window.LivekitClient.Room.prototype, c = P.connect;"
                          " P.connect = function (...a) { this.metadata = m; return c.apply(this, a); }; }", json.dumps(meta))
        page.click("#vh-join-gate")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_test1')")
        axis._join(page, "claude-mbp-ab12", "Claude", "opus-5-5")
        page.evaluate("""() => { const r = window.lkRoom, p = r.remoteParticipants.get('agent-AJ_test1');
          const send = (topic, o) => r.emit('DataReceived', new TextEncoder().encode(JSON.stringify(o)), p, 0, topic);
          send('transcript', { role: 'agent', text: 'Hallo, ich bin da.' });
          send('delta.takt', { stage: 'ask', every_min: null, user_set: false, active: true }); }""")
        time.sleep(1.2)
        # Entscheidungen-Panel auf (Kopf "Entscheidungen"/"Decisions", Leertext)
        page.wait_for_function("() => { const b = document.getElementById('btn-vh-dec'); return b && !b.hidden; }", timeout=4000)
        page.evaluate("() => document.getElementById('btn-vh-dec').click()")
        page.wait_for_function("() => !document.getElementById('vh-opp-dec').hidden", timeout=3000)
        time.sleep(0.4)
        notes.append(_scan(page, want_call, "call"))
        _shot(page, f"lang-{name}-{w}-b-call")
        if toggle:
            page.click("#vhm-lang" if mob else "#btn-vh-lang")
            time.sleep(0.6)
            notes.append(_scan(page, "en", "call+umgeschaltet"))
            page.click("#btn-vh-call")  # Auflegen: vorgemerkte Wahl gilt jetzt
            page.wait_for_function("() => !window.lkRoom || window.lkRoom.state !== 'connected'", timeout=5000)
            time.sleep(1.2)
            notes.append(_scan(page, "de", "aufgelegt"))
            _shot(page, f"lang-{name}-{w}-c-ended")
        assert not errors, f"Console-Errors {errors[:5]}"
        return (tag, True, "; ".join(notes))
    except Exception as e:  # noqa: BLE001
        _shot(page, f"lang-{name}-{w}-fail")
        return (tag, False, f"{e!r}"[:900] + f" | console={errors[:3]}")
    finally:
        ctx.close()


def run() -> int:
    srv, base = h._serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        only = [c for c in os.environ.get("ONLY", "").split(",") if c]
        for name in CASES:
            if only and name not in only:
                continue
            for w, hgt in ((1280, 800), (390, 844)):
                results.append(run_case(browser, base, name, w, hgt))
        browser.close()
    srv.shutdown()
    ok = all(r[1] for r in results)
    for name, good, detail in results:
        print(f"{'OK  ' if good else 'FAIL'} {name}: {detail}")
    print("GRÜN" if ok else "ROT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
