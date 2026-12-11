"""Status-Takt (Produktentscheidung 08.10.2026, Normal-Modus): Delta sagt in Sprechpausen im vom
Nutzer gewählten Takt, was der Agent im Hintergrund GERADE macht.

Ablauf
- Sobald ein Agent im Raum ist, fragt Delta EINMAL pro Session (nach dessen Begrüßung, in
  einer Pause): "Wie oft soll ich dir sagen, was <Name> im Hintergrund macht: jede Minute,
  alle fünf Minuten, nur wenn etwas passiert, oder gar nicht?". Bis zur Antwort: aus.
  Gefragt wird erst, wenn auch der Operator spürbar ruhig ist (#196, Produktentscheidung 08.10.): keine
  Operator-Aussage in der Queue und die letzte (queued/speaking/spoken) >= ask_quiet_s()
  (8 s) her. Wird die Frage abgebrochen (Operator-Aussage, Nutzer fällt ins Wort), frühestens
  nach ASK_RETRY_S (60 s) neu; höchstens ASK_MAX_TRIES (2) Versuche je Session, ein begonnener
  Versuch zählt. Danach nie mehr fragen: Takt bleibt aus, umstellen geht jederzeit.
- Die Antwort erkennt der CODE (parse_takt, Schlüsselwörter, kein Modellurteil):
  minute | 5min | ereignis | aus. Jederzeit umstellbar ("Updates aus", "jede Minute", ...).
  Eine erkannte Umstell-Phrase bekommt einen festen Bestätigungssatz, keine LLM-Antwort.
- minute/5min: je Takt (60 s / 300 s, Env) höchstens eine Ansage, nur wenn es eine NEUE und
  FRISCHE Info gibt, sonst still. ereignis: Auslöser ist ein Board-Wechsel (neues doing oder
  neues done), nie eine bloße Hook-Zeile; sofort in der nächsten Pause, eine neuere ersetzt die
  wartende (kein Mindestabstand, Produktentscheidung 23.10.).

Frische-Regel (Produktentscheidung 08.10.): Delta sagt nur, was GERADE JETZT passiert. Je Info zählt die
Empfangszeit im Worker (Board doing / neues done: Zeitpunkt des Wechsels; Activity: Zeitpunkt,
zu dem die neueste Zeile erstmals gesehen wurde). Sprechbar ist eine Info nur, wenn sie
seit der letzten Ansage neu ist (seit 23.10. kein Alters-Fenster mehr, nur inhaltlich überholt). Pro Ansage genau EINE
Info, ein Satz (doing vor neuem done vor Activity-Zeile), nie Listen oder Historie. Hat der
Agent dasselbe vor < 10 s selbst gesagt (operator.say), entfällt die Ansage.

WANN und WELCHE Info entscheidet der Code; die FORMULIERUNG macht Delta in einem normalen
Sprech-Turn (Produktentscheidung 08.10.: Activity-Zeilen sind oft englische Tool-Beschreibungen, nie roh
vorlesen): relay.py ruft session.generate_reply(instructions=say_instruction(...)) mit genau
dieser einen Zeile als Grundlage; RelayAgent.llm_node erkennt den Turn an TAKT_MARK, lässt
ihn durch den Ausgabefilter (outfilter.py) laufen und kappt nach dem ersten Satz.

Regler im Call-Panel (Produktentscheidung 09.10.2026, "Delta gibt Statusupdates:"): vier Stufen, die der
Browser über das Datenthema TOPIC_TAKT schickt und der Worker sofort für den Rest des Calls
anwendet (StatusTakt.set_stage). Eine Stufe ist Takt-Modus plus Nachfrage (`pull`: fragt
der Nutzer nach dem Stand, geht operator.status_request an den Agenten):
  off  -> Modus aus, keine Nachfrage beim Agenten, keine Takt-Frage (auch "Updates aus" per Sprache)
  ask  -> Modus aus, Nachfrage an (= heutiges Verhalten, ohne die einmalige Takt-Frage)
  5min -> Modus 5min, Nachfrage an
  live -> Modus ereignis (höchstens eine Ansage je Minute), Nachfrage an
Wählt der Nutzer nichts, bleibt alles wie bisher (Modus aus, Nachfrage an, Delta fragt
einmal). Jede Wahl (Regler oder Sprache) gilt als Antwort: Delta fragt danach nicht mehr.
Werte ohne Stufe gibt es nur per Sprache (jede Minute, alle N Minuten 2..60, halbe Stunde):
Modus minute/min:N, der Browser zeigt sie als Extra-Pill (state every_min) und merkt sie.

Diese Klasse ist reine Logik mit injizierter Uhr; das Sprechen und die Pausen-Prüfung
(relay.py) kommen von außen. Logs ohne Inhalte der Zeilen (PII).
"""

from __future__ import annotations

import logging
import math
import os
import re
from collections.abc import Callable
from dataclasses import dataclass

from . import lang as call_lang
from .activity import activity_desc, is_noise_activity
from .guide import agent_refs

logger = logging.getLogger("voicehook.statustakt")

MODES = ("minute", "5min", "ereignis", "aus")
# Default für alle (Produktentscheidung 19.10.2026, Live-Call: "zu viele Updates ... für die Zukunft immer
# standardmäßig einmal pro Minute"): höchstens eine Ansage je Minute, zusammengefasst. Die
# einmalige Takt-Frage entfällt damit (ask_enabled), umstellen geht per Regler oder Sprache.
DEFAULT_MODE = "minute"

TOPIC_TAKT = "delta.takt"  # Browser -> Worker {stage}; Worker -> Menschen {stage, user_set, active}
STAGES = ("off", "ask", "30s", "1min", "2min", "5min", "live")
_STAGE_MODE = {"off": "aus", "ask": "aus", "30s": "sec:30", "1min": "minute", "2min": "min:2",
               "5min": "5min", "live": "ereignis"}
_MODE_STAGE = {"sec:30": "30s", "minute": "1min", "min:2": "2min", "5min": "5min", "ereignis": "live"}


def ask_enabled() -> bool:
    """Einmalige Takt-Frage am Call-Anfang: seit dem 1-Minuten-Default aus; Env
    VOICEHOOK_STATUS_TAKT_ASK=1 schaltet sie wieder an (dann Default-Modus aus wie früher)."""
    return os.environ.get("VOICEHOOK_STATUS_TAKT_ASK", "").strip().lower() in ("1", "true", "on", "yes")


JOIN_EVERY_MAX_S = 3600  # Join-Parameter status_every: 0 oder 10..59 s oder volle Minuten bis 60


