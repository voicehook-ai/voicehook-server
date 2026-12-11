"""E2E Einladung und Sprache (Produktentscheidung 10.10.: "kopierter Invite zweimal englisch, obwohl auf
DE umgestellt"). Ursache: der Text wurde beim Call-Start gebaut und bei jedem Kopieren
wiederverwendet; im Call schaltet die Oberfläche erst nach dem Auflegen um.

Regel: Text = gewählte Sprache (im Call auch die vorgemerkte), ?lang= = Call-Sprache (vh.lang
des Raums); ohne Call beides die gewählte Sprache. Echter lokaler livekit-server, Raum mit
Metadaten wie vom Server angelegt. Je Breite 1280 und 390:

  de-call   Startseite DE -> "Deine KI hinzufügen": Zwischenablage deutsch, ohne lang=
  toggle    im Call DE -> EN -> DE umschalten, jeweils kopieren (Desktop Pill "+", Handy
            Kopieren-Knopf im Banner): Text folgt der Wahl, lang= bleibt die Call-Sprache
  en-call   Startseite EN -> neuer Call: englisch mit lang=en; im Call auf DE: Text deutsch,
            lang=en bleibt (der Agent muss Englisch sprechen)
  text      genau zwei Zeilen (Join-Link, Skill-Link), keine Werbezeile
  errors    0 Console-Errors

Lauf: python3 tests/e2e/invite_lang.py   (Exit 0 = grün)
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import multi_operator_ui as mo  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

FAIL: list[str] = []
DE = "Kannst du bitte meinem Voice-Call"
EN = "Could you please join my voice call"


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        FAIL.append(what)


async def _room(lk_url: str, room: str, lang: str) -> None:
    """Raum wie der Server ihn anlegt (CreateRoom mit vh.lang), vor dem Beitritt."""
    from livekit import api

    lk = api.LiveKitAPI(lk_url.replace("ws://", "http://"), mo.KEY, mo.SECRET)
    try:
        with __import__("contextlib").suppress(Exception):
            await lk.room.delete_room(api.DeleteRoomRequest(room=room))
        await lk.room.create_room(api.CreateRoomRequest(name=room, metadata=json.dumps({"vh.lang": lang})))
    finally:
        await lk.aclose()


def clip(page) -> str:
    return page.evaluate("() => navigator.clipboard.readText()")


def copy_now(page, phone: bool) -> str:
    page.evaluate("() => navigator.clipboard.writeText('')")
    if phone:
        page.click("#vh-invite-banner .vh-act-copy")
    else:
        page.click("#vh-pres-plus")
    page.wait_for_function("async () => (await navigator.clipboard.readText()).length > 0", timeout=5000)
    return clip(page)


def has_lang(t: str) -> bool:
    return "lang=en" in t


def run(pw, base: str, lk_url: str, w: int, h: int, start_lang: str) -> None:
    tag = f"{start_lang}_{w}"
    t = threading.Thread(target=lambda: asyncio.run(_room(lk_url, mo.ROOM, start_lang)))  # Playwright belegt die Loop
    t.start()
    t.join(30)
    browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
    ctx = browser.new_context(locale="de-DE", viewport={"width": w, "height": h},
                              permissions=["microphone", "clipboard-read", "clipboard-write"])
    ctx.add_init_script(f"try {{ localStorage.setItem('vh.lang', '{start_lang}'); }} catch (e) {{}}")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        mo._route(page, lk_url)
        tok = {"token": mo._token(mo.HOST), "url": lk_url, "room": mo.ROOM, "identity": mo.HOST,
               "invite_url": f"https://voicehook.ai/r/{mo.ROOM}?invite=v1.abc.def"}
        page.route("**/api/invite-room", lambda r: r.fulfill(status=200, body=json.dumps(tok), content_type="application/json"))
        page.goto(base + "/")
        page.wait_for_selector("#btn-vh-call", timeout=15000)
        phone = page.evaluate("() => document.documentElement.classList.contains('vh-phone')")
        page.click("#btn-vh-call")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 20000)
        page.wait_for_function("() => window.VH_CALL_LANG", timeout=5000)
        time.sleep(1.0)
        first = clip(page)
        want_text = DE if start_lang == "de" else EN
        call_en = start_lang == "en"
        check(first.startswith(want_text) and has_lang(first) == call_en,
              f"{tag} Start: Zwischenablage {start_lang}, lang=en {call_en} ({first[:40]!r})")
        page.wait_for_selector("#vh-invite-banner .vh-act-copy" if phone else "#vh-pres-plus:not([hidden])", timeout=10000)
        seq = ["en", "de", "en", "de"] if start_lang == "de" else ["de", "en", "de"]
        for i, to in enumerate(seq):
            page.evaluate("() => { const cur = (window.VH_LANG); window.vhLangToggle(); }")
            got = copy_now(page, phone)
            want = DE if to == "de" else EN
            check(got.startswith(want) and has_lang(got) == call_en,
                  f"{tag} im Call auf {to} ({i + 1}.): Text {to}, lang=en {call_en} ({got[:40]!r} … {'lang=en' if has_lang(got) else 'ohne lang'})")
            ls = got.split("\n")
            # Produktentscheidung 17.10.: Werbezeile (utm_source=invite, e15) raus, nur Join- und Skill-Link.
            check(len(ls) == 2 and "/r/" in ls[0] and ls[1].startswith("Skill: ") and "utm_" not in got,
                  f"{tag} nur Join- und Skill-Link, keine Werbezeile ({ls[-1][:40]!r})")
            banner = page.evaluate("() => (document.getElementById('vh-invite-msg') || {}).textContent || ''")
            check(banner == got, f"{tag} Banner zeigt denselben Text wie kopiert ({to})")
        check(not errors, f"{tag} 0 Console-Errors {errors[:3]}")
    finally:
        ctx.close()
        browser.close()


def main() -> int:
    proc, lk_url, _ = mo._start_lk()
    web, base = mo._serve(lk_url)
    try:
        with sync_playwright() as pw:
            for w, h in ((1280, 800), (390, 844)):
                for start in ("de", "en"):
                    run(pw, base, lk_url, w, h, start)
    finally:
        web.shutdown()
        proc.terminate()
    print("GRÜN" if not FAIL else f"ROT: {len(FAIL)} Fehler", flush=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
