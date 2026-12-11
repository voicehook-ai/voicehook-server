"""Delta sucht im Kanban (kanban_read.py, Produktentscheidung 06.11.2026): Zähler-Block, Suchwerkzeug kanban_search,
Gast-Schutz, Schalter VOICEHOOK_DELTA_KANBAN_READ. Echter kanban_store (Speicher unter tmp, conftest)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent import delta_tools, kanban_read
from agent import kanban_store as ks

ACC = "acc-read"
ROOM = "room-hier"
OWNER = ks.Actor("owner", "inhaber", "Inhaber", "click")
DEV2 = ks.Actor("agent", "dev-2", "dev-2", "cli", owner_agent=True)
DEV2_WHO = {"key": "dev-2", "label": "dev-2", "kind": "agent"}
TIMO_WHO = {"key": "timo", "label": "Timo", "kind": "agent"}
GUEST_LINE = "Das Kanban bespreche ich nur, wenn du allein mit deinen Agenten bist."


@pytest.fixture(autouse=True)
def _ohne_hoerer():
    yield
    ks.unsubscribe_all()


def _reader(guest=False, account=ACC, en=False):
    return kanban_read.KanbanRead(store=ks, account=lambda: account, guest=lambda: guest,
                                  en=lambda: en, room=ROOM)


def _board():
    a = ks.create_card(ACC, "voicehook CLI: dev-2 baut task pick und task done.", actor=OWNER, assignee=DEV2_WHO)
    ks.transition(ACC, a["nr"], {"type": "pick", "eta": "15:30"}, DEV2)
    ks.transition(ACC, a["nr"], {"type": "update", "note": "Hälfte fertig."}, DEV2)
    b = ks.create_card(ACC, "Produkt: Brave-Suche für die Lead-Recherche einbauen.", actor=OWNER,
                       assignee=TIMO_WHO)
    c = ks.create_card(ACC, "Alte Aufgabe, Rechnung Nord, schon erledigt.", actor=OWNER)
    ks.transition(ACC, c["nr"], {"type": "move", "state": "beendet"}, OWNER)
    ks.on_decision(ACC, ROOM, {"id": "d-card", "number": 4, "op": "op", "agent": "dev-2",
                               "question": "Soll task pick auch Karten anderer Agenten nehmen?",
                               "options": ["Ja", "Nein"], "created": 5.0, "state": "open", "card": a["nr"]},
                   "created", owner_agent=True)
    ks.on_decision(ACC, "room-alt", {"id": "d-frei", "number": 9, "op": "op", "agent": "dev-9",
                                     "question": "Blau oder Grün für den Knopf?", "options": ["Blau", "Grün"],
                                     "created": 6.0, "state": "open"}, "created", owner_agent=True)
    return a, b, c


# ---- Block: nur Zähler ---- #
def test_block_nur_zaehler_keine_titel():
    _board()
    text = _reader().block()
    assert text == ("Kanban: 1 offen, 0 in Arbeit, 1 warten auf dich, 2 offene Entscheidungen; Details über "
                    "kanban_search. Kartennummern nur auf Nachfrage nennen.")
    for word in ("voicehook CLI", "Brave", "Blau", "Timo", "dev-2", "Rechnung"):
        assert word not in text
    assert len(text) <= kanban_read.BLOCK_MAX


def test_block_ohne_konto_leer_und_leeres_board_leer():
    assert _reader(account=None).block() == ""
    assert _reader().block() == ""


def test_block_bleibt_kurz_bei_grossem_board():
    for i in range(200):
        ks.create_card(ACC, f"Projekt {i:03d}: eine ziemlich lange Aufgabe mit vielen Wörtern Nummer {i}.", actor=OWNER)
    text = _reader().block()
    assert text.startswith("Kanban: 200 offen,") and len(text) <= kanban_read.BLOCK_MAX and "Projekt" not in text


def test_gast_im_raum_block_warnt_werkzeug_lehnt_ab():
    a, _b, _c = _board()
    text = _reader(guest=True).block()
    assert "hört jemand mit: keine Karteninhalte nennen" in text and "voicehook" not in text
    r = _reader(guest=True)
    assert r.search("Brave") == GUEST_LINE
    assert r.search(nr=a["nr"]) == GUEST_LINE
    assert r.search(state="alle", kind="entscheidung") == GUEST_LINE

    def boom() -> bool:
        raise RuntimeError

    fail = kanban_read.KanbanRead(store=ks, account=lambda: ACC, guest=boom)   # Fehler zählt als Gast
    assert fail.search("Brave") == GUEST_LINE and "keine Karteninhalte" in fail.block()


def test_ohne_konto():
    assert _reader(account=None).search("Brave") == "Kein Konto verbunden."


# ---- Suche ---- #
def test_suche_per_stichwort():
    _a, b, _c = _board()
    out = _reader().search("Ist die Brave-Suche fertig?")
    assert out.startswith(f"2 Treffer, beste zuerst: Nr {b['nr']}: Produkt: Brave-Suche")   # 2 Wörter vor 1
    assert "Beauftragt | zuständig Timo" in out
    rech = _reader().search("Rechnung")                    # mit Stichwort auch fertige Karten
    assert "Alte Aufgabe" in rech and "Fertig" in rech
    assert _reader().search("Quantencomputer") == "Im Kanban nichts gefunden."


def test_suche_nach_agent_und_wortlaut_im_stand():
    a, b, _c = _board()
    assert _reader().search("Was macht Timo?").startswith(f"Nr {b['nr']}:")       # Agent im Freitext
    out = _reader().search(agent="dev-2")
    assert f"beste zuerst: Nr {a['nr']}: voicehook CLI" in out and "Brave" not in out
    assert "Entscheidung: Soll task pick" in out                                  # von dev-2 gestellt
    assert "offene Entscheidung: Soll task pick" in out
    assert _reader().search("Hälfte").startswith(f"Nr {a['nr']}:")               # Stand-Text


def test_suche_entscheidungen_und_ranking():
    a, b, _c = _board()
    dec = _reader().search("Knopf", kind="entscheidung")
    assert dec == "Entscheidung: Blau oder Grün für den Knopf? | offen."
    assert "Karte Nr " + str(a["nr"]) in _reader().search("Agenten", kind="entscheidung")
    d = ks.create_card(ACC, "Brave Testkarte ohne mehr.", actor=OWNER)          # neuer, aber nur 1 Wort
    ranked = _reader().search("Sales Brave Lead")
    assert ranked.index(f"Nr {b['nr']}:") < ranked.index(f"Nr {d['nr']}:")       # Wortübereinstimmung vor Aktualität
    same = _reader().search("Brave", state="offen")
    assert same.index(f"Nr {d['nr']}:") < same.index(f"Nr {b['nr']}:")           # Gleichstand: neuere zuerst


def test_filter_state_kind_limit():
    a, b, c = _board()
    r = _reader()
    offen = r.search()                                     # ohne Stichwort: offen, Karten und Entscheidungen
    assert offen.startswith("4 Treffer") and "Alte Aufgabe" not in offen
    assert "Alte Aufgabe" in r.search(state="fertig") and "Entscheidung" not in r.search(state="fertig")
    assert r.search(state="wartet", kind="karte").startswith(f"Nr {a['nr']}:")
    assert r.search(state="in_arbeit") == "Im Kanban nichts gefunden."
    one = r.search(limit=1)
    assert one.endswith("; 3 weitere.") and one.count("Nr ") + one.count("Entscheidung:") <= 2


def test_nr_detail_mit_punkten_verlauf_beleg():
    a, _b, c = _board()
    ks.transition(ACC, a["nr"], {"type": "point_add", "text": "Hilfe-Text ergänzen"}, OWNER)
    out = _reader().search(nr=a["nr"])
    assert out.startswith(f"Nr {a['nr']}: voicehook CLI")
    assert "Zustand: Wartet auf deine Entscheidung." in out and "Zuständig: dev-2." in out
    assert "Schätzung: 15:30." in out and "Stand: Hälfte fertig." in out
    assert "Punkte 0 von 1 erledigt: [ ] Hilfe-Text ergänzen" in out
    assert "Entscheidungen: Soll task pick" in out and "Letzter Verlauf:" in out
    done = _reader().search(nr=c["nr"])
    assert "Zustand: Fertig." in done and "Beleg: owner" in done
    assert _reader().search(nr=999) == "Karte 999 gibt es nicht."


def test_nur_lesen_aendert_nichts():
    a, _b, _c = _board()
    before = ks.get_card(ACC, a["nr"])["version"]
    r = _reader()
    r.block(), r.search(nr=a["nr"]), r.search("Brave"), r.search(state="alle")
    assert ks.get_card(ACC, a["nr"])["version"] == before


def test_block_cache_und_invalidate():
    now = [0.0]
    r = kanban_read.KanbanRead(store=ks, account=lambda: ACC, guest=lambda: False, clock=lambda: now[0])
    ks.create_card(ACC, "Erste Karte für den Cache.", actor=OWNER)
    first = r.block()
    ks.create_card(ACC, "Zweite Karte nach dem Cache.", actor=OWNER)
    assert r.block() == first                         # innerhalb CACHE_S
    r.invalidate()
    assert r.block().startswith("Kanban: 2 offen")    # Kanban-Ereignis: sofort neu


# ---- Werkzeug und Schalter ---- #
def _names(tools):
    return [delta_tools.tool_name(t) for t in tools]


def test_werkzeug_in_der_liste_und_schalter_aus(monkeypatch):
    monkeypatch.delenv(kanban_read.FLAG, raising=False)
    assert "kanban_search" in _names(delta_tools.make_tools({}, kanban=True))      # Positivkontrolle
    assert "kanban_search" not in _names(delta_tools.make_tools({}, kanban=False))  # Kanban aus
    monkeypatch.setenv(kanban_read.FLAG, "0")
    names = _names(delta_tools.make_tools({}, kanban=True))
    assert "kanban_search" not in names and "task_propose" in names


def test_werkzeug_ruft_suche():
    holder: dict = {}
    tool = next(t for t in delta_tools.make_tools(holder, kanban=True) if delta_tools.tool_name(t) == "kanban_search")
    seen = []
    holder["agent"] = SimpleNamespace(operator_kanban_search=lambda q, **kw: seen.append((q, kw)) or "ok")
    fn = getattr(tool, "_func", None) or tool
    assert asyncio.run(fn(query="Brave")) == "ok"
    assert seen == [("Brave", {"state": None, "agent": None, "nr": None, "kind": "alle", "limit": 5})]
    asyncio.run(fn(nr=3, state="wartet", agent="Timo", kind="karte", limit=99))
    assert seen[-1] == (None, {"state": "wartet", "agent": "Timo", "nr": 3, "kind": "karte", "limit": 15})


def test_schema_kurz():
    """Schema je Turn (Messung 06.11.: vorher ~1565 Zeichen): Beschreibung höchstens ~500 Zeichen."""
    import json

    from livekit.agents.llm import utils

    tool = next(t for t in delta_tools.make_tools({}, kanban=True) if delta_tools.tool_name(t) == "kanban_search")
    schema = utils.build_legacy_openai_schema(tool, internally_tagged=True)
    assert len(schema["description"]) <= 300 and "Was macht Timo?" in schema["description"]
    assert len(json.dumps(schema, ensure_ascii=False)) < 1000


def test_relay_block_in_instruktionen_ohne_titel_und_gast_sofort():
    """relay.set_kanban_context + kanban_changed: Zähler still in Deltas Instruktionen, keine Titel; kommt
    ein Gast (Worker: participant_connected -> kanban_changed), steht sofort die Warnung da."""
    from unittest.mock import AsyncMock, MagicMock

    from agent import decisions as dm
    from agent.relay import DEFAULT_PERSONA, RelayAgent, build_relay_handlers

    _board()
    guest = [False]
    r = kanban_read.KanbanRead(store=ks, account=lambda: ACC, guest=lambda: guest[0], room=ROOM)

    class _Agent(RelayAgent):
        chat_ctx = None

    async def go():
        session = MagicMock()
        session.agent_state, session.user_state = "listening", "listening"
        agent = _Agent(instructions=DEFAULT_PERSONA, speakers=None)
        agent.update_instructions = AsyncMock()
        h = build_relay_handlers(session, agent, clock=lambda: 1000.0, status_interval_s=0.0,
                                 activity_interval=0.0)
        b = dm.Board()
        h.set_decisions(lambda: [])
        h.set_decision_board(lambda: b.ordered())
        h.set_kanban_context(r.block)
        await r.refresh()   # Worker: Zähler im Thread laden (block liest auf der Schleife nie selbst)
        await h.on_agent_presence(True, "Claude")
        full = agent.update_instructions.await_args.args[0]
        guest[0] = True
        r.invalidate()
        await h.kanban_changed()
        return session, full, agent.update_instructions.await_args.args[0]

    session, full, guarded = asyncio.run(go())
    assert "Kanban: 1 offen, 0 in Arbeit, 1 warten auf dich" in full                   # Positivkontrolle
    assert "voicehook CLI" not in full and "Brave" not in full and "Blau oder Grün" not in full
    assert "keine Karteninhalte nennen" in guarded
    session.generate_reply.assert_not_called()                                         # still


def test_zusatzlaenge_typischer_fall(capsys):
    """Messung: typisches Board (8 offene/laufende Karten, 2 Konto-Entscheidungen) -> Zusatzlänge im Prompt."""
    for i in range(8):
        c = ks.create_card(ACC, f"voicehook Bereich {i}: dev-{i % 3 + 1} baut Teil {i} der neuen Funktion.",
                           actor=OWNER, assignee={"key": f"dev-{i % 3 + 1}", "label": f"dev-{i % 3 + 1}", "kind": "agent"})
        if i < 3:
            ks.transition(ACC, c["nr"], {"type": "pick"},
                          ks.Actor("agent", f"dev-{i % 3 + 1}", f"dev-{i % 3 + 1}", "cli", owner_agent=True))
    for i in range(2):
        ks.on_decision(ACC, "room-alt", {"id": f"t{i}", "number": i + 1, "op": "op", "agent": "dev-1",
                                         "question": f"Soll Release {i} heute raus?", "options": ["Ja", "Nein"],
                                         "created": float(i), "state": "open"}, "created", owner_agent=True)
    text = _reader().block()
    with capsys.disabled():
        print(f"\n[kanban_read] Zusatzlänge typischer Fall: {len(text)} Zeichen")
    assert len(text) <= kanban_read.BLOCK_MAX


# ---- verwaiste Karten und Ereignisschleife (Prod 09.12.: 1535 von 1947 Karten verwaist, _all 277–394 ms) ---- #
def _orphan_board():
    """Eine laufende Karte (Zuständiger lebt), eine verwaiste (Zuständiger seit stale_s() ohne Lebenszeichen)."""
    ks.seen(ACC, "dev-2", "dev-2", "agent", ROOM, at=0.0, owner_agent=True)
    ks.seen(ACC, "timo", "Timo", "agent", ROOM, at=0.0, owner_agent=True)
    a = ks.create_card(ACC, "Verwaiste Aufgabe: Rechnung Süd prüfen.", actor=OWNER, assignee=DEV2_WHO)
    ks.transition(ACC, a["nr"], {"type": "pick"}, DEV2, now=0.0)
    b = ks.create_card(ACC, "Laufende Aufgabe: Brave-Suche einbauen.", actor=OWNER, assignee=TIMO_WHO)
    ks.transition(ACC, b["nr"], {"type": "pick"}, ks.Actor("agent", "timo", "Timo", "cli", owner_agent=True),
                  now=0.0)
    later = ks.stale_s() + 10.0
    ks.seen(ACC, "timo", "Timo", "agent", ROOM, at=later, owner_agent=True)   # Timo lebt, dev-2 nicht
    assert ks.orphan_check(ACC, now=later) == [{"nr": a["nr"], "event": "orphaned"}]   # Positivkontrolle
    return a, b


def test_verwaiste_nicht_im_delta_kontext_zaehlzeile_da():
    a, b = _orphan_board()
    text = _reader().block()
    assert text.startswith("Kanban: 0 offen, 1 in Arbeit, 0 warten auf dich")   # nur die laufende Karte
    assert "1 verwaiste Karte ausgeblendet" in text and len(text) <= kanban_read.BLOCK_MAX
    en = _reader(en=True).block()
    assert "1 in progress" in en and "1 orphaned card hidden" in en
    # Suche: Standard ohne verwaiste, mit Zählzeile; auf Anfrage (state alle bzw. Suchwort) sichtbar
    r = _reader()
    hit = r.search()
    assert f"Nr {b['nr']}" in hit and f"Nr {a['nr']}" not in hit and "1 verwaiste Karte ausgeblendet" in hit
    assert "Rechnung" not in r.search("Rechnung") and "1 verwaiste Karte ausgeblendet" in r.search("Rechnung")
    shown = r.search(state="alle")
    assert f"Nr {a['nr']}" in shown and "verwaist" in shown and "ausgeblendet" not in shown
    asked = r.search("verwaiste")
    assert f"Nr {a['nr']}" in asked and f"Nr {b['nr']}" not in asked
    assert "Rechnung Süd" in r.search(nr=a["nr"])                              # Detail bleibt


class _ThreadSpy:
    """kanban_store-Stellvertreter: merkt, auf welchem Thread jeder Store-Aufruf lief."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def __getattr__(self, name):
        import threading

        fn = getattr(ks, name)
        if not callable(fn):
            return fn

        def wrap(*a, **kw):
            self.calls.append((name, threading.get_ident()))
            return fn(*a, **kw)
        return wrap


