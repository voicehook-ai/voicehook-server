"""Bug 29.10. (Karten 9, 11, 17, 24): beim Router kam nur verdict "option" ohne Optionstext an,
er riet die Wahl (Inhaber klickte B, Router nahm A). Index UND Text reisen jetzt überall mit."""

from __future__ import annotations

from agent import bridge, decisions


def _item(options: list[str], pick: int) -> decisions.Item:
    it = decisions.Item.__new__(decisions.Item)   # nur die Felder, die event() liest
    for k, v in (("id", "d1"), ("number", 24), ("question", "Wie soll die eigene Stimme bereitstehen?"),
                 ("options", options), ("verdict", "option"), ("option", pick), ("answer", None), ("by", "owner"),
                 ("sender", ""), ("auto", False), ("card_type", "decision")):
        setattr(it, k, v)
    return it


def test_decision_event_traegt_optionstext_und_index(monkeypatch):
    it = _item(["Karte nie stoppen", "Neue Karte anlegen", "Auf Serverless warten"], 1)
    monkeypatch.setattr(decisions.Item, "origin", lambda self: {}, raising=False)
    ev = it.event() if hasattr(it, "event") else None
    assert ev is not None
    assert ev["option"] == 1 and ev["option_label"] == "Neue Karte anlegen"


def test_bridge_reicht_optionstext_an_router_und_helfer_durch():
    payload = {"id": "d1", "number": 24, "verdict": "option", "option": 1, "option_label": "Neue Karte anlegen",
               "question": "Wie soll die eigene Stimme bereitstehen?", "by": "owner"}
    ev = bridge.decision_event(payload)
    assert ev["option"] == 1 and ev["option_label"] == "Neue Karte anlegen"   # Router-Weg
    b = bridge.RelayInbox.__new__(bridge.RelayInbox)
    b._relay_meta = lambda: {}
    hev = b.helper_decision_event("voicehook-dev: dev-1", {**ev, "type": "decision"})
    assert hev["option"] == 1 and hev["option_label"] == "Neue Karte anlegen"  # Helfer-Kopie
    # Positivkontrolle: ja/nein trägt keinen Optionstext
    assert "option_label" not in bridge.decision_event({**payload, "verdict": "yes", "option": None})
