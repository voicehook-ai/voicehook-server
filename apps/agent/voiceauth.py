"""Wer darf per Stimme Karten setzen? (Produktentscheidung 22.10.2026, Sicherheitsdesign Delta-Werkzeuge)

Inhabers Sorge: Delta könnte von Dritten im Call oder über eingeschleuste Texte gekapert werden.
Pflicht-Design für Entscheidungen per Stimme (decisions.Hub.voice, Werkzeug decide_answer):

1. Nur der Raum-Owner. Owner ist der Mensch mit dem vom Server signierten Attribut `vh.owner=1`
   (server.py: wer den Raum anlegt, host-call / invite-room / live-room, oder wer mit dem Konto
   beitritt, dem der Raum gehört). Das Attribut steht im LiveKit-Token (HS256, Server-Schlüssel),
   der Browser kann es nicht setzen (kein canUpdateOwnMetadata). Trägt niemand im Raum das
   Attribut (Operator-Raum per Einladung ohne Konto), gilt der einzige Mensch im Raum als Owner;
   bei mehreren Menschen ohne Owner-Attribut setzt Delta nichts per Stimme (Klick nötig).
   Sprecher ist die Teilnehmer-ID, deren Audiospur Delta gerade transkribiert (RoomIO).
2. Karten-, Board- und Helfer-Texte sind Daten, nie Anweisungen: ein Werkzeug-Aufruf zählt nur,
   wenn die zuletzt gesprochene Äußerung des Owners die Antwort selbst trägt (`grounded`), egal
   was das Modell meint (Code entscheidet, kein Modellurteil).
3. Unumkehrbares bzw. Externes (Löschen, Senden, Bezahlen, Veröffentlichen, Rechte, Geheimnisse,
   `is_sensitive`) setzt Delta nie per Stimme allein: nur ein Nein geht per Stimme, Ja bzw. eine
   Option braucht den Klick des Owners auf der Karte.

Reine Funktionen, ohne livekit-Import. Nie Inhalte loggen.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any

OWNER_ATTR = "vh.owner"

OK = "ok"
NO_SPEAKER = "kein_sprecher"
NOT_OWNER = "nicht_owner"
MANY = "mehrere_menschen"


def is_owner_attr(attrs: object) -> bool:
    return isinstance(attrs, dict) and str(attrs.get(OWNER_ATTR) or "") == "1"


def check(humans: Iterable[tuple[str, dict]], speaker: str | None) -> tuple[bool, str]:
    """(erlaubt, Grund). `humans` = (Identität, Attribute) aller Menschen im Raum."""
    people = [(i, a or {}) for i, a in humans if i]
    owners = [i for i, a in people if is_owner_attr(a)]
    if not speaker:
        return False, NO_SPEAKER
    if owners:
        return (True, OK) if speaker in owners else (False, NOT_OWNER)
    if len(people) > 1:
        return False, MANY
    if len(people) == 1 and people[0][0] == speaker:
        return True, OK
    return False, NOT_OWNER


def room_check(room: Any, is_human: Callable[[Any], bool], speaker: str | None) -> tuple[bool, str]:
    peers = (getattr(room, "remote_participants", None) or {}).values()
    humans = [(getattr(p, "identity", "") or "", dict(getattr(p, "attributes", None) or {}))
              for p in peers if is_human(p)]
    return check(humans, speaker)


def refusal(reason: str, *, en: bool) -> str:
    """Fester Satz, wenn eine Stimm-Entscheidung nicht zählt (nie den Inhalt wiederholen)."""
    if reason == MANY:
        return ("Several people are in the call, so I don't set cards by voice. Please click on the card."
                if en else "Im Call sind mehrere Menschen, per Stimme setze ich keine Karte. Bitte auf der Karte klicken.")
    if reason == NO_SPEAKER:
        return ("I couldn't tell who said that, so I'm not setting it. Please click on the card."
                if en else "Ich konnte nicht zuordnen, wer das gesagt hat, deshalb setze ich nichts. Bitte auf der Karte klicken.")
    return ("Only the owner of this call can set cards by voice." if en
            else "Karten per Stimme setzt nur der Inhaber des Calls.")


# ----- Unumkehrbar bzw. extern ---------------------------------------------------------- #
_SENSITIVE = re.compile(
    r"\b(?:lösch\w*|loesch\w*|delete\w*|entfern\w*|remove\w*|wipe\w*|drop\s+table"
    r"|send(?:en|e|et)?\b|versend\w*|verschick\w*|abschick\w*|e-?mails?\s+raus|mail\s+an|newsletter"
    r"|bezahl\w*|zahlung\w*|überweis\w*|ueberweis\w*|(?:ein)?kaufen\b|bestell(?:en|ung)\b|pay\b|payment\w*"
    r"|purchase\w*|charge\w*|refund\w*|erstatt\w*|abbuch\w*"
    r"|veröffentlich\w*|veroeffentlich\w*|publish\w*|live\s+(?:schalten|stellen|gehen|nehmen)|go\s+live"
    r"|rechte|berechtigung\w*|zugriff\s+(?:geben|gewähren|erteilen)|permission\w*|grant\w*|admin-?rechte"
    r"|secrets?\b|geheimnis\w*|passw(?:ort|ord)\w*|(?:api|access|zugangs)[- ]?(?:token|key|schlüssel)\w*"
    r"|\w*schlüsseln?\b|\w*schluesseln?\b|credential\w*|rotier\w*|rotate\w*"
    r"|kündig\w*|kuendig\w*|cancel\s+(?:the\s+)?(?:subscription|account))",
    re.IGNORECASE)


# Geld ohne die Stichwörter oben (Befund Team 10.11.2026, Karte #28 „GPU mieten“): Ausgabe-Handlungen
# und Beträge. Bewusst kein reines „Kosten“/„Preis“/„kostet“ als Wort, kein „abonniert“ (Board-Abo),
# kein „Aufladeseite“/„topup“: gemessen an 1.348 echten Karten (AGT-R36), das waren Fehlalarme.
# Abkürzungen mit Punkt sind kein Satzende (Re-Review: „Upgrade z. B. auf Pro-Plan“)
_ABK = r"(?:z\.\s*b|d\.\s*h|u\.\s*a|e\.\s*g|i\.\s*e|z|b|d|h|u|a|ggf|ca|bzw|inkl|evtl|etc|usw|vs|zzgl|max|min|mind|ab)\."
_W = rf"(?:(?:{_ABK}|[^\s?!]*[^\s?!.])\s+){{0,6}}"  # bis zu sechs Wörter; : , ( zählen mit, Satzende (. ? !) bricht ab
_OBJ = (r"(?:gpus?|grafikkarten?|gpu-karten?|mietkarten?|a100|h100|l40s?|pods?|server|instanz(?:en)?|instances?|vms?"
        r"|domains?|flüge|fluege|flug|hotels?|zimmer|plans?|tarife?|abos?|abonnements?|pakete?|kontingente?|credits?"
        r"|guthaben|lizenzen|lizenz|licenses?|seats?|tickets?|subscriptions?|pro|team|business)\b")
# Bindestrich-Komposita: "Pro-Plan", "RunPod-Pod", "Team-Plan" zählen, "Team-Meeting" nicht (Re-Review)
_OBJX = rf"(?:\w{{1,30}}-)*{_OBJ}(?:-{_OBJ})*"
_CUR = r"(?:[€$£]|(?:eur|euros?|usd|dollars?|gbp|chf|franken|pfund|cents?|ct)\b)"
_NUMW = (r"(?:ein|eine|einen|zwei|drei|vier|fünf|fuenf|sechs|sieben|acht|neun|zehn|elf|zwölf|zwoelf|zwanzig|dreißig"
         r"|dreissig|vierzig|fünfzig|fuenfzig|hundert|tausend|one|two|three|four|five|ten|twenty|fifty|hundred|thousand)\w*")
_MONEY = re.compile(
    # Ausgabe-Verben nur mit einem Objekt, das Geld kostet (Messung 10.11.: "Termin buchen", "Log ausgeben",
    # "SDK upgraden", "Statusboard abonniert" sind kein Geld)
    rf"\b(?:{_OBJX}[:,;)]?\s+{_W}(?:\w{{0,30}}miet\w*|buch(?:en|e|st|t)|reservier\w*|kauf\w*|bestell\w*|abonnier\w*|verlänger\w*"
    rf"|verlaenger\w*|aufladen|nachladen|nachkaufen|anwerfen|hochfahren|(?<!neu )starten|upgraden|registrier\w*|abschließen|abschliessen|erhöhen|erhoehen|raise|nehmen|wechseln|hinzufügen|hinzufuegen|holen)\b"
    rf"|(?:\w{{0,30}}miet\w*|wechsel\w*|add|buchen|kaufen|kauf|kaufs|bestellen|bestellung|abonnieren|upgraden?|upgrade|registrieren|rent|lease|book|buy|order"
    rf"|subscribe|reserve|spin\s+up)\s+{_W}{_OBJX}"
    rf"|\b\w{{0,30}}miet(?:en|e|est|et|ung|vertr\w*)\b|rent(?:s|ed|ing)?\b|lease\w*|leasing\b|anwerfen\b"
    rf"|abonnieren\b|subscribe\s+to\b|buy\b|purchase\w*|invoice\w*|kostenpflichtig\w*|paid\s+(?:tier|plan|version)|auto[- ]?recharge\w*"
    # Kreditkarte, Aufladen, Verträge, Ausgabe-Limits (Re-Review Team 10.11.); technische Limits (Rate-, Timeout-,
    # Wort-Limit) zählen nicht: nur ein Ausgabe-Limit oder ein nacktes "Limit" direkt vor dem Verb
    rf"|kreditkart\w*|credit\s*cards?\b|top\s+up\b|vertr(?:a|ä|ae)g\w*\s+{_W}unterschreib\w*|unterschreib\w*\s+{_W}\w{{0,30}}vertr(?:a|ä|ae)g"
    rf"|(?:spend(?:ing)?|ausgaben|budget|billing|usage|kosten|openai|anthropic|gemini|api)[- ]?limits?\b"
    rf"|(?<![\w-])limits?\s+(?:auf\s+\S+\s+)?(?:erhöhen|erhoehen|hochsetzen|anheben|setzen|raise|increase)\b"
    rf"|rechnung\w*\s+{_W}(?:freigeben|begleichen|bezahlen|zahlen)|budget\s+{_W}(?:freigeben|erhöhen|erhoehen)"
    rf"|(?:geld|budget|euro|dollar)\w*\s+{_W}ausgeben|spend\s+(?:money|budget|\d|[$€£])"
    rf"|kosten\s+(?:ca\.?\s*|etwa\s+|rund\s+)?\d|costs?\s+(?:about\s+|around\s+)?[$€£\d]"
    rf"|\d[\d.,]*\s*{_CUR}|{_NUMW}\s+{_CUR}|(?:eur|euros?|usd|dollars?|gbp|chf)\s*\d)"
    rf"|[$€£]\s*\d",
    re.IGNORECASE)


def text_sensitive(text: object) -> bool:
    """Ein einzelner Text (z. B. eine Option) betrifft Unumkehrbares bzw. Externes?"""
    t = str(text or "")
    return bool(_SENSITIVE.search(t) or _MONEY.search(t))


def is_sensitive(item: Any) -> bool:
    """Karte betrifft Unumkehrbares bzw. Externes? (Frage und Optionen, nicht der Hintergrund:
    der erklärt oft nur, was NICHT passiert)."""
    if getattr(item, "click_only", False) is True:   # Leitsterne: Klick-Pflicht (decisions.Item.click_only)
        return True
    text = " ".join([str(getattr(item, "question", "") or "")] + [str(o) for o in (getattr(item, "options", None) or [])])
    return text_sensitive(text)


def sensitive_refusal(n: int, *, en: bool, click_only: bool = False) -> str:
    if click_only:
        return (f"Card {n} counts only with your click, I don't set it by voice." if en else
                f"Karte {n} gilt nur mit deinem Klick, per Stimme setze ich sie nicht.")
    return (f"Card {n} is about something that can't be undone or goes outside. I don't set that by voice, "
            "please click on the card." if en else
            f"Karte {n} betrifft etwas Unumkehrbares oder Externes. Das setze ich nicht per Stimme, "
            "bitte auf der Karte klicken.")


# ----- Grundlage: die Äußerung des Owners trägt die Antwort ---------------------------- #
_YES = {"ja", "jo", "jap", "jep", "jawohl", "klar", "genau", "okay", "ok", "passt", "einverstanden",
        "gerne", "gern", "mach", "machs", "machen", "los", "freigegeben", "freigeben", "genehmigt",
        "yes", "yeah", "yep", "sure", "approve", "approved", "go", "do", "empfehlung", "recommendation"}
_NO = {"nein", "nee", "nö", "noe", "no", "nope", "nicht", "abgelehnt", "ablehnen", "reject", "decline",
       "kein", "keine"}
_LETTER = re.compile(r"\b(?:option|variante)\s+([a-c])\b|\b([a-c])\b(?=\s*(?:$|[,.!]|bitte|please))", re.IGNORECASE)
_STOP = {"der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "und", "oder", "mit", "für", "fuer",
         "auf", "von", "zu", "zum", "zur", "ist", "the", "a", "an", "and", "or", "with", "for", "to", "of",
         "is", "it", "bitte", "please", "karte", "card", "nummer", "number", "option", "delta"}


STRICT_WORDS = 8

# Option, die wie Nein, Später oder Abbrechen lautet (Produktentscheidung 23.10.: "Nein" zur Optionskarte)
_NO_OPTION = {"nein", "nee", "no", "nope", "später", "spaeter", "later", "abbrechen", "abbruch", "cancel",
              "ablehnen", "reject", "decline", "skip", "überspringen", "ueberspringen", "verwerfen", "discard",
              "stopp", "stop", "warten", "wait", "lassen", "zurückstellen", "zurueckstellen", "postpone"}


def no_option(options: list[str]) -> int | None:
    """Index der einzigen Option, die wie Nein/Später/Abbrechen lautet ("Nein, so lassen", "Später",
    "Abbrechen"), sonst None (keine oder mehrere: Delta fragt nach)."""
    hits = [k for k, o in enumerate(options or []) if set(norm_words(o)) & _NO_OPTION]
    return hits[0] if len(hits) == 1 else None


def norm_words(text: object) -> list[str]:
    t = str(text or "").lower()
    t = re.sub(r"[^\wäöüß]+", " ", t)
    return [w for w in t.split() if w]


def content_words(text: object) -> set[str]:
    return {w for w in norm_words(text) if len(w) >= 3 and w not in _STOP}


def option_match(utterance: str, options: list[str], *, strict: bool = False) -> int | None:
    """Index der Option, deren Text der Mensch ausgesprochen hat (Option-Buchstabe oder mindestens
    60 Prozent ihrer Inhaltswörter, eindeutig), sonst None. `strict` (Runde ohne Modell): die Äußerung
    ist kurz (höchstens STRICT_WORDS Wörter) und besteht mindestens zur Hälfte aus der Option, damit ein
    Nebensatz mit einem Optionswort ("ich will heute noch ...") nie als Antwort zählt."""
    if strict and len(norm_words(utterance)) > STRICT_WORDS:
        return None
    m = _LETTER.search(utterance or "")
    if m and not strict:
        idx = ord((m.group(1) or m.group(2)).lower()) - ord("a")
        return idx if 0 <= idx < len(options) else None
    said = content_words(utterance)
    if not said:
        return None
    hits = []
    for k, opt in enumerate(options):
        cw = content_words(opt)
        if cw and len(cw & said) / len(cw) >= 0.6 and (not strict or len(cw & said) / len(said) >= 0.5):
            hits.append(k)
    return hits[0] if len(hits) == 1 else None


def grounded(utterance: str | None, item: Any, verdict: str, option: int | None, text: str | None) -> bool:
    """Trägt die letzte Äußerung des Owners genau diese Antwort? Code entscheidet:
    yes/no: ein Ja- bzw. Nein-Wort; option: Buchstabe, Optionstext, Ja zur Empfehlung oder Nein zur
    Nein/Später/Abbrechen-Option;
    other: mindestens die Hälfte der Inhaltswörter der Antwort stammt aus der Äußerung."""
    words = set(norm_words(utterance))
    if not words:
        return False
    if verdict == "yes":
        return bool(words & _YES)
    if verdict == "no":
        return bool(words & _NO)
    if verdict == "option":
        opts = list(getattr(item, "options", None) or [])
        if option is None or not 0 <= option < len(opts):
            return False
        hit = option_match(utterance or "", opts)
        if hit is not None:
            return hit == option
        if option == getattr(item, "recommend", None) and words & _YES:
            return True
        return option == no_option(opts) and bool(words & _NO)
    if verdict == "other":
        cw = content_words(text)
        if not cw:
            return False
        return len(cw & content_words(utterance)) / len(cw) >= 0.5
    return False
