"""Gegenpruefung 26.10. (klein): solange ein Fremder zuhoert (Hub.guest_present), nennen die
gesprochenen Bestaetigungen bei Kanban-Karten keinen Optionstext, nur Nummer und Buchstabe
(_ask_bound "Meinst du Karte N, Option B?", set_sentence "Karte N: Option B, gesetzt."). Die
Entscheidungsrunde (agenda) stellt eine Kanban-Karte dann nicht nochmal (reask) und bezieht ein
Ja/Nein ohne Nummer nicht auf sie (current_open). Positivkontrolle: ohne Gast wie bisher."""

from __future__ import annotations

import asyncio

from agent import decisions as dm
from agent.agenda import Agenda

from .test_kanban_live import GAST, INHABER, MINE, _setup

OPTS = ["Neue Karte anlegen", "Zu Karte zwoelf dazu"]


def _ask(hub):
    return hub.create_kanban("Neu oder zu Karte 12?", list(OPTS), None)


def test_ask_bound_ohne_optionstext_wenn_gast_zuhoert():
    async def go():
        _l, hub, _lp, _r, _a = _setup(INHABER, GAST, MINE)
        it = _ask(hub)
        q = hub._ask_bound(it, dm.VoiceCmd(it.number, "option", 1))
        assert q == f"Meinst du Karte {it.number}, Option B?"
        assert OPTS[1] not in q
        _l2, hub2, _lp2, _r2, _a2 = _setup(INHABER, MINE)                 # Positivkontrolle
        it2 = _ask(hub2)
        assert hub2._ask_bound(it2, dm.VoiceCmd(it2.number, "option", 1)) == \
            f"Meinst du Karte {it2.number}, Option B, {OPTS[1]}?"
    asyncio.run(go())


def test_set_sentence_ohne_optionstext_wenn_gast_zuhoert():
    async def go():
        _l, hub, _lp, _r, _a = _setup(INHABER, GAST, MINE)
        hub.voice_auth = lambda spk: (spk == "inhaber", "ok")
        it = _ask(hub)
        said = f"Karte {it.number}, Option B"
        out = hub.answer(it.number, "option", 1, None, utterance=said, speaker="inhaber", utterance_age_s=1)
        assert it.state == "decided"
        assert out.startswith(f"Karte {it.number}: Option B, gesetzt") and OPTS[1] not in out
        # Sprachpfad (voice_apply, bloßes Ja auf Optionskarte -> konkrete Bestätigung)
        it_b = _ask(hub)
        it_b.recommend = 1
        out_b = hub.voice(f"Karte {it_b.number} ja", speaker="inhaber")
        assert it_b.state == "decided" and "Option B" in out_b and not any(o in out_b for o in OPTS)
        # normale Karte (kein Kanban) behaelt den Text, auch mit Gast
        plain = hub.board.apply("claude-mine", "dev-2", {"question": "Tag oder Nacht?", "options": ["Tag", "Nacht"]})[0]
        out2 = hub.answer(plain.number, "option", 1, None, utterance=f"Karte {plain.number}, Option B",
                          speaker="inhaber", utterance_age_s=1)
        assert "Nacht" in out2
        _l2, hub2, _lp2, _r2, _a2 = _setup(INHABER, MINE)                 # Positivkontrolle ohne Gast
        hub2.voice_auth = lambda spk: (True, "ok")
        it2 = _ask(hub2)
        out3 = hub2.answer(it2.number, "option", 1, None, utterance=f"Karte {it2.number}, Option B",
                           speaker="inhaber", utterance_age_s=1)
        assert OPTS[1] in out3
    asyncio.run(go())


def test_agenda_reask_und_current_open_ueberspringen_kanban_karte_bei_gast():
    async def go():
        _l, hub, _lp, room, _a = _setup(INHABER, MINE)
        said: list[str] = []
        clk = [0.0]
        ag = Agenda(hub, said.append, mono=lambda: clk[0], wall=lambda: clk[0], idle_s=0)
        hub.agenda = ag
        it = _ask(hub)
        ag.start()
        assert ag.current == it.number and ag.current_open() == it.number   # Positivkontrolle
        n_said = len(said)
        room.remote_participants["gast"] = GAST                             # Gast kommt dazu
        assert hub.guest_present()
        assert ag.current_open() is None
        ag.asked.clear()                                                    # Drossel aus: reask waere faellig
        clk[0] += 10_000
        ag.tick()
        assert len(said) == n_said and not any(OPTS[0] in s or OPTS[1] in s for s in said[n_said:])
        room.remote_participants.pop("gast")                                # Gast geht: wieder wie bisher
        assert ag.current_open() == it.number
        ag.tick()                                                           # Positivkontrolle: reask
        assert len(said) == n_said + 1
    asyncio.run(go())
