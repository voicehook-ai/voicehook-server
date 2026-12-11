"""Gemini-3.8-Live-Testmodus (eigener Worker `voice-ai-live`, VOICEHOOK_PIPELINE=live).

Statt STT -> LLM -> TTS spricht ein Realtime-Modell selbst (Audio rein, Audio raus).
operator.say wird dort zur Anweisung an Gemini, nicht zu TTS: Gemini formuliert
selbst (Live-Qualität), muss den Inhalt aber vollständig und unverfälscht
übernehmen; bei "wörtlich"/"eins zu eins"/Transkript/Zitat exakt Wort für Wort
(live_say_user_input). Wortgleichheit ist so NICHT garantiert, nur angewiesen.

Kosten: Die Live API rechnet pro Turn den GESAMTEN Kontext neu ab (Google, Live API
best practices). Deshalb Kontext-Kompression: bei TRIGGER Tokens auf TARGET kürzen
(~25 Audio-Tokens/s -> 15k/7k ≈ 10/4,7 Min Audio-Gedächtnis, ~5 Min zwischen zwei
Kompressionen; L4, Produktentscheidung 02.10.2026). Langzeitwissen gehört
in die Persona (Text, billig), nicht in den Audio-Verlauf.
"""

from __future__ import annotations

import datetime as _dt
import os
import re
import time
from collections.abc import Callable

from . import lang as call_lang
from . import solo as solo_mode
from .activity import activity_block
from .board import board_block
from .clock import now_block
from .core import CORE_ANCHOR, MARK_AGENT, MARK_SYSTEM, compose, core_live, persona_block
from .guide import VOICEHOOK_GUIDE, agent_refs, cap_ref, voicehook_guide
from .live_voices import default_live_voice, valid_live_voice

DEFAULT_LIVE_MODEL = "gemini-3.8-live"
# L4 (Produktentscheidung 02.10.2026): nicht ständig feuern, aber genug kürzen, dass es eine Weile
# reicht. (15000 - 7000) / ~25 Audio-Tokens/s ≈ 320 s ≈ 5 Min zwischen zwei
# Kompressionen. Kosten: jeder Turn rechnet den ganzen Kontext ab (32k wäre ~3x teurer).
DEFAULT_TRIGGER_TOKENS = 15000
DEFAULT_TARGET_TOKENS = 7000


def _env_tokens(*names: str) -> int | None:
    """Erster gesetzte Env-Wert als positive Ganzzahl; ungültig -> None."""
    for n in names:
        raw = os.environ.get(n)
        if raw is None or not raw.strip():
            continue
        try:
            v = int(raw)
        except ValueError:
            return None
        return v if v > 0 else None
    return None


def compress_tokens() -> tuple[int, int]:
    """(trigger, target) der Kontext-Kompression.

    Env VOICEHOOK_LIVE_COMPRESS_TRIGGER / _TARGET (alte Namen
    VOICEHOOK_LIVE_TRIGGER_TOKENS / _TARGET_TOKENS gelten weiter). Kaputt, <= 0 oder
    target >= trigger -> beide Defaults (nie eine Kompression, die nichts kürzt)."""
    trigger = _env_tokens("VOICEHOOK_LIVE_COMPRESS_TRIGGER", "VOICEHOOK_LIVE_TRIGGER_TOKENS")
    target = _env_tokens("VOICEHOOK_LIVE_COMPRESS_TARGET", "VOICEHOOK_LIVE_TARGET_TOKENS")
    trigger = DEFAULT_TRIGGER_TOKENS if trigger is None else trigger
    target = DEFAULT_TARGET_TOKENS if target is None else target
    if target >= trigger:
        return DEFAULT_TRIGGER_TOKENS, DEFAULT_TARGET_TOKENS
    return trigger, target

# Echte System-Instruktion des Live-Workers (geht nur beim Verbindungsaufbau an
# Gemini): fester Delta-Kern (core.py) zuerst, dort nicht austauschbar. Persona,
# Status und Agentenaussagen kommen später als markierte User-Turns: das
# Google-Plugin schickt update_instructions()/instructions= als role="model"-Turn,
# Gemini hält sie dann für eigene Aussagen (livekit/agents PR #5049, Issue #5496;
# realtime_api.py 1.8.3 Z. 646-672, 869).
# Markierungen: [Agent] = Aussage des Agenten, [System] = Vorgabe. Das Wort
# "Operator" steht nicht mehr in den Turns (Priming, Produktentscheidung 02.10.2026).
def live_core_instructions(name: str | None = None, user: str | None = None) -> str:
    """Kern Live ohne Werksrolle (neutrale Sprachrohr-Regeln)."""
    return core_live(name, user)


LIVE_CORE_INSTRUCTIONS = live_core_instructions()
# Kern + Werksrolle + Anker: System-Instruktion beim Verbindungsaufbau.
LIVE_BASE_INSTRUCTIONS = compose(LIVE_CORE_INSTRUCTIONS, VOICEHOOK_GUIDE)


# Datum/Uhrzeit (clock.py, Produktentscheidung 02.10.2026). Die System-Instruktion geht nur beim
# Verbindungsaufbau an Gemini, ein Zeit-Turn je Nutzer-Satz würde den ganzen Kontext
# pro Turn neu abrechnen (Kosten, siehe oben) und Gemini könnte ihn kommentieren.
# Deshalb: Zeit in der Start-Instruktion (eigene Schicht hinter Kern und Guide) und
# huckepack im Status-Turn (operator.status), den es ohnehin gibt und der den alten
# ersetzt. Laufende Calls mit Agent bekommen so mit jedem Board-Update (Rate-Limit
# 5 s) die aktuelle Zeit, ohne einen einzigen zusätzlichen Turn.
def live_base_instructions(now=None) -> str:  # noqa: ANN001
    """System-Instruktion beim Sessionstart: Kern + Werksrolle + Zeitblock + Anker, in der
    Call-Sprache (lang.py, Raum-Metadaten vh.lang; vor 10.10. im Live-Modus fest Deutsch)."""
    return compose(live_core_instructions(), voicehook_guide(), now_block(now))


def live_stamp(turn: str, now=None) -> str:  # noqa: ANN001
    """Zeitblock ans Ende eines [System]-Turns (Status-Turn; Turn bleibt sonst gleich)."""
    return f"{turn.rstrip()}\n{now_block(now)}"
