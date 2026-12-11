"""E2E Helfer-Sessions über den Activity-Relay (Produktentscheidung 19.10.2026): echter lokaler
livekit-server, echter API-Server (in-process), echter Worker-Ersatz mit decisions.Hub (wie
decision_board.py), echter livekit-client im Browser. Kein bezahlter STT/TTS/LLM.

Ablauf
  main      Positivkontrolle: Agent dev2 (Label "Produkt To-dos") schickt Board und Feed, KEIN Helfer:
            Board, Aktivität und Entscheidungen ohne Helfer-Gruppe (.vh-grp = 0)
  relay     Relay-Token (Rechner "Mac"); zwei Helfer "Produkt Review" und "Ring-Lab": Feed-Zeilen
            (POST /api/activity/relay "<Session>: <Text>"), Boards (relay/status), eine Frage
            (relay/decide) vom ersten Helfer
  layout    320/390/1280 px (neuer Mensch je Lauf, Replay vom Worker-Ersatz und Brücke): in allen
            drei Panels steht der Agent oben, darunter je Helfer eine Gruppe "Helfer Mac: <Session>"
            (auch ohne eigene Frage bzw. ohne Board, Reihenfolge = erstes Auftreten),
            Farbe je Gruppe verschieden (Rahmen links), kein horizontaler Scroll, 0 Console-Errors
  answer    Klick "Ja" auf die Helfer-Frage: Antwort kommt NUR über GET relay/next (from = Helfer),
            nicht im next des Agenten, nicht beim anderen Helfer

Lauf: python3 tests/e2e/relay_helpers_ui.py [shot_dir]   (Exit 0 = grün)
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import decision_board as db  # noqa: E402  (setzt Env, Logging, sys.path)
import mobile_board_sheet as mb  # noqa: E402
import multi_operator_ui as mo  # noqa: E402

H1, H2 = "Produkt Review", "Ring-Lab"
Q = "Soll ich den Relay-PR heute mergen?"

GROUPS_JS = """(pid) => { const p = document.getElementById(pid); if (!p || p.hidden) return null;
  const body = p.querySelector('.vh-opp-body');
  const secs = [...body.querySelectorAll(':scope > .vh-opp-sec, :scope > .vh-grp')].map(s => ({
    grp: s.classList.contains('vh-grp'), helper: s.dataset.helper || null,
    head: (s.querySelector('.vh-opp-nm') || {}).textContent || '',
    border: s.classList.contains('vh-grp') ? getComputedStyle(s).borderLeftColor : null,
    headColor: getComputedStyle(s.querySelector('.vh-opp-who') || s).color,
    text: s.textContent }));
  const firstGrp = body.querySelector('.vh-grp');
  const mainDec = p.id === 'vh-opp-dec' ? [...body.querySelectorAll(':scope > .vh-opp-sec:not(.vh-grp) .vh-dec-q')].map(e => e.textContent) : null;
  return { secs, mainDec, nGrp: body.querySelectorAll('.vh-grp').length,
           firstIsGrp: !!(body.firstElementChild && body.firstElementChild.classList.contains('vh-grp')),
           grpBeforeMain: !!(firstGrp && [...body.children].indexOf(firstGrp) < [...body.children].findIndex(c => !c.classList.contains('vh-grp') && c.classList.contains('vh-opp-sec'))) }; }"""
HSCROLL_JS = "() => Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - window.innerWidth"


def _open(page, which: str) -> None:
    page.evaluate(f"() => window.vhOppSet('{which}', true)")
    pid = {"board": "vh-opp-board", "log": "vh-opp-log", "dec": "vh-opp-dec"}[which]
    page.wait_for_function(f"() => !document.getElementById('{pid}').hidden", timeout=8000)
    time.sleep(0.4)


def _relay(c, tok: str, path: str, body: dict):  # noqa: ANN001
    return c.post(f"/api/activity/relay{path}", headers={"Authorization": f"Bearer {tok}"}, json=body)


def _check_panels(page, ck, tag: str, shots, *, helpers: bool) -> None:
    for which, pid in (("board", "vh-opp-board"), ("log", "vh-opp-log"), ("dec", "vh-opp-dec")):
        _open(page, which)
        want = 2 if helpers else 0   # jede Helfer-Sektion in allen drei Panels (Produktentscheidung 19.10. abends)
        g = db._until(lambda pid=pid, want=want: (lambda x: x if x and x["nGrp"] == want else None)(page.evaluate(GROUPS_JS, pid)),
                      f"{tag} {which} Gruppen={want}", 10)
        grps = [s for s in g["secs"] if s["grp"]]
        if helpers:
            heads = [s["head"] for s in grps]
            exp = [f"Helfer Mac: {H1}", f"Helfer Mac: {H2}"][:want]
            heads = [h.lstrip("\u25be\u25b8") for h in heads]
            if which == "dec":
                ok = (heads == exp and g["mainDec"] and "Produkt To-dos" in g["mainDec"][0]
                      and not g["firstIsGrp"] and Q in grps[0]["text"])
            else:
                main = [s for s in g["secs"] if not s["grp"]]
                ok = (heads == exp and not g["firstIsGrp"] and main and "Produkt To-dos" in main[0]["head"]
                      and len({s["border"] for s in grps}) == len(grps)
                      and all(s["border"] != main[0]["headColor"] for s in grps))
            ck(f"{tag} {which} gruppen", ok, json.dumps(g, ensure_ascii=False)[:600])
        else:
            ck(f"{tag} {which} ohne gruppen (positiv)", g["nGrp"] == 0 and not g["firstIsGrp"], json.dumps(g, ensure_ascii=False)[:300])
        hs = page.evaluate(HSCROLL_JS)
        ck(f"{tag} {which} kein h-scroll", hs <= 0, str(hs))
        if shots:
            page.screenshot(path=os.path.join(shots, f"{tag}-{which}.png"))


def _viewer(browser, base, lk_url, w, h, n, ck, shots, *, helpers: bool, theme: str = "dark") -> None:
    phone = w < 500
    ctx = mb._context(browser, w, h, "de", theme, phone)
    # Erststart-Defaults (voice.html) setzen das Theme auf dark, solange kein Modus gemerkt ist:
    # mit gemerktem Modus greift das gewählte Theme (sonst wäre "hell" nie hell)
    ctx.add_init_script(f"try {{ localStorage.setItem('vh-mode-v1', 'speech'); localStorage.setItem('vh-theme-v1', '{theme}'); }} catch (_) {{}}")
    page = ctx.new_page()
    errs = db._errors(page)
    db._route(page, lk_url, f"gast-{n}", f"Gast{n}")
    tag = f"{'relay' if helpers else 'main'}-{w}-{theme}"
    try:
        db._join_page(page, base)
        page.wait_for_function("() => !document.getElementById('btn-vh-board').hidden", timeout=20000)
        light = page.evaluate("() => document.body.classList.contains('theme-light')")
        ck(f"{tag} theme", light == (theme == "light"), str(light))
        _check_panels(page, ck, tag, shots, helpers=helpers)
        ck(f"{tag} console", not errs, str(errs[:5]))
    except AssertionError as e:
        if shots:
            page.screenshot(path=os.path.join(shots, f"FAIL-{tag}.png"))
        ck.rows.append((tag, False, repr(e)[:500]))
    finally:
        ctx.close()


async def _with_board_cache(worker) -> None:  # noqa: ANN001
    """Wie worker.py: letzter Board/Feed-Stand je Operator (boardcache.py), Replay beim Beitritt."""
    import asyncio

    from agent.boardcache import BoardCache
    from agent.worker import is_human, is_operator_agent

    cache = BoardCache()

    @worker.room.on("data_received")
    def _note(pkt) -> None:  # noqa: ANN001
        if is_operator_agent(pkt.participant):
            cache.note(pkt.topic, pkt.participant.identity, pkt.data)

    @worker.room.on("participant_connected")
    def _replay(p) -> None:  # noqa: ANN001
        if is_human(p):
            asyncio.ensure_future(cache.replay_to(worker.room, p.identity))


def run(shots: str | None) -> int:
    from playwright.sync_api import sync_playwright

    if shots:
        os.makedirs(shots, exist_ok=True)
    proc, lk_url, _tmp = mo._start_lk()
    srv, base = mo._serve(lk_url)
    ck = db.Check()
    worker = db.Worker(lk_url)
    try:
        api = db.start_api(lk_url)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            try:
                host = mb._context(browser, 1280, 800, "de", "dark", False)
                hp = host.new_page()
                db._route(hp, lk_url, "host-keep", "Haupt")
                db._join_page(hp, base)
                worker.run(worker.start())
                worker.run(_with_board_cache(worker))
                dev2 = db.Rest(api)
                dev2.join("Produkt To-dos", "setodos-bridge")
                dev2.drain()
                dev2.c.post("/api/bridge/status", headers=dev2.h, json={"doing": "Baut den Relay-Endpunkt", "open": ["E2E"]})
                dev2.c.post("/api/bridge/activity", headers=dev2.h, json={"text": "Tests geschrieben"})
                s, d = dev2.decide(question="Doku heute noch?")
                ck("main decide", s == 200, str(d))
                time.sleep(1.5)
                # Positivkontrolle: Main ohne Helfer-Gruppen
                _viewer(browser, base, lk_url, 1280, 800, 1, ck, shots, helpers=False)
                # Relay: zwei Helfer am Rechner "Mac"
                r = dev2.c.post("/api/bridge/activity/relay-token", headers=dev2.h, json={"label": "Mac"})
                tok = r.json()["token"]
                for frm, text in ((H1, "PR 451 geöffnet"), (H2, "Ring-Test grün")):
                    ck(f"relay line {frm}", _relay(dev2.c, tok, "", {"text": f"{frm}: {text}"}).status_code == 200)
                    ck(f"relay status {frm}", _relay(dev2.c, tok, "/status",
                                                     {"from": frm, "doing": f"{frm} arbeitet", "open": ["Review"]}).status_code == 200)
                rd = _relay(dev2.c, tok, "/decide", {"from": H1, "question": Q})
                ck("relay decide", rd.status_code == 200, rd.text)
                hid = rd.json()["id"]
                time.sleep(1.5)
                n = 1
                for w, h in ((1280, 800), (390, 844), (320, 568)):
                    for theme in ("dark", "light"):
                        n += 1
                        _viewer(browser, base, lk_url, w, h, n, ck, shots, helpers=True, theme=theme)
                # answer: Klick Ja beim Host -> nur relay/next des fragenden Helfers
                _open(hp, "dec")
                hp.click(f".vh-dec-it[data-id='{hid}'] .vh-dec-th.yes")
                got = dev2.c.get("/api/activity/relay/next", headers={"Authorization": f"Bearer {tok}"},
                                 params={"from": H1, "timeout": 8}).json()
                other = dev2.c.get("/api/activity/relay/next", headers={"Authorization": f"Bearer {tok}"},
                                   params={"from": H2, "timeout": 0}).json()
                own = dev2.next(1.5)
                ev = (got.get("events") or [{}])[0]
                ck("answer to helper", ev.get("type") == "decision" and ev.get("id") == hid and ev.get("verdict") == "yes"
                   and other == {"events": []} and own.get("type") != "decision", f"{got} {other} {own.get('type')}")
                # leeres Helfer-Board (Produktentscheidung 20.10.): Karte weg, der andere Helfer bleibt (helper_card_remove_ui.py)
                _relay(dev2.c, tok, "/status", {"from": H2})
                _open(hp, "board")
                g = db._until(lambda: (lambda x: x if x and x["nGrp"] == 1 else None)(
                    hp.evaluate(GROUPS_JS, "vh-opp-board")), "Board nach leerem Helfer-Board", 8)
                ck("empty sub removes section", [s["helper"] for s in g["secs"] if s["grp"]] == [f"Mac: {H1}"], str(g)[:300])
                if shots:
                    hp.screenshot(path=os.path.join(shots, "host-1280-after-answer.png"))
                host.close()
            finally:
                browser.close()
    except AssertionError as e:
        print(f"FAIL {e}")
        ck.rows.append(("run", False, repr(e)[:300]))
    finally:
        with __import__("contextlib").suppress(Exception):
            worker.run(worker.room.disconnect(), 5)
        srv.shutdown()
        proc.terminate()
    logs = db.LOG.getvalue()
    leaks = [x for x in (Q, "PR 451", "Ring-Test grün", "arbeitet") if x in logs]
    ck.rows.append(("logs", not leaks, f"leaks={leaks}"))
    for name, good, detail in ck.rows:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    return 0 if all(g for _n, g, _d in ck.rows) else 1


if __name__ == "__main__":
    code = run(sys.argv[1] if len(sys.argv) > 1 else None)
    sys.stdout.flush()
    os._exit(code)
