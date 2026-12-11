"""Aktivitäts-Feed des Agenten im Raum (operator.activity, Produktentscheidung 02.10.2026).

Ein Claude-Code-Hook (voicehook-agent >= 0.10.0, `voicehook-agent hook install`) schreibt
je Tool-Aufruf eine Zeile "HH:MM:SS Tool: Beschreibung"; die laufende CLI schickt die
letzten 15 Zeilen höchstens alle 5 s und nur bei Änderung. Hier wird daraus ein kurzer
Wissensblock "Zuletzt hat {Name} gemacht: ..." in Deltas Instructions, fester Platz,
ersetzt den vorigen (nie stapeln). Budget activity_budget() Zeichen (Default 800, Env
VOICEHOOK_ACTIVITY_BUDGET): die ältesten Zeilen fallen zuerst weg.

Eigenes Topic statt Board-Feld: das Board pflegt der Agent bewusst bei jedem Taskwechsel
(ganzes Board, "fertig" löscht), der Feed kommt mechanisch und oft vom Hook. Im Board
würde jede Hook-Zeile das kuratierte Board überschreiben oder mit ihm um dasselbe
Rate-Limit-Fenster konkurrieren, und eine Board-Nachfrage (status_request) würde von
einer Hook-Zeile statt vom Agenten beantwortet. Alte Worker ignorieren das Topic.

Die CLI schreibt nie Kommandos, Argumente, Pfade oder Ausgaben; der Worker scrubbt
trotzdem noch einmal offensichtliche Token (Verteidigung in der Tiefe).
"""

from __future__ import annotations

import os
import re

from .selfcheck import is_tool_label, results_only

TOPIC_ACTIVITY = "operator.activity"
ACTIVITY_BUDGET = 800   # Zeichen über alle Zeilen (Auftrag Produktentscheidung 02.10.: ca. 800)
ACTIVITY_LINES = 15     # so viele Zeilen schickt die CLI höchstens
LINE_MAX = 160          # eine Zeile: Zeit + Tool + Beschreibung (CLI kappt auf 120)
# Takt: höchstens ein angewandtes Update je Fenster, das letzte gewinnt (Produktentscheidung 02.10.).
# Live kostet jedes Update einen Turn mit dem ganzen Kontext, deshalb dort 20 s.
ACTIVITY_INTERVAL_S = 5.0        # Normal (Env VOICEHOOK_ACTIVITY_INTERVAL_S)
ACTIVITY_INTERVAL_LIVE_S = 20.0  # Live (Env VOICEHOOK_ACTIVITY_INTERVAL_LIVE_S)

_SECRET = re.compile(
    r"\b(?:sk|rk|pk)[_-](?:live|test)?_?[A-Za-z0-9_-]{8,}"
    r"|\b(?:re|whsec|vhw|ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{8,}"
    r"|\bxox[abpr]-[A-Za-z0-9-]{8,}|\bAKIA[0-9A-Z]{16}\b|\bAIza[0-9A-Za-z_-]{20,}"
    r"|\beyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+)*"
    r"|\bbearer\s+\S+"
    r"|\b(?:token|key|secret|password|passwd|pwd)\s*[=:]\s*\S+"
    r"|[A-Za-z0-9+/=_-]{32,}",
    re.IGNORECASE,
)


def scrub(text: str) -> str:
    return _SECRET.sub("[redacted]", text)


def activity_budget() -> int:
    """VOICEHOOK_ACTIVITY_BUDGET (Default ACTIVITY_BUDGET); ungültig oder <= 0 -> Default."""
    try:
        n = int(os.environ.get("VOICEHOOK_ACTIVITY_BUDGET", ACTIVITY_BUDGET))
    except (TypeError, ValueError):
        return ACTIVITY_BUDGET
    return n if n > 0 else ACTIVITY_BUDGET


