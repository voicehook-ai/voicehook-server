"""Delta entscheidet je Update (Produktentscheidung 28.10.2026, Karte #21, Entwurf "Delta entscheidet auch das Satzende").

Vorher (Normal-Modus, 9 Stufen): Satzende-Detektor (livekit TurnDetector) + Notbremse (EOT_MAX_S 3 s,
install_capped_dynamic_endpointing), Geräusch-Turn (noiseturn.py), Adressierung mit Faden-Regel
(addressing.AddressContext.followup, relay "Agent angesprochen (by=context): Delta schweigt"), dann
erst Delta. Gemessen: Median 5,0 s Sprechende bis erster Ton, davon 2,6 s Satzende.

Jetzt (VOICEHOOK_DELTA_STREAM, Default an): livekit läuft mit turn_detection "manual", einziges
Rohsignal ist Silero-VAD (Sprache an/aus) plus Deepgram-Transkripte. Update = jedes Deepgram-Final
und der Beginn der VAD-Stille (nie ein Interim). Je Update committet der Worker den Turn bisher;
Delta entscheidet in EINEM LLM-Aufruf (Marke am Anfang der Ausgabe, gleicher Aufruf wie die
Antwort): [schweigen] / [kurz] Rückmeldung / [antwort] Antwort / [router] an Router bzw. Agenten.
Ein neues Update bricht den laufenden Aufruf ab (livekit unterbricht die alte Antwort beim
nächsten Turn, source user_turn), nichts stapelt sich. Spricht gerade eine Ausgabe hörbar (Delta
oder Agent), wartet das Update bis zum Ende bzw. bis die VAD sie unterbricht (Barge-in ab
interruption.min_duration wie bisher, install() hält das im manual-Modus an).

Weiterleitung an Operatoren bleibt inhaltlich gleich (worker._ops_turn_flush, gleiche Felder):
sie geht raus, sobald der Turn zu ist (Delta: antwort/router, oder ein fester Befehl wie Stopp,
Sprachwechsel), sonst wie bisher spätestens über das Sicherheitsnetz OPS_TURN_SAFETY_S.

Kosten: Aufrufe je Nutzer-Turn und Tokens je Aufruf (LLMMetrics) als [delta-stream]-Zeile, nur
Zahlen, nie Text; dazu je Aufruf die laufende Summe des Calls mit ct/Min Kundenpreis.

Kosten-Hebel (perf/delta-cost, 28.10.):
  * Satz läuft (continues): Commit während die VAD noch Sprache meldet und der letzte Teiltext
    ohne Satzzeichen endet -> kein LLM-Aufruf, Entscheidung schweigen aus Code; die Stille
    entscheidet wie bisher neu (ein Aufruf statt zwei). Inhaltliche Regel, kein Zeit-/Anzahl-Limit.
  * schweigen/router: Stream nicht mehr abbrechen, sondern im Hintergrund zu Ende lesen (nichts
    wird gesprochen). Gemini meldet cached_content_token_count beim Streamen erst im letzten Chunk
    (Repro 28.10. gegen gemini-3.5-flash-lite); abgebrochene Aufrufe zeigten daher cache=0, obwohl
    der Präfix gleich war und Google den Cache anrechnet. "off" (VOICEHOOK_DELTA_STREAM=0/off/false/no) = alter Pfad 1:1.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import time
from collections.abc import Callable
from typing import Any

log = logging.getLogger("voicehook.deltastream")

ENV = "VOICEHOOK_DELTA_STREAM"

SCHWEIGEN, KURZ, ANTWORT, ROUTER = "schweigen", "kurz", "antwort", "router"
ROUTER_ACK_GAP_S = 180.0   # Übergaben in Folge innerhalb dieser Zeit: ohne Ansage
COMMIT_STUCK_S = 6.0         # Commit ohne Abschluss: danach freigeben (Hänger 06.11.)
# Marke -> Entscheidung; englische Formen, falls das Modell in der Call-Sprache antwortet
_FLAGS = {
    "schweigen": SCHWEIGEN, "still": SCHWEIGEN, "silent": SCHWEIGEN, "silence": SCHWEIGEN, "wait": SCHWEIGEN,
    "kurz": KURZ, "short": KURZ, "backchannel": KURZ,
    "antwort": ANTWORT, "antworten": ANTWORT, "answer": ANTWORT, "reply": ANTWORT,
    "router": ROUTER, "übergeben": ROUTER, "uebergeben": ROUTER, "handover": ROUTER, "agent": ROUTER,
}
# vh.visual-Marken ([emo:..], [uemo:..], [shape:..]) dürfen vor der Marke stehen: bleiben im Text
_VISUAL = re.compile(r"^(?:u?emo|shape)\s*:", re.I)
FLAG_MAX_CHARS = 24   # länger ohne "]": keine Marke, sondern Text in eckigen Klammern

# Nach-Entscheidung ohne neuen Text (Stille nach [schweigen]): generate_reply(instructions=REDECIDE),
# llm_node erkennt den Aufruf daran und ersetzt die Zeile durch den Update-Hinweis.
REDECIDE = "[[vh-delta-stream]]"
HINT_ID = "vh_stream_hint"


_SENTENCE_END = re.compile(r"[.!?…]['\"»«“”’)\]]*\s*$")


def ends_sentence(text: str | None) -> bool:
    """Endet der Teiltext mit einem Satzzeichen (Deepgram punctuate, auch hinter Anführung/Klammer)?"""
    return bool(text and _SENTENCE_END.search(text))


def person_text(ctx_last: str | None, last_final: str | None) -> str | None:
    """Der Text, über den Delta gerade entscheidet, NUR wenn er vom letzten fertigen STT-Turn der Person stammt;
    sonst None (Messfeld "unbekannt"). `ctx_last` ist der letzte role=user-Eintrag des Gesprächskontexts: dort
    stehen auch eingespeiste says des eigenen Agenten und Notizen (Befund #1088), deren Satzzeichen (fast immer
    ein Punkt) das Feld zum Schein bestätigen würden (Review #1100). `last_final` hält der Worker
    (agent.last_final_user_text). Gezählt wird nur, wenn der Kontext-Eintrag mit diesem Turn endet."""
    a, b = " ".join((ctx_last or "").split()), " ".join((last_final or "").split())
    return b if a and b and a.endswith(b) else None


# Messzeile "[delta-stream] erster_ton quelle=<..> ms=<int>" (Team 10.12., Abnahme D1): je Sprechende der Person
# genau eine, wenn danach die erste Ausgabe eines Delta-Updates hörbar beginnt (agent_state -> speaking). ms ab
# spoke_end (echtes Sprechende, siehe on_user_state). Quelle: Quittung = fester Satz aus Code (Abgabe-Quittung am
# Stromende, Router-Ansage, Knotenpunkt-Rückfrage, direkter Weitergabe-Satz nach ask_agent), llm = Modelltext eines Aufrufs nach dem Sprechende, vorstart =
# Modelltext eines Aufrufs, der noch während des Sprechens startete. Nur Enum und Zahl, nie Text.
QUITTUNG_TON, LLM_TON, VORSTART_TON = "quittung", "llm", "vorstart"
ERSTER_TON_QUELLEN = (QUITTUNG_TON, LLM_TON, VORSTART_TON)

ENV_MIN_SILENCE = "VOICEHOOK_DELTA_MIN_SILENCE_S"
DEFAULT_MIN_SILENCE_S = 1.0   # Produktentscheidung 29.10.: mindestens 1 s Stille, bevor Delta antwortet
# Denkpause (Abnahme D2, 09.12.): endet das letzte fertige Stück der Person OHNE Satzzeichen ("Ich möchte,
# dass du als Nächstes"), wartet Delta so viel länger, bevor sie entscheidet. Spricht die Person in der Zeit
# weiter, verfällt es wie jede Restwartezeit. Messung Prod 03.–09.12.: 5 % der Entscheidungen nach Stille.
ENV_THINK_PAUSE = "VOICEHOOK_DELTA_THINK_PAUSE_S"
DEFAULT_THINK_PAUSE_S = 2.5


def think_pause_s() -> float:
    try:
        v = float(os.environ.get(ENV_THINK_PAUSE, "").strip() or DEFAULT_THINK_PAUSE_S)
    except ValueError:
        return DEFAULT_THINK_PAUSE_S
    return v if 0.0 <= v <= 10.0 else DEFAULT_THINK_PAUSE_S


# Stille ab dem echten Sprechende (Produktentscheidung 10.12., Regel 29.10. „MINDESTENS 1 Sekunde Stille nach Inhabers
# Sprechende“): livekit meldet "listening" erst, wenn die VAD ihre eigene Stille (Silero min_silence_duration,
# Standard 0,55 s) abgewartet hat, und datiert UserStateChangedEvent.created_at auf das echte Sprechende zurück
# (agent_activity.on_end_of_speech: time.time() - silence_duration - inference_duration). Die Mindeststille zählt
# ab diesem Zeitpunkt statt ab dem Ereignis. Plausibel ist ein Rückversatz bis MAX_BACKDATE_S; alles andere
# (fehlt, negativ, zu groß) = altes Verhalten. Nur im Standardweg: v5 und eigene Spracherkennung (power) haben
# eigene, auf das Ereignis abgestimmte Werte.
MAX_BACKDATE_S = 1.5
# Schritt 1 (Review #1156, VH-R141): nur messen. Die Rückdatierung bleibt aus, bis >= 300 Pausen-Episoden
# (pause_ms) zeigen, wie viele Pausen im neuen Fenster 1,2 s .. 1,2 s + vor_ms enden. Schalter Standard aus.
ENV_SILENCE_FROM_END = "VOICEHOOK_DELTA_SILENCE_FROM_END"


def backdate_on() -> bool:
    from . import power, v5mode  # noqa: PLC0415

    if os.environ.get(ENV_SILENCE_FROM_END, "").strip() != "1":
        return False
    return not power.gateway_stt_active() and not v5mode.active()


def min_silence_s() -> float:
    """v5 (v5mode.active): eigene, kürzere Restwartezeit (v5mode.min_silence_s, Satzende wie der
    Prototyp); sonst VOICEHOOK_DELTA_MIN_SILENCE_S bzw. 1,0 s wie bisher."""
    from . import power, v5mode  # noqa: PLC0415

    if power.gateway_stt_active():
        return power.min_silence_s()
    if v5mode.active():
        return v5mode.min_silence_s()
    try:
        v = float(os.environ.get(ENV_MIN_SILENCE, "").strip() or DEFAULT_MIN_SILENCE_S)
    except ValueError:
        return DEFAULT_MIN_SILENCE_S
    return max(0.0, v)


def enabled() -> bool:
    return os.environ.get(ENV, "1").strip().lower() not in ("0", "off", "false", "no", "aus")


def flag_of(word: str) -> str | None:
    return _FLAGS.get(word.strip().lower())


class FlagParser:
    """Marke am Anfang einer gestreamten Ausgabe lesen. feed(text) -> (flag|None, Text danach);
    flag bleibt None, bis entschieden ist (dann einmal gesetzt). Ohne Marke: antwort, ganzer Text."""

    def __init__(self) -> None:
        self.buf = ""
        self.keep = ""          # visuelle Marken vor der Entscheidungs-Marke
        self.flag: str | None = None
        self._lead = True

    def feed(self, text: str) -> tuple[str | None, str]:
        if self.flag is not None:
            if self._lead:   # Leerraum direkt hinter der Marke (auch im nächsten Stück) nie sprechen
                text = text.lstrip()
                self._lead = not text
            return self.flag, text
        self.buf += text
        while True:
            s = self.buf.lstrip()
            if not s:
                return None, ""
            if s[0] != "[":
                return self._done(ANTWORT, self.keep + s)
            end = s.find("]")
            if end < 0:
                if len(s) > FLAG_MAX_CHARS:
                    return self._done(ANTWORT, self.keep + s)
                return None, ""
            word = s[1:end]
            if _VISUAL.match(word):
                self.keep += s[:end + 1]
                self.buf = s[end + 1:]
                continue
            f = flag_of(word)
            if f is None:
                return self._done(ANTWORT, self.keep + s)
            return self._done(f, self.keep + s[end + 1:].lstrip())

    def flush(self) -> tuple[str | None, str]:
        """Stream zu Ende ohne Entscheidung: nur Leerraum -> schweigen, sonst antwort."""
        if self.flag is not None:
            return self.flag, ""
        s = self.buf.strip()
        return self._done(ANTWORT if (s or self.keep) else SCHWEIGEN, self.keep + s)

    def _done(self, flag: str, rest: str) -> tuple[str, str]:
        self.flag, self.buf, self.keep = flag, "", ""
        self._lead = not rest
        return flag, rest


HUB_RULE = (" Knotenpunkt: Es gibt kein [router]; nur du entscheidest, ob ein Agent etwas bekommt. [schweigen] "
            "gilt weiter: solange der Gedanke der Person nicht fertig ist (Denkpause, Satz läuft weiter, die Person "
            "erklärt etwas Längeres), schreibst du [schweigen] und kommentierst nichts. Erst wenn die Person "
            "fertig ist: [antwort]. Spricht die Person einen Agenten beim Namen an, bekommt der Agent den Satz "
            "direkt. JEDER andere Auftrag und jede Frage, die nicht in deinen Quellen steht, erreicht einen Agenten "
            "NUR über ask_agent an den Zuständigen aus der Zuständigkeitsliste; ohne den Aufruf bekommt kein "
            "Agent etwas. Dann schreibst du [antwort], rufst ask_agent auf und sagst nur dessen Satz. Nie "
            "\"ich kümmere mich drum\" oder \"ist weitergegeben\" ohne diesen Aufruf (Live 10.11.: Delta gab "
            "im ganzen Call nichts weiter).")
HUB_RULE_EN = (" Hub mode: there is no [router]; only you decide whether an agent gets something. [silent] "
               "still applies: while the person's thought is not finished (thinking pause, sentence continues, "
               "the person is explaining something longer), write [silent] and comment on nothing. Only when the "
               "person is done: [answer]. If the person addresses an agent by name, the agent gets the sentence "
               "directly. EVERY other task and every question that is not in your sources reaches an agent ONLY "
               "through ask_agent to the one responsible from the responsibility list; without that call no agent "
               "gets anything. Then write [answer], call ask_agent and say only its sentence. Never \"I'll take "
               "care of it\" or \"passed on\" without that call.")


HUB_NO_TARGET = "Wen soll ich dafür fragen?"
HUB_NO_TARGET_EN = "Who should I ask about that?"


def _lang_en() -> bool:
    from . import lang as call_lang  # noqa: PLC0415

    return call_lang.is_en()


def _hub_on() -> bool:
    return os.environ.get("VOICEHOOK_DELTA_HUB", "").strip().lower() in ("1", "true", "on", "yes")


def hint_text(*, silent: bool, en: bool = False) -> str:
    """Update-Hinweis am Ende des Kontexts (hinter dem letzten Nutzer-Turn: der feste Teil davor
    bleibt gleich und damit im Gemini-Cache). Knotenpunkt: Regel HUB_RULE, kein [router]."""
    if not _hub_on():
        return _hint_text(silent=silent, en=en)
    return _hub_hint_text(silent=silent, en=en) + (HUB_RULE_EN if en else HUB_RULE)


def _hub_hint_text(*, silent: bool, en: bool = False) -> str:
    """Knotenpunkt: der Grundhinweis ohne [router] und ohne die Quittung "ich kümmere mich drum" (die
    ließ das Modell Aufträge selbst quittieren statt ask_agent zu rufen, Live 10.11.)."""
    if en:
        state = "The person has just gone quiet." if silent else "The person is still speaking."
        return (
            f"[Live update] The user's words since your last reply may still be in progress. {state} "
            "Start your output with exactly one mark: "
            "[silent] ONLY if the thought is not finished yet (sentence continues, thinking pause, open "
            "list); write nothing else. If the thought is finished you never stay silent: then [answer]. "
            "[short] plus one to three words of feedback (\"Mhm.\", \"I see.\") only while the person tells "
            "something longer and keeps going. "
            "If unsure while the person is still speaking: [silent]."
        )
    state = "Die Person ist gerade still geworden." if silent else "Die Person spricht gerade noch."
    return (
        f"[Live-Update] Die Nutzerzeilen seit deiner letzten Antwort können noch unvollständig sein. {state} "
        "Beginne deine Ausgabe mit GENAU einer Marke: "
        "[schweigen] NUR, wenn der Gedanke noch nicht fertig ist (Satz läuft weiter, Denkpause, offene "
        "Aufzählung); dann nichts weiter schreiben. Ist der Gedanke fertig, schweigst du nie: dann [antwort]. "
        "[kurz] und ein bis drei Wörter Rückmeldung (\"Mhm.\", \"Verstehe.\"), nur wenn die Person länger "
        "erzählt und weiterspricht. "
        "Im Zweifel, solange die Person noch spricht: [schweigen]."
    )


def _hint_text(*, silent: bool, en: bool = False) -> str:
    if en:
        state = "The person has just gone quiet." if silent else "The person is still speaking."
        return (
            f"[Live update] The user's words since your last reply may still be in progress. {state} "
            "Start your output with exactly one mark: "
            "[silent] ONLY if the thought is not finished yet (sentence continues, thinking pause, open "
            "list); write nothing else. If the thought is finished you never stay silent: then [answer] "
            "(at least a short acknowledgement like \"Okay, I'll take care of it.\") or [router]. "
            "[short] plus one to three words of feedback (\"Mhm.\", \"I see.\") only while the person tells "
            "something longer and keeps going. "
            "[answer] plus your answer when the thought is finished and it is meant for you or for nobody "
            "in particular (small talk, a question to you, a question about the status). "
            "[router] when the person talks to the router or another agent (by name, or is in an ongoing "
            "exchange with it) or gives a task an agent carries out; write nothing else, the agent answers "
            "itself. With no agent in the call there is no [router]. "
            "If unsure while the person is still speaking: [silent]."
        )
    state = "Die Person ist gerade still geworden." if silent else "Die Person spricht gerade noch."
    return (
        f"[Live-Update] Die Nutzerzeilen seit deiner letzten Antwort können noch unvollständig sein. {state} "
        "Beginne deine Ausgabe mit GENAU einer Marke: "
        "[schweigen] NUR, wenn der Gedanke noch nicht fertig ist (Satz läuft weiter, Denkpause, offene "
        "Aufzählung); dann nichts weiter schreiben. Ist der Gedanke fertig, schweigst du nie: dann "
        "[antwort] (mindestens eine kurze Quittung wie \"Okay, ich kümmere mich drum.\") oder [router]. "
        "[kurz] und ein bis drei Wörter Rückmeldung (\"Mhm.\", \"Verstehe.\"), nur wenn die Person länger "
        "erzählt und weiterspricht. "
        "[antwort] und deine Antwort, wenn der Gedanke fertig ist und du gemeint bist oder niemand "
        "bestimmtes (Smalltalk, Frage an dich, Frage zum Stand). "
        "[router], wenn die Person den Router oder einen anderen Agenten anspricht (beim Namen, oder "
        "gerade im Gespräch mit dem Agenten ist) oder einen Auftrag gibt, den ein Agent erledigt; dann nichts "
        "weiter schreiben, der Agent antwortet selbst. Ist kein Agent im Call, gibt es kein [router]. "
        "Im Zweifel, solange die Person noch spricht: [schweigen]."
    )


def with_hint(items: list, *, silent: bool, en: bool = False) -> list:
    """REDECIDE-Zeile und alten Hinweis entfernen, den Update-Hinweis als letzte Zeile anhängen."""
    from livekit.agents import llm as lk_llm

    out = [i for i in items if getattr(i, "id", None) != HINT_ID
           and not (getattr(i, "role", None) == "system" and getattr(i, "text_content", None) == REDECIDE)]
    return [*out, lk_llm.ChatMessage(id=HINT_ID, role="system", content=[hint_text(silent=silent, en=en)])]


def is_redecide(item: Any) -> bool:
    return getattr(item, "role", None) == "system" and getattr(item, "text_content", None) == REDECIDE


class DeltaStream:
    """Zustand je Call (ein Worker-Job = ein Prozess). Reine Logik, livekit nur über Callbacks:
    commit() -> session.commit_user_turn() (Future oder None), redecide() -> generate_reply(REDECIDE),
    agent_speaking() -> hörbare Ausgabe läuft, on_close() -> Turn an die Operatoren (worker)."""

    def __init__(self, *, commit: Callable[[], Any], redecide: Callable[[], Any],
                 agent_speaking: Callable[[], bool], on_close: Callable[[], Any] | None = None,
                 model: Callable[[], str | None] | None = None,
                 flush: Callable[[], bool] | None = None,
                 router_ack: Callable[[], str] | None = None) -> None:
        self._commit_fn, self._redecide_fn = commit, redecide
        # Bug 29.10. (letztes Wort fehlte, Äußerung zerstückelt): die VAD meldet Stille, bevor
        # Deepgram das letzte Stück final geschickt hat. flush() holt es sofort (Finalize);
        # entschieden wird erst mit diesem Final bzw. wenn der Sprachfilter schließt.
        self._flush_fn = flush
        # Produktentscheidung 29.10. (Karte 15): gibt Delta an den Router weiter, sagt er das kurz
        self._router_ack = router_ack
        # Delta hält sich zurück (Produktentscheidung 08.12.: „dass die Sachen, die ich sage, an Claude weitergegeben werden, in
        # jedem Fall“; Bedingungen Review #1129). Der Worker setzt defer(delta_named) -> Quittung ("" = still)
        # oder None. Abgefangen wird NUR der gesprochene Text einer Entscheidung [antwort]; Werkzeug-Aufrufe
        # (ask_agent, decide_answer, ui, Kanban, Suche) laufen immer durch, [kurz] und [schweigen] bleiben, wie sie
        # sind. delta_named setzt relay.py aus _delta_addressed (STT-Varianten des Namens eingeschlossen).
        self.defer: Callable[[bool], bool] | None = None          # Prüfung beim Marker, ohne Nebenwirkung
        self.defer_commit: Callable[[], str] | None = None         # am Stromende ohne Werkzeug: Quittung oder ""
        self.delta_named = False
        self.handed_to_agent = 0    # Zähler: so oft hat Delta eine eigene Antwort an den Agenten abgegeben
        self._suppress = False      # dieser Aufruf: Text nicht sprechen, Werkzeuge durchlassen
        # Produktentscheidung 06.11. (cobalt-keen-ember): "Ich gebe das an den Router weiter" kam bei jeder
        # Übergabe in Folge, "ganz ganz nervig". Nur die erste Übergabe in Folge sagt Bescheid;
        # wieder nach einer Antwort/Rückmeldung von Delta oder nach ROUTER_ACK_GAP_S ohne Übergabe.
        self._acked_at: float | None = None
        self.await_final = False
        self.silent_since: float | None = None
        self.spoke_end: float | None = None   # echtes Sprechende (monotonic), nur für Messzeilen
        # Messzeile erster_ton (Team 10.12., Abnahme D1): woher der erste Ton nach dem Sprechende kommt, nur Enum
        self._tone: str | None = None   # ERSTER_TON_QUELLEN; erste Quelle je Sprechende gewinnt
        self._tone_logged = False
        # Zeitpunkt der letzten Reaktion auf den Menschen (relay._held: Ansagen erst danach):
        # Antwort/kurz gesprochen oder bewusst geschwiegen; Router-Übergabe wartet auf den Agenten
        self.reacted_at = 0.0
        # Minutenzeile (minutelog.MinuteLog.flag, Team 07.12.): bekommt jede geloggte Entscheidung
        self.on_flag: Callable[[str], Any] | None = None
        self._speaking_fn, self._close_fn, self._model_fn = agent_speaking, on_close, model
        self.user_speaking = False
        self.new_text = False      # Final seit dem letzten Commit
        self.interim = False       # Interim ohne Final seit dem letzten Commit
        self.commit_has_interim = True   # stand beim letzten Commit ein Interim offen? (Worker: Nachwarten, D1)
        self.open_sentence = False  # letztes fertiges Stück ohne Satzzeichen (Denkpause, think_pause_s)
        self.committing = False    # livekit sammelt gerade das Final für den Commit ein
        self._commit_n = 0         # Zähler je Commit (Watchdog COMMIT_STUCK_S)
        self.deferred = False      # Update kam während hörbarer Ausgabe
        self.want = False          # Commit angestoßen, llm_node soll entscheiden
        self.want_id: str | None = None   # id der Nutzer-Nachricht dieses Commits (mark)
        self.turn_open = False
        self.inflight: int | None = None
        self.call_silent = False   # Stand, mit dem der laufende Aufruf gestartet wurde
        self.call_vorstart = False   # laufender Aufruf liest einen übernommenen Vorstart (relay._delta_llm)
        self.last_flag: str | None = None
        self.last_silent = False
        self._n = 0
        # laufende Summe des Calls (nur Zahlen): echt (mit Cache-Preis) und abgerechnet (wie der Meter)
        self.t0 = time.monotonic()
        self.sum_calls = self.sum_skipped = 0
        self.sum_in = self.sum_cached = self.sum_out = 0
        self.sum_usd = self.sum_billed = 0.0
        self._drains: set = set()
        # Vorstart (vorstart.py): Worker setzt vorstart_fn() -> LLM-Anfrage vorziehen, vorstart_drop(grund) -> verwerfen
        self.vorstart_fn: Callable[[], Any] | None = None
        self.vorstart_drop: Callable[[str], Any] | None = None
        self._vs_since: float | None = None   # höchstens ein Vorstart je Stille
        self._reset_turn()

    # ----- Zählung je Nutzer-Turn (nur Zahlen) -----
    def _reset_turn(self) -> None:
        self.calls = 0
        self.aborted = 0
        self.flags: list[str] = []
        self.tok_in = self.tok_cached = self.tok_out = 0
        self.metrics = 0
        self.started_at: float | None = None

    def on_metrics(self, m: Any) -> None:
        """LLMMetrics eines Delta-Aufrufs (auch abgebrochene mit erstem Chunk, livekit meldet sie
        mit cancelled). Eigene Zeile je Aufruf: die Metrik kommt erst am Stream-Ende, oft nach dem
        Turn-Ende; Kosten je Turn = Summe der Aufruf-Zeilen dazwischen."""
        if type(m).__name__ != "LLMMetrics":
            return
        tin = int(getattr(m, "prompt_tokens", 0) or 0)
        cached = int(getattr(m, "prompt_cached_tokens", 0) or 0)
        out = int(getattr(m, "completion_tokens", 0) or 0)
        self.metrics += 1
        self.tok_in += tin
        self.tok_cached += cached
        self.tok_out += out
        usd = 0.0
        with contextlib.suppress(Exception):   # Messung nie ein Grund, den Turn zu verlieren
            usd = self.cost_usd(tin, cached, out)
        log.info("[delta-stream] aufruf in=%d cache=%d out=%d usd=%.5f abgebrochen=%s", tin, cached, out, usd,
                 "ja" if getattr(m, "cancelled", False) else "nein")
        with contextlib.suppress(Exception):
            self._log_sum(m, tin, cached, out, usd)

    def _log_sum(self, m: Any, tin: int, cached: int, out: int, usd: float) -> None:
        """Laufende Summe des Calls: ct/Min Kundenpreis direkt ablesbar (abgerechnet wie live.metric_cost_usd,
        mal Faktor und MwSt aus billing.pricing), dazu echt mit Cache-Preis und Cache-Anteil."""
        from .billing import pricing
        from .live import metric_cost_usd

        self.sum_calls += 1
        self.sum_in += tin
        self.sum_cached += cached
        self.sum_out += out
        self.sum_usd += usd
        self.sum_billed += metric_cost_usd(m)
        mins = max(1e-6, (time.monotonic() - self.t0) / 60)
        kunde_ct = self.sum_billed * pricing.usd_eur() * pricing.factor("normal") * (1 + pricing.vat_rate()) * 100
        log.info("[delta-stream] summe aufrufe=%d ohne_llm=%d in_je=%d cache_anteil=%.2f usd_echt=%.4f "
                 "usd_abgerechnet=%.4f min=%.1f ct_min_roh=%.2f ct_min_kunde=%.2f", self.sum_calls,
                 self.sum_skipped, self.sum_in // self.sum_calls, self.sum_cached / max(1, self.sum_in),
                 self.sum_usd, self.sum_billed, mins, self.sum_billed * 100 / mins, kunde_ct / mins)

    def cost_usd(self, tin: int, cached: int, out: int) -> float:
        """Kostenformel: (Input - Cache) x Input-Preis + Cache x Cache-Preis + Ausgabe x Output-Preis,
        Preise aus live.LLM_PRICES für das Delta-Modell."""
        from .live import llm_prices

        model = self._model_fn() if callable(self._model_fn) else None
        p_in, p_out, p_cache = llm_prices(model)
        return max(0, tin - cached) * p_in + cached * p_cache + out * p_out

    def _log_turn(self, why: str) -> None:
        if not self.calls and not self.flags:
            return
        dur = time.monotonic() - self.started_at if self.started_at is not None else 0.0
        log.info("[delta-stream] turn zu=%s aufrufe=%d abgebrochen=%d flags=%s dauer=%.1fs", why, self.calls,
                 self.aborted, ",".join(self.flags) or "-", dur)
        if self.calls > 8:   # Beobachtung, kein Deckel: Inhaber/Router sehen es im Log
            log.warning("[delta-stream] KOSTEN viele Aufrufe in einem Turn (%d)", self.calls)

    # ----- Ereignisse vom Worker -----
    def on_transcript(self, *, final: bool, text: str | None = None) -> None:
        self._open()
        if not final:
            self.interim = True
            return
        if text is not None:   # Denkpause: endet das letzte fertige Stück ohne Satzzeichen?
            self.open_sentence = not ends_sentence(text)
        if self.committing:   # livekit wartet gerade auf genau dieses Final: gehört zum Commit
            return
        self._vs_drop("text")   # neues fertiges Stück: der vorgezogene Kontext stimmt nicht mehr
        self.new_text, self.interim = True, False
        if self.await_final:   # das nach der Stille geholte letzte Stück: jetzt mit ganzem Satz
            self.await_final = False
            self._act("stille")
            return
        self._act("final")

    def on_user_state(self, *, speaking: bool, ended_at: float | None = None) -> None:
        """ended_at: echtes Sprechende (Wanduhr, UserStateChangedEvent.created_at bei "listening")."""
        was, self.user_speaking = self.user_speaking, speaking
        if speaking:
            self.await_final = False   # er spricht weiter: kein Satzende
            self._vs_drop("spricht")
            if not was and self.spoke_end is not None and self.turn_open:
                # Messwert Reinreden (AGT-R36, nur Zahl): Pause ab echtem Sprechende, nach der er weitersprach
                log.info("[delta-stream] weiter nach pause_ms=%d",
                         round((time.monotonic() - self.spoke_end) * 1000))
            self.silent_since = None
            self.spoke_end = None
            self._tone, self._tone_logged = None, False   # neue Äußerung: neue Messung
        if was and not speaking:
            now = time.monotonic()
            self.silent_since = self.spoke_end = now
            lag = (time.time() - ended_at) if ended_at is not None else None
            if lag is not None and 0.0 < lag <= MAX_BACKDATE_S:
                self.spoke_end = now - lag   # echtes Sprechende, immer gemessen
                log.info("[delta-stream] stille ab sprechende vor_ms=%d", round(lag * 1000))
                if backdate_on():   # Schritt 2, Standard aus: Mindeststille ab Sprechende
                    self.silent_since = self.spoke_end
            if self._flush_fn is not None and self.turn_open and not self.committing:
                try:
                    asked = bool(self._flush_fn())
                except Exception:  # noqa: BLE001
                    asked = False
                if asked:
                    self.await_final = True
                    log.info("[delta-stream] stille: hole letztes Stück (Finalize)")
                    # Bug 29.10. (pulse-pulse-drift-7AU6, 20 Turns ohne Antwort): kam das Final
                    # schon vorher (VAD flatterte), liefert das Finalize nichts mehr und der
                    # Sprachfilter schließt bei flatternder VAD nicht. Nach der Mindeststille
                    # entscheidet Delta deshalb auch ohne Finalize-Ergebnis.
                    self._await_fallback()
                    return
            self._act("stille")

    def _later(self, delay: float, why: str) -> None:
        """Nach der Restwartezeit erneut prüfen; spricht er inzwischen wieder, verfällt es."""
        import asyncio

        since = self.silent_since

        def _go() -> None:
            if not self.user_speaking and self.silent_since == since:
                self._act(why)

        try:
            asyncio.get_running_loop().call_later(delay, _go)
        except RuntimeError:   # keine Loop (reine Logik-Tests): sofort wie bisher
            self.silent_since = None
            self._act(why)

    def _await_fallback(self) -> None:
        import asyncio

        since = self.silent_since

        def _go() -> None:
            if self.await_final and not self.user_speaking and self.silent_since == since:
                self.await_final = False
                self._act("stille")

        # Mindeststille ab dem echten Sprechende (silent_since ist ggf. zurückdatiert), mindestens 0,3 s fürs Finalize
        waited = time.monotonic() - since if since is not None else 0.0
        with contextlib.suppress(RuntimeError):   # reine Logik-Tests ohne Loop: on_gate_closed entscheidet
            asyncio.get_running_loop().call_later(max(min_silence_s() - waited, 0.3), _go)

    def _ack(self) -> str:
        fn = self._router_ack
        if fn is None:
            return ""
        now = time.monotonic()
        last, self._acked_at = self._acked_at, now
        if _hub_on():   # Knotenpunkt: [router] trotz Regel -> nie Stille, immer die kurze Ansage
            last = None
        if last is not None and now - last <= ROUTER_ACK_GAP_S:
            log.info("[delta-stream] router-ansage still (übergabe in folge)")
            return ""
        try:
            return str(fn() or "")
        except Exception:  # noqa: BLE001
            return ""

    def on_gate_closed(self) -> None:
        """Sprachfilter hat nach dem Nachlauf geschlossen: kam nach dem Finalize kein Text mehr,
        war nichts offen, jetzt entscheiden."""
        if self.await_final and not self.user_speaking:
            self.await_final = False
            self._act("stille")

    def on_agent_state(self, *, speaking: bool) -> None:
        if speaking:
            with contextlib.suppress(Exception):   # Messung nie ein Grund, den Turn zu verlieren
                self._log_first_tone()
        if not speaking and self.deferred:
            self.deferred = False
            self._act("nach_ausgabe")

    def _tone_mark(self, src: str) -> None:
        """Quelle des ersten hörbaren Texts seit dem Sprechende vormerken (nur die erste zählt). Nur Messung."""
        if self._tone is None and src in ERSTER_TON_QUELLEN:
            self._tone = src

    def tone_mark(self, src: str) -> None:
        """Für feste Sätze, die nicht durch wrap() laufen (relay.say_handoff_direct): vor session.say rufen."""
        self._tone_mark(src)

    def _log_first_tone(self) -> None:
        """Ausgabe beginnt (agent_state speaking): genau eine Zeile je Sprechende, nur Enum und ms, nie Text."""
        if self._tone_logged or self._tone is None or self.spoke_end is None:
            return
        self._tone_logged = True
        log.info("[delta-stream] erster_ton quelle=%s ms=%d", self._tone,
                 round((time.monotonic() - self.spoke_end) * 1000))

    def _open(self) -> None:
        if not self.turn_open:
            self.turn_open = True
            self.started_at = time.monotonic()

    def _act(self, why: str) -> None:
        if self.committing:
            return
        # Übergang (Produktentscheidung 29.10., bis die Satzende-Erkennung fertig ist): Delta entscheidet erst
        # nach mindestens min_silence_s Stille nach Inhabers Sprechende, nie während er spricht.
        ms = min_silence_s()
        if ms > 0 and getattr(self, "open_sentence", False):
            ms += think_pause_s()   # Satz offen (kein Satzzeichen): Denkpause abwarten (Abnahme D2)
        if ms > 0 and why in ("final", "stille") and self.turn_open:
            if self.user_speaking:
                return   # Teiltext mitten im Sprechen: auf die Stille warten
            rem = ms - (time.monotonic() - (self.silent_since or 0.0))
            if self.silent_since is not None and rem > 0:
                with contextlib.suppress(Exception):   # Vorstart nie ein Grund, den Commit nicht zu planen (D2)
                    self._vorstart(rem)
                self._later(rem, why)
                return
        if self.turn_open and self._agent_speaking():
            self.deferred = True   # hörbare Ausgabe: nie per Commit abschneiden, nur VAD-Barge-in
            log.info("[delta-stream] update wartet auf Ausgabe-Ende (grund=%s)", why)
            return
        if self.new_text or (self.interim and why != "final"):
            self._commit(why)
            return
        if (why != "final" and self.turn_open and self.inflight is None and not self.user_speaking
                and self.last_flag in (SCHWEIGEN, KURZ) and not self.last_silent):
            self._redecide(why)

    def _vorstart(self, rem: float) -> None:
        """LLM-Anfrage vorziehen (vorstart.py): spätestens VORSTART_LEAD_S vor der Freigabe, höchstens einmal je
        Stille, nur mit fertigem Text (kein offenes Interim, kein ausstehendes Finalize) und ohne laufenden Aufruf.
        Commit, Entscheidung und Ton bleiben bei der Freigabe (_later)."""
        fn = self.vorstart_fn
        since = self.silent_since
        if fn is None or since is None or self._vs_since == since:
            return
        if not self.new_text or self.interim or self.committing or self.await_final or self.inflight is not None:
            return
        from . import vorstart  # noqa: PLC0415

        if not vorstart.enabled() or self._agent_speaking():
            return
        self._vs_since = since

        def _go() -> None:
            if (self.user_speaking or self.silent_since != since or self.committing or self.interim
                    or not self.new_text or self.await_final or self.inflight is not None or self._agent_speaking()):
                return
            try:
                fn()
            except Exception as e:  # noqa: BLE001  Vorstart nie ein Grund, den Turn zu verlieren
                log.warning("[delta-stream] vorstart %s", type(e).__name__)

        import asyncio

        wait = rem - vorstart.lead_s()
        if wait <= 0:
            _go()
            return
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().call_later(wait, _go)

    def _vs_drop(self, why: str) -> None:
        fn = self.vorstart_drop
        if fn is not None:
            with contextlib.suppress(Exception):
                fn(why)

    def _agent_speaking(self) -> bool:
        try:
            return bool(self._speaking_fn())
        except Exception:  # noqa: BLE001
            return False

    def _commit(self, why: str) -> None:
        self.commit_has_interim = self.interim   # vor dem Zurücksetzen: entscheidet, wie lange livekit nachwartet
        self.new_text = self.interim = False
        self.want = True
        self.committing = True
        log.info("[delta-stream] update grund=%s laufend=%s", why, "ja" if self.inflight is not None else "nein")
        try:
            fut = self._commit_fn()
        except Exception as e:  # noqa: BLE001
            self.committing = self.want = False
            log.warning("[delta-stream] commit %s", type(e).__name__)
            return
        if fut is None or not hasattr(fut, "add_done_callback"):
            self.committing = False
            return
        self._commit_n += 1
        n = self._commit_n
        fut.add_done_callback(lambda f, n=n: self._committed(f, n))
        # Sicherheitsnetz (clear-pulse-bold-ZBLH 06.11., livekit 1.8.11): sprach der Nutzer direkt
        # beim Commit weiter, kam dessen Abschluss nie; committing blieb True und jedes weitere Update
        # endete still in _act (6 min ohne Antwort). Nach COMMIT_STUCK_S gilt der Commit als verloren.
        import asyncio

        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().call_later(COMMIT_STUCK_S, self._commit_watch, n)

    def _commit_watch(self, n: int) -> None:
        if not self.committing or self._commit_n != n:
            return
        log.warning("[delta-stream] commit ohne Abschluss nach %.0f s, gebe frei", COMMIT_STUCK_S)
        self.committing = False
        self.new_text = True    # das noch nicht entschiedene Gesagte neu einsammeln
        if not self.user_speaking:
            self._act("stille")

    def reopened(self) -> None:
        """livekit hat einen abgebrochenen Commit wieder geöffnet und hält noch Text (install, Zweitreview #974 B1):
        bei der nächsten Stille neu einsammeln, auch wenn kein neues Final mehr kommt."""
        self.committing = False
        self.new_text = True
        if not self.user_speaking:
            self._act("stille")

    def _committed(self, _fut: Any, n: int | None = None) -> None:
        if n is not None and n != self._commit_n:
            return   # veralteter Commit (Watchdog hat schon freigegeben)
        self.committing = False
        if self.new_text:   # Final kam nach dem Einsammeln: eigenes Update
            self._act("final")

    def _redecide(self, why: str) -> None:
        self.want = True
        log.info("[delta-stream] update grund=%s ohne neuen Text", why)
        try:
            self._redecide_fn()
        except Exception as e:  # noqa: BLE001
            self.want = False
            log.warning("[delta-stream] redecide %s", type(e).__name__)

    # ----- llm_node -----
    def mark(self, msg: Any) -> None:
        """on_user_turn_completed lief durch (kein fester Befehl): die Antwort auf genau diese
        Nutzer-Nachricht ist das Update (livekit behält ihre id im Antwort-Kontext)."""
        self.want_id = getattr(msg, "id", None) if self.want else None

    def claim(self, items: list) -> bool:
        """Ist dieser llm_node-Aufruf ein Update? Antwort auf die markierte Nutzer-Nachricht (Commit)
        oder Nach-Entscheidung (REDECIDE-Zeile unter den letzten System-Zeilen); andere
        generate_reply-Aufrufe (Takt, Ansagen) nie."""
        for i in reversed(items):
            if getattr(i, "role", None) not in ("system", "developer"):
                break
            if is_redecide(i):
                self.want, self.want_id = False, None
                return True
        last_user = next((i for i in reversed(items) if getattr(i, "role", None) == "user"), None)
        ok = bool(self.want and self.want_id is not None and getattr(last_user, "id", None) == self.want_id)
        self.want, self.want_id = False, None
        return ok

    def unclaim(self) -> None:
        """on_user_turn_completed hat den Turn selbst erledigt (fester Befehl, StopResponse)."""
        self.want, self.want_id = False, None

    def note_text(self, text: str | None) -> None:
        """Vor dem Aufruf: nur festhalten, ob der Text der Person mit einem Satzzeichen endet (für das
        Messfeld in decided). Der Text selbst wird nicht gespeichert."""
        self.text_ends_sentence = None if text is None else ends_sentence(text)


    def continues(self, text: str | None) -> bool:
        """Satz läuft offensichtlich weiter: VAD meldet Sprache und der letzte Teiltext endet ohne
        Satzzeichen. Dann lohnt kein LLM-Aufruf (Delta schwiege), die Stille entscheidet neu."""
        return self.user_speaking and not ends_sentence(text)

    def skip(self) -> None:
        """Update ohne LLM-Aufruf entschieden (continues): schweigen, Turn bleibt offen. Ein noch
        laufender Vorgänger wird von livekit durch den Commit abgebrochen."""
        self._open()
        if self.inflight is not None:
            self.aborted += 1
            self.inflight = None
        self.sum_skipped += 1
        self.call_silent = False
        self.last_flag, self.last_silent = SCHWEIGEN, False
        self.flags.append(SCHWEIGEN)
        log.info("[delta-stream] entscheidung=schweigen ohne_llm grund=satz_laeuft")
        if self.on_flag is not None:   # Minutenzeile (minutelog.py), nur Zähler
            self.on_flag(SCHWEIGEN)

    def start(self) -> int:
        self._open()
        self._n += 1
        if self.inflight is not None:   # Vorgänger wird gerade von livekit abgebrochen
            self.aborted += 1
        self.inflight = self._n
        self.call_silent = not self.user_speaking
        self.call_vorstart = False   # setzt relay._delta_llm, wenn es den Vorstart übernimmt
        self.calls += 1
        return self._n

    def abort(self, n: int) -> None:
        if self.inflight == n:
            self.inflight = None
            self.aborted += 1

    def decided(self, n: int | None, flag: str) -> None:
        if n is not None and self.inflight != n:
            return   # überholter Aufruf
        self.inflight = None
        self.last_flag, self.last_silent = flag, self.call_silent if n is not None else True
        self.flags.append(flag)
        # satzzeichen: endete der Text der Person, über den Delta hier entschieden hat, mit einem Satzzeichen
        # (ends_sentence)? Messfeld 08.12.: Delta redet in Denkpausen hinein; in der Messung mit dem echten
        # Modell entschied der Punkt aus dem STT fast allein. Nur ja/nein/unbekannt, nie Text, nie Länge.
        end = getattr(self, "text_ends_sentence", None)
        log.info("[delta-stream] entscheidung=%s aufruf=%d stille=%s satzzeichen=%s", flag, self.calls,
                 "ja" if self.last_silent else "nein", "unbekannt" if end is None else "ja" if end else "nein")
        if self.on_flag is not None:   # Minutenzeile (minutelog.py), nur Zähler
            self.on_flag(flag)
        if flag in (ANTWORT, KURZ):
            self._acked_at = None   # Delta spricht wieder selbst: nächste Übergabe sagt Bescheid
        if flag in (ANTWORT, KURZ) or (flag == SCHWEIGEN and self.last_silent):
            self.reacted_at = time.monotonic()   # gleiche Uhr wie relay._now (Loop-Zeit)
        if flag in (ANTWORT, ROUTER):
            self.close(flag)
            return
        # Stille begann während des Aufrufs, der noch "spricht" annahm: neu entscheiden
        if not self.last_silent and not self.user_speaking and not self.new_text:
            self._act("stille")

    def fixed(self) -> None:
        """Feste Antwort aus Code (Verlauf, Board-Update, Stand) statt LLM: Turn ist zu."""
        self.decided(None, ANTWORT)

    def close(self, why: str) -> None:
        self._vs_drop("turn_zu")   # fester Befehl/Antwort aus Code: der Vorstart wird nicht mehr gebraucht
        self._log_turn(why)
        self._reset_turn()
        self.turn_open = False
        self.open_sentence = False
        self.last_flag, self.last_silent = None, False
        fn = self._close_fn
        if callable(fn):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                log.warning("[delta-stream] weiterleitung %s", type(e).__name__)

    async def wrap(self, stream: Any, n: int):  # noqa: ANN201
        """Wie _wrap; Knotenpunkt-Sicherheitsnetz (Live 10.11.): wählte das Modell [router] und kam danach
        weder Text noch Werkzeug, fragt Delta nach dem Zuständigen statt zu schweigen oder eine Weitergabe
        zu behaupten ("Ich gebe das an den Router weiter" stimmte im Knotenpunkt nie)."""
        self._hub_router = False
        self._suppress = False
        out = False
        inner = self._wrap(stream, n)
        try:
            async for x in inner:
                if isinstance(x, str):
                    out = out or bool(x.strip())
                    if x.strip():
                        self._tone_mark(self._llm_tone())
                else:
                    d = getattr(x, "delta", None)
                    out = out or bool(getattr(d, "content", None) or getattr(d, "tool_calls", None)) or d is None
                    if (getattr(d, "content", None) or "").strip():
                        self._tone_mark(self._llm_tone())
                yield x
        finally:
            await inner.aclose()   # Abbruch von außen schließt den inneren Stream (zählt abgebrochen)
        if self._hub_router and not out and not self._suppress:
            log.info("[delta-stream] knotenpunkt router ohne ziel: rueckfrage")
            self._tone_mark(QUITTUNG_TON)
            yield HUB_NO_TARGET_EN if _lang_en() else HUB_NO_TARGET

    def _llm_tone(self) -> str:
        """Modelltext: "vorstart", wenn der Strom ein übernommener Vorstart ist (call_vorstart) oder der Aufruf
        startete, während die Person noch sprach (call_silent falsch); sonst "llm"."""
        return VORSTART_TON if self.call_vorstart or not self.call_silent else LLM_TON

    def _hand_over(self, flag: str) -> None:
        """Bei [antwort]: Übernimmt der eigene Agent? Dann Text dieses Aufrufs unterdrücken. Vermerkt und quittiert
        wird erst am Stromende (_hand_over_end), und nur, wenn kein Werkzeug kam. Fehler: wie bisher."""
        if flag != ANTWORT or self.defer is None:
            return
        try:
            self._suppress = self.defer(self.delta_named) is True
        except Exception:  # noqa: BLE001
            self._suppress = False

    def _hand_over_end(self, saw_tool: bool) -> str:
        """Stromende: Text war unterdrückt und Delta hat kein Werkzeug benutzt -> Abgabe vermerken, Quittung."""
        if not self._suppress or saw_tool:
            return ""
        self.handed_to_agent += 1
        ack = ""
        if self.defer_commit is not None:
            try:
                ack = str(self.defer_commit() or "")
            except Exception:  # noqa: BLE001
                ack = ""
        log.info("[delta-stream] antwort an_agent quittung=%s", "ja" if ack else "nein")
        return ack

    async def _wrap(self, stream: Any, n: int):  # noqa: ANN202
        """LLM-Stream eines Updates: Marke lesen, bei schweigen/router sofort schließen (keine
        weiteren Ausgabe-Tokens), sonst den Text ohne Marke weiterreichen. Abbruch von außen
        (neues Update) zählt als abgebrochen."""
        from livekit.agents import llm as lk_llm

        p = FlagParser()
        done = drain = saw_tool = False
        try:
            async for chunk in stream:
                if isinstance(chunk, str):
                    flag, text = p.feed(chunk)
                    if flag is None:
                        continue
                    if flag == ROUTER and _hub_on():
                        flag, self._hub_router = ANTWORT, True   # Knotenpunkt: kein Router, ask_agent kann noch kommen
                    if not done:
                        done = True
                        self.decided(n, flag)
                        self._hand_over(flag)
                    if flag in (SCHWEIGEN, ROUTER):
                        drain = True
                        ack = self._ack() if flag == ROUTER else ""
                        if ack:
                            self._tone_mark(QUITTUNG_TON)   # fester Satz aus Code, kein Modelltext
                            yield ack
                        return
                    if text and not self._suppress:
                        yield text
                    continue
                delta = getattr(chunk, "delta", None) if isinstance(chunk, lk_llm.ChatChunk) else None
                if delta is None:
                    yield chunk
                    continue
                if getattr(delta, "tool_calls", None):
                    saw_tool = True   # Delta handelt per Werkzeug: am Ende nichts mehr an den Agenten abgeben
                if p.flag is None and getattr(delta, "tool_calls", None) and not (delta.content or ""):
                    p._done(ANTWORT, "")   # Werkzeug statt Text: Delta handelt (z. B. ask_agent)
                if delta.content or p.flag is None:
                    flag, text = p.feed(delta.content or "")
                    if flag is None:
                        continue
                    if flag == ROUTER and _hub_on():
                        flag, self._hub_router = ANTWORT, True   # Knotenpunkt: kein Router, ask_agent kann noch kommen
                    if not done:
                        done = True
                        self.decided(n, flag)
                        if not (getattr(delta, "tool_calls", None) and not text):   # reiner Werkzeug-Aufruf: nie
                            self._hand_over(flag)
                    if flag in (SCHWEIGEN, ROUTER):
                        drain = True
                        ack = self._ack() if flag == ROUTER else ""
                        if ack:
                            self._tone_mark(QUITTUNG_TON)   # fester Satz aus Code, kein Modelltext
                            yield ack
                        return
                    chunk = chunk.model_copy(update={"delta": delta.model_copy(
                        update={"content": "" if self._suppress else text})})
                elif self._suppress and delta.content:
                    chunk = chunk.model_copy(update={"delta": delta.model_copy(update={"content": ""})})
                yield chunk
            flag, text = p.flush()
            if not done:
                done = True
                self.decided(n, flag)
                if not saw_tool:
                    self._hand_over(flag)
            if flag in (KURZ, ANTWORT) and text and not self._suppress:
                yield text
            if (ack := self._hand_over_end(saw_tool)):
                self._tone_mark(QUITTUNG_TON)   # Quittung der Abgabe: kommt erst am Stromende
                yield ack
        finally:
            if not done:
                self.abort(n)
            if drain:
                self._drain(stream)
            else:
                await _aclose(stream)

    def _drain(self, stream: Any) -> None:
        """schweigen/router: nichts mehr weiterreichen, den Stream aber im Hintergrund zu Ende lesen,
        damit livekit die letzte usage (mit cached_content_token_count) bekommt. Fehler still."""
        import asyncio

        async def run() -> None:
            with contextlib.suppress(Exception):
                async for _ in stream:
                    pass
            await _aclose(stream)

        try:
            task = asyncio.get_running_loop().create_task(run())
        except RuntimeError:
            return
        self._drains.add(task)
        task.add_done_callback(self._drains.discard)


async def _aclose(stream: Any) -> None:
    close = getattr(stream, "aclose", None)
    if callable(close):
        with contextlib.suppress(Exception):
            await close()


def install() -> None:
    """livekit-agents 1.8.3 ignoriert im manual-Modus jedes VAD-Ereignis (on_vad_inference_done:
    kein Barge-in, _user_silence_event bleibt stehen). Mit Delta-Strom bleibt Barge-in über die
    VAD wie bisher: ab interruption.min_duration (relay.barge_min_s) unterbricht Sprache die
    laufende hörbare Ausgabe. Idempotent; Version ist gepinnt, test_deltastream prüft gegen die Library."""
    from livekit.agents.voice import agent_activity

    cls = agent_activity.AgentActivity
    if getattr(cls.on_vad_inference_done, "_vh_stream", False):
        return
    orig = cls.on_vad_inference_done

    def on_vad_inference_done(self, ev):  # noqa: ANN001, ANN202
        if getattr(self, "_turn_detection", None) != "manual" or not enabled():
            return orig(self, ev)
        self._interruption_by_audio_activity_enabled = True
        # nur hörbare Ausgabe abbrechen: eine schon entschiedene, noch stumme Antwort wartet auf die
        # Stille (livekit _user_silence_event); spricht er mit neuen Worten weiter, bricht der Commit sie ab
        if (ev.speech_duration >= self._session.options.interruption["min_duration"]
                and getattr(self._session, "agent_state", None) == "speaking"):
            self._interrupt_by_audio_activity()
        if ev.speaking and ev.raw_accumulated_silence <= self.min_endpointing_delay / 2:
            self._user_silence_event.clear()
        else:
            self._user_silence_event.set()

    on_vad_inference_done._vh_stream = True  # type: ignore[attr-defined]
    cls.on_vad_inference_done = on_vad_inference_done
    _install_reopen_on_speech()


REOPEN_LIVEKIT_VERSION = "1.8.11"   # gegen diese Version geprüft (audio_recognition.py:1157/1220/1488/1926)


def _install_reopen_on_speech() -> None:
    """Verklemmung nach commit_user_turn (Live 12.11. flux-lucid-orbit-T4LC, 06.11. clear-pulse-bold-ZBLH):
    livekit 1.8.11 setzt nach Ablauf von transcript_timeout `_user_turn_committed = True` und startet den
    Abschluss-Task. Beginnt der Mensch in diesem Fenster wieder zu sprechen, bricht `_on_vad_event` den Task ab
    (audio_recognition.py:1488), aber nur dessen Ende setzt den Merker zurück (:1926). Danach verwirft livekit im
    manual-Modus jedes Final still (:1220-1231), der Delta-Strom committet ohne neuen Text nie wieder: bis
    Call-Ende kommt nichts mehr an. Fix: bei Sprechbeginn mit gesetztem Merker den Turn wieder öffnen (Merker
    zurück), sichtbar im Log. Idempotent; test_deltastream prüft gegen die echte AudioRecognition."""
    from livekit.agents import __version__ as lk_version
    from livekit.agents import vad as lk_vad
    from livekit.agents.voice import audio_recognition

    if lk_version != REOPEN_LIVEKIT_VERSION:   # Review #974: nur gegen die geprüfte Version patchen, laut
        log.warning("[delta-stream] turn-reopen-patch AUS: livekit-agents %s statt %s geprüft, Verklemmung möglich",
                    lk_version, REOPEN_LIVEKIT_VERSION)
        return
    ar_cls = audio_recognition.AudioRecognition
    if getattr(ar_cls._on_vad_event, "_vh_reopen", False):
        return
    orig_vad = ar_cls._on_vad_event

    async def _on_vad_event(self, ev):  # noqa: ANN001, ANN202
        reopen = (ev.type == lk_vad.VADEventType.START_OF_SPEECH
                  and getattr(self, "_turn_detection_mode", None) == "manual"
                  and getattr(self, "_user_turn_committed", False))
        await orig_vad(self, ev)
        if reopen and getattr(self, "_user_turn_committed", False):
            self._user_turn_committed = False
            # Der Satz davor ist nicht verloren: der abgebrochene Abschluss-Task kam nie bis on_end_of_turn, das
            # Leeren von _audio_transcript (audio_recognition.py:1905) lief nicht; er geht mit dem nächsten Commit mit
            held = len(getattr(self, "_audio_transcript", "") or "")
            log.warning("[delta-stream] turn wieder offen: Sprechbeginn nach Commit, gehaltener Text len=%d geht mit dem "
                        "nächsten Commit", held)
            # Zweitreview #974 B1: war es nur ein Geräusch (kein neues Final), käme nie ein neuer Commit; der Delta-Strom
            # soll den gehaltenen Text bei der nächsten Stille selbst wieder einsammeln
            ds = getattr(getattr(getattr(self, "_hooks", None), "_agent", None), "delta_stream", None)
            if held and ds is not None:
                with contextlib.suppress(Exception):
                    ds.reopened()

    _on_vad_event._vh_reopen = True  # type: ignore[attr-defined]
    _on_vad_event._vh_orig = orig_vad  # type: ignore[attr-defined]  (Test: Positivkontrolle gegen das Original)
    ar_cls._on_vad_event = _on_vad_event
