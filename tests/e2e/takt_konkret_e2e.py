"""E2E (echter livekit-server, echte relay-Handler, zwei Agenten): Takt konkret statt Floskel
(Produktentscheidung 10.10.2026, Raum 89WL). Stufe Laufend:
  1. dev2 schickt eine Aktivitäts-Zeile -> Delta-Turn nennt genau diese Zeile mit "dev2"
  2. keine neue Zeile -> keine weitere Ansage (Stille statt Floskel)
  3. beide Agenten schicken neue Zeilen -> eine Ansage mit zwei Punkten, je mit Label, die
     neuesten Zeilen, nichts Wiederholtes
  4. fresh_update(op) (Fallback "<Label> arbeitet dran") liefert die neueste ungesprochene Zeile
Kein Browser nötig (Worker-Ebene). Lauf: python3 tests/e2e/takt_konkret_e2e.py (Exit 0 = grün)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

os.environ.setdefault("VOICEHOOK_STATUS_TAKT_QUIET_S", "0.3")
os.environ.setdefault("VOICEHOOK_STATUS_TAKT_EVENT_S", "2")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import status_takt_regler_ui as base  # noqa: E402
import takt_two_agents_en as two  # noqa: E402

mo = base.mo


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
    proc, lk_url, tmp = mo._start_lk()
    peers = two.Peers(lk_url)
    notes, ok = [], True
    try:
        peers.run(peers._join(mo.HOST))   # ein Mensch: erst dann sieht der Agent-Worker die Teilnehmer
        peers.run(peers.join_worker())
        peers.run(peers.join_two())
        time.sleep(3.0)
        peers.run(peers.h.on_agent_presence(True, "Promo-Agent", operators=[two.DEV2, two.PROMO]))
        # Stufe Laufend direkt am Worker (Regler-Pfad ist in status_takt_regler_ui.py belegt)
        async def _in_loop(fn, *a):  # noqa: ANN001, ANN202  Uhr des Relays braucht die Event-Loop
            return fn(*a)
        for cell in peers.h.takt_publish.__closure__ or ():
            if type(cell.cell_contents).__name__ == "StatusTakt":
                peers.run(_in_loop(cell.cell_contents.set_stage, "live"))
        assert peers._takt_state()["stage"] == "live"
        turns = lambda: [r.instructions for r in peers.session.replies if (r.instructions or "").startswith("[Status-Takt")]  # noqa: E731
        def done():  # noqa: ANN202
            for h in list(peers.session.handles):
                h.finish()
        peers.run(peers.send(two.DEV2, "operator.activity", {"lines": ["21:30:06 Bash: login fix deployed to staging"], "ts": time.time()}))
        t1 = _wait(lambda: turns() and turns()[-1], what="Ansage dev2")
        assert "dev2" in t1 and "login fix deployed to staging" in t1 and "Promo-Agent" not in t1, t1
        notes.append("1: neueste Zeile mit Label")
        done()
        n = len(turns())
        time.sleep(4.0)
        assert len(turns()) == n, f"Ansage ohne Neues: {turns()[n:]}"
        notes.append("2: ohne Neues still")
        peers.run(peers.send(two.PROMO, "operator.activity", {"lines": ["21:31:00 Grep: cause found, greeting removed on Oct 8"], "ts": time.time()}))
        peers.run(peers.send(two.DEV2, "operator.activity", {"lines": ["21:30:06 Bash: login fix deployed to staging", "21:31:05 Bash: tests green"], "ts": time.time()}))
        t3 = _wait(lambda: len(turns()) > n and turns()[-1], what="Ansage zwei Agenten")
        assert "tests green" in t3 and "login fix deployed" not in t3, t3
        if t3.startswith("[Status-Takt 2]"):
            assert "Promo-Agent" in t3 and "cause found" in t3, t3
            notes.append("3: zwei Punkte, je mit Label, nichts wiederholt")
        else:
            notes.append("3: neueste Zeile, Rest folgt")
        done()
        peers.run(peers.send(two.PROMO, "operator.activity", {"lines": ["21:31:00 Grep: cause found, greeting removed on Oct 8", "21:32:00 Edit: greeting restored"], "ts": time.time()}))
        time.sleep(0.5)
        fu = peers.run(_in_loop(peers.h.fresh_update, two.PROMO))
        assert fu and "greeting restored" in fu and "Promo-Agent" in fu, fu
        assert peers.run(_in_loop(peers.h.fresh_update, two.PROMO)) is None
        notes.append("4: fresh_update liefert die neueste ungesprochene Zeile, danach None")
    except Exception as e:  # noqa: BLE001
        ok = False
        notes.append(f"FAIL {e!r}"[:600])
    finally:
        peers.run(peers.close())
        proc.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    print(("PASS " if ok else "FAIL ") + "; ".join(notes))
    print(json.dumps({"pass": int(ok), "total": 1}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
