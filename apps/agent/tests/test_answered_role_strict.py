"""Sicherheitsreview 11.11.2026: answered_role owner NUR mit signiertem vh.owner=1 dieses Raums.

A) Ein Klick galt als owner, wenn voiceauth ihn durchließ: ohne signierten Owner im Raum zählte der
   einzige Mensch als owner, ohne voice_auth war jeder Klick owner. Ein Gast allein im Raum (Owner lädt
   neu/ist weg) klickte also als owner; Kunden-Agenten mit sudo-Vertrauen und ein CLI-Hook, der auf
   owner+click automatisch freigibt, wären darauf hereingefallen. Jetzt: owner nur mit signiertem
   vh.owner=1 (Konto-Raum: plus passender Konto-Tag), dazu answered_owner_signed true|false.
B) Helfer-/Freigabe-Karten eines eigenen Agenten des Raumkontos tragen audience owner: Gäste sehen
   und klicken sie nicht, Delta liest sie nur ohne Gast im Raum.
Jeder Test hat die Positivkontrolle (der signierte Owner bekommt owner/true bzw. sieht die Karte)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from agent import bridge, voiceauth
from agent import decisions as dm
from agent import lang as call_lang
from agent.decisions import Hub
from agent.tests.test_decisions import FakeLP, _rpc

ACC = "acc-1"


def _p(identity, *, owner=False, agent=False, name=""):
    attrs = {"vh.role": "agent", "vh.name": name} if agent else ({"vh.owner": "1"} if owner else {})
    return SimpleNamespace(identity=identity, name=name or identity, attributes=attrs, kind=0)


def _hub(*peers, account=None, owners=None, owner_agents=(), voice_auth=True):
    lp = FakeLP()
    room = SimpleNamespace(local_participant=lp, remote_participants={p.identity: p for p in peers})
    is_human = lambda p: not (p.attributes or {}).get("vh.role")  # noqa: E731
    hub = Hub(room, is_human=is_human,
              is_operator=lambda p: (p.attributes or {}).get("vh.role") == "agent",
              human_label=lambda p: p.name if p.name != p.identity else None,
              agent_label=lambda p: p.attributes.get("vh.name") or p.identity)
    hub.register()
    if voice_auth:
        hub.voice_auth = lambda spk: voiceauth.room_check(room, is_human, spk)
    if account is not None:   # wie worker.py mit kanban_live
        hub.account_for = lambda: account
        hub.owner_humans = lambda: [i for i in (owners or []) if i in room.remote_participants]
        hub.is_owner_agent = lambda ident: ident in owner_agents
    return hub, lp, room


def _vote(p, obj):
    return SimpleNamespace(participant=p, data=json.dumps(obj).encode())


def _events(lp, to="dev2-bridge"):
    return [o for o, d in lp.sent.topics(dm.TOPIC_EVENT) if d == [to]]


def _state_to(lp, ident):
    return [o for o, d in lp.sent.topics(dm.TOPIC_STATE) if ident in d]


GAST = _p("gast-anna", name="Anna")
OWNER = _p("host-oli", owner=True, name="Inhaber")
DEV2 = _p("dev2-bridge", agent=True, name="dev2")


def test_guest_alone_clicks_is_guest_not_owner():
    """Gast allein im Raum (Owner weg): voiceauth ließe ihn als einzigen Menschen durch, der Klick ist
    trotzdem guest und answered_owner_signed false, im Ereignis an den Agenten und über die Brücke."""
    async def go():
        call_lang.set_current("de")
        hub, lp, _room = _hub(GAST, DEV2)
        assert voiceauth.room_check(_room, lambda p: not p.attributes.get("vh.role"), "gast-anna")[0]  # alter Rückfall
        c = await _rpc(hub, "dev2-bridge", {"question": "Tool-Aufruf freigeben?"})
        await hub.on_vote(_vote(GAST, {"id": c["id"], "verdict": "yes"}))
        ev = _events(lp)[-1]
        assert (ev["answered_by"], ev["answered_via"], ev["answered_role"]) == ("guest", "click", "guest")
        assert ev["answered_owner_signed"] is False
        de = bridge.decision_event(ev)
        assert de["answered_role"] == "guest" and de["answered_owner_signed"] is False
        hd = bridge.RelayInbox().helper_decision_event("devbox: x", de)
        assert hd["answered_owner_signed"] is False
    asyncio.run(go())


def test_guest_alone_without_voice_auth_is_guest():
    """Ohne voice_auth war jeder Klick owner; jetzt zählt nur das signierte Attribut."""
    async def go():
        hub, lp, _room = _hub(GAST, DEV2, voice_auth=False)
        c = await _rpc(hub, "dev2-bridge", {"question": "Weiter?"})
        await hub.on_vote(_vote(GAST, {"id": c["id"], "verdict": "yes"}))
        ev = _events(lp)[-1]
        assert (ev["answered_role"], ev["answered_owner_signed"]) == ("guest", False)
        # Positivkontrolle: derselbe Raum mit signiertem Owner (anonymer Raum, nur vh.owner=1)
        hub2, lp2, _r2 = _hub(OWNER, DEV2, voice_auth=False)
        c2 = await _rpc(hub2, "dev2-bridge", {"question": "Weiter?"})
        await hub2.on_vote(_vote(OWNER, {"id": c2["id"], "verdict": "yes"}))
        ev2 = _events(lp2)[-1]
        assert (ev2["answered_by"], ev2["answered_role"], ev2["answered_owner_signed"]) == ("owner", "owner", True)
        assert bridge.decision_event(ev2)["answered_owner_signed"] is True
    asyncio.run(go())


def test_account_room_owner_needs_matching_account_tag():
    """Konto-Raum: vh.owner=1 allein (alter Token ohne Konto-Tag) reicht nicht; nur owner_humans."""
    async def go():
        stale = _p("host-old", owner=True, name="Inhaber")
        hub, lp, _room = _hub(stale, OWNER, DEV2, account=ACC, owners=["host-oli"])
        a = await _rpc(hub, "dev2-bridge", {"question": "A?"})
        b = await _rpc(hub, "dev2-bridge", {"question": "B?"})
        await hub.on_vote(_vote(stale, {"id": a["id"], "verdict": "yes"}))
        assert (_events(lp)[-1]["answered_role"], _events(lp)[-1]["answered_owner_signed"]) == ("guest", False)
        await hub.on_vote(_vote(OWNER, {"id": b["id"], "verdict": "yes"}))
        ev = _events(lp)[-1]
        assert (ev["answered_by"], ev["answered_role"], ev["answered_owner_signed"]) == ("owner", "owner", True)
    asyncio.run(go())


def test_voice_role_strict_but_voice_gate_unchanged():
    """Stimme: Delta setzt die Karte des einzigen Menschen weiter (voiceauth-Rückfall bleibt), die
    Herkunft sagt aber guest/false; signierter Owner per Stimme = owner, aber nie signiert (nur Klick)."""
    async def go():
        call_lang.set_current("de")
        hub, lp, _room = _hub(GAST, DEV2)
        hub.speaker_for = lambda: "gast-anna"
        await _rpc(hub, "dev2-bridge", {"question": "Logs aufräumen?"})
        assert hub.voice("Nummer 1 Daumen hoch")
        await asyncio.sleep(0)
        ev = _events(lp)[-1]
        assert (ev["answered_by"], ev["answered_via"], ev["answered_role"], ev["answered_owner_signed"]) == (
            "delta_voice", "voice", "guest", False)
        hub2, lp2, _r2 = _hub(OWNER, DEV2)
        hub2.speaker_for = lambda: "host-oli"
        await _rpc(hub2, "dev2-bridge", {"question": "Logs aufräumen?"})
        assert hub2.voice("Nummer 1 Daumen hoch")
        await asyncio.sleep(0)
        ev2 = _events(lp2)[-1]
        # Stimme: Rolle darf owner sein (Etikett), signiert ist nur ein Klick (Review #959)
        assert (ev2["answered_role"], ev2["answered_owner_signed"]) == ("owner", False)
    asyncio.run(go())


def test_done_card_seen_by_guest_is_guest():
    async def go():
        hub, lp, _room = _hub(GAST, DEV2)
        c = await _rpc(hub, "dev2-bridge", {"card_type": "done", "title": "Die Anmeldung ist repariert und live.",
                                               "summary": "Der Login-Fehler ist behoben, Tests grün."})
        await hub.on_vote(_vote(GAST, {"id": c["id"], "verdict": "seen"}))
        ev = _events(lp)[-1]
        assert (ev["answered_by"], ev.get("answered_role"), ev["answered_owner_signed"]) == ("guest", "guest", False)
    asyncio.run(go())


def test_helper_card_of_own_agent_is_owner_only():
    """B: Freigabe-Karte eines Helfers (sender) des eigenen Agenten: Gast bekommt sie nicht, sein Klick
    wirkt nicht, Delta liest sie mit Gast im Raum nicht. Positivkontrolle: Owner sieht und klickt sie;
    Karte des Haupt-Agenten selbst (ohne sender) bleibt für alle."""
    async def go():
        call_lang.set_current("de")
        hub, lp, _room = _hub(OWNER, GAST, DEV2, account=ACC, owners=["host-oli"], owner_agents=("dev2-bridge",))
        h = await _rpc(hub, "dev2-bridge", {"question": "Bash: rm -rf build freigeben?", "sender": "devbox: hook"})
        m = await _rpc(hub, "dev2-bridge", {"question": "Hauptfrage?"})
        it = hub.board.items[h["id"]]
        assert (it.audience, it.account) == (dm.AUDIENCE_OWNER, ACC)
        assert hub.board.items[m["id"]].audience is None
        guest_ids = {o["item"]["id"] for o in _state_to(lp, "gast-anna") if o.get("item")}
        owner_ids = {o["item"]["id"] for o in _state_to(lp, "host-oli") if o.get("item")}
        assert h["id"] not in guest_ids and m["id"] in guest_ids
        assert h["id"] in owner_ids
        # Gast klickt trotzdem (gebaute Nachricht): ohne Wirkung
        await hub.on_vote(_vote(GAST, {"id": h["id"], "verdict": "yes"}))
        assert hub.board.items[h["id"]].state == "open"
        # Delta: mit Gast im Raum nicht im Sprach-Board, ohne Gast schon
        assert hub.guest_present()
        assert h["id"] not in {i.id for i in hub.voice_board().open_items()}
        assert h["id"] not in {i.id for i in hub.visible_items("gast-anna")}
        # Positivkontrolle: Owner klickt -> owner/true
        await hub.on_vote(_vote(OWNER, {"id": h["id"], "verdict": "yes"}))
        ev = _events(lp)[-1]
        assert ev["id"] == h["id"] and (ev["answered_role"], ev["answered_owner_signed"]) == ("owner", True)
        # ohne Gast liest Delta Owner-Karten wieder
        hub2, _lp2, _r2 = _hub(OWNER, DEV2, account=ACC, owners=["host-oli"], owner_agents=("dev2-bridge",))
        h2 = await _rpc(hub2, "dev2-bridge", {"question": "Freigeben?", "sender": "devbox: hook"})
        assert not hub2.guest_present()
        assert h2["id"] in {i.id for i in hub2.voice_board().open_items()}
    asyncio.run(go())


def test_helper_card_without_account_or_foreign_agent_stays_public():
    """Kein Raumkonto (anonym) bzw. fremder Agent: Helfer-Karten bleiben wie bisher für alle Menschen."""
    async def go():
        hub, lp, _room = _hub(OWNER, GAST, DEV2)
        h = await _rpc(hub, "dev2-bridge", {"question": "Freigeben?", "sender": "devbox: hook"})
        assert hub.board.items[h["id"]].audience is None
        assert h["id"] in {o["item"]["id"] for o in _state_to(lp, "gast-anna") if o.get("item")}
        hub2, _lp2, _r2 = _hub(OWNER, GAST, DEV2, account=ACC, owners=["host-oli"], owner_agents=())
        h2 = await _rpc(hub2, "dev2-bridge", {"question": "Freigeben?", "sender": "devbox: hook"})
        assert hub2.board.items[h2["id"]].audience is None
    asyncio.run(go())


def test_voice_role_from_recognized_speaker_not_lone_human():
    """Review #959 (LOW): Sprecher nicht erkannt, ein Mensch im Raum (signierter Owner): die Rolle kommt
    nicht mehr von humans[0], sondern ist guest; Positivkontrolle: erkannter Owner-Sprecher = owner."""
    async def go():
        call_lang.set_current("de")
        hub, lp, _room = _hub(OWNER, DEV2, voice_auth=False)
        hub.speaker_for = lambda: None
        await _rpc(hub, "dev2-bridge", {"question": "Logs aufräumen?"})
        assert hub.voice("Nummer 1 Daumen hoch")
        await asyncio.sleep(0)
        ev = _events(lp)[-1]
        assert (ev["answered_role"], ev["answered_owner_signed"]) == ("guest", False)
        hub2, lp2, _r2 = _hub(OWNER, DEV2, voice_auth=False)
        hub2.speaker_for = lambda: "host-oli"
        await _rpc(hub2, "dev2-bridge", {"question": "Logs aufräumen?"})
        assert hub2.voice("Nummer 1 Daumen hoch")
        await asyncio.sleep(0)
        assert _events(lp2)[-1]["answered_role"] == "owner"
    asyncio.run(go())
