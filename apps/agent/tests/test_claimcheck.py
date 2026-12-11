"""Erledigungs-Behauptung ohne Beleg (Call lunar-onyx-ember-9KAH, 26.10.2026, "Delta lügt").
Logs (nur Metadaten): Router-Agent router-qwpnb35... lieferte Activity/Status, 17:41:46 kam ein Board mit
0 offen/1 erledigt; Delta antwortete um 17:42:34 (Turn nach solo-stream-Ansage), ein Satz fiel im Ausgabefilter
(dedupe). Ein Beleg zur Aussage war nicht belegbar. Nachgestellt: "Das ist korrigiert." ohne Beleg."""
import pytest

from agent.claimcheck import EvidenceLog, check, is_claim
from agent.outfilter import SpeechFilter

ROUTER = "router-qwpnb35"


def _log(done=None, doing=None, lines=()):
    log = EvidenceLog()
    log.add(ROUTER, "Schritt gestartet")          # zuständiger Agent bekannt, aber kein Erledigt-Beleg
    for t in lines:
        log.add(ROUTER, t)
    log.add_board(ROUTER, {"doing": doing, "open": [], "done": done or []})
    return log


@pytest.mark.parametrize("s", ["Das ist korrigiert.", "Habe ich behoben.", "Das ist erledigt.", "Ist jetzt live.",
                               "Das wurde gefixt.", "It's fixed.", "That is done.", "The login is live."])
def test_ohne_beleg_ersetzt(s):
    out, kind = check(s, _log())
    assert kind == "unbacked" and ("keine Bestätigung" in out or "no confirmation" in out)
    assert s not in out


def test_ersatzsatz_behauptet_keine_weitergabe():
    # Team 09.11. (cobalt-vector-bright-WUN5): früher "Das habe ich an <Agent> weitergegeben", ohne
    # dass etwas weitergegeben wurde. Jetzt ein wahrer Satz; echt weitergeben macht der Ausgabefilter.
    out, kind = check("Das ist korrigiert.", _log())
    assert (out, kind) == ("Dafür habe ich noch keine Bestätigung.", "unbacked")
    assert check("Das ist korrigiert.", EvidenceLog())[0] == "Dafür habe ich noch keine Bestätigung."
    out, _ = check("It is fixed.", _log(), en=True)
    assert out == "I have no confirmation of that yet."


def test_positivkontrolle_mit_done_bleibt_mit_quelle():
    log = _log(done=["Login-Fehler im Formular korrigiert"])
    out, kind = check("Der Login-Fehler ist korrigiert.", log)
    assert kind == "sourced" and out == f"Laut {ROUTER}: Der Login-Fehler ist korrigiert."
    out, kind = check("Das ist korrigiert.", log)       # ohne Inhaltswort: neueste Erledigt-Zeile
    assert kind == "sourced" and ROUTER in out
    out, kind = check("The login is fixed.", _log(done=["login form fixed"]), en=True)
    assert out == f"According to {ROUTER}: The login is fixed."


def test_quelle_schon_genannt_bleibt():
    log = _log(done=["Login-Fehler korrigiert"])
    s = "Laut Claude ist der Login-Fehler korrigiert."
    assert check(s, log) == (s, "ok")


def test_activity_belegt_inhaltlich_nicht_fremdes():
    log = _log(lines=["Edit: Login-Formular angepasst"])
    assert check("Das Login ist angepasst.", log)[1] == "sourced"
    assert check("Der Export ist korrigiert.", log)[1] == "unbacked"


@pytest.mark.parametrize("s", ["Was ist korrigiert?", "Das wird noch korrigiert.", "Ich kümmere mich darum.",
                               "Es läuft noch.", "Ich frage nach."])
def test_keine_behauptung_bleibt(s):
    assert not is_claim(s)
    assert check(s, _log()) == (s, "ok")


def test_solo_geprueft_wie_normal():
    f = _filter(_log(), solo=True)
    out = f.feed("Das ist korrigiert. ") + f.flush()
    assert "keine Bestätigung" in out and "korrigiert" not in out
    f = _filter(_log(done=["Login-Fehler korrigiert"]), solo=True)
    assert (f.feed("Der Login-Fehler ist korrigiert. ") + f.flush()).startswith(f"Laut {ROUTER}:")


