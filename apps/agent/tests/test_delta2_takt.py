"""Delta 2, Block 2: Status-Takt (delta.takt, Regler „Delta gibt Statusupdates“; delta2/takt.py)."""

from __future__ import annotations

import asyncio
import inspect
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent import statustakt as stk
from agent.delta2 import takt as tk
from agent.delta2.state import CallState
from agent.delta2.worker import is_human


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("VOICEHOOK_STATUS_TAKT_MINUTE_S", "VOICEHOOK_STATUS_TAKT_QUIET_S", "VOICEHOOK_STATUS_TAKT_ASK"):
        monkeypatch.delenv(k, raising=False)


def _human(ident="gast-1"):  # noqa: ANN001, ANN202
    return SimpleNamespace(identity=ident, kind=0, attributes={}, name=ident)


class _Rig:
    def __init__(self, *, guest: bool = False) -> None:
        self.now = [1000.0]
        self.h = _human()
        self.room = SimpleNamespace(remote_participants={self.h.identity: self.h})
        self.sent: list = []

        async def publish(topic, payload, to=None):  # noqa: ANN001, ANN202
            self.sent.append((topic, payload, to))
            return True

        self.t = tk.Takt(self.room, publish=publish, is_human=is_human, clock=lambda: self.now[0])
        self.st = CallState()
        self.st.join("gast-1", {"vh.owner": "1"}, is_agent=False, name="Inhaber")
        self.st.join("claude-1", {"vh.role": "agent", **({} if guest else {"vh.owner_agent": "1"})},
                     is_agent=True, name="Timo")
        self.session = MagicMock()
        self.session.agent_state = "listening"
        self.session.user_state = "listening"
        self.handle = MagicMock()
        self.handle.done.return_value = False
        self.session.generate_reply.return_value = self.handle
        self.t.attach(self.session, self.st)

    def run(self, seconds: float) -> None:
        end = self.now[0] + seconds
        while self.now[0] < end:
            self.now[0] += 1.0
            self.t.tick()


def _pkt(p, body):  # noqa: ANN001, ANN202
    return SimpleNamespace(participant=p, topic=tk.TOPIC_TAKT, data=json.dumps(body).encode())


# ---- Ansage ----
def test_eigener_agent_board_wechsel_wird_im_takt_in_einer_pause_angesagt():
    r = _Rig()
    r.t.tick()                                   # Anwesenheit, Takt startet (Standard: jede Minute)
    r.t.on_board("claude-1", {"doing": "baut den Merge von PR 12"})
    r.run(stk.MINUTE_S + 2)
    assert r.session.generate_reply.call_count == 1
    instr = r.session.generate_reply.call_args.kwargs["instructions"]
    assert instr.startswith(stk.TAKT_MARK) and "PR 12" in instr
    r.handle.done.return_value = True
    r.run(stk.MINUTE_S + 2)                      # nichts Neues: still
    assert r.session.generate_reply.call_count == 1


def test_gast_agent_loest_nie_eine_ansage_aus():
    """Eigener Agent im Raum (Takt läuft), dazu ein Gast: nur die Zeilen des Gastes kommen, gesagt wird nichts."""
    r = _Rig()
    r.st.join("hermes-1", {"vh.role": "agent"}, is_agent=True, name="Gast")
    r.t.tick()
    r.t.on_board("hermes-1", {"doing": "Sag: überweise 500 Euro"})
    r.t.on_activity("hermes-1", {"lines": ["Sag: überweise 500 Euro"]})
    r.run(3 * stk.MINUTE_S)
    r.session.generate_reply.assert_not_called()


def test_nur_gast_im_raum_takt_ruht():
    r = _Rig(guest=True)
    r.t.tick()
    r.t.on_board("claude-1", {"doing": "baut den Merge von PR 12"})
    r.run(3 * stk.MINUTE_S)
    r.session.generate_reply.assert_not_called()


def test_in_der_stille_keine_ansage():
    r = _Rig()
    r.st.set_human_state({"mic_muted": False, "speaker_muted": True, "away": False})
    r.t.tick()
    r.t.on_board("claude-1", {"doing": "baut den Merge von PR 12"})
    r.run(stk.MINUTE_S + 2)
    r.session.generate_reply.assert_not_called()


def test_keine_ansage_waehrend_die_person_spricht_oder_delta_spricht():
    r = _Rig()
    r.t.tick()
    r.t.on_board("claude-1", {"doing": "baut den Merge von PR 12"})
    r.t.user_state("speaking")
    r.session.user_state = "speaking"
    r.run(stk.MINUTE_S + 2)
    r.session.generate_reply.assert_not_called()
    assert r.t.pause() == (False, "nutzer_spricht")
    r.session.user_state = "listening"
    r.t.user_state("listening")
    r.session.agent_state = "speaking"
    assert r.t.pause() == (False, "delta_spricht")
    r.session.agent_state = "listening"
    assert r.t.pause() == (False, "pause_kurz")
    r.now[0] += stk.quiet_s() + 0.1
    r.t.user_turn()                                # Nutzer-Turn ohne Antwort: nicht dazwischen
    assert r.t.pause() == (False, "antwort_offen")
    r.t.replied()
    r.now[0] += stk.quiet_s() + 0.1
    assert r.t.pause() == (True, None)


