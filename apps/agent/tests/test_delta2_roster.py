"""Delta 2: Zuständigkeits-Roster des Kontos im Lageblock (Karte XXXXXXXX, Produktentscheidung 10.11.: „Permanent natürlich für
jeden“). Echter Speicher (account_roster in kanban.sqlite, isoliert über _iso)."""

from __future__ import annotations

import asyncio
import inspect
import logging
from types import SimpleNamespace

from agent import kanban_live, roster
from agent.delta2 import prompt
from agent.delta2.roster import Roster
from agent.delta2.state import CallState

from .test_kanban_routes import _iso  # noqa: F401

BODO = "[R] 🛡️ Bodo · Head of Infrastructure & Security · devbox, Sessions, Secrets, Security"
ACC = "acc_d2_roster"


def _setup(acc: str = ACC) -> Roster:
    roster.note_seen(acc, BODO, now=1_794_300_000.0)
    roster.set_entry(acc, "Milan", "Lead-Suche, Anreicherung", source="owner")
    r = Roster(SimpleNamespace(name="d2-room"), account=lambda: acc)
    assert r.load() == 2
    return r


def _st(r: Roster, *, bodo_in_call: bool, guest: bool = False) -> CallState:
    st = CallState()
    st.roster = r
    st.join("oli", {"vh.owner": "1"}, is_agent=False, name="Inhaber")
    if guest:
        st.join("gast-anna", {}, is_agent=False, name="Anna")
    if bodo_in_call:
        st.join("claude-b", {"vh.role": "agent", "vh.owner_agent": "1"}, is_agent=True, name=BODO)
    return st


def test_abwesender_steht_im_lageblock_anwesender_nicht_doppelt(_iso):  # noqa: F811
    lage = prompt.situation(_st(_setup(), bodo_in_call=True))
    assert "Zuständig, aber nicht im Call" in lage
    assert "- Agent Milan: zuständig für Lead-Suche, Anreicherung; nicht im Call." in lage
    assert "Agent Bodo: zuständig" not in lage            # ist im Call: steht oben mit Board, nicht als abwesend


def test_ohne_den_agenten_im_call_beide_mit_zuletzt_gesehen(_iso):  # noqa: F811
    lage = prompt.situation(_st(_setup(), bodo_in_call=False))
    assert "Agent Bodo: zuständig für Head of Infrastructure" in lage and "zuletzt gesehen" in lage
    assert "Agent Milan" in lage


def test_englisch(_iso):  # noqa: F811
    lage = prompt.situation(_st(_setup(), bodo_in_call=True), en=True)
    assert "Responsible but not in the call" in lage
    assert "agent Milan: responsible for Lead-Suche, Anreicherung; not in the call." in lage


def test_gast_hoert_zu_nur_anzahl(_iso):  # noqa: F811
    lage = prompt.situation(_st(_setup(), bodo_in_call=False, guest=True))
    assert "[2 weitere eigene Agenten nicht im Call, Namen ausgeblendet, weil ein Gast zuhört]" in lage
    assert "Milan" not in lage and "Lead-Suche" not in lage


def test_gastagent_gleichen_namens_zaehlt_nicht_als_anwesend(_iso):  # noqa: F811
    st = _st(_setup(), bodo_in_call=False)
    st.join("fremd-b", {"vh.role": "agent"}, is_agent=True, name="Bodo")   # Gast ohne Schlüssel
    assert "Agent Bodo: zuständig" in prompt.situation(st)


def test_ohne_roster_kein_block():
    st = CallState()
    assert "nicht im Call (" not in prompt.situation(st) and "Zuständig, aber" not in prompt.situation(st)


def test_join_eigener_agent_traegt_ein_gast_nie(_iso, monkeypatch):  # noqa: F811
    r = Roster(SimpleNamespace(name="d2-room"), account=lambda: ACC)
    r.load()
    monkeypatch.setattr(kanban_live, "is_owner_agent", lambda p, acc: p.identity == "claude-n" and acc == ACC)
    gast = SimpleNamespace(identity="hermes", name="Nina · Gast", attributes={"vh.name": "Nina · Gast"})
    eigen = SimpleNamespace(identity="claude-n", name="x", attributes={"vh.name": "[R] Nina · Research · Quellen"})
    assert asyncio.run(r.seen(gast)) is False and r.rows == []
    assert asyncio.run(r.seen(eigen)) is True
    assert [(x["name"], x["areas"]) for x in r.rows] == [("Nina", "Research · Quellen")]


def test_on_join_haelt_den_task_bis_er_fertig_ist(monkeypatch):
    """Review #997: create_task ohne Referenz kann vom GC eingesammelt werden."""
    r = Roster(SimpleNamespace(name="d2-room"), account=lambda: ACC)
    gate = asyncio.Event()

    async def seen(_p):  # noqa: ANN001, ANN202
        await gate.wait()
        return True

    monkeypatch.setattr(r, "seen", seen)

    async def run() -> None:
        r.on_join(SimpleNamespace(identity="claude-1"))
        assert len(r._tasks) == 1
        gate.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert r._tasks == set()

    asyncio.run(run())


def test_ohne_konto_nichts_und_fehler_laut(caplog, monkeypatch):
    r = Roster(SimpleNamespace(name="d2-room"), account=lambda: None)
    assert r.load() == 0 and r.rows == []
    assert asyncio.run(r.seen(SimpleNamespace(identity="claude-1", attributes={}))) is False
    caplog.set_level(logging.WARNING, logger="voicehook.delta2")

    def boom():  # noqa: ANN202
        raise OSError("db")

    assert Roster(SimpleNamespace(name="d2-room"), account=boom).load() == 0
    assert any("roster laden fehler=OSError" in x.getMessage() for x in caplog.records)


def test_worker_verdrahtung():
    from agent.delta2 import worker

    src = inspect.getsource(worker.entrypoint)
    assert "await asyncio.to_thread(roster.load)" in src and "st.roster = roster" in src
    assert 'room.on("participant_connected", roster.on_join)' in src