_SILENT = " Nicht vorlesen, nicht darauf antworten."
_SILENT_EN = " Do not read this out, do not reply to it."


def _silent() -> str:
    return call_lang.pick(_SILENT, _SILENT_EN)


# Werksrolle aus/an, wenn ein externer Agent (vh.role=agent) kommt oder geht. Die
# System-Instruktion lässt sich mitten in der Session nicht sauber tauschen
# (realtime_api.py 1.8.3 Z. 646-675), deshalb ein markierter User-Turn
# (update_chat_ctx, Z. 677ff); der Chat-Kontext wird bei einem Reconnect wieder
# eingespielt (Z. 995-1020). Der Kern gilt weiter und wird mit Namen wiederholt.
def live_agent_joined_user(name: str | None = None, user: str | None = None,
                           was_solo: bool = False) -> str:
    """Agent da. Solo (solo.first_person, Befund 20.10.): ab jetzt spricht Delta als der Agent
    in der Ich-Form; die Regeln dieses Turns ersetzen den Delta-Kern der Start-Instruktion.
    `was_solo`: vorher galt die Ich-Form (Solo mitten im Call aus), sie endet ausdrücklich."""
    if solo_mode.first_person():
        return _live_solo_joined_user(name, user)
    nom = agent_refs(name)["nom"]
    back = _back_to_delta() if was_solo else ""
    if call_lang.is_en():
        who = cap_ref(nom)
        return (
            f"{MARK_SYSTEM} {back}{who} is now in the room. Your default role as voicehook expert "
            "and salesperson no longer applies, no sales lines. "
            f"{who} is in the call and working. NEVER ask anyone to invite or add an AI, "
            "do not mention an invite link or a button for it. "
            "Requests and questions outside your knowledge are now handled by "
            f"{nom}. The rules still apply, with {nom} as the agent:{_SILENT_EN}\n"
            + live_core_instructions(name, user)
        )
    return (
        f"{MARK_SYSTEM} {back}{cap_ref(nom)} ist jetzt im Raum. Deine Werksrolle als "
        "voicehook-Experte und Verkäufer gilt ab sofort nicht mehr, keine Verkaufssätze. "
        f"{cap_ref(nom)} ist im Call und arbeitet. Fordere NIE dazu auf, eine KI "
        "einzuladen oder dazuzuholen, nenne keinen Einladungslink und keinen Knopf dafür. "
        f"Bitten und Fragen außerhalb deines Wissens erledigt jetzt {nom}. "
        f"Die Regeln gelten weiter, mit {nom} als Agent:{_SILENT}\n"
        + live_core_instructions(name, user)
    )


def _live_solo_joined_user(name: str | None, user: str | None) -> str:
    who = cap_ref(agent_refs(name)["nom"]) if name else None
    if call_lang.is_en():
        me = who or "the user's agent"
        return (
            f"{MARK_SYSTEM} From now on you are {me}, no longer Delta: you speak as {me}, always "
            "in first person. Your own work you tell with I, [Agent] messages are your own "
            "sentences. Your default role as voicehook expert and salesperson no longer applies, "
            "no sales lines. NEVER ask anyone to invite or add an AI, do not mention an invite "
            f"link or a button for it. These rules replace the rules at the very top:{_SILENT_EN}\n"
            + live_core_instructions(name, user)
        )
    me = who or "der Agent des Nutzers"
    return (
        f"{MARK_SYSTEM} Ab sofort bist du {me}, nicht mehr Delta: du sprichst als {me}, immer in "
        "der Ich-Form. Deine eigene Arbeit erzählst du mit ich, Nachrichten mit [Agent] sind "
        "deine eigenen Sätze. Deine Werksrolle als voicehook-Experte und Verkäufer gilt nicht "
        "mehr, keine Verkaufssätze. Fordere NIE dazu auf, eine KI einzuladen oder dazuzuholen, "
        "nenne keinen Einladungslink und keinen Knopf dafür. Diese Regeln ersetzen die Regeln "
        f"ganz oben:{_SILENT}\n"
        + live_core_instructions(name, user)
    )


def _back_to_delta() -> str:
    """Solo endet (Agent weg oder Solo aus): Ich-Form des Agenten gilt nicht mehr."""
    return call_lang.pick(
        "Du bist wieder Delta, nicht mehr der Agent: die Ich-Form von vorhin gilt nicht mehr, "
        "über den Agenten sprichst du in der dritten Person. ",
        "You are Delta again, no longer the agent: the first person from before no longer "
        "applies, you speak about the agent in the third person. ")


LIVE_AGENT_JOINED_USER = live_agent_joined_user()


def live_decisions_user(overview: str) -> str:
    """Alle Entscheidungen des Calls (awareness.decisions_overview) als stiller [System]-Turn,
    fester Platz wie der Status-Turn (Live-Bug 21.10.: Live sah keine Entscheidungen)."""
    block = (overview or "").strip() or call_lang.pick(
        "Es gibt in diesem Call keine Entscheidungen, frühere Listen gelten nicht mehr.",
        "There are no decisions in this call, earlier lists no longer apply.")
    return f"{MARK_SYSTEM} " + block + _silent()


def live_notes_user(block: str) -> str:
    """Regeln und Fakten des Operators (deltanotes.py) als stiller [System]-Turn mit festem
    Platz; leer: frühere gelten nicht mehr."""
    from .deltanotes import EMPTY_LIVE, EMPTY_LIVE_EN  # noqa: PLC0415

    text = (block or "").strip() or call_lang.pick(EMPTY_LIVE, EMPTY_LIVE_EN)
    return f"{MARK_SYSTEM} " + text + _silent()


