"""Agent hört nicht zu (Produktentscheidung 10.10., P0): ein `next` je Agent (der ältere bekommt sofort
superseded, nimmt kein Ereignis), verpasste Nutzer-Turns gebündelt (missed, away_s),
Lebenszeichen sofort beim Zurückkommen."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent import bridge
from agent.tests import test_bridge as tb
from agent.tests.test_bridge import FakePacket, FakeRoom, _call, _h, _join

_env = tb._env
client = tb.client


def _sess() -> bridge.Session:
    return next(iter(bridge.REGISTRY.sessions.values()))


def _user(client, text: str) -> None:
    room = FakeRoom.instances[-1]
    _call(client, room.emit, "data_received", FakePacket("transcript", {"role": "user", "text": text}, "voice-ai-1"))


def _next(client, j, timeout=0.0) -> dict:
    return client.get("/api/bridge/next", headers=_h(j["session"]), params={"timeout": timeout}).json()


def test_second_next_supersedes_first_no_event_lost(client):
    j = _join(client)
    with ThreadPoolExecutor(2) as ex:
        first = ex.submit(_next, client, j, 5)
        time.sleep(0.3)
        second = ex.submit(_next, client, j, 5)
        r1 = first.result(timeout=5)
        assert r1["type"] == "superseded" and "ONE next loop" in r1["message"]
        _user(client, "Hallo, hörst du?")
        r2 = second.result(timeout=5)
    assert r2["type"] == "user" and r2["text"] == "Hallo, hörst du?"
    assert _next(client, j)["type"] == "timeout"                       # nichts doppelt, nichts weg


def test_missed_turns_bundled_after_away(client):
    j = _join(client)
    assert _next(client, j)["type"] == "timeout"
    s = _sess()
    s.next_end_at -= 30                                                 # 30 s Tool-Arbeit, kein next
    for t in ("Eins?", "Zwei?", "Drei?"):
        _user(client, t)
    r = _next(client, j)
    assert r["type"] == "user" and r["text"] == "Drei?" and r["away_s"] >= 30
    assert [m["text"] for m in r["missed"]] == ["Eins?", "Zwei?", "Drei?"]
    assert all("addressed_to" in m and m["t"] for m in r["missed"])
    assert r["pending"] == 0 and _next(client, j)["type"] == "timeout"


def test_no_missed_when_polling_normally(client):
    j = _join(client)
    _next(client, j)
    _user(client, "Eins?")
    _user(client, "Zwei?")
    r = _next(client, j)
    assert r["text"] == "Eins?" and "missed" not in r and r["pending"] == 1   # wie bisher


def test_alive_published_immediately_when_back(client, monkeypatch):
    """Nur `next` darf hier senden: der Guard-Takt (heartbeat alle GUARD_TICK_S) sah nach
    `next_end_at -= 20` den bridge_idle-Wechsel und sendete zwischen Zählung und `next`
    selbst ein Lebenszeichen (CI unter Last 22.10.: 2 == 0 + 1). Takt hier angehalten."""
    monkeypatch.setattr(bridge, "ALIVE_EVERY_S", 10.0)
    monkeypatch.setattr(bridge, "GUARD_TICK_S", 3600.0)
    j = _join(client)
    _next(client, j)
    s = _sess()
    s.alive_at = time.monotonic()                                       # gerade erst gesendet
    s.next_end_at -= 20
    room = FakeRoom.instances[-1]
    before = sum(1 for t, _p in room.local_participant.published if t == "operator.alive")
    _next(client, j)
    alive = [p for t, p in room.local_participant.published if t == "operator.alive"]
    assert len(alive) == before + 1 and alive[-1]["idle_s"] == 0


# ---- Nach einer Abwesenheit bleibt Deltas Weitergabe als Weitergabe erkennbar (Karte XXXXXXXX, 08.12.) --------- #
AUFTRAG = "Bitte prüf die Rechnungen von gestern und gib mir danach Bescheid."


def _mitschnitt(client, text: str = AUFTRAG) -> None:
    """Der Turn am Turn-Ende, wie ihn der Worker im Knotenpunkt an jeden Agenten schickt: an Delta, weckt nicht."""
    room = FakeRoom.instances[-1]
    _call(client, room.emit, "data_received", FakePacket("transcript", {
        "role": "user", "text": text, "id": "t1", "addressed_ids": [], "addressed_to": ["Delta"],
        "addressed_by": "delta", "wake": {"scope": "none", "ids": [], "helper": ""}}, "voice-ai-1"))


def _weitergabe(client, ident: str, question: str = AUFTRAG) -> dict:
    from agent.deltaroute import route_payload

    p = route_payload(op=ident, label="Claude", question=question, why="zuständig", part=[], helper=None,
                      en=False, tell=False)
    room = FakeRoom.instances[-1]
    _call(client, room.emit, "data_received", FakePacket("transcript", p, "voice-ai-1"))
    return p


def _weg(client):  # noqa: ANN001, ANN202
    j = _join(client)
    assert _next(client, j)["type"] == "timeout"
    _sess().next_end_at -= 30                                           # 30 s Arbeit, kein next
    return j


@pytest.mark.parametrize("reihenfolge", ["mitschnitt_zuletzt", "weitergabe_zuletzt"])
def test_weitergabe_ist_nach_abwesenheit_das_ereignis_in_beiden_ausgaengen_des_wettlaufs(client, reihenfolge):
    """Abnahme-Lauf 08.12.: Mitschnitt und Weitergabe liegen 3 ms auseinander. Vorher gewann der neuere; war
    das der Mitschnitt, sah der Agent "nicht an dich" und die Weitergabe als nackten Text in missed."""
    j = _weg(client)
    if reihenfolge == "mitschnitt_zuletzt":
        _weitergabe(client, j["identity"])
        _mitschnitt(client)
    else:
        _mitschnitt(client)
        _weitergabe(client, j["identity"])
    r = _next(client, j)
    assert r["type"] == "user" and r["routed_by_delta"] is True and r["addressed_to_you"] is True
    assert r["text"].startswith("Delta gibt dir diese Frage der Person im Call: Bitte prüf die Rechnungen")
    assert r["delta_route"]["question"] == AUFTRAG
    assert len(r["missed"]) == 2 and r["away_s"] >= 30 and r["pending"] == 0
    flagged = [m for m in r["missed"] if m.get("routed_by_delta") is True]
    assert len(flagged) == 1 and flagged[0]["addressed_to_you"] is True and flagged[0]["delta_route"]["question"] == AUFTRAG
    plain = [m for m in r["missed"] if "routed_by_delta" not in m]
    assert len(plain) == 1 and plain[0]["text"] == AUFTRAG and "addressed_to_you" not in plain[0]
    assert _next(client, j)["type"] == "timeout"                        # nichts doppelt


def test_ohne_weitergabe_bleibt_es_beim_neuesten_und_die_eintraege_sehen_aus_wie_bisher(client):
    """Gegenprobe: drei Turns nur an Delta. Ereignis ist der neueste, kein Eintrag trägt ein Kennzeichen."""
    j = _weg(client)
    for t in ("Eins?", "Zwei?", "Drei?"):
        _mitschnitt(client, t)
    r = _next(client, j)
    assert r["text"] == "Drei?" and "routed_by_delta" not in r and r["addressed_to_you"] is False
    assert [m["text"] for m in r["missed"]] == ["Eins?", "Zwei?", "Drei?"]
    assert all(set(m) <= {"t", "text", "addressed_to", "turn_id"} for m in r["missed"])


def test_aeltere_weitergabe_schlaegt_neueren_mitschnitt_eines_spaeteren_turns(client):
    """Die Person spricht nach der Weitergabe noch einen Satz an Delta: die Weitergabe bleibt das Ereignis,
    der spätere Satz steht in missed (nichts geht verloren, Reihenfolge bleibt)."""
    j = _weg(client)
    _mitschnitt(client)
    _weitergabe(client, j["identity"])
    _mitschnitt(client, "Und wie wird das Wetter?")
    r = _next(client, j)
    assert r["routed_by_delta"] is True
    assert [m["text"][:12] for m in r["missed"]] == ["Bitte prüf d", "Delta gibt d", "Und wie wird"]


def test_zwei_weitergaben_die_neuere_ist_das_ereignis_beide_tragen_das_kennzeichen(client):
    j = _weg(client)
    _weitergabe(client, j["identity"], "Erste Frage?")
    _weitergabe(client, j["identity"], "Zweite Frage?")
    r = _next(client, j)
    assert r["delta_route"]["question"] == "Zweite Frage?"
    assert [m.get("routed_by_delta") for m in r["missed"]] == [True, True]


def test_weitergabe_an_einen_anderen_agenten_wird_nie_vorgezogen(client):
    """Gegenprobe: käme eine Weitergabe an, die einem ANDEREN Agenten gilt (der Worker schickt sie sonst nur an
    ihr Ziel), wird sie nicht zum Ereignis und gilt in missed nicht als an diesen Agenten gerichtet."""
    j = _weg(client)
    _weitergabe(client, "anderer-bridge-9999")
    _mitschnitt(client, "Letzter Satz.")
    r = _next(client, j)
    assert r["text"] == "Letzter Satz." and "routed_by_delta" not in r and r["addressed_to_you"] is False
    assert not any(m.get("addressed_to_you") for m in r["missed"])


# ---- Lese-Regel: das Ereignis nach einer Lücke sagt es dem Agenten (lesewache.py, Produktentscheidung 08.12.) ------------------ #
def test_spaetes_lesen_traegt_late_read_s_und_die_regel(client):
    j = _join(client)
    assert _next(client, j)["type"] == "timeout"
    assert "read_every_s" in j and j["read_every_s"] == 20 and "30 s" in j["read_rule"]   # schon im Join
    _sess().next_end_at -= 45
    _user(client, "Hallo?")
    r = _next(client, j)
    assert r["late_read_s"] >= 45 and "30 s" in r["read_rule"]


def test_puenktliches_lesen_traegt_keinen_hinweis(client):
    j = _join(client)
    assert _next(client, j)["type"] == "timeout"
    _sess().next_end_at -= 10                                          # über AWAY_S, unter 30 s
    _user(client, "Hallo?")
    r = _next(client, j)
    assert "late_read_s" not in r and r["away_s"] >= 10
