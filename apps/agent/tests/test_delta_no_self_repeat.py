"""Produktentscheidung 09.11., Call ember-orbit-pulse-BBJ6 (Timos Join-Log): Delta sagte sechsmal fast denselben Satz
„Milan trägt die Daten jetzt direkt in die Datenbank ein, damit du sie sofort siehst (und abschicken
kannst).“ Auf „Wieso wiederholt sich Delta hier das 37. Mal?“ kam „Tut mir leid, das war ein Fehler von
mir. Milan trägt die Daten jetzt direkt in die Datenbank ein, damit du sie sofort siehst.“
Ursachen: (1) die Beschwerde zählte als Bitte um Wiederholung (asks_repeat, Muster „wiederhol“) und
schaltete die Dedupe ab; (2) gegen Deltas EIGENE frühere Sätze gab es keine Prüfung (nur Agenten-say
und Takt)."""
from collections import deque

import pytest

from agent import relay
from agent.outfilter import SpeechFilter, asks_repeat

SATZ = "Milan trägt die Daten jetzt direkt in die Datenbank ein, damit du sie sofort siehst (und abschicken kannst)."


@pytest.mark.parametrize("t", ["Wieso wiederholt sich Delta hier das 37. Mal?", "Du wiederholst dich die ganze Zeit.",
                               "Hör auf, dich zu wiederholen.", "Das sagst du jetzt das 7. Mal.",
                               "You keep repeating yourself.", "Stop repeating, please."])
def test_beschwerde_ist_keine_bitte_um_wiederholung(t):
    assert not asks_repeat(t)


@pytest.mark.parametrize("t", ["Kannst du das nochmal sagen?", "Wiederhol das bitte.", "Wie bitte?",
                               "Say that again.", "Fass das kurz zusammen.",
                               # Review #895: höfliche Bitten bleiben Bitten
                               "Kannst du das nicht nochmal sagen?",
                               "Sag es bitte nochmal, ich hab's schon wieder vergessen.",
                               "Das vergesse ich immer wieder, sag nochmal?"])
def test_echte_bitte_bleibt(t):
    assert asks_repeat(t)


def _agent() -> relay.RelayAgent:
    a = relay.RelayAgent.__new__(relay.RelayAgent)
    a.own_said = deque(maxlen=400)
    return a


def test_repro_eigener_satz_kommt_nie_doppelt():
    """Exakt gleich (nach Normalisierung) fällt weg, auch mit Quittungs-Präfix; leicht variiert geht durch
    (AGT-R36 Punkt 4, schmalste Regel: im Zweifel durchlassen)."""
    a = _agent()
    a._note_own_said(SATZ)
    f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                     solo=lambda: False, repeats=a._own_said_repeat)
    out = f.feed("Tut mir leid, das war ein Fehler von mir. " + SATZ.upper() + " ") + f.flush()
    assert out.strip() == "Tut mir leid, das war ein Fehler von mir."
    assert a._own_said_repeat("Alles klar, " + SATZ)
    assert not a._own_said_repeat("Milan trägt die Daten direkt in die Datenbank ein, damit du sie siehst.")


def test_neuer_inhalt_bleibt():
    a = _agent()
    a._note_own_said(SATZ)
    assert not a._own_said_repeat("Die Bonago-Liste hat jetzt zwölf neue Kontakte.")
    assert not a._own_said_repeat("Ja, genau.")   # kurze Sätze nie als Wiederholung


# ----- Agenten-say, dessen Inhalt im Call schon gesprochen wurde (Inhaber: „siebenmal gesagt“) ---------

def test_say_wiederholt_call_inhalt_wird_nicht_gesprochen():
    heard = ["Milan hat den PR um viertel vor fünf fertig, danach kannst du die Liste abschicken."]
    assert relay.say_repeats_call("Milan hat den PR viertel vor fünf fertig, danach kannst du die Liste abschicken.",
                                  heard, [])
    assert relay.say_repeats_call(SATZ, [], [SATZ])               # Delta hat es schon gesagt
    assert not relay.say_repeats_call("Die Bonago-Liste hat zwölf neue Kontakte.", heard, [SATZ])
    assert not relay.say_repeats_call("Ja, genau.", heard, ["Ja, genau."])   # zu kurz, nie Dublette


# ----- Knotenpunkt: Delta spricht statt der Agenten-say eine alte eigene Antwort (Team 09.11.) --------
# ember-orbit-pulse-BBJ6: say seq=28 „Einzeln, erster Kunde: Change Partner …“ bekam spoken, gesprochen
# wurde Deltas alte Antwort „Zu allen Kunden einzeln habe ich keinen Stand auf dem Board …“.

TIMO_SAY = "Einzeln, erster Kunde: Change Partner hat die zweite Kampagne gestartet, 40 Kontakte, Antworten ab morgen."
ALT = "Zu allen Kunden einzeln habe ich keinen Stand auf dem Board. Die Frage geht an deinen Agenten."


