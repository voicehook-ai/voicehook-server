"""Decision Board voll (Live-Fund 21.10.2026, Raum vivid-ivory-spark): 30 offene Fragen, der
Haupt-Agent bekam 422. Ursachen laut Log/Stand: 24 Helfer-Fragen, 6 automatisch erkannte, davon
Duplikate (dieselbe Board-Zeile leicht umformuliert, dieselbe Helfer-Session unter anderem
Relay-Label). Repro: gleiches Board 3x neu gesetzt -> eine Auto-Frage; Labelwechsel -> keine neue;
30 Helfer/Auto offen -> Haupt-Agent fragt trotzdem; Auto verfällt nach 30 Min. Positivkontrolle:
eine echte neue versteckte Frage wird weiter erkannt."""

from __future__ import annotations

import asyncio
import json

import pytest

from agent import decisions
from agent import question_check as qc
from agent.decisions import Board

from .test_question_check import _rpc, _setup


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")


def _helper_board(sub: str, *lines: str) -> bytes:
    return json.dumps({"sub": sub, "doing": "", "open": list(lines), "done": []}).encode()


async def _cycle(x, raw: bytes, op: str = "dev2-bridge") -> None:
    """Board-Paket, Modell, 90 s ohne Reaktion, Frist."""
    x.net.on_packet("operator.status", op, raw)
    await x.net.drain()
    x.clock.t += 91
    await x.net.sweep()
    x.clock.t += 5


def _autos(x) -> list:
    return [i for i in x.hub.board.items.values() if i.auto]


# ---- 1) nur neue oder geänderte Zeilen ------------------------------------------------ #
def test_same_board_set_three_times_gives_one_auto_question():
    async def go():
        x = _setup()
        line = "Soll ich die Strategie-Mail an alle 300 Kontakte rausschicken?"
        for _ in range(3):
            await _cycle(x, _helper_board("Zapmail: Strategie", line))
        assert len(_autos(x)) == 1
        assert len(x.net.classify.calls) == 1
    asyncio.run(go())


def test_reworded_old_line_while_first_check_pending_gives_one_auto():
    """Live #13/#24: zweite Prüfung lief, bevor der erste Entwurf stand; Text nur leicht anders."""
    async def go():
        x = _setup()
        x.net.on_packet("operator.status", "dev2-bridge",
                        _helper_board("Zapmail: Strategie", "Soll ich die Kampagne heute live schalten?"))
        await x.net.drain()
        x.clock.t += 30
        x.net.on_packet("operator.status", "dev2-bridge",
                        _helper_board("Zapmail: Strategie", "Soll ich die Kampagne heute noch live schalten, ok?"))
        await x.net.drain()
        x.clock.t += 120
        await x.net.sweep()
        assert len(_autos(x)) == 1
    asyncio.run(go())


def test_label_change_of_same_helper_session_gives_no_new_auto():
    async def go():
        x = _setup()
        line = "Soll ich die Strategie-Mail an alle 300 Kontakte rausschicken?"
        await _cycle(x, _helper_board("Zapmail: Strategie", line))
        assert len(_autos(x)) == 1
        # geteilte relay.json: dieselbe Session meldet sich unter anderem Relay-Label
        await _cycle(x, _helper_board("devbox: Strategie", line))
        await _cycle(x, _helper_board("devbox: Strategie", line + " Bitte kurz bestätigen."))
        assert len(_autos(x)) == 1
    asyncio.run(go())


def test_explicit_question_under_other_label_blocks_auto():
    """Live #9/#25: Helfer fragte per decide unter Label A, Board-Zeile kam unter Label B."""
    async def go():
        x = _setup()
        out = await _rpc(x.hub, "dev2-bridge", {"question": "Darf ich den Preis-Test auf 49 Euro umstellen?",
                                                "sender": "Zapmail: Pricing"})
        assert out["ok"] is True
        await _cycle(x, _helper_board("devbox: Pricing", "wartet auf Freigabe: Preis-Test auf 49 Euro umstellen?"))
        assert _autos(x) == []
    asyncio.run(go())


