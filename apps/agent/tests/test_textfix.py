"""Doppelt kodierte Umlaute von Agenten (Produktentscheidung 17.10.): ein Agent schickte per Bridge
show/status "prÃ¼fen", "HÃ¤kchen"; die Seite zeigte es so an. textfix repariert die typischen
Muster beim Eingang (REST und MCP über dieselben Request-Modelle), korrekter Text bleibt."""

from __future__ import annotations

import pytest

from agent import cards, textfix
from agent.bridge_routes import (
    ActivityRequest,
    DecideRequest,
    LeaveRequest,
    SayRequest,
    SendRequest,
    ShowRequest,
)

from .test_bridge import FakeRoom, _env, _h, _join, client  # noqa: F401  (Fixtures)


def _dbl(s: str, codec: str = "cp1252") -> str:
    """So entsteht das Mojibake: UTF-8-Bytes als cp1252/Latin-1 gelesen."""
    return s.encode("utf-8").decode(codec)


@pytest.mark.parametrize(("bad", "good"), [
    ("prÃ¼fen", "prüfen"),
    ("HÃ¤kchen", "Häkchen"),
    ("â€“", "–"),
    ("Bitte â€žprÃ¼fenâ€œ â€“ dann HÃ¤kchen setzen", "Bitte „prüfen“ – dann Häkchen setzen"),
    ("MÃ¼nchen 5Â°C", "München 5°C"),
    ("â‚¬ 10", "€ 10"),
    ("âœ… fertig", "✅ fertig"),
    ("ðŸ˜€", "😀"),
])
def test_fixes_double_encoded(bad, good):
    assert textfix.fix_text(bad) == good


@pytest.mark.parametrize("good", [
    "prüfen", "Häkchen – ok", "„Gruß“", "Fußgänger, Größe, Äpfel, Öl, Übel",
    "✅ fertig ⚠️ 😀 👍🏽 👨‍👩‍👧", "château, São Paulo, Ångström", "ae ue oe ss bleiben",
    "plain ascii", "",
])
def test_correct_text_unchanged(good):
    assert textfix.fix_text(good) == good


@pytest.mark.parametrize("codec", ["cp1252", "latin-1"])
def test_round_trip_both_readings(codec):
    s = "Größe prüfen – „Häkchen“ … 20 € ✅"
    assert textfix.fix_text(_dbl(s, codec)) == s
    assert textfix.fix_text(_dbl(_dbl(s, codec), codec)) == s   # zweifach kodiert


def test_emojis_survive_latin1_reading():
    s = "✅ ⚠️ 😀 👍🏽 👨‍👩‍👧"
    assert textfix.fix_text(_dbl(s, "latin-1")) == s


def test_fix_deep_values_not_keys():
    got = textfix.fix_deep({"doing": "prÃ¼fen", "open": ["HÃ¤kchen", 3], "Ã¼": None})
    assert got == {"doing": "prüfen", "open": ["Häkchen", 3], "Ã¼": None}


def test_request_models_fix_all_agent_text():
    """Alle Eingänge (REST-Routen und MCP-Tools bauen dieselben Modelle)."""
    assert SayRequest(text="prÃ¼fen").text == "prüfen"
    assert LeaveRequest(say="TschÃ¼ss").say == "Tschüss"
    assert ActivityRequest(text="HÃ¤kchen gesetzt").text == "Häkchen gesetzt"
    sh = ShowRequest(text="GrÃ¶ÃŸe", title="Ãœbersicht")
    assert (sh.text, sh.title) == ("Größe", "Übersicht")
    d = DecideRequest(question="Jetzt prÃ¼fen?", options=["Ja âœ…", "SpÃ¤ter"])
    assert (d.question, d.options) == ("Jetzt prüfen?", ["Ja ✅", "Später"])
    p = SendRequest(topic="operator.status", payload={
        "doing": "prÃ¼fe", "open": ["HÃ¤kchen"], "done": ["â€“"], "faq": [{"q": "WofÃ¼r?", "a": "FÃ¼r dich"}]}).payload
    assert p == {"doing": "prüfe", "open": ["Häkchen"], "done": ["–"], "faq": [{"q": "Wofür?", "a": "Für dich"}]}
    assert ShowRequest(text=None).text is None   # optional bleibt optional


def test_rest_say_status_show_activity_arrive_repaired(client):  # noqa: F811
    j = _join(client)
    h = _h(j["session"])
    pub = FakeRoom.instances[-1].local_participant.published

    assert client.post("/api/bridge/say", headers=h, json={"text": "Ich prÃ¼fe das"}).status_code == 200
    assert pub[-1][0] == "operator.say" and pub[-1][1]["text"] == "Ich prüfe das"

    assert client.post("/api/bridge/status", headers=h,
                       json={"doing": "prÃ¼fe", "open": ["HÃ¤kchen"], "done": ["fertig âœ…"]}).status_code == 200
    assert pub[-1] == ("operator.status", {"doing": "prüfe", "open": ["Häkchen"], "done": ["fertig ✅"]})

    assert client.post("/api/bridge/show", headers=h,
                       json={"title": "Ãœbersicht", "text": "HÃ¤kchen â€“ ok"}).status_code == 200
    topic, card = pub[-1]
    assert topic == cards.TOPIC and card["text"] == "Häkchen – ok" and card["title"] == "Übersicht"

    r = client.post("/api/bridge/activity", headers=h, json={"text": "Tests grÃ¼n"})
    assert r.status_code == 200 and r.json()["line"].endswith("Tests grün")

    # Positivkontrolle: korrekter Text kommt unverändert an
    assert client.post("/api/bridge/say", headers=h, json={"text": "Größe prüfen ✅"}).status_code == 200
    assert pub[-1][1]["text"] == "Größe prüfen ✅"