def activity_interval_s(live: bool) -> float:
    """Mindestabstand zweier Feed-Updates: Normal 5 s, Live 20 s; per Env überschreibbar
    (Sekunden, >= 0; ungültig -> Default)."""
    env, default = (("VOICEHOOK_ACTIVITY_INTERVAL_LIVE_S", ACTIVITY_INTERVAL_LIVE_S) if live
                    else ("VOICEHOOK_ACTIVITY_INTERVAL_S", ACTIVITY_INTERVAL_S))
    try:
        n = float(os.environ.get(env, default))
    except (TypeError, ValueError):
        return default
    return n if n >= 0 else default


_PREFIX = re.compile(r"^(?:\d{1,2}:\d{2}(?::\d{2})?\s+)?(?:[A-Za-z][\w.-]{0,30}:\s+)?")


def activity_desc(line: str | None) -> str | None:
    """Beschreibung einer Feed-Zeile ohne Uhrzeit und Tool-Namen, sonst None."""
    desc = _PREFIX.sub("", line or "").strip().rstrip(".")
    return desc or None

# Aktivitäten ohne Aussage (Produktentscheidung 26.10., "ich höre im Call mit" aus "Bash: Call mithören"):
# Code entscheidet, EINE Stelle für alle Eingänge (speakable -> Feed/Helfer, Takt, Board-Lesen,
# ReturnLog). Inhaltliche Arbeit (was gebaut/geprüft wird, Ergebnis) bleibt.
NOISE_RULE_DE = (" Aktivitäten ohne inhaltliche Aussage (mithören, warten, Board pflegen, Tool-Aufrufe) "
                 "erwähnst oder liest du nie vor; sag nur, was gebaut oder geprüft wird und was dabei "
                 "herauskam.")
NOISE_RULE_EN = (" Never mention or read out activities without substance (listening in, waiting, "
                 "maintaining the board, tool calls); only say what is being built or checked and what "
                 "came out of it.")
_CLI = r"(?:voicehook-agent|voicehook|vh)"
_CMD = r"(?:listen|next|relay-next|status|say|decide|activity|show|join|leave|hook)"
_NOISE = re.compile(
    # Mithören / Zuhören / Warten / Polling
    r"mith(?:ö|oe)r\w*|\bh(?:ö|oe)re?\b.*\bmit\b|\blisten(?:s|ing)?\s+(?:in|to|for)\b|^\W*listen(?:er)?\W*$"
    r"|\bmonitor(?:ing)?\s+(?:the\s+)?(?:call|replies|responses|feedback)\b"
    r"|\br(?:ü|ue)ckmeldung\w*\s+(?:\w+\s+)?(?:[üu]e?berwach\w*|abwart\w*)|\b[üu]e?berwach\w*\s+(?:die\s+)?r(?:ü|ue)ckmeldung\w*"
    r"|\bwait(?:ing)?\s+(?:for|on)\s+(?:the\s+)?(?:call|replies|reply|response|user|next)\b"
    r"|\bwarte\w*\b(?!\s+auf\s+(?:deine|ihre|eure|die\s+freigabe|freigabe|entscheidung))\W*$"
    r"|\bwarte\w*\s+auf\s+(?:antwort\w*|r(?:ü|ue)ckmeldung\w*|den\s+call|den\s+anruf)\b"
    # Listener-Neustart
    r"|\blistener\b.*\b(?:neu\s?start\w*|neu\s+gestartet|restart\w*)|\b(?:neu\s?start\w*|restart\w*)\b.*\blistener\b"
    # Board pflegen
    r"|\bboard\b.*\b(?:gesetzt|setze[n]?|aktualisiert|aktualisiere[n]?|gepflegt|pflege[n]?|updated?|refresh\w*|set)\b"
    r"|\b(?:setze|aktualisiere|pflege|update|updating|refresh\w*|setting)\b.*\bboard\b"
    # CLI-Aufrufe der Call-Schleife
    r"|^\s*(?:" + _CLI + r"\s+)?" + _CMD + r"(?:\s+--?\S+(?:\s+\S+)?)*\s*$"
    r"|^\s*" + _CLI + r"\s+" + _CMD + r"\b"
    r"|^\s*sleep\s+\d+\s*$"
    r"|\b(?:status|say|decide|activity|show|next|listen|relay-next)[-\s]?(?:aufruf\w*|call\w*|tool\w*)\b"
    r"|\b(?:status|say|decide|activity|show)\s+(?:aufgerufen|gesendet|gesetzt|called|sent)\b",
    re.IGNORECASE)


