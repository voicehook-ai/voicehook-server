"""Viele Helfer-Sessions in einem Call (Produktentscheidung 19.10.2026 abends, ~20 Helfer im zentralen
Solo-Call): Zeilen dürfen nicht verschwinden und Delta muss jeden Helfer kennen.

Vertrag A (helpers.py): Zeilen je Absender aus JEDEM Schnappschuss sammeln (nie ersetzen),
Übersicht je Helfer mit Board und letzten Zeilen, zuletzt aktive zuerst, im Budget.
Vertrag B (relay.py): Deltas Instruktionen enthalten jeden Helfer mit Namen, auch wenn seine
Zeilen längst aus dem 15-Zeilen-Feed gefallen sind; Helfer-Zeilen verdrängen den Feed des
Agenten nicht mehr.
Vertrag C (bridge.py): bei mehr neuen Zeilen in einem Publikationsfenster, als der Ring hält,
wird vorher publiziert, keine Zeile geht ungesendet verloren.
Positivkontrolle: auf origin/main rot (helpers.py fehlt, Ring verliert Zeilen)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent import activity, bridge
from agent import lang as call_lang
from agent.helpers import (
    HELPER_STALE_S,
    HelperFeed,
    helper_name,
    helpers_block,
    own_lines,
    parse_relay,
)
from agent.relay import RelayAgent
from agent.tests.test_bridge import FakeRoom, _h, _join

from .test_activity_attribution import M, _three_ops
from .test_bridge import _env, client  # noqa: F401  (Fixtures)


@pytest.fixture(autouse=True)
def _de(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr(call_lang, "_current", "de")
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)


def _rl(i: int, text: str, machine: str = "Mac") -> str:
    return f"10:{i // 60:02d}:{i % 60:02d} relay: Helfer {machine}: S{i % 20:02d}: {text}"


# ---- Vertrag A ---------------------------------------------------------------------- #
def test_parse_relay_matches_page_format():
    assert parse_relay("10:00:01 relay: Helfer Mac: Produkt Review: PR 451 geöffnet") == ("Mac: Produkt Review", "PR 451 geöffnet")
    assert parse_relay("10:00:01 relay: helper Mac: ring done") == ("Mac", "ring done")
    assert parse_relay("10:00:01 Bash: run tests") is None
    assert own_lines(["10:00:00 Bash: x", "10:00:01 relay: Helfer Mac: A: y"]) == ["10:00:00 Bash: x"]
    assert own_lines(["10:00:01 relay: Helfer Mac: A: y"]) is None


def test_helper_name_is_session_not_machine():
    assert helper_name("laptop-01: Produkt To-dos") == "Produkt To-dos"
    assert helper_name("devbox: Ring: v2") == "Ring: v2"
    assert helper_name("Mac") == "Mac"   # ohne Session-Teil (Relay-Zeile ohne from): der Schlüssel
    assert helper_name("") == ""


def test_feed_accumulates_across_sliding_snapshots():
    t = [0.0]
    f = HelperFeed(lambda: t[0])
    lines = [_rl(i, f"Schritt {i}") for i in range(60)]
    for end in range(1, 61):   # Ringpuffer: je Paket nur die letzten 15 Zeilen, wie die Bridge
        t[0] = float(end)
        f.note({"lines": lines[max(0, end - 15):end]})
    ents = f.entries()
    assert len(ents) == 20                        # jeder Helfer bleibt, auch wenn er aus dem Ring fiel
    s0 = next(e for e in ents if e["key"] == "Mac: S00")
    assert s0["lines"] == ["Schritt 0", "Schritt 20", "Schritt 40"]   # letzte 3, keine doppelt
    assert not f.note({"lines": lines[-15:]})     # gleicher Schnappschuss: nichts Neues


def test_block_newest_first_bounded_and_names_rest():
    t = [0.0]
    f = HelperFeed(lambda: t[0])
    for i in range(20):
        t[0] = float(i)
        f.note([_rl(i, "x" * 80)])
    boards = {"Mac: S03": {"doing": "baut den Ring", "open": ["Review", "Doku", "drittes"], "done": ["PR 1"]}}
    blk = helpers_block(f.entries(boards), now=100.0, en=False, solo=True, budget=500)
    assert blk.index("Helfer S19") < blk.index("Helfer S18")      # zuletzt aktive zuerst
    assert "Weitere Helfer ohne Details:" in blk and "S00" in blk     # Rest nur mit Namen
    assert "(\"<Name> ...\")" in blk and "mein Helfer" not in blk and "erledigt" in blk   # Solo: beim Namen, done-Regel
    full = helpers_block(f.entries(boards), now=100.0, en=False, solo=False, budget=100_000)
    assert "macht gerade: baut den Ring" in full and "offen: Review, Doku, drittes" in full  # alle offenen
    assert all(f"Helfer S{i:02d}" in full for i in range(20))
    assert "Mac" not in full and "Mac" not in blk   # Delta nennt den Session-Namen, nie den Rechner
    tiny = helpers_block(f.entries(), now=100.0, en=False, solo=False, budget=10)
    assert "Weitere Helfer ohne Details: S19, S18" in tiny and "letzte Zeilen" not in tiny
    long = HelperFeed(lambda: 0.0)
    long.note([f"10:00:{i:02d} relay: Helfer Rechner {i:02d} mit langem Namen: Session {i:02d} mit langem Namen: x" for i in range(30)])
    assert "Dazu 30 weitere Helfer." in helpers_block(long.entries(), now=0.0, en=False, solo=False, budget=10)
    assert helpers_block([], now=0.0, en=False, solo=False) == ""


def test_block_keeps_stale_helpers_short_with_age():
    """Produktentscheidung 21.10. (ersetzt 19.10.): stille Helfer fallen nicht mehr aus dem Kontext; gekürzt, nach
    den frischen, mit "zuletzt aktualisiert vor X". Frische Einträge bleiben unverändert."""
    entries = [{"key": "devbox: Alt", "board": {"doing": "Altes", "open": ["Rest"], "done": []},
                "lines": ["a", "b", "letzte"], "at": 0.0},
               {"key": "devbox: Frisch", "board": {"doing": "Neues", "open": [], "done": []}, "lines": [], "at": 1000.0}]
    now = 1000.0 + 60
    blk = helpers_block(entries, now=now, en=False, solo=False, budget=10_000)
    assert "Helfer Alt (zuletzt aktualisiert vor 17 Min., seitdem still): machte zuletzt: Altes; offen: Rest; " \
           "letzte Zeile: letzte." in blk
    assert blk.index("Helfer Frisch") < blk.index("Helfer Alt")                  # frische zuerst
    assert "nie, dass du ihn nicht vorlesen kannst, weil er inaktiv ist" in blk
    # Positivkontrolle: frischer Helfer genau wie vorher
    fresh = helpers_block(entries[1:], now=now, en=False, solo=False, budget=10_000)
    assert "Helfer Frisch (vor 1 Min.): macht gerade: Neues." in fresh and "seitdem still" not in fresh
    assert "Alt" in helpers_block(entries[:1], now=HELPER_STALE_S + 1, en=False, solo=False)
    assert "seitdem still" not in helpers_block(entries[:1], now=HELPER_STALE_S - 1, en=False, solo=False,
                                                budget=10_000)
    en = helpers_block(entries, now=now, en=True, solo=False, budget=10_000)
    assert "helper Alt (last updated 17 min ago, quiet since)" in en and "never say you cannot tell it" in en


def test_scrubbed_like_activity():
    f = HelperFeed(lambda: 0.0)
    f.note(["10:00:00 relay: Helfer Mac: A: token=abcdefgh123"])
    assert f.lines("Mac: A") == [activity.scrub("token=abcdefgh123")]


# ---- Vertrag B ---------------------------------------------------------------------- #
def _pkt(obj: dict, who: str = M):
    return SimpleNamespace(data=json.dumps(obj).encode(), participant=SimpleNamespace(identity=who))


@pytest.mark.asyncio
async def test_instructions_keep_every_helper_and_own_feed():
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    h, clock, _s = await _three_ops(agent)
    ring: list[str] = []
    for i in range(40):
        clock.t += 1
        ring = (ring + [_rl(i, f"Arbeit {i}")])[-15:]
        if i == 5:
            ring = (ring + ["10:00:05 Bash: eigene Tests laufen"])[-15:]
        await h.on_activity(_pkt({"lines": ring}))
    instr = agent.update_instructions.await_args.args[0]
    assert "Stand der Helfer-Sessions" in instr
    assert all(f"Helfer S{i:02d}" in instr for i in range(20)), "jeder Helfer mit Namen"
    assert "Arbeit 39" in instr and "Arbeit 0 / Arbeit 20." in instr   # alle Zeilen je Helfer, älteste zuerst
    assert instr.count("relay: Helfer") == 0                       # Feed-Block ohne Helfer-Zeilen
    # Helfer-Board fließt in seinen Eintrag; Leeren entfernt nur den Board-Teil
    await h.on_status(_pkt({"sub": "Mac: S07", "doing": "Ring-Test", "open": ["Review"]}))
    instr = agent.update_instructions.await_args.args[0]
    seg = instr[instr.index("Helfer S07"):]
    assert seg.index("Ring-Test") < seg.index("letzte Zeilen")
    assert instr.index("Helfer S07") < instr.index("Helfer S19")   # zuletzt aktiv zuerst
    await h.on_status(_pkt({"sub": "Mac: S07", "doing": "", "open": [], "done": []}))
    instr = agent.update_instructions.await_args.args[0]
    assert "Ring-Test" not in instr and "Helfer S07" in instr


# ---- Vertrag C ---------------------------------------------------------------------- #
def test_bridge_publishes_before_ring_overflows(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bridge, "ACTIVITY_PUBLISH_S", 60)      # langes Fenster: nur der Überlauf-Schutz publiziert
    monkeypatch.setattr(bridge, "ACTIVITY_LIMIT", 1000)
    j = _join(client)
    tok = client.post("/api/bridge/activity/relay-token", headers=_h(j["session"]), json={"label": "Mac"}).json()["token"]
    for i in range(45):
        r = client.post("/api/activity/relay", headers=_h(tok), json={"text": f"S{i % 20:02d}: Zeile {i}"})
        assert r.status_code == 200, r.text
    room = FakeRoom.instances[-1]
    seen = {x for t, p in room.local_participant.published if t == "operator.activity" for x in p["lines"]}
    s = bridge.REGISTRY.get(j["session"])
    seen |= set(s.activity_lines)   # der Rest liegt noch im Fenster und geht mit dem nächsten Paket raus
    got = {i for i in range(45) if any(x.endswith(f": Zeile {i}") for x in seen)}
    assert got == set(range(45)), sorted(set(range(45)) - got)


def test_block_every_board_entry_of_every_helper():
    from agent import helpers

    """Produktentscheidung 21.10.: "Router und Delta sehen alles, was ich sehe." 10 Helfer mit vollen Boards
    (je 10 offene, 10 erledigte, wie board.LIST_MAX): jeder Eintrag steht in Deltas Kontext, notfalls
    gekürzt; erst wenn auch die kürzeste Stufe nicht passt, fallen Helfer auf ihren Namen zurück."""
    f = HelperFeed(lambda: 0.0)
    boards = {f"devbox: H{h}": {"doing": f"baut Teil {h}", "open": [f"H{h} offen {k}" for k in range(10)],
                                "done": [f"H{h} fertig {k}" for k in range(10)]} for h in range(10)}
    blk = helpers_block(f.entries(boards), now=0.0, en=False, solo=False)
    for h in range(10):
        assert all(f"H{h} offen {k}" in blk and f"H{h} fertig {k}" in blk for k in range(10)), h
    assert "ohne Details" not in blk and "weitere Helfer" not in blk
    # lange Einträge: gekürzt statt weggelassen, jeder Eintrag bleibt erkennbar
    longb = {k: {**b, "open": [x + " " + "mit sehr langer Beschreibung " * 5 for x in b["open"]]}
             for k, b in boards.items()}
    lb = helpers_block(f.entries(longb), now=0.0, en=False, solo=False)
    assert all(f"H{h} offen {k}" in lb for h in range(10) for k in range(10))
    assert len(lb) < helpers.HELPERS_BUDGET + 2000
