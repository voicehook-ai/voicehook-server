"""Der Mensch spricht Delta direkt an (Produktentscheidung 10.10.2026, Raum FHQL).

"Data, keep me updated on board and activity" blieb still: die STT schrieb "Data", die
Takt-Erkennung kannte weder die Anrede noch "keep me updated". Spricht der Mensch Delta an
(addressing.py, Aliase), erledigt Delta, was er kann, und weckt keinen Agenten:
  - Takt bzw. Updates (statustakt.parse_takt auf dem Rest nach der Anrede, Regler springt mit)
  - Panels öffnen/schließen (uivoice.parse_ui)
  - Fragen zum Stand, zu Board und Aktivität: Delta antwortet aus dem Status (LLM-Turn mit
    den Boards aller Agenten in den Instructions), ohne operator.status_request; ebenso Bitten,
    deren Antwort in seinen Quellen steht, auch im Imperativ ("prüf mal den Status", "such raus,
    was Claude zuletzt gemacht hat"; conversation.asks_sources, Produktentscheidung 19.10.2026 abends)
  - Aufträge an Agenten (bauen, schreiben, deployen, ...): Delta lehnt nie ab (Inhaber
    19.10.2026), sagt den festen Satz "Ich prüfe das gerade." (route_line, kein LLM) und der
    Auftrag geht an den Agenten: der Nutzer-Turn läuft wie immer in dessen `next`, dort mit
    routed_by_delta/addressed_to_you (bridge.address_fields, routed_to_agent)
Alles Code, kein Modellurteil. Dieses Modul ist reine Logik; die Wirkung baut relay.py.
"""

from __future__ import annotations

import re

from . import lang as call_lang
from .addressing import DELTA_ALIASES, addressed

_GREETING = r"(?:hey|hi|hallo|hello|ok|okay|also|so|na|yo|ja|yes|bitte|please)"
_ALIAS = "|".join(sorted((re.escape(a) for a in DELTA_ALIASES), key=len, reverse=True))
_LEAD = re.compile(rf"^\W*(?:{_GREETING}\W+)?(?:{_ALIAS})(?:-|\b)\W*", re.IGNORECASE)
_TAIL = re.compile(rf",\s*(?:{_ALIAS})\W*$", re.IGNORECASE)

# Aufträge, die nur ein Agent erledigen kann (Imperativ bzw. Bitte), DE und EN
_TASK = re.compile(
    r"\b(?:bau|baue|bauen|schreib|schreibe|schreiben|erstell|erstelle|erstellen|deploy|deploye|"
    r"deployen|fix|fixe|fixen|repariere|reparier|lösch|lösche|löschen|loesch|push|pushe|merge|"
    r"merge|implementier|implementiere|programmier|programmiere|recherchier|recherchiere|such|"
    r"suche|installier|installiere|starte|start|teste|test|prüf|prüfe|pruef|pruefe|schick|"
    r"schicke|sende|änder|ändere|aender|aendere|lies|lese|lesen|lad|lade|laden|öffne|öffnen|oeffne|"
    r"oeffnen|hol|hole|holen|zeig|zeige|mach\s+(?:mal\s+)?(?:den|die|das|einen|eine|ein)\b|"
    r"build|write|create|deploy|fix|delete|remove|implement|code|research|search|look\s+up|install|"
    r"run|send|change|refactor|review|read|load|open|show|fetch|pull\s+up|check\s+(?:the|if|whether)|make\s+(?:a|an|the))\b",
    re.IGNORECASE)


def strip_address(text: str | None) -> str:
    """Anrede an Delta vorn ("Data, ...", "Hey Delta ...") bzw. hinten (", Delta?") weg."""
    t = (text or "").strip()
    t = _LEAD.sub("", t, count=1)
    t = _TAIL.sub("", t, count=1)
    return t.strip(" ,:;-")


def is_task(text: str | None) -> bool:
    """Ein Auftrag, den nur ein Agent erledigen kann?"""
    return bool(_TASK.search(text or ""))


# Haltesatz, wenn Delta eine Bitte bzw. Anweisung an den Agenten gibt (Produktentscheidung 19.10.2026:
# Delta sagt nie "kann ich nicht", sondern dass er es gerade prüft). Kein "weitergeben",
# keine behauptete eigene Handlung (outfilter.INVENTED, core Regel 4).
ROUTE_LINE = "Ich prüfe das gerade."
ROUTE_LINE_EN = "I'm checking that right now."


ROUTE_WHO = "{who} übernimmt das."
ROUTE_WHO_EN = "{who} is taking that."


def route_line(who: str | None = None) -> str:
    """Haltesatz für eine Bitte, die der Agent erledigt (Solo und mit Agent gleich). `who`
    (Produktentscheidung 20.10., mehrere Agenten): Label des Agenten, der sie übernimmt -> "<who>
    übernimmt das."; ohne eindeutigen Agenten (oder Delta spricht als er selbst) wie bisher."""
    if who:
        return call_lang.pick(ROUTE_WHO, ROUTE_WHO_EN).format(who=who)
    return call_lang.pick(ROUTE_LINE, ROUTE_LINE_EN)


