"""Keine feste Höchstzahl offener Karten (Produktentscheidung 23.10.2026, Board voll mit 422 "max 25, 5 more
reserved for the main agent"). Statt der Zahl räumen Inhaltsregeln auf: dieselbe Frage derselben
Quelle bleibt eine Karte, eine neue Abschluss-/Info-Karte ersetzt die alte zum selben Thema,
verwaiste Karten werden markiert. Positivkontrolle: test_31st_card_accepted ist auf main rot."""
from __future__ import annotations

from agent import decisions
from agent.decisions import Board


def test_31st_card_from_different_helpers_is_accepted():
    b = Board()
    for k in range(30):
        it, _o, _ = b.apply("router", "dev2", {"question": f"Frage {k} zum Paket {k * 7}?",
                                               "sender": f"Mac: Helfer {k % 6}"})
        assert it is not None
    it, out, _ = b.apply("router", "dev2", {"question": "Release heute freigeben?", "sender": "Mac: Helfer 9"})
    assert it is not None and out["number"] == 31 and len(b.open_items()) == 31
    it, out, _ = b.apply("router", "dev2", {"question": "Und Haupt-Agent: mergen?"})
    assert it is not None and len(b.open_items()) == 32


def test_new_info_card_replaces_old_one_same_sender_and_topic():
    b = Board()
    old, _o, _ = b.apply("router", "dev2", {"question": "Deploy der Entscheidungsboard-Korrektur ist durch",
                                            "options": ["Ok, abhaken", "Nachfragen"],
                                            "sender": "Mac: dev-1"})
    other, _o, _ = b.apply("router", "dev2", {"question": "Soll ich die Rechnungsläufe neu starten?",
                                              "sender": "Mac: dev-1"})
    foreign, _o, _ = b.apply("router", "dev2", {"question": "Deploy der Entscheidungsboard-Korrektur ist durch",
                                                "options": ["Ok, abhaken", "Nachfragen"],
                                                "sender": "Mac: dev-2"})
    new, out, gone = b.apply("router", "dev2", {"question": "Deploy der Entscheidungsboard-Korrektur fertig und grün",
                                                "options": ["Ok, abhaken", "Nachfragen"],
                                                "sender": "Mac: dev-1"})
    assert gone == [old.id] and out["replaced"] == [old.number]
    ids = {i.id for i in b.open_items()}
    assert old.id not in ids and {new.id, other.id, foreign.id} <= ids   # echte Frage und fremder Absender bleiben


def test_info_cards_with_different_numbers_stay_apart():
    b = Board()
    a, _o, _ = b.apply("op", "dev2", {"question": "PR #600 gemerged, Deploy grün"})
    c, _o, gone = b.apply("op", "dev2", {"question": "PR #601 gemerged, Deploy grün"})
    assert gone == [] and {a.id, c.id} <= {i.id for i in b.open_items()}


def test_same_question_twice_gives_one_card():
    b = Board()
    a, o1, _ = b.apply("op", "dev2", {"question": "Soll ich den Branch fix/decisions jetzt mergen?",
                                      "sender": "Mac: dev-1"})
    c, o2, _ = b.apply("op", "dev2", {"question": "Soll ich den Branch fix/decisions jetzt mergen?",
                                      "options": ["Mergen", "Warten"], "recommend": 0, "sender": "Mac: dev-1"})
    assert c.id == a.id and o2["number"] == o1["number"] and o2.get("merged") is True
    assert len(b.open_items()) == 1 and c.options == ["Mergen", "Warten"]   # neuere Version gilt
    # Schleife: 200x dieselbe Frage bleibt eine Karte
    for _ in range(200):
        b.apply("op", "dev2", {"question": "Soll ich den Branch fix/decisions jetzt mergen?", "sender": "Mac: dev-1"})
    assert len(b.open_items()) == 1
    # andere Quelle mit derselben Frage: eigene Karte
    d, _o, _ = b.apply("op", "dev2", {"question": "Soll ich den Branch fix/decisions jetzt mergen?",
                                      "sender": "Mac: dev-2"})
    assert d.id != a.id and len(b.open_items()) == 2


def test_orphan_card_is_marked():
    t = [1000.0]
    b = Board(wall=lambda: t[0])
    it, _o, _ = b.apply("gone-op", "dev-7", {"question": "Soll ich den Cache leeren?", "sender": "Mac: dev-7"})
    b.close_orphans(lambda ident: False, lambda label: False, ttl=3600)
    assert it.orphan_since is not None and it.state == "open"
    assert it.public()["orphan"] is True and it.listing("x", t[0])["orphan"] is True
    # Nachfolger mit gleichem Label wieder da: Markierung weg
    b.close_orphans(lambda ident: False, lambda label: True, ttl=3600)
    assert "orphan" not in it.public()


def test_is_info():
    is_info = decisions.is_info
    assert is_info("Deploy fertig", [])
    assert is_info("Deploy fertig?", ["Ok, abhaken", "Nachfragen"])
    assert not is_info("Soll ich deployen?", [])
    assert not is_info("Welche Variante nehmen", ["Variante A", "Variante B"])
    assert not is_info("Mergen?", ["Ok, mergen", "Nein"])


def test_identical_info_card_twice_gives_one_card():
    b = Board()
    a, _o, _ = b.apply("op", "dev2", {"question": "Tests grün, PR 700 offen", "options": ["Ok, abhaken", "Ansehen"]})
    c, out, gone = b.apply("op", "dev2", {"question": "Tests grün, PR 700 offen", "options": ["Ok, abhaken", "Ansehen"]})
    assert gone == [a.id] and [i.id for i in b.open_items()] == [c.id]
