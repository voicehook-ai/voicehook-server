"""Der einzige Agent im Call bekommt jeden fertigen Satz (Befund 07.12., Raum ivory-quiet-cobalt-S5DD):
Logik aus solo_wake.py. Die Verdrahtung im Worker prüft test_solo_wake_worker.py."""
from types import SimpleNamespace

from agent import solo_wake
from agent.solo_wake import MAX_S, SETTLE_S, WAIT_REPLY_S, SoloWake


def _p(ident, agent=True, owner=True):
    return SimpleNamespace(identity=ident, agent=agent, owner=owner)


def _sole(ps):
    return solo_wake.sole_owner_agent(ps, lambda p: p.agent, lambda p: p.owner)


def test_schalter_standard_an_seit_08_12(monkeypatch):
    """Produktentscheidung 08.12.: „dass die Sachen, die ich sage, an Claude weitergegeben werden, in jedem Fall“."""
    monkeypatch.delenv(solo_wake.FLAG_ENV, raising=False)
    assert solo_wake.flag_on() is True
    for aus in ("0", "false", "off", "no", " OFF "):
        monkeypatch.setenv(solo_wake.FLAG_ENV, aus)
        assert solo_wake.flag_on() is False
    monkeypatch.setenv(solo_wake.FLAG_ENV, "1")
    assert solo_wake.flag_on() is True


def test_genau_ein_eigener_agent_gaeste_zaehlen_nie():
    assert _sole([_p("mensch", agent=False), _p("a1")]) == "a1"
    assert _sole([_p("a1"), _p("gast", owner=False)]) == "a1"      # Gast daneben ändert nichts
    assert _sole([_p("gast", owner=False)]) is None                 # ein Gast ist nie "der eine Agent"
    assert _sole([_p("a1"), _p("a2")]) is None                      # zwei eigene: Delta entscheidet weiter
    assert _sole([_p("mensch", agent=False)]) is None


def _begin(w, now=100.0, routes=3, dropped=5, **kw):
    return w.begin(turn_id="t1", text="Find das raus.", ident="a1", routes=routes, dropped=dropped, now=now, **kw)


def test_delta_schweigt_ereignis_nach_der_wartezeit_mit_nichts_gesagt():
    w = SoloWake()
    assert _begin(w) is None
    assert w.take(routes=3, dropped=5, now=100.0 + WAIT_REPLY_S - 0.1) is None      # noch nicht fällig
    res = w.take(routes=3, dropped=5, now=100.0 + WAIT_REPLY_S)
    assert res["ident"] == "a1" and res["text"] == "Find das raus."
    assert res["delta_spoke"] is False and res["delta_said"] == "" and res["delta_dropped"] == 0
    assert w.pending is False and w.sent == 1


def test_delta_antwortet_ereignis_erst_nach_dem_ton_mit_dem_gesagten():
    w = SoloWake()
    _begin(w)
    w.agent_state(speaking=True, now=101.0)
    assert w.take(routes=3, dropped=5, now=100.0 + WAIT_REPLY_S + 3) is None        # Delta spricht noch
    w.agent_state(speaking=False, now=109.0)
    w.spoken("Das  prüfe ich\ngerade.", now=109.2)                                   # Verlaufseintrag kommt danach
    assert w.take(routes=3, dropped=5, now=109.3) is None
    res = w.take(routes=3, dropped=5, now=109.2 + SETTLE_S)
    assert res["delta_spoke"] is True and res["delta_said"] == "Das prüfe ich gerade."


def test_verworfene_saetze_von_delta_werden_gezaehlt():
    """Live 07.12.: elf Sätze von Delta verworfen, der Agent erfuhr nichts. Jetzt steht die Zahl am Ereignis."""
    w = SoloWake()
    _begin(w, dropped=5)
    res = w.take(routes=3, dropped=7, now=100.0 + WAIT_REPLY_S)
    assert res["delta_dropped"] == 2 and res["delta_spoke"] is False


def test_hat_delta_selbst_weitergereicht_kommt_kein_zweites_ereignis():
    w = SoloWake()
    _begin(w, routes=3)
    assert w.take(routes=4, dropped=5, now=100.0 + WAIT_REPLY_S) is None
    assert w.pending is False and w.sent == 0 and w.skipped_routed == 1


