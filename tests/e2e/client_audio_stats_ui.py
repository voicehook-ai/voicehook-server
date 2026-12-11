"""E2E (headless Chromium, gemockter LiveKit-Raum): Client-Audio-Telemetrie (clientaudio.py).

Im Call mit Agent-Track (Mock getRTCStatsReport, Zähler wachsen) schickt die Seite alle 5 s ein
Paket "client.audio.stats" NUR an den Worker, mit DELTAS (nicht Summen) und Besitzer-Identität.
Erstes Intervall = Baseline (kein Paket), danach je Intervall eins. Steht der Track still
(totalSamplesReceived gleich) -> kein Paket. Nach dem Auflegen kommt nichts mehr (Timer aus).
Positivkontrolle: ohne Stillstand kommen Pakete. Keine sichtbare UI-Änderung, 0 Console-Errors.
Lauf: uv run --with playwright python tests/e2e/client_audio_stats_ui.py  (Exit 0 = grün)
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))

import std_voice_picker as base_t  # noqa: E402
from operator_alive_ui import _serve  # noqa: E402

WORKER, ROOM, ck = base_t.WORKER, base_t.ROOM, base_t.ck

TRACK = """() => { window.__sent = []; window.__stall = false; let n = 0;
  const lp = window.lkRoom.localParticipant;
  lp.publishData = async (data, opts) => { window.__sent.push({ topic: opts && opts.topic, dest: opts && opts.destinationIdentities,
    reliable: opts && opts.reliable, obj: JSON.parse(new TextDecoder().decode(data)) }); };
  const p = window.lkRoom.remoteParticipants.get('__W__');
  p.audioTrackPublications.set('A1', { trackSid: 'TR_1', track: { getRTCStatsReport: async () => {
    if (!window.__stall) n += 1;
    return new Map([['x', { type: 'inbound-rtp', kind: 'audio', totalSamplesReceived: n * 240000, concealedSamples: n * 4800,
      silentConcealedSamples: 0, concealmentEvents: n * 2, insertedSamplesForDeceleration: n * 9600,
      removedSamplesForAcceleration: n * 480, packetsReceived: n * 250, packetsLost: n * 3, jitter: 0.0072,
      jitterBufferDelay: n * 1500, jitterBufferEmittedCount: n * 24000 }]]); } } }); }""".replace("__W__", WORKER)


def stats(page) -> list[dict]:
    return [s for s in page.evaluate("() => window.__sent") if s["topic"] == "client.audio.stats"]


def main() -> int:
    srv, base = _serve()
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            ctx = br.new_context(locale="de-DE", permissions=["microphone"], viewport={"width": 1280, "height": 800})
            ctx.add_init_script("try { localStorage.setItem('vh-purpose-dismissed-v1', '1'); } catch (_) {}")
            page = ctx.new_page()
            errs: list[str] = []
            page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errs.append(str(e)))
            base_t._route(page, {"logged_in": False, "live": False, "acct": "", "puts": []})
            page.goto(base + f"/r/{ROOM}?go=1")
            page.wait_for_selector("#vh-join-gate", timeout=15000)
            page.click("#vh-join-gate")
            page.wait_for_function("() => window.lkRoom && window.lkRoom.state === 'connected'", timeout=10000)
            page.evaluate(f"() => window.lkRoom._agentJoin('{WORKER}')")
            page.evaluate(TRACK)
            page.wait_for_timeout(5800)
            ck("baseline: first interval sends nothing", not stats(page), str(stats(page)))
            page.wait_for_timeout(5000)
            sent = stats(page)
            ck("packet after 2nd interval", len(sent) == 1, str(sent))
            if sent:
                s = sent[0]
                ck("only to worker, lossy", s["dest"] == [WORKER] and s["reliable"] is False, str(s))
                o = s["obj"]
                ck("deltas not sums", o["recv"] == 240000 and o["concealed"] == 4800 and o["insert"] == 9600
                   and o["remove"] == 480 and o["pkts"] == 250 and o["lost"] == 3 and o["events"] == 2, str(o))
                ck("jitter buffer ms", abs(o["jb_ms"] - 62.5) < 0.01 and abs(o["jitter_ms"] - 7.2) < 0.01, str(o))
                ck("owner", o["owner"] == WORKER, str(o))
            page.evaluate("() => { window.__stall = true; }")
            n = len(stats(page))
            page.wait_for_timeout(5500)
            ck("stalled track sends nothing", len(stats(page)) == n)
            page.evaluate("() => { window.__stall = false; }")
            page.wait_for_timeout(5500)
            ck("moving again sends again", len(stats(page)) > n)
            page.evaluate("() => window.lkRoom.disconnect()")
            page.wait_for_timeout(400)
            n = len(stats(page))
            page.wait_for_timeout(5500)
            ck("no packets after hangup", len(stats(page)) == n)
            ck("console", not errs, "; ".join(errs[:3]))
            br.close()
    finally:
        srv.shutdown()
    print(f"{'OK' if not base_t.fails else 'FAILED'}: {len(base_t.fails)} failed check(s)")
    return 1 if base_t.fails else 0


if __name__ == "__main__":
    sys.exit(main())
