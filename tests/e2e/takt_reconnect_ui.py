"""E2E (headless Chromium, gefakter LiveKit-Raum): Takt-Regler beim Wiederverbinden.

Vorfall 23.10. lucid-vivid-nova-Z3WT: Inhaber klickte im Statusboard den Takt an, es kamen keine
Updates. Der Worker loggte "regler ignoriert (kein Mensch)": das Paket kam über die alte, gerade
getrennte Verbindung. Nach dem Neuaufbau schickte die Seite die Einstellung nicht erneut, ein Klick
während der Trennung ging ganz verloren (Seite übernahm danach wieder den alten Stand des Workers).

Fake-Worker (agent-AJ_test1) in jedem Raum, EIN Zustand über alle Verbindungen (wie der echte Worker,
der den Call behält): antwortet auf delta.takt mit {stage, user_set, active}; Pakete über eine nicht
verbundene oder "taube" Instanz (Server hat den Menschen schon verloren) wirken nicht.

Szenarien (je frische Seite, web/voice.html lokal, /api/* gemockt, livekit-client gefakt):
  click_during   Takt 2 Min gesetzt; Verbindung hakt (Reconnecting), Klick "5 Min", dann Trennung und
                 Neuaufbau -> das Klick-Paket kommt auf der NEUEN Verbindung an, Worker 5min, Regler und
                 localStorage 5min, genau ein Klick-Paket (kein Doppel-Effekt)
  resend         Takt 2 Min gesetzt, Trennung, Neuaufbau -> Seite schickt 2min erneut (still, ohne via),
                 genau ein Stufen-Paket auf der neuen Verbindung
  half_dead      Takt 2 Min gesetzt; Klick "5 Min" landet auf der schon toten alten Verbindung (Worker hört
                 nichts, "kein Mensch"), dann Trennung und Neuaufbau -> Worker, Regler, localStorage 5min
  resume         Reconnecting, Klick "5 Min", Reconnected (gleicher Raum) -> Paket kommt nach dem Resume an
  voice_rejoin   Stimme gewählt, Trennung, Neuaufbau -> delta.voice genau 1x auf neuer Verbindung (Connected feuert in connect)
  lang_rejoin    Sprachwahl während Reconnecting -> delta.lang nach Rejoin genau 1x auf neuer Verbindung
  unsaid_rejoin  Wegklicken eines Nicht-gesagt-Eintrags während Reconnecting -> dismiss nach Rejoin genau 1x
  misc_resume    dasselbe über Reconnected (gleicher Raum): lang, dismiss, voice je 1x
  no_old         nach der Trennung kein einziges Paket mehr über die alte Instanz oder fehlgeschlagene Versuche
0 Console-Errors überall.

Lauf: python3 tests/e2e/takt_reconnect_ui.py                         (Exit 0 = grün)
      VH_WEB=/pfad/zu/altem/web python3 tests/e2e/takt_reconnect_ui.py  (Gegenprobe: muss FAIL liefern)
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

base.API["/api/voice/experimental"] = {"voices": []}   # Stimmen-Menü (sonst 404 in der Konsole)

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
  const W = 'agent-AJ_test1', OP = 'claude-mbp-ab12';
  window.__connects = []; window.__lkDown = false; window.__pkts = []; window.__deaf = new Set();
  window.__wk = { stage: '1min', user_set: false };   // EIN Worker, behält den Call über Verbindungen
  const enc = (o) => new TextEncoder().encode(JSON.stringify(o));
  const mkP = (id, attrs, kind) => ({ identity: id, attributes: attrs || {}, kind, trackPublications: new Map(), audioTrackPublications: new Map() });
  class Room extends Emitter {
    constructor(){ super(); this.remoteParticipants = new Map(); this.numParticipants = 1; this.canPlaybackAudio = true;
      this.state = 'disconnected'; this.micOn = false;
      window.__fakeRooms = (window.__fakeRooms || []); this.idx = window.__fakeRooms.length; window.__fakeRooms.push(this);
      const room = this;
      this.localParticipant = { identity: 'host-x', attributes: {}, setMicrophoneEnabled: async (on) => { room.micOn = !!on; },
        audioTrackPublications: new Map(), trackPublications: new Map(),
        publishData: async (data, opts) => {
          const topic = opts && opts.topic; let obj = null;
          try { obj = JSON.parse(new TextDecoder().decode(data)); } catch (_) {}
          window.__pkts.push({ room: room.idx, state: room.state, topic, obj, t: Date.now() });
          if (room.state !== 'connected') return;   // geht ins Leere (Prüfung über __pkts.state)
          if (topic !== 'delta.takt' || window.__deaf.has(room.idx)) return;
          const w = room.remoteParticipants.get(W); if (!w) return;
          const wk = window.__wk;
          if (!obj.get) {
            if (obj.stage) { wk.stage = obj.stage; delete wk.every_min; }
            else if (obj.every_min) { wk.stage = null; wk.every_min = obj.every_min; }
            wk.user_set = true;
          }
          const out = { ...wk, active: true }; if (obj.via === 'click') out.via = 'click';
          setTimeout(() => { if (room.state === 'connected') room.emit('DataReceived', enc(out), w, undefined, 'delta.takt'); }, 20);
        } };
    }
    async connect(url, token){
      window.__connects.push({ t: Date.now(), token, room: this.idx });
      if (window.__lkDown) throw new Error('could not establish signal connection: Failed to fetch');
      this.state = 'connected';
      if (this.idx > 0) {   // Neuaufbau: Delta und der Agent warten im Raum
        this.remoteParticipants.set(W, mkP(W, {}, 'AGENT'));
        this.remoteParticipants.set(OP, mkP(OP, { 'vh.role': 'agent', 'vh.name': 'Claude' }, 'STANDARD'));
        this.numParticipants = 3;
      }
      // wie livekit-client: Connected feuert noch INNERHALB von connect(), bevor der Aufrufer lkRoom umgehängt hat
      if (this.idx > 0) this.emit('Connected'); else setTimeout(() => this.emit('Connected'), 0); }
    async startAudio(){}
    disconnect(){ if (this.state === 'disconnected') return; this.state = 'disconnected'; this.micOn = false; this.emit('Disconnected', 'CLIENT_INITIATED'); }
    _join(id, attrs, kind){ const p = mkP(id, attrs, kind || 'AGENT');
      this.remoteParticipants.set(id, p); this.numParticipants = this.remoteParticipants.size + 1; this.emit('ParticipantConnected', p); return p; }
    _agentJoin(id){ return this._join(id, {}, 'AGENT'); }
    _hiccup(){ this.state = 'reconnecting'; this.emit('Reconnecting'); }
    _resume(){ this.state = 'connected'; this.emit('Reconnected'); }
    _drop(reason){ this.state = 'disconnected'; this.micOn = false; this.emit('Disconnected', reason); }
  }
  window.LivekitClient = { Room, RoomEvent, Track, DisconnectReason, ConnectionState: {} };
})();
"""