def test_obergrenze_auch_wenn_delta_lange_spricht():
    w = SoloWake()
    _begin(w)
    w.agent_state(speaking=True, now=101.0)
    assert w.due_in(100.0 + MAX_S - 1) == 1.0
    res = w.take(routes=3, dropped=5, now=100.0 + MAX_S)
    assert res is not None and res["waited_s"] == MAX_S


def test_neuer_turn_waehrend_einer_offen_ist_der_alte_geht_zuerst_raus_nie_verloren():
    w = SoloWake()
    _begin(w)
    old = w.begin(turn_id="t2", text="Und frag ihn, wie er darauf kommt.", ident="a1", routes=3, dropped=5, now=101.0)
    assert old is not None and old["id"] == "t1" and old["text"] == "Find das raus."
    assert w.pending is True
    res = w.take(routes=3, dropped=5, now=101.0 + WAIT_REPLY_S)
    assert res["id"] == "t2"


def test_kein_filter_auch_ein_kurzer_satz_geht_raus():
    """Ilka: ausdrücklich keine Wortliste, keine stille Auswahl nach Inhalt."""
    for text in ("Ja.", "Mhm.", "Okay."):
        w = SoloWake()
        w.begin(turn_id="t", text=text, ident="a1", routes=0, dropped=0, now=0.0)
        assert w.take(routes=0, dropped=0, now=WAIT_REPLY_S)["text"] == text


def test_ereignis_weckt_wie_eine_weitergabe_und_sagt_dass_es_keine_war():
    res = {"id": "t1", "ident": "a1", "text": "Find das raus.", "speaker_owner": True,
           "delta_said": "Das prüfe ich.", "delta_spoke": True, "delta_dropped": 2, "waited_s": 3.0}
    out = solo_wake.payload(res, "Ilka", en=False)
    assert out["role"] == "user" and out["final"] is True and out["routed_by_delta"] is True
    assert out["addressed_ids"] == ["a1"] and out["wake"] == {"scope": "agents", "ids": ["a1"], "helper": ""}
    assert out["speaker_owner"] is True
    assert out["solo_wake"] == {"turn": "t1", "delta_spoke": True, "delta_said": "Das prüfe ich.",
                                "delta_dropped": 2, "own_says": 0}
    assert out["text"].startswith("Find das raus.\n[voicehook: Du bist der eigene Haupt-Agent")
    assert "„Das prüfe ich.“" in out["text"] and "2 Satz/Sätze von Delta wurden" in out["text"]
    assert "why" not in out["delta_route"]                       # kein erfundener Grund
    en = solo_wake.payload({**res, "delta_said": "", "delta_spoke": False, "delta_dropped": 0}, "Ilka", en=True)
    assert "Delta said nothing aloud." in en["text"] and "discarded" not in en["text"]


def test_positivkontrolle_bridge_und_datenkanal_verstehen_das_ereignis_als_wecken():
    """Die Empfänger-Seite, wie sie heute live ist: Bridge/MCP machen daraus ein Nutzer-Ereignis mit
    routed_by_delta, die Datenkanal-Weiche weckt genau den einen Agenten und keinen anderen."""
    from agent import addressing, bridge

    res = {"id": "t1", "ident": "a1", "text": "Find das raus.", "speaker_owner": True, "delta_said": "",
           "delta_spoke": False, "delta_dropped": 1, "waited_s": 5.0}
    p = solo_wake.payload(res, "Ilka", en=False)
    ev = bridge.user_turn_event(p)
    assert ev["type"] == "user" and ev["routed_by_delta"] is True and ev["speaker_owner"] is True
    assert ev["text"].startswith("Find das raus.\n[voicehook: Du bist der eigene Haupt-Agent")   # Hinweis kommt an
    assert addressing.wakes_data_channel(p, "a1") is True and addressing.wakes_data_channel(p, "a2") is False


def test_eigene_say_des_agenten_ist_keine_antwort_von_delta():
    """Review #1063: sonst steht im Ereignis "Delta hat schon geantwortet: <eigene say>" und der Agent
    schweigt zu Unrecht."""
    w = SoloWake()
    _begin(w)
    w.agent_state(speaking=True, now=101.0)
    w.agent_state(speaking=False, now=104.0)
    w.spoken("Ich schaue in den Deploy.", now=104.1, own_say=True)
    res = w.take(routes=3, dropped=5, now=104.1 + SETTLE_S)
    assert res["delta_spoke"] is False and res["delta_said"] == "" and res["own_says"] == 1
    out = solo_wake.payload(res, "Ilka", en=False)
    assert "Delta hat darauf nichts gesagt." in out["text"] and "Ich schaue in den Deploy." not in out["text"]
    assert out["solo_wake"]["delta_spoke"] is False and out["solo_wake"]["own_says"] == 1