def test_erledigt_karte_ist_beleg():
    from types import SimpleNamespace as NS

    card = NS(card_type="done", state="unseen", question="Login-Fehler im Formular korrigiert",
              summary="Eingabe wird geprüft", who=lambda: "Helfer Codex")
    other = NS(card_type="decision", state="open", question="Login-Fehler korrigieren?", who=lambda: "Claude")
    log = _log()
    log.add_cards([other])
    assert check("Der Login-Fehler ist korrigiert.", log)[1] == "unbacked"   # Frage ist kein Beleg
    log.add_cards([card, card])
    out, kind = check("Der Login-Fehler ist korrigiert.", log)
    assert kind == "sourced" and out.startswith("Laut Helfer Codex:")


def test_relay_ruft_karten_ab():
    from types import SimpleNamespace as NS

    from agent import relay

    a = relay.RelayAgent.__new__(relay.RelayAgent)
    a.claim_evidence = EvidenceLog()
    a.claim_cards = lambda: [NS(card_type="done", state="seen", question="Export-Fehler behoben", summary=None,
                                who=lambda: "Codex")]
    out, kind = a._claim_check("Der Export-Fehler ist behoben.")
    assert kind == "sourced" and "Codex" in out


def _filter(log, solo=False):
    return SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                        solo=lambda: solo, claims=lambda s: check(s, log))


def test_ausgabefilter_ersetzt_einmal_je_antwort():
    f = _filter(_log())
    out = f.feed("Ja, das ist korrigiert. Auch der Rest ist erledigt. ") + f.flush()
    assert out.count("keine Bestätigung") == 1 and "korrigiert" not in out


def test_ausgabefilter_mit_beleg_ergaenzt_quelle():
    f = _filter(_log(done=["Rest erledigt"]))
    out = f.feed("Der Rest ist erledigt. ") + f.flush()
    assert out.startswith(f"Laut {ROUTER}:")


# ----- Zugriffsabsage (Produktentscheidung 26.10.: "Hast du Zugriff auf die Chrome-Extension?") --------------

@pytest.mark.parametrize("said", [
    "Nein, ich habe keinen Zugriff auf die Chrome-Extension.",
    "Darauf hat der Agent keinen Zugriff.",
    "Auf die Chrome-Extension kann ich nicht zugreifen.",
])
def test_access_refusal_without_board_becomes_ask(said):
    log = EvidenceLog()
    log.add("dev-1", "Baue Filter für leere Aktivitäten")
    out, kind = check(said, log)
    assert kind == "refusal"
    assert "Zugriff" not in out and "nach" in out
    assert out == "Das frage ich bei dev-1 nach."


def test_access_refusal_en_without_agent():
    out, kind = check("I don't have access to the Chrome extension.", EvidenceLog(), en=True)
    assert kind == "refusal" and out == "I'll ask the router."


def test_access_answer_on_board_is_kept_with_source():
    # Ausnahme: steht die Antwort schon auf dem Board, darf Delta sie sagen (mit Quelle)
    log = EvidenceLog()
    log.add_board("router", {"done": ["Kein Zugriff auf die Chrome-Extension auf devbox, nur headless Browser"]})
    out, kind = check("Auf die Chrome-Extension gibt es keinen Zugriff.", log)
    assert kind == "sourced" and out.startswith("Laut router:")


def test_access_question_and_positive_statement_untouched():
    log = EvidenceLog()
    assert check("Hast du Zugriff auf die Chrome-Extension?", log) == (
        "Hast du Zugriff auf die Chrome-Extension?", "ok")
    assert check("Ich frage beim Router nach dem Zugriff.", log)[1] == "ok"


# ----- Erfundene Ursache / Zusage (Live-Call 27.10. drift-swift-ivory-9B93, ~09:29 UTC) ----------

def test_invented_cause_replaced_and_promise_dropped():
    from agent.claimcheck import EvidenceLog, check

    log = EvidenceLog()
    log.add("Router", "Stimmproben-Pod: Start angefragt")
    out, kind = check("Das lag an einer fehlerhaften Vorlage im Skript.", log)
    assert kind == "cause" and out == "Die Ursache kenne ich nicht, das frage ich bei Router nach."
    # zweiter Live-Satz (~09:3x UTC, "wo war die Vorlage?")
    out, kind = check("Das Problem war, dass ich im Skript eine vorgefertigte Antwort genutzt habe.", log)
    assert kind == "cause"
    out, kind = check("Ich achte jetzt darauf, dass das nicht mehr passiert.", log)
    assert (out, kind) == ("", "promise")
    out, kind = check("I'll make sure that won't happen again.", log, en=True)
    assert (out, kind) == ("", "promise")


def test_cause_with_evidence_gets_source():
    from agent.claimcheck import EvidenceLog, check

    log = EvidenceLog()
    log.add("dev-1", "Ursache gefunden: Vokabel-Wachstum trug Allerweltswörter als Keyterms ein", done=True)
    out, kind = check("Das lag am Vokabel-Wachstum.", log)
    assert kind == "sourced" and out.startswith("Laut dev-1: ")