def test_answered_auto_with_same_text_is_not_asked_again():
    async def go():
        x = _setup()
        line = "Soll ich die Strategie-Mail an alle 300 Kontakte rausschicken?"
        await _cycle(x, _helper_board("Zapmail: Strategie", line))
        (it,) = _autos(x)
        x.hub.board.decide(it.id, "no", None, "inhaber", "Inhaber", "click")
        # Worker-Neustart: Dedupe-Speicher des Netzes weg, Board wiederhergestellt
        y = _setup()
        y.hub.board.load_dict(json.loads(json.dumps(x.hub.board.to_dict())))
        await _cycle(y, _helper_board("Zapmail: Strategie", line))
        assert len(_autos(y)) == 1 and y.net.classify.calls == []
    asyncio.run(go())


def test_old_activity_lines_are_not_checked():
    async def go():
        x = _setup()
        lines = ["10:00:01 relay: Helfer Mac: Ring-Test: brauche OK für Prod-Migration",
                 "10:25:00 relay: Helfer Mac: Ring-Test: Tests laufen"]
        x.net.on_packet("operator.activity", "dev2-bridge", json.dumps({"lines": lines}).encode())
        await x.net.drain()
        assert x.net.classify.calls == []
    asyncio.run(go())


def test_positive_control_new_hidden_question_is_still_detected():
    async def go():
        x = _setup()
        await _cycle(x, _helper_board("Zapmail: Strategie", "Soll ich die Strategie-Mail rausschicken?"))
        (first,) = _autos(x)
        x.hub.board.decide(first.id, "yes", None, "inhaber", "Inhaber", "click")
        await _cycle(x, _helper_board("devbox: Strategie", "Soll ich die Strategie-Mail rausschicken?",
                                      "Darf ich danach die DNS-Einträge für die Domain löschen?"))
        x.net.on_packet("operator.activity", "dev2-bridge", json.dumps({"lines": [
            "10:00:03 relay: Helfer Mac: Ring-Test: brauche OK für Prod-Migration"]}).encode())
        await x.net.drain()
        x.clock.t += 91
        await x.net.sweep()
        assert len(_autos(x)) == 3
    asyncio.run(go())


def test_explicit_decide_after_auto_replaces_the_auto():
    """Live #22/#23: Helfer stellte die Frage per decide kurz nach dem Entwurf."""
    async def go():
        x = _setup()
        await _cycle(x, _helper_board("Zapmail: Strategie", "Soll ich die Kampagne heute live schalten?"))
        (auto,) = _autos(x)
        out = await _rpc(x.hub, "dev2-bridge", {"question": "Kampagne heute live schalten oder morgen?",
                                                "options": ["heute", "morgen"], "sender": "Zapmail: Strategie"})
        assert out["ok"] is True
        assert auto.id not in x.hub.board.items
        dels = [o for t, o, _d in x.hub.room.local_participant.sent
                if t == decisions.TOPIC_STATE and o.get("op") == "delete"]
        assert {"op": "delete", "id": auto.id} in dels
    asyncio.run(go())


# ---- 2) Auto verfällt ------------------------------------------------------------------ #
def test_auto_question_does_not_expire_by_default(monkeypatch):
    """Positivkontrolle: Verfall nur als Option (Produktentscheidung 21.10. "Warum verfällt die?")."""
    monkeypatch.delenv("VOICEHOOK_AUTO_EXPIRE", raising=False)

    async def go():
        x = _setup()
        await _cycle(x, _helper_board("Zapmail: Strategie", "Soll ich die Kampagne heute live schalten?"))
        (it,) = _autos(x)
        x.hub.board.wall = lambda: it.created + decisions.AUTO_TTL_S * 3
        x.hub.tick()
        await asyncio.sleep(0)
        assert it.state == "open" and x.hub.board.expire_auto() == []
        assert not [o for t, o, _d in x.hub.room.local_participant.sent if t == decisions.TOPIC_EVENT]
    asyncio.run(go())