# ---- Haupt-Agent bei mehreren eigenen Agenten (Produktentscheidung 08.12.) ---------------------------------------------------- #
class _P:
    def __init__(self, identity, agent=True, owner=True):  # noqa: ANN001
        self.identity, self.agent, self.owner = identity, agent, owner


def _main(ps, spoke=None, now=1000.0):  # noqa: ANN001, ANN202
    return solo_wake.main_owner_agent(ps, lambda p: p.agent, lambda p: p.owner, spoke_at=spoke, now=now)


def test_ein_eigener_agent_ist_immer_der_haupt_agent():
    assert _main([_P("a"), _P("gast", owner=False), _P("mensch", agent=False)]) == "a"


def test_mehrere_eigene_der_zuletzt_sprechende_in_fuenf_minuten():
    ps = [_P("a"), _P("b"), _P("gast", owner=False)]
    assert _main(ps, {"a": 900.0, "b": 950.0, "gast": 999.0}) == "b"            # Gast zählt nie
    assert _main(ps, {"a": 900.0}) == "a"
    # Produktentscheidung 09.12. „Es darf nichts liegen bleiben“: zu lange her oder nie aktiv heißt nicht mehr niemand
    assert _main(ps, {"a": 1000.0 - solo_wake.TALKING_S - 1}) == "a"              # zuletzt aktiv überhaupt
    assert _main(ps, {}) == "a" and _main(ps, None) == "a"                         # keiner aktiv: der erste
    assert _main(ps, {"a": 999.0}, now=None) == "a"


def test_nur_gaeste_main_owner_agent_nie_pick_main_schon():
    """main_owner_agent wählt nur eigene; dass ohne eigenen ein Gast den Satz bekommt, entscheidet pick_main."""
    ps = [_P("g1", owner=False), _P("g2", owner=False)]
    assert _main(ps, {"g1": 999.0}) is None
    assert solo_wake.pick_main(ps, lambda p: p.agent, lambda p: p.owner, allow_guest=True, spoke_at={"g1": 999.0},
                               now=1000.0) == ("g1", "gast")
    # Auflage #1133: Raum MIT Inhaber-Konto -> Gast nie ohne Namen
    assert solo_wake.pick_main(ps, lambda p: p.agent, lambda p: p.owner, spoke_at={"g1": 999.0}, now=1000.0) \
        == (None, "kein_eigener_agent")


# ---- Auflagen Ilka #1128 ------------------------------------------------------------------------------------------ #
def test_ausgeblendeter_hausmeister_ist_nie_zweiter_eigener_agent():
    """Belegt: Claude plus ausgeblendeter Hausmeister (vh.owner_agent=1, vh.caretaker=hidden) galt als zwei eigene
    Agenten; ohne say in 5 Min wurde niemand geweckt. Mit is_visible_operator ist Claude der eine."""
    from types import SimpleNamespace

    from agent import worker

    claude = SimpleNamespace(identity="claude-1", attributes={"vh.role": "agent", "vh.owner_agent": "1"})
    haus = SimpleNamespace(identity="haus-1", attributes={"vh.role": "agent", "vh.owner_agent": "1",
                                                          "vh.caretaker": "hidden"})
    own = lambda p: p.attributes.get("vh.owner_agent") == "1"  # noqa: E731
    assert solo_wake.main_owner_agent([claude, haus], worker.is_visible_operator, own) == "claude-1"
    assert solo_wake.main_owner_agent([claude, haus], worker.is_operator_agent, own) == "claude-1"   # erster


def test_worker_nutzt_sichtbare_agenten_und_aktivitaet():
    import inspect

    from agent import worker

    src = inspect.getsource(worker)
    a = src.index("def _solo_begin(")
    body = src[a:src.index("def _address_fields(", a)]
    assert "parts, is_visible_operator, is_own" in body and 'work_at=getattr(agent, "op_work_at", None)' in body
    assert "grund=%s" in body


def test_arbeit_zaehlt_wie_eine_say():
    ps = [_P("a"), _P("b")]
    assert solo_wake.main_owner_agent(ps, lambda p: p.agent, lambda p: p.owner, spoke_at={"a": 900.0},
                                      work_at={"b": 990.0}, now=1000.0) == "b"