def is_noise_activity(text: str | None) -> bool:
    """Aktivität ohne inhaltliche Aussage ("Bash: Call mithören", "listen", "relay-next", "Board
    aktualisiert", "Listener-Neustart", reiner Tool-Name)? Dann nie vorlesen und nicht als Neues
    an Delta. Uhrzeit und Tool-Kopf werden vorher abgetrennt; Ergebnisse und Inhalte
    ("Tests grün für PR 698", "Baue Filter für ...") bleiben (False)."""
    body = _PREFIX.sub("", str(text or "")).strip().rstrip(".!")
    if not body:
        return True
    if tool_step(body):
        return True
    return bool(_NOISE.search(body) or _LOOP_META.search(body))




# Was Delta aus dem Feed NIE vorliest (Produktentscheidung 20.10.; Code entscheidet, Muster DE/EN, kein
# Modellurteil): (a) rohe Werkzeugschritte ohne Inhalt ("Anrufereignis gelesen", "Datei
# geöffnet", "Grep"), (b) Gedanken und Zweifel, (c) abgehackte Fragmente. Alles mit Inhalt
# bleibt: Ergebnisse ("PR 458 gemergt"), Fortschritt ("baue den Login-Fix") und
# Werkzeugschritte mit Ergebnis ("Logs geprüft: Fehler im Login gefunden").
_THOUGHT = (
    r"(?:hm+|hmm+|ähm|äh|vielleicht|eventuell|möglicherweise|wahrscheinlich|vermutlich"
    r"|mal\s+(?:schauen|sehen|gucken)|schauen\s+wir\s+mal|lass\s+mich|nicht\s+sicher|unsicher"
    r"|ich\s+weiß\s+(?:nicht|noch\s+nicht)|keine\s+ahnung"
    r"|ich\s+(?:frage\s+mich|überlege|glaube|vermute|denke|schätze)"
    r"|ich\s+(?:sehe|finde)\s+(?:aber\s+)?(?:keine|keinen|kein|nichts|nicht)|unklar"
    r"|maybe|perhaps|probably|let\s+me|let's\s+see|actually|i\s+wonder|i\s+(?:think|guess|suspect|believe)"
    r"|not\s+sure|no\s+idea|unclear"
    r"|i\s+(?:don'?t|do\s+not|can'?t|cannot)\s+(?:see|find)|i\s+(?:see|found)\s+no)\b"
)
_THOUGHT_ANY = re.compile(r"(?<!\w)" + _THOUGHT, re.IGNORECASE)
# klar abgetrennter Zweifel-Nachsatz: Komma/Semikolon oder Konjunktion vor dem Zweifel
_THOUGHT_SEP = re.compile(r"(?:\s*[,;]\s*(?:(?:aber|doch|jedoch|allerdings|und|but|though|however|and)\s+)?"
                          r"|\s+(?:aber|doch|jedoch|allerdings|but|though|however)\s+)(?=" + _THOUGHT + ")",
                          re.IGNORECASE)
_SENT = re.compile(r"(?<=[.!?])\s+")
# Pfade, Dateinamen, interne Kennungen nicht vorlesen (samt vorangestellter Präposition/Artikel)
_FILE = re.compile(
    r"(?:\s+(?:in|im|an|aus|zu|zur|zum|von|vom|der|die|das|dem|den|des|to|from|of|the|at|on)){0,2}\s*"
    r"(?:[~.]{0,2}/[\w./-]+|[\w.-]+(?:/[\w.-]+)+|`?\b[\w-]+(?:\.[\w-]+)*\.(?:md|py|ts|tsx|js|jsx|mjs|json"
    r"|ya?ml|toml|html|css|sh|txt|sql|ini|cfg|lock|env)\b`?)", re.IGNORECASE)
