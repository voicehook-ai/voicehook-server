"""Lese-Regel im laufenden Call (Produktentscheidung 08.12., live: "spätestens alle 30 Sekunden neue Ereignisse lesen",
erzwungen). Logik (lesewache.py), Messung (alive.py, bridge.py), Hinweis an den Agenten (next, join)."""

from __future__ import annotations

import pytest

from agent import alive, lesewache
from agent.lesewache import REPEAT_S, TALKING_S, LeseWache


@pytest.fixture(autouse=True)
def _grenze(monkeypatch):
    monkeypatch.delenv(lesewache.READ_MAX_ENV, raising=False)


def _w(now, agents, **kw):  # noqa: ANN001, ANN003, ANN202
    kw.setdefault("human", True)
    kw.setdefault("user_speaking", False)
    return W.check(now, agents, **kw)


W = LeseWache()


@pytest.fixture(autouse=True)
def _neu():
    global W
    W = LeseWache()


# ---- Wer, wann ------------------------------------------------------------------------------------------------ #
def test_agent_im_gespraech_ueber_30_s_ohne_lesen_wird_einmal_gemeldet():
    assert _w(1000, {"a": (29.9, 990)}) == []
    assert _w(1001, {"a": (31, 990)}) == [("warn", "a")]
    assert _w(1003, {"a": (33, 990)}) == []                           # nicht bei jedem Takt


def test_liest_er_wieder_kommt_einmal_wieder_da():
    _w(1000, {"a": (40, 990)})
    assert _w(1002, {"a": (0, 990)}) == [("back", "a")]
    assert _w(1004, {"a": (0, 990)}) == []


def test_stille_agenten_im_datenkanal_werden_nie_gemeldet():
    """Nur wer in den letzten 5 Minuten per say gesprochen hat; sonst warnt Delta für zehn Köpfe."""
    assert _w(1000, {"still": (500, None), "alt": (500, 1000 - TALKING_S - 1)}) == []


def test_nie_ohne_menschen_und_nie_waehrend_die_person_spricht():
    assert _w(1000, {"a": (40, 990)}, human=False) == []
    assert _w(1000, {"a": (40, 990)}, user_speaking=True) == []
    assert _w(1001, {"a": (41, 990)}) == [("warn", "a")]              # danach beim nächsten Takt


def test_hoechstens_eine_warnung_je_agent_in_fuenf_minuten():
    _w(1000, {"a": (40, 990)})
    _w(1002, {"a": (0, 1001)})                                         # wieder da
    assert _w(1010, {"a": (40, 1005)}) == []                           # erneut still, aber in der Sperre
    assert _w(1000 + REPEAT_S + 1, {"a": (40, 1000 + REPEAT_S)}) == [("warn", "a")]


def test_unbekannt_heisst_keine_warnung():
    """CLI bis 0.37.x schickt kein read_s: lieber keine Warnung als eine falsche."""
    assert _w(1000, {"cli": (None, 990)}) == []


def test_grenze_aus_env_und_abschaltbar(monkeypatch):
    monkeypatch.setenv(lesewache.READ_MAX_ENV, "60")
    assert lesewache.read_max_s() == 60 and _w(1000, {"a": (45, 990)}) == []
    monkeypatch.setenv(lesewache.READ_MAX_ENV, "0")
    assert _w(1000, {"a": (999, 990)}) == []
    monkeypatch.setenv(lesewache.READ_MAX_ENV, "quatsch")
    assert lesewache.read_max_s() == 30


def test_gegangener_agent_bekommt_kein_wieder_da():
    _w(1000, {"a": (40, 990)})
    assert _w(1002, {}) == [] and "a" not in W.warned


def test_saetze_nennen_den_agenten_und_versprechen_nichts():
    s = lesewache.warn_sentence("Claude")
    assert s.startswith("Claude liest gerade nicht mit.") and "hört" in s
    assert lesewache.back_sentence("Claude") == "Claude hört wieder zu."
    assert "Ich" in lesewache.warn_sentence("Claude", first_person=True)


