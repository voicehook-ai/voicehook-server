"""Verdrahtung von solo_wake.py im Worker: der einzige eigene Agent im Call bekommt jeden fertigen Satz, den
Delta nicht selbst weiterreicht (Befund 07.12., Raum ivory-quiet-cobalt-S5DD; Schalter VOICEHOOK_SOLO_AGENT_WAKE)."""
from types import SimpleNamespace as N

import pytest

from agent import solo_wake
from agent.tests.test_worker import _entrypoint_transcripts, _frag_events

OWNER = {"vh.owner_agent": "1"}


@pytest.fixture
def _an(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_DELTA_HUB", "1")
    monkeypatch.setenv(solo_wake.FLAG_ENV, "1")
    monkeypatch.setattr(solo_wake, "WAIT_REPLY_S", 0.15)
    monkeypatch.setattr(solo_wake, "SETTLE_S", 0.1)


def _solo(out):
    return [m for m, d in out if d == ["claude-cli"] and "solo_wake" in m]


def _run(monkeypatch, *finals, extra=(), bot=OWNER, wait=0.5):
    out, _seen = _entrypoint_transcripts(monkeypatch, False, _frag_events(*finals) + list(extra) + [("_sleep", wait)],
                                         bot_attrs=bot)
    return out


def test_satz_ohne_namen_weckt_den_einen_agenten_delta_schweigt(_an, monkeypatch):
    out = _run(monkeypatch, "Find das raus.")
    plain = [m for m, d in out if d == ["claude-cli"] and "solo_wake" not in m]
    assert len(plain) == 1 and plain[0]["wake"]["scope"] == "none"          # der bisherige Turn, weckt nicht
    got = _solo(out)
    assert len(got) == 1
    m = got[0]
    assert m["routed_by_delta"] is True and m["wake"] == {"scope": "agents", "ids": ["claude-cli"], "helper": ""}
    assert m["text"].startswith("Find das raus.\n[voicehook: Du bist der eigene Haupt-Agent")
    assert m["solo_wake"]["delta_spoke"] is False and "Delta hat darauf nichts gesagt." in m["text"]


def test_schalter_aus_aendert_nichts(_an, monkeypatch):
    monkeypatch.setenv(solo_wake.FLAG_ENV, "0")   # seit 08.12. Standard an: abschalten nur ausdrücklich
    assert _solo(_run(monkeypatch, "Find das raus.")) == []


def test_ohne_schalter_ist_es_an(_an, monkeypatch):
    monkeypatch.delenv(solo_wake.FLAG_ENV)
    assert len(_solo(_run(monkeypatch, "Find das raus."))) == 1


def test_ohne_knotenpunkt_aendert_nichts(_an, monkeypatch):
    monkeypatch.delenv("VOICEHOOK_DELTA_HUB")
    assert _solo(_run(monkeypatch, "Find das raus.")) == []


def test_repro_09_12_agent_ohne_schluessel_bekommt_satz_ohne_namen(_an, monkeypatch):
    """Repro Live 09.12. (solid-prime-ivory-6BB8): Agenten ohne Konto-Schlüssel, Satz ohne Namen. Vorher kam
    nichts an (stiller Abbruch, 5 Sätze lagen). Inhaber: „Nichts, was ich sage, darf nicht an Claude gehen.“"""
    from agent.billing import db

    monkeypatch.setattr(db, "room_creator", lambda room: None)   # wie solid-prime: creator=none
    got = _solo(_run(monkeypatch, "Killt der Sicherheitsfilter wieder alles weg?", bot={}))
    assert len(got) == 1
    assert got[0]["routed_by_delta"] is True and got[0]["wake"]["ids"] == ["claude-cli"]
    assert got[0]["text"].startswith("Killt der Sicherheitsfilter wieder alles weg?")
    assert got[0]["addressed_to"][0].endswith(" (Gast)") and got[0]["solo_wake"]["gast"] is True   # Auflage


def test_beim_namen_genannt_kein_zweites_ereignis(_an, monkeypatch):
    out = _run(monkeypatch, "Claude, find das raus.")
    assert _solo(out) == []
    assert [m["wake"]["scope"] for m, d in out if d == ["claude-cli"]] == ["agents"]


def test_delta_antwortet_das_gesagte_steht_am_ereignis_und_es_kommt_erst_nach_dem_ton(_an, monkeypatch):
    extra = [("agent_state_changed", N(new_state="speaking", old_state="thinking")),
             ("_sleep", 0.4),                                                # länger als WAIT_REPLY_S: nichts
             ("agent_state_changed", N(new_state="listening", old_state="speaking")),
             ("conversation_item_added", N(item=N(role="assistant", text_content="Das prüfe ich gerade.")))]
    out = _run(monkeypatch, "Find das raus.", extra=extra)
    got = _solo(out)
    assert len(got) == 1
    assert got[0]["solo_wake"]["delta_spoke"] is True and got[0]["solo_wake"]["delta_said"] == "Das prüfe ich gerade."
    assert "„Das prüfe ich gerade.“" in got[0]["text"]


def _route(seq=None, to=None, fail=False, mark=True):
    """Echte Weitergabe über relay.route_to (operator_route), als liefe sie in Deltas Antwort auf Turn `seq`
    (solo_wake.REPLY_SEQ, wie von on_user_turn_completed gesetzt). fail: publish_data wirft (ok=False)."""
    import asyncio
    import contextvars

    def _go(session, room):
        a = session.start.call_args.kwargs["agent"]
        if fail:   # nur Deltas Weitergabe scheitert, danach sendet der Raum wieder
            pd = room.local_participant.publish_data

            def _pd(*_args, **_kw):
                pd.side_effect = None
                raise RuntimeError("weg")
            pd.side_effect = _pd

        def _start():
            if mark:
                solo_wake.REPLY_SEQ.set(a.user_turn_seq if seq is None else seq)
            return asyncio.get_running_loop().create_task(a.operator_route(to, "Find das raus.", "Auftrag", None))
        contextvars.copy_context().run(_start)
    return _go


def _sent_routes(out):
    return [m for m, d in out if d == ["claude-cli"] and "delta_route" in m and "solo_wake" not in m]


def test_hat_delta_selbst_weitergereicht_kommt_kein_zweites_ereignis(_an, monkeypatch, caplog):
    """Route nach dem Vormerken (nach dem Turn-Ende), echtes route_to."""
    with caplog.at_level("INFO"):
        out = _run(monkeypatch, "Find das raus.", extra=[("_call", _route()), ("_sleep", 0.05)])
    assert len(_sent_routes(out)) == 1 and _solo(out) == []
    assert "grund=delta_gab_weiter delta_route_dieser_turn=1 delta_gab_weiter_summe=1" in caplog.text


def test_d8_route_vor_dem_turn_ende_kein_zweites_ereignis(_an, monkeypatch):
    """Repro D8 (Abnahme 10.12., 13:55:35): [delta-route] ok=True 35 ms VOR dem Turn-Ende, danach sandte solo_wake
    nach 3,5 s denselben Turn noch einmal. Vorher 1 Ereignis, jetzt 0."""
    ev = (_frag_events("Find das raus.", end=False) + [("_call", _route()), ("_sleep", 0.05), ("_turn_end", None),
                                                       ("_sleep", 0.5)])
    out, _seen = _entrypoint_transcripts(monkeypatch, False, ev, bot_attrs=OWNER)
    assert len(_sent_routes(out)) == 1 and _solo(out) == []


def test_d8_route_ok_false_vor_dem_turn_ende_solo_wake_sendet(_an, monkeypatch, caplog):
    ev = (_frag_events("Find das raus.", end=False) + [("_call", _route(fail=True)), ("_sleep", 0.05),
                                                       ("_turn_end", None), ("_sleep", 0.5)])
    with caplog.at_level("INFO"):
        out, _seen = _entrypoint_transcripts(monkeypatch, False, ev, bot_attrs=OWNER)
    assert "[delta-route] an=agent eigen=True ok=False" in caplog.text
    assert len(_solo(out)) == 1
    assert "delta_route_dieser_turn=0 gesendet_summe=1 delta_gab_weiter_summe=0" in caplog.text


def test_d8_route_landet_nach_dem_ersten_final_des_naechsten_turns(_an, monkeypatch):
    """Blocker Ilka #1168: Turn 1 endet, das erste Final von Turn 2 kommt, DANN landet Deltas Route für Turn 1.
    Soll: Turn 1 nicht doppelt, Turn 2 kommt per solo_wake an (vorher: Turn 1 doppelt, Turn 2 verloren)."""
    ev = (_frag_events("Find das raus.") + [("_sleep", 0.02)]
          + _frag_events("Und dann den Bericht.", end=False)
          + [("_call", _route(seq=1)), ("_sleep", 0.05), ("_turn_end", None), ("_sleep", 0.6)])
    out, _seen = _entrypoint_transcripts(monkeypatch, False, ev, bot_attrs=OWNER)
    assert len(_sent_routes(out)) == 1
    assert [m["delta_route"]["question"] for m in _solo(out)] == ["Und dann den Bericht."]


def test_d8_route_ohne_festgehaltene_nummer_solo_wake_sendet(_an, monkeypatch, caplog):
    """Ilka #1168: Route aus einer Antwort ohne festgehaltene Nummer (generate_reply ohne with_reply_seq) wird nicht
    gemerkt; solo_wake sendet den Turn (doppelt statt verloren). Gegenprobe mit Nummer: gemerkt, nichts gesendet."""
    ev = (_frag_events("Find das raus.", end=False) + [("_call", _route(mark=False)), ("_sleep", 0.05),
                                                       ("_turn_end", None), ("_sleep", 0.5)])
    with caplog.at_level("INFO"):
        out, _seen = _entrypoint_transcripts(monkeypatch, False, ev, bot_attrs=OWNER)
    assert len(_sent_routes(out)) == 1 and len(_solo(out)) == 1
    assert "ohne_turn=1" in caplog.text


def test_d8_route_im_vorigen_turn_deckt_den_naechsten_nicht(_an, monkeypatch):
    """Zwei Turns, Delta reicht nur den ersten weiter: der zweite kommt per solo_wake an."""
    ev = (_frag_events("Find das raus.", end=False) + [("_call", _route()), ("_sleep", 0.05), ("_turn_end", None),
                                                       ("_sleep", 0.4)]
          + _frag_events("Und dann den Bericht.") + [("_sleep", 0.5)])
    out, _seen = _entrypoint_transcripts(monkeypatch, False, ev, bot_attrs=OWNER)
    assert [m["delta_route"]["question"] for m in _solo(out)] == ["Und dann den Bericht."]


def test_verworfene_saetze_von_delta_stehen_am_ereignis(_an, monkeypatch):
    def _dropped(session, _room):
        a = session.start.call_args.kwargs["agent"]
        a.reply_dropped_total = int(getattr(a, "reply_dropped_total", 0) or 0) + 2
    got = _solo(_run(monkeypatch, "Find das raus.", extra=[("_call", _dropped)]))
    assert len(got) == 1 and got[0]["solo_wake"]["delta_dropped"] == 2
    assert "2 Satz/Sätze von Delta wurden vor dem Sprechen verworfen." in got[0]["text"]


def test_zwei_saetze_nacheinander_beide_kommen_an(_an, monkeypatch):
    extra = _frag_events("Und frag ihn, wie er darauf kommt.")
    got = _solo(_run(monkeypatch, "Find das raus.", extra=extra))
    assert [m["solo_wake"]["turn"] for m in got] and len(got) == 2
    assert [m["delta_route"]["question"] for m in got] == ["Find das raus.", "Und frag ihn, wie er darauf kommt."]


def test_say_des_agenten_im_offenen_turn_zaehlt_nicht_als_deltas_antwort(_an, monkeypatch):
    """Review #1063, am Worker: der Verlaufseintrag einer say (role operator) darf delta_spoke nie wahr machen."""
    import agent.worker as w

    real = w.build_relay_handlers

    def _handlers(*a, **kw):
        h = real(*a, **kw)
        h.is_operator_speech = lambda _handle, text: text == "Ich schaue in den Deploy."
        return h
    monkeypatch.setattr(w, "build_relay_handlers", _handlers)
    extra = [("agent_state_changed", N(new_state="speaking", old_state="thinking")),
             ("agent_state_changed", N(new_state="listening", old_state="speaking")),
             ("conversation_item_added", N(item=N(role="assistant", text_content="Ich schaue in den Deploy.")))]
    got = _solo(_run(monkeypatch, "Find das raus.", extra=extra))
    assert len(got) == 1
    assert got[0]["solo_wake"]["delta_spoke"] is False and got[0]["solo_wake"]["own_says"] == 1
    assert "Delta hat darauf nichts gesagt." in got[0]["text"] and "Ich schaue in den Deploy." not in got[0]["text"]


def test_raum_mit_inhaber_konto_weckt_keinen_gast(_an, monkeypatch):
    """Auflage #1133: Raum mit Ersteller-Konto, nur ein Agent ohne Schlüssel -> kein Wecken."""
    from agent.billing import db

    monkeypatch.setattr(db, "room_creator", lambda room: "acc-inhaber")
    assert _solo(_run(monkeypatch, "Killt der Sicherheitsfilter wieder alles weg?", bot={})) == []


def test_inhaber_unbekannt_heisst_kein_gast(_an, monkeypatch):
    from agent.billing import db

    def boom(room):  # noqa: ANN001, ANN202
        raise RuntimeError("db weg")

    monkeypatch.setattr(db, "room_creator", boom)
    assert _solo(_run(monkeypatch, "Killt der Sicherheitsfilter wieder alles weg?", bot={})) == []