# (a) Werkzeugschritt ohne Inhalt: Tool-Name allein, kurzer Satz nur aus Schritt-Verb, Füllwörtern
# und Gegenstand, ohne Ergebnis (kein Doppelpunkt mit Text, keine Zahl, kein Ergebniswort)
_TOOL_NAME = re.compile(r"^(?:Read|Edit|Write|MultiEdit|NotebookRead|NotebookEdit|Grep|Glob|LS|Bash|BashOutput"
                        r"|KillShell|WebFetch|WebSearch|TodoWrite|Task|Agent|ToolSearch|Skill|Monitor"
                        r"|mcp__[\w-]+)\W*$")
_STEP_VERB = re.compile(
    r"(?<!\w)(?:lese|lesen|gelesen|lies|liest|prüfe|prüfen|geprüft|überprüfe|überprüfen|überprüft|suche|suchen"
    r"|gesucht|durchsuche|durchsucht|öffne|öffnen|geöffnet|schaue|schauen|angeschaut|nachgeschaut"
    r"|abrufen|abgerufen|reading|read|reads|checking|checked|check|searching|searched|search"
    r"|opening|opened|open|looking|viewing|viewed|inspecting|inspected|inspect|listing|fetching|fetched|fetch"
    r"|grepping|grep)(?!\w)"
    # Ausführen nur mit allgemeinem Gegenstand ("Befehl ausführen"); "Running migrations" ist Fortschritt
    r"|(?<!\w)(?:führe|ausführen|ausgeführt|running|run|executing|executed|execute)(?!\w)"
    r"(?=.*(?<!\w)(?:befehl|kommando|command|skript|script|tool|werkzeug|hook)(?!\w))"
    r"|(?<!\w)(?:befehl|kommando|command|skript|script|tool|werkzeug|hook)(?!\w)"
    r"(?=.*(?<!\w)(?:aus|ausführen|ausgeführt|run|running|executed)(?!\w))", re.IGNORECASE)
_RESULT = re.compile(
    r"(?<!\w)(?:gemergt|merged|deployt|deployed|grün|green|rot|red|fertig|erledigt|done|behoben|fixed|durch"
    r"|passed|failed|bestanden|geschlossen|closed|gebaut|built|gefunden|found|live|pr|ok)(?!\w)|\d|#\w",
    re.IGNORECASE)
_TOOL_ERROR = re.compile(r"^(?:tool[- ]?)?(?:fehler|error)(?:\s+(?:bei|in|im|von|from|on)\s+\S+)?\W*$"
                         r"|^\S+\s+(?:fehlgeschlagen|failed)\W*$", re.IGNORECASE)
_STEP_MAX_WORDS = 7
# (c) Fragment: endet auf ein Funktionswort oder mit Auslassung (abgeschnittene Zeile)
_DANGLING = {"der", "die", "das", "dem", "den", "des", "ein", "eine", "einen", "einem", "und", "oder", "aber",
             "im", "zur", "zum", "für", "mit", "von", "vom", "bei",
             "the", "a", "and", "or", "but", "of", "for", "with", "from"}   # ohne Partikel: "Login an"


def tool_step(text: str | None) -> bool:
    """(a) Reiner Werkzeugschritt ohne Inhalt ("Anrufereignis gelesen", "lese das Call-Event",
    "Datei geöffnet", "Grep", "Fehler bei Bash")? Mit Ergebnis oder Inhalt nach einem
    Doppelpunkt nie ("Logs geprüft: Fehler im Login gefunden", "Tests gelaufen, 12 rot")."""
    s = " ".join(str(text or "").split()).strip(" .!")
    if not s:
        return False
    if _TOOL_NAME.match(s) or _TOOL_ERROR.match(s):
        return True
    if re.search(r"[:;,]\s*\S", s) or _RESULT.search(s):
        return False
    return bool(_STEP_VERB.search(s)) and len(s.split()) <= _STEP_MAX_WORDS


