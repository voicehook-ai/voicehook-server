"""Keine starren Zeit-/Anzahl-Limits, nur inhaltliche Regeln (Produktentscheidung 23.10.2026, P1).

Vorfall Raum lucid-vivid-nova-Z3WT (Prod-Log 06:06-06:39 UTC, nur Metadaten): vier delta-notes
des Routers (06:10:46, 06:11:31, 06:12:21, 06:13:27) kamen an ("[delta-notes] note add"), danach
nichts: Notizen waren nur stiller Kontext, es gab keinen Auslöser. Die Drossel aus #645 hat in dem
Call nie gegriffen (0 Zeilen "[auto-say]"). seq 17 des Routers wurde vom Inhaber nach 32 Zeichen
unterbrochen (barge_in), landete auf der Merkliste und flog 61 s später als "stale" raus
("[operator.revise] 1 verworfen (stale)"), nie gesagt.

Geprüft wird (jede Regel mit Positivkontrolle, rot auf main):
  1. Neue delta-note: Delta sagt sie sofort in der nächsten Pause, genau einmal (Notiz-ID).
  2. Regeln (kind=rule) bleiben still; die Notiz bleibt nach dem Ansagen Kontext.
  3. Zwei verschiedene neue Infos hintereinander: beide gesprochen, ohne Menschen-Satz dazwischen.
  4. Neue show-Karte: einmal kurz angekündigt, nie zweimal.
  5. AutoVoice: dieselbe Info nie zweimal, unabhängig von der Zeit; Neues sofort.
  6. Ein unterbrochener say, der lange nicht durchkam, aber nicht überholt ist, wird nachgeholt
     (kein Verfall nach 60 s); ein überholter (Board erledigt) nicht.
  7. Nachholen (Produktentscheidung 23.10.): nie "Noch kurz von vorhin"; Themenbezug (Quelle) steht in der
     Instruktion an Delta; zwei Punkte gleicher Quelle = eine gebündelte Ansage; im Call schon
     besprochenes Thema wird nicht mehr gesprochen.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent import deltanotes
from agent import lang as call_lang
from agent.conversation import AutoVoice
from agent.tests.test_status_takt import CL, _raw_said, _setup

NOTE1 = "Der Login-Fix ist live und Inhaber kann ihn jetzt testen."
NOTE2 = "Die Rechnung für Oktober ist verschickt und liegt im Ordner Buchhaltung."
RULE = "Sprich langsamer und mach kürzere Sätze."
LINE = "Der Login-Fix ist gemergt und wartet nur noch auf das Deployment am Abend."
LINE2 = "Der zweite Entwurf für Moritz liegt im Ordner Entwürfe und braucht noch dein Okay."
OLD_PREFIX = "Noch kurz von vorhin"


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")


def _store(h) -> deltanotes.Store:  # noqa: ANN001
    st = deltanotes.Store()
    h.set_delta_notes(st.block, st)
    return st


def _said_with(session, text: str) -> list[str]:  # noqa: ANN001
    return [x for x in session.said if text in x]


def _updates(session) -> list[str]:  # noqa: ANN001
    """Instruktionen der Delta-Turns (generate_reply), nie direkt gesprochene Sätze."""
    return [h.instructions or "" for h in session.replies]


async def _finish(session) -> None:  # noqa: ANN001
    session.handles[-1].finish()
    await asyncio.sleep(0)


# ── 1./2. delta-note ist ein Auslöser ────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_new_delta_note_spoken_at_next_pause_exactly_once() -> None:
    agent, session, h, clock = await _setup(mode="aus")
    st = _store(h)
    st.apply({"kind": "note", "op": "add", "text": NOTE1})
    clock.t += 3
    h.status_takt_tick()
    assert len(_said_with(session, NOTE1)) == 1                 # sofort in der ersten Pause
    assert NOTE1 not in " ".join(_raw_said(session))             # Delta formuliert selbst (Delta-Turn)
    await _finish(session)
    for _ in range(5):
        clock.t += 600
        h.status_takt_tick()
    assert len(_said_with(session, NOTE1)) == 1                 # dieselbe Notiz nie zweimal
    assert st.note[0].spoken is True
    assert NOTE1 in st.block()                                   # bleibt Kontext


@pytest.mark.asyncio
async def test_rule_stays_silent_note_does_not() -> None:
    agent, session, h, clock = await _setup(mode="aus")
    st = _store(h)
    st.apply({"kind": "rule", "op": "add", "text": RULE})
    clock.t += 3
    h.status_takt_tick()
    assert _said_with(session, RULE) == []
    st.apply({"kind": "note", "op": "add", "text": NOTE1})       # Positivkontrolle
    clock.t += 3
    h.status_takt_tick()
    assert len(_said_with(session, NOTE1)) == 1


@pytest.mark.asyncio
async def test_note_waits_while_human_speaks_then_comes() -> None:
    agent, session, h, clock = await _setup(mode="aus")
    st = _store(h)
    session.user_state = "speaking"
    st.apply({"kind": "note", "op": "add", "text": NOTE1})
    clock.t += 3
    h.status_takt_tick()
    assert _said_with(session, NOTE1) == []                     # nicht ins Wort fallen
    session.user_state = "listening"
    clock.t += 3
    h.status_takt_tick()
    assert len(_said_with(session, NOTE1)) == 1


# ── 3. zwei verschiedene neue Infos ──────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_two_different_new_infos_both_spoken_without_human_turn() -> None:
    agent, session, h, clock = await _setup(mode="aus")
    st = _store(h)
    st.apply({"kind": "note", "op": "add", "text": NOTE1})
    st.apply({"kind": "note", "op": "add", "text": NOTE2})
    clock.t += 3
    h.status_takt_tick()
    await _finish(session)
    clock.t += 3
    h.status_takt_tick()
    assert len(_said_with(session, NOTE1)) == 1
    assert len(_said_with(session, NOTE2)) == 1


# ── 4. show-Karte ────────────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_new_show_card_announced_once() -> None:
    agent, session, h, clock = await _setup(mode="aus")
    card = {"id": "k1", "seq": 1, "kind": "text", "title": "Deploy-Plan Freitag", "text": "GEHEIMER INHALT"}
    h.on_card(CL, card)
    clock.t += 3
    h.status_takt_tick()
    assert len(_said_with(session, "Deploy-Plan Freitag")) == 1
    assert _said_with(session, "GEHEIMER INHALT") == []          # Inhalt nie vorlesen
    await _finish(session)
    h.on_card(CL, card)                                          # dieselbe Karte erneut
    clock.t += 3
    h.status_takt_tick()
    assert len(_said_with(session, "Deploy-Plan Freitag")) == 1
    h.on_card(CL, {**card, "id": "k2", "seq": 2, "title": "Testplan"})   # Positivkontrolle
    clock.t += 3
    h.status_takt_tick()
    assert len(_said_with(session, "Testplan")) == 1


# ── 5. AutoVoice: nur Inhalt ─────────────────────────────────────────────────────────────
def test_autovoice_same_info_never_twice_new_info_immediately() -> None:
    g = AutoVoice()
    assert g.allow(NOTE1) == (True, None)
    g.said(NOTE1)
    assert g.allow(NOTE1) == (False, "wiederholung")             # auch Stunden später
    assert g.allow(NOTE2) == (True, None)                        # Neues sofort, ohne Menschen-Turn
    g.said(NOTE2)
    assert g.allow(NOTE2)[0] is False


# ── 6. kein Verfall nach Zeit, nur inhaltlich ────────────────────────────────────────────
@pytest.mark.asyncio
async def test_old_unsaid_say_is_recalled_not_dropped_as_stale() -> None:
    agent, session, h, clock = await _setup(mode="aus")
    h.unsaid_note(LINE, "operator", CL, seq=17)
    clock.t += 300                                               # main: nach 60 s "stale" verworfen
    h.status_takt_tick()
    assert len(_said_with(session, LINE)) == 1


@pytest.mark.asyncio
async def test_superseded_unsaid_say_is_not_recalled() -> None:
    agent, session, h, clock = await _setup(mode="aus")
    h.unsaid_note(LINE, "operator", CL, seq=17)
    from agent.tests.test_status_takt import _board  # noqa: PLC0415

    await _board(h, "Nächster Schritt", done=[LINE])             # inhaltlich überholt: erledigt
    clock.t += 30
    h.status_takt_tick()
    assert _said_with(session, LINE) == []


# ── 7. Nachholen mit Themenbezug, gebündelt ─────────────────────────────────────────────
@pytest.mark.asyncio
async def test_recall_has_topic_reference_and_no_fixed_prefix() -> None:
    agent, session, h, clock = await _setup(mode="aus")
    h.unsaid_note(LINE, "operator", CL, seq=17)
    clock.t += 5
    h.status_takt_tick()
    ups = [u for u in _updates(session) if LINE in u]
    assert len(ups) == 1
    assert "Claude" in ups[0]                                    # Quelle/Themenbezug an Delta
    assert "Themenbezug" in ups[0]
    assert not any(OLD_PREFIX in x for x in session.said)        # nie der feste Vorspann


@pytest.mark.asyncio
async def test_two_points_same_source_one_bundled_recall() -> None:
    agent, session, h, clock = await _setup(mode="aus")
    h.unsaid_note(LINE, "operator", CL, seq=17)
    h.unsaid_note(LINE2, "operator", CL, seq=18)
    clock.t += 5
    h.status_takt_tick()
    ups = [u for u in _updates(session) if LINE in u or LINE2 in u]
    assert len(ups) == 1 and LINE in ups[0] and LINE2 in ups[0]  # eine Ansage, beide Punkte
    session.handles[-1].finish()
    await asyncio.sleep(0)
    clock.t += 5
    h.status_takt_tick()
    assert len([u for u in _updates(session) if LINE2 in u]) == 1   # nie zweimal


@pytest.mark.asyncio
async def test_topic_already_discussed_is_not_recalled() -> None:
    agent, session, h, clock = await _setup(mode="aus")
    h.unsaid_note(LINE, "operator", CL, seq=17)
    item = SimpleNamespace(role="user", interrupted=False,
                           text_content="Der Login-Fix ist gemergt, das Deployment am Abend passt.")
    session.listeners["conversation_item_added"](SimpleNamespace(item=item))
    clock.t += 5
    h.status_takt_tick()
    assert _said_with(session, LINE) == []                      # besprochen: nur Kontext
    h.unsaid_note(LINE2, "operator", CL, seq=18)                 # Positivkontrolle
    clock.t += 5
    h.status_takt_tick()
    assert len(_said_with(session, LINE2)) == 1


# ── 8. Takt-Regler beim Reconnect (06:39:38 "regler ignoriert (kein Mensch)") ─────────────
@pytest.mark.asyncio
async def test_takt_click_before_presence_is_applied_agent_still_rejected(caplog) -> None:  # noqa: ANN001
    import json as _json
    import logging

    agent, session, h, clock = await _setup(mode="aus")
    with caplog.at_level(logging.INFO):
        pkt = SimpleNamespace(data=_json.dumps({"stage": "1min", "via": "click"}).encode(),
                              participant=SimpleNamespace(identity="host-inhaber-neu", kind=0, attributes={}))
        await h.on_takt(pkt)                                     # Mensch, noch nicht in remote_participants
        bot = SimpleNamespace(data=_json.dumps({"stage": "off"}).encode(),
                              participant=SimpleNamespace(identity="claude-x", kind=0, attributes={"vh.role": "agent"}))
        await h.on_takt(bot)                                     # Agent darf den Regler nie stellen
    msgs = [r.getMessage() for r in caplog.records]
    assert "[status-takt] regler stufe=1min" in msgs
    assert "[status-takt] regler ignoriert (kein Mensch)" in msgs
    assert "[status-takt] regler stufe=off" not in msgs
