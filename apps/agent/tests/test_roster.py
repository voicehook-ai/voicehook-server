"""Zuständigkeits-Roster je Konto (Karte XXXXXXXX, Produktentscheidung 10.11.: „Permanent natürlich für jeden“).
Automatisch aus Joins signierter eigener Agenten, gepflegt durch Agent oder Inhaber, ganzes Roster in
Deltas Zuständigkeitskarte, Abwesende mit "nicht im Call"."""
from __future__ import annotations

import pytest

from agent import agent_keys, roster

from .billing_helpers import make_account
from .test_bridge import _env, _h, client  # noqa: F401
from .test_kanban_routes import _iso, acc  # noqa: F401

BODO = "[R] 🛡️ Bodo · Head of Infrastructure & Security · devbox, Sessions, Secrets, Security"


def test_titel_wird_name_und_zustaendigkeit():
    assert roster.split_label(BODO) == ("Bodo", "Head of Infrastructure & Security · devbox, Sessions, Secrets, Security")
    assert roster.split_label("Timo") == ("Timo", "")


def test_join_legt_an_und_pflege_schlaegt_auto(_iso):  # noqa: F811
    acc_id = "acc_roster_1"
    assert roster.note_seen(acc_id, BODO, now=100.0) == "Bodo"
    (r,) = roster.rows(acc_id)
    assert (r["name"], r["source"], r["last_seen"]) == ("Bodo", "auto", 100.0) and "Secrets" in r["areas"]
    roster.set_entry(acc_id, "Bodo", "Server, Schlüssel, Sicherheit", source="owner")
    roster.note_seen(acc_id, BODO, now=200.0)                    # späterer Join: nur last_seen
    (r,) = roster.rows(acc_id)
    assert (r["areas"], r["source"], r["last_seen"]) == ("Server, Schlüssel, Sicherheit", "owner", 200.0)
    assert roster.rows("acc_anderes") == []                       # je Konto getrennt


def test_abwesende_stehen_mit_hinweis_da(_iso):  # noqa: F811
    acc_id = "acc_roster_2"
    roster.note_seen(acc_id, BODO, now=1_794_300_000.0)
    roster.set_entry(acc_id, "Milan", "Lead-Suche, Anreicherung", source="owner")
    rows = roster.absent_rows(roster.rows(acc_id), {"Bodo"}, en=False)
    assert rows == ["Agent Milan: zuständig für Lead-Suche, Anreicherung; nicht im Call."]
    rows = roster.absent_rows(roster.rows(acc_id), set(), en=False)
    assert any(r.startswith("Agent Bodo: zuständig für Head of Infrastructure") and "zuletzt gesehen" in r for r in rows)


def test_api_inhaber_und_agent(client, acc):  # noqa: F811
    a, h = acc
    assert client.put("/api/account/roster/Milan", headers=h, json={"areas": "Lead-Suche"}).status_code == 200
    assert client.put("/api/account/roster/Milan", headers=h, json={"areas": ""}).status_code == 422
    _v, key = agent_keys.create(a, "Bodo")
    r = client.put("/api/account/roster/me", headers={**_h(key), "X-VH-Agent": "Bodo"}, json={"areas": "Secrets"})
    assert r.status_code == 200 and r.json()["entry"] == {"name": "Bodo", "areas": "Secrets", "source": "agent"}
    got = {x["name"]: x for x in client.get("/api/account/roster", headers=h).json()["roster"]}
    assert set(got) == {"Bodo", "Milan"} and got["Milan"]["source"] == "owner"
    _b, _tok = make_account("fremd-roster@example.com")
    _v2, foreign = agent_keys.create(_b, "Fremd")
    client.put("/api/account/roster/me", headers=_h(foreign), json={"areas": "x"})
    assert set(x["name"] for x in client.get("/api/account/roster", headers=h).json()["roster"]) == {"Bodo", "Milan"}
    assert client.put("/api/account/roster/me", headers=_h("vhak_falsch"), json={"areas": "x"}).status_code == 403