def fragment(text: str | None) -> bool:
    """(c) Abgehacktes Fragment: endet auf ein Funktionswort oder mit Auslassung."""
    s = str(text or "").strip()
    if s.endswith(("…", "...")):
        return True
    words = re.findall(r"[\wäöüÄÖÜß'-]+", s)
    return not words or words[-1] in _DANGLING   # klein geschrieben: "Schritt A" ist kein Fragment


def _complete(s: str) -> bool:
    return len(s.split()) >= 2 and not fragment(s) and not tool_step(s)


# Rohmeldungen über die eigene Schleife des Agenten (Produktentscheidung 20.10., Live-Call): "Read call
# event", "Wait for next call event", "Ich lese gerade ein Call-Ereignis", "Ich schaue, ob die
# Anruferereignisse korrekt gelesen werden", Zuhören, Warten, Poll-Schleifen. Nie an Delta.
_LOOP_META = re.compile(
    r"\b(?:call|anruf\w*|anrufer\w*)[-\s]?(?:event\w*|ereignis\w*)\b|\bnext\s+(?:call\s+)?event\b"
    r"|\bn(?:ä|ae)chste\w*\s+(?:call-?\s*)?ereignis\w*\b"
    r"|\b(?:listening|zuh(?:ö|oe)r\w*|h(?:ö|oe)re\s+(?:zu|gerade))\b"
    # Warten/Pollen nur auf die Schleife selbst; "wartet auf deine Freigabe" ist Inhalt (20.10.)
    r"|\b(?:wait(?:ing)?\s+for|warte\w*\s+auf)\s+(?:(?:the|a|das|den|die|ein\w*)\s+)?"
    r"(?:n(?:ä|ae)chst\w*|next|neue\w*|new|weitere\w*|more|call\w*|anruf\w*|event\w*|ereignis\w*"
    r"|turn\w*|input\w*|eingabe\w*|nachricht\w*|messages?)\b"
    r"|^\W*poll(?:ing)?\W*$|\b(?:ich\s+)?poll(?:e|t|en)\s+(?:weiter|gerade|wieder)\b|\bpolling\s+(?:l(?:ä|ae)uft|runs?|again)\b"
    r"|\b(?:warte|zuh(?:ö|oe)r|event|listen|wait)[-\s]?(?:schleife|loop)\w*\b"
    r"|\bschleife\s+l(?:ä|ae)uft\b|\bloop\s+(?:running|l(?:ä|ae)uft)\b",
    re.IGNORECASE)


def speakable(text: str | None) -> str | None:
    """Text einer Feed-Zeile, wie Delta ihn erzählen darf, sonst None (Produktentscheidung 20.10.).
    Weg fallen: Fragen, Gedanken/Zweifel, Werkzeugschritte ohne Inhalt, Fragmente, Pfade und
    Dateinamen. Ein Zweifelwort im Hauptteil wirft den ganzen Satz ("Ursache unklar"), nur ein
    klar abgetrennter Nachsatz fällt allein weg, wenn der Rest ein vollständiges Ergebnis ist
    ("PR 458 gemergt, aber ich sehe keine Release-Notes" -> "PR 458 gemergt")."""
    out = []
    for s in _SENT.split(str(text or "").strip()):
        s = s.strip()
        if not s or s.endswith("?") or is_noise_activity(s):
            continue
        m = _THOUGHT_SEP.search(s)
        if m:
            head = s[:m.start()].strip()
            if _THOUGHT_ANY.search(head) or not _complete(_FILE.sub("", head).strip(" ,;:-")):
                continue
            s = head
        elif _THOUGHT_ANY.search(s):
            continue
        s = _FILE.sub("", s).strip(" ,;:-")
        if not s or tool_step(s) or fragment(s) or _LOOP_META.search(s):
            continue
        # Nur Ergebnisse (selfcheck.py, Live-Call 21.10.): Handgriffe und rohe Tool-Namen raus
        kept = results_only(s)
        if kept is None:
            continue
        if kept != s:
            s = kept.rstrip(".")
        out.append(s)
    return " ".join(out) or None


