"""E2E (headless Chromium, gemockter LiveKit-Raum): die Call-Seite sagt selbst an, wer geht/kommt.

Vorfall 19.10.2026: ein Deploy beendete Delta mitten im Call, der Mensch sprach ins Leere.
web/voice-cues.js spielt NUR feste Clips (web/audio/cues/<key>.mp3, Englisch, Stimme wie Delta),
nie die Browser-Stimme, plus Toast in der Call-Sprache. Ablauf (de, 1280 px; dann en):
  initial   Delta + Claude beim Start schon da                  -> keine Ansage
  handover  Delta geht, nach 6 s neuer Delta (Deploy)           -> keine Ansage
  rejoin    Claude geht, nach 6 s gleiche Identität zurück      -> keine Ansage
  left      Delta geht, kommt nicht zurück (> 25 s)             -> Clip delta-left + Toast
  back      Delta kommt                                         -> Clip delta-back + Toast
  join      Agent "Nova" joint (Browser-Stimme verfügbar)       -> Clip agent-joined, nie speak()
  leave     Nova geht (> 10 s)                                  -> Clip agent-left, Toast mit Namen
  reconn    eigener Reconnect: Delta flattert, Claude geht      -> Delta still, Claude danach "left"
  muted     Ton aus, Agent joint                                -> kein play(), Toast trotzdem
  en        englischer Call, Agent joint                        -> agent-joined + "Nova joined"
0 Console-Errors. Lauf: python3 tests/e2e/voice_cues_ui.py  (Exit 0 = grün, ~90 s)
"""

from __future__ import annotations

import http.server
import sys
import threading
from pathlib import Path

from operator_alive_ui import _route
from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parents[2] / "web"
SLUG = "calm-ember-tide-XTWQ"

# play() zählen statt abspielen; Clip "endet" sofort, damit die Warteschlange weiterläuft.
# Web Speech: eine deutsche Stimme ist da und speak() zählt mit, die Seite darf sie nie nutzen.
INIT = r"""
window.__plays = []; window.__spoken = [];
HTMLMediaElement.prototype.play = function () {
  window.__plays.push({ src: this.src, vol: this.volume });
  setTimeout(() => this.dispatchEvent(new Event('ended')), 30);
  return Promise.resolve();
};
if (window.speechSynthesis) {
  window.speechSynthesis.getVoices = () => [{ lang: 'de-DE', name: 'Anna', localService: true, default: true }];
  window.speechSynthesis.speak = (u) => { window.__spoken.push({ text: u.text, vol: u.volume }); setTimeout(() => u.onend && u.onend(), 30); };
}
window.SpeechSynthesisUtterance = class { constructor(t) { this.text = t; } };
// Blob-URL -> Clip-Pfad merken (die Seite lädt die Clips beim Connect als Blob)
window.__blobSrc = {};
const __f = window.fetch.bind(window);
window.fetch = async (...a) => { const r = await __f(...a); const u = String(a[0]);
  if (u.includes('/audio/cues/')) { const b0 = r.blob.bind(r); r.blob = async () => { const b = await b0(); b.__src = u; return b; }; }
  return r; };
const __oc = URL.createObjectURL.bind(URL);
URL.createObjectURL = (b) => { const u = __oc(b); if (b && b.__src) window.__blobSrc[u] = b.__src; return u; };
"""


class _H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(WEB), **k)

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.split("?")[0] in ("/", f"/r/{SLUG}"):
            self.path = "/voice.html"
        return super().do_GET()


def _state(page) -> dict:
    return page.evaluate("""() => { const t = document.getElementById('vh-tuo-toast');
        return { plays: window.__plays.map(p => p.src.startsWith('blob:') ? p.src : p.src.split('/').pop()),
                 vols: window.__plays.map(p => p.vol), spoken: window.__spoken.map(s => s.text),
                 log: window.vhCues.log.map(e => e.key + '|' + e.name + '|' + e.audio),
                 toast: t && !t.hidden ? t.textContent : '' }; }""")


def _start(page, base: str, q: str = "") -> None:
    page.goto(f"{base}/r/{SLUG}?go=1{q}")
    page.wait_for_selector("#vh-join-gate", timeout=15000)
    page.click("#vh-join-gate")
    page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
    page.evaluate("() => { window.lkRoom._agentJoin('agent-AJ_d1'); window.lkRoom._opJoin('claude-devbox-eb67', 'Claude'); }")
    page.wait_for_timeout(3000)   # Settle-Fenster (2,5 s) vorbei


def _new_cues(page, n0: int) -> list[str]:
    return _state(page)["log"][n0:]


def _clip(page, i: int) -> str:
    src = page.evaluate(f"() => {{ const s = window.__plays[{i}].src; return window.__blobSrc[s] || s; }}")
    return src.split("/audio/cues/")[-1]


