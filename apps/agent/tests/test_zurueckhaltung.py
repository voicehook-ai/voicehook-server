"""Zurückhaltung (zurueckhaltung.py, Produktentscheidung 08.12.; Auflagen Review #1129)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent import zurueckhaltung
from agent.zurueckhaltung import ACK_GAP_S, FALLBACK_MAX_S, FALLBACK_S, HOLD_OFF_S, Zurueckhaltung

OK = {"enabled": True, "speaker_owner": True, "delta_named": False, "ident": "claude", "unread_s": 3.0,
      "read_max": 30.0}


def _c(z, now=1000.0, **kw):  # noqa: ANN001, ANN003, ANN202
    return z.check(now=now, **{**OK, **kw})


def test_pruefung_hat_keine_nebenwirkung():
    z = Zurueckhaltung()
    assert _c(z) is True and _c(z) is True and z.open == {}            # nur commit vermerkt


@pytest.mark.parametrize(("feld", "wert"), [("enabled", False), ("speaker_owner", False), ("delta_named", True),
                                            ("ident", None), ("unread_s", None), ("unread_s", 30.0), ("read_max", 0.0)])
def test_jede_fehlende_bedingung_heisst_delta_wie_bisher(feld, wert):
    assert _c(Zurueckhaltung(), **{feld: wert}) is False


def test_vermerk_erst_quittung_dann_still():
    z = Zurueckhaltung()
    assert z.commit(now=1000.0, ident="claude", last_say=900.0, last_work=None) == "ack"
    assert z.commit(now=1001.0, ident="claude", last_say=900.0, last_work=None) == ""
    assert z.commit(now=1000.0 + ACK_GAP_S, ident="claude", last_say=900.0, last_work=None) == "ack"


def test_rueckfall_nach_15_s_ohne_lesen_arbeit_und_say():
    z = Zurueckhaltung()
    z.commit(now=1000.0, ident="claude", last_say=900.0, last_work=None)
    assert z.due(1000.0 + FALLBACK_S - 1, {"claude": 900.0}) == []
    assert z.due(1000.0 + FALLBACK_S, {"claude": 900.0}, {}, {"claude": 20.0}) == ["claude"]
    assert _c(z, now=1000.0 + FALLBACK_S + 1) is False                    # Sperre
    assert _c(z, now=1000.0 + FALLBACK_S + HOLD_OFF_S + 1) is True


@pytest.mark.parametrize("aktiv", ["gelesen", "gearbeitet"])
def test_liest_oder_arbeitet_der_agent_wartet_delta_laenger(aktiv):
    """Auflage 1 (Ilka): MCP-Agent holt per next ab und arbeitet 20 s -> kein „antwortet gerade nicht“."""
    z = Zurueckhaltung()
    z.commit(now=1000.0, ident="claude", last_say=900.0, last_work=900.0)
    work = {"claude": 1005.0} if aktiv == "gearbeitet" else {}
    unread = {"claude": 2.0} if aktiv == "gelesen" else {"claude": 999.0}
    assert z.due(1000.0 + FALLBACK_S + 5, {"claude": 900.0}, work, unread) == []
    assert z.due(1000.0 + FALLBACK_MAX_S, {"claude": 900.0}, work, unread) == ["claude"]


def test_hat_der_agent_gesprochen_kein_rueckfall():
    z = Zurueckhaltung()
    z.commit(now=1000.0, ident="claude", last_say=900.0, last_work=None)
    assert z.due(1000.0 + FALLBACK_S + 1, {"claude": 1005.0}) == [] and z.open == {}


def test_satz_fuer_den_rueckfall():
    assert zurueckhaltung.silent_sentence("Claude").startswith("Claude antwortet gerade nicht.")


# ---- Verhalten im echten Relay (Mutationsproben Ilka: „Gate aus“ und „Takt ruft nie“ müssen rot werden) ---------- #
def _raum(monkeypatch):  # noqa: ANN001, ANN202
    from agent import relay
    from agent.tests.test_multi_operator import CL, _build

    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    session, agent, room, h = _build()
    room.remote_participants = {
        "inhaber": SimpleNamespace(identity="inhaber", kind=0, attributes={}),
        CL: SimpleNamespace(identity=CL, kind=0, attributes={"vh.role": "agent", "vh.owner_agent": "1"}),
    }
    agent.last_final_speaker_owner = True
    return session, agent, room, h, CL


async def _liest(h, cl, read_s):  # noqa: ANN001, ANN202
    from agent.tests.test_multi_operator import _pkt

    await h.on_alive(_pkt(cl, {"alive": True, "idle_s": 0.0, "read_s": read_s}))


async def test_gate_im_relay_greift_nur_wenn_der_agent_liest(monkeypatch):
    session, agent, room, h, cl = _raum(monkeypatch)
    await _liest(h, cl, 2.0)
    assert agent.delta_defer_check(False) is True
    assert agent.delta_defer_check(True) is False                          # Delta beim Namen
    agent.last_final_speaker_owner = False
    assert agent.delta_defer_check(False) is False                         # Gast spricht
    agent.last_final_speaker_owner = True
    await _liest(h, cl, 45.0)
    assert agent.delta_defer_check(False) is False                         # liest nicht


async def test_takt_loest_den_rueckfall_aus(monkeypatch):
    from agent.tests.test_multi_operator import _finish_all

    session, agent, room, h, cl = _raum(monkeypatch)
    await _liest(h, cl, 2.0)
    assert agent.delta_defer_commit() == "Claude arbeitet dran." or agent.zurueckhaltung.open
    t0, say0, work0 = agent.zurueckhaltung.open[cl]
    agent.zurueckhaltung.open[cl] = (t0 - FALLBACK_S - 1, say0, work0)    # Abgabe liegt 16 s zurück
    replies = []
    session.generate_reply = lambda instructions="", **k: replies.append(instructions)
    await _liest(h, cl, 45.0)                                              # seitdem nicht gelesen
    await h.check_reach()
    await _finish_all(session)
    assert any("antwortet gerade nicht" in x for x in session.said), session.said
    assert replies and "nicht geantwortet" in replies[0]