def test_mitlesen_entscheidet_vor_der_letzten_aktivitaet():
    """Alte Sitzung nach Neu-Beitritt: sprach zuletzt, liest aber nicht mehr; die neue liest."""
    ps = [_P("claude-alt"), _P("claude-neu")]
    pick = solo_wake.main_owner_agent(ps, lambda p: p.agent, lambda p: p.owner, spoke_at={"claude-alt": 999.0},
                                      now=1000.0, listening=lambda i: i == "claude-neu")
    assert pick == "claude-neu"
    boom = solo_wake.main_owner_agent(ps, lambda p: p.agent, lambda p: p.owner, spoke_at={"claude-alt": 999.0},
                                      now=1000.0, listening=lambda i: 1 / 0)
    assert boom == "claude-alt"                                       # Fehler im Mitlesen: wie ohne


def test_inhaber_agent_und_anrufer_wer_zuletzt_sprach():
    """Angesagt: eigener Agent und Anrufer-Agent im selben Raum -> wer zuletzt aktiv war, ist Haupt-Agent."""
    ps = [_P("eigen"), _P("anrufer")]
    f = lambda **kw: solo_wake.main_owner_agent(ps, lambda p: p.agent, lambda p: p.owner, now=1000.0, **kw)  # noqa: E731
    assert f(spoke_at={"eigen": 950.0, "anrufer": 990.0}) == "anrufer"
    assert f(spoke_at={"eigen": 995.0, "anrufer": 990.0}) == "eigen"


def test_hinweistext_sagt_nicht_mehr_einziger_agent():
    t = solo_wake.note(False, said="", dropped=0)
    assert "einzige" not in t and "Haupt-Agent" in t
    assert "only agent" not in solo_wake.note(True, said="", dropped=0)


# ---- Produktentscheidung 09.12. (solid-prime-ivory-6BB8): kein Satz ohne Namen bleibt liegen ----------------------------------- #
class _Teil:
    def __init__(self, ident, agent=True, owner=False, hidden=False):
        self.identity, self.agent, self.owner, self.hidden = ident, agent, owner, hidden


def _vis(p):  # noqa: ANN001, ANN202
    return p.agent and not p.hidden


def test_repro_sechs_gaeste_ohne_schluessel_satz_geht_trotzdem_raus():
    """Repro Live 09.12.: 6 Agenten im Call, keiner mit Konto-Schlüssel (eigen=False). Vorher: main_owner_agent
    -> None, der Worker brach still ab, 5 Sätze ohne Namen blieben liegen. Jetzt geht der Satz an einen Agenten."""
    ps = [_Teil(f"agent-{i}") for i in range(6)] + [_Teil("inhaber", agent=False)]
    assert solo_wake.main_owner_agent(ps, _vis, lambda p: p.owner) is None          # alter Weg: niemand
    ident, why = solo_wake.pick_main(ps, _vis, lambda p: p.owner, allow_guest=True, spoke_at={"agent-3": 990.0},
                                     now=1000.0)
    assert (ident, why) == ("agent-3", "gast")


def test_eigener_agent_hat_vorrang_vor_gaesten():
    ps = [_Teil("gast", owner=False), _Teil("claude", owner=True)]
    assert solo_wake.pick_main(ps, _vis, lambda p: p.owner, spoke_at={"gast": 999.0}, now=1000.0) == ("claude", "eigen")


def test_mehrere_eigene_keiner_gerade_aktiv_trotzdem_einer():
    """Vorher None (Satz lag), jetzt der zuletzt aktive, sonst der erste."""
    ps = [_Teil("a", owner=True), _Teil("b", owner=True)]
    assert solo_wake.main_owner_agent(ps, _vis, lambda p: p.owner, spoke_at={"a": 10.0, "b": 20.0}, now=5000.0) == "b"
    assert solo_wake.main_owner_agent(ps, _vis, lambda p: p.owner, now=5000.0) == "a"


def test_hausmeister_und_menschen_nie_kein_agent_sichtbar():
    ps = [_Teil("haus", hidden=True), _Teil("inhaber", agent=False)]
    assert solo_wake.pick_main(ps, _vis, lambda p: True, allow_guest=True) == (None, "kein_agent")


def test_worker_nutzt_pick_main_und_bricht_nie_still_ab():
    import inspect

    from agent import worker

    src = inspect.getsource(worker)
    a = src.index("def _solo_begin(")
    body = src[a:src.index("def _address_fields(", a)]
    assert "_solo_wake.pick_main(" in body and "grund=%s" in body and "grund=anrede_unbekannt" in body
    assert "main_owner_agent(" not in body


