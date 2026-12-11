"""Audit "Stille Caps" (Produktentscheidung 10.11.2026, Trello XXXXXXXX), Delta-Kontext und Relay: Kostendeckel
bleiben, sagen aber, was fehlt ("N weitere", "(+N)", "(N ältere)", Log mit Zähler)."""

from __future__ import annotations

import logging

from agent import bridge
from agent import kanban_store as ks
from agent.kanban_read import READ_MAX, KanbanRead

ACC = "acc-kontext"
OWNER = ks.Actor("owner", "inhaber", "Inhaber", "click")


def _read() -> KanbanRead:
    return KanbanRead(store=ks, account=lambda: ACC, guest=lambda: False, en=lambda: False)


# --- kanban_search: "N weitere" überlebt den Längendeckel ------------------------------------

def test_search_hinweis_weitere_ueberlebt_read_max():
    for i in range(15):
        ks.create_card(ACC, f"Preisseite Kachel {i}: " + "Abstand " * 9, actor=OWNER)
    out = _read().search("Preisseite", limit=15)
    shown = out.count("Nr ")
    assert len(out) <= READ_MAX and out.startswith("15 Treffer")
    assert shown < 15                                                        # der Deckel greift hier
    assert out.endswith(f"; {15 - shown} weitere.")                         # Rest gezählt, nicht abgeschnitten
    assert _read().search("Preisseite", limit=2).endswith("; 13 weitere.")  # Positivkontrolle: wie bisher


def test_karte_lesen_nennt_aeltere_verlaufszeilen():
    nr = ks.create_card(ACC, "Preisseite: Kacheln mobil prüfen.", actor=OWNER)["nr"]
    for i in range(6):
        ks.transition(ACC, nr, {"type": "update", "note": f"Stand {i}"}, OWNER)
    n = len(ks.events(ACC, nr))
    out = _read().search(nr=nr)
    assert f"({n - 4} ältere)" in out
    nr2 = ks.create_card(ACC, "Startseite: Hero tauschen.", actor=OWNER)["nr"]
    assert "ältere" not in _read().search(nr=nr2)                            # Positivkontrolle


# --- Relay-Inbox (Antworten an Helfer): Deckel sichtbar --------------------------------------

def _relay_holder():
    """Kleinster Halter für relay_inbox_put (ohne LiveKit), eigene Felder."""
    obj = bridge.RelayInbox.__new__(bridge.RelayInbox)
    obj.relay_inbox = {}
    obj.relay_persist = lambda: None
    return obj


def test_relay_inbox_voll_wird_geloggt(caplog):
    sess = _relay_holder()
    with caplog.at_level(logging.WARNING, logger="voicehook.bridge"):
        for i in range(bridge.RELAY_INBOX_MAX):
            sess.relay_inbox_put("dev: werkbank", {"type": "helper_decision", "n": i})
        assert "relay inbox voll" not in caplog.text                          # Positivkontrolle: unter dem Deckel
        for i in range(2):
            sess.relay_inbox_put("dev: werkbank", {"type": "helper_decision", "n": 100 + i})
    assert len(sess.relay_inbox["dev: werkbank"]) == bridge.RELAY_INBOX_MAX
    assert sess.relay_dropped == 2
    assert "relay inbox voll" in caplog.text and "werkbank" not in caplog.text