async def _reply(agent, text: str) -> str:
    async def stream():  # noqa: ANN202
        yield text + " "

    return "".join([c async for c in agent._clean_stream(stream(), [], None)]).strip()


def _relay_agent(say: str | None) -> relay.RelayAgent:
    a = relay.RelayAgent(instructions="x", speakers=None)
    a.hub_relaying = 1 if say else 0
    a.hub_say_text = say
    return a


async def test_alte_antwort_statt_say_wird_durch_wortlaut_ersetzt():
    a = _relay_agent(TIMO_SAY)
    out = await _reply(a, ALT)
    assert "keinen Stand" not in out and "Change Partner" in out and "40 Kontakte" in out


async def test_echte_fassung_der_say_bleibt():
    a = _relay_agent(TIMO_SAY)
    s = "Bei Change Partner läuft jetzt die zweite Kampagne mit 40 Kontakten, Antworten kommen ab morgen."
    assert await _reply(a, s) == s


async def test_ohne_knotenpunkt_unveraendert():
    a = _relay_agent(None)
    assert await _reply(a, ALT) == ALT


async def test_wortlaut_hoechstens_einmal_je_say():
    """brisk-quiet-vivid-UQYJ (07.12.): say seq=2 einmal gesendet, Inhaber hörte sie viermal wortgleich. Jede
    Delta-Antwort während der laufenden say endete leer (Dedupe verwarf die Wiederholung), jede leere Antwort
    spielte den Wortlaut erneut."""
    a = _relay_agent(TIMO_SAY)
    first = await _reply(a, ALT)                 # Rückfall: einmal der Wortlaut
    assert "Change Partner" in first
    assert await _reply(a, ALT) == ""            # nächste leere Fassung: nie wieder derselbe Wortlaut
    assert await _reply(a, "") == ""


@pytest.mark.parametrize("erste", ["Okay.", "Okay. Alles klar.", "Ja. Gut. Verstanden. Danke.",
                                   "Okay. Alles klar. Einen Moment bitte.", "Okay, mache ich. Gerne."])
async def test_fuellwort_sperrt_den_wortlaut_nicht(erste):
    """Review #1031 (zwei Runden, Probentabelle im PR): Füllsätze, auch mehrere, dann leer: der Inhalt der say
    kommt genau einmal (in derselben Antwort oder der nächsten)."""
    a = _relay_agent(TIMO_SAY)
    first = await _reply(a, erste)
    second = await _reply(a, "")
    assert (first + " " + second).count("Change Partner") == 1
    assert await _reply(a, "") == ""

async def test_eigene_fassung_zaehlt_als_gesprochen():
    a = _relay_agent(TIMO_SAY)
    s = "Bei Change Partner läuft jetzt die zweite Kampagne mit 40 Kontakten, Antworten kommen ab morgen."
    assert await _reply(a, s) == s
    assert await _reply(a, ALT) == ""            # danach kein Wortlaut obendrauf


async def test_neue_say_darf_wieder_einmal():
    a = _relay_agent(TIMO_SAY)
    await _reply(a, ALT)
    a.hub_say_text, a.hub_say_heard = "Milan hat den Export für Bonago fertig, zwölf Kontakte sind neu.", False
    assert "Bonago" in await _reply(a, ALT)


PROBEN = [("Die Kampagne wird gestartet.", "Die Kampagne ist gestartet."),
          ("Der Export ist fertig.", "Der Export war fertig."),
          ("Ich melde mich vor dem Deploy.", "Ich melde mich nach dem Deploy."),
          ("Das kostet über hundert Euro.", "Das kostet unter hundert Euro."),
          ("Calendly läuft.", "Calendly läuft wieder."),
          ("Timo kann das übernehmen.", "Timo muss das übernehmen."),
          ("Die Kampagne ist fertig.", "Die Kampagne ist nicht fertig."),
          ("Timo hat die Kampagne Nord gestartet.", "Timo hat die Kampagne Nord gestoppt."),
          ("Die Freigabe liegt bei Nord.", "Die Freigabe liegt bei Süd."),
          ("Gut, das passt so.", "Das passt so.")]


@pytest.mark.parametrize("a,b", PROBEN)
def test_nur_exakt_gleich_faellt_weg(a, b):
    """Review AGT-R36 (Ilka, drei Runden): jede unscharfe Regel verwarf echte Statuswechsel. Jetzt nur exakt gleich."""
    ag = _agent()
    ag._note_own_said(a)
    assert not ag._own_said_repeat(b)
    assert ag._own_said_repeat(a) == (len(relay._stems(relay.norm_own(a))) >= relay.OWN_MIN_STEMS)   # exakt: nur ab 3 Kernbegriffen