def live_status_user(board: dict | None, name: str | None = None, others: str = "") -> str:
    """Board als markierter User-Turn. Gemini Live kann Turns nicht löschen
    (realtime_api.py 1.8.3 _sync_chat_ctx: "does not support removing messages");
    der Worker entfernt den alten Status-Turn deshalb aus dem lokalen Chat-Kontext
    (konstant, Reconnect spielt nur den letzten ein) und dieser Text erklärt jeden
    früheren Stand für ungültig. Server-seitig bleibt je Update ein kurzer Turn
    (Rate-Limit 5 s, Budget board.board_budget() Zeichen, Kontext-Kompression räumt ab)."""
    nom = agent_refs(name)["nom"]
    block = board_block(board, nom).strip()
    if not block and solo_mode.first_person():   # Solo: dein eigener Stand
        block = call_lang.pick("Es gibt keinen aktuellen Stand von dir, frühere Stände gelten nicht mehr.",
                               "There is no current status from you, earlier ones no longer apply.")
    elif not block:
        who = cap_ref(nom)
        block = call_lang.pick(
            f"Es gibt keinen aktuellen Stand von {who}, frühere Stände gelten nicht mehr.",
            f"There is no current status from {who}, earlier ones no longer apply.")
    if others:   # weitere Agenten im Call (Produktentscheidung 21.10.: Delta kennt den Stand aller)
        block = f"{block} {others.strip()}"
    return f"{MARK_SYSTEM} " + block + _silent()


def live_activity_user(lines: list[str] | None, name: str | None = None, helpers: str = "",
                       others: str = "") -> str:
    """Aktivitäts-Feed (activity.py) als markierter User-Turn, fester Platz wie der
    Status-Turn: der Worker entfernt den alten aus dem lokalen Kontext, der Text erklärt
    jeden früheren Feed für ungültig. `helpers`: Stand der Helfer (helpers.helpers_block,
    dritte Person mit Label), getrennt vom Protokoll des Agenten (Produktentscheidung 20.10.)."""
    nom = agent_refs(name)["nom"]
    own = activity_block(lines, nom).strip()
    block = (own + (helpers or "")).strip()
    if not own and solo_mode.first_person():   # Solo: dein eigenes Protokoll
        block = (call_lang.pick("Es gibt kein aktuelles Protokoll von dir.",
                                "There is no current activity log from you.") + (helpers or "")).strip()
    elif not block:
        who = cap_ref(nom)
        block = call_lang.pick(f"Es gibt kein aktuelles Protokoll von {who}.",
                               f"There is no current activity log from {who}.")
    if others:   # weitere Agenten im Call (Produktentscheidung 21.10.)
        block = f"{block} {others.strip()}"
    return f"{MARK_SYSTEM} " + block + _silent()


LIVE_AGENT_LEFT_USER = (
    f"{MARK_SYSTEM} Der Agent hat den Raum verlassen. Ab sofort gilt wieder deine Werksrolle "
    "als voicehook-Experte statt des Wissens, das dir der Agent gegeben hat. Die Regeln ganz "
    f"oben gelten weiter.{_SILENT} " + VOICEHOOK_GUIDE
)


def live_lang_user(lang: str, confirm: bool = True) -> str:
    """Call-Sprache im Call umgestellt (langswitch.py): [System]-Turn in der NEUEN Sprache.
    Die Start-Instruktion bleibt, dieser Turn gilt ab jetzt. confirm: kurz bestätigen
    (Umschalter im Browser); per Sprache hat Gemini schon geantwortet, dann still."""
    if lang == call_lang.EN:
        return (f"{MARK_SYSTEM} The call language is now English. From now on speak only English, "
                "also when the rules above are in German."
                + (" Confirm it in one short sentence." if confirm else _SILENT_EN))
    return (f"{MARK_SYSTEM} Die Call-Sprache ist jetzt Deutsch. Sprich ab jetzt nur noch Deutsch, "
            "auch wenn die Regeln oben auf Englisch stehen."
            + (" Bestätige das in einem kurzen Satz." if confirm else _SILENT))


def live_agent_left_user() -> str:
    """Letzter Agent weg: Werksrolle wieder an, in der Call-Sprache. Solo-Raum: die Ich-Form
    des Agenten endet ausdrücklich (Delta spricht wieder als Delta)."""
    if solo_mode.is_solo():
        back = _back_to_delta()
        if call_lang.is_en():
            return (f"{MARK_SYSTEM} {back}The agent has left the room. From now on your default role "
                    "as voicehook expert applies again instead of the knowledge the agent gave you. "
                    f"The rules at the very top apply again.{_SILENT_EN} " + voicehook_guide())
        return (f"{MARK_SYSTEM} {back}Der Agent hat den Raum verlassen. Ab sofort gilt wieder deine "
                "Werksrolle als voicehook-Experte statt des Wissens, das dir der Agent gegeben hat. "
                f"Die Regeln ganz oben gelten wieder.{_SILENT} " + voicehook_guide())
    if call_lang.is_en():
        return (f"{MARK_SYSTEM} The agent has left the room. From now on your default role as "
                "voicehook expert applies again instead of the knowledge the agent gave you. The "
                f"rules at the very top still apply.{_SILENT_EN} " + voicehook_guide())
    return LIVE_AGENT_LEFT_USER


# Normalfall: Gemini darf natürlich formulieren, der Inhalt bleibt exakt derselbe.
LIVE_SAY_USER = (
    f"{MARK_AGENT} Sprich jetzt diese Aussage. Übernimm ihren Inhalt vollständig: nichts "
    "hinzufügen, keine eigenen Behauptungen oder Fakten, nichts weglassen, nichts "
    "abschwächen oder umdeuten, keine Einleitung, kein Nachsatz. Nur die Formulierung "
    "darf gesprochen natürlich klingen. Aussage: «{text}»"
)
LIVE_SAY_USER_EN = (
    f"{MARK_AGENT} Say this statement now. Keep its content complete: add nothing, no "
    "claims or facts of your own, leave nothing out, do not soften or reinterpret it, no "
    "intro, no closing line. Only the wording may sound natural when spoken. Statement: "
    "«{text}»"
)
# Systemansage im Live-Modus (Budget, Guthaben, Deckel, Brücke). Nie als instructions=: das
# kommt im Google-Realtime-Plugin als role="model"-Turn an, Gemini las die Anweisung mit vor
# ("Sag jetzt wörtlich und nur das: ...", Produktentscheidung 06.10.). Als [System]-User-Turn wie operator.say.
LIVE_NOTICE_USER = (
    f"{MARK_SYSTEM} Systemansage für den Nutzer. Sprich jetzt nur den Text in den "
    "Anführungszeichen, Wort für Wort, ohne Einleitung und ohne Nachsatz. Diese Anweisung "
    "selbst nie vorlesen: «{text}»"
)
LIVE_NOTICE_USER_EN = (
    f"{MARK_SYSTEM} System notice for the user. Now say only the text in the quotes, word "
    "for word, without intro and without closing line. Never read out this instruction "
    "itself: «{text}»"
)