def _wait(pred, limit_s: float, what: str, diag=None) -> float:
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit_s:
        if pred():
            return time.monotonic() - t0
        time.sleep(0.05)
    raise AssertionError(f"{what} nicht binnen {limit_s}s" + (f" | {diag()}" if diag else ""))


def _pkts(page, room=None, kind=None) -> list[dict]:
    """delta.takt-Pakete; kind 'set' = Stufe/Takt (kein get)."""
    ps = page.evaluate("() => window.__pkts.filter(p => p.topic === 'delta.takt')")
    if room is not None:
        ps = [p for p in ps if p["room"] == room]
    if kind == "set":
        ps = [p for p in ps if not (p["obj"] or {}).get("get")]
    return ps


def _wk(page) -> dict:
    return page.evaluate("() => ({ ...window.__wk })")


def _in_call(page, idx: int) -> bool:
    return page.evaluate(f"""() => !!window.lkRoom && window.lkRoom.idx === {idx}
        && window.lkRoom.state === 'connected' && window.lkRoom.micOn""")


def _ui(page) -> dict:
    return page.evaluate("""() => { const on = document.querySelector('#vh-takt-seg .vh-takt-s[aria-checked="true"]');
      let ls = null; try { ls = localStorage.getItem('vh-takt-v2'); } catch (_) {}
      return { on: on ? on.dataset.takt : null, ls, hidden: document.getElementById('vh-takt').hidden }; }""")