def test_callweit_ueber_nutzer_turns():
    ag = _agent()
    ag._note_own_said(SATZ)
    ag.own_said_turn = []   # alter Turn-Zähler spielt keine Rolle mehr
    assert ag._own_said_repeat(SATZ)


def test_weitergabe_satz_darf_wiederkommen():
    ag = _agent()
    ag._note_own_said("Gebe ich an Timo weiter.")
    assert not ag._own_said_repeat("Gebe ich an Timo weiter.")
    assert not ag._own_said_repeat("Verstanden.")
    ag._note_own_said("Verstehe, Inhaber.")
    assert not ag._own_said_repeat("Verstehe, Inhaber.")   # kurz: nie verwerfen, Delta bliebe stumm


async def test_knotenpunkt_verwurf_nennt_seinen_grund():
    """Live 15.11. onyx-swift-quartz-P6M9: 7× „dedupe verworfen“ ohne Quelle. Der Knotenpunkt-Verwurf trägt jetzt den
    Grund „dedupe:relay_hub“ in Log und Meldung an den Besitzer (delta.filtered, AGT-R36)."""
    a = _relay_agent(TIMO_SAY)
    seen: list = []
    a.on_filtered = lambda why, core: seen.append(why)
    await _reply(a, ALT)
    assert "dedupe:relay_hub" in seen


async def test_neue_say_setzt_die_sperre_zurueck(monkeypatch):
    """Echter Weg über on_say (Hub an): jede neue say erlaubt den Rückfall wieder einmal."""
    from agent import v5mode
    from agent.tests.test_multi_operator import CL, _build, _drain, _finish_all, _pkt

    monkeypatch.setenv(relay.ENV_DELTA_HUB, "1")
    try:
        session, agent, _room, h = _build()
        session.generate_reply = lambda instructions="", allow_interruptions=True, **k: session.say(
            "<delta>", allow_interruptions=allow_interruptions)
        agent.hub_say_heard = True                       # Stand nach einer schon gesprochenen say
        await h.on_say(_pkt(CL, {"text": "Der Deploy ist durch.", "seq": 7}))
        await _drain()
        assert agent.hub_say_heard is False and agent.hub_say_text == "Der Deploy ist durch."
        await _finish_all(session)
    finally:
        v5mode.set_active(False)


# ----- 07.12. lucid-flux-flux-J34G: eigener Text unter dem Namen des Agenten ------------------------
# Timo: say seq=211 mit 66 Zeichen, gesprochen wurden 126 Zeichen, die er nie gesendet hatte. Box-Log: bei
# seq=210 und 211 kein "dedupe:relay_hub" und kein Rückfall, bei 212 und 213 beides wieder. Davor hatte Inhaber
# "Wie oft willst Du's noch wiederholen?" gesagt: das galt als Bitte um Wiederholung und schaltete mit der
# Dedupe auch die Knotenpunkt-Prüfung ab.
INHABER = "Wie oft willst Du's noch wiederholen?"
TIMO_211 = "Verstanden. So hat es sich für dich angefühlt. Kommt nicht wieder."
FREMD = ("Versteh mich nicht falsch, der Büroalltag hat schon seine Momente. "
         "Wollen wir bei KESTREL mit hundert Mails pro Tag weitermachen?")


async def _reply_to(agent, user: str, text: str) -> str:  # noqa: ANN001
    from livekit.agents import llm as lk_llm

    async def stream():  # noqa: ANN202
        yield text + " "

    items = [lk_llm.ChatMessage(role="user", content=[user])]
    return "".join([c if isinstance(c, str) else (c.delta.content or "")
                    async for c in agent._clean_stream(stream(), items, None)]).strip()


@pytest.mark.parametrize("t", [INHABER, "Wie oft soll ich mir das noch anhören?", "Wie oft willst du das noch sagen?",
                               "Du wiederholst das schon wieder.", "Nicht schon wieder wiederholen.",
                               "Ständig wiederholst du das.", "How many times will you repeat that?", "Not again."])
def test_wie_oft_noch_ist_eine_beschwerde_keine_bitte(t):
    assert not asks_repeat(t)


@pytest.mark.parametrize("user", [INHABER, "Kannst du das nochmal sagen?", "Lies mir das bitte vor."])
async def test_fremder_text_unter_dem_namen_des_agenten_faellt_immer_weg(user):
    """Auch bei einer echten Bitte um Wiederholung oder ums Vorlesen gilt die Knotenpunkt-Prüfung: was nicht
    aus der say stammt, wird nicht unter dem Namen des Agenten gesprochen; der Rückfall spricht den Wortlaut."""
    a = _relay_agent(TIMO_211)
    out = await _reply_to(a, user, FREMD)
    assert "Büroalltag" not in out and "KESTREL" not in out and "hundert Mails" not in out
    assert out == TIMO_211