_LINE_HEAD = re.compile(r"^((?:\d{1,2}:\d{2}(?::\d{2})?\s+)?(?:relay:\s+(?:Helfer|helper)\s+[^:]{1,40}:\s+"
                        r"(?:[^:]{1,40}:\s+)?|[A-Za-z][\w.-]{0,30}:\s+)?)(.*)$")


_TOOL_HEAD = re.compile(r"^((?:\d{1,2}:\d{2}(?::\d{2})?\s+)?)([A-Za-z][\w.-]{0,30}):\s+$")


def _drop_tool_label(m: re.Match[str]) -> str:
    return m[1] if is_tool_label(m[2]) else m[0]


def speakable_lines(lines: list[str] | None) -> list[str] | None:
    """Feed für Delta: je Zeile Kopf (Uhrzeit, Tool bzw. Helfer-Label) + speakable(Text);
    reine Gedanken-Zeilen fallen weg. Der Feed der Seite bleibt unberührt."""
    out = []
    for x in lines or []:
        m = _LINE_HEAD.match(x)
        head, body = (m[1], m[2]) if m else ("", x)
        head = _TOOL_HEAD.sub(_drop_tool_label, head)   # "12:00 Bash: ..." -> "12:00 ..." (keine Tool-Namen an Delta)
        t = speakable(body)
        if t:
            out.append(head + t)
    return out or None


def activity_sentence(lines: list[str] | None, dat: str) -> str | None:
    """Ein Satz aus der neuesten Feed-Zeile (ohne Uhrzeit und Tool-Namen). Seit 08.10.2026
    wird er nicht mehr roh gesprochen (Zeilen sind oft englisch), Delta formuliert ihn
    (statustakt.say_instruction). `dat` = Name oder "deinem Agenten" (guide.agent_refs)."""
    desc = activity_desc(lines[-1]) if lines else None
    if not desc:
        return None
    return f"Zuletzt bei {dat}: {desc}."


def _clean(v: object) -> str:
    s = "".join(" " if ch.isspace() else ch for ch in str(v or "") if ch.isspace() or ch.isprintable())
    from .textfix import cut_words  # noqa: PLC0415

    return cut_words(scrub(" ".join(s.split())), LINE_MAX)   # Feed-Zeile auf der Seite: an Wortgrenze


def normalize_activity(payload: object) -> list[str] | None:
    """operator.activity-Payload {"lines": [...]} -> Zeilen (älteste zuerst) im Budget,
    oder None (leer: Block fällt weg). Die neuesten Zeilen bleiben, ältere fallen zuerst."""
    if not isinstance(payload, dict):
        return None
    raw = payload.get("lines")
    if isinstance(raw, str):
        raw = raw.splitlines()
    if not isinstance(raw, list):
        return None
    lines = [c for c in (_clean(x) for x in raw[-ACTIVITY_LINES:]) if c]
    budget = activity_budget()
    while lines and sum(len(x) for x in lines) > budget:
        lines.pop(0)
    if not lines and raw:
        last = _clean(raw[-1])
        lines = [last[:budget].rstrip()] if last else []
    return lines or None


RELAY_TAG = " relay: "  # Helfer-Zeile (POST /api/activity/relay): "HH:MM:SS relay: Helfer <Label>: ..."