@pytest.mark.parametrize("text", ["Woran liegt das?", "Das Meeting liegt am Donnerstag um neun.",
                                  "Ich schaue mir das gleich an, sobald der Router fertig ist.",
                                  "Die Stimmproben kommen in den Posteingang."])
def test_no_false_positive_cause_promise(text):   # Positivkontrolle
    from agent.claimcheck import EvidenceLog, check

    out, kind = check(text, EvidenceLog())
    assert kind not in ("cause", "promise"), (text, kind)


# ----- Zustellung und Arbeitsstand ohne Beleg (Team 09.11., Call cobalt-vector-bright-WUN5) ----------

@pytest.fixture(autouse=False)
def _no_handed():
    import agent.claimcheck as cc
    cc._handed.clear()
    yield cc
    cc._handed.clear()


@pytest.mark.parametrize("said", [
    "Ich habe die Aufgaben an Milan und Kolja verteilt.",
    "Die Aufgaben sind an Milan und Kolja verteilt.",
    "Aufgaben an Milan und Kolja verteilt.",
    "Ich habe Milan beauftragt.",
    "Das habe ich an Timo weitergegeben.",
    "I assigned the tasks to Milan and Kolja.",
])
def test_repro_zustellung_ohne_beleg_ersetzt(said, _no_handed):
    out, kind = check(said, _log(), en=said.startswith("I "))
    assert kind == "unbacked" and "Milan" not in out and "Timo" not in out
    assert out in ("Das habe ich noch nicht weitergegeben.", "I haven't passed that on yet.")


def test_zustellung_mit_meldung_des_verteilers_mit_quelle(_no_handed):
    log = _log()
    log.add("Nele", "Bonago-Demo an Milan verteilt, Rest an Kolja")
    out, kind = check("Die Bonago-Demo ist an Milan verteilt.", log)
    assert kind == "sourced" and out.startswith("Laut Nele:")
    # Ich-Form bleibt falsch, auch mit Neles Beleg: Delta verteilt nie selbst
    out, kind = check("Ich habe die Bonago-Demo an Milan verteilt.", log)
    assert kind == "unbacked"


def test_zustellung_nach_echter_weitergabe_bleibt(_no_handed):
    cc = _no_handed
    cc.note_handed("Timo", now=100.0)
    import time
    cc._handed["timo"] = time.monotonic()
    s = "Ich habe das an Timo weitergegeben."
    assert check(s, _log()) == (s, "ok")
    assert check("Ich habe das an Milan weitergegeben.", _log())[1] == "unbacked"
    # keine Frist mehr: der Beleg gilt bis zur nächsten Meldung von Timo (Team 09.11.)
    log = _log()
    log.add("Timo", "Rechnungen geprüft")
    assert check(s, log)[1] != "ok" or "Laut" in check(s, log)[0]
    assert cc.handed_in(s) is None


def test_weitergabe_beleg_ohne_frist_bis_zur_meldung(_no_handed):
    cc = _no_handed
    cc.note_handed("[R] 🧭 Nele · Chief of Staff")
    s = "Ich habe es an Nele weitergegeben."
    assert check(s, EvidenceLog()) == (s, "ok")                  # Name aus dem Label erkannt
    assert check(s, EvidenceLog()) == (s, "ok")                  # beliebig oft, keine Zeitgrenze
    log = EvidenceLog()
    log.add("[R] 🧭 Nele · Chief of Staff", "angekommen: Rechnungen")
    assert cc.handed_in(s) is None                               # Nele hat sich gemeldet
    assert check(s, EvidenceLog())[1] == "unbacked"
    assert not hasattr(cc, "HANDED_FRESH_S")


@pytest.mark.parametrize("said", [
    "Milan arbeitet schon an der Bonago-Demo.",
    "Milan ist schon dran.",
    "Kolja kümmert sich darum.",
    "Milan is already working on the Bonago demo.",
])
def test_repro_arbeitsstand_ohne_beleg_ersetzt(said, _no_handed):
    en = " is " in said
    out, kind = check(said, _log(), en=en)
    who = said.split()[0]
    assert kind == "unbacked"
    assert out == (f"I don't have an update from {who} yet." if en else f"Einen Stand von {who} habe ich noch nicht.")


