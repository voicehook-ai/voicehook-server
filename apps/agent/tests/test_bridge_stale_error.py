"""Bridge: `stale_error` in jedem `next`, POST /api/bridge/activity, board_now/activity_now
(Produktentscheidung 08.10.: Agent im Call pflegt Statusboard und Aktivitätslog nicht -> die Bridge
meldet es STÄNDIG im next-Output, mit dem Alter).

Zeit: statt die Uhr zu patchen (asyncio nutzt dasselbe time-Modul) werden die
Zeitstempel der Session nach hinten geschoben (`_age`)."""

from __future__ import annotations

import re
import time

import pytest

from agent import bridge
from agent.tests import test_bridge as tb
from agent.tests.test_bridge import FakePacket, FakeRoom, _call, _h, _join, _wait

_env = tb._env        # autouse: Fake-LiveKit, frische Registry (wie test_bridge)
client = tb.client    # TestClient-Fixture


def _sess() -> bridge.Session:
    return next(iter(bridge.REGISTRY.sessions.values()))


def _age(s: bridge.Session, sec: float) -> None:
    """Alles an der Session `sec` Sekunden älter machen (Join, Board, Feed, say)."""
    s.created -= sec
    s.status_at -= sec
    s.activity_at -= sec
    if s.said_at is not None:
        s.said_at -= sec
    if s.activity_last_at is not None:
        s.activity_last_at -= sec


def _next(c, j) -> dict:
    return c.get("/api/bridge/next", headers=_h(j["session"]), params={"timeout": 0}).json()


def _activities(room) -> list[dict]:
    return [p for t, p in room.local_participant.published if t == "operator.activity"]


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    """Hier nur die Veraltet-Logik; die Erinnerung bei leerem Feed (activity_missing)
    prüft test_bridge_activity_joined.py."""
    monkeypatch.delenv("VOICEHOOK_BRIDGE_STALE_ERROR_S", raising=False)
    monkeypatch.setenv("VOICEHOOK_BRIDGE_ACTIVITY_REMIND_S", "0")


# ----- Text ------------------------------------------------------------------------

@pytest.mark.parametrize(("sec", "txt"), [(0, "0 s"), (45, "45 s"), (59.9, "59 s"), (60, "1 Min"),
                                          (95, "1 Min 35 s"), (180, "3 Min"), (3725, "62 Min 5 s")])
def test_human_age(sec, txt):
    assert bridge.human_age(sec) == txt


def test_message_format_both_and_single():
    both = bridge.stale_error_message(180, 95)
    assert both == ('FEHLER: Statusboard seit 3 Min, Aktivitätslog seit 1 Min 35 s nicht aktualisiert. '
                    'Jetzt: POST /api/bridge/status {"doing": "…", "open": […], "done": […]} und '
                    'POST /api/bridge/activity {"text": "…"}')
    act = bridge.stale_error_message(None, 45)
    assert act == 'FEHLER: Aktivitätslog seit 45 s nicht aktualisiert. Jetzt: POST /api/bridge/activity {"text": "…"}'
    st = bridge.stale_error_message(61, None)
    assert st.startswith("FEHLER: Statusboard seit 1 Min 1 s nicht aktualisiert. Jetzt: POST /api/bridge/status")
    assert "activity" not in st


# ----- stale_error in next -----------------------------------------------------------

def test_stale_error_on_every_next_and_age_grows(client):
    j = _join(client, greet="Hallo, hier ist Claude.")       # greet = say -> aktiv
    s = _sess()
    assert "stale_error" not in _next(client, j)              # frisch nach dem Join
    _age(s, 75)
    r1 = _next(client, j)
    e1 = r1["stale_error"]
    assert r1["type"] == "timeout"
    assert e1["status_age_s"] >= 75 and e1["activity_age_s"] >= 75
    assert e1["message"].startswith("FEHLER: Statusboard seit 1 Min 15 s, Aktivitätslog seit 1 Min 15 s")
    assert "POST /api/bridge/status" in e1["message"] and "POST /api/bridge/activity" in e1["message"]
    r2 = _next(client, j)                                     # kein Rate-Limit: wieder da
    assert r2["stale_error"]["status_age_s"] >= 75
    _age(s, 30)
    e3 = _next(client, j)["stale_error"]
    assert e3["status_age_s"] >= 105 and e3["activity_age_s"] >= 105   # Alter steigt
    assert "1 Min 45 s" in e3["message"]


