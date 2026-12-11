"""Gegenpruefung 26.10.: ein als Mensch eingeladener Gast waehlt seine LiveKit-Identitaet selbst
(/api/token). Mit 'claude-gast', 'hermes-x' oder 'rec-gast' war er fuer humans.is_human kein Mensch
und fuer is_operator_agent kein Agent: Hub.guest_present() und kanban_delta.kanban_muted/room_split
uebersahen ihn, Delta las Kanban-Fragen vor, der Gast hoerte mit.

Fail-closed: jeder Remote-Teilnehmer ist fremd, ausser signierter Owner-Mensch (owners()),
signierter eigener Agent (owner_ident) oder Systemteilnehmer (LiveKit ParticipantKind AGENT, nur per
Dispatch des Servers). Serverseitig bekommen Menschen-Tokens keine Bot-/Mitschnitt-Identitaet.
Alle Tests mit den ECHTEN Worker-Praedikaten (worker.is_human / worker.is_operator_agent)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from livekit import rtc

import agent.worker as w
from agent import decisions as dm
from agent import kanban_account as ka
from agent import kanban_delta as kd
from agent import kanban_live as kl
from agent import kanban_store as ks
from agent import server as srv
from agent.server import app
from agent.tokens import mint_invite

from .test_freetier import _env  # noqa: F401  (Fixture _env wirkt autouse ueber den Import)

ACC = "acc-kanban"
STANDARD = rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD
AGENT_KIND = rtc.ParticipantKind.PARTICIPANT_KIND_AGENT
DISGUISES = ("claude-gast", "hermes-x", "rec-gast", "voice-ai", "agent-AJ_fake", "senior-gast")


def _p(ident: str, attrs: dict | None = None, kind=STANDARD) -> SimpleNamespace:
    return SimpleNamespace(identity=ident, name=ident.title(), attributes=dict(attrs or {}), kind=kind)


INHABER = _p("host-oli", {"vh.owner": "1", ka.ATTR_OWNER_ACCT: ka.tag(ACC)})
MINE = _p("claude-mine", {"vh.role": "agent", "vh.name": "dev-2", **ka.owner_attrs(ACC)})
DELTA_PEER = _p("agent-AJ_other", {}, kind=AGENT_KIND)     # Systemteilnehmer (Dispatch)


class _LP:
    identity = "agent-AJ_self"

    async def publish_data(self, *a, **k) -> None:
        return None

    def register_rpc_method(self, *a) -> None:
        return None


def _setup(*peers):
    room = SimpleNamespace(name="lucid-test-room", local_participant=_LP(),
                           remote_participants={p.identity: p for p in peers})
    hub = dm.Hub(room, is_human=w.is_human, is_operator=w.is_operator_agent,
                 human_label=lambda p: p.name, agent_label=dm.chip_label)
    live = kl.KanbanLive(room, hub, account=lambda: ACC, is_human=w.is_human,
                         is_operator=w.is_operator_agent, agent_label=dm.chip_label)
    hub.owner_humans = live.owners
    hub.is_owner_agent = live.owner_ident
    hub.account_for = live.account
    return live, hub, room


def _muted(live, room) -> bool:   # genau wie worker.py (kb_ann guest_listening)
    return kd.kanban_muted(room.remote_participants.values(), w.is_human, w.is_operator_agent,
                           dm.chip_label, owner_agent=live.owner_agent,
                           owner_human=lambda p: getattr(p, "identity", None) in live.owners())


def _ask(hub):
    async def go():
        it = hub.create_kanban("Neu oder zu Karte 12?", ["Neu", "Zu Karte 12"], None)
        await asyncio.sleep(0)
        return it
    return asyncio.run(go())


@pytest.fixture(autouse=True)
def _clean():
    yield
    ks.unsubscribe_all()


@pytest.mark.parametrize("ident", DISGUISES)
def test_getarnter_gast_zaehlt_als_fremd(ident):
    gast = _p(ident)
    assert w.is_human(gast) is False and w.is_operator_agent(gast) is False   # die Luecke
    live, hub, room = _setup(INHABER, MINE, gast)
    it = _ask(hub)
    assert hub.guest_present() is True
    assert it.id not in {i.id for i in hub.voice_board().open_items()}
    assert _muted(live, room) is True
    assert kd.room_split(room.remote_participants.values(), w.is_operator_agent, dm.chip_label,
                         owner_agent=live.owner_agent)[1] is True


def test_positivkontrolle_owner_eigener_agent_und_systemteilnehmer_nicht_fremd():
    live, hub, room = _setup(INHABER, MINE, DELTA_PEER)
    it = _ask(hub)
    assert hub.guest_present() is False
    assert [i.id for i in hub.voice_board().open_items()] == [it.id]
    assert _muted(live, room) is False
    own, guest = kd.room_split(room.remote_participants.values(), w.is_operator_agent, dm.chip_label,
                               owner_agent=live.owner_agent)
    assert [a["label"] for a in own] == ["dev-2"] and guest is False


def test_signiertes_owner_merkmal_auf_bot_identitaet_reicht_nicht():
    """Owner-Merkmal ist an Menschen gebunden; ein Teilnehmer mit Owner-Attributen, den
    is_human nicht als Mensch sieht, ist weder Owner noch System: fremd."""
    odd = _p("claude-oli", {"vh.owner": "1", ka.ATTR_OWNER_ACCT: ka.tag(ACC)})
    live, hub, room = _setup(INHABER, odd)
    assert hub.guest_present() is True and _muted(live, room) is True


# ----- Server: keine Bot-/Mitschnitt-Identitaet fuer Menschen-Tokens -----------------------

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(srv, "_require_active_room", lambda room: None)
    monkeypatch.setattr(srv, "_ensure_room", lambda room: None)
    return TestClient(app)


def _room(client) -> str:
    r = client.post("/api/host-call", json={"identity": "host-a"}, headers={"x-forwarded-for": "1.1.1.1"})
    assert r.status_code == 200, r.text
    return r.json()["room"]


@pytest.mark.parametrize("ident", DISGUISES)
def test_menschen_token_mit_bot_identitaet_abgelehnt(client, ident):
    room = _room(client)
    inv = mint_invite(room, 3600)
    r = client.post("/api/token", json={"room": room, "identity": ident, "invite": inv})
    assert r.status_code == 400 and r.json()["detail"] == "identity reserved"
    r = client.get("/api/token", params={"room": room, "identity": ident, "invite": inv})
    assert r.status_code == 400
    for path in ("/api/host-call", "/api/invite-room"):
        r = client.post(path, json={"identity": ident}, headers={"x-forwarded-for": "1.1.1.1"})
        assert r.status_code == 400, path
    # Positivkontrolle: Browser-Identitaeten gehen
    assert client.post("/api/token", json={"room": room, "identity": "gast-ab12cd", "invite": inv}).status_code == 200


def test_operator_join_behaelt_bot_identitaet(client):
    room = _room(client)
    inv = mint_invite(room, 3600)
    r = client.get("/api/token", params={"room": room, "identity": "claude-devbox-1a2b", "invite": "1",
                                          "op_invite": inv, "name": "dev-2"})
    assert r.status_code == 200, r.text