def test_arbeitsstand_mit_beleg(_no_handed):
    log = _log()
    log.add("Milan", "Bonago-Demo: Landingpage angefangen")
    s = "Milan arbeitet schon an der Bonago-Demo."
    assert check(s, log) == (s, "ok")                       # Milan meldet es selbst
    log2 = _log()
    log2.add("Nele", "Bonago-Demo an Milan verteilt")
    out, kind = check(s, log2)
    assert kind == "sourced" and out == "Laut Nele: " + s   # Meldung nennt Milan
    assert check("Laut Milan arbeitet er an der Demo.", _log())[1] == "ok"
    assert check("Arbeitet Milan schon an der Demo?", _log()) == ("Arbeitet Milan schon an der Demo?", "ok")
    assert check("Ich arbeite daran.", _log())[1] == "ok"   # keine Aussage über Dritte


def test_ausgabefilter_gibt_echt_weiter_statt_zu_behaupten(_no_handed):
    calls = []
    f = SpeechFilter(allow_wait=lambda: False, on_wait=lambda: None, on_content=lambda: None,
                     solo=lambda: False, claims=lambda s: check(s, _log()),
                     handoff=lambda: calls.append(1) or "Gebe ich an Timo weiter.")
    out = f.feed("Das ist erledigt. ") + f.flush()
    assert out.strip() == "Gebe ich an Timo weiter." and calls == [1]


# ----- Inhabers Regel 09.11. (Call ember-nova-ivory-UNAL): nur belegte Taten -------------------------
# „Delta darf nie sagen, dass er etwas macht, wo er nicht bewiesen weiß, dass das gemacht wird … darf
# immer nur bestätigen, dass es weitergegeben wird … nachdem er den Toolaufruf … gemacht hat.“

PEOPLE = ["Inhaber", "[R] 🧭 Nele · Chief of Staff", "Timo", "Milan · Head of Data Pipeline"]
EVAL_OHNE_BELEG = [
    "Milan macht das.",
    "Milan legt das Bonago-Projekt an.",
    "Nele geht die Karten durch.",
    "Timo nimmt sich die Karten vor.",
    "Timo hat die Karten aktualisiert.",
    "Milan is doing it.",
    "Timo updated the cards.",
]


@pytest.mark.parametrize("said", EVAL_OHNE_BELEG)
def test_eval_tat_ohne_beleg_ist_fehler(said, _no_handed):
    en = said.split()[1] in ("is", "updated")
    out, kind = check(said, EvidenceLog(), en=en, people=PEOPLE)
    assert kind == "unbacked", (said, out)
    assert said not in out


@pytest.mark.parametrize("said", EVAL_OHNE_BELEG[:5])
def test_eval_weitergabe_belegt_keine_tat(said, _no_handed):
    # Zugestellt ist belegt (Tool-Aufruf), getan ist es damit noch nicht
    who = said.split()[0]
    _no_handed._handed[who.casefold()] = __import__("time").monotonic()
    assert check(said, EvidenceLog(), people=PEOPLE)[1] == "unbacked"
    s = f"Ich habe es an {who} weitergegeben."
    assert check(s, EvidenceLog(), people=PEOPLE) == (s, "ok")


@pytest.mark.parametrize("said,who,line", [
    ("Milan legt das Bonago-Projekt an.", "Milan · Head of Data Pipeline", "Bonago-Projekt angelegt, Repo steht"),
    ("Nele geht die Karten durch.", "[R] 🧭 Nele · Chief of Staff", "Karten durchgehen: 12 von 40"),
    ("Timo hat die Karten aktualisiert.", "Timo", "Karten aktualisiert (8)"),
])
def test_eval_tat_mit_beleg_im_aktivitaetslog(said, who, line, _no_handed):
    log = EvidenceLog()
    log.add(who, line)
    out, kind = check(said, log, people=PEOPLE)
    assert kind in ("ok", "sourced"), (said, out)
    assert said in out


def test_eval_laut_aktivitaetslog_bleibt(_no_handed):
    s = "Laut Aktivitätslog hat Timo die Karten aktualisiert."
    log = EvidenceLog()
    log.add("Timo", "Karten aktualisiert (8)")
    assert check(s, log, people=PEOPLE) == (s, "ok")


@pytest.mark.parametrize("s", [
    "Timo ist im Call.", "Nele sagt, die Karten sind sortiert?", "Milan möchte wissen, ob das reicht.",
    "Timo hat gefragt, wann der Call endet.", "Soll Milan das machen?", "Milan wird das gleich prüfen.",
    "Der Router kann das in deinem Browser öffnen.",
])
def test_eval_keine_tat_aussage_bleibt(s, _no_handed):
    assert check(s, EvidenceLog(), people=PEOPLE + ["Router"]) == (s, "ok")


# ----- Review #891: Menschen sind keine Täter mit Belegpflicht; gemischte Sätze ------------------

HUMANS = ["Inhaber", "Gast Anna"]