# ---- Messung: nur LESEN zählt -------------------------------------------------------------------------------- #
def test_unread_nur_aus_read_s_nie_aus_idle_s():
    """Hinweis: idle_s setzen auch status/activity zurück; ein lebender, nicht lesender Agent gälte sonst
    als lesend."""
    a = alive.OperatorAlive()
    a.on_packet({"alive": True, "idle_s": 0.5}, now=100.0)          # lebt, aber ohne read_s (alte CLI)
    assert a.unread_s(105.0) is None
    a.on_packet({"alive": True, "idle_s": 0.5, "read_s": 25.0}, now=110.0)
    assert a.unread_s(116.0) == pytest.approx(31.0)
    assert a.unread_s(110.0 + a.stale_s + 1) is None                  # kein frisches Paket: andere Regel
    a.on_packet({"alive": False}, now=120.0)
    assert a.unread_s(121.0) is None
    for bad in (-1, True, "5", None):
        a.on_packet({"alive": True, "read_s": bad}, now=130.0)
        assert a.read_s is None


def test_bridge_read_for_zaehlt_nur_next():
    from agent import bridge

    s = bridge.Session.__new__(bridge.Session)
    s.busy, s.created, s.next_end_at, s.subs = 0, 100.0, None, set()
    assert s.read_for(130.0) == pytest.approx(30.0)                  # seit dem Join, noch nie gelesen
    s.next_end_at = 120.0
    assert s.read_for(150.0) == pytest.approx(30.0)
    s.busy = 1
    assert s.read_for(999.0) == 0.0                                  # next offen = liest


def test_worker_haengt_die_pruefung_an_den_takt():
    import inspect

    from agent import relay

    src = inspect.getsource(relay.build_relay_handlers)
    assert "check_lesen()\n        check_zurueck()\n        async with role_lock:" in src
    assert "a.unread_s(now)" in src and 'listen["spoke_at"].get(i)' in src
    assert "speak_notice(session, line, live=live)" in src


def test_mcp_next_bleibt_bei_45_50():
    """Auflage #1127: ein offenes next zählt als Lesen; die Kürzung brachte nur leere Rückläufe."""
    from agent import mcp_server

    assert mcp_server.NEXT_MAX_S == 50.0 and mcp_server.NEXT_DEFAULT_S == 45.0


def test_grenze_inf_und_nan_fallen_auf_den_standard(monkeypatch):
    for bad in ("inf", "-inf", "nan"):
        monkeypatch.setenv(lesewache.READ_MAX_ENV, bad)
        assert lesewache.read_max_s() == 30


def test_bridge_sse_zaehlt_als_lesen():
    """Blocker 1 Ilka #1127: CLI im Bridge-Betrieb liest über SSE und ruft nie next; read_s wuchs ab dem Join."""
    from agent import bridge

    s = bridge.Session.__new__(bridge.Session)
    s.busy, s.created, s.next_end_at, s.subs = 0, 100.0, None, {object()}
    assert s.read_for(500.0) == 0.0
    s.subs = set()
    assert s.read_for(500.0) == pytest.approx(400.0)


async def test_bridge_lebenszeichen_traegt_read_s():
    """Mutationsprobe: ohne read_s im Lebenszeichen wäre die Regel für MCP tot."""
    from agent import bridge

    s = bridge.Session.__new__(bridge.Session)
    sent = []

    async def publish(topic, payload, **kw):  # noqa: ANN001, ANN003
        sent.append((topic, payload))

    s.publish, s.alive_at, s.idle_sent, s.busy, s.subs = publish, None, None, 0, set()
    s.created, s.next_end_at, s.claimed, s.ended = 0.0, 0.0, True, False
    import time as _t

    s.idle_timeout_s, s.last_active, s.room_name, s.identity = 600, _t.monotonic(), "r", "i"
    await s.heartbeat(40.0)
    alive_pkts = [p for t, p in sent if t == "operator.alive"]
    assert alive_pkts and alive_pkts[0]["read_s"] == pytest.approx(40.0, abs=1)



