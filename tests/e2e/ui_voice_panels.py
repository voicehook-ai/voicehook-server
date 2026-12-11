"""E2E (echter lokaler livekit-server + echter livekit-client): Statusboard und
Aktivitätslog per Sprache öffnen und schließen (Produktentscheidung 10.10.2026, uivoice.py, Topic delta.ui).

Worker-Ersatz mit den ECHTEN relay-Handlern (wie status_takt_regler_ui.py), der Sprach-Turn
läuft über RelayAgent.on_user_turn_completed, nur die Stimme ist eine Attrappe.

Geprüft je Fall (DE 1280 Panels, DE 390 Tab im Sheet unter dem Ring (10.10.), EN 1280, EN 390):
  open     "Zeig mir das Statusboard" -> Board sichtbar, Knopf an/aria-expanded, localStorage,
           Toast "Statusboard ist offen.", Delta sagt den festen Satz, kein Agenten-Auftrag
  click    derselbe Zustand wie ein Klick auf den Board-Knopf (Schnappschuss-Vergleich)
  close    "Log ausblenden" / "Mach das Board zu" -> zu
  both     "Zeig Board und Log" -> Delta "Ich öffne Board und Log." (auf jedem Gerät wahr);
           Desktop beide offen + Toast beide, Handy das Board als Sheet + Toast nur Board
  neg      "Das Statusboard ist gut." -> nichts passiert, normaler Turn
  sender   delta.ui von einem anderen Browser (Mensch) -> ignoriert; vom Agenten -> wirkt;
           unbekanntes panel ("cards") -> ignoriert
0 Console-Errors.

Lauf: python3 tests/e2e/ui_voice_panels.py [shot_dir]   (Exit 0 = grün)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import status_takt_regler_ui as base  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

mo = base.mo
GUEST = "guest-browser-1"   # ein anderer Mensch im Raum (Python-Teilnehmer ohne vh.role)

SAY = {
    "de": {"open": "Zeig mir das Statusboard.", "close_board": "Mach das Board zu.",
           "both": "Zeig Board und Log.", "close_both": "Schließ beide.", "close_log": "Log ausblenden.",
           "neg": "Das Statusboard ist gut."},
    "en": {"open": "Show me the status board.", "close_board": "Close the board.",
           "both": "Show board and log.", "close_both": "Close both.", "close_log": "Hide the activity log.",
           "neg": "The status board looks good."},
}
SAID_BOTH = {"de": "Ich öffne Board und Log.", "en": "Opening the board and the log."}
OK = {"de": {"open": "Statusboard ist offen.", "both": "Statusboard und Aktivitätslog sind offen."},
      "en": {"open": "Status board is open.", "both": "Status board and activity log are open."}}

STATE = """() => { const vis = id => { const e = document.getElementById(id); return !!e && !e.hidden &&
    getComputedStyle(e).display !== 'none' && e.getClientRects().length > 0; };
  const bb = document.getElementById('btn-vh-board'), bl = document.getElementById('btn-vh-log');
  let ls = null; try { ls = localStorage.getItem('vh-opp-v1'); } catch (_) {}
  const t = document.getElementById('vh-tuo-toast');
  const m = window.vhmState ? window.vhmState() : null;
  return { board: vis('vh-opp-board'), log: vis('vh-opp-log'), btnBoard: vis('btn-vh-board'), avail: !bb.hidden,
    sheetTab: m && m.open ? m.tab : null,
    bOn: bb.classList.contains('on'), lOn: bl.classList.contains('on'),
    bAria: bb.getAttribute('aria-expanded'), lAria: bl.getAttribute('aria-expanded'), ls,
    toast: t && !t.hidden ? t.textContent : null }; }"""


class Peers(base.Peers):
    async def voice_any(self, text: str) -> bool:
        """Nutzer-Turn; True = als Steuerphrase erkannt (StopResponse)."""
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from livekit.agents import StopResponse
        try:
            await self.agent.on_user_turn_completed(MagicMock(), new_message=SimpleNamespace(text_content=text))
        except StopResponse:
            return True
        return False

    async def join_guest(self) -> None:
        await self._join(GUEST, name="Gast")

    async def send_to(self, ident: str, topic: str, obj: dict, dest: list[str]) -> None:
        room = self.rooms[ident]
        await room.local_participant.publish_data(json.dumps(obj).encode(), topic=topic, reliable=True,
                                                  destination_identities=dest)


def _snap(page) -> dict:
    s = page.evaluate(STATE)
    s.pop("toast", None)
    return s


def _one(browser, srv_base, lk_url, lang, w, h, shot_dir) -> list[str]:
    tag = f"{lang}_{w}"
    phone = w < 700
    notes: list[str] = []
    ctx = browser.new_context(permissions=["microphone"], locale="en-US" if lang == "en" else "de-DE",
                              viewport={"width": w, "height": h}, device_scale_factor=2,
                              has_touch=phone, is_mobile=phone)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    mo._route(page, lk_url)
    shot = (lambda n: page.screenshot(path=os.path.join(shot_dir, f"{tag}_{n}.png"))) if shot_dir else (lambda n: None)
    peers = Peers(lk_url)
    said0 = 0
    from agent import lang as call_lang
    call_lang.set_current(lang)  # Call-Sprache des Workers (sonst aus room.metadata vh.lang)
    try:
        page.add_init_script("try { localStorage.removeItem('vh-opp-v1'); } catch (_) {}")
        base._open(page, srv_base, lang)
        peers.run(peers.join_worker())
        peers.run(peers.join_claude())
        peers.run(peers.join_guest())
        peers.run(peers.send(mo.CLAUDE, "operator.status", {"doing": "baut den Login-Fix", "open": ["Tests"], "done": []}))
        # Handy: keine Knöpfe oben, Board ist ein Tab im Sheet (verfügbar wie der Knopf)
        base._poll(lambda: page.evaluate(STATE)["avail" if phone else "btnBoard"], what="Board verfügbar")
        time.sleep(0.5)
        st0 = _snap(page)
        assert not st0["board"] and not st0["log"], f"{tag}: Panels schon offen {st0}"
        shot("0_zu")

        # open per Sprache
        said0 = len(peers.session.said)
        assert peers.run(peers.voice_any(SAY[lang]["open"])), f"{tag}: open nicht erkannt"
        base._poll(lambda: page.evaluate(STATE)["board"], what="Board offen per Sprache")
        base._poll(lambda: page.evaluate(STATE)["toast"] == OK[lang]["open"], what="Toast")
        voice_state = _snap(page)
        if phone:  # Sheet offen auf dem Tab Status; am Handy wird nichts für den Reload gemerkt
            assert voice_state["bOn"] and voice_state["sheetTab"] == "board" and not voice_state["btnBoard"], voice_state
        else:
            assert voice_state["bOn"] and voice_state["bAria"] == "true" and json.loads(voice_state["ls"])["board"] is True, voice_state
        assert peers.session.said[said0:] == [OK[lang]["open"]], f"{tag}: Delta sagte {peers.session.said[said0:]}"
        shot("1_board_offen_sprache")

        # close per Sprache, dann per Klick öffnen: gleicher Zustand
        assert peers.run(peers.voice_any(SAY[lang]["close_board"]))
        base._poll(lambda: not page.evaluate(STATE)["board"], what="Board zu per Sprache")
        assert _snap(page) == st0 | {"ls": _snap(page)["ls"]}, f"{tag}: zu != Ausgangszustand {_snap(page)}"
        if phone:  # Text-Knopf öffnet auf dem zuletzt gewählten Tab (hier Status)
            page.click("#vhm-text")
        else:
            page.click("#btn-vh-board")
        base._poll(lambda: page.evaluate(STATE)["board"], what="Board offen per Klick")
        click_state = _snap(page)
        assert click_state == voice_state, f"{tag}: Klick {click_state} != Sprache {voice_state}"
        notes.append("Sprache == Klick")
        page.click("#vhm-text" if phone else "#btn-vh-board")
        base._poll(lambda: not page.evaluate(STATE)["board"], what="Board zu per Klick")

        # both
        n_both = len(peers.session.said)
        assert peers.run(peers.voice_any(SAY[lang]["both"]))
        if phone:  # Sheet: das Board, Toast ehrlich nur "Statusboard ist offen."
            base._poll(lambda: (s := page.evaluate(STATE))["board"] and not s["log"], what="Handy: Board als Sheet")
            base._poll(lambda: page.evaluate(STATE)["toast"] == OK[lang]["open"], what="Toast Handy beide")
            time.sleep(0.5)
            assert not page.evaluate(STATE)["log"], f"{tag}: Handy zeigt das Log statt des Boards"
        else:
            base._poll(lambda: (s := page.evaluate(STATE))["board"] and s["log"], what="beide offen")
            base._poll(lambda: page.evaluate(STATE)["toast"] == OK[lang]["both"], what="Toast beide")
        assert peers.session.said[n_both:] == [SAID_BOTH[lang]], f"{tag}: Delta sagte {peers.session.said[n_both:]}"
        shot("2_beide_sprache")
        assert peers.run(peers.voice_any(SAY[lang]["close_both"]))
        base._poll(lambda: not (s := page.evaluate(STATE))["board"] and not s["log"], what="beide zu")

        # neg: normaler Satz über das Board
        n_ui = len(peers.session.said)
        assert not peers.run(peers.voice_any(SAY[lang]["neg"])), f"{tag}: Negativsatz erkannt"
        time.sleep(0.6)
        s = page.evaluate(STATE)
        assert not s["board"] and not s["log"] and len(peers.session.said) == n_ui, f"{tag}: neg {s}"

        # sender: anderer Browser -> ignoriert; Agent -> wirkt; unbekanntes panel -> ignoriert
        peers.run(peers.send_to(GUEST, "delta.ui", {"panel": "log", "open": True}, [mo.HOST]))
        peers.run(peers.send_to(mo.CLAUDE, "delta.ui", {"panel": "cards", "open": True}, [mo.HOST]))
        time.sleep(0.8)
        assert not page.evaluate(STATE)["log"], f"{tag}: Paket eines anderen Browsers wurde angenommen"
        peers.run(peers.send_to(mo.CLAUDE, "delta.ui", {"panel": "log", "open": True}, [mo.HOST]))
        base._poll(lambda: page.evaluate(STATE)["log"], what="Agent öffnet Log (delta.ui)")
        shot("3_log_vom_agenten")
        assert peers.run(peers.voice_any(SAY[lang]["close_log"]))
        base._poll(lambda: not page.evaluate(STATE)["log"], what="Log zu per Sprache")
        notes.append("Absender: Browser ignoriert, Agent wirkt, cards ignoriert")
        assert not errors, f"{tag}: Console-Errors {errors[:5]}"
    finally:
        peers.run(peers.close())
        ctx.close()
    return notes


def run(shot_dir: str | None) -> int:
    proc, lk_url, tmp = mo._start_lk()
    srv, srv_base = base._serve()
    results = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
            for lang, w, h in (("de", 1280, 800), ("de", 390, 844), ("en", 1280, 800), ("en", 390, 844)):
                try:
                    results.append((f"{lang} {w}", True, "; ".join(_one(browser, srv_base, lk_url, lang, w, h, shot_dir))))
                except Exception as e:  # noqa: BLE001
                    results.append((f"{lang} {w}", False, repr(e)[:700]))
            browser.close()
    finally:
        srv.shutdown()
        proc.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    for name, good, detail in results:
        print(f"{'PASS' if good else 'FAIL'} {name}: {detail}")
    print(json.dumps({"pass": sum(r[1] for r in results), "total": len(results)}))
    return 0 if all(r[1] for r in results) else 1


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else None
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
    sys.exit(run(d))