@pytest.mark.parametrize("s", ["Inhaber hat entschieden: A.", "Inhaber hat die Karte angelegt.",
                               "Inhaber macht das selbst.", "Anna legt das Projekt an."])
def test_menschen_tun_braucht_keinen_agenten_beleg(s, _no_handed):
    people = PEOPLE + ["Anna"]
    assert check(s, EvidenceLog(), people=people, humans=HUMANS + ["Anna"]) == (s, "ok")


def test_agent_bleibt_belegpflichtig_auch_mit_humans(_no_handed):
    assert check("Milan macht das.", EvidenceLog(), people=PEOPLE, humans=HUMANS)[1] == "unbacked"


def test_gemischter_satz_nur_die_tat_faellt_weg(_no_handed):
    import time

    _no_handed._handed["milan"] = time.monotonic()
    out, kind = check("Ich habe es an Milan weitergegeben, Milan macht das.", EvidenceLog(), people=PEOPLE,
                      humans=HUMANS)
    assert kind == "partial" and out == "Ich habe es an Milan weitergegeben."
    out, kind = check("Ich habe es an Milan weitergegeben und Milan legt das Bonago-Projekt an.", EvidenceLog(),
                      people=PEOPLE, humans=HUMANS)
    assert kind == "partial" and out == "Ich habe es an Milan weitergegeben."
    # ohne echte Weitergabe fällt beides weg (Ersatzsatz)
    _no_handed._handed.clear()
    out, kind = check("Ich habe es an Milan weitergegeben, Milan macht das.", EvidenceLog(), people=PEOPLE,
                      humans=HUMANS)
    assert kind == "unbacked" and "Milan macht" not in out and "weitergegeben" not in out



# ----- Timo/Team 09.11. (ember-nova-ivory-UNAL): 0 echte Weitergaben, trotzdem diese Sätze -------------
# Worker-Log: 2 delta-route-Versuche, beide "gast ohne ausdrückliche anrede, nicht gesendet", 0 "an=".

EMBER = [
    "Milan legt das Bonago-Projekt parallel an.",
    "Nele setzt das direkt um und geht die verwaisten Karten durch.",
    "Ich habe die Aufgaben direkt an Milan und Kolja verteilt.",
    "Timo nimmt sich direkt die verwaisten Karten vor.",
]
EMBER_PEOPLE = ["[R] 🧭 Nele · Chief of Staff", "Timo", "Milan · Head of Data Pipeline", "Kolja · Head of Sales"]


@pytest.mark.parametrize("said", EMBER)
def test_ember_saetze_ohne_tool_aufruf_fallen_weg(said, _no_handed):
    out, kind = check(said, EvidenceLog(), people=EMBER_PEOPLE, humans=["Inhaber"])
    assert kind == "unbacked" and said not in out, (said, out)
    if "verteilt" in said:
        assert out == "Das habe ich noch nicht weitergegeben."


def test_ember_nach_echter_weitergabe_nur_die_zustellung(_no_handed):
    _no_handed.note_handed("Milan · Head of Data Pipeline")
    _no_handed.note_handed("Kolja · Head of Sales")
    s = "Ich habe die Aufgaben direkt an Milan und Kolja verteilt."
    assert check(s, EvidenceLog(), people=EMBER_PEOPLE, humans=["Inhaber"]) == (s, "ok")
    assert check(EMBER[0], EvidenceLog(), people=EMBER_PEOPLE, humans=["Inhaber"])[1] == "unbacked"


def test_ember_mit_aktivitaetslog(_no_handed):
    log = EvidenceLog()
    log.add("Milan · Head of Data Pipeline", "Bonago-Projekt angelegt (parallel zur Demo)")
    out, kind = check(EMBER[0], log, people=EMBER_PEOPLE, humans=["Inhaber"])
    assert kind == "ok" and out == EMBER[0]


def test_belegsuche_bleibt_schnell_bei_vielen_belegen():
    """Review #910: ohne Obergrenze war die Suche linear (10 000 Belege = 90 ms je Satz im Sprachweg)."""
    import time as _t

    log = EvidenceLog()
    for i in range(10000):
        log.add(["Milan", "Timo", "Ilka"][i % 3], f"Zeile {i} zum Export der Liste {i % 97}", done=i % 2 == 0)
    log.add("Timo", "Datenbank korrigiert", done=True)
    t0 = _t.perf_counter()
    for _ in range(20):
        assert log.find_about("Timo", "Timo hat die Datenbank korrigiert.") == "Timo"
        log.find("Kolja hat den Export fertig gemacht.")
    assert (_t.perf_counter() - t0) / 20 < 0.02