def test_block_und_suche_blockieren_die_schleife_nicht():
    """block() mit laufender Schleife liest den Store nie auf dem Schleifen-Thread (Zähler aus refresh im
    Thread); asearch läuft im Thread. Kein Wanduhr-Grenzwert: geprüft wird der Thread jedes Store-Aufrufs."""
    import threading

    _board()
    spy = _ThreadSpy()
    r = kanban_read.KanbanRead(store=spy, account=lambda: ACC, guest=lambda: False, room=ROOM)

    async def go():
        loop_tid = threading.get_ident()
        first = r.block()                    # noch nichts geladen: leer, Nachladen angestoßen
        await r.refresh()
        second = r.block()
        r.invalidate()
        third = r.block()                    # veraltet: alter Stand, Nachladen im Thread
        found = await r.asearch("Brave")
        await asyncio.sleep(0)
        return loop_tid, first, second, third, found

    loop_tid, first, second, third, found = asyncio.run(go())
    assert spy.calls, "Positivkontrolle: Store wurde gelesen"
    on_loop = [n for n, tid in spy.calls if tid == loop_tid]
    assert on_loop == [], on_loop
    assert first == ""
    assert second.startswith("Kanban: 1 offen, 0 in Arbeit, 1 warten auf dich") and third == second
    assert "Brave" in found