def test_stale_error_also_on_user_turn(client):
    j = _join(client, greet="Hallo.")
    _age(_sess(), 90)
    room = FakeRoom.instances[-1]
    _call(client, room.emit, "data_received", FakePacket("transcript", {"role": "user", "text": "Und?"}, "voice-ai-1"))
    r = client.get("/api/bridge/next", headers=_h(j["session"]), params={"timeout": 1}).json()
    assert r["type"] == "user" and r["text"] == "Und?" and r["stale_error"]["status_age_s"] >= 90


def test_status_update_clears_status_part_activity_update_clears_rest(client):
    j = _join(client, greet="Hallo.")
    h = _h(j["session"])
    _age(_sess(), 120)
    assert _next(client, j)["stale_error"]["status_age_s"] >= 120
    ok = client.post("/api/bridge/status", headers=h, json={"doing": "baut den Fix", "open": ["Tests"]})
    assert ok.status_code == 200, ok.text
    e = _next(client, j)["stale_error"]
    assert e["status_age_s"] is None and e["activity_age_s"] >= 120
    assert "Statusboard" not in e["message"] and "Aktivitätslog seit 2 Min" in e["message"]
    assert client.post("/api/bridge/activity", headers=h, json={"text": "Tests laufen"}).status_code == 200
    assert "stale_error" not in _next(client, j)


def test_send_topics_count_as_updates(client):
    j = _join(client, greet="Hallo.")
    h = _h(j["session"])
    _age(_sess(), 70)
    assert "stale_error" in _next(client, j)
    client.post("/api/bridge/send", headers=h, json={"topic": "operator.status", "payload": {"doing": "x"}})
    client.post("/api/bridge/send", headers=h, json={"topic": "operator.activity",
                                                      "payload": {"lines": ["17:12:03 Bash: Tests"]}})
    assert "stale_error" not in _next(client, j)


def test_inactive_is_silent_with_positive_control(client):
    j = _join(client)                                         # kein greet, kein say
    h = _h(j["session"])
    client.post("/api/bridge/status", headers=h, json={"doing": "fertig", "done": ["Fix live"]})
    _age(_sess(), 400)                                        # fertiges Board, 5+ min kein say
    assert "stale_error" not in _next(client, j)
    # Positivkontrolle: ein say macht die Session aktiv -> Meldung sofort da
    assert client.post("/api/bridge/say", headers=h, json={"text": "Noch eine Frage?"}).status_code == 200
    assert _next(client, j)["stale_error"]["status_age_s"] >= 400


def test_say_older_than_five_minutes_no_longer_counts(client):
    j = _join(client)
    h = _h(j["session"])
    client.post("/api/bridge/status", headers=h, json={"done": ["Analyse"]})   # Board ohne doing/open
    client.post("/api/bridge/say", headers=h, json={"text": "Ok."})
    _age(_sess(), 200)
    assert "stale_error" in _next(client, j)                  # say vor 200 s: aktiv
    _age(_sess(), 101)
    assert "stale_error" not in _next(client, j)              # say vor 301 s: still


def test_board_with_open_keeps_active_without_say(client):
    j = _join(client)
    client.post("/api/bridge/status", headers=_h(j["session"]), json={"open": ["Deploy"]})
    _age(_sess(), 600)
    e = _next(client, j)["stale_error"]
    assert e["status_age_s"] >= 600 and e["activity_age_s"] >= 600


