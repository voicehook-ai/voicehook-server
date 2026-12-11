"""Silent Mode (humanstate.py, Produktentscheidung 19.10.2026 abends).

Ton aus / weg: Delta und alle operator.say beginnen nicht zu sprechen, alles bleibt sichtbar
(Merkliste "Nicht gesagt"), nichts geht verloren. Zurück: keine Wiederholung, sondern eine nach der
Abwesenheit gestaffelte Zusammenfassung. Mikro aus: Delta spricht, wartet aber auf keine gesprochene
Antwort. Agenten sehen human_state in `next`."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent import bridge
from agent import humanstate as hs
from agent import lang as call_lang
from agent.conversation import TOPIC_UNSAID
from agent.relay import TOPIC_REVISE, TOPIC_SAY_STATUS
from agent.statustakt import is_takt_instruction, takt_sentences
from agent.tests.test_status_takt import CL, Clock, _setup

from .test_bridge import (  # noqa: F401  (_env ist autouse, client Fixture)
    FakeRoom,
    _env,
    _h,
    _join,
    client,
)


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")


def _p(**attrs) -> SimpleNamespace:
    return SimpleNamespace(attributes={k: v for k, v in attrs.items()})


# ----- Logik --------------------------------------------------------------------------------
def test_state_of_all_humans_and_silent():
    assert hs.state_of([]) == {"mic_muted": False, "speaker_muted": False, "away": False}
    one = hs.state_of([_p(**{hs.ATTR_SPEAKER: "1", hs.ATTR_MIC: "1"})])
    assert one == {"mic_muted": True, "speaker_muted": True, "away": False} and hs.silent(one)
    two = hs.state_of([_p(**{hs.ATTR_SPEAKER: "1"}), _p()])          # einer hört noch zu
    assert not hs.silent(two) and two["mic_muted"] is False
    away = hs.state_of([_p(**{hs.ATTR_AWAY: "1"})])
    assert hs.silent(away) and away["away"] is True


def test_summary_scales_with_absence():
    assert hs.sentences_for(30, 0) == 0
    assert hs.sentences_for(30, 3) == 1                  # kurz: ein Satz
    assert hs.sentences_for(300, 3) == 2
    assert hs.sentences_for(1800, 6) == 8                # 30 Min. mit viel: richtige Zusammenfassung
    c = Clock()
    log = hs.ReturnLog(c)
    log.start()
    for i, (who, proj) in enumerate((("vh-ring", "voicehook"), ("Produkt Review", "produkt")) * 3):
        log.note("done", f"Schritt {i} fertig", who, proj)
    log.note("say", "Der Release ist durch.", "Claude", "voicehook")
    c.t += 1800
    away_s, items = log.end()
    t = hs.instruction(away_s, items, en=False, open_decisions=2)
    assert t.startswith("[Status-Rückkehr 8]") and "nach Projekt" in t and "[Voicehook]" in t and "[Produkt]" in t
    assert "Offene Entscheidungen, die auf ihn warten: 2." in t and "nie Wort für Wort" in t
    assert is_takt_instruction(t) and takt_sentences(t) == 8
    short = hs.instruction(40, items[:1], en=False)
    assert short.startswith("[Status-Rückkehr 1]") and "genau einen kurzen Satz" in short and "[Voicehook]" not in short
    assert hs.instruction(40, [], en=False) is None
    en = hs.instruction(1800, items, en=True)
    assert "grouped by project" in en


# ----- Relay ---------------------------------------------------------------------------------
def _pkt(text: str) -> SimpleNamespace:
    return SimpleNamespace(data=json.dumps({"text": text}).encode(), participant=SimpleNamespace(identity=CL))


def _room_of(h):  # noqa: ANN001, ANN202
    for cell in h.takt_publish.__closure__ or ():
        if isinstance(cell.cell_contents, MagicMock):
            return cell.cell_contents
    return None


def _sent(room, topic: str) -> list[dict]:  # noqa: ANN001
    return [json.loads(c.kwargs["payload"]) for c in room.local_participant.publish_data.await_args_list
            if c.kwargs.get("topic") == topic]


SILENT = {"mic_muted": False, "speaker_muted": True, "away": False}
BACK = {"mic_muted": False, "speaker_muted": False, "away": False}


@pytest.mark.asyncio
async def test_silent_nothing_spoken_visible_then_summary():
    agent, session, h, clock = await _setup(mode=None)
    room = _room_of(h)
    room.remote_participants["user-x"] = SimpleNamespace(identity="user-x", name="Inhaber", attributes={})
    session.output = MagicMock()
    h.on_human_state(SILENT)
    session.output.set_audio_enabled.assert_called_with(False)
    n = len(session.said)
    await h.on_say(_pkt("Der Login-Fix ist gemergt und das Deploy auf Staging läuft gerade."))
    await asyncio.sleep(0.05)
    assert len(session.said) == n                                     # nichts beginnt zu sprechen
    items = _sent(room, TOPIC_UNSAID)[-1]["items"]
    assert items and items[0]["text"].startswith("Der Login-Fix")      # sichtbar statt gesprochen
    clock.t += 60
    h.status_takt_tick()
    assert len(session.said) == n                                     # Takt/Merkliste schweigen
    h.on_human_state(BACK)
    session.output.set_audio_enabled.assert_called_with(True)
    await asyncio.sleep(0.05)
    st = [s for s in _sent(room, TOPIC_SAY_STATUS) if s.get("state") == "dropped"]
    assert st and st[-1]["reason"] == "muted"                         # kein Nachsprechen
    rv = _sent(room, TOPIC_REVISE)
    assert rv and rv[-1]["reason"] == "muted"
    assert _sent(room, TOPIC_UNSAID)[-1]["items"] == []
    h.status_takt_tick()
    assert session.replies and session.replies[-1].instructions.startswith("[Status-Rückkehr 1]")
    assert "Der Login-Fix ist gemergt" in session.replies[-1].instructions


@pytest.mark.asyncio
async def test_mic_only_delta_may_speak_but_asks_nothing():
    agent, session, h, clock = await _setup(mode=None)
    h.on_human_state({"mic_muted": True, "speaker_muted": False, "away": False})
    await asyncio.sleep(0.05)
    assert "Mikro aus" in agent.update_instructions.await_args.args[0]
    await h.on_say(_pkt("Kurz: der Build ist grün."))
    await asyncio.sleep(0.05)
    assert session.said[-1] == "Kurz: der Build ist grün."           # Delta/Agent sprechen weiter


# ----- Bridge: human_state in next ------------------------------------------------------------
def test_bridge_next_human_state_and_event(client):  # noqa: F811
    j = _join(client)
    h = _h(j["session"])
    room = FakeRoom.instances[-1]
    s = bridge.REGISTRY.get(j["session"])
    humans = [p for p in room.remote_participants.values() if p.identity in s.human_identities()]
    assert humans
    for human in humans:   # alle Menschen haben den Ton aus
        human.attributes = {**(getattr(human, "attributes", None) or {}), hs.ATTR_SPEAKER: "1"}
    client.portal.call(lambda: room.emit("participant_attributes_changed", {hs.ATTR_SPEAKER: "1"}, human))
    ev = client.get("/api/bridge/next", headers=h, params={"timeout": 1}).json()
    while ev.get("type") not in ("human_state", "timeout"):
        ev = client.get("/api/bridge/next", headers=h, params={"timeout": 1}).json()
    assert ev["type"] == "human_state" and ev["speaker_muted"] is True
    assert ev["human_state"] == {"mic_muted": False, "speaker_muted": True, "away": False}


# ----- Rückkehr-Zusammenfassung nur einmal (Prod-Call 26.10.) ---------------------------------
def test_return_log_summarizes_each_item_once():
    c = Clock()
    log = hs.ReturnLog(c)
    log.start()
    log.note("done", "Login-Fix ist live", "vh-ring", "voicehook")
    c.t += 60
    _, items = log.end()
    assert hs.instruction(60, items, en=False) is not None             # Positivkontrolle
    log.mark_told(items)
    log.start()                                                       # Flattern: aus, nichts Neues, an
    log.note("done", "Login-Fix ist live", "vh-ring", "voicehook")    # gleicher Eintrag nochmal gemeldet
    c.t += 14
    _, again = log.end()
    assert again == [] and hs.instruction(14, again, en=False) is None
    log.start()
    log.note("done", "Login-Fix ist live")
    log.note("say", "Neuer Stand: Deploy fertig.")
    c.t += 20
    _, new = log.end()
    assert [i.text for i in new] == ["Neuer Stand: Deploy fertig."]
    assert "Login-Fix" not in hs.instruction(20, new, en=False)


def test_return_log_unspoken_items_carry_over():
    c = Clock()
    log = hs.ReturnLog(c)
    log.start()
    log.note("done", "A erledigt")
    _, items = log.end()                                              # Zusammenfassung nie gesprochen
    log.start()
    c.t += 5
    _, items2 = log.end()
    assert [i.text for i in items2] == ["A erledigt"]                 # kein Wissensverlust


@pytest.mark.asyncio
async def test_flutter_summary_spoken_once_and_silent_starts_nothing():
    agent, session, h, clock = await _setup(mode=None)
    room = _room_of(h)
    room.remote_participants["user-x"] = SimpleNamespace(identity="user-x", name="Inhaber", attributes={})
    session.output = MagicMock()
    h.on_human_state(SILENT)
    await h.on_say(_pkt("Der Login-Fix ist gemergt und das Deploy auf Staging läuft gerade."))
    await asyncio.sleep(0.05)
    h.on_human_state(BACK)
    await asyncio.sleep(0.05)
    h.status_takt_tick()
    n = len(session.replies)
    assert n >= 1 and session.replies[-1].instructions.startswith("[Status-Rückkehr")
    h.on_human_state(SILENT)
    clock.t += 14
    h.status_takt_tick()
    h.on_human_state(BACK)
    await asyncio.sleep(0.05)
    clock.t += 5
    h.status_takt_tick()
    assert len(session.replies) == n                                  # keine zweite Zusammenfassung


@pytest.mark.asyncio
async def test_two_different_says_second_return_only_new_and_duplicate_dropped():
    agent, session, h, clock = await _setup(mode=None)
    room = _room_of(h)
    room.remote_participants["user-x"] = SimpleNamespace(identity="user-x", name="Inhaber", attributes={})
    session.output = MagicMock()
    h.on_human_state(SILENT)
    await h.on_say(_pkt("Der Login-Fix ist gemergt und das Deploy auf Staging läuft gerade."))   # seq 58
    h.on_human_state(BACK)
    await asyncio.sleep(0.05)
    h.status_takt_tick()
    first = len(session.replies)
    assert first >= 1 and "Login-Fix" in session.replies[-1].instructions
    h.on_human_state(SILENT)
    await h.on_say(_pkt("Das Backup der Datenbank ist komplett durchgelaufen."))                   # seq 59
    await h.on_say(_pkt("Der Login-Fix ist gemergt und das Deploy auf Staging läuft gerade."))   # Duplikat
    h.on_human_state(BACK)
    await asyncio.sleep(0.05)
    h.status_takt_tick()
    assert len(session.replies) == first + 1
    ins = session.replies[-1].instructions
    assert "Backup" in ins and "Login-Fix" not in ins                 # nur das Neue


async def test_user_speaking_clears_stuck_speaker_mute():
    """Bug 29.10. (flux-flux-swift-9Q2T): speaker_muted hing 5748 s, obwohl der Nutzer sprach,
    darum wurden Router-Ansagen verworfen. Spricht der Nutzer, hebt das den 'Ton aus'-Zustand auf."""
    agent, session, h, clock = await _setup(mode=None)
    room = _room_of(h)
    room.remote_participants["user-x"] = SimpleNamespace(identity="user-x", name="Inhaber", attributes={})
    session.output = MagicMock()
    h.on_human_state(SILENT)
    session.output.set_audio_enabled.assert_called_with(False)
    await h.on_user_text("Mach weiter mit dem Deploy.")               # Nutzer spricht -> da
    session.output.set_audio_enabled.assert_called_with(True)         # Ton wieder an
    n = len(session.said)
    await h.on_say(_pkt("Das Deploy auf Staging läuft."))
    await asyncio.sleep(0.05)
    assert len(session.said) > n                                      # Ansage wird jetzt gesprochen
    # Positivkontrolle: ohne 'Ton aus' bleibt alles wie bisher
    await h.on_user_text("Noch eine Sache.")                          # kein erneutes Umschalten noetig
