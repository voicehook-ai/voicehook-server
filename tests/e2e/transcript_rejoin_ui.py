"""E2E (headless Chromium, gefakter LiveKit-Raum): Mitschrift läuft nach Verbindungsverlust + Neueintritt weiter.

Vorfall 06.11. clear-pulse-bold-ZBLH (15:21 UTC): Inhabers Seite verlor die Verbindung und trat mit
einem NEUEN Raum-Objekt neu bei (voller Austritt + Neueintritt). Ton und Delta liefen weiter, die
Mitschrift zeigte aber weder Nutzer- noch Delta-Zeilen mehr.

Ablauf: Call verbunden, Delta und ein externer Agent im Raum -> genug Zeilen, dass die Mitschrift
scrollt -> Server trennt (CONNECTION_TIMEOUT) -> Neuaufbau mit neuem Raum-Objekt (Delta und Agent
warten dort) -> neue Nutzer- und Delta-Zeilen über den NEUEN Raum müssen in der Mitschrift im
sichtbaren Bereich stehen (neueste unten), Mitschrift nicht ausgeblendet, 0 Console-Errors.

Lauf: uv run -q --with playwright python tests/e2e/transcript_rejoin_ui.py   (Exit 0 = grün)
      VH_WEB=/pfad/zu/altem/web ...                                         (Gegenprobe)
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_end_ui as base  # noqa: E402

if os.environ.get("VH_WEB"):
    base.WEB = Path(os.environ["VH_WEB"]).resolve()

base.FAKE_LK = r"""
(() => {
  class Emitter { constructor(){ this._h = {}; } on(e, f){ (this._h[e] = this._h[e] || []).push(f); return this; }
    off(){ return this; } emit(e, ...a){ (this._h[e] || []).forEach(f => { try { f(...a); } catch (x) { console.error(x); } }); } }
  const RoomEvent = new Proxy({}, { get: (_, k) => String(k) });
  const Track = { Kind: { Audio: 'audio', Video: 'video' }, Source: { Microphone: 'microphone' } };
  const DisconnectReason = { CLIENT_INITIATED: 1, ROOM_DELETED: 5, CONNECTION_TIMEOUT: 14 };
  for (const [k, v] of Object.entries(DisconnectReason)) DisconnectReason[v] = k;
  const mk = (identity, attributes, kind) => ({ identity, name: identity, attributes, kind,
    trackPublications: new Map(), audioTrackPublications: new Map() });
  window.__fakeRooms = []; window.__lkDown = false;
  class Room extends Emitter {
    constructor(){ super(); this.remoteParticipants = new Map(); this.numParticipants = 1; this.canPlaybackAudio = true;
      this.state = 'disconnected'; this.micOn = false;
      this.localParticipant = { identity: 'host-x', attributes: {}, setMicrophoneEnabled: async (on) => { this.micOn = !!on; },
        publishData: async () => {}, audioTrackPublications: new Map(), trackPublications: new Map() };
      window.__fakeRooms.push(this); }
    async connect(){
      if (window.__lkDown) throw new Error('could not establish signal connection: Failed to fetch');
      this.state = 'connected';
      if (window.__fakeRooms.length > 1) {   // Neueintritt: Delta und der Agent warten schon im Raum
        this.remoteParticipants.set('agent-AJ_test1', mk('agent-AJ_test1', {}, 'AGENT'));
        this.remoteParticipants.set('claude-box-1', mk('claude-box-1', { 'vh.role': 'agent', 'vh.name': 'Claude' }, 'STANDARD'));
      }
      setTimeout(() => this.emit('Connected'), 0); }
    async startAudio(){}
    disconnect(){ if (this.state === 'disconnected') return; this.state = 'disconnected'; this.micOn = false; this.emit('Disconnected', 'CLIENT_INITIATED'); }
    _join(id, attrs, kind){ const p = mk(id, attrs || {}, kind || 'AGENT'); this.remoteParticipants.set(id, p);
      this.numParticipants = this.remoteParticipants.size + 1; this.emit('ParticipantConnected', p); return p; }
    _agentJoin(id){ return this._join(id, {}, 'AGENT'); }
    _drop(reason){ this.state = 'disconnected'; this.micOn = false; this.emit('Disconnected', reason); }
  }
  window.LivekitClient = { Room, RoomEvent, Track, DisconnectReason, ConnectionState: {} };
})();
"""

SEND = r"""([role, text, id, t, fin]) => {
  const room = window.lkRoom;
  const worker = room.remoteParticipants.get('agent-AJ_test1') || { identity: 'agent-AJ_test1', attributes: {}, kind: 'AGENT' };
  const o = { role, text, id, t, final: fin };
  if (role === 'agent') o.speaker = 'Delta';
  room.emit('DataReceived', new TextEncoder().encode(JSON.stringify(o)), worker, 0, 'transcript');
}"""

# Zeile sichtbar = liegt im sichtbaren Ausschnitt der Mitschrift (nicht nur im DOM)
ROWS = r"""() => { const tr = document.getElementById('vh-transcript'), v = tr.getBoundingClientRect();
  return [...tr.querySelectorAll('.vh-tr-row')].map(r => { const b = r.getBoundingClientRect();
    return { cls: r.className, txt: (r.querySelector('.vh-tr-txt') || r).textContent,
             vis: !!(b.width && b.height) && getComputedStyle(r).display !== 'none'
                  && b.bottom > v.top + 2 && b.top < v.bottom - 2 && v.height > 4 }; }); }"""


def _send(page, role, text, rid, t, fin=True):
    page.evaluate(SEND, [role, text, rid, t, fin])


def _wait(pred, limit_s, what):
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit_s:
        if pred():
            return
        time.sleep(0.05)
    raise AssertionError(f"{what} nicht binnen {limit_s}s")


def _check(page, wants, phase):
    rows = page.evaluate(ROWS)
    texts = [r["txt"] for r in rows]
    for want in wants:
        hit = [r for r in rows if want in r["txt"]]
        assert hit, f"{phase}: Zeile fehlt: {want!r} | Zeilen={texts}"
        assert hit[-1]["vis"], f"{phase}: Zeile nicht im sichtbaren Bereich: {want!r} | Zeilen={texts}"
    last = [r for r in rows if "system" not in r["cls"]][-1]
    assert wants[-1] in last["txt"], f"{phase}: neueste Zeile nicht unten: {texts}"



# Layouts: Mitschrift-Zustand (vh-tr-mode-v1) x Fenstergröße
LAYOUTS = [
    ("desktop_normal", "bottom", {"width": 1280, "height": 720}),
    ("desktop_gross", "expanded", {"width": 1280, "height": 720}),
    ("desktop_klein", "bottom", {"width": 900, "height": 600}),
]


def _scenario(browser, url, mode, viewport) -> str:
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport=viewport)
    ctx.add_init_script(f"try {{ localStorage.setItem('vh-tr-mode-v1', '{mode}'); }} catch (_) {{}}")
    page = ctx.new_page()
    errors: list[str] = []
    # 404 auf nicht gemockte Nebenressourcen ist Rauschen des Test-Servers (auch in rejoin_ui.py)
    page.on("console", lambda m: errors.append(m.text)
            if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    base._route(page)
    try:
        base._start_call(page, url)
        page.evaluate("() => window.lkRoom._join('claude-box-1', { 'vh.role': 'agent', 'vh.name': 'Claude' }, 'STANDARD')")
        t0 = time.time() - 60
        for i in range(8):   # genug Zeilen, dass die Mitschrift scrollt
            _send(page, "user", f"Frage {i} vor dem Abriss", f"u-a-{i}", round(t0 + i * 4, 3))
            _send(page, "agent", f"Antwort {i} vor dem Abriss", f"item_a{i}", round(t0 + i * 4 + 2, 3))
        _send(page, "user", "Offener Satz vor dem Abriss", "u-a-open", round(t0 + 40, 3), False)
        time.sleep(0.3)
        _check(page, ["Antwort 7 vor dem Abriss", "Offener Satz vor dem Abriss"], "vorher")

        # Netz einige Sekunden weg: Fehlversuche, dann Neueintritt (wie live, nicht im selben Takt)
        page.evaluate("() => { window.__lkDown = true; window.__oldRoom = window.lkRoom;"
                      " window.lkRoom._drop('CONNECTION_TIMEOUT'); }")
        time.sleep(2.5)
        page.evaluate("() => { window.__lkDown = false; }")
        _wait(lambda: page.evaluate("() => !!window.lkRoom && window.lkRoom !== window.__oldRoom"
                                    " && window.lkRoom.state === 'connected'"), 6.0, "Neueintritt")
        time.sleep(0.6)
        t1 = time.time()
        # Worker schließt den offenen Turn (gleiche id) und schickt neue Zeilen über den neuen Raum
        _send(page, "user", "Offener Satz vor dem Abriss und danach", "u-a-open", round(t0 + 40, 3), True)
        for i in range(3):
            _send(page, "user", f"Nach dem Neueintritt Nutzer {i}", f"u-b-{i}", round(t1 + i * 3, 3))
            _send(page, "agent", f"Nach dem Neueintritt Delta {i}", f"item_b{i}", round(t1 + i * 3 + 1, 3))
            time.sleep(0.2)
        time.sleep(0.4)
        if os.environ.get("VH_SHOT"):
            page.screenshot(path=os.environ["VH_SHOT"] + "-" + mode + "-" + str(viewport["width"]) + ".png")
        _check(page, ["Nach dem Neueintritt Nutzer 2", "Nach dem Neueintritt Delta 2"], "nachher")
        st = page.evaluate("() => { const w = document.getElementById('vh-transcript-wrap');"
                           " return { hidden: w.hidden, disp: getComputedStyle(w).display }; }")
        assert not st["hidden"] and st["disp"] != "none", f"Mitschrift ausgeblendet: {st}"
        assert not errors, f"Console-Errors: {errors}"
        return "neue Nutzer- und Delta-Zeilen sichtbar, neueste unten"
    finally:
        ctx.close()


def run() -> int:
    srv, url = base._serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        for name, mode, vp in LAYOUTS:
            try:
                results.append((name, True, _scenario(browser, url, mode, vp)))
            except Exception as e:  # noqa: BLE001
                results.append((name, False, str(e)))
        browser.close()
    srv.shutdown()
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    sys.exit(run())
