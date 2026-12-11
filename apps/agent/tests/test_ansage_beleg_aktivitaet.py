"""D4 (erster echter Abnahme-Lauf 08.12.): Delta soll eine Ergebniszeile des Agenten ansagen, der Ausgabefilter
verwarf den Satz als Behauptung ohne Beleg, 3 von 3. Der Beleg ist die Zeile selbst: sie kam vom Agenten.

Die Sätze unten sind nachgebaut. Den echten Wortlaut gibt es nicht, das Log hält nur Längen fest."""

from __future__ import annotations

import json

import pytest

from agent import relay
from agent.tests.test_delta_route import _relay

ZEILE = "Abnahme-Schritt erledigt: Aktivitätszeile geprüft"
KONTEXT = "Abnahme-Lauf vor der Freigabe eines Releases."

# Sätze, mit denen Delta die Zeile ansagen kann: müssen durchgehen (unverändert oder mit Quelle).
ANSAGEN = [
    "Claude meldet: Abnahme-Schritt erledigt, Aktivitätszeile geprüft.",
    "Der Abnahme-Schritt ist erledigt, die Aktivitätszeile wurde geprüft.",
    "Claude hat die Aktivitätszeile geprüft.",
    "Die Aktivitätszeile ist geprüft.",
    "Der Abnahme-Schritt ist erledigt.",
    "Ich habe die Aktivitätszeile geprüft.",
]
# Sätze über etwas, das in keiner Zeile steht: müssen weiter ersetzt werden.
FREMD = [
    "Der Export ist korrigiert.",
    "Claude hat den Deploy abgeschlossen.",
    "Die Rechnung ist verschickt.",
    "Ich habe den Login-Fehler behoben.",
]


async def _nach_zeile(monkeypatch, owner: bool = True):  # noqa: ANN001, ANN202
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, h, cl = await _relay(owner=owner)
    pkt = type("P", (), {"data": json.dumps({"lines": [f"10:00:01 note: {ZEILE}"],
                                             "meta": {f"10:00:01 note: {ZEILE}": {"context": KONTEXT}}}).encode(),
                         "participant": type("X", (), {"identity": cl})()})()
    await h.on_activity(pkt)
    return agent


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", [True, False], ids=["eigener", "gast"])
async def test_ansage_der_zeile_wird_nicht_mehr_verworfen(monkeypatch, owner):
    """Vor dem Fix: 2 von 6 ersetzt durch "Dafür habe ich noch keine Bestätigung." (die zwei mit "erledigt")."""
    agent = await _nach_zeile(monkeypatch, owner=owner)
    for s in ANSAGEN:
        text, art = agent._claim_check(s)
        assert art in ("ok", "sourced"), (s, art, text)
        assert text.endswith(s) and "keine Bestätigung" not in text, (s, text)


@pytest.mark.asyncio
async def test_quelle_wird_genannt_wenn_der_satz_sie_nicht_nennt(monkeypatch):
    agent = await _nach_zeile(monkeypatch)
    assert agent._claim_check("Der Abnahme-Schritt ist erledigt.") == (
        "Laut Claude: Der Abnahme-Schritt ist erledigt.", "sourced")


@pytest.mark.asyncio
async def test_fremdes_bleibt_ohne_beleg(monkeypatch):
    """Gegenprobe: die Zeile belegt nur, was in ihr steht."""
    agent = await _nach_zeile(monkeypatch)
    for s in ("Der Export ist korrigiert.", "Ich habe den Login-Fehler behoben.",
              "Claude hat den Deploy abgeschlossen."):
        text, art = agent._claim_check(s)
        assert art == "unbacked" and s not in text, (s, art, text)


@pytest.mark.asyncio
async def test_zeile_ohne_ansage_ist_kein_beleg(monkeypatch):
    """Nur zur Ansage eingereihte Zeilen zählen. Eine Werkzeug-Zeile ohne Ergebniswort und ohne Kontext nicht."""
    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, h, cl = await _relay(owner=True)
    pkt = type("P", (), {"data": json.dumps({"lines": ["10:00:01 Bash: Abnahme-Schritt prüfen"]}).encode(),
                         "participant": type("X", (), {"identity": cl})()})()
    await h.on_activity(pkt)
    assert agent._claim_check("Der Abnahme-Schritt ist erledigt.")[1] == "unbacked"
