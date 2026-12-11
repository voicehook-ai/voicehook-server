"""Kontext und FAQ einer Entscheidung auf der Seite (Produktentscheidung 21.10.2026: "der soll das ruhig mit
Aufklappfeil sichtbar machen, den Kontext ... sollte aber ordentlich formatiert dort stehen ...
nicht alles einen Kontext zeigen, sondern das, was relevant für den Leser ist").

Item.public (Paket delta.decisions, geht nur an Menschen im Raum) trägt jetzt `context` und `faq`,
mit Grenzen; Zeilenumbrüche im context bleiben (Was / Warum / Bei Ja / Bei Nein je Zeile), Delta
bekommt ihn weiter in einer Zeile. Automatisch erkannte Fragen zeigen keinen Kontext (der Text ist
der interne Erkennungsvermerk). snapshot und recent bleiben intern.
"""

from __future__ import annotations

import asyncio
import json

from agent import decisions as dm
from agent import promptleak
from agent.tests.test_decisions import _PEERS, _board, _hub, _rpc

CTX = "Was: Fix für den Login.\nWarum: Kunden kommen nicht rein.\n\nBei Ja: geht jetzt live.\nBei Nein: wartet bis morgen."
FAQ = [{"q": "Was ändert sich?", "a": "Nur der Login."}, {"q": "Risiko?", "a": "Gering, Tests grün."}]


def test_public_carries_context_and_faq_for_the_page():
    b, _ = _board()
    it, _o, _ = b.apply("op-a", "dev2", {"question": "Fix deployen?", "context": CTX, "faq": FAQ,
                                         "recent": "Tests grün, intern."})
    it.snapshot = "Session dev2; macht gerade: intern"
    pub = it.public()
    assert pub["context"] == "Was: Fix für den Login.\nWarum: Kunden kommen nicht rein.\nBei Ja: geht jetzt live.\nBei Nein: wartet bis morgen."
    assert pub["faq"] == FAQ
    dump = json.dumps(pub, ensure_ascii=False)
    assert "intern" not in dump and "snapshot" not in pub and "recent" not in pub   # nur leserrelevant


def test_public_without_context_has_no_detail_fields():
    b, _ = _board()
    it, _o, _ = b.apply("op-a", "dev2", {"question": "Ohne Hintergrund?"})
    pub = it.public()
    assert "context" not in pub and "faq" not in pub


def test_context_keeps_lines_but_limits_them():
    b, _ = _board()
    many = "\n".join(f"Zeile {i}." for i in range(30))
    it, _o, _ = b.apply("op-a", "dev2", {"question": "Viele Zeilen?", "context": "  a   b \r\n\n\t c  "})
    assert it.context == "a b\nc"
    it2, _o, _ = b.apply("op-a", "dev2", {"question": "Noch mehr?", "context": many})
    lines = it2.context.split("\n")
    assert len(lines) == dm.CONTEXT_LINES and lines[-1].startswith(f"Zeile {dm.CONTEXT_LINES - 1}")
    assert "Zeile 29" in it2.context   # nichts verloren, Rest in der letzten Zeile


def test_public_caps_lengths_even_for_restored_items():
    b, _ = _board()
    it, _o, _ = b.apply("op-a", "dev2", {"question": "Grenzen?"})
    it.context = "x" * 5000                       # z. B. alter Stand aus callstate
    it.faq = [{"q": "q" * 900, "a": "a" * 900}] * 7
    pub = it.public()
    assert len(pub["context"]) <= dm.CONTEXT_MAX
    assert len(pub["faq"]) == 3 and all(len(f["q"]) <= 200 and len(f["a"]) <= 200 for f in pub["faq"])


def test_auto_detected_question_shows_no_context():
    b, _ = _board()
    it = b.create_auto("op-a", "dev2", None, "Soll ich mergen?", "Automatisch erkannt: dev2 schrieb ...")
    assert it is not None and it.context
    assert "context" not in it.public()


def test_explain_block_stays_one_line_for_delta():
    b, _ = _board()
    b.apply("op-a", "dev2", {"question": "Fix deployen?", "context": CTX})
    t = dm.explain_block(b.open_items(), en=False)
    assert "\n" not in t and "Hintergrund: Was: Fix für den Login. Warum: Kunden kommen nicht rein." in t
    assert "aufklappen" in t   # Delta weiß: der Mensch kann den Hintergrund selbst lesen


def test_context_reaches_only_humans_via_rpc():
    """Anlegen per RPC: das Paket mit dem Kontext geht an die Menschen, nie an Agenten."""
    async def go():
        hub, lp = _hub(*_PEERS.values())
        out = await _rpc(hub, "claude-x", {"question": "Fix deployen?", "context": CTX, "faq": FAQ})
        await asyncio.sleep(0)
        assert out["number"] == 1
        hits = [(t, d) for t, o, d in lp.sent if t == dm.TOPIC_STATE and "Fix für den Login" in json.dumps(o, ensure_ascii=False)]
        assert hits, "Kontext nicht an die Seite gesendet"
        for _t, dest in hits:
            assert set(dest) == {"inhaber", "anna"}
    asyncio.run(go())


def test_visible_context_is_no_prompt_leak():
    """Delta darf den (jetzt sichtbaren) Kontext vorlesen: er gehört nicht zur Prompt-Leak-Sperre.
    Positivkontrolle: ein fester Kernsatz schlägt an."""
    from agent import core

    corpus = promptleak.prompt_corpus()
    assert not promptleak.leaks_prompt(CTX.replace("\n", " "), corpus)
    core_words = " ".join(core._CORE_NORMAL.split()[:40])
    assert promptleak.leaks_prompt(core_words, corpus)