def test_raum_mit_inhaber_gast_nie_ohne_namen():
    """Auflage #1133: in Räumen mit Konto bekommt ein fremder Agent ohne Schlüssel keinen Satz ohne Namen."""
    ps = [_Teil("fremd", owner=False), _Teil("inhaber", agent=False)]
    assert solo_wake.pick_main(ps, _vis, lambda p: p.owner, spoke_at={"fremd": 999.0}, now=1000.0) \
        == (None, "kein_eigener_agent")


# ---- D8 Abnahme 10.12.: Weitergabe doppelt. Delta reichte 35 ms VOR dem Turn-Ende weiter, solo_wake sah die Route
# im Zähler-Stand beim Vormerken als "alt" an und sandte denselben Turn ein zweites Mal. Jetzt je Turn und Ziel. ---- #
def _begin_seq(w, routed=(), seqs=(7, 8)):
    return w.begin(turn_id="t1", text="Find das raus.", ident="a1", routes=3, dropped=5, now=100.0, seqs=seqs,
                   routed=routed)


def test_d8_route_vor_begin_kein_zweites_ereignis():
    """Repro D8: Route ok=True lief im Turn (Nummer 8), bevor der Turn vorgemerkt wurde. Zähler gleich, trotzdem aus."""
    w = SoloWake()
    _begin_seq(w)
    assert w.take(routes=3, dropped=5, now=100.0 + WAIT_REPLY_S, routed={(8, "a1", False)}) is None
    assert w.sent == 0 and w.skipped_routed == 1 and w.last_routed is True


def test_d8_route_nach_begin_kein_zweites_ereignis():
    w = SoloWake()
    _begin_seq(w)
    assert w.take(routes=4, dropped=5, now=100.0 + WAIT_REPLY_S, routed={(7, "a1", False)}) is None
    assert w.sent == 0 and w.skipped_routed == 1


def test_d8_route_ok_false_oder_verworfen_solo_wake_sendet():
    """Kein note_route bei ok=False/verworfen: der echte Fall bleibt sichtbar, der Agent bekommt den Satz."""
    w = SoloWake()
    _begin_seq(w)
    res = w.take(routes=3, dropped=5, now=100.0 + WAIT_REPLY_S, routed=set())
    assert res is not None and res["text"] == "Find das raus." and w.sent == 1 and w.last_routed is False


def test_d8_keine_route_sendet_erst_nach_der_wartezeit():
    w = SoloWake()
    _begin_seq(w)
    assert w.take(routes=3, dropped=5, now=100.0 + WAIT_REPLY_S - 0.1, routed=set()) is None
    assert w.take(routes=3, dropped=5, now=100.0 + WAIT_REPLY_S, routed=set()) is not None


def test_d8_route_eines_anderen_turns_zaehlt_nicht():
    """Route des vorigen (6) oder nächsten Turns (9) deckt diesen nicht; ein Zähler hätte 9 mitgezählt."""
    w = SoloWake()
    _begin_seq(w)
    assert w.take(routes=4, dropped=5, now=100.0 + WAIT_REPLY_S, routed={(6, "a1", False), (9, "a1", False)})


def test_d8_echte_menge_statt_bereich():
    """Ilka #1168 (c): Nummer 8 war ein Takt-/Befehls-Final, nie im Puffer. Eine Route dafür deckt den Turn 7+9 nicht."""
    w = SoloWake()
    _begin_seq(w, seqs=(7, 9))
    assert w.take(routes=4, dropped=5, now=100.0 + WAIT_REPLY_S, routed={(8, "a1", False)}) is not None


def test_d8_route_an_helfer_oder_anderen_agenten_deckt_den_turn_nicht():
    """Ilka #1168 (b): nur eine Weitergabe an den Agenten, an den solo_wake senden würde, zählt."""
    for r in ((8, "a1", True), (8, "a2", False)):
        w = SoloWake()
        _begin_seq(w)
        assert w.take(routes=4, dropped=5, now=100.0 + WAIT_REPLY_S, routed={r}) is not None, r