def relay_rule(lines: list[str] | None, solo: bool, en: bool) -> str:
    """Zuordnungsregel, nur wenn eine Helfer-Zeile im Feed steht (sonst leer, Prompt unverändert)."""
    if not lines or not any(RELAY_TAG in f" {x}" for x in lines):
        return ""
    if en:
        return (" Lines starting with \"helper <name>:\" come from a helper session working for "
                "the user, not from you or the agent in the call; tell them as that helper's progress"
                + (" (\"<name> ...\")." if solo else "."))
    return (" Zeilen mit \"Helfer <Name>:\" kommen von einer Helfer-Session, die für den Nutzer "
            "arbeitet, nicht von dir oder dem Agenten im Call; erzähl sie als Fortschritt dieses Helfers"
            + (" (\"<Name> ...\")." if solo else "."))


def activity_block(lines: list[str] | None, nom: str, *, rules: bool = True) -> str:
    """Fester Instructions-Abschnitt; leer ohne Zeilen. `nom` = Name oder "dein Agent". rules=False
    (außer Solo): nur die Zeilen mit kurzem Kopf, die Regel steht einmal im festen Kopf
    (board.board_rules)."""
    if not lines:
        return ""
    from . import lang as call_lang

    if not rules and not _solo_first_person():
        from .guide import cap_ref  # noqa: PLC0415

        who, en = cap_ref(nom), call_lang.is_en()
        body = "; ".join(x.rstrip(".") for x in lines) + "."
        return ((f" Recently {who} did (oldest first): " if en else f" Zuletzt hat {who} gemacht (älteste zuerst): ")
                + body + relay_rule(lines, False, en))
    return _activity_block(lines, nom) + relay_rule(lines, _solo_first_person(), call_lang.is_en())


def _solo_first_person() -> bool:
    from . import solo as solo_mode  # noqa: PLC0415

    return solo_mode.first_person()


def _activity_block(lines: list[str], nom: str) -> str:
    from . import lang as call_lang
    from .guide import cap_ref

    who = cap_ref(nom)
    from . import solo as solo_mode  # noqa: PLC0415

    if solo_mode.first_person():  # Solo: dein eigenes Protokoll, nur noch nicht Vorgelesenes
        if call_lang.is_en():
            return (" Your work log (new lines, not read out yet, oldest first; part of the "
                    "status): " + "; ".join(x.rstrip(".") for x in lines) + ". Tell from it in "
                    "first person, briefly and concisely, only what is written there, no tool "
                    "names, no times, never read a line out verbatim.")
        return (" Dein Arbeitsprotokoll (neue Zeilen, noch nicht vorgelesen, älteste zuerst; "
                "gehört zum Status): " + "; ".join(x.rstrip(".") for x in lines) + ". Erzähl "
                "daraus in der Ich-Form, kurz und bündig, nur was dort steht, keine Tool-Namen, "
                "keine Uhrzeiten, nie eine Zeile wörtlich vorlesen.")

    if call_lang.is_en():
        return (f" Recently {who} did (log of its latest work steps, oldest first, replaces "
                f"any earlier one; part of the status): " + "; ".join(
                    x.rstrip(".") for x in lines) + "."
                f" From this you may tell what {who} is doing: always briefly summarized and "
                "concise, in the user's language, in the third person, only what is written there, "
                "without exaggerating, no tool names, no times, never read a line out verbatim. "
                "If the user asks what "
                f"{who} is doing, answer from the newest line, even if the status has no "
                "\"doing now\".")
    return (f" Zuletzt hat {who} gemacht (Protokoll seiner letzten Arbeitsschritte, älteste "
            f"zuerst, ersetzt jedes frühere; gehört zum Status): " + "; ".join(
                x.rstrip(".") for x in lines) + "."
            f" Daraus darfst du erzählen, was {who} gerade macht: immer kurz zusammengefasst und "
            "bündig, in der Sprache des Nutzers, in der dritten Person, nur was dort steht, ohne "
            "zu übertreiben, keine Tool-Namen, keine Uhrzeiten, nie eine Zeile wörtlich vorlesen. "
            "Fragt der Nutzer, was "
            f"{who} gerade macht, antworte aus der neuesten Zeile, auch wenn im Status kein "
            "\"macht gerade\" steht.")