def _scenario_de(page, base: str) -> None:
    _start(page, base)
    s = _state(page)
    assert not s["log"] and not s["plays"], ("initial", s)

    page.evaluate("() => window.lkRoom._agentLeave('agent-AJ_d1')")
    page.wait_for_timeout(6000)
    page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_d2')")
    page.evaluate("() => window.lkRoom._agentLeave('claude-devbox-eb67')")
    page.wait_for_timeout(6000)
    page.evaluate("() => window.lkRoom._opJoin('claude-devbox-eb67', 'Claude')")
    page.wait_for_timeout(1000)
    s = _state(page)
    assert not s["log"] and not s["plays"], ("handover/rejoin still", s)

    page.evaluate("() => window.lkRoom._agentLeave('agent-AJ_d2')")
    page.wait_for_timeout(20000)
    assert not _state(page)["log"], "left zu früh (vor 25 s)"
    page.wait_for_timeout(6000)
    s = _state(page)
    assert s["log"] == ["delta-left||clip"], ("left", s)
    assert len(s["plays"]) == 1 and s["toast"] == "Delta hat den Call verlassen", ("left", s)
    assert 0.3 <= s["vols"][0] <= 0.6, ("Lautstärke", s["vols"])
    assert _clip(page, 0).endswith("delta-left.mp3"), _clip(page, 0)

    page.evaluate("() => window.lkRoom._agentJoin('agent-AJ_d3')")
    page.wait_for_timeout(300)
    s = _state(page)
    assert s["log"][1:] == ["delta-back||clip"] and len(s["plays"]) == 2 and s["toast"] == "Delta ist zurück", ("back", s)
    assert _clip(page, 1).endswith("delta-back.mp3")

    page.evaluate("() => window.lkRoom._opJoin('claude-x-nova', 'Nova')")
    page.wait_for_timeout(300)
    s = _state(page)
    assert s["log"][2:] == ["agent-joined|Nova|clip"] and len(s["plays"]) == 3, ("join", s)
    assert s["toast"] == "Nova ist dazugekommen" and _clip(page, 2).endswith("agent-joined.mp3"), ("join", s)

    page.evaluate("() => window.lkRoom._agentLeave('claude-x-nova')")
    page.wait_for_timeout(10500)
    s = _state(page)
    assert s["log"][3:] == ["agent-left|Nova|clip"] and len(s["plays"]) == 4, ("leave", s)
    assert s["toast"] == "Nova hat den Call verlassen" and _clip(page, 3).endswith("agent-left.mp3"), ("leave", s)

    # eigener Reconnect: Delta flattert (still), Claude geht während des Reconnects und kommt nicht
    page.evaluate("""() => { const r = window.lkRoom; r.emit('Reconnecting');
        r._agentLeave('agent-AJ_d3'); r._agentLeave('claude-devbox-eb67'); r._agentJoin('agent-AJ_d4'); r.emit('Reconnected'); }""")
    page.wait_for_timeout(5000)
    assert _new_cues(page, 4) == [], ("reconn still", _state(page))
    page.wait_for_timeout(10500)
    s = _state(page)
    assert s["log"][4:] == ["agent-left|Claude|clip"], ("reconn", s)

    page.evaluate("() => document.getElementById('btn-speaker').click()")
    page.wait_for_function("() => window.vhSpeakerState().off === true", timeout=3000)
    n = len(s["plays"])
    page.evaluate("() => window.lkRoom._opJoin('claude-x-iris', 'Iris')")
    page.wait_for_timeout(300)
    s = _state(page)
    assert s["log"][5:] == ["agent-joined|Iris|muted"] and len(s["plays"]) == n, ("muted", s)
    assert s["toast"] == "Iris ist dazugekommen", ("muted toast", s)
    assert s["spoken"] == [], ("nie Browser-Stimme", s["spoken"])


def _scenario_en(page, base: str) -> None:
    _start(page, base, "&lang=en")
    # englischer Raum: der Server setzt room.metadata {"vh.lang":"en"} (Call-Sprache)
    page.evaluate("""() => { window.lkRoom.metadata = '{"vh.lang":"en"}'; window.lkRoom.emit('RoomMetadataChanged'); }""")
    page.wait_for_function("() => window.VH_CALL_LANG === 'en'", timeout=3000)
    page.evaluate("() => window.lkRoom._opJoin('claude-x-nova', 'Nova')")
    page.wait_for_timeout(300)
    s = _state(page)
    assert s["log"] == ["agent-joined|Nova|clip"] and s["toast"] == "Nova joined", ("en", s)
    assert _clip(page, 0).endswith("agent-joined.mp3") and s["spoken"] == [], ("en", s)
    # Clip-Dateien liegen da und sind MP3
    ok = page.evaluate("""async () => { const r = [];
        for (const k of ['delta-left', 'delta-back', 'agent-left', 'agent-joined']) {
          const x = await fetch(`/audio/cues/${k}.mp3`); r.push(x.ok && (await x.blob()).size > 1000); }
        return r.every(Boolean); }""")
    assert ok, "Clip fehlt"


def run() -> int:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                           "--autoplay-policy=no-user-gesture-required"])
        for name, loc, fn in (("de", "de-DE", _scenario_de), ("en", "en-US", _scenario_en)):
            ctx = browser.new_context(permissions=["microphone"], locale=loc, viewport={"width": 1280, "height": 800})
            ctx.add_init_script(INIT)
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            page.on("requestfailed", lambda r, errors=errors: errors.append("requestfailed " + r.url))
            page.on("response", lambda r, errors=errors: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)
            _route(page)
            # /api/version (decisions.js) fehlt im Stub von operator_alive_ui -> sonst 404 = Console-Error
            page.route("**/api/version", lambda r: r.fulfill(status=200, body='{"server_commit":"unknown"}',
                                                             content_type="application/json"))
            try:
                fn(page, base)
                assert not errors, f"Console-Errors: {errors}"
                results.append((name, True, "ok, 0 Console-Errors"))
            except Exception as e:  # noqa: BLE001
                results.append((name, False, f"{e} | console={errors}"))
            finally:
                ctx.close()
        browser.close()
    srv.shutdown()
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(run())
