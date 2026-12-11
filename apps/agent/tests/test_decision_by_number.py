"""Live-Bug 21.10. (Inhaber im Call): "Der Delta weiß nicht mal, was Entscheidung Nummer neun ist."

Ursache: awareness.decisions_overview zeigte nur die OPEN_MAX (10) neuesten offenen Fragen, der Rest
stand als Zähler da ("Dazu 20 weitere offene"). Bei bis zu 30 offenen (Router + 9 Helfer) fehlte
Nummer 9 in Deltas Kontext, und vor dem Delta-Gate gab es keinen festen Weg.

Fix: jede Nummer bleibt nachschlagbar (decisions_digest), "Was ist Frage neun?" beantwortet Delta
fest in einem Satz (awareness.asks_number, number_sentence, decisions.Hub.lookup), ohne Zahlenliste.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re

import pytest

from agent import awareness
from agent import decisions as dm
from agent import lang as call_lang
from agent.tests.test_decisions import _PEERS, _hub, _rpc

HELPERS = ["Mac: Steuern", "devbox: Lager-Box", "devbox: voicehook-dev", None]


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")


def _thirty() -> dm.Board:
    """30 offene wie im Call vivid-ivory-spark-JSZ3: Router und Helfer gemischt, lange Fragen."""
    b = dm.Board()
    for k in range(1, 31):
        body = {"question": f"Frage {k}: soll der Schritt {k} so live gehen " + "mit Begründung " * 6}
        if HELPERS[k % 4]:
            body["sender"] = HELPERS[k % 4]
        b.apply(f"op{k % 4}", "Claude", body)
    nine = b.by_number(9)
    nine.question = "Soll ich PR 540 mergen, obwohl die E2E-Suite noch läuft?"
    nine.options = ["jetzt mergen", "auf E2E warten"]
    return b


def _numbers(text: str) -> set[int]:
    return {int(n) for n in re.findall(r"Nummer (\d+)", text)}


# ----- Kontext: jede Nummer bleibt drin --------------------------------------------------

def test_overview_keeps_every_open_number_with_thirty_open():
    b = _thirty()
    t = awareness.decisions_overview(b.ordered(), lambda i: False, en=False)
    assert _numbers(t) == set(range(1, 31))                       # auf main: nur 21..30
    assert "Nummer 9 (von Helfer Lager-Box, offen): Soll ich PR 540 mergen" in t
    assert "weitere offene." not in t                              # kein bloßer Zähler mehr
    assert len(t) < awareness.BUDGET + awareness.DIGEST_BUDGET + 1200


def test_overview_older_answered_stay_short():
    b = _thirty()
    for n in range(1, 13):
        it = b.by_number(n)
        it.state, it.verdict, it.decided_at = "decided", "yes", 1000.0 + n
    t = awareness.decisions_overview(b.ordered(), lambda i: False, en=False)
    _head, _sep, answered = t.partition("Beantwortet, neueste zuerst:")
    assert "Ältere beantwortete, kurz:" in answered
    assert "Nummer 1 (von Helfer Lager-Box, beantwortet mit ja)" in answered
    assert _numbers(t) == set(range(1, 31))


def test_digest_ascending_status_sender_and_budget():
    b = _thirty()
    b.by_number(2).state, b.by_number(2).verdict = "decided", "no"
    d = awareness.decisions_digest(b.ordered(), en=False)
    nums = [int(n) for n in re.findall(r"Nummer (\d+)", d)]
    assert nums == list(range(1, 31))
    assert "Nummer 2 (von Helfer voicehook-dev, beantwortet mit nein)" in d
    assert "Nummer 3 (von Claude, offen)" in d
    assert len(d) <= awareness.DIGEST_BUDGET
    # knappes Budget: erst ohne Fragetext, alle Nummern bleiben
    tight = awareness.decisions_digest(b.ordered(), en=False, budget=1500)
    assert [int(n) for n in re.findall(r"Nummer (\d+)", tight)] == list(range(1, 31))
    assert "Nummer 2 (von Helfer voicehook-dev, beantwortet mit nein)." in tight
    # viel zu knapp: nur beantwortete fallen weg (als Zähler), offene nie
    small = awareness.decisions_digest(b.ordered(), en=False, budget=600)
    assert "Nummer 2 " not in small and "Nummer 30 " in small and "Dazu 1 weitere ohne Eintrag." in small
    assert len(re.findall(r"Nummer \d+", small)) == 29
    assert awareness.decisions_digest([], en=False) == ""


def test_digest_english(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "en")
    b = _thirty()
    d = awareness.decisions_digest(b.ordered(), en=True)
    assert "Number 9 (from helper Lager-Box, open): Soll ich PR 540 mergen" in d


# ----- Erkennung: "Was ist Frage neun?" -------------------------------------------------

@pytest.mark.parametrize("text,n", [
    ("Was ist Frage neun?", 9),
    ("Delta, was ist Frage neun?", 9),
    ("Was ist denn Nummer 9?", 9),
    ("Worum geht es bei Entscheidung neun?", 9),
    ("Worum gehts bei Nummer zwölf", 12),
    ("Lies mir mal Frage neun vor", 9),
    ("Was steht in Nummer dreiundzwanzig?", 23),
    ("Was war nochmal die Frage neun?", 9),
    ("Frage neun?", 9),
    ("Und Nummer 9?", 9),
    ("What is number nine?", 9),
    ("What's question 12?", 12),
    ("Read me decision nine", 9),
])
def test_asks_number_hits(text, n):
    assert awareness.asks_number(text) == n


@pytest.mark.parametrize("text", [
    "Daumen hoch für neun",              # Abstimmen (parse_voice)
    "Nummer neun ja",
    "Nummer neun löschen",               # Auftrag
    "Nummer neun",                       # ohne Fragezeichen kein Nachschlagen
    "Was ist mit Nummer neun gemeint?",  # Erklären (unclear_number)
    "Was ist offen?",
    "Mach Nummer neun fertig",
    "Was ist der Stand bei der Produkt?",
    "",
])
def test_asks_number_misses(text):
    assert awareness.asks_number(text) is None


# ----- Deltas Satz: genau eine Nummer, keine Liste --------------------------------------

def test_number_sentence_open_one_sentence_with_content():
    b = _thirty()
    s = awareness.number_sentence(b.ordered(), 9, en=False)
    assert s == ("Nummer 9 ist noch offen, Helfer Lager-Box fragt: Soll ich PR 540 mergen, obwohl die "
                 "E2E-Suite noch läuft? Zur Wahl stehen jetzt mergen oder auf E2E warten.")
    assert _numbers(s) == {9}                                       # nie eine Nummernliste
    assert "\n" not in s and not re.search(r"\b\d+\.\s", s)
    assert "jetzt mergen oder auf E2E warten" in s


def test_number_sentence_decided_and_missing():
    b = _thirty()
    it = b.by_number(9)
    it.state, it.verdict, it.option, it.by, it.via = "decided", "option", 1, "Inhaber", "click"
    s = awareness.number_sentence(b.ordered(), 9, en=False)
    assert s.startswith("Nummer 9 von Helfer Lager-Box ist beantwortet mit Option B auf E2E warten von Inhaber per Klick")
    assert s.endswith("die Frage war: Soll ich PR 540 mergen, obwohl die E2E-Suite noch läuft?")
    assert awareness.number_sentence(b.ordered(), 77, en=False) == "Eine Nummer 77 gibt es auf dem Board nicht."
    assert awareness.number_sentence(b.ordered(), 77, en=True) == "A number 77 is not on the board."


# ----- Hub und Verdrahtung --------------------------------------------------------------

def test_hub_lookup_answers_helper_question_without_content_in_log(caplog):
    async def go():
        hub, _lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        for k in range(1, 10):
            await _rpc(hub, "dev2-bridge", {"question": f"Frage {k} vom Helfer?", "sender": "Mac: Steuern"})
        with caplog.at_level("INFO", logger=dm.logger.name):
            s = hub.lookup("Delta, was ist Frage neun?")
        assert s == "Nummer 9 ist noch offen, Helfer Steuern fragt: Frage 9 vom Helfer?"
        assert hub.lookup("Daumen hoch für neun") is None            # Positivkontrolle: kein Nachschlagen
        assert hub.voice("Was ist Frage neun?") is None              # kein Abstimmen
        assert "[decide] lookup n=9" in caplog.text and "vom Helfer" not in caplog.text
        assert hub.lookup("Was ist Frage 77?") is None and not hub.is_lookup("Was ist Frage 77?")
        assert hub.is_lookup("Was ist Frage neun?")
    asyncio.run(go())


def test_relay_hook_lookup_stops_llm_before_delta_gate():
    """Normal: on_user_turn_completed -> operator_decision -> fester Satz, kein LLM, kein Wartesatz."""
    from unittest.mock import MagicMock

    from livekit.agents import StopResponse

    from agent.relay import RelayAgent

    async def go():
        hub, _lp = _hub(_PEERS["inhaber"], _PEERS["dev2"])
        for k in range(1, 10):
            await _rpc(hub, "dev2-bridge", {"question": f"Frage {k}?"})
        agent = RelayAgent(instructions="x", speakers=None)
        said: list[str] = []
        agent.operator_decision = lambda t: bool((s := hub.voice(t) or hub.lookup(t)) and not said.append(s))
        msg = MagicMock()
        msg.text_content = "Was ist Frage neun?"
        with pytest.raises(StopResponse):
            await agent.on_user_turn_completed(MagicMock(), new_message=msg)
        assert said == ["Nummer 9 ist noch offen, dev2 fragt: Frage 9?"]
    asyncio.run(go())


def test_worker_wires_lookup_normal_and_live():
    from agent import worker

    src = inspect.getsource(worker)
    assert "sentence = dec_hub.lookup(text)" in src                       # Normal (_decision_voice)
    assert "dec_hub.voice(text) or dec_hub.lookup(text)" in src           # Live (_decision_live)
    assert "dec_hub.is_voice_command(text) or dec_hub.is_lookup(text)" in src   # nur an Menschen


# ----- Gleichheit Seite, CLI und Delta (Produktentscheidung 21.10.: "Am Ende muss es so sein, dass die Beteiligten
# im CLI, also der Router und Delta, auf jeden Fall alles, was ich sehe, auch sehen.") -------------

def test_page_cli_and_delta_see_the_same_decisions():
    from types import SimpleNamespace

    async def go():
        hub, lp = _hub(*_PEERS.values())
        for k in range(1, 13):
            body = {"question": f"Frage {k} vom Router?"}
            if k % 3 == 0:
                body = {"question": f"Frage {k} vom Helfer?", "sender": "Mac: Steuern"}
            # Router-Fragen von dev2, Helfer-Fragen über claude-x: claude-x selbst hat keine offene
            # Frage, sonst legt das Board für diese Quelle keinen Entwurf an (has_open_from, #583)
            await _rpc(hub, "claude-x" if k % 3 == 0 else "dev2-bridge", body)
        auto = await hub.create_auto("claude-x", None, "Soll der Agent auf Freigabe warten?", None)
        assert auto is not None and auto.auto                        # wie Nummer 20 im Call
        for n in (1, 4, 7):
            assert hub.voice(f"Daumen hoch für {n}")
        await asyncio.sleep(0.01)

        lp.sent.clear()
        await hub.replay_to("inhaber")                                # was Inhaber auf der Seite sieht
        page = {o["item"]["n"]: o["item"] for o, _d in lp.sent.topics(dm.TOPIC_STATE) if o.get("op") == "upsert"}
        listing = json.loads(await hub.list_rpc(SimpleNamespace(caller_identity="claude-x", payload="{}")))
        cli_open = {r["number"] if "number" in r else r["n"] for r in listing["open"]}
        delta = awareness.decisions_overview(hub.board.ordered(), lambda i: True, en=False)

        assert set(page) == set(range(1, 14))
        assert _numbers(delta) == set(page)                                        # Delta: alles
        assert cli_open == {n for n, it in page.items() if it["state"] == "open"}  # Router: alle offenen
        assert f"Nummer {auto.number} (von Claude, automatisch erkannt)" in delta
        head, _sep, answered = delta.partition("Beantwortet, neueste zuerst:")   # gleicher Status
        assert _numbers(head) == {n for n, it in page.items() if it["state"] == "open"}
        assert _numbers(answered) == {n for n, it in page.items() if it["state"] == "decided"} == {1, 4, 7}
    asyncio.run(go())


def test_delta_sees_every_number_at_scale():
    """30 offene plus 40 beantwortete: Delta kennt jede Nummer der Seite."""
    b = dm.Board()
    for k in range(1, 71):
        it, _o, _ = b.apply(f"op{k % 4}", "Claude", {"question": f"Frage {k} " + "mit Begründung " * 8})
        if k <= 40:
            it.state, it.verdict, it.decided_at = "decided", "yes", 1000.0 + k
    t = awareness.decisions_overview(b.ordered(), lambda i: True, en=False)
    assert _numbers(t) == {i.number for i in b.ordered()} == set(range(1, 71))
    assert "ohne Eintrag" not in t
    assert len(t) < 8500                                           # Prompt-Obergrenze (~2k Token)


def test_overview_mixed_announced_keeps_every_open_number_once():
    """Review-Fund: neu (#1-9, nicht angesagt) und angesagt (#10-30) gemischt; die ausführlich
    gezeigten sind nicht die obersten nach Nummer, der Rest muss trotzdem vollständig sein."""
    b = _thirty()
    t = awareness.decisions_overview(b.ordered(), lambda i: i.number >= 10, en=False)
    nums = [int(n) for n in re.findall(r"Nummer (\d+)", t)]
    assert sorted(nums) == list(range(1, 31))                     # jede genau einmal


def test_digest_long_helper_names_and_auto_never_drop_open():
    b = dm.Board()
    # 25 Helfer/auto + 5 vom Haupt-Agenten
    for k in range(1, 31):
        body = {"question": f"Frage {k} " + "lang " * 30}
        if k <= 25:
            body["sender"] = f"MacBook-Pro-von-Inhaber: Sehr langer Session-Name {k}"
        it, _o, _ = b.apply(f"op{k}", "Claude", body)
        it.auto = k <= 25 and k % 2 == 0
    d = awareness.decisions_digest(b.ordered(), en=False)
    assert [int(n) for n in re.findall(r"Nummer (\d+)", d)] == list(range(1, 31))
    assert "ohne Eintrag" not in d