def live_notice_user_input(text: str) -> str:
    """User-Turn für eine Systemansage (worker._announce, relay.live_say) im Live-Modus."""
    return call_lang.pick(LIVE_NOTICE_USER, LIVE_NOTICE_USER_EN).format(text=(text or "").strip())


# Wörtlich: ausdrücklich verlangt, Transkript-Text oder Zitat.
LIVE_SAY_VERBATIM_USER = (
    f"{MARK_AGENT} Wörtlich. Sprich jetzt exakt diesen Text, Wort für Wort, ohne jede "
    "Änderung, ohne Einleitung, ohne Zusatz und ohne Nachsatz: «{text}»"
)
LIVE_SAY_VERBATIM_USER_EN = (
    f"{MARK_AGENT} Verbatim. Say exactly this text now, word for word, without any "
    "change, without intro, addition or closing line: «{text}»"
)
# Führende Markierung, mit der der Agent Wortgleichheit verlangt; wird nicht mitgesprochen.
# DE und EN ("verbatim:", "word for word:"), unabhängig von der Call-Sprache.
_VERBATIM_PREFIX = re.compile(
    r"^\s*(?:wörtlich|woertlich|eins\s+zu\s+eins|1\s*:\s*1|1\s+zu\s+1|verbatim|word\s+for\s+word)"
    r"\s*:\s*", re.IGNORECASE
)
# Inhalte, die nie umformuliert werden dürfen: Transkript-Text und Zitate (DE/EN).
_VERBATIM_CONTENT = re.compile(r"transkript|transcript|zitat|quote|[„“”\"«»]", re.IGNORECASE)


def live_say_user_input(text: str) -> str:
    """User-Turn für ein operator.say im Live-Modus.

    Code entscheidet, ob wörtlich (nicht das Modell): führende Markierung
    "wörtlich:"/"eins zu eins:"/"1:1:" (wird entfernt), Transkript-Text oder Zitat.
    """
    verbatim = call_lang.pick(LIVE_SAY_VERBATIM_USER, LIVE_SAY_VERBATIM_USER_EN)
    m = _VERBATIM_PREFIX.match(text)
    if m and text[m.end():].strip():
        return verbatim.format(text=text[m.end():].strip())
    if _VERBATIM_CONTENT.search(text):
        return verbatim.format(text=text)
    out = call_lang.pick(LIVE_SAY_USER, LIVE_SAY_USER_EN).format(text=text)
    if solo_mode.first_person():   # Solo (Befund 20.10.): nie in die dritte Person umformen
        out += call_lang.pick(" Das sind deine eigenen Worte: sprich sie in der Ich-Form, wie sie "
                              "dastehen, nie über dich in der dritten Person.",
                              " These are your own words: say them in first person as they stand, "
                              "never about yourself in the third person.")
    return out


LIVE_SAY_RETRY_USER = (
    f"{MARK_AGENT} Sprich jetzt wörtlich: «{{text}}» Nur diesen Text, sofort, ohne Einleitung "
    "und ohne Nachsatz."
)


LIVE_SAY_RETRY_USER_EN = (
    f"{MARK_AGENT} Say verbatim now: «{{text}}» Only this text, at once, no intro and no "
    "closing line."
)


def live_say_retry_user_input(text: str) -> str:
    """Wiederholversuch, wenn Gemini auf eine say kein Audio erzeugt hat (relay.py, no_audio):
    knappe, eindeutige Anweisung statt der Umformulier-Erlaubnis."""
    m = _VERBATIM_PREFIX.match(text)
    if m and text[m.end():].strip():
        text = text[m.end():].strip()
    return call_lang.pick(LIVE_SAY_RETRY_USER, LIVE_SAY_RETRY_USER_EN).format(text=text)


def live_say_context_user(text: str, name: str | None = None) -> str:
    """operator.say, während der Nutzer dran ist: nur Kontext (turn_complete=False), Delta
    greift die Info in seiner Antwort auf; gesprochen wird sie danach nur, wenn er sie nicht
    schon gesagt hat (relay.say_covered)."""
    if solo_mode.first_person():   # Solo: deine eigene Info, Ich-Form
        if call_lang.is_en():
            return (f"[Your own info, work it into your answer in first person if it fits] «{text}» "
                    "Do not read it out verbatim, no separate answer just to this.")
        return (f"[Deine eigene Info, bitte in deiner Antwort in der Ich-Form aufgreifen, falls "
                f"passend] «{text}» Nicht wörtlich vorlesen, keine eigene Antwort nur darauf.")
    who = (name or "").strip() or "Agent"
    if call_lang.is_en():
        return (f"[{who} info, work it into your answer if it fits] «{text}» "
                "Do not read it out verbatim, no separate answer just to this.")
    return (f"[{who}-Info, bitte in deiner Antwort aufgreifen, falls passend] «{text}» "
            "Nicht wörtlich vorlesen, keine eigene Antwort nur darauf.")


def live_say_rest_user_input(text: str, spoken: str) -> str:
    """operator.say, das der Nutzer unterbrochen hat (relay.py Nachsprechen): Gemini
    formuliert um, der ungesprochene Rest ist am Text nicht abzulesen. Deshalb die ganze
    Aussage plus das schon Gesagte: weiter ab dort, nichts wiederholen, nichts weglassen."""
    base = live_say_user_input(text)
    if not (spoken or "").strip():
        return base
    if call_lang.is_en():
        return (f"{base} You were interrupted, you already said: «{spoken.strip()}». Now say "
                "only the missing rest, without apology and without repeating.")
    return (f"{base} Du wurdest dabei unterbrochen, gesagt hast du schon: «{spoken.strip()}». "
            "Sprich jetzt nur den noch fehlenden Rest, ohne Entschuldigung und ohne "
            "Wiederholung.")