def test_never_a_board_counts_from_join(client):
    j = _join(client)                                         # kein say, nie ein Board
    _age(_sess(), 30)
    assert "stale_error" not in _next(client, j)              # unter der Schwelle
    _age(_sess(), 35)
    e = _next(client, j)["stale_error"]
    assert e["status_age_s"] >= 65 and e["activity_age_s"] >= 65


def test_env_zero_turns_it_off_and_threshold_is_configurable(client, monkeypatch):
    j = _join(client, greet="Hallo.")
    _age(_sess(), 45)
    assert "stale_error" not in _next(client, j)              # Default 60 s
    monkeypatch.setenv("VOICEHOOK_BRIDGE_STALE_ERROR_S", "30")
    assert _next(client, j)["stale_error"]["status_age_s"] >= 45
    monkeypatch.setenv("VOICEHOOK_BRIDGE_STALE_ERROR_S", "0")
    _age(_sess(), 1000)
    assert "stale_error" not in _next(client, j)
    monkeypatch.setenv("VOICEHOOK_BRIDGE_STALE_ERROR_S", "kaputt")
    assert bridge.stale_error_s() == 60.0 and "stale_error" in _next(client, j)


def test_status_stale_rule_unchanged(client, monkeypatch):
    """Die alte 300-s-Regel (status_stale) bleibt: nur wenn der Nutzer seit dem Board sprach."""
    j = _join(client)
    room = FakeRoom.instances[-1]
    _age(_sess(), 400)
    assert "status_stale" not in _next(client, j)
    _call(client, room.emit, "data_received", FakePacket("transcript", {"role": "user", "text": "Hallo?"}, "voice-ai-1"))
    r = client.get("/api/bridge/next", headers=_h(j["session"]), params={"timeout": 1}).json()
    assert r["status_stale"] is True


# ----- POST /api/bridge/activity -------------------------------------------------------

def test_activity_auth(client):
    _join(client)
    assert client.post("/api/bridge/activity", json={"text": "x"}).status_code == 401
    assert client.post("/api/bridge/activity", headers=_h("nope"), json={"text": "x"}).status_code == 404


def test_activity_line_format_publish_and_scrub(client):
    j = _join(client)
    room = FakeRoom.instances[-1]
    r = client.post("/api/bridge/activity", headers=_h(j["session"]),
                    json={"text": "Migration mit sk_live_ABCDEFGH12345678 läuft"})
    assert r.status_code == 200, r.text
    line = r.json()["line"]
    assert re.fullmatch(r"\d\d:\d\d:\d\d note: Migration mit \[redacted\] läuft", line)
    pub = _activities(room)[-1]
    assert pub["lines"][1:] == [line] and isinstance(pub["ts"], float)
    assert "sk_live" not in str(room.local_participant.published)


def test_activity_cap_and_empty(client):
    j = _join(client)
    h = _h(j["session"])
    long = client.post("/api/bridge/activity", headers=h, json={"text": "wort " * 100}).json()["line"]
    assert len(long.split(" note: ", 1)[1]) <= bridge.NOTE_MAX
    assert client.post("/api/bridge/activity", headers=h, json={"text": "   "}).status_code == 400
    assert client.post("/api/bridge/activity", headers=h, json={"text": ""}).status_code == 422