def route_who(agents: dict[str, str], *, lead: str | None = None, solo: bool = False) -> str | None:
    """Wer übernimmt einen Auftrag an Delta? Agent aus dem Folge-Kontext (addressing.CONTEXT),
    nur bei mehreren Agenten und wenn er eindeutig ist; im Solo nie der Agent, als der Delta
    spricht (`lead`, dann "Ich prüfe das gerade."). Kein Agent eindeutig -> None."""
    import time as _time  # noqa: PLC0415

    from .addressing import CONTEXT  # noqa: PLC0415

    if len(agents) < 2:
        return None
    ids = CONTEXT.followup(agents, _time.monotonic())
    if len(ids) != 1 or (solo and ids[0] == lead):
        return None
    return agents.get(ids[0]) or None


_QUESTION = re.compile(
    r"^\W*(?:was|wie|wer|wen|wem|wo|wann|warum|wieso|weshalb|welche[rsmn]?|ist|sind|hat|haben|"
    r"gibt|läuft|laeuft|what|how|who|whom|where|when|why|which|is|are|does|do|did|has|have)\b",
    re.IGNORECASE)


# Gesprächsfragen ohne W-Wort ("hörst du mich", "bist du da", "kannst du mich hören", "könnt ihr mich
# hören"; Live 27.10., Telefon): auch ohne Fragezeichen eine Frage, solange kein Auftrag drinsteckt
# ("kannst du das deployen" bleibt ein Auftrag).
_SOCIAL = re.compile(
    # ohne kannst/könnt/can you/could you: das sind Auftragsformen ("Kannst du die Mail an Samuel
    # schicken"); "kannst du mich hören" fängt _PERCEPTION ab
    r"^\W*(?:hörst|hoerst|hörste|hören|hoeren|bist|verstehst|"
    r"(?:kannst|kannste|könnt|koennt)\s+(?:du|ihr)\s+(?:mich|uns)\s+(?:\w+\s+)?(?:hören|hoeren|verstehen)|"
    r"can\s+you\s+hear|do\s+you\s+hear|are\s+you)\b", re.IGNORECASE)


def is_question(text: str | None) -> bool:
    """Eine Frage (W-Wort bzw. Hilfsverb vorn oder "?" am Ende), kein Auftrag in Frageform
    wie "kannst du ... bauen?" (das prüft is_task)."""
    t = (text or "").strip()
    return (bool(_QUESTION.search(t)) or (t.endswith("?") and not is_task(t))
            or (bool(_SOCIAL.search(t)) and not is_task(t)))


# Reine Wahrnehmungsfragen beantwortet Delta im Code mit einem festen Satz, nie über ask_agent
# und nie über den Router (Live 27.10., Raum bold-pulse-onyx-YD5F: "hörst du mich?" ging an den
# Router). Nur der ganze Satz zählt, nichts mit Auftrag oder weiterem Inhalt.
_FILL = r"(?:(?:hallo|hey|hi|ok|okay|also|sorry|entschuldigung|sag\s+mal|hello|well)\W+)*"
_ADVW = r"(?:gut|jetzt|noch|überhaupt|ueberhaupt|denn|eigentlich|laut|deutlich|auch|clearly|well|now)"
_ADV = rf"(?:\s+{_ADVW})*"
_HEAR = re.compile(
    rf"^\W*{_FILL}(?:(?:hörst|hoerst|hörste|hoerste|verstehst)\s+(?:du|ihr)\s+(?:mich|uns)"
    rf"|(?:kannst|kannste|könnt|koennt)\s+(?:du|ihr)\s+(?:mich|uns){_ADV}\s+(?:hören|hoeren|verstehen)"
    rf"|(?:can|could)\s+you\s+(?:hear|understand)\s+(?:me|us)|do\s+you\s+(?:hear|understand)\s+(?:me|us))"
    rf"{_ADV}\W*$", re.IGNORECASE)
_THERE = re.compile(
    rf"^\W*{_FILL}(?:bist\s+du|seid\s+ihr|are\s+you)\s+(?:noch\s+|still\s+)?(?:da|dran|hier|there|here|listening)"
    r"(?:\s+noch)?\W*$", re.IGNORECASE)
HEAR_ANSWER = "Ja, ich höre dich gut."
HEAR_ANSWER_EN = "Yes, I can hear you well."
THERE_ANSWER = "Ja, ich bin da."
THERE_ANSWER_EN = "Yes, I'm here."