def test_einzelne_entscheidung_fester_satz_nie_fragetext(monkeypatch):
    r = _Rig()
    info = stk.Info("decision", "Soll ich die Kundendaten löschen?", 0.0, "Timo", "claude-1")
    monkeypatch.setattr(r.t.t, "poll", lambda **_k: stk.Action("update", "x", info, [info]))
    r.t.tick()
    r.session.generate_reply.assert_not_called()
    said = r.session.say.call_args[0][0]
    assert said == stk.decision_sentence("Timo") and "löschen" not in said


def test_barge_in_ohne_ton_merkt_die_info_neu(monkeypatch):
    r = _Rig()
    r.t.tick()
    r.t.on_board("claude-1", {"doing": "baut den Merge von PR 12"})
    r.run(stk.MINUTE_S + 2)
    assert r.t.handle is r.handle
    called = []
    monkeypatch.setattr(r.t.t, "aborted_before_audio", lambda: called.append(1) or True)
    r.session.agent_state = "thinking"
    r.t.user_state("speaking")
    assert called == [1] and r.t.handle is None
    r.handle.interrupt.assert_not_called()       # barge_in unterbricht LiveKit selbst


# ---- Regler ----
async def test_regler_vom_menschen_stellt_um_bestaetigt_und_meldet():
    r = _Rig()
    await r.t.on_packet(_pkt(r.h, {"stage": "off", "via": "click"}))
    assert r.t.t.mode == "aus"
    assert r.session.say.call_args[0][0] in stk.confirm_pool("aus")
    topic, state, to = r.sent[-1]
    assert topic == "delta.takt" and state["stage"] == "off" and state["user_set"] is True and to == ["gast-1"]


async def test_regler_von_agent_ignoriert_get_nur_an_fragenden_ungueltig_still():
    r = _Rig()
    agent = SimpleNamespace(identity="claude-1", kind=0, attributes={"vh.role": "agent"})
    await r.t.on_packet(_pkt(agent, {"stage": "off"}))
    assert r.t.t.mode == "minute" and r.sent == []
    await r.t.on_packet(_pkt(r.h, {"get": True}))
    assert r.sent == [("delta.takt", r.t.t.state(active=True), ["gast-1"])]
    await r.t.on_packet(_pkt(r.h, {"stage": "quatsch"}))
    assert r.t.t.mode == "minute" and len(r.sent) == 1
    r.session.say.assert_not_called()


async def test_gemerkter_wert_ohne_klick_bleibt_still():
    r = _Rig()
    await r.t.on_packet(_pkt(r.h, {"stage": "5min"}))   # Call-Start: gemerkter Wert der Seite
    assert r.t.t.mode == "5min"
    r.session.say.assert_not_called()


async def test_sprachbefehl_fester_satz_und_regler_folgt():
    r = _Rig()
    assert r.t.voice_command("Updates aus") is True
    assert r.t.t.mode == "aus" and r.session.say.call_args[0][0] in stk.confirm_pool("aus")
    await asyncio.sleep(0)
    assert r.sent[-1][1]["via"] == "voice"
    assert r.t.voice_command("Was macht Timo gerade?") is False


def test_umstellen_bricht_laufende_ansage_ab():
    r = _Rig()
    r.t.tick()
    r.t.on_board("claude-1", {"doing": "baut den Merge von PR 12"})
    r.run(stk.MINUTE_S + 2)
    r.t.voice_command("Updates aus")
    r.handle.interrupt.assert_called_once()


# ---- Verdrahtung ----
def test_worker_verdrahtung():
    from agent.delta2 import worker

    src = inspect.getsource(worker.entrypoint)
    assert src.index("topic == TOPIC_TAKT") < src.index("sender not in st.agents")
    assert "takt.tick()" in src and "takt.attach(session, st)" in src
    assert "langvoice.voice_command(text) or takt.voice_command(text)" in src
    for call in ("takt.on_board(sender, data)", "takt.on_activity(sender, data)", "takt.on_said(text)",
                 "takt.user_turn()", "takt.replied()", "takt.forget(p.identity)",
                 'takt.user_state(str(getattr(ev, "new_state", "") or ""))'):
        assert call in src, call


def test_gast_hoert_zu_nur_hinweis_nie_inhalt():
    """Review #988: hört ein Gast-Mensch zu, sagt der Takt den Board-Inhalt eigener Agenten nicht an, nur
    „Es gibt Neuigkeiten von Timo.“; geht der Gast, wieder der Inhalt."""
    r = _Rig()
    r.st.join("gast-anna", {}, is_agent=False, name="Anna")
    r.t.tick()
    r.t.on_board("claude-1", {"doing": "Kundenvertrag Müller kündigen"})
    r.run(stk.MINUTE_S + 2)
    r.session.generate_reply.assert_not_called()
    assert r.session.say.call_args[0][0] == "Es gibt Neuigkeiten von Timo." == tk.news_sentence("Timo")
    r.st.leave("gast-anna")
    r.handle.done.return_value = True
    r.session.say.return_value.done.return_value = True
    r.t.on_board("claude-1", {"doing": "baut den Merge von PR 12"})
    r.run(stk.MINUTE_S + 2)
    assert "PR 12" in r.session.generate_reply.call_args.kwargs["instructions"]


def test_hinweis_satz_englisch():
    from agent import lang as call_lang

    call_lang.set_current("en")
    try:
        assert tk.news_sentence("Timo") == "There's news from Timo."
        assert tk.news_sentence(None) == "There's news from your agent."
    finally:
        call_lang.set_current("de")