def test_werkzeug_wartet_auf_asearch():
    holder: dict = {}
    tool = next(t for t in delta_tools.make_tools(holder, kanban=True) if delta_tools.tool_name(t) == "kanban_search")

    async def asearch(q, **kw):
        return f"async {q}"
    holder["agent"] = SimpleNamespace(operator_kanban_search=asearch)
    fn = getattr(tool, "_func", None) or tool
    assert asyncio.run(fn(query="Brave")) == "async Brave"


# ---- Review zu #1147 ---- #
def test_zaehlzeile_zaehlt_nur_passende_verwaiste():
    """(1) Ausgeblendet zählt nur verwaiste Karten, die die Suche ohne den Filter getroffen hätte."""
    a, b = _orphan_board()
    r = _reader()
    brave = r.search("Brave")
    assert f"Nr {b['nr']}" in brave and "ausgeblendet" not in brave        # verwaiste Karte passt nicht
    assert "1 verwaiste Karte ausgeblendet" in r.search("Rechnung")         # Positivkontrolle: passt
    assert "ausgeblendet" not in r.search(agent="Timo")                     # anderer Agent: nicht gezählt


def test_refresh_mit_neuem_stand_schiebt_kontext_nach():
    """(2) Änderung aus einem anderen Prozess (kein subscribe-Ereignis): der nächste refresh merkt den neuen
    Stand und ruft on_change (Worker: kanban_changed); unveränderter Stand ruft nicht."""
    _board()
    t = [0.0]
    pushes = []

    async def changed():
        pushes.append(1)
    r = kanban_read.KanbanRead(store=ks, account=lambda: ACC, guest=lambda: False, room=ROOM,
                               clock=lambda: t[0], on_change=changed)

    async def go():
        await r.refresh()
        n1 = len(pushes)
        await r.refresh()                                   # gleicher Stand
        n2 = len(pushes)
        ks.create_card(ACC, "Neue Karte aus dem Server-Prozess.", actor=OWNER)   # ohne invalidate
        t[0] += kanban_read.CACHE_S + 1
        r.block()                                           # veraltet -> Nachladen im Thread
        await r._task
        return n1, n2, len(pushes), r.block()

    n1, n2, n3, text = asyncio.run(go())
    assert (n1, n2, n3) == (1, 1, 2)
    assert text.startswith("Kanban: 2 offen,")


