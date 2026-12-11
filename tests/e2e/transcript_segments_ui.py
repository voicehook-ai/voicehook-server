"""E2E Transkript-Segmente im Browser (fix/live-user-priority, Produktentscheidung 06.10.2026).

Echter lokaler livekit-server + echter livekit-client im Browser (voice.html), ein
Worker-Ersatz (Kind AGENT) sendet `transcript` genau in der Reihenfolge, die der Worker
liefert (gemessen mit tests/e2e/live_user_priority.py):

  live    Nutzer-Zwischenfassungen (final:false, id GI_*, t = Sprechbeginn) während er
          spricht, dann Deltas Antwort, das finale Nutzer-Transkript erst DANACH (Gemini
          schickt es mit turn_complete), dann eine Operator-Zeile.
  normal  Deepgram: interim -> final je Segment, Delta, neues Segment (interim).

Geprüft je Viewport 390 und 1280:
  interim   Nutzerzeile erscheint schon bei der ersten Zwischenfassung, gedimmt/kursiv
  inplace   gleiche id -> dieselbe Zeile wird aktualisiert (keine Zusatzzeilen)
  order     Nutzer vor Deltas Antwort, obwohl sein Final später ankommt (Sortierung nach t)
  names     getrennte Zeilen mit Namen (Inhaber / Delta / Claude)
  legacy    Payload ohne id/t erzeugt wie bisher eine eigene Zeile
0 Console-Errors.

Lauf: python3 tests/e2e/transcript_segments_ui.py [shot_dir]   (Exit 0 = grün)
Env wie multi_operator_ui.py (LIVEKIT_SERVER_BIN, VH_WEB_DIR für die Positivkontrolle).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).parent))
import multi_operator_ui as mo  # noqa: E402

ROWS_JS = """() => [...document.querySelectorAll('#vh-transcript .vh-tr-row')]
  .filter(r => !r.classList.contains('system'))
  .map(r => ({ cls: r.className, seg: r.dataset.seg || '', interim: r.classList.contains('vh-tr-interim'),
               text: r.querySelector('.vh-tr-txt').textContent,
               style: getComputedStyle(r.querySelector('.vh-tr-txt')).fontStyle }))"""


class Peers(mo.Peers):
    async def join_all(self) -> None:
        await self._join(mo.WORKER, agent=True)
        await self._join(mo.CLAUDE, name="Claude", attrs={"vh.role": "agent", "vh.name": "Claude",
                                                          "vh.model": "opus-5-5"})


def _rows(page) -> list[dict]:
    return page.evaluate(ROWS_JS)


def _send(peers: Peers, obj: dict) -> None:
    peers.run(peers.send(mo.WORKER, "transcript", obj))


def _scenario_live(page, peers: Peers, base_n: int, tag: str) -> None:
    t0 = time.time() - 10  # Sprechbeginn liegt zurück (t sind Serverzeiten der Vergangenheit)
    uid, aid, oid = f"GI_{tag}", f"GR_{tag}a", f"GR_{tag}b"
    _send(peers, {"role": "user", "text": "Sag mal,", "id": uid, "t": t0, "final": False, "speaker": "Inhaber"})
    mo._wait(page, f"() => ({ROWS_JS})().length === {base_n + 1}")
    r = _rows(page)[-1]
    assert r["interim"] and r["style"] == "italic" and "Sag mal" in r["text"], ("interim", r)
    _send(peers, {"role": "user", "text": "Sag mal, was ist die Hauptstadt", "id": uid, "t": t0,
                  "final": False, "speaker": "Inhaber"})
    mo._wait(page, f"() => ({ROWS_JS})().slice(-1)[0].text.includes('Hauptstadt')")
    assert len(_rows(page)) == base_n + 1, ("inplace", _rows(page))
    _send(peers, {"role": "agent", "text": "Paris.", "id": aid, "t": t0 + 4.2, "final": True, "speaker": "Delta"})
    mo._wait(page, f"() => ({ROWS_JS})().length === {base_n + 2}")
    _send(peers, {"role": "user", "text": "Sag mal, was ist die Hauptstadt von Frankreich?", "id": uid,
                  "t": t0, "final": True, "speaker": "Inhaber"})
    mo._wait(page, f"() => ({ROWS_JS})().some(x => x.text.includes('Frankreich'))")
    _send(peers, {"role": "operator", "text": "Deploy ist fertig.", "id": oid, "t": t0 + 7.0, "final": True,
                  "speaker": "Claude", "op": mo.CLAUDE})
    mo._wait(page, f"() => ({ROWS_JS})().length === {base_n + 3}")
    rows = _rows(page)[base_n:]
    assert [x["text"].split(":")[0] for x in rows] == ["Inhaber", "Delta", "Claude"], ("order/names", rows)
    assert not rows[0]["interim"] and "Frankreich" in rows[0]["text"], ("final", rows[0])


def _scenario_normal(page, peers: Peers, base_n: int, tag: str) -> None:
    t0 = time.time()
    u1, u2, a1 = f"u-{tag}1", f"u-{tag}2", f"a-{tag}1"
    _send(peers, {"role": "user", "text": "Hallo", "id": u1, "t": t0, "final": False, "speaker": "Inhaber"})
    mo._wait(page, f"() => ({ROWS_JS})().length === {base_n + 1}")
    assert _rows(page)[-1]["interim"], ("interim normal", _rows(page)[-1])
    _send(peers, {"role": "user", "text": "Hallo Delta.", "id": u1, "t": t0, "final": True, "speaker": "Inhaber"})
    mo._wait(page, f"() => !({ROWS_JS})().slice(-1)[0].interim")
    _send(peers, {"role": "agent", "text": "Hallo Inhaber!", "id": a1, "t": t0 + 1.5, "final": True, "speaker": "Delta"})
    _send(peers, {"role": "user", "text": "Und", "id": u2, "t": t0 + 3.0, "final": False, "speaker": "Inhaber"})
    mo._wait(page, f"() => ({ROWS_JS})().length === {base_n + 3}")
    rows = _rows(page)[base_n:]
    assert [x["text"].split(":")[0] for x in rows] == ["Inhaber", "Delta", "Inhaber"], ("normal order", rows)
    assert [x["interim"] for x in rows] == [False, False, True], ("normal interim", rows)
    # legacy: ohne id/t -> eigene Zeile wie bisher
    _send(peers, {"role": "agent", "text": "Alte Zeile.", "speaker": "Delta"})
    mo._wait(page, f"() => ({ROWS_JS})().length === {base_n + 4}")


def _one(browser, base: str, lk_url: str, peers: Peers, w: int, h: int, shot_dir) -> str:
    ctx = browser.new_context(permissions=["microphone"], locale="de-DE", viewport={"width": w, "height": h})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    try:
        page.goto(base + f"/r/{mo.ROOM}?go=1")
        page.wait_for_selector("#vh-join-gate", timeout=15000)
        page.click("#vh-join-gate")
        mo._wait(page, "() => window.lkRoom && window.lkRoom.state === 'connected'", 15000)
        peers.run(peers.join_all())
        time.sleep(1.0)
        _scenario_live(page, peers, len(_rows(page)), f"{w}")
        mo._shot(page, shot_dir, f"{w}_live.png")
        _scenario_normal(page, peers, len(_rows(page)), f"{w}")
        mo._shot(page, shot_dir, f"{w}_normal.png")
        errs = [e for e in errors if "favicon" not in e]
        assert not errs, ("console", errs[:5])
        return ""
    except Exception as e:  # noqa: BLE001
        mo._shot(page, shot_dir, f"{w}_fail.png")
        return f"{e!r} | console={errors[:5]}"
    finally:
        ctx.close()


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    results = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for w, h in ((390, 844), (1280, 800)):
                peers = Peers(lk_url)
                try:
                    err = _one(browser, base, lk_url, peers, w, h, shot_dir)
                finally:
                    peers.run(peers.close())
                results.append((w, not err, err or "interim/inplace/order/names/legacy ok, 0 Console-Errors"))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    for w, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {w}px: {detail}")
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
