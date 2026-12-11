"""Audit "Stille Caps" (Produktentscheidung 10.11.2026, Trello XXXXXXXX): was das Kanban aussortiert oder kürzt,
erscheint mit Grund (Ergebnis-Feld, Zähler, Log-Zeile ohne Inhalt) statt still zu verschwinden."""

from __future__ import annotations

import asyncio
import logging

from agent import board
from agent import kanban_live as kl
from agent import kanban_store as ks

from .test_kanban_live import ACC, MINE, INHABER, OWNER, _act, _acts, _settle, _setup, _status

# --- board_lines: kein Delta-Budget mehr, Deckel sichtbar -----------------------------------

def test_board_lines_offene_punkte_ueber_delta_budget_werden_alle_karten():
    # 10 offene Punkte zu je ~190 Zeichen plus doing liegen über board_budget() (2000): normalize_board
    # warf früher die hintersten still weg, sie wurden nie Karten
    items = [f"Punkt {i}: " + "Inhalt " * 26 for i in range(board.LIST_MAX)]
    assert sum(len(x) for x in items) + 300 > board.board_budget()
    assert len((board.normalize_board({"open": items, "doing": "x" * 300}) or {})["open"]) < board.LIST_MAX
    lines = kl.board_lines({"open": items, "doing": "x" * 300})
    assert [s for s, _ in lines].count("open") == board.LIST_MAX


def test_board_lines_ueber_list_max_wird_gezaehlt():
    over: dict = {}
    lines = kl.board_lines({"open": [f"Aufgabe Nummer {i} erledigen" for i in range(13)],
                            "done": [f"Beleg {i} liegt vor" for i in range(11)]}, over)
    assert [s for s, _ in lines].count("open") == board.LIST_MAX
    assert over == {"open": 3, "done": 1}
    assert kl.board_lines({"open": ["Eine Aufgabe erledigen"]}, over2 := {}) and over2 == {}   # Positivkontrolle


def test_board_lines_lange_zeile_sichtbar_gekuerzt():
    long = "Preisseite " + "sehr " * 80 + "lang"
    (sec, line), = kl.board_lines({"open": [long]})
    assert sec == "open" and len(line["text"]) <= board.ITEM_MAX and line["text"].endswith("…")
    (_, short), = kl.board_lines({"open": ["Kurze Zeile bleibt"]})
    assert short["text"] == "Kurze Zeile bleibt"                       # Positivkontrolle: ohne "…"


# --- mirror: Grund im Ergebnis, Zähler und Log ohne Text -------------------------------------

def test_mirror_aussortiertes_mit_grund_im_log_und_zaehler(caplog):
    async def go():
        live, _hub, _lp, _room, _acc = _setup(INHABER, MINE)
        live.bind()
        with caplog.at_level(logging.INFO, logger="agent.kanban_live"):
            live.on_packet(*_status(MINE, {"open": ["null", "--context", "Neuer Call spark-drift-quartz",
                                                    "Preisseite: mobile Abstände prüfen."]}))
            await _settle(live)
        live.close()
        return live
    live = asyncio.run(go())
    assert [c["title"] for c in ks.list_cards(ACC, OWNER, "all")] == ["Preisseite: mobile Abstände prüfen."]
    # je Grund gezählt (bind zieht das Board einmal nach: dieselbe Zeile kann zweimal zählen)
    assert set(live.skipped) == {"skipped:platzhalter", "skipped:argument", "skipped:systemmeldung"}
    text = "\n".join(r.getMessage() for r in caplog.records)
    for why in ("platzhalter", "argument", "systemmeldung"):
        assert f"mirror open skipped reason={why} n=1" in text
    assert "spark-drift" not in text and "--context" not in text          # nie der Inhalt


TOPICS = ("Preisseite Kacheln mobil", "Rechnungsexport CSV reparieren", "Anmeldung Magic Link",
          "Postfach Filter bauen", "Kalender Sync Google", "Impressum Adresse ändern", "Suche Ranking verbessern",
          "Datenschutz Cookie Banner", "Hilfeseite Video einbetten", "Startseite Hero tauschen",
          "Kontoseite Avatar hochladen", "Einstellungen Sprache wählen")


def test_mirror_over_list_im_log(caplog):
    async def go():
        live, _hub, _lp, _room, _acc = _setup(INHABER, MINE)
        live.bind()
        with caplog.at_level(logging.INFO, logger="agent.kanban_live"):
            live.on_packet(*_status(MINE, {"open": list(TOPICS)}))
            await _settle(live)
        live.close()
        return live
    live = asyncio.run(go())
    assert len(ks.list_cards(ACC, OWNER, "all")) == board.LIST_MAX
    assert live.skipped.get("over_list", 0) >= 2
    assert f"over_list max={board.LIST_MAX} n=2" in caplog.text


# --- Aktivität: Flutdeckel, Speicherdeckel, ohne Aussage -------------------------------------

def test_aktivitaet_aussortiertes_gezaehlt(caplog):
    async def go():
        live, _hub, _lp, _room, _acc = _setup(INHABER, MINE)
        live.bind()
        live.on_packet(*_status(MINE, {"doing": "Preisseite: Kacheln mobil prüfen."}))
        await _settle(live)
        nr = ks.list_cards(ACC, OWNER, "all")[0]["nr"]
        with caplog.at_level(logging.INFO, logger="agent.kanban_live"):
            live.on_packet(*_act(MINE, *[f"09:00:{i:02d} Bash: Alter Schritt Nummer {i}" for i in range(4)]))
            await _settle(live)
            live.on_packet(*_act(MINE, *[f"10:01:{i:02d} Bash: Neuer Schritt Nummer {i}" for i in range(9)]))
            await _settle(live)
        live.close()
        return live, nr
    live, nr = asyncio.run(go())
    assert len(_acts(nr)) == ks.ACTIVITY_PER_MIN
    assert live.skipped["activity:first_packet"] == 3                    # alter Feed beim ersten Paket
    assert live.skipped["activity:per_min"] == 9 - ks.ACTIVITY_PER_MIN   # Flutdeckel
    assert "activity skipped reason=per_min" in caplog.text
    assert "Neuer Schritt" not in caplog.text


def test_append_activity_meldet_geloeschte_zeilen():
    dev2 = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True)
    nr = ks.create_card(ACC, "Preisseite: Kacheln mobil prüfen.", actor=OWNER, assignee=dev2.who())["nr"]
    ks.transition(ACC, nr, {"type": "pick"}, dev2)
    t = 1_000_000.0
    res = [ks.append_activity(ACC, dev2, f"Schritt {i}", now=t + i * 11) for i in range(ks.ACTIVITY_KEEP + 2)]
    assert all("trimmed" not in r for r in res[:ks.ACTIVITY_KEEP])           # Positivkontrolle: unter dem Deckel
    assert [r.get("trimmed") for r in res[ks.ACTIVITY_KEEP:]] == [1, 1]     # Speicherdeckel sichtbar
    assert ks.append_activity(ACC, dev2, "--faq", now=t + 999) == {"result": "blank", "reason": ks.SKIP_ARG}