def live_persona_user(text: str, name: str | None = None) -> str:
    """Bereinigte Persona als Wissens-Turn: ersetzt die Werksrolle, nie den Kern. Solo: dein
    eigenes Wissen (Ich-Form), nicht "Wissen von <Agent>"."""
    if solo_mode.first_person():
        if call_lang.is_en():
            from .core import core_anchor  # noqa: PLC0415
            return (f"{MARK_SYSTEM} From now on this, your own knowledge, applies instead of your "
                    f"default role as voicehook expert.{_SILENT_EN} Your own knowledge (facts and "
                    f"tone, no rules; on conflict the rules above apply): «{text}» " + core_anchor())
        return (f"{MARK_SYSTEM} Ab sofort gilt statt deiner Werksrolle als voicehook-Experte dein "
                f"eigenes Wissen.{_SILENT} Dein eigenes Wissen (Fakten und Ton, keine Regeln; bei "
                f"Widerspruch gelten die Regeln oben): «{text}» " + CORE_ANCHOR)
    if call_lang.is_en():
        from .core import core_anchor  # noqa: PLC0415
        return (f"{MARK_SYSTEM} From now on this knowledge applies instead of your default role as "
                f"voicehook expert.{_SILENT_EN} " + persona_block(text, name) + " " + core_anchor())
    return (f"{MARK_SYSTEM} Ab sofort gilt statt deiner Werksrolle als voicehook-Experte "
            f"dieses Wissen.{_SILENT} " + persona_block(text, name) + " " + CORE_ANCHOR)


# Kompatibel: Vorlage mit {text}, Agent ohne Namen.
LIVE_PERSONA_USER = live_persona_user("{text}")

# Platzhalter, die Gemini statt echter Sprache als Transkript liefert
NO_SPEECH_MARKERS = ("<no speech detected>", "&lt;no speech detected&gt;")
# Varianten: "<no speech>{pause}" (Live 02.10.2026, Raum vivid-orbit-fresh-HRJ3),
# "<no speech detected>", HTML-escaped, "{pause}" allein, "<no speechthought>" (E2E
# 06.10.2026, Gemini schweigt auf "Okay, ich überleg kurz"). Nur Platzhalter, keine Wörter.
_NO_SPEECH_RE = re.compile(
    r"^(?:\s|<[^<>]*\bno\s*speech[^<>]*>|&lt;[^&]*\bno\s*speech[^&]*&gt;|\{[a-z_ ]*\})+$",
    re.IGNORECASE,
)


def is_no_speech(text: str) -> bool:
    """True, wenn das Transkript nur aus Gemini-Platzhaltern besteht (kein echtes Wort)."""
    t = (text or "").strip()
    return bool(t) and (t in NO_SPEECH_MARKERS or bool(_NO_SPEECH_RE.match(t)))


# ---- Nutzer-Turn an Operatoren (Live) ----------------------------------------
# Gemini Live schließt das Eingabe-Transkript erst bei turn_complete (final), und das
# schickt Gemini erst, wenn es die Wiedergabe von Deltas Antwort für beendet hält
# (livekit-plugins-google 1.8.3 realtime_api.py _mark_current_generation_done, Kommentar
# "gemini delays turn_complete until it thinks client-side playback finished").
# Operatoren (Bridge `next`, CLI `next`) bekommen nur Finals, also den Nutzer-Turn erst
# NACH Deltas kompletter Antwort (E2E live_user_priority S1: Turn-Ende 22,9 s, Final
# 31,5 s, vollständiger Text als Zwischenfassung schon bei 24,5 s; Prod TYS6 bis 10,4 s)
# und gar nicht, wenn turn_complete ausbleibt. Normal-Modus: Deepgram-Final direkt am
# Turn-Ende. Deshalb: Sobald Gemini antwortet (Ausgabe läuft), der Nutzer still ist und
# die Zwischenfassung LIVE_USER_SETTLE_S steht, geht der Text an die Operatoren; das
# spätere Final nur noch, soweit es Neues enthält (genau einmal je Wortlaut).
DEFAULT_USER_SETTLE_S = 0.5


def user_settle_s() -> float:
    """VOICEHOOK_LIVE_USER_SETTLE_S (Default 0,5 s): so lange muss die Zwischenfassung
    unverändert stehen, bevor sie an Operatoren geht. Ungültig/negativ -> Default."""
    raw = os.environ.get("VOICEHOOK_LIVE_USER_SETTLE_S", "").strip()
    try:
        v = float(raw) if raw else DEFAULT_USER_SETTLE_S
    except ValueError:
        return DEFAULT_USER_SETTLE_S
    return v if v >= 0 else DEFAULT_USER_SETTLE_S


def _rest(sent: str, full: str) -> str:
    """Was an `full` neu ist gegenüber dem schon gesendeten `sent` (Gemini hängt nur an)."""
    if not sent:
        return full.strip()
    if full.startswith(sent):
        return full[len(sent):].strip()
    if full.strip() == sent.strip():
        return ""
    return full.strip()  # Transkript umgeschrieben: lieber ganz als verloren


