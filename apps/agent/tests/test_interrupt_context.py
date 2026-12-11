"""Unterbrechungs-Kontext (Produktentscheidung 22.10.2026): redet der Nutzer in eine laufende Ansage
(Delta ODER Router/Helfer) rein, geht seine Antwort an Delta UND an den Agenten MIT Kontext:
der zuletzt gesprochene Prompt mit Markierung bis wohin er gehört wurde (spoken_chars aus
say_status) plus der ungesagte Rest.

Format (wörtlich):
    [Unterbrechungs-Kontext]
    gehoert: "...bis hier⟂"
    nicht mehr gehoert: "..."
    Nutzer sagte: "..."

Der Kontext hängt sich additiv an die vorhandene Barge-in-Mechanik an: die
spoken_chars-Quelle (_spoken_text), die Verdict-Entscheidung (_verdict) und die reason-Logik
in _on_done bleiben unverändert; neu sind nur das context-Feld in der say_status-Nutzlast
(nur bei gezähltem Abbruch) und der Zugriff agent.barge_context(user_said).
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from livekit.agents import Agent, llm

from agent import relay
from agent.relay import (
    BARGE_HINT_ID,
    TOPIC_SAY_STATUS,
    barge_context_block,
    unspoken_rest,
)
from agent.tests.test_say_queue import QUIET, _build, _pkt

MARK = relay.BARGE_HEARD_MARK
LONG = "Der Fix ist gebaut und getestet. Der Pull Request wartet auf deine Freigabe."


def _tr(text: str, final: bool = True, speaker: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(transcript=text, is_final=final, speaker_id=speaker, item_id="GI")


def _full_status(room) -> list[dict]:  # noqa: ANN001
    out = []
    for c in room.local_participant.publish_data.await_args_list:
        if c.kwargs.get("topic") == TOPIC_SAY_STATUS:
            out.append(json.loads(c.kwargs["payload"].decode()))
    return out


# ── 1. Reiner Formatierer: das wörtliche Spec-Format ──────────────────────────────────
def test_block_format_is_verbatim_spec():
    full = "Der Fix ist gebaut und getestet. Der Pull Request wartet."
    spoken = "Der Fix ist gebaut und getestet."
    block = barge_context_block(full, spoken, "Moment, warte mal")
    assert block == (
        "[Unterbrechungs-Kontext]\n"
        f'gehoert: "Der Fix ist gebaut und getestet.{MARK}"\n'
        'nicht mehr gehoert: "Der Pull Request wartet."\n'
        'Nutzer sagte: "Moment, warte mal"'
    )


def test_block_marks_exactly_at_spoken_chars():
    full = "Eins zwei drei vier fünf."
    spoken = "Eins zwei drei"
    block = barge_context_block(full, spoken, "stopp")
    assert f'gehoert: "Eins zwei drei{MARK}"' in block
    assert f'nicht mehr gehoert: "{unspoken_rest(full, spoken)}"' in block


def test_block_empty_rest_when_all_spoken():
    full = "Alles gesagt."
    block = barge_context_block(full, full, "ja")
    assert f'gehoert: "Alles gesagt.{MARK}"' in block
    assert 'nicht mehr gehoert: ""' in block


def test_block_nothing_spoken_marks_at_start():
    block = barge_context_block("Noch nichts gehört davon.", "", "was?")
    assert f'gehoert: "{MARK}"' in block
    assert 'nicht mehr gehoert: "Noch nichts gehört davon."' in block


# ── 2. Normal-Modus: gezählter Abbruch trägt den Kontext in die say_status-Nutzlast ──
@pytest.mark.asyncio
async def test_normal_counted_barge_puts_context_in_say_status(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0")   # VAD-Dauer-Schwelle hier aus
    session, agent, room, h = _build(live=False)
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    session.user("speaking")                           # echte Nutzersprache (VAD)
    h.on_user_transcript(_tr("Moment warte mal kurz bitte", final=True))
    session.handles[0].finish("Der Fix ist gebaut und getestet.", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    cut = [p for p in _full_status(room) if p["state"] == "interrupted" and p["reason"] == "barge_in"]
    assert len(cut) == 1
    ctx = cut[0].get("context")
    assert ctx is not None
    assert ctx["heard"] == "Der Fix ist gebaut und getestet."
    assert ctx["unheard"] == "Der Pull Request wartet auf deine Freigabe."
    assert ctx["mark"] == MARK


@pytest.mark.asyncio
async def test_normal_false_barge_has_no_context():
    """Fehlauslöser (Geräusch/Echo, kein Nutzer-Transkript): kein Kontext, nichts zu melden."""
    session, _agent, room, h = _build(live=False)
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    session.handles[0].finish("Der Fix ist", interrupted=True)        # kein Transkript
    await asyncio.sleep(QUIET * 3)
    cut = [p for p in _full_status(room) if p["state"] == "interrupted"]
    assert cut and cut[0]["reason"] == "no_user_speech"
    assert all("context" not in p for p in cut)


# ── 3. Live-Modus: Nutzersprache bricht Deltas Ansage ab, Kontext in say_status ──────
@pytest.mark.asyncio
async def test_live_barge_puts_context_in_say_status(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_LIVE_BARGE_IN_MS", "50")
    monkeypatch.setenv("VOICEHOOK_LIVE_BARGE_CONFIRM_MS", "100")
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0")
    session, _agent, room, h = _build(live=True)
    await h.on_say(_pkt({"text": LONG, "seq": 3}))
    await asyncio.sleep(QUIET * 3)
    hd = session.handles[0]
    hd.cut_at = "Der Fix ist gebaut und getestet."
    session.agent_state, session.current_speech = "speaking", hd
    session.listeners["agent_state_changed"](
        SimpleNamespace(old_state="listening", new_state="speaking"))
    await asyncio.sleep(0.06)
    session.user("speaking")
    h.on_user_transcript(_tr("Moment warte mal", final=False))
    await asyncio.sleep(0.2)
    assert hd.interrupted is True
    await asyncio.sleep(QUIET)
    cut = [p for p in _full_status(room) if p["state"] == "interrupted" and p["reason"] == "barge_in"]
    assert len(cut) == 1
    ctx = cut[0].get("context")
    assert ctx is not None and ctx["heard"] == "Der Fix ist gebaut und getestet."
    assert ctx["unheard"] == "Der Pull Request wartet auf deine Freigabe."


# ── 4. Zugriff: agent.barge_context(user_said) baut den vollen Block aus dem letzten Abbruch ──
@pytest.mark.asyncio
async def test_agent_barge_context_builds_full_block_after_counted_barge(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0")
    session, agent, room, h = _build(live=False)
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    session.user("speaking")
    h.on_user_transcript(_tr("Moment warte mal kurz", final=True))
    session.handles[0].finish("Der Fix ist gebaut und getestet.", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    block = agent.barge_context("Moment, warte mal")
    assert block is not None
    assert block.startswith("[Unterbrechungs-Kontext]")
    assert f'gehoert: "Der Fix ist gebaut und getestet.{MARK}"' in block
    assert 'nicht mehr gehoert: "Der Pull Request wartet auf deine Freigabe."' in block
    assert 'Nutzer sagte: "Moment, warte mal"' in block


@pytest.mark.asyncio
async def test_agent_barge_context_none_without_prior_barge():
    _session, agent, _room_, _h = _build(live=False)
    assert agent.barge_context("irgendwas") is None


@pytest.mark.asyncio
async def test_agent_barge_context_is_consumed_once(monkeypatch):
    """Ein Abbruch -> genau EIN Kontext-Block (der nächste normale Turn trägt keinen alten)."""
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0")
    session, agent, room, h = _build(live=False)
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    session.user("speaking")
    h.on_user_transcript(_tr("Moment warte mal kurz", final=True))
    session.handles[0].finish("Der Fix ist gebaut und getestet.", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    assert agent.barge_context("erste Antwort") is not None
    assert agent.barge_context("zweite Antwort") is None


# ── 5. Die offene Kartenfrage (c) hängt an den Block ──────────────────────────────────
@pytest.mark.asyncio
async def test_agent_barge_context_appends_open_card_question(monkeypatch):
    """(c): war eine Karte/Frage offen, trägt der Block eine knappe 'offene Frage:'-Zeile."""
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0")
    session, agent, room, h = _build(live=False)
    # offene Entscheidung aus dem vorhandenen Decisions-Zustand (id, Nummer, Frage, Optionen)
    h.set_decisions(lambda: [("d1", 1, "Pull Request mergen?", ["ja", "nein"])])
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    session.user("speaking")
    h.on_user_transcript(_tr("Moment warte mal kurz", final=True))
    session.handles[0].finish("Der Fix ist gebaut und getestet.", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    block = agent.barge_context("ja")
    assert block is not None
    assert "offene Frage: Pull Request mergen?" in block
    # die (a)/(b)-Zeilen bleiben unverändert erhalten
    assert f'gehoert: "Der Fix ist gebaut und getestet.{MARK}"' in block
    assert 'Nutzer sagte: "ja"' in block


@pytest.mark.asyncio
async def test_agent_barge_context_no_question_line_when_none_open(monkeypatch):
    """Keine Karte offen -> keine 'offene Frage:'-Zeile (sie fällt weg)."""
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0")
    session, agent, room, h = _build(live=False)
    h.set_decisions(lambda: [])
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    session.user("speaking")
    h.on_user_transcript(_tr("Moment", final=True))
    session.handles[0].finish("Der Fix ist gebaut und getestet.", interrupted=True)
    await asyncio.sleep(QUIET * 3)
    block = agent.barge_context("ja")
    assert block is not None
    assert "offene Frage" not in block


# ── 6. Delta-Turn-Injektion: der Kontext landet VOR Deltas Antwort in chat_ctx ─────────
async def _counted_barge(h, session, user_said_to_bot: str, spoken_prefix: str) -> None:  # noqa: ANN001
    """Löst einen gezählten Barge-in aus: say LONG, Nutzer redet rein, Ansage bricht bei
    `spoken_prefix` ab (spoken_chars = diese Wörter). Danach wartet last_barge auf die Antwort."""
    await h.on_say(_pkt({"text": LONG, "seq": 1}))
    session.user("speaking")
    h.on_user_transcript(_tr(user_said_to_bot, final=True))
    session.handles[0].finish(spoken_prefix, interrupted=True)
    await asyncio.sleep(QUIET * 3)


async def _delta_turn(agent, monkeypatch, user_text: str):  # noqa: ANN001, ANN202
    """Fährt Deltas Normal-Turn (llm_node) für `user_text` und fängt das chat_ctx ab, das an
    das Modell geht; gibt die injizierte BARGE_HINT_ID-Systemzeile zurück (oder None)."""
    seen: dict = {}

    async def fake_llm_node(_agent, ctx, _tools, _ms):  # noqa: ANN001, ANN202
        seen["items"] = list(ctx.items)
        yield "ok"

    monkeypatch.setattr(Agent.default, "llm_node", fake_llm_node)
    ctx = llm.ChatContext.empty()
    ctx.add_message(role="user", content=user_text)
    [c async for c in agent.llm_node(ctx, [], None)]
    hint = next((i.text_content for i in seen.get("items", [])
                 if getattr(i, "id", None) == BARGE_HINT_ID), None)
    return hint


@pytest.mark.asyncio
async def test_barge_context_injected_into_delta_turn_word_exact(monkeypatch):
    """Beweis (Testcall-Beleg): wurden GENAU X Wörter gesprochen (spoken_chars auf eine
    Wortgrenze), trägt der in Deltas chat_ctx eingespeiste Kontext GENAU diese X Wörter als
    'gehoert' und den Rest als 'nicht mehr gehoert', plus die Nutzeräußerung, plus die offene
    Kartenfrage. Deterministisch, keine Wanduhr."""
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0")
    session, agent, room, h = _build(live=False)
    h.set_decisions(lambda: [("d1", 1, "Pull Request mergen?", ["ja", "nein"])])
    # Abbruch GENAU an einer Wortgrenze: die ersten 6 Wörter des ersten Satzes
    spoken = "Der Fix ist gebaut und getestet."
    assert spoken in LONG and len(spoken.split()) == 6   # X = 6 Wörter, vor dem Abbruch
    await _counted_barge(h, session, "Moment, warte mal", spoken)

    hint = await _delta_turn(agent, monkeypatch, "ja")
    assert hint is not None, "Unterbrechungs-Kontext wurde nicht in Deltas chat_ctx injiziert"
    # (a) genau die X gesprochenen Wörter als 'gehoert', bis zur Abbruchmarke
    assert f'gehoert: "{spoken}{MARK}"' in hint
    heard_part = hint.split('gehoert: "', 1)[1].split(MARK, 1)[0]
    assert heard_part.split() == spoken.split()          # WORT-GENAU: X rein -> X als gehört
    # der Rest (nicht gehört) ist exakt der ungesagte Teil, kein einziges gehörtes Wort doppelt
    assert 'nicht mehr gehoert: "Der Pull Request wartet auf deine Freigabe."' in hint
    assert f'nicht mehr gehoert: "{unspoken_rest(LONG, spoken)}"' in hint
    # (b) die Nutzeräußerung
    assert 'Nutzer sagte: "ja"' in hint
    # (c) die offene Kartenfrage
    assert "offene Frage: Pull Request mergen?" in hint


@pytest.mark.asyncio
async def test_no_barge_no_injection_positive_control(monkeypatch):
    """Positivkontrolle: ohne vorherigen Barge-in wird NICHTS in Deltas chat_ctx injiziert."""
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0")
    session, agent, room, h = _build(live=False)
    h.set_decisions(lambda: [("d1", 1, "Pull Request mergen?", ["ja", "nein"])])
    # kein _counted_barge: last_barge ist leer
    hint = await _delta_turn(agent, monkeypatch, "wie ist der Stand?")
    assert hint is None


@pytest.mark.asyncio
async def test_barge_context_injected_once_then_gone(monkeypatch):
    """Der Kontext wird genau EINMAL injiziert; der nächste Turn ohne neuen Abbruch trägt nichts."""
    monkeypatch.setenv("VOICEHOOK_BARGE_MIN_S", "0")
    session, agent, room, h = _build(live=False)
    await _counted_barge(h, session, "Moment", "Der Fix ist gebaut und getestet.")
    first = await _delta_turn(agent, monkeypatch, "ja")
    assert first is not None
    second = await _delta_turn(agent, monkeypatch, "und weiter?")
    assert second is None
