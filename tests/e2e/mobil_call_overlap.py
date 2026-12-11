"""E2E (headless Chromium, Fake-LiveKit wie plus_pill_phone.py): am Handy liegt im Call nichts übereinander.

Befund (Produktentscheidung 04.12.2026, drei Bildschirmfotos vom iPhone, Einladungs-Link /r/<slug>):
  - Beitritt: Pille "voicehook Agents" lag über "Call weg? Link nochmal antippen."
  - Call: die Einblendung oben ("Mikro ist an", "<Agent> ist dazugekommen") lag über Logo, Teilnehmern
    und Sprachknopf; "Alle Projekte" lag unter der Plus-Pill; die Power-Knöpfe lagen über "MCP aktiv".

Je Breite 320x568, 393x760, 430x800 (iPhone, Touch), DE, Einladungs-Link mit go=1, fünf Zustände:
  gate (Beitritts-Knopf), verbinde (Knopf "Verbinde …", Verbindung hängt), frisch (Call ohne Agent),
  call (Delta + ein MCP-Agent, Power-Knöpfe, Einblendung sichtbar), spaeter (Einblendung weg).
Geprüft wird je Zustand: kein sichtbares Element mit eigenem Text und kein Knopf überlappt ein anderes
(mehr als 1 px in beiden Richtungen, Eltern/Kinder ausgenommen), kein horizontaler Scroll.
Zusätzlich: Pille "voicehook Agents" am Handy nie sichtbar; im Zustand call sind Einblendung,
"MCP aktiv" und beide Power-Knöpfe wirklich sichtbar (Positivkontrolle, sonst misst der Test nichts).
Seit Layout B (Produktentscheidung 10.12., mobile_pager_b.py) steht "MCP aktiv" im Call im Menü "⋯" (dort geprüft), die
Power-Knöpfe unter dem Kopf.
0 Console-Errors.

Lauf: python3 tests/e2e/mobil_call_overlap.py             (Exit 0 = grün)
      VH_WEB=/pfad/zu/altem/web python3 tests/e2e/mobil_call_overlap.py   (Positivkontrolle: ROT)
Screenshots: VH_SHOTS=/verzeichnis (optional).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delta_button as base  # noqa: E402

SHOTS = os.environ.get("VH_SHOTS")
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
# Verbindung hängt, bis der Test window.__go() ruft: so bleibt "Verbinde …" messbar stehen
SLOW = ("window.LivekitClient.Room.prototype._c0 = window.LivekitClient.Room.prototype.connect;"
        "window.LivekitClient.Room.prototype.connect = async function(){ const a = arguments;"
        " await new Promise(r => { window.__go = r; }); return this._c0.apply(this, a); };")

OV_JS = """() => {
  const vis = e => { const cs = getComputedStyle(e); if (cs.display === 'none' || cs.visibility === 'hidden' || +cs.opacity < 0.05) return false;
    const r = e.getBoundingClientRect(); return r.width > 3 && r.height > 3 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth; };
  const own = e => [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim().length > 1);
  const skip = ['SCRIPT', 'STYLE', 'CANVAS', 'PATH', 'SVG'];
  const els = [...document.querySelectorAll('body *')].filter(e => !skip.includes(e.tagName.toUpperCase()) && vis(e)
    && (own(e) || e.matches('button,a,[role=button]')) && !e.closest('[hidden]'));
  const top = els.filter(e => { let p = e.parentElement; while (p) { if (els.includes(p) && p.matches('button,a,[role=button]')) return false; p = p.parentElement; } return true; });
  const nm = e => (e.id ? '#' + e.id : e.tagName.toLowerCase() + '.' + String(e.className).split(' ')[0]) + ' "' + (e.textContent || '').trim().slice(0, 18) + '"';
  const pairs = [];
  for (let i = 0; i < top.length; i++) for (let j = i + 1; j < top.length; j++) {
    const a = top[i], b = top[j]; if (a.contains(b) || b.contains(a)) continue;
    const x = a.getBoundingClientRect(), y = b.getBoundingClientRect();
    const ox = Math.min(x.right, y.right) - Math.max(x.left, y.left), oy = Math.min(x.bottom, y.bottom) - Math.max(x.top, y.top);
    if (ox > 1 && oy > 1) pairs.push(nm(a) + ' x ' + nm(b) + ' ' + Math.round(ox) + 'x' + Math.round(oy));
  }
  const on = q => { const e = document.querySelector(q); return !!e && vis(e) && !e.closest('[hidden]'); };
  return { pairs, n: top.length, hscroll: document.documentElement.scrollWidth > innerWidth + 0.5,
           agents: on('#vh-agents'), toast: on('#vh-tuo-toast'), mcp: on('#vh-transport .vh-tp-chip[data-tp="mcp"]')
             || !!document.querySelector('html.vhb #vhb-msec #vh-transport .vh-tp-chip[data-tp="mcp"]'),   // Layout B: im Menü ⋯
           power: on('#vh-power-btn') && on('#vh-power-gear'), gate: on('#vh-join-gate') };
}"""

MCP_JOIN = """() => { const r = window.lkRoom; const id = 'claude-mbp-ab12';
  const p = { identity: id, name: 'Build-Agent', attributes: { 'vh.role': 'agent', 'vh.name': 'Build-Agent', 'vh.model': 'opus-5-5', 'vh.transport': 'mcp', 'vh.owner_agent': '1' },
              kind: 'STANDARD', trackPublications: new Map(), audioTrackPublications: new Map() };
  r.remoteParticipants.set(id, p); r.numParticipants = r.remoteParticipants.size + 1; r.emit('ParticipantConnected', p);
  r.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ alive: true })), p, 0, 'operator.alive'); }"""


def run(browser, srv: str, w: int, h: int) -> list[tuple[str, bool, str]]:
    tag = f"handy-{w}x{h}"
    ctx = browser.new_context(locale="de-DE", permissions=["microphone"], viewport={"width": w, "height": h},
                              device_scale_factor=2, is_mobile=True, has_touch=True, user_agent=UA)
    ctx.add_init_script("try { localStorage.setItem('vh-theme-v1', 'dark'); localStorage.setItem('vh-seen-v1', '1'); } catch (_) {}")
    base._route(ctx, {"logged_in": False})
    ctx.route("**/livekit-client*", lambda r: r.fulfill(status=200, body=base.FAKE_LK + SLOW,
                                                        content_type="application/javascript"))
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    notes, step = [], "start"

    def check(name: str, **want: bool) -> None:
        nonlocal step
        step = name
        g = page.evaluate(OV_JS)
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(Path(SHOTS) / f"mobil-{w}-{name}.png"))
        assert g["n"] >= 4, f"{tag}/{name}: nur {g['n']} Elemente gemessen"
        assert not g["agents"], f"{tag}/{name}: Pille 'voicehook Agents' am Handy sichtbar"
        for k, v in want.items():
            assert g[k] == v, f"{tag}/{name}: {k} = {g[k]}, erwartet {v} (Positivkontrolle)"
        assert not g["pairs"], f"{tag}/{name}: Überlappung {g['pairs']}"
        assert not g["hscroll"], f"{tag}/{name}: horizontaler Scroll"
        # Hörer-Symbol sitzt mittig im runden Auflegen-Knopf (Produktentscheidung 04.12.: "Der Hörer ist hoch gerutscht")
        ico = page.evaluate("""() => { const b = document.getElementById('btn-vh-call'), s = b && b.querySelector('svg');
          if (!b || !s || !document.documentElement.classList.contains('vhm-call')) return null;
          const x = b.getBoundingClientRect(), y = s.getBoundingClientRect();
          return [(y.left + y.width / 2) - (x.left + x.width / 2), (y.top + y.height / 2) - (x.top + x.height / 2)]; }""")
        if name in ("call", "spaeter"):
            assert ico is not None, f"{tag}/{name}: Auflegen-Knopf nicht gefunden (Positivkontrolle)"
        assert ico is None or (abs(ico[0]) <= 1 and abs(ico[1]) <= 1), f"{tag}/{name}: Hörer nicht mittig im Knopf, dx {ico[0]:.1f} dy {ico[1]:.1f}"
        notes.append(f"{name} {g['n']} Elemente")
    try:
        page.goto(srv + "/r/" + base.SLUG + "?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        time.sleep(2.0)   # Ring und Dock setzen sich, Platzierung läuft im Takt
        check("gate", gate=True)
        page.click("#vh-join-gate")
        time.sleep(1.2)
        check("verbinde", gate=True)
        page.evaluate("() => window.__go && window.__go()")
        page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
        time.sleep(0.6)
        page.evaluate("() => { const t = document.getElementById('vh-tuo-toast'); if (t) t.hidden = true; }")
        check("frisch", gate=False)
        page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_d1') && true")
        page.evaluate(MCP_JOIN)
        page.evaluate("() => window.vhPowerOnPacket({mode:'live', power:{state:'aus'}})")
        time.sleep(1.8)   # power.js platziert im Sekundentakt
        check("call", toast=True, mcp=True, power=True)
        page.wait_for_function("() => { const t = document.getElementById('vh-tuo-toast'); return !t || t.hidden; }", timeout=15000)
        check("spaeter", toast=False, mcp=True, power=True)
        assert not errors, f"{tag}: Console-Errors {errors[:5]}"
        return [(tag, True, "; ".join(notes))]
    except Exception as e:  # noqa: BLE001
        return [(f"{tag}/{step}", False, f"{e!r}"[:900] + f" | console={errors[:3]}")]
    finally:
        ctx.close()


def main() -> int:
    srv, srv_base = base._serve()
    results: list[tuple[str, bool, str]] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            for w, h in ((320, 568), (393, 760), (430, 800)):
                results += run(browser, srv_base, w, h)
            browser.close()
    finally:
        srv.shutdown()
    for name, ok, note in results:
        print(f"{'OK  ' if ok else 'FAIL'} {name}: {note}")
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)}/{len(results)} grün")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
