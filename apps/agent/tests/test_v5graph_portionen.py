"""Stille Caps (Produktentscheidung 10.11., Karte XXXXXXXX): Der Graph-Schreiber strich bei mehr als EVENTS_CHARS die
ÄLTESTEN Ereigniszeilen und nahm sie trotzdem aus pending: sie erreichten den Graphen nie. Jetzt kommen
sie in Portionen, älteste zuerst; jede Zeile erreicht das Modell genau einmal."""
from __future__ import annotations

import asyncio

from agent import v5graph


def test_portion_aelteste_zuerst_mindestens_eine(monkeypatch):
    monkeypatch.setattr(v5graph, "EVENTS_CHARS", 30)
    ev = [(i, "Person", f"{i:02d} " + "x" * 10) for i in range(5)]
    assert [e[0] for e in v5graph.portion(ev)] == [0, 1]
    big = [(0, "Person", "y" * 100), (1, "Person", "z")]
    assert [e[0] for e in v5graph.portion(big)] == [0]          # zu lang allein: trotzdem genau diese eine


def test_alle_zeilen_kommen_nacheinander_an(monkeypatch):
    monkeypatch.setattr(v5graph, "EVENTS_CHARS", 120)
    seen: list[str] = []

    async def ask(system: str, user: str):
        seen.append(user)
        return {}

    async def go():
        m = v5graph.Maintainer(v5graph.RoomGraph(), ask, room="t", min_s=0, min_words=0)
        for i in range(12):
            m.note("Person", f"Zeile {i:02d} mit etwas Inhalt zum Thema Landingpage.")
        for _ in range(12):
            if not m.pending:
                break
            await m.tick()
        return m

    m = asyncio.run(go())
    assert m.pending == []
    text = "\n".join(seen)
    assert all(f"Zeile {i:02d}" in text for i in range(12))          # früher fehlten die ältesten
    assert len(seen) > 1                                            # in Portionen, nicht gekappt
    assert sum(text.count(f"Zeile {i:02d} mit") for i in range(12)) == 12   # jede genau einmal


def test_prune_zaehlt_sichtbar(monkeypatch):
    monkeypatch.setitem(v5graph.LAYER_MAX, "jetzt", 2)
    g = {"nodes": [{"id": f"n{i}", "schicht": "jetzt", "quelle": "auto", "ts": f"10:00:0{i}", "info": "x"}
                   for i in range(5)], "edges": []}
    assert v5graph.prune(g) == 3 and g["entfernt_auto"] == 3