# ---- Verhalten im Worker-Relay: Paket kommt an, Takt läuft, Delta sagt es an (Auflage #1127, Punkt 5) ----------- #
async def test_paket_takt_ansage_und_wieder_da(monkeypatch):
    from agent.tests.test_multi_operator import CL, _build, _drain, _finish_all, _pkt

    session, agent, room, h = _build()
    from types import SimpleNamespace

    room.remote_participants = {
        "inhaber": SimpleNamespace(identity="inhaber", kind=0, attributes={}),
        CL: SimpleNamespace(identity=CL, kind=0, attributes={"vh.role": "agent"}),
    }
    await h.on_say(_pkt(CL, {"text": "Ich schaue mir das an.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    n0 = len(session.said)
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0.0, "read_s": 45.0}))
    await h.check_reach()
    await _finish_all(session)
    new = session.said[n0:]
    assert any("liest gerade nicht mit" in x for x in new), new
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0.0, "read_s": 0.0}))
    await h.check_reach()
    await _finish_all(session)
    assert any("hört wieder zu" in x for x in session.said[n0:])


async def test_ohne_read_s_keine_ansage(monkeypatch):
    """Gegenprobe: dasselbe ohne read_s (CLI bis Teil B) -> keine Ansage."""
    from types import SimpleNamespace

    from agent.tests.test_multi_operator import CL, _build, _drain, _finish_all, _pkt

    session, agent, room, h = _build()
    room.remote_participants = {
        "inhaber": SimpleNamespace(identity="inhaber", kind=0, attributes={}),
        CL: SimpleNamespace(identity=CL, kind=0, attributes={"vh.role": "agent"}),
    }
    await h.on_say(_pkt(CL, {"text": "Ich schaue mir das an.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    n0 = len(session.said)
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 45.0}))
    await h.check_reach()
    await _finish_all(session)
    assert not any("liest gerade nicht mit" in x for x in session.said[n0:])


async def test_ohne_menschen_im_raum_keine_ansage():
    """Mutationsprobe (Ilka #1127): human fest auf True gesetzt wäre hier rot."""
    from types import SimpleNamespace

    from agent.tests.test_multi_operator import CL, _build, _drain, _finish_all, _pkt

    session, agent, room, h = _build()
    room.remote_participants = {CL: SimpleNamespace(identity=CL, kind=0, attributes={"vh.role": "agent"})}
    await h.on_say(_pkt(CL, {"text": "Ich schaue mir das an.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    n0 = len(session.said)
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0.0, "read_s": 45.0}))
    await h.check_reach()
    await _finish_all(session)
    assert not any("liest gerade nicht mit" in x for x in session.said[n0:])



async def test_keine_ansage_waehrend_delta_denkt_oder_spricht():
    """Auflage #1127: die Ruhe-Sperre (_quiet_now) im Takt. Delta denkt -> keine Ansage, danach schon.
    Streicht man die Sperr-Zeile in check_lesen, wird dieser Test rot."""
    from types import SimpleNamespace

    from agent.tests.test_multi_operator import CL, _build, _drain, _finish_all, _pkt

    session, agent, room, h = _build()
    room.remote_participants = {
        "inhaber": SimpleNamespace(identity="inhaber", kind=0, attributes={}),
        CL: SimpleNamespace(identity=CL, kind=0, attributes={"vh.role": "agent"}),
    }
    await h.on_say(_pkt(CL, {"text": "Ich schaue mir das an.", "seq": 1}))
    await _drain()
    await _finish_all(session)
    n0 = len(session.said)
    session.agent_state = "thinking"
    await h.on_alive(_pkt(CL, {"alive": True, "idle_s": 0.0, "read_s": 45.0}))
    await h.check_reach()
    await _finish_all(session)
    assert not any("liest gerade nicht mit" in x for x in session.said[n0:])
    session.agent_state = "listening"
    await h.check_reach()
    await _finish_all(session)
    assert any("liest gerade nicht mit" in x for x in session.said[n0:])