def _shown(page) -> None:
    page.wait_for_function("""() => { const r = document.getElementById('vh-takt');
        return r && !r.hidden && getComputedStyle(r).display !== 'none' && r.getClientRects().length > 0; }""", timeout=8000)


def _tap(page, stage: str) -> None:
    """Stufe klicken. Der Regler ist je nach Layout (Raster/Dock/Handy) eingeklappt oder verdeckt; der Klick wird daher
    am Element ausgelöst (gleicher Handler wie ein echter Klick), die Sichtbarkeit prüft _shown separat."""
    _shown(page)
    ok = page.evaluate("""(s) => { const b = document.querySelector('#vh-takt-seg [data-takt="' + s + '"]');
      if (!b) return false; b.click(); return true; }""", stage)
    assert ok, f"Stufe {stage} nicht gefunden"


def _start(page, url) -> None:
    base._start_call(page, url)   # Delta tritt bei -> Regler-Stand kommt
    page.evaluate("() => window.lkRoom._join('claude-mbp-ab12', { 'vh.role': 'agent', 'vh.name': 'Claude' }, 'STANDARD')")
    _shown(page)


def _set_2min(page) -> None:
    _tap(page, "2min")
    _wait(lambda: _wk(page).get("stage") == "2min" and _wk(page).get("user_set"), 2.0, "Worker 2min")
    _wait(lambda: _ui(page)["ls"] == "2min", 2.0, "gemerkt 2min")


def _rejoin(page) -> None:
    page.evaluate("() => { window.__lkDown = false; }")
    _wait(lambda: _in_call(page, len(page.evaluate("() => window.__fakeRooms")) - 1), 6.0, "wieder im Call")


