"""Deterministischer Filter für Deltas eigene Sätze vor der TTS (Normal), Produktentscheidung 07.10.2026.

Live-Beobachtung (Normal, Inhaber + Claude über die Bridge): Delta schob ständig
"Moment, Claude schaut." ein, auch wenn nichts passierte, und erfand Handlungen wie
"Ich leite das an dein Team weiter". Code entscheidet, kein Modellurteil:

1. Wartesatz (core.is_wait_line) nur, wenn ein Operator den Turn tatsächlich bearbeitet
   (RelayAgent.operator_handling), der Nutzer mehr als Füllwörter oder einen Stopp gesagt
   hat (userstop.py), höchstens einer je WAIT_MIN_GAP_S und nie zweimal hintereinander
   ohne neuen Inhalt dazwischen (WaitThrottle). Sonst fällt er weg: Delta schweigt.
2. Erfundene Handlungen (weiterleiten, an dein Team, Bescheid geben, Ticket, E-Mail,
   Zusammenfassung schicken, ich melde mich, notiert; DE/EN) fallen satzweise weg, außer
   ein Operator hat dieselbe Art Handlung per operator.say gesagt.
3. Dedupe (Produktentscheidung 08.10.2026, keen-pulse-clear-AE2J): ein Satz, dessen Kernbegriffe zu
   mindestens VOICEHOOK_DELTA_DEDUPE (Default 0.6) in Operator-Aussagen der letzten
   Minuten stehen, fällt weg; der Nutzer hat ihn schon gehört. Nicht, wenn der Nutzer
   ausdrücklich um Wiederholung bittet (asks_repeat).
4. Prompt-Leak (Live-Call 20.10.2026): gibt ein Satz Kern, Regeln, [System]-Vorgaben oder
   interne Kontextzeilen preis (promptleak.leaks_prompt), fällt er und der Rest der Antwort weg.
5. Nummernliste (Live-Bug 21.10.2026, P1 22.10.): liest ein Satz eine Aufzählung von Zahlen,
   mehr als zwei Zahlen, eine Tabelle oder eine ID vor (numlist.speaks_number_list), fällt er weg;
   einmal je Antwort kommt stattdessen "Details auf der Karte.". Eine Marke "1." am Satzanfang
   bzw. nach Doppelpunkt ist kein Satzende, damit der Punkt der Aufzählung als Ganzes beurteilt wird.
6. Selbstprüfung (Live-Call 21.10.2026, selfcheck.py): Handgriff-Teilsätze ("Moment, ich schau
   kurz", "Ich habe den Befehl abgesetzt") und rohe Tool-Namen fallen weg, Ergebnisse bleiben
   (results_only); ein Satz, den ein anderer Agent im Raum in den letzten 90 s schon gesagt
   hat, fällt weg (peer_repeats, selfcheck.repeats_peer).

Satzweise und stream-sicher: Text wird bis zum Satzende gehalten (die TTS segmentiert
ohnehin nach Sätzen), ein Satz über Chunk-Grenzen wird als Ganzes beurteilt.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterable

from . import ttsflush
from .claimcheck import is_stand_line, says_done
from .core import is_wait_line
from .userstop import is_filler, stop_intent

logger = logging.getLogger("voicehook.outfilter")

WAIT_MIN_GAP_S = 20.0  # höchstens ein Wartesatz je 20 s


class WaitThrottle:
    """Höchstens ein Wartesatz je `gap_s`, nie zwei ohne neuen Inhalt dazwischen."""

    def __init__(self, gap_s: float = WAIT_MIN_GAP_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.gap_s = gap_s
        self.clock = clock
        self.last: float | None = None
        self.fresh = True  # seit dem letzten Wartesatz wurde echter Inhalt gesprochen

    def allowed(self) -> bool:
        if self.last is None:
            return True
        return self.fresh and self.clock() - self.last >= self.gap_s

    def waited(self) -> None:
        self.last = self.clock()
        self.fresh = False

    def content(self) -> None:
        """Echter Inhalt gesprochen (Deltas Antwort oder operator.say)."""
        self.fresh = True


def wait_allowed(throttle: WaitThrottle, handling: bool, user_text: str | None) -> bool:
    """Darf in dieser Antwort ein Wartesatz kommen? Rein deterministisch."""
    if not handling or not isinstance(user_text, str):
        return False
    if is_filler(user_text) or stop_intent(user_text):
        return False
    return throttle.allowed()


# ----- erfundene Handlungen ---------------------------------------------------------
# Je Art ein Muster. Erste Person ("ich", "wir", "I", "we") bzw. die 1.-Person-Verbform,
# damit Board-Auskünfte über den Agenten ("Claude hat die Mail geschickt") durchgehen.
_I = re.IGNORECASE
_ME = r"\b(?:ich|wir)\b"
_EN_ME = r"\b(?:i|we)(?:'ll|'ve|'m|'d|\s+will|\s+have|\s+am|\s+are|\s+would)?\b"
_SEND_DE = r"(?:schicke|schick|schicken|sende|senden|verschicke|verschicken|maile|mailen)"
INVENTED: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("forward", re.compile(
        r"\bleite(?:n)?\b[^.!?]{0,50}\bweiter\b|" + _ME + r"[^.!?]{0,40}\bweiter(?:zu)?(?:ge)?leit\w*|"
        + _EN_ME + r"[^.!?]{0,30}\b(?:forward\w*|escalat\w*|pass\w*\s+(?:this|that|it)\s+(?:on|along))",
        _I)),
    ("pass_on", re.compile(
        r"\bgebe?\b[^.!?]{0,50}\bweiter\b|" + _ME + r"[^.!?]{0,40}\bweiter(?:zu)?(?:ge)?geb\w*", _I)),
    ("team", re.compile(
        r"\ban\s+(?:dein|das|euer|ihr|unser|sein)\w*\s+team\b|\bto\s+(?:your|the|our)\s+team\b", _I)),
    ("send", re.compile(
        _ME + r"\s+(?:\w+\s+){0,3}" + _SEND_DE + r"\b|\b" + _SEND_DE + r"\s+ich\b|"
        + _ME + r"\s+(?:hab\w*|habe)\b[^.!?]{0,40}\b(?:geschickt|gesendet|verschickt|gemailt)\b|"
        + _EN_ME + r"\s+(?:\w+\s+){0,2}(?:send\w*|sent|e-?mail\w*)\s+(?:you|it|them|him|her|a|an|the)\b",
        _I)),
    ("callback", re.compile(
        _ME + r"\s+meld\w*\s+(?:mich|uns)\b|\bmelde\s+(?:mich|ich\s+mich)\b|"
        + _EN_ME + r"\s+(?:\w+\s+){0,2}(?:get\w*\s+back\s+to\s+you|follow\w*\s+up|reach\w*\s+out)\b",
        _I)),
    ("notify", re.compile(
        _ME + r"[^.!?]{0,40}\bbescheid\b|\bgebe?\s+[^.!?]{0,30}\bbescheid\b|"
        + _EN_ME + r"\s+(?:\w+\s+){0,2}(?:let\s+\w+\s+know|inform(?:s|ed|ing)?|notif(?:y|ied|ying))\b",
        _I)),
    ("ticket", re.compile(
        _ME + r"\s+(?:\w+\s+){0,3}(?:leg|erstell|eröffn|mach|aufmach)\w*\b[^.!?]{0,30}\bticket|"
        r"\bticket\w*\s+(?:ist|wurde|is|was|has\s+been)\s+(?:\w+\s+)?"
        r"(?:angelegt|erstellt|eröffnet|aufgemacht|created|opened|filed|logged)\b|"
        + _EN_ME + r"\s+(?:\w+\s+){0,2}(?:creat|open|fil|log|rais)\w*\s+(?:a|an|the)\s+(?:\w+\s+)?ticket",
        _I)),
    ("summary", re.compile(
        r"\bzusammenfassung\b[^.!?]{0,40}\b(?:zukommen|geschickt|gesendet)\b|"
        r"\b(?:schick|send)e?\b[^.!?]{0,30}\bzusammenfassung\b|"
        + _EN_ME + r"\s+(?:\w+\s+){0,3}(?:send|sent|email|mail)\w*\b[^.!?]{0,30}\bsummary\b", _I)),
    ("noted", re.compile(
        _ME + r"[^.!?]{0,30}\b(?:notier\w*|vermerk\w*|aufgeschrieben)\b|"
        r"\b(?:ist|wurde|hab\w*)\s+notiert\b|^\W*notiert\b|"
        + _EN_ME + r"\s+(?:\w+\s+){0,2}(?:noted|written\s+(?:it|that)\s+down)\b", _I)),
)


# Arten, die eine Weitergabe an den Agenten zusagen ("ich gebe/leite das weiter"): die macht der Code wahr
HANDOFF_PROMISES = frozenset({"pass_on", "forward"})

# Antwort des Absage-Netzes (relay.refusal_handoff, Karte XXXXXXXX): die Absage geht unverändert durch, kein Ersatz.
# Entschieden wird dort (eine Stelle); der Filter verwirft den Satz dann nicht, auch nicht als Wiederholung.
KEEP = "\x00keep"


class Hold(str):
    """Antwort des Absage-Netzes: Satz halten, bis die Wissenssuche fertig ist (Review #1152). Der Filter legt
    die gehaltenen Absagen in `texts` ab und verwirft sie ohne Ersatz; danach spricht relay._no_agent die Antwort aus
    dem Wissen, den ehrlichen Satz bzw. die gehaltene Absage. Nie Stille."""

    def __new__(cls) -> Hold:
        obj = super().__new__(cls, "\x00hold")
        obj.texts = []
        obj.durch = False   # Suche fertig, kein Treffer: weitere Absagen gehen unverändert durch
        return obj


def _is_line(line: str | None) -> bool:
    """Echter Ersatzsatz (kein KEEP, kein Hold)."""
    return line is not None and line != KEEP and not isinstance(line, Hold)


def invented_kinds(sentence: str) -> set[str]:
    """Arten erfundener Handlungen in `sentence` (leer: keine)."""
    return {kind for kind, rx in INVENTED if rx.search(sentence)}


# ----- Einlade-Aufforderung bei anwesendem Agenten (Live, Produktentscheidung 07.10.2026) ---------
# Raum solid-quiet-vivid-T24P: Claude war im Call, Delta sagte trotzdem "Hol jetzt mal deine
# KI dazu ... über den Einladungslink" (Werksrolle vom Start bleibt in Geminis Kontext).
# Code entscheidet: diese Muster bei anwesendem Agenten = Delta wird sofort unterbrochen.
_KI = r"(?:ki|ai|agent\w*|claude(?:\s+code)?|hermes|codex)"
INVITE_PITCH: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bhol\w*\s+(?:\w+\s+){0,4}" + _KI + r"\b.{0,30}?\bdazu", _I),  # hol … KI dazu
    re.compile(r"\beinladungs-?link", _I),                                       # Einladungslink
    re.compile(r"\blad\w*\s+(?:\w+\s+){0,4}" + _KI + r"\b.{0,30}?\bein\b", _I),  # lade … KI ein
    re.compile(_KI + r"\s+(?:\w+\s+){0,2}(?:einladen|dazuholen|dazu\s+holen|hinzuf(?:ü|ue)gen)", _I),
    re.compile(r"\binvite\s+(?:\w+\s+){0,2}" + _KI + r"\b", _I),                    # invite your AI
    re.compile(r"\binvite\s+link\b", _I),
    re.compile(r"\b(?:add|bring)\s+(?:in\s+)?your\s+(?:\w+\s+)?" + _KI + r"\b", _I),  # add your AI
)


def is_invite_pitch(text: str) -> bool:
    """Fordert `text` dazu auf, eine KI einzuladen/dazuzuholen? Deterministisch, DE/EN."""
    return bool(text) and any(rx.search(text) for rx in INVITE_PITCH)


# ----- Dedupe: schon Gehörtes nicht wiederholen (Produktentscheidung 08.10.2026) -----------------
DEDUPE_DEFAULT = 0.6   # Anteil Kernbegriffe des Satzes, die in Operator-Aussagen stehen
DEDUPE_MIN_STEMS = 3   # kürzere Sätze ("Ja, genau.") nie als Wiederholung werten
DEDUPE_WINDOW_S = 300.0  # Operator-Aussagen der letzten 5 Minuten


def dedupe_threshold() -> float:
    """VOICEHOOK_DELTA_DEDUPE (Default 0.6); > 1 = aus."""
    import os

    try:
        v = float(os.environ.get("VOICEHOOK_DELTA_DEDUPE", ""))
    except ValueError:
        return DEDUPE_DEFAULT
    return v if v > 0 else DEDUPE_DEFAULT


def repeats_operator(sentence: str, said: Iterable[str]) -> bool:
    """Wiederholt `sentence` Operator-Aussagen aus `said`? Kernbegriffe wie bei
    relay.say_covered (Wortstamm, ohne Füllwörter), mindestens DEDUPE_MIN_STEMS."""
    from .relay import _stems, say_covered  # relay importiert dieses Modul

    texts = [t for t in said if t]
    if not texts or len(_stems(sentence)) < DEDUPE_MIN_STEMS:
        return False
    return say_covered(sentence, texts, dedupe_threshold())


# Ausdrücklicher Wunsch nach Wiederholung/Zusammenfassung (Regel 7 "nochmal"), DE/EN.
_REPEAT = re.compile(
    r"\bnoch\s*(?:ein)?mal\b|\bwiederhol|\bwie\s+bitte\b|\bzusammenfass|\bfass\w*\s.{0,30}zusammen"
    r"|\bwas\s+(?:hat|hast)\s+(?:\w+\s+){0,2}gesagt|\bwas\s+sagte\b"
    r"|\bnicht\s+(?:richtig\s+|ganz\s+)?(?:verstanden|mitbekommen|gehört)"
    r"|\brepeat\b|\bsay\s+(?:that|it)\s+again\b|\bwhat\s+did\s+(?:\w+\s+){0,2}say\b"
    r"|\bsumm?ari[sz]e\b|\bcome\s+again\b|\bpardon\b"
    r"|\b(?:didn't|did\s+not|couldn't|could\s+not)\s+(?:quite\s+)?(?:catch|hear|get)\b"
    r"|\bone\s+more\s+time\b|\bagain\s*\??\s*$",
    re.IGNORECASE,
)


# Beschwerde über Wiederholung ist KEINE Bitte darum; nur was sich auf Deltas Verhalten bezieht
# (Review #895: „Kannst du das nicht nochmal sagen?“ bleibt eine Bitte) (Produktentscheidung 09.11., ember-orbit-pulse-BBJ6: „Wieso
# wiederholt sich Delta hier das 37. Mal?“ schaltete die Dedupe ab, Delta entschuldigte sich und sagte
# sofort denselben Satz wieder).
_REPEAT_COMPLAINT = re.compile(
    r"\bwiederhol\w*\s+(?:dich|sich|euch|mich)\b|\b(?:dich|sich)\s+(?:\w+\s+){0,3}wiederhol"
    r"|\b(?:hör|hoer|hört|hoert)\w*\s+(?:\w+\s+){0,3}auf\b[^.!?]{0,30}\bwiederhol"
    r"|\brepeating\s+(?:yourself|itself)\b|\bstop\s+repeating\b|\bkeep\s+repeating\b"
    r"|\b\d+\.\s*mal\b"
    # Produktentscheidung 07.12. (lucid-flux-flux-J34G): "Wie oft willst Du's noch wiederholen?" galt als BITTE um
    # Wiederholung und schaltete damit Dedupe und Knotenpunkt-Prüfung ab. Fragen nach dem Wie-oft, "schon
    # wieder", "ständig/dauernd/immer wieder", "nicht noch mal" sind Beschwerden, keine Bitten.
    r"|\bwie\s+oft\b[^.!?]{0,60}\b(?:wiederhol|noch\s*(?:ein)?mal|sagen|gesagt|hören)"
    r"|\b(?:schon\s+wieder|ständig|staendig|dauernd|immer\s+wieder|andauernd|die\s+ganze\s+zeit)\b[^.!?]{0,40}\bwiederhol"
    r"|\bwiederhol\w*[^.!?]{0,40}\b(?:schon\s+wieder|ständig|staendig|dauernd|immer\s+wieder|andauernd|die\s+ganze\s+zeit)\b"
    # ohne "nicht nochmal sagen": das ist eine höfliche Bitte ("Kannst du das nicht nochmal sagen?", Review #895)
    r"|\bnicht\s+(?:schon\s+wieder|mehr)\b[^.!?]{0,30}\bwiederhol"
    r"|\bhow\s+(?:many\s+times|often)\b[^.!?]{0,60}\b(?:repeat|say|again)|\bnot\s+again\b",
    re.IGNORECASE,
)


def asks_repeat(text: str | None) -> bool:
    """Bittet der Nutzer ausdrücklich, Gesagtes zu wiederholen oder zusammenzufassen?"""
    return isinstance(text, str) and bool(_REPEAT.search(text)) and not _REPEAT_COMPLAINT.search(text)


# Ausdrückliche Bitte ums Vorlesen (Live-Beleg onyx-calm-lumen-G3AW 21.10.: "Kannst du mir die
# trotzdem vorlesen?" -> fünf Sätze als Wiederholung verworfen, Delta stumm), DE/EN.
_READOUT = re.compile(
    r"\bvor\s*(?:zu)?\s*les\w*|\bvorles\w*|\blies\b|\bles\s+(?:mir|uns)\b|\bsag\s+(?:mir|uns)\s+(?:\w+\s+){0,3}"
    r"(?:was\s+(?:da|drauf|drin)|alles)\b|\bwas\s+steht\s+(?:da|drauf|drin|auf\s+dem\s+board|im\s+board)\b"
    r"|\bread\s+(?:\w+\s+){0,3}(?:out|aloud|to\s+me)\b|\bread\s+(?:me|us)\b|\bwhat\s+does\s+it\s+say\b"
    r"|\bwhat'?s\s+on\s+the\s+board\b",
    re.IGNORECASE,
)


def asks_readout(text: str | None) -> bool:
    """Bittet der Nutzer ausdrücklich ums Vorlesen (Board, Status, Liste)? Dann ist Dedupe für
    diese eine Antwort aus: was er hören will, darf schon einmal gesagt worden sein."""
    return isinstance(text, str) and bool(_READOUT.search(text))


# Satzende: Satzzeichen + Leerraum, oder Zeilenumbruch. "3.5" und "z.B." trennen nicht.
_END = re.compile(r"[.!?…]+[\"'»«)\]]*\s+|\n+")
_AFTER_DIGIT = re.compile(r"(?:^|[:;]\s*)\s*\d{1,2}\.[ \t]+$")   # Aufzählungsmarke "1." am Satzanfang


class SpeechFilter:
    """Satzweiser Filter für einen Antwort-Stream (eine Instanz je Antwort)."""

    def wait_ok(self) -> bool:
        """Würde diese Antwort einen Wartesatz zulassen (dieselbe Prüfung wie für Wartesätze des Modells)?"""
        return bool(self._allow_wait())

    def note_wait(self) -> None:
        """Ein Wartesatz wurde gesprochen: Drossel und Folgeansage wie bei einem Wartesatz des Modells."""
        self._on_wait_cb()

    def __init__(self, *, allow_wait: Callable[[], bool], on_wait: Callable[[], None],
                 on_content: Callable[[], None],
                 operator_said: Callable[[], Iterable[str]] = lambda: (),
                 repeats: Callable[[str], bool] | None = None,
                 solo: Callable[[], bool] | None = None,
                 allow_route: Callable[[], bool] | None = None,
                 prompt_texts: Callable[[], Iterable[str]] | None = None,
                 peer_repeats: Callable[[str], bool] | None = None,
                 claims: Callable[[str], tuple[str, str]] | None = None,
                 stand_line: Callable[[], str | None] | None = None,
                 handoff: Callable[[], str | None] | None = None,
                 handoff_ok: Callable[[str], bool] | None = None,
                 handoff_done: Callable[[str], bool] | None = None,
                 handoff_in_solo: Callable[[], bool] | None = None,
                 handoff_promise: Callable[[], str | None] | None = None,
                 handoff_grund: Callable[[str], str | None] | None = None,
                 keep_stand: bool = False,
                 on_drop: Callable[[str, str], None] | None = None) -> None:
        self._allow_wait = allow_wait
        self._on_wait_cb = on_wait
        # Kanban-Häppchen (Produktentscheidung 10.11., drift-flux-nova-W9NN): ein Arbeitsstand-Satz ohne Beleg bleibt
        # stehen statt "Einen Stand von X habe ich noch nicht." (AGT-R36: richtige Ausgabe nie still
        # ersetzen); nur ein Log mit Grund. Alle anderen claimcheck-Arten und Turns wie bisher.
        self._keep_stand = keep_stand
        # Stille Caps (Produktentscheidung 10.11.): jeder verworfene Satz geht mit Grund an den Besitzer (delta.filtered),
        # nicht nur als Länge ins Log. Prompt-Leaks nur mit Grund, nie mit Text.
        self._on_drop = on_drop
        # Weitergabe statt Absage (Produktentscheidung 05.11.: "du sollst die Sachen weitergeben an ein Agent"): sagt Delta
        # ab ("kein Zugriff", "kann ich nicht", "nicht möglich"), gibt handoff() den letzten Nutzerwunsch
        # an den Agenten und liefert den Haltesatz ("Gebe ich an ein Agent weiter.", ohne Agent der
        # Notiz-Satz); None = kein Weg, bisheriges Verhalten. Danach ist die Antwort zu Ende.
        self._handoff = handoff
        self.handed_off = False
        # Solo UND Knotenpunkt (Produktentscheidung 07.12., lucid-flux-flux-J34G): im Knotenpunkt geht ein Satz ohne
        # Namen nur an Delta, auch im Solo-Raum. Der Agent bekommt ihn also nicht von selbst, das Netz
        # muss auch dort weitergeben. True = Weitergabe auch in der Solo-Ich-Form.
        self._handoff_in_solo = handoff_in_solo
        # Weitergabe nach einer leeren Zusage (Review #1049): eigener Weg, damit der Agent Deltas
        # Frage UND die Antwort der Person bekommt, nicht nur "Ja."; ohne Angabe der Absage-Weg.
        self._handoff_promise = handoff_promise
        # Dieselbe Entscheidungsstelle (refusal_handoff) mit Grund: "erfunden" (erfundene Handlung, "Okay, ich habe das
        # notiert.") bzw. "wiederholt" (Absage, die als Wiederholung fiele); mit Agent None = wie bisher
        self._handoff_grund = handoff_grund
        self.kept = False   # Netz hat für diese Antwort KEEP entschieden: Absagen gehen unverändert durch
        self.held: Hold | None = None   # Netz hält die Absagen dieser Antwort (Wissenssuche läuft)
        # Satz, den ask_agent eben zurückgegeben hat (deltaroute.ask_line): ist wahr, nie "erfunden"
        self._handoff_ok = handoff_ok
        self._handoff_done = handoff_done   # Zusage-Satz nach einer echten Weitergabe in diesem Turn: gedeckt
        # Rolle als Code-Pflicht (deltarole.py, 29.10.): "nichts Neues" bei offenen Karten ->
        # Stand-Satz aus den offenen Entscheidungen, höchstens einmal je Antwort
        self._stand_line = stand_line
        self.stand_said = False
        self._claims = claims   # claimcheck: Erledigung ohne Beleg ersetzen, mit Beleg Quelle ergänzen
        self._claim_said = False
        self._allow_route = allow_route or allow_wait  # "keine Informationen" -> Haltesatz erlaubt?
        self._repeats = repeats  # Dedupe: Satz wiederholt eine Operator-Aussage
        self._peer_repeats = peer_repeats  # Selbstprüfung: anderer Agent sagte das gerade (selfcheck)
        self._solo = solo  # Solo-Ich-Form: keine Absage-Ersetzung (solo.first_person)
        self._on_wait = on_wait
        self._on_content = on_content
        self._operator_said = operator_said
        self._buf = ""
        self.dropped: list[str] = []
        self.drop_reasons: list[str] = []
        self.leak_rest = 0   # Grund je verworfenem Satz (nur Messung, Review #961)
        # Prompt-Leak (promptleak.py, Live-Call 20.10.): Default die festen Prompt-Texte
        self._prompt_texts = prompt_texts
        self._prev = ""        # letzter beurteilter Satz: Leak über eine Satzgrenze
        self.leaked = False    # einmal erkannt: Rest der Antwort fällt weg
        self.numlist = False   # Nummernliste ersetzt: Ersatzsatz höchstens einmal je Antwort

    def feed(self, text: str) -> str:
        if not text:
            return ""
        self._buf += text
        out = []
        pos = 0
        while True:
            m = _END.search(self._buf, pos)
            if m is None:
                break
            if _AFTER_DIGIT.search(self._buf[:m.end()]):
                # "1. Punkt" am Satzanfang bzw. nach Doppelpunkt: kein Satzende; sonst zerfällt eine Aufzählung in
                # Sätze mit je einer Zahl und die Nummernlisten-Sperre greift nicht (P1 22.10.)
                pos = m.end()
                continue
            sentence, self._buf = self._buf[:m.end()], self._buf[m.end():]
            pos = 0
            out.append(self._judge(sentence))
        # Satzende genau am Chunk-Ende (ttsflush.py): eindeutige Sätze nicht bis zum nächsten
        # Chunk halten, sonst wartet der erste Satz auf den Rest der LLM-Antwort.
        if self._buf and ttsflush.enabled() and ttsflush.ends_sentence(self._buf):
            sentence, self._buf = self._buf, ""
            out.append(self._judge(sentence))
        return "".join(out)

    def flush(self) -> str:
        rest, self._buf = self._buf, ""
        out = self._judge(rest)
        if self.leak_rest:   # Anzahl der nach einem Leak verworfenen Sätze, ohne Text (Review #924)
            self._report("leak_rest", str(self.leak_rest))
            self.leak_rest = 0
        return out

    def _covered(self, kinds: set[str]) -> bool:
        """Hat ein Operator genau diese Art Handlung per operator.say selbst gesagt?"""
        said: set[str] = set()
        for text in self._operator_said() or ():
            said |= invented_kinds(text)
        return kinds <= said

    def _leaks(self, core: str) -> bool:
        from .promptleak import leaks_prompt, prompt_corpus  # noqa: PLC0415

        texts = self._prompt_texts() if self._prompt_texts is not None else prompt_corpus()
        prev, self._prev = self._prev, core
        return leaks_prompt(core, texts) or bool(prev) and leaks_prompt(f"{prev} {core}", texts)

    def _judge(self, sentence: str) -> str:
        core = sentence.strip()
        if not core:
            return sentence
        if self.handed_off:   # nach der Weitergabe: Rest der Absage-Antwort fällt weg
            self._drop("after_handoff", core)
            return ""
        if self.leaked or self._leaks(core):
            # Systemprompt/Regeln/Kontextzeilen nie aussprechen; ab hier fällt die Antwort weg
            if not self.leaked:
                self.leaked = True
                logger.info("[prompt-leak] Satz verworfen, Rest der Antwort still: len=%d", len(core))
                self._report("leak", "")   # ein Name wie drop_reasons (#961), nie Text
            else:
                self.leak_rest += 1        # weitere Sätze nach dem Leak: am Ende als Anzahl gemeldet (Review #924)
            self.dropped.append(core)
            self.drop_reasons.append("leak")
            return ""
        from .selfcheck import results_only  # noqa: PLC0415

        # Nur Ergebnisse (selfcheck): Handgriffe und rohe Tool-Namen nie sprechen. Solo: Delta
        # ist der Agent, "Moment, ich schau kurz." ist dort der feste Wartesatz (Regel 1).
        kept = results_only(core, look=not (self._solo is not None and self._solo()))
        if kept is None:
            self._drop("handgriff", core)
            return ""
        if kept != core:
            logger.info("[outfilter] handgriff gekürzt: len=%d->%d", len(core), len(kept))
            self._report("handgriff_cut", core)   # nie still (Review #924)
            core = kept
            sentence = kept + (" " if sentence.endswith((" ", "\n")) else "")
        from .numlist import numlist_line, speaks_number_list  # noqa: PLC0415

        if speaks_number_list(core):
            # Nummernlisten, Zahlenkolonnen und IDs nie vorlesen (Live-Bug 21.10.)
            self._drop("numlist", core)
            if self.numlist:
                return ""
            self.numlist = True
            self._on_content()
            return numlist_line() + (" " if sentence.endswith((" ", "\n")) else "")
        if self._stand_line is not None:
            from .deltarole import says_nothing_new  # noqa: PLC0415

            if says_nothing_new(core):
                line = self._stand_line()
                if line:
                    self._drop("nothing_new_open_cards", core)
                    if self.stand_said:
                        return ""
                    self.stand_said = True
                    self._on_content()
                    return line + (" " if sentence.endswith((" ", "\n")) else "")
        if is_wait_line(core):
            if self._allow_wait():
                self._on_wait()
                return sentence
            self._drop("wait", core)
            return ""
        from .conversation import says_cannot, says_no_info  # noqa: PLC0415

        # Solo: "ich" ist der Agent selbst; ein ehrlicher Stand wie "Ich kann noch nicht mergen,
        # die CI ist rot." ist keine Absage und bleibt (Review #517)
        cannot = says_cannot(core) and not (self._solo is not None and self._solo())
        refusal = cannot or says_no_info(core)
        hit = self._repeats(core) if self._repeats is not None else False
        pre = None
        if hit and refusal:
            # Absage, die schon einmal unverändert durchging (Netz ohne Agent: KEEP) und jetzt wörtlich wiederkommt: das
            # Netz entscheidet (grund="wiederholt"). Ohne Agent nicht als Wiederholung verwerfen (dedupe ist ein stiller
            # Grund, das ergäbe Stille); mit Agent None, die Dedupe bleibt (keine zweite Weitergabe, Review #1152)
            pre = self._hand_off(grund="wiederholt")
            if pre is not None:
                logger.info("[outfilter] dedupe ausgesetzt: absage geht ans netz len=%d", len(core))
                hit = False
        if hit:
            # Grund sichtbar (AGT-R36, Live 15.11. onyx-swift-quartz-P6M9: 7× „dedupe“ ohne Quelle): eine Prüfung darf
            # statt True ihren Namen liefern, z. B. „dedupe:relay_hub“; Log und Meldung an den Besitzer tragen ihn
            self._drop(hit if isinstance(hit, str) else "dedupe", core)
            return ""
        if self._peer_repeats is not None and self._peer_repeats(core):
            self._drop("peer", core)
            return ""
        if refusal:
            # "Ich habe keine Informationen darüber" (Live-Bug 19.10. abends) bzw. "das kann ich
            # nicht" (Live-Call 20.10.): nie; das erledigt der Agent, Delta sagt einmal den
            # Haltesatz (gedrosselt wie jeder Wartesatz)
            line = pre if pre is not None else self._hand_off()
            if line == KEEP:   # Netz: kein Ersatz, die Absage geht unverändert durch
                self._on_content()
                return sentence
            if isinstance(line, Hold) and line.durch:   # Suche schon fertig ohne Treffer: unverändert
                self._on_content()
                return sentence
            if isinstance(line, Hold):   # Netz hält den Satz, bis die Wissenssuche fertig ist
                line.texts.append(sentence.strip())
                # kein _drop: der Satz geht nicht verloren, das Netz spricht ihn bzw. die Antwort nach der Suche
                logger.info("[handoff] netz hält satz len=%d", len(core))
                return ""
            self._drop("cannot" if cannot else "no_info", core)
            if line is not None:
                return line + (" " if sentence.endswith((" ", "\n")) else "")
            if self._allow_route():
                from .delta_turn import route_line  # noqa: PLC0415

                self._on_wait()
                return route_line() + (" " if sentence.endswith((" ", "\n")) else "")
            return ""
        kinds = invented_kinds(core)
        # Delta hat in DIESEM Turn schon echt weitergereicht (ask_agent) und sagt es danach in eigenen Worten:
        # das ist keine erfundene Weitergabe. Vorher wurde der Satz verworfen und das Netz schickte denselben
        # Auftrag ein zweites Mal (Abnahme-Läufe 08.12., zwei delta-route binnen 0,7 bis 1,5 s). Gilt nur für
        # reine Weitergabe-Zusagen, nie für andere erfundene Handlungen (Mail, Team, Ticket).
        done = bool(kinds) and kinds <= HANDOFF_PROMISES and self._handoff_done is not None and self._handoff_done(core)
        if done:
            logger.info("[handoff] zusage gedeckt, in diesem turn schon weitergereicht len=%d", len(core))
        if (kinds and not done and not self._covered(kinds)
                and not (self._handoff_ok is not None and self._handoff_ok(core))):
            self._drop("invented:" + ",".join(sorted(kinds)), core)
            if kinds <= HANDOFF_PROMISES:
                # Delta sagt "ich gebe das weiter", hat aber ask_agent nicht gerufen (Produktentscheidung 07.12.,
                # lucid-flux-flux-J34G: 7 solche Antworten ganz verworfen, Stille, Agent nie geweckt, Delta
                # fragte danach erneut). Die Zusage wird wahr gemacht: echte Weitergabe über denselben Weg
                # wie die Absage (handoff), Delta sagt deren Satz. Ohne Weg wie bisher: Satz fällt weg.
                line = self._hand_off(grund="zusage")
                if _is_line(line):
                    return line + (" " if sentence.endswith((" ", "\n")) else "")
            else:
                line = self._hand_off(grund="erfunden")
                if _is_line(line):
                    return line + (" " if sentence.endswith((" ", "\n")) else "")
            return ""
        if self._claims is not None:
            new, kind = self._claims(sentence)
            if kind == "unbacked" and self._keep_stand and is_stand_line(new) and not says_done(core):
                logger.info("[claimcheck] Stand-Ersatz ausgelassen grund=kanban_ansage len=%d", len(core))
                new = sentence
            elif kind == "unbacked":
                self._drop("claim", core)
                if self._claim_said:   # Ersatzsatz höchstens einmal je Antwort
                    return ""
                self._claim_said = True
                line = self._hand_off()   # echt weitergeben statt Weitergabe behaupten (Team 09.11.)
                if _is_line(line):
                    return line + (" " if sentence.endswith((" ", "\n")) else "")
                if is_stand_line(new):
                    # Karte #9 A (Produktentscheidung 11.11.): kein Ersatzsatz „Einen Stand von X habe ich noch nicht“ mehr (stand
                    # so im Beleg amber-amber-clear-CPV5); der Satz fällt weg. „Keine Bestätigung“ bleibt.
                    return ""
            elif kind == "refusal":
                line = self._hand_off()
                if isinstance(line, Hold) and not line.durch:   # Netz hält den Satz, bis die Suche fertig ist
                    line.texts.append(sentence.strip())
                    logger.info("[handoff] netz hält satz len=%d", len(core))   # kein _drop: kommt nach der Suche
                    return ""
                if line == KEEP or isinstance(line, Hold):   # Netz: kein Ersatz, Zugriffs-Absage unverändert
                    new = sentence
                else:
                    self._drop("access_refusal", core)
                if _is_line(line):
                    return line + (" " if sentence.endswith((" ", "\n")) else "")
            elif kind == "name":
                self._drop("unknown_participant", core)
                if not new.strip():
                    return ""
            elif kind == "ability":
                self._drop("access_refusal_ability", core)
            elif kind == "cause":
                self._drop("cause", core)
                if self._claim_said:   # Ersatzsatz höchstens einmal je Antwort
                    return ""
                self._claim_said = True
            elif kind == "promise":
                self._drop("promise", core)
                return ""
            elif kind == "sourced":
                logger.info("[outfilter] claim: Quelle ergänzt")
            elif kind == "partial":   # AGT-R36: nie still, nur Länge, kein Inhalt
                logger.info("[claimcheck] teilsatz verworfen art=partial len=%d", len(core))
                self._report("partial", core)   # nie still (Review #924)
            sentence = new
        self._on_content()
        return sentence

    def _hand_off(self, grund: str = "absage") -> str | None:
        """Absage oder leere Zusage erkannt: einmal je Antwort weitergeben (handoff) und den Haltesatz
        liefern. Ohne Weg: None. Solo (Delta ist der Agent): None, außer der Agent bekommt den Turn dort
        nicht von selbst (handoff_in_solo, Knotenpunkt)."""
        if self._handoff is None or self.handed_off:
            return None
        if grund in ("absage", "wiederholt"):   # Netz hat für diese Antwort schon entschieden
            if self.kept:
                return KEEP
            if self.held is not None:
                return self.held
        if (self._solo is not None and self._solo()
                and not (self._handoff_in_solo is not None and self._handoff_in_solo())):
            return None
        if grund in ("erfunden", "wiederholt"):
            if self._handoff_grund is None:
                return None
            fn = lambda g=grund: self._handoff_grund(g)  # noqa: E731
        else:
            fn = self._handoff_promise if (grund == "zusage" and self._handoff_promise is not None) else self._handoff
        try:
            line = fn()
        except Exception as e:  # noqa: BLE001  Weitergabe nie ein Grund, den Turn zu verlieren
            logger.warning("[handoff] %s", type(e).__name__)
            return None
        if not line:
            return None
        if line == KEEP:
            self.kept = True
            logger.info("[handoff] netz: absage unverändert")
            return KEEP
        if isinstance(line, Hold):
            self.held = line
            logger.info("[handoff] netz: satz gehalten, wissenssuche läuft")
            return line
        self.handed_off = True
        self._on_content()
        logger.info("[handoff] %s durch Weitergabe ersetzt", "Zusage" if grund == "zusage" else "Absage")
        return line

    def _drop(self, why: str, core: str) -> None:
        self.dropped.append(core)
        self.drop_reasons.append(why)
        logger.info("[outfilter] %s verworfen: len=%d", why, len(core))
        self._report(why, core)

    def _report(self, why: str, core: str) -> None:
        cb = self._on_drop
        if callable(cb):
            try:
                cb(why, core)
            except Exception as e:  # noqa: BLE001  Meldung stört nie das Sprechen
                logger.debug("[outfilter] on_drop: %s", type(e).__name__)