def test_d8_note_route_merkt_turn_und_ziel_und_ist_begrenzt():
    a = SimpleNamespace(user_turn_seq=99)
    solo_wake.note_route(a, 8, "a1")
    solo_wake.note_route(a, 8, "a1", helper=True)
    assert a.route_ok_seqs == {(8, "a1", False), (8, "a1", True)}
    for i in range(9, 9 + solo_wake.ROUTE_SEQS_MAX + 5):
        solo_wake.note_route(a, i, "a1")
    assert len(a.route_ok_seqs) == solo_wake.ROUTE_SEQS_MAX and not any(x[0] == 8 for x in a.route_ok_seqs)


def test_d8_reply_seq_haelt_den_start_der_antwort_fest():
    """Blocker Ilka #1168: die Nummer kommt vom Start der Antwort, nicht vom neuesten Final."""
    import contextvars

    a = SimpleNamespace(user_turn_seq=1)

    def _antwort():
        solo_wake.mark_reply(a)
        a.user_turn_seq = 2          # erstes Final des nächsten Turns, während Delta noch antwortet
        return solo_wake.reply_seq(a)
    assert contextvars.copy_context().run(_antwort) == 1
    assert solo_wake.reply_seq(a) is None                        # ohne festgehaltenen Wert: keine, nie das neueste
    assert solo_wake.with_reply_seq(a, lambda: solo_wake.reply_seq(a)) == 2
    assert solo_wake.REPLY_SEQ.get() is None                     # with_reply_seq leckt nicht nach außen


# ---- Verdrahtung im echten relay.route_to: nur eine gelungene Weitergabe merkt (Turn beim Antwort-Start, Ziel) --- #
async def _ask(monkeypatch, fail: bool, to: str = "Claude", mark: bool = True):  # noqa: ANN202
    from agent import relay
    from agent.delta_tools import make_tools
    from agent.tests.test_delta_route import _relay, _talk
    from agent.tests.test_status_takt import CL

    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    agent, _h, _cl = await _relay(owner=True)
    if fail:
        agent._test_room.local_participant.publish_data.side_effect = RuntimeError("weg")
    agent.user_turn_seq = 8
    if mark:
        solo_wake.mark_reply(agent)    # Delta beginnt die Antwort auf Turn 8
    agent.user_turn_seq = 9            # das nächste Final kommt, bevor das Werkzeug läuft
    _talk(agent, (("user", "Prüf die Rechnungen."),))
    tools = {t.id: t for t in make_tools({"agent": agent})}
    await tools["ask_agent"](question="Prüf die Rechnungen.", to=to, why="Auftrag der Person")
    return agent, CL


def test_d8_relay_merkt_turn_vom_antwort_start_nur_bei_ok_true(monkeypatch):
    import asyncio

    ok, cl = asyncio.run(_ask(monkeypatch, fail=False))
    assert ok.route_ok_seqs == {(8, cl, False)} and ok.route_sent == 1
    bad, _cl = asyncio.run(_ask(monkeypatch, fail=True))
    assert not getattr(bad, "route_ok_seqs", None) and not getattr(bad, "route_sent", 0)


def test_d8_antwort_start_haelt_die_nummer_fest_quelltext():
    """Kopplung: livekit legt Antwort und Werkzeug-Tasks aus dem Task von on_user_turn_completed an (erben
    REPLY_SEQ); die Nach-Entscheidung des Delta-Stroms (generate_reply aus einem Timer) bekommt sie eigens."""
    import inspect

    from agent import relay, worker

    src = inspect.getsource(relay.RelayAgent.on_user_turn_completed)
    assert src.index("mark_reply(self)") < src.index("self._user_turn_completed(")
    w = inspect.getsource(worker)
    assert "redecide=lambda: _solo_wake.with_reply_seq(" in w
    r = inspect.getsource(relay)
    a = r.index("async def route_to(")
    body = r[a:r.index("agent.operator_route = route_to", a)]
    assert body.index("turn_seq = reply_seq(agent)") < body.index("await ")


def test_d8_relay_ohne_festgehaltene_nummer_merkt_nichts(monkeypatch, caplog):
    """Ilka #1168: generate_reply ohne with_reply_seq oder Vorab-Generierung. Kein Rückfall aufs neueste Final
    (das verlor Turn 2), die Route wird nicht gemerkt, solo_wake sendet: doppelt statt verloren, zählbar im Log."""
    import asyncio

    with caplog.at_level("INFO"):
        a, _cl = asyncio.run(_ask(monkeypatch, fail=False, mark=False))
    assert a.route_sent == 1 and not getattr(a, "route_ok_seqs", None) and a.route_ohne_turn == 1
    assert "[delta-route] turn nicht vermerkt ohne_turn=1 summe=1" in caplog.text