def perception_answer(text: str | None) -> str | None:
    """Fester Satz für eine reine Wahrnehmungsfrage ("hörst du mich", "bist du noch da"), sonst
    None. Delta hat den Ton gerade empfangen, sonst gäbe es den Turn nicht."""
    rest = strip_address(text)
    if not rest or len(rest) > 80:
        return None
    en = bool(re.search(r"\b(?:you|me|us|there|here)\b", rest, re.IGNORECASE))   # Frage auf Englisch
    if _HEAR.search(rest):
        return HEAR_ANSWER_EN if en else HEAR_ANSWER
    if _THERE.search(rest):
        return THERE_ANSWER_EN if en else THERE_ANSWER
    return None


def routed_to_agent(text: str | None) -> bool:
    """Delta angesprochen mit einem Auftrag (kein Takt, kein Panel, keine Frage): Delta sagt
    route_line, der Agent bekommt den Turn als seinen (relay.delta_addressed, bridge)."""
    from .statustakt import parse_takt  # noqa: PLC0415
    from .uivoice import parse_ui  # noqa: PLC0415

    if not addressed(text or "")["delta"]:
        return False
    rest = strip_address(text)
    if not rest or parse_takt(rest) is not None or parse_ui(rest):
        return False
    return delta_routes(rest)


def delta_routes(rest: str | None) -> bool:
    """Rest nach der Anrede: geht er an den Agenten? Nur ein echter Auftrag, keine Frage und
    nichts, was Delta aus seinen Quellen beantwortet (conversation.asks_sources)."""
    from .conversation import asks_sources  # noqa: PLC0415

    return is_task(rest) and not is_question(rest) and not asks_sources(rest)


# ----- Telefon-Eröffnung (Live 27.10.: call_me klingelte, Delta sagte nie, warum) -----------
# Der Anrufer (billing/call_me) setzt am SIP-Teilnehmer vh.call_message / vh.call_reason /
# vh.call_from. Sobald abgehoben ist (sip.callStatus == active), sagt Delta EINMAL fest:
# wer anruft und warum, endet auf einer Frage. Fehlen die Attribute: Fallback ohne Nachricht.
ATTR_CALL_MESSAGE = "vh.call_message"
ATTR_CALL_REASON = "vh.call_reason"
ATTR_CALL_FROM = "vh.call_from"
SIP_STATUS_ATTR = "sip.callStatus"
SIP_ACTIVE = "active"
OPENING_MESSAGE_MAX = 240
_REASONS = {   # vh.call_reason (Kennung) -> ein Satz
    "decision": ("es gibt eine Entscheidung für dich", "there is a decision waiting for you"),
    "question": ("es gibt eine Frage an dich", "there is a question for you"),
    "done": ("etwas ist fertig geworden", "something is done"),
    "error": ("es gibt ein Problem", "there is a problem"),
    "test": ("das ist ein Testanruf", "this is a test call"),
    # Gründe der Anrufregeln (call_prefs.reasons, billing/call_me.AGENT_REASONS + Termin-Wähler)
    "blocked": ("ich komme ohne dich nicht weiter", "I can't continue without you"),
    "scheduled": ("das ist dein geplanter Anruf", "this is your scheduled call"),
}
_CLEAN = re.compile(r"[‒-―]")   # keine Gedankenstriche, auch nicht gesprochen


def _clean(raw: object, limit: int) -> str:
    t = " ".join(_CLEAN.sub(",", str(raw or "")).split())
    if len(t) <= limit:
        return t
    cut = t[:limit]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return (cut[:end + 1] if end > 40 else cut.rsplit(" ", 1)[0]).strip()


def phone_opening_text(attrs: dict | None, name: str | None = None, *, en: bool = False) -> str:
    """Fester erster Satz am Telefon: "Hallo <Name>, hier ist voicehook für <Agent>. <Nachricht>".
    Ohne Nachricht der Grund aus vh.call_reason in einem Satz; endet auf einer Frage."""
    a = attrs or {}
    who = _clean(a.get(ATTR_CALL_FROM), 40)
    msg = _clean(a.get(ATTR_CALL_MESSAGE), OPENING_MESSAGE_MAX)
    reason = str(a.get(ATTR_CALL_REASON) or "").strip().lower()
    nm = _clean(name, 40)
    if en:
        head = f"Hello{' ' + nm if nm else ''}, this is voicehook for {who or 'your agent'}."
        if not msg:
            r = _REASONS.get(reason)
            msg = f"{r[1][:1].upper() + r[1][1:]}." if r else "I have something for you."
        tail = "" if msg.endswith("?") else " Do you have a minute?"
    else:
        head = f"Hallo{' ' + nm if nm else ''}, hier ist voicehook für {who or 'deinen Agenten'}."
        if not msg:
            r = _REASONS.get(reason)
            msg = f"{r[0][:1].upper() + r[0][1:]}." if r else "Ich habe etwas für dich."
        tail = "" if msg.endswith("?") else " Hast du kurz Zeit?"
    return f"{head} {msg}{tail}"