def test_kaltstart_bind_laedt_sofort_und_schiebt_nach():
    """(3) Konto gebunden: bind() lädt sofort im Thread und ruft danach on_change, ohne Wartezeit."""
    _board()
    pushes = []
    r = kanban_read.KanbanRead(store=ks, account=lambda: ACC, guest=lambda: False, room=ROOM,
                               on_change=lambda: pushes.append(1))

    async def go():
        before = r.block()
        task = r.bind()
        await task
        return before, r.block()

    before, after = asyncio.run(go())
    assert before == "" and after.startswith("Kanban: 1 offen,") and pushes == [1]


def test_aelterer_refresh_ueberschreibt_neueren_nicht():
    """(4) Zwei refresh-Läufe: der zuerst gestartete endet zuletzt; nur der neueste Stand gilt."""
    import threading

    gate = threading.Event()
    calls = []

    class _Store:
        def list_cards(self, acc, who, scope):
            calls.append(1)
            if len(calls) == 1:                 # erster Lauf: alter Stand, hängt bis gate
                gate.wait(5)
                return [{"nr": 1, "state": "beauftragt", "marks": []}]
            return [{"nr": 1, "state": "beauftragt", "marks": []}, {"nr": 2, "state": "beauftragt", "marks": []}]

        def open_decisions(self, acc):
            return []

    r = kanban_read.KanbanRead(store=_Store(), account=lambda: ACC, guest=lambda: False, room=ROOM)

    async def go():
        old = asyncio.get_running_loop().create_task(r.refresh())
        while not calls:
            await asyncio.sleep(0.01)
        await r.refresh()                       # neuerer Lauf, fertig zuerst
        gate.set()
        await old
        return r.block()

    assert asyncio.run(go()).startswith("Kanban: 2 offen,")


def test_ereignis_waehrend_wartezeit_genau_ein_push():
    """(2a) Kanban-Ereignis: worker._kb_read_changed ruft invalidate, _go nach 0,5 s refresh(notify=False) +
    kanban_changed. Baut in der Wartezeit eine Instruktion block(), lädt das im Thread nach, darf aber
    nicht selbst schieben: genau ein Push je Ereignis."""
    _board()
    pushes = []
    r = kanban_read.KanbanRead(store=ks, account=lambda: ACC, guest=lambda: False, room=ROOM,
                               clock=lambda: 0.0, on_change=lambda: pushes.append("refresh"))

    async def go():
        await r.refresh()                                   # Anfangsstand (Kaltstart-Push)
        pushes.clear()
        ks.create_card(ACC, "Neue Karte während der Wartezeit.", actor=OWNER)
        r.invalidate()                                      # worker._kb_read_changed
        r.block()                                           # Instruktion in der Wartezeit -> Nachladen
        await r._task
        await r.refresh(notify=False)                       # worker _go
        pushes.append("kanban_changed")                     # worker _go: handlers.kanban_changed()
        return r.block()

    text = asyncio.run(go())
    assert pushes == ["kanban_changed"]
    assert text.startswith("Kanban: 2 offen,")
