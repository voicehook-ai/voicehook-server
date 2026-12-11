"""E2E (echter livekit-server, echter Browser, echte relay-Handler): Status-Takt im
englischen Call mit ZWEI Agenten (FHQL 10.10.2026, Inhaber: "Delta is not updating me at all").

Ablauf (EN-Seite /en, 1280): Call, Worker (relay-Handler, Stimme Attrappe), zwei Agenten
"dev2" und "Promo-Agent" mit eigenem Board.
  live    Regler "Live": dev2 wechselt doing -> Delta-Turn auf Englisch mit "dev2" und genau
          dieser Info; dann Promo-Agent -> Turn mit "Promo-Agent", nie das Label des anderen
  abort   Barge-in, bevor ein Ton kam (agent_state thinking) -> Ansage kommt danach noch einmal
  5min    Regler "Every 5 min" (Takt per Env 4 s): Board 3 s vor dem Takt -> Ansage am Takt
          (vorher: älter als 60 s nie, im echten Takt also praktisch nie)
0 Console-Errors.

Lauf: python3 tests/e2e/takt_two_agents_en.py   (Exit 0 = grün)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

os.environ["VOICEHOOK_STATUS_TAKT_5MIN_S"] = "4"
os.environ.setdefault("VOICEHOOK_STATUS_TAKT_QUIET_S", "0.3")
os.environ.setdefault("VOICEHOOK_STATUS_TAKT_EVENT_S", "2")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import status_takt_regler_ui as base  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from agent import lang as call_lang  # noqa: E402
from agent.statustakt import TAKT_MARK  # noqa: E402

mo = base.mo
DEV2, PROMO = "dev2-bridge-0ad4", "promo-cli-77aa"


class Peers(base.Peers):
    async def join_two(self) -> None:
        await self._join(DEV2, name="dev2", attrs={"vh.role": "agent", "vh.name": "dev2", "vh.model": "opus-5-5"})
        await self._join(PROMO, name="Promo-Agent", attrs={"vh.role": "agent", "vh.name": "Promo-Agent"})
        for op in (DEV2, PROMO):
            self.beat[op] = True
            self.loop.create_task(self._beat(op))

    def takt_turns(self) -> list[str]:
        return [r.instructions for r in self.session.replies if (r.instructions or "").startswith(TAKT_MARK)]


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
                peers.run(peers.h.on_agent_presence(True, "Promo-Agent", operators=[DEV2, PROMO]))
                base._shown(page, "two agents")
                # live
                base._tap(page, "live")
                _wait(lambda: peers._takt_state()["stage"] == "live", what="Worker live")
                peers.run(peers.send(DEV2, "operator.status", {"doing": "builds the login fix", "open": [], "done": []}))
                t1 = _wait(lambda: peers.takt_turns(), what="Ansage dev2")[-1]
                assert "dev2" in t1 and "builds the login fix" in t1 and "Promo-Agent" not in t1 and "your agent" not in t1.lower(), t1
                assert t1.startswith(TAKT_MARK + " On your own"), f"nicht EN: {t1[:80]}"
                for h in list(peers.session.handles):
                    h.finish()
                time.sleep(2.5)  # Ereignis-Abstand (Env 2 s)
                peers.run(peers.send(PROMO, "operator.status", {"doing": "waits for approval", "open": [], "done": []}))
                t2 = _wait(lambda: len(peers.takt_turns()) >= 2 and peers.takt_turns()[-1], what="Ansage Promo-Agent")
                assert "Promo-Agent" in t2 and "waits for approval" in t2 and "dev2" not in t2, t2
                notes.append("live: dev2 und Promo-Agent je mit eigenem Label, EN")
                for h in list(peers.session.handles):
                    h.finish()
                # abort before audio -> nochmal
                time.sleep(2.5)
                n = len(peers.takt_turns())
                peers.session.agent_state = "listening"
                peers.run(peers.send(DEV2, "operator.status", {"doing": "runs the tests", "open": [], "done": []}))
                _wait(lambda: len(peers.takt_turns()) > n, what="Ansage vor Abbruch")
                peers.session.agent_state = "thinking"
                from types import SimpleNamespace
                peers.h.on_user_state(SimpleNamespace(old_state="listening", new_state="speaking"))
                peers.h.on_user_state(SimpleNamespace(old_state="speaking", new_state="listening"))
                peers.session.agent_state = "listening"
                t3 = _wait(lambda: len(peers.takt_turns()) > n + 1 and peers.takt_turns()[-1], what="Ansage nach Abbruch ohne Ton")
                assert "runs the tests" in t3 and "dev2" in t3, t3
                notes.append("Abbruch ohne Ton: Ansage kommt noch einmal")
                for h in list(peers.session.handles):
                    h.finish()
                # 5min (Env 4 s)
                base._tap(page, "5min")
                _wait(lambda: peers._takt_state()["stage"] == "5min", what="Worker 5min")
                n = len(peers.takt_turns())
                time.sleep(1.0)
                peers.run(peers.send(PROMO, "operator.status", {"doing": "drafts the post", "open": [], "done": []}))
                t4 = _wait(lambda: len(peers.takt_turns()) > n and peers.takt_turns()[-1], limit=10, what="Ansage am 5-Min-Takt")
                assert "Promo-Agent" in t4 and "drafts the post" in t4, t4
                notes.append("5min: Ansage am Takt mit Label")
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
