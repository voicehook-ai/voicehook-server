"""Deltas Gesamtlage (Live-Bug 21.10., Inhaber): Delta redet zentral und muss alles kennen,
was im Call auf dem Board steht, auch was er schon angesagt hat.

Vorher filterte der Solo-Modus jede einmal vorgelesene Entscheidung (ReadOnce) aus Deltas
Kontext; Delta sagte dann "Eine Frage Nummer 31 habe ich nicht", obwohl sie offen auf dem
Board stand. Regel ab jetzt: ReadOnce steuert nur das proaktive Ansagen, nie die Sichtbarkeit.

Reine Funktionen (kein Netz, keine Uhr): relay.py baut daraus die Instruktionen (Normal, Solo)
bzw. einen stillen [System]-Turn (Live).

Budgetregel (Prompt-Länge):
- offene Entscheidungen: neue (noch nicht angesagt) zuerst, dann schon angesagte, je neueste
  zuerst; höchstens OPEN_MAX, Frage gekürzt auf Q_MAX, Optionen auf OPT_MAX Zeichen;
  der Rest kompakt (decisions_digest: Nummer, Absender, Status, Kurzfrage), nie nur als Zähler:
  Delta muss jede Nummer kennen (Live-Bug 21.10., bis 30 offene: "Was ist Frage neun?").
- beantwortete Entscheidungen: neueste zuerst, höchstens DECIDED_MAX mit Antwort, Wer, Wie
  und Uhrzeit; ältere kompakt (decisions_digest), was dort nicht passt, als Zähler.
- alles zusammen höchstens BUDGET Zeichen; was nicht passt, zählt in den Zähler.
- schon Erzähltes aus Board und Protokoll (Solo): Board vollständig (es ist ohnehin gekappt),
  vom Protokoll die letzten KNOWN_LINES Zeilen plus Zähler.

Nachschlagen per Nummer (Produktentscheidung 21.10.: "Der Delta weiß nicht mal, was Entscheidung Nummer neun
ist"): asks_number erkennt "Was ist Frage neun?" (Code entscheidet, kein Modellurteil),
number_sentence liefert Deltas festen Satz mit Absender, Status und Frage (worker.py).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from .clock import berlin
from .decisions import _NUMWORD, _norm, _num

OPEN_MAX = 10
DECIDED_MAX = 5
Q_MAX = 120
OPT_MAX = 40
ANSWER_MAX = 80
BUDGET = 3000
DIGEST_Q = 70           # Kurzfrage in der kompakten Liste
DIGEST_Q_MIN = 35       # passt die Liste nicht ins Budget, wird die Kurzfrage bis hierhin kürzer
DIGEST_BUDGET = 3000    # kompakte Liste (30 offene mit langen Helfer-Namen passen)
DIGEST_DONE_BUDGET = 2000  # ältere beantwortete (ohne Frage ~40 Zeichen: 40 und mehr passen)
KNOWN_LINES = 5
LETTERS = "ABC"

OVERVIEW_HEAD = (" Alle Entscheidungen dieses Calls (Wissen, immer aktuell, ersetzt jede frühere Liste; "
                 "offene bleiben hier, bis sie beantwortet sind, auch nachdem du sie angesagt hast): ")
OVERVIEW_TAIL = (" Von dir aus sagst du eine neue nur in einem Satz an (\"Neue Frage von <wer> auf dem "
                 "Board\"), die Frage selbst liest du nur vor, wenn der Nutzer danach fragt, diese Liste "
                 "nie vorlesen. Fragt der Nutzer nach einer Nummer, antworte aus dieser Liste; nur wenn "
                 "die Nummer hier nicht steht, sag, dass du sie nicht hast. Eine Frage nennst du mit ihrem Inhalt "
                 "statt der Nummer, nie eine Reihe von Nummern.")
OVERVIEW_HEAD_EN = (" All decisions of this call (knowledge, always current, replaces any earlier list; "
                    "open ones stay here until answered, also after you announced them): ")
OVERVIEW_TAIL_EN = (" On your own only announce a new one in one sentence (\"New question from <who> on "
                    "the board\"), read a question itself only when the user asks for it, never read this "
                    "list out. If the user asks about a number, answer from this list; only if the number is "
                    "not here, say you do not have it. Name a question by its content instead of its number, never "
                    "a series of numbers.")
OVERVIEW_LABEL = " Alle Entscheidungen dieses Calls: "
OVERVIEW_LABEL_EN = " All decisions of this call: "
KNOWN_HEAD = (" Schon erzählt, gilt weiter (Wissen; nur auf Nachfrage wiederholen, in der Ich-Form, nie "
              "wörtlich vorlesen): ")
KNOWN_HEAD_EN = (" Already told, still valid (knowledge; repeat only when asked, in first person, never "
                 "read verbatim): ")


def prompt_texts() -> tuple[str, ...]:
    """Feste Kopf- und Regelsätze für die Prompt-Leak-Sperre (promptleak.prompt_corpus)."""
    return (OVERVIEW_HEAD, OVERVIEW_TAIL, OVERVIEW_HEAD_EN, OVERVIEW_TAIL_EN, KNOWN_HEAD, KNOWN_HEAD_EN,
            PEER_ANSWER_DE, PEER_ANSWER_EN,
            other_agent_block({"doing": "{x}"}, None, "{x}", en=False),
            other_agent_block({"doing": "{x}"}, None, "{x}", en=True))


def _cut(s: object, n: int) -> str:
    t = " ".join(str(s or "").split())
    return t if len(t) <= n else t[:n].rstrip() + "..."


def _who(it: object, en: bool) -> str:
    fn = getattr(it, "who", None)
    if callable(fn):
        return fn()
    sender = getattr(it, "sender", None)
    if sender:
        from .helpers import helper_name  # noqa: PLC0415

        return ("helper " if en else "Helfer ") + helper_name(sender)
    return getattr(it, "agent", None) or ("your agent" if en else "dein Agent")


def _is_done(it: object) -> bool:
    """Abschlussmeldung (decisions.DONE, Produktentscheidung 23.10.): Information, keine Frage."""
    return getattr(it, "card_type", "decision") == "done"


def _done_text(it: object, en: bool, summary: bool) -> str:
    t = _cut(getattr(it, "question", ""), Q_MAX).rstrip(".!?")
    out = (f"{'Number' if en else 'Nummer'} {it.number} ({'from' if en else 'von'} {_who(it, en)}): "
           f"{'completion report' if en else 'Abschlussmeldung'}: {t}.")
    if summary and getattr(it, "summary", None):
        out += (" Report: " if en else " Kurzbericht: ") + _cut(it.summary, 300).rstrip(".") + "."
    if summary and getattr(it, "live", None):
        out += " It is live." if en else " Ist live."
    if summary and getattr(it, "ask", None):
        out += (" Follow-up question on the card: " if en else " Rückfrage auf der Karte: ") + _cut(it.ask, 160)
    return out


def _question(it: object, en: bool) -> str:
    if _is_done(it):
        return _done_text(it, en, summary=False)
    opts = list(getattr(it, "options", None) or [])
    o = ""
    if opts:
        o = (" Options: " if en else " Optionen: ") + ", ".join(
            f"{LETTERS[k] if k < len(LETTERS) else k + 1} {_cut(x, OPT_MAX)}" for k, x in enumerate(opts)) + "."
    q = _cut(getattr(it, "question", ""), Q_MAX).rstrip("?")
    return (f"{'Number' if en else 'Nummer'} {it.number} ({'from' if en else 'von'} {_who(it, en)}{_auto(it, en)}): "
            f"{q}?{o}")


def _hhmm(epoch: float | None) -> str:
    if not epoch:
        return ""
    try:
        return berlin(datetime.fromtimestamp(float(epoch), UTC)).strftime("%H:%M")
    except (OverflowError, OSError, ValueError, TypeError):
        return ""


def _answer(it: object, en: bool) -> str:
    v = getattr(it, "verdict", None)
    opts = list(getattr(it, "options", None) or [])
    if v == "option" and getattr(it, "option", None) is not None:
        k = it.option
        label = opts[k] if 0 <= k < len(opts) else ""
        a = (f"option {LETTERS[k]}" if en else f"Option {LETTERS[k]}") if k < len(LETTERS) else str(k + 1)
        a += f" {_cut(label, OPT_MAX)}" if label else ""
    elif v == "other":
        a = ("own answer: " if en else "eigene Antwort: ") + _cut(getattr(it, "answer", ""), ANSWER_MAX)
    elif v == "yes":
        a = "yes" if en else "ja"
    elif v == "no":
        a = "no" if en else "nein"
    elif v == "seen":   # Abschlussmeldung abgehakt (Antwort auf die Rückfrage optional)
        a = "seen" if en else "gesehen"
        if getattr(it, "answer", None):
            a += (", reply: " if en else ", Antwort: ") + _cut(it.answer, ANSWER_MAX)
    elif v == "void":   # Anleger hat den Call verlassen (decisions.close_orphans)
        a = "obsolete, the agent who asked left" if en else "gegenstandslos, der Anleger ist gegangen"
    else:
        a = "answered" if en else "beantwortet"
    by = getattr(it, "by", None)
    via = getattr(it, "via", None)
    bits = [a]
    if by:
        bits.append(("by " if en else "von ") + str(by))
    if via in ("click", "voice"):
        bits.append({"click": "by click" if en else "per Klick",
                     "voice": "by voice" if en else "per Sprache"}[via])
    t = _hhmm(getattr(it, "decided_at", None))
    if t:
        bits.append(("at " if en else "um ") + t)
    return " ".join(bits)


def _state(it: object, en: bool) -> str:
    st = getattr(it, "state", "open")
    if st == "open":
        return "open" if en else "offen"
    if st == "decided":
        return "answered" if en else "beantwortet"
    if st == "expired":
        return "expired" if en else "verfallen"
    if st == "unseen":
        return "completion report, not seen yet" if en else "Abschlussmeldung, noch nicht gesehen"
    return str(st)


def _short_answer(it: object, en: bool) -> str:
    """Antwort ohne Wer/Wann für die kompakte Liste ("ja", "Option B", "eigene Antwort")."""
    v = getattr(it, "verdict", None)
    k = getattr(it, "option", None)
    if v == "option" and k is not None:
        return (f"option {LETTERS[k]}" if en else f"Option {LETTERS[k]}") if 0 <= k < len(LETTERS) else str(k + 1)
    return {"yes": "yes" if en else "ja", "no": "no" if en else "nein",
            "other": "own answer" if en else "eigene Antwort", "seen": "seen" if en else "gesehen",
            "void": "obsolete" if en else "gegenstandslos"}.get(v or "", "")


def _auto(it: object, en: bool) -> str:
    """Wie auf der Seite: vom Worker erkannte Frage (question_check.py) ist markiert."""
    return (", detected automatically" if en else ", automatisch erkannt") if getattr(it, "auto", False) else ""


def _digest_line(it: object, en: bool, qmax: int | None) -> str:
    st = _state(it, en)
    a = _short_answer(it, en) if getattr(it, "state", "open") == "decided" else ""
    if a:
        st += f" {a}" if en else f" mit {a}"
    head = f"{'Number' if en else 'Nummer'} {it.number} ({'from' if en else 'von'} {_who(it, en)}, {st}{_auto(it, en)})"
    if qmax is None:
        return head + "."
    if _is_done(it):
        return f"{head}: {_cut(getattr(it, 'question', ''), qmax).rstrip('.!?')}."
    return f"{head}: {_cut(getattr(it, 'question', ''), qmax).rstrip('?')}?"


def decisions_digest(items: list, *, en: bool, budget: int = DIGEST_BUDGET) -> str:
    """Kompakte Liste aller Entscheidungen, aufsteigend nach Nummer: Nummer, Absender, Status
    (beantwortet mit Antwort, automatisch erkannt wie auf der Seite), Kurzfrage; leer ohne
    Entscheidungen. Für Deltas Kontext (auch das Call-Gedächtnis ruft sie auf). Produktentscheidung 21.10.:
    Delta sieht alles, was der Mensch auf der Seite sieht. Passt nicht alles ins Budget: erst die
    Kurzfrage kürzer, dann beantwortete ohne Frage, dann alle ohne Frage; erst danach fallen
    beantwortete weg (älteste zuerst, als Zähler), offene nie."""
    items = sorted((i for i in items or [] if getattr(i, "number", None) is not None),
                   key=lambda i: i.number)
    if not items:
        return ""

    def fits(xs: list[str]) -> bool:
        return sum(len(x) + 1 for x in xs) <= budget

    qmax = DIGEST_Q
    while True:
        lines = [_digest_line(i, en, qmax) for i in items]
        if fits(lines) or qmax <= DIGEST_Q_MIN:
            break
        qmax = max(DIGEST_Q_MIN, qmax - 10)
    if not fits(lines):
        lines = [_digest_line(i, en, None if getattr(i, "state", "open") != "open" else qmax) for i in items]
    if not fits(lines):
        lines = [_digest_line(i, en, None) for i in items]
    keep = list(range(len(items)))
    # Wegfall nur bei beantworteten (älteste zuerst); offene bleiben immer, notfalls ohne Frage
    drop = [k for k in keep if getattr(items[k], "state", "open") != "open"]
    gone: set[int] = set()
    for k in drop:
        if sum(len(lines[j]) + 1 for j in keep if j not in gone) <= budget:
            break
        gone.add(k)
    parts = [lines[j] for j in keep if j not in gone]
    if gone:
        parts.append(f"Plus {len(gone)} more not listed." if en else f"Dazu {len(gone)} weitere ohne Eintrag.")
    return " ".join(parts)


# "Was ist Frage neun?", "Worum geht es bei Nummer 9?", "Lies mir Entscheidung neun vor",
# "Frage neun?", "What is number nine?" (Code entscheidet; Abstimmen und Erklären gehen vorher:
# decisions.parse_voice/parse_free, decisions.unclear_number).
_LKEY = r"(?:frage|nummer|nr|entscheidung|punkt|question|number|decision|item)"
_LHEAD = (r"(?:(?:und|also|okay|ok|so|sag\s+mal|hey|and)\s+)*")
_LASK = (r"(?:was|wie)\s+(?:ist|war|lautet|steht\s+(?:in|bei|unter))|was\s+(?:sagt|fragt|will)"
         r"|worum\s+geht\s*(?:es|s)?\s+(?:bei|in)|um\s+was\s+geht\s*(?:es|s)?\s+(?:bei|in)"
         r"|was\s+ist\s+mit|lies(?:\s+mir)?|sag(?:\s+mir)?|nenn(?:\s+mir)?"
         r"|what\s+(?:is|was|s|does)|whats|what\s+about|read(?:\s+me)?|tell\s+me(?:\s+about)?")
_LFILL = r"(?:(?:denn|nochmal|noch\s+mal|eigentlich|genau|mal|bitte|again|please|nochmals)\s+)*"
_LTAIL = (r"(?:\s+(?:denn|nochmal|noch\s+mal|eigentlich|genau|vor|bitte|again|please|say|ask|about"
          r"|nochmals|drin|nochmal\s+vor))*")
_LOOKUP = re.compile(
    rf"^{_LHEAD}(?:{_LASK})\s+{_LFILL}(?:(?:die|der|das|den|the)\s+)?{_LKEY}\s+(?:(?:nummer|number|nr)\s+)?"
    rf"(?P<n>{_NUMWORD}){_LTAIL}$")
_LOOKUP_BARE = re.compile(rf"^{_LHEAD}(?:(?:die|the)\s+)?{_LKEY}\s+(?:(?:nummer|number|nr)\s+)?(?P<n>{_NUMWORD})$")


def asks_number(text: str | None) -> int | None:
    """Fragt der Mensch, was eine bestimmte Entscheidung ist? -> deren Nummer, sonst None.
    Nur ganze kurze Fragen; Aufträge ("Nummer neun löschen") und Antworten nie."""
    raw = (text or "").strip()
    if not raw or len(raw) > 120:
        return None
    from .delta_turn import strip_address  # noqa: PLC0415

    question = raw.rstrip().endswith("?")
    t = _norm(strip_address(raw) or raw)
    m = _LOOKUP.match(t) or (_LOOKUP_BARE.match(t) if question else None)
    return _num(m.group("n")) if m else None


def known_number(text: str | None, items: list) -> int | None:
    """asks_number, aber nur für Nummern, die auf dem Board stehen (sonst None: der Turn bleibt
    normal, z. B. "Was ist Frage 9?" an einen Agenten mit eigener Nummerierung)."""
    n = asks_number(text)
    return n if n is not None and any(getattr(i, "number", None) == n for i in items or []) else None


def number_sentence(items: list, number: int, *, en: bool) -> str:
    """Deltas fester Satz zu Entscheidung `number` (Nummer, Absender, Status, Frage; Optionen als
    kurzer zweiter Satz mit "oder"), genau eine Nummer, nie eine Liste; gibt es die Nummer nicht,
    sagt er das."""
    it = next((i for i in items or [] if getattr(i, "number", None) == number), None)
    if it is None:
        return (f"A number {number} is not on the board." if en
                else f"Eine Nummer {number} gibt es auf dem Board nicht.")
    who = _who(it, en)
    q = _cut(getattr(it, "question", ""), 200).rstrip("?")
    opts = [_cut(x, OPT_MAX) for x in getattr(it, "options", None) or []]
    o = ""
    if opts:
        o = ((" Choices are " if en else " Zur Wahl stehen ")
             + (", ".join(opts[:-1]) + (" or " if en else " oder ") + opts[-1] if len(opts) > 1 else opts[0])
             + ".")
    st = getattr(it, "state", "open")
    if _is_done(it):
        seen = (" It was marked seen." if en else " Sie ist schon gesehen.") if st == "decided" else ""
        return _done_text(it, en, summary=True) + seen
    if st == "open":
        return (f"Number {number} is still open, {who} asks: {q}?{o}" if en
                else f"Nummer {number} ist noch offen, {who} fragt: {q}?{o}")
    if st == "decided":
        return (f"Number {number} from {who} is answered with {_answer(it, en)}, the question was: {q}?" if en
                else f"Nummer {number} von {who} ist beantwortet mit {_answer(it, en)}, die Frage war: {q}?")
    return (f"Number {number} from {who} is {_state(it, en)}, the question was: {q}?" if en
            else f"Nummer {number} von {who} ist {_state(it, en)}, die Frage war: {q}?")


def decisions_overview(items: list, announced, *, en: bool, rules: bool = True,  # noqa: ANN001
                       compact: bool = False) -> str:
    """Alle Entscheidungen des Calls kompakt für Deltas Kontext; leer ohne Entscheidungen.
    rules=False: nur kurzer Kopf (OVERVIEW_LABEL), Kopf-Wissen und Regel stehen einmal im festen
    Kopf (snapshot_rules).

    `items`: decisions.Item (offen und beantwortet, gelöschte gibt es nicht mehr).
    `announced(item) -> bool`: schon angesagt (ReadOnce); steuert nur die Markierung.
    compact (Messung 23.10.): die offenen stehen vollständig im Block "Offene Entscheidungen mit
    Hintergrund" (decisions.explain_block) -> hier nur ihre Nummern je Gruppe (neu/angesagt);
    beantwortete mit Kurzfrage und Antwort ohne Optionsliste (die gewählte Option steht in der
    Antwort)."""
    items = [i for i in items or [] if getattr(i, "number", None) is not None]
    if not items:
        return ""
    opn = sorted((i for i in items if getattr(i, "state", "open") == "open"), key=lambda i: -i.number)
    new = [i for i in opn if not announced(i)]
    old = [i for i in opn if announced(i)]
    done = sorted((i for i in items if getattr(i, "state", "open") == "decided"),
                  key=lambda i: -(getattr(i, "decided_at", None) or 0.0))
    used, parts = 0, []
    shown_open, shown = 0, []
    if opn:   # Anzahl fertig gezählt: Kurzform "Zehn Karten offen, ..." ohne selbst zu zählen (P1 22.10.)
        parts.append(f"Open in total: {len(opn)}." if en else f"Offen insgesamt: {len(opn)}.")

    def take(t: str) -> bool:
        nonlocal used
        if used + len(t) > BUDGET:
            return False
        parts.append(t)
        used += len(t) + 1
        return True

    for label, group in (("Open, new, not announced yet:" if en else "Offen, neu, noch nicht angesagt:", new),
                         ("Open, already announced, still open:" if en else
                          "Offen, schon angesagt, weiter offen:", old)):
        if compact:
            if group:
                parts.append(f"{label} " + ", ".join(
                    f"{'Number' if en else 'Nummer'} {i.number}{f' ({_auto(i, en)[2:]})' if _auto(i, en) else ''}"
                    for i in group) + ".")
                shown += group
            continue
        head = False
        for it in group:
            if shown_open >= OPEN_MAX:
                break
            t = _question(it, en)
            if not head:
                t = f"{label} {t}"
            if not take(t):
                break
            head = True
            shown_open += 1
            shown.append(it)
    rest_open = [i for i in opn if all(i is not x for x in shown)]
    if rest_open:   # nie nur ein Zähler: jede offene Nummer bleibt nachschlagbar
        parts.append(("Further open ones, short: " if en else "Weitere offene, kurz: ")
                      + decisions_digest(rest_open, en=en))
    if not opn:
        parts.append("Open: none." if en else "Offen: keine.")
    # Abschlussmeldungen (Produktentscheidung 23.10.): nur Information, nie abfragen, nie als offene Entscheidung
    info = sorted((i for i in items if getattr(i, "state", "open") == "unseen"), key=lambda i: -i.number)
    shown_info = 0
    for k, it in enumerate(info[:OPEN_MAX]):
        t = _done_text(it, en, summary=True)
        if k == 0:
            t = ("Completion reports, information only (never ask about them, not decisions; the person marks "
                 "them seen on the card): " if en else
                 "Abschlussmeldungen, nur Information (nie abfragen, keine Entscheidungen; der Mensch hakt sie "
                 "an der Karte als gesehen ab): ") + t
        if not take(t):
            break
        shown_info += 1
    if len(info) > shown_info:   # stille Caps 10.11.: nie ohne Zähler kürzen
        head = ("" if shown_info else
                ("Completion reports, information only: " if en else "Abschlussmeldungen, nur Information: "))
        parts.append(head + (f"(+{len(info) - shown_info} more completion reports on the cards.)" if en else
                             f"(+{len(info) - shown_info} weitere Abschlussmeldungen auf den Karten.)"))
    shown_done = 0
    for it in done[:DECIDED_MAX]:
        q = _question(it, en) if not compact else (
            f"{'Number' if en else 'Nummer'} {it.number} ({'from' if en else 'von'} {_who(it, en)}{_auto(it, en)}): "
            f"{_cut(getattr(it, 'question', ''), DIGEST_Q).rstrip('?')}?")
        t = f"{q} {'Answer' if en else 'Antwort'}: {_answer(it, en)}."
        if shown_done == 0:
            t = ("Answered, newest first: " if en else "Beantwortet, neueste zuerst: ") + t
        if not take(t):
            break
        shown_done += 1
    rest_done = done[shown_done:]
    if rest_done:
        parts.append(("Older answered ones, short: " if en else "Ältere beantwortete, kurz: ")
                     + decisions_digest(rest_done, en=en, budget=DIGEST_DONE_BUDGET))
    if not rules:
        return (OVERVIEW_LABEL_EN if en else OVERVIEW_LABEL) + " ".join(parts)
    head, tail = (OVERVIEW_HEAD_EN, OVERVIEW_TAIL_EN) if en else (OVERVIEW_HEAD, OVERVIEW_TAIL)
    return head + " ".join(parts) + tail


# Produktentscheidung 26.10.2026 ("Delta lügt", Call lunar-onyx-ember-9KAH): Delta behauptete eine Erledigung ohne
# Beleg. Feste Regel im Kopf (Solo und Normal, DE und EN); der Code prüft zusätzlich (claimcheck.py).
NO_UNBACKED_DE = (" Keine Auskunft ohne Beleg: Du gibst nur Auskunft über Dinge, zu denen du Info auf dem "
                  "Board, in der Aktivität, im bisherigen Gespräch oder in der Zusammenfassung findest. "
                  "Sonst sagst du \"Weiß ich nicht, ich frage nach\" oder gibst es per Werkzeug an den Router bzw. "
                  "den zuständigen Agenten weiter. Weitergegeben, verteilt, beauftragt oder zugestellt sagst "
                  "du nur, wenn du es gerade selbst per Werkzeug getan hast; was ein Agent verteilt hat, "
                  "nur mit Quelle (\"laut <Agent> ...\"), nie in Ich-Form. Woran ein Agent gerade arbeitet, "
                  "sagst du nur, wenn seine Meldung oder die eines anderen Agenten es belegt. Nie sagen, dass "
                  "jemand etwas macht, macht wird oder gemacht hat (\"Milan macht das\", \"Timo hat die "
                  "Karten aktualisiert\"), ohne dass das Aktivitätslog es belegt: nach deinem Werkzeug-Aufruf "
                  "bestätigst du nur \"Ich habe es an <Agent> weitergegeben\", später sagst du \"Laut "
                  "Aktivitätslog hat <Agent> ...\". Vermutungen "
                  "sind keine Fakten. Erledigt, korrigiert, behoben, fertig, live, gemacht oder umgesetzt "
                  "sagst du nur, wenn Board, Aktivität oder eine Erledigt-Karte eines Agenten es belegt, "
                  "und nennst die Quelle (\"laut <Agent> ...\"). Du erfindest nie eigene Taten: du selbst "
                  "korrigierst, baust und deployst nichts. Ursachen (woran etwas lag, was das Problem war) nennst du nur, wenn ein Agent sie auf dem Board oder in der Aktivität nennt, mit Quelle; sonst \"Die Ursache kenne ich nicht, ich frage nach\". Du versprichst nie, dein Verhalten zu ändern (\"ich achte jetzt darauf\"): das kann nur ein Agent im Code. Zugriffs- und Fähigkeitsfragen (Hat ein Agent Zugriff auf "
                  "X, kann er Y, gibt es ein Werkzeug für Z) beantwortest du nie selbst und lehnst nie ab: "
                  "du kennst die Werkzeuge der Agenten nicht. Steht die Antwort schon auf dem Board oder im Block "
                  "\"Fähigkeiten im Call\" (gemerkt ab erster Erwähnung, gilt bis Call-Ende), sagst du "
                  "sie mit Quelle (\"Der Router steuert deinen Browser\"), nie \"niemand hat Zugriff\". Sonst gibst du die Frage immer an den Router bzw. den zuständigen Agenten "
                  "weiter (\"frage ich nach\"), nie \"kein Zugriff\" oder \"geht nicht\". Beantworte genau "
                  "die gestellte Frage: Bittet der Nutzer um Wiederholung oder fragt er, was er tun soll, "
                  "wiederholst du die letzte Ansage an ihn, ohne Helfer-Status dazwischen; Helfer-Status nur "
                  "auf Nachfrage oder in Pausen. Fragen zum Gesprächsverlauf (was wer wann gesagt hat) "
                  "beantwortest du nur mit wörtlichem Zitat aus dem Verlauf; steht es dort nicht wörtlich, "
                  "sagst du \"Weiß ich nicht\", nie aus der Zusammenfassung erraten.")
NO_UNBACKED_EN = (" No information without evidence: you only give information about things you find on the "
                  "board, in the activity, in the conversation so far or in the summary. Otherwise say "
                  "\"I don't know, I'll ask\" or pass it to the router or the responsible agent with a tool. "
                  "You say passed on, assigned, distributed or delivered only if you just did it yourself "
                  "with a tool; what an agent distributed only with the source (\"according to <agent> ...\"), "
                  "never in first person. What an agent is working on you say only if its own report or "
                  "another agent's report proves it. Never say someone does, will do or did something (\"Milan is on it\", "
                  "\"Timo updated the cards\") unless the activity log proves it: after your tool call you only "
                  "confirm \"I passed it on to <agent>\", later you say \"According to the activity log, <agent> ...\". "
                  "Guesses are not facts. You say "
                  "corrected, fixed, resolved, done, live, made or implemented only if the board, the activity or "
                  "a done card of an agent proves it, and you name the source (\"according to <agent> ...\"). "
                  "You never invent actions of your own: you yourself fix, build and deploy nothing. You name causes (what it was due to, what the problem was) only when an agent names them on the board or in the activity, with the source; otherwise \"I don't know the cause, I'll ask\". You never promise to change your behavior (\"I'll make sure from now on\"): only an agent can do that in code. Questions about access or abilities (does an "
                  "agent have access to X, can it do Y, is there a tool for Z) you never answer yourself and "
                  "never decline: you do not know the agents' tools. If the answer is already on the board or in the block "
                  "\"Abilities in the call\" (remembered from the first mention, valid until the call ends), "
                  "say it with its source (\"The router controls your browser\"), never \"nobody has access\". Otherwise always pass the question to the router or the "
                  "responsible agent (\"I'll ask\"), never \"no access\" or \"not possible\". Answer exactly "
                  "the question asked: if the user asks you to repeat or asks what to do, repeat the last "
                  "message to them, no helper status in between; helper status only when asked or in pauses. "
                  "Questions about the conversation (who said what, when) you answer only with a verbatim "
                  "quote from the conversation; if it is not there verbatim, say \"I don't know\", never "
                  "guess from the summary.")

# Produktentscheidung 26.10.2026 (Live-Bug: Delta las die Google-Umstellung vor, obwohl Inhaber schon geantwortet hatte).
# Feste Regel im Kopf (Solo und Normal, DE und EN); der Code prüft zusätzlich (already_answered.py).
NO_REASK_DE = (" Nie etwas fragen oder vorlesen, was der Nutzer im bisherigen Gespräch schon beantwortet oder "
               "gesagt hat. Hat er sich zu einer Frage oder Karte schon geäußert, bestätigst du kurz, was er "
               "gesagt hat (\"Du hast schon gesagt: ..., ich gebe es weiter\"), statt noch einmal zu fragen.")
NO_REASK_EN = (" Never ask or read out anything the user has already answered or said earlier in the conversation. "
               "If they already spoke to a question or card, briefly confirm what they said (\"You already said: "
               "..., I'll pass it on\") instead of asking again.")


# Produktentscheidung 27.10.2026 (Call bold-pulse-onyx-YD5F): Delta ordnete "Sprachsuche" dem Produkt zu, gemeint
# war Selfhost-STT. Feste Regel im Kopf (Solo und Normal, DE und EN): Themen nicht raten.
NO_GUESS_TOPIC_DE = (" Themen nie raten: Ist unklar, auf welches Projekt, welchen Agenten oder welches Thema "
                     "sich ein Begriff des Nutzers bezieht, ordnest du ihn nicht selbst zu. Du fragst kurz "
                     "nach (\"Meinst du A oder B?\") oder überlässt es dem angesprochenen Agenten.")
NO_GUESS_TOPIC_EN = (" Never guess topics: if it is unclear which project, agent or topic a term of the user "
                     "refers to, you do not assign it yourself. Ask briefly (\"Do you mean A or B?\") or leave "
                     "it to the agent being addressed.")


def phone_rules(*, en: bool, solo: bool) -> str:
    """Telefonregeln (Live 27.10.): ein Mensch ist per Telefon im Call, er hört nur. Feste Sätze,
    stehen in der Teilnehmerliste (participants.participants_block) und gelten nur, solange ein
    Telefon im Call ist. Solo: Delta spricht als der Agent, der anruft."""
    if en:
        who = "You are the agent who is calling." if solo else "The call comes from the agent; you are its voice."
        return (" A human is on the phone and only hears you, sees no screen. " + who + " Phone rules: one or two "
                "short sentences, no lists, never point to cards, board, screen, chat or links, write numbers and "
                "times out as words, never read out phone numbers or codes. Lead the call: say what it is about "
                "and end on one clear question. If they ask why you are calling, name the reason of this call "
                "from your opening. Whatever they answer goes to the agent like any turn.")
    who = "Du bist der Agent, der anruft." if solo else "Der Anruf kommt vom Agenten, du bist seine Stimme."
    return (" Ein Mensch ist per Telefon im Call: er hört dich nur, sieht keinen Bildschirm. " + who + " Telefonregeln: "
            "ein bis zwei kurze Sätze, keine Listen, nie auf Karten, Board, Bildschirm, Chat oder Links verweisen, "
            "Zahlen und Uhrzeiten als Wörter, nie Telefonnummern oder Codes vorlesen. Du führst das Gespräch: sag, "
            "worum es geht, und ende mit genau einer klaren Frage. Fragt er, warum du anrufst, nennst du den Grund "
            "dieses Anrufs aus deiner Eröffnung. Was er antwortet, geht wie jeder Turn an den Agenten.")


def snapshot_rules(*, en: bool, solo: bool) -> str:
    """Regeln zum Schnappschuss (Board, Helfer, Entscheidungen, Hintergrund der Karten) EINMAL für
    den festen, cachebaren Kopf (Messung 23.10.: ~650 Token Regeln standen im wechselnden Teil, die
    Erledigt-Regel doppelt). Der Schnappschuss trägt dann nur noch Daten mit kurzen Köpfen. Keine
    Daten, nur feste Sätze: gleicher Text in jedem Turn."""
    from .board import board_rules, done_rule  # noqa: PLC0415
    from .decisions import explain_rules  # noqa: PLC0415
    from .helpers import helpers_rules  # noqa: PLC0415

    if en:
        board = (" Rules for the snapshot at the end of your context (it holds only data):"
                 + (" a status of an agent or helper replaces any earlier one and is knowledge, phrase your "
                    "own natural sentences from it." if solo else board_rules(en=True)) + " " + done_rule(solo=False))
        overview = (" The block \"All decisions of this call\" is knowledge, always current, replaces any "
                    "earlier list; open ones stay there until answered, also after you announced them. Open ones "
                    "stand there only by number; question, sender and background are in the block \"Open "
                    "decisions with background\"." + OVERVIEW_TAIL_EN)
    else:
        board = (" Regeln zum Schnappschuss am Ende deines Kontexts (er enthält nur Daten):"
                 + (" ein Status eines Agenten oder Helfers ersetzt jeden früheren Stand und ist Wissen, daraus "
                    "formulierst du eigene, natürliche Sätze." if solo else board_rules(en=False))
                 + " " + done_rule(solo=False))
        overview = (" Der Block \"Alle Entscheidungen dieses Calls\" ist Wissen, immer aktuell, ersetzt jede "
                    "frühere Liste; offene bleiben dort, bis sie beantwortet sind, auch nachdem du sie "
                    "angesagt hast. Offene stehen dort nur mit Nummer, Frage, Absender und Hintergrund stehen im Block "
                    "\"Offene Entscheidungen mit Hintergrund\"." + OVERVIEW_TAIL)
    from .activity import NOISE_RULE_DE, NOISE_RULE_EN  # noqa: PLC0415

    board += NOISE_RULE_EN if en else NOISE_RULE_DE   # Produktentscheidung 26.10.: nie Mithören/Warten/Board-Pflege erwähnen
    return (board + helpers_rules(en, solo) + overview + explain_rules(en=en)
            + (NO_UNBACKED_EN if en else NO_UNBACKED_DE) + (NO_REASK_EN if en else NO_REASK_DE)
            + (NO_GUESS_TOPIC_EN if en else NO_GUESS_TOPIC_DE))


def known_block(board: dict | None, new_board: dict | None, lines: list[str] | None,
                new_lines: list[str] | None, *, en: bool) -> str:
    """Solo: was aus dem eigenen Board und Protokoll schon erzählt ist (ReadOnce), bleibt Wissen.
    Leer, wenn nichts schon erzählt ist."""
    nb = new_board or {}
    fields = []
    if board:
        if board.get("doing") and board.get("doing") != nb.get("doing"):
            fields.append(("doing now: " if en else "machst gerade: ") + str(board["doing"]).rstrip("."))
        for k, de, enl in (("open", "offen: ", "open: "), ("done", "erledigt: ", "done: ")):
            rest = [x for x in board.get(k) or [] if x not in (nb.get(k) or [])]
            if rest:
                fields.append((enl if en else de) + ", ".join(str(x).rstrip(".") for x in rest))
    old = [x for x in lines or [] if x not in (new_lines or [])]
    if old:
        tail = old[-KNOWN_LINES:]
        more = len(old) - len(tail)
        log = ("log: " if en else "Protokoll: ") + "; ".join(str(x).rstrip(".") for x in tail)
        if more:
            log += f" (plus {more} older lines)" if en else f" (dazu {more} ältere Zeilen)"
        fields.append(log)
    if not fields:
        return ""
    return (KNOWN_HEAD_EN if en else KNOWN_HEAD) + "; ".join(fields) + "."


def other_agent_block(board: dict | None, lines: list[str] | None, who: str, *, en: bool) -> str:
    """Solo mit weiteren Agenten im Call: deren Board und letzte Zeilen in der dritten Person,
    kompakt (die Ich-Form gilt nur für den eigenen Stand)."""
    fields = []
    if board:
        if board.get("doing"):
            fields.append(("doing now: " if en else "macht gerade: ") + str(board["doing"]).rstrip("."))
        for k, de, enl in (("open", "offen: ", "open: "), ("done", "erledigt: ", "done: ")):
            if board.get(k):
                fields.append((enl if en else de) + ", ".join(str(x).rstrip(".") for x in board[k]))
    if lines:
        tail = lines[-KNOWN_LINES:]
        more = len(lines) - len(tail)
        extra = (f" (plus {more} older lines)" if en else f" (dazu {more} ältere Zeilen)") if more > 0 else ""
        fields.append(("latest lines: " if en else "letzte Zeilen: ")
                      + "; ".join(str(x).rstrip(".") for x in tail) + extra)
    if not fields:
        return ""
    if en:
        return (f" Status of {who}, another agent in the call (third person, not you; knowledge, never "
                "read verbatim): " + "; ".join(fields) + ".")
    return (f" Stand von {who}, einem weiteren Agenten im Call (dritte Person, nicht du; Wissen, nie "
            "wörtlich vorlesen): " + "; ".join(fields) + ".")


# Delta antwortet auf jeden Menschen-Turn (Produktentscheidung 22.10.2026); antwortet der Router oder ein
# Agent gerade selbst, ergänzt Delta nur Mehrwert. Turn-Kontext (relay.with_peer_hint, nur wenn ein
# anderer Agent in den letzten 90 s gesprochen hat), nicht im Kern (Budget).
# Wiederholungen fängt zusätzlich der Code (selfcheck.repeats_peer).
PEER_ANSWER_DE = (" Hat der Router oder ein anderer Agent gerade selbst geantwortet, ergänzt du nur, "
                  "was neu ist, nie dasselbe noch einmal; sonst antwortest du ganz normal selbst.")
PEER_ANSWER_EN = (" If the router or another agent has just answered themselves, add only what is new, "
                  "never the same again; otherwise answer normally yourself.")


def peer_answer_rule(*, en: bool) -> str:
    return PEER_ANSWER_EN if en else PEER_ANSWER_DE