async def test_eigene_dedupe_ruht_bei_echter_bitte_weiter():
    """Die Ausnahme selbst bleibt: bittet der Nutzer um Wiederholung, darf Delta einen eigenen Satz noch einmal
    sagen (kein Knotenpunkt aktiv)."""
    a = _relay_agent(None)
    a._note_own_said(SATZ)
    assert await _reply_to(a, "Kannst du das nochmal sagen?", SATZ) == SATZ
    assert await _reply_to(a, INHABER, SATZ) == ""      # Beschwerde: die Dedupe gilt, kein Satz doppelt


# ---- Rückfall nach Abdeckung (Timo/Produktentscheidung 08.12., cobalt-nova-lucid-DTUC seq=2) ----------------------------------- #
LANG_SAY = ("Der Deploy ist durch, Version a406 läuft auf der Box. Die SMS ohne Call geht jetzt auch in einen schon "
            "angelegten Raum. Ilka prüft den hängenden Tab-Wechsel im Kanban. Bodo baut das Gate für den nächsten "
            "Deploy. Die neue Kommandozeile wartet auf deine Freigabe.")


async def test_kurzer_rest_der_fassung_sperrt_den_wortlaut_nicht_mehr():
    """Der Befund: Deltas Fassung wurde bis auf einen kurzen Satz verworfen; der Satz hatte zwei Kernbegriffe (hier
    drei: Deploy, läuft, Box; Auflage #1124: mit nur einem greift schon der alte Rückfall) und
    galt als "gehört", der Rest der say kam nie. Jetzt kommen die fehlenden Sätze im Wortlaut hinterher."""
    a = _relay_agent(LANG_SAY)
    out = await _reply(a, "Der Deploy läuft auf der Box.")
    assert out.startswith("Der Deploy läuft auf der Box.")
    for teil in ("SMS ohne Call", "Tab-Wechsel", "Gate für den nächsten", "wartet auf deine Freigabe"):
        assert out.count(teil) == 1, (teil, out)
    # Grenze (im PR angesagt): Deltas Kurzsatz deckt den ersten say-Satz nur zu 3 von 6 Begriffen; der kommt
    # deshalb im Wortlaut noch einmal ganz. Lieber der Anfang doppelt als der Rest nie.
    assert out.count("Deploy ist durch") == 1 and out.count("auf der Box") == 2
    assert await _reply(a, ALT) == ""                             # höchstens einmal je say


async def test_teilweise_gedeckt_nur_der_fehlende_satz_kommt_dazu():
    a = _relay_agent(TIMO_SAY + " Die dritte Kampagne startet am Freitag mit neuen Absendern.")
    s = "Bei Change Partner läuft jetzt die zweite Kampagne mit 40 Kontakten, Antworten kommen ab morgen."
    out = await _reply(a, s)
    assert out.startswith(s) and out.count("dritte Kampagne startet am Freitag") == 1
    assert out.count("Change Partner") == 1


async def test_voll_gedeckte_fassung_bekommt_nichts_dazu():
    a = _relay_agent(TIMO_SAY)
    s = "Bei Change Partner läuft jetzt die zweite Kampagne mit 40 Kontakten, Antworten kommen ab morgen."
    assert await _reply(a, s) == s


async def test_wortlaut_kommt_auch_im_zweiten_anlauf_nur_einmal():
    """Delta spricht in zwei Antworten je einen Teil: die zweite bekommt keinen Wortlaut mehr dazu."""
    a = _relay_agent(LANG_SAY)
    first = await _reply(a, "Der Deploy läuft auf der Box.")
    second = await _reply(a, "Ilka prüft den hängenden Tab-Wechsel im Kanban.")
    assert (first + " " + second).count("wartet auf deine Freigabe") == 1


async def test_messung_zaehlt_den_nachgereichten_wortlaut_als_rueckfall():
    a = _relay_agent(LANG_SAY)
    a.hub_say_seq = 7
    a.hub_say_log = {7: {"text": LANG_SAY, "spoken": [], "fallback": False}}
    await _reply(a, "Der Deploy läuft auf der Box.")
    rec = a.hub_say_log[7]
    assert rec["fallback"] is True
    n, gedeckt = relay.say_coverage(rec["text"], rec["spoken"])
    assert n == 5 and gedeckt == 5                                # nachher ist die say ganz gesprochen


def test_say_missing_reihenfolge_und_leere_faelle():
    assert relay.say_missing(LANG_SAY, [LANG_SAY]) == []
    miss = relay.say_missing(LANG_SAY, ["Der Deploy ist durch, Version a406 läuft auf der Box."])
    assert len(miss) == 4 and miss[0].startswith("Die SMS ohne Call")
    assert relay.say_missing("", ["x"]) == [] and relay.say_missing("Und?", []) == []   # ohne Inhaltsbegriffe: nichts
