"""E2E (headless Chromium, gefakter LiveKit-Raum): Client baut den Call nach Verbindungsverlust neu auf.

Vorfall 07.10. bold-drift-brisk-5V3H: LiveKit schloss Inhabers Browser (PEER_CONNECTION_DISCONNECTED,
Laptop-Schlaf/Netz), der Client verband nicht neu, nach 120 s war der Raum weg, Claude flog raus.

Szenarien (je frische Seite, web/voice.html lokal, /api/* gemockt, livekit-client gefakt):
  drop_rejoin  Server trennt (CONNECTION_TIMEOUT), Netz 3 s weg -> Hinweis "Verbindung unterbrochen,
               verbinde neu …", mehrere Versuche mit DEMSELBEN Token, dann Erfolg -> "Wieder verbunden",
               Hinweis weg, Call läuft (Knopf Auflegen, Mikro an, neuer Raum verbunden)
  visible_now  Netz weg, Backoff wartet schon Sekunden; Tab wird wieder sichtbar -> sofort ein Versuch
  numeric      Grund als Zahl (livekit-client: DisconnectReason 14) -> ebenfalls Neuaufbau
  deleted      Raum gelöscht (ROOM_DELETED) -> kein Neuaufbau, sofort "Call beendet" (wie bisher)
  gone_during  Raum während des Neuaufbaus gelöscht -> Versuch scheitert mit "room does not exist"
               -> "Call beendet", keine weiteren Versuche
  hangup       Auflegen während des Neuaufbaus -> keine weiteren Versuche, Call aus
0 Console-Errors überall.

Lauf: python3 tests/e2e/rejoin_ui.py                         (Exit 0 = grün)
      VH_WEB=/pfad/zu/altem/web python3 tests/e2e/rejoin_ui.py  (Gegenprobe: muss FAIL liefern)
"""

from __future__ import annotations

import functools
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_end_ui as base  # noqa: E402  (gleicher Server + API-Mocks)

if os.environ.get("VH_WEB"):
    base.WEB = Path(os.environ["VH_WEB"]).resolve()

base.FAKE_LK = r"""
(() => {
  class Emitter { constructor(){ this._h = {}; } on(e, f){ (this._h[e] = this._h[e] || []).push(f); return this; }
    off(){ return this; } emit(e, ...a){ (this._h[e] || []).forEach(f => { try { f(...a); } catch (x) { console.error(x); } }); } }
  const RoomEvent = new Proxy({}, { get: (_, k) => String(k) });
  const Track = { Kind: { Audio: 'audio', Video: 'video' }, Source: { Microphone: 'microphone' } };
  const DisconnectReason = { CLIENT_INITIATED: 1, ROOM_DELETED: 5, CONNECTION_TIMEOUT: 14 };
  for (const [k, v] of Object.entries(DisconnectReason)) DisconnectReason[v] = k;  // TS-Enum-Rückabbildung
  window.__connects = []; window.__lkDown = false; window.__lkGone = false;
  class Room extends Emitter {
    constructor(){ super(); this.remoteParticipants = new Map(); this.numParticipants = 1; this.canPlaybackAudio = true;
      this.state = 'disconnected'; this.micOn = false;
      this.localParticipant = { identity: 'host-x', attributes: {}, setMicrophoneEnabled: async (on) => { this.micOn = !!on; },
        publishData: async () => {}, audioTrackPublications: new Map(), trackPublications: new Map() };
      window.__fakeRooms = (window.__fakeRooms || []); window.__fakeRooms.push(this); }
    async connect(url, token){
      window.__connects.push({ t: Date.now(), token });
      if (window.__lkGone) throw new Error('could not establish signal connection: room does not exist');
      if (window.__lkDown) throw new Error('could not establish signal connection: Failed to fetch');
      this.state = 'connected';
      const d = { identity: 'agent-AJ_test1', attributes: {}, kind: 'AGENT', trackPublications: new Map(), audioTrackPublications: new Map() };
      if (window.__fakeRooms.length > 1) this.remoteParticipants.set(d.identity, d);  // Delta wartet im Raum
      setTimeout(() => this.emit('Connected'), 0); }
    async startAudio(){}
    disconnect(){ if (this.state === 'disconnected') return; this.state = 'disconnected'; this.micOn = false; this.emit('Disconnected', 'CLIENT_INITIATED'); }
    _agentJoin(id){ const p = { identity: id, attributes: {}, kind: 'AGENT', trackPublications: new Map(), audioTrackPublications: new Map() };
      this.remoteParticipants.set(id, p); this.numParticipants = this.remoteParticipants.size + 1; this.emit('ParticipantConnected', p); return p; }
    _drop(reason){ this.state = 'disconnected'; this.micOn = false; this.emit('Disconnected', reason); }
  }
  window.LivekitClient = { Room, RoomEvent, Track, DisconnectReason, ConnectionState: {} };
})();
"""

HINT, BACK, ENDED = "Verbindung unterbrochen, verbinde neu", "Wieder verbunden", "Call beendet"


def _connects(page) -> int:
    return page.evaluate("() => window.__connects.length")


def _in_call(page) -> bool:
    return page.evaluate("""() => document.getElementById('btn-vh-call').classList.contains('on')
        && !!window.lkRoom && window.lkRoom.state === 'connected' && window.lkRoom.micOn""")


