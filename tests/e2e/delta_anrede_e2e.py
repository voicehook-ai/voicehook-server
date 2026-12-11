"""E2E (echter livekit-server, Browser /en, echte relay-Handler): der Mensch spricht Delta
direkt an, zwei Agenten im Call (FHQL 10.10.2026, STT schrieb "Data").

  takt    "Data, keep me updated on board and activity." -> Regler springt sichtbar auf Live
          (Bestätigung im Browser), Worker live, Delta sagt den festen Bestätigungssatz
  panel   "Delta, show me the status board." -> Board-Panel offen
  status  "Delta, what is dev2 doing right now?" -> Delta-Turn (kein fester Satz),
          KEIN operator.status_request bei den Agenten
  task    "Delta, deploy the app." -> "I'm checking that right now." (never refuses)
  wake    während all dessen erhält kein Agent eine status_request
0 Console-Errors.

Lauf: python3 tests/e2e/delta_anrede_e2e.py   (Exit 0 = grün)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

os.environ.setdefault("VOICEHOOK_STATUS_TAKT_QUIET_S", "0.3")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import status_takt_regler_ui as base  # noqa: E402
import takt_two_agents_en as two  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from agent import lang as call_lang  # noqa: E402

mo = base.mo


class Peers(two.Peers):
    def __init__(self, url: str) -> None:
        super().__init__(url)
        self.got: list[tuple[str, str]] = []   # (Agent, Topic), nur Metadaten

    async def voice_any(self, text: str) -> bool:
        """Nutzer-Turn über den echten Handler; True = Delta hat ihn selbst bedient."""
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from livekit.agents import StopResponse
        try:
            await self.agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(text_content=text))
        except StopResponse:
            return True
        return False

    async def join_two(self) -> None:
        await super().join_two()
        for ident in (two.DEV2, two.PROMO):
            room = self.rooms[ident]
            room.on("data_received", lambda pkt, _i=ident: self.got.append((_i, pkt.topic)))


def _wait(fn, limit: float = 8.0, what: str = ""):  # noqa: ANN202
    t0 = time.time()
    last = None
    while time.time() - t0 < limit:
        last = fn()
        if last:
            return last
        time.sleep(0.1)
    raise AssertionError(f"Timeout: {what} (zuletzt {last})")


def run() -> int:
    call_lang.set_current("en")
    proc, lk_url, tmp = mo._start_lk()
    srv, srv_base = base._serve()
    notes, ok = [], True
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            ctx = browser.new_context(permissions=["microphone"], locale="en-US", viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            errors: list[str] = []
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            mo._route(page, lk_url)
            peers = Peers(lk_url)
            try:
                base._open(page, srv_base, "en")
                peers.run(peers.join_worker())
                peers.run(peers.join_two())
                time.sleep(1.0)  # Beitritts-Callbacks des Worker-Ersatzes abwarten (setzen je einen Operator)
                peers.run(peers.h.on_agent_presence(True, "Promo-Agent", operators=[two.DEV2, two.PROMO]))
                base._shown(page, "two agents")
                time.sleep(1.0)
                peers.run(peers.send(two.DEV2, "operator.status", {"doing": "builds the login fix", "open": [], "done": []}))
                time.sleep(0.5)
                # takt
                n_said = len(peers.session.said)
                assert peers.run(peers.voice_any("Data, keep me updated on board and activity.")), "takt nicht erkannt"
                _wait(lambda: peers._takt_state()["stage"] == "live", what="Worker live")
                ok_txt = _wait(lambda: page.evaluate("() => { const o = document.getElementById('vh-takt-ok'); return o && !o.hidden && o.textContent; }"),
                               what="Bestätigung im Browser")
                assert ok_txt == "Saved: Delta now gives live status updates.", ok_txt
                on = page.evaluate("() => [...document.querySelectorAll('#vh-takt-seg .vh-takt-s')].filter(b => b.getAttribute('aria-checked') === 'true').map(b => b.dataset.takt)")
                assert on == ["live"], on
                assert peers.session.said[n_said:] == ["Alright, I'll only speak up when something happens."], peers.session.said[n_said:]
                notes.append("takt: Data, keep me updated -> Live, Regler sprang mit")
                # panel
                assert peers.run(peers.voice_any("Delta, show me the status board.")), "panel nicht erkannt"
                _wait(lambda: page.evaluate("() => !document.getElementById('vh-opp-board').hidden"), what="Board offen")
                notes.append("panel: Board offen")
                # status: Delta antwortet, kein Agent geweckt
                assert not peers.run(peers.voice_any("Delta, what is dev2 doing right now?")), "Statusfrage als Steuerphrase behandelt"
                peers.run(peers.h.on_user_text("Delta, what is dev2 doing right now?"))
                # task
                n_said = len(peers.session.said)
                assert peers.run(peers.voice_any("Delta, deploy the app.")), "Auftrag nicht verwiesen"
                assert peers.session.said[n_said:] == ["I'm checking that right now."], peers.session.said[n_said:]
                notes.append("task: Verweis an dev2 oder Promo-Agent")
                time.sleep(1.0)
                woken = [g for g in peers.got if g[1] == "operator.status_request"]
                assert not woken, f"Agent geweckt: {woken}"
                # Positivkontrolle: ohne Anrede geht die Nachfrage an die Agenten
                peers.run(peers.h.on_user_text("What is dev2 doing right now?"))
                _wait(lambda: [g for g in peers.got if g[1] == "operator.status_request"], what="Positivkontrolle status_request")
                notes.append("kein Agent geweckt (Positivkontrolle ohne Anrede: status_request kommt an)")
                assert not errors, f"Console-Errors {errors[:5]}"
            finally:
                peers.run(peers.close())
                ctx.close()
            browser.close()
    except Exception as e:  # noqa: BLE001
        ok = False
        notes.append(f"FAIL {e!r}"[:700])
    finally:
        srv.shutdown()
        proc.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    print(("PASS " if ok else "FAIL ") + "; ".join(notes))
    print(json.dumps({"pass": int(ok), "total": 1}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
