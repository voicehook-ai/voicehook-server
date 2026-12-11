"""Zahlenlisten aus ALLEN gesprochenen Quellen (P1 Produktentscheidung 23.10.2026, Raum lucid-vivid-nova-Z3WT).

Befund (Prod-Log 06:05-07:05 UTC, nur Metadaten): #641 filterte nur Deltas eigene Sätze und das
Kartenvorlesen. Gesprochen wurden aber fast nur operator.say vom Router (47 says, bis 432 Zeichen,
kein einziger [numlist]-Eintrag) plus Merkliste-Nachholen derselben Texte ("zurück u4/u12/u14").
Inhaber: "in keinem Fall Zahlenlisten hören".

Geprüft wird je Quelle (rot auf main, Positivkontrolle jeweils daneben):
  1. operator.say von Router/Helfer: nur die Liste wird "Details stehen beim Agenten.", Rest wörtlich.
  2. Merkliste/Nachholen eines Agententexts (Themenbezug-Einstieg aus #660): die Liste kommt nicht
     in die Nachhol-Anweisung, "Noch kurz von vorhin" kehrt nicht zurück.
  3. Delta behält im Kontext den ungefilterten Originaltext.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent import core
from agent import lang as call_lang
from agent.numlist import AGENT_LINE, speakable_agent
from agent.tests.test_status_takt import CL, _pkt, _setup

LEAD = "Der Router hat drei PRs geprüft."
NUMS = "Offen sind 641, 649, 613 und 655."
TAIL = "Bitte entscheide auf dem Board."
LIST_SAY = f"{LEAD} {NUMS} {TAIL}"
PLAIN_SAY = "PR 649 ist gemergt, der Deploy lief am 23.10. um 07:04 Uhr und kostet 3,20 Euro."


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")


def test_speakable_agent_replaces_only_the_list() -> None:
    assert speakable_agent(LIST_SAY) == f"{LEAD} {AGENT_LINE} {TAIL}"
    assert speakable_agent(PLAIN_SAY) == PLAIN_SAY   # Positivkontrolle: Einzelwerte, Datum, Betrag


async def _say(h, session, text: str, seq: int) -> None:  # noqa: ANN001
    await h.on_say(_pkt({"text": text, "seq": seq}, CL))
    for _ in range(5):
        await asyncio.sleep(0.02)


# ── 1. operator.say vom Router/Helfer ────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_operator_say_number_list_not_spoken() -> None:
    agent, session, h, clock = await _setup(mode=None)
    await _say(h, session, LIST_SAY, 1)
    spoken = [s for s in session.said if LEAD in s]
    assert spoken, session.said
    assert spoken[-1] == f"{LEAD} {AGENT_LINE} {TAIL}"
    assert "641" not in " ".join(session.said)


@pytest.mark.asyncio
async def test_operator_say_without_list_unchanged() -> None:   # Positivkontrolle
    agent, session, h, clock = await _setup(mode=None)
    await _say(h, session, PLAIN_SAY, 1)
    assert PLAIN_SAY in session.said


# ── 2. Merkliste/Nachholen eines Agententexts ────────────────────────────────────────
@pytest.mark.asyncio
async def test_merkliste_recall_number_list_not_spoken(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv("VOICEHOOK_AUTO_SAY_GATE", "0")
    agent, session, h, clock = await _setup(mode=None)
    h.unsaid_note(f"{NUMS} {TAIL}", "operator", CL, seq=7)
    clock.t += 30
    h.status_takt_tick()
    recalls = [s for s in session.said if "Themenbezug" in s]
    assert recalls, session.said
    assert "641" not in recalls[-1] and AGENT_LINE in recalls[-1], recalls[-1]
    assert not any(x.startswith("Noch kurz von vorhin") for x in session.said)   # kein fester Vorspann (#660)


@pytest.mark.asyncio
async def test_merkliste_recall_plain_unchanged(monkeypatch) -> None:   # Positivkontrolle  # noqa: ANN001
    monkeypatch.setenv("VOICEHOOK_AUTO_SAY_GATE", "0")
    agent, session, h, clock = await _setup(mode=None)
    line = "Der Login-Fix ist gemergt und wartet auf den Deploy um 18 Uhr."
    h.unsaid_note(line, "operator", CL, seq=8)
    clock.t += 30
    h.status_takt_tick()
    recalls = [s for s in session.said if "Themenbezug" in s]
    assert recalls and line in recalls[-1], session.said


# ── 3. Delta bekommt das Original als Kontext ────────────────────────────────────────
@pytest.mark.asyncio
async def test_delta_context_keeps_original_text() -> None:
    agent, session, h, clock = await _setup(mode=None)
    await _say(h, session, LIST_SAY, 1)
    short = f"{LEAD} {AGENT_LINE} {TAIL}"
    assert agent.operator_full.get(short) == LIST_SAY
    item = SimpleNamespace(type="message", role="assistant", text_content=short,
                           model_copy=lambda update: SimpleNamespace(**update))
    out = core.mark_agent_items([item], agent.operator_said, "Claude", agent.operator_said_by,
                                agent.operator_full)
    assert NUMS in out[0].content[0]


def test_mark_agent_items_without_full_unchanged() -> None:   # Positivkontrolle
    item = SimpleNamespace(type="message", role="assistant", text_content=PLAIN_SAY,
                           model_copy=lambda update: SimpleNamespace(**update))
    out = core.mark_agent_items([item], [PLAIN_SAY], "Claude")
    assert out[0].content[0].endswith(PLAIN_SAY)
