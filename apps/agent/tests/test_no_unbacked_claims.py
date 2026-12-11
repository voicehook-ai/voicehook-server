"""Delta lügt (Produktentscheidung 26.10.2026): die Regel "keine Auskunft ohne Beleg" steht im festen Kopf."""
import pytest

from agent.awareness import snapshot_rules


@pytest.mark.parametrize("en", [False, True])
@pytest.mark.parametrize("solo", [False, True])
def test_rule_in_fixed_head(en, solo):
    head = snapshot_rules(en=en, solo=solo)
    marks = (("Keine Auskunft ohne Beleg", "Weiß ich nicht, ich frage nach", "laut <Agent>",
              "erfindest nie eigene Taten") if not en else
             ("No information without evidence", "I don't know, I'll ask", "according to <agent>",
              "never invent actions of your own"))
    for m in marks:
        assert m in head, m


def test_positive_control_rule_absent_elsewhere():
    assert "Keine Auskunft ohne Beleg" not in snapshot_rules(en=True, solo=False)


@pytest.mark.parametrize("en", [False, True])
@pytest.mark.parametrize("solo", [False, True])
def test_access_rule_in_fixed_head(en, solo):
    # Produktentscheidung 26.10.: "Hast du Zugriff auf die Chrome-Extension?" -> Delta sagte "kein Zugriff"
    head = snapshot_rules(en=en, solo=solo)
    marks = (("Zugriffs- und Fähigkeitsfragen", "lehnst nie ab", "frage ich nach",
              "Steht die Antwort schon auf dem Board") if not en else
             ("Questions about access or abilities", "never decline", "I'll ask",
              "already on the board"))
    for m in marks:
        assert m in head, m


@pytest.mark.parametrize("en", [False, True])
@pytest.mark.parametrize("solo", [False, True])
def test_cause_and_promise_rule_in_fixed_head(en, solo):
    # Live 27.10. drift-swift-ivory-9B93: "lag an einer fehlerhaften Vorlage", "Ich achte jetzt darauf"
    head = snapshot_rules(en=en, solo=solo)
    marks = (("Die Ursache kenne ich nicht", "versprichst nie") if not en
             else ("I don't know the cause", "never promise"))
    for m in marks:
        assert m in head, m
