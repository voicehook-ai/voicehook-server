"""E2E Ton nach Delta-Wechsel (Vorfall 20.10.2026 flux-ember-tide-NETK): nach dem Deploy-Handover
(handover.py, make-before-break: neuer Delta kommt, alter wird entfernt) hörte der Mensch nichts mehr,
obwohl der neue Delta sprach (operator.say state=spoken).

Echter lokaler livekit-server, echter livekit-client im Browser, zwei Python-Peers (Kind AGENT,
Identität agent-AJ_*, wie Delta blue/green) veröffentlichen Sinus-Audio. Ablauf wie im Call:

  base      alter Delta spricht -> sein <audio> spielt (nicht muted, nicht paused, Bytes fließen)
  offon     Ton aus, Ton an (wie Inhaber 11:56:05/06) -> wieder hörbar
  takeover  neuer Delta kommt dazu und spricht, alter wird aus dem Raum entfernt
            (RemoveParticipant wie `handover after`) -> der Ton des NEUEN Deltas spielt
  offon2    Ton aus/an nach dem Wechsel -> neuer Delta hörbar
  errors    0 Console-Errors (404 der fehlenden /api-Routen ausgenommen)

Lauf: LIVEKIT_SERVER_BIN=... python tests/e2e/audio_handover.py [shot_dir]   (Exit 0 = grün)
Regressionstest, kein Repro: auf main grün (die Ursache des Vorfalls war Gemini 402, nicht der Ton).
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import multi_operator_ui as mo  # noqa: E402
import speaker_mute as sm  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SHOTS = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("VH_SHOTS")
FAIL: list[str] = []
OLD, NEW = "agent-AJ_oldBlue1", "agent-AJ_newGreen2"

# je Remote-Track des Teilnehmers: hängt ein <audio> im DOM, spielt es, ist es hörbar
PLAY_JS = """async (ident) => {
  const p = window.lkRoom && window.lkRoom.remoteParticipants.get(ident);
  if (!p) return { present: false };
  const out = { present: true, tracks: [] };
  for (const pub of p.audioTrackPublications.values()) {
    const t = pub.track;
    const els = t ? (t.attachedElements || []) : [];
    let bytes = null;
    try { const st = t && await t.getReceiverStats(); bytes = st ? st.bytesReceived : null; } catch (_) {}
    out.tracks.push({ subscribed: !!pub.isSubscribed, enabled: pub.isEnabled,
      els: els.map(e => ({ inDom: e.isConnected, muted: e.muted, paused: e.paused, vol: e.volume,
                           live: !!(e.srcObject && e.srcObject.getAudioTracks().some(x => x.readyState === 'live' && x.enabled)) })),
      bytes });
  }
  out.canPlay = window.lkRoom.canPlaybackAudio;
  return out;
}"""


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        FAIL.append(what)


def audible(page, ident: str, wait: float = 20.0) -> tuple[bool, dict]:
    """Hörbar = abonniert, genau ein <audio> im DOM, nicht muted, nicht paused, Bytes wachsen."""
    end = time.time() + wait
    st: dict = {}
    while time.time() < end:
        st = page.evaluate(PLAY_JS, ident)
        tr = (st.get("tracks") or [None])[0] if st.get("present") else None
        if tr and tr["subscribed"] and tr["els"]:
            b0 = tr["bytes"] or 0
            time.sleep(0.6)
            st = page.evaluate(PLAY_JS, ident)
            tr = (st.get("tracks") or [None])[0]
            els = [e for e in tr["els"] if e["inDom"]]
            ok = (bool(els) and all(not e["muted"] and not e["paused"] and e["live"] and e["vol"] > 0 for e in els)
                  and (tr["bytes"] or 0) > b0 and st.get("canPlay") is not False)
            if ok:
                return True, st
        time.sleep(0.3)
    return False, st


def speaker(page) -> None:
    page.click("#btn-speaker")
    time.sleep(0.4)


def run(browser_type, name: str, ctx_kw: dict, lk_url: str, base: str) -> None:
    peers = sm.Speakers(lk_url)
    browser = browser_type.launch(**({"args": ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"]}
                                     if browser_type.name == "chromium" else {}))
    ctx = browser.new_context(locale="de-DE", **ctx_kw, permissions=["microphone"])
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "404" not in m.text else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        mo._route(page, lk_url)
        page.goto(base + f"/r/{mo.ROOM}?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 20000)
        peers.run(peers.publish(OLD, 440))
        ok, st = audible(page, OLD)
        check(ok, f"{name} base: alter Delta hörbar {st}")
        page.wait_for_selector("#btn-speaker:not([hidden])", timeout=10000)
        speaker(page)
        speaker(page)
        ok, st = audible(page, OLD)
        check(ok, f"{name} offon: nach Ton aus/an hörbar {st}")
        # Handover: neuer Delta sitzt VOR dem Entfernen des alten im Raum (make-before-break)
        peers.run(peers.publish(NEW, 660))
        time.sleep(1.0)
        peers.run(peers.leave(OLD))
        mo._wait(page, f"() => !window.lkRoom.remoteParticipants.get('{OLD}')", 15000)
        time.sleep(1.0)
        ok, st = audible(page, NEW)
        check(ok, f"{name} takeover: neuer Delta hörbar {st}")
        speaker(page)
        speaker(page)
        ok, st = audible(page, NEW)
        check(ok, f"{name} offon2: nach Wechsel und Ton aus/an hörbar {st}")
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"audio_handover_{name}.png"))
        check(not errors, f"{name} 0 Console-Errors {errors[:3]}")
    finally:
        peers.running = False
        with contextlib.suppress(Exception):
            peers.run(peers.close())
        ctx.close()
        browser.close()


def main() -> int:
    proc, lk_url, _ = mo._start_lk()
    web, base = mo._serve(lk_url)
    try:
        with sync_playwright() as pw:
            run(pw.chromium, "chromium_1280", {"viewport": {"width": 1280, "height": 800}}, lk_url, base)
            run(pw.chromium, "chromium_390", {"viewport": {"width": 390, "height": 844}, "has_touch": True,
                                              "is_mobile": True, "device_scale_factor": 3}, lk_url, base)
    finally:
        web.shutdown()
        proc.terminate()
    print("GRÜN" if not FAIL else f"ROT: {len(FAIL)} Fehler")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
