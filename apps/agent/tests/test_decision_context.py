"""Hintergrund zu Entscheidungen für Delta (Produktentscheidung 19.10.2026 abends).

"Genügend Kontext, dass Delta mehr weiß als die eine Zeile": `context` (verborgen, max 1500),
`recent` (letzter Turn der fragenden Session) und ein Schnappschuss des Anlegers beim Anlegen.
context sieht der Mensch seit 21.10. aufgeklappt (test_decision_page_details.py); Delta erklärt die Frage auf "Was ist damit gemeint?". Ohne
Hintergrund bittet Delta den Anleger, sie einfacher zu stellen (verdict unclear)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from agent import bridge, projects
from agent import decisions as dm
from agent import lang as call_lang
from agent.tests.test_decisions import _PEERS, _board, _hub, _rpc

CTX = ("Es geht um den Release der CLI 0.19. Bei Ja geht das Paket jetzt auf PyPI und der Pin "
       "wird erhöht. Bei Nein warte ich bis morgen. Wichtig, weil Inhaber die neuen Befehle heute braucht.")


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(call_lang, "_current", "de")


def test_context_limits_and_hidden_from_page():
    b, _ = _board()
    it, _out, _ = b.apply("op-a", "dev2", {"question": "Release jetzt?", "context": CTX, "recent": "Tests grün."})
    assert it.context == " ".join(CTX.split()) and it.recent == "Tests grün."
    pub = it.public()
    # seit 21.10. aufklappbar auf der Karte (test_decision_page_details.py), recent bleibt intern
    assert pub["context"] == " ".join(CTX.split()) and "Tests grün" not in json.dumps(pub, ensure_ascii=False)
    with pytest.raises(dm.DecisionError) as e:
        dm.check_request({"question": "x?", "context": "a" * (dm.CONTEXT_MAX + 1)})
    assert e.value.status == 422 and "1500" in e.value.detail                     # nie still gekürzt
    with pytest.raises(dm.DecisionError):
        dm.check_request({"question": "x?", "recent": "a" * (dm.RECENT_MAX + 1)})
    # Update nur des Hintergrunds
    it2, _o, _ = b.apply("op-a", "dev2", {"id": it.id, "context": "Neuer Hintergrund."})
    assert it2.context == "Neuer Hintergrund." and it2.question == "Release jetzt?"


def test_explain_block_lists_open_decisions_with_background():
    b, _ = _board()
    a, _o, _ = b.apply("op-a", "dev2", {"question": "Release jetzt?", "context": CTX})
    a.snapshot = "Session dev2; Projekt Voicehook; macht gerade: baut die CLI"
    b.apply("op-a", "dev2", {"question": "Kurz oder lang?", "options": ["kurz", "lang"]})
    t = dm.explain_block(b.open_items(), en=False)
    assert "Nummer 1 (von dev2): Release jetzt?" in t and "Hintergrund: Es geht um den Release" in t
    # 23.10.: kein "Stand beim Fragen" mehr (veraltete Kopie, frischer Stand im Helfer-Block)
    assert "Stand beim Fragen" not in t and "baut die CLI" not in t
    assert "Nummer 2 (von dev2): Kurz oder lang? Optionen: A kurz, B lang." in t and "Kein Hintergrund." in t
    assert "was bei Ja und bei Nein passiert" in t and "nie selbst entscheiden" in t
    assert t.index("Nummer 1") < t.index("Nummer 2")   # aufsteigend nach Kartennummer (Produktentscheidung 22.10.)
    assert dm.explain_block([], en=False) == ""
    en = dm.explain_block(b.open_items(), en=True)
    assert "what happens on yes and on no" in en and "Background:" in en


@pytest.mark.parametrize(("text", "n"), [
    ("Was ist mit Nummer eins gemeint?", 1),
    ("Ich verstehe die Frage nicht.", 1),
    ("Erklär mir mal die Frage.", 1),
    ("What does number one mean?", 1),
    ("I don't understand the question.", 1),
    ("Ja für eins.", None),                       # Antwort, keine Nachfrage
    ("Was macht Claude gerade?", None),
    ("Was ist mit Nummer sieben gemeint?", None),  # gibt es nicht
])
def test_unclear_number(text: str, n: int | None):
    b, _ = _board()
    b.apply("op-a", "dev2", {"question": "Release jetzt?"})
    assert dm.unclear_number(text, b.open_items()) == n


def test_unclear_needs_number_with_several_open():
    b, _ = _board()
    b.apply("op-a", "dev2", {"question": "Release jetzt?"})
    b.apply("op-a", "dev2", {"question": "Doku auch?"})
    assert dm.unclear_number("Ich verstehe die Frage nicht.", b.open_items()) is None
    assert dm.unclear_number("Ich verstehe Nummer zwei nicht.", b.open_items()) == 2


@pytest.mark.asyncio
async def test_snapshot_attached_on_create_and_unclear_event_to_creator():
    hub, lp = _hub(*_PEERS.values())
    seen = []
    hub.snapshot_for = lambda op, sender: seen.append((op, sender)) or "Session dev2; Projekt Voicehook"
    out = await _rpc(hub, "dev2-bridge", {"question": "Release jetzt?", "sender": "mac: wt-cli"})
    assert out["ok"] and seen == [("dev2-bridge", "mac: wt-cli")]
    it = hub.board.by_number(out["number"])
    assert it.snapshot == "Session dev2; Projekt Voicehook"
    await _rpc(hub, "dev2-bridge", {"id": it.id, "question": "Release heute?", "sender": "mac: wt-cli"})
    assert len(seen) == 1                                                  # nur beim Anlegen
    assert "Projekt" not in json.dumps([o for _t, o, _d in lp.sent])       # nie an die Seite
    await hub.unclear(it.number, "inhaber")
    ev = [(o, d) for t, o, d in lp.sent if t == dm.TOPIC_EVENT][-1]
    assert ev[1] == ["dev2-bridge"] and ev[0]["verdict"] == "unclear" and ev[0]["sender"] == "mac: wt-cli"
    assert ev[0]["answer"] == "Inhaber versteht #1 nicht, bitte einfacher neu stellen."
    assert it.state == "open"                                              # Frage bleibt offen
    # Brücke: verdict unclear mit Text, Helfer-Frage geht in dessen Inbox (wie jede Antwort)
    nxt = bridge.decision_event(ev[0])
    assert nxt["verdict"] == "unclear" and nxt["text"].startswith("Inhaber versteht #1")


@pytest.mark.asyncio
async def test_relay_snapshot_and_grounding(monkeypatch):  # noqa: ANN001
    from agent.tests.test_status_takt import CL, _setup

    agent, session, h, clock = await _setup(mode=None)
    await h.on_status(SimpleNamespace(data=json.dumps({"doing": "baut die CLI 0.19", "open": ["Release"],
                                                       "done": ["Tests"]}).encode(),
                                      participant=SimpleNamespace(identity=CL)))
    snap = h.decision_snapshot(CL)
    assert "macht gerade: baut die CLI 0.19" in snap and "offen: Release" in snap and "erledigt: Tests" in snap
    b, _ = _board()
    it, _o, _ = b.apply(CL, "Claude", {"question": "Release jetzt?", "context": CTX})
    h.set_decision_board(lambda: b.open_items())
    await h.decisions_changed()
    assert "Hintergrund: Es geht um den Release der CLI 0.19." in agent.update_instructions.await_args.args[0]
    await asyncio.sleep(0)


def test_project_tags():
    assert projects.project_of("voicehook-v4-wt-natural") == "voicehook"
    assert projects.project_of("mac: vh-helper") == "voicehook"
    assert projects.project_of("Ring-Lab") == "voicehook"
    assert projects.project_of("/Users/o/acme-produkt") == "produkt"
    assert projects.project_of("Produkt Onboarding") == "produkt"
    assert projects.project_of("Kunde Müller") == "kunden"
    assert projects.project_of("Claude Code") == "sonstiges"
    assert projects.project_of("voicehook", override="Produkt") == "produkt"
    assert projects.normalize_project("Voicehook") == "voicehook"
    assert projects.normalize_project("alles") is None


def test_background_survives_restart():
    """Neustart (callstate, #494): Hintergrund und Schnappschuss bleiben erhalten."""
    b, _ = _board()
    it, _o, _ = b.apply("op-a", "dev2", {"question": "Release jetzt?", "context": CTX, "recent": "Tests grün."})
    it.snapshot = "Session dev2; Projekt Voicehook"
    b2, _ = _board()
    assert b2.load_dict(b.to_dict()) == 1
    r = b2.by_number(1)
    assert r.context == it.context and r.recent == "Tests grün." and r.snapshot == it.snapshot