def test_activity_publish_rate_limit_last_wins_only_on_change(client, monkeypatch):
    # 2 s statt 0,3 s: unter CI-Last lagen zwischen den Posts > 0,3 s, das Fenster war dann
    # schon zu und "zwei" ging sofort raus (main-CI 21.10., assert 3 == 2)
    monkeypatch.setattr(bridge, "ACTIVITY_PUBLISH_S", 2.0)
    j = _join(client)
    h = _h(j["session"])
    room = FakeRoom.instances[-1]
    assert len(_activities(room)) == 1                        # Join-Zeile sofort, ohne Fenster
    client.post("/api/bridge/activity", headers=h, json={"text": "eins"})
    assert len(_activities(room)) == 2                        # erste sofort
    client.post("/api/bridge/activity", headers=h, json={"text": "zwei"})
    client.post("/api/bridge/activity", headers=h, json={"text": "drei"})
    assert len(_activities(room)) == 2                        # im Fenster: wartet
    _wait(lambda: len(_activities(room)) == 3, timeout=6.0)
    last = _activities(room)[-1]["lines"][1:]
    assert [x.split(" note: ")[1] for x in last] == ["eins", "zwei", "drei"]   # letzte gewinnt
    time.sleep(0.5)
    assert len(_activities(room)) == 3                        # ohne Änderung nichts mehr


def test_activity_ring_buffer_15_and_own_rate_limit(client, monkeypatch):
    monkeypatch.setattr(bridge, "ACTIVITY_PUBLISH_S", 0)
    j = _join(client)
    h = _h(j["session"])
    room = FakeRoom.instances[-1]
    for i in range(20):
        assert client.post("/api/bridge/activity", headers=h, json={"text": f"t{i}"}).status_code == 200
    lines = _activities(room)[-1]["lines"]
    assert len(lines) == 15 and lines[0].endswith("note: t5") and lines[-1].endswith("note: t19")
    assert client.post("/api/bridge/activity", headers=h, json={"text": "zu viel"}).status_code == 429
    # eigener Topf: says sind vom Hook-Takt nicht ausgesperrt
    assert client.post("/api/bridge/say", headers=h, json={"text": "Hallo"}).status_code == 200


def test_activity_after_leave_is_410(client):
    j = _join(client)
    h = _h(j["session"])
    client.post("/api/bridge/leave", headers=h, json={})
    assert client.post("/api/bridge/activity", headers=h, json={"text": "x"}).status_code == 410


# ----- board_now / activity_now ----------------------------------------------------------

def test_board_now_and_activity_now_in_every_next(client):
    j = _join(client)
    h = _h(j["session"])
    r0 = _next(client, j)
    assert r0["board_now"] is None and r0["activity_now"]["text"].endswith(" ist dazugekommen")
    client.post("/api/bridge/status", headers=h, json={"doing": "baut den Fix, ETA 2 min", "open": ["Tests"]})
    client.post("/api/bridge/activity", headers=h, json={"text": "Running migrations"})
    r1 = _next(client, j)
    assert r1["board_now"] == {"doing": "baut den Fix, ETA 2 min", "age_s": 0}
    assert r1["activity_now"] == {"text": "note: Running migrations", "age_s": 0}
    _age(_sess(), 42)
    r2 = _next(client, j)
    assert r2["board_now"]["age_s"] >= 42 and r2["activity_now"]["age_s"] >= 42
    client.post("/api/bridge/send", headers=h, json={"topic": "operator.activity",
                                                      "payload": {"lines": ["17:12:03 Bash: Tests laufen lassen"]}})
    assert _next(client, j)["activity_now"] == {"text": "Bash: Tests laufen lassen", "age_s": 0}
    client.post("/api/bridge/status", headers=h, json={"doing": "fertig"})   # Board gelöscht
    assert _next(client, j)["board_now"] is None


def test_post_status_is_board_shortcut_get_status_unchanged(client):
    j = _join(client)
    h = _h(j["session"])
    room = FakeRoom.instances[-1]
    board = {"doing": "testet", "open": ["Deploy"], "done": ["Analyse"]}
    res = client.post("/api/bridge/status", headers=h, json=board).json()
    assert res["ok"] is True and set(res) == {"ok", "warnings"}  # warnings: context/faq fehlen (entrymeta.py, CLI 0.21.4)
    assert room.local_participant.published[-1] == ("operator.status", board)
    g = client.get("/api/bridge/status", headers=h).json()
    assert g["type"] == "status" and g["connected"] is True
    assert client.post("/api/bridge/status", json=board).status_code == 401
