"""Stille Caps (Produktentscheidung 10.11., Karte XXXXXXXX Paket 3): wo Deltas Kontext gekürzt wird, steht ein Zähler
(„+N weitere“), damit Delta weiß, dass es mehr gibt, statt es für vollständig zu halten."""
from __future__ import annotations

from types import SimpleNamespace

from agent import awareness


def _done(n: int):
    return SimpleNamespace(number=n, question=f"Schritt {n} erledigt", state="unseen", card_type="done",
                           summary=None, live=None, ask=None, agent="Milan", sender=None, auto=False, who=lambda: "Milan")


def test_abschlussmeldungen_ueber_der_grenze_mit_zaehler():
    items = [_done(n) for n in range(1, awareness.OPEN_MAX + 4)]
    block = awareness.decisions_overview(items, lambda i: False, en=False)
    assert "(+3 weitere Abschlussmeldungen auf den Karten.)" in block


def test_andere_agenten_aeltere_zeilen_mit_zaehler():
    lines = [f"Zeile {i}" for i in range(awareness.KNOWN_LINES + 2)]
    out = awareness.other_agent_block(None, lines, "Milan", en=False)
    assert "(dazu 2 ältere Zeilen)" in out and "Zeile 0;" not in out