def run() -> int:
    srv, url = base._serve()
    results = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])

        def scenario(name):
            def deco(fn):
                @functools.wraps(fn)
                def wrapped():
                    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": 1280, "height": 800})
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

        @scenario("click_during")
        def _click_during(page):
            _start(page, url)
            _set_2min(page)
            page.evaluate("() => { window.__lkDown = true; window.lkRoom._hiccup(); }")
            _tap(page, "5min")                              # Klick genau während der Trennung
            page.evaluate("() => window.lkRoom._drop('CONNECTION_TIMEOUT')")
            time.sleep(1.2)
            _rejoin(page)
            new = page.evaluate("() => window.lkRoom.idx")
            _wait(lambda: _wk(page).get("stage") == "5min", 2.0, "Worker 5min nach Neuaufbau",
                  lambda: f"wk={_wk(page)} pkts={_pkts(page)}")
            arrived = [p for p in _pkts(page, new, "set") if p["obj"].get("stage") == "5min"]
            assert arrived and arrived[0]["state"] == "connected", f"5min nicht auf neuer Verbindung: {_pkts(page)}"
            time.sleep(0.6)
            ui = _ui(page)
            assert ui["on"] == "5min" and ui["ls"] == "5min", f"Regler/Speicher nach Neuaufbau: {ui}"
            clicks = [p for p in _pkts(page, kind="set") if p["obj"].get("via") == "click" and p["obj"].get("stage") == "5min"
                      and p["state"] == "connected"]
            assert len(clicks) == 1, f"Klick-Paket {len(clicks)}x angekommen: {clicks}"
            return f"Klick während Trennung kam auf Raum {new} an, Worker 5min, Regler 5min, 1 Klick-Paket"

        @scenario("resend")
        def _resend(page):
            _start(page, url)
            _set_2min(page)
            page.evaluate("() => { window.__lkDown = true; window.lkRoom._drop('CONNECTION_TIMEOUT'); }")
            time.sleep(1.2)
            _rejoin(page)
            new = page.evaluate("() => window.lkRoom.idx")
            _wait(lambda: len(_pkts(page, new, "set")) >= 1, 2.0, "Takt erneut gesendet", lambda: f"pkts={_pkts(page, new)}")
            time.sleep(0.8)
            sets = _pkts(page, new, "set")
            assert len(sets) == 1, f"{len(sets)} Stufen-Pakete auf neuer Verbindung: {sets}"
            assert sets[0]["obj"].get("stage") == "2min" and "via" not in sets[0]["obj"], sets
            assert _wk(page).get("stage") == "2min" and _ui(page)["on"] == "2min", (_wk(page), _ui(page))
            return f"2min nach Neuaufbau einmal still erneut gesendet (Raum {new})"

        @scenario("half_dead")
        def _half_dead(page):
            _start(page, url)
            _set_2min(page)
            page.evaluate("() => window.__deaf.add(window.lkRoom.idx)")   # Server hat den Menschen schon verloren
            _tap(page, "5min")
            time.sleep(0.3)
            assert _wk(page).get("stage") == "2min", f"Worker hörte die tote Verbindung: {_wk(page)}"
            page.evaluate("() => { window.__lkDown = true; window.lkRoom._drop('CONNECTION_TIMEOUT'); }")
            time.sleep(1.2)
            _rejoin(page)
            _wait(lambda: _wk(page).get("stage") == "5min", 2.0, "Worker 5min nach Neuaufbau",
                  lambda: f"wk={_wk(page)} pkts={_pkts(page)}")
            time.sleep(0.6)
            ui = _ui(page)
            assert ui["on"] == "5min" and ui["ls"] == "5min", ui
            return "Klick auf toter Verbindung wirkt nach dem Neuaufbau"

        @scenario("resume")
        def _resume(page):
            _start(page, url)
            _set_2min(page)
            page.evaluate("() => window.lkRoom._hiccup()")
            _tap(page, "5min")
            time.sleep(0.4)
            page.evaluate("() => window.lkRoom._resume()")
            _wait(lambda: _wk(page).get("stage") == "5min", 2.0, "Worker 5min nach Resume", lambda: f"pkts={_pkts(page)}")
            time.sleep(0.6)
            assert _ui(page)["on"] == "5min", _ui(page)
            ok = [p for p in _pkts(page, 0, "set") if p["state"] == "connected" and p["obj"].get("stage") == "5min"]
            assert len(ok) == 1, f"5min {len(ok)}x angekommen: {_pkts(page)}"
            return "Klick während Reconnecting kam nach dem Resume genau einmal an"

        @scenario("no_old")
        def _no_old(page):
            _start(page, url)
            _set_2min(page)
            t_drop = page.evaluate("() => { const t = Date.now(); window.__lkDown = true;"
                                   " window.lkRoom._drop('CONNECTION_TIMEOUT'); return t; }")
            time.sleep(2.2)                                  # mehrere fehlgeschlagene Versuche
            _rejoin(page)
            new = page.evaluate("() => window.lkRoom.idx")
            time.sleep(1.0)
            all_after = page.evaluate(f"() => window.__pkts.filter(p => p.t >= {t_drop})")
            stray = [p for p in all_after if p["room"] != new or p["state"] != "connected"]
            assert not stray, f"Pakete über alte/fehlgeschlagene Instanz: {stray}"
            return f"{len(all_after)} Pakete nach der Trennung, alle auf Raum {new}"

        def _topic(page, topic, since=0):
            return page.evaluate("([t, s]) => window.__pkts.filter(p => p.topic === t && p.t >= s)", [topic, since])

        def _unsaid(page):
            page.evaluate("""() => { const w = window.lkRoom.remoteParticipants.get('agent-AJ_test1');
              window.lkRoom.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ items: [{ id: 'u1', text: 'offen eins' }] })), w, undefined, 'delta.unsaid'); }""")
            page.wait_for_function("() => document.querySelectorAll('#vh-unsaid li button').length === 1", timeout=3000)

        def _dismiss(page):
            page.evaluate("() => document.querySelector('#vh-unsaid li button').click()")

        @scenario("voice_rejoin")
        def _voice_rejoin(page):
            page.add_init_script("try { localStorage.setItem('vh-voice-v1', 'Leda'); } catch (_) {}")
            _start(page, url)
            _wait(lambda: len(_topic(page, "delta.voice")) >= 1, 3.0, "Stimme im ersten Call gesendet")
            t0 = page.evaluate("() => { const t = Date.now(); window.__lkDown = true; window.lkRoom._drop('CONNECTION_TIMEOUT'); return t; }")
            time.sleep(1.2)
            _rejoin(page)
            new = page.evaluate("() => window.lkRoom.idx")
            _wait(lambda: any(p["room"] == new for p in _topic(page, "delta.voice", t0)), 2.0, "Stimme nach Rejoin", lambda: f"v={_topic(page, 'delta.voice', t0)}")
            time.sleep(0.8)
            vs = _topic(page, "delta.voice", t0)
            assert len(vs) == 1 and vs[0]["room"] == new and vs[0]["state"] == "connected" and vs[0]["obj"] == {"voice": "Leda"}, vs
            return f"delta.voice genau 1x auf Raum {new}, keins auf alter Verbindung"

        @scenario("lang_rejoin")
        def _lang_rejoin(page):
            _start(page, url)
            t0 = page.evaluate("() => { const t = Date.now(); window.__lkDown = true; window.lkRoom._hiccup(); return t; }")
            page.evaluate("() => vhLangPick('en')")           # Klick während Reconnecting
            page.evaluate("() => window.lkRoom._drop('CONNECTION_TIMEOUT')")
            time.sleep(1.2)
            assert not _topic(page, "delta.lang", t0), "delta.lang ging vor dem Rejoin raus"
            _rejoin(page)
            new = page.evaluate("() => window.lkRoom.idx")
            _wait(lambda: len(_topic(page, "delta.lang", t0)) >= 1, 2.0, "delta.lang nach Rejoin")
            time.sleep(0.8)
            ls = _topic(page, "delta.lang", t0)
            assert len(ls) == 1 and ls[0]["room"] == new and ls[0]["state"] == "connected" and ls[0]["obj"] == {"lang": "en"}, ls
            return f"delta.lang genau 1x auf Raum {new}"

        @scenario("unsaid_rejoin")
        def _unsaid_rejoin(page):
            _start(page, url)
            _unsaid(page)
            t0 = page.evaluate("() => { const t = Date.now(); window.__lkDown = true; window.lkRoom._hiccup(); return t; }")
            _dismiss(page)
            page.evaluate("() => window.lkRoom._drop('CONNECTION_TIMEOUT')")
            time.sleep(1.2)
            assert not _topic(page, "delta.unsaid", t0), "dismiss ging vor dem Rejoin raus"
            _rejoin(page)
            new = page.evaluate("() => window.lkRoom.idx")
            _wait(lambda: len(_topic(page, "delta.unsaid", t0)) >= 1, 2.0, "dismiss nach Rejoin")
            time.sleep(0.8)
            us = _topic(page, "delta.unsaid", t0)
            assert len(us) == 1 and us[0]["room"] == new and us[0]["state"] == "connected" and us[0]["obj"] == {"dismiss": "u1"}, us
            return f"dismiss genau 1x auf Raum {new}"

        @scenario("misc_resume")
        def _misc_resume(page):
            page.add_init_script("try { localStorage.setItem('vh-voice-v1', 'Leda'); } catch (_) {}")
            _start(page, url)
            _unsaid(page)
            time.sleep(0.5)
            t0 = page.evaluate("() => { const t = Date.now(); window.lkRoom._hiccup(); return t; }")
            page.evaluate("() => vhLangPick('en')")
            _dismiss(page)
            time.sleep(0.3)
            assert not _topic(page, "delta.lang", t0) and not _topic(page, "delta.unsaid", t0)
            page.evaluate("() => window.lkRoom._resume()")
            _wait(lambda: _topic(page, "delta.lang", t0) and _topic(page, "delta.unsaid", t0) and _topic(page, "delta.voice", t0), 2.0,
                  "lang/unsaid/voice nach Resume")
            time.sleep(0.6)
            for tp in ("delta.lang", "delta.unsaid", "delta.voice"):
                ps = _topic(page, tp, t0)
                assert len(ps) == 1 and ps[0]["room"] == 0 and ps[0]["state"] == "connected", (tp, ps)
            return "lang, dismiss, voice nach Resume je genau 1x"

        for fn in (_click_during, _resend, _half_dead, _resume, _no_old, _voice_rejoin, _lang_rejoin, _unsaid_rejoin, _misc_resume):
            fn()
        browser.close()
    srv.shutdown()
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    sys.exit(run())