def _wait(pred, limit_s: float, what: str) -> float:
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit_s:
        if pred():
            return time.monotonic() - t0
        time.sleep(0.05)
    raise AssertionError(f"{what} nicht binnen {limit_s}s")


def run() -> int:
    srv, url = base._serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])

        def scenario(name):
            def deco(fn):
                @functools.wraps(fn)
                def wrapped():
                    ctx = browser.new_context(permissions=["microphone"], locale="de-DE")
                    page = ctx.new_page()
                    errors = []
                    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    base._route(page)
                    try:
                        detail = fn(page)
                        assert not errors, f"Console-Errors: {errors}"
                        results.append((name, True, detail))
                    except Exception as e:  # noqa: BLE001
                        results.append((name, False, f"{e} | console={errors}"))
                    finally:
                        ctx.close()
                return wrapped
            return deco

        @scenario("drop_rejoin")
        def _drop_rejoin(page):
            base._start_call(page, url)
            tok0 = page.evaluate("() => window.__connects[0].token")
            page.evaluate("() => { window.__lkDown = true; window.lkRoom._drop('CONNECTION_TIMEOUT'); }")
            _wait(lambda: HINT in base._err_text(page), 1.5, "Hinweis")
            assert page.evaluate("() => document.getElementById('btn-vh-call').classList.contains('on')"), \
                "Knopf steht nicht mehr auf Auflegen"
            time.sleep(3.2)
            n = _connects(page)
            assert n >= 3, f"nur {n - 1} Neuaufbau-Versuche in 3 s"
            assert HINT in base._err_text(page), base._err_text(page)
            page.evaluate("() => { window.__lkDown = false; }")
            dt = _wait(lambda: _in_call(page), 6.0, "Wieder im Call")
            assert BACK in base._err_text(page), base._err_text(page)
            toks = page.evaluate("() => window.__connects.map(c => c.token)")
            assert set(toks) == {tok0}, f"anderer Token: {toks}"
            _wait(lambda: BACK not in base._err_text(page) and HINT not in base._err_text(page), 4.0, "Hinweis weg")
            time.sleep(1.0)
            assert _in_call(page), "Call nach Wiederverbinden beendet"
            return f"{n - 1} Fehlversuche, wieder verbunden {dt:.1f}s nach Netz zurück, gleicher Token, Hinweis weg"

        @scenario("visible_now")
        def _visible_now(page):
            base._start_call(page, url)
            page.evaluate("() => { window.__lkDown = true; window.lkRoom._drop('CONNECTION_TIMEOUT'); }")
            time.sleep(3.5)                     # Versuche bei 0/1/3 s, nächster erst bei 7 s
            page.evaluate("() => { window.__lkDown = false; document.dispatchEvent(new Event('visibilitychange')); }")
            dt = _wait(lambda: _in_call(page), 1.0, "Sofort-Versuch bei Sichtbarkeit")
            return f"wieder im Call {dt:.2f}s nach visibilitychange"

        @scenario("numeric")
        def _numeric(page):
            base._start_call(page, url)
            page.evaluate("() => window.lkRoom._drop(14)")
            dt = _wait(lambda: _in_call(page) and _connects(page) == 2, 3.0, "Neuaufbau bei Grund 14")
            return f"wieder im Call nach {dt:.2f}s"

        @scenario("deleted")
        def _deleted(page):
            base._start_call(page, url)
            page.evaluate("() => window.lkRoom._drop('ROOM_DELETED')")
            base._wait_ended(page, 2.0)
            time.sleep(1.5)
            assert _connects(page) == 1, "Neuaufbau trotz gelöschtem Raum"
            assert ENDED in base._err_text(page), base._err_text(page)
            return "kein Neuaufbau, Call beendet"

        @scenario("gone_during")
        def _gone_during(page):
            base._start_call(page, url)
            page.evaluate("() => { window.__lkGone = true; window.lkRoom._drop('CONNECTION_TIMEOUT'); }")
            base._wait_ended(page, 3.0)
            n = _connects(page)
            time.sleep(2.5)
            assert _connects(page) == n, "weitere Versuche nach 'room does not exist'"
            assert ENDED in base._err_text(page), base._err_text(page)
            return f"{n - 1} Versuch, dann Call beendet"

        @scenario("hangup")
        def _hangup(page):
            base._start_call(page, url)
            page.evaluate("() => { window.__lkDown = true; window.lkRoom._drop('CONNECTION_TIMEOUT'); }")
            _wait(lambda: HINT in base._err_text(page), 1.5, "Hinweis")
            page.click("#btn-vh-call")
            base._wait_ended(page, 2.0)
            n = _connects(page)
            page.evaluate("() => { window.__lkDown = false; }")
            time.sleep(4.5)
            assert _connects(page) == n, "Versuche nach Auflegen"
            assert not page.evaluate("() => document.getElementById('btn-vh-call').classList.contains('on')")
            return "Auflegen stoppt den Neuaufbau"

        for fn in (_drop_rejoin, _visible_now, _numeric, _deleted, _gone_during, _hangup):
            fn()
        browser.close()
    srv.shutdown()
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    sys.exit(run())
