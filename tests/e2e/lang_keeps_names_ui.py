"""E2E (headless Chromium, gemockter LiveKit-Raum wie board_state_pill_ui.py): Namen der Agenten und Sessions bleiben
beim Sprachwechsel DE/EN erhalten (Produktentscheidung 22.10.2026, live: Namen verschwanden nach dem Umschalten).

Ursache: die Chip-Beschriftungen tragen data-i18n (pres.agent, pres.user); vhApplyI18n überschrieb beim Wechsel jeden
[data-i18n]-Text, auch den Namen "Claude Code" -> "Your AI" (Chip, Handy-Kopf, Teilnehmerliste). Gleiche Ursache
beim Call-Knopf: "Auflegen" stand in einem Element mit data-i18n="call.label".

Im Call (Hauptagent + 2 Helfer + Helfer auf anderem Rechner), 1280 und 390 px, de-DE:
  Sprache wechseln wie im Call (vhLangPick, dann vhLangApply = Bestätigung des Workers) nach EN und zurück nach DE.
  names     Agenten-Chip (Text und title), Handy-Avatare, Sektionsköpfe in Statusboard, Aktivität, Entscheidungen,
            Absender in den Entscheidungen: gleiche Namen vor und nach jedem Wechsel
  call      Call-Knopf bleibt "Auflegen"/"Hang up" (vorher sprang er im Call auf "Add your AI")
  i18n      Grundtexte wechseln trotzdem (Nutzer-Chip "Du" -> "You", "Helfer" -> "Helper"), html lang folgt
  0 Console-Errors
Lauf: uv run --with playwright python tests/e2e/lang_keeps_names_ui.py [shot_dir]  (Exit 0 = grün)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

from operator_alive_ui import _route, _serve  # noqa: E402
from panel_max_ui import _data  # noqa: E402
from window_layout_ui import _setup  # noqa: E402

SNAP = """() => {
  const nm = (sel) => [...document.querySelectorAll(sel)].map(e => e.textContent.replace(/^[▾▸]/, '').trim()).sort();
  const ag = document.querySelector('#vh-presence .vh-pres-chip[data-slot="agent"]');
  const us = document.querySelector('#vh-presence .vh-pres-chip[data-slot="user"] .vh-pres-label');
  const dec = [...document.querySelectorAll('#vh-opp-dec .vh-dec-it')].map(e => (/·\\s*(?:Helfer|Helper)?\\s*([^:]+):/.exec(e.textContent) || [])[1] || '').sort();
  return { agent: ag ? ag.querySelector('.vh-pres-label').textContent.trim() : null, agentTitle: ag ? ag.title : null,
    user: us ? us.textContent.trim() : null, mob: nm('#vhm-stack .vhm-av[data-slot="agent"]'),
    board: nm('#vh-opp-board .vh-opp-nm'), log: nm('#vh-opp-log .vh-opp-nm'), decHeads: nm('#vh-opp-dec .vh-opp-nm'), dec,
    helperWord: /Helper|Helfer/.exec(document.querySelector('#vh-opp-dec').textContent || '') ? /Helper|Helfer/.exec(document.querySelector('#vh-opp-dec').textContent)[0] : null,
    call: (document.querySelector('#btn-vh-call .lbl') || {}).textContent || null,
    lang: document.documentElement.lang }; }"""
HSCROLL_JS = "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth"


def run(shot_dir: str | None) -> int:
    srv, base = _serve()
    rows: list[tuple[str, bool, str]] = []

    def ck(name: str, ok: bool, detail: str = "") -> None:
        rows.append((name, bool(ok), detail[:900]))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for w, h in ((1280, 800), (390, 844)):
            tag = str(w)
            phone = w < 500
            ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
            ctx.add_init_script("try { if (!sessionStorage.getItem('vhx-sp')) { sessionStorage.setItem('vhx-sp', '1'); localStorage.clear(); }"
                                " localStorage.setItem('vh-mode-v1', 'speech'); } catch (_) {}")
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            _route(page)
            page.route("**/api/version", lambda r: r.fulfill(json={"server_commit": "unknown"}))
            try:
                _setup(page, base)
                _data(page, "operator.status", {"sub": "devbox: Docs", "doing": "Liest Doku", "open": [], "done": []})
                for k in (["board"] if phone else ["board", "log", "dec"]):
                    page.evaluate(f"() => window.vhOppSet('{k}', true)")
                page.mouse.move(200, 30)
                page.wait_for_timeout(1500)
                s0 = page.evaluate(SNAP)
                ck(f"{tag} names visible (positiv)", s0["agent"] == "Claude Code" and s0["user"] == "Du" and s0["lang"] == "de" and (phone or s0["call"] == "Auflegen")
                   and "Claude Code" in s0["board"] and "Docs · devbox" in s0["board"], json.dumps(s0, ensure_ascii=False))
                if shot_dir:
                    page.screenshot(path=os.path.join(shot_dir, f"lang-names-{tag}-de.png"))
                keys = ("agent", "agentTitle", "mob", "board", "log", "decHeads", "dec")
                for to, user, hw, hang in (("en", "You", "Helper", "Hang up"), ("de", "Du", "Helfer", "Auflegen")):
                    page.evaluate(f"() => window.vhLangPick('{to}')")
                    page.evaluate(f"() => window.vhLangApply('{to}')")   # Bestätigung des Workers (delta.lang / Raum-Metadaten)
                    page.wait_for_timeout(1500)
                    s = page.evaluate(SNAP)
                    diff = {k: [s0[k], s[k]] for k in keys if s[k] != s0[k]}
                    ck(f"{tag} -> {to}: names kept", not diff, json.dumps(diff, ensure_ascii=False))
                    ck(f"{tag} -> {to}: i18n switched", s["lang"] == to and s["user"] == user
                       and (phone or s["helperWord"] == hw), json.dumps([s["lang"], s["user"], s["helperWord"]], ensure_ascii=False))
                    ck(f"{tag} -> {to}: call button stays hang up", phone or s["call"] == hang, json.dumps(s["call"], ensure_ascii=False))
                    if shot_dir:
                        page.screenshot(path=os.path.join(shot_dir, f"lang-names-{tag}-{to}2.png" if to == "de" else f"lang-names-{tag}-{to}.png"))
                hs = page.evaluate(HSCROLL_JS)
                ck(f"{tag} kein h-scroll", hs <= 0, str(hs))
                ck(f"{tag} 0 console errors", not errors, json.dumps(errors[:5], ensure_ascii=False))
            except Exception as e:  # noqa: BLE001
                ck(f"{tag} exception", False, repr(e))
            ctx.close()
        browser.close()
    srv.shutdown()
    bad = [r for r in rows if not r[1]]
    for n, ok, d in rows:
        print(("PASS " if ok else "FAIL ") + n + ("" if ok else "  " + d))
    print(f"{len(rows) - len(bad)}/{len(rows)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        os.makedirs(d, exist_ok=True)
    sys.exit(run(d))
