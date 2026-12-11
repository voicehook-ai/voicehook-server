"""E2E Ton aus (iOS-Meldung Produktentscheidung 09.10.): "Ton aus" muss ALLE Remote-<audio> stumm schalten,
auch Tracks, die erst nach dem Klick abonniert werden, und beim Wieder-an alle zurück.

Vorher: nur das <audio> des zuletzt abonnierten Tracks wurde muted (lkAudioEl); ein neuer
Track spielte laut, obwohl der Knopf "aus" zeigte.

Echter lokaler livekit-server, ein Python-Peer (Kind AGENT, wie Delta) und ein zweiter
Peer veröffentlichen Sinus-Audio. Geprüft in Chromium (1280 und 390 Handy-Layout) und WebKit (iPhone 13, falls der Host es kann):

  base     erster Track -> <audio> nicht stumm
  off      Klick Ton aus -> alle Remote-<audio> muted, Knopf .muted
  newtrack zweiter Peer veröffentlicht danach -> neues <audio> sofort muted
  repub    erster Peer veröffentlicht neu (neuer Track) -> muted, alte Elemente entfernt
  on       Klick Ton an -> alle wieder hörbar (muted false)
  errors   0 Console-Errors

Lauf: python3 tests/e2e/speaker_mute.py [shot_dir]   (Exit 0 = grün)
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import multi_operator_ui as mo  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

SHOTS = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("VH_SHOTS")
FAIL: list[str] = []
SECOND = "voice-ai-second"

# livekit-dummy-audio-el: stilles Element, das livekit-client in Safari/WebKit für die
# Audio-Sitzung anlegt (MediaStreamDestination, kein Remote-Ton) -> nicht mitzählen.
AUDIO_JS = """() => [...document.querySelectorAll('audio')].filter(a => a.srcObject && a.isConnected && a.id !== 'livekit-dummy-audio-el')
  .map(a => ({ muted: a.muted, live: a.srcObject.getAudioTracks().some(t => t.readyState === 'live') }))"""


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        FAIL.append(what)


class Speakers(mo.Peers):
    """Worker-Ersatz (Kind AGENT) und zweiter Sprecher, beide mit Sinus-Audio."""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.pubs: dict[str, object] = {}
        self.running = True

    async def join_all(self) -> None:
        await self._join(mo.WORKER, agent=True)

    async def publish(self, ident: str, freq: float = 440.0) -> None:
        from livekit import rtc

        if ident not in self.rooms:
            await self._join(ident, agent=True)
        room = self.rooms[ident]
        src = rtc.AudioSource(48000, 1)
        track = rtc.LocalAudioTrack.create_audio_track(f"tts-{ident}-{int(time.time() * 1000)}", src)
        pub = await room.local_participant.publish_track(
            track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
        self.pubs[ident] = pub
        self.loop.create_task(self._tone(src, ident, pub.sid, freq))

    async def _tone(self, src, ident: str, sid: str, freq: float) -> None:
        from livekit import rtc

        n, i = 480, 0
        while self.running and getattr(self.pubs.get(ident), "sid", None) == sid:
            frame = rtc.AudioFrame.create(48000, 1, n)
            data = frame.data
            for k in range(n):
                data[k] = int(8000 * math.sin(2 * math.pi * freq * (i + k) / 48000))
            i += n
            await src.capture_frame(frame)
            await asyncio.sleep(0.005)

    async def unpublish(self, ident: str) -> None:
        pub = self.pubs.pop(ident, None)
        if pub is not None:
            await self.rooms[ident].local_participant.unpublish_track(pub.sid)


def run(browser_type, name: str, ctx_kw: dict, lk_url: str, base: str) -> None:
    peers = Speakers(lk_url)
    browser = browser_type.launch(**({"args": ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"]}
                                     if browser_type.name == "chromium" else {}))
    ctx = browser.new_context(locale="de-DE", **ctx_kw, permissions=["microphone"])  # WebKit: Mock-Mikrofon
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        mo._route(page, lk_url)
        page.goto(base + f"/r/{mo.ROOM}?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 20000)
        peers.run(peers.join_all())
        peers.run(peers.publish(mo.WORKER, 440))
        page.wait_for_function(f"() => ({AUDIO_JS})().length >= 1", timeout=15000)
        a = page.evaluate(AUDIO_JS)
        check(len(a) == 1 and not a[0]["muted"], f"{name} base: ein <audio>, hörbar {a}")
        page.wait_for_selector("#btn-speaker:not([hidden])", timeout=10000)
        page.click("#btn-speaker")
        time.sleep(0.3)
        a = page.evaluate(AUDIO_JS)
        cls = page.get_attribute("#btn-speaker", "class") or ""
        check(a and all(x["muted"] for x in a) and "muted" in cls, f"{name} off: alle muted {a}")
        # neuer Track NACH dem Klick (zweiter Sprecher)
        peers.run(peers.publish(SECOND, 660))
        page.wait_for_function(f"() => ({AUDIO_JS})().length >= 2", timeout=15000)
        time.sleep(0.3)
        a = page.evaluate(AUDIO_JS)
        check(len(a) == 2 and all(x["muted"] for x in a), f"{name} newtrack: neues <audio> sofort muted {a}")
        # Delta veröffentlicht neu (neuer Track, wie nach einem Worker-Neustart)
        peers.run(peers.unpublish(mo.WORKER))
        peers.run(peers.publish(mo.WORKER, 520))
        time.sleep(1.5)
        a = page.evaluate(AUDIO_JS)
        check(len(a) == 2 and all(x["muted"] for x in a), f"{name} repub: neu veröffentlicht muted, alte weg {a}")
        if SHOTS:
            page.screenshot(path=os.path.join(SHOTS, f"speaker_{name}_aus.png"))
        page.click("#btn-speaker")
        time.sleep(0.3)
        a = page.evaluate(AUDIO_JS)
        cls = page.get_attribute("#btn-speaker", "class") or ""
        check(len(a) == 2 and not any(x["muted"] for x in a) and "muted" not in cls, f"{name} on: alle hörbar {a}")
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
            try:
                run(pw.webkit, "webkit_iphone", dict(pw.devices["iPhone 13"]), lk_url, base)
            except Exception as e:  # noqa: BLE001
                # WebKit braucht Systembibliotheken (playwright install-deps webkit, root)
                if "missing dependencies" not in str(e):
                    raise
                print("SKIP webkit_iphone: Host ohne WebKit-Abhängigkeiten (playwright install-deps webkit, "
                      "oder PLAYWRIGHT_BROWSERS_PATH auf eine Kopie mit sys/lib)")
    finally:
        web.shutdown()
        proc.terminate()
    print("GRÜN" if not FAIL else f"ROT: {len(FAIL)} Fehler")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