def test_auto_question_expires_after_30_min_and_owner_is_told(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_AUTO_EXPIRE", "1")

    async def go():
        x = _setup()
        await _cycle(x, _helper_board("Zapmail: Strategie", "Soll ich die Kampagne heute live schalten?"))
        (it,) = _autos(x)
        x.hub.board.wall = lambda: it.created + decisions.AUTO_TTL_S - 1
        x.hub.tick()
        await asyncio.sleep(0)
        assert it.state == "open"
        x.hub.board.wall = lambda: it.created + decisions.AUTO_TTL_S + 1
        x.hub.tick()
        for _ in range(3):
            await asyncio.sleep(0)
        assert it.state == "expired" and x.hub.board.open_items() == []
        sent = x.hub.room.local_participant.sent
        assert {"op": "delete", "id": it.id} in [o for t, o, _d in sent if t == decisions.TOPIC_STATE]
        evs = [(o, d) for t, o, d in sent if t == decisions.TOPIC_EVENT]
        assert len(evs) == 1
        ev, dest = evs[0]
        assert dest == ["dev2-bridge"] and ev["verdict"] == "expired" and ev["auto"] is True
        assert ev["sender"] == "Zapmail: Strategie" and "expired" in ev["text"]
        # nie wieder auf der Seite (Replay) und nicht entscheidbar
        await x.hub.replay_to("inhaber")
        states = [o for t, o, _d in sent if t == decisions.TOPIC_STATE]
        last_reset = max(k for k, o in enumerate(states) if o.get("op") == "reset")
        assert all(o.get("item", {}).get("id") != it.id for o in states[last_reset:])
        assert x.hub.board.decide(it.id, "yes", None, "inhaber", "Inhaber", "click")[1] == "taken"
    asyncio.run(go())


def test_explicit_questions_do_not_expire(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_AUTO_EXPIRE", "1")
    b = Board(wall=lambda: 0.0)
    it, _out, _ = b.apply("op-a", "dev2", {"question": "Mergen?"})
    b.wall = lambda: decisions.AUTO_TTL_S * 10
    assert b.expire_auto() == [] and it.state == "open"


# ---- 3) reservierte Plätze für den Haupt-Agenten --------------------------------------- #
def _fill_helpers(b: Board, n_helper: int, n_auto: int) -> None:
    k = 0
    while k < n_helper:
        snd = f"Mac: Helfer {k // 10}"
        b.apply("router", "dev2", {"question": f"Frage {k} zum Thema {k * 7}?", "sender": snd})
        k += 1
    for j in range(n_auto):
        assert b.create_auto("router", "dev2", f"Mac: Auto {j}", f"Automatisch {j} Variante {j * 13}?", None)


def test_full_board_takes_helpers_auto_and_main_agent():
    """Live-Form 21.10. (24 Helfer + 6 auto): ohne Zahlengrenze kommen Helfer, auto und
    Haupt-Agent weiter durch; Schutz ist inhaltlich (Dedupe), nicht die Anzahl."""
    b = Board()
    _fill_helpers(b, 24, 6)
    assert len(b.open_items()) == 30
    it, _out, _ = b.apply("router", "dev2", {"question": "Noch eine Helfer-Frage zum Release?", "sender": "Mac: Neu"})
    assert it is not None
    assert b.create_auto("router", "dev2", "Mac: Auto x", "Ganz andere Frage zum Release?", None) is not None
    it, _out, _ = b.apply("router", "dev2", {"question": "Haupt: jetzt mergen?"})
    assert it is not None and it.sender is None and len(b.open_items()) == 33


def test_net_logs_only_metadata(caplog):
    import logging

    secret = "Soll ich GEHEIM-Kunde-Mueller anschreiben?"

    async def go():
        x = _setup()
        await _cycle(x, _helper_board("Zapmail: Strategie", secret))
        await _cycle(x, _helper_board("devbox: Strategie", secret))

    with caplog.at_level(logging.DEBUG):
        asyncio.run(go())
    assert "GEHEIM" not in caplog.text and "Strategie" not in caplog.text
    assert qc  # Modul geladen


# ---- Nachtrag 21.10. (Inhaber: "ist doppelt gefragt", Auto #20/#25 nach beantworteten #9-#12) -- #
STRATEGIE_CTX = ("Helfer Strategie plant die Outreach-Kampagne fuer Q4: Zielgruppe Agenturen, "
                 "Versand ueber Zapmail, Betreffzeile A/B, Start nach Freigabe des Budgets.")


def test_stale_board_line_after_answered_real_question_gives_no_auto():
    async def go():
        x = _setup()
        out = await _rpc(x.hub, "dev2-bridge", {
            "question": "Budget fuer die Q4-Kampagne freigeben?", "context": STRATEGIE_CTX,
            "sender": "Mac: Strategie"})
        x.hub.board.decide(out["id"], "yes", None, "inhaber", "Inhaber", "click")
        x.clock.t += 600
        # veralteter Board-Text derselben Session (anderes Label), anders formuliert
        await _cycle(x, _helper_board("Zapmail: Strategie",
                                      "Warte auf Freigabe: Outreach an Agenturen ueber Zapmail starten?"))
        assert _autos(x) == []
    asyncio.run(go())


def test_new_topic_after_answered_question_is_still_detected():
    """Positivkontrolle zu (1): anderes Thema derselben Session wird weiter erkannt; eine vor
    mehr als 60 Min beantwortete Frage sperrt das Thema nicht mehr."""
    async def go():
        x = _setup()
        out = await _rpc(x.hub, "dev2-bridge", {
            "question": "Budget fuer die Q4-Kampagne freigeben?", "context": STRATEGIE_CTX,
            "sender": "Mac: Strategie"})
        x.hub.board.decide(out["id"], "yes", None, "inhaber", "Inhaber", "click")
        await _cycle(x, _helper_board("Mac: Strategie", "Darf ich die alte Kundendatenbank auf dem Server loeschen?"))
        (first,) = _autos(x)
        x.hub.board.decide(first.id, "yes", None, "inhaber", "Inhaber", "click")
        it = x.hub.board.items[out["id"]]
        it.decided_at -= decisions.TOPIC_S + 1
        await _cycle(x, _helper_board("Mac: Strategie", "Warte auf Freigabe: Outreach an Agenturen ueber Zapmail starten?"))
        assert len(_autos(x)) == 2
    asyncio.run(go())


def test_auto_only_after_line_stable_two_minutes():
    async def go():
        x = _setup(stable_s=120.0)
        board = _helper_board("Mac: Strategie", "Soll ich den Newsletter an alle Bestandskunden schicken?")
        x.net.on_packet("operator.status", "dev2-bridge", board)
        await x.net.drain()
        x.clock.t += 100            # Rückfrage-Frist (90 s) vorbei, Zeile erst 100 s alt
        x.net.on_packet("operator.status", "dev2-bridge", board)
        assert await x.net.sweep() == 0 and _autos(x) == []
        x.clock.t += 21             # 121 s unverändert: jetzt
        x.net.on_packet("operator.status", "dev2-bridge", board)
        assert await x.net.sweep() == 1 and len(_autos(x)) == 1
    asyncio.run(go())


def test_line_changed_within_two_minutes_gives_no_auto():
    async def go():
        x = _setup(stable_s=120.0)
        x.net.on_packet("operator.status", "dev2-bridge",
                        _helper_board("Mac: Strategie", "Soll ich den Newsletter an alle Bestandskunden schicken?"))
        await x.net.drain()
        x.clock.t += 60
        x.net.on_packet("operator.status", "dev2-bridge",
                        _helper_board("Mac: Strategie", "Newsletter ist raus, 412 Empfaenger"))
        x.clock.t += 120
        await x.net.sweep()
        assert _autos(x) == []
    asyncio.run(go())


def test_worker_default_stable_is_two_minutes(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_QCHECK_STABLE_S", raising=False)
    assert qc.STABLE_S == 120.0
    assert qc.Net(classify=None, send=None, draft=None).stable_s == 120.0  # type: ignore[arg-type]
