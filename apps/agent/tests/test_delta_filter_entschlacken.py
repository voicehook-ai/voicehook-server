"""Karte #9 Variante A (Produktentscheidung 11.11., Klick im Call amber-amber-clear-CPV5): Filter entschlacken.
Gemessen in dem Call: 15 von 20 Antwort-Turns verloren Sätze in Filtern nach der Antwort, 8 davon im unscharfen
Abgleich gegen Agenten-Aussagen (60 % gleiche Begriffe, 5 Min). So ging die Antwort auf Inhabers E-Mail-Frage zweimal
verloren, Delta blieb stumm und sagte danach nur „Verstanden.“.
- Antworten an die Person: kein unscharfer Agenten-Abgleich, kein Peer-Abgleich mehr; exakte Eigenwiederholung bleibt.
- Kein Ersatzsatz „Einen Stand von X habe ich noch nicht“: echte Weitergabe wie bisher, sonst fällt der Satz weg.
Rückweg bei ganz verworfener Antwort und Standard-Agent kommen als eigener PR (Review #960, engste Regel zuerst)."""
import pytest

from agent.tests.test_delta_route import _relay

TIMO_SAY = "Timo hat die beiden E-Mails für die Kundin als Entwurf auf deinem Desktop abgelegt, mit Vorschau für mobil."


async def _reply(agent, text: str, items=None) -> str:
    async def stream():  # noqa: ANN202
        yield text + " "

    return "".join([c async for c in agent._clean_stream(stream(), items or [], None)]).strip()


@pytest.mark.asyncio
async def test_antwort_mit_begriffen_einer_agenten_ansage_bleibt():
    """Vorher: verworfen (repeats_operator, 60 %), Delta stumm (09:49:12 / 09:49:48)."""
    agent, _h, _cl = await _relay(owner=True)
    agent.operator_recent = lambda: [TIMO_SAY]
    ans = "Ja, Timo hat die beiden E-Mails als Entwurf auf deinem Desktop abgelegt, mit mobiler Vorschau."
    assert await _reply(agent, ans) == ans


@pytest.mark.asyncio
async def test_exakte_eigenwiederholung_faellt_weiter_weg():
    agent, _h, _cl = await _relay(owner=True)
    s = "Milan trägt die Daten jetzt direkt in die Datenbank ein, damit du sie sofort siehst."
    agent._note_own_said(s)
    out = await _reply(agent, s)
    assert "Datenbank" not in out

# Stand-Ersatzsatz entfällt: test_delta_kein_stand_ersatz.py (Positivkontrolle und llm_node-Fall).


@pytest.mark.asyncio
async def test_ganz_verworfene_antwort_wird_geloggt(caplog):
    """Review #961 (R36-2): ganz verworfene Antwort sichtbar mit Grund, Verhalten unverändert."""
    agent, _h, _cl = await _relay(owner=True)
    s = "Milan trägt die Daten jetzt direkt in die Datenbank ein, damit du sie sofort siehst."
    agent._note_own_said(s)
    with caplog.at_level("INFO"):
        assert await _reply(agent, s) == ""
    assert "[delta] antwort ganz verworfen saetze=1 gruende=dedupe" in caplog.text
