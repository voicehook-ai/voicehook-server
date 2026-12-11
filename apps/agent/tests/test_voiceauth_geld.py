"""voiceauth.is_sensitive: Geld ohne Stichwort braucht den Klick (Befund Team 10.11.2026).

Regel: Unumkehrbares bzw. Externes (auch Geld ausgeben) setzt Delta nie per Stimme allein.
#28 („GPU mieten“) ging vorher per Stimme durch. #16 und #21 bleiben bewusst sensitiv
(Inhaber: kein Umbau der Fehlalarme).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.voiceauth import is_sensitive, text_sensitive


def card(q: str, *opts: str) -> SimpleNamespace:
    return SimpleNamespace(question=q, options=list(opts))


@pytest.mark.parametrize("q", [
    "Soll ich die GPU bei RunPod für zwei Stunden mieten?",              # #28
    "Soll ich die H100 für 2,50 Dollar pro Stunde nehmen?",
    "Kostet etwa 40 € im Monat, soll ich es so machen?",
    "Shall I rent the GPU now?",
    "Soll ich das Pro-Abo abschließen?",
    "Das Guthaben um 50 Dollar aufladen, weil nur noch 27 Cent übrig sind?",  # echte Karte
    "Mess-Lauf starten, etwa 2 bis 3 Dollar?",
    # Review Team 10.11. (verpasste Geldfälle)
    "ElevenLabs abonnieren?", "GPU anwerfen?", "Pod starten (A100)?", "Shall I spin up a GPU?",
    "Abo um ein Jahr verlängern?", "Guthaben bei RunPod nachkaufen?", "50 dollars freigeben?",
    "Fünfzig Euro ausgeben?", "Zwei Dollar die Stunde ok?", "Rechnung jetzt freigeben?",
    "Tarif upgraden auf Team?", "Kostenpflichtig schalten?", "Paid Tier aktivieren?", "Domain registrieren?",
    "Buy 3 seats?", "Approve invoice 4711?", "Auto-Recharge einschalten?", "Kostet 20 CHF im Monat?", "£10 pro Monat?",
    # Re-Review Team 10.11.
    "Upgrade auf Pro?", "Spend limit raise to 500?", "GPU: A100, 80 GB, jetzt starten?",
    "Rechnung von Hetzner (Oktober 2026) freigeben?", "Einen Pod mit der A100 für den Lauf heute Abend starten?",
    "Kauf einer H100 freigeben?",
    "Soll ich den Plan auf Team upgraden?",
    "Soll ich 20 Euro Guthaben aufladen?",
    "Für $15 den Server buchen?",
    "Soll ich die Domain buchen?",
    "Das kostet 3 USD je Lauf, freigeben?",
])
def test_geld_ohne_alte_stichwoerter_ist_sensitiv(q: str) -> None:
    assert is_sensitive(card(q, "Ja", "Nein"))


@pytest.mark.parametrize("q", [
    "Berechtigungsdialoge freigeben?",                                  # #16 bleibt sensitiv
    "Sollen Löschen, Rechte und Geheimnisse weiter einen Klick brauchen?",  # #21 bleibt sensitiv
])
def test_bekannte_fehlalarme_bleiben(q: str) -> None:
    assert is_sensitive(card(q))


@pytest.mark.parametrize("q", [
    "Soll ich die Kostenübersicht für Oktober bauen?",
    "Soll ich den Bericht jetzt zusammenfassen?",
    "Zeige ich die Preise im Dashboard größer an?",
    "Soll ich die Kosten im Monatsbericht nach Kampagne zeigen?",
    "Soll Delta zuerst die zweite Frage beantworten?",
    "Inhaber hat dich fürs Statusboard abonniert.",                # echte Fehlalarme (Messung 10.11.)
    "Nach dem Mail-Link zurück zu Agents statt zur Aufladeseite.",
    "Check topup_login ist komplett grün.",
    "Was kostet die Produkt aktuell pro Monat?",
    # Review Team 10.11. (Fehlalarme ohne Geld)
    "Python SDK upgraden?", "Log ausgeben?", "Termin mit Moritz buchen?", "MOCO-Stunden buchen?",
    "Port reservieren?", "Should we spend more time on tests?", "Seite neu aufladen?",
    # Re-Review Team 10.11.
    "Karte 5 starten?", "Karte 12 reservieren?", "Server neu starten?", "Planung starten?",
    "Platzhalter buchen?", "Kontoseite starten?", "Buyer-Persona schärfen?",
])
def test_normale_karten_bleiben_per_stimme(q: str) -> None:
    assert not is_sensitive(card(q, "Ja", "Nein"))


def test_option_mit_betrag_ist_sensitiv() -> None:
    assert text_sensitive("Ja, für 12 € pro Monat")
    assert not text_sensitive("Nein, so lassen")


# Re-Review Team 10.11.2026 (Zweitprüfer, AGT-R36 Punkt 5): verpasste Geldfälle wiegen schwerer als Fehlalarme
@pytest.mark.parametrize("q", [
    "Kreditkarte hinterlegen?", "Kreditkarte belasten?", "Credit card on file?",
    "Pro-Plan nehmen?", "Auf den Pro-Plan wechseln?", "Wechsel auf Team-Plan?",
    "Soll ich den Business-Tarif nehmen?", "Tarif wechseln?", "Eine GPU stundenweise nehmen?",
    "Weitere Seats hinzufügen?", "Add 3 seats?", "Top up credits?", "Mietvertrag unterschreiben?",
    "Spend limit auf 50 setzen?", "Raise the spend limit?", "Increase spending limit?",
    "OpenAI-Limit hochsetzen?", "Limit erhöhen auf 100?", "Größere Instanz nehmen (kostet mehr)?",
    "RunPod-Pod mit H100 starten?",
    # Abkürzungen brechen das Wortfenster nicht
    "Upgrade z. B. auf Pro-Plan?", "Buchen wir z. B. das Hotel?", "Wechsel ggf. auf Team-Plan?", "Abo ggf. verlängern?",
    "Abo bzw. Lizenz ca. ab Montag verlängern?", "Upgrade z.B. auf Pro?",
])
def test_re_review_geldfaelle(q: str) -> None:
    assert is_sensitive(card(q))


@pytest.mark.parametrize("q", [
    "Team-Meeting starten?", "Team-Meeting um 10 starten?", "Rate-Limit erhöhen?", "Timeout-Limit erhöhen?",
    "Limit der Wörter erhöhen?", "Limit für Retries erhöhen?", "Wortlimit auf 6 erhöhen?",
    "Commit-Limit hochsetzen?", "Context-Limit raise?",
    # Satzende bricht das Wortfenster (echte Karte: "...LiveKit-Server (kein Docker). Welchen LiveKit nehmen?")
    "Lokal fehlt ein LiveKit-Server (kein Docker, kein brew). Welchen LiveKit nehmen?",
])
def test_re_review_keine_fehlalarme(q: str) -> None:
    assert not is_sensitive(card(q))


def test_riesenwort_bleibt_schnell() -> None:
    import time
    t = time.perf_counter()
    is_sensitive(card("mietmiet" * 10000))
    is_sensitive(card("x" * 80000))
    assert time.perf_counter() - t < 2