def test_inhaber_schlaegt_agent(_iso):  # noqa: F811
    """Team 22.11.: was der Inhaber gepflegt hat, überschreibt ein Agent nicht still."""
    acc_id = "acc_roster_3"
    roster.set_entry(acc_id, "Bodo", "Secrets", source="agent")
    roster.set_entry(acc_id, "Bodo", "Server, Sicherheit", source="owner")      # Inhaber schlägt Agent
    with pytest.raises(roster.OwnerSet):
        roster.set_entry(acc_id, "Bodo", "nur noch Logs", source="agent")
    (r,) = roster.rows(acc_id)
    assert (r["areas"], r["source"]) == ("Server, Sicherheit", "owner")
    roster.set_entry(acc_id, "Bodo", "Server", source="owner")                  # Inhaber darf weiter
    roster.set_entry(acc_id, "Nele", "Calls", source="auto")
    roster.set_entry(acc_id, "Nele", "Calls, Termine", source="agent")            # auto -> agent geht
    roster.set_entry(acc_id, "Nele", "Calls, Termine, Mail", source="agent")      # agent -> agent geht
    got = {x["name"]: x for x in roster.rows(acc_id)}
    assert got["Bodo"]["areas"] == "Server" and got["Nele"]["areas"] == "Calls, Termine, Mail"
    with pytest.raises(roster.OwnerSet):                                         # auto auch nicht (Import)
        roster.set_entry(acc_id, "Bodo", "Import", source="auto")
    assert {x["name"]: x for x in roster.rows(acc_id)}["Bodo"]["areas"] == "Server"


def test_api_agent_bekommt_409_bei_inhaber_zeile(client, acc):  # noqa: F811
    a, h = acc
    assert client.put("/api/account/roster/Bodo", headers=h, json={"areas": "Server"}).status_code == 200
    _v, key = agent_keys.create(a, "Bodo")
    r = client.put("/api/account/roster/me", headers={**_h(key), "X-VH-Agent": "Bodo"}, json={"areas": "Logs"})
    assert r.status_code == 409 and r.json()["error"] == "owner_set"
    got = {x["name"]: x for x in client.get("/api/account/roster", headers=h).json()["roster"]}
    assert (got["Bodo"]["areas"], got["Bodo"]["source"]) == ("Server", "owner")


async def test_delta_kennt_auch_abwesende():
    """Ganzes Roster in Deltas Zuständigkeitskarte: Claude ist im Call, Bodo fehlt."""
    from unittest.mock import AsyncMock, MagicMock

    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_status_takt import CL, Clock, TaktSession

    room = MagicMock()
    room.local_participant.publish_data = AsyncMock()
    room.remote_participants = {CL: type("P", (), {"identity": CL, "name": CL,
                                                   "attributes": {"vh.role": "agent", "vh.name": "Claude",
                                                                  "vh.owner_agent": "1"}})()}
    agent = RelayAgent(instructions="x", speakers=None)
    agent.update_instructions = AsyncMock()
    agent._test_room = room
    session = TaktSession()
    session.agent_state = "listening"
    h = build_relay_handlers(session, agent, room=room, say_quiet=0.01, hold_s=30, clock=Clock())
    h.set_roster(lambda: [{"name": "Bodo", "areas": "Server, Secrets", "last_seen": None, "source": "owner"},
                          {"name": "Claude", "areas": "Releases", "last_seen": None, "source": "owner"}])
    await h.on_agent_presence(True, "Claude", operators=[CL])
    text = " ".join(str(c.args[0]) for c in agent.update_instructions.call_args_list if c.args)
    assert "Agent Bodo: zuständig für Server, Secrets; nicht im Call." in text
    assert "zuständig für: Releases" in text and "Agent Claude: zuständig für Releases; nicht im Call" not in text
