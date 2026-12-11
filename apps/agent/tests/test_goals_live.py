"""Ziele im Call (kanban_live.py, decisions.py): Vererbung vom status, Vorrang, delta.goals nur an den
Inhaber, Umordnen per Datenkanal, fremde Agenten ohne Ziel, Log ohne Inhalte."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

from agent import decisions as dm
from agent import goals
from agent import kanban_live as kl
from agent import kanban_store as ks

from .test_kanban_live import (  # noqa: F401
    ACC,
    FREMD,
    GAST,
    MINE,
    INHABER,
    OWNER,
    _clean,
    _settle,
    _setup,
    _status,
)

GEHEIM = "Geheimer Zielsatz Kunde Müller Rabatt 40 Prozent"


async def _rpc_decide(hub, caller: str, req: dict) -> dict:
    return json.loads(await hub.rpc(SimpleNamespace(caller_identity=caller, payload=json.dumps(req))))


def _goal_pkgs(lp, dest=None):
    return [(o, d) for o, d in lp.topic(goals.TOPIC) if dest is None or d == dest]


def _mk(title="Preisseite online bringen") -> int:
    return goals.create_goal(ACC, title, actor=OWNER)["goal"]["nr"]


Q = "Preisseite grün färben, ja oder nein?"


def test_status_goal_erbt_an_neue_zeilen_ausdrueckliches_ziel_gewinnt():
    async def go():
        live, _hub, _lp, _room, _acc = _setup(INHABER, MINE)
        g1, g2 = _mk("Preisseite online bringen"), _mk("Onboarding Chat reparieren")
        live.on_packet(*_status(MINE, {"doing": "dev-2 baut die Preisseite.", "goal": g1}))
        await _settle(live)
        cards = {c["title"]: c for c in ks.list_cards(ACC, OWNER, "all")}
        c1 = cards["dev-2 baut die Preisseite."]
        assert (c1["goal"], c1["goal_by"]) == (g1, "agent")
        # status ohne goal: neue Zeile erbt das Session-Ziel
        live.on_packet(*_status(MINE, {"doing": "dev-2 schreibt neue Texte für die Startseite.", "open": ["Zahlungsanbieter wechseln und testen."]}))
        await _settle(live)
        cards = {c["title"]: c for c in ks.list_cards(ACC, OWNER, "all")}
        c2 = cards["Zahlungsanbieter wechseln und testen."]
        assert (c2["goal"], c2["goal_by"]) == (g1, "inherit")
        # ausdrücklich anderes Ziel (Titel statt Nr): gilt ab jetzt als Session-Ziel
        live.on_packet(*_status(MINE, {"doing": "dev-2 repariert den Onboarding Chat.", "goal": "onboarding chat reparieren"}))
        await _settle(live)
        cards = {c["title"]: c for c in ks.list_cards(ACC, OWNER, "all")}
        # das doing-Feld führt die Karte des Agenten weiter: sie zieht mit dem ausdrücklichen Ziel um
        assert cards["dev-2 baut die Preisseite."]["goal"] == g2 and cards["Zahlungsanbieter wechseln und testen."]["goal"] == g1
        # goal 0 nimmt das Session-Ziel weg: neue Zeile ohne Ziel
        live.on_packet(*_status(MINE, {"doing": "dev-2 baut die Preisseite.", "open": ["Logs nach dem Release aufräumen."], "goal": 0}))
        await _settle(live)
        cards = {c["title"]: c for c in ks.list_cards(ACC, OWNER, "all")}
        assert cards["Logs nach dem Release aufräumen."]["goal"] is None
    asyncio.run(go())


def test_mensch_ordnet_um_agent_status_aendert_es_nicht():
    async def go():
        live, _hub, _lp, _room, _acc = _setup(INHABER, MINE)
        g1, g2 = _mk("Preisseite online bringen"), _mk("Onboarding Chat reparieren")
        live.on_packet(*_status(MINE, {"doing": "dev-2 baut die Preisseite.", "goal": g1}))
        await _settle(live)
        nr = ks.list_cards(ACC, OWNER, "all")[0]["nr"]
        goals.assign(ACC, "card", nr, g2, actor=OWNER)
        live.on_packet(*_status(MINE, {"doing": "dev-2 baut die Preisseite.", "goal": g1, "open": ["Noch ein Schritt."]}))
        await _settle(live)
        assert ks.get_card(ACC, nr)["goal"] == g2                    # Mensch bleibt
    asyncio.run(go())


def test_fremder_agent_bekommt_kein_ziel_und_keine_karte():
    async def go():
        live, hub, _lp, _room, _acc = _setup(INHABER, MINE, FREMD)
        g = _mk()
        live.on_packet(*_status(FREMD, {"doing": "gast-agent baut etwas.", "goal": g}))
        assert hub.goal_for is None                                   # (Worker setzt es; hier prüfen wir den Resolver)
        assert live.goal_for(FREMD.identity, None, g, True) is None   # fremd: nie ein Ziel
        assert live.goal_for(MINE.identity, None, g, True) == (g, "agent")   # Positivkontrolle: eigener Agent
        await _settle(live)
        assert ks.list_cards(ACC, OWNER, "all") == []
    asyncio.run(go())


def test_entscheidung_erbt_session_ziel_ausdruecklich_gewinnt_mensch_bleibt():
    async def go():
        live, hub, lp, _room, _acc = _setup(INHABER, MINE)
        hub.goal_for = live.goal_for
        g1, g2 = _mk("Preisseite online bringen"), _mk("Onboarding Chat reparieren")
        live.on_packet(*_status(MINE, {"doing": "dev-2 baut die Preisseite.", "goal": g1}))
        await _settle(live)
        out = await _rpc_decide(hub, MINE.identity, {"question": Q, "options": ["Ja", "Nein"]})
        assert out["ok"]
        it = hub.board.by_number(out["number"])
        assert (it.goal, it.goal_by) == (g1, "inherit")               # geerbt
        out2 = await _rpc_decide(hub, MINE.identity, {"question": "Onboarding Chat neu starten?", "goal": g2})
        it2 = hub.board.by_number(out2["number"])
        assert (it2.goal, it2.goal_by) == (g2, "agent")               # ausdrücklich
        out3 = await _rpc_decide(hub, MINE.identity, {"question": "Logs wirklich löschen heute?", "goal": 0})
        it3 = hub.board.by_number(out3["number"])
        assert it3.goal is None                                       # goal 0: ohne Ziel trotz Session-Ziel
        pub = [o for o, _d in lp.topic(dm.TOPIC_STATE) if o.get("item", {}).get("id") == it.id]
        assert pub and pub[-1]["item"]["goal"] == g1                  # Paket an die Seite trägt goal
        # Mensch ordnet um: Update des Agenten mit goal ändert es nicht mehr
        assert await hub.assign_goal(it.id, g2, "owner") is True
        await _rpc_decide(hub, MINE.identity, {"id": it.id, "goal": g1})
        assert (it.goal, it.goal_by) == (g2, "owner")
        # Positivkontrolle: Update ohne Mensch-Zuordnung wirkt (Item 2)
        await _rpc_decide(hub, MINE.identity, {"id": it2.id, "goal": g1})
        assert (it2.goal, it2.goal_by) == (g1, "agent")
        # Konto bekommt das Ziel der Frage (Spiegel bei Anlage)
        await _settle(live)
        assert ks.get_decision(ACC, it.id)["goal"] == g1
        # Update ohne goal-Feld lässt das Ziel stehen
        await _rpc_decide(hub, MINE.identity, {"id": it2.id, "question": "Onboarding Chat jetzt neu starten?"})
        assert it2.goal == g1
        # ungültiger Typ: 422
        bad = await _rpc_decide(hub, MINE.identity, {"question": "Noch eine Frage hier?", "goal": [1]})
        assert bad["ok"] is False and bad["status"] == 422
    asyncio.run(go())


def test_ohne_resolver_und_unbekanntes_ziel_bleibt_ohne_ziel():
    async def go():
        live, hub, _lp, _room, _acc = _setup(INHABER, MINE)
        out = await _rpc_decide(hub, MINE.identity, {"question": Q, "goal": 1})      # kein Resolver (Raum ohne Konto)
        assert hub.board.by_number(out["number"]).goal is None
        hub.goal_for = live.goal_for
        out = await _rpc_decide(hub, MINE.identity, {"question": "Zweite Frage zur Preisseite?", "goal": 77})
        assert hub.board.by_number(out["number"]).goal is None                      # unbekannt: ignoriert, nie angelegt
        assert goals.list_goals(ACC) == []
    asyncio.run(go())


def test_assign_decision_traegt_goal_im_item_dict_und_reihenfolge_min_nummer():
    async def go():
        live, hub, lp, _room, _acc = _setup(INHABER, MINE)
        hub.goal_for = live.goal_for
        ga, gb = _mk("Preisseite online bringen"), _mk("Onboarding Chat reparieren")
        n1 = (await _rpc_decide(hub, MINE.identity, {"question": "Erste Frage zum Onboarding?", "goal": gb}))["number"]
        await _rpc_decide(hub, MINE.identity, {"question": "Zweite Frage zur Preisseite?", "goal": ga})
        await _rpc_decide(hub, MINE.identity, {"question": "Dritte Frage zur Preisseite?", "goal": ga})
        assert live._min_numbers() == {gb: n1, ga: n1 + 1}
        await live.push_goals(ACC, dest=["inhaber"])
        pkg = lp.topic(goals.TOPIC)[-1][0]
        assert [g["nr"] for g in pkg["goals"]] == [gb, ga]            # Ziel mit Entscheidung #1 steht oben
    asyncio.run(go())


# --- delta.goals: Replay, Empfänger, Datenkanal-Befehle ----------------------------------------------

def test_replay_nur_an_inhaber_nie_an_gaeste_und_reset_dann_upserts_bei_grossem_paket(monkeypatch):
    async def go():
        live, _hub, lp, _room, _acc = _setup(INHABER, GAST, MINE)
        _mk("Preisseite online bringen")
        _mk("Onboarding Chat reparieren")
        await live.replay_to(live.owners())
        pk = lp.topic(goals.TOPIC)
        assert [d for _o, d in pk] == [["inhaber"]]                    # genau an den Inhaber, nie an den Gast
        assert pk[0][0]["op"] == "reset" and len(pk[0][0]["goals"]) == 2
        monkeypatch.setattr(kl, "PACKET_MAX", 200)                    # zu groß für ein Paket: reset leer + je Ziel upsert
        lp.sent.clear()
        await live.replay_to(["inhaber"])
        ops = [o["op"] for o, _d in lp.topic(goals.TOPIC)]
        assert ops == ["reset", "upsert", "upsert"] and lp.topic(goals.TOPIC)[0][0]["goals"] == []
        lp.sent.clear()
        await live.replay_to([])                                      # niemand da: nichts senden
        assert lp.sent == []
    asyncio.run(go())


def _cmd(live, p, obj: dict) -> None:
    live.on_goals_packet(p, json.dumps(obj).encode())


def test_datenkanal_nur_inhaber_legt_an_aendert_ordnet_um_loescht():
    async def go():
        live, hub, lp, _room, _acc = _setup(INHABER, GAST, MINE)
        hub.goal_for = live.goal_for
        for p in (GAST, MINE, FREMD):                                 # Gast und Agenten: still verworfen, keine Antwort
            _cmd(live, p, {"op": "create", "title": "Gast Ziel hier"})
        await _settle(live)
        assert goals.list_goals(ACC) == [] and lp.topic(goals.TOPIC) == []
        _cmd(live, INHABER, {"op": "create", "title": "Preisseite online bringen", "done_when": "live", "req": 7})
        await _settle(live)
        nr = goals.list_goals(ACC)[0]["nr"]
        ack = [o for o, _d in lp.topic(goals.TOPIC) if o["op"] == "ack"][-1]
        assert ack == {"op": "ack", "cmd": "create", "ok": True, "req": 7, "nr": nr, "result": "created"}
        assert any(o["op"] == "upsert" and o["goal"]["nr"] == nr for o, _d in lp.topic(goals.TOPIC))
        assert goals.get_goal(ACC, nr)["created_by"]["kind"] == "owner"
        _cmd(live, INHABER, {"op": "update", "nr": nr, "state": "erreicht"})
        await _settle(live)
        assert goals.get_goal(ACC, nr)["state"] == "erreicht"
        # Frage dieses Calls umordnen: Hub ändert sofort und die Seite bekommt die Karte
        out = await _rpc_decide(hub, MINE.identity, {"question": Q})
        it = hub.board.by_number(out["number"])
        n2 = _mk("Zweites Ziel")
        _cmd(live, INHABER, {"op": "assign", "kind": "decision", "ref": it.id, "goal": n2})
        await _settle(live)
        assert (it.goal, it.goal_by) == (n2, "owner")
        pub = [o for o, _d in lp.topic(dm.TOPIC_STATE) if o.get("item", {}).get("id") == it.id]
        assert pub[-1]["item"]["goal"] == n2
        # Karte des Kontos umordnen
        card = ks.create_card(ACC, "Karte zum Umordnen hier.", actor=OWNER)["nr"]
        _cmd(live, INHABER, {"op": "assign", "kind": "card", "ref": card, "goal": n2})
        await _settle(live)
        assert ks.get_card(ACC, card)["goal"] == n2
        assert any(o.get("card", {}).get("nr") == card and o["card"]["goal"] == n2 for o, _d in lp.topic("delta.kanban"))
        # Fehler: unbekanntes Ziel -> ack ok false, nichts geändert
        _cmd(live, INHABER, {"op": "assign", "kind": "card", "ref": card, "goal": 99})
        await _settle(live)
        ack = [o for o, _d in lp.topic(goals.TOPIC) if o["op"] == "ack"][-1]
        assert ack["ok"] is False and (ack["code"], ack["error"]) == (404, "unknown_goal")
        # Löschen: Karte und Frage stehen danach ohne Ziel, Paket delete geht raus
        _cmd(live, INHABER, {"op": "delete", "nr": n2})
        await _settle(live)
        assert ks.get_card(ACC, card)["goal"] is None and it.goal is None and it.goal_by is None
        assert {"op": "delete", "nr": n2} in [o for o, _d in lp.topic(goals.TOPIC)]
        # Positivkontrolle der Sperre: nach dem Löschen gilt keine Menschen-Sperre mehr, der Agent darf wieder
        n3 = _mk("Drittes Ziel")
        await _rpc_decide(hub, MINE.identity, {"id": it.id, "goal": n3})
        assert it.goal == n3
    asyncio.run(go())


def test_gast_mit_owner_attribut_eines_anderen_kontos_wird_verworfen():
    async def go():
        live, _hub, lp, _room, _acc = _setup(INHABER, MINE)
        fremd_owner = SimpleNamespace(identity="fremd", name="Fremd", attributes={"vh.owner": "1", "vh.owner_acct": "x" * 16})
        _cmd(live, fremd_owner, {"op": "create", "title": "Fremdes Konto Ziel"})
        _cmd(live, INHABER, {"op": "boese", "title": "Unbekannte Operation"})
        await _settle(live)
        assert goals.list_goals(ACC) == [] and lp.topic(goals.TOPIC) == []
    asyncio.run(go())


def test_log_ohne_inhalte(caplog):
    async def go():
        live, hub, _lp, _room, _acc = _setup(INHABER, MINE)
        hub.goal_for = live.goal_for
        g = goals.create_goal(ACC, GEHEIM, actor=OWNER, done_when=GEHEIM)["goal"]["nr"]
        with caplog.at_level(logging.DEBUG):
            live.on_packet(*_status(MINE, {"doing": "dev-2 baut " + GEHEIM[:20] + " heute.", "goal": g}))
            await _settle(live)
            await _rpc_decide(hub, MINE.identity, {"question": "Soll " + GEHEIM[:20] + " raus?", "goal": g})
            _cmd(live, INHABER, {"op": "create", "title": GEHEIM + " zwei"})
            _cmd(live, INHABER, {"op": "update", "nr": g, "title": GEHEIM + " drei"})
            _cmd(live, INHABER, {"op": "update", "nr": 99, "title": GEHEIM})
            await _settle(live)
    asyncio.run(go())
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "[kanban]" in text and "goal" in text.lower()              # Positivkontrolle: es wird geloggt
    for wort in ("Geheimer", "Müller", "Rabatt", "Zielsatz"):
        assert wort not in text, wort