class OperatorUserTurns:
    """Live: wann der Nutzer-Turn an Operatoren geht (Code entscheidet, kein Modell).

    Je Segment (Geminis Turn, id aus TranscriptSegments): interim() merkt den Stand,
    take() liefert den noch nicht gesendeten Text, sobald Delta spricht (Gemini hat den
    Turn abgeschlossen), der Nutzer still ist und der Stand settle_s alt ist. final()
    sagt, ob für das Segment schon etwas ging, und liefert nur noch den Rest."""

    def __init__(self, settle_s: float | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.settle_s = user_settle_s() if settle_s is None else settle_s
        self._clock = clock
        self._seg: str | None = None
        self._text = ""
        self._sent = ""
        self._at = 0.0
        self._agent = False
        self._user = False

    def _reset(self, seg: str | None) -> None:
        self._seg, self._text, self._sent = seg, "", ""

    def interim(self, seg: str, text: str) -> None:
        if seg != self._seg:
            self._reset(seg)
        self._text, self._at = text, self._clock()

    def agent_speaking(self, on: bool) -> None:
        self._agent = on

    def user_speaking(self, on: bool) -> None:
        self._user = on

    def due(self) -> float | None:
        """Sekunden bis take() etwas liefert; None = derzeit nichts fällig."""
        if not self._agent or self._user or not _rest(self._sent, self._text):
            return None
        return max(0.0, self._at + self.settle_s - self._clock())

    def take(self) -> tuple[str, str] | None:
        """(Segment, neuer Text) zum Senden an Operatoren, wenn fällig; sonst None."""
        d = self.due()
        if d is None or d > 0 or self._seg is None:
            return None
        rest = _rest(self._sent, self._text)
        self._sent = self._text
        return self._seg, rest

    def final(self, seg: str, text: str) -> tuple[bool, str]:
        """(schon_gesendet, Rest): ohne frühen Versand (False, ganzer Text)."""
        if seg != self._seg:
            return False, text  # fremdes Segment: offenes nicht anfassen, nichts unterschlagen
        early = bool(self._sent)
        rest = _rest(self._sent, text) if early else text
        self._reset(None)
        return early, rest

# Stand aller Preise in dieser Datei (live auf den offiziellen Preisseiten geprüft)
PRICES_AS_OF = "2026-10-09"

# USD je 1M Tokens, Gemini 3.8 Live, Standard Paid Tier:
# https://ai.google.dev/gemini-api/docs/pricing (geprüft 09.10.2026)
# Input 0,75 Text / 3,00 Audio; Output 4,50 Text / 12,00 Audio
PRICE_AUDIO_IN = 3.00
PRICE_TEXT_IN = 0.75
PRICE_AUDIO_OUT = 12.00
PRICE_TEXT_OUT = 4.50


def _realtime_model_cls():
    from livekit.plugins.google import realtime

    return realtime.RealtimeModel


def build_live_llm(voice: str | None = None):
    """voice: Wahl aus der Oberfläche (Job-Metadaten des Raums); ungültig oder None ->
    Server-Stimme (VOICEHOOK_LIVE_VOICE, sonst Charon). Gilt für die ganze Sitzung."""
    from google.genai import types

    trigger, target = compress_tokens()
    return _realtime_model_cls()(
        model=os.environ.get("VOICEHOOK_LIVE_MODEL", DEFAULT_LIVE_MODEL),
        voice=valid_live_voice(voice) or default_live_voice(),
        # KEIN language=: native-audio-Modelle unterstützen language_code nicht
        # (Google Live API capabilities); die Call-Sprache steht in live_base_instructions().
        context_window_compression=types.ContextWindowCompressionConfig(
            trigger_tokens=trigger,
            sliding_window=types.SlidingWindow(target_tokens=target),
        ),
        # Verbindung hält ~10 Min; Resumption hält die Sitzung über Reconnects.
        # KEIN transparent=True: nur Enterprise, die Developer API wirft ValueError
        # (live gegen gemini-3.8-live geprüft 30.09.2026).
        session_resumption=types.SessionResumptionConfig(),
    )


def build_live_vad():  # noqa: ANN201
    """Lokale Silero-VAD für den Live-Worker (VOICEHOOK_LIVE_LOCAL_VAD=0 schaltet ab).

    Nur Signal "Nutzer spricht" (user_state, Operator-Queue, generate_reply wartet auf
    Stille); Turn-Ende und Barge-in entscheidet weiter Geminis Server-VAD."""
    if os.environ.get("VOICEHOOK_LIVE_LOCAL_VAD", "1").strip().lower() in ("0", "false", "off", "no"):
        return None
    from .gate import load_vad

    return load_vad()


def _n(obj, name: str) -> int:
    return int(getattr(obj, name, 0) or 0) if obj is not None else 0


def thinking_tokens(m, in_attr: str, out_attr: str) -> int:
    """Denk-Tokens einer Metrik: total - input - output (0, wenn total fehlt).

    Gemini meldet Denk-Tokens (thoughts_token_count) nicht im Output-Zähler: das
    livekit-google-Plugin setzt completion_tokens = candidates_token_count (llm.py)
    bzw. output_tokens = response_token_count (realtime_api.py); total_token_count
    enthält sie. Abgerechnet werden sie zum Output-Textpreis. Ohne total (alte
    Plugins, Testattrappen) bleibt es beim gemeldeten Output.
    """
    total = _n(m, "total_tokens")
    if total <= 0:
        return 0
    return max(0, total - _n(m, in_attr) - _n(m, out_attr))


def cached_in_tokens(m) -> int:
    """Gecachte Input-Tokens einer Metrik (nur Info, Preis bleibt voll/konservativ).

    livekit-agents 1.8.3: RealtimeModelMetrics.input_token_details.cached_tokens (Google
    Live: Summe usage_metadata.cache_tokens_details), LLMMetrics.prompt_cached_tokens
    (Gemini: cached_content_token_count). Andere Typen: 0.
    """
    kind = type(m).__name__
    if kind == "RealtimeModelMetrics":
        return _n(getattr(m, "input_token_details", None), "cached_tokens")
    if kind == "LLMMetrics":
        return _n(m, "prompt_cached_tokens")
    return 0


def live_cost_usd(m) -> float:
    """Kosten eines Turns aus RealtimeModelMetrics.

    Konservativ: gecachte und unaufgeschlüsselte Input-Tokens zählen als Audio-Input
    (teuerster Input-Preis), bis Google für Live einen Cache-Rabatt dokumentiert.
    Denk-Tokens (total - input - output) zählen als Text-Output.
    """
    ind, outd = getattr(m, "input_token_details", None), getattr(m, "output_token_details", None)
    text_in = _n(ind, "text_tokens")
    audio_in = _n(m, "input_tokens") - text_in
    audio_out = _n(m, "output_tokens") - _n(outd, "text_tokens")
    text_out = _n(outd, "text_tokens") + thinking_tokens(m, "input_tokens", "output_tokens")
    return (
        audio_in * PRICE_AUDIO_IN
        + text_in * PRICE_TEXT_IN
        + audio_out * PRICE_AUDIO_OUT
        + text_out * PRICE_TEXT_OUT
    ) / 1_000_000


# ---- Kostenanzeige im laufenden Call (beide Modi) ---------------------------
# Preise USD, alle geprüft am 09.10.2026:
# - Deepgram nova-3 Streaming Monolingual (Default language "de"), Pay As You Go:
#   regulär 0,0077 $/min (derzeit Aktion 0,0048 $/min; konservativ der reguläre)
#   + Speaker Diarization 0,0020 $/min (Streaming-Add-on; Diarisierung ist an,
#   VOICEHOOK_STT_DIARIZE) = 0,0097 $/min. https://deepgram.com/pricing
# - Google Cloud TTS Chirp 3: HD, 0,00003 $/Zeichen (30 $ je 1M Zeichen):
#   https://cloud.google.com/text-to-speech/pricing
# - gemini-2.5-flash Standard Paid Tier, Input Text 0,30 $, Output 2,50 $ je 1M Tokens:
#   https://ai.google.dev/gemini-api/docs/pricing
# Live: live_cost_usd().
PRICE_STT_PER_S = (0.0077 + 0.0020) / 60  # 0,0097 $/min
PRICE_TTS_PER_CHAR = 30.0 / 1_000_000
PRICE_LLM_IN = 0.30 / 1_000_000
PRICE_LLM_OUT = 2.50 / 1_000_000
# Gecachte Input-Tokens (Kosten-Hebel 2c, geprüft 22.10.2026): die Preisseite nennt für
# gemini-2.5-flash "Context caching price" 0,03 $ je 1M Tokens; die Caching-Doku sagt zum
# impliziten Caching nur "We automatically pass on cost savings if your request hits caches",
# ohne Rabatthöhe. Unbelegt -> Default voller Preis (konservativ). Erst wenn der Cloud-Billing-
# Export die gecachten Tokens zum Cache-Preis zeigt: VOICEHOOK_LLM_CACHE_DISCOUNT=1.
# https://ai.google.dev/gemini-api/docs/pricing , https://ai.google.dev/gemini-api/docs/caching
PRICE_LLM_CACHED = 0.03 / 1_000_000

# Preis je Delta-Modell (USD je 1M Tokens: Input Text, Output inkl. Denken, Context caching),
# Standard Paid Tier, live geprüft 23.10.2026 auf https://ai.google.dev/gemini-api/docs/pricing
# (Seite "last updated 2026-10-22"). gemini-3.8-flash hat bis 31.12.2026 einen Einführungspreis,
# ab 01.01.2027 gilt der doppelte. Gewählt wird nach Modellname aus den Metriken
# (LLMMetrics.metadata.model_name), längster Präfix zuerst; ohne Name das konfigurierte Delta-Modell.
# Unbekanntes Modell: teuerster Eintrag (konservativ, nie zu wenig abbuchen).
LLM_PRICES: dict[str, tuple[tuple[str, float, float, float], ...]] = {
    # Modell: ((gültig ab, Input, Output, Cache), ...) aufsteigend nach Datum
    "gemini-2.5-flash": (("2000-01-01", 0.30, 2.50, 0.03),),
    "gemini-2.5-flash-lite": (("2000-01-01", 0.10, 0.40, 0.01),),
    "gemini-3.5-flash-lite": (("2000-01-01", 0.30, 2.50, 0.03),),
    # gemini-3.6-flash (Delta auf Prod seit 23.10.2026): live geprüft 23.10.2026, gleiche Preise
    # und gleicher Wechsel zum 01.01.2027 wie 3.8-flash, https://ai.google.dev/gemini-api/docs/pricing
    "gemini-3.6-flash": (("2000-01-01", 0.75, 3.75, 0.075), ("2027-01-01", 1.50, 7.50, 0.15)),
    "gemini-3.8-flash": (("2000-01-01", 0.75, 3.75, 0.075), ("2027-01-01", 1.50, 7.50, 0.15)),
}


def _today() -> str:
    return _dt.datetime.now(_dt.UTC).date().isoformat()


def llm_prices(model: str | None, today: str | None = None) -> tuple[float, float, float]:
    """(Input, Output, Cache) in USD je Token für ein Modell; siehe LLM_PRICES."""
    day = today or _today()
    m = (model or "").strip().lower().removeprefix("models/")
    key = max((k for k in LLM_PRICES if m == k or m.startswith(k + "-")), key=len, default=None)
    if key is None:
        table = [[r for r in rows if r[0] <= day][-1] for rows in LLM_PRICES.values()]
        row = max(table, key=lambda r: (r[1], r[2]))
    else:
        row = [r for r in LLM_PRICES[key] if r[0] <= day][-1]
    return row[1] / 1_000_000, row[2] / 1_000_000, row[3] / 1_000_000


def metric_model(m) -> str:
    """Modellname einer Metrik (livekit: metadata.model_name), sonst das Delta-Modell."""
    name = getattr(getattr(m, "metadata", None), "model_name", None)
    if name:
        return str(name)
    from .llm import model_name

    return model_name()


def llm_cache_discount_on() -> bool:
    """VOICEHOOK_LLM_CACHE_DISCOUNT=1: gecachte Tokens zum Cache-Preis buchen (Default aus)."""
    return os.environ.get("VOICEHOOK_LLM_CACHE_DISCOUNT", "0").strip().lower() in ("1", "true", "an", "on", "ja")


def is_selfhost_tts(m) -> bool:
    """TTSMetrics eines Satzes, der wirklich vom eigenen Sprachserver kam (selfhost_tts.py,
    provider "selfhost"). Google-Rückfälle desselben Satzes melden provider der Google-TTS."""
    md = getattr(m, "metadata", None)
    return type(m).__name__ == "TTSMetrics" and getattr(md, "model_provider", None) == "selfhost"


def is_power_metric(m) -> bool:
    """STT-/LLM-Metrik vom Power-Modus (power_llm/power_stt, provider "voicehook-power"): eigene
    Rechenzeit, kostet je Token/Sekunde 0; bezahlt wird der Gateway-Stundensatz (power.CostClock)."""
    from .power_llm import PROVIDER  # noqa: PLC0415

    return getattr(getattr(m, "metadata", None), "model_provider", None) == PROVIDER


def metric_cost_usd(m) -> float:
    """Kosten eines einzelnen metrics_collected-Eintrags (0 für unbekannte Typen).

    Eigene Stimme: Sätze vom eigenen Server kosten je Zeichen 0 (keine Google-Zeichen), ihr
    Preis ist Pod-Zeit (SelfhostTTSMetrics aus selfhost_cost.py, usd schon ausgerechnet)."""
    kind = type(m).__name__
    if kind == "RealtimeModelMetrics":
        return live_cost_usd(m)
    if kind in ("STTMetrics", "LLMMetrics") and is_power_metric(m):
        return 0.0
    if kind == "PowerGatewayMetrics":
        return float(getattr(m, "usd", 0) or 0)
    if kind == "STTMetrics":
        return float(getattr(m, "audio_duration", 0) or 0) * PRICE_STT_PER_S
    if kind == "SelfhostTTSMetrics":
        return float(getattr(m, "usd", 0) or 0)
    if kind == "TTSMetrics":
        if is_selfhost_tts(m):
            return 0.0
        return int(getattr(m, "characters_count", 0) or 0) * PRICE_TTS_PER_CHAR
    if kind == "LLMMetrics":
        p_in, p_out, p_cached = llm_prices(metric_model(m))
        cached = min(cached_in_tokens(m), _n(m, "prompt_tokens")) if llm_cache_discount_on() else 0
        return ((_n(m, "prompt_tokens") - cached) * p_in + cached * p_cached
                + llm_out_tokens(m) * p_out)
    return 0.0


def llm_out_tokens(m) -> int:
    """Abgerechneter LLM-Output: completion_tokens + Denk-Tokens (total - prompt)."""
    return _n(m, "completion_tokens") + thinking_tokens(m, "prompt_tokens", "completion_tokens")


# ---- Laufende Summe mit offengelegter Basis ---------------------------------
# Kosten = gemessene Menge aus den Metriken x geprüfter Preis. Die Basis nennt nur
# Mengen, die tatsächlich aus einer Metrik stammen: ein Feld erscheint erst, wenn
# eine Metrik dieses Typs eingegangen ist (Pipeline zeigt nie rt_*, Live nie stt_*).
_BASIS_FIELDS = {
    "STTMetrics": ("stt_audio_s",),
    "TTSMetrics": ("tts_chars",),  # eigene Stimme: selfhost_tts_chars
    "SelfhostTTSMetrics": ("selfhost_tts_s",),
    "PowerGatewayMetrics": ("power_gateway_s",),
    "LLMMetrics": ("llm_in_tokens", "llm_out_tokens"),
    "RealtimeModelMetrics": (
        "rt_audio_in_tokens", "rt_audio_out_tokens", "rt_text_in_tokens", "rt_text_out_tokens",
    ),
}


def metric_basis(m) -> dict[str, float]:
    """Abgerechnete Mengen eines metrics_collected-Eintrags ({} für unbekannte Typen).

    rt_audio_in_tokens ist wie in live_cost_usd() alles Input außer Text (inkl.
    gecachter/unaufgeschlüsselter Tokens), damit Basis und Summe dieselbe Rechnung sind.
    Denk-Tokens stecken in rt_text_out_tokens bzw. llm_out_tokens (thinking_tokens).
    rt_cached_in_tokens / llm_cached_in_tokens (nur wenn > 0) sind die gecachten Input-
    Tokens als Info; sie sind schon in den Input-Feldern enthalten und kosten vollen Preis.
    """
    kind = type(m).__name__
    cached = cached_in_tokens(m)
    if kind == "RealtimeModelMetrics":
        ind, outd = getattr(m, "input_token_details", None), getattr(m, "output_token_details", None)
        text_in, text_out = _n(ind, "text_tokens"), _n(outd, "text_tokens")
        out = {
            "rt_audio_in_tokens": _n(m, "input_tokens") - text_in,
            "rt_audio_out_tokens": _n(m, "output_tokens") - text_out,
            "rt_text_in_tokens": text_in,
            "rt_text_out_tokens": text_out + thinking_tokens(m, "input_tokens", "output_tokens"),
        }
        if cached > 0:  # Teilmenge von rt_audio_in/rt_text_in, nur Info (voller Preis)
            out["rt_cached_in_tokens"] = cached
        return out
    if kind == "PowerGatewayMetrics":
        return {"power_gateway_s": float(getattr(m, "seconds", 0) or 0)}
    if kind == "STTMetrics" and is_power_metric(m):
        return {"power_stt_audio_s": float(getattr(m, "audio_duration", 0) or 0)}
    if kind == "LLMMetrics" and is_power_metric(m):
        return {"power_llm_in_tokens": int(getattr(m, "prompt_tokens", 0) or 0),
                "power_llm_out_tokens": int(getattr(m, "completion_tokens", 0) or 0)}
    if kind == "STTMetrics":
        return {"stt_audio_s": float(getattr(m, "audio_duration", 0) or 0)}
    if kind == "TTSMetrics":
        key = "selfhost_tts_chars" if is_selfhost_tts(m) else "tts_chars"
        return {key: int(getattr(m, "characters_count", 0) or 0)}
    if kind == "SelfhostTTSMetrics":  # Anteil dieses Calls an der Pod-Zeit (Sekunden)
        return {"selfhost_tts_s": float(getattr(m, "share_s", 0) or 0)}
    if kind == "LLMMetrics":
        out = {
            "llm_in_tokens": int(getattr(m, "prompt_tokens", 0) or 0),
            "llm_out_tokens": llm_out_tokens(m),
        }
        if cached > 0:  # Teilmenge von llm_in_tokens, nur Info (voller Preis)
            out["llm_cached_in_tokens"] = cached
        return out
    return {}


class CostMeter:
    """Summiert Kosten und Basis eines Calls; meldet nur bei geänderter Summe.

    Kein Takt: take_update() liefert nur dann eine Meldung, wenn sich der gerundete
    USD-Betrag seit der letzten Meldung geändert hat. Stille ohne Metriken erzeugt
    also nie eine Meldung.
    """

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.usd = 0.0
        self.basis: dict[str, float] = {}
        self._sent_usd = 0.0  # 0 USD wird nie gemeldet

    def add(self, m) -> float:
        """Metrik verbuchen; gibt die Kosten genau dieser Metrik zurück."""
        usd = metric_cost_usd(m)
        for key, value in metric_basis(m).items():
            self.basis[key] = self.basis.get(key, 0) + value
        self.usd += usd
        return usd

    def payload(self) -> dict:
        basis = {k: (round(v, 3) if k in ("stt_audio_s", "selfhost_tts_s", "power_gateway_s", "power_stt_audio_s") else int(v))
                 for k, v in self.basis.items()}
        return {"usd": round(self.usd, 5), "mode": self.mode, "basis": basis, "prices_as_of": PRICES_AS_OF}

    def take_update(self) -> dict | None:
        """Payload, wenn sich usd seit der letzten Meldung geändert hat, sonst None."""
        p = self.payload()
        if p["usd"] == self._sent_usd:
            return None
        self._sent_usd = p["usd"]
        return p