def join_every_mode(n: object) -> str | None:
    """Join-Parameter status_every (Sekunden) -> Modus: 0 = aus (nur auf Frage), 10..59 sec:N,
    volle Minuten 1..60 minute/5min/min:N; sonst None (ungültig)."""
    if not isinstance(n, int) or isinstance(n, bool):
        return None
    if n == 0:
        return "aus"
    if n < 60:
        return sec_mode(n)
    if n % 60 or n > JOIN_EVERY_MAX_S:
        return None
    return every_mode(n // 60)


def mode_seconds(mode: str) -> int:
    """Modus -> Sekunden für den Kontext (0 = keine eigenen Ansagen, -1 = laufend)."""
    if mode == "aus":
        return 0
    if mode == "ereignis":
        return -1
    iv = interval_s(mode)
    return int(iv) if iv else 0


EVERY_MAX_MIN = 60  # freier Takt per Sprache ("alle 10 Minuten"): 2..60 Minuten


def every_mode(n: int) -> str | None:
    """Minuten-Takt -> Modus: 1 -> minute, 5 -> 5min, sonst "min:N" (2..60), ungültig None."""
    if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= EVERY_MAX_MIN:
        return None
    return {1: "minute", 5: "5min"}.get(n, f"min:{n}")


def every_min(mode: str) -> int | None:
    """Modus -> Minuten-Takt (minute 1, 5min 5, min:N N), sonst None."""
    if mode == "minute":
        return 1
    if mode == "5min":
        return 5
    if mode.startswith("min:"):
        try:
            return int(mode[4:])
        except ValueError:
            return None
    return None


# Sekunden-Takt per Sprache (Produktentscheidung 16.10., FX3U: "alle 15 Sekunden"): Modus sec:N. Unter 10 s
# bliebe neben einer Ansage (ein Satz, einige Sekunden) und der Pausen-Prüfung (QUIET_S) kaum
# Raum für den Nutzer; 60 s ist minute.
SEC_MIN = 10


def sec_mode(n: object) -> str | None:
    """Sekunden-Takt -> Modus: 60 -> minute, SEC_MIN..59 -> "sec:N", sonst None."""
    if not isinstance(n, int) or isinstance(n, bool):
        return None
    if n == 60:
        return "minute"
    return f"sec:{n}" if SEC_MIN <= n < 60 else None


def every_sec(mode: str) -> int | None:
    """Modus -> Sekunden-Takt (sec:N N), sonst None."""
    if mode.startswith("sec:"):
        try:
            return int(mode[4:])
        except ValueError:
            return None
    return None


def stage_of(mode: str, pull: bool) -> str | None:
    """Regler-Stufe zu Modus + Nachfrage; andere Werte ("min:10", "sec:15", nur per Sprache)
    haben keine Stufe (Browser: Extra-Pill)."""
    if mode == "aus":
        return "ask" if pull else "off"
    return _MODE_STAGE.get(mode)

MINUTE_S = 60.0          # Env VOICEHOOK_STATUS_TAKT_MINUTE_S
FIVE_MIN_S = 300.0       # Env VOICEHOOK_STATUS_TAKT_5MIN_S
QUIET_S = 2.0            # Nutzer mindestens so lange still (VOICEHOOK_STATUS_TAKT_QUIET_S)
AFTER_TURN_S = 5.0       # nach einem Nutzer-Turn ohne Antwort so lange nicht dazwischen
ASK_AFTER_S = 8.0        # Frage spätestens so lange nach dem Beitritt (Begrüßung abwarten)
ASK_QUIET_S = 8.0        # Frage erst, wenn der Operator so lange ruhig ist (VOICEHOOK_STATUS_TAKT_ASK_QUIET_S)
ASK_RETRY_S = 60.0       # abgebrochene Frage frühestens nach so vielen s erneut
ASK_MAX_TRIES = 2        # höchstens so viele Frageversuche je Session
ANSWER_WINDOW_S = 60.0   # nach der Frage zählen auch knappe Antworten ("gar nicht")
OPERATOR_SAID_S = 10.0   # hat der Agent dasselbe vor < 10 s gesagt: keine Ansage
POLL_S = 1.0             # Takt-Prüfung im Worker
RETRY_WINDOW_S = 15.0    # Ansage ohne Ton abgebrochen: so lange auf die nächste Pause warten


def _env_s(name: str, default: float) -> float:
    """Sekunden aus der Env (> 0), ungültig -> Default."""
    try:
        v = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return v if v > 0 else default


def interval_s(mode: str) -> float | None:
    """Takt je Modus (minute 60 s, 5min 300 s, min:N N x Minute, sec:N N s), sonst None."""
    if mode == "minute":
        return _env_s("VOICEHOOK_STATUS_TAKT_MINUTE_S", MINUTE_S)
    if mode == "5min":
        return _env_s("VOICEHOOK_STATUS_TAKT_5MIN_S", FIVE_MIN_S)
    n = every_min(mode)
    if n is not None:
        return n * _env_s("VOICEHOOK_STATUS_TAKT_MINUTE_S", MINUTE_S)
    sec = every_sec(mode)
    return float(sec) if sec is not None else None


def event_min_s() -> float:
    """Ereignis-Stufe: kein Mindestabstand mehr (Produktentscheidung 23.10., keine starren Zeitlimits)."""
    return 0.0


def fresh_s() -> float:
    """Kein Frische-Fenster mehr (Produktentscheidung 23.10.: keine starren Zeitlimits). Eine Info verfällt nur
    inhaltlich: je Operator und Art zählt nur die neueste (ein neues doing ersetzt das alte),
    schon Gesagtes nie wieder (self.said), vom Agenten selbst Gesagtes gilt als gesagt."""
    return math.inf


def quiet_s() -> float:
    return _env_s("VOICEHOOK_STATUS_TAKT_QUIET_S", QUIET_S)


def ask_quiet_s() -> float:
    return _env_s("VOICEHOOK_STATUS_TAKT_ASK_QUIET_S", ASK_QUIET_S)


# ----- Sätze (fest, deterministisch) -------------------------------------------------
GROUP_MAX = 4  # bis zu so vielen Agenten nennt die Frage alle Labels, darüber "deine N Agenten"


def _join(names: list[str], en: bool) -> str:
    return names[0] if len(names) == 1 else (
        ", ".join(names[:-1]) + (" and " if en else " und ") + names[-1])


def question(name: str | list[str] | tuple | None) -> str:
    """Einmalige Takt-Frage. Mehrere Agenten (Produktentscheidung 10.10.): alle Labels ("was dev2 und
    Promo-Agent im Hintergrund machen"), ab GROUP_MAX + 1 "deine N Agenten"."""
    names = [n for n in (name if isinstance(name, (list, tuple)) else [name]) if n]
    en = call_lang.is_en()
    from . import solo as solo_mode  # noqa: PLC0415

    if solo_mode.first_person():  # Solo: Delta ist der Agent
        if en:
            return ("How often should I tell you what I'm doing in the background: every minute, "
                    "every five minutes, only when something happens, or not at all?")
        return ("Wie oft soll ich dir sagen, was ich im Hintergrund mache: jede Minute, alle fünf "
                "Minuten, nur wenn etwas passiert, oder gar nicht?")
    if len(names) > GROUP_MAX:
        who, many = (f"your {len(names)} agents" if en else f"deine {len(names)} Agenten"), True
    elif len(names) > 1:
        who, many = _join(names, en), True
    else:
        who, many = agent_refs(names[0] if names else None)["nom"], False
    if en:
        return (f"How often should I tell you what {who} {'are' if many else 'is'} doing in the "
                "background: every 15 seconds, every minute, every five minutes, only when "
                "something happens, or not at all?")
    return (f"Wie oft soll ich dir sagen, was {who} im Hintergrund {'machen' if many else 'macht'}: "
            "alle 15 Sekunden, jede Minute, alle fünf Minuten, nur wenn etwas passiert, oder gar nicht?")


CONFIRM = {
    "minute": "Alles klar, ab jetzt jede Minute ein kurzes Update.",
    "5min": "Alles klar, ab jetzt alle fünf Minuten ein kurzes Update.",
    "ereignis": "Alles klar, ich melde mich nur, wenn etwas passiert.",
    "aus": "Alles klar, keine Updates.",
}
CONFIRM_EN = {
    "minute": "Alright, from now on a short update every minute.",
    "5min": "Alright, from now on a short update every five minutes.",
    "ereignis": "Alright, I'll only speak up when something happens.",
    "aus": "Alright, no updates.",
}


def confirm(mode: str) -> str:
    """Fester Bestätigungssatz in der Call-Sprache."""
    sec = every_sec(mode)
    if sec is not None:
        return (f"Alright, from now on a short update every {sec} seconds." if call_lang.is_en()
                else f"Alles klar, ab jetzt alle {sec} Sekunden ein kurzes Update.")
    n = every_min(mode) if mode not in CONFIRM else None
    if n is not None:
        return (f"Alright, from now on a short update every {n} minutes." if call_lang.is_en()
                else f"Alles klar, ab jetzt alle {n} Minuten ein kurzes Update.")
    return (CONFIRM_EN if call_lang.is_en() else CONFIRM)[mode]


def _every_words(mode: str, en: bool) -> str | None:
    """Takt in Worten ("alle 30 Sekunden", "jede Minute"), None ohne festen Takt."""
    sec = every_sec(mode)
    if sec is not None:
        return f"every {sec} seconds" if en else f"alle {sec} Sekunden"
    n = every_min(mode)
    if n is None:
        return None
    if n == 1:
        return "every minute" if en else "jede Minute"
    if n == 5:
        return "every five minutes" if en else "alle fünf Minuten"
    return f"every {n} minutes" if en else f"alle {n} Minuten"


_POOL_FIXED = {
    "ereignis": ("Okay, ich melde mich jetzt nur noch, wenn etwas passiert.",
                 "Gut, Updates jetzt nur bei Neuigkeiten."),
    "aus": ("Okay, Updates sind aus.", "Gut, von mir aus sage ich jetzt nichts mehr."),
    "ask": ("Alles klar, Updates nur noch, wenn du fragst.", "Okay, den Stand sage ich jetzt nur auf Frage.",
            "Gut, ich melde mich nur, wenn du nachfragst."),
}
_POOL_FIXED_EN = {
    "ereignis": ("Okay, I'll only speak up now when something happens.",
                 "Sure, updates only when there's news."),
    "aus": ("Okay, updates are off.", "Sure, I won't bring it up on my own anymore."),
    "ask": ("Alright, updates only when you ask.", "Okay, I'll give the status only when asked.",
            "Sure, I'll only report when you ask."),
}


def confirm_pool(key: str) -> list[str]:
    """Varianten der Bestätigung (Produktentscheidung 20.10.: nie zweimal derselbe Satz hintereinander).
    key = Modus oder "ask" (Regler "Nur auf Frage"); erste Variante = confirm(mode)."""
    en = call_lang.is_en()
    if key == "ask":
        return list((_POOL_FIXED_EN if en else _POOL_FIXED)["ask"])
    w = _every_words(key, en)
    if w is not None:
        if en:
            return [confirm(key), f"Okay, updates now {w}.", f"Sure, I'll check in {w}.",
                    f"Got it, an update {w} from now on."]
        return [confirm(key), f"Okay, Updates jetzt {w}.", f"Gut, ich melde mich jetzt {w}.",
                f"Mach ich, ab jetzt {w} ein Update."]
    return [confirm(key), *(_POOL_FIXED_EN if en else _POOL_FIXED)[key]]


TAKT_MARK = "[Status-Takt]"  # erste Zeichen der Turn-Instruktion (RelayAgent.llm_node)
_SOURCE = {
    "doing": "aus dem Status, was {nom} gerade macht",
    "done": "aus dem Status, was {nom} gerade erledigt hat",
    "activity": "der neueste Eintrag aus dem Arbeitsprotokoll von {dat}",
    "decision": "eine offene Entscheidung, die {nom} dem Nutzer vorlegt",
}
_SOURCE_EN = {
    "doing": "from the status, what {nom} is doing right now",
    "done": "from the status, what {nom} just finished",
    "activity": "the newest entry from the work log of {dat}",
    "decision": "an open decision {nom} puts to the user",
}


_SOURCE_SOLO = {
    "doing": "aus deinem Status, was du gerade machst",
    "done": "aus deinem Status, was du gerade erledigt hast",
    "activity": "der neueste Eintrag aus deinem Arbeitsprotokoll",
    "decision": "eine offene Entscheidung, die du dem Nutzer vorlegst",
}
_SOURCE_SOLO_EN = {
    "doing": "from your status, what you are doing right now",
    "done": "from your status, what you just finished",
    "activity": "the newest entry from your work log",
    "decision": "an open decision you put to the user",
}


# In Worten des Nutzers (Live-Beobachtung Produktentscheidung 19.10. abends: Delta erzählte von Konflikt-Markern
# und Hook-Schlüsseln): was für ihn fertig ist oder auf ihn wartet, keine internen Entwicklerschritte.
USER_TERMS = (' Sag es in Worten des Nutzers: was für ihn fertig ist, was läuft oder auf ihn wartet; interne Entwicklerschritte (Konflikt-Marker, Hooks, Schlüssel, Dateien, Befehle, einzelne Tests) lässt du weg, außer er fragt danach.')
USER_TERMS_EN = (" Say it in the user's terms: what is done for them, what is running or waiting for them; leave out internal developer steps (conflict markers, hooks, keys, files, commands, single tests) unless they ask.")

# Konkret statt Floskel (Produktentscheidung 10.10., Raum 89WL: "Promo-Agent macht Fixes"): Delta nennt den
# INHALT der Zeile (was genau, welches Ergebnis, welche Ursache), in eigenen Worten.
_RULES = ("Nenne konkret den Inhalt: was genau, welches Ergebnis oder welche Ursache, mit den "
          "Fakten aus der Zeile, in deinen eigenen Worten. Nicht verallgemeinern: keine Floskeln "
          "wie \"arbeitet an Fixes\" oder \"ist beschäftigt\". Lies es nie wörtlich vor, keine "
          "Tool-Namen, keine Uhrzeit, nichts dazuerfinden, keine Frage, kein Wartesatz, kein "
          "Hinweis darauf, dass dies ein Update ist."
          + USER_TERMS)
_RULES_EN = ("Say the actual content: what exactly, which result or which cause, with the facts "
             "from the line, in your own words. Do not generalize: no filler like \"is working on "
             "fixes\" or \"is busy\". Never read it out verbatim, no tool names, no times, "
             "invent nothing, no question, no holding line, no hint that this is an update."
             + USER_TERMS_EN)


def decision_sentence(name: str | None) -> str:
    """Fester Satz für eine neue Entscheidung (Live-Bug 19.10. abends: Delta las eine Helfer-Frage
    ungefragt ganz vor; das Board zeigt sie): nur dass sie dort steht und von wem."""
    from . import solo as solo_mode  # noqa: PLC0415

    if solo_mode.first_person() or not name:
        return call_lang.pick("Neue Frage auf dem Board.", "New question on the board.")
    return call_lang.pick(f"Neue Frage von {name} auf dem Board.", f"New question from {name} on the board.")


_DEC_HIDDEN = "(Frage steht auf dem Board, nicht vorlesen)"
_DEC_HIDDEN_EN = "(question is on the board, do not read it out)"


def say_instruction(kind: str, text: str, name: str | None) -> str:
    """Turn-Instruktion für Delta: genau EIN kurzer Satz aus genau dieser einen Info, in der
    Sprache des Nutzers, dritte Person, konkret mit dem Inhalt der Zeile (Zeilen oft englisch).
    Solo (solo.first_person): Delta ist der Agent, Ich-Form. Entscheidung: nie den Fragetext."""
    from . import solo as solo_mode  # noqa: PLC0415

    if kind == "decision":
        text = call_lang.pick(_DEC_HIDDEN, _DEC_HIDDEN_EN)
    if kind == "helper":   # Helfer-Zeile: immer dritte Person mit Label, nie Ich-Form (Produktentscheidung 20.10.)
        return f"{TAKT_MARK} " + helper_say(text, name)

    if solo_mode.first_person():
        if call_lang.is_en():
            src = _SOURCE_SOLO_EN.get(kind, _SOURCE_SOLO_EN["activity"])
            return (f"{TAKT_MARK} On your own, say exactly one short sentence now about what you "
                    f"are doing, in the user's language and in first person (I). The only basis is "
                    f"this, {src}: \"{text}\". {_RULES_EN}")
        src = _SOURCE_SOLO.get(kind, _SOURCE_SOLO["activity"])
        return (f"{TAKT_MARK} Sag jetzt von dir aus genau einen kurzen Satz, was du gerade machst, "
                f"in der Sprache des Nutzers und in der Ich-Form. Grundlage ist nur das hier, "
                f"{src}: \"{text}\". {_RULES}")
    refs = agent_refs(name)
    nom = refs["nom"]
    if call_lang.is_en():
        src = _SOURCE_EN.get(kind, _SOURCE_EN["activity"]).format(nom=nom, dat=refs["dat"])
        return (f"{TAKT_MARK} On your own, say exactly one short sentence now about what {nom} "
                f"is doing, in the user's language and in the third person. The only basis is "
                f"this, {src}: \"{text}\". {_RULES_EN}")
    src = _SOURCE.get(kind, _SOURCE["activity"]).format(nom=nom, dat=refs["dat"])
    return (f"{TAKT_MARK} Sag jetzt von dir aus genau einen kurzen Satz, was {nom} gerade macht, "
            f"in der Sprache des Nutzers und in der dritten Person. Grundlage ist nur das hier, "
            f"{src}: \"{text}\". {_RULES}")


def _helper_ref(name: str | None, en: bool) -> str:
    """Eine Helfer-Session nur beim Namen, ohne Artikel, Pronomen oder "Helfer"/"Helferin"
    (Produktentscheidung 05.11.2026); ohne Namen "ein Agent"."""
    name = (name or "").strip()
    return name or ("an agent" if en else "ein Agent")


_HELPER_RULE = (" Helfer arbeiten für den Nutzer, ihre Zeilen sind nie deine eigene Arbeit: sprich "
                "von ihnen in der dritten Person (\"{ref} ...\"), nie in der Ich-Form. Nur Ergebnisse "
                "und klare Schritte, nie Gedanken, Zweifel oder Vermutungen, keine Pfade, Dateinamen "
                "oder Kennungen.")
_HELPER_RULE_EN = (" Helpers work for the user, their lines are never your own work: speak of them "
                   "in the third person (\"{ref} ...\"), never in first person. Only results and clear "
                   "steps, never thoughts, doubts or guesses, no paths, file names or identifiers.")


def helper_say(text: str, name: str | None) -> str:
    """Ein Satz aus genau einer Helfer-Zeile, dritte Person mit Label (ohne Marke)."""
    en = call_lang.is_en()
    ref = _helper_ref(name, en)
    if en:
        return (f"On your own, say exactly one short sentence now about what {ref} is doing, in the "
                f"user's language, in the third person. The only basis is this, the newest line from "
                f"{ref}: \"{text}\". {_RULES_EN}" + _HELPER_RULE_EN.format(ref=_helper_ref("<name>", en)))
    return (f"Sag jetzt von dir aus genau einen kurzen Satz, was {ref} gerade macht, in der Sprache "
            f"des Nutzers und in der dritten Person. Grundlage ist nur das hier, die neueste Zeile von "
            f"{ref}: \"{text}\". {_RULES}" + _HELPER_RULE.format(ref=_helper_ref("<Name>", en)))


def helper_parts(items: list[tuple[str, str]], en: bool) -> str:
    """Helfer-Punkte [(Name, Text)] als eigener Abschnitt mit Label, getrennt vom Ich-Stream."""
    if not items:
        return ""
    body = "; ".join(f"{'helper' if en else 'Helfer'} {n}: \"{t}\"" for n, t in items)
    if en:
        return (f" Separately, from the helpers (not your own work): {body}."
                + _HELPER_RULE_EN.format(ref=_helper_ref("<name>", en)))
    return (f" Getrennt davon, von den Helfern (nicht deine eigene Arbeit): {body}."
            + _HELPER_RULE.format(ref=_helper_ref("<Name>", en)))


TAKT_MARK2 = "[Status-Takt 2]"  # zwei Agenten, zwei Sätze (RelayAgent.llm_node)


def multi_instruction(items: list[tuple[str, str, str | None]]) -> str:
    """Zwei frische Punkte von zwei Agenten (Produktentscheidung 10.10.): je Agent genau ein Satz mit seinem
    Namen. items = [(kind, text, name), ...]."""
    en = call_lang.is_en()
    parts = []
    for kind, text, name in items:
        if kind == "decision":
            text = _DEC_HIDDEN_EN if en else _DEC_HIDDEN
        if kind == "helper":
            parts.append(f"{_helper_ref(name, en)}: \"{text}\"")
            continue
        refs = agent_refs(name)
        src = (_SOURCE_EN if en else _SOURCE).get(kind, (_SOURCE_EN if en else _SOURCE)["activity"])
        parts.append(f"{refs['nom']} ({src.format(nom=refs['nom'], dat=refs['dat'])}): \"{text}\"")
    if en:
        return (f"{TAKT_MARK2} On your own, say now in the user's language one short sentence per "
                f"agent, in the third person, each starting with the agent's name. The only basis is "
                f"this: {'; '.join(parts)}. {_RULES_EN}")
    return (f"{TAKT_MARK2} Sag jetzt von dir aus in der Sprache des Nutzers je Agent genau einen "
            f"kurzen Satz in der dritten Person, jeder beginnt mit dem Namen des Agenten. Grundlage "
            f"ist nur das hier: {'; '.join(parts)}. {_RULES}")


_STREAM_KIND = {"doing": "mache gerade", "done": "erledigt", "open": "offen",
                "activity": "Protokoll",
                "decision": "neue Frage auf dem Board (nur sagen, dass sie dort steht und von wem, nie vorlesen)"}
_STREAM_KIND_EN = {"doing": "doing now", "done": "done", "open": "open",
                   "activity": "work log",
                   "decision": "new question on the board (only say that it is there and from whom, never read it out)"}
_STREAM_RULES = ("Nenne konkret den Inhalt in deinen eigenen Worten, nichts dazuerfinden, keine "
                 "Tool-Namen, keine Uhrzeit, kein Wartesatz, kein Hinweis darauf, dass dies ein "
                 "Update ist. Eine neue Frage nennst du nur als \"Neue Frage von <wer> auf dem Board\", nie vorlesen. Jeder Punkt behält "
                 "seine Art: was unter mache gerade oder offen steht, sagst du als laufend oder "
                 "geplant (\"ich bin dran\", \"läuft noch\"), nie in der Vergangenheit; fertig, "
                 "grün, durch, gemergt, deployt oder geschlossen ist nur, was wörtlich unter "
                 "erledigt steht. Laufendes und Erledigtes nie in einem Satz vermischen." + USER_TERMS)
_STREAM_RULES_EN = ("Say the actual content in your own words, invent nothing, no tool names, no "
                    "times, no holding line, no hint that this is an update. Mention a new question "
                    "only as \"New question from <who> on the board\", never read it out. Every item keeps its kind: anything under doing now or open you "
                    "say as ongoing or planned (\"I'm on it\", \"still running\"), never in the past "
                    "tense; only what literally stands under done is finished, green, passed, "
                    "merged, deployed or closed. Never mix ongoing and done items in one sentence."
                    + USER_TERMS_EN)


def stream_instruction(items: list[tuple[str, str]]) -> str:
    """Solo-Streaming (relay._stream_tick): alle wartenden Elemente in EINER kurzen Ansage,
    höchstens zwei Sätze, Ich-Form. items = [(Art, Text)], Art doing/done/open/activity/decision."""
    en = call_lang.is_en()
    helpers = [tuple(t.split(": ", 1)) for k, t in items if k == "helper" and ": " in t]
    items = [(k, t) for k, t in items if k != "helper"]
    if not items:   # nur Helfer: dritte Person, nie Ich-Form (Produktentscheidung 20.10.)
        if en:
            return (f"{TAKT_MARK2} On your own, say now in the user's language, at most two short "
                    f"sentences about what is new with your helpers." + helper_parts(helpers, en)
                    + f" {_STREAM_RULES_EN}")
        return (f"{TAKT_MARK2} Sag jetzt von dir aus in der Sprache des Nutzers, höchstens zwei kurze "
                f"Sätze, was es Neues bei deinen Helfern gibt." + helper_parts(helpers, en)
                + f" {_STREAM_RULES}")
    hp = helper_parts(helpers, en)
    helper = any(k == "activity" and _HELPER.match(t or "") for k, t in items)
    if en:
        parts = "; ".join(f"{_STREAM_KIND_EN.get(k, k)}: \"{t}\"" for k, t in items)
        return (f"{TAKT_MARK2} On your own, say now in first person (I), in the user's language, "
                f"at most two short sentences about what is new. The only basis is this, from your "
                f"status, work log and decisions: {parts}.{hp} {_STREAM_RULES_EN}"
                + (" Lines \"helper <name>: ...\" are progress of your helper, not your own work: "
                   "say \"<name> ...\"." if helper else ""))
    parts = "; ".join(f"{_STREAM_KIND.get(k, k)}: \"{t}\"" for k, t in items)
    return (f"{TAKT_MARK2} Sag jetzt von dir aus in der Ich-Form, in der Sprache des Nutzers, "
            f"höchstens zwei kurze Sätze, was es Neues gibt. Grundlage ist nur das hier, aus deinem "
            f"Status, Protokoll und deinen Entscheidungen: {parts}.{hp} {_STREAM_RULES}"
            + (" Zeilen \"Helfer <Name>: ...\" sind Fortschritt deines Helfers, nicht deine eigene "
               "Arbeit: sag \"<Name> ...\"." if helper else ""))


# Helfer-Zeile aus POST /api/activity/relay (bridge.relay_line), nach activity_desc
_HELPER = re.compile(r"^(?:Helfer|helper) [^:]{1,40}: ")


def summary_instruction(items: list[tuple[str, str, str | None]]) -> str:
    """Takt-Ansage (Produktentscheidung 19.10.): ALLES Neue seit der letzten Ansage in EINER Zusammenfassung,
    höchstens zwei kurze Sätze, dritte Person; items = [(Art, Text, Label)] in Eingangsfolge,
    Art doing/done/activity/decision. Mehrere Agenten: jeder Punkt trägt sein Label."""
    en = call_lang.is_en()
    kinds = _STREAM_KIND_EN if en else _STREAM_KIND
    helpers = [(w, t) for k, t, w in items if k == "helper"]   # eigener Abschnitt mit Label (20.10.)
    items = [x for x in items if x[0] != "helper"]
    hp = helper_parts(helpers, en)
    if not items:
        if en:
            return (f"{TAKT_MARK2} On your own, sum up now in the user's language, at most two short "
                    f"sentences, what is new with the agent's helpers.{hp} {_STREAM_RULES_EN}")
        return (f"{TAKT_MARK2} Fass jetzt von dir aus in der Sprache des Nutzers in höchstens zwei kurzen "
                f"Sätzen zusammen, was es Neues bei den Helfern des Agenten gibt.{hp} {_STREAM_RULES}")
    labels = {who for _k, _t, who in items}
    many = len(labels) > 1
    helper = any(k == "activity" and _HELPER.match(t or "") for k, t, _w in items)

    def one(k: str, t: str, who: str | None) -> str:
        head = f"{agent_refs(who)['nom']}, " if many else ""
        if k == "decision":   # nie den Fragetext: das Board zeigt ihn (Live-Bug 19.10. abends)
            t = _DEC_HIDDEN_EN if en else _DEC_HIDDEN
        return f"{head}{kinds.get(k, k)}: \"{t}\""

    parts = "; ".join(one(k, t, w) for k, t, w in items)
    nom = agent_refs(next(iter(labels)) if len(labels) == 1 else None)["nom"]
    if en:
        who = "your agents" if many else nom
        return (f"{TAKT_MARK2} On your own, sum up now in the user's language, in the third person, "
                f"at most two short sentences, what is new with {who}. Summarize, do not list "
                f"every item. The only basis is this, from status, work log and decisions: {parts}.{hp} "
                f"{_STREAM_RULES_EN}"
                + (" Lines \"helper <name>: ...\" are progress of a helper of the agent: say "
                   "\"<name> ...\"." if helper else ""))
    who = "deinen Agenten" if many else agent_refs(next(iter(labels)) if labels else None)["dat"]
    return (f"{TAKT_MARK2} Fass jetzt von dir aus in der Sprache des Nutzers, in der dritten Person, "
            f"in höchstens zwei kurzen Sätzen zusammen, was es Neues bei {who} gibt. Zusammenfassen, "
            f"nicht jeden Punkt aufzählen. Grundlage ist nur das hier, aus Status, Protokoll und "
            f"Entscheidungen: {parts}.{hp} {_STREAM_RULES}"
            + (" Zeilen \"Helfer <Name>: ...\" sind Fortschritt eines Helfers des Agenten: sag "
               "\"<Name> ...\"." if helper else ""))


def is_takt_instruction(text: object) -> bool:
    from .humanstate import RETURN_MARK  # noqa: PLC0415

    return isinstance(text, str) and (text.startswith(TAKT_MARK) or text.startswith(TAKT_MARK2)
                                      or text.startswith(RETURN_MARK))


def takt_sentences(text: object) -> int:
    """Wie viele Sätze die Takt-Ansage haben darf (RelayAgent: Kappung nach N Sätzen);
    Rückkehr-Zusammenfassung nach Ton aus (humanstate.py): so viele, wie sie sagt."""
    from .humanstate import return_sentences  # noqa: PLC0415

    n = return_sentences(text)
    if n is not None:
        return n
    return 2 if isinstance(text, str) and text.startswith(TAKT_MARK2) else 1


# ----- Antwort-Erkennung (Code, kein LLM) --------------------------------------------
_N5 = r"(?:5|fünf|fuenf|funf|five)"
_PATTERNS: dict[str, re.Pattern] = {
    "5min": re.compile(
        rf"\b(?:alle|jede|every|einmal\s+(?:in|pro|alle))\s+{_N5}\s+minuten?\b"
        rf"|\b{_N5}\s*-?\s*minuten?(?:\s*-?\s*takt)?\b|\bevery\s+{_N5}\s+minutes\b"),
    "minute": re.compile(
        r"\b(?:jede|jeder|jeden|alle|every|einmal\s+(?:pro|die|in\s+der|je)|pro)\s+minute\b"
        r"|\bminütlich\b|\bminuetlich\b|\balle\s+(?:60|sechzig)\s+sekunden\b"
        r"|\bminuten\s*-?\s*takt\b"),
    "ereignis": re.compile(
        r"\b(?:wenn|falls|sobald)\s+(?:sich\s+)?(?:etwas|was|irgendwas|irgendetwas)\s+"
        r"(?:neues\s+)?(?:passiert|tut|ändert|aendert|geschieht|los\s+ist)\b"
        r"|\b(?:wenn|falls|sobald)\s+es\s+(?:etwas|was)\s+neues\s+gibt\b"
        r"|\bbei\s+(?:änderungen|aenderungen|neuigkeiten|ereignissen|wechseln)\b"
        r"|\bwhen\s+something\s+(?:happens|changes)\b|\bereignis(?:se|basiert)?\b"
        r"|\b(?:when|whenever|if)\s+(?:something|anything)\s+(?:new\s+|important\s+)?"
        r"(?:happens|changes|comes\s+up)\b|\bon\s+(?:changes|events|news)\b|\bevent\s*-?\s*based\b"
        # FHQL 10.10.: "keep me updated (on board and activity)", "halt mich auf dem Laufenden"
        r"|\bkeep\s+me\s+(?:updated|posted|informed|in\s+the\s+loop)\b|\bupdate\s+me\b"
        r"|\bgive\s+me\s+(?:status\s+)?updates\b|\bhalt(?:e)?\s+mich\s+(?:auf\s+dem\s+laufenden|informiert)\b"
        r"|\bgib\s+mir\s+(?:status\s*-?\s*)?updates\b"),
    "aus": re.compile(
        r"\b(?:updates?|status\s*-?\s*updates?|statusupdates?|statusmeldungen|meldungen|ansagen"
        r"|takt|status)\s+(?:aus|ausschalten|abschalten|ausmachen|abstellen|stoppen|beenden"
        r"|weg|off)\b"
        r"|\b(?:keine|kein)\s+(?:updates?|status\s*-?\s*updates?|statusupdates?|statusmeldungen"
        r"|meldungen|ansagen|zwischenstände|zwischenstaende)\b"
        r"|\b(?:mach|mache|schalt|schalte|stell|stelle)\s+(?:die\s+|mal\s+die\s+)?"
        r"(?:updates?|meldungen|ansagen|statusupdates?)\s+(?:aus|ab)\b"
        r"|\bno\s+(?:more\s+)?updates\b|\bupdates?\s+off\b"
        r"|\b(?:turn|switch|shut)\s+(?:off\s+)?(?:the\s+)?(?:status\s+)?updates?(?:\s+off)?\b"
        r"|\b(?:stop|mute|disable|pause)\s+(?:the\s+)?(?:status\s+)?updates?\b"
        r"|\b(?:hör|hoer|höre|hoere)\s+(?:mal\s+)?(?:bitte\s+)?auf\s+mit\s+(?:den\s+)?"
        r"(?:updates?|status\s*-?\s*updates?|statusupdates?|statusmeldungen|meldungen|ansagen)\b"),
}
# Freier Minuten-Takt per Sprache ("alle 10 Minuten", "every two minutes", "jede halbe
# Stunde"): Modus min:N (Regler: Extra-Pill), 1 und 5 bleiben minute/5min.
_NUM_WORDS = {
    "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "fuenf": 5, "sechs": 6, "sieben": 7, "acht": 8,
    "neun": 9, "zehn": 10, "elf": 11, "zwölf": 12, "zwoelf": 12, "fünfzehn": 15, "fuenfzehn": 15,
    "zwanzig": 20, "dreißig": 30, "dreissig": 30, "fünfundvierzig": 45, "sechzig": 60,
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30,
    "sixty": 60,
}
_NUM = r"(?P<n>\d{1,2}|" + "|".join(sorted(_NUM_WORDS, key=len, reverse=True)) + r")"
_EVERY = re.compile(
    rf"\b(?:alle|jede|every|einmal\s+(?:in|pro|alle))\s+{_NUM}\s*-?\s*(?:minuten?|min|minutes?)\b"
    rf"|\b{_NUM.replace('?P<n>', '?P<n2>')}\s*-?\s*(?:minuten?|minutes?)(?:\s*-?\s*takt)?\b")
_SEC = r"(?:sekunden?|sek\.?|seconds?|secs?)"
_EVERY_SEC = re.compile(
    rf"\b(?:alle|jede|every)\s+{_NUM}\s*-?\s*{_SEC}(?!\w)"
    rf"|\b{_NUM.replace('?P<n>', '?P<n2>')}\s*-?\s*{_SEC}(?!\w)")
_EVERY_FIXED = (
    (re.compile(r"\b(?:jede|alle|every)\s+(?:viertelstunde|quarter\s+(?:of\s+an\s+)?hour)\b"), 15),
    (re.compile(r"\b(?:jede|alle|every)\s+halbe\s+stunde\b|\bevery\s+half\s+(?:an\s+)?hour\b"), 30),
    (re.compile(r"\b(?:jede|alle|every)\s+(?:stunde|hour)\b|\bstündlich\b|\bhourly\b"), 60),
)


def _every_hits(t: str, *, bare: bool) -> list[tuple[int, int, str]]:
    """Freie Minuten-Takte; die nackte Form ("Zehn Minuten.") nur direkt nach der Frage
    (`bare`), sonst wäre jede Zeitangabe eine Umstellung und erreichte den Agenten nicht."""
    out = []
    for m in _EVERY.finditer(t):
        if m.group("n2") and not bare:
            continue
        raw = m.group("n") or m.group("n2")
        n = int(raw) if raw.isdigit() else _NUM_WORDS.get(raw)
        mode = every_mode(n) if n is not None else None
        if mode is not None:
            out.append((m.start(), m.end(), mode))
    for pat, n in _EVERY_FIXED:
        out.extend((m.start(), m.end(), every_mode(n)) for m in pat.finditer(t))
    for m in _EVERY_SEC.finditer(t):  # Sekunden-Takt, nackt ("Fünfzehn Sekunden.") nur als Antwort
        if m.group("n2") and not bare:
            continue
        raw = m.group("n") or m.group("n2")
        n = int(raw) if raw.isdigit() else _NUM_WORDS.get(raw)
        mode = sec_mode(n) if n is not None else None
        if mode is not None:
            out.append((m.start(), m.end(), mode))
    return out


# Nur direkt nach der Frage: knappe Antworten ohne Schlüsselwort
_ANSWER_AUS = re.compile(r"\b(?:gar\s+nicht|garnicht|überhaupt\s+nicht|gar\s+keine|nie|niemals"
                         r"|never|not\s+at\s+all)\b|^\W*(?:off|none|no\s+thanks)\W*$")
_ANSWER_WORDS = {
    "minute": re.compile(r"^\W*(?:eine\s+|jede\s+)?minute\W*$"),
    "5min": re.compile(rf"^\W*{_N5}\W*$"),
}
_NEGATION = frozenset({"nicht", "kein", "keine", "nie", "not", "no"})
# Wörter, die neben einem Signal stehen dürfen ("Ja, bitte jede Minute, danke"). Alles
# andere macht aus der Äußerung einen normalen Satz ("In fünf Minuten bin ich zurück").
_ALLOWED = frozenset([
    "ok", "okay", "okey", "oke", "ja", "jo", "jap", "jup", "gut", "alles", "klar", "dann", "bitte",
    "danke", "dankeschön", "lieber", "doch", "also", "mal", "so", "einfach", "gerne", "gern",
    "ähm", "äh", "ah", "hm", "hmm", "mhm", "nur", "eher", "besser", "mir", "mich", "uns", "sag",
    "sagst", "sage", "sagen", "gib", "geben", "bescheid", "update", "updates", "status",
    "statusupdate", "statusupdates", "meldung", "meldungen", "info", "infos", "ein", "eine",
    "einen", "kurz", "kurzes", "kurze", "kurzen", "was", "er", "sie", "es", "macht", "gerade",
    "im", "hintergrund", "dein", "deine", "agent", "ab", "jetzt", "von", "an", "delta", "und",
    "mit", "nein", "nee", "nicht", "mehr", "reicht", "vollkommen", "völlig", "das", "wäre",
    "würde", "fände", "finde", "ich", "gut", "super", "prima", "perfekt", "genau", "sonst",
    "immer", "sobald", "etwas", "da", "zu", "brauche", "brauch", "will", "möchte", "möcht",
    "hätte", "hätt", "reichen", "reicht's", "please", "just", "yes", "yeah", "thanks", "the", "a",
    "me", "give", "tell",
    # Englisch (Call-Sprache en): Füll- und Kontextwörter rund um die Antwort
    "ok", "okay", "alright", "sure", "well", "oh", "um", "uh", "only", "rather", "maybe", "let's",
    "lets", "i", "i'd", "id", "i'll", "would", "like", "want", "prefer", "an", "one", "update",
    "it", "what", "he", "she", "they", "is", "doing", "in", "background", "your", "my", "from",
    "now", "on", "and", "no", "not", "anymore", "more", "that's", "thats", "fine", "great",
    "good", "perfect", "thank", "you", "do", "let", "know", "keep", "posted", "about", "how",
    "often", "status", "say", "brief", "short", "quick", "otherwise", "else", "for", "to",
    "s", "d", "ll", "m",  # Apostroph-Reste ("that's", "i'd", "i'll", "i'm")
    # worüber (FHQL 10.10.: "keep me updated on board and activity")
    "board", "boards", "activity", "aktivität", "aktivitäten", "log", "progress", "fortschritt",
    "über", "ueber", "zum", "zur",
])
SHORT_MAX = 14  # längere Äußerungen sind keine Steuerphrase

_WORD = re.compile(r"[\wäöüß]+", re.UNICODE)


def _norm(text: str) -> str:
    t = text.lower().replace("’", "'")
    return " ".join(t.split())


def parse_takt(text: str | None, *, answer: bool = False,
               names: tuple[str, ...] | list[str] = ()) -> str | None:
    """Takt-Wunsch im Nutzer-Turn -> "minute" | "5min" | "min:N" | "sec:N" | "ereignis" | "aus" | None.

    Nur kurze Äußerungen (<= SHORT_MAX Wörter), deren übrige Wörter Füll-/Kontextwörter
    sind (oder der Name des Agenten, `names`). Mehrere Signale: das letzte gewinnt
    ("nicht jede Minute, alle fünf Minuten"); ein direkt verneintes Signal zählt nicht.
    `answer`: kurz nach der Frage gelten auch "gar nicht", "nie", "fünf", "eine Minute".
    """
    if not isinstance(text, str):
        return None
    t = _norm(text)
    words = _WORD.findall(t)
    if not words or len(words) > SHORT_MAX:
        return None
    # "nur wenn was passiert, sonst gar nicht": der sonst-Teil ist kein eigener Wunsch
    t_main = re.split(r"\b(?:sonst|otherwise)\b", t, maxsplit=1)[0]
    hits: list[tuple[int, int, str]] = []
    for mode, pat in _PATTERNS.items():
        for m in pat.finditer(t_main):
            hits.append((m.start(), m.end(), mode))
    hits.extend(_every_hits(t_main, bare=answer))
    if answer:
        for m in _ANSWER_AUS.finditer(t_main):
            hits.append((m.start(), m.end(), "aus"))
        for mode, pat in _ANSWER_WORDS.items():
            m = pat.search(t_main)
            if m:
                hits.append((m.start(), m.end(), mode))
    if not hits:
        return None
    # 5min schluckt "minuten" -> kein zusätzliches minute im selben Bereich
    hits.sort()
    kept: list[tuple[int, int, str]] = []
    for h in hits:
        if kept and h[0] < kept[-1][1]:
            if h[1] - h[0] > kept[-1][1] - kept[-1][0]:
                kept[-1] = h
            continue
        kept.append(h)
    # übrige Wörter prüfen (Signale ausgeschnitten); ein kurzer sonst-Teil darf dabeistehen
    tail = _WORD.findall(t[len(t_main):])
    if len(tail) > 4:
        return None
    rest = t_main
    for s, e, _m in sorted(kept, reverse=True):
        rest = rest[:s] + " " + rest[e:]
    allowed = _ALLOWED | {w.lower() for n in names for w in _WORD.findall(n or "")}
    if any(w not in allowed for w in _WORD.findall(rest)):
        return None
    chosen = None
    for s, _e, mode in kept:
        before = _WORD.findall(t[:s])[-1:]
        if before and before[0] in _NEGATION and mode != "aus":
            continue  # "nicht jede Minute"
        chosen = mode
    return chosen


# ----- Zustand je Raum -----------------------------------------------------------------
@dataclass
class Info:
    kind: str   # "doing" | "done" | "activity" | "helper" (Helfer-Zeile, who = Helfer-Label)
    text: str
    at: float   # Empfangszeit im Worker (erstmals gesehen)
    who: str | None = None   # Label des Operators, von dem die Info stammt (Mehr-Agenten-Call)
    op: str | None = None    # Identität des Operators (je Agent gemerkt, was gesagt ist)

    @property
    def key(self) -> tuple[str, str | None, str]:
        return (self.kind, self.op if self.op is not None else self.who, self.text)

    def basis(self) -> str:
        """Text für die Instruktion: Activity ohne Uhrzeit/Tool-Name, sonst ohne Endpunkt."""
        return activity_desc(self.text) if self.kind == "activity" else self.text.rstrip(".")

    def instruction(self, name: str | None) -> str | None:
        """Turn-Instruktion für Delta (say_instruction); Activity ohne Uhrzeit/Tool-Name.
        Genannt wird der Absender der Info (`who`), sonst `name` (Produktentscheidung 10.10.: immer das
        Label, nie "dein Agent", mit zwei Agenten nie den falschen)."""
        text = activity_desc(self.text) if self.kind == "activity" else self.text.rstrip(".")
        return say_instruction(self.kind, text, self.who or name) if text else None


def instruction_for(infos: list[Info], name: str | None) -> str | None:
    """Eine Info: say_instruction; zwei (zwei Agenten): multi_instruction."""
    items = [(i.kind, i.basis(), i.who or name) for i in infos if i.basis()]
    if not items:
        return None
    if len(items) == 1:
        return say_instruction(items[0][0], items[0][1], items[0][2])
    return multi_instruction(items[:2])


@dataclass
class Action:
    kind: str   # "frage" (text = fester Satz) | "update" (text = Turn-Instruktion für Delta)
    text: str
    info: Info | None = None
    infos: list | None = None


class StatusTakt:
    """Takt-Logik eines Raums. `clock` liefert monotone Sekunden; `covered(info, [texte])`
    prüft, ob der Agent dieselbe Info schon gesagt hat (relay.say_covered)."""

    def __init__(self, clock: Callable[[], float],
                 covered: Callable[[str, list[str]], bool] | None = None,
                 ask: bool | None = None) -> None:
        self._clock = clock
        self._covered = covered
        # Takt-Frage nur, wenn eingeschaltet (ask_enabled); dann gilt der alte Default aus
        self.ask = ask_enabled() if ask is None else bool(ask)
        self.mode = "aus" if self.ask else DEFAULT_MODE
        self.pull = True               # Nachfrage beim Agenten (operator.status_request)
        self.asked = False
        self.user_set = False          # Nutzer hat selbst einen Modus gewählt
        self.asked_at: float | None = None
        self.ask_tries = 0             # begonnene Frageversuche (auch abgebrochene)
        self.ask_retry_at: float | None = None  # abgebrochen: frühestens dann neu fragen
        self.ask_gave_up = False       # ASK_MAX_TRIES erreicht: nie mehr fragen
        self.op_active_at: float | None = None  # letzte Operator-Aktivität (queued/speaking/spoken)
        self.present = False
        self.present_at: float | None = None
        self.greet_at: float | None = None   # erste Operator-Aussage (Begrüßung)
        self._doing: dict = {}               # Operator -> aktuelles doing (Info)
        self.done: Info | None = None        # neuestes NEUES done-Item (aller Operatoren)
        self._acts: dict = {}                # Operator -> neueste Activity-Zeile (Info)
        self._done_seen: set = set()         # (Operator, Text)
        self._spoken: tuple | None = None    # (Infos, Sprechzeiten davor): Ansage läuft
        self.spoken_at: dict = {}            # Operator -> Zeitpunkt seiner letzten Ansage
        self._retried: set = set()           # Infos, die nach Abbruch ohne Ton schon neu kamen
        self.said: dict[tuple[str, str], float] = {}  # angesagt: Info -> ihr Empfangszeitpunkt
        self.last_update_at: float | None = None
        self.next_tick: float | None = None
        self.event: Info | None = None       # Ereignis-Modus: wartender Board-Wechsel
        self.pending: Info | None = None
        self.pending_until: float | None = None
        self._op_said: list[tuple[float, str]] = []
        self._why: str | None = None
        self.on_said: Callable[[list[Info]], None] | None = None  # Solo: angesagt -> gelesen
        # Takt-Modus (Produktentscheidung 19.10.): alles Neue seit der letzten Ansage, in Eingangsfolge;
        # die Ansage fasst es zusammen. doing je Operator nur das neueste.
        self._batch: list[Info] = []
        self._lines_seen: dict = {}          # Operator -> schon gesehene Feed-Zeilen
        self._dec_seen: set = set()          # schon gesehene Entscheidungen (id, Frage)
        self.pending_batch: list[Info] | None = None
        self._confirm_n = 0                  # Bestätigungs-Pool: nächste Variante
        self._confirm_last: str | None = None

    # -- Eingänge ----------------------------------------------------------------------
    def on_presence(self, present: bool) -> None:
        now = self._clock()
        if present and self.present_at is None:
            self.present_at = now
        if present and self.next_tick is None:  # Default-Takt: erste Ansage einen Takt nach Beitritt
            iv = interval_s(self.mode)
            self.next_tick = now + iv if iv else None
        self.present = present
        if not present:
            self.pending = self.event = self.pending_batch = None

    def on_operator_activity(self) -> None:
        """Operator-Aussage eingereiht, gestartet oder beendet: Ruhefenster für die Frage."""
        self.op_active_at = self._clock()

    def on_operator_said(self, text: str) -> None:
        now = self._clock()
        self.op_active_at = now
        if self.greet_at is None:
            self.greet_at = now
        self._op_said.append((now, text))
        del self._op_said[:-10]

    @property
    def doing(self) -> Info | None:
        """Neuestes doing aller Operatoren."""
        return max(self._doing.values(), key=lambda i: i.at, default=None)

    @property
    def activity(self) -> Info | None:
        return max(self._acts.values(), key=lambda i: i.at, default=None)

    def forget(self, op: str | None) -> None:
        """Operator hat den Call verlassen: seine Infos nicht mehr ansagen."""
        self._doing.pop(op, None)
        self._acts.pop(op, None)
        self._batch = [i for i in self._batch if i.op != op]

    def _collect(self, info: Info) -> None:
        """Takt-Modus: neue Info für die nächste Zusammenfassung merken. Veraltetes fällt raus
        (zwei Frische-Fenster), ein neues doing ersetzt das alte desselben Operators."""
        if interval_s(self.mode) is None:
            return
        now = self._clock()
        keep = 2 * self._window()
        self._batch = [i for i in self._batch if now - i.at < keep and i.key != info.key
                       and not (info.kind == "doing" and i.kind == "doing" and i.op == info.op)]
        self._batch.append(info)

    def on_decisions(self, items: list | None) -> None:
        """Offene Entscheidungen [(id, Nummer, Frage, Optionen)]: neue kommen in die nächste
        Zusammenfassung (Normal-Modus; Solo hat seinen eigenen Stream)."""
        for d in items or []:
            try:
                key = (d[0], d[2])
            except (TypeError, IndexError):
                continue
            if key in self._dec_seen or not d[2]:
                continue
            self._dec_seen.add(key)
            self._collect(Info("decision", str(d[2]), self._clock()))

    def on_board(self, board: dict | None, op: str | None = None, who: str | None = None) -> None:
        """Board eines Operators (`op` = Identität, `who` = Label). Mehrere Operatoren: je
        Operator eigener Stand, ein Wechsel bei A überschreibt B nicht (FHQL 10.10.)."""
        now = self._clock()
        doing = (board or {}).get("doing") or ""
        if doing and is_noise_activity(doing):
            doing = ""
        changed: Info | None = None
        cur = self._doing.get(op)
        if doing and (cur is None or cur.text != doing):
            self._doing[op] = changed = Info("doing", doing, now, who, op)
            self._collect(changed)
        elif not doing:
            self._doing.pop(op, None)
        new_done = [d for d in (board or {}).get("done") or []
                    if d and not is_noise_activity(d) and (op, d) not in self._done_seen]
        if new_done:
            self._done_seen.update((op, d) for d in new_done)
            self.done = Info("done", new_done[-1], now, who, op)
            for d in new_done:
                self._collect(Info("done", d, now, who, op))
            changed = changed or self.done
        if changed is not None and self.mode == "ereignis":
            self.event = changed  # die letzte gewinnt
            logger.info("[status-takt] ereignis board=%s", changed.kind)

    def on_activity(self, lines: list[str] | None, op: str | None = None, who: str | None = None) -> None:
        newest = lines[-1] if lines else None
        seen = self._lines_seen.setdefault(op, set())
        for line in lines or []:  # jede neue Zeile (auch Helfer-Zeilen) für die Zusammenfassung
            if line and line not in seen:
                seen.add(line)
                info = self._line_info(line, who, op)
                if info is not None:
                    self._collect(info)
        cur = self._acts.get(op)
        new = self._line_info(newest, who, op) if newest else None
        if new is not None and (cur is None or cur.text != new.text):
            self._acts[op] = info = new
            if self.mode == "ereignis":
                # Laufend: auch eine neue Aktivitäts-Zeile ist ein Ereignis (89WL: 7 neue Zeilen,
                # aber nur 2 Board-Wechsel, Delta blieb still); die letzte gewinnt
                self.event = info
                logger.info("[status-takt] ereignis activity")

    def _line_info(self, line: str, who: str | None, op: str | None) -> Info | None:
        """Feed-Zeile -> Info: Helfer-Zeile als Art "helper" mit dem Helfer-Label als `who` (nie
        das Label des Agenten; Produktentscheidung 20.10.), reiner Gedanke -> None, sonst "activity"."""
        from .helpers import helper_item  # noqa: PLC0415

        h = helper_item(line)
        if h is None:
            if is_noise_activity(line):   # ohne Aussage: weder Ereignis noch Neuigkeit (Produktentscheidung 26.10.)
                return None
            return Info("activity", line, self._clock(), who, op)
        return Info("helper", h[1], self._clock(), h[0], op) if h[1] else None

    def set_mode(self, mode: str, *, by_user: bool = True) -> None:
        now = self._clock()
        self.mode = mode
        self.user_set = self.user_set or by_user
        # Sprache und Regler synchron (Produktentscheidung 09.10.): "Updates aus" per Sprache = Stufe Aus
        # (keine Nachfrage beim Agenten); wer Updates will, bekommt auch die Nachfrage.
        # set_stage("ask") setzt pull danach wieder an.
        self.pull = mode != "aus"
        self.pending = self.event = self.pending_batch = None
        if interval_s(mode) is None:
            self._batch = []
        iv = interval_s(mode)
        self.next_tick = now + iv if iv else None
        self._why = None
        logger.info("[status-takt] modus=%s", mode)

    def set_stage(self, stage: str) -> bool:
        """Regler-Stufe anwenden (sofort, für den Rest des Calls); False = unbekannt.
        Zählt als Antwort auf die Takt-Frage: Delta fragt danach nicht mehr."""
        if stage not in STAGES:
            return False
        if stage == self.stage() and self.user_set:
            return True                # gleiche Stufe erneut (Reload): Takt nicht neu starten
        self.set_mode(_STAGE_MODE[stage])
        self.pull = stage != "off"
        logger.info("[status-takt] stufe=%s", stage)
        return True

    def set_every(self, n: object) -> bool:
        """Freien Minuten-Takt anwenden (gemerkter Wert ohne Stufe, z. B. 10 aus dem letzten
        Call); False = ungültig. Wie set_stage: sofort, zählt als Antwort."""
        if isinstance(n, float) and n.is_integer():
            n = int(n)
        mode = every_mode(n) if isinstance(n, int) else None
        if mode is None:
            return False
        if mode == self.mode and self.user_set:
            return True
        self.set_mode(mode)
        return True

    def set_agent_every(self, n: object) -> bool:
        """Join-Parameter status_every des Agenten (Sekunden, 0 = nur auf Frage): Vorgabe, solange
        der Mensch nichts gewählt hat; zählt nicht als Wahl des Menschen. False = ungültig oder
        der Mensch hat schon gewählt."""
        if isinstance(n, float) and n.is_integer():
            n = int(n)
        mode = join_every_mode(n)
        if mode is None or self.user_set:
            return False
        if mode != self.mode:
            self.set_mode(mode, by_user=False)
        self.pull = True
        self.asked = True                # Vorgabe da: keine Takt-Frage
        logger.info("[status-takt] vorgabe agent=%ss", n)
        return True

    def set_every_sec(self, n: object) -> bool:
        """Sekunden-Takt anwenden (gemerkter Wert ohne Stufe, z. B. 15 aus dem letzten Call);
        False = ungültig. Wie set_every: sofort, zählt als Antwort."""
        if isinstance(n, float) and n.is_integer():
            n = int(n)
        mode = sec_mode(n)
        if mode is None:
            return False
        if mode == self.mode and self.user_set:
            return True
        self.set_mode(mode)
        return True

    def stage(self) -> str | None:
        return stage_of(self.mode, self.pull)

    def confirm_line(self, key: str | None = None) -> str:
        """Bestätigung der Umstellung (Regler oder Sprache): reihum aus confirm_pool, nie
        zweimal derselbe Satz hintereinander. key = Modus oder "ask", sonst der aktuelle."""
        if key is None:
            key = "ask" if self.stage() == "ask" else self.mode
        pool = confirm_pool(key)
        line = pool[self._confirm_n % len(pool)]
        if line == self._confirm_last:
            self._confirm_n += 1
            line = pool[self._confirm_n % len(pool)]
        self._confirm_n += 1
        self._confirm_last = line
        return line

    def state(self, *, active: bool = True) -> dict:
        """Stand für den Browser (nur Metadaten): Stufe (None = Wert ohne Stufe), Minuten-
        Takt (every_min, sonst None), Sekunden-Takt (every_sec, sonst None), ob der Nutzer
        gewählt hat, ob der Takt in diesem Call überhaupt wirkt (Normal-Modus mit Agent)."""
        return {"stage": self.stage(), "every_min": every_min(self.mode),
                "every_sec": every_sec(self.mode), "user_set": self.user_set,
                "active": bool(active)}

    def answer_window(self) -> bool:
        """Kurz nach der Frage zählen auch knappe Antworten."""
        return (self.asked_at is not None and not self.user_set
                and self._clock() - self.asked_at <= ANSWER_WINDOW_S)

    def question_interrupted(self) -> None:
        """Frage wurde abgebrochen (Operator-Aussage, Nutzer fällt ins Wort): frühestens nach
        ASK_RETRY_S neu, höchstens ASK_MAX_TRIES Versuche je Session; danach nie mehr. Das
        Antwortfenster bleibt (der Nutzer antwortet evtl. schon auf den Satzanfang)."""
        if self.user_set or self.ask_gave_up or not self.asked:
            return
        if self.ask_tries >= ASK_MAX_TRIES:
            self.ask_gave_up = True
            logger.info("[status-takt] frage aufgegeben versuche=%d", self.ask_tries)
            return
        self.asked = False
        self.ask_retry_at = self._clock() + ASK_RETRY_S

    # -- Auswahl -----------------------------------------------------------------------
    def _window(self) -> float:
        """Früher Frische-Fenster (60 s); seit 23.10. unbegrenzt (fresh_s), Verfall nur inhaltlich."""
        iv = interval_s(self.mode)
        return max(fresh_s(), iv) if iv else fresh_s()

    def current(self) -> Info | None:
        """Die eine aktuellste, frische, noch nicht angesagte Info (doing vor neuem done vor
        Activity, je Art die neueste aller Operatoren zuerst), sonst None."""
        cands = self._candidates()
        return cands[0] if cands else None

    def _candidates(self, window: float | None = None) -> list[Info]:
        """Frische, noch nicht angesagte Infos, die NEUESTE zuerst (bei gleicher Zeit doing vor
        done vor Activity). Je Operator zählt nur, was nach seiner letzten Ansage kam."""
        now, fresh = self._clock(), (window or self._window())
        rank = {"doing": 0, "done": 1, "activity": 2}
        pool = [*self._doing.values(), *([self.done] if self.done else []), *self._acts.values()]
        ok = [i for i in pool if now - i.at < fresh and self._new(i)]
        return sorted(ok, key=lambda i: (-i.at, rank.get(i.kind, 3)))

    def companion(self, first: Info) -> Info | None:
        """Zweiter Punkt einer Ansage: die frischeste neue Info eines ANDEREN Agenten."""
        if first.op is None:
            return None
        return next((i for i in self._candidates() if i.op is not None and i.op != first.op), None)

    def fresh_update(self, op: str | None = None, *, name: str | None = None,
                     within_s: float = 180.0, consume: bool = True,
                     max_age: float | None = None) -> str | None:
        """Für den "<Label> arbeitet dran"-Fallback (MCP-Agent): Turn-Instruktion für Delta aus
        der neuesten, noch nicht gesprochenen Info dieses Operators (op None: aller), sonst
        None (dann lieber schweigen als eine Floskel). consume: als gesprochen merken.
        max_age: harte Obergrenze des Alters (relay.say_stale_s, nichts Altes vorlesen)."""
        window = max(within_s, self._window())
        if max_age:
            window = min(window, max_age)
        cands = [i for i in self._candidates(window)
                 if op is None or i.op == op]
        if not cands:
            return None
        instr = instruction_for(cands[:1], name)
        if instr and consume:
            self._mark_said(cands[:1], self._clock())
        return instr

    def _mark_said(self, infos: list[Info], now: float) -> None:
        keys = set()
        for i in infos:
            self.said[i.key] = i.at
            self.spoken_at[i.op] = now
            keys.add(i.key)
        self._batch = [i for i in self._batch if i.key not in keys]
        if self.on_said is not None:
            try:
                self.on_said(infos)
            except Exception as e:  # noqa: BLE001
                logger.debug("[status-takt] on_said: %s", e)

    def aborted_before_audio(self) -> bool:
        """Die laufende Ansage wurde abgebrochen, bevor ein Ton kam (Delta dachte noch,
        FHQL: Nutzer-VAD sprang im selben Moment an). Einmal je Info neu vormerken statt sie
        zu verlieren; True = vorgemerkt."""
        if self._spoken is None:
            return False
        infos, prev, prev_ops = self._spoken
        info = infos[0]
        self._spoken = None
        if info.key in self._retried or self.mode == "aus":
            return False
        self._retried.add(info.key)
        for i in infos:
            self.said.pop(i.key, None)
        for op, at in prev_ops.items():
            if at is None:
                self.spoken_at.pop(op, None)
            else:
                self.spoken_at[op] = at
        self.last_update_at = prev
        now = self._clock()
        iv = interval_s(self.mode)
        if iv is not None:  # Zusammenfassung: alle Punkte zurück in die nächste Ansage
            back = {i.key for i in infos}
            self._batch = list(infos) + [i for i in self._batch if i.key not in back]
            self.pending_batch = list(infos)
        else:
            self.pending = info
        # Zeit für die nächste echte Pause: mindestens RETRY_WINDOW_S (nach einem Nutzer-Turn
        # wartet der Takt ohnehin AFTER_TURN_S), im Takt-Modus bis zum nächsten Takt
        until = now + max(event_min_s(), RETRY_WINDOW_S)
        self.pending_until = max(self.next_tick, until) if iv and self.next_tick else until
        logger.info("[status-takt] neu vorgemerkt grund=abbruch_ohne_ton info=%s punkte=%d",
                    info.kind, len(infos))
        return True

    def _new(self, info: Info) -> bool:
        """Seit der letzten Ansage neu? Erst nach ihr empfangen (eine ältere, nie angesagte
        Zeile ist schon überholt) und nicht schon angesagt (A -> B -> A: das zweite A ist neu)."""
        last = self.spoken_at.get(info.op) if info.op is not None else self.last_update_at
        if last is not None and info.at <= last:
            return False
        at = self.said.get(info.key)
        return at is None or info.at > at

    def _skip(self, reason: str) -> None:
        logger.info("[status-takt] übersprungen grund=%s modus=%s", reason, self.mode)

    def _wait(self, reason: str | None) -> None:
        if reason != self._why:
            self._why = reason
            if reason:
                logger.info("[status-takt] wartet grund=%s", reason)

    def _operator_covered(self, info: Info, now: float) -> bool:
        recent = [t for at, t in self._op_said if now - at < OPERATOR_SAID_S]
        if not recent or self._covered is None:
            return False
        try:
            return bool(self._covered(info.text, recent))
        except Exception:  # noqa: BLE001
            return False

    def poll(self, *, pause: bool, name: str | None = None,
             wait_reason: str | None = None, names: list[str] | None = None) -> Action | None:
        """Einmal je POLL_S: liefert die Frage oder einen Update-Satz, wenn jetzt gesprochen
        werden soll (`pause` = echte Sprechpause laut relay), sonst None."""
        now = self._clock()
        if not self.present:
            return None
        if self.ask and not self.asked and not self.user_set:
            ready = (self.greet_at is not None
                     or (self.present_at is not None and now - self.present_at >= ASK_AFTER_S))
            if not ready:
                return None
            if self.ask_retry_at is not None and now < self.ask_retry_at:
                return None
            if not pause:
                self._wait(wait_reason or "keine_pause")
                return None
            if self.op_active_at is not None and now - self.op_active_at < ask_quiet_s():
                self._wait("operator_ruhe")
                return None
            self.asked, self.asked_at = True, now
            self.ask_tries += 1
            self.ask_retry_at = None
            self._why = None
            logger.info("[status-takt] frage gestellt versuch=%d", self.ask_tries)
            return Action("frage", question(names or name))
        if self.mode == "aus":
            return None
        iv = interval_s(self.mode)
        if iv is not None:
            return self._poll_summary(now, iv, pause=pause, name=name, wait_reason=wait_reason)
        if self.mode == "ereignis" and self.event is not None:
            # kein Mindestabstand (Produktentscheidung 23.10.): neue Info sofort, wartet ohne Verfall auf die Pause;
            # eine neuere ersetzt die wartende (inhaltlich überholt)
            if self.pending is not None:
                self._skip("ersetzt")
            self.pending, self.pending_until = self.event, None
            self.event = None
        info = self.pending
        if info is None:
            return None
        if self.pending_until is not None and now >= self.pending_until:
            self.pending = None
            self._skip("keine_pause")
            return None
        if now - info.at >= self._window():
            self.pending = None
            self._skip("veraltet")
            return None
        if not self._new(info):
            self.pending = None
            self._skip("schon_gesagt")
            return None
        if self._operator_covered(info, now):
            self.said[info.key] = info.at
            self.pending = None
            self._skip("agent_hat_es_gesagt")
            return None
        if not pause:
            self._wait(wait_reason or "keine_pause")
            return None
        infos = [info]
        other = self.companion(info)
        if other is not None:
            infos.append(other)
        instr = instruction_for(infos, name)
        self.pending = None
        self._why = None
        if not instr:
            self._skip("kein_inhalt")
            return None
        self._spoken = (infos, self.last_update_at, {i.op: self.spoken_at.get(i.op) for i in infos})
        self._mark_said(infos, now)
        self.last_update_at = now
        logger.info("[status-takt] gesprochen modus=%s info=%s punkte=%d", self.mode, info.kind, len(infos))
        return Action("update", instr, info, infos)

    def _poll_summary(self, now: float, iv: float, *, pause: bool, name: str | None,
                      wait_reason: str | None) -> Action | None:
        """Takt-Modus (Produktentscheidung 19.10.): je Takt höchstens EINE Ansage, eine Zusammenfassung
        aller frischen, noch nicht angesagten Punkte seit der letzten Ansage. Keine Pause bis
        zum nächsten Takt: die Punkte bleiben für ihn (solange frisch)."""
        if self.next_tick is None:
            self.next_tick = now + iv
        if now >= self.next_tick:
            while self.next_tick <= now:
                self.next_tick += iv
            if self.pending_batch is not None:
                self._skip("keine_pause")
            window = self._window()  # Frische-Regel: im Takt-Modus mindestens ein Takt
            self._batch = [i for i in self._batch if now - i.at < window]
            items = [i for i in self._batch if not self._operator_covered(i, now)]
            for i in self._batch:
                if i not in items:
                    self.said[i.key] = i.at   # der Agent hat es selbst gesagt
            self._batch = items
            if not items:
                self.pending_batch = None
                self._skip("nichts_neu")
            else:
                self.pending_batch, self.pending_until = list(items), self.next_tick
        infos = self.pending_batch
        if not infos:
            return None
        if self.pending_until is not None and now >= self.pending_until:
            self.pending_batch = None
            self._skip("keine_pause")
            return None
        infos = self.pending_batch = [i for i in infos if now - i.at < self._window()]
        if not infos:
            self.pending_batch = None
            self._skip("veraltet")
            return None
        if not pause:
            self._wait(wait_reason or "keine_pause")
            return None
        self.pending_batch = None
        self._why = None
        items = [(i.kind, i.basis(), i.who or name) for i in infos if i.basis()]
        if not items:
            self._skip("kein_inhalt")
            return None
        instr = (say_instruction(*items[0]) if len(items) == 1 else summary_instruction(items))
        self._spoken = (infos, self.last_update_at, {i.op: self.spoken_at.get(i.op) for i in infos})
        self._mark_said(infos, now)
        self.last_update_at = now
        logger.info("[status-takt] gesprochen modus=%s zusammenfassung punkte=%d", self.mode, len(infos))
        return Action("update", instr, infos[0], infos)
