"""operator.* data-channel relay — knowledge-transfer mouthpiece.

Design (mode B, voicehook-v3#28 + Wissenstransfer):
- Default: the voice-ai MAY answer simple questions from its persona (the
  pushed knowledge-graph) — RelayAgent does NOT stop the LLM. For anything
  substantive/unknown the persona instructs it to defer to the operator, who
  pushes the verbatim answer via `operator.say`.
- Strict mode: `operator.mode`={"mode":"strict"} (the CLI's --strict-relay)
  flips RelayAgent.strict → on_user_turn_completed raises StopResponse, so the
  LLM never produces a turn on its own (pure mouthpiece).

Topics handled here:
- operator.say        — TTS the text über die Operator-Queue (nie verloren, eine Queue für
                        alle Operatoren; Besitzer = Identität des Absenders): gesprochen
                        wird nur, wenn der Nutzer nicht spricht (SAY_QUIET_S nach seiner
                        Sprache) und Delta nicht selbst spricht; unterbricht der Nutzer,
                        kommt der ungesprochene Rest vorne wieder in die Queue; liegt
                        etwas in der Queue, antwortet Delta nicht selbst. mode "append"
                        (Default): hinten anreihen. "overwrite"/"revise": ersetzen nur
                        EIGENE, noch nicht begonnene Aussagen (revise meldet sie per
                        operator.revise an den Besitzer); spricht gerade eine EIGENE: gleicher
                        Inhalt -> neue dropped (already_speaking_same), sonst endet die
                        laufende am nächsten Satzende (interrupted, superseded). Fremde
                        laufende bricht nur priority "urgent" ab. Normal-Modus:
                        eigene Stimme je Operator, nächste Aussage vorab synthetisiert.
- operator.revise     — (Agent -> Besitzer) {unspoken:[...], new, text:Anweisung, owner}
- operator.persona    — Wissen des Agenten: bereinigt und als eigener Block HINTER den
                        festen Delta-Kern gehängt (core.py); ersetzt den Kern nie.
- operator.mode       — switch strict/auto generation ({"mode":"strict"|"auto"})
- operator.interrupt  — alles stoppen, ungesprochene Aussagen per operator.revise melden
- operator.inject     — synthetic user-turn (test harness; operator reads transcript)
- operator.say_status (Agent -> Operator) {seq, state, spoken_chars, reason?} je Aussage:
                        queued|speaking|spoken|interrupted|requeued|replaced|covered|no_audio|
                        dropped; speaking = Sprechbeginn (29.10.);
                        dropped mit reason user_stop (Nutzer sagt "erledigt"/"reicht",
                        userstop.py), stale (seit 23.10. nie mehr nach Zeit: say_stale_s()
                        ist 0, ein say verfällt nur inhaltlich, siehe say_stale_s)
                        oder no_audio (auch der Wiederholversuch blieb stumm);
                        interrupted mit reason max_duration (Hänger ohne Audio),
                        no_user_speech (Abbruch ohne bestätigte Nutzersprache, zählt nicht)
                        oder barge_in (Live: Nutzersprache hat abgebrochen)
- operator.notice     (Agent -> alle) Hinweis des Servers, z. B. {kind:"low_balance",
                        minutes_left,...}: Gratis+Guthaben reichen noch ~5 min. Der
                        Worker sendet ihn einmal pro Call und sagt LOW_BALANCE_ANNOUNCEMENT.

PR-12 adds: every operator.say also publishes {role:"agent",text:...} on the
`transcript` topic so the browser UI can render it (v3 parity).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from livekit.agents import Agent, StopResponse
from livekit.agents import llm as lk_llm

from . import already_answered, cardctx, delta_tell, sayref, ttsflush, v5mode
from . import lang as call_lang
from . import solo as solo_mode
from .abilities import AbilityLog
from .activity import (
    TOPIC_ACTIVITY,
    activity_block,
    activity_desc,
    activity_interval_s,
    normalize_activity,
    speakable_lines,
)
from .alive import (
    ALIVE_STALE_S,
    INACTIVE_REPEAT_S,
    TOPIC_ALIVE,
    TOPIC_WORKING,
    OperatorAlive,
    agent_idle_s,
    busy_sentence,
    inactive_sentence,
    live_reachable_user,
    live_unreachable_user,
    unreachable_block,
    unreachable_sentence,
    working_sentence,
)
from .alive import NEXT_IDLE_MAX_S as ALIVE_NEXT_IDLE_MAX_S
from .board import (
    board_block,
    board_state,
    board_sub,
    is_status_question,
    normalize_board,
    status_sentence,
)
from .boardread import BoardRead, asks_board
from .boardread import instruction as boardread_instruction
from .claimcheck import EvidenceLog
from .claimcheck import check as claim_check
from .clock import now_block, system_now
from .conversation import (
    SETTLE_OVERLAP,
    TOPIC_UNSAID,
    AutoVoice,
    Merkliste,
    StillOnIt,
    asks_sources,
    mute_intent,
    recall_instruction,
    says_cannot,
    short_sentence,
    still_sentence,
    unsaid_block,
)
from .conversation import _overlap as _overlap
from .core import (
    MARK_SYSTEM,
    QUIT_ACK,
    QUIT_NEUTRAL,
    QUIT_NEUTRAL_EN,
    FirstLine,
    agent_mark,
    clean_spoken,
    compose,
    core_anchor,
    core_normal,
    history_turns,
    is_agent_item,
    is_wait_line,
    known_wait_line,
    mark_agent_items,
    persona_block,
    said_by,
    sanitize_persona,
    turn_wait_line,
    varied_wait_line,
    wait_line,
)
from .delta_turn import delta_routes, is_question, perception_answer, route_line, strip_address
from .deltanotes import announce_instruction, card_instruction
from .echo import EchoGuard
from .entrymeta import activity_meta as entry_activity_meta
from .guide import VOICEHOOK_GUIDE, agent_refs, voicehook_guide
from .helpers import HelperFeed, helpers_block, own_lines
from .history import HistoryKeeper
from .humanstate import ReturnLog, listen_intent
from .humanstate import instruction as return_instruction
from .humanstate import silent as hs_silent
from .lesewache import LeseWache
from .lesewache import back_sentence as lese_back_sentence
from .lesewache import read_max_s as lese_read_max_s
from .lesewache import warn_sentence as lese_warn_sentence
from .numlist import numlist_line, speakable, speakable_agent, speaks_number_list
from .outfilter import (
    DEDUPE_WINDOW_S,
    SpeechFilter,
    WaitThrottle,
    asks_readout,
    asks_repeat,
    is_invite_pitch,
    repeats_operator,
    wait_allowed,
)
from .ownmark import OWN_MARK_MAX_AGE_S, Sprechrate, own_marker_for, with_own_mark
from .promptleak import leak_line, leaks_prompt, prompt_corpus
from .selfcheck import PeerLog, repeats_peer
from .speaker import PrimarySpeakerFilter, diarize_enabled
from .stalestand import (
    STALE_VISIBLE_S,
    stale_instruction,
    stale_minutes,
    stale_sentence,
    stale_visible_s,
)
from .statustakt import (
    AFTER_TURN_S,
    TOPIC_TAKT,
    StatusTakt,
    is_takt_instruction,
    parse_takt,
    say_instruction,
    stream_instruction,
    takt_sentences,
)
from .statustakt import interval_s as takt_interval_s
from .statustakt import quiet_s as takt_quiet_s
from .turnack import ACK_STALE_S, AckPool, enough_words, is_command
from .uicmd import confirm as ui_confirm
from .uicmd import is_kanban as ui_is_kanban
from .uicmd import kanban_guest as ui_kanban_guest
from .uicmd import packet as ui_packet
from .uicmd import parse_voice as parse_ui_voice
from .uivoice import TOPIC_UI, confirm_ui, parse_ui
from .userstop import is_barge_stop, is_filler, stop_intent
from .visual import (
    TOPIC_VISUAL,
    ShapeLimiter,
    TagStripper,
    new_turn_id,
    normalize_emotion,
    normalize_shape,
    turn_payloads,
    visual_payload,
)

if TYPE_CHECKING:
    from livekit.agents import AgentSession
    from livekit.rtc import DataPacket, Room

logger = logging.getLogger("voicehook.relay")

TOPIC_SAY = "operator.say"
TOPIC_PERSONA = "operator.persona"
TOPIC_MODE = "operator.mode"
TOPIC_INTERRUPT = "operator.interrupt"
TOPIC_INJECT = "operator.inject"
TOPIC_REVISE = "operator.revise"   # agent -> operator: ungesprochene Aussagen zurück
TOPIC_SAY_STATUS = "operator.say_status"  # agent -> operator: Verbleib jeder Aussage
TOPIC_NOTICE = "operator.notice"   # agent -> alle: Hinweis (low_balance), Browser + Operator
TOPIC_STATUS = "operator.status"   # operator -> agent: Board {doing, open[], done[]} (board.py)
TOPIC_STATUS_REQUEST = "operator.status_request"  # agent -> operator: Nutzer fragt nach dem Stand
TOPIC_OP_VISUAL = "operator.visual"  # operator -> agent: {shape, emotion?} ohne Sprache -> vh.visual

STATUS_MIN_INTERVAL_S = 5.0  # höchstens 1 Board-Update je 5 s und Raum, das letzte gewinnt
STATUS_ANSWER_WINDOW_S = 8.0  # kommt das Board so schnell nach einer Nachfrage, sagt Delta es an
_STATUS_ID = "vh-status-"     # Live: fester Platz im Chat-Kontext (alte Status-Turns raus)
_ACTIVITY_ID = "vh-activity-"  # Live: fester Platz für den Aktivitäts-Feed
_DECISIONS_ID = "vh-decisions-"  # Live: fester Platz für alle Entscheidungen (awareness.py)
_NOTES_ID = "vh-deltanotes-"   # Live: fester Platz für Regeln und Fakten des Operators (deltanotes.py)
# Deltas Kontext still nachziehen (awareness.py, Produktentscheidung 21.10.): spätestens alle CONTEXT_SYNC_S
CONTEXT_SYNC_S = 10.0
HANDOFF_FRESH_S = 60.0   # Satz nach ask_agent gilt so lange als belegt (outfilter handoff_ok)

# Vorwarnung ca. 60 s vor dem Ende (Produktentscheidung 10.10., F4GS: die alte Warnung "in wenigen
# Minuten" kam 3,5 min vorher, sagte "Guthaben" statt Gratis-Minuten und ging unter).
LOW_BALANCE_ANNOUNCEMENT = "Dein Guthaben ist gleich aufgebraucht. Du kannst aufladen."
LOW_BALANCE_ANNOUNCEMENT_EN = "Your credit is almost used up. You can top up."
FREE_END_ANNOUNCEMENT = "Deine Gratis-Minuten sind gleich aufgebraucht. Du kannst aufladen oder dich einloggen."
FREE_END_ANNOUNCEMENT_EN = "Your free minutes are almost used up. You can top up or log in."
PAYER_THANKS = "Danke, es geht weiter."
PAYER_THANKS_EN = "Thanks, we can go on."


IDLE_TOPIC_S = 20.0   # Nutzer sprach vor weniger als so vielen s: Thema läuft noch (Leerlauf-Auslöser)


def low_balance_announcement(free: bool = False) -> str:
    """free: es läuft der Gratis-Teil ohne Guthaben dahinter (Gratis-Minuten-Text)."""
    if free:
        return call_lang.pick(FREE_END_ANNOUNCEMENT, FREE_END_ANNOUNCEMENT_EN)
    return call_lang.pick(LOW_BALANCE_ANNOUNCEMENT, LOW_BALANCE_ANNOUNCEMENT_EN)


def payer_thanks() -> str:
    return call_lang.pick(PAYER_THANKS, PAYER_THANKS_EN)

HOLD_S = 8.0  # nur noch Kompatibilität (build_relay_handlers hold_s): seit 06.10.2026 wird
             # nichts mehr zurückgehalten, revise/overwrite reihen sofort ein

# Operator-Queue (Produktentscheidung 02.10.2026: "Claudes Sätze dürfen nie verloren gehen"). Prod
# lucid-lucid-flux-2AND: 10 von 16 says nie hörbar, weil livekit jede say abbricht,
# sobald ein Nutzer-Turn endet (agent_activity.py _user_turn_completed_task), und ein
# abgebrochener Handle als erledigt galt.
SAY_QUIET_S_DEFAULT = 0.6   # so lange muss der Nutzer still sein, bevor eine say startet
# Live (Produktentscheidung 06.10.2026, "Agents reden mir rein"): Gemini hat den Nutzer gehört
# (Input-Transkription), sein Turn ist offen bis Gemini ihn abschließt (finales Transkript
# = turn_complete, nach Deltas Antwort). Solange wartet jede Operator-say. Obergrenze, falls
# das Finale ausbleibt (Verbindungsabbruch): dann gilt der Turn als zu.
LIVE_TURN_OPEN_MAX_S = 20.0
# Live: Gemini beginnt seine Antwort erst ~2,4 bis 2,8 s nach dem letzten Wort (E2E
# 06.10.2026). Kommt eine Operator-say, solange der Nutzer dran ist, geht ihr Inhalt SOFORT
# als Kontext-Turn an Gemini (Delta greift ihn in seiner Antwort auf, Inhabers Live-Design
# "nur Kontext, Delta spricht selbst"). Gesprochen wird sie danach nur, wenn noch nötig;
# freigegeben beim ERSTEN von: (1) Deltas Antwort ist fertig -> Abgleich, ob er den Inhalt
# schon gesagt hat (say_covered), (2) Geminis finales Nutzer-Transkript (= turn_complete)
# ohne Antwort -> nach LIVE_NO_REPLY_S, (3) Notfall-Obergrenze LIVE_REPLY_GRACE_S nach
# Nutzersprache.
LIVE_REPLY_GRACE_S_DEFAULT = 3.0
LIVE_NO_REPLY_S = 0.3
SAY_COVERED_DEFAULT = 0.6   # Anteil Kernbegriffe der say, die Deltas Antwort enthalten muss
_OP_ACTIVE_STATES = frozenset({"queued", "speaking", "requeued", "spoken", "interrupted", "no_audio"})
TAKT_COVERED = 0.5          # Status-Takt: so viel der Info hat der Agent schon selbst gesagt
# Audio-Start und Notbremse (Integration r11, S2: Gemini nahm ein generate_reply an, sprach
# aber nicht; die say blieb 57 s offen und die ganze Queue stand). Kommt binnen
# say_start_s() kein Audio, ist die say no_audio, EIN Wiederholversuch (Live: "Sprich jetzt
# wörtlich"), sonst dropped mit Hinweis an den Besitzer. Läuft Audio, gibt die Notbremse
# say_max_s(text) nach Audiobeginn die Queue frei, auch wenn livekit nie "fertig" meldet.
LIVE_SAY_START_S_DEFAULT = 4.0
NORMAL_SAY_START_S = 10.0   # Normal-Modus: TTS-Verbindung hat selbst 10 s Timeout
# Notbremse skaliert mit der Länge (Produktentscheidung 08.10.2026, spark-lumen-clear-4BYC: feste 30 s
# kappten 7 von 25 says mit 300 bis 600 Zeichen mitten im Satz). Gemessen im selben Raum:
# 350 Zeichen in 23,4 s, 227 in 14,7 s, 200 in 13,8 s, also ~15 Zeichen/s. Bremse =
# Puffer + Sicherheitsfaktor x geschätzte Sprechdauer, nie eine feste Obergrenze. Läuft zum
# Bremszeitpunkt noch hörbares Audio (Tap am Ausgang) oder hat livekit die Ausgabe nur
# pausiert, wird verlängert; nur ohne Audio seit SAY_STALL_S gilt die say als Hänger.
SAY_CHARS_PER_S = 14.0
# So lang darf eine gebündelte Ansage höchstens werden (Zeichen); der Rest bleibt eigene Aussage. 500 statt 900
# (Review #1056): gemessen kürzt Delta lange says stark (774 -> 126, 755 -> 118, 550 -> 157 Zeichen, alle
# "spoken"); eine Ansage von 840 Zeichen fiele wieder auf ein Fünftel, und die aufgenommenen trügen covered,
# obwohl ihr Inhalt nie fiel. Die sieben kurzen says aus dem Call (399 Zeichen) passen hinein.
SAY_BUNDLE_MAX = 500
BUNDLED = "bundled"         # Grund am Status covered: der Text steckt in der Ansage bundled_into
SAY_MAX_BASE_S = 5.0
SAY_MAX_FACTOR = 1.5
SAY_MAX_MIN_S = 8.0
SAY_STALL_S = 3.0           # so lange kein hörbarer Frame (und nicht pausiert) = Hänger
SAY_MAX_CEIL_FACTOR = 3.0   # absolute Grenze ab Audiobeginn: 3 x say_max_s
SAY_BRAKE_REPORT_S = 2.0    # Status kommt aus dem done-Callback, sonst spätestens dann
# Delta wiederholt keine Operator-Aussagen (Produktentscheidung 08.10.2026, Prod blue keen-pulse-clear-AE2J),
# schweigt aber auch nie deswegen (Produktentscheidung 22.10.2026, Raum orbit-prime-brisk-57DM: das 20-s-
# Fenster nach einer say machte Delta stumm). Code entscheidet: spricht ein erreichbarer Operator
# GERADE (oder wartet seine say in der Queue), wartet Delta das Ende ab, längstens
# delta_operator_wait_s(), dann antwortet er selbst. Wiederholungen fängt der Ausgabefilter
# (outfilter.repeats_operator, selfcheck.repeats_peer).
DELTA_OPERATOR_WAIT_S_DEFAULT = 12.0
DELTA_OPERATOR_POLL_S = 0.1
STATUS_REPEAT_S = 300.0     # eigener Stand-Satz (Takt/Stream) gilt so lange als gesagt
SAY_DROPPED_HINT = ("Nicht gesprochen: die Stimme hat die Aussage zweimal nicht ausgegeben. "
                    "Bei Bedarf neu senden.")


def say_start_s(live: bool) -> float:
    """Live: VOICEHOOK_LIVE_SAY_START_S (Default 4 s) bis zum ersten Audio; Normal: 10 s."""
    import os

    if not live:
        return NORMAL_SAY_START_S
    try:
        v = float(os.environ.get("VOICEHOOK_LIVE_SAY_START_S", ""))
    except ValueError:
        return LIVE_SAY_START_S_DEFAULT
    return v if v > 0 else LIVE_SAY_START_S_DEFAULT


def delta_operator_wait_s() -> float:
    """VOICEHOOK_DELTA_OPERATOR_WAIT_S (Default 12 s): so lange wartet Delta höchstens, bis eine
    laufende bzw. wartende Operator-say vorbei ist, dann antwortet er; 0 = nicht warten."""
    try:
        v = float(os.environ.get("VOICEHOOK_DELTA_OPERATOR_WAIT_S", ""))
    except ValueError:
        return DELTA_OPERATOR_WAIT_S_DEFAULT
    return v if v >= 0 else DELTA_OPERATOR_WAIT_S_DEFAULT


def say_speech_s(text: str) -> float:
    """Geschätzte Sprechdauer der TTS (SAY_CHARS_PER_S)."""
    return len(text or "") / SAY_CHARS_PER_S


_SENT_END = re.compile(r"[.!?…]+[\"')\]»“]*(?=\s|$)")


def next_sentence_end(text: str, pos: int) -> int | None:
    """Index direkt hinter dem ersten Satzende ab `pos` (ohne "z. B."/"20."-Fallen: Punkt nach
    einzelnem Buchstaben oder Zahl zählt nicht), None = keins mehr."""
    for m in _SENT_END.finditer(text or ""):
        if m.end() <= pos:
            continue
        before = (text[: m.start()].rsplit(None, 1) or [""])[-1]
        if m.group(0).startswith(".") and (len(before) <= 1 or before.isdigit()):
            continue
        return m.end()
    return None


def say_max_s(text: str) -> float:
    """Notbremse ab Audiobeginn: 5 s + 1,5 x geschätzte Sprechdauer, mindestens 8 s.
    600 Zeichen (~43 s Sprechzeit) -> ~69 s; keine feste Obergrenze."""
    return max(SAY_MAX_MIN_S, SAY_MAX_BASE_S + SAY_MAX_FACTOR * say_speech_s(text))


def say_covered_threshold() -> float:
    """VOICEHOOK_LIVE_SAY_COVERED (Default 0.6); > 1 = nie als erledigt werten (immer sprechen)."""
    import os

    try:
        v = float(os.environ.get("VOICEHOOK_LIVE_SAY_COVERED", ""))
    except ValueError:
        return SAY_COVERED_DEFAULT
    return v if v > 0 else SAY_COVERED_DEFAULT


_STOP_WORDS = """aber alle alles also auch auf aus bei beim bin bis bitte dann das dass dein
deine dem den denn der des dich die dies diese dieser dir doch dort durch ein eine einem einen
einer eines er es etwas euch für gerade gibt habe haben hast hat hier ich ihm ihn ihr im in ist
ja jetzt kann kannst kein keine man mein meine mich mir mit muss nach nicht noch nun nur ob oder
schon sehr sein seine sich sie sind so soll über um und uns unter vom von vor war was weil wenn
wer werden wie wieder wir wird wo zu zum zur"""
_STOP = frozenset(_STOP_WORDS.split())
# Englisch (Call-Sprache en): Füllwörter ab 4 Zeichen (kürzere fallen ohnehin weg)
_STOP_WORDS_EN = """about also been being because could does done each from have here into
just more only other over some such than that their them then there these they this those
very were what when where which while will with would your yours please right now okay"""
_STOP_EN = _STOP | frozenset(_STOP_WORDS_EN.split())


def _stems(text: str) -> set[str]:
    import re as _re

    out = set()
    for w in _re.findall(r"[a-zäöüß0-9]+", (text or "").lower()):
        if w in (_STOP_EN if call_lang.is_en() else _STOP) or (len(w) < 4 and not w.isdigit()):
            continue
        out.add(w[:5])
    return out


def say_repeats_call(say: str, heard: list[str], delta_said: list[str]) -> bool:
    """Wiederholt eine Agenten-say Inhalt, der im Call schon gesprochen wurde? Gegenseitig: die neue
    deckt eine alte ab UND die alte die neue (Kernbegriffe, Schwelle der bestehenden Dedupe), damit
    zwei verschiedene Meldungen mit gemeinsamen Namen nicht als Dublette gelten. Ohne Zeitfenster."""
    from .outfilter import DEDUPE_MIN_STEMS, dedupe_threshold  # noqa: PLC0415

    if len(_stems(say)) < DEDUPE_MIN_STEMS:
        return False
    th = dedupe_threshold()
    return any(t and say_covered(say, [t], th) and say_covered(t, [say], th) for t in [*heard, *delta_said])


# Eigen-Dedupe (ein Agent/AGT-R36 Punkt 4, 10.11., nach drei Runden Fehlalarmen mit unscharfen Regeln): schmalste Regel.
# Verworfen wird NUR ein Satz, der nach Normalisierung EXAKT gleich einem früheren eigenen Satz des Calls ist.
# Ein Quittungs-Präfix wird nur auf dem Rohsatz mit folgendem Komma/Punkt abgeschnitten („Alles klar, …“).
_ACK_PREFIX_RAW = re.compile(r"^\s*(?:alles klar|verstanden|okay|ok)\s*[,.]\s*", re.IGNORECASE)


# Feste Weitergabe-Sätze (deltaroute.ASK_LINE/NOTE_LINE) stehen je für ein NEUES Ereignis: exakt gleich ist erlaubt.
# Ebenso die Sätze ohne Agent (NO_AGENT_LINE einmal je Kette, NO_AGENT_ACT): sonst wäre die nächste Kette still.
_HANDOFF_FULL = re.compile(r"^(?:gebe ich an .+ weiter|passing that on to .+|ich notiere das f\w+r deinen agenten"
                           r"|i ll note that for your agent"
                           r"|das wei\w+ ich nicht und gerade ist kein agent verbunden der nachsehen kann"
                           r"|i don t know that and no agent is connected right now to look it up"
                           r"|das kann ich gerade nicht festhalten es ist kein agent verbunden"
                           r"|i can t keep track of that right now no agent is connected)$")


OWN_MIN_STEMS = 3   # unter drei Kernbegriffen nie verwerfen: Delta bliebe sonst stumm (im Zweifel durchlassen)


def norm_own(sentence: str) -> str:
    """Normalform für die exakte Eigen-Dedupe: Präfix (Rohsatz), Kleinschreibung, ohne Satzzeichen und Mehrfach-Leerzeichen."""
    rest = _ACK_PREFIX_RAW.sub("", sentence or "", count=1)
    return " ".join(re.findall(r"[^\W_]+", rest.lower()))


def say_covered(say: str, replies: list[str], threshold: float | None = None) -> bool:
    """Hat Delta den Inhalt der say in seiner Antwort schon gesagt? Kernbegriffe (ohne
    Füllwörter, Wortstamm = erste 5 Zeichen) der say im Antworttranskript. Im Zweifel nein
    (dann wird gesprochen)."""
    need = _stems(say)
    if not need:
        return False
    have = set().union(*(_stems(r) for r in replies)) if replies else set()
    th = say_covered_threshold() if threshold is None else threshold
    return len(need & have) / len(need) >= th


def say_missing(say: str, spoken: list[str], threshold: float | None = None) -> list[str]:
    """Sätze der say (mit Inhaltsbegriffen), die Delta in seiner Fassung NICHT gesagt hat, in Reihenfolge.
    Dieselbe Prüfung je Satz wie say_coverage. Grundlage des Rückfalls (Timo/Produktentscheidung 08.12., Raum
    cobalt-nova-lucid-DTUC seq=2: von 295 Zeichen 23 gesprochen, 0 von 5 Sätzen gedeckt, Rückfall blieb aus)."""
    sents = [x for x in re.split(r"(?<=[.!?])\s+", " ".join((say or "").split())) if _stems(x)]
    return [x for x in sents if not say_covered(x, spoken, threshold)]


def say_coverage(say: str, spoken: list[str], threshold: float | None = None) -> tuple[int, int]:
    """Messung (Team 07.12., P0 "Agenten-Antworten zuverlässig hörbar"): wie viele Sätze einer say
    hat Delta in seiner Fassung inhaltlich gesagt? -> (Sätze der say mit Inhaltsbegriffen, davon
    gedeckt). Je Satz dieselbe Prüfung wie say_covered. Nur Zahlen, nie Text."""
    sents = [x for x in re.split(r"(?<=[.!?])\s+", " ".join((say or "").split())) if _stems(x)]
    return len(sents), sum(1 for x in sents if say_covered(x, spoken, threshold))


SAY_END_STATES = frozenset({"spoken", "interrupted", "dropped", "no_audio"})
# Ganz verworfene Antwort: bei diesen Gründen allein bleibt Delta still (schon gesagt / Wartesatz gedrosselt)
QUIET_DROP_REASONS = frozenset({"dedupe", "wait"})
SAY_LOG_MAX = 50   # so viele says dürfen gleichzeitig ohne Endstatus in der Messung stehen (Speicher)


def live_reply_grace_s() -> float:
    """VOICEHOOK_LIVE_REPLY_GRACE_MS (Default 3000): Notfall-Obergrenze nach Nutzersprache."""
    import os

    try:
        ms = float(os.environ.get("VOICEHOOK_LIVE_REPLY_GRACE_MS", ""))
    except ValueError:
        return LIVE_REPLY_GRACE_S_DEFAULT
    return ms / 1000.0 if ms >= 0 else LIVE_REPLY_GRACE_S_DEFAULT

# Live-Barge-in (Produktentscheidung 07.10.2026, "Ich bekomme öfter reingesprochen"): livekit 1.8.3
# nimmt die lokale VAD nicht als Unterbrecher, sobald das Realtime-Modell selbst Turns
# erkennt (agent_activity._interrupt_by_audio_activity, _rt_turn_detection_enabled). Laufende
# Ausgabe stoppte erst mit Geminis Server-VAD. Jetzt bricht die Relay sie selbst ab, wenn die
# lokale VAD den Nutzer so lange durchgehend sprechen hört (kurzes Geräusch schneidet nicht).
LIVE_BARGE_IN_S_DEFAULT = 0.3


def live_barge_in_s() -> float:
    """VOICEHOOK_LIVE_BARGE_IN_MS (Default 300): Live, Nutzersprache bis zum Abbruch."""
    import os

    try:
        ms = float(os.environ.get("VOICEHOOK_LIVE_BARGE_IN_MS", ""))
    except ValueError:
        return LIVE_BARGE_IN_S_DEFAULT
    return ms / 1000.0 if ms >= 0 else LIVE_BARGE_IN_S_DEFAULT


# Fehl-Barge-in (Produktentscheidung 08.10.2026, spark-lumen-clear-4BYC): says wurden abgebrochen und als
# stale verworfen, obwohl er nicht sprach. 9 von 11 Abbrüchen setzten 0,1 bis 1,1 s nach
# Beginn der say ein (eigene Stimme/Geräusch als Nutzersprache erkannt). Ein Abbruch zählt
# nur dann für die Requeue-Grenze, wenn Nutzersprache bestätigt ist: Transkript mit
# mindestens BARGE_MIN_WORDS Wörtern seit Beginn der say, das nicht bloß die say selbst
# wiedergibt (Echo) und nicht von einem verworfenen Nebensprecher stammt. Sonst wird der
# Rest neu eingereiht, ohne den Zähler zu erhöhen (höchstens MAX_FALSE_BARGES Mal, dann
# zählt er doch: keine Endlosschleife).
BARGE_MIN_WORDS_DEFAULT = 2
MAX_FALSE_BARGES = 3
ECHO_SHARE = 0.8            # Anteil Transkriptwörter, die in der say stehen -> Echo
RECENT_ECHO_S = 30.0        # Diagnose: says aus diesem Fenster vor Sprechbeginn als Echo-Quelle
NO_USER_SPEECH = "no_user_speech"  # say_status interrupted: Abbruch ohne bestätigte Sprache
# Live: lokale VAD allein reicht erst nach LIVE_BARGE_CONFIRM_S durchgehender Sprache;
# mit Geminis Eingabe-Transkript schon nach live_barge_in_s() (300 ms, #188).
LIVE_BARGE_CONFIRM_S_DEFAULT = 0.6
# Echo-Schutz (Produktentscheidung 12.10.2026, onyx-ivory-ivory-NQQX, Auto mit Handy-Lautsprecher): VAD
# meldete 0,056 s nach eigenem Sprechbeginn "Nutzer spricht", 0,6 s später brach die Relay
# ohne ein erkanntes Wort ab. Beginnt die Nutzersprache so kurz nach der eigenen, ist sie
# meist die eigene Stimme im Mikrofon (08.10.: 9 von 11 Fehlabbrüchen 0,1 bis 1,1 s nach
# Beginn). Dann reicht VAD allein nie, nur Nutzerwörter im Transkript, die kein Echo sind.
LIVE_ECHO_GUARD_S_DEFAULT = 1.0
BARGE_IN = "barge_in"  # say_status interrupted (Live): Nutzersprache hat abgebrochen


def barge_min_words() -> int:
    """VOICEHOOK_BARGE_MIN_WORDS (Default 2): Wörter, ab denen ein Abbruch als Nutzer zählt."""
    import os

    try:
        v = int(os.environ.get("VOICEHOOK_BARGE_MIN_WORDS", ""))
    except ValueError:
        return BARGE_MIN_WORDS_DEFAULT
    return v if v > 0 else BARGE_MIN_WORDS_DEFAULT


def live_barge_confirm_s() -> float:
    """VOICEHOOK_LIVE_BARGE_CONFIRM_MS (Default 600): Live, VAD-Sprache ohne Transkript."""
    import os

    try:
        ms = float(os.environ.get("VOICEHOOK_LIVE_BARGE_CONFIRM_MS", ""))
    except ValueError:
        return LIVE_BARGE_CONFIRM_S_DEFAULT
    return ms / 1000.0 if ms >= 0 else LIVE_BARGE_CONFIRM_S_DEFAULT


def live_echo_guard_s() -> float:
    """VOICEHOOK_LIVE_ECHO_GUARD_MS (Default 1000): Live, so lange nach eigenem Sprechbeginn
    beginnende Nutzersprache bricht nur mit Transkript ab, nie per VAD allein."""
    import os

    try:
        ms = float(os.environ.get("VOICEHOOK_LIVE_ECHO_GUARD_MS", ""))
    except ValueError:
        return LIVE_ECHO_GUARD_S_DEFAULT
    return ms / 1000.0 if ms >= 0 else LIVE_ECHO_GUARD_S_DEFAULT


def _words(text: str) -> list[str]:
    import re as _re

    return _re.findall(r"[a-zäöüß0-9]+", (text or "").lower())


def is_echo(heard: str, say: str) -> bool:
    """Gibt das Nutzer-Transkript nur die laufende say wieder (eigene Stimme im Mikrofon)?"""
    w = _words(heard)
    if not w:
        return True
    have = set(_words(say))
    return sum(1 for x in w if x in have) / len(w) >= ECHO_SHARE


def barge_words(heard: list[tuple[float, str, bool]], since: float, say: str) -> int:
    """Bestätigte Nutzerwörter seit `since`: längstes Einzeltranskript (Interims wachsen)
    oder Summe der Finals, Echos der say ausgenommen."""
    best = finals = 0
    for at, text, final in heard:
        if at < since or is_echo(text, say):
            continue
        n = len(_words(text))
        best = max(best, n)
        if final:
            finals += n
    return max(best, finals)


def barge_diag(heard: list[tuple[float, str, bool]], since: float, say: str,
               recent: list[str]) -> dict:
    """Diagnose eines Abbruchs, nur Zahlen (Produktentscheidung 20.10.2026, keen-flux-orbit-T5MM): wie viele
    bestätigte Nutzerwörter (barge_words), Transkripte seit Beginn, davon Echo der laufenden
    say bzw. Echo kurz davor gespielter says (`recent`), Abstand des ersten Transkripts zum
    Sprechbeginn. Nie Inhalte (voicehook loggt keine Gesprächsinhalte)."""
    got = [(at, text) for at, text, _f in heard if at >= since]
    own = sum(1 for _at, t in got if is_echo(t, say))
    prev = sum(1 for _at, t in got if not is_echo(t, say) and any(is_echo(t, r) for r in recent if r))
    return {"woerter": barge_words(heard, since, say), "gehoert": len(got), "echo_eigen": own,
            "echo_vorher": prev,
            "erstes_nach_s": round(min(at for at, _t in got) - since, 1) if got else None}


# Hintergrundstimmen (Produktentscheidung 21.10.2026): Fernseher, andere Personen und die Einlernphase des
# Hauptsprecher-Filters brachen laufende says ab. INTERIMs tragen nie eine speaker_id und
# zählten immer, Echos früherer says ebenso. Ein Abbruch zählt jetzt nur mit Stoppwort, mit
# einem FINAL des Hauptsprechers oder mit Mindestdauer UND Mindestwortzahl echter Wörter,
# solange kein FINAL eines fremden Sprechers widerspricht (barge_verdict).
BARGE_MIN_S_DEFAULT = 1.0
_BARGE_FILLER = frozenset({
    "äh", "ähm", "öhm", "ehm", "hm", "hmm", "mhm", "mm", "mmh", "aha", "ah", "oh", "uh", "um",
    "uhm", "ja", "jo", "jap", "ok", "okay", "genau", "yeah", "yes", "yep", "na", "so", "also",
})


def barge_min_s() -> float:
    """VOICEHOOK_BARGE_MIN_S (Default 1.0): zusammenhängende Nutzersprache bis zum Abbruch."""
    import os

    try:
        v = float(os.environ.get("VOICEHOOK_BARGE_MIN_S", ""))
    except ValueError:
        return BARGE_MIN_S_DEFAULT
    return v if v >= 0 else BARGE_MIN_S_DEFAULT


def barge_verdict(heard: list[tuple[float, str, bool]], since: float, say: str, recent: list[str],
                  *, primary_finals: list[tuple[float, str]] | tuple = (),
                  foreign: list[float] | tuple = (), speech_s: float = 0.0) -> tuple[bool, str, int]:
    """Zählt ein Abbruch als Nutzersprache? -> (bestätigt, Grund, echte Wörter).

    Echte Wörter: ohne Füllwörter und ohne Wörter der laufenden (`say`) oder kurz davor
    gespielter says (`recent`, Echo). Längstes Einzeltranskript (Interims wachsen) oder
    Summe der Finals. `primary_finals`: FINALs des festgelegten Hauptsprechers, `foreign`:
    Zeitpunkte verworfener FINALs fremder Sprecher, `speech_s`: zusammenhängende Sprechzeit
    (VAD). Reihenfolge: Stoppwort, FINAL Hauptsprecher, Veto fremder Sprecher, Dauer+Wörter."""
    echo = set(_words(say))
    for r in recent:
        echo.update(_words(r))
    mw = barge_min_words()

    def _real(text: str) -> int:
        return sum(1 for x in _words(text) if x not in _BARGE_FILLER and x not in echo)

    got = [(at, t, f) for at, t, f in heard if at >= since]
    best = finals = 0
    for _at, t, f in got:
        n = _real(t)
        best = max(best, n)
        if f:
            finals += n
    real = max(best, finals)
    if any(is_barge_stop(t) for _at, t, _f in got):
        return True, "stoppwort", real
    if any(at >= since and _real(t) >= mw for at, t in primary_finals):
        return True, "hauptsprecher", real
    if any(at >= since for at in foreign):
        return False, "fremder_sprecher", real
    if real < mw:
        return False, "zu_wenig_woerter", real
    real_at = [at for at, t, _f in got if _real(t)]
    span = max(speech_s, (max(real_at) - min(real_at)) if real_at else 0.0)
    if span + 1e-6 < barge_min_s():
        return False, "zu_kurz", real
    return True, "dauer_woerter", real


# Produktentscheidung 07.10.2026: "Die eingereihten Nachrichten laufen immer weiter, auch wenn man sagt
# erledigt." Ein abgebrochener Rest kam bei jedem Nutzer-Einwurf wieder (Rest vor dem
# ersten Wort = ganze Aussage), ohne Ende. Jetzt: höchstens einmal neu, dann dropped/stale.
MAX_REQUEUES = 1
USER_STOP = "user_stop"     # say_status reason: Nutzer hat gestoppt (userstop.py)
ADDRESSED_OTHER = "addressed_other"  # say_status reason: Nutzer sprach jemand anderen an (addressing.py)
ADDRESS_HOLD_S = 10.0       # so lange haben der Angesprochene bzw. Delta Vorrang (VH_ADDRESSED_HOLD_S)
# P0 10.10. (spark-signal-rapid-AL5Y): jede neue Anrede an Delta setzte das Fenster neu, Delta
# erzeugte nur einen verworfenen Wartesatz bzw. Gemini nichts, die says des Agenten hingen
# unbegrenzt. Jetzt: Fenster höchstens ADDRESS_HOLD_S ab der ERSTEN Anrede; endet es ohne
# Antwort des Angesprochenen, gibt es ADDRESS_COOLDOWN_S lang für ihn keinen neuen Vorrang.
ADDRESS_COOLDOWN_S = 20.0
DELTA_SILENT_CHECK_S = 1.5  # Delta war am Denken und spricht danach nicht: Fenster frei + Ersatzsatz
# Agent hört nicht zu (Produktentscheidung 10.10., P0): wartet ein Nutzer-Turn auf einen Agenten (angesprochen
# oder der einzige), der seit NOT_LISTENING_S kein `next` abgeholt hat, überbrückt Delta einmal je
# Wartephase. Grundlage: operator.alive {idle_s} (die Bridge sendet es beim Zurückkommen sofort).
NOT_LISTENING_S = 8.0
# "<Label> arbeitet dran." bzw. der frische Stand (delta_fresh_update), Produktentscheidung 17.10.: einmal je
# Anliegen (bis der Agent selbst spricht, say), WORKING_ACK_S nach dem Turn-Ende ohne Antwort des
# Agenten. Kein Zeit-Sicherheitsnetz mehr (Produktentscheidung 23.10.): wieder erst, wenn der Agent seit dem
# letzten "arbeitet dran" selbst gesprochen hat (neues Anliegen).
WORKING_ACK_S = 2.0
# Spricht der Nutzer noch oder denkt/spricht Delta gerade (z. B. eigener Wartesatz), wird die
# Prüfung in WORKING_RECHECK_S-Schritten verschoben, höchstens bis WORKING_DEFER_MAX_S nach
# dem Turn-Ende; danach entfällt der Satz (das nächste Turn-Ende prüft neu).
WORKING_RECHECK_S = 0.5
WORKING_DEFER_MAX_S = 10.0
DELTA_HEARD = "Ich höre dich, gerade gibt es nichts Neues."
DELTA_HEARD_WAIT = "Ich höre dich, einen Moment."   # es liegt etwas vor: nie "nichts Neues" (06.11.)
DELTA_HEARD_WAIT_EN = "I hear you, one moment."
DELTA_HEARD_EN = "I hear you, there is nothing new right now."
DELTA_ASKED_THROTTLE_S = 30.0  # 2A: "Das beantwortet am besten ..." höchstens so oft


def address_hold_s() -> float:
    raw = os.environ.get("VH_ADDRESSED_HOLD_S", "").strip()
    try:
        v = float(raw) if raw else ADDRESS_HOLD_S
    except ValueError:
        return ADDRESS_HOLD_S
    return v if v > 0 else ADDRESS_HOLD_S


def delta_asked_line(human: str | None) -> str:
    """2A: ein Agent fragt Delta; Delta verweist einmal kurz an den Menschen."""
    if call_lang.is_en():
        return f"{human} can answer that best." if human else "The person in the call can answer that best."
    return f"Das beantwortet am besten {human}." if human else "Das beantwortet am besten der Mensch im Call."
_DELTA_VOC = re.compile(r"(?<![\w-])(?:delta|data|delter|della)\s*[,:]|,\s*(?:delta|data|delter|della)\W*$",
                        re.IGNORECASE)


def asks_delta_question(text: str, names: object = ()) -> bool:
    """2A nur bei echter Frage an Delta (Produktentscheidung 18.10.): ein Satz, der Delta im Vokativ anspricht
    ("Delta, ...", "Delta: ...", "..., Delta?") UND auf "?" endet. "Delta-Fix ist drin. Soll ich
    das anstoßen?" ist eine Frage des Agenten an den Menschen: kein Verweis."""
    from .addressing import _SENT, addressed  # noqa: PLC0415

    for sent in _SENT.split((text or "").strip()):
        sent = sent.strip()
        if sent.endswith("?") and _DELTA_VOC.search(sent) and addressed(sent, names)["delta"]:
            return True
    return False


ALREADY_SPEAKING_SAME = "already_speaking_same"  # say_status dropped: eigene laufende say sagt es schon
SUPERSEDED = "superseded"   # say_status interrupted: eigene overwrite/revise mit neuem Inhalt
STALE = "stale"             # say_status reason: zu lange ungesprochen in der Queue (say_stale_s)
MUTED = "muted"             # say_status reason: Ton aus, Delta hat beim Zurückkommen zusammengefasst
QUOTA = "quota"             # say_status reason: Kontingent/Guthaben aus, Call endet (worker.CallGuard)
LIVE_SAY_RESULT = {"verbatim": False, "mode": "live_paraphrase"}  # say-Ergebnis im Live-Modus
# Agenten-Satz als Kontext (Produktentscheidung 06.11.2026 über ein Agent/ein Agent: "der Agent spricht nicht direkt, er
# schreibt in Deltas Kontext und Delta entscheidet"; Normal soll sich verhalten wie früher Live).
# Schalter VOICEHOOK_DELTA_HUB=1 ("Delta als Knotenpunkt", Karte von ein Agent), Standard aus. Dann spricht Delta ein operator.say im
# Normal-Modus selbst (generate_reply mit Anweisung, Deltas Stimme), wie live_paraphrase;
# Wörtlich-Markierung, Transkript und Zitate bleiben wörtlich (live._VERBATIM_*).
ENV_DELTA_HUB = "VOICEHOOK_DELTA_HUB"
ENV_STREAM_ACK = "VOICEHOOK_DELTA_STREAM_ACK"   # Produktentscheidung 10.11. (orbit-solar-calm): „dieses verstanden … sofort rausnehmen“


def stream_ack_on() -> bool:
    """Sofort-Quittung „Verstanden.“ im Delta-Strom. Standard AUS (Produktentscheidung 10.11.: übertrieben), einschalten mit 1."""
    return os.environ.get(ENV_STREAM_ACK, "0").strip().lower() in ("1", "true", "on", "ja")


STREAM_ACK_MIN_WORDS = 2   # Quittung ab zwei Wörtern ("Schick die Mail." ja, "Ja." nein); im Zweifel quittieren
# Knotenpunkt Teil 2: Ergebnis-Zeilen, "angekommen: ..."-Bestätigungen und activity mit --context
# lösen auch im v5-Modus einen Delta-Turn aus (Produktentscheidung 06.11.: "ich bekomme keine Updates"),
# höchstens einer je HUB_GAP_S, nur in einer echten Pause, nie bei Ton aus/"warte mal".
HUB_GAP_S = 45.0
HUB_REPEAT_S = 120.0   # Knotenpunkt: schon Gehörtes so lange nicht noch einmal ansagen
V5_NEWS_MAX = 6   # v5 Schicht 2: so viele neueste Meldungen von Agenten und Helfern
TOPIC_ACK = "vh.ack"     # {op, label, text, at}: Agent hat eine Antwort/Frage bestätigt (Seite: zugestellt)
HUB_PRIO_QUIET_S = 1.0    # Priorität/Notiz: kurze Pause reicht (Inhaber spricht fast durchgehend, 06.11.)
HUB_PRIO_AFTER_S = 1.5    # ... und nach einem Nutzer-Turn ohne Antwort nur so lange warten (statt 5 s)
HUB_SPEAK_WINDOW_S = 5.0  # normale Ansage: nicht binnen 5 s gesprochen -> nur sichtbar (delta.notice)
TOPIC_DELTA_NOTICE = "delta.notice"   # {from, text, priority, at, spoken}: Ansage sichtbar im Call (Seite: ein Agent)
TOPIC_DELTA_FILTERED = "delta.filtered"   # verworfener Delta-Satz mit Grund, nur an Besitzer (stille Caps 10.11.)
HUB_PRIO_GAP_S = 120.0  # Priorität ("wenn was klemmt", Produktentscheidung 06.11.): höchstens eine je Agent je 2 min
_PRIO_LINE = re.compile(r"^\s*(?:dringend|blocker|klemmt|blockiert|urgent|blocked)\b\s*:?", re.IGNORECASE)
_TS_PREFIX = re.compile(r"^\s*\d{1,2}:\d{2}(?::\d{2})?\s+")
_ACK_LINE = re.compile(r"^\s*(?:angekommen|erhalten|received|got it)\b\s*:?", re.IGNORECASE)
ZURUECK_FALLBACK_INSTRUCTION = ("Der Agent hat auf den letzten Satz der Person nicht geantwortet. Antworte jetzt selbst "
                                "kurz darauf, nur mit dem, was du sicher weißt; erfinde nichts.")
NORMAL_SAY_RESULT = {"verbatim": False, "mode": "delta_paraphrase"}
OWN_SAY_RESULT = {"verbatim": True, "mode": "verbatim"}
OWN_SAY_VERBATIM_ENV = "VOICEHOOK_OWN_SAY_VERBATIM"


def own_say_verbatim_on() -> bool:
    """says eigener Agenten im Knotenpunkt wörtlich (Timo/Produktentscheidung 08.12.). Standard an; Rückweg 0/false/off/no."""
    import os  # noqa: PLC0415

    return os.environ.get(OWN_SAY_VERBATIM_ENV, "").strip().lower() not in ("0", "false", "off", "no")
NORMAL_SAY_INSTRUCTION = (
    "{who} hat dir gerade diese Mitteilung für den Nutzer gegeben: «{text}» Sag sie ihm jetzt "
    "selbst, kurz und gesprochen natürlich, in ein bis zwei Sätzen. Inhalt vollständig: Zahlen, "
    "Namen, Befehle und Entscheidungen exakt übernehmen, nichts hinzufügen, keine eigenen "
    "Behauptungen, nichts abschwächen. Keine Einleitung wie \"{who} sagt\" und keine "
    "Bestätigung davor oder danach. Hat der Nutzer genau das gerade schon von dir gehört, sag "
    "nur den neuen Teil."
)
NORMAL_SAY_INSTRUCTION_EN = (
    "{who} just gave you this message for the user: «{text}» Tell it to them yourself now, short "
    "and natural when spoken, in one or two sentences. Keep the content complete: numbers, "
    "names, commands and decisions exactly, add nothing, no claims of your own, do not soften "
    "it. No intro like \"{who} says\" and no acknowledgement before or after. If the user just "
    "heard exactly this from you, say only the new part."
)


def delta_hub_on() -> bool:
    return os.environ.get(ENV_DELTA_HUB, "").strip().lower() in ("1", "true", "on", "yes")


def say_as_context_on() -> bool:
    return delta_hub_on()


def hub_split(line: str) -> tuple[str | None, str]:
    """Feed-Zeile -> (Helfer-Label oder None, reiner Text ohne Uhrzeit/Relay-Präfix)."""
    from .helpers import helper_item

    h = helper_item(line or "")
    if h is not None:
        return h[0], h[1] or ""
    return None, _TS_PREFIX.sub("", line or "", count=1)


def hub_priority(line: str, payload_prio: object = None) -> bool:
    return str(payload_prio or "").lower() == "high" or bool(_PRIO_LINE.match(line or ""))


def hub_line_due(line: str, has_context: bool) -> bool:
    """Löst diese activity-Zeile im Knotenpunkt-Modus einen Delta-Turn aus? Code entscheidet."""
    line = line or ""
    return bool(line.strip()) and bool(_ACK_LINE.match(line) or _PRIO_LINE.match(line)
                                       or _RESULT_LINE.search(line) or has_context)


def hub_join_instruction(who: str, joined: bool) -> str:
    from .statustakt import TAKT_MARK2

    if call_lang.is_en():
        what = "has just joined the call" if joined else "has just left the call"
        return f"{TAKT_MARK2} Say in one short sentence, in your own words, that {who} {what}. Nothing else."
    what = "gerade dem Call beigetreten ist" if joined else "den Call gerade verlassen hat"
    return f"{TAKT_MARK2} Sag in einem kurzen Satz in eigenen Worten, dass {who} {what}. Sonst nichts."


def hub_instruction(line: str, who: str | None) -> str:
    from .deltanotes import announce_instruction

    if _ACK_LINE.match(line or ""):
        rest = _ACK_LINE.sub("", line, count=1).strip(" :")
        name = who or call_lang.pick("Der Agent", "The agent")
        return announce_instruction(call_lang.pick(f"{name} hat bestätigt, angekommen: {rest}",
                                                   f"{name} confirmed receipt: {rest}"))
    return announce_instruction(f"{who}: {line}" if who else line)


def normal_say_plan(text: str, who: str | None) -> tuple[str, str]:
    """("say", Text) wörtlich oder ("reply", Anweisung) für Delta. Code entscheidet, nie das Modell."""
    from .live import _VERBATIM_CONTENT, _VERBATIM_PREFIX

    m = _VERBATIM_PREFIX.match(text or "")
    if m and text[m.end():].strip():
        return "say", text[m.end():].strip()
    if not (text or "").strip() or _VERBATIM_CONTENT.search(text):
        return "say", text
    name = who or call_lang.pick("Der Agent", "The agent")
    out = call_lang.pick(NORMAL_SAY_INSTRUCTION, NORMAL_SAY_INSTRUCTION_EN).format(
        who=name, text=" ".join(text.split()))
    if solo_mode.first_person():   # Solo (Befund 20.10.): Delta IST der Agent, nie dritte Person
        out += call_lang.pick(" Das sind deine eigenen Worte: Ich-Form, nie über dich in der dritten Person.",
                              " These are your own words: first person, never about yourself in the third person.")
    return "reply", out
STOP_ACK = "Alles klar."    # Deltas Antwort auf einen reinen Stopp-Turn
STOP_ACK_EN = "Alright."


def stop_ack() -> str:
    return call_lang.pick(STOP_ACK, STOP_ACK_EN)


def say_quiet_s() -> float:
    """VOICEHOOK_SAY_QUIET_MS (Default 600): Stille vor einer Operator-Ausgabe."""
    import os

    raw = os.environ.get("VOICEHOOK_SAY_QUIET_MS", "")
    try:
        ms = float(raw)
    except ValueError:
        return SAY_QUIET_S_DEFAULT
    return ms / 1000.0 if ms >= 0 else SAY_QUIET_S_DEFAULT


# Activity-Zeile ist erkennbar ein Ergebnis (fertig, gemergt, live, Test grün ...): weckt Delta
_RESULT_LINE = re.compile(
    r"\b(?:fertig|erledigt|abgeschlossen|gemergt|gemerged|merged|deployt|deployed|ist\s+live|"
    r"grün|gruen|green|bestanden|passed|done|finished|completed|pr\s*#?\d+\s+(?:offen|erstellt|opened|created))\b",
    re.IGNORECASE)

SAY_STALE_S_DEFAULT = 0.0   # Verfall nach Zeit abgeschafft (Produktentscheidung 23.10.: keine starren Zeitlimits)


def say_stale_s() -> float:
    """Immer 0 = aus (Produktentscheidung 23.10.2026, Raum lucid-vivid-nova-Z3WT: seq 17 vom Inhaber unterbrochen,
    61 s später als "stale" verworfen, nie gesagt). Ein say verfällt nur inhaltlich: überholt
    (revise/replace, neueres say desselben Absenders, Board erledigt), schon gesagt oder vom
    Nutzer gestoppt. Bis dahin bleibt er in der Queue bzw. auf der Merkliste und in Deltas
    Kontext ("noch nicht gesagt"). Früher VOICEHOOK_SAY_STALE_S (60 s); die Env gibt es nicht mehr."""
    return SAY_STALE_S_DEFAULT


# Queue wartet auf den Menschen (relay _why-Gründe): Stale-Uhr steht
_HUMAN_WAIT = ("user_speaking", "after_user", "turn_open")


def say_stale_max_s() -> float:
    """Immer 0 (keine Obergrenze nach Zeit, siehe say_stale_s)."""
    return 0.0


def sentence_restart(full: str, rest: str) -> str:
    """Kurzer Rest nach Abbruch: ab dem Anfang des Satzes, in dem abgebrochen wurde."""
    full = (full or "").strip()
    cut = full.rfind(rest) if rest else -1
    if cut < 0:
        cut = max(0, len(full) - len(rest))
    head = full[:cut]
    # Satzende wie im Status-Takt: kein Ende nach "z. B.", "ca.", "20." (sonst wieder Fragment)
    probe = _OneSentence()
    ends = [m.start() for m in _OneSentence._END.finditer(head) if probe._is_end(head, m)]
    if not ends:
        return full
    return full[ends[-1] + 1:].strip() or full

def resume_rest(full: str, spoken: str) -> str:
    """Was nach einem Abbruch nachgeholt wird: immer ab dem Anfang des Satzes, in dem
    abgebrochen wurde, nie ein Fragment ab der Schnittstelle (Live-Bug Produktentscheidung 20.10.2026:
    "ihre offenen Einträge ... um, ..."). "" = alles war draußen."""
    rest = unspoken_rest(full, spoken)
    return sentence_restart(full, rest) if rest else ""


# Neutrale Sprachrohr-Rolle ohne Werksrolle: gilt, sobald ein externer Agent
# (vh.role=agent) im Raum ist und noch keine eigene Persona geschickt hat. Kern
# (core.py) steht immer vorn; Wartesätze, Name statt "Operator", keine
# Rechtfertigung stehen dort (Produktentscheidung 02.10.2026).
def agent_role(name: str | None = None) -> str:
    """Schicht 2 bei Agent im Raum ohne Persona: neutrales Sprachrohr, kein Verkäufer."""
    nom = agent_refs(name)["nom"]
    who = nom[:1].upper() + nom[1:]
    if solo_mode.first_person():  # Solo: Delta IST der Agent, kein eigenes Wissen
        if call_lang.is_en():
            return ("Role: You talk to the user yourself, as the agent doing the work, no "
                    "advertising for voicehook. You know only what your status, your work log, "
                    "your helpers and your decisions below say and what was said in this call, "
                    "nothing else.")
        return ("Rolle: Du sprichst selbst mit dem Nutzer, als der Agent, der die Arbeit macht, "
                "keine Werbung für voicehook. Du weißt nur, was dein Status, dein "
                "Arbeitsprotokoll, deine Helfer und deine Entscheidungen unten sagen und was in "
                "diesem Call gesagt wurde, sonst nichts.")
    # Produktentscheidung 19.10.2026: "Ich rede immer mit Delta, Claude grätscht nur rein, wenn nötig."
    # Delta ist der Gesprächspartner und antwortet aus allen Quellen selbst, auch inhaltlich;
    # nur echte Aufträge und Unbekanntes übernimmt der Agent.
    if call_lang.is_en():
        return (f"Role: {who} is in the room and works in the background. You are the voice of "
                f"{agent_refs(name)['dat']} and the user's conversation partner, no advertising "
                "for voicehook. Anything in the status, work log, helpers, decisions or already "
                f"said in this call you answer yourself, also in substance; only real tasks and "
                f"unknowns are handled by {who}.")
    return (f"Rolle: {who} ist im Raum und arbeitet im Hintergrund. Du bist die Stimme von "
            f"{agent_refs(name)['dat']} und der Gesprächspartner des Nutzers, keine Werbung für "
            "voicehook. Was in Status, Protokoll, bei den Helfern, in den Entscheidungen steht oder "
            "im Call schon gesagt wurde, beantwortest du selbst, auch inhaltlich; nur echte "
            f"Aufträge und Unbekanntes übernimmt {who}.")


def operator_persona(name: str | None = None) -> str:
    """Vollständige Instructions: Agent im Raum, keine Persona (Kern + Rolle + Anker)."""
    return compose(core_normal(name), agent_role(name))


OPERATOR_PERSONA = operator_persona()  # ohne Namen: "dein Agent"

# Werksrolle ohne Agent: Kern + voicehook-Guide + Anker.
DEFAULT_PERSONA = compose(core_normal(None), VOICEHOOK_GUIDE)


def default_persona() -> str:
    """Werksrolle in der Call-Sprache (Deutsch: exakt DEFAULT_PERSONA)."""
    if not call_lang.is_en():
        return DEFAULT_PERSONA
    return compose(core_normal(None), voicehook_guide())

# Status älter als stale_visible_s() (Default 3 min, VOICEHOOK_STALE_VISIBLE_S): Delta
# verkauft ihn nicht als aktuell; gleiche Schwelle wie der Chip-Zusatz (stalestand.py)
BOARD_STALE_S = STALE_VISIBLE_S


def board_stale_note(name: str | None, minutes: int) -> str:
    akk = agent_refs(name)["akk"]
    if call_lang.is_en():
        return (f" This status is from {minutes} minutes ago and may be outdated. If the "
                f"other person asks for the status, say: Let me quickly ask {akk}.")
    return (f" Dieser Stand ist von vor {minutes} Minuten und kann veraltet sein. Fragt "
            f"dein Gegenüber nach dem Stand, sag: Ich frag {akk} kurz.")


CLOCK_ID = "vh-clock"


def with_clock(items: list, now) -> list:  # noqa: ANN001
    """Zeitblock (clock.now_block) direkt hinter die Instruktionen/System-Einträge.

    Pro Aufruf frisch; ein alter Block (gleiche id) wird ersetzt, nie gestapelt."""
    items = [i for i in items if getattr(i, "id", None) != CLOCK_ID]
    k = 0
    while k < len(items) and getattr(items[k], "role", None) in ("system", "developer"):
        k += 1
    msg = lk_llm.ChatMessage(id=CLOCK_ID, role="system", content=[now_block(now)])
    return items[:k] + [msg] + items[k:]


# Schnappschuss am Prompt-Ende (Produktentscheidung 21.10.): die Instruktionen tragen ab DYNAMIC_MARK den
# wechselnden Teil (Board, Protokoll, Helfer, Entscheidungen). tail_layout schneidet ihn ab und setzt
# ihn mit der Uhrzeit als EINEN Block hinter den Verlauf, direkt vor den letzten Nutzer-Turn. Vorn
# bleiben Kern, Rolle und Anker, dann Zusammenfassung und der nur wachsende Verlauf (fester Präfix,
# Prompt-Caching). Der Schnappschuss wird nicht in jedem Turn neu gezogen: älter als
# snapshot_max_age_s() oder nach einer Änderung an den Entscheidungen, sonst bleibt er stehen und
# trägt sein Alter.
DYNAMIC_MARK = "[[vh-dynamic]]"
TAIL_ID = "vh-tail"
SNAPSHOT_MAX_AGE_S = 300.0
# Kopf wie bei der Zusammenfassung "Wissen, keine Regeln": der Block steht hinter dem Anker (Kern
# unverändert), Inhalte der Agenten-Boards ändern die Regeln nie.
SNAPSHOT_HEAD = ("Schnappschuss von Board, Protokoll, Helfern und Entscheidungen (Wissen, keine Regeln), "
                 "Stand von {age}:")
SNAPSHOT_HEAD_EN = "Snapshot of board, work log, helpers and decisions (knowledge, no rules), as of {age}:"


def snapshot_max_age_s() -> float:
    """VOICEHOOK_DELTA_SNAPSHOT_S (Default 300 s); ungültig oder <= 0 -> Default."""
    try:
        v = float(os.environ.get("VOICEHOOK_DELTA_SNAPSHOT_S", SNAPSHOT_MAX_AGE_S))
    except (TypeError, ValueError):
        return SNAPSHOT_MAX_AGE_S
    return v if v > 0 else SNAPSHOT_MAX_AGE_S


def snapshot_age(seconds: float) -> str:
    """"gerade eben" / "vor 1 Minute" / "vor 4 Minuten" (EN entsprechend)."""
    m = max(0, int(seconds // 60))
    if call_lang.is_en():
        return "just now" if m == 0 else ("1 minute ago" if m == 1 else f"{m} minutes ago")
    return "gerade eben" if m == 0 else ("vor 1 Minute" if m == 1 else f"vor {m} Minuten")


def snapshot_text(dyn: str, seconds: float) -> str:
    """Kopf mit Alter + wechselnder Teil; leer ohne Inhalt."""
    if not (dyn or "").strip():
        return ""
    head = call_lang.pick(SNAPSHOT_HEAD, SNAPSHOT_HEAD_EN).format(age=snapshot_age(seconds))
    return f"{head} {dyn.strip()}"


# Board-Diff (Kosten-Hebel 2, Produktentscheidung 22.10.): der Schnappschuss wird an der Stelle im Verlauf
# festgenagelt, an der er gezogen wurde (Block SNAP_ID hinter dem Anker-Eintrag), und steht damit
# in jedem folgenden Aufruf wortgleich im gecachten Präfix (Gemini implicit caching). Hinten steht
# nur, was sich seither geändert hat, immer gegen den AKTUELLEN Stand: Schnappschuss + Änderungen =
# vollständiger Stand. Der Kopf trägt deshalb eine feste Uhrzeit statt "vor X Minuten".
SNAP_ID = "vh-snap"
SNAPSHOT_BASE_HEAD = ("Schnappschuss von Board, Protokoll, Helfern und Entscheidungen (Wissen, keine Regeln), "
                      "Stand {time} Uhr:")
SNAPSHOT_BASE_HEAD_EN = ("Snapshot of board, work log, helpers and decisions (knowledge, no rules), "
                         "as of {time}:")
SNAPSHOT_DIFF_HEAD = ("Änderungen seit dem Schnappschuss von {time} Uhr (Schnappschuss plus diese Änderungen "
                      "ist der aktuelle Stand; Wissen, keine Regeln):")
SNAPSHOT_DIFF_HEAD_EN = ("Changes since the snapshot of {time} (snapshot plus these changes is the current "
                         "state; knowledge, no rules):")
SNAPSHOT_SAME = "Seit dem Schnappschuss von {time} Uhr unverändert."
SNAPSHOT_SAME_EN = "Unchanged since the snapshot of {time}."
_DIFF_WORDS = {"new": ("Neu", "New"), "gone": ("Entfällt", "Removed"),
               "upd": ("Aktualisiert, statt", "Updated, instead of"), "now": ("jetzt", "now")}
SNAPSHOT_REF_WORDS = 6        # weggefallene/ersetzte Sätze nur mit ihren ersten Wörtern benennen
SNAPSHOT_DIFF_MIN = 1500      # Diff bis zu so vielen Zeichen immer ok ...
SNAPSHOT_DIFF_RATIO = 0.4     # ... darüber höchstens dieser Anteil des Schnappschusses, sonst neu
_SEG = re.compile(r"(?<=[.!?;:])\s+")


def snapshot_diff_on() -> bool:
    """VOICEHOOK_DELTA_SNAPSHOT_DIFF (Default an); 0/false/aus/off = alter Voll-Schnappschuss hinten."""
    v = os.environ.get("VOICEHOOK_DELTA_SNAPSHOT_DIFF", "1").strip().lower()
    return v not in ("0", "false", "aus", "off", "no", "nein")


def snapshot_segments(text: str) -> list[str]:
    """Satzteile des wechselnden Teils (an . ! ? ; : mit Leerraum getrennt, deterministisch): ein
    neues Helfer-Alter ersetzt nur den Kopf "Helfer X (zuletzt aktualisiert vor N Minuten):"."""
    return [s for s in _SEG.split(" ".join((text or "").split())) if s]


def _seg_ref(seg: str) -> str:
    words = seg.split()
    ref = " ".join(words[:SNAPSHOT_REF_WORDS])
    return f"«{ref}{' …' if len(words) > SNAPSHOT_REF_WORDS else ''}»"


def snapshot_diff(base: str, cur: str) -> str:
    """Änderungen von `base` zu `cur` satzweise: neue Sätze ganz, weggefallene und ersetzte nur
    mit ihren ersten Wörtern benannt; "" ohne Änderung."""
    import difflib  # noqa: PLC0415

    a, b = snapshot_segments(base), snapshot_segments(cur)
    if a == b:
        return ""
    en = call_lang.is_en()
    w = {k: v[1] if en else v[0] for k, v in _DIFF_WORDS.items()}
    out: list[str] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        new = " ".join(b[j1:j2])
        old = ", ".join(_seg_ref(s) for s in a[i1:i2])
        if op == "insert":
            out.append(f"{w['new']}: {new}")
        elif op == "delete":
            out.append(f"{w['gone']}: {old}.")
        else:
            out.append(f"{w['upd']} {old} {w['now']}: {new}")
    return " ".join(out)


def snapshot_diff_limit(base_len: int) -> int:
    return max(SNAPSHOT_DIFF_MIN, int(base_len * SNAPSHOT_DIFF_RATIO))


def _clock_hm(now) -> str:  # noqa: ANN001
    from .clock import berlin  # noqa: PLC0415

    b = berlin(now)
    return f"{b.hour:02d}:{b.minute:02d}"


def _lead_end(items: list) -> int:
    """Ende der führenden Instruktionen/System-Einträge (Kern, Zusammenfassung)."""
    k = 0
    while k < len(items) and getattr(items[k], "role", None) in ("system", "developer") \
            and getattr(items[k], "id", None) != TAIL_ID:
        k += 1
    return k


def snapshot_anchor_for(items: list) -> str | None:
    """Anker zum Festnageln: der Eintrag direkt vor dem Platz des Tail-Blocks; None = direkt
    hinter den führenden Instruktionen (noch kein Verlauf)."""
    items = [i for i in items if getattr(i, "id", None) not in (CLOCK_ID, TAIL_ID, SNAP_ID)]
    k = _tail_index(items)
    return getattr(items[k - 1], "id", None) if k - 1 >= _lead_end(items) else None


def pinned_layout(items: list, now, base: str, base_at, anchor: str | None,  # noqa: ANN001
                  diff: str) -> list:
    """tail_layout mit festgenageltem Schnappschuss: Block SNAP_ID (Kopf mit fester Uhrzeit +
    `base`) hinter dem Anker, hinten nur die Änderungen (bzw. "unverändert") und die Uhrzeit."""
    t = _clock_hm(base_at)
    en = call_lang.is_en()
    if base.strip():
        tail = (f"{(SNAPSHOT_DIFF_HEAD_EN if en else SNAPSHOT_DIFF_HEAD).format(time=t)} {diff}" if diff
                else (SNAPSHOT_SAME_EN if en else SNAPSHOT_SAME).format(time=t))
    else:
        tail = ""
    out = tail_layout(items, now, tail)
    if not base.strip():
        return out
    head = (SNAPSHOT_BASE_HEAD_EN if en else SNAPSHOT_BASE_HEAD).format(time=t)
    msg = lk_llm.ChatMessage(id=SNAP_ID, role="system", content=[f"{head} {base.strip()}"])
    ids = [getattr(i, "id", None) for i in out]
    k = ids.index(anchor) + 1 if anchor is not None and anchor in ids else _lead_end(out)
    return out[:k] + [msg] + out[k:]


def split_instructions(text: str) -> tuple[str, str]:
    """(fester Teil mit Anker, wechselnder Teil ohne Anker) einer Instruktion mit DYNAMIC_MARK;
    ohne Marke (text, "")."""
    if DYNAMIC_MARK not in (text or ""):
        return text, ""
    head, _, tail = text.partition(DYNAMIC_MARK)
    anchor = core_anchor()
    tail = tail.replace(DYNAMIC_MARK, "").strip()
    if anchor and tail.endswith(anchor):
        tail = tail[: -len(anchor)].rstrip()
    head = head.rstrip()
    if anchor and not head.endswith(anchor):
        head = f"{head}\n\n{anchor}"
    return head, tail


def dynamic_part(items: list) -> str:
    """Wechselnder Teil der ersten Instruktion ("" ohne Marke)."""
    for i in items:
        if getattr(i, "role", None) in ("system", "developer"):
            return split_instructions(getattr(i, "text_content", None) or "")[1]
    return ""


def _tail_index(items: list) -> int:
    """Platz des Blocks: vor den Nutzer-Einträgen am Ende, sonst ganz hinten."""
    k = len(items)
    while k > 0 and getattr(items[k - 1], "type", None) == "message" \
            and getattr(items[k - 1], "role", None) == "user":
        k -= 1
    return k if 0 < k < len(items) else len(items)


def tail_layout(items: list, now, snapshot: str | None = None) -> list:  # noqa: ANN001
    """Erste Instruktion nur fester Teil; `snapshot` (Default: der wechselnde Teil ohne Kopf) und
    die Uhrzeit als EIN Block hinter dem Verlauf, vor dem letzten Nutzer-Turn. Ein alter Block
    (gleiche id) wird ersetzt, nie gestapelt."""
    out, dyn, first = [], "", True
    for i in items:
        if getattr(i, "id", None) in (CLOCK_ID, TAIL_ID):
            continue
        if first and getattr(i, "role", None) in ("system", "developer"):
            first = False
            text = getattr(i, "text_content", None) or ""
            if DYNAMIC_MARK in text:
                head, dyn = split_instructions(text)
                i = i.model_copy(update={"content": [head]})
        out.append(i)
    body = dyn if snapshot is None else snapshot
    parts = [p for p in ((body or "").strip(), now_block(now)) if p]
    msg = lk_llm.ChatMessage(id=TAIL_ID, role="system", content=["\n\n".join(parts)])
    k = _tail_index(out)
    return out[:k] + [msg] + out[k:]


# [ctx-parts] (Messung 23.10.): Größe je Teil von Deltas Kontext in Zeichen, nur Zahlen, nie Inhalte.
# Verlauf nach Art getrennt (Mensch, Router = per operator.say gesprochene Agentensätze, Delta,
# Werkzeug-Aufrufe), damit sich belegen lässt, ob der Verlauf Ballast enthält.
CTX_PARTS = ("head", "tools", "snap", "changes", "sys", "human", "router", "delta", "toolio", "spoken")

# Zuletzt gesprochene Operator-Sätze (Produktentscheidung 29.10.2026, flux-onyx-bold-FEUA: Delta wusste auf
# "welche Frage kam doppelt?" nicht, welche; [ctx-parts] router=99, die Router-Sätze fallen aus dem
# gekappten Verlauf). Eigener Block hinten im Kontext (hinter dem Schnappschuss, vor dem Nutzer-Turn,
# also hinter dem gecachten Präfix): je Satz Uhrzeit, Sprecher, Wortlaut gekürzt. Umfang inhaltlich
# begrenzt: die neuesten Sätze bis SPOKEN_OPS_MAX_CHARS. 1200 Zeichen reichen für die letzten 4 bis 6
# Router-Aussagen (gemessen 29.10.: 60 bis 330 Zeichen je say) und kosten je Delta-Aufruf ~300
# Tokens; je Satz höchstens SPOKEN_OP_MAX_CHARS, damit eine lange Ansage die anderen nicht verdrängt.
SPOKEN_ID = "vh-spoken"
SPOKEN_OPS_MAX_CHARS = 1200
SPOKEN_OP_MAX_CHARS = 300
SPOKEN_OPS_KEEP = 12


def _clip_words(text: str, limit: int) -> str:
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    cut = t[: limit - 1].rsplit(" ", 1)[0]
    return f"{cut}…"


def spoken_ops_block(entries: list, en: bool = False) -> str:
    """Block "Zuletzt gesprochen" aus (Uhrzeit, Sprecher, Text), älteste zuerst; die neuesten
    bleiben, bis SPOKEN_OPS_MAX_CHARS voll ist. "" ohne Einträge."""
    lines: list[str] = []
    used = 0
    for at, who, text in reversed(entries or []):
        line = f"- {at} {who}: {_clip_words(text, SPOKEN_OP_MAX_CHARS)}"
        if lines and used + len(line) + 1 > SPOKEN_OPS_MAX_CHARS:
            break
        lines.append(line[:SPOKEN_OPS_MAX_CHARS])
        used += len(line) + 1
    if not lines:
        return ""
    head = ("Recently spoken in the call by agents (oldest first, already heard by the user):" if en else
            "Zuletzt gesprochen von Agenten im Call (älteste zuerst, hat der Nutzer schon gehört):")
    return head + "\n" + "\n".join(reversed(lines))


def with_spoken_ops(items: list, block: str) -> list:  # noqa: ANN001
    """Block als eigener System-Eintrag vor den Nutzer-Einträgen am Ende (wie der Tail-Block)."""
    items = [i for i in items if getattr(i, "id", None) != SPOKEN_ID]
    if not block:
        return items
    msg = lk_llm.ChatMessage(id=SPOKEN_ID, role="system", content=[block])
    k = _tail_index(items)
    return items[:k] + [msg] + items[k:]


def _item_chars(item) -> int:  # noqa: ANN001
    t = getattr(item, "text_content", None)
    if isinstance(t, str):
        return len(t)
    n = 0
    for k in ("name", "arguments", "output"):
        v = getattr(item, k, None)
        if isinstance(v, str):
            n += len(v)
    return n


def _tool_chars(tools) -> int:  # noqa: ANN001
    from livekit.agents.llm.utils import build_legacy_openai_schema  # noqa: PLC0415

    n = 0
    for t in tools or []:
        try:
            raw = getattr(getattr(t, "info", None), "raw_schema", None)
            n += len(json.dumps(raw if raw is not None else build_legacy_openai_schema(t), ensure_ascii=False))
        except Exception:  # noqa: BLE001
            continue
    return n


def ctx_parts(items: list, hist: list, tools, said: list[str]) -> dict[str, int]:  # noqa: ANN001
    """Zeichen je Teil: fester Kopf (erste Instruktion), Werkzeug-Schemata, festgenagelter
    Schnappschuss, Änderungen (Tail-Block mit Uhrzeit), weitere System-Einträge (Zusammenfassung,
    Uhr, Hinweise) und der Verlauf nach Art. Nur Zahlen."""
    out = dict.fromkeys(CTX_PARTS, 0)
    first = True
    for i in items:
        if getattr(i, "role", None) not in ("system", "developer"):
            continue
        n = _item_chars(i)
        iid = getattr(i, "id", None)
        if first:
            out["head"], first = n, False
        elif iid == SNAP_ID:
            out["snap"] += n
        elif iid == TAIL_ID:
            out["changes"] += n
        elif iid == SPOKEN_ID:
            out["spoken"] += n
        else:
            out["sys"] += n
    for i in hist:
        role = getattr(i, "role", None)
        if role in ("system", "developer"):
            continue
        n = _item_chars(i)
        if getattr(i, "type", "message") != "message":
            out["toolio"] += n
        elif role == "user":
            out["human"] += n
        elif is_agent_item(i, said):
            out["router"] += n
        else:
            out["delta"] += n
    with contextlib.suppress(Exception):
        out["tools"] = _tool_chars(tools)
    return out


def ctx_parts_line(parts: dict[str, int]) -> str:
    """Log-Zeile: k=v je Teil plus total, Einheit Zeichen."""
    return " ".join(f"{k}={int(parts.get(k, 0))}" for k in CTX_PARTS) + \
        f" total={sum(int(parts.get(k, 0)) for k in CTX_PARTS)} unit=chars"


WAIT_HINT_ID = "vh-wait"


def with_wait_hint(items: list, line: str) -> list:  # noqa: ANN001
    """Mehrere Agenten: der Wartesatz dieses Turns als System-Zeile hinter den Instruktionen
    (wer gemeint ist, entscheidet core.turn_wait_line; FirstLine erzwingt ihn)."""
    items = [i for i in items if getattr(i, "id", None) != WAIT_HINT_ID]
    k = 0
    while k < len(items) and getattr(items[k], "role", None) in ("system", "developer"):
        k += 1
    hint = (f'Several agents in the call. If you need a holding line in this answer, say exactly: "{line}"'
            if call_lang.is_en() else
            f'Mehrere Agenten im Call. Brauchst du in dieser Antwort einen Wartesatz, sag genau: "{line}"')
    msg = lk_llm.ChatMessage(id=WAIT_HINT_ID, role="system", content=[hint])
    tail = next((n for n, i in enumerate(items) if getattr(i, "id", None) == TAIL_ID), None)
    if tail is not None:   # Caching: hinten beim Schnappschuss, nie im festen Präfix
        k = tail + 1
    return items[:k] + [msg] + items[k:]


PEER_HINT_ID = "vh_peer_hint"


def _call_bool(fn) -> bool:  # noqa: ANN001
    """fn() als bool; fehlt oder scheitert: False."""
    if not callable(fn):
        return False
    try:
        return bool(fn())
    except Exception:  # noqa: BLE001
        return False


def with_peer_hint(items: list) -> list:  # noqa: ANN001
    """Ein anderer Agent hat in den letzten 90 s selbst gesprochen (selfcheck.PeerLog, "say"):
    Kontextregel dieses Turns (awareness.peer_answer_rule, Produktentscheidung 22.10.), Delta ergänzt nur
    Mehrwert. Steht hinten beim Schnappschuss (Caching), nie im festen Präfix und nie im Kern."""
    from .awareness import peer_answer_rule  # noqa: PLC0415

    items = [i for i in items if getattr(i, "id", None) != PEER_HINT_ID]
    k = 0
    while k < len(items) and getattr(items[k], "role", None) in ("system", "developer"):
        k += 1
    msg = lk_llm.ChatMessage(id=PEER_HINT_ID, role="system",
                             content=[peer_answer_rule(en=call_lang.is_en()).strip()])
    tail = next((n for n, i in enumerate(items) if getattr(i, "id", None) == TAIL_ID), None)
    if tail is not None:
        k = tail + 1
    return items[:k] + [msg] + items[k:]


BARGE_HINT_ID = "vh_barge_hint"


def with_barge_hint(items: list, block: str) -> list:  # noqa: ANN001
    """Unterbrechungs-Kontext (Produktentscheidung 22.10.2026): der Nutzer hat eine laufende Ansage
    abgebrochen; `block` (agent.barge_context) trägt den wörtlich gehörten Vorsatz bis zur
    Abbruchstelle, den ungesagten Rest, die Nutzeräußerung und, falls vorhanden, die offene
    Kartenfrage. Als System-Zeile hinter die Instruktionen/Schnappschuss, damit Deltas Antwort
    (Ja/Nein, Rückfrage) sich auf das tatsächlich Gehörte bzw. die offene Frage bezieht. Steht
    hinten beim Schnappschuss (Caching), nie im festen Präfix."""
    items = [i for i in items if getattr(i, "id", None) != BARGE_HINT_ID]
    k = 0
    while k < len(items) and getattr(items[k], "role", None) in ("system", "developer"):
        k += 1
    msg = lk_llm.ChatMessage(id=BARGE_HINT_ID, role="system", content=[block])
    tail = next((n for n, i in enumerate(items) if getattr(i, "id", None) == TAIL_ID), None)
    if tail is not None:
        k = tail + 1
    return items[:k] + [msg] + items[k:]


_AUTO = object()  # RelayAgent(speakers=...) nicht angegeben -> Schalter entscheidet


class _OneSentence:
    """Status-Takt: höchstens ein Satz. Lässt Text bis zum ersten Satzende durch (der
    Ausgabefilter liefert ohnehin ganze Sätze), danach nichts mehr."""

    _END = re.compile(r"[.!?](?=\s|$)")
    # Kein Satzende: Punkt nach einzelnem Buchstaben ("z. B.", "d. h."), nach Zahlen
    # ("3. Schritt") und nach gängigen Abkürzungen.
    _ABBR = frozenset({"bzw", "ca", "usw", "evtl", "ggf", "inkl", "max", "min", "nr", "vgl",
                       "zb", "dh", "ua", "sog", "etc", "e.g", "i.e", "vs", "approx"})
    _TOKEN = re.compile(r"([\w.]+)$")

    def __init__(self, n: int = 1) -> None:
        self.done = False
        self.left = max(1, n)   # zwei Agenten: zwei Sätze (statustakt.multi_instruction)

    def _is_end(self, text: str, m: re.Match) -> bool:
        if text[m.start()] != ".":
            return True
        t = self._TOKEN.search(text[:m.start()])
        word = t.group(1).lower().rstrip(".") if t else ""
        if not word:
            return True
        return not (len(word) == 1 or word.isdigit() or word.replace(".", "") in self._ABBR)

    def feed(self, text: str) -> str:
        if self.done or not text:
            return ""
        for m in self._END.finditer(text):
            if self._is_end(text, m):
                self.left -= 1
                if self.left <= 0:
                    self.done = True
                    return text[:m.end()]
        return text


async def _one_line(text: str):  # noqa: ANN202
    """Antwort-Stream mit genau einer Zeile (Wartesatz statt LLM, Delta-Gate)."""
    yield text


_QUESTION = re.compile(
    r"\?\s*$|^\W*(?:(?:und|also|ok|okay|and|so)\W+)?(?:was|wie|wann|wo|wer|wen|wem|warum|wieso|weshalb"
    r"|welche\w*|woran|wozu|ist|sind|hat|hast|haben|gibt|läuft|what|how|when|where|who|why|which|is|are"
    r"|has|have|does|did)\b", re.IGNORECASE)


def _asks_delta(text: object) -> bool:
    """Frage, die Delta selbst aus dem Kontext beantwortet, auch wenn sie einen Agenten nur
    erwähnt (by=mention: "Was ist der Stand bei Claude?", "Ist Copilot fertig?"): jede Frage
    sowie Stand-, Board-, Vorlese- und Wiederholungsbitten. Eine Aussage oder Bitte, die einen
    Agenten nennt ("ich glaube Copilot ist fertig"), und jede Anrede ("Claude, ...") bleiben beim
    Agenten: dort schweigt Delta."""
    t = text.strip() if isinstance(text, str) else ""
    return bool(t) and bool(_QUESTION.search(t) or is_status_question(t) or asks_board(t)
                            or asks_readout(t) or asks_repeat(t))


def _last_user_text(items: list) -> str | None:
    return next((getattr(i, "text_content", None) for i in reversed(items)
                 if getattr(i, "type", None) == "message"
                 and getattr(i, "role", None) == "user"), None)


async def _fix_events(events, fix):  # noqa: ANN001, ANN202
    """STT-Ereignisse mit korrigiertem Text (vocab.Fixer) weiterreichen, in place."""
    if events is None:
        return
    async for ev in events:
        if isinstance(ev, str):
            yield fix(ev)
            continue
        for alt in getattr(ev, "alternatives", None) or ():
            text = getattr(alt, "text", None)
            if text:
                alt.text = fix(text)
        yield ev


async def _note_finals(events, finalize: dict | None):  # noqa: ANN001, ANN202
    """Finals in eotsemantic.HINT (kurze vollständige Antwort, eotsemantic.is_short_answer)
    und je Segment ein Metadaten-Log: Länge und ob es nach einem Finalize kam, kein Text."""
    from livekit.agents import stt as lk_stt

    from . import eotsemantic

    if events is None:
        return
    async for ev in events:
        if getattr(ev, "type", None) == lk_stt.SpeechEventType.FINAL_TRANSCRIPT:
            alts = getattr(ev, "alternatives", None) or ()
            text = (getattr(alts[0], "text", "") or "") if alts else ""
            eotsemantic.HINT.on_final(text)
            after = bool(finalize and finalize.get("pending"))
            if finalize is not None:
                finalize["pending"] = False
            logger.info("[stt-seg] len=%d after_finalize=%d", len(text), int(after))
        yield ev


def _stt_start_offset(activity) -> float:  # noqa: ANN001
    """Wie livekit Agent.default.stt_node (1.8.3): Versatz der Zeitstempel zum Audio-Start."""
    ar = getattr(activity, "_audio_recognition", None)
    started = getattr(ar, "_input_started_at", None) if ar is not None else None
    if started is None:
        sess = activity.session
        rec = getattr(sess, "_recorder_io", None)
        started = (getattr(rec, "recording_started_at", None) if rec else None) \
            or getattr(sess, "_started_at", None) or time.time()
    return time.time() - started


async def _gated_stt(agent, gate, audio, model_settings, finalize: dict):  # noqa: ANN001, ANN202
    """stt_node mit Sprachfilter, der den STT-Stream selbst hält (Vorbild livekit
    Agent.default.stt_node 1.8.3): schließt der Filter nach dem Nachlauf, stream.flush() ->
    Deepgram-Plugin sendet {"type":"Finalize"}, das ausstehende Stück kommt sofort final.
    Ohne Streaming-STT (Adapter mit VAD) wie bisher über den livekit-Default."""
    from livekit.agents import utils as lk_utils

    activity = getattr(agent, "_activity", None)
    stt_ = getattr(activity, "stt", None)
    if stt_ is None or not stt_.capabilities.streaming:
        async for ev in Agent.default.stt_node(agent, gate.filter(audio), model_settings):
            yield ev
        return
    conn = activity.session.conn_options.stt_conn_options
    async with stt_.stream(conn_options=conn) as stream:
        stream.start_time_offset = _stt_start_offset(activity)

        def _finalize() -> None:
            finalize["pending"] = True
            finalize["sent"] = finalize.get("sent", 0) + 1
            stream.flush()

        def _gate_closed() -> None:
            _finalize()
            cb = finalize.get("on_gate_close")
            if cb is not None:
                with contextlib.suppress(Exception):
                    cb()

        finalize["flush"] = _finalize   # Delta-Strom: bei Stille sofort das letzte Stück holen

        async def _forward() -> None:
            async for frame in gate.filter(audio, on_close=_gate_closed):
                stream.push_frame(frame)

        task = asyncio.create_task(_forward())
        try:
            async for ev in stream:
                yield ev
        finally:
            await lk_utils.aio.cancel_and_wait(task)


_QUESTION_START = re.compile(
    r"^\W*(?:wer|wen|wem|wessen|was|wann|wie|wo|wohin|woher|warum|wieso|weshalb|welche[rsmn]?|"
    r"who|whom|whose|what|when|how|where|why|which)\b", re.IGNORECASE)


def is_open_question(text: str | None) -> bool:
    """Stellt der Mensch eine Frage, auf die eine Antwort aussteht? Fragezeichen am Ende oder
    Fragewort am Anfang (Deepgram setzt das Zeichen nicht immer)."""
    t = (text or "").strip()
    return bool(t) and (t.endswith("?") or bool(_QUESTION_START.search(t)))


async def _nothing():  # noqa: ANN202
    """Leerer Strom: Deltas Antwort entfällt."""
    return
    yield


def _speech_handle_ctx(agent: object) -> object:
    """SpeechHandle der Ausgabe, deren transcription_node gerade läuft: livekit setzt ihn je
    Sprech-Task als ContextVar (agent_activity 1.8.3, _create_speech_task); ohne den
    (Tests, andere Version) session.current_speech."""
    try:
        from livekit.agents.voice.agent_activity import _SpeechHandleContextVar

        h = _SpeechHandleContextVar.get(None)
        if h is not None:
            return h
    except Exception:  # noqa: BLE001
        pass
    try:
        return getattr(agent.session, "current_speech", None)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return None

class RelayAgent(Agent):
    """Mouthpiece with two modes:
      - auto (default): the LLM answers simple questions from its persona
        (the pushed knowledge-graph); operator.say overrides substantive content.
      - strict: StopResponse on every turn — the LLM never speaks on its own."""

    def __init__(  # noqa: ANN001, ANN003
        self, *, instructions: str = "", strict: bool = False, gate=None, speakers=_AUTO,
        history=None, now=None, **kwargs
    ) -> None:
        super().__init__(instructions=instructions, **kwargs)
        self.strict = strict
        self.gate = gate  # SpeechGate: nur Sprache geht zur (minutenweise bezahlten) STT
        # Hauptsprecher-Filter: nur die Stimme des Hauptsprechers erreicht das LLM.
        # Ohne Angabe entscheidet der Schalter VOICEHOOK_STT_DIARIZE (Default an).
        if speakers is _AUTO:
            speakers = PrimarySpeakerFilter() if diarize_enabled() else None
        self.speakers = speakers
        # Echo eigener Ausgabe (echo.py, P1 23.10.): Worker füttert gesprochene Texte ein.
        self.echo: EchoGuard | None = EchoGuard()
        # Korrektur-Liste des Kontos (vocab.Fixer, worker.py): Fehlhörung -> Begriff, bevor
        # das Transkript an LLM, Browser und Agenten geht. None = nichts zu korrigieren.
        self.vocab_fix = None
        self.agent_name: str | None = None  # Name des Agenten im Raum (clean_spoken)
        # Mehrere Operatoren (Live-Bug 06.10.): Namen aller anwesenden Agenten und wer
        # zuletzt mit dem Nutzer gesprochen hat; daraus der Wartesatz je Turn (turn_wait_line).
        self.operator_names: list[str] = []
        self.last_operator: str | None = None
        # Per operator.say gesprochene Sätze des Agenten: llm_node markiert sie in der
        # Kontextkopie als "[Name] ...", damit Delta sie nicht für eigene hält.
        self.operator_said: list[str] = []
        # Sprecher je gesprochenem Text (mehrere Agenten): "[Claude] ..." vs. "[Opencode] ..."
        self.operator_said_by: dict[str, str] = {}
        # Zuletzt gesprochene Operator-Sätze (Uhrzeit, Sprecher, Text) für Deltas Kontext
        # (spoken_ops_block); nur im Speicher, nie im Log.
        self.spoken_ops: deque = deque(maxlen=SPOKEN_OPS_KEEP)
        # Gesprochene Kurzform -> Originaltext (Zahlenliste durch "Details stehen beim Agenten."
        # ersetzt, P1 23.10.): Delta bekommt im Kontext weiter den ungefilterten Text.
        self.operator_full: dict[str, str] = {}
        # Delta-Gate/Dedupe (Handler): Grund, warum ein Operator gerade antwortet (sonst
        # None), und Operator-Aussagen der letzten Minuten (Dedupe im Ausgabefilter).
        self.operator_active: Callable[[], str | None] | None = None
        self.operator_recent: Callable[[], list[str]] | None = None
        # Selbstprüfung (selfcheck.PeerLog): Aussagen anderer Agenten der letzten 90 s je Quelle
        self.peer_recent: Callable[..., list[str]] | None = None
        self.claim_cards: Callable[[], list] | None = None   # Erledigt-Karten (decisions.Board.visible)
        self.claim_evidence: EvidenceLog = EvidenceLog()   # claimcheck: Belege der Agenten im Call
        # Fähigkeiten der Teilnehmer ab erster Erwähnung bis Call-Ende (abilities.py)
        self.abilities: AbilityLog = AbilityLog()
        self.claim_evidence.on_text = self.abilities.note
        self.claim_people: Callable[[], list[str] | None] | None = None   # Labels der Teilnehmerliste
        # () -> bool: Entscheidungs-Werkzeuge binden? (worker, decisions.Board.tools_needed); None = immer
        self.decision_tools_needed: Callable[[], bool] | None = None
        # Stand veraltet (stalestand.py, Handler): Antwort auf eine Stand-Nachfrage oder None
        self.stale_answer: Callable[[], tuple[str, str] | None] | None = None
        # Update zu einem Thema/Helfer (updateask.py, Handler, Live-Bug 21.10.): fester Satz aus
        # dem passenden Board bzw. ehrliche Absage, sonst None (bisherige Wege)
        self.update_answer: Callable[[str], str | None] | None = None
        # Solo (solo.py, Handler): Delta hat den Status vorgelesen -> als gelesen merken
        self.solo_read: Callable[[], None] | None = None
        # Wartesatz-Drossel (outfilter.py, Produktentscheidung 07.10.): höchstens 1 je 20 s, nie zweimal
        # ohne neuen Inhalt; operator_handling (Handler) sagt, ob ein Operator den Turn bearbeitet.
        self.wait_throttle = WaitThrottle()
        # Einlade-Schutz (Live, Produktentscheidung 07.10.): invite_guard() = Agent im Raum, dann ruft
        # transcription_node bei einer Einlade-Aufforderung on_invite_pitch(text) (Handler).
        self.invite_guard: Callable[[], bool] | None = None
        self.on_invite_pitch: Callable[[str], None] | None = None
        # Absage-Schutz (Live, Produktentscheidung 20.10.): sagt Delta "das kann ich nicht", ruft
        # transcription_node EINMAL je Antwort on_refusal() (Handler: abbrechen, Haltesatz).
        self.on_refusal: Callable[[], None] | None = None
        # Weitergabe statt Absage (Produktentscheidung 05.11., auch im v5-Modus): erkennt der Satzfilter eine
        # Absage, gibt refusal_handoff(Nutzerwunsch) ihn an den Agenten (Weg von ask_agent) und
        # liefert den Haltesatz; None = kein Weg. handoff_lines: von ask_agent zurückgegebene Sätze.
        self.refusal_handoff: Callable[[str], str | None] | None = None
        self.handoff_lines: dict[str, float] = {}
        # Prompt-Leak-Sperre (Live, Produktentscheidung 20.10.): liest Delta Kern, Regeln oder interne
        # Kontextzeilen vor (promptleak.leaks_prompt), ruft transcription_node EINMAL je Antwort
        # on_prompt_leak() (Handler: abbrechen, neutraler Satz); wahr = Mitschrift ab hier still.
        self.on_prompt_leak: Callable[[], bool | None] | None = None
        # Nummernlisten-Sperre (Live-Bug 21.10.): liest Delta eine Aufzählung von Zahlen oder eine
        # ID vor (numlist.speaks_number_list), ruft transcription_node EINMAL je Antwort
        # on_number_list() (Handler: abbrechen, "Details auf der Karte."); wahr = still.
        self.on_number_list: Callable[[], bool | None] | None = None
        # Mitschrift ab Sprechbeginn (Transkript-Lag, Produktentscheidung 19.10.): on_agent_text(handle,
        # chunk) bekommt jedes Stück, das transcription_node ausgibt, mit dem SpeechHandle
        # der laufenden Ausgabe (Worker: AgentLiveText, final:false auf `transcript`).
        self.on_agent_text: Callable[[object, str], None] | None = None
        # Verlauf (#9): letzte Wechsel + laufende Zusammenfassung (history.py). Ohne
        # Angabe nur kappen; der Worker gibt im Normalmodus den Gemini-Zusammenfasser mit.
        self.history = history if history is not None else HistoryKeeper(history_turns())
        # Zusammenfassung: Agentensätze behalten ihre Markierung ("[Claude] sagte: ...")
        self.history.who = lambda item: (
            agent_mark(said_by(item, self.operator_said, self.operator_said_by) or self.agent_name)
            if is_agent_item(item, self.operator_said) else None)
        # Datum/Uhrzeit (clock.py): eigene Schicht, pro Antwort neu, Kern bleibt fest.
        self.now = now or system_now
        # Schnappschuss am Prompt-Ende (tail_layout): (wechselnder Teil, gezogen um). force: die
        # Entscheidungen haben sich geändert, beim nächsten Turn neu ziehen, sobald die
        # Instruktionen den neuen Stand tragen. Nur im Speicher, nie im Log.
        self.snapshot: tuple[str, object] | None = None
        self.snapshot_force = False
        # Board-Diff (pinned_layout): id des Eintrags, hinter dem der Schnappschuss festgenagelt ist
        self.snapshot_anchor: str | None = None
        # vh.visual (visual.py): (payload) -> None, gesetzt von build_relay_handlers
        self.on_visual = None
        # Bezug der nächsten eigenen Antwort auf Karte/Entscheidung (Werkzeug show_ref, sayref.py):
        # ref_resolve prüft (gesetzt von build_relay_handlers), ref_pending wartet auf den Sprechbeginn
        self.ref_resolve = None
        self.ref_pending: dict | None = None
        # Vorstart (vorstart.py): vorgezogene LLM-Anfrage des Delta-Stroms; _vs_args = (Werkzeuge, model_settings)
        # des letzten Update-Aufrufs, damit der Vorstart exakt dieselbe Anfrage baut
        self.vorstart = None
        self._vs_args: tuple | None = None
        # Eigene Status-Sätze (Takt/Stream) der letzten STATUS_REPEAT_S (Live-Beobachtung Inhaber
        # 19.10. abends: derselbe Stand-Satz zweimal hintereinander): nie wiederholen.
        self.own_status: deque = deque(maxlen=40)
        self.hub_say_log: dict = {}   # seq -> {text, spoken, fallback}: Messung je Knotenpunkt-say (say_coverage)
        self.own_said: deque = deque()   # ohne Grenze (AGT-R36: kein stiller Cap); Sätze eines Calls   # Deltas gesprochene Sätze dieses Calls (_own_said_repeat)

    def note_operator_spoken(self, who: str | None, text: str) -> None:
        """Eine Operator-Aussage beginnt hörbar: für Deltas Kontext merken (spoken_ops_block)."""
        if not (text or "").strip():
            return
        try:
            from .clock import berlin  # noqa: PLC0415

            at = berlin(self.now()).strftime("%H:%M:%S")
        except Exception:  # noqa: BLE001
            at = time.strftime("%H:%M:%S")
        self.spoken_ops.append((at, who or "Agent", text))

    def llm_node(self, chat_ctx, tools, model_settings):  # noqa: ANN001, ANN201
        """Normal-Pipeline: Verlauf kappen/zusammenfassen (Instruktionen mit Kern,
        Persona und Status bleiben immer) und Deltas eigene Ausgabe bereinigen
        (Markdown, Emojis, "Operator" -> Name). Agentensätze werden nur in der Kopie
        markiert ("[Claude] ..." als user-Turn), der gespeicherte Verlauf bleibt. Live nutzt diesen
        Knoten nicht."""
        items = list(chat_ctx.items)
        ctx = chat_ctx.copy()
        tools = self.bound_tools(tools)
        # Status-Takt-Turn (statustakt.say_instruction via generate_reply): die Turn-Instruktion
        # steht als letzte Zeile (livekit macht daraus den letzten Turn), kein Wartesatz,
        # höchstens ein Satz.
        takt = next((i for i in items if getattr(i, "role", None) == "system"
                     and is_takt_instruction(getattr(i, "text_content", None))), None)
        # Kanban-Häppchen (kanban_delta.chunk_instruction): claimcheck ersetzt dort nie einen Satz durch
        # "Einen Stand von X habe ich noch nicht" (Produktentscheidung 10.11., AGT-R36); alle anderen Turns wie bisher
        from .kanban_delta import is_chunk_instruction  # noqa: PLC0415

        announce = takt is not None and is_chunk_instruction(getattr(takt, "text_content", None))
        # Stand veraltet (stalestand.py): Nachfrage nach dem Stand -> fester Satz bzw. ein
        # Satz mit festem Anfang aus der letzten Log-Zeile, nie ein erfundener Stand.
        # Update zu einem Thema bzw. Helfer (updateask.py, Live-Bug 21.10. vivid-ivory-spark):
        # Delta antwortet selbst aus dem passenden Board, auch bei aktivem Operator.
        # Verlaufsfrage (transcriptask.py, Live-Bugs 27.10. drift-swift-ivory): "was soll ich
        # machen", "noch mal", "was hab ich als Erstes gesagt" -> fester Satz aus dem Transkript,
        # nie Helfer-Status und nie aus der Zusammenfassung erfunden.
        # Delta-Strom (deltastream.py): Update aus Commit bzw. Nach-Entscheidung -> Delta entscheidet
        # in diesem Aufruf selbst (Marke), feste Antworten aus Code schließen den Turn
        ds = getattr(self, "delta_stream", None)
        update = bool(ds is not None and takt is None and ds.claim(items))
        if update:
            from .deltastream import is_redecide  # noqa: PLC0415

            items = [i for i in items if not is_redecide(i)]
        verlauf = self._transcript_turn(items) if takt is None else None
        if verlauf is not None:
            logger.info("[delta-gate] Verlaufsfrage: Antwort aus dem Transkript")
            if update:
                ds.fixed()
            return self._clean_stream(_one_line(verlauf), items, None, own=True)
        upd = self._update_turn(items) if takt is None else None
        if upd is not None:
            logger.info("[delta-gate] Update-Frage: eigene Antwort aus dem Board")
            if update:
                ds.fixed()
            return self._clean_stream(_one_line(upd), items, None, own=True)
        stale = self._stale_turn(items) if takt is None else None
        if stale is not None and update:
            ds.fixed()
            update = False
        if update and ds.continues(_last_user_text(items)):
            # Satz läuft offensichtlich weiter (VAD spricht, kein Satzzeichen): kein LLM-Aufruf,
            # Delta schweigt aus Code, die Stille entscheidet neu (deltastream.continues, Kosten).
            # Vor Verlauf/Schnappschuss/Unterbrechungs-Kontext: nichts davon wird verbraucht.
            ds.skip()
            return self._clean_stream(_nothing(), items, None)
        if stale is not None and stale[0] == "say":
            return self._clean_stream(_one_line(stale[1]), items, None, takt=True)
        if stale is not None:
            takt = lk_llm.ChatMessage(role="system", content=[stale[1]])
        base = [i for i in items if i is not takt] if takt is not None else items
        hist = self.history.context(base)
        window = mark_agent_items(hist, self.operator_said, self.agent_name,
                                  self.operator_said_by, self.operator_full)
        ctx.items = self._with_snapshot(window)
        ctx.items = with_spoken_ops(ctx.items, spoken_ops_block(list(self.spoken_ops), en=call_lang.is_en()))
        v5g = getattr(self, "v5_graph", None)
        if v5g is not None:   # Live mit v5-Kette (worker, VOICEHOOK_LIVE_PIPELINE=v5): Kontext-Graph
            try:
                ctx.items = v5g.layout(ctx.items)
            except Exception as e:  # noqa: BLE001  Graph nie ein Grund, den Turn zu verlieren
                logger.warning("[v5graph] layout: %s", type(e).__name__)
        with contextlib.suppress(Exception):   # Messung nie ein Grund, den Turn zu verlieren
            logger.info("[ctx-parts] %s", ctx_parts_line(ctx_parts(ctx.items, hist, tools, self.operator_said)))
        # Unterbrechungs-Kontext (Produktentscheidung 22.10.2026): hat der Nutzer eine laufende Ansage (Delta
        # ODER ein Agent/Router) abgebrochen und redet jetzt rein, bekommt Delta VOR seiner Antwort
        # den tatsächlich gehörten Vorsatz bis zur Abbruchstelle (spoken_chars), den ungesagten
        # Rest, die Nutzeräußerung und die offene Kartenfrage. Genau einmal je Abbruch verbraucht;
        # ohne Abbruch (None) wird nichts injiziert. Der Seam sitzt in build_relay_handlers.
        fetch = getattr(self, "barge_context", None)
        if callable(fetch):
            block = fetch(_last_user_text(items) or "")
            if block:
                ctx.items = with_barge_hint(ctx.items, block)
        # Unterbrechungsmarker (Produktentscheidung 10.12.2026, ownmark.py): kam der Nutzer in Deltas EIGENE Aufzählung
        # rein, steht für genau diesen Turn der zuletzt vollständig gesagte Punkt beim VAD-Start im Kontext.
        own_fetch = getattr(self, "own_mark", None)
        if callable(own_fetch):
            with contextlib.suppress(Exception):   # Marker nie ein Grund, den Turn zu verlieren
                own_block = own_fetch(_last_user_text(items) or "")
                if own_block:
                    ctx.items = with_own_mark(ctx.items, own_block)
                    vs = getattr(self, "vorstart", None)
                    if vs is not None and vs.active:   # Marker ändert den Kontext: Vorstart nie übernehmen
                        vs.drop("own_mark")
        if takt is not None:
            ctx.items = [*ctx.items, takt]
            return self._clean_stream(Agent.default.llm_node(self, ctx, tools, model_settings),
                                      base, None, takt=takt_sentences(getattr(takt, "text_content", None)),
                                      announce=announce)
        if update:
            # Kein Adressierungs-/Faden-Gate: Delta bekommt den vollen Kontext und entscheidet je
            # Update schweigen/kurz/antwort/router im selben Aufruf (VH-R63); Wartesatz und
            # Router-Hinweis wie bisher, Warten auf eine laufende Operator-say auch.
            from . import deltastream  # noqa: PLC0415

            n = ds.start()
            with contextlib.suppress(Exception):   # Messfeld satzzeichen= (nur ja/nein), nie ein Grund zu scheitern
                ds.note_text(deltastream.person_text(_last_user_text(items),
                                                     getattr(self, "last_final_user_text", None)))
            with contextlib.suppress(Exception):   # Rückhaltung (deltastream.defer): Delta beim Namen genannt?
                ds.delta_named = self._delta_addressed(items)
            ctx.items = deltastream.with_hint(ctx.items, silent=ds.call_silent, en=call_lang.is_en())
            wait = self._turn_wait(items)
            if wait is not None and len(set(self.operator_names)) >= 2:
                ctx.items = with_wait_hint(ctx.items, wait)
            if self._peer_spoke():
                ctx.items = with_peer_hint(ctx.items)
            self._vs_args = (tools, model_settings)
            stream = ds.wrap(self._delta_llm(ctx, tools, model_settings), n)
            if self._operator_gate(items) is not None:
                stream = self._after_operator(stream)
            return self._clean_stream(stream, items, wait)
        if self._delta_addressed(items):
            # Delta direkt angesprochen (P0 10.10., 8GSV): er antwortet selbst aus Status/FAQ,
            # auch wenn ein Operator gerade spricht; kein Wartesatz, kein Delta-Gate.
            logger.info("[delta-gate] Delta angesprochen: eigene Antwort")
            return self._clean_stream(Agent.default.llm_node(self, ctx, tools, model_settings), items, None)
        if self._board_turn(items):
            # Frage nach Board-Inhalten (boardread.asks_board, Produktentscheidung 20.10.): Delta liest selbst
            # aus dem Board (context/faq je Eintrag), auch bei aktivem Operator; nie nur Wartesatz.
            logger.info("[delta-gate] Board-Frage: eigene Antwort")
            return self._clean_stream(Agent.default.llm_node(self, ctx, tools, model_settings), items, None)
        wait = self._turn_wait(items)
        if wait is not None and len(set(self.operator_names)) >= 2:  # mehrere Agenten: Wartesatz vorgeben
            ctx.items = with_wait_hint(ctx.items, wait)
        if self._peer_spoke():   # Router/Agent hat eben selbst geantwortet: nur Mehrwert ergänzen
            ctx.items = with_peer_hint(ctx.items)
        stream = Agent.default.llm_node(self, ctx, tools, model_settings)
        why = self._operator_gate(items)
        mine = getattr(self, "_agent_turn_text", None)
        if why is not None and mine is not None and mine == _last_user_text(items):
            # Turn gehört dem Agenten im Faden (by=context/mention; sonst StopResponse oben): Deltas
            # Antwort ganz verwerfen, die Operator-say spielt direkt. Nie im eigenen Slot warten.
            logger.info("[delta-gate] Turn im Agenten-Faden: Deltas Antwort verworfen")
            return self._clean_stream(_nothing(), items, wait)
        if why is not None:
            # Delta antwortet auf jeden Menschen-Turn (Produktentscheidung 22.10.: "Was habt ihr dem für einen
            # Maulkorb verpasst?"). Spricht ein Operator GERADE (oder wartet seine say in der
            # Queue), wartet Delta nur das Ende ab (keine Überlappung), dann antwortet er selbst.
            logger.info("[delta-gate] Operator spricht (%s): Delta wartet, dann eigene Antwort", why)
            stream = self._after_operator(stream)
        return self._clean_stream(stream, items, wait)

    def bound_tools(self, tools):  # noqa: ANN001, ANN201
        """Werkzeuge dieses Turns: Entscheidungs-Werkzeuge (delta_tools.DECISION_TOOLS) nur, wenn
        decision_tools_needed() wahr ist (offene Karte, laufende Runde, zurücknehmbare Stimm-Antwort);
        alle anderen immer. Fehler in der Prüfung: alle (nie ein Werkzeug still verlieren)."""
        fn = self.decision_tools_needed
        if not callable(fn) or not tools:
            return tools
        try:
            if fn():
                return tools
        except Exception:  # noqa: BLE001
            return tools
        from .delta_tools import DECISION_TOOLS, tool_name  # noqa: PLC0415

        return [t for t in tools if tool_name(t) not in DECISION_TOOLS]

    def _delta_llm(self, ctx, tools, model_settings):  # noqa: ANN001, ANN202
        """LLM-Strom eines Updates: der Vorstart (vorstart.py), wenn er exakt diese Anfrage schon gestellt hat,
        sonst wie bisher eine frische Anfrage."""
        vs = self.vorstart
        if vs is not None and vs.active:
            from . import vorstart  # noqa: PLC0415

            got = None
            with contextlib.suppress(Exception):   # Vorstart nie ein Grund, den Turn zu verlieren
                got = vs.take(vorstart.fingerprint(ctx.items, tools, model_settings),
                              fresh=lambda: Agent.default.llm_node(self, ctx, tools, model_settings))
            if got is not None:
                ds = getattr(self, "delta_stream", None)
                if ds is not None:   # Messzeile erster_ton: Ton aus dem Vorstart (deltastream._llm_tone)
                    ds.call_vorstart = True
                return got
        return Agent.default.llm_node(self, ctx, tools, model_settings)

    def delta_prefetch(self) -> bool:
        """Vorstart: dieselbe Anfrage bauen, die llm_node nach dem Commit für den gerade wartenden Text stellen
        würde (Update-Pfad, gleiche Reihenfolge), und vorziehen. Nur, wo sie sich ohne Nebenwirkung exakt nachbauen
        lässt; sonst kein Vorstart (alter Weg). Ob sie wirklich gleich war, prüft _delta_llm beim Übernehmen."""
        from . import deltastream, vorstart  # noqa: PLC0415

        vs, args = self.vorstart, self._vs_args
        text_fn = getattr(self, "pending_user_text", None)
        if vs is None or args is None or not callable(text_fn):
            return False
        why = ("v5" if getattr(self, "v5_graph", None) is not None else           # Graph-Layout nicht nachgebaut
               "wartesatz" if len(set(self.operator_names)) >= 2 else          # Wartesatz-Hinweis wechselt je Aufruf
               "abbruch" if _call_bool(getattr(self, "barge_pending", None)) else  # wird beim Aufruf verbraucht
               "own_mark" if _call_bool(getattr(self, "own_mark_pending", None)) else  # Marker kommt beim Aufruf dazu
               None)
        text = (text_fn() or "").strip() if why is None else ""
        if why is not None or not text:
            logger.info("[vorstart] aus grund=%s", why or "kein_text")
            return False
        tools, model_settings = args
        items = [*self.chat_ctx.items, lk_llm.ChatMessage(role="user", content=[text])]
        hist = self.history.context(items)
        window = mark_agent_items(hist, self.operator_said, self.agent_name,
                                  self.operator_said_by, self.operator_full)
        # Schnappschuss-Zustand sichern (Review #1159, Punkt 4): der Nachbau darf ihn nie verstellen, auch nicht
        # beim Verwerfen; llm_node zieht ihn bei der Freigabe aus demselben Zustand wie ohne Vorstart
        saved = (self.snapshot, self.snapshot_anchor, self.snapshot_force)
        try:
            out = self._with_snapshot(window)
        finally:
            self.snapshot, self.snapshot_anchor, self.snapshot_force = saved
        out = with_spoken_ops(out, spoken_ops_block(list(self.spoken_ops), en=call_lang.is_en()))
        out = deltastream.with_hint(out, silent=True, en=call_lang.is_en())
        if self._peer_spoke():
            out = with_peer_hint(out)
        ctx = lk_llm.ChatContext(out)
        return vs.start(vorstart.fingerprint(out, tools, model_settings),
                        lambda: Agent.default.llm_node(self, ctx, tools, model_settings))

    def _peer_spoke(self) -> bool:
        """Hat ein anderer Agent in den letzten 90 s per say gesprochen (selfcheck.PeerLog)?"""
        fn = self.peer_recent
        if not callable(fn):
            return False
        try:
            return bool(fn(("say",)))
        except Exception:  # noqa: BLE001
            return False

    def _holds_slot(self, own: object) -> bool:
        """Ist `own` (Deltas Ausgabe dieses Turns) gerade livekits laufende Ausgabe?"""
        if own is None:
            return False
        try:
            return getattr(self.session, "current_speech", None) is own
        except Exception:  # noqa: BLE001  (ohne Session, Tests)
            return False

    async def _after_operator(self, stream):  # noqa: ANN001, ANN202
        """`stream` erst, wenn kein Operator mehr spricht (operator_active() None), längstens
        delta_operator_wait_s(); der LLM-Aufruf beginnt erst danach (Generator, lazy)."""
        gate = self.operator_active
        limit = time.monotonic() + delta_operator_wait_s()
        waited = False
        own = _speech_handle_ctx(self)
        while callable(gate) and gate() is not None and time.monotonic() < limit:
            # Hält Deltas eigene Ausgabe den Sprech-Slot (livekit spielt Handles nacheinander), kann
            # die Operator-say nie anfangen: beide warteten bis zum Deckel bzw. bis der Start-Wächter
            # die say verwarf (Live 27.10. drift-swift-ivory-9B93, seq 49/58/63: 12 s Stille, no_audio).
            if self._holds_slot(own):
                logger.info("[delta-gate] Operator-say steht hinter Delta: Delta antwortet sofort")
                break
            waited = True
            await asyncio.sleep(DELTA_OPERATOR_POLL_S)
        if waited:
            logger.info("[delta-gate] Operator fertig: Delta antwortet")
        async for chunk in stream:
            yield chunk

    def _with_snapshot(self, items: list) -> list:
        """Schnappschuss (Board, Protokoll, Helfer, Entscheidungen) mit Alter und Uhrzeit ans Ende
        (tail_layout). Neu gezogen, wenn es keinen gibt, er älter als snapshot_max_age_s() ist, der
        bisherige oder der neue leer ist oder die Entscheidungen sich geändert haben; sonst bleibt er
        stehen."""
        if snapshot_diff_on():
            return self._with_pinned_snapshot(items)
        now = self.now()
        dyn = dynamic_part(items)
        snap = self.snapshot
        age = (now - snap[1]).total_seconds() if snap is not None else None
        changed = snap is not None and dyn != snap[0]
        why = ("erster" if snap is None or age is None or age < 0 else
               "alter" if age >= snapshot_max_age_s() else
               "leer" if bool(snap[0].strip()) != bool(dyn.strip()) else
               "entscheidung" if self.snapshot_force and changed else None)
        if why is not None:
            if changed:   # nur Grund und Alter, nie Inhalte
                logger.info("[snapshot] neu grund=%s alt=%ds", why, int(age or 0))
            self.snapshot, self.snapshot_force, age = (dyn, now), False, 0.0
        return tail_layout(items, now, snapshot_text(self.snapshot[0], age or 0.0))

    def _with_pinned_snapshot(self, items: list) -> list:
        """Board-Diff (Kosten-Hebel 2): Schnappschuss festgenagelt im Verlauf (gecachter Präfix),
        hinten die Änderungen gegen den aktuellen Stand. Neu festgenagelt, wenn es keinen gibt, er
        älter als snapshot_max_age_s() ist, leer/nicht leer wechselt, der Anker aus dem Verlauf
        gefallen ist oder die Änderungen zu groß werden. Entscheidungs-Änderungen (snapshot_force)
        stehen ohnehin sofort im Diff. Log nur Grund und Alter, nie Inhalte."""
        now = self.now()
        dyn = dynamic_part(items)
        snap = self.snapshot
        age = (now - snap[1]).total_seconds() if snap is not None else None
        diff = snapshot_diff(snap[0], dyn) if snap is not None else ""
        anchor = self.snapshot_anchor
        lost = anchor is not None and not any(getattr(i, "id", None) == anchor for i in items)
        why = ("erster" if snap is None or age is None or age < 0 else
               "alter" if age >= snapshot_max_age_s() else
               "leer" if bool(snap[0].strip()) != bool(dyn.strip()) else
               "anker" if lost else
               "diff" if len(diff) > snapshot_diff_limit(len(snap[0])) else None)
        if why is not None:
            if snap is not None and dyn != snap[0]:
                logger.info("[snapshot] neu grund=%s alt=%ds", why, int(age or 0))
            self.snapshot, diff = (dyn, now), ""
            self.snapshot_anchor = snapshot_anchor_for(items)
        self.snapshot_force = False
        return pinned_layout(items, now, self.snapshot[0], self.snapshot[1], self.snapshot_anchor, diff)

    def _stale_turn(self, items: list) -> tuple[str, str] | None:
        """("say", Satz) oder ("instruct", Turn-Instruktion), wenn der letzte Nutzer-Turn
        nach dem Stand fragt und der Stand des Agenten veraltet ist (stale_answer), sonst None."""
        fn = self.stale_answer
        if not callable(fn) or not is_status_question(_last_user_text(items) or ""):
            return None
        return fn()

    def _operator_gate(self, items: list) -> str | None:
        """Grund, warum Delta mit seiner Antwort auf den letzten Nutzer-Turn kurz wartet (eine
        Operator-say wird gerade gesprochen oder wartet in der Queue), sonst None. Delta schweigt
        nie deswegen (Produktentscheidung 22.10.), er wartet nur das Ende ab. Bittet der Nutzer ausdrücklich um
        Wiederholung oder fragt nach dem Stand, antwortet Delta sofort."""
        gate = self.operator_active
        if not callable(gate):
            return None
        text = _last_user_text(items)
        if (asks_repeat(text) or asks_readout(text) or is_status_question(text or "")
                or asks_board(text)):
            return None
        from .uicmd import looks_like_ui  # noqa: PLC0415

        if looks_like_ui(text):   # Seitensteuerung macht Delta selbst (Werkzeug ui), nie nur ein Wartesatz
            return None
        return gate()

    def _turn_wait(self, items: list) -> str | None:
        """Wartesatz für den letzten Nutzer-Turn (FirstLine ersetzt jeden Wartesatz des Modells durch ihn). Bei
        mindestens zwei Agenten nach turn_wait_line (genannt > laufender Gesprächspartner > neutral). Sonst None, bis
        im Call ein Wartesatz gesprochen wurde, danach der eine Agent bzw. agent_name. Seit 09.12. abwechselnd
        (varied_wait_line, nie der zuletzt gesprochene). Nennt der Nutzer einen Agenten, ist der ab jetzt der
        laufende Gesprächspartner."""
        text = next((getattr(i, "text_content", None) for i in reversed(items)
                     if getattr(i, "type", None) == "message"
                     and getattr(i, "role", None) == "user"), None)
        line, who = turn_wait_line(text, self.operator_names, self.last_operator)
        if who is not None:
            self.last_operator = who
        last = getattr(self, "last_quit_line", None)
        if len(set(self.operator_names)) < 2:
            if last is None:   # ein Agent, noch kein Wartesatz im Call: der des Modells bleibt (wie bisher)
                return None
            who = self.operator_names[0] if self.operator_names else self.agent_name
        # Produktentscheidung 09.12.: nie zweimal derselbe Wartesatz hintereinander (Code wählt die Variante, nicht der Prompt:
        # „nie zweimal derselbe“ im Prompt ist seit fix/delta-core-rule3 bewusst raus, test_delta_core T3)
        return varied_wait_line(who, last)

    async def _clean_stream(self, stream, items, wait=None, *, takt=False, own=False,  # noqa: ANN001, ANN202
                            announce=False):
        """Bereinigen; ist die erste Zeile ein Wartesatz, nach ihr kappen (core.FirstLine):
        gegen gestapelte Wartesätze entscheidet der Code, nicht der Prompt. Echte Antworten
        aus Status/Wissen laufen vollständig durch (Zeilen verbunden). `wait` (mehrere
        Agenten): jeder Wartesatz wird zu genau diesem, egal welchen Namen das Modell nennt.
        `takt` (Status-Takt-Ansage): kein Wartesatz, nach dem ersten ganzen Satz Schluss."""
        self.history.begin()
        # direkt angesprochen bzw. Board-Frage: nie nur ein Wartesatz
        to_delta = own or self._delta_addressed(items) or self._board_turn(items)
        # Ein Agent: FirstLine tauscht nur feste Wartesätze, nie Inhalt mit „Moment …“ vorn (Review #1136)
        single = len(set(self.operator_names)) < 2
        one_name = (self.operator_names[0] if self.operator_names else self.agent_name) if single else None
        first = FirstLine(agent_mark(self.agent_name), wait or wait_line(self.agent_name), wait,
                          keep_after_wait=to_delta, strip_mark=solo_mode.first_person(),
                          replace_only=(lambda h: known_wait_line(h, one_name)) if (wait and single) else None)
        out = self._speech_filter(items, takt=takt, to_delta=to_delta,  # Wartesatz-Drossel + erfundene Handlungen
                                  announce=announce)
        one = _OneSentence(int(takt)) if takt else None
        spoke = False
        quit_only = False   # nur die Quittung bzw. der Wartesatz aus _quit_line kam
        parts: list[str] = []   # was Delta in dieser Antwort erzeugt hat (Merkliste bei Abbruch, Takt-Dedupe)
        self.last_reply_parts = [] if takt else parts   # live mitgeführt: Abbruch kann vor dem Ende kommen
        self.reply_raw_text = False   # hat das Modell in diesem Aufruf schon Text geliefert (auch noch im Filter)?
        # vh.visual-Marken ([emo:..][uemo:..][shape:..]) raus, VOR TTS und Transkript
        # (visual.TagStripper, stream-sicher). Sobald echter Text kommt, gehen die Pakete.
        tags = TagStripper()
        sent = [False]

        def _visual() -> None:
            if sent[0] or not tags.decided:
                return
            sent[0] = True
            self._emit_visual(tags)

        try:
            async for chunk in stream:
                if isinstance(chunk, str):
                    piece = tags.feed(chunk)
                    self.reply_raw_text = self.reply_raw_text or bool(piece.strip())
                    _visual()
                    text = out.feed(first.feed(piece))
                    if one is not None:
                        text = one.feed(text)
                    if text:
                        spoke = True
                        parts.append(text)
                        yield clean_spoken(text, self.agent_name)
                    if first.done or (one is not None and one.done):
                        break
                    continue
                delta = getattr(chunk, "delta", None) if isinstance(chunk, lk_llm.ChatChunk) else None
                if delta is not None and delta.content:
                    piece = tags.feed(delta.content)
                    self.reply_raw_text = self.reply_raw_text or bool(piece.strip())
                    _visual()
                    text = out.feed(first.feed(piece))
                    if one is not None:
                        text = one.feed(text)
                    spoke = spoke or bool(text)
                    if text:
                        parts.append(text)
                    # Kopie statt In-place: livekits Metrik-Task (llm._metrics_monitor_task) liest
                    # dieselben Chunk-Objekte; ein geleerter Chunk (Satz noch im Filter) stoppte dort
                    # nie die ttft-Uhr -> ttft=- im [timing]-Log (22.10.).
                    chunk = chunk.model_copy(update={"delta": delta.model_copy(
                        update={"content": clean_spoken(text, self.agent_name)})})
                yield chunk
                if first.done or (one is not None and one.done):
                    break
            rest = out.feed(first.feed(tags.flush()) + first.flush()) + out.flush()
            _visual()
            if one is not None:
                rest = one.feed(rest)
            if rest:
                spoke = True
                parts.append(rest)
                yield clean_spoken(rest, self.agent_name)
            say_text = self._relay_say_text()
            # Kein Gate über eigene Sätze (calm-lucid-cobalt 10.11.: 11 von 30 says „spoken“ ohne Ton, weil
            # diese Prüfung den Rückfall sperrte): der Agent hat ausdrücklich um Ansage gebeten.
            # Höchstens EINMAL je say (brisk-quiet-vivid-UQYJ 07.12.: Inhaber hörte seq=2 viermal wortgleich):
            # solange die say läuft, endet jede Delta-Antwort leer (die Dedupe verwirft ihre Wiederholung),
            # und jede leere Antwort spielte den Wortlaut erneut. Hat Delta den Inhalt schon gesprochen
            # (eigene Fassung oder Rückfall), bleibt die nächste leere Antwort leer.
            content = say_text and any(len(_stems(s)) >= 2 for s in re.split(r"(?<=[.!?])\s+", "".join(parts)))
            if content and not getattr(self, "hub_say_heard", False):
                # Delta hat eigenen Inhalt zur say gesprochen. Bisher hieß das "gehört", auch wenn der Filter den
                # Rest verworfen hatte (cobalt-nova-lucid-DTUC 08.12. seq=2: 23 von 295 Zeichen, 0 von 5 Sätzen
                # gedeckt, kein Rückfall; Messung 02.-08.12.: 20 von 126 says mit Lücke ohne Rückfall). Jetzt
                # entscheidet die Abdeckung: fehlende Sätze der say kommen EINMAL im Wortlaut hinterher.
                rec = self.hub_say_log.get(getattr(self, "hub_say_seq", None))
                said = [*(rec["spoken"] if rec is not None else []), "".join(parts)]
                missing = say_missing(say_text, said)
                self.hub_say_heard = True
                if missing:
                    rest = " ".join(missing)
                    logger.info("[operator.say] knotenpunkt: Delta-Fassung deckt %d Sätze nicht, Wortlaut dazu len=%d",
                                len(missing), len(rest))
                    parts.append(" " + rest)
                    if rec is not None:
                        rec["fallback"] = True
                    yield " " + clean_spoken(rest, self.agent_name)
            elif content:
                pass   # Inhalt der say schon gesprochen (eigene Fassung oder Rückfall): nichts nachreichen
            elif say_text and getattr(self, "hub_say_heard", False):
                logger.info("[operator.say] knotenpunkt: Wortlaut schon gesprochen, nicht erneut len=%d",
                            len(say_text))
            elif say_text:
                # Knotenpunkt (ein Agent/Produktentscheidung 09.11., ember-orbit-pulse-BBJ6): Delta sollte eine Agenten-say
                # sagen, sprach aber eine alte eigene Antwort (vom Filter als fremder Inhalt verworfen)
                # oder nichts, und die say galt trotzdem als "spoken". Dann der Wortlaut des Agenten.
                logger.info("[operator.say] knotenpunkt: Delta-Fassung ohne say-Inhalt, Wortlaut gesprochen len=%d",
                            len(say_text))
                self.hub_say_heard = True
                spoke = True
                parts.append(say_text)
                rec = self.hub_say_log.get(getattr(self, "hub_say_seq", None))
                if rec is not None:
                    rec["fallback"] = True
                yield clean_spoken(say_text, self.agent_name)
            quit_line = self._quit_line(parts, out, say_text, takt, items)
            if quit_line:   # nur Quittung/Wartesatz: kein Status gilt als vorgelesen (solo_read unten)
                quit_only = True
                parts.append(quit_line)
                yield clean_spoken(quit_line, self.agent_name)
        finally:
            if self._relay_say_text() and parts:   # Messung je say: Deltas Fassung(en), nur im Speicher
                rec = self.hub_say_log.get(getattr(self, "hub_say_seq", None))
                if rec is not None:
                    rec["spoken"].append("".join(parts))
            if takt and parts:
                self._note_own_status("".join(parts))
            # Zähler für solo_wake.py: der eine Agent erfährt, wie viele Sätze von Delta verworfen wurden
            self.reply_dropped_total = int(getattr(self, "reply_dropped_total", 0) or 0) + len(out.dropped)
            if not "".join(parts).strip() and out.dropped:   # Messung (Review #961)
                logger.info("[delta] antwort ganz verworfen saetze=%d gruende=%s", len(out.dropped),
                            ",".join(sorted({r.split(":", 1)[0] for r in out.drop_reasons})) or "-")
            ctx_old = getattr(out, "old_ctx", None)
            if parts and not takt and ctx_old is not None:   # Karte #9 A: alte Abgleiche nur noch gezählt
                with contextlib.suppress(Exception):
                    recent, peer_fn = ctx_old
                    heard = recent() if callable(recent) else self.operator_said
                    peer_heard = peer_fn(("say",)) if callable(peer_fn) else []
                    sents = [x for x in re.split(r"(?<=[.!?])\s+", "".join(parts)) if x.strip()]
                    n_op = sum(1 for x in sents if repeats_operator(x, heard))
                    n_peer = sum(1 for x in sents if repeats_peer(x, peer_heard))
                    if n_op:
                        logger.info("[outfilter] alter abgleich nur gezählt regel=operator saetze=%d", n_op)
                    if n_peer:
                        logger.info("[outfilter] alter abgleich nur gezählt regel=peer saetze=%d", n_peer)
            if parts:   # alles Gesprochene merken: Delta sagt nichts doppelt (Produktentscheidung 09.11.)
                self._note_own_said("".join(parts))
                spoken_all = "".join(parts).strip()
                if is_wait_line(spoken_all):   # zuletzt gesprochener Wartesatz: der nächste ist ein anderer
                    self.last_quit_line = spoken_all
            self.history.end(items)
            # Solo: Antwort auf eine Stand-Nachfrage liest den (neuen) Status vor, danach gilt
            # er als gelesen (solo.ReadOnce). Takt-Ansagen merken ihre Info selbst (StatusTakt).
            read = self.solo_read
            if (spoke and not quit_only and not takt and callable(read) and solo_mode.first_person()
                    and is_status_question(_last_user_text(items) or "")):
                read()  # nach der Antwort: Zusammenfassung im Hintergrund

    def _quit_line(self, parts: list[str], out, say_text: str | None, takt: bool, items) -> str:  # noqa: ANN001
        """Nie Stille (VH-R85, Produktentscheidung 09.12. „Ich sitz hier wieder in Stille alleine“): hat der Filter die ganze
        Antwort aus inhaltlichen Gründen verworfen (Behauptung, erfundene Weitergabe, fremder Name), sagt Delta einen
        kurzen Wartesatz, abwechselnd (varied_wait_line). Nicht bei reiner Wiederholung (dedupe) oder gedrosseltem
        Wartesatz (wait): dort ist Schweigen gewollt. Messung Prod 03.-09.12.: 76 Antworten ganz verworfen, 49 davon
        inhaltlich (claim 32, invented 14, unknown_participant 3), 27 nur dedupe/wait."""
        if "".join(parts).strip() or not getattr(out, "dropped", None) or say_text or takt:
            return ""
        reasons = {r.split(":", 1)[0] for r in getattr(out, "drop_reasons", [])}
        if not reasons - QUIET_DROP_REASONS:
            return ""
        grund = ",".join(sorted(reasons))
        # Review #1136: Wartesatz nur, wo allow() ihn zuließe (Agent bearbeitet den Turn, kein Füllwort/Stopp,
        # Delta nicht direkt angesprochen, Drossel frei), danach Drossel + Folgeansage wie beim Modell-Wartesatz.
        wait_ok = getattr(out, "wait_ok", None)
        if callable(wait_ok) and wait_ok():
            _line, who = turn_wait_line(_last_user_text(items) or "", self.operator_names, self.last_operator)
            line = varied_wait_line(who, getattr(self, "last_quit_line", None))
            self.last_quit_line = line
            out.note_wait()
            logger.info("[delta] antwort ganz verworfen, wartesatz gesprochen gruende=%s", grund)
            return line
        thr = self.wait_throttle
        # Nur die Drossel unter 20 s erlaubt Stille (Nachprüfung ein Agent N1: allowed() ist auch nach 30 s ohne neuen
        # Inhalt falsch, das ergab 1 Wartesatz + 3× Stille, die Lage vom 09.12.)
        if thr.last is not None and thr.clock() - thr.last < thr.gap_s:
            logger.info("[delta] antwort ganz verworfen, still (wartesatz gedrosselt) gruende=%s", grund)
            return ""
        text = _last_user_text(items) or ""
        if is_filler(text):   # reines Füllwort („Ähm.“): nichts zu quittieren
            logger.info("[delta] antwort ganz verworfen, still (fuellwort) gruende=%s", grund)
            return ""
        if is_question(text) or self._delta_addressed(items):   # N2: kein „Okay.“, das wie ein Ja klingt
            logger.info("[delta] antwort ganz verworfen, neutral gesprochen gruende=%s", grund)
            return call_lang.pick(QUIT_NEUTRAL, QUIT_NEUTRAL_EN)
        logger.info("[delta] antwort ganz verworfen, quittung gesprochen gruende=%s", grund)
        return QUIT_ACK   # kein Agent am Turn oder Stopp: Quittung ohne Versprechen

    def _own_status_repeat(self, sentence: str) -> bool:
        """Inhabers Regel (Timo/Team 10.11.): dieselbe Info nie doppelt, per Inhalt, ohne Zeitfenster: ein
        eigener Satz fällt nur weg, wenn er fast wörtlich in diesem Call schon kam (Review AGT-R36: callweit,
        sonst käme die Schleife aus ember-orbit-pulse 09.11. über Nutzer-Turns wieder durch)."""
        key = norm_own(sentence)
        hit = (bool(key) and not _HANDOFF_FULL.match(key) and len(_stems(key)) >= OWN_MIN_STEMS
               and key in getattr(self, "own_said_set", set()))   # kurze Sätze („Verstehe, Inhaber.“) nie
        if hit:
            logger.info("[outfilter] dedupe quelle=eigener_stand")
        return hit

    def _relay_say_text(self) -> str | None:
        """Text der Agenten-say, die Delta im Knotenpunkt gerade selbst formuliert (sonst None)."""
        if not getattr(self, "hub_relaying", 0):
            return None
        t = " ".join(str(getattr(self, "hub_say_text", "") or "").split())
        return t or None

    def _off_relay(self, sentence: str) -> bool:
        """Satz einer Knotenpunkt-Fassung, dessen Inhalt nicht aus der say stammt (etwa eine alte eigene
        Antwort), fällt weg. Kurze Sätze ohne Inhaltsbegriffe bleiben."""
        say = self._relay_say_text()
        if not say:
            return False
        from .outfilter import dedupe_threshold  # noqa: PLC0415

        if len(_stems(sentence)) < 2:
            return False
        # Anteil der Inhaltsbegriffe des Satzes, die in der say stehen (Schwelle der bestehenden Dedupe):
        # eine alte Antwort zum selben Thema teilt nur einzelne Begriffe ("Kunden", "einzeln")
        return not say_covered(sentence, [say], dedupe_threshold())

    def _last_own_question(self) -> str | None:
        """Deltas letzter eigener Satz, wenn er eine Frage war ("Soll Timo die Datei ansehen?"), sonst
        None. Für die Weitergabe nach einer Zusage: ein "Ja." der Person sagt dem Agenten allein nichts."""
        # Folgepunkt ein Agent #1049, live 07.12.: 4 Weitergaben über das Netz, alle mit frage_len=0. Delta fragt
        # und hängt noch einen Satz an ("Soll ein Agent das ansehen? Sag einfach Bescheid."); dann war der letzte
        # Satz keine Frage und sie ging verloren. Jetzt: die letzte Frage in Deltas letzter Antwort.
        reply = getattr(self, "own_last_reply", None)
        if reply is None:   # noch keine Antwort gemerkt: wie bisher der letzte Satz
            last = next((s for s in reversed(self.own_said) if s and s.strip()), None)
            reply = [last] if last else []
        return next((s.strip() for s in reversed(reply) if s.strip().endswith("?")), None)

    def _note_own_said(self, text: str) -> None:
        sents = [x.strip() for x in re.split(r"(?<=[.!?])\s+", (text or "").strip()) if x.strip()]
        if sents:
            self.own_last_reply = sents   # Deltas letzte ganze Antwort (für _last_own_question)
        for sent in re.split(r"(?<=[.!?])\s+", (text or "").strip()):
            if sent.strip():
                self.own_said.append(sent.strip())
                if not hasattr(self, "own_said_set"):
                    self.own_said_set = set()
                self.own_said_set.add(norm_own(sent))   # O(1), ohne Grenze

    def _own_said_repeat(self, sentence: str) -> bool:
        """Hat Delta das in diesem Call schon gesagt? Inhaltlich (Kernbegriffe wie die Dedupe),
        ohne Zeitfenster (Inhabers Regel gegen stumpfe Limits): ember-orbit-pulse-BBJ6, 09.11., sechsmal
        "Milan trägt die Daten jetzt direkt ein ...", auch direkt nach "Tut mir leid, das war ein
        Fehler von mir"."""
        key = norm_own(sentence)
        hit = (bool(key) and not _HANDOFF_FULL.match(key) and len(_stems(key)) >= OWN_MIN_STEMS
               and key in getattr(self, "own_said_set", set()))   # kurze Sätze („Verstehe, Inhaber.“) nie
        if hit:
            logger.info("[outfilter] dedupe quelle=eigener_satz")
        return hit

    def _note_own_status(self, text: str) -> None:
        for sent in re.split(r"(?<=[.!?])\s+", (text or "").strip()):
            if sent.strip():
                self.own_status.append((time.monotonic(), sent.strip()))
                self.own_said.append(sent.strip())
                if not hasattr(self, "own_said_set"):
                    self.own_said_set = set()
                self.own_said_set.add(norm_own(sent))   # O(1), ohne Grenze

    def _transcript_turn(self, items: list) -> str | None:
        """Fester Antwortsatz auf eine Verlaufsfrage (transcriptask.answer), sonst None."""
        from .transcriptask import answer  # noqa: PLC0415

        try:
            return answer(items, list(self.operator_said), self.operator_said_by)
        except Exception as e:  # noqa: BLE001
            logger.warning("[transcript-ask] %s", type(e).__name__)
            return None

    def _update_turn(self, items: list) -> str | None:
        """Fester Antwortsatz auf eine Update-Bitte zu einem Thema/Helfer (update_answer), sonst None."""
        fn = self.update_answer
        text = _last_user_text(items)
        if not callable(fn) or not isinstance(text, str):
            return None
        try:
            return fn(text)
        except Exception as e:  # noqa: BLE001
            logger.warning("[update-ask] %s", type(e).__name__)
            return None

    def _board_turn(self, items: list) -> bool:
        """Fragt der letzte Nutzer-Turn nach Board-Inhalten (boardread.asks_board)?"""
        return asks_board(_last_user_text(items))

    def _delta_addressed(self, items: list) -> bool:
        """Spricht der letzte Nutzer-Turn Delta direkt an (addressing.py, Code entscheidet)?"""
        from .addressing import addressed  # noqa: PLC0415

        text = _last_user_text(items)
        if not text:
            return False
        try:
            return bool(addressed(text, list(getattr(self, "operator_names", []) or []))["delta"])
        except Exception:  # noqa: BLE001
            return False

    def _claim_check(self, sentence: str) -> tuple[str, str]:
        """claimcheck für Solo und Normal: Erledigt-Karten frisch einlesen, dann prüfen."""
        cards = self.claim_cards
        if callable(cards):
            try:
                self.claim_evidence.add_cards(cards())
            except Exception as e:  # noqa: BLE001
                logger.debug("[claimcheck] %s", e)
        humans = None
        fn = getattr(self, "claim_humans", None)
        if callable(fn):
            with contextlib.suppress(Exception):
                humans = fn()
        res = claim_check(sentence, self.claim_evidence, en=call_lang.is_en(),
                          abilities=getattr(self, "abilities", None), people=self._people_labels(),
                          humans=humans)
        belege = getattr(self, "wissen_belege", None)
        if (res[1] == "unbacked" and belege and belege[0] == int(getattr(self, "user_turn_seq", 0) or 0)):
            from .wissen import eng_aus  # noqa: PLC0415

            if eng_aus(sentence, belege[1]):   # Antwort aus dem Wissen (Absage-Netz ohne Agent), eng am Treffer
                logger.info("[claimcheck] beleg wissen, satz eng aus treffer len=%d", len(sentence))
                return sentence, "ok"
        return res

    def _people_labels(self) -> list[str] | None:
        """Labels der Teilnehmerliste (None = noch unbekannt, dann keine Namensprüfung)."""
        fn = getattr(self, "claim_people", None)
        try:
            return fn() if callable(fn) else None
        except Exception:  # noqa: BLE001
            return None

    def _speech_filter(self, items: list, *, takt: bool = False, to_delta: bool = False,
                       announce: bool = False) -> SpeechFilter:
        """Filter für diese Antwort (outfilter.py). Wartesatz nur, wenn ein Operator den Turn
        bearbeitet (operator_handling; ohne Handler: wie bisher ja), der Nutzer mehr als
        Füllwörter/Stopp sagte und die Drossel ihn erlaubt; in einer Status-Takt-Ansage nie."""
        text = _last_user_text(items)
        ch = getattr(self, "na_chain", None)
        if isinstance(ch, dict) and not takt and is_filler(text or ""):
            # Turn nur aus Füllwörtern ("Ähm."): unterbricht die Kette ohne Agent nicht (Zweitreview #1152), sonst käme
            # der ehrliche Satz direkt zweimal hintereinander
            from .deltaroute import chain_follows  # noqa: PLC0415

            seq = int(getattr(self, "user_turn_seq", 0) or 0)
            if chain_follows(seq, ch.get("seq")):
                ch["seq"] = seq

        def allow() -> bool:
            if takt or to_delta:  # Delta direkt angesprochen: er antwortet selbst, kein Wartesatz
                return False
            handling = getattr(self, "operator_handling", None)
            busy = handling() if callable(handling) else True
            return wait_allowed(self.wait_throttle, bool(busy), text)

        # Dedupe: nicht in Takt-Ansagen (eigene Abdeckung TAKT_COVERED) und nicht, wenn der
        # Nutzer ausdrücklich um Wiederholung oder ums Vorlesen bittet, nach dem Stand fragt oder
        # Delta direkt anspricht (antwortet aus dem Status; Live-Beleg 21.10. onyx-calm-lumen-G3AW:
        # Vorlese-Bitte, fünf Sätze als Wiederholung verworfen, Delta stumm). Proaktiv gilt es weiter.
        recent = self.operator_recent
        # Knotenpunkt: Delta spricht gerade die Mitteilung eines Agenten (operator.say als Kontext);
        # die steht schon in operator_said, die Dedupe verwarf sonst genau diese Fassung
        # (clear-pulse-bold-ZBLH 06.11.: "dedupe verworfen", say-Status trotzdem "spoken")
        relaying = bool(getattr(self, "hub_relaying", 0))
        asked = (asks_repeat(text) or asks_readout(text) or is_status_question(text or "") or to_delta
                 or relaying)
        # Antworten an die Person: KEIN unscharfer Abgleich mehr gegen Agenten-Aussagen (Produktentscheidung 11.11., Karte #9 A,
        # amber-amber-clear-CPV5: 8 von 15 Verwürfen, darunter zweimal die Antwort auf seine E-Mail-Frage). Wo er
        # gegriffen hätte (nicht Takt, nicht asked), wird nur gezählt (_clean_stream). Exakter Eigen-Dedupe bleibt.
        old_ctx = None if (takt or asked) else (recent, self.peer_recent)
        repeats = None
        if takt:   # Takt/Stream: nie einen Stand-Satz der letzten 5 Min. wiederholen
            repeats = self._own_status_repeat
        # Eigene Sätze nie doppelt (Produktentscheidung 09.11., ember-orbit-pulse-BBJ6): gilt auch, wenn Delta direkt
        # angesprochen ist, eine Agenten-Mitteilung spricht oder nach dem Stand gefragt wird; nur eine
        # echte Bitte um Wiederholung oder ums Vorlesen hebt es auf.
        # delta.tell (calm-lucid-cobalt 10.11.): eine Sprechanweisung des eigenen Agenten wird nie als
        # Wiederholung verworfen (outfilter "dedupe verworfen: len=162", Status trotzdem "spoken")
        telling = bool(getattr(self, "hub_telling", 0))
        if telling:
            repeats = None
        elif asks_repeat(text) or asks_readout(text):
            # Bitte um Wiederholung oder ums Vorlesen: die Eigen-Dedupe ruht, aber die Knotenpunkt-Prüfung
            # NIE (ein Agent/Produktentscheidung 07.12., lucid-flux-flux-J34G seq=211: say mit 66 Zeichen, Delta sprach 126
            # Zeichen eigenen Text unter dem Namen des Agenten, weil diese Ausnahme auch _off_relay
            # abschaltete). Was nicht aus der say stammt, fällt weg, dann spricht der Rückfall den Wortlaut.
            # Der Takt-Schutz (repeats von oben: nie ein Stand-Satz doppelt) bleibt dabei wie bisher bestehen.
            base_r = repeats

            def repeats(s: str, b=base_r) -> bool | str:  # noqa: ANN001
                if self._off_relay(s):
                    return "dedupe:relay_hub"
                return "dedupe:own_status" if (b is not None and b(s)) else False
        else:
            base = repeats

            def repeats(s: str, b=base) -> bool | str:  # noqa: ANN001
                if self._own_said_repeat(s):
                    return "dedupe:own_sentence"
                if self._off_relay(s):   # Knotenpunkt: Satz nicht aus der Agenten-Ansage (Grund sichtbar, 15.11.; englische Kennung, die Seite zeigt sie in DE und EN)
                    return "dedupe:relay_hub"
                return "dedupe:own_status" if (b is not None and b(s)) else False
        # Selbstprüfung (selfcheck.py, Live-Call 21.10.): was ein anderer Agent (operator.say) oder
        # ein Helfer (Activity/Board) in den letzten 90 s gemeldet hat, sagt Delta nicht noch einmal;
        # schon ab zwei Kernbegriffen. Gleiche Ausnahmen wie die Dedupe oben (Takt, Wiederholungs-,
        # Vorlese-, Stand-Frage, Delta direkt angesprochen): dort antwortet Delta.
        peer_fn = self.peer_recent
        del peer_fn
        peer = None   # Karte #9 A (11.11.): auch der Peer-Abgleich (ab 2 Begriffen) verwirft nichts mehr, nur gezählt
        def waited() -> None:
            self.wait_throttle.waited()
            hold = getattr(self, "on_hold_line", None)  # conversation.StillOnIt (Handler)
            if callable(hold):
                hold(None)

        def allow_route() -> bool:   # "keine Informationen" -> "Ich prüfe das gerade." (nie im Takt)
            return not takt and self.wait_throttle.allowed()

        def handoff() -> str | None:   # Absage -> letzter Nutzerwunsch an den Agenten (nie im Takt)
            fn = self.refusal_handoff
            if not (callable(fn) and not takt and isinstance(text, str) and text.strip()):
                return None
            return fn(text, frage=self._last_own_question())   # auch bei einer Absage: worauf die Person antwortet

        def handoff_promise() -> str | None:   # leere Zusage -> Deltas Frage + Antwort der Person an den Agenten
            fn = self.refusal_handoff
            if not (callable(fn) and not takt and isinstance(text, str) and text.strip()):
                return None
            return fn(text, grund="zusage", frage=self._last_own_question())

        def handoff_grund(grund: str) -> str | None:   # erfunden / wiederholt: dieselbe Stelle entscheidet
            fn = self.refusal_handoff
            if not (callable(fn) and not takt and isinstance(text, str) and text.strip()):
                return None
            return fn(text, grund=grund)

        filt = SpeechFilter(allow_wait=allow, on_wait=waited, allow_route=allow_route,
                            on_content=self.wait_throttle.content,
                            operator_said=lambda: self.operator_said, repeats=repeats,
                            solo=solo_mode.first_person, peer_repeats=peer,
                            claims=self._claim_check, stand_line=self._stand_line,
                            handoff=handoff, handoff_ok=self._handoff_fresh, handoff_in_solo=delta_hub_on,
                            handoff_done=self._handoff_this_turn,
                            handoff_promise=handoff_promise, handoff_grund=handoff_grund,
                            keep_stand=announce,
                            on_drop=lambda why, core: (self.on_filtered(why, core)
                                                       if callable(getattr(self, "on_filtered", None)) else None))
        # Zähler-Kontext je Filter (je Antwort), nicht an der Instanz (Review #961); telling wie früher ausgenommen
        filt.old_ctx = None if telling else old_ctx
        return filt

    def note_handoff(self, line: str, who: str | None = None) -> None:
        """Satz nach einer echten Weitergabe merken (ask_agent bzw. Absage-Netz). `who`: Ziel, damit
        claimcheck "an <who> weitergegeben" als belegt sieht (Team 09.11.)."""
        from .claimcheck import note_handed  # noqa: PLC0415

        note_handed(who)
        now = time.monotonic()
        # an wen in welchem Nutzer-Turn zuletzt echt weitergereicht wurde (_handoff_this_turn)
        self.handoff_last = (" ".join((who or "").split()), int(getattr(self, "user_turn_seq", 0) or 0), now)
        self.handoff_lines = {k: t for k, t in self.handoff_lines.items() if now - t <= HANDOFF_FRESH_S}
        self.handoff_lines[" ".join(line.split()).casefold()] = now

    def handoff_target_this_turn(self) -> str | None:
        """Label, an das in DIESEM Nutzer-Turn schon echt weitergereicht wurde, sonst None. Der Turn zählt über
        user_turn_seq (der Worker erhöht ihn je fertigem Turn der Person); ein neuer Turn deckt nichts mehr."""
        last = getattr(self, "handoff_last", None)
        if not last:
            return None
        who, seq, at = last
        if seq != int(getattr(self, "user_turn_seq", 0) or 0) or time.monotonic() - at > HANDOFF_FRESH_S:
            return None
        return who or None

    def _handoff_this_turn(self, sentence: str) -> bool:
        """Darf Delta diesen Weitergabe-Satz sagen, weil er in diesem Turn schon echt weitergereicht hat? Nur,
        wenn der Satz keinen ANDEREN Teilnehmer nennt als den, an den es ging: "Ich gebe das an Milan weiter"
        nach einer Weitergabe an Timo bleibt eine erfundene Zusage."""
        who = self.handoff_target_this_turn()
        if not who:
            return False
        from .deltaroute import names_target  # noqa: PLC0415

        return not any(names_target(sentence, p) for p in (self._people_labels() or [])
                       if p and " ".join(p.split()).casefold() != who.casefold())

    def _handoff_fresh(self, sentence: str) -> bool:
        """Ist `sentence` ein Satz, den eine Weitergabe in den letzten HANDOFF_FRESH_S zurückgab?"""
        at = self.handoff_lines.get(" ".join(sentence.split()).casefold())
        return at is not None and time.monotonic() - at <= HANDOFF_FRESH_S

    def _stand_line(self) -> str | None:
        """Stand-Satz aus den offenen Entscheidungen (deltarole.py), None ohne offene."""
        fn = getattr(self, "open_stand_line", None)
        try:
            return fn() if callable(fn) else None
        except Exception:  # noqa: BLE001
            return None

    def tts_node(self, text, model_settings):  # noqa: ANN001, ANN201
        """Normal: wie livekits Default, aber jeder fertige Satz geht sofort an die TTS
        (ttsflush.py: der Satz-Tokenizer hielt den ersten Satz bis zum Ende der LLM-Antwort).
        VOICEHOOK_TTS_SENTENCE_FLUSH=0: livekit-Default."""
        if ttsflush.enabled():
            text = ttsflush.sentence_spacer(text)
        return Agent.default.tts_node(self, text, model_settings)

    async def transcription_node(self, text, model_settings):  # noqa: ANN001, ANN201
        """Live: Geminis Ausgabe-Transkript läuft hier durch (agent_activity 1.8.3,
        _realtime_generation_task_impl). Ist ein Agent im Raum und fordert Delta zum Einladen
        einer KI auf (outfilter.is_invite_pitch), meldet der Knoten das EINMAL je Antwort
        (on_invite_pitch bricht ab und loggt). Text bleibt unverändert."""
        handle = _speech_handle_ctx(self)

        def tap(chunk: object) -> None:
            cb = self.on_agent_text
            if callable(cb) and chunk:
                try:
                    cb(handle, str(chunk))
                except Exception as e:  # noqa: BLE001
                    logger.debug("[agent-text tap] %s", e)

        notice = None
        with contextlib.suppress(Exception):
            notice = live_notice_text(self.session)
        if notice is not None:
            # Angewiesene Ansage (speak_notice, Live): der feste Text statt Geminis oft
            # bruchstückhafter Ausgabe-Transkription; Geminis Teile werden verworfen. Ohne
            # einen einzigen Teil nur, wenn wirklich gesprochen wurde (Zustand speaking).
            sent = False
            async for _chunk in text:
                if not sent:
                    sent = True
                    tap(notice)
                    yield notice
            if not sent and getattr(self.session, "agent_state", None) == "speaking":
                sent = True
                tap(notice)
                yield notice
            if sent:
                logger.info("[live-transcript] Ansage-Text eingesetzt len=%d", len(notice))
            return
        seen, said, hit, refused = "", "", False, False
        leak_buf, leaked, mute = "", False, False
        num_buf, numbered = "", False
        async for chunk in text:
            if not leaked and callable(self.on_prompt_leak):
                leak_buf = (leak_buf + str(chunk))[-600:]
                if leaks_prompt(leak_buf, prompt_corpus()):
                    leaked = True
                    logger.info("[prompt-leak] Live-Antwort abgebrochen len=%d", len(leak_buf))
                    mute = bool(self.on_prompt_leak())
            if not numbered and not mute and callable(self.on_number_list):
                num_buf = (num_buf + str(chunk))[-300:]
                if speaks_number_list(num_buf):
                    numbered = True
                    logger.info("[numlist] Live-Antwort abgebrochen len=%d", len(num_buf))
                    mute = bool(self.on_number_list())
            if mute:   # Leak nie in die Mitschrift
                continue
            if not hit:
                guard = self.invite_guard
                if callable(guard) and guard():
                    seen = (seen + str(chunk))[-400:]
                    if is_invite_pitch(seen):
                        hit = True
                        cb = self.on_invite_pitch
                        if callable(cb):
                            cb(seen)
            if not refused and callable(self.on_refusal) and not solo_mode.first_person():
                said = (said + str(chunk))[-400:]
                if says_cannot(said):   # Solo: "ich" ist der Agent, ehrlicher Stand bleibt (Review #517)
                    refused = True
                    self.on_refusal()
            tap(chunk)
            yield chunk

    def _emit_visual(self, tags: TagStripper) -> None:
        """Erst der Nutzer-Turn (uemo), dann Deltas Turn (emo, shape). Nie die Antwort stören."""
        cb = self.on_visual
        if cb is None:
            return
        for payload in turn_payloads(tags):
            try:
                cb(payload)
            except Exception as e:  # noqa: BLE001
                logger.debug("[vh.visual] %s", e)

    def stt_node(self, audio, model_settings):  # noqa: ANN001, ANN201
        finalize: dict | None = None
        if self.gate is not None:
            # Filter schließt -> Finalize auf dem Stream (gate.py, P1 23.10.)
            finalize = {"pending": False,
                        "on_gate_close": lambda: (ds := getattr(self, "delta_stream", None)) and ds.on_gate_closed()}
            self.stt_finalize = finalize
            events = _gated_stt(self, self.gate, audio, model_settings, finalize)
        else:
            events = Agent.default.stt_node(self, audio, model_settings)
        if self.speakers is not None:
            events = self.speakers.filter(self._echo_filter(events))
        else:
            events = self._echo_filter(events)
        if events is None:
            return None
        # Immer einhängen, Liste je Ereignis frisch lesen: vocab_fix kann sich im Call ändern
        # (Operator fügt Vokabular hinzu, worker.py _vocab_reload). Ohne Liste unverändert.
        return _note_finals(_fix_events(events, self._vocab_apply), finalize)

    def _echo_filter(self, events):  # noqa: ANN001, ANN202
        """Echo eigener Ausgabe (echo.py) vor dem Hauptsprecher-Filter verwerfen: zählt sonst als
        Fremdsprecher-Sprechzeit und kippt den Hauptsprecher (P1 23.10., lucid-vivid-nova-Z3WT)."""
        if events is None or self.echo is None:
            return events
        return self.echo.filter(events)

    def _vocab_apply(self, text: str) -> str:
        fix = self.vocab_fix
        return fix(text) if fix else text

    async def on_user_turn_completed(self, *args, **kwargs) -> None:  # noqa: D401, ANN001
        """Delta-Strom (deltastream.py): jedes Update kommt als eigener Commit hierher. Erledigt ein
        fester Befehl den Turn (StopResponse), ist er zu und geht an die Operatoren; sonst entscheidet
        Delta in llm_node, ob er zu ist."""
        from .solo_wake import mark_reply  # noqa: PLC0415

        mark_reply(self)   # Turn-Nummer, auf die diese Antwort antwortet; erben Antwort und Werkzeuge (solo_wake)
        ds = getattr(self, "delta_stream", None)
        if ds is None:
            return await self._user_turn_completed(*args, **kwargs)
        try:
            await self._user_turn_completed(*args, **kwargs)
        except StopResponse:
            ds.unclaim()
            ds.close("befehl")
            raise
        ds.mark(kwargs.get("new_message", args[1] if len(args) > 1 else None))

    async def _user_turn_completed(self, *args, **kwargs) -> None:  # noqa: ANN001
        msg = kwargs.get("new_message", args[1] if len(args) > 1 else None)
        from . import eotsemantic

        stream = getattr(self, "delta_stream", None) is not None
        eotsemantic.HINT.reset_turn()  # Turn ist zu: kurze-Antwort-Regel gilt für den nächsten neu
        # Normal-Modus: gesammelte Nutzer-Finals jetzt als EIN Turn an die Operatoren (worker.py).
        # Delta-Strom: erst wenn der Turn zu ist (deltastream.DeltaStream.close)
        user_turn = getattr(self, "operator_user_turn", None)
        if callable(user_turn) and not stream:
            user_turn()
        turn_done = getattr(self, "operator_turn_done", None)
        if callable(turn_done):  # Wartesatz-Drossel: nächstes Sprechen beginnt einen neuen Turn
            turn_done()
        # Stopp-Absicht ("erledigt", "reicht", "hör auf"; userstop.py, Code entscheidet):
        # Agentensätze verwerfen, Besitzer melden. Reiner Stopp-Turn: knappes "Alles klar."
        # und keine eigene Antwort; "Erledigt, und ..." beantwortet Delta danach normal.
        stop = getattr(self, "operator_user_stop", None)
        text = getattr(msg, "text_content", None)
        if self.echo is not None and isinstance(text, str):
            self.echo.user_turn(text)   # echter Turn: ältere Ausgaben altern (echo.py)
        # "Delta, hör nur zu" / "du kannst wieder reden" (humanstate.listen_intent): den Schalter setzt der
        # Worker (nur Inhaber, signiert); Delta antwortet nicht. Delta hört nur zu: keine Antwort, kein
        # Wartesatz, kein "Mhm"; der Satz bleibt im Verlauf und geht als Text an die Agenten (Karte XXXXXXXX).
        if isinstance(text, str) and listen_intent(text):
            if msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            logger.info("[delta-gate] Befehl nur zuhören (%s): Delta schweigt", listen_intent(text))
            raise StopResponse()
        if getattr(self, "listen_only", False) is True:
            if msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            logger.info("[delta-gate] Delta hört nur zu: schweigt")
            raise StopResponse()
        # Call-Sprache umschalten ("sprich Deutsch", "switch to English"; langswitch.py, Code
        # entscheidet): Worker stellt STT/TTS/Prompt um und bestätigt fest, keine LLM-Antwort.
        # Vor der Anrede-Prüfung: gilt auch ohne Agent im Raum (Bug 17.10., ALK2).
        lang_cmd = getattr(self, "operator_lang_voice", None)
        if callable(lang_cmd) and isinstance(text, str) and lang_cmd(text):
            if msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            raise StopResponse()
        # Decision Board per Sprache ("Daumen hoch für zwei"; decisions.py, Code entscheidet):
        # fester Bestätigungssatz von Delta statt einer LLM-Antwort, Äußerung bleibt im Verlauf.
        decide = getattr(self, "operator_decision", None)
        if callable(decide) and isinstance(text, str) and decide(text):
            if msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            raise StopResponse()
        # Anrede (addressing.py): wer angesprochen ist, antwortet zuerst. Delta angesprochen:
        # erst der Hook des Regler-Agenten (Takt, Panels, Status), bedient er den Turn,
        # keine LLM-Antwort; sonst antwortet Delta, die Operator-Queue wartet (Vorrang).
        address = getattr(self, "operator_address_turn", None)
        addressed_ = address(text) if callable(address) and isinstance(text, str) else None
        if addressed_ and addressed_.get("delta"):
            hook = getattr(self, "on_delta_addressed", None)
            if callable(hook) and hook(text):
                if msg is not None:
                    with contextlib.suppress(Exception):
                        self._chat_ctx.items.append(msg)
                raise StopResponse()
        # Status-Takt umstellen ("jede Minute", "Updates aus"; statustakt.py, Code entscheidet):
        # fester Bestätigungssatz statt einer LLM-Antwort, Äußerung bleibt im Verlauf.
        takt = getattr(self, "operator_status_takt", None)
        if callable(takt) and isinstance(text, str) and takt(text):
            if msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            raise StopResponse()
        # Statusboard/Aktivitätslog per Sprache öffnen/schließen (uivoice.py, Code
        # entscheidet): Datenpaket an die Menschen + fester Bestätigungssatz.
        ui = getattr(self, "operator_ui_voice", None)
        if callable(ui) and isinstance(text, str) and ui(text):
            if msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            raise StopResponse()
        # An einen Helfer adressiert (Produktentscheidung 21.10., addressing.helper_addressed): der Satz geht in
        # dessen Relay-Inbox (bridge/CLI), Delta antwortet nicht selbst inhaltlich. Mehrdeutig:
        # address_turn hat schon "Meinst du A oder B?" gesagt.
        if addressed_ and (addressed_.get("helper") or addressed_.get("helper_ambiguous")):
            if msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            raise StopResponse()
        # Ein Mensch im Raum beim Namen angesprochen (Anrede, nicht Erwähnung), weder Delta noch ein Agent
        # (Kundentermin 09.12.: "Anna, ..." an die Kundin, Delta: "Moment, ich schau kurz."): Delta schweigt.
        if addressed_ and addressed_.get("human"):
            if msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            logger.info("[delta-gate] Mensch angesprochen: Delta schweigt")
            raise StopResponse()
        # Agent angesprochen, nicht Delta (Produktentscheidung 21.10.: "Router, siehst du Deltas Output?" ->
        # Delta: "gehört nicht zum Thema"): Delta schweigt ganz, keine Bestätigung, kein
        # Wartesatz; der Agent hat den Satz in `next` und antwortet selbst.
        # Delta-Strom: kein Gate, Delta entscheidet selbst ([router] = schweigen und übergeben, VH-R63)
        agent_turn = bool(addressed_ and addressed_.get("agent") and not addressed_.get("delta")
                          and not (addressed_.get("agent_by") == "mention" and _asks_delta(text))
                          and not stream)
        # "Delta, halt die Klappe" / "sei still": Delta schweigt, keine Quittung (Live 27.10.)
        if isinstance(text, str) and mute_intent(text):
            if msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            logger.info("[delta-gate] Delta soll still sein: schweigt")
            raise StopResponse()
        # Stopp-Befehle gehen im Faden (by=context) weiter an den Stopp-Pfad unten
        if (agent_turn and addressed_.get("agent_by") == "context" and isinstance(text, str)
                and stop_intent(text)):
            agent_turn = False
        self._agent_turn_text = text if agent_turn else None   # llm_node: Deltas Antwort auf diesen Turn wird verworfen
        if agent_turn:
            if msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            logger.info("[delta-gate] Agent angesprochen (by=%s): Delta schweigt", addressed_.get("agent_by") or "name")
            raise StopResponse()
        kind = stop_intent(text) if callable(stop) and isinstance(text, str) else None
        short = kind == "short"
        if kind and stop(ack=short and not self.strict) and short:
            if not self.strict and msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            raise StopResponse()
        if self.strict:
            raise StopResponse()
        # Wahrnehmungsfrage ("hörst du mich", "bist du da"; delta_turn.perception_answer, Live 27.10.):
        # fester Satz von Delta, nie ask_agent, nie über den Router; Äußerung bleibt im Verlauf.
        percept = getattr(self, "operator_perception", None)
        if callable(percept) and isinstance(text, str) and percept(text):
            if msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            raise StopResponse()
        # Vorrang vor Delta: liegt eine Operator-Aussage in der Queue (z. B. der Rest, den
        # dieser Nutzer-Turn gerade abgebrochen hat), keine eigene Antwort, die Queue
        # spielt. Die Nutzeräußerung bleibt im Verlauf (StopResponse verwirft sie sonst).
        pending = getattr(self, "operator_say_pending", None)
        delta_first = bool(addressed_ and addressed_.get("target") == "delta")
        # Update zu einem Thema/Helfer (updateask.py, Live-Bug 21.10.): Delta antwortet selbst aus
        # dem Board (llm_node), keine Sofort-Bestätigung, kein Warten auf die Queue
        if not delta_first and isinstance(text, str) and callable(self.update_answer):
            with contextlib.suppress(Exception):
                delta_first = self.update_answer(text) is not None
        # Sofort-Bestätigung (turnack.py, Produktentscheidung 20.10.): Turn geht an den Agenten -> genau
        # EINE kurze inhaltsbezogene Bestätigung, vor einer wartenden Operator-say, nie über
        # eine laufende Äußerung; danach keine eigene Antwort (Delta wartet auf den Agenten).
        ack = getattr(self, "operator_turn_ack", None)
        to_delta = bool(addressed_ and addressed_.get("delta"))
        if (not stream and not delta_first and not to_delta and callable(ack) and isinstance(text, str)
                and ack(text)):   # Delta-Strom: Rückmeldung entscheidet Delta selbst ([kurz])
            if msg is not None:
                with contextlib.suppress(Exception):
                    self._chat_ctx.items.append(msg)
            raise StopResponse()
        sack = getattr(self, "operator_stream_ack", None)
        ds_ = getattr(self, "delta_stream", None)
        if (stream and not delta_first and not to_delta and callable(sack) and isinstance(text, str)
                and not (ds_ is not None and ds_.continues(text))):
            with contextlib.suppress(Exception):
                sack(text, getattr(ds_, "started_at", None))   # einmal je Strom-Turn; Delta entscheidet danach
        if not delta_first and callable(pending) and pending():
            # Seit 22.10. (Inhaber: Delta antwortet auf jeden Menschen-Turn): die Queue spielt
            # zuerst, Delta wartet in llm_node (_after_operator) und antwortet danach selbst.
            logger.info("[operator.say] Queue zuerst, Delta antwortet danach")
        # auto mode: fall through → the LLM answers from its persona (knowledge transfer).


@dataclass
class RelayHandlers:
    """Resolved handlers for unit-test introspection."""

    on_say: callable
    on_persona: callable
    on_mode: callable
    on_interrupt: callable
    on_inject: callable
    is_operator_speech: callable = None  # (handle, text) -> bool, für Transkript-Farben
    operator_text_for: callable = None   # (handle) -> str | None: voller Operator-Text (Sprechbeginn)
    operator_owner_for: callable = None  # (handle, text) -> Identität des Operators | None
    operator_ref_for: callable = None    # (handle) -> geprüfter Bezug {kind, id, n?} | None (sayref.py)
    on_agent_presence: callable = None   # async (present, name=None): Werksrolle aus/an
    on_status: callable = None           # operator.status: Board ersetzen (rate-limited)
    on_user_text: callable = None        # async (text): Nachfrage nach dem Stand -> status_request
    on_alive: callable = None            # operator.alive: Lebenszeichen des Agenten
    check_reach: callable = None         # async (): erreichbar/unerreichbar neu bewerten (Takt)
    on_user_state: callable = None       # (ev|state): Operator-Queue wartet, solange er spricht
    on_activity: callable = None         # operator.activity: Feed ersetzen (rate-limited)
    on_user_transcript: callable = None  # (ev): Live: Nutzer-Turn offen (interim) / zu (final)
    on_participants: callable = None     # async (people, events, info=None): Teilnehmerliste + Join/Leave
    on_sessions: callable = None         # async (sessions): Sessions im Call [(Name, Thema)] (delta.sessions)
    status_takt_tick: callable = None    # (): Status-Takt prüfen (Worker, je statustakt.POLL_S)
    is_takt_command: callable = None     # (text) -> bool: Takt-Umstellung (nicht an Operatoren)
    on_takt: callable = None             # delta.takt vom Browser: Regler-Stufe (statustakt.set_stage)
    takt_publish: callable = None        # async (dest=None): Regler-Stand an Menschen
    on_tell: callable = None             # delta.tell: Sprechanweisung des eigenen Haupt-Agenten (delta_tell.py)
    tells_abort: callable = None         # (reason) -> int: offene Anweisungen beim Call-Ende ablehnen
    tell_after: callable = None          # (key, handle): Status nach der Wiedergabe (Test-Zugang)
    tell_audio: callable = None          # (handle): Ton lief für diesen Handle (Test-Zugang, sonst on_agent_state)
    relang: callable = None              # async (lang): Call-Sprache gewechselt, Prompt neu (langswitch.py)
    is_ui_command: callable = None       # (text) -> bool: Panels per Sprache (nicht an Operatoren)
    fresh_update: callable = None        # (op=None) -> str | None: Turn-Instruktion aus frischer Aktivität
    quota_drop: callable = None          # (why) -> int: Kontingent aus, says dropped reason quota
    set_decisions: callable = None       # (source): Solo, offene Entscheidungen (decisions.Hub)
    set_decision_board: callable = None  # (source): () -> offene decisions.Item, Hintergrund für Delta
    decision_snapshot: callable = None   # (op, sender) -> str: Stand des Anlegers (decisions.Hub.snapshot_for)
    helper_boards: callable = None       # () -> [Helfer-Board] für decisions.RPC_LIST `boards` (Operatoren)
    helper_owners: callable = None       # () -> [{from, name, by, owner_agent}] nur für das Kanban (10d)
    decisions_changed: callable = None   # async (): Entscheidungen geändert -> Deltas Kontext neu (still)
    set_delta_notes: callable = None     # (source, store=None): Block der Regeln/Fakten; store: neue Fakten ansagen
    set_roster: callable = None          # (source): () -> Roster-Zeilen des Kontos (roster.py, Karte XXXXXXXX)
    on_card: callable = None             # (owner, data): show-Karte (operator.card) -> einmal kurz ansagen
    set_card_context: callable = None    # (transcribe=None, on_done=None, seed=None): Bild-Kontext (cardctx.py)
    delta_notes_changed: callable = None  # async (): Regeln/Fakten geändert -> Deltas Kontext neu (still)
    takt_seed: callable = None           # (stage) -> bool: Takt-Stufe aus dem Delta-Profil beim Call-Start
    set_kanban_context: callable = None  # (source): () -> str, Kanban-Block des Kontos (kanban_read.py)
    set_goals_context: callable = None   # (source): () -> str, Block "Leitsterne" (goals.delta_block)
    kanban_changed: callable = None      # async (): Kanban/Raum geändert -> Deltas Kontext neu (still)
    context_tick: callable = None        # (): Worker je Sekunde: Kontext still nachziehen (awareness.py)
    solo_stream: callable = None         # () -> [(Art, Text)]: Solo-Streaming, wartende Elemente
    on_op_visual: callable = None        # operator.visual: Form/Emotion ohne Sprache -> vh.visual
    takt_agent_every: callable = None    # (s): Join-Parameter status_every (vh.status_every)
    on_unsaid: callable = None           # delta.unsaid vom Browser: Notiz "Nicht gesagt" weggeklickt
    unsaid_note: callable = None         # (text, kind, owner=None): nicht Gesagtes merken (Merkliste)
    on_human_state: callable = None      # (state): Mikro/Ton aus, weg (humanstate.py)
    set_say_tracker: callable = None     # (sayresume.Inflight|None): laufende say sichern (Handover)
    resume_say: callable = None          # (text, seq, owner): abgerissene say vorne nachholen
    idle_busy: callable = None           # (topic=True) -> bool: laufendes Thema/Ansage wartet (agenda.py Leerlauf-Auslöser)
    auto_voice: object = None            # conversation.AutoVoice: Dedup automatischer Ansagen per Inhalt (agenda.py)
    user_log: object = None              # already_answered.UserLog: Nutzeräußerungen (nie fragen, was schon gesagt ist)


SAY_MODES = ("append", "overwrite", "revise")  # Default append (06.10.2026)
_NOBODY = object()  # "kein Operator spricht" (Besitzer None = Absender unbekannt)


def _sender(packet: object) -> str | None:
    """Identität des Absenders eines Datenpakets (Besitzer seiner Aussagen), sonst None."""
    ident = getattr(getattr(packet, "participant", None), "identity", None)
    return ident if isinstance(ident, str) and ident else None


def _decode(payload: bytes) -> dict:
    try:
        return json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}


TOPIC_TRANSCRIPT = "transcript"
# Sprechbeginn/-ende einer Operator-Ausgabe (UI-Paket 6): eigenes Topic, damit
# `transcript` weiter "gesprochen" heißt (CLI-Echo-Semantik unverändert).
TOPIC_TRANSCRIPT_LIVE = "transcript.live"


def _publish_transcript_safe(room: Room | None, role: str, text: str) -> None:
    """Fire-and-forget publish_data; never let UI feedback break the relay."""
    if room is None or not text:
        return
    payload = json.dumps({"role": role, "text": text}).encode()
    async def _send() -> None:
        try:
            await room.local_participant.publish_data(payload=payload, topic=TOPIC_TRANSCRIPT)
        except Exception as e:  # noqa: BLE001
            logger.warning("[transcript publish] %s", e)
    asyncio.create_task(_send())


def publish_visual_safe(room: Room | None, payload: dict) -> None:
    """vh.visual fire-and-forget an alle (Browser, Mac-Bubble); Fehler nur loggen."""
    if room is None or not payload:
        return
    data = json.dumps(payload, ensure_ascii=False).encode()

    async def _send() -> None:
        try:
            await room.local_participant.publish_data(payload=data, topic=TOPIC_VISUAL, reliable=True)
        except Exception as e:  # noqa: BLE001
            logger.debug("[vh.visual publish] %s", e)
    with contextlib.suppress(RuntimeError):  # kein laufender Loop (sync Tests)
        asyncio.get_running_loop().create_task(_send())


async def publish_notice(room: Room | None, payload: dict) -> bool:
    """operator.notice an alle im Raum (Operator-CLI + Browser), zuverlässig zugestellt.
    Fehler werden geloggt, nie geworfen."""
    if room is None:
        return False
    try:
        await room.local_participant.publish_data(
            payload=json.dumps(payload).encode(), topic=TOPIC_NOTICE, reliable=True
        )
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("[operator.notice publish] %s", e)
        return False


def speak_notice(session: AgentSession, text: str, *, live: bool = False) -> object:
    """Kurze Systemansage (z. B. low_balance) ohne auf das Ende zu warten; der Nutzer
    darf sie unterbrechen. Live: Realtime-Modell hat kein say(), [System]-User-Turn.
    Gibt den SpeechHandle zurück (Normal), sonst None."""
    logger.info("[operator.notice]%s say len=%d", " (live)" if live else "", len(text or ""))
    try:
        if live:
            live_say(session, text)
            return None
        return session.say(text, allow_interruptions=True)
    except Exception as e:  # noqa: BLE001
        logger.warning("[operator.notice say] %s", e)
        return None


def live_say(session: AgentSession, text: str) -> object:
    """Live: fester Satz über die Realtime-Session (Gemini hat kein TTS, session.say wirft
    "without a TTS model"), als [System]-User-Turn (nie instructions=: käme als role=model an
    und würde mit vorgelesen); Mitschrift über register_live_notice."""
    from .live import live_notice_user_input

    handle = session.generate_reply(user_input=live_notice_user_input(text), allow_interruptions=True)
    register_live_notice(session, handle, text)
    return handle


NOTICE_ATTR = "_vh_live_notices"   # session-Attribut: id(SpeechHandle) -> Ansagetext


def register_live_notice(session: object, handle: object, text: str) -> None:
    """Live: Text einer angewiesenen Ansage für RelayAgent.transcription_node merken.

    Gemini liefert für generate_reply(instructions=...) die Ausgabe-Transkription oft nur
    bruchstückhaft oder gar nicht (gemini-3.8-live: EN-Gruß 0, 2 bzw. 7 von 30 Zeichen,
    DE 20 von 42; Antworten auf den Nutzer vollständig; belegt 10.10. mit
    tests/e2e/live_transcript_lang.py). Dann fehlte die Zeile in der Mitschrift bzw. war
    abgeschnitten, und livekit-agents warnte `playback_finished called before text/audio
    input is done`. Der Text steht fest, also ersetzt der Knoten Geminis Bruchstücke."""
    if handle is None:
        return
    reg = getattr(session, NOTICE_ATTR, None)
    if not isinstance(reg, dict):
        reg = {}
        with contextlib.suppress(Exception):
            setattr(session, NOTICE_ATTR, reg)
    reg[id(handle)] = text
    add_cb = getattr(handle, "add_done_callback", None)
    if callable(add_cb):
        add_cb(lambda h: reg.pop(id(h), None))


def live_notice_text(session: object) -> str | None:
    """Ansagetext der gerade laufenden Sprachausgabe (current_speech), sonst None."""
    reg = getattr(session, NOTICE_ATTR, None)
    h = getattr(session, "current_speech", None)
    if not isinstance(reg, dict) or h is None:
        return None
    return reg.get(id(h))


def unspoken_rest(full: str, spoken: str) -> str:
    """Was von `full` noch nicht gesprochen ist, gegeben den gesprochenen Anfang.

    Das synchronisierte Transkript kann in Groß/Klein und Interpunktion abweichen,
    daher erst Präfix, dann wortweise.
    """
    full, spoken = (full or "").strip(), (spoken or "").strip()
    if not spoken:
        return full
    if full.startswith(spoken):
        return full[len(spoken):].strip()
    return " ".join(full.split()[len(spoken.split()):])


def _spoken_text(handle: object) -> str:
    try:
        items = list(getattr(handle, "chat_items", None) or [])
    except Exception:  # noqa: BLE001
        return ""
    return " ".join((getattr(i, "text_content", "") or "") for i in items).strip()


# Unterbrechungs-Kontext (Produktentscheidung 22.10.2026): redet der Nutzer in eine laufende Ansage rein,
# bekommen Delta und der Agent den zuletzt gesprochenen Prompt mit Markierung bis wohin er
# gehört wurde (spoken_chars) plus den ungesagten Rest und die Antwort des Nutzers.
BARGE_HEARD_MARK = "⟂"  # Grenze gehört/nicht mehr gehört im Kontext-Block


def barge_context_block(full: str, spoken: str, user_said: str) -> str:
    """Der wörtliche Kontext-Block für eine unterbrochene Ansage (Produktentscheidung 22.10.2026).

    `full` = der ganze zuletzt gesprochene Prompt, `spoken` = der bis zum Abbruch
    synchronisierte gesprochene Anfang (spoken_chars), `user_said` = was der Nutzer
    hineingesagt hat. Die Grenze markiert BARGE_HEARD_MARK, der Rest kommt aus unspoken_rest.
    """
    heard = (spoken or "").strip()
    rest = unspoken_rest(full or "", spoken or "")
    return (
        "[Unterbrechungs-Kontext]\n"
        f'gehoert: "{heard}{BARGE_HEARD_MARK}"\n'
        f'nicht mehr gehoert: "{rest}"\n'
        f'Nutzer sagte: "{(user_said or "").strip()}"'
    )


DELTA_SILENT_S = 1.5   # Live: Delta "speaking" ohne hörbare Frames so lange -> stumm
_SILENT_PEAK = 100     # int16-Spitze darunter gilt ein Frame als Stille


def _frame_audible(frame: object) -> bool:
    try:
        import numpy as np

        data = np.frombuffer(frame.data, dtype=np.int16)
        return bool(data.size) and int(np.abs(data).max()) >= _SILENT_PEAK
    except Exception:  # noqa: BLE001 — unbekanntes Format: als hörbar zählen (nie abbrechen)
        return True


def tap_audio_output(output: object, on_audio) -> bool:  # noqa: ANN001
    """Hörbare Frames am lokalen Audio-Ausgang zählen (Playout-Seite, nicht Transkript):
    on_audio(Dauer in s) je hörbarem Frame. Idempotent; False, wenn nicht möglich."""
    if output is None or getattr(output, "_vh_tapped", False):
        return bool(output is not None)
    orig = getattr(output, "capture_frame", None)
    if not callable(orig):
        return False

    async def capture_frame(frame):  # noqa: ANN001, ANN202
        if _frame_audible(frame):
            with contextlib.suppress(Exception):
                on_audio(float(getattr(frame, "duration", 0.0) or 0.0))
        return await orig(frame)

    try:
        output.capture_frame = capture_frame
        output._vh_tapped = True
    except Exception:  # noqa: BLE001
        return False
    return True


def _is_done(handle: object) -> bool:
    try:
        return bool(handle.done())
    except Exception:  # noqa: BLE001
        return False


ENV_ASK_AGENT_DIRECT = "VOICEHOOK_ASK_AGENT_DIRECT"


def handoff_direct_enabled() -> bool:
    """Notschalter, Standard an: 0/off/false/no/aus = der Satz nach ask_agent kommt wieder vom Modell."""
    return os.environ.get(ENV_ASK_AGENT_DIRECT, "1").strip().lower() not in ("0", "off", "false", "no", "aus")


def build_relay_handlers(
    session: AgentSession,
    agent: RelayAgent,
    *,
    room: Room | None = None,
    hold_s: float = HOLD_S,
    live: bool = False,
    status_interval_s: float = STATUS_MIN_INTERVAL_S,
    activity_interval: float | None = None,  # None: activity_interval_s(live) (Env/Default)
    clock=None,  # noqa: ANN001  Tests: monotone Uhr injizieren
    say_quiet: float | None = None,  # Tests: Stille vor einer say (sonst Env/Default)
    voices=None,  # noqa: ANN001  opvoice.OperatorVoices: eigene Stimme je Operator (Normal)
) -> RelayHandlers:
    """Build per-topic handler closures bound to a session + agent.

    `room` is optional — when passed, every operator.say also publishes a
    {role:"agent",text:...} packet on the `transcript` topic so the browser UI
    can render the agent turn. (v3 parity, PR-12.)
    """
    if getattr(agent, "operator_ledger", None) is None:   # Buchhaltung je Agent (ledger.py, SS2kwgDK)
        from .ledger import Ledger  # noqa: PLC0415

        agent.operator_ledger = Ledger()

    # Offene operator.say-Ausgaben: (seq, text, handle, owner). session.say() hängt nur
    # hinten an; ohne Buchführung spricht der Agent Minuten später Aussagen, die
    # der Operator längst revidiert hat, und der Operator weiß nicht, was davon
    # schon gesprochen wurde.
    pending: list[tuple[object, str, object, str | None]] = []
    # Zuletzt ausgegebene Operator-Ausgaben: id(handle) -> Besitzer (Transkript: Name,
    # Farbe), Texte mit Besitzer (Fallback, wenn der Handle unbekannt ist)
    operator_handles: dict[int, str | None] = {}
    operator_texts: list[tuple[str, str | None]] = []
    # Mehrere Operatoren (Produktentscheidung 06.10.2026): Besitzer = Identität des Absenders
    # (packet.participant), None = unbekannt. overwrite/revise fassen nur EIGENE Aussagen an,
    # die noch gar nicht angefangen haben; eine laufende Wiedergabe bricht nur
    # operator.interrupt oder priority "urgent" ab (Live-Bug 06.10.: zweite say brach die
    # erste ab und startete erst nach Sekunden).
    spoke: dict = {"handle": None}  # Handle der letzten _speak-Ausgabe
    # Delta-Gate/Dedupe: gespielte Operator-Aussagen (Zeit, Text) und letzte Operator-Ausgabe
    # (Beginn bzw. Ende), RelayAgent.operator_active/operator_recent
    op_heard: deque[tuple[float, str]] = deque(maxlen=50)
    said_full: deque[tuple[str | None, str]] = deque(maxlen=400)   # (Besitzer, Text) ganz gesprochener says
    peer_log = PeerLog(lambda: _now())  # Selbstprüfung (selfcheck.py): say und Helfer, 90 s
    op_last: dict = {"at": None}

    def _op_name(identity: str | None) -> str | None:
        """Sprechbarer Name des Operators `identity` (participants.operator_name), sonst None."""
        parts = getattr(room, "remote_participants", None)
        p = parts.get(identity) if isinstance(parts, dict) and identity else None
        if p is None:
            return None
        from .participants import operator_name

        return operator_name(p)

    shapes_rate = ShapeLimiter(clock=clock)  # 1 Form je 2 s und Operator (say + operator.visual)
    if room is not None:  # Deltas Marken (Normal) -> vh.visual
        agent.on_visual = lambda payload: publish_visual_safe(room, payload)

    def _safe_gets_routes(ident: str) -> bool:
        """Eigener Agent oder Anrufer-Agent (signiertes Attribut)? Fehler: False, dann wie bisher."""
        try:
            fn = getattr(agent, "operator_target_gets_routes", None)
            return bool(fn(ident)) if callable(fn) else False
        except Exception:  # noqa: BLE001
            return False

    def _speak(text: str, seq: object = None, *, owner: str | None = None,
               live_input: str | None = None, audio=None, mode: str = "append",  # noqa: ANN001
               verbatim: bool = False) -> None:
        logger.info("[operator.say]%s seq=%s len=%d mode=%s", " (live)" if live else "", seq,
                    len(text or ""), mode)
        if live:
            # Realtime-Modell spricht selbst: Operator-Text wird Anweisung (Inhalt
            # vollständig, bei Markierung/Transkript/Zitat wörtlich, live_say_user_input).
            # Das tatsächlich Gesprochene publiziert der Worker (conversation_item_added).
            # als markierter User-Turn (role=user); instructions= würde als
            # role="model"-Turn ankommen und Gemini hielte es für eigenes Gerede.
            # Eine Session-Stimme: Operatoren klingen hier wie Delta (OPERATOR-PROTOCOL.md).
            from .live import live_say_user_input

            handle = session.generate_reply(
                user_input=live_input or live_say_user_input(text), allow_interruptions=True
            )
        else:
            # Transkript kommt vom Worker (conversation_item_added) mit dem tatsächlich
            # Gesprochenen, auch für Eigenantworten; hier nicht doppelt senden.
            # allow_interruptions=True = full-duplex barge-in: the user can comment
            # while the mouthpiece is speaking and the STT keeps hearing them.
            # Eigene Stimme je Operator (opvoice.py): Frames der Operator-TTS statt tts_node,
            # vorab synthetisiert, solange die vorige Aussage noch spielt (Prefetch).
            # Eigene Agenten (Schlüssel des Kontos, auch Anrufer-Agent) werden IMMER wörtlich gesprochen (ein Agent/Inhaber
            # 08.12., ember-rapid-ember-3CAL: Delta formulierte jede say um, der Filter verwarf die Fassung, der
            # Rückfall kam spät oder gar nicht, seq=66 nach 11 s ohne Ton). Umformuliert wird nur noch für Gäste.
            own = own_say_verbatim_on() and bool(owner) and bool(_safe_gets_routes(owner))
            plan = (normal_say_plan(text, _op_name(owner)) if say_as_context_on() and not own and not verbatim
                    else ("say", text))
            if plan[0] == "reply":
                # Delta spricht den Inhalt selbst (Schalter VOICEHOOK_SAY_AS_CONTEXT): eine Stimme,
                # keine doppelte Bestätigung. Transkript kommt wie sonst vom Worker.
                logger.info("[operator.say] als kontext: delta formuliert seq=%s", seq)
                spoke["as_context"] = True   # Aufrufer markiert das item: spoken nur mit echtem Ton (_on_done)
                agent.hub_say_text = text   # Prüfmaß der Fassung (_off_relay, Wortlaut als Rückfall)
                # Messung je say (say_coverage): was Delta dazu sprach, sammelt _clean_stream
                agent.hub_say_seq = seq
                agent.hub_say_log[seq] = {"text": text, "spoken": [], "fallback": False}
                # Einträge ohne Endstatus halten den Text der say im Speicher: sichtbare Obergrenze, der
                # älteste fällt mit einer Zeile weg (nur Zahlen), nie still (Review #1050)
                while len(agent.hub_say_log) > SAY_LOG_MAX:
                    old_seq = next(iter(agent.hub_say_log))
                    gone = agent.hub_say_log.pop(old_seq)
                    logger.info("[say-abdeckung] seq=%s len=%d ohne endstatus, aus der messung genommen (mehr als %d offen)",
                                old_seq, len(gone["text"]), SAY_LOG_MAX)
                agent.hub_say_heard = False  # neue say: Rückfall auf den Wortlaut wieder erlaubt (einmal)
                agent.hub_relaying = getattr(agent, "hub_relaying", 0) + 1
                try:
                    handle = session.generate_reply(instructions=plan[1], allow_interruptions=True)
                finally:
                    def _relay_done(_h=None) -> None:  # noqa: ANN001
                        agent.hub_relaying = max(0, getattr(agent, "hub_relaying", 1) - 1)
                    cb = getattr(locals().get("handle"), "add_done_callback", None)
                    if callable(cb):
                        cb(_relay_done)
                    else:
                        _relay_done()
            else:
                text = plan[1]
                if audio is None and voices is not None:
                    audio = voices.audio_for(owner, text)
                if audio is not None:
                    handle = session.say(text, audio=audio, allow_interruptions=True)
                else:
                    handle = session.say(text, allow_interruptions=True)
        pending[:] = [p for p in pending if not _is_done(p[2])]
        if handle is not None:
            spoke["handle"] = handle  # Operator-Queue: done-Callback (Nachsprechen)
            pending.append((seq, text, handle, owner))
            operator_handles[id(handle)] = owner
            while len(operator_handles) > 200:
                operator_handles.pop(next(iter(operator_handles)))
        operator_texts.append((text, owner))
        del operator_texts[:-20]
        if addr["target"] is not None and owner == addr["target"]:
            _address_release("angesprochener spricht")
        op_heard.append((_now(), text))  # Delta-Gate/Dedupe: Nutzer hört das jetzt
        note = getattr(agent, "note_operator_spoken", None)
        if callable(note):  # Deltas Kontext: zuletzt gesprochene Operator-Sätze (spoken_ops_block)
            note(_op_name(owner), text)
        peer_log.add(text, "say")         # Selbstprüfung (selfcheck.py): 90-s-Fenster
        op_last["at"] = _now()
        who = _op_name(owner)
        if who and hasattr(agent, "last_operator"):  # Wartesatz: zuletzt mit dem Nutzer gesprochen
            agent.last_operator = who
        thr = getattr(agent, "wait_throttle", None)
        if thr is not None:  # neuer Inhalt: danach darf wieder ein Wartesatz kommen
            thr.content()
        takt.on_operator_said(text)  # Begrüßung abwarten; keine Doppelung mit dem Agenten
        said = getattr(agent, "operator_said", None)
        if isinstance(said, list):  # llm_node markiert diese Sätze als "[Name] ..."
            said.append(text)
            del said[:-50]
            by = getattr(agent, "operator_said_by", None)
            if isinstance(by, dict):  # Sprecher je Zeile; unbekannt -> agent_name
                if who:
                    by[text] = who
                else:
                    by.pop(text, None)
                for k in [k for k in by if k not in said]:
                    by.pop(k)

    # ----- Operator-Queue: nichts geht verloren ---------------------------------------
    # Immer nur EINE Operator-Ausgabe bei livekit: Bricht ein Nutzer-Turn sie ab, muss
    # der Rest VOR später eingereihten Aussagen kommen (livekits eigene Queue spielte die
    # nächste sonst sofort). Gesprochen wird erst, wenn der Nutzer quiet_s still ist und
    # Delta nicht selbst spricht. Eine Queue für alle Operatoren: was ein Operator sagt,
    # reiht sich hinter die Aussagen der anderen, niemand fällt einem anderen ins Wort
    # (außer priority "urgent").
    quiet_s = say_quiet_s() if say_quiet is None else say_quiet
    # Live: nach Nutzersprache auf Deltas Antwort warten (siehe LIVE_REPLY_GRACE_S_DEFAULT)
    after_user_s = max(quiet_s, live_reply_grace_s() if say_quiet is None else say_quiet) \
        if live else quiet_s
    queue: deque[dict] = deque()     # {seq, text, full, spoken, owner, urgent}
    say_track: dict = {"t": None, "h": None}  # sayresume.Inflight (Worker, nur Normal) + Handle
    cur: dict = {"item": None, "handle": None,
                 "audio_at": None,   # Audiobeginn der laufenden say (agent_state speaking)
                 "watch": None}      # Timer: Audio-Start-Frist bzw. Notbremse
    cancelled: set[int] = set()      # id(handle), die wir selbst abgebrochen haben
    user = {"speaking": False, "quiet_since": None, "timer": None,
            "turn_from": None, "turn_done": True,  # Beginn des laufenden Nutzer-Turns
            "speaking_since": None,  # Live: Beginn der laufenden Sprechphase (Obergrenze)
            "turn_open": None,   # Live: Zeitpunkt, seit dem Geminis Nutzer-Turn offen ist
            "final_at": None}    # Live: letztes finales Nutzer-Transkript (= turn_complete)
    replies: list[tuple[float, str]] = []  # Live: Deltas eigene Antworten (Zeit, Text)
    heard: list[tuple[float, str, bool]] = []  # Nutzer-Transkripte (Zeit, Text, final), beide Modi
    prim_finals: list[tuple[float, str]] = []  # FINALs des festgelegten Hauptsprechers (barge_verdict)
    foreign: list[float] = []                  # verworfene FINALs fremder Sprecher (Zeitpunkte)
    seq_n = [0]

    def _seq(seq: object) -> object:
        if seq is not None:
            return seq
        seq_n[0] += 1
        return f"vh-{seq_n[0]}"  # say ohne seq (alte Clients): eigene Kennung

    async def _publish_to(owner: str | None, topic: str, payload: dict) -> None:
        """An den Besitzer (destination_identities), ohne Besitzer an alle."""
        if room is None:
            return
        kw = {"destination_identities": [owner]} if owner else {}
        await room.local_participant.publish_data(
            payload=json.dumps(payload, ensure_ascii=False).encode(), topic=topic,
            reliable=True, **kw)

    def _say_status(seq: object, state: str, spoken_chars: int = 0,
                    owner: str | None = None, extra: dict | None = None, *,
                    reason: str | None = None) -> None:
        if reason:
            extra = {**(extra or {}), "reason": reason}
        logger.info("[operator.say_status] seq=%s state=%s spoken_chars=%d owner=%s%s",
                    seq, state, spoken_chars, owner or "-",
                    f" reason={extra.get('reason')}" if extra and extra.get("reason") else "")
        # Messung je say "als kontext" (Team 07.12., AGT-R36): nur Zahlen, kein Inhalt, keine Verhaltensänderung.
        # 07.12. gemessen: 10 von 38 "spoken" unter 90 % der Länge, 7 unter 50 %. Abgesichert (Review
        # #1050): die Messung steht vor Takt und Veröffentlichen; wirft sie, geht der Endstatus trotzdem raus.
        try:
            say_log = getattr(agent, "hub_say_log", None)
            rec = say_log.pop(seq, None) if isinstance(say_log, dict) and state in SAY_END_STATES else None
            if rec is not None:
                n, covered = say_coverage(rec["text"], rec["spoken"])
                logger.info("[say-abdeckung] seq=%s len=%d spoken_chars=%d saetze=%d gedeckt=%d rueckfall=%s "
                            "fassungen=%d status=%s", seq, len(rec["text"]), spoken_chars, n, covered,
                            "ja" if rec["fallback"] else "nein", len(rec["spoken"]), state)
        except Exception as e:  # noqa: BLE001
            logger.warning("[say-abdeckung] messung fehlgeschlagen: %s", type(e).__name__)
        if state in _OP_ACTIVE_STATES:
            takt.on_operator_activity()  # Status-Takt: Frage erst nach Operator-Ruhe (#196)
        if room is None:
            return
        payload = {"seq": seq, "state": state, "spoken_chars": spoken_chars}
        if live:  # Gemini formuliert selbst: spoken_chars ist keine Wortzählung (12.10.)
            payload.update(LIVE_SAY_RESULT)
        elif say_as_context_on() and not (own_say_verbatim_on() and owner and _safe_gets_routes(owner)):
            payload.update(NORMAL_SAY_RESULT)   # Delta formuliert (Schalter), wörtliche Fälle eingeschlossen
        elif say_as_context_on():   # eigener Agent im Knotenpunkt: wörtlich (Auflage #1128, kein falsches Signal)
            payload.update(OWN_SAY_RESULT)
        if owner:
            payload["owner"] = owner
        if extra:
            payload.update(extra)

        async def _send() -> None:
            try:
                await _publish_to(owner, TOPIC_SAY_STATUS, payload)
            except Exception as e:  # noqa: BLE001
                logger.warning("[operator.say_status publish] %s", e)
        with contextlib.suppress(RuntimeError):  # kein laufender Loop (sync Tests)
            asyncio.get_running_loop().create_task(_send())

    def _cur_open() -> bool:
        h = cur["handle"]
        return h is not None and not _is_done(h)

    def _cur_owner() -> object:
        return cur["item"]["owner"] if _cur_open() and cur["item"] is not None else _NOBODY

    # Live: stumme Delta-Antwort (E2E r11 S4: Delta schweigt laut Persona, Gemini hält die
    # Generation mit agent_state "speaking" offen bis zum nächsten turn_complete, 57 s). Am
    # lokalen Audio-Ausgang gemessen: fließt seit DELTA_SILENT_S nichts Hörbares, wird die
    # Antwort abgebrochen (unschädlich, nichts zu hören). Hörbares Audio: nie abbrechen.
    audio = {"until": 0.0, "tapped_at": None, "out": None}
    delta = {"since": None}

    def on_agent_audio(duration: float) -> None:
        """Hörbarer Frame am Ausgang: bis wann gespielt wird (Puffer, schneller als Echtzeit)."""
        audio["until"] = max(audio["until"], _now()) + max(0.0, duration)
        if say_track["t"] is not None and _cur_open() and cur["handle"] is say_track["h"]:  # sayresume.py
            say_track["t"].audio(duration)

    def _ensure_tap() -> bool:
        out = getattr(getattr(session, "output", None), "audio", None)
        if out is None:
            return False
        if out is not audio["out"] or not getattr(out, "_vh_tapped", False):
            if not tap_audio_output(out, on_agent_audio):
                return False
            audio["out"], audio["tapped_at"] = out, _now()
        return True

    def _delta_silent_release(h: object) -> bool:
        """Live: Deltas Antwort h ist stumm (seit DELTA_SILENT_S kein hörbarer Frame) ->
        abbrechen, True. Ohne Messung (kein Ausgang) nie."""
        if not live or h is None or id(h) in operator_handles or not _ensure_tap():
            return False
        ref = max(audio["until"], audio["tapped_at"] or 0.0, delta["since"] or 0.0)
        silent = _now() - ref
        if silent < DELTA_SILENT_S:
            _arm(DELTA_SILENT_S - silent + 0.01)  # erneut prüfen
            return False
        logger.info("[queue] delta stumm seit %.1f s -> freigegeben", silent)
        try:
            h.interrupt(force=True)
        except Exception as e:  # noqa: BLE001
            logger.debug("[queue] delta interrupt: %s", e)
        return True

    def _takt_open() -> bool:
        h = tk["handle"]
        return h is not None and not _is_done(h)

    def _delta_busy() -> bool:
        """Delta spricht selbst (Eigenantwort, Systemansage): Operator-say wartet. Live
        auch, solange Gemini die Antwort schon erzeugt (thinking), aber noch nicht spielt;
        eine stumme Live-Antwort hält nicht an (_delta_silent_release)."""
        busy_states = ("speaking", "thinking") if live else ("speaking",)
        state = getattr(session, "agent_state", None)
        if state != "speaking" and _takt_open():
            return True  # Takt-/Stream-Ansage offen (auch noch "thinking"): append wartet (20.10.)
        if state not in busy_states:
            return False
        h = getattr(session, "current_speech", None)
        if h is not None and id(h) in operator_handles:
            return False
        return not (state == "speaking" and _delta_silent_release(h))

    def _user_wait() -> float | None:
        """None: Nutzer spricht (auf Event warten); sonst Sekunden bis Sprechen erlaubt."""
        state = getattr(session, "user_state", None)
        if live:
            # Live: Quelle der Wahrheit ist der letzte user_state-Wechsel (mit lokaler
            # Silero-VAD = VAD, #162). Das Attribut allein zählt nicht, und "spricht" gilt
            # höchstens LIVE_TURN_OPEN_MAX_S: ohne lokale VAD treibt Gemini user_state und
            # meldet "listening" erst nach Deltas Antwort; schweigt Delta, hing die say bis
            # zum nächsten Nutzer-Turn (E2E r11 S4: 57 s).
            if user["speaking"]:
                left = user["speaking_since"] + LIVE_TURN_OPEN_MAX_S - _now()
                if left > 0:
                    return None
                logger.info("[user-state] spricht seit %.0f s ohne Ende, gilt als beendet",
                            _now() - user["speaking_since"])
                user["speaking"], user["quiet_since"] = False, _now()
        elif user["speaking"] or state == "speaking":
            return None
        qs = user["quiet_since"]
        opened = user["turn_open"]
        if opened is not None:
            # Offener Gemini-Turn hält an, aber nie länger als die Notfall-Frist nach dem
            # letzten Wort laut VAD (Live 06.10.: ohne Antwort schickte Gemini 46 s lang kein
            # turn_complete, die say hing so lange); ohne VAD höchstens LIVE_TURN_OPEN_MAX_S
            left = opened + LIVE_TURN_OPEN_MAX_S - _now()
            if qs is not None:
                left = min(left, qs + after_user_s - _now())
            if left > 0:
                return left  # Finale (on_user_transcript) ruft _pump früher
            user["turn_open"] = None
        if qs is None:
            return 0.0
        fin = user["final_at"]
        if live and fin is not None and fin >= qs:
            # Gemini hat den Turn geschlossen: antwortet es nicht binnen LIVE_NO_REPLY_S
            # (sonst _delta_busy), sofort sprechen
            return max(0.0, max(fin + min(LIVE_NO_REPLY_S, quiet_s if say_quiet is not None
                                          else LIVE_NO_REPLY_S), qs + quiet_s) - _now())
        return max(0.0, qs + after_user_s - _now())

    def _user_active() -> bool:
        """Live: Nutzer ist dran oder Gemini antwortet ihm gleich/gerade (say -> Kontext)."""
        if _user_wait() != 0.0:
            return True
        return _delta_busy()

    def _arm(delay: float) -> None:
        t = user["timer"]
        if t is not None:
            # früheste Frist gewinnt (Live-Obergrenze 20 s darf das Antwortfenster nicht
            # verdecken)
            if t.when() <= asyncio.get_running_loop().time() + delay:
                return
            t.cancel()
        def _fire() -> None:
            user["timer"] = None
            _pump()
        user["timer"] = asyncio.get_running_loop().call_later(delay, _fire)

    def _disarm() -> None:
        if user["timer"] is not None:
            user["timer"].cancel()
            user["timer"] = None

    blocked = {"why": None, "since": None}

    # ---- Vorrang des Angesprochenen (Produktentscheidung 10.10.2026, addressing.py) -----------------
    # Spricht der Nutzer genau einen Agenten oder Delta an, antwortet dieser zuerst: alte,
    # noch nicht begonnene Aussagen der anderen werden verworfen (Besitzer bekommt
    # operator.revise reason addressed_other), neue warten bis der Angesprochene beginnt,
    # längstens address_hold_s(); der Status-Takt schweigt in diesem Fenster.
    addr: dict = {"target": None, "until": 0.0, "asked_at": None, "cool": {}, "fallback": False}

    def _address_active() -> bool:
        if addr["target"] is None:
            return False
        if _now() < addr["until"]:
            return True
        _address_release("abgelaufen", answered=False)
        return False

    def _address_release(why: str, *, answered: bool = True) -> None:
        if addr["target"] is None:
            return
        logger.info("[address] Vorrang frei (%s)", why)
        if not answered:  # Angesprochener blieb stumm: eine Weile kein neuer Vorrang für ihn
            addr["cool"][addr["target"]] = _now() + ADDRESS_COOLDOWN_S
        addr["target"], addr["until"] = None, 0.0
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().call_soon(_pump)

    def _has_news() -> bool:
        store = notes_src.get("store")
        with contextlib.suppress(Exception):
            if store is not None and store.items("note"):
                return True
        return bool(act.get("pending")) or bool(announce)

    def _fresh_fallback() -> str | None:
        """Neueste ungesagte Notiz bzw. Aktivitäts-Zeile als Ersatzsatz (Kurzform, ohne Uhrzeit)."""
        from .textfix import cut_words  # noqa: PLC0415

        store = notes_src.get("store")
        with contextlib.suppress(Exception):
            if store is not None:
                new = store.unspoken()
                if new:
                    store.mark_spoken(new[-1].id)
                    return call_lang.pick("Neu ist: ", "New: ") + cut_words(new[-1].text, 200)
        lines = act.get("pending") or []
        if lines:
            who, text = hub_split(lines[-1])
            who = who or (_label(act["by"]) if act.get("by") else None)
            if text.strip():
                lead = call_lang.pick(f"Zuletzt von {who}: ", f"Latest from {who}: ") if who else ""
                return lead + speakable_agent(cut_words(text, 200))
        return None

    def _delta_fallback() -> None:
        """Delta war angesprochen und hat nichts Sprechbares erzeugt (Wartesatz verworfen,
        leere Antwort, Fehler): nie Stille. Stand aus dem Board, sonst ein fester Satz."""
        doing = None
        for by, b in list(role["boards"].items()):
            if isinstance(b, dict) and b.get("doing"):
                from .textfix import cut_words  # noqa: PLC0415

                doing = (_label(by) or "", cut_words(b["doing"], 160))   # gesprochen: nie mitten im Wort
                break
        # Offene Entscheidungen zuerst (deltarole.py, Vorfall 29.10.: "nichts Neues" bei 12 offenen
        # Karten kam aus diesem Ersatzsatz); DELTA_HEARD nur ohne offene Karte und ohne Board-Stand
        cards = None if v5mode.active() else _open_stand_line()   # v5: kein Board als Ersatzsatz
        if v5mode.active():
            doing = None
        if cards:
            text = cards
        elif doing is not None and doing[0]:
            stand = speakable_agent(doing[1])   # Board-Text eines Agenten: keine Zahlenliste (P1 23.10.)
            text = call_lang.pick(f"Kurz zum Stand von {doing[0]}: {stand}",
                                  f"Quick status from {doing[0]}: {stand}")
        else:
            # Produktentscheidung 06.11. (lumen-flux-calm): "sagt immer: ich höre dich, es gibt gerade nichts Neues,
            # obwohl die ganze Zeit neue Sachen reinkommen". Nie "nichts Neues" behaupten, solange
            # Notizen oder Aktivitäten vorliegen: dann das Neueste nennen, sonst ein neutraler Satz.
            fresh = _fresh_fallback()
            if fresh:
                text = fresh
            elif _has_news():
                text = call_lang.pick(DELTA_HEARD_WAIT, DELTA_HEARD_WAIT_EN)
            else:
                text = call_lang.pick(DELTA_HEARD, DELTA_HEARD_EN)
        logger.info("[address] Delta stumm, Ersatzsatz len=%d", len(text))
        try:
            session.say(text, allow_interruptions=True)
        except Exception as e:  # noqa: BLE001
            logger.warning("[address] Ersatzsatz: %s", e)

    def _delta_silent_check() -> None:
        if addr["target"] != "delta" or getattr(session, "agent_state", None) == "speaking":
            return
        ds = getattr(agent, "delta_stream", None)
        busy = getattr(session, "agent_state", None) == "thinking" or (
            ds is not None and (ds.inflight is not None or ds.turn_open))
        if ds is not None and busy and _address_active():
            # Delta-Strom (deltastream.py): jedes neue Update bricht den laufenden Aufruf ab
            # (thinking -> listening), der nächste rechnet noch. Kein Ersatzsatz in die laufende
            # Entscheidung hinein (Vorfall 29.10. 12:29:31, Antwort kam 1 s später); erneut prüfen,
            # bis der Turn zu ist oder das Vorrang-Fenster abläuft.
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().call_later(DELTA_SILENT_CHECK_S, _delta_silent_check)
            return
        _address_release("delta stumm", answered=False)
        if not addr["fallback"] and not live:
            addr["fallback"] = True
            _delta_fallback()

    def _human_count() -> int:
        """Menschen im Raum (mit oder ohne Namen), für das Gate "Mensch angesprochen"."""
        from .humans import is_human  # noqa: PLC0415

        parts = getattr(room, "remote_participants", None) if room is not None else None
        n = 0
        for p in (parts.values() if isinstance(parts, dict) else []):
            kind = getattr(p, "kind", None)
            with contextlib.suppress(TypeError, ValueError):
                kind = int(kind)
            if is_human(getattr(p, "identity", "") or "", kind, dict(getattr(p, "attributes", None) or {})):
                n += 1
        return n

    def _roster() -> dict:
        from .addressing import roster  # noqa: PLC0415

        parts = getattr(room, "remote_participants", None) if room is not None else None
        return roster(parts.values() if isinstance(parts, dict) else [])

    def _active_helpers() -> list[dict]:
        """Aktive Relay-Helfer des Raums (Board oder Feed-Zeile in den letzten HELPER_STALE_S):
        [{name, key, op}], name = helper_name (Session, `from`), key = "<Label>: <from>",
        op = Identität des Haupt-Agenten, dessen Relay den Helfer bedient."""
        from .helpers import HELPER_STALE_S, helper_name  # noqa: PLC0415

        boards = {sub: b for (_op, sub), b in role["subs"].items()}
        ops = {sub: op for (op, sub) in role["subs"]}
        now = _now()
        out = []
        for e in helper_feed.entries(boards):
            if e.get("at") is not None and now - e["at"] > HELPER_STALE_S:
                continue
            key = str(e.get("key") or "")
            name = helper_name(key)
            if name:
                out.append({"name": name, "key": key, "op": e.get("op") or ops.get(key)})
        return out

    def helper_target(text: str, partial: bool = False) -> dict:
        """Anrede an einen Helfer (addressing.helper_addressed, Produktentscheidung 21.10.): {"helper":
        {name, key, op}} | {"helper_ambiguous": [Namen]} | {}. Nur Nutzer-Turns. `partial`:
        Live-Zwischentranskript (nur sichere Anreden am Satzanfang)."""
        from .addressing import addressed, helper_addressed, names_of  # noqa: PLC0415

        hs = _active_helpers()
        if not hs or not isinstance(text, str):
            return {}
        names = names_of(_roster())
        a = addressed(text, names)
        if a["delta"] or a["to"]:   # Delta, ein Agent oder Mensch angesprochen: deren Anrede gilt
            return {}
        res = helper_addressed(text, [h["name"] for h in hs], names, partial=partial)
        if res.get("to"):
            name = res["to"][0]
            h = next(x for x in hs if x["name"] == name)
            return {"helper": h, "helpers": len(hs)}
        if res.get("ambiguous"):
            return {"helper_ambiguous": res["ambiguous"], "helpers": len(hs)}
        return {}

    agent.operator_helper_target = helper_target

    # ----- Delta reicht weiter (deltaroute.py, Produktentscheidung 23.10.): Werkzeug ask_agent -----
    def _talk_lines() -> list[tuple[str, str]]:
        """Gespräch aus Deltas Kontext als (Sprecher, Text), älteste zuerst (für excerpt)."""
        user = role.get("user") or call_lang.pick("Nutzer", "User")
        out: list[tuple[str, str]] = []
        for it in list(getattr(getattr(agent, "chat_ctx", None), "items", None) or []):
            if getattr(it, "type", None) != "message" or getattr(it, "role", None) not in ("user", "assistant"):
                continue
            text = getattr(it, "text_content", None)
            if text and not str(text).lstrip().startswith(MARK_SYSTEM):   # Systemzeile ist kein Satz der Person
                out.append((user if it.role == "user" else "Delta", str(text)))
        return out

    def _recent_system_lines(n: int = 20) -> list[str]:
        """[System]-Zeilen aus Deltas Verlauf (jüngste zuerst) für is_system_line ctx_match."""
        out: list[str] = []
        for it in reversed(list(getattr(getattr(agent, "chat_ctx", None), "items", None) or [])):
            text = str(getattr(it, "text_content", None) or "")
            if getattr(it, "type", None) == "message" and text.lstrip().startswith(MARK_SYSTEM):
                out.append(text)
                if len(out) >= n:
                    break
        return out

    def talk_excerpt(topic_start: str | None) -> list[tuple[str, str]]:
        from .deltaroute import excerpt  # noqa: PLC0415

        return excerpt(_talk_lines(), topic_start)

    agent.operator_talk_excerpt = talk_excerpt

    async def route_to(to: str | None, question: str, why: str | None, topic_start: str | None,
                       delta_asked: str | None = None) -> str:
        """Delta gibt eine Frage, die er nicht aus seinen Quellen beantworten kann, an den
        Zuständigen: Ereignis nur an dessen Identität (deltaroute.route_payload), weckt ihn.
        -> Satz für Delta. Nie Inhalt loggen, nur Längen."""
        from .deltaroute import pick_target, route_payload  # noqa: PLC0415
        from .solo_wake import note_route as _note_route  # noqa: PLC0415
        from .solo_wake import reply_seq  # noqa: PLC0415

        turn_seq = reply_seq(agent)   # vor jedem await: der Turn, auf den Delta antwortet (ein Agent #1168)
        r = _roster()
        res = pick_target(to, r["agents"], _active_helpers(), question)
        en = call_lang.is_en()
        if isinstance(res, list) or not res[0]:
            names = ", ".join(res) if isinstance(res, list) else ""
            logger.info("[delta-route] ziel unklar kandidaten=%d", len(res) if isinstance(res, list) else 0)
            return (f"No unique target. Use one of: {names}." if en else
                    f"Kein eindeutiges Ziel. Nimm einen von: {names}.") if names else route_line()
        op, helper = res
        label = helper["name"] if helper else (r["agents"].get(op) or _label(op) or "")
        # `full`: eigener Agent, bekommt wie bisher auch den Gesprächsausschnitt. `owner`: darf die Weitergabe
        # ohne Namensanrede bekommen, also auch der Anrufer-Agent eines Raums ohne Konto. Der bekommt Frage und
        # Begründung, aber NIE den Ausschnitt: er reicht bis zum Themenbeginn zurück und kann Gespräch von vor
        # seinem Beitritt enthalten, und der Platz kann geerbt werden (Auflage, Review #1085).
        full = target_is_owner(op, helper["key"] if helper else None)
        owner = full or target_gets_routes(op, helper["key"] if helper else None)
        if owner and not full and target_caller_konto(op):
            # Anrufer-Agent im Raum MIT Konto: nichts, was das Modell formuliert hat. Keine Begründung, und als
            # Frage der letzte fertige STT-Turn der Person im Wortlaut. Quelle ist der Worker
            # (agent.last_final_user_text, dieselbe Stelle wie last_final_speaker_owner), NICHT chat_ctx: dort
            # stehen als role=user auch eingespeiste says des eigenen Agenten und Notizen, die Konto-Wissen
            # tragen können (Blocker ein Agent #1088). `delta_asked` (nur das Sicherheitsnetz setzt es): Deltas
            # tatsächlich gesprochene Frage, sie wird im Wortlaut vorangestellt.
            why = None
            said = " ".join(str(getattr(agent, "last_final_user_text", "") or "").split())
            if not said:
                logger.info("[delta-route] anrufer im raum mit konto, kein satz der person, nicht gesendet")
                return route_line()
            f = " ".join((delta_asked or "").split())
            question = said if not f else (f"Delta asked: {f} The person answered: {said}" if en else
                                           f"Delta fragte: {f} Antwort der Person: {said}")
        if not owner:
            # Gast (Karte 39): nur die Frage, nur wenn der Nutzer ihn ausdrücklich nennt
            from .deltaroute import names_target  # noqa: PLC0415

            last_user = next((t for w, t in reversed(_talk_lines()) if w != "Delta"), "")
            if not names_target(last_user, label):
                from .deltaroute import guest_hint  # noqa: PLC0415

                # Sperre bleibt hart. Delta sagt einmal je Call und Gast, wie die Person ihn erreicht,
                # und bietet die Weitergabe nicht wieder an (Schleife Live 04.12., ember-vivid-solid-MZFD).
                hinted = getattr(agent, "route_guest_hinted", None)
                if hinted is None:
                    hinted = agent.route_guest_hinted = {}
                key = (helper["key"] if helper else None) or op or label
                hinted[key] = hinted.get(key, 0) + 1
                logger.info("[delta-route] gast ohne ausdrückliche anrede, nicht gesendet hinweis=%s anzahl=%d",
                            "erstmals" if hinted[key] == 1 else "schon gesagt", hinted[key])
                return guest_hint(label, en, again=hinted[key] > 1)
        from .deltaroute import system_line_rule  # noqa: PLC0415

        rule = system_line_rule(question, _recent_system_lines())
        if rule:   # Systemzeile nie als Frage der Person weitergeben (Live 10.11.)
            agent.route_sysline_dropped = getattr(agent, "route_sysline_dropped", 0) + 1
            logger.info("[delta-route] systemzeile, nicht gesendet regel=%s q_len=%d anzahl=%d", rule,
                        len(question or ""), agent.route_sysline_dropped)
            return ("Not sent: that is a system line, not a question from the person. If it really is the "
                    "person's question, rephrase it in their words." if en else
                    "Nicht gesendet: Das ist eine Systemzeile, keine Frage der Person. Falls es doch eine Frage "
                    "der Person ist, formuliere sie neu in ihren Worten.")
        part = talk_excerpt(topic_start) if full else []
        payload = route_payload(op=op, label=label, question=question, why=why if owner else None,
                                part=part, helper=helper, en=en, tell=full and target_has_tell(op))
        # Wer hat gefragt? Nur das signierte vh.owner des sprechenden Menschen (#928, ein Agent/Team 10.11.):
        # Agenten auf Kundenservern nehmen eine Weitergabe nur an, wenn sie vom Besitzer stammt
        # Review #928 (5): aus dem letzten finalen Nutzer-Turn (Worker setzt es), nicht aus dem gerade
        # verknüpften Teilnehmer; fehlt es, False (fail-closed).
        payload["speaker_owner"] = getattr(agent, "last_final_speaker_owner", False) is True
        ok = False
        if room is not None:
            try:
                await room.local_participant.publish_data(
                    payload=json.dumps(payload, ensure_ascii=False).encode(), topic=TOPIC_TRANSCRIPT,
                    reliable=True, destination_identities=[op])
                ok = True
                agent.route_sent = int(getattr(agent, "route_sent", 0) or 0) + 1   # Summe, nur fürs Log
                agent.operator_ledger.routed(op, str(payload.get("id") or ""))
            except Exception as e:  # noqa: BLE001
                logger.warning("[delta-route] senden fehlgeschlagen: %s", type(e).__name__)
            if ok and turn_seq is None:   # keine Nummer vom Antwort-Start: nicht merken, solo_wake sendet (ein Agent #1168)
                agent.route_ohne_turn = int(getattr(agent, "route_ohne_turn", 0) or 0) + 1
                logger.info("[delta-route] turn nicht vermerkt ohne_turn=1 summe=%d", agent.route_ohne_turn)
            elif ok:   # je Turn der Person und Ziel: solo_wake sendet diesen Turn nicht noch einmal (D8)
                try:
                    _note_route(agent, turn_seq, op, helper=bool(helper))
                except Exception as e:  # noqa: BLE001
                    logger.warning("[delta-route] turn nicht vermerkt: %s", type(e).__name__)
        logger.info("[delta-route] an=%s eigen=%s ok=%s q_len=%d why_len=%d ausschnitt=%d zeichen=%d",
                    "helfer" if helper else "agent", full, ok, len(question or ""), len(why or "") if owner else 0,
                    len(part), sum(len(t) for _w, t in part))
        if not ok:
            return route_line()
        from .deltaroute import ask_line  # noqa: PLC0415

        if not label:
            return route_line()
        line = ask_line(label, en)
        agent.note_handoff(line, label)
        agent.route_last_ok = (line, _now())   # für say_handoff_direct: nur dieser Satz, nur frisch
        return line

    agent.operator_route = route_to

    def say_handoff_direct(line: str) -> bool:
        """Den festen Satz einer eben gelungenen Weitergabe sofort sprechen, ohne das Modell ein zweites Mal zu
        fragen. Gemessen in den Abnahme-Läufen 08.12.: zwischen ask_agent und Deltas Satz lagen 1,5 s, nur damit
        das Modell den Satz wiederholt, den das Werkzeug ihm zurückgab. True = gesprochen, der Aufrufer
        (delta_tools.ask_agent) unterdrückt dann die Modell-Antwort; False = alles wie bisher.

        Nur wenn: vom Worker eingeschaltet (handoff_direct_on) und VOICEHOOK_ASK_AGENT_DIRECT nicht aus; nicht
        im Live-Modus; `line` ist genau der Satz der letzten gelungenen Weitergabe und die ist frisch; und das
        Modell hat in diesem Aufruf noch keinen Text geliefert (sonst spräche Delta doppelt)."""
        if not getattr(agent, "handoff_direct_on", False) or live or not handoff_direct_enabled():
            return False
        last = getattr(agent, "route_last_ok", None)
        if not last or last[0] != line or _now() - last[1] > 5.0:
            return False
        if getattr(agent, "reply_raw_text", False):
            logger.info("[delta-route] satz direkt: nein, modell hat schon text geliefert")
            return False
        with contextlib.suppress(Exception):   # Messzeile erster_ton (deltastream): fester Satz = quittung
            agent.delta_stream.tone_mark("quittung")
        try:
            session.say(line, allow_interruptions=True)
        except Exception as e:  # noqa: BLE001  dann spricht eben das Modell wie bisher
            logger.warning("[delta-route] satz direkt fehlgeschlagen: %s", type(e).__name__)
            return False
        agent.route_last_ok = None
        with contextlib.suppress(Exception):
            agent._note_own_said(line)   # der Satz läuft nicht durch llm_node: selbst als gesprochen merken
        logger.info("[delta-route] satz direkt gesprochen len=%d", len(line))
        return True

    agent.say_handoff_direct = say_handoff_direct

    async def send_transcript(to: str | None, minutes: float | None = None) -> str:
        """Delta schickt den Verlauf des Calls (bzw. die letzten `minutes`) per Datenkanal an einen
        eigenen Agenten (calltranscript.py, Produktentscheidung 06.11.: "einfach die Daten senden"). Nur eigene
        Agenten (vh.owner_agent, Karte 39), nie Gäste, nie Helfer (kein Teilnehmer im Raum).
        -> Satz für Delta. Log nur Zahlen."""
        from . import calltranscript  # noqa: PLC0415
        from .deltaroute import pick_target  # noqa: PLC0415

        en = call_lang.is_en()
        buf = getattr(agent, "call_transcript", None)
        r = _roster()
        if not r["agents"]:
            logger.info("[call-transcript] delta: kein Agent im Call")
            return ("No agent is connected to send the transcript to." if en else
                    "Es ist kein Agent verbunden, an den ich den Verlauf schicken kann.")
        res = pick_target(to, r["agents"], [], None)
        if isinstance(res, list) or not res[0]:
            names = ", ".join(res) if isinstance(res, list) else ""
            logger.info("[call-transcript] delta: ziel unklar kandidaten=%d", len(res) if isinstance(res, list) else 0)
            return (f"No unique target. Use one of: {names}." if en else
                    f"Kein eindeutiges Ziel. Nimm einen von: {names}.")
        op = res[0]
        label = r["agents"].get(op) or _label(op) or op
        if not target_is_owner(op):
            logger.info("[call-transcript] delta: gast, nicht gesendet")
            return (f"Not sent: {label} is a guest agent; the transcript only goes to your own agents." if en else
                    f"Nicht gesendet: {label} ist ein Gast-Agent, der Verlauf geht nur an eigene Agenten.")
        if buf is None or room is None:
            return route_line()
        mins = float(minutes) if minutes else None
        ok, _n = await calltranscript.send_to(buf, room.local_participant.publish_data, op, minutes=mins)
        if not ok:
            return route_line()
        if mins:
            m = int(mins) if float(mins).is_integer() else mins
            line = (f"I've sent {label} the last {m} minutes of the call." if en else
                    f"Ich habe {label} die letzten {m} Minuten des Calls geschickt.")
        else:
            line = (f"I've sent {label} the transcript of the call." if en else
                    f"Ich habe {label} den Verlauf des Calls geschickt.")
        agent.note_handoff(line, label)
        return line

    agent.operator_send_transcript = send_transcript
    handoff_tasks: set = set()  # laufende Weitergaben (Referenz halten, sonst sammelt der GC sie ein)

    def _no_agent(q: str, en: bool, grund: str) -> str:
        """Absage-Netz ohne Agent im Call, die EINE Entscheidungsstelle (Karte XXXXXXXX, Vorgabe Ilka). Kette =
        direkt aufeinander folgende Turns der Person mit Netz-Treffer (deltaroute.chain_follows).
          * Erfundene Handlung bzw. leere Zusage ("Okay, ich habe das notiert.", "ich gebe das weiter"): ehrlicher
            Handlungssatz (no_agent_act), nie still, nie "Okay.".
          * Absage: erst die Wissenssuche (im Thread), Ansage höchstens einmal je Kette. Danach bzw. ohne Wissen
            der ehrliche Satz (no_agent_line) höchstens einmal je Kette; sonst KEEP: die Absage des Modells geht
            unverändert durch. Nie Stille als Folge des Netzes.
        Der frühere Notiz-Satz ("Ich notiere das für deinen Agenten.") fällt weg: er speicherte nichts."""
        from .deltaroute import chain_follows, no_agent_act, no_agent_line  # noqa: PLC0415
        from .outfilter import KEEP  # noqa: PLC0415

        seq = int(getattr(agent, "user_turn_seq", 0) or 0)
        ch = getattr(agent, "na_chain", None)
        if not isinstance(ch, dict) or not chain_follows(seq, ch.get("seq")):
            ch = {"seq": seq, "ersatz": False, "ansage": False, "suche_seq": None}
            agent.na_chain = ch
        ch["seq"] = seq
        if grund in ("zusage", "erfunden"):
            logger.info("[refusal-handoff] kein Agent im Call, erfundene Handlung, ehrlicher Satz grund=%s q_len=%d",
                        grund, len(q))
            return no_agent_act(en)
        held = _wissen_first(q, en, ch)
        if held:
            return held
        if not ch["ersatz"]:
            ch["ersatz"] = True
            logger.info("[refusal-handoff] kein Agent im Call, ehrlicher Satz q_len=%d", len(q))
            return no_agent_line(en)
        logger.info("[refusal-handoff] kein Agent im Call, ehrlicher Satz schon gefallen, Absage unverändert q_len=%d",
                    len(q))
        return KEEP

    def _wissen_first(q: str, en: bool, ch: dict) -> str | None:
        """Wissenssuche vor dem ehrlichen Satz (Konto mit Wissen, kein Gast). Suche im Thread, nie auf der Schleife,
        höchstens einmal je Turn. Erste Suche der Kette: Ansage (wissen.ANNOUNCE) als Haltesatz, danach Antwort aus
        dem Wissen bzw. der ehrliche Satz. Weitere Suchen der Kette: keine Ansage, der Satz wird gehalten (outfilter.Hold),
        danach Antwort aus dem Wissen bzw. ehrlicher Satz (einmal je Kette) bzw. die gehaltene Absage."""
        from . import wissen as _wissen  # noqa: PLC0415
        from .deltaroute import no_agent_line  # noqa: PLC0415
        from .outfilter import Hold  # noqa: PLC0415

        reader = getattr(agent, "operator_wissen_reader", None)
        if reader is None or not q:
            return None
        try:
            if not reader.available():   # n > 0, Konto, kein Gast (Gast: keine Inhalte, Verhalten wie bisher)
                return None
        except Exception as e:  # noqa: BLE001
            logger.warning("[refusal-handoff] wissen verfügbar: %s", type(e).__name__)
            return None
        seq = ch["seq"]
        if ch.get("suche_seq") == seq:   # in diesem Turn schon gesucht (auch die Antwort aus dem Wissen sagte ab)
            return None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        ch["suche_seq"] = seq
        announce = not ch["ansage"]
        ch["ansage"] = True
        # ab dem 2. Turn der Kette ohne Ansage: den Satz halten, bis die Suche fertig ist (Review #1152), sonst
        # hörte die Person "Das weiß ich nicht …" und gleich danach die Antwort aus dem Wissen
        hold = None if announce else Hold()

        async def _go() -> None:
            t0 = time.monotonic()
            try:
                hits = await asyncio.to_thread(reader.hits, q)   # SQLite nie auf der Schleife
            except Exception as e:  # noqa: BLE001
                logger.warning("[refusal-handoff] wissen fehler=%s", type(e).__name__)
                hits = []
            ms = int((time.monotonic() - t0) * 1000)
            if ch.get("entschieden", -1) > seq:
                # ein späterer Turn der Kette hat schon entschieden (seine Suche war schneller): dieser Stand ist
                # überholt, die Person hat ihre Antwort, nichts doppelt sagen
                logger.info("[refusal-handoff] wissen ergebnis überholt, späterer turn entschied ms=%d", ms)
                return
            ch["entschieden"] = seq
            ok = _wissen.answer_hits(q, hits)
            try:
                frei = reader.available()   # Gast kann während der Suche dazugekommen sein
            except Exception as e:  # noqa: BLE001  fail-closed: keine Inhalte, Rückfall unten (nie Stille)
                logger.warning("[refusal-handoff] wissen verfügbar (nach suche): %s", type(e).__name__)
                frei = False
            if ok and frei:
                logger.info("[refusal-handoff] kein Agent im Call, Wissen statt Ersatzsatz treffer=%d ms=%d q_len=%d",
                            len(ok), ms, len(q))
                # Beleg nur für Sätze, die eng aus diesen Treffern gebaut sind (RelayAgent._claim_check, eng_aus)
                agent.wissen_belege = (seq, [f"{h.get('thema', '')} {h.get('text', '')}" for h in ok])
                instr = _wissen.refusal_answer(q, ok, en)
                try:
                    if live:   # Realtime: als [System]-User-Turn, nie instructions= (käme als role=model an)
                        session.generate_reply(user_input=f"{MARK_SYSTEM} {instr}", allow_interruptions=True)
                    else:
                        session.generate_reply(instructions=instr, allow_interruptions=True)
                    return
                except Exception as e:  # noqa: BLE001  dann der ehrliche Satz
                    logger.warning("[refusal-handoff] wissen antwort fehler=%s", type(e).__name__)
            logger.info("[refusal-handoff] kein Agent im Call, Wissen ohne passenden Treffer treffer=%d ms=%d",
                        len(hits), ms)
            # kein passender Treffer: ehrlicher Satz einmal je Kette, sonst die gehaltene Absage; nie Stille
            if hold is not None:
                hold.durch = True   # weitere Absagen dieser Antwort gehen ab jetzt unverändert durch
            if not ch["ersatz"]:
                ch["ersatz"] = True
                # Wissenslücke (Karte XXXXXXXX): nur die Frage, einmal je Kette (Nachfragen wie "Weißt du es nicht?"
                # sind keine neue Frage), im Thread; der Satz nennt das Speichern nur nach geglücktem Insert
                gespeichert = False
                luecke = getattr(reader, "luecke", None)
                if callable(luecke):
                    try:
                        gespeichert = bool(await asyncio.to_thread(luecke, q))
                    except Exception as e:  # noqa: BLE001  dann der bisherige Satz
                        logger.warning("[refusal-handoff] luecke fehler=%s", type(e).__name__)
                logger.info("[refusal-handoff] kein Agent im Call, wissensluecke gespeichert=%d q_len=%d",
                            int(gespeichert), len(q))
                line = no_agent_line(en, gespeichert)
            elif hold is not None:
                # gehaltene Absage; noch keine gehalten (Satz kommt noch bzw. ging einen anderen Weg): nichts doppelt,
                # ein später kommender Satz geht unverändert durch (hold.durch)
                line = " ".join(hold.texts) or None
            else:
                line = no_agent_line(en)
            if line:
                speak_notice(session, line, live=live)

        task = loop.create_task(_go())
        handoff_tasks.add(task)
        task.add_done_callback(handoff_tasks.discard)
        return _wissen.ANNOUNCE[1 if en else 0] if announce else hold

    def refusal_handoff(text: str, grund: str = "absage", frage: str | None = None) -> str | None:
        """Sicherheitsnetz (Produktentscheidung 05.11.: "du sollst die Sachen weitergeben an Timo immer, wenn du
        nicht weißt, was zu tun ist"): Deltas Antwort war eine Absage. Der letzte Nutzerwunsch geht
        über denselben Weg wie ask_agent (route_to) an den Agenten, Delta sagt "Gebe ich an <Name>
        weiter.". Kein Agent im Call: _no_agent (einzige Entscheidungsstelle ohne Agent, Karte XXXXXXXX).
        Ziel unklar (mehrere Agenten, keiner genannt) oder nur ein Gast ohne Anrede: None (bisheriges
        Verhalten). grund="erfunden" (erfundene Handlung) mit Agent: None, wie bisher. Log nur Längen, nie Inhalt."""
        from .deltaroute import ask_line, names_target, pick_target  # noqa: PLC0415

        q = " ".join((text or "").split())
        en = call_lang.is_en()
        r = _roster()
        if not r["agents"]:
            return _no_agent(q, en, grund)
        agent.na_chain = None   # Agent da: Kette ohne Agent endet, Weitergabe wie immer
        if grund == "erfunden":   # mit Agent wie bisher
            return None
        # grund="wiederholt" (Absage, die als eigene Wiederholung fiele, z. B. ohne Agent per KEEP gesprochen, jetzt ist ein
        # Agent da): normale Weitergabe; in diesem Turn schon weitergereicht -> nur der Satz, kein zweites Senden
        # (handoff_target_this_turn unten). Nachprüfung #1152: vorher Dedupe, Delta still, 0/3 weitergegeben.
        res = pick_target(None, r["agents"], _active_helpers(), q)
        if isinstance(res, list) or not res[0]:
            logger.info("[refusal-handoff] ziel unklar kandidaten=%d", len(res) if isinstance(res, list) else 0)
            return None
        op, helper = res
        label = helper["name"] if helper else (r["agents"].get(op) or _label(op) or "")
        if not label or (not target_gets_routes(op, helper["key"] if helper else None)
                         and not names_target(q, label)):
            logger.info("[refusal-handoff] gast ohne ausdrückliche anrede, nicht gesendet")
            return None
        done = getattr(agent, "handoff_target_this_turn", None)
        if callable(done) and (done() or "").casefold() == " ".join(label.split()).casefold():
            # In diesem Turn ging derselbe Wunsch schon echt an dasselbe Ziel (ask_agent): nicht noch einmal
            # senden. Delta sagt nur den Satz der Weitergabe.
            logger.info("[refusal-handoff] in diesem turn schon weitergereicht, nicht erneut gesendet grund=%s", grund)
            return ask_line(label, en)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        why, question = "Delta wollte absagen", q
        if grund == "zusage":
            # Review #1049: der Agent bekam nur "Ja." mit dem Grund "Delta wollte absagen". Jetzt Deltas
            # Frage plus die Antwort der Person, und der wahre Grund.
            why = "Delta promised to hand this over" if en else "Delta hat die Weitergabe zugesagt"
            f = " ".join((frage or "").split())
            if f:
                question = (f"Delta asked: {f} The person answered: {q}" if en else
                            f"Delta fragte: {f} Antwort der Person: {q}")
        elif " ".join((frage or "").split()):
            # Absage: der Satz der Person kann eine Antwort auf Deltas Frage sein oder ein neuer Wunsch. Der
            # Agent bekommt beides, neutral benannt, und urteilt selbst.
            f = " ".join(frage.split())
            question = (f"Delta asked before: {f} The person said: {q}" if en else
                        f"Delta fragte zuvor: {f} Die Person sagte: {q}")
        task = loop.create_task(route_to(label, question, why, None, delta_asked=frage))
        handoff_tasks.add(task)
        task.add_done_callback(handoff_tasks.discard)
        logger.info("[refusal-handoff] grund=%s an=%s q_len=%d frage_len=%d", grund,
                    "helfer" if helper else "agent", len(q), len(frage or ""))
        line = ask_line(label, en)
        agent.note_handoff(line, label)
        return line

    agent.refusal_handoff = refusal_handoff

    def target_is_owner(op: str | None, helper_key: str | None = None) -> bool:
        """Agent des Konto-Inhabers? (deltaroute.is_owner_agent, Karte 39). Helfer: der Server hat
        ihn als eigenen markiert (owner_agent an seinem Board) UND sein Haupt-Agent ist eigener.
        Ohne Attribut: Gast."""
        from .deltaroute import is_owner_agent, owner_flag  # noqa: PLC0415

        parts = getattr(room, "remote_participants", None) if room is not None else None
        p = parts.get(op) if isinstance(parts, dict) and op else None
        if p is None or not is_owner_agent(dict(getattr(p, "attributes", None) or {})):
            return False
        if not helper_key:
            return True
        # Helfer: nur eine serverseitige Markierung zählt (owner_agent nach dem ausstellenden
        # Credential, dev-3 K2/K3), nie ein Feld aus dem selbst gemeldeten Board. Solange der
        # Server sie nicht liefert (role["helper_owner"] leer), gilt jeder Helfer als Gast.
        return owner_flag((role.get("helper_owner") or {}).get(helper_key))

    agent.operator_target_is_owner = target_is_owner

    def target_gets_routes(op: str | None, helper_key: str | None = None) -> bool:
        """Darf Deltas Weitergabe (route_to, Sicherheitsnetz) ohne Namensanrede an dieses Ziel? Eigener Agent
        wie bisher, dazu der Anrufer-Agent eines Raums ohne Konto (deltaroute.CALLER_ATTR), nie sein Helfer.
        Das gibt nur Frage und Begründung frei. Gesprächsausschnitt (route_to), Verlauf, Karten-Ausschnitte
        und Kanban fragen weiter target_is_owner."""
        if target_is_owner(op, helper_key):
            return True
        if helper_key:
            return False
        from .deltaroute import is_caller_agent  # noqa: PLC0415

        parts = getattr(room, "remote_participants", None) if room is not None else None
        p = parts.get(op) if isinstance(parts, dict) and op else None
        return p is not None and is_caller_agent(dict(getattr(p, "attributes", None) or {}))

    agent.operator_target_gets_routes = target_gets_routes

    def target_caller_konto(op: str | None) -> bool:
        from .deltaroute import caller_in_account_room  # noqa: PLC0415

        parts = getattr(room, "remote_participants", None) if room is not None else None
        p = parts.get(op) if isinstance(parts, dict) and op else None
        return p is not None and caller_in_account_room(dict(getattr(p, "attributes", None) or {}))

    def target_has_tell(op: str | None) -> bool:
        """Kann der Empfänger tell-delta? Nur ein CLI-Agent (WebRTC), erkannt am vom Server signierten
        vh.transport="cli" (server.operator_transport), nie an der Form der Identität (Review #929)."""
        parts = getattr(room, "remote_participants", None) if room is not None else None
        p = parts.get(op) if isinstance(parts, dict) and op else None
        return p is not None and dict(getattr(p, "attributes", None) or {}).get("vh.transport") == "cli"

    # Live (Produktentscheidung 21.10., Folge #572): Gemini antwortet jedem Nutzer-Turn selbst. An einen Helfer
    # adressiert: Geminis Antwort auf GENAU diesen Turn abbrechen (vom Server angestoßene
    # Generation, speech_created user_initiated False, entstanden nach dem letzten finalen
    # Transkript), nie eine Operator-say, Ansage oder ältere Ausgabe. Erkannt schon am
    # Zwischentranskript (sichere Anrede am Satzanfang), sonst am finalen.
    auto_replies: list[tuple[float, object]] = []   # (Zeitpunkt, SpeechHandle) Geminis eigene Antworten
    helper_turn: dict = {"item": None}               # Turn (item_id), dessen Antwort schon unterdrückt ist
    from .addressing import HelperAck  # noqa: PLC0415

    helper_ack = HelperAck()

    def on_speech_created(ev: object) -> None:
        if not live or getattr(ev, "user_initiated", True):
            return
        h = getattr(ev, "speech_handle", None)
        if h is not None:
            auto_replies.append((_now(), h))
            del auto_replies[:-8]

    def _cut_turn_reply() -> int:
        """Live: Geminis eigene Antwort auf den laufenden Nutzer-Turn abbrechen. -> Anzahl."""
        since = user["final_at"]
        n = 0
        for at, h in list(auto_replies):
            if since is not None and at < since:
                continue   # gehört zu einem früheren Turn: nie hart abschneiden
            if id(h) in operator_handles or getattr(h, "done", lambda: True)():
                continue
            with contextlib.suppress(Exception):
                h.interrupt(force=True)
                n += 1
        if n:
            logger.info("[address] Live: Geminis Antwort unterdrückt (Helfer) n=%d", n)
        return n

    def helper_interim(text: str, item: object) -> None:
        """Live-Zwischentranskript: sichere Helfer-Anrede -> Geminis Antwort jetzt abbrechen
        (bevor sie hörbar ist). Bestätigung/Rückfrage erst am finalen Transkript."""
        if not live or item is None or helper_turn["item"] == item:
            return
        ht = helper_target(text, partial=True)
        if ht.get("helper") or ht.get("helper_ambiguous"):
            helper_turn["item"] = item
            _cut_turn_reply()

    def _helper_speak(line: str) -> None:
        """Fester Satz wörtlich: Normal session.say, Live als angewiesene Ansage (kein TTS)."""
        try:
            if live:
                live_say(session, line)
            else:
                session.say(line, allow_interruptions=True)
        except Exception as e:  # noqa: BLE001
            logger.warning("[address] Helfer-Satz: %s", e)

    def _helper_ack(name: str) -> None:
        line = helper_ack.take(name, _now(), en=call_lang.is_en(), solo=solo_mode.first_person())
        if line is None:
            logger.info("[address] Helfer-Bestätigung gedrosselt")
            return
        logger.info("[address] Helfer-Bestätigung len=%d", len(line))
        _helper_speak(line)

    def address_turn(text: str) -> dict:
        """Nutzer-Turn: wer ist angesprochen? Setzt den Vorrang; {"to", "delta", "target"}.
        An einen Helfer adressiert: zusätzlich "helper" (bzw. "helper_ambiguous"), kein
        Vorrang, kein Warten auf Agenten; Delta antwortet nicht selbst (on_user_turn_completed)."""
        from .addressing import (  # noqa: PLC0415
            addressed,
            addresses_role,
            helper_ask_line,
            human_addressed,
            named_agents,
            names_of,
            target_hash,
        )

        r = _roster()
        a = addressed(text, names_of(r))
        ht = helper_target(text)
        if ht.get("helper"):
            logger.info("[address] by=helper helpers=%d to=%s", ht["helpers"], target_hash(ht["helper"]["name"]))
            if live:
                _cut_turn_reply()
            _helper_ack(ht["helper"]["name"])
            return {**a, "target": None, "helper": ht["helper"]}
        if ht.get("helper_ambiguous"):
            logger.info("[address] helper mehrdeutig helpers=%d passend=%d", ht["helpers"],
                        len(ht["helper_ambiguous"]))
            if live:
                _cut_turn_reply()
            _helper_speak(helper_ask_line(ht["helper_ambiguous"], en=call_lang.is_en()))
            return {**a, "target": None, "helper_ambiguous": ht["helper_ambiguous"]}
        ids = [i for i, label in r["agents"].items() if label in a["to"]]
        agent_by = "name" if ids else None
        if a["delta"] and not ids:   # Delta direkt angesprochen: Folgesätze gehören Delta
            with contextlib.suppress(Exception):
                from . import addressing as _adr  # noqa: PLC0415

                _adr.CONTEXT.delta(time.monotonic())
        if not ids and not a["delta"] and len(r["agents"]) == 1 and addresses_role(text):
            ids, agent_by = list(r["agents"]), "role"   # "Router, ..." meint den einen Haupt-Agenten
        # Agent beim Namen genannt (auch STT-Variante) oder erwähnt (addressing.named_agents, wie
        # by=name/mention im Transkript): Delta schweigt. Nur Folge-Kontext oder niemand genannt
        # (by=context/all): Delta antwortet selbst (Produktentscheidung 22.10.). Vorrang nur bei Anrede (ids).
        if not ids and not a["delta"]:
            with contextlib.suppress(Exception):
                agent_by = named_agents(text, r["agents"], r["humans"])["by"]
        # Gesprächsfaden mit dem Agenten (Live 27.10., bold-pulse-onyx-YD5F): Folge-Turn ohne Namen
        # (addressing by=context, Agent hat gerade gesprochen bzw. wurde angesprochen) gehört dem
        # Agenten, Delta schweigt wie bei by=name/mention. Nur wenn der Agent erreichbar ist; ohne
        # Faden (by=all) bleibt es bei "Delta antwortet auf jeden Menschen-Turn" (22.10.).
        if not agent_by and not a["delta"] and not role["unreachable"] and r["agents"]:
            with contextlib.suppress(Exception):
                from . import addressing as _adr  # noqa: PLC0415

                to_, _by_, _d_ = _adr._named(text, r["agents"], [h for h in r["humans"] if h])
                if not any(n in r["humans"] for n in to_) and _adr.CONTEXT.followup(r["agents"], time.monotonic()):
                    agent_by = "context"
        a = {**a, "agent": bool(agent_by) and not a["delta"],
             **({"agent_by": agent_by} if agent_by and not a["delta"] else {})}
        # Anrede an einen Menschen (Review #1139 B2): nur mit mindestens 2 Menschen im Raum und nur echte
        # Anrede (Name am Satzanfang mit Komma/Pause, addressing.human_addressed), ohne Delta und ohne Agent
        a["human"] = bool(not a["delta"] and not ids and not agent_by and _human_count() >= 2
                          and human_addressed(text, r["humans"]))
        target = ids[0] if len(ids) == 1 else ("delta" if a["delta"] and not ids else None)
        ui_cmd = False
        with contextlib.suppress(Exception):   # Seitensteuerung erledigt Delta selbst: nie "beschäftigt"
            ui_cmd = bool(is_ui_command(text)) or (callable(is_takt_command) and bool(is_takt_command(text)))
        if not a["delta"] and not ui_cmd:  # Turn wartet auf diese Agenten: angesprochen, sonst der einzige
            ops = [i for i in (role["ops"] or []) if i]
            _await_listen(ids or (ops if len(ops) == 1 else []))
        if target is None or (live and target == "delta"):
            # Live: Gemini antwortet dem Nutzer ohnehin zuerst (say wartet, bis er geantwortet
            # hat oder LIVE_NO_REPLY_S um ist); dort kein eigener Delta-Vorrang.
            return {**a, "target": None}
        if _now() < addr["cool"].get(target, 0.0):
            logger.info("[address] kein neuer Vorrang (Abkühlung)")
            return {**a, "target": None}
        if _address_active():  # schon ein Fenster: nie verlängern (ab der ERSTEN Anrede)
            return {**a, "target": addr["target"]}
        gone: dict = {}
        keep = []
        for it in queue:
            if not it.get("started") and it["owner"] != target:
                gone.setdefault(it["owner"], []).append(it)
            else:
                keep.append(it)
        if gone:
            queue.clear()
            queue.extend(keep)
            for owner, items in gone.items():
                for it in items:
                    _drop_pf(it)
                    _say_status(it["seq"], "dropped", owner=owner, reason=ADDRESSED_OTHER)
                _notify_dropped(owner, [it["text"] for it in items], ADDRESSED_OTHER)
        addr["target"], addr["until"], addr["fallback"] = target, _now() + address_hold_s(), False
        _takt_abort("angesprochen")
        logger.info("[address] Vorrang an=%s verworfen=%d", "delta" if target == "delta" else "agent",
                    sum(len(v) for v in gone.values()))
        with contextlib.suppress(RuntimeError):
            _arm(address_hold_s() + 0.01)
        return {**a, "target": target}

    agent.operator_address_turn = address_turn

    listen: dict = {"said": {}, "spoke_at": {}, "work_at": {}, "working": {}, "work_said": {},
                    "idle_said": {}, "idle_n": 0}
    # Haupt-Agent für solo_wake (worker._solo_begin, Produktentscheidung 08.12.): letzte say je Agent und dieselbe Uhr
    agent.op_spoke_at = listen["spoke_at"]
    agent.op_work_at = listen["work_at"]
    agent.op_now = lambda: _now()   # _now wird weiter unten gesetzt; erst beim Aufruf auflösen

    def _listening_since(ident: str, t0: float) -> bool:
        """Hat der Agent seit t0 `next` abgeholt bzw. gesprochen? Ohne Lebenszeichen (alte
        CLI) unbekannt: dann nie überbrücken (lieber still als falsch)."""
        a = alives.get(ident)
        if a is None or not a.seen or a.off or a.last is None or a.idle_s is None:
            return True
        if listen["spoke_at"].get(ident, -1.0) >= t0:
            return True
        if a.last >= t0 and a.idle_s <= ALIVE_NEXT_IDLE_MAX_S:
            return True  # Lebenszeichen nach dem Turn: steckt wieder in next
        return (_now() - a.last) + a.idle_s <= NOT_LISTENING_S

    def _inactive(ident: str) -> bool:
        """Lebenszeichen frisch, aber seit agent_idle_s() weder next noch say/status/activity."""
        a = alives.get(ident)
        if a is None or not a.inactive(_now(), agent_idle_s()):
            return False
        last_work = max(listen["spoke_at"].get(ident, -1.0), listen["work_at"].get(ident, -1.0))
        return _now() - last_work >= agent_idle_s()

    def _listen_check(idents: list, t0: float) -> None:
        for ident in idents:
            if ident not in (role["ops"] or []) or _listening_since(ident, t0):
                continue
            if _inactive(ident):
                # Agent holt seit agent_idle_s() nichts ab (Turn beendet, eingeschlafen): ehrlich
                # "nicht aktiv" statt "die Antwort kommt gleich"; gedrosselt je Agent, kein
                # Haltesatz (sonst folgt "ist noch dran"). Fester Satz, kein LLM nötig.
                last = listen["idle_said"].get(ident)
                if last is not None and _now() - last < INACTIVE_REPEAT_S:
                    continue
                listen["idle_said"][ident] = _now()
                listen["said"][ident] = True
                logger.info("[listen] agent nicht aktiv, delta sagt es")
                if not v5mode.blocks("listen"):
                    _takt_say("bestaetigung", inactive_sentence(_label(ident), listen["idle_n"]))
                listen["idle_n"] += 1
                continue
            if listen["said"].get(ident):
                continue
            listen["said"][ident] = True  # einmal je Wartephase (endet mit next bzw. say)
            name = _label(ident)
            logger.info("[listen] agent hört nicht zu, delta überbrückt")
            if not v5mode.blocks("listen"):
                _takt_say("bestaetigung", busy_sentence(name))
            _hold_said(ident)

    def _working_set(ident: str | None, on: bool) -> None:
        """Chip-Zustand "arbeitet" (operator.working {op, on}) an alle im Raum, nur bei Wechsel."""
        if ident is None or bool(listen["working"].get(ident)) == on or room is None:
            return
        listen["working"][ident] = on
        payload = json.dumps({"op": ident, "on": on}).encode()
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(_publish_quiet(payload))

    async def _publish_quiet(payload: bytes) -> None:
        with contextlib.suppress(Exception):
            await room.local_participant.publish_data(payload=payload, topic=TOPIC_WORKING, reliable=True)

    def _working_check(idents: list, t0: float, w0: float) -> None:
        """Turn abgeholt (Agent war in next), WORKING_ACK_S lang weder say noch status noch
        activity: Delta sagt "<Label> arbeitet dran.", der Chip zeigt "arbeitet". Hat Delta
        für diesen Turn schon einen Wartesatz gesagt, entfällt der Satz (keine Doppelung).
        Einmal je Anliegen (erst nach einem eigenen say wieder), keine Zeitsperre."""
        if human["silent"]:   # Ton aus: nichts starten, kommt nach dem Zurück über den normalen Weg
            return
        if _held():   # "warte, bis der Router antwortet": keine Standsätze dazwischen (Live 27.10.)
            logger.info("[listen] hold: keine eigene Ansage")
            return
        for ident in idents:
            if ident not in (role["ops"] or []):
                continue
            if max(listen["spoke_at"].get(ident, -1.0), listen["work_at"].get(ident, -1.0)) >= t0:
                continue
            _working_set(ident, True)
            if ack["turn_at"] is not None and ack["turn_at"] >= t0:
                logger.info("[listen] agent arbeitet, Bestätigung schon gesagt")
                _hold_said(ident)
                continue
            thr = getattr(agent, "wait_throttle", None)
            if thr is not None and thr.last is not None and thr.last >= w0:
                logger.info("[listen] agent arbeitet, Wartesatz schon gesagt")
                _hold_said(ident)
                continue
            last = listen["work_said"].get(ident)
            if last is not None and listen["spoke_at"].get(ident, -1.0) < last:
                logger.info("[listen] agent arbeitet, Satz schon gesagt (Sperre)")
                continue
            if _user_wait() is None or getattr(session, "agent_state", None) in ("thinking", "speaking"):
                if _now() - t0 < WORKING_DEFER_MAX_S:  # nie über laufende Rede, Deltas Wartesatz abwarten
                    with contextlib.suppress(RuntimeError):
                        asyncio.get_running_loop().call_later(WORKING_RECHECK_S, _working_check, [ident], t0, w0)
                continue
            if v5mode.blocks("listen"):   # v5: kein Überbrückungssatz von selbst
                continue
            listen["work_said"][ident] = _now()
            # Zuerst ein konkreter Stand (Regler: delta_fresh_update, neueste ungesagte activity
            # bzw. Board <= 180 s), sonst der generische Satz; beides einmal je Phase.
            fresh = getattr(agent, "delta_fresh_update", None)
            text = None
            with contextlib.suppress(Exception):
                text = fresh(ident) if callable(fresh) else None
            if text:
                logger.info("[listen] agent arbeitet still, delta sagt den frischen Stand")
                _takt_say("update", text)
                _hold_said(ident)
                continue
            logger.info("[listen] agent arbeitet still, delta überbrückt")
            _takt_say("bestaetigung", working_sentence(_label(ident)))
            _hold_said(ident)

    def _await_listen(idents: list) -> None:
        a_now = _now()
        polling = [i for i in idents if i in alives and alives[i].polling(a_now)]
        rest = [i for i in idents if i not in polling]
        with contextlib.suppress(RuntimeError):
            loop = asyncio.get_running_loop()
            if rest:   # nicht in next: hört nicht zu (#312)
                loop.call_later(NOT_LISTENING_S, _listen_check, rest, a_now)
            if polling:  # in next: hat den Turn abgeholt, arbeitet er still?
                thr = getattr(agent, "wait_throttle", None)  # Wartesatz-Uhr (eigene Zeitbasis)
                w0 = thr.clock() if thr is not None else 0.0
                loop.call_later(WORKING_ACK_S, _working_check, polling, a_now, w0)

    def _why(reason: str | None) -> None:
        """Debug-Log: warum die Queue wartet, nur bei Wechsel des Grundes (kein Text). Wartet
        sie auf den Menschen (spricht, Turn offen, Pause danach), steht die Stale-Uhr."""
        if reason is not None and reason.startswith(_HUMAN_WAIT):
            _hb_start()
        else:
            _hb_stop()
        if reason == blocked["why"]:
            return
        if reason is None:
            logger.info("[queue] frei nach %.2f s (%s)", _now() - blocked["since"], blocked["why"])
            blocked["why"], blocked["since"] = None, None
            return
        logger.info("[queue] wartet: %s (%d offen)", reason, len(queue))
        blocked["why"], blocked["since"] = reason, blocked["since"] or _now()

    # ----- Veraltetes fliegt raus (Produktentscheidung 21.10.2026, VH-R1) -------------------------------
    # "Delta spricht wieder, aber zu viel altes Zeug": was länger als say_stale_s() ungesprochen
    # in der Queue liegt (ab erstem Einreihen, auch urgent und neu eingereihte Reste), wird
    # verworfen und geht an den Besitzer zurück, der bei Bedarf EINE aktuelle Zusammenfassung
    # schickt. Der laufende Satz steht nicht in der Queue und wird nie abgebrochen. Ton aus:
    # die Rückkehr-Zusammenfassung (MUTED) übernimmt.
    #
    # Stale-Uhr (Live-Bug onyx-calm-lumen-G3AW, 21.10.): sie misst nur Wartezeit, in der Delta
    # hätte sprechen können, aber anderes Vorrang hatte (andere Aussagen, Delta selbst). Sie
    # steht, solange die Queue auf den Menschen wartet (_HUMAN_WAIT), und beginnt nach jedem
    # echten Sprechversuch neu (_rest_item: born = Zeitpunkt der Wiedereinreihung). Harte
    # Obergrenze ab erstem Einreihen (first): say_stale_max_s().
    stale_t: dict = {"timer": None}
    hb: dict = {"total": 0.0, "since": None}   # Sekunden, in denen die Queue auf den Menschen wartete

    def _hb_now() -> float:
        return hb["total"] + (_now() - hb["since"] if hb["since"] is not None else 0.0)

    def _hb_start() -> None:
        if hb["since"] is None:
            hb["since"] = _now()

    def _hb_stop() -> None:
        if hb["since"] is not None:
            hb["total"] += _now() - hb["since"]
            hb["since"] = None
            _stale_arm()   # Uhr läuft wieder: Wecker neu stellen

    def _wait_age(it: dict, now: float) -> float:
        """Stale-Alter: Wartezeit seit born ohne die Zeit, in der die Queue auf den Menschen wartete."""
        return (now - it.get("born", now)) - (_hb_now() - it.get("hb0", _hb_now()))

    def _first(it: dict, now: float) -> float:
        return it.get("first", it.get("born", now))

    def _is_stale(it: dict, now: float, lim: float, mx: float) -> bool:
        return _wait_age(it, now) > lim or (mx > 0 and now - _first(it, now) > mx)

    def _merk_born(item: dict) -> float:
        """born für die Merkliste nach einem Abbruch: ab jetzt (Sprechversuch war eben),
        höchstens bis zur harten Obergrenze ab erstem Einreihen."""
        now, lim, mx = _now(), say_stale_s(), say_stale_max_s()
        return min(now, _first(item, now) + mx - lim) if lim > 0 and mx > 0 else now

    def _stale_purge() -> bool:
        lim = say_stale_s()
        if lim <= 0 or not queue or human["silent"]:
            return False
        now, mx = _now(), say_stale_max_s()
        old = [it for it in queue if _is_stale(it, now, lim, mx)]
        if not old:
            return False
        gone = {id(it) for it in old}
        keep = [it for it in queue if id(it) not in gone]
        queue.clear()
        queue.extend(keep)
        by: dict = {}
        for it in old:
            _drop_pf(it)
            age = round(now - _first(it, now), 1)
            _say_status(it["seq"], "dropped", owner=it["owner"], extra={"age_s": age}, reason=STALE)
            by.setdefault(it["owner"], []).append(it)
        logger.info("[queue] %d veraltet verworfen (älteste %.0f s, Wartezeit %.0f s, Grenze %.0f s, "
                    "Obergrenze %.0f s)", len(old), max(now - _first(it, now) for it in old),
                    max(_wait_age(it, now) for it in old), lim, mx)
        for owner, its in by.items():
            _notify_dropped(owner, [it["text"] for it in its], STALE,
                            items=[{"seq": it["seq"], "text": it["text"]} for it in its],
                            age_s=round(max(now - _first(it, now) for it in its), 1))
        return True

    def _stale_fire() -> None:
        stale_t["timer"] = None
        if _stale_purge():
            _pump()
        _stale_arm()

    def _stale_arm() -> None:
        """Wecker auf das nächste Ablaufen (auch wenn die Queue steht, z. B. Nutzer spricht)."""
        if stale_t["timer"] is not None:
            stale_t["timer"].cancel()
            stale_t["timer"] = None
        lim = say_stale_s()
        if lim <= 0 or not queue or human["silent"]:
            return
        now, mx = _now(), say_stale_max_s()
        dues = []
        for it in queue:
            if hb["since"] is None:   # Uhr steht, solange auf den Menschen gewartet wird
                dues.append(lim - _wait_age(it, now))
            if mx > 0:
                dues.append(_first(it, now) + mx - now)
        if not dues:
            return
        due = min(dues)
        with contextlib.suppress(RuntimeError):  # kein laufender Loop (sync Tests)
            stale_t["timer"] = asyncio.get_running_loop().call_later(max(0.0, due) + 0.01, _stale_fire)

    def _bundle_burst(item: dict) -> None:
        """Mehrere Aussagen DESSELBEN Agenten, die schon hintereinander warten, werden EINE Ansage.

        Produktentscheidung 07.12. (lucid-flux-flux-J34G, 16:09 bis 16:10 UTC): ein Agent stellte sieben kurze says
        in einer Sekunde ein ("Alles klar ...", "Verstanden ..."), Delta formulierte jede einzeln und sagte
        siebenmal hintereinander fast denselben Satz ("Wie oft willst Du's noch wiederholen?"). Jetzt gehen
        die wartenden Texte in die erste Aussage, Delta formuliert einmal. Die aufgenommenen bekommen
        "covered" mit Grund bundled und der Nummer der Ansage, in der ihr Text steckt: kein stiller Verwurf,
        kein falsches "spoken". Nur Normal-Modus, nur frische Aussagen (kein Rest, kein zweiter Versuch),
        nie urgent, nie über den Text einer anderen Sprechweise (mode) hinweg, und nur bis SAY_BUNDLE_MAX
        Zeichen; was nicht mehr passt, bleibt als eigene Aussage in der Warteschlange."""
        if live or item.get("urgent") or item.get("attempt") or item.get("spoken"):
            return
        # Nur wo Delta die Aussage selbst formuliert (Knotenpunkt / say als Kontext): dort entsteht die
        # Wiederholung, weil jede kurze Aussage zum selben langen Satz wird. Wörtlich gesprochene says bleiben
        # einzeln und in ihrer Reihenfolge, wie bisher (bestehende Tests der Warteschlange).
        if not say_as_context_on() or normal_say_plan(item["text"], _op_name(item["owner"]))[0] != "reply":
            return
        if own_say_verbatim_on() and _safe_gets_routes(item["owner"]):
            return   # eigener Agent: wörtlich und einzeln, nie vorab "covered" (Auflage #1128)
        took = 0
        while queue:
            nxt = queue[0]
            if (nxt["owner"] != item["owner"] or nxt.get("urgent") or nxt.get("attempt") or nxt.get("spoken")
                    or (nxt.get("mode") or "append") != (item.get("mode") or "append")
                    or normal_say_plan(nxt["text"], _op_name(nxt["owner"]))[0] != "reply"   # wörtlich bleibt einzeln
                    or len(item["text"]) + 1 + len(nxt["text"]) > SAY_BUNDLE_MAX):
                break
            queue.popleft()
            _drop_pf(nxt)
            item["text"] = f"{item['text'].rstrip()} {nxt['text'].lstrip()}"
            if item.get("full") is not None or nxt.get("full") is not None:
                item["full"] = f"{(item.get('full') or '').rstrip()} {(nxt.get('full') or nxt['text']).lstrip()}".strip()
            _say_status(nxt["seq"], "covered", 0, nxt["owner"], {"bundled_into": item["seq"]}, reason=BUNDLED)
            took += 1
        if took:
            _drop_pf(item)   # vorab synthetisiertes Audio passt nicht mehr zum längeren Text
            logger.info("[operator.say] gebündelt seq=%s plus=%d len=%d", item["seq"], took, len(item["text"]))

    def _pump() -> None:
        """Nächste Aussage an livekit, wenn nichts Eigenes läuft, Delta nicht spricht
        (außer urgent) und der Nutzer still ist. Veraltetes vorher raus (_stale_purge), Wecker
        neu (auch für neu eingereihte Reste)."""
        _stale_purge()
        _stale_arm()
        if _ack_flush():   # Sofort-Bestätigung zuerst (turn_ack), nie über laufende Rede
            return
        if not queue or _cur_open():
            return
        if human["silent"]:
            # Ton aus / weg (humanstate.py): keine Aussage beginnt; beim Zurückkommen fasst Delta zusammen
            _why("human_silent")
            return
        if _address_active():
            # Vorrang des Angesprochenen (addressing.py): seine erste Aussage zuerst, die
            # anderen warten; ist Delta angesprochen, warten alle, bis er spricht.
            tgt = addr["target"]
            idx = next((i for i, it in enumerate(queue) if it["owner"] == tgt), None)
            if idx is None:
                _why("addressed_hold")
                _arm(max(0.0, addr["until"] - _now()) + 0.01)
                return
            if idx:
                item = queue[idx]
                del queue[idx]
                queue.appendleft(item)
        if not queue[0].get("urgent") and _delta_busy():
            _why(f"delta_busy({getattr(session, 'agent_state', None)})")
            return  # agent_state_changed ruft _pump, sobald Delta fertig ist
        wait = _user_wait()
        if wait is None:
            _why(f"user_speaking(vad={user['speaking']},"
                 f"session={getattr(session, 'user_state', None)})")
            if live and user["speaking"] and user["speaking_since"] is not None:
                # kommt nie "listening" (Gemini-getrieben, Delta schweigt): Obergrenze
                _arm(max(0.0, user["speaking_since"] + LIVE_TURN_OPEN_MAX_S - _now()) + 0.01)
            return  # on_user_state ruft _pump, sobald er aufhört
        if wait > 0:
            _why("turn_open" if user["turn_open"] is not None else "after_user")
            _arm(wait)
            return
        _why(None)
        item = queue.popleft()
        if not item.get("attempt") and not item.get("spoken") and say_repeats_call(
                item["text"], [t for o, t in said_full if o == item["owner"]], []):
            # Produktentscheidung 09.11. (ember-orbit-pulse-BBJ6): „Du hast es jetzt siebenmal gesagt“ – derselbe
            # Agent schickte denselben Inhalt mehrfach als say. Was DIESER Agent im Call schon ganz
            # gesagt hat, wird nicht noch einmal gesprochen; er bekommt "covered". Nur gegen eigene
            # says: verwandte Meldungen verschiedener Agenten teilen oft Kernbegriffe.
            logger.info("[operator.say] schon im Call gesprochen, nicht wiederholt: seq=%s len=%d",
                        item["seq"], len(item["text"]))
            _say_status(item["seq"], "covered", 0, item["owner"])
            _pump()
            return
        _bundle_burst(item)
        if live and item.get("ctx_at") is not None:
            said = [t for at, t in replies if at >= item["ctx_at"]]
            if said and say_covered(item["text"], said):
                logger.info("[operator.say] (live) schon in Deltas Antwort, nicht gesprochen: seq=%s len=%d",
                            item["seq"], len(item["text"]))
                _say_status(item["seq"], "covered", 0, item["owner"])
                _pump()
                return
        live_input = None
        if live and item.get("attempt"):
            from .live import live_say_retry_user_input

            live_input = live_say_retry_user_input(item["text"])
        elif live and item["spoken"]:
            from .live import live_say_rest_user_input

            live_input = live_say_rest_user_input(item["full"], item["spoken"])
        spoke["handle"] = None
        spoke["as_context"] = False
        pf = item.pop("pf", None)
        audio = pf.audio() if pf is not None and pf.text == item["text"] else None
        if pf is not None and audio is None:
            pf.cancel()
        try:
            _speak(item["text"], item["seq"], owner=item["owner"], live_input=live_input, audio=audio,
                   mode=item.get("mode") or "append", verbatim=bool(item.get("verbatim")))
        except Exception as e:  # noqa: BLE001 — Session weg: Aussage bleibt in der Queue
            logger.warning("[operator.say] say fehlgeschlagen, bleibt in der Queue: %s", e)
            queue.appendleft(item)
            return
        item["as_context"] = bool(spoke.get("as_context"))   # Review AGT-R36 (936-A): nach _speak setzen
        item["started"] = True  # ab jetzt: overwrite/revise nur noch über _supersede_running
        item["started_at"] = _now()  # ab hier zählt Nutzersprache als Abbruchgrund
        # Sprechbeginn melden (29.10., flux-onyx-bold-FEUA): ohne "speaking" hielt der Router eine
        # laufende say für hängend ("queued") und schickte sie per overwrite nochmal.
        _say_status(item["seq"], "speaking", 0, item["owner"])
        if item.get("visual") and not item.get("visual_sent"):
            # Operator-Angabe (emotion/shape) beim Sprechbeginn durchreichen, einmal je
            # Aussage (ein nach Abbruch neu eingereihter Rest erbt visual_sent).
            item["visual_sent"] = True
            emo, shape = item["visual"]
            publish_visual_safe(room, visual_payload(new_turn_id("o"), item["owner"] or "operator",
                                                     emo, shape))
        handle = spoke["handle"]
        cur["item"], cur["handle"] = item, handle
        if handle is None:
            return
        if say_track["t"] is not None and not live:  # Handover: laufende say sichern (sayresume.py)
            say_track["h"] = handle
            say_track["t"].start(item["seq"], item["owner"], item["text"])
        add = getattr(handle, "add_done_callback", None)
        if callable(add):
            with contextlib.suppress(Exception):
                add(_on_done)
        _watch_start(handle)
        _prefetch_next()

    # ----- Audio-Start-Frist + Notbremse: die Queue steht nie still ---------------------
    def _unwatch() -> None:
        if cur["watch"] is not None:
            cur["watch"].cancel()
            cur["watch"] = None

    def _later(delay: float, fn, handle: object) -> None:  # noqa: ANN001
        _unwatch()
        with contextlib.suppress(RuntimeError):  # kein laufender Loop (sync Tests)
            cur["watch"] = asyncio.get_running_loop().call_later(max(0.0, delay), fn, handle)

    def _watch_start(handle: object) -> None:
        cur["audio_at"] = None
        _ensure_tap()  # hörbare Frames zählen (Notbremse: läuft noch Audio?), beide Modi
        _later(say_start_s(live), _check_start, handle)

    def _playout_alive(handle: object) -> float | None:
        """Sekunden bis zur nächsten Prüfung, solange die say hörbar läuft oder livekit sie
        nur pausiert hat (Nutzer spricht, false interruption); None = Hänger/ohne Messung."""
        if not _ensure_tap() or audio["tapped_at"] is None:
            return None
        if (getattr(session, "current_speech", None) is handle
                and getattr(session, "agent_state", None) != "speaking"
                and audio["until"] > 0.0):
            return SAY_STALL_S  # pausiert: Audio lief schon, Ausgabe steht nur
        left = audio["until"] + SAY_STALL_S - _now()
        return left + 0.01 if left > 0 else None

    def _audio_started(handle: object) -> bool:
        if cur["audio_at"] is not None:
            return True
        if (getattr(session, "agent_state", None) == "speaking"
                and getattr(session, "current_speech", None) is handle) or _spoken_text(handle):
            cur["audio_at"] = _now()
            return True
        return False

    def _release(handle: object) -> dict | None:
        """Laufende say aufgeben (ohne Statusmeldung): Handle abbrechen, Queue frei."""
        if cur["handle"] is not handle or _is_done(handle):
            return None
        item = cur["item"]
        cur["item"], cur["handle"], cur["audio_at"] = None, None, None
        _unwatch()
        cancelled.add(id(handle))
        try:
            handle.interrupt(force=True)
        except Exception as e:  # noqa: BLE001
            logger.debug("[operator.say] release handle: %s", e)
        return item

    def _check_start(handle: object) -> None:
        if cur["handle"] is not handle or _is_done(handle):
            return
        cur["watch"] = None
        if _audio_started(handle):
            _later(cur["audio_at"] + say_max_s(cur["item"]["text"]) - _now(), _brake, handle)
            return
        other = getattr(session, "current_speech", None)
        if (other is not None and other is not handle and not _is_done(other)
                and getattr(session, "agent_state", None) == "speaking"
                and not _delta_silent_release(other)):
            # livekit spielt noch etwas anderes (Delta), unsere say steht dahinter: warten
            _later(say_start_s(live), _check_start, handle)
            return
        item = _release(handle)
        if item is None:
            return
        logger.warning("[operator.say] kein Audio nach %.1f s (Versuch %d): seq=%s len=%d",
                       say_start_s(live), item.get("attempt", 0) + 1, item["seq"], len(item["text"]))
        _say_status(item["seq"], "no_audio", 0, item["owner"], {"reason": "no_audio"})
        if not item.get("attempt"):
            queue.appendleft({**item, "attempt": 1, "spoken": "", "urgent": False})
        else:
            _say_status(item["seq"], "dropped", 0, item["owner"],
                        {"reason": "no_audio", "text": item["text"], "hint": SAY_DROPPED_HINT})
        _pump()

    def _brake(handle: object) -> None:
        if cur["handle"] is not handle or _is_done(handle):
            return
        cur["watch"] = None
        item = cur["item"]
        ran = _now() - (cur["audio_at"] or _now())
        alive = _playout_alive(handle)
        if alive is not None and ran < SAY_MAX_CEIL_FACTOR * say_max_s(item["text"]):
            _later(alive, _brake, handle)  # Audio läuft noch: nie mitten im Satz kappen
            return
        seq, owner = item["seq"], item["owner"]
        sent = {"done": False}

        def _report(h: object) -> None:
            # Erst nach dem Abbruch steht das Gesprochene fest: livekit füllt chat_items
            # (synchronisiertes Transkript) erst am Ende der Wiedergabe, vorher 0 Zeichen.
            if sent["done"]:
                return
            sent["done"] = True
            _say_status(seq, "interrupted", len(_spoken_text(h)), owner,
                        {"reason": "max_duration"})

        add = getattr(handle, "add_done_callback", None)
        if callable(add):
            with contextlib.suppress(Exception):
                add(_report)
        if _release(handle) is None:
            return
        logger.warning("[operator.say] Notbremse nach %.1f s Audio (%d Zeichen, kein Audio seit "
                       "%.1f s)", ran, len(item["text"]), SAY_STALL_S)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().call_later(SAY_BRAKE_REPORT_S, _report, handle)
        _pump()

    def _prefetch_next() -> None:
        """Nächste Aussage schon synthetisieren, während die laufende spielt: der Übergang
        hat dann keine TTS-Anlaufzeit (Ziel < 300 ms Lücke). Nur Normal-Modus, nur die
        eine nächste, nur deren erster Satz, und erst wenn die laufende beim letzten Satz ist
        (Kosten-Hebel 3, 22.10.: ein ersetztes Prefetch kostet höchstens einen Satz)."""
        if live or voices is None or not queue or not _cur_open():
            return
        tail = getattr(voices, "tail_reached", None)
        if callable(tail) and not tail():
            return  # erst wenn die laufende beim letzten Satz ist (voices.on_tail ruft wieder)
        head = queue[0]
        pf = head.get("pf")
        if pf is not None and pf.text == head["text"]:
            return
        if pf is not None:
            pf.cancel()
        prefetch = getattr(voices, "prefetch", None)
        head["pf"] = prefetch(head["owner"], head["text"]) if callable(prefetch) else None

    if voices is not None:  # Kosten-Hebel 3: letzter Satz klingt -> nächste vorab (opvoice)
        with contextlib.suppress(AttributeError):
            voices.on_tail = _prefetch_next

    def _drop_pf(item: dict) -> None:
        pf = item.pop("pf", None)
        if pf is not None:
            pf.cancel()

    def _rest_item(item: dict, spoken: str) -> dict | None:
        """Ungesprochener Rest einer abgebrochenen Aussage, ab Satzanfang (resume_rest)."""
        rest = resume_rest(item["text"], spoken)
        # Stale-Uhr neu ab jetzt (es gab einen echten Sprechversuch), first bleibt (Obergrenze)
        return ({**item, "text": rest, "urgent": False, "started": True, "born": _now(),
                 "hb0": _hb_now(), "first": _first(item, _now())} if rest else None)

    # Unterbrechungs-Kontext (Produktentscheidung 22.10.2026): der zuletzt gezählte Abbruch (voller Prompt,
    # gesprochener Anfang) wartet hier auf die Nutzerantwort; agent.barge_context(user_said)
    # baut daraus den Block und verbraucht ihn (genau einmal).
    last_barge: dict = {"full": None, "spoken": None, "seq": None, "owner": None, "at": 0.0}

    def _note_barge(item: dict, spoken: str) -> dict:
        """Gezählten Abbruch für den Unterbrechungs-Kontext merken und das context-Feld für die
        say_status-Nutzlast liefern (heard/unheard/mark); unabhängig von der reason-Logik."""
        full = item["full"]
        last_barge.update(full=full, spoken=spoken, seq=item["seq"], owner=item["owner"],
                          at=_now())
        return {"heard": (spoken or "").strip(), "unheard": unspoken_rest(full, spoken),
                "mark": BARGE_HEARD_MARK}

    def _open_question_line() -> str | None:
        """Welche Karte/Frage gerade offen ist (c), als eine knappe Zeile 'offene Frage: ...'
        aus dem vorhandenen Decisions-Zustand (_solo_decisions_all, Tupel id/Nummer/Frage/...).
        Mehrere offene werden mit ' | ' gefügt. Keine offen -> None (Zeile fällt weg)."""
        try:
            opn = _solo_decisions_all()
        except Exception:  # noqa: BLE001
            return None
        qs = [str(d[2]).strip() for d in opn if len(d) > 2 and str(d[2] or "").strip()]
        if not qs:
            return None
        label = "open question" if call_lang.is_en() else "offene Frage"
        return f"{label}: " + " | ".join(qs)

    def barge_context(user_said: str, *, max_age: float | None = None) -> str | None:
        """Kontext-Block zum letzten gezählten Abbruch (gehört/nicht mehr gehört/Nutzer sagte,
        plus die offene Kartenfrage falls vorhanden) oder None. Verbraucht den Abbruch: der
        nächste Turn ohne neuen Abbruch bekommt nichts. Der gehört/nicht-gehört-Teil geht auch in
        die say_status-Nutzlast, erreicht also Delta und den Agenten."""
        full = last_barge.get("full")
        if not full:
            return None
        if max_age is not None and _now() - (last_barge.get("at") or 0.0) > max_age:
            return None
        spoken = last_barge.get("spoken") or ""
        last_barge.update(full=None, spoken=None, seq=None, owner=None, at=0.0)
        block = barge_context_block(full, spoken, user_said)
        question = _open_question_line()
        return f"{block}\n{question}" if question else block

    agent.barge_context = barge_context
    agent.barge_pending = lambda: bool(last_barge.get("full"))   # Vorstart: Abbruch wartet (ohne Verbrauch)

    # Unterbrechungsmarker für Deltas EIGENE Aufzählungen (Produktentscheidung 10.12.2026, ownmark.py): Sprechbeginn
    # und -ende der laufenden Delta-Ausgabe, der letzte VAD-Start des Nutzers darin, voller und
    # gesprochener Text. Agent-Ansagen (operator_handles) laufen weiter nur über barge_context.
    own: dict = {"speech": None, "start": None, "end": None, "vad_at": None, "full": None,
                 "spoken": None, "cut": False, "item_at": None, "probe": False}
    own_rate = Sprechrate()   # Sprechrate dieses Calls aus zu Ende gesprochenen eigenen Antworten (nur RAM)

    def _own_probe() -> None:
        """Zu Ende gesprochene eigene Antwort mit Text und gemessener Dauer: einmal als Ratenprobe."""
        if own["probe"] or own["cut"] or not own["spoken"] or own["start"] is None or own["end"] is None:
            return
        own["probe"] = True
        if own_rate.probe(own["spoken"], own["end"] - own["start"]):
            logger.info("[own-mark] rate=%.2f proben=%d", own_rate.rate(), len(own_rate.proben))

    def _own_speech(cs: object) -> bool:
        return cs is not None and id(cs) not in operator_handles

    def own_mark(_user_said: str = "") -> str | None:
        """Marker für den nächsten Delta-Turn (genau einmal je VAD-Start), oder None."""
        vad, start = own.get("vad_at"), own.get("start")
        if live or vad is None or start is None or _now() - vad > OWN_MARK_MAX_AGE_S:
            return None
        own["vad_at"] = None   # verbraucht: der Turn danach bekommt nichts mehr
        full = own.get("full") or clean_spoken("".join(getattr(agent, "last_reply_parts", None) or []),
                                               getattr(agent, "agent_name", None)).strip()
        end = own.get("end")
        if end is None and own.get("cut"):
            end = own.get("item_at")   # Abbruch gemeldet, Zustandswechsel noch nicht: Zeit des Ereignisses
        block = own_marker_for(full=full, spoken=own.get("spoken"), cut=bool(own.get("cut")),
                               start=start, end=end, vad=vad, en=call_lang.is_en(), sprechrate=own_rate,
                               info=(info := {}))
        if block:
            logger.info("[own-mark] vad_s=%.2f cut=%s zeichen=%d deutung=%s quelle=%s proben=%d", vad - start,
                        bool(own.get("cut")), len(block), info.get("deutung", "keine"), info.get("quelle", "-"),
                        len(own_rate.proben))
        return block

    agent.own_mark = own_mark
    # Vorstart: Marker fällig (ohne Verbrauch), gleiche Bedingung wie own_mark
    agent.own_mark_pending = lambda: (not live and own.get("vad_at") is not None and own.get("start") is not None
                                      and _now() - own["vad_at"] <= OWN_MARK_MAX_AGE_S)

    def _on_done(handle: object) -> None:
        """say fertig: gesprochen, oder unterbrochen -> Rest vorne wieder in die Queue."""
        op_last["at"] = _now()  # Delta-Gate zählt ab dem Ende der Operator-Ausgabe
        if say_track["h"] is handle:  # Ende jeder Art: nichts mehr nachzuholen (Handover)
            say_track["h"] = None
            if say_track["t"] is not None:
                say_track["t"].done()
        if cur["handle"] is not handle:
            cancelled.discard(id(handle))
            return
        item = cur["item"]
        had_audio = cur["audio_at"] is not None
        cur["item"], cur["handle"], cur["audio_at"] = None, None, None
        _unwatch()
        if id(handle) in cancelled:  # overwrite/revise/interrupt: Status kam dort
            cancelled.discard(id(handle))
            _pump()
            return
        owner = item["owner"]
        spoken = _spoken_text(handle)
        if getattr(handle, "interrupted", False) is True:
            # Zählt der Abbruch? Nur mit bestätigter Nutzersprache (Transkript, kein Echo)
            confirmed, verdict, words = _verdict(item["full"], item.get("started_at") or 0.0)
            false_barges = item.get("false_barges", 0)
            # Fremder Sprecher (FINAL verworfen) eskaliert nie zum Abbruch (21.10.)
            counts = confirmed or (false_barges >= MAX_FALSE_BARGES and verdict != "fremder_sprecher")

            def _log_cut(reason: str) -> None:
                # Diagnose (20.10., keen-flux-orbit-T5MM): Kategorie und Zahlen, nie Inhalte
                since = item.get("started_at") or 0.0
                own = {item["full"], item["text"]}
                recent = [t for at, t in op_heard if at >= since - RECENT_ECHO_S and t not in own]
                d = barge_diag(heard, since, item["full"], recent)
                first = d["erstes_nach_s"]
                primary = getattr(getattr(agent, "speakers", None), "primary", None)
                logger.info("[say-cut] seq=%s grund=%s woerter=%d gehoert=%d echo_eigen=%d "
                            "echo_vorher=%d erstes_nach=%s sprecher=%s fehl=%d gesprochen=%d/%d "
                            "urteil=%s echte=%d fremd=%d dauer=%.1fs",
                            item["seq"], reason, d["woerter"], d["gehoert"], d["echo_eigen"],
                            d["echo_vorher"], "-" if first is None else f"{first:.1f}s",
                            "fest" if isinstance(primary, str) else "lernt", false_barges,
                            len(spoken), len(item["text"]), verdict, words,
                            sum(1 for at in foreign if at >= since), _speech_s(since))

            if live:  # Live: Grund barge_in, wenn Nutzersprache (Transkript/Relay) abbrach
                cut = barge.pop("cut", None) is handle or confirmed
                _log_cut(BARGE_IN if cut else NO_USER_SPEECH)
                # Unterbrechungs-Kontext nur bei echtem Abbruch (barge_in), nie bei Fehlauslöser
                ctx = {"context": _note_barge(item, spoken)} if cut else None
                _say_status(item["seq"], "interrupted", len(spoken), owner,
                            reason=BARGE_IN if cut else NO_USER_SPEECH, extra=ctx)
                if cut:  # Live spricht nicht nach: der ungesagte Rest kommt auf die Merkliste
                    unsaid_note(resume_rest(item["text"], spoken), "operator", owner,
                                born=_merk_born(item), seq=item["seq"])
            if live:
                # Live: kein Nachsprechen (Produktentscheidung 02.10.2026, Raum vivid-orbit-fresh-HRJ3).
                # Gemini formuliert um und das Ausgabe-Transkript hinkt dem Audio nach:
                # spoken_chars=8, gehört hatte der Nutzer deutlich mehr, der "Rest" kam
                # als ganze Aussage nochmal. Wer unterbricht, will selbst reden.
                # `interrupted` ist der Endzustand, der Agent entscheidet über Neues.
                _pump()
                return
            nxt = _rest_item(item, spoken)
            _log_cut(BARGE_IN if counts else NO_USER_SPEECH)
            if nxt is None:  # alles war draußen (Abbruch genau am Ende): gilt als gesprochen
                ctx = {"context": _note_barge(item, spoken)} if counts else None
                _say_status(item["seq"], "interrupted", len(spoken), owner,
                            reason=BARGE_IN if counts else NO_USER_SPEECH, extra=ctx)
                _say_status(item["seq"], "spoken", len(spoken), owner)
            elif counts:
                # Echte Unterbrechung (Live-Bug Produktentscheidung 19.10. abends, "Unterbrechung geht nicht"):
                # der Rest kam bisher sofort vorne wieder in die Queue und hatte Vorrang vor Deltas
                # Antwort auf den Einwurf; der Nutzer hörte die alte Aussage weiterlaufen. Jetzt: wer
                # unterbricht, will selbst reden. `interrupted` ist der Endzustand (wie Live), Delta
                # bzw. der Agent antwortet auf den Einwurf, der ungesagte Rest kommt auf die Merkliste
                # (in der nächsten Pause einmal "Noch kurz von vorhin: ...", nie nach "stopp").
                _say_status(item["seq"], "interrupted", len(spoken), owner, reason=BARGE_IN,
                            extra={"context": _note_barge(item, spoken)})
                unsaid_note(nxt["text"], "operator", owner, born=_merk_born(item), seq=item["seq"])
            else:  # Fehlauslöser (Geräusch/Echo): Rest weiter, Zähler bleibt
                _say_status(item["seq"], "interrupted", len(spoken), owner, reason=NO_USER_SPEECH)
                nxt["false_barges"] = false_barges + 1
                logger.info("[operator.say] Abbruch ohne Nutzersprache (%d Wörter), Rest "
                            "neu ohne Zähler (%d/%d)", words, false_barges + 1, MAX_FALSE_BARGES)
                queue.appendleft(nxt)
                _say_status(item["seq"], "requeued", len(spoken), owner)
        elif item.get("as_context") and not had_audio and not live:
            # calm-lucid-cobalt 10.11.: 11 von 30 says „spoken“ ohne einen Ton. Nie still: Grund an den Agenten.
            logger.warning("[operator.say] seq=%s ohne Ton beendet: nicht gesprochen", item["seq"])
            _say_status(item["seq"], "no_audio", 0, owner, reason="not_spoken")
        else:
            _say_status(item["seq"], "spoken", len(spoken) or len(item["text"]), owner)
            said_full.append((owner, item.get("full") or item["text"]))   # ganz gehört: Dedupe späterer says
            if item.get("asks_delta"):
                _delta_asked()
        _pump()

    def _asks_delta(text: str) -> bool:
        """2A: stellt diese Operator-Aussage Delta eine Frage ("Delta, ...?")? Code entscheidet."""
        from .addressing import names_of  # noqa: PLC0415

        try:
            return asks_delta_question(text, names_of(_roster()))
        except Exception:  # noqa: BLE001
            return False

    def _delta_asked() -> None:
        """Delta antwortet nicht auf Agenten: einmal kurz an den Menschen verweisen (gedrosselt)."""
        now = _now()
        if addr["asked_at"] is not None and now - addr["asked_at"] < DELTA_ASKED_THROTTLE_S:
            return
        addr["asked_at"] = now
        humans = _roster()["humans"]
        logger.info("[address] Agent fragt Delta: Verweis an den Menschen")
        if v5mode.blocks("agent-fragt-delta"):
            return
        speak_notice(session, delta_asked_line(humans[0] if len(humans) == 1 else None), live=live)

    def _enqueue(text: str, seq: object, owner: str | None = None, *, pos: int | None = None,
                 urgent: bool = False, visual: tuple | None = None, ref: dict | None = None,
                 mode: str = "append") -> None:
        # Zahlenlisten nie vorlesen, auch nicht aus Router-/Helfer-say (P1 Produktentscheidung 23.10.2026, Raum
        # lucid-vivid-nova-Z3WT: 47 Router-says bis 432 Zeichen liefen am Filter aus #641 vorbei).
        # Nur die Liste wird "Details stehen beim Agenten.", der Rest bleibt; Delta behält das
        # Original im Kontext (operator_full). Ab hier (Queue, Nachsprechen, Merkliste) gilt die Kurzform.
        short = speakable_agent(text)
        if short != text:
            logger.info("[numlist] operator.say gekürzt: seq=%s len=%d->%d", seq, len(text or ""), len(short))
            full = getattr(agent, "operator_full", None)
            if isinstance(full, dict):
                full[short] = text
                for k in list(full)[:-50]:
                    full.pop(k)
            text = short
        # "wörtlich:"/"verbatim:" am Anfang ist ein Steuerwort, nie gesprochen (Produktentscheidung 09.12., solid-prime-ivory-6BB8:
        # says eigener Agenten gingen seit 08.12. ohne normal_say_plan wörtlich raus, samt "wörtlich"). Normal-Modus:
        # hier entfernen, damit auch die vorab synthetisierte Stimme (Prefetch) es nie enthält; die Wortgleichheit
        # bleibt als Merkmal am Eintrag. Live: live_say_user_input wertet die Markierung selbst aus.
        verbatim = False
        if not live:
            from .live import _VERBATIM_PREFIX  # noqa: PLC0415

            m = _VERBATIM_PREFIX.match(text or "")
            if m and text[m.end():].strip():
                text, verbatim = text[m.end():].strip(), True
        item = {"seq": seq, "text": text, "full": text, "spoken": "", "owner": owner, "verbatim": verbatim,
                "urgent": urgent, "started": False, "visual": visual, "ref": ref, "mode": mode,
                "born": _now(), "first": _now(), "hb0": _hb_now()}  # Stale-Uhr (say_stale_s)
        if owner and not solo_mode.first_person() and _asks_delta(text):
            item["asks_delta"] = True
        if pos is None or pos >= len(queue):
            queue.append(item)
        else:
            queue.insert(max(0, pos), item)
        _say_status(seq, "queued", owner=owner)
        if urgent:  # nur urgent schneidet Deltas Takt-/Stream-Ansage; append reiht sich dahinter
            _takt_abort("operator_say")
        _pump()
        _prefetch_next()
        _stale_arm()

    def has_pending() -> bool:
        """Operator-Aussage offen (Queue, laufend oder gehalten)? -> Delta schweigt."""
        busy = bool(queue) or _cur_open()
        if busy:
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().call_soon(_pump)
        return busy

    agent.operator_say_pending = has_pending

    def say_current() -> bool:
        """Läuft gerade eine Operator-say (auch vor dem ersten Ton)? Delta-Strom: kein Commit schneidet sie."""
        h = getattr(session, "current_speech", None)
        return h is not None and not _is_done(h) and id(h) in operator_handles

    agent.operator_say_current = say_current

    barge: dict = {"timer": None}

    def _foreign_drop() -> None:
        with contextlib.suppress(RuntimeError):
            foreign.append(_now())
            del foreign[:-50]

    if getattr(agent, "speakers", None) is not None:  # Filter meldet verworfene FINALs
        with contextlib.suppress(Exception):
            agent.speakers.on_drop = _foreign_drop

    def _speech_s(since: float) -> float:
        """Zusammenhängende Nutzersprache (VAD) seit `since`."""
        start = user["speaking_since"]
        if start is None:
            return 0.0
        end = _now() if user["speaking"] else (user["quiet_since"] or _now())
        return max(0.0, end - max(start, since))

    def _verdict(say: str, since: float) -> tuple[bool, str, int]:
        """barge_verdict mit dem Zustand der Relay: Echo-Quellen sind says und Deltas
        Antworten kurz vor `since`, Sprechzeit aus der VAD."""
        recent = [t for at, t in op_heard if at >= since - RECENT_ECHO_S and t != say]
        recent += [t for at, t in replies if at >= since - RECENT_ECHO_S]
        return barge_verdict(heard, since, say, recent, primary_finals=prim_finals,
                             foreign=foreign, speech_s=_speech_s(since))

    def _cut_now(h: object, why: str) -> None:
        logger.info("[live-barge-in] Nutzer spricht, %s-Ausgabe abgebrochen (grund=%s)",
                    "Operator" if id(h) in operator_handles else "Delta", why)
        # _on_done: Grund barge_in. Nur Operator-Handles, als Objekt (id() wird nach dem
        # Freigeben wiederverwendet und träfe sonst einen späteren Operator-Say).
        barge["cut"] = h if id(h) in operator_handles else None
        try:
            h.interrupt()
        except Exception as e:  # noqa: BLE001, z. B. allow_interruptions=False
            barge["cut"] = None
            logger.debug("[live-barge-in] %s", e)

    def _cuttable() -> object | None:
        h = getattr(session, "current_speech", None)
        if h is None or _is_done(h) or getattr(h, "allow_interruptions", True) is False:
            return None
        return h

    def _barge_in() -> None:
        """Live: Nutzer spricht (lokale VAD) -> laufende Ausgabe ab, sobald barge_verdict
        bestätigt (Stoppwort, FINAL Hauptsprecher, Mindestdauer + Wörter). Ohne jedes
        Nutzer-Transkript (Gemini hinkt) reicht VAD allein nach max(live_barge_confirm_s,
        barge_min_s), nie im Echo-Schutzfenster. Operator-say: _on_done meldet interrupted."""
        barge["timer"] = None
        if not user["speaking"] or getattr(session, "agent_state", None) != "speaking":
            return
        since = user["speaking_since"] if user["speaking_since"] is not None else _now()
        h = getattr(session, "current_speech", None)
        own = cur["item"]["full"] if cur["item"] is not None and cur["handle"] is h else ""
        ok, why, _n = _verdict(own, since)
        if not ok:
            if why == "fremder_sprecher":
                return
            mine = any(at >= since and not is_echo(t, own) for at, t, _f in heard)
            # Echo-Schutz: Sprechbeginn kurz nach dem eigenen -> nur Transkript zählt
            echo = delta["since"] is not None and since - delta["since"] < live_echo_guard_s()
            vad_left = since + max(live_barge_confirm_s(), barge_min_s()) - _now()
            if mine or echo or vad_left > 0.001:
                left = max(live_barge_in_s(), 0.05)
                if not (mine or echo):
                    left = min(left, vad_left) if vad_left > 0.001 else left
                with contextlib.suppress(RuntimeError):
                    barge["timer"] = asyncio.get_running_loop().call_later(left, _barge_in)
                return
            why = "vad"
        h = _cuttable()
        if h is not None:
            _cut_now(h, why)

    def _arm_barge() -> None:
        if not live or barge["timer"] is not None:
            return
        with contextlib.suppress(RuntimeError):
            barge["timer"] = asyncio.get_running_loop().call_later(live_barge_in_s(), _barge_in)

    def on_user_state(ev: object) -> None:
        new = getattr(ev, "new_state", ev)
        logger.info("[user-state] %s -> %s", getattr(ev, "old_state", "?"), new)
        if new != "speaking" and barge["timer"] is not None:
            barge["timer"].cancel()
            barge["timer"] = None
        if new == "speaking":
            if (not live and delta["since"] is not None and own["end"] is None
                    and own["speech"] is getattr(session, "current_speech", None)
                    and _own_speech(own["speech"])):
                own["vad_at"] = _now()   # Nutzer setzt ein, während Delta selbst spricht (ownmark.py)
            _takt_abort("barge_in")  # veraltet: nie neu einreihen
            _arm_barge()
            if not user["speaking"]:
                user["speaking_since"] = _now()
            user["speaking"], user["quiet_since"] = True, None
            if user["turn_done"]:  # erstes Sprechen nach einem fertigen Turn: neuer Turn
                user["turn_from"], user["turn_done"] = _now(), False
            _disarm()
            _pump()  # Live: Obergrenze stellen (kommt nie "listening")
            return
        if user["speaking"]:
            user["speaking"], user["quiet_since"] = False, _now()
        _pump()

    def on_user_transcript(ev: object) -> None:
        """Live: Geminis Input-Transkription. Interim = Gemini hört den Nutzer, sein Turn ist
        offen (Operator-say wartet, auch wenn die lokale VAD gerade Stille meldet: Pause im
        Satz, Gemini antwortet gleich); final = Gemini hat den Turn samt Antwort
        abgeschlossen, ab jetzt läuft die Stille (quiet_s). Normal-Modus: VAD/user_state
        reicht (Deepgram-Finals kommen mitten im Turn), hier nichts. Beide Modi: Transkript
        merken (Abbruch zählt nur mit bestätigter Nutzersprache, barge_words)."""
        text = (getattr(ev, "transcript", "") or "").strip()
        spk = getattr(ev, "speaker_id", None)
        primary = getattr(getattr(agent, "speakers", None), "primary", None)
        final = bool(getattr(ev, "is_final", True))
        other = isinstance(spk, str) and isinstance(primary, str) and spk != primary
        stop = bool(text) and is_barge_stop(text)
        if text and (stop or not other):  # Stoppwort zählt von jedem
            heard.append((_now(), text, final))
            del heard[:-50]
        if text and final and isinstance(spk, str) and spk == primary:
            prim_finals.append((_now(), text))
            del prim_finals[:-20]
        elif text and final and other and not stop:
            _foreign_drop()
        if stop and (h := _cuttable()) is not None:  # Stoppwort wirkt sofort, beide Modi
            _cut_now(h, "stoppwort")
        if not live:
            return
        if not (getattr(ev, "transcript", "") or "").strip():
            return
        if getattr(ev, "is_final", True):
            if user["turn_open"] is not None:
                logger.info("[live-turn] Nutzer-Turn zu nach %.2f s", _now() - user["turn_open"])
            with contextlib.suppress(Exception):  # Vorrang des Angesprochenen (auch Live)
                address_turn(text)
            # Gemini hat den Turn geschlossen (turn_complete), mit oder ohne Antwort:
            # Freigabe nach LIVE_NO_REPLY_S statt der Notfall-Frist
            user["turn_open"], user["final_at"] = None, _now()
            if user["quiet_since"] is None and not user["speaking"]:
                user["quiet_since"] = user["final_at"]
            _disarm()
            _pump()
            return
        with contextlib.suppress(Exception):   # Helfer angesprochen: Geminis Antwort gar nicht erst
            helper_interim(text, getattr(ev, "item_id", None))
        if user["turn_open"] is None:
            logger.info("[live-turn] Nutzer-Turn offen (Gemini-Transkript)")
            user["turn_open"] = _now()
            _disarm()
            _pump()  # Frist neu stellen (sonst hinge die say bis zum nächsten Ereignis)

    def on_agent_state(ev: object) -> None:
        """Delta fertig (nicht mehr speaking): wartende Operator-Aussage darf starten.
        speaking während unserer say = Audiobeginn (Notbremse statt Start-Frist)."""
        new_state = getattr(ev, "new_state", ev)
        cs = getattr(session, "current_speech", None)
        logger.info("[agent-state] %s -> %s (speech=%s)", getattr(ev, "old_state", "?"), new_state,
                    "none" if cs is None else ("operator" if id(cs) in operator_handles else "delta"))
        if new_state != "speaking" and getattr(ev, "old_state", None) == "speaking":
            tk["reply_at"] = _now()  # Status-Takt: Pause zählt ab dem Ende jeder Ausgabe
        delta["since"] = _now() if new_state == "speaking" else None
        if not live and new_state == "speaking" and _own_speech(cs) and cs is not own["speech"]:
            own.update(speech=cs, start=_now(), end=None, vad_at=None, full=None, spoken=None, cut=False,
                       item_at=None, probe=False)
        elif (new_state != "speaking" and getattr(ev, "old_state", None) == "speaking"
              and own["speech"] is not None and own["end"] is None):
            own["end"] = _now()
            with contextlib.suppress(Exception):
                _own_probe()
        if new_state == "speaking" and cs is not None and any(cs is h for h in tell_audio["open"]):
            tell_audio["played"].append(cs)   # delta.tell: spoken nur mit echtem Ton
        if (new_state == "speaking" and cs is not None and ack.get("turn_key") is not None
                and cs is not ack.get("handle")):
            # Re-Review AGT-R36 (N1): Delta hat in diesem Strom-Turn selbst gesprochen ([kurz], Antwort): die
            # nächste echte Äußerung im noch offenen Turn bekommt wieder eine Quittung
            ack["turn_key"] = None
        if new_state == "speaking" and ack.get("t0") is not None and ack.get("handle") is not None \
                and cs is ack["handle"]:
            # Messung (ein Agent/Team 10.11.): Commit -> Ton der Quittung, und Sprechende -> Ton (maßgeblich)
            t0, q = ack["t0"], ack.get("quiet")
            ack["t0"], ack["handle"] = None, None
            logger.info("[ack] ack_ms=%d seit_sprechende_ms=%s", int((_now() - t0) * 1000),
                        int((_now() - q) * 1000) if q else "-")
        if (new_state == "speaking" and addr["target"] == "delta"
                and (cs is None or id(cs) not in operator_handles)):
            _address_release("delta spricht")
        if (addr["target"] == "delta" and getattr(ev, "old_state", None) == "thinking"
                and new_state == "listening"):
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().call_later(DELTA_SILENT_CHECK_S, _delta_silent_check)
        if live and new_state == "speaking":
            _ensure_tap()
            if cs is not None and id(cs) not in operator_handles and queue:
                _arm(DELTA_SILENT_S + 0.01)  # stumme Antwort prüfen, auch ohne weiteres Ereignis
        h = cur["handle"]
        if (new_state == "speaking" and h is not None and cur["audio_at"] is None
                and getattr(session, "current_speech", None) is h):
            cur["audio_at"] = _now()
            _later(say_max_s(cur["item"]["text"]), _brake, h)
        if new_state not in ("speaking", "thinking"):
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().call_soon(_pump)

    def on_item(ev: object) -> None:
        """Live: Deltas eigene Antworten merken (Abgleich mit eingespeisten says). Normal: wurde
        Deltas eigene Antwort abgebrochen, kommt der ungesagte Rest auf die Merkliste."""
        item = getattr(ev, "item", None)
        said = (getattr(item, "text_content", "") or "").strip()
        if said and getattr(item, "interrupted", False) is not True and getattr(item, "role", None) in (
                "assistant", "user"):
            with contextlib.suppress(Exception):   # im Call gesagt/besprochen: geklärt (Produktentscheidung 22.10.)
                _unsaid_settle(said, "gesagt" if item.role == "assistant" else "besprochen")
        if getattr(item, "role", None) != "assistant":
            return
        if not live:
            with contextlib.suppress(Exception):   # Marker nie ein Grund, das Ereignis zu verlieren
                _note_own_text(item)
            _note_own_cut(item)
            return
        text = (getattr(item, "text_content", "") or "").strip()
        h = getattr(session, "current_speech", None)
        if not text or (h is not None and id(h) in operator_handles):
            return
        replies.append((_now(), text))
        del replies[:-10]

    def _note_own_text(item: object) -> None:
        """Text der eigenen Ausgabe für den Unterbrechungsmarker: gesprochen (bei Abbruch nur der
        Anfang) und voll (letzte erzeugte Antwort)."""
        h = getattr(session, "current_speech", None)
        if h is not None and id(h) in operator_handles:
            return
        said = (getattr(item, "text_content", "") or "").strip()
        cut = getattr(item, "interrupted", False) is True
        full = clean_spoken("".join(getattr(agent, "last_reply_parts", None) or []),
                            getattr(agent, "agent_name", None)).strip() if cut else said
        own.update(spoken=said, full=full or said, cut=cut, item_at=_now())
        _own_probe()

    def _note_own_cut(item: object) -> None:
        if getattr(item, "interrupted", False) is not True:
            return
        h = getattr(session, "current_speech", None)
        if h is not None and id(h) in operator_handles:
            return
        spoken = (getattr(item, "text_content", "") or "").strip()
        full = clean_spoken("".join(getattr(agent, "last_reply_parts", None) or []),
                            getattr(agent, "agent_name", None)).strip()
        if not full or not spoken or not full.lower().startswith(spoken[:20].lower()):
            return  # nicht die zuletzt erzeugte Antwort (Takt-/Bestätigungssatz): nichts merken
        rest = resume_rest(full, spoken)
        agent.last_reply_parts = []
        with contextlib.suppress(Exception):
            unsaid_note(rest, "delta")

    _on = getattr(session, "on", None)
    if callable(_on):
        with contextlib.suppress(Exception):
            _on("conversation_item_added", on_item)
        with contextlib.suppress(Exception):
            _on("user_state_changed", on_user_state)
        with contextlib.suppress(Exception):
            _on("agent_state_changed", on_agent_state)
        with contextlib.suppress(Exception):
            _on("speech_created", on_speech_created)

    def _notify_dropped(owner: str | None, texts: list[str], reason: str, *,
                        items: list[dict] | None = None, age_s: float | None = None) -> None:
        """Besitzer per operator.revise melden, dass seine Sätze verworfen sind (reason
        user_stop: nicht erneut senden; stale: zu alt, höchstens EINE aktuelle Zusammenfassung).
        Texte nur im Paket an den Besitzer, nie im Log."""
        texts = [t for t in texts if t]
        if not texts:
            return
        listed = " ".join(f"[{i + 1}] {t}" for i, t in enumerate(texts))
        if reason == ADDRESSED_OTHER:
            instr = call_lang.pick(
                f"ÜBERHOLT: Der Nutzer hat jemand anderen angesprochen, der antwortet zuerst. "
                f"NICHT gesprochen: {listed}. Nicht erneut senden, außer du wirst gefragt.",
                f"SUPERSEDED: the person addressed someone else, who answers first. NOT spoken: "
                f"{listed}. Do not resend unless you are asked.")
        elif reason == MUTED:
            instr = call_lang.pick(
                f"TON AUS: Der Nutzer hatte den Ton aus, NICHT gesprochen: {listed}. Delta hat beim "
                "Zurückkommen zusammengefasst. Nicht erneut senden; Wichtiges steht auf Board und Karten.",
                f"SOUND OFF: the person had the sound off, NOT spoken: {listed}. Delta summarized when "
                "they came back. Do not resend; important things belong on the board and cards.")
        elif reason == STALE:
            n = f"{say_stale_s():g}"
            instr = call_lang.pick(
                f"VERALTET: länger als {n} s in der Warteschlange, NICHT gesprochen: {listed}. "
                "Diese Aussagen sind veraltet, nicht wiederholen; falls noch relevant, EINE kurze "
                "aktuelle Zusammenfassung neu senden.",
                f"STALE: waited longer than {n} s in the queue, NOT spoken: {listed}. These says "
                "are outdated, do not repeat them; if still relevant, send ONE short current summary.")
        elif reason == USER_STOP:
            instr = (f"STOP: Der Nutzer hat gestoppt (z. B. \"erledigt\", \"reicht\"). Verworfen, "
                     f"NICHT gesprochen: {listed}. Nicht erneut senden; sprich erst wieder, "
                     "wenn der Nutzer etwas sagt oder fragt.")
        else:
            instr = (f"VERWORFEN: zweimal vom Nutzer unterbrochen, NICHT gesprochen: {listed}. "
                     "Nicht wörtlich neu senden; nur wenn es noch wichtig ist, kurz und neu.")
        payload = {"unspoken": texts, "new": "", "reason": reason, "text": instr}
        if reason == STALE:
            # lang/stale_s/hint: der CLI (voicehook-agent >= 0.21.9, stale_fields) baut daraus
            # seine Zeile; ohne lang fiele er in EN-Calls auf Deutsch zurück.
            payload["stale"] = True
            payload["lang"] = "en" if call_lang.is_en() else "de"
            payload["stale_s"] = say_stale_s()
            payload["hint"] = call_lang.pick(
                "Diese Aussagen sind veraltet, nicht wiederholen; falls noch relevant, EINE kurze "
                "aktuelle Zusammenfassung neu senden.",
                "These says are outdated, do not repeat them; if still relevant, send ONE short "
                "current summary.")
            if items is not None:
                payload["items"] = items
            if age_s is not None:
                payload["age_s"] = age_s
        if owner:
            payload["owner"] = owner
        logger.info("[operator.revise] %d verworfen (%s), an=%s", len(texts), reason, owner or "alle")

        async def _send() -> None:
            try:
                await _publish_to(owner, TOPIC_REVISE, payload)
            except Exception as e:  # noqa: BLE001
                logger.warning("[operator.revise publish] %s", e)
        with contextlib.suppress(RuntimeError):  # kein laufender Loop (sync Tests)
            asyncio.get_running_loop().create_task(_send())

    def user_stop(*, ack: bool = False) -> int:
        """Nutzer sagt "erledigt"/"reicht"/"hör auf": laufende Agenten-Aussage sofort
        abbrechen, alle eingereihten (jedes Besitzers) verwerfen, Status dropped mit reason
        user_stop, jeder Besitzer bekommt EIN operator.revise. Liefert die Zahl der
        verworfenen Aussagen (0 = nichts lief, normaler Ablauf). `ack`: Delta sagt knapp
        "Alles klar.". Neue says danach laufen normal. Die Merkliste wird geleert (nie
        wieder sagen, was der Nutzer gestoppt hat)."""
        _unsaid_stop()
        gone: dict = {}
        n = 0
        h = cur["handle"] if _cur_open() else None
        if h is not None:
            item = cur["item"]
            cur["item"], cur["handle"], cur["audio_at"] = None, None, None
            _unwatch()  # Audio-Start-Frist/Notbremse gehören zur verworfenen Aussage
            cancelled.add(id(h))  # _on_done reiht dann nichts neu ein
            with contextlib.suppress(Exception):
                h.interrupt(force=True)
            pending[:] = [p for p in pending if p[2] is not h]
            spoken = _spoken_text(h)
            _say_status(item["seq"], "dropped", len(spoken), item["owner"], reason=USER_STOP)
            gone.setdefault(item["owner"], []).append(resume_rest(item["text"], spoken))
            n += 1
        while queue:
            it = queue.popleft()
            _drop_pf(it)
            _say_status(it["seq"], "dropped", owner=it["owner"], reason=USER_STOP)
            gone.setdefault(it["owner"], []).append(it["text"])
            n += 1
        _disarm()
        if h is not None:
            _stop_session()
        for owner, texts in gone.items():
            _notify_dropped(owner, texts, USER_STOP)
        if n:
            logger.info("[operator.say] Nutzer-Stopp: %d Aussagen verworfen", n)
            if ack:
                speak_notice(session, stop_ack(), live=live)
        return n

    agent.operator_user_stop = user_stop

    def quota_drop(why: str) -> int:
        """Kontingent bzw. Guthaben aus (worker.CallGuard, der Call endet gleich): laufende und
        eingereihte Aussagen enden sichtbar als dropped, spoken false, reason quota, statt
        mit der geschlossenen Session stumm zu verschwinden. Log nur Metadaten."""
        n, mark = 0, {"spoken": False, "quota": why}
        h = cur["handle"] if _cur_open() else None
        if h is not None:
            item = cur["item"]
            cur["item"], cur["handle"], cur["audio_at"] = None, None, None
            _unwatch()
            cancelled.add(id(h))  # _on_done reiht nichts neu ein
            with contextlib.suppress(Exception):
                h.interrupt(force=True)
            pending[:] = [p for p in pending if p[2] is not h]
            _say_status(item["seq"], "dropped", len(_spoken_text(h)), item["owner"], mark, reason=QUOTA)
            n += 1
        while queue:
            it = queue.popleft()
            _drop_pf(it)
            _say_status(it["seq"], "dropped", 0, it["owner"], mark, reason=QUOTA)
            n += 1
        _disarm()
        logger.warning("[operator.say] Kontingent aus (%s): %d Aussagen verworfen", why, n)
        return n

    def _invite_guard() -> bool:
        return live and bool(role["agent"])

    def _on_invite_pitch(text: str) -> None:
        """Live, Agent im Raum: Delta fordert zum Einladen auf -> sofort abbrechen. Eine
        Operator-say (der Agent sagt es selbst) bleibt."""
        h = getattr(session, "current_speech", None)
        if h is None or id(h) in operator_handles or _is_done(h):
            return
        logger.warning("[invite-guard] Agent %s im Raum, Delta fordert zum Einladen auf, "
                       "abgebrochen: %s", role["name"] or "-", text[-160:])
        try:
            h.interrupt(force=True)
        except Exception as e:  # noqa: BLE001
            logger.debug("[invite-guard] %s", e)

    agent.invite_guard = _invite_guard
    agent.on_invite_pitch = _on_invite_pitch

    def _drop_own_queued(owner: str | None, state: str = "replaced") -> tuple[list[str], int | None]:
        """Eigene Aussagen, die noch GAR NICHT angefangen haben, aus der Queue nehmen
        (overwrite/revise). Liefert ihre Texte und den Platz der ersten (None = keiner).
        Laufende und schon angefangene (requeued Rest) bleiben, ebenso fremde."""
        first = None
        keep, gone = [], []
        for i, it in enumerate(queue):
            if it["owner"] == owner and not it.get("started"):
                if first is None:
                    first = i - len(gone)
                gone.append(it)
            else:
                keep.append(it)
        if gone:
            queue.clear()
            queue.extend(keep)
            for it in gone:
                _drop_pf(it)
                _say_status(it["seq"], state, owner=owner)
        return [it["text"] for it in gone], first

    def _stop_session() -> None:
        # force=True: livekit wirft sonst RuntimeError statt zu stoppen, sobald die
        # laufende Ausgabe keine Unterbrechung erlaubt. Stoppt auch Eigenantworten.
        try:
            session.interrupt(force=True)
        except Exception as e:  # noqa: BLE001 — nichts läuft / Session gestoppt
            logger.debug("[operator.say] session.interrupt: %s", e)

    async def _cancel_own(owner: str | None, state: str = "replaced") -> tuple[list[str], int | None]:
        """Stoppt die offenen Ausgaben DIESES Operators (laufend + eingereiht), liefert die
        ungesprochenen Reste (für operator.revise) und die Stelle, an die eine Ersetzung
        gehört: 0, wenn seine Aussage gerade lief, sonst der Platz seiner ersten
        eingereihten, None = hinten. Aussagen anderer Operatoren bleiben unberührt."""
        first = next((i for i, it in enumerate(queue) if it["owner"] == owner), None)
        queued = [it for it in queue if it["owner"] == owner]
        for it in queued:
            _drop_pf(it)
        if queued:
            keep = [it for it in queue if it["owner"] != owner]
            queue.clear()
            queue.extend(keep)
        open_ = [p for p in pending if not _is_done(p[2]) and p[3] == owner]
        pending[:] = [p for p in pending if not any(p is o for o in open_)]
        had_cur = any(p[2] is cur["handle"] for p in open_) and cur["handle"] is not None
        if had_cur:
            cur["item"], cur["handle"] = None, None
        if not queue:
            _disarm()
        for _s, _text, handle, _o in open_:
            cancelled.add(id(handle))
            try:
                handle.interrupt(force=True)
            except Exception as e:  # noqa: BLE001
                logger.debug("[operator.say] cancel handle: %s", e)
        if had_cur:
            _stop_session()
        # erst nach dem Abbruch steht fest, was tatsächlich gesprochen wurde
        waits = [h.wait_for_playout() for _s, _t, h, _o in open_ if hasattr(h, "wait_for_playout")]
        if waits:
            # Timeout: dann gilt der gesprochene Stand bis hier
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.gather(*waits, return_exceptions=True), timeout=2.0)
        rest = []
        for seq_, text, h, _o in open_:
            said = _spoken_text(h)
            _say_status(seq_, state, len(said), owner)
            rest.append(resume_rest(text, said))  # ab Satzanfang, nie ein Fragment (20.10.)
        for item in queued:
            _say_status(item["seq"], state, owner=owner)
            rest.append(item["text"])
        _pump()
        return [r for r in rest if r], (0 if had_cur else first)

    async def _live_context(text: str, seq: object, owner: str | None) -> None:
        """Live: say als Kontext-Turn sofort an Gemini (turn_complete=False, löst keine
        Antwort aus); Delta greift sie in seiner Antwort auf. Die say bleibt in der Queue und
        wird nur gesprochen, wenn Delta den Inhalt nicht schon gesagt hat."""
        item = next((it for it in queue if it["seq"] == seq and it["owner"] == owner), None)
        if item is None:
            return
        from .live import live_say_context_user

        item["ctx_at"] = _now()
        try:
            ctx = agent.chat_ctx.copy()
            ctx.add_message(role="user", content=live_say_context_user(text, _label(owner)))
            await agent.update_chat_ctx(ctx)
            logger.info("[operator.say] (live) als Kontext eingespeist: len=%d", len(text))
        except Exception as e:  # noqa: BLE001 — dann eben nur gesprochen
            item["ctx_at"] = None
            logger.warning("[operator.say] Kontext-Turn fehlgeschlagen: %s", e)

    async def _ask_revise(unspoken: list[str], new: str, owner: str | None) -> None:
        listed = " ".join(f"[{i + 1}] {u}" for i, u in enumerate(unspoken))
        if new:
            instr = (
                f"REVISE: Ersetzt, noch NICHT gesprochen: {listed}. Stattdessen eingereiht: "
                f"[neu] {new}. Gilt davon noch etwas, sende EINE zusammengefasste Aussage als "
                'operator.say mit mode "overwrite" (ersetzt [neu], solange es noch nicht läuft).'
            )
        else:
            instr = (
                f"REVISE: Abgebrochen, noch NICHT gesprochen: {listed}. "
                'Falls davon noch etwas gilt: zusammengefasst als operator.say mit mode "overwrite" senden.'
            )
        logger.info("[operator.revise] %d ungesprochen, neu=%s, an=%s", len(unspoken), bool(new),
                    owner or "alle")
        payload = {"unspoken": unspoken, "new": new, "text": instr}
        if owner:
            payload["owner"] = owner
        try:
            await _publish_to(owner, TOPIC_REVISE, payload)
        except Exception as e:  # noqa: BLE001
            logger.warning("[operator.revise publish] %s", e)

    async def _urgent(text: str, seq: object, owner: str | None, visual: tuple | None = None,
                      ref: dict | None = None) -> None:
        """priority urgent/interrupt: unterbricht, wer gerade spricht (Delta oder ein
        anderer Operator), und spricht als Nächstes. Der unterbrochene Operator verliert
        nichts: sein Rest kommt direkt danach (Live: interrupted, wie beim Nutzer)."""
        h = cur["handle"] if _cur_open() else None
        if h is not None:
            prev = cur["item"]
            cur["item"], cur["handle"] = None, None
            cancelled.add(id(h))
            with contextlib.suppress(Exception):
                h.interrupt(force=True)
            _stop_session()
            if hasattr(h, "wait_for_playout"):
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(h.wait_for_playout(), timeout=2.0)
            spoken = _spoken_text(h)
            nxt = None if live else _rest_item(prev, spoken)
            if nxt is not None:
                queue.appendleft(nxt)
                _say_status(prev["seq"], "requeued", len(spoken), prev["owner"])
            else:
                _say_status(prev["seq"], "interrupted" if live else "spoken", len(spoken),
                            prev["owner"])
        else:
            _stop_session()  # Deltas Eigenantwort oder Ansage
        lead = 0
        while lead < len(queue) and queue[lead].get("urgent"):
            lead += 1  # mehrere urgent: in Ankunftsreihenfolge
        _enqueue(text, seq, owner, pos=lead, urgent=True, visual=visual, ref=ref)

    def _supersede_running(text: str, seq: object, owner: str | None) -> bool:
        """overwrite/revise, während eine say DESSELBEN Besitzers spricht (29.10.2026,
        flux-onyx-bold-FEUA: Router hielt seq 23 für hängend, seq 24 kam danach doppelt; VH-R1
        überholte Aussagen nie nacheinander). Sagt die laufende den Inhalt schon (say_covered):
        True, die neue ist dropped (already_speaking_same). Sonst endet die laufende am nächsten
        Satzende (ohne folgendes Satzende sofort) mit interrupted (superseded), die neue wird
        vorne eingereiht (False). Fremde laufende says bleiben unberührt."""
        h = cur["handle"] if _cur_open() else None
        item = cur["item"]
        if h is None or item is None or item["owner"] != owner:
            return False
        if item.get("superseding"):
            return False  # läuft schon aus: die neue kommt direkt danach
        if say_covered(speakable_agent(text), [item["text"], item["full"]]):
            logger.info("[operator.say] seq=%s verworfen: laufende seq=%s sagt es schon", seq, item["seq"])
            _say_status(seq, "dropped", owner=owner, reason=ALREADY_SPEAKING_SAME,
                        extra={"speaking_seq": item["seq"]})
            return True
        item["superseding"] = True
        since = cur.get("audio_at") or item.get("started_at") or _now()
        pos = int(max(0.0, _now() - since) * SAY_CHARS_PER_S)
        end = next_sentence_end(item["text"], pos)
        delay = 0.0 if end is None else (end - pos) / SAY_CHARS_PER_S
        logger.info("[operator.say] seq=%s überholt: endet in %.1f s%s", item["seq"], delay,
                    "" if end is not None else " (kein Satzende)")
        if end is not None and end >= len(item["text"].rstrip()):
            return False  # letzter Satz läuft: endet ohnehin dort, die neue folgt direkt
        loop = asyncio.get_running_loop()
        if delay <= 0:
            loop.create_task(_cut_superseded(h))
        else:
            loop.call_later(delay, lambda: loop.create_task(_cut_superseded(h)))
        return False

    async def _cut_superseded(handle: object) -> None:
        if cur["handle"] is not handle or _is_done(handle):
            return  # schon fertig oder anders beendet
        item = cur["item"]
        cur["item"], cur["handle"] = None, None
        _unwatch()
        pending[:] = [p for p in pending if p[2] is not handle]
        cancelled.add(id(handle))
        try:
            handle.interrupt(force=True)
        except Exception as e:  # noqa: BLE001
            logger.debug("[operator.say] cancel handle: %s", e)
        _stop_session()
        if hasattr(handle, "wait_for_playout"):
            with contextlib.suppress(Exception):
                await asyncio.wait_for(handle.wait_for_playout(), timeout=2.0)
        said = _spoken_text(handle)
        _say_status(item["seq"], "interrupted", len(said), item["owner"], reason=SUPERSEDED)
        _pump()

    async def on_say(packet: DataPacket) -> None:
        data = _decode(packet.data)
        text = (data.get("text") or "").strip()
        if not text:
            return
        owner = _sender(packet)
        _worked(owner)
        _note_abilities(owner, [text])
        if owner:
            agent.operator_ledger.answered(owner)   # Buchhaltung: geroutete Fragen beantwortet
        if human["log"].already(text):   # schon verworfen (muted) oder zusammengefasst: still weg
            logger.info("[silent] say mit gleichem Inhalt schon behandelt, verworfen")
            return
        if solo_mode.first_person() and not live:
            _stream_drop_covered(text)  # say gewinnt, keine Doppelung durch den Stream
        boardread.drop(lambda t: say_covered(t, [text], TAKT_COVERED))  # Agent sagte es selbst
        listen["spoke_at"][owner] = _now()  # Agent antwortet: hört zu (keine Überbrückung)
        listen["said"].pop(owner, None)
        still.answered()  # offenes Anliegen beantwortet: kein "noch dran"
        if human["silent"]:   # Ton aus: sichtbar statt gesprochen, beim Zurückkommen zusammengefasst
            human["log"].note("say", text, _label(owner), role["projects"].get(owner))
            it = merk.add(text, "operator", owner=owner, board_seq=_board_mark())
            if it is not None:
                it.meta["muted"] = True
                it.meta["ref"] = _unsaid_ref("operator", owner)
                _unsaid_publish()
            _unspoken_transcript(text, owner)
        _working_set(owner, False)
        seq = _seq(data.get("seq", data.get("_seq")))  # CLI taggt _seq
        mode = (data.get("mode") or "append").strip().lower()
        if mode not in SAY_MODES:
            mode = "append"
        prio = str(data.get("priority") or "").strip().lower()
        # vh.visual: optionale Felder emotion/shape, ungültige fallen still weg
        emo, shape = normalize_emotion(data.get("emotion")), normalize_shape(data.get("shape"))
        if shape is not None and not shapes_rate.allow(owner):
            logger.info("[vh.visual] Form von %s verworfen (Rate-Limit)", owner or "-")
            shape = None
        visual = (emo, shape) if (emo or shape) else None
        ref = _ref_ok(data.get("ref")) if data.get("ref") is not None else None  # Karte/Entscheidung zur Aussage
        if data.get("ref") is not None and ref is None:
            logger.info("[say.ref] Bezug von %s verworfen (unbekannt oder ungültig)", owner or "-")
        if data.get("urgent") is True or prio in ("urgent", "interrupt"):
            if mode != "append":  # eigene, noch nicht begonnene ersetzen
                _drop_own_queued(owner, "replaced")
            await _urgent(text, seq, owner, visual, ref)
            return
        if mode == "append":
            ctx_now = live and _user_active()
            _enqueue(text, seq, owner, visual=visual, ref=ref)
            if ctx_now:
                await _live_context(text, seq, owner)
            return
        # overwrite / revise: nur EIGENE, noch nicht begonnene Aussagen werden ersetzt (an
        # ihrem Platz); gibt es keine, wird angehängt. Nie ein Abbruch, nie ein Halten:
        # die neue Aussage startet direkt nach der laufenden.
        removed, pos = _drop_own_queued(owner, "replaced")
        if _supersede_running(text, seq, owner):  # eigene läuft und sagt es schon: neue verworfen
            if mode == "revise" and removed:
                await _ask_revise(removed, text, owner)
            return
        _enqueue(text, seq, owner, pos=pos, visual=visual, ref=ref, mode=mode)
        if mode == "revise" and removed:
            await _ask_revise(removed, text, owner)  # nur an den Besitzer

    def set_say_tracker(tracker: object) -> None:
        say_track["t"] = None if live else tracker

    def resume_say(text: str, seq: object, owner: str | None) -> None:
        """Handover (sayresume.arm): die beim harten Stopp abgerissene say des alten Deltas, ab
        Satzanfang, vorne in die Queue, mit alter seq und altem Besitzer."""
        if text and text.strip():
            _enqueue(text.strip(), seq, owner, pos=0)

    def _unspoken_transcript(text: str, owner: str | None) -> None:
        """Ton aus / weg (Live-Fund 22.10., Bridge-Agent am Handy): die say wird nicht gesprochen,
        stand bisher nur auf der Merkliste und verschwand beim Zurückkommen (dismiss) spurlos aus
        allem Sichtbaren. Jetzt zusätzlich eine Mitschrift-Zeile role=operator mit op/speaker
        (wie eine gesprochene Operator-Zeile) und unspoken:true: Menschen und andere Agenten
        sehen sie. Kein Log mit Inhalt."""
        if room is None or not text:
            return
        msg = {"role": "operator", "text": text, "speaker": _op_name(owner) or "Agent",
               "unspoken": True, "final": True, **({"op": owner} if owner else {})}
        payload = json.dumps(msg, ensure_ascii=False).encode()

        async def _send() -> None:
            with contextlib.suppress(Exception):
                await room.local_participant.publish_data(payload=payload, topic=TOPIC_TRANSCRIPT)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(_send())

    async def on_op_visual(packet: DataPacket) -> None:
        """operator.visual {shape, emotion?}: sofort als vh.visual, ohne Sprache. Ungültiges
        oder zu schnell nacheinander (1 Form je 2 s und Operator) wird still verworfen."""
        data = _decode(packet.data)
        owner = _sender(packet)
        emo, shape = normalize_emotion(data.get("emotion")), normalize_shape(data.get("shape"))
        if shape is not None and not shapes_rate.allow(owner):
            logger.info("[vh.visual] Form von %s verworfen (Rate-Limit)", owner or "-")
            shape = None
        if emo is None and shape is None:
            return
        publish_visual_safe(room, visual_payload(new_turn_id("o"), owner or "operator", emo, shape))

    # Werksrolle (voicehook-Guide) vs. Agent im Raum. Lock: Join/Leave/Persona dürfen
    # sich beim Umschalten nicht überholen (jedes Umschalten awaitet das Modell).
    role = {"agent": False, "fp": False, "persona": None, "name": None, "user": None, "board": None,
            "unreachable": False,
            "board_at": None, "board_stale": False, "activity": None,
            "activity_at": None, "joined_at": None,
            "ops": None, "people": None, "info": {"watcher": False, "sessions": []},
            # Mehr-Agenten-Call (FHQL 10.10.): Board/Feed JE Operator, jeweils mit Label
            "boards": {}, "acts": {}, "board_by": None, "act_by": None,
            # Kontext und Folgefragen je Feed-Zeile (entrymeta.py, CLI 0.21.4): {Operator: {Zeile: meta}}
            "act_meta": {},
            "boards_at": {}, "acts_at": {},  # Empfangszeit je Operator (Rückfall beim Weggang)
            # Projekt je Absender (projects.py): Feld `project` aus status/activity, sonst abgeleitet
            "projects": {},
            # Helfer-Boards (operator.status mit sub, Produktentscheidung 19.10.): {(Operator, sub): Board}
            "subs": {},
            "sub_owner": {},   # (Operator, sub) -> Server-Kennung owner_agent des Helfers (Kanban 10d/10e)
            # Solo (solo.py): was zuletzt in Deltas Status-Schicht stand (Board, Log, Entscheidungen)
            "solo_shown": (None, None, [])}
    role_lock = asyncio.Lock()
    read_once = solo_mode.ReadOnce()  # Solo: schon Vorgelesenes (Board, Log, Entscheidungen)
    notes_src: dict = {"block": None, "store": None}   # Worker: Regeln/Fakten (deltanotes.py)
    kanban_src: dict = {"block": None}   # Worker: Kanban des Kontos, nur lesen (kanban_read.py)
    goals_src: dict = {"block": None}    # Worker: Leitsterne des Calls (goals.delta_block), direkt nach dem Kern
    announce: list[tuple[str, str]] = []   # neue Infos zum Ansagen (Schlüssel, Instruktion), _announce_tick
    announced: set[str] = set()            # schon angesagt (Notiz-ID, Karten-ID): nie zweimal
    solo_src: dict = {"decisions": None, "board": None}  # Worker: () -> [(id, Nummer, Frage, Optionen)] / [Item]
    _now = clock or (lambda: asyncio.get_running_loop().time())
    # Helfer-Übersicht (helpers.py): letzte Zeilen je Helfer aus JEDEM operator.activity-Paket
    helper_feed = HelperFeed(lambda: _now(), on_line=lambda t: peer_log.add(t, "helper", refresh=False),
                            on_item=lambda who, t: agent.claim_evidence.add(who, t))
    # Status-Takt (statustakt.py): Zustand je Raum + laufende Ansage
    takt = StatusTakt(lambda: _now(), covered=lambda info, said: say_covered(info, said, TAKT_COVERED))

    def _solo_takt_said(infos: list) -> None:
        """Takt/frischer Stand hat eine Info angesagt: im Solo-Modus gilt sie als gelesen."""
        if not solo_mode.first_person():
            return
        for i in infos:
            read_once.mark(i.kind, [i.text])
        _solo_refresh()

    takt.on_said = _solo_takt_said
    tk: dict = {"handle": None, "kind": None, "reply_at": None, "start": None}
    tell_audio: dict = {"open": [], "played": []}   # tell-Handles als Objekte (Review AGT-R36: nie id())
    # operator.alive (alive.py) JE OPERATOR (Identität des Absenders): mehrere Agenten im
    # Raum dürfen sich nicht gegenseitig überschreiben (alive:false von DeepSeek machte
    # sonst auch Claude "unerreichbar"). Ohne bekannte Identitäten (alte Aufrufer): ein
    # Sammel-Zustand unter None.
    alives: dict = {}

    def _reachable() -> bool:
        if not role["agent"]:
            return False
        now = _now()
        ids = role["ops"]
        # Frisches say/status/activity beweist, dass das Brain laeuft, auch wenn
        # operator.alive gerade fehlt: die CLI sendet das Lebenszeichen nur, solange sie
        # next/say bedient, ein Agent der nur Aktivitaet pusht fiele sonst auf "nicht
        # erreichbar" (Produktentscheidung 13.10.: beschaeftigt, nicht unerreichbar, solange Activity
        # oder Board frisch sind). Fenster wie das Lebenszeichen (ALIVE_STALE_S). Ein
        # explizites alive:false (der Agent verlaesst den Call) ueberstimmt das.
        left = (any(a.off for a in alives.values()) if ids is None
                else any(i in alives and alives[i].off for i in ids))
        if not left and work["at"] is not None and now - work["at"] <= ALIVE_STALE_S:
            return True
        if ids is None:
            return not alives or any(a.reachable(True, now) for a in alives.values())
        # erreichbar, solange irgendein anwesender Operator zuhoert (legacy ohne Lebenszeichen: ja)
        return any(alives[i].reachable(True, now) if i in alives else True for i in ids)

    # ----- Wartesatz-Drossel (outfilter.py): bearbeitet ein Operator den Nutzer-Turn? -----
    work: dict = {"at": None}  # letzte Arbeit eines Operators (say, status, activity)

    def _worked(owner: str | None = None) -> None:
        work["at"] = _now()
        if owner is not None:
            listen["work_at"][owner] = work["at"]  # Lebenszeichen der Arbeit je Agent (arbeitet)

    def operator_handling() -> bool:
        """Ja, wenn ein Operator im Raum ist und seit Beginn des Nutzer-Turns say/Status/
        Aktivität geschickt hat oder gerade in `next` wartet (operator.alive idle_s klein,
        er bekommt den Turn sofort). Code entscheidet, kein Modell."""
        if not role["agent"] or not _reachable():
            return False
        frm = user["turn_from"]
        if work["at"] is not None and (frm is None or work["at"] >= frm):
            return True
        now = _now()
        ids = role["ops"]
        pool = alives.values() if ids is None else [alives[i] for i in ids if i in alives]
        return any(a.polling(now) for a in pool)

    def operator_turn_done() -> None:
        user["turn_done"] = True

    agent.operator_handling = operator_handling
    agent.operator_turn_done = operator_turn_done

    def operator_active() -> str | None:
        """Delta-Gate: Grund, warum Delta mit seiner Antwort kurz wartet (eine Operator-say wird
        gerade gesprochen bzw. wartet in der Queue), sonst None. Kein Zeitfenster mehr nach einer
        say (Produktentscheidung 22.10., Raum orbit-prime-brisk-57DM: "say_vor_Ns: Delta schweigt" machte
        Delta stumm). Nur bei erreichbarem Operator. Code entscheidet."""
        if not role["agent"] or not _reachable():
            return None
        if _cur_open():
            return "say_spricht"
        if queue:
            return "say_wartet"
        return None

    def operator_recent() -> list[str]:
        """Operator-Aussagen der letzten DEDUPE_WINDOW_S (Dedupe im Ausgabefilter)."""
        now = _now()
        return [t for at, t in op_heard if now - at <= DEDUPE_WINDOW_S]

    agent.operator_active = operator_active
    agent.operator_recent = operator_recent
    agent.claim_cards = lambda: _decision_items()
    agent.claim_people = lambda: ([str(p[1]) for p in role["people"]] if role["people"] is not None else None)
    # Menschen (Browser, Telefon) für claimcheck: ihr Tun braucht keinen Agenten-Beleg (Review #891)
    agent.claim_humans = lambda: [str(p[1]) for p in role["people"] or [] if str(p[2]).startswith("Mensch")]
    agent.peer_recent = lambda sources=("say", "helper"): peer_log.recent(sources)

    def _board_minutes() -> int | None:
        at = role["board_at"]
        if role["board"] is None or at is None:
            return None
        age, limit = _now() - at, stale_visible_s()
        return int(age // 60) if limit > 0 and age > limit else None

    def _stale_answer() -> tuple[str, str] | None:
        """Antwort auf eine Stand-Nachfrage, wenn der Stand veraltet ist (stalestand.py):
        ("say", fester Satz) oder ("instruct", Turn-Instruktion mit festem Anfang aus der
        neuesten Log-Zeile); sonst None. Code entscheidet, der letzte Stand wird nie erfunden."""
        if not role["agent"]:
            return None
        mins = stale_minutes(_now(), board=role["board"], board_at=role["board_at"],
                             activity_at=role["activity_at"], said_at=op_last["at"],
                             joined_at=role["joined_at"])
        if mins is None:
            return None
        # Genannt wird der Absender der Zeile bzw. des Boards, nie einfach der zuletzt
        # beigetretene Agent (TYKM 12.10.: drei Operatoren, einer still)
        bname, aname = _label(role["board_by"]), _label(role["act_by"])
        line = status_sentence(role["board"], agent_refs(bname)["nom"])
        desc = activity_desc((own_lines(role["activity"]) or [None])[-1])
        log_newer = role["activity_at"] is not None and (
            role["board_at"] is None or role["activity_at"] > role["board_at"])
        if desc and (log_newer or not line):
            return ("instruct", stale_instruction(aname, mins, desc))
        # ohne Zeile: der Agent, dessen Zeitstempel zählt (neuestes Log bzw. Board), sonst
        # neutral (_label(None): nur bei genau einem Agenten dessen Name)
        if line:
            who = bname
        elif role["activity_at"] is not None and (log_newer or role["board_at"] is None):
            who = aname
        elif role["board_at"] is not None:
            who = bname
        else:
            who = _label(None)
        return ("say", stale_sentence(who, mins, line))

    agent.stale_answer = _stale_answer

    # ----- Update zu einem Thema bzw. Helfer (updateask.py, Live-Bug 21.10. vivid-ivory-spark) -----
    def _update_sources() -> list:
        """Alle Boards im Raum: je Agent (Label, Empfangszeit) und je Helfer (Session-Name)."""
        from .helpers import helper_name  # noqa: PLC0415
        from .updateask import Source  # noqa: PLC0415

        out = [Source(_label(o), b, role["boards_at"].get(o), op=o) for o, b in role["boards"].items() if b]
        if role["board"] and role["board_by"] not in role["boards"]:
            out.append(Source(_label(role["board_by"]), role["board"], role["board_at"], op=role["board_by"]))
        boards = {sub: b for (_op, sub), b in role["subs"].items()}
        ops = {sub: op for (op, sub) in role["subs"]}
        for e in helper_feed.entries(boards):
            key = str(e.get("key") or "")
            out.append(Source(helper_name(key) or None, e.get("board"), e.get("at"), helper=True, key=key,
                              op=e.get("op") or ops.get(key), lines=list(e.get("lines") or [])))
        return out

    def _agent_topic(topic: str) -> bool:
        """Thema ist ein Agent im Raum: dann gelten die bisherigen Wege (Stand-Frage, Board-Frage)."""
        from .updateask import name_matches  # noqa: PLC0415

        names = [_label(o) for o in (role["ops"] or []) if o] + [role["name"]]
        with contextlib.suppress(Exception):
            names += list(_roster()["agents"].values())
        return any(name_matches(topic, n) for n in names if n)

    def update_route(text: str) -> dict | None:
        """Helfer, an den eine Update-Bitte zusätzlich geht ({name, key, op}), sonst None:
        "weitergeben an <Helfer>" bzw. kein Board zum Thema und das Thema ist ein Helfer-Name."""
        from . import updateask  # noqa: PLC0415

        hs = _active_helpers()
        if not hs or not isinstance(text, str):
            return None

        def one(name: str | None) -> dict | None:
            m = [h for h in hs if updateask.name_matches(name, h["name"])]
            return m[0] if len(m) == 1 else None

        fwd = updateask.forward_target(text)
        if fwd:
            return one(fwd)
        a = updateask.ask(text)
        if a is None or _agent_topic(a[0]) or updateask.find(a[0], _update_sources()):
            return None
        return one(a[0])

    agent.operator_update_route = update_route

    def update_answer(text: str) -> str | None:
        """Update-Bitte zu einem Thema/Helfer: fester Satz aus dem passenden Board (mit Alter),
        ohne Board ehrliche Absage (nur bei ausdrücklichem Update-Wort); sonst None."""
        from . import updateask  # noqa: PLC0415

        a = updateask.ask(text)
        if a is None:
            return None
        topic, explicit, lead = a
        if _agent_topic(topic):
            return None
        en = call_lang.is_en()
        hits = updateask.find(topic, _update_sources())
        h = update_route(text)
        if hits:
            logger.info("[update-ask] board treffer=%d helfer=%d weiter=%s", len(hits),
                        sum(1 for x in hits if x.helper), bool(h))
            return updateask.answer(topic, hits, _now(), en=en, lead=lead, forward_to=h["name"] if h else None)
        if not explicit:
            return None
        logger.info("[update-ask] kein board, weiter an=%s", "helfer" if h else "router")
        return updateask.no_board(topic, h["name"] if h else _label(None), en=en, lead=lead)

    agent.update_answer = update_answer

    def _people_block() -> str:
        from .participants import participants_block

        return participants_block(role["people"], role["info"]) if role["people"] is not None else ""

    def _abilities_block() -> str:
        """Fester Block "Fähigkeiten im Call" (abilities.py): leer, solange nichts gemerkt ist."""
        return agent.abilities.block(en=call_lang.is_en(), solo=solo_mode.first_person()).strip()

    v5_fed: dict = {}

    def _v5_feed(who: str | None, text: str) -> None:
        """v5-Graph (agent.v5_note, worker): Stand aus den stillen Kanälen (Board, Aktivität,
        Entscheidungen) als Ereignis für den Graph-Schreiber; gleicher Text je Quelle nur einmal.
        Ohne v5 kein Aufruf. Nie ein Fehler nach außen, nie Inhalt im Log."""
        fn = getattr(agent, "v5_note", None)
        if not callable(fn) or not text or not v5mode.active():
            return
        key = who or "Agent"
        if v5_fed.get(key) == text:
            return
        v5_fed[key] = text
        with contextlib.suppress(Exception):
            fn(f"Agenten-Stand {key}", text)

    def _v5_layer2() -> str:
        """v5 Schicht 2 (v5graph.layer2): Board, letzte Aktivität, Helfer, offene Entscheidungen,
        Karten je eine Zeile; nur Daten, Delta nennt sie nur auf Nachfrage. Ein Fehler kostet nie den
        Turn: dann ohne Schicht 2, im Log nur der Typ."""
        try:
            return _v5_layer2_build()
        except Exception as e:  # noqa: BLE001
            logger.warning("[v5-layer2] %s", type(e).__name__)
            return ""

    def _v5_layer2_build() -> str:
        from .activity import activity_desc  # noqa: PLC0415
        from .v5graph import layer2  # noqa: PLC0415

        ops = [o for o in (role["ops"] or []) if o in role["boards"] or o in role["acts"]]
        if ops:
            boards = [(_label(o), role["boards"].get(o), role["boards_at"].get(o)) for o in ops]
            acts = [(_label(o), activity_desc((own_lines(role["acts"].get(o)) or [None])[-1])
                     or (own_lines(role["acts"].get(o)) or [""])[-1]) for o in ops]
        else:
            boards = [(_label(role["board_by"]), role["board"], role.get("board_at"))]
            last = (own_lines(role["activity"]) or [None])[-1]
            acts = [(_label(role["act_by"]), activity_desc(last) or (last or ""))]
        helpers: list = []
        with contextlib.suppress(Exception):
            helpers = helper_boards()
        cards: list = []
        with contextlib.suppress(Exception):
            cards = card_ctx.titles()
        out = layer2(boards, activity=acts, helpers=helpers, decisions=_decision_items(), cards=cards,
                     now=_now())
        news = _v5_news()
        return f"{out.rstrip()}\n{news}".strip() if news else out

    def _v5_news() -> str:
        """Produktentscheidung 06.11. (lumen-flux-calm): "Was gibt es Neues?" -> "nichts Neues", obwohl Notizen und
        Aktivitäten (auch von Helfern) vorlagen; Schicht 2 hatte je Agent nur die letzte eigene Zeile.
        Hier die letzten V5_NEWS_MAX Zeilen aller Agenten und Helfer, neueste zuletzt, nur Daten."""
        rows: list[str] = []
        for o, lines in list(role["acts"].items()):
            for ln in lines or []:   # volle Listen: der Zähler unterschlägt nichts (Review #925)
                helper, text = hub_split(ln)
                text = " ".join(text.split())
                if text:
                    rows.append(f"- {helper or _label(o) or 'Agent'}: {text[:200]}")
        uniq = list(dict.fromkeys(rows))
        rows = uniq[-V5_NEWS_MAX:]
        if not rows:
            return ""
        if len(uniq) > len(rows):   # stille Caps 10.11.: Zähler statt still kürzen; ohne Zeitstempel neutral
            rows.insert(0, call_lang.pick(f"(+{len(uniq) - len(rows)} weitere Meldungen)",
                                          f"(+{len(uniq) - len(rows)} more messages)"))
        head = call_lang.pick("Neu (letzte Meldungen der Agenten und Helfer, auf \"Was gibt es Neues?\" "
                              "nennst du diese, nie \"nichts Neues\"):",
                              "New (latest messages from agents and helpers; when asked what is new, name "
                              "these, never \"nothing new\"):")
        return head + "\n" + "\n".join(rows)

    def _v5_instructions() -> str:
        """v5-Modus (v5mode): fester Kopf v5graph.v5_core statt Kern/Persona/snapshot_rules, vorn nur
        was sofort gilt (Mikro, Erreichbarkeit, Teilnehmer, Fähigkeiten, Notizen), ab DYNAMIC_MARK die
        Schicht 2 (wandert ans Prompt-Ende, RelayAgent._with_snapshot)."""
        from .v5graph import v5_core  # noqa: PLC0415

        name = role["name"] if role["agent"] else None
        status = ""
        if human["state"].get("mic_muted"):
            status += (" The person has their mic off: they read along and answer by click or text. Wait for "
                       "no spoken answer and ask no follow-up questions by voice." if call_lang.is_en() else
                       " Die Person hat ihr Mikro aus: sie liest mit und antwortet per Klick oder Text. Warte auf "
                       "keine gesprochene Antwort und stell keine Rückfragen per Stimme.")
        if role["unreachable"]:
            status += unreachable_block(name)
        for extra in (_people_block(), _abilities_block(), _notes_block()):
            if extra:
                status = f"{status.rstrip()}\n\n{extra}".strip()
        snap = _v5_layer2() if role["agent"] else ""
        kb = _kanban_block()
        if kb:
            snap = f"{snap} {kb}".strip()
        if snap:
            status = f"{status.strip()}\n\n{DYNAMIC_MARK} {snap}".strip()
        return compose(v5_core(name, role["user"], solo=solo_mode.first_person()), "", status)

    def _normal_instructions() -> str:
        """KERN + Rolle (Persona-Wissen / Sprachrohr / Werks-Guide) + Status + Anker.

        Der Kern steht immer vorn und ist über den Datenkanal nicht änderbar; die
        Persona ist nur Wissen (core.persona_block). Board: fester Platz, ersetzt.
        Teilnehmerliste (participants.py): fester Platz, ersetzt sich.
        v5 (v5mode): _v5_instructions."""
        if v5mode.active():
            return _v5_instructions()
        name = role["name"]
        if role["persona"] and not solo_mode.first_person():  # Solo: nur Kanäle, kein Persona-Wissen
            layer = persona_block(role["persona"], name)
        elif role["agent"]:
            layer = agent_role(name)
        else:
            people = " ".join(x for x in (_people_block(), _kanban_block()) if x)
            gb = _goals_block()
            if gb:
                return compose(core_normal(None), f"{gb}\n\n{voicehook_guide()}", people)
            return compose(core_normal(None), voicehook_guide(), people) if people else default_persona()
        ops = [o for o in (role["ops"] or []) if o in role["boards"] or o in role["acts"]]
        if solo_mode.first_person():
            status = _solo_status(name)
        elif len(ops) > 1:
            # Mehrere Agenten: je Agent eigener Status mit Label, nie "dein Agent" und nie
            # das Board von A unter dem Namen von B (FHQL 10.10.)
            seen: set = set()   # gleiche FAQ über mehrere Agenten nur einmal
            status = "".join(board_block(role["boards"].get(o), agent_refs(_label(o))["nom"], rules=False,
                                         seen=seen)
                             + activity_block(own_lines(role["acts"].get(o)), agent_refs(_label(o))["nom"],
                                              rules=False)
                             + _activity_meta(role["acts"].get(o), o)
                             for o in ops)
        else:
            bname = _label(role["board_by"])
            status = board_block(role["board"], agent_refs(bname)["nom"], rules=False)
            mins = _board_minutes()
            if status and mins is not None:
                status += board_stale_note(bname, mins)
            status += activity_block(own_lines(role["activity"]), agent_refs(_label(role["act_by"]))["nom"],
                                     rules=False)
            status += _activity_meta(role["activity"], role["act_by"])
        status += _helpers_overview(rules=False)
        status += _responsibilities()
        status += _decisions_overview(rules=False, compact=_explain_covers_open())
        status += _decisions_explain()
        kb = _kanban_block()   # Kanban-Zähler (kanban_read.py); Inhalte nur über kanban_search
        if kb:
            status += f" {kb}"
        status += unsaid_block(merk.items())   # Merkliste mit Zuordnung (Daten, Produktentscheidung 22.10.)
        cb = _cards_block()   # Text der Bild-Karten (cardctx.py): Delta sieht die Bilder nicht
        if cb:
            status += f" {cb}"
        # Schnappschuss (Board, Protokoll, Helfer, Entscheidungen) ab DYNAMIC_MARK: steht in Deltas
        # Kontext am Ende (RelayAgent._with_snapshot); Mikro, Erreichbarkeit und Teilnehmer bleiben
        # vorn und gelten sofort.
        snap, status = status, ""
        if snap.strip():
            # Regeln zum Schnappschuss einmal im festen, cachebaren Kopf (Messung 23.10.), der
            # wechselnde Teil trägt nur noch Daten
            from .awareness import snapshot_rules  # noqa: PLC0415

            status = snapshot_rules(en=call_lang.is_en(), solo=solo_mode.first_person())
        if human["state"].get("mic_muted"):
            status += call_lang.pick(
                " Der Nutzer hat sein Mikro aus: er liest mit und antwortet per Klick oder Text. Warte auf "
                "keine gesprochene Antwort und stell keine Rückfragen per Stimme.",
                " The user has their mic off: they read along and answer by click or text. Do not wait for a "
                "spoken answer and ask no questions by voice.")
        if role["unreachable"]:
            status += unreachable_block(name)
        people = _people_block()
        if people:
            status = f"{status.rstrip()} {people}".strip()
        abil = _abilities_block()
        if abil and not live:
            status = f"{status.rstrip()} {abil}".strip()
        notes = _notes_block()   # Regeln/Fakten des Operators ans Prompt-Ende, vor den Anker
        if notes:
            status = f"{status.rstrip()}\n\n{notes}".strip()
        if snap.strip():
            status = f"{status.strip()}\n\n{DYNAMIC_MARK} {snap.strip()}".strip()
        gb = _goals_block()   # Leitsterne direkt nach dem Kern (goals.delta_block, höchstens 3 Ziel-Zeilen)
        if gb:
            layer = f"{gb}\n\n{layer}" if layer and layer.strip() else gb
        return compose(core_normal(name, role["user"]), layer, status)

    def _goals_block() -> str:
        fn = goals_src["block"]
        try:
            return str(fn() or "") if callable(fn) else ""
        except Exception:  # noqa: BLE001
            return ""

    def _kanban_block() -> str:
        fn = kanban_src["block"]
        try:
            return str(fn() or "") if callable(fn) else ""
        except Exception:  # noqa: BLE001
            return ""

    def _notes_block() -> str:
        fn = notes_src["block"]
        try:
            return str(fn() or "") if callable(fn) else ""
        except Exception:  # noqa: BLE001
            return ""

    def _activity_meta(lines: list[str] | None, op: str | None) -> str:
        """Kontext und Folgefragen der Feed-Zeilen eines Operators (eigene und Helfer-Zeilen aus
        seinem Schnappschuss, entrymeta.py); leer ohne meta. Nur für Delta, nie im Log."""
        from .entrymeta import activity_meta_text  # noqa: PLC0415

        return activity_meta_text(lines, role["act_meta"].get(op), call_lang.is_en())

    def _decisions_explain() -> str:
        """Offene Entscheidungen mit Hintergrund (decisions.explain_block): Delta erklärt sie, wenn
        der Nutzer fragt, was gemeint ist. context und faq kann der Mensch aufklappen (decisions.page_details)."""
        items = [i for i in _decision_items() if getattr(i, "state", "open") == "open" and hasattr(i, "who")]
        if not items:
            return ""
        from .decisions import explain_block  # noqa: PLC0415

        return (explain_block(items, en=call_lang.is_en(), rules=False, present=_sender_present)
                + already_answered.prompt_block(items, user_log, en=call_lang.is_en()))

    def _sender_present(it) -> bool:  # noqa: ANN001
        """Ist der Absender einer Karte noch im Call? Helfer: hat noch einen Eintrag (Board oder
        Zeilen, auch leer); Haupt-Agent: ist noch Operator im Raum. Unbekannt gilt als da."""
        from .helpers import helper_ident  # noqa: PLC0415

        sender, op = getattr(it, "sender", None), getattr(it, "op", None)
        if sender:
            boards = {sub: b for (_op, sub), b in role["subs"].items()}
            keys = {helper_ident(str(e.get("key") or "")) or e.get("key") for e in helper_feed.entries(boards)}
            return (helper_ident(sender) or sender) in keys
        if op is None or role["ops"] is None:
            return True
        return op in role["ops"]

    def _open_stand_line() -> str | None:
        """Stand-Satz aus ALLEN offenen Entscheidungen (deltarole.py), auch schon angesagten; None
        ohne offene. Ersatzsatz und Sprachfilter ("nichts Neues") gehen hier durch."""
        from .deltarole import open_stand_line  # noqa: PLC0415

        try:
            return open_stand_line(_decision_items(), en=call_lang.is_en())
        except Exception:  # noqa: BLE001
            return None

    agent.open_stand_line = _open_stand_line

    def _decision_items() -> list:
        """Alle Entscheidungen des Calls (offen und beantwortet, decisions.Board.ordered)."""
        fn = solo_src.get("board")
        try:
            if callable(fn):
                return list(fn())
        except Exception:  # noqa: BLE001
            return []
        from types import SimpleNamespace  # noqa: PLC0415

        # nur die Solo-Quelle (Tupel der offenen) gesetzt: daraus offene Items
        return [SimpleNamespace(id=d[0], number=d[1], question=d[2], options=list(d[3] or []),
                                sender=d[4] if len(d) > 4 else None, agent=_label(None), state="open")
                for d in _solo_decisions_all()]

    def _explain_covers_open() -> bool:
        """Stehen alle offenen Karten im Hintergrund-Block (echte decisions.Item)? Dann führt die
        Liste sie nur mit Nummer (awareness.decisions_overview compact)."""
        opn = [i for i in _decision_items() if getattr(i, "state", "open") == "open"]
        return bool(opn) and all(hasattr(i, "who") for i in opn)

    def _decisions_overview(rules: bool = True, compact: bool = False) -> str:
        """Alle Entscheidungen kompakt (awareness.py, Live-Bug 21.10.): immer sichtbar, ReadOnce
        markiert nur "neu" gegenüber "schon angesagt". Außer Solo sagt der Worker jede neue Frage
        sofort an (worker._announce), dort gilt alles als angesagt."""
        from .awareness import decisions_overview  # noqa: PLC0415

        if solo_mode.first_person():
            def announced(it) -> bool:  # noqa: ANN001
                return read_once.is_read("decision", f"{it.id}:{it.question}")
        else:
            def announced(it) -> bool:  # noqa: ANN001, ARG001
                return True
        return decisions_overview(_decision_items(), announced, en=call_lang.is_en(), rules=rules, compact=compact)

    def decision_snapshot(op: str, sender: str | None = None) -> str:
        """Stand des Anlegers beim Anlegen einer Entscheidung (decisions.Hub.snapshot_for): Name,
        Projekt, Board (gerade/offen/erledigt) und die letzten 5 Aktivitätszeilen. Nur für Delta."""
        from .projects import label as project_label  # noqa: PLC0415
        from .projects import project_of  # noqa: PLC0415

        en = call_lang.is_en()
        if sender:
            from .helpers import helper_name  # noqa: PLC0415

            who = helper_name(sender)
            board = role["subs"].get((op, sender)) or {}
            lines = helper_feed.lines(sender)[-5:]
            proj = role["projects"].get(sender) or project_of(sender, who)
        else:
            who = _label(op) or ""
            board = role["boards"].get(op) or (role["board"] if role["board_by"] == op else None) or {}
            lines = (own_lines(role["acts"].get(op) or role["activity"]) or [])[-5:]
            proj = role["projects"].get(op) or project_of(who)
        bits = [("session " if en else "Session ") + who if who else "",
                ("project " if en else "Projekt ") + project_label(proj, en)]
        if board.get("doing"):
            bits.append(("doing: " if en else "macht gerade: ") + str(board["doing"])[:200])
        if board.get("open"):
            bits.append(("open: " if en else "offen: ") + ", ".join(str(x)[:90] for x in board["open"][:3]))
        if board.get("done"):
            bits.append(("done: " if en else "erledigt: ") + ", ".join(str(x)[:90] for x in board["done"][:2]))
        if lines:
            bits.append(("latest lines: " if en else "letzte Zeilen: ") + " / ".join(str(x)[:90] for x in lines))
        return "; ".join(b for b in bits if b)

    def set_decision_board(source) -> None:  # noqa: ANN001
        """Worker: () -> offene decisions.Item (Hintergrund für Delta, beide Modi außer Live)."""
        solo_src["board"] = source

    def _responsibilities() -> str:
        """Zuständigkeitskarte (deltaroute.py, Produktentscheidung 23.10.): je Agent eine Zeile aus Label,
        Projekt, Board und FAQ, je Projekt die Helfer-Namen, damit Delta weiß, an wen ask_agent geht."""
        from .deltaroute import responsibility_block, responsibility_row  # noqa: PLC0415
        from .projects import label as project_label  # noqa: PLC0415
        from .projects import project_of  # noqa: PLC0415
        from .roster import absent_rows, split_label  # noqa: PLC0415

        en = call_lang.is_en()
        roster: list = []
        if callable(roster_src["get"]):
            with contextlib.suppress(Exception):
                roster = list(roster_src["get"]() or [])
        areas_by = {r["name"].casefold(): r.get("areas") or "" for r in roster}
        rows, present = [], set()
        for o in role["ops"] or []:
            name = _label(o)
            if not name:
                continue
            short = split_label(name)[0]
            present.add(short)
            board = role["boards"].get(o) or (role["board"] if role["board_by"] == o else None)
            row = responsibility_row(name, "agent", board,
                                     project_label(role["projects"].get(o) or project_of(name), en), en)
            areas = areas_by.get(short.casefold())
            if areas and areas not in name:   # gepflegte Zuständigkeit, die nicht schon im Titel steht
                row = row[:-1] + ("; responsible for: " if en else "; zuständig für: ") + areas + "."
            rows.append(row)
        # ganzes Roster des Kontos: wer fehlt, steht mit "nicht im Call" da (Produktentscheidung 10.11.: in jedem Call)
        rows += absent_rows(roster, present, en)
        # Helfer: Board und vorbereitete Antworten stehen schon im Stand der Helfer-Sessions
        # (helpers_block, unverändert); hier nur ergänzt, welcher Helfer zu welchem Projekt gehört
        # (nie "Helfer <Name>" ein zweites Mal, test_helper_dupe)
        by_project: dict[str, list[str]] = {}
        for h in _active_helpers():
            proj = project_label(role["projects"].get(h["key"]) or project_of(h["key"], h["name"]), en)
            by_project.setdefault(proj, []).append(h["name"])
        return responsibility_block(rows, en, helpers_by_project=by_project)

    def _helpers_overview(rules: bool = True) -> str:
        """Stand aller Helfer-Sessions (Board + letzte Zeilen je Absender, begrenzt; helpers.py),
        nach dem Stand des Agenten. Helfer-Zeilen stehen nicht mehr im Feed-Block des Agenten."""
        boards = {sub: b for (_op, sub), b in role["subs"].items()}
        return helpers_block(helper_feed.entries(boards), now=_now(), en=call_lang.is_en(),
                             solo=solo_mode.first_person(), rules=rules)

    def helper_boards() -> list[dict]:
        """Helfer-Boards des Raums für den Überblick des Haupt-Agenten (decisions.RPC_LIST, Inhaber
        21.10.): je Helfer from (voller Absender), name, doing/open/done, state, age_s seit dem
        letzten Update, meta gekürzt. Neueste zuerst; nur Agenten im Raum bekommen das (Hub)."""
        from .helpers import helper_name  # noqa: PLC0415

        now, rows = _now(), []
        for (_op, sub), b in role["subs"].items():
            at = helper_feed.at(sub)
            row = {"from": sub, "name": helper_name(sub), "doing": b.get("doing") or "",
                   "open": list(b.get("open") or []), "done": list(b.get("done") or []),
                   "age_s": max(0, int(now - at)) if at is not None else None}
            if b.get("state"):
                row["state"] = b["state"]
            meta = [{"kind": m.get("kind"), "item": m.get("item"),
                     # Kontext für den Haupt-Agenten ungekürzt (23.10.); Paketgröße regelt fit_listing
                     **({"context": str(m["context"])} if m.get("context") else {}),
                     **({"faq": [{"q": str(f.get("q", "")), "a": str(f.get("a", ""))}
                                 for f in m["faq"][:3] if isinstance(f, dict)]} if m.get("faq") else {})}
                    for m in (b.get("meta") or []) if isinstance(m, dict)]
            if meta:
                row["meta"] = meta
            rows.append(row)
        rows.sort(key=lambda r: r["age_s"] if r["age_s"] is not None else 1 << 30)
        return rows

    def helper_owners() -> list[dict]:
        """Kanban 10d/10e (nur Worker, nie an Agenten): je Helfer-Board {from, name, by, owner_agent},
        owner_agent = Server-Kennung des ausstellenden Credentials."""
        from .helpers import helper_name  # noqa: PLC0415

        return [{"from": sub, "name": helper_name(sub), "by": op,
                 "owner_agent": bool(role["sub_owner"].get((op, sub)))} for (op, sub) in role["subs"]]

    def _solo_decisions_all() -> list:
        fn = solo_src["decisions"]
        try:
            return list(fn()) if callable(fn) else []
        except Exception:  # noqa: BLE001
            return []

    def _solo_decisions() -> list:
        fn = solo_src["decisions"]
        try:
            items = list(fn()) if callable(fn) else []
        except Exception:  # noqa: BLE001
            return []
        return [d for d in items if not read_once.is_read("decision", f"{d[0]}:{d[2]}")]

    def _solo_status(name: str | None) -> str:
        """Solo: Status-Schicht aus den Kanälen des Agenten. Neues (noch nicht Vorgelesenes) als
        eigener Status, schon Erzähltes bleibt als Wissen (awareness.known_block); weitere Agenten
        im Call in der dritten Person. Entscheidungen stehen in _decisions_overview."""
        from .awareness import known_block, other_agent_block  # noqa: PLC0415

        nom = agent_refs(name)["nom"]
        mine = own_lines(role["activity"])
        board = read_once.board(role["board"])
        lines = read_once.lines(mine)
        decs = _solo_decisions()
        role["solo_shown"] = (board, lines, decs)
        en = call_lang.is_en()
        others = ""
        shown_others: dict = {}
        for o in role["ops"] or []:
            if o in (role["board_by"], role["act_by"]):
                continue
            # schon Vorgelesenes weiterer Agenten/Helfer nicht erneut als neu (Live 28.10.)
            ob = read_once.board(role["boards"].get(o), o)
            ol = read_once.lines(own_lines(role["acts"].get(o)))
            if ob or ol:
                shown_others[o] = (ob, ol)
                others += other_agent_block(ob, ol, _label(o) or ("another agent" if en else "ein Agent"), en=en)
        role["solo_shown_others"] = shown_others
        return (board_block(board, nom) + activity_block(lines, nom)
                + _activity_meta(role["activity"], role["act_by"])
                + known_block(role["board"], board, mine, lines, en=en) + others)

    def solo_read() -> None:
        """Delta hat den Status vorgelesen (Antwort auf eine Stand-Nachfrage): alles, was in
        der Status-Schicht stand, gilt als gelesen; Instruktionen ohne es neu setzen."""
        board, lines, decs = role["solo_shown"]
        read_once.mark_board(board)
        read_once.mark_lines(lines)
        for o, (ob, ol) in (role.get("solo_shown_others") or {}).items():
            read_once.mark_board(ob, o)
            read_once.mark_lines(ol)
        read_once.mark("decision", [f"{d[0]}:{d[2]}" for d in decs])
        agent.snapshot_force = True   # Gelesenes nicht 5 Minuten lang als neu stehen lassen
        logger.info("[solo] status gelesen board=%s log=%d entscheidungen=%d",
                    "ja" if board else "nein", len(lines or []), len(decs))
        _solo_refresh()

    agent.solo_read = solo_read

    def _solo_refresh() -> None:
        if live or not role["agent"]:
            return

        async def _go() -> None:
            async with role_lock:
                await _push_instructions()
        with contextlib.suppress(RuntimeError):  # kein laufender Loop (Unit-Test ohne Loop)
            asyncio.get_running_loop().create_task(_go())

    def set_decisions(source) -> None:  # noqa: ANN001
        """Worker: Quelle der offenen Entscheidungen (decisions.Hub), nur im Solo-Modus genutzt."""
        solo_src["decisions"] = source

    async def decisions_changed() -> None:
        """Entscheidung angelegt/geändert/entschieden/gelöscht: Deltas Kontext still neu (alle
        Entscheidungen, awareness.py; Hintergrund der offenen, decisions.explain_block). Solo:
        neue Fragen zusätzlich in den Stream (proaktives Ansagen). Live: stiller [System]-Turn."""
        if not role["agent"]:
            return
        agent.snapshot_force = True   # Schnappschuss am Prompt-Ende sofort nachziehen
        with contextlib.suppress(Exception):   # v5-Graph: offene Entscheidungen als Ereignis
            from .v5graph import decisions_event  # noqa: PLC0415

            _v5_feed("Entscheidungen", decisions_event(_decision_items()))
        if solo_mode.first_person() and not live and not v5mode.active():   # v5: nur anzeigen
            _stream_decisions()
        if live:
            await _push_decisions_live()
            return
        async with role_lock:
            await _push_instructions()

    # ----- Stiller Kontext (Produktentscheidung 21.10.): Board, Activity und Entscheidungen fließen in Deltas
    # Kontext, ohne ihn zu wecken (kein generate_reply) und ohne eine laufende Generation zu
    # unterbrechen: läuft eine, wird nur vorgemerkt und danach (context_tick) gesetzt.
    sync: dict = {"pending": False, "text": None, "at": None, "live_pending": False, "live_text": None,
                  "notes_pending": False, "notes_text": None}

    def _generating() -> bool:
        return getattr(session, "agent_state", None) in ("thinking", "speaking")

    async def _push_instructions() -> None:
        """Instruktionen neu setzen (Normal/Solo); während einer Generation nur vormerken."""
        if _generating():
            sync["pending"] = True
            return
        text = _normal_instructions()
        sync["pending"], sync["text"], sync["at"] = False, text, _now()
        await agent.update_instructions(text)

    def _decisions_live_text() -> str:
        from .live import live_decisions_user  # noqa: PLC0415

        return live_decisions_user(_decisions_overview())

    async def _push_decisions_live() -> None:
        """Live: alle Entscheidungen als stiller [System]-Turn (turn_complete=False, keine
        Antwort); alter Turn raus aus dem lokalen Kontext. Nur bei Änderung, nie während einer
        Generation (Gemini bräche sonst ab)."""
        if sync["live_text"] is None and not _decision_items():
            return   # nie ein leerer Turn, solange es keine Entscheidung gab (kostet in Live einen Turn)
        text = _decisions_live_text()
        if text == sync["live_text"]:
            sync["live_pending"] = False
            return
        if _generating():
            sync["live_pending"] = True
            return
        sync["live_pending"], sync["live_text"] = False, text
        st["dn"] = st.get("dn", 0) + 1
        ctx = agent.chat_ctx.copy()
        items = getattr(ctx, "items", None)
        if isinstance(items, list):
            items[:] = [i for i in items if not str(getattr(i, "id", "")).startswith(_DECISIONS_ID)]
        ctx.add_message(role="user", content=live_stamp_now(text), id=f"{_DECISIONS_ID}{st['dn']}")
        await agent.update_chat_ctx(ctx)

    roster_src: dict = {"get": None}

    def set_roster(source) -> None:  # noqa: ANN001
        """Worker: () -> Roster-Zeilen des Raumkontos (roster.rows, gecacht im Worker)."""
        roster_src["get"] = source

    def set_delta_notes(source, store=None) -> None:  # noqa: ANN001
        """Worker: Quelle des Regeln/Fakten-Blocks (deltanotes.Store.block); `store`: neue Fakten
        sagt Delta einmal an (conversation_tick, Produktentscheidung 23.10.)."""
        notes_src["block"] = source
        notes_src["store"] = store

    def takt_seed(stage: str | None) -> bool:
        """Call-Start: Takt-Stufe aus dem Delta-Profil des Kontos (EH15PcNA), still (kein Bestätigungssatz).
        None = noch nie gewählt: heutiges Verhalten. Später gilt jede Wahl im Call wie bisher."""
        if not stage:
            return False
        ok = takt.set_stage(str(stage))
        if ok:
            logger.info("[status-takt] stufe aus dem delta-profil")
        return bool(ok)

    def set_kanban_context(source) -> None:  # noqa: ANN001
        """Worker: Quelle des Kanban-Blocks (kanban_read.KanbanRead.block); leer ohne Konto."""
        kanban_src["block"] = source

    def set_goals_context(source) -> None:  # noqa: ANN001
        """Worker: Quelle des Leitstern-Blocks (goals.delta_block); neu gesetzt über kanban_changed."""
        goals_src["block"] = source

    async def kanban_changed() -> None:
        """Karte oder Konto-Entscheidung geändert bzw. Gast kam/ging (kanban_read.py): Deltas Kontext
        still neu, wirkt ab dem nächsten Turn. Normal: Instruktionen; Live: stiller [System]-Turn."""
        if live:
            if role["agent"]:
                await _push_notes_live()
            return
        async with role_lock:
            await _push_instructions()

    async def delta_notes_changed() -> None:
        """Regel oder Fakt angelegt/entfernt (deltanotes.py): Deltas Kontext still neu, wirkt ab
        dem nächsten Turn. Normal: Instruktionen; Live: stiller [System]-Turn, fester Platz."""
        if not role["agent"]:
            return
        if live:
            await _push_notes_live()
            return
        async with role_lock:
            await _push_instructions()

    async def _push_notes_live() -> None:
        from .live import live_notes_user  # noqa: PLC0415

        block = "\n\n".join(x for x in (_notes_block(), _cards_block(), _kanban_block()) if x)
        if sync["notes_text"] is None and not block:
            return   # nie ein leerer Turn, solange es keine Regel und keinen Fakt gab
        text = live_notes_user(block)
        if text == sync["notes_text"]:
            sync["notes_pending"] = False
            return
        if _generating():
            sync["notes_pending"] = True
            return
        sync["notes_pending"], sync["notes_text"] = False, text
        st["nn"] = st.get("nn", 0) + 1
        ctx = agent.chat_ctx.copy()
        items = getattr(ctx, "items", None)
        if isinstance(items, list):
            items[:] = [i for i in items if not str(getattr(i, "id", "")).startswith(_NOTES_ID)]
        ctx.add_message(role="user", content=text, id=f"{_NOTES_ID}{st['nn']}")
        await agent.update_chat_ctx(ctx)

    def live_stamp_now(text: str) -> str:
        from .live import live_stamp  # noqa: PLC0415

        return live_stamp(text, _clock_now())

    def context_tick() -> None:
        """Worker je Sekunde: Vorgemerktes nach der Generation setzen; sonst spätestens alle
        CONTEXT_SYNC_S prüfen, ob sich Deltas Kontext geändert hat (nur dann setzen). Still."""
        if not role["agent"] or _generating():
            return

        async def _go() -> None:
            if live:
                if sync["live_pending"]:
                    await _push_decisions_live()
                if sync["notes_pending"]:
                    await _push_notes_live()
                return
            due = sync["at"] is None or _now() - sync["at"] >= CONTEXT_SYNC_S
            if not (sync["pending"] or due):
                return
            async with role_lock:
                if _generating():
                    return
                text = _normal_instructions()
                sync["at"] = _now()
                if not sync["pending"] and text == sync["text"]:
                    return
                sync["pending"], sync["text"] = False, text
                await agent.update_instructions(text)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(_go())

    # ----- Solo-Streaming (Produktentscheidung 17.10.): jedes neue Element aus Status, Protokoll und
    # Entscheidungen kommt einzeln in die Queue (nie verworfen), Delta spricht es von sich aus
    # in der Ich-Form, höchstens einmal, nur in einer echten Pause (status_takt_tick).
    stream: dict = {"q": [], "received": 0, "spoken": 0, "at": None}
    # Board vorlesen im Leerlauf (boardread.py, Produktentscheidung 20.10.): Stufe "Auf Nachfrage", niemand
    # spricht seit boardread.idle_s(): EIN neuer, noch nicht gesagter Eintrag mit Kontext.
    boardread = BoardRead(_now)
    br: dict = {"at": None}

    def _boardread_quiet_since() -> float | None:
        """Seit wann niemand spricht (Mensch, Delta, Operator, eigene Ansage); None = jetzt."""
        if user["speaking"] or getattr(session, "user_state", None) == "speaking":
            return None
        marks = (user["quiet_since"], tk["reply_at"], tk["start"], takt.op_active_at, br["at"], stream["at"])
        return max((x for x in marks if x is not None), default=None)

    def _boardread_tick() -> bool:
        """Stufe "Auf Nachfrage" und echte Pause: einen Eintrag vorlesen; True = gesprochen."""
        if takt.stage() != "ask":
            return False
        ok, _why = _takt_pause()
        if not ok:
            return False
        e = boardread.pick(_boardread_quiet_since())
        if e is None:
            return False
        if any(_overlap(e.text, d) >= SETTLE_OVERLAP for d in _decided_texts()):
            logger.info("[boardread] leerlauf eintrag art=%s entschieden, nicht vorlesen", e.kind)
            return False   # beantwortete Entscheidung nie wieder vorlesen
        if not _auto_ok("boardread", e.text):
            return False
        auto.said(e.text)
        br["at"] = _now()
        if e.kind != "helper":   # Solo-Stream liest denselben Eintrag nie noch einmal
            read_once.mark(e.kind, [e.text])
            stream["q"] = [(k, t) for k, t in stream["q"] if not (k == e.kind and t == e.text)]
        logger.info("[boardread] leerlauf eintrag art=%s kontext=%s", e.kind, bool(e.context))
        _takt_say("update", boardread_instruction(e, _label(None)))
        return True

    def _stream_add(kind: str, text: str) -> None:
        if not text or read_once.is_read(kind, text):
            return
        if any(k == kind and solo_mode._key(t) == solo_mode._key(text) for k, t in stream["q"]):
            return
        if kind == "doing":  # neues doing ersetzt ein noch nicht gesprochenes altes
            stream["q"] = [(k, t) for k, t in stream["q"] if k != "doing"]
        stream["q"].append((kind, text))
        stream["received"] += 1

    def _stream_board(board: dict | None) -> None:
        if not board:
            return
        _stream_add("doing", board.get("doing") or "")
        for kind in ("done", "open"):
            for x in board.get(kind) or []:
                _stream_add(kind, x)

    def _stream_lines(lines: list[str] | None) -> None:
        from .helpers import helper_item  # noqa: PLC0415

        for x in lines or []:
            h = helper_item(x)   # Helfer-Zeile: eigene Art mit Label, nie im Ich-Stream (Produktentscheidung 20.10.)
            if h is None:
                _stream_add("activity", x)
            elif h[1]:
                _stream_add("helper", f"{h[0]}: {h[1]}")

    def _stream_decisions() -> None:
        from .agenda import idle_enabled  # noqa: PLC0415

        by_id = {getattr(i, "id", None): i for i in _decision_items()}
        for d in _solo_decisions():
            it = by_id.get(d[0])
            if it is not None and getattr(it, "orphan_since", None) is not None:
                # verwaiste Karte (Ersteller weg): nicht einzeln vorlesen, sie steht gesammelt
                # im Stand-Satz (deltarole.open_stand_line "N verwaiste Karten"), Produktentscheidung 29.10.
                read_once.mark("decision", [f"{d[0]}:{d[2]}"])
                continue
            r = already_answered.check(it, user_log) if it is not None else None
            if r is not None:   # schon beantwortet: nicht vorlesen (already_answered.py)
                read_once.mark("decision", [f"{d[0]}:{d[2]}"])
                if r[0] == "said" and noreask.first(it):
                    _takt_say("bestaetigung", already_answered.confirm_sentence(r[1], en=call_lang.is_en()))
                continue
            if not live and idle_enabled():
                # Produktentscheidung 29.10.: offene Karten liest die Entscheidungsrunde (agenda.py) in der nächsten
                # Pause selbst vor, ganz und eine nach der anderen; "Nummer 5 von ..." vorab entfällt
                continue
            _stream_add("decision", f"{d[0]}:{d[2]}")

    def _stream_drop_covered(text: str) -> None:
        """Operator-say hat Vorrang: was er gerade selbst sagt, liest Delta nicht noch einmal."""
        keep = []
        for k, t in stream["q"]:
            body = (t.split(":", 1)[1] if k in ("decision", "helper")
                    else (activity_desc(t) or t if k == "activity" else t))
            if say_covered(body, [text], TAKT_COVERED):
                read_once.mark(k, [t])
            else:
                keep.append((k, t))
        stream["q"] = keep

    def solo_stream() -> list[tuple[str, str]]:
        """Tests/Diagnose: wartende Stream-Elemente (Art, Text)."""
        return list(stream["q"])

    def _stream_tick() -> None:
        """Wartende Elemente in EINER kurzen Ansage, nur in einer echten Pause (_takt_pause:
        Nutzer still, kein offener Turn, kein Operator-say). Schon Gelesenes fällt weg."""
        if _held():
            return
        stream["q"] = [(k, t) for k, t in stream["q"] if not read_once.is_read(k, t)]
        # Aus/Nur auf Frage: keine eigenen Ansagen (ohne Wahl nur bei alter Takt-Frage, Env)
        if not stream["q"] or (takt.mode == "aus" and (takt.user_set or not takt.ask)):
            return
        # Takt (Produktentscheidung 19.10., Default 1 Min): höchstens eine Ansage je Takt, alles Wartende
        # zusammengefasst; Laufend (ereignis) spricht wie bisher in jeder Pause
        iv = takt_interval_s(takt.mode)
        base = stream["at"] if stream["at"] is not None else tk["start"]
        if iv is not None and base is not None and _now() - base < iv:
            return
        ok, _why = _takt_pause()
        if not ok:
            return
        stream["at"] = _now()
        items, stream["q"] = stream["q"], []
        for k, t in items:
            read_once.mark(k, [t])
            boardread.mark_read(k, t)
        stream["spoken"] += 1
        logger.info("[solo-stream] ansage punkte=%d", len(items))
        _solo_refresh()
        decs = {d[0]: d for d in (_solo_decisions_all())}

        def _dec_part(t: str) -> str:
            d = decs.get(t.split(":", 1)[0])
            if d is None:
                return call_lang.pick("neue Frage auf dem Board", "new question on the board")
            who = (d[4] if len(d) > 4 and d[4] else None)
            from .helpers import helper_name  # noqa: PLC0415

            frm = (call_lang.pick(f" von Helfer {helper_name(who)}", f" from helper {helper_name(who)}") if who else "")
            return call_lang.pick(f"Nummer {d[1]}{frm}", f"number {d[1]}{frm}")
        parts = [(k, (_dec_part(t) if k == "decision" else (activity_desc(t) or t) if k == "activity" else t))
                 for k, t in items]
        _takt_say("update", stream_instruction(parts))

    def _clock_now():  # noqa: ANN202
        fn = getattr(agent, "now", None)
        t = fn() if callable(fn) else None
        return t if isinstance(t, datetime) else system_now()

    async def _set_role(normal_instructions: str, live_turn: str) -> None:
        if live:
            # Realtime: update_instructions wäre ein model-Turn -> markierter User-Turn
            ctx = agent.chat_ctx.copy()
            ctx.add_message(role="user", content=live_turn)
            await agent.update_chat_ctx(ctx)
        else:
            await agent.update_instructions(normal_instructions)

    async def relang(lang: str, confirm: bool = True) -> None:
        """Call-Sprache im Call gewechselt (langswitch.py, lang.current() ist schon neu):
        Normal: Instruktionen in der neuen Sprache neu bauen; Live: [System]-Turn
        (confirm=False: Gemini hat auf den Sprachbefehl schon geantwortet)."""
        from .live import live_lang_user

        async with role_lock:
            await _set_role(_normal_instructions(), live_lang_user(lang, confirm=confirm))

    def _drop_operator(k: str) -> None:
        """Agent `k` ist weg: sein Board/Feed gilt nicht mehr. Stammt der globale Stand
        (board/activity mit *_by) von ihm, fällt er auf den neuesten Stand eines anwesenden
        Agenten zurück, sonst auf leer. Nie bleibt sein Stand unter fremdem bzw. neutralem
        Namen stehen (Prüfer-Runde 2, 12.10.)."""
        for d in ("boards", "acts", "boards_at", "acts_at", "act_meta"):
            role[d].pop(k, None)
        for key in [x for x in role["subs"] if x[0] == k]:
            role["subs"].pop(key, None)
        helper_feed.forget_op(k)
        for by_key, val, at, per, per_at in (("act_by", "activity", "activity_at", "acts", "acts_at"),
                                             ("board_by", "board", "board_at", "boards", "boards_at")):
            if role[by_key] != k:
                continue
            nxt = max(role[per], key=lambda o: role[per_at].get(o, float("-inf")), default=None)
            role[by_key] = nxt
            role[val] = role[per][nxt] if nxt is not None else None
            role[at] = role[per_at].get(nxt) if nxt is not None else None
        if role["board_by"] is None and role["board"] is None:
            role["board_stale"] = False

    async def on_agent_presence(present: bool, name: str | None = None,
                                user: str | None = None, operators: list | None = None) -> None:
        """Externer Agent kommt (Werksrolle aus) oder geht (Werksrolle wieder an).

        `name`: Anzeigename des zuletzt beigetretenen Agenten (guide.agent_display_name,
        None = "dein Agent"). Wechselt er bei anwesendem Agent (zweiter Agent kommt,
        vh.name ändert sich), werden die Wartesätze live mit dem neuen Namen gesetzt.
        `user`: Name des Nutzers (vh.user, CLI --username), steht dann im Kern.
        Eine Operator-Persona bleibt stehen, der Kern wird aber mit Namen neu gesetzt
        (Bug 02.10.: Persona kam 1,3 s vor der Presence, Name blieb None). Geht der
        letzte Agent, gilt wieder die Werksrolle.
        """
        from .live import live_agent_joined_user, live_agent_left_user

        name = name if present else None
        user = user if present else None
        if operators is not None:  # Identitäten der anwesenden Operatoren (Lebenszeichen je Operator)
            ids = [i for i in operators if isinstance(i, str)]
            before = [i for i in (role["ops"] or []) if i]
            if delta_hub_on():
                # Produktentscheidung 06.11. (clear-pulse-bold): "ich hör deinen Beitritt nicht und deinen Ausstieg
                # genauso wenig, nur der Chip ist dann aus" -> kurze Ansage über den Knotenpunkt
                new = [i for i in ids if i not in before]
                for i in new:
                    if i not in before:
                        who = ((name if len(new) == 1 and name else None) or _op_name(i) or _label(i)
                               or call_lang.pick("Ein Agent", "An agent"))
                        hub["names"][i] = who
                        hub_announce(f"join {i} {int(_now())}", call_lang.pick(f"{who} ist jetzt im Call.",
                                                                                 f"{who} joined the call."), who,
                                     instruction=hub_join_instruction(who, True))
                for i in before:
                    if i not in ids:
                        who = (hub["names"].pop(i, None) or _op_name(i) or _label(i)
                               or call_lang.pick("Ein Agent", "An agent"))
                        # Das Ereignis ist der Beleg für die Ansage: ohne ihn verwarf der Ausgabefilter den Satz
                        # als "Arbeitsstand Dritter ohne Beleg", sobald der Agent schon etwas gemeldet hatte
                        # (Abnahme-Lauf 08.12., 02:14:58 UTC). Eingetragen wird er erst, wenn die Ansage wirklich
                        # drankommt (hub_announce, evidence), und nur als Stand, nie als "erledigt". Der Beitritt
                        # braucht keinen: "ist jetzt im Call" prüft der Filter nicht, und ein Beleg dafür würde
                        # über das Wort "Call" einen erfundenen Abschied decken.
                        left = call_lang.pick(f"{who} hat den Call verlassen.", f"{who} left the call.")
                        hub_announce(f"leave {i} {int(_now())}", left, who,
                                     instruction=hub_join_instruction(who, False), evidence=[(who, left, False)])
            role["ops"] = ids
            if hasattr(agent, "operator_names"):  # Wartesatz je Turn (turn_wait_line)
                agent.operator_names = [n for n in (_op_name(i) for i in ids) if n]
            for k in [k for k in alives if k is not None and k not in ids]:
                alives.pop(k, None)
            gone = {k for k in (*role["boards"], *role["acts"], *role["boards_at"], *role["acts_at"],
                                role["board_by"], role["act_by"]) if k is not None and k not in ids}
            for k in gone:
                _drop_operator(k)
                takt.forget(k)
            dropped = bool(gone)
        else:
            dropped = False
        async with role_lock:
            # Live-Solo (Befund 20.10.): Ich-Form an/aus mitten im Call (vh.solo nachgetragen)
            # geht nur per [System]-Turn, die System-Instruktion bleibt; dann Join-Turn neu.
            solo_flip = live and present and role["agent"] and role["fp"] != solo_mode.first_person()
            if present == role["agent"] and name == role["name"] and user == role["user"] and not solo_flip:
                if dropped and present and not live:  # Stand des Gegangenen raus aus den Instruktionen
                    await _push_instructions()
                return
            joined = present and not role["agent"]
            role["agent"] = present
            takt.on_presence(present)
            role["name"] = name
            role["user"] = user
            agent.agent_name = name
            solo_mode.set_present(present)  # Solo: ab jetzt spricht Delta als der Agent
            if joined or not present:
                alives.pop(None, None)  # Sammel-Zustand: neuer Agent wartet eigenes Lebenszeichen ab
                role["unreachable"] = False
                role["joined_at"] = _now() if present else None
            was_solo, role["fp"] = role["fp"], solo_mode.first_person()
            if present:
                await _set_role(_normal_instructions(), live_agent_joined_user(name, user, was_solo=was_solo))
                if live:   # alle Entscheidungen still dazu (awareness.py)
                    sync["live_text"] = None
                    await _push_decisions_live()
                    sync["notes_text"] = None   # Regeln/Fakten des Operators (deltanotes.py)
                    await _push_notes_live()
                if live and was_solo != role["fp"]:  # Ich-Form an/aus: Status/Protokoll neu in der neuen Form
                    if role["board"] is not None:
                        await _apply_status_live()
                    if role["activity"]:
                        await _apply_activity_live(role["activity"], role["act_by"])
                if role["persona"]:
                    logger.info("[role] agent present (%s), operator persona bleibt, Kern mit "
                                "Namen neu gesetzt", name or "-")
                    return
                logger.info("[role] agent %s (%s), Werksrolle aus%s",
                            "joined" if joined else "renamed", name or "-", " (live)" if live else "")
            else:
                role["persona"] = None
                role["board"] = None
                role["board_at"] = None
                role["activity"] = None
                role["activity_at"] = None
                await _set_role(_v5_instructions() if v5mode.active() else default_persona(),
                                live_agent_left_user())
                logger.info("[role] agent left, Werksrolle an%s", " (live)" if live else "")

    async def on_persona(packet: DataPacket) -> None:
        """Persona = Wissen des Agenten, nie Regeln: bereinigt, gekappt, Override-Sätze
        gestrichen (Code entscheidet) und HINTER den festen Kern gehängt."""
        data = _decode(packet.data)
        raw = (data.get("text") or "").strip()
        if not raw:
            return
        from .live import live_persona_user

        clean = sanitize_persona(raw)
        if clean.removed or clean.truncated:
            logger.warning("[operator.persona] %d Override-Saetze gestrichen%s (len=%d)",
                           len(clean.removed), ", gekappt" if clean.truncated else "",
                           sum(len(r) for r in clean.removed))
            await publish_notice(room, {
                "kind": "persona_sanitized", "removed": len(clean.removed),
                "truncated": clean.truncated,
                "text": "Persona ist nur Wissen: Regel-Overrides wurden gestrichen, der "
                        "Delta-Kern gilt immer.",
            })
        if not clean.text:
            return
        async with role_lock:
            role["persona"] = clean.text
            await _set_role(_normal_instructions(), live_persona_user(clean.text, role["name"]))
        logger.info("[operator.persona]%s %d chars injected (raw %d)", " (live)" if live else "",
                    len(clean.text), len(raw))

    # ----- Status-Board (operator.status) + Nachfrage (operator.status_request) -----
    st: dict = {"last": None, "pending": None, "task": None, "request_at": None, "n": 0, "by": None}

    def _label(op: str | None) -> str | None:
        """Label des Operators `op` (wie der Chip: label -> Name -> Modell). Delta nennt den
        Agenten immer beim Label (Produktentscheidung 10.10.). Ohne Label (Absender schon weg oder
        unbekannt) nur dann role["name"], wenn genau dieser
        eine Agent im Raum ist; sonst None, also neutral (agent_refs(None), "dein Agent").
        Nie fällt fremde Aktivität auf den zuletzt beigetretenen Agenten (TYKM 12.10.)."""
        name = _op_name(op) if op else None
        if name:
            return name
        ops = role["ops"] or []
        if len(ops) <= 1 and (op is None or not ops or op == ops[0]):
            return role["name"]
        return None

    def _note_abilities(op: str | None, lines: object, raw: dict | None = None) -> None:
        """Fähigkeiten aus Texten eines Agenten merken (abilities.py); Log nur Metadaten."""
        who = _label(op) or call_lang.pick("ein Agent", "an agent")
        try:
            for ln in lines if isinstance(lines, list) else []:
                agent.abilities.note(who, ln)
            if isinstance(raw, dict) and raw.get("abilities") is not None:
                agent.abilities.note_explicit(who, raw.get("abilities"))
        except Exception as e:  # noqa: BLE001  Merken stört nie den Call
            logger.debug("[abilities] %s", type(e).__name__)

    def _other_ops_live(kind: str, by: str | None = None) -> str:
        """Live: Board bzw. Protokoll der übrigen Agenten im Call (Produktentscheidung 21.10.), kompakt; der
        Hauptplatz zeigt den letzten Absender."""
        main = role["board_by"] if kind == "board" else by
        out = ""
        for o in role["ops"] or []:
            if o == main:
                continue
            who = _label(o) or call_lang.pick("ein weiterer Agent", "another agent")
            if kind == "board":
                b = role["boards"].get(o)
                if b and solo_mode.first_person():
                    from .awareness import other_agent_block  # noqa: PLC0415

                    out += other_agent_block(b, None, who, en=call_lang.is_en())
                elif b:
                    out += board_block(b, agent_refs(who)["nom"])
            else:
                ln = own_lines(role["acts"].get(o))
                if ln:
                    from .awareness import other_agent_block  # noqa: PLC0415

                    out += other_agent_block(None, ln, who, en=call_lang.is_en())
        return out

    async def _apply_status_live() -> None:
        from .live import live_stamp, live_status_user

        st["n"] += 1
        ctx = agent.chat_ctx.copy()
        items = getattr(ctx, "items", None)
        if isinstance(items, list):  # alter Stand raus: lokaler Kontext bleibt konstant
            items[:] = [i for i in items if not str(getattr(i, "id", "")).startswith(_STATUS_ID)]
        ctx.add_message(role="user", content=live_stamp(live_status_user(role["board"], _label(role["board_by"]),
                                                                       others=_other_ops_live("board")),
                                                     _clock_now()),
                        id=f"{_STATUS_ID}{st['n']}")
        await agent.update_chat_ctx(ctx)

    async def _apply_status() -> None:
        board, st["pending"] = st["pending"], None
        by = st["by"]
        if human["silent"] and board:
            old = set((role["boards"].get(by) or {}).get("done") or [])
            for d in board.get("done") or []:
                if d not in old:
                    human["log"].note("done", d, _label(by), role["projects"].get(by))
        st["last"] = _now()
        agent.claim_evidence.add_board(_label(by), board)
        async with role_lock:
            role["board"] = board
            role["board_by"] = by
            if board is None:
                role["boards"].pop(by, None)
            else:
                role["boards"][by] = board
            role["boards_at"][by] = st["last"]
            role["board_at"] = st["last"]
            role["board_stale"] = False
            if live:
                await _apply_status_live()
            else:
                await _push_instructions()
        logger.info("[operator.status]%s %s by=%s", " (live)" if live else "",
                    "cleared" if board is None else f"{len(board['open'])} open, {len(board['done'])} done", by)
        if board is not None:   # v5-Graph: Stand des Agenten als Ereignis (stiller Kanal)
            from .v5graph import board_event  # noqa: PLC0415

            _v5_feed(_label(by), board_event(board))
        req = st["request_at"]
        if req is not None and _now() - req <= STATUS_ANSWER_WINDOW_S:
            st["request_at"] = None
            refs = agent_refs(_label(by))
            # doing ist nicht nötig: ohne doing antwortet der Aktivitäts-Feed (Produktentscheidung 02.10.)
            line = status_sentence(board, refs["nom"])
            # Feed-Zeile und Name gehören zusammen: eigene Zeilen des Board-Absenders, sonst
            # die neueste Zeile mit dem Label IHRES Absenders (act_by), nie by-Label auf
            # fremde Zeile (Prüfer 12.10.)
            own = role["acts"].get(by)
            lines, who = (own, _label(by)) if own else (role["activity"], _label(role["act_by"]))
            lines = own_lines(lines)   # Helfer-Zeile nie als Stand des Agenten (Produktentscheidung 20.10.)
            desc = activity_desc((lines or [None])[-1]) if line is None else None
            if line:
                speak_notice(session, line, live=live)
                if solo_mode.first_person() and board:
                    read_once.mark("doing", [board.get("doing") or ""])
                    _solo_refresh()
            elif desc:
                # Feed-Zeilen sind oft englische Tool-Beschreibungen: nie roh vorlesen, Delta
                # formuliert einen Satz daraus (Produktentscheidung 08.10.2026, statustakt.say_instruction)
                logger.info("[operator.status] Nachfrage aus dem Feed, Delta formuliert")
                try:
                    session.generate_reply(instructions=say_instruction("activity", desc, who),
                                           allow_interruptions=True)
                except Exception as e:  # noqa: BLE001
                    logger.warning("[operator.status] generate_reply: %s", e)

    async def _apply_later(delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            await _apply_status()
        finally:
            st["task"] = None

    async def _apply_helper_status(by: str | None, sub: str | bool, raw: dict) -> None:
        """Helfer-Board (sub): eigener Platz je (Operator, sub), Haupt-Board, Takt und
        Nachfrage-Antwort bleiben unberührt; leer entfernt es. Log nur Metadaten."""
        if not sub or not by:
            logger.info("[operator.status] helfer-board verworfen (sub ungueltig)")
            return
        board = normalize_board({k: v for k, v in raw.items() if k != "faq"})
        state = board_state(raw)   # arbeitet|wartet|frage|leerlauf|problem aus den Hooks (CLI 0.19.0, wartet 0.21.2)
        if state:
            board = {**(board or {"doing": "", "open": [], "done": []}), "state": state}
        key = (by, sub)
        if human["silent"] and board:
            from .helpers import helper_name  # noqa: PLC0415

            old = set((role["subs"].get(key) or {}).get("done") or [])
            for d in board.get("done") or []:
                if d not in old:
                    human["log"].note("done", d, helper_name(sub), role["projects"].get(sub))
        if board is None and key not in role["subs"]:
            return
        async with role_lock:
            if board is None:
                role["subs"].pop(key, None)
                role["sub_owner"].pop(key, None)
            else:
                # derselbe Helfer (gleiches from) unter neuem Relay-Label (Produktentscheidung 20.10.): neuester
                # Absender gewinnt, die Karte unter dem alten Label fällt weg
                from .helpers import helper_ident  # noqa: PLC0415

                me = helper_ident(sub)
                for k in [k for k in role["subs"] if k != key and helper_ident(k[1]) == me]:
                    role["subs"].pop(k, None)
                    role["sub_owner"].pop(k, None)
                role["subs"][key] = board
                # Kanban 10e: owner_agent setzt nur der Server (ausstellendes Credential); der Worker
                # glaubt es nur, wenn auch der weiterreichende Teilnehmer signiert eigener Agent ist
                role["sub_owner"][key] = raw.get("owner_agent") is True
            helper_feed.touch(sub, by)
            if board is not None:
                from .helpers import helper_name as _hn  # noqa: PLC0415

                boardread.note_board(board, op=by, who=_hn(sub), helper=True)
                peer_log.add_board(board)   # Selbstprüfung: Helfer-Board zählt als gesagt
                agent.claim_evidence.add_board(_hn(sub), board)
            if not live:
                await _push_instructions()
        logger.info("[operator.status] helfer-board %s helfer=%d",
                    "cleared" if board is None else f"{len(board['open'])} open, {len(board['done'])} done",
                    len(role["subs"]))

    def _note_project(raw: object, key: object) -> None:
        """Feld `project` (projects.py) eines Agenten bzw. Helfers merken: Schnappschuss zu
        Entscheidungen, Fokus-Filter der Seite liest es selbst aus dem Paket."""
        from .projects import normalize_project  # noqa: PLC0415

        p = normalize_project(raw.get("project")) if isinstance(raw, dict) else None
        if p and isinstance(key, str) and key:
            role["projects"][key] = p

    async def on_status(packet: DataPacket) -> None:
        """Board ersetzen. Rate-Limit: höchstens 1 Update je status_interval_s, das
        letzte im Fenster gewinnt (wird nach Ablauf angewandt)."""
        raw = _decode(packet.data)
        if isinstance(raw, dict) and raw.get("op") == "helper_liveness":
            return   # Helfer-Liveness (helper_liveness.py): gilt der Seite, kein Board
        sub = board_sub(raw)
        _note_project(raw, sub if sub else _sender(packet))
        if sub is not None:
            await _apply_helper_status(_sender(packet), sub, raw)
            return
        _note_abilities(_sender(packet), [], raw)   # explizites Meta-Feld abilities
        if _sender(packet) and isinstance(raw, dict):   # Buchhaltung: Board-Alter, „wartet“
            # nur ein ausdrückliches wait_state des Agenten (Review #957 F3: "frage" ist ein Helfer-Hook-Zustand)
            agent.operator_ledger.board(_sender(packet), raw.get("wait_state") == "waiting")
        st["pending"] = normalize_board(raw)
        st["by"] = _sender(packet)
        # Empfangszeit je Info (Frische-Regel), je Operator mit Label
        takt.on_board(st["pending"], op=st["by"], who=_label(st["by"]) if st["by"] else None)
        boardread.note_board(st["pending"], op=st["by"], who=_label(st["by"]) if st["by"] else None)
        _worked(st["by"])
        if solo_mode.first_person() and not live:
            # Solo-Streaming: jedes Board sofort, nie zusammengelegt; neue Einträge in die Queue
            _stream_board(st["pending"])
            await _apply_status()
            return
        wait = 0.0 if st["last"] is None else st["last"] + status_interval_s - _now()
        if wait <= 0 and st["task"] is None:
            await _apply_status()
        elif st["task"] is None:
            st["task"] = asyncio.create_task(_apply_later(wait))

    # ----- Aktivitäts-Feed (operator.activity, activity.py) --------------------------
    act: dict = {"last": None, "pending": None, "task": None, "n": 0, "by": None, "seen": {}}
    act_interval = activity_interval_s(live) if activity_interval is None else activity_interval

    async def _apply_activity_live(lines: list[str] | None, by: str | None) -> None:
        from .live import live_activity_user, live_stamp

        act["n"] += 1
        ctx = agent.chat_ctx.copy()
        items = getattr(ctx, "items", None)
        if isinstance(items, list):  # alter Feed raus: lokaler Kontext bleibt konstant
            items[:] = [i for i in items if not str(getattr(i, "id", "")).startswith(_ACTIVITY_ID)]
        # Helfer-Zeilen nie im Protokoll des Agenten (Solo: Ich-Form), sondern als eigener
        # Abschnitt mit Label in dritter Person (helpers.helpers_block; Produktentscheidung 20.10.)
        ctx.add_message(role="user", id=f"{_ACTIVITY_ID}{act['n']}",
                        content=live_stamp(live_activity_user(own_lines(lines), _label(by),
                                                              helpers=_helpers_overview(),
                                                              others=_other_ops_live("activity", by)),
                                           _clock_now()))
        await agent.update_chat_ctx(ctx)

    async def _apply_activity() -> None:
        lines, act["pending"] = act["pending"], None
        meta, act["meta"] = act.get("meta") or {}, None
        by = act.get("by")
        act["last"] = _now()
        async with role_lock:
            role["activity_at"] = act["last"]  # Log-Update, auch ohne neue Zeile (stalestand.py)
            role["act_by"] = by
            role["acts_at"][by] = act["last"]
            if lines:
                role["acts"][by] = lines
            else:
                role["acts"].pop(by, None)
            meta_changed = meta != (role["act_meta"].get(by) or {})
            if meta:
                role["act_meta"][by] = meta
            else:
                role["act_meta"].pop(by, None)
            if lines == role["activity"] and not meta_changed:
                return
            role["activity"] = lines
            if live:
                await _apply_activity_live(lines, by)
            else:
                await _push_instructions()
        if lines:   # v5-Graph: neueste Arbeitszeile des Agenten als Ereignis
            from .activity import activity_desc  # noqa: PLC0415
            from .v5graph import activity_event  # noqa: PLC0415

            last = own_lines(lines) or [None]
            _v5_feed(_label(by), activity_event(activity_desc(last[-1]) or (last[-1] or "")))
        logger.info("[operator.activity]%s %s by=%s", " (live)" if live else "",
                    "cleared" if lines is None else f"{len(lines)} Zeilen", by)

    async def _apply_activity_later(delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            await _apply_activity()
        finally:
            act["task"] = None

    async def on_activity(packet: DataPacket) -> None:
        """Feed ersetzen (nie anhängen). Rate-Limit: höchstens 1 Update je act_interval
        (Normal 5 s, Live 20 s: dort kostet jedes Update einen Turn mit ganzem Kontext),
        das letzte im Fenster gewinnt. Kommt er vor der Presence, gilt er ab dem Join."""
        raw = _decode(packet.data)
        # Gedanken/Zweifel, Pfade und Dateinamen nie in Deltas Kontext (Produktentscheidung 20.10.; Seite unberührt);
        # Kontext/faq je Zeile (entrymeta.py) folgen der bereinigten Zeile
        norm = normalize_activity(raw)
        meta_n = entry_activity_meta(raw, norm)
        act["pending"] = speakable_lines(norm)
        meta = {}
        for ln in norm or []:
            sp = speakable_lines([ln])
            if sp and ln in meta_n:
                meta[sp[0]] = meta_n[ln]
        act["meta"] = meta
        act["by"] = _sender(packet)
        # Neue Zeilen dieses Pakets (Stille Caps 10.11.): bisher wurde nur die letzte geprüft, frühere neue
        # Zeilen desselben Pakets kamen nie als Ergebnis/Ansage an. Erstes Paket eines Absenders: nur die
        # letzte (kein Rückstau des ganzen Feeds).
        prev_lines = act["seen"].get(act["by"])
        cur = list(act["pending"] or [])
        fresh = cur[-1:] if prev_lines is None else [ln for ln in cur if ln not in prev_lines]
        act["seen"][act["by"]] = set(cur)
        _note_abilities(act["by"], norm, raw)
        _note_project(raw, act["by"])
        # Helfer-Zeilen aus JEDEM Paket sammeln (der Takt unten wendet nur das letzte im Fenster an)
        helper_feed.note(raw, op=act["by"])
        # neueste Zeile: Zeitpunkt, zu dem sie erstmals kam (je Operator, mit Label)
        takt.on_activity(act["pending"], op=act["by"], who=_label(act["by"]) if act["by"] else None)
        # activity ist Kontext, kein Weckruf; Ausnahme: erkennbares Ergebnis auf Stufe "Auf Nachfrage"
        # (dort spricht kein Takt). Einmal je Zeile (Dedup per Inhalt), Produktentscheidung 23.10.
        if takt.stage() == "ask" and not live:
            for ln in fresh:
                if _RESULT_LINE.search(ln or ""):
                    _announce_add(f"ergebnis {act['by'] or '-'} {' '.join(ln.split())[:200]}",
                                  announce_instruction(ln))
        _worked(act["by"])
        if delta_hub_on():   # Knotenpunkt: Ergebnis/Bestätigung/Kontext -> Delta sagt es an
            prio_raw = raw.get("priority") if isinstance(raw, dict) else None
            dec_ref = raw.get("decision") if isinstance(raw, dict) and isinstance(raw.get("decision"), str) else None
            reply_ref = raw.get("reply") if isinstance(raw, dict) and isinstance(raw.get("reply"), str) else None
            if reply_ref:   # Antwort auf eine Nachricht von Delta (delta.msg): wie Priorität ansagen
                prio_raw = "high"
            owner = _is_owner_agent(act["by"])
            for full in fresh:
                helper, ln = hub_split(full)
                if helper and not owner:
                    continue   # Helfer-Zeilen zählen nur bei eigenen Agenten (Team 06.11.)
                who = helper or (_label(act["by"]) if act["by"] else None)
                key = f"hub {act['by'] or '-'} {helper or '-'} {' '.join(ln.split())[:200]}"
                if owner and hub_priority(ln, prio_raw):   # Gast-Agenten nie mit Priorität
                    src = f"{act['by'] or '-'}/{helper or '-'}"
                    last = hub["prio"].get(src)
                    if last is None or _now() - last >= HUB_PRIO_GAP_S:
                        hub["prio"][src] = _now()
                        _line_is_evidence(who, ln)
                        _announce_add(key, hub_instruction(ln, who), front=True, notice=(who, ln))
                        hub["force"] = True
                        logger.info("[hub] prioritaet von=%s", "helfer" if helper else "agent")
                    else:   # zweite Priorität im Abstand: nie still verwerfen, normal einreihen (Stille Caps 10.11.)
                        _line_is_evidence(who, ln)
                        _announce_add(key, hub_instruction(ln, who), notice=(who, ln))
                        logger.info("[hub] prioritaet im abstand, normal eingereiht von=%s",
                                    "helfer" if helper else "agent")
                elif hub_line_due(ln, bool((meta.get(full) or {}).get("context"))):
                    _line_is_evidence(who, ln)
                    _announce_add(key, hub_instruction(ln, who), notice=(who, ln))
                if _ACK_LINE.match(ln or "") and room is not None:
                    ackp = json.dumps({"op": act["by"], "helper": helper, "label": who, "text": ln[:300],
                                       "at": time.time(), "decision": (dec_ref or "")[:40] or None,
                                       "reply": (reply_ref or "")[:40] or None}).encode()
                    with contextlib.suppress(RuntimeError):
                        asyncio.get_running_loop().create_task(_publish_ack(ackp))
        if solo_mode.first_person() and not live:  # Solo-Streaming: jede Zeile, sofort
            _stream_lines(act["pending"])
            await _apply_activity()
            return
        wait = 0.0 if act["last"] is None else act["last"] + act_interval - _now()
        if wait <= 0 and act["task"] is None:
            await _apply_activity()
        elif act["task"] is None:
            act["task"] = asyncio.create_task(_apply_activity_later(wait))

    def _line_is_evidence(who: str | None, line: str) -> None:
        """Die Activity-Zeile eines Agenten, die Delta ansagen soll, ist selbst der Beleg für diese Ansage: sie
        kam vom Agenten. Ohne das verwarf der Ausgabefilter jeden Ansage-Satz mit einem Erledigt-Wort als
        Behauptung ohne Beleg (D4, erster Abnahme-Lauf 08.12.: 3 von 3). Belegt nur, was in der Zeile steht
        (claimcheck: gemeinsamer Inhaltsstamm). Nur dieser Weg: Ansagen anderer Module (hub_announce, etwa
        Kanban) bringen ihre Belege selbst mit und werden hier nicht pauschal zum Beleg."""
        with contextlib.suppress(Exception):
            agent.claim_evidence.add(who, line)

    def _is_owner_agent(ident: str | None) -> bool:
        from .kanban_delta import is_owner_agent  # noqa: PLC0415

        parts = getattr(room, "remote_participants", None)
        p = parts.get(ident) if isinstance(parts, dict) and ident else None
        return p is not None and is_owner_agent(p)

    def _on_filtered(why: str, core: str) -> None:
        """Stille Caps (Produktentscheidung 10.11.): verworfener Delta-Satz mit Grund an die Besitzer im Raum
        (delta.filtered), nie an Gäste; Prompt-Leak ohne Text."""
        if room is None:
            return
        # Empfänger nur der signierte Owner DIESES Raums mit passendem Kontotag und als Mensch (Hub._signed_owner,
        # Review #924: nach Kontowechsel bekäme sonst der alte Owner Sätze mit Inhalten des neuen Kontos).
        # Ohne Haken (signed_owner fehlt): niemand. SIP-Teilnehmer tragen kein vh.owner: bekommen nichts.
        signed = getattr(agent, "signed_owner", None)
        if not callable(signed):
            return
        owners = [ident for ident in (getattr(room, "remote_participants", None) or {}) if signed(ident)]
        if not owners:
            return
        leak = why.startswith("leak")   # Prompt-Leak: nie Text, leak_rest nur die Anzahl
        payload = json.dumps({"reason": why, "text": "" if leak else core,
                              **({"count": int(core)} if why == "leak_rest" and core.isdigit() else {}),
                              "at": time.time()}).encode()

        async def _send() -> None:
            with contextlib.suppress(Exception):
                await room.local_participant.publish_data(payload=payload, topic=TOPIC_DELTA_FILTERED,
                                                          reliable=True, destination_identities=owners)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(_send())

    agent.on_filtered = _on_filtered

    async def _publish_notice(payload: bytes) -> None:
        with contextlib.suppress(Exception):
            await room.local_participant.publish_data(payload=payload, topic=TOPIC_DELTA_NOTICE, reliable=True)

    async def _publish_ack(payload: bytes) -> None:
        with contextlib.suppress(Exception):
            await room.local_participant.publish_data(payload=payload, topic=TOPIC_ACK, reliable=True)

    async def on_user_text(text: str) -> None:
        """Fragt der Nutzer nach dem Stand des Agenten: operator.status_request an ihn
        (Code entscheidet per Muster). Höchstens eine offene Nachfrage je Fenster."""
        from .board import is_status_question
        from .conversation import HOLD_S, hold_intent

        # Bug 29.10. (flux-flux-swift-9Q2T): "Ton aus" (speaker_muted/away) hing 5748 s, obwohl der
        # Nutzer durchgehend sprach (497 Turns), darum wurden alle Router-Ansagen als muted verworfen.
        # Spricht der Nutzer, ist er da: ein haengendes "Ton aus" aufheben (inhaltlich, kein Timer),
        # damit Ansagen wieder gesprochen werden (gleicher Rueckweg wie on_human_state).
        if text.strip() and human["silent"] and not human["state"].get("listen_only"):
            logger.info("[silent] Nutzer spricht trotz 'Ton aus': Zustand aufgehoben")
            on_human_state({**human["state"], "speaker_muted": False, "away": False})

        # "warte mal", "Moment", "lass mich kurz testen" (Live-Bug 19.10. abends): Delta sagt von
        # sich aus nichts, bis der Nutzer wieder etwas anderes sagt (höchstens HOLD_S)
        # mute ("Delta, halt die Klappe"): gilt bis zum nächsten anderen Satz; hold ("warte, bis der
        # Router antwortet"): endet zusätzlich, sobald ein Agent geantwortet hat (_held).
        muted = mute_intent(text)
        hold["until"] = _now() + HOLD_S if (hold_intent(text) or muted) else None
        hold["t0"], hold["mute"], hold["question"] = _now(), muted, False
        if hold["until"] is not None:
            logger.info("[hold] nutzer bittet um einen moment: keine eigenen ansagen")
            _takt_abort("hold")
        elif text.strip() and getattr(agent, "delta_stream", None) is not None:
            # Bug 29.10. (Inhaber fragte "Wen betrifft das?", Delta las danach Systemhinweise und
            # Board-Punkte vor): eine Nutzeräußerung hat Vorrang. Keine eigenen Ansagen, bis Delta
            # oder ein Agent darauf eingegangen ist oder Delta bewusst schweigt; Hinweise danach.
            hold["until"], hold["question"] = _now() + HOLD_S, True
            logger.info("[hold] nutzer hat vorrang: keine eigenen ansagen bis zur reaktion (frage=%s)",
                        "ja" if is_open_question(text) else "nein")
            _takt_abort("hold")
        if live and stop_intent(text):
            # Live: das Realtime-Modell erkennt Turns selbst, on_user_turn_completed läuft
            # dort nicht; das Modell antwortet selbst, darum ohne "Alles klar."
            user_stop()
            return
        if not role["agent"] or room is None or not is_status_question(text):
            return
        if role["unreachable"]:
            # Code entscheidet: kein status_request ins Leere, fester Satz statt Warten
            speak_notice(session, unreachable_sentence(role["name"]), live=live)
            return
        stale = _stale_answer() if live else None  # Normal: RelayAgent.llm_node
        if stale is not None and stale[0] == "say":
            speak_notice(session, stale[1], live=True)
        elif stale is not None:
            try:
                session.generate_reply(instructions=stale[1], allow_interruptions=True)
            except Exception as e:  # noqa: BLE001
                logger.warning("[stale-stand] generate_reply: %s", e)
        if not takt.pull:
            # Regler "Aus" (statustakt.set_stage): Agent nicht nach dem Stand fragen
            logger.info("[operator.status_request] aus (stufe=off)")
            return
        if _user_addresses_delta(text):
            # an Delta gerichtet ("Delta, was macht dev2?"): Delta antwortet aus dem Status,
            # kein Agent wird geweckt (Produktentscheidung 10.10.)
            logger.info("[operator.status_request] an Delta gerichtet, kein status_request")
            return
        req = st["request_at"]
        if req is not None and _now() - req <= STATUS_ANSWER_WINDOW_S:
            return
        st["request_at"] = _now()
        try:
            await room.local_participant.publish_data(
                payload=json.dumps({"text": text[:200]}).encode(),
                topic=TOPIC_STATUS_REQUEST, reliable=True)
            logger.info("[operator.status_request] sent")
        except Exception as e:  # noqa: BLE001
            logger.warning("[operator.status_request publish] %s", e)

    # ----- Lebenszeichen (operator.alive) -------------------------------------------
    lese = LeseWache()

    def check_lesen() -> None:
        """Lese-Regel (lesewache.py, Produktentscheidung 08.12.): Agent spricht mit der Person und hat über read_max_s()
        nicht gelesen -> Delta sagt es einmal an; liest er wieder -> "wieder da". Fehler stören nie den Call."""
        try:
            now = _now()
            agents = {i: (a.unread_s(now), listen["spoke_at"].get(i)) for i, a in alives.items() if i}
            speaking = bool(user["speaking"]) or getattr(session, "user_state", None) == "speaking"
            # dieselben Sperren wie jede eigene Ansage (Auflage #1127): Ton aus, "warte mal"/"halt die Klappe",
            # und nur in echter Ruhe (_quiet_now: keine wartende say, Delta spricht oder denkt nicht, Person still)
            # -> sonst beim nächsten Takt erneut
            if human["silent"] or _held() or not _quiet_now():
                speaking = True
            for what, ident in lese.check(now, agents, human=bool(_human_ids()), user_speaking=speaking):
                first = solo_mode.first_person()
                line = (lese_warn_sentence if what == "warn" else lese_back_sentence)(_label(ident), first)
                logger.info("[lesen] %s op=%s ungelesen_s=%.0f grenze_s=%.0f", what, (ident or "-")[:12],
                            agents[ident][0] or 0.0, lese_read_max_s())
                speak_notice(session, line, live=live)
        except Exception as e:  # noqa: BLE001
            logger.warning("[lesen] prüfung: %s", type(e).__name__)

    # ----- Zurückhaltung (zurueckhaltung.py, Produktentscheidung 08.12.; Auflagen ein Agent #1129) --------------------------------
    from .zurueckhaltung import Zurueckhaltung as _Zurueck  # noqa: PLC0415

    zurueck = _Zurueck()
    agent.zurueckhaltung = zurueck

    def _main_ident() -> str | None:
        """Haupt-Agent des Inhabers (solo_wake.main_owner_agent): sichtbare Agenten (nie der ausgeblendete
        Hausmeister), eigene oder Anrufer (gets_routes), jüngste Aktivität."""
        from . import solo_wake  # noqa: PLC0415
        from .deltaroute import gets_routes  # noqa: PLC0415

        parts = list((getattr(room, "remote_participants", None) or {}).values()) if room is not None else []

        def visible(p) -> bool:  # noqa: ANN001
            a = getattr(p, "attributes", None) or {}
            return a.get("vh.role") == "agent" and a.get("vh.caretaker") != "hidden"

        return solo_wake.main_owner_agent(parts, visible, lambda p: gets_routes(dict(getattr(p, "attributes", None) or {})),
                                          spoke_at=listen["spoke_at"], work_at=listen["work_at"], now=_now())

    def delta_defer_check(delta_named: bool) -> bool:
        """Hält Delta sich bei diesem Turn zurück? Ohne Nebenwirkung (deltastream.defer)."""
        from . import solo_wake  # noqa: PLC0415
        from .lesewache import read_max_s  # noqa: PLC0415

        ident = _main_ident()
        return zurueck.check(now=_now(), enabled=solo_wake.flag_on() and delta_hub_on(),
                             speaker_owner=getattr(agent, "last_final_speaker_owner", None) is True,
                             delta_named=delta_named, ident=ident,
                             unread_s=(alives[ident].unread_s(_now()) if ident in alives else None),
                             read_max=read_max_s())

    def delta_defer_commit() -> str:
        """Stromende ohne Werkzeug: Abgabe vermerken, Quittung („<Agent> arbeitet dran.“) oder ""."""
        ident = _main_ident()
        if ident is None:
            return ""
        what = zurueck.commit(now=_now(), ident=ident, last_say=listen["spoke_at"].get(ident),
                              last_work=listen["work_at"].get(ident))
        return working_sentence(_label(ident)) if what == "ack" else ""

    agent.delta_defer_check = delta_defer_check
    agent.delta_defer_commit = delta_defer_commit

    def check_zurueck() -> None:
        """Rückfallzeit (zurueckhaltung.due): Delta sagt „<Agent> antwortet gerade nicht“ und antwortet selbst.
        Nur in echter Ruhe wie jede eigene Ansage; sonst beim nächsten Takt."""
        try:
            if zurueck.open and (human["silent"] or _held() or not _quiet_now()):
                return
            now = _now()
            unread = {i: (alives[i].unread_s(now) if i in alives else None) for i in zurueck.open}
            for ident in zurueck.due(now, dict(listen["spoke_at"]), dict(listen["work_at"]), unread):
                from .zurueckhaltung import silent_sentence  # noqa: PLC0415

                logger.info("[zurueckhaltung] rueckfall agent=%s", (ident or "-")[:12])
                speak_notice(session, silent_sentence(_label(ident), solo_mode.first_person()), live=live)
                if not live:
                    with contextlib.suppress(Exception):
                        session.generate_reply(instructions=ZURUECK_FALLBACK_INSTRUCTION)
        except Exception as e:  # noqa: BLE001
            logger.warning("[zurueckhaltung] prüfung: %s", type(e).__name__)

    async def check_reach() -> None:
        """Agent im Raum, aber ohne Lebenszeichen (> ALIVE_STALE_S) oder alive:false:
        Wartesätze werden zum festen Satz. Wird vom Worker im Takt und bei jedem
        Lebenszeichen aufgerufen; schaltet nur bei Zustandswechsel um."""
        check_lesen()
        check_zurueck()
        async with role_lock:
            stale = _board_minutes() is not None
            if stale != role["board_stale"]:
                # Status wird alt: einmal neu setzen (Normal; Live behält den Turn)
                role["board_stale"] = stale
                if stale and not live:
                    await _push_instructions()
            unreach = role["agent"] and not _reachable()
            if unreach == role["unreachable"]:
                return
            role["unreachable"] = unreach
            live_turn = (live_unreachable_user(role["name"]) if unreach
                         else live_reachable_user(role["name"]))
            await _set_role(_normal_instructions(), live_turn)
        logger.info("[operator.alive] agent %s%s", "unerreichbar" if unreach else "wieder erreichbar",
                    " (live)" if live else "")

    async def on_alive(packet: DataPacket) -> None:
        a = alives.setdefault(_sender(packet), OperatorAlive())
        a.on_packet(_decode(packet.data), _now())
        if a.idle_s is not None and a.idle_s <= ALIVE_NEXT_IDLE_MAX_S:
            listen["said"].pop(_sender(packet), None)  # hört wieder zu: Wartephase vorbei
        await check_reach()

    # bridge_idle (Live-Fund 22.10.): Bridge-/MCP-Agent holt nicht ab. Nur das Signal; ob Delta
    # dann übernimmt, entscheidet das Delta-Gate (addressing, eigenes Paket).
    agent.operator_bridge_idle = lambda ident: bool(ident in alives and alives[ident].idle_bridge(_now()))
    # Liest dieser Agent gerade mit (frisches Lebenszeichen, nicht "nicht aktiv")? Für die Rückhaltung von Delta
    # (deltastream.defer, Produktentscheidung 08.12.): nur dann übernimmt der eigene Agent den Turn.

    # ----- Teilnehmer (participants.py) ----------------------------------------------
    pp: dict = {"n": 0}

    # ----- Fähigkeiten der Teilnehmer (abilities.py) ------------------------------------
    ab: dict = {"n": 0}
    _ABILITIES_ID = "vh-abilities-"

    async def _abilities_apply() -> None:
        """Neu gemerkte Fähigkeit still in Deltas Kontext: Normal Instruktions-Schicht, Live ein
        markierter Kontext-Turn mit fester id (der alte fliegt raus)."""
        from .core import MARK_SYSTEM  # noqa: PLC0415

        async with role_lock:
            if live:
                ab["n"] += 1
                ctx = agent.chat_ctx.copy()
                items = getattr(ctx, "items", None)
                if isinstance(items, list):
                    items[:] = [i for i in items if not str(getattr(i, "id", "")).startswith(_ABILITIES_ID)]
                blk = _abilities_block()
                if blk:
                    ctx.add_message(role="user", id=f"{_ABILITIES_ID}{ab['n']}",
                                    content=f"{MARK_SYSTEM} {blk}" + call_lang.pick(
                                        " Nicht vorlesen, nicht darauf antworten.",
                                        " Do not read out, do not respond to it."))
                await agent.update_chat_ctx(ctx)
            else:
                await _push_instructions()

    def _abilities_new() -> None:
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(_abilities_apply())

    agent.abilities.on_new = _abilities_new

    async def on_participants(people: list, events: list[str] | None = None, info: dict | None = None) -> None:
        """Teilnehmerliste ersetzen und Beitritt/Verlassen als stillen Kontext-Eintrag
        ablegen. Normal: Instruktions-Schicht; Live: Kontext-Turn mit fester id.
        `info` (Session Watcher ausgeblendet da / Sessions im Call): nur die genannten Schlüssel
        ersetzen; Änderung daran gilt wie eine geänderte Liste."""
        from .participants import PARTICIPANTS_ID, participants_user

        async with role_lock:
            new_info = {**role["info"], **(info or {})}
            changed = people != role["people"] or new_info != role["info"]
            role["people"] = people
            role["info"] = new_info
            ctx = None
            if live and changed:
                pp["n"] += 1
                ctx = agent.chat_ctx.copy()
                items = getattr(ctx, "items", None)
                if isinstance(items, list):
                    items[:] = [i for i in items
                                if not str(getattr(i, "id", "")).startswith(PARTICIPANTS_ID)]
                ctx.add_message(role="user", content=participants_user(people, role["info"]),
                                id=f"{PARTICIPANTS_ID}{pp['n']}")
            if events:
                ctx = ctx or agent.chat_ctx.copy()
                for ev in events:
                    ctx.add_message(role="user", content=ev)
            if ctx is not None:
                await agent.update_chat_ctx(ctx)
            if changed and not live:
                await _push_instructions()
        logger.info("[participants]%s %d im Call, %d Ereignisse", " (live)" if live else "",
                    len(people), len(events or []))

    async def on_sessions(sessions: list) -> None:
        """Sessions im Call (Server -> Worker, delta.sessions): Schicht neu, wenn sich etwas ändert.
        Vor der ersten Teilnehmerliste nur merken (die Liste kommt gleich nach)."""
        sess = [(str(n)[:40], str(t)[:80]) for n, t in sessions][:200]
        if role["people"] is None:
            role["info"] = {**role["info"], "sessions": sess}
            return
        await on_participants(role["people"], None, {"sessions": sess})

    # ----- Status-Takt (statustakt.py, nur Normal-Modus) -------------------------------
    def _takt_off() -> bool:
        return live or bool(getattr(agent, "strict", False))

    def _takt_pause(prio: bool = False) -> tuple[bool, str | None]:
        """Echte Sprechpause? Nutzer >= takt_quiet_s() still, Delta und Operator still,
        keine Operator-Aussage in der Queue; direkt nach einem Nutzer-Turn ohne Antwort
        (< AFTER_TURN_S) nicht dazwischen. Code entscheidet, (ok, Grund)."""
        if queue or _cur_open():
            return False, "operator_say"
        h = tk["handle"]
        if h is not None and not _is_done(h):
            return False, "spricht_schon"
        if getattr(session, "agent_state", None) in ("speaking", "thinking"):
            return False, "delta_spricht"
        if user["speaking"] or getattr(session, "user_state", None) == "speaking":
            return False, "nutzer_spricht"
        now = _now()
        qs = user["quiet_since"]
        rep_at = tk["reply_at"]
        last = max((x for x in (qs, rep_at, tk["start"]) if x is not None), default=now)
        if now - last < (HUB_PRIO_QUIET_S if prio else takt_quiet_s()):
            return False, "pause_kurz"
        after = HUB_PRIO_AFTER_S if prio else AFTER_TURN_S
        if qs is not None and (rep_at is None or rep_at < qs) and now - qs < after:
            return False, "antwort_offen"
        return True, None

    def _takt_abort(reason: str) -> None:
        h = tk["handle"]
        if h is None or _is_done(h):
            return
        tk["handle"] = None
        if tk["kind"] == "frage":
            takt.question_interrupted()  # abgebrochen: frühestens nach 60 s neu, max. 2 Versuche
        elif (tk["kind"] == "update" and reason == "barge_in"
              and getattr(session, "agent_state", None) == "thinking"):
            # Noch kein Ton (Delta dachte noch): der Nutzer hat nichts gehört. Einmal neu
            # vormerken statt die Info zu verlieren (FHQL 10.10.: 4 von 13 Ansagen so weg).
            takt.aborted_before_audio()
        logger.info("[status-takt] abgebrochen grund=%s art=%s", reason, tk["kind"])
        try:
            h.interrupt(force=True)
        except Exception as e:  # noqa: BLE001
            logger.debug("[status-takt] interrupt: %s", e)

    def _pump_when_done(h: object) -> None:
        """Wartende Operator-says nach Ende der Takt-Ansage anstoßen (kam sie ohne
        agent_state-Wechsel zum Ende, bliebe die Queue sonst stehen)."""
        add = getattr(h, "add_done_callback", None)
        if not callable(add):
            return
        def _go(_h: object) -> None:
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().call_soon(_pump)
        with contextlib.suppress(Exception):
            add(_go)

    def _takt_say(kind: str, text: str, *, own: bool = True) -> None:
        """Frage/Bestätigung: fester Satz. Update: Delta formuliert in einem normalen Turn
        aus genau der einen Info (text = statustakt.say_instruction), nie die Rohzeile.
        Feste Bestätigungen laufen an Deltas Ausgabefilter vorbei: Zahlenlisten darin werden zur Kurzform
        (numlist.speakable, P1 22.10.); `own=False` (Text eines Agenten, z. B. Merkliste) ebenso, mit
        "Details stehen beim Agenten." (P1 23.10.)."""
        if kind == "bestaetigung":
            short = speakable(text) if own else speakable_agent(text)
            if short != text:
                logger.info("[numlist] fester Satz gekürzt: len=%d->%d", len(text), len(short))
                text = short
        if kind == "update" and human["silent"]:   # Ton aus: kein Delta-Turn
            return
        try:
            if kind == "update":
                tk["handle"] = session.generate_reply(instructions=text, allow_interruptions=True)
            elif live:  # Brücke/Bestätigung im Live-Modus: kein say() (Vorfall 12.10., 6WGA)
                tk["handle"] = live_say(session, text)
            else:
                tk["handle"] = session.say(text, allow_interruptions=True)
            tk["kind"] = kind
            _pump_when_done(tk["handle"])
        except Exception as e:  # noqa: BLE001 — Session weg: Ansage entfällt
            logger.warning("[status-takt] say fehlgeschlagen: %s", e)

    # ----- Natürliches Gespräch (conversation.py, Produktentscheidung 19.10.2026 abends) ---------------
    # Haltesatz gesagt, Agent schweigt: nach ~15 s einmal "<Label> ist noch dran." (oder der
    # frische Stand), nie tote Stille. Merkliste: nicht Gesagtes kommt in der nächsten Pause
    # einmal zurück (nach Thema gebündelt, mit Themenbezug), außer überholt, besprochen oder nach Stopp.
    still = StillOnIt(_now)
    merk = Merkliste(_now)
    noreask = already_answered.Confirmed()
    user_log = already_answered.UserLog()   # Worker füllt sie je Nutzer-Final (_note_turn)
    auto = AutoVoice(_now)   # Dedup automatischer Ansagen per Inhalt, keine Zeit (conversation.py, 23.10.)

    def _auto_ok(src: str, key: str | None = None) -> bool:
        ok, why = auto.allow(key)
        logger.info("[auto-say] %s quelle=%s%s", "erlaubt" if ok else "gesperrt", src,
                    f" grund={why}" if why else "")
        return ok

    def _hold_said(who: str | None = None) -> None:
        """Delta hat einen Haltesatz gesagt (Wartesatz, "Ich prüfe das gerade.", "arbeitet dran").
        Hat der Agent seit Beginn dieses Nutzer-Turns schon gesprochen, ist nichts offen."""
        if not role["agent"]:
            return
        frm = user["turn_from"]
        if frm is not None and max(listen["spoke_at"].values(), default=-1.0) >= frm:
            return
        still.hold(who)

    agent.on_hold_line = _hold_said

    def _board_mark() -> float:
        return float(role["board_at"] or 0.0)

    def _done_texts() -> list[str]:
        out: list[str] = []
        for b in [*role["boards"].values(), *role["subs"].values()]:
            if isinstance(b, dict):
                out.extend(str(x) for x in (b.get("done") or []))
        return out

    def _unsaid_ref(kind: str, owner: str | None) -> dict:
        """Zuordnung je Eintrag für Deltas Kontext: wessen Session, welches Projekt, welches Thema
        (Board "doing" des Besitzers; eigene Antwort: worauf Delta antwortete). Nie ins Log."""
        if kind == "delta" or not owner:
            last = next((t for _at, t, fin in reversed(heard) if fin and t), "")
            topic = short_sentence(last, 80)
            return {"agent": "Delta", **({"topic": call_lang.pick(f"Antwort auf: {topic}", f"reply to: {topic}")}
                                          if topic else {})}
        board = role["boards"].get(owner) or {}
        ref = {"agent": _label(owner)}
        if role["projects"].get(owner):
            ref["project"] = str(role["projects"][owner])
        if board.get("doing"):
            ref["topic"] = short_sentence(str(board["doing"]), 80)
        return ref

    def _unsaid_context() -> None:
        """Merkliste geändert: Deltas Kontext still nachziehen (Normal-Modus, wie Board)."""
        if live or not role["agent"]:
            return
        agent.snapshot_force = True

        async def _go() -> None:
            async with role_lock:
                await _push_instructions()
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(_go())

    def _unsaid_settle(texts: list[str] | str | None, why: str) -> None:
        """Im Call gesagt, besprochen oder entschieden: geklärt, raus aus Chip und Kontext."""
        gone = merk.settle(texts)
        if gone:
            logger.info("[merkliste] geklärt (%s): %s", why, ",".join(i.id for i in gone))
            _unsaid_publish()

    def _unsaid_publish() -> None:
        _unsaid_context()
        ids = _human_ids() if room is not None else []
        if not ids:
            return
        payload = json.dumps(merk.payload(), ensure_ascii=False).encode()

        async def _send() -> None:
            with contextlib.suppress(Exception):
                await room.local_participant.publish_data(
                    payload=payload, topic=TOPIC_UNSAID, reliable=True, destination_identities=ids)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(_send())

    def unsaid_note(text: str | None, kind: str, owner: str | None = None, *,
                    born: float | None = None, seq: object = None) -> None:
        """Wichtiges, das nicht gesagt wurde, auf die Merkliste (Log nur Metadaten). `born`:
        erstes Einreihen der Aussage (Alter für say_stale_s), `seq`: für das stale-Event."""
        it = merk.add(text, kind, owner=owner, board_seq=_board_mark(), seq=seq)
        if it is not None:
            with contextlib.suppress(Exception):
                it.meta["ref"] = _unsaid_ref(kind, owner)
            if born is not None:
                it.meta["born"] = born
            logger.info("[merkliste] +%s art=%s len=%d", it.id, kind, len(it.text))
            _unsaid_publish()

    agent.unsaid_note = unsaid_note

    def _decided_texts() -> list[str]:
        """Entschiedene Fragen (Frage samt gewählter Antwort): ihr Thema ist geklärt."""
        out = []
        for d in _decision_items():
            if getattr(d, "state", "open") != "decided":
                continue
            opts, k = list(getattr(d, "options", None) or []), getattr(d, "option", None)
            pick = opts[k] if isinstance(k, int) and 0 <= k < len(opts) else (getattr(d, "answer", None) or "")
            out.append(f"{getattr(d, 'question', '') or ''} {pick}".strip())
        return out

    def _unsaid_stop() -> None:
        if merk.stop():
            logger.info("[merkliste] Nutzer-Stopp: geleert")
            _unsaid_publish()

    async def on_unsaid(packet: DataPacket) -> None:
        """Mensch klickt eine Notiz "Nicht gesagt" weg: {dismiss: id} bzw. {dismiss: "all"}."""
        if _sender(packet) not in _human_ids():
            return
        data = _decode(packet.data)
        uid = str((data if isinstance(data, dict) else {}).get("dismiss") or "")
        changed = bool(merk.stop()) if uid == "all" else bool(uid) and merk.dismiss(uid)
        if changed:
            logger.info("[merkliste] weggeklickt")
            _unsaid_publish()

    def _quiet_now() -> bool:
        """Niemand spricht oder denkt, keine Operator-Aussage offen."""
        if queue or _cur_open():
            return False
        h = tk["handle"]
        if h is not None and not _is_done(h):
            return False
        if getattr(session, "agent_state", None) in ("speaking", "thinking"):
            return False
        return not (user["speaking"] or getattr(session, "user_state", None) == "speaking")

    hold: dict = {"until": None, "t0": 0.0, "mute": False}   # "warte mal": keine eigenen Ansagen (hold_intent)

    def _held() -> bool:
        """Keine eigenen Ansagen von Delta: "warte mal" bis HOLD_S, "warte, bis der Router
        antwortet" nur bis ein Agent geantwortet hat (spoke_at nach dem Satz), "halt die Klappe"
        (mute) bis zum nächsten anderen Satz bzw. HOLD_S."""
        if hold["until"] is None or _now() >= hold["until"]:
            return False
        if hold["mute"]:
            return True
        if hold.get("question"):   # Delta ist darauf eingegangen (Antwort) oder schweigt bewusst: frei
            ds = getattr(agent, "delta_stream", None)
            if float(getattr(ds, "reacted_at", 0.0) or 0.0) >= hold["t0"]:
                return False
        return not any(t >= hold["t0"] for t in listen["spoke_at"].values())

    card_ids: dict[str, bool] = {}   # Karten-ids des Calls (sayref.resolve), Reihenfolge = Ankunft

    def _ref_ok(raw: object) -> dict | None:
        """Bezug einer Aussage prüfen (sayref.resolve): Karte bzw. Entscheidung muss es im Call
        geben, sonst None (still verworfen, die Aussage läuft unverändert)."""
        return sayref.resolve(raw, lambda cid: cid in card_ids, _decision_items())

    agent.ref_resolve = _ref_ok

    def on_card(owner: str | None, data: object) -> None:
        """show-Karte (operator.card): neue Info auf der Seite. Delta sagt einmal kurz an, dass
        und was (Titel/Art) gezeigt wird, nie den Inhalt vorlesen (Produktentscheidung 10.10.). Dedup per
        Karten-seq/id und Absender; Zeitpunkt: nächste echte Pause (conversation_tick)."""
        d = _decode(data) if isinstance(data, (bytes, bytearray)) else data
        if isinstance(d, dict) and (d.get("remove") or d.get("op") in ("rm", "remove", "clear")):
            if d.get("op") == "clear":
                card_ids.clear()
            elif d.get("id") is not None:
                card_ids.pop(str(d["id"]), None)
        if not isinstance(d, dict) or d.get("remove") or d.get("op") in ("rm", "remove", "clear"):
            return
        cid = d.get("id") or d.get("seq")
        if cid is None:
            return
        card_ids[str(cid)] = True   # bekannte Karten für Bezüge (sayref.py)
        while len(card_ids) > 200:
            card_ids.pop(next(iter(card_ids)))
        key = f"karte {owner or 'server'} {cid}"
        title = " ".join(str(d.get("title") or d.get("name") or "").split())[:80]
        kind = str(d.get("kind") or "text")
        _note_card_context(owner, d, str(cid), title, kind)
        _announce_add(key, card_instruction(title, kind, _label(owner) if owner else None))

    # ----- Bild-Kontext (cardctx.py, Produktentscheidung 28.10.): Text des Bildes für Delta, nie auf der Seite
    card_ctx = cardctx.CardContexts()
    card_tr: dict = {"fn": None, "done": None}

    def _cards_block() -> str:
        return card_ctx.block()

    def _cards_changed() -> None:
        """Bild-Kontext neu: Deltas Kontext still nachziehen (wirkt ab dem nächsten Turn)."""
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(delta_notes_changed())

    def _note_card_context(owner: str | None, d: dict, cid: str, title: str, kind: str) -> None:
        raw = d.get("context")
        ctx = raw if isinstance(raw, str) else ""
        card_ctx.note(cid, title, kind, ctx, _label(owner) if owner else None)
        if ctx.strip():
            _cards_changed()
            return
        room_name = getattr(room, "name", None)
        # Rückfall: Bild ohne Kontext (alte CLI, Helfer) einmal abschreiben, im Hintergrund
        if kind == "image" and card_tr["fn"] is not None and isinstance(room_name, str) and room_name:
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().create_task(_transcribe_card(room_name, cid))

    async def _transcribe_card(room_name: str, cid: str) -> None:
        if await cardctx.transcribe_card(room_name, cid, card_ctx, card_tr["fn"], card_tr["done"]):
            _cards_changed()

    def set_card_context(transcribe=None, on_done=None, seed=None) -> None:  # noqa: ANN001
        """Worker: Abschreiber (Rückfall), Rückruf bei Ergebnis, vorhandene Karten nach Neustart."""
        card_tr["fn"], card_tr["done"] = transcribe, on_done
        for _owner, d in seed or []:   # nach Neustart: bekannte Karten für Bezüge
            if isinstance(d, dict) and d.get("id") is not None:
                card_ids[str(d["id"])] = True
        for owner, d in seed or []:
            if isinstance(d, dict) and d.get("id") and isinstance(d.get("context"), str):
                card_ctx.note(str(d["id"]), " ".join(str(d.get("title") or d.get("name") or "").split())[:80],
                              str(d.get("kind") or "text"), d["context"], _label(owner) if owner else None)

    def _announce_add(key: str, instr: str, *, front: bool = False, notice: tuple[str | None, str] | None = None) -> None:
        if not instr or key in announced or any(k == key for k, _ in announce):
            return
        if front:
            hub["prio_keys"].add(key)
        hub["added"][key] = _now()
        if notice is not None:
            hub["texts"][key] = notice[1]
        if notice is not None and room is not None and delta_hub_on():   # sofort sichtbar (Team 06.11.)
            payload = json.dumps({"from": notice[0], "text": notice[1][:400], "priority": "high" if front else "normal",
                                  "at": time.time(), "key": key[:80]}).encode()
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().create_task(_publish_notice(payload))
        if front:   # Priorität: vor normalen Ansagen, nie über laufende Rede (_takt_pause)
            announce.insert(0, (key, instr))
        else:
            announce.append((key, instr))
        logger.info("[announce] neu quelle=%s offen=%d", key.split(" ", 1)[0], len(announce))

    def _announce_tick() -> bool:
        """Neue Infos (Fakt vom Agenten, show-Karte): sofort in der nächsten echten Pause, genau
        einmal (Dedup per Notiz-ID/Karten-ID), keine Zeit-/Anzahl-Limits. True = gesprochen."""
        store = notes_src.get("store")
        if store is not None:
            with contextlib.suppress(Exception):
                for e in store.unspoken():   # Knotenpunkt: Notizen sind wichtig (wie v5 note --wichtig)
                    _announce_add(f"notiz {e.id}", announce_instruction(e.text), front=delta_hub_on(),
                                  notice=(e.by or None, e.text))
        if delta_hub_on():   # normale Ansage zu lange nicht gesprochen: bleibt nur sichtbar
            for k, _i in list(announce):
                if (k not in hub["prio_keys"] and not k.startswith(delta_tell.KEY_PREFIX)
                        and _now() - hub["added"].get(k, _now()) > HUB_SPEAK_WINDOW_S):   # Anweisung: nie nur sichtbar
                    announce.remove((k, _i))
                    announced.add(k)
                    logger.info("[hub] ansage nur sichtbar quelle=%s", k.split(" ", 1)[0])
        if not announce:
            return False
        prio = delta_hub_on() and announce[0][0] in hub["prio_keys"]
        if _held() or (_address_active() and not prio):   # Priorität: auch nach Sätzen an Agenten
            return False
        ok, _why = _takt_pause(prio)
        if not ok:
            return False
        key, instr = announce.pop(0)
        hub["last_key"] = key
        text = hub["texts"].pop(key, None)
        is_tell = key.startswith(delta_tell.KEY_PREFIX)
        if delta_hub_on() and text and not is_tell and not key.startswith(("ext join ", "ext leave ")):
            # Produktentscheidung 06.11. (keen-solar): "Delta, wiederholst dich die ganze Zeit": dieselbe Info kam als
            # Agenten-Mitteilung (say) und noch einmal als Ansage. Schon Gehörtes der letzten
            # HUB_REPEAT_S nicht noch einmal ansagen (Inhalt, Kernbegriffe wie die Dedupe).
            since = _now() - HUB_REPEAT_S
            heard = [t for at, t in op_heard if at >= since] + [t for at, t in hub["spoken"] if at >= since]
            if repeats_operator(text, heard):
                announced.add(key)
                hub["prio_keys"].discard(key)
                hub["added"].pop(key, None)
                logger.info("[hub] ansage entfällt, schon gehört quelle=%s", key.split(" ", 1)[0])
                _tell_done(key, "covered")
                return False
            hub["spoken"].append((_now(), text))
        facts = hub["evidence"].pop(key, None)
        if facts:
            # Belege dieses Häppchens je Gruppe mit Agent (kanban_delta.chunk_evidence) wie der Board-Weg:
            # übernommen belegt den Arbeitsstand, nur abgeschlossen ein "fertig" (Produktentscheidung 10.11., Review #942)
            with contextlib.suppress(Exception):
                for who_, line_, done_ in facts:
                    agent.claim_evidence.add(who_, line_, done=bool(done_), stand_only=not done_)
        hub["prio_keys"].discard(key)
        hub["added"].pop(key, None)
        announced.add(key)   # Dedup per ID (exakt, nie per Zeit)
        if key.startswith("notiz ") and store is not None:
            with contextlib.suppress(Exception):
                store.mark_spoken(key.split(" ", 1)[1])
        logger.info("[announce] gesagt quelle=%s offen=%d", key.split(" ", 1)[0], len(announce))
        t = tells.get(key)
        tk["handle"] = None
        if t is not None and t["verbatim"]:
            _takt_say("bestaetigung", t["text"], own=False)   # wörtlich mit Deltas Stimme
        elif t is not None:
            agent.hub_telling = getattr(agent, "hub_telling", 0) + 1   # Dedupe aus (SpeechFilter); _tell_after senkt
            _takt_say("update", instr)
        else:
            _takt_say("update", instr)
        if t is not None:
            if text:
                t["heard"] = text
            _tell_after(key, tk.get("handle"), relaying=not t["verbatim"])
        return True

    hub: dict = {"at": None, "prio": {}, "force": False, "prio_keys": set(), "added": {}, "names": {},
                 "texts": {}, "spoken": deque(maxlen=50), "evidence": {}}

    tells: dict[str, dict] = {}   # delta.tell: Schlüssel -> {sender, id, text, verbatim}

    def _tell_done(key: str, state: str, reason: str | None = None) -> None:
        if state == "rejected":
            announced.discard(key)   # Neuversuch mit derselben id: nie „covered“ ohne Ton (Review AGT-R36)
        t = tells.pop(key, None)
        if t is not None:
            _tell_status(t["sender"], t["id"], state, reason)

    def _tell_after(key: str, handle: object, relaying: bool = False, retry: bool = True) -> None:
        """spoken erst, wenn die Ansage ganz ausgespielt ist UND für GENAU diesen Handle Ton lief (Review
        #897; calm-lucid-cobalt 10.11.: outfilter verwarf alles, Status trotzdem spoken). Ohne Ton: einmal der
        Wortlaut des Agenten (wie bei says), sonst rejected not_spoken. Unterbrochen: rejected interrupted.
        Nie stilles Hängen, nie falsches spoken."""
        state = {"ended": False}

        def _end() -> None:
            if relaying and not state["ended"]:
                state["ended"] = True
                agent.hub_telling = max(0, getattr(agent, "hub_telling", 1) - 1)

        if handle is None:
            _end()
            _tell_done(key, "rejected", "not_spoken")
            return
        cb = getattr(handle, "add_done_callback", None)
        if not callable(cb):
            _end()
            _tell_done(key, "rejected", "not_spoken")   # nie spoken ohne Prüfung
            return
        tell_audio["open"].append(handle)

        def _done(h: object = None) -> None:
            h = h if h is not None else handle
            _end()
            tell_audio["open"] = [x for x in tell_audio["open"] if x is not h]
            played = any(x is h for x in tell_audio["played"])
            tell_audio["played"] = [x for x in tell_audio["played"] if x is not h]
            if getattr(h, "interrupted", False):
                _tell_done(key, "rejected", "interrupted")
                return
            if played:
                heard = (tells.get(key) or {}).get("heard")
                if heard:
                    hub["spoken"].append((_now(), heard))
                _tell_done(key, "spoken")
                return
            t = tells.get(key)
            if retry and t is not None and t.get("text"):
                # Deltas Fassung blieb stumm: einmal der Wortlaut des Agenten (fester Satz, kein Filter)
                logger.warning("[delta-tell] kein Ton: Wortlaut des Agenten als Rückfall")
                _takt_say("bestaetigung", t["text"], own=False)
                _tell_after(key, tk.get("handle"), retry=False)
                return
            logger.warning("[delta-tell] kein Ton: nicht gesprochen")
            _tell_done(key, "rejected", "not_spoken")

        cb(_done)

    def tells_abort(reason: str = "call_ended") -> int:
        """Call-Ende: alle offenen Anweisungen bekommen rejected mit Grund (nie stilles Hängen)."""
        keys = list(tells)
        for k in keys:
            _tell_done(k, "rejected", reason)
        return len(keys)

    def _tell_status(sender: str, tid: str, state: str, reason: str | None = None) -> None:
        if room is None or not sender:
            return
        logger.info("[delta-tell] status=%s%s von=%s id=%s", state, f" grund={reason}" if reason else "",
                    _label(sender) or sender, tid)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(room.local_participant.publish_data(
                payload=delta_tell.status(tid, state, reason), topic=delta_tell.TOPIC_TELL_STATUS,
                reliable=True, destination_identities=[sender]))

    async def on_tell(packet: DataPacket) -> None:
        """Sprechanweisung des eigenen Haupt-Agenten (delta_tell.py, Produktentscheidung 09.11.): in Deltas
        Ansage-Liste, gesprochen in der nächsten Pause, vorrang vorne. Nur eigene Agenten."""
        from .kanban_account import account_for_room  # noqa: PLC0415
        from .kanban_live import is_owner_agent  # noqa: PLC0415

        who = _sender(packet) or ""
        req, err = delta_tell.parse(packet.data)
        tid = (req or {}).get("id") or delta_tell.raw_id(packet.data)
        p = (getattr(room, "remote_participants", None) or {}).get(who) if room is not None else None
        acc = None
        with contextlib.suppress(Exception):
            acc = account_for_room(getattr(room, "name", "") or "")
        if p is None or not is_owner_agent(p, acc):
            _tell_status(who, tid, "rejected", "not_owner_agent")
            return
        if req is None:
            _tell_status(who, tid, "rejected", err)
            return
        agent.operator_ledger.answered(who)   # Buchhaltung: Antwort über Delta
        k = delta_tell.key(who, req["id"])
        if k in tells or k in announced:   # dieselbe id noch einmal: wartet schon bzw. ist gesagt
            _tell_status(who, req["id"], "covered")
            return
        label = _label(who) or None
        tells[k] = {"sender": who, "id": req["id"], "text": req["text"], "verbatim": req["verbatim"]}
        _announce_add(k, delta_tell.instruction(req["text"], label), front=req["priority"] == "vorrang",
                      notice=(label, req["text"]))
        _tell_status(who, req["id"], "queued")

    def hub_announce(key: str, text: str, who: str | None = None, *, priority: bool = False,
                     instruction: str | None = None,
                     evidence: list[tuple[str | None, str, bool]] | None = None) -> bool:
        """Fester Haken für andere Module (z. B. kanban_delta, Team 06.11.): eine Ansage über den
        Knotenpunkt-Weg (Drossel, Pausenregel, delta.notice). `instruction` ersetzt die Standard-
        Anweisung (eigene Formulierung), `key` dedupliziert. False = Knotenpunkt aus."""
        if not delta_hub_on() or not text:
            return False
        k = f"ext {key}"[:240]
        if evidence and k not in announced:
            hub["evidence"][k] = list(evidence)   # (Agent, Aussage, erledigt): Beleg, sobald gesprochen
        _announce_add(k, instruction or hub_instruction(text, who), front=priority,
                      notice=(who, text))
        return True

    agent.hub_announce = hub_announce

    def _hub_tick() -> None:
        """v5 + Knotenpunkt: höchstens eine Ansage je HUB_GAP_S aus der Ansage-Liste."""
        leave_next = bool(announce) and announce[0][0].startswith("ext leave ")
        if (not role["agent"] and not leave_next) or human["silent"] or _held():
            return   # Ausstieg des letzten Agenten wird trotzdem noch angesagt
        first_prio = bool(announce) and announce[0][0] in hub["prio_keys"]
        if not (hub["force"] or first_prio) and hub["at"] is not None and _now() - hub["at"] < HUB_GAP_S:
            return
        if _announce_tick():
            if not str(hub.get("last_key") or "").startswith(("ext join ", "ext leave ")):
                hub["at"] = _now()   # Beitritt/Ausstieg: kurzer Hinweis, zählt nicht für die Drossel
            hub["force"] = False

    def conversation_tick() -> None:
        """Je Takt-Prüfung (POLL_S): "noch dran" fällig? Neue Info (Fakt, Karte) ansagen? Sonst
        in einer echten Pause einen Eintrag der Merkliste zurückbringen."""
        if not role["agent"]:
            return
        if human["silent"]:
            return
        if human["pending"] is not None and _quiet_now():   # zurück: erst die Zusammenfassung
            instr, human["pending"] = human["pending"], None
            human["log"].mark_told(human.pop("pending_items", []))   # schon gesagt = nicht nochmal
            logger.info("[silent] zurück, delta fasst zusammen")
            _takt_say("update", instr)
            return
        if still.due():
            if not _quiet_now():
                return  # gleich nochmal (bis STILL_DEFER_MAX_S), nie über laufende Rede
            still.said()   # StillOnIt: einmal je Haltesatz (inhaltlich: genau eine offene Frage)
            text = None
            with contextlib.suppress(Exception):
                text = takt.fresh_update(still.who, name=_label(still.who),
                                         max_age=say_stale_s() or None)
            if text:
                logger.info("[still] agent schweigt, delta sagt den frischen Stand")
                _takt_say("update", text)
            else:
                logger.info("[still] agent schweigt, delta: noch dran")
                _takt_say("bestaetigung", still_sentence(_label(still.who)))
            return
        if _announce_tick():
            return
        if not merk.items() or _address_active():
            return
        if merk.prune(_board_mark(), _done_texts()):
            _unsaid_publish()
        _unsaid_settle(_decided_texts(), "entschieden")
        if not merk.items():
            return
        lim = say_stale_s()
        if lim > 0:   # nichts Altes zurückholen; Agenten-Reste einmal an den Besitzer (VH-R1)
            back: dict = {}
            for old in merk.expired(lim):
                if old.kind == "operator" and old.owner and not old.meta.get("muted"):
                    back.setdefault(old.owner, []).append(old)
            for owner, its in back.items():
                _notify_dropped(owner, [i.text for i in its], STALE,
                                items=[{"seq": i.meta.get("seq"), "text": i.text} for i in its])
        ok, _why = _takt_pause()
        bundle = merk.next_bundle() if ok else []
        for it in [i for i in bundle if not auto.allow(i.text)[0]]:
            logger.info("[merkliste] schon gesagt %s", it.id)   # dieselbe Info nie zweimal
            merk.said(it.id)
            bundle.remove(it)
        if not bundle:
            _unsaid_publish()
            return
        logger.info("[merkliste] zurück %s art=%s gebündelt=%d", bundle[0].id, bundle[0].kind, len(bundle))
        _takt_say("update", recall_instruction(bundle))
        for it in bundle:
            auto.said(it.text)
            merk.said(it.id)
        _unsaid_publish()

    def idle_busy(topic: bool = True) -> bool:
        """Leerlauf-Auslöser der Entscheidungsrunde (agenda.py, Produktentscheidung 22.10.): True = nicht
        dazwischenreden. Laufendes Thema: keine echte Sprechpause (_takt_pause: Operator-Aussage
        in der Queue oder laufend, Delta spricht/denkt, Nutzer spricht, Turn ohne Antwort), der
        Nutzer sprach vor weniger als IDLE_TOPIC_S, eine Anrede ist offen, "warte mal" gilt, der
        Mensch ist weg bzw. stumm. Ansage in der Warteschlange: Merkliste nicht leer. Live: nie
        (dort spricht Gemini selbst). topic=False (Owner hat in seiner Runde gerade geantwortet):
        nur echte Rede/Halt, nicht Thema und Merkliste. Code entscheidet."""
        if live:
            return True
        ok, _why = _takt_pause()
        if not ok or _held() or _address_active() or human["silent"]:
            return True
        # Offene Nutzerfrage hat Vorrang vor dem Karten-Vorlesen (Produktentscheidung 29.10.: Delta las Karte 35
        # statt zu antworten): ein laufender/unbeantworteter Delta-Turn blockiert die Runde.
        if getattr(getattr(agent, "delta_stream", None), "turn_open", False):
            return True
        if not topic:
            return False
        if merk.items():
            return True
        qs = user["quiet_since"]
        return qs is not None and _now() - qs < IDLE_TOPIC_S

    # ----- Mensch: Mikro aus / Ton aus / weg (humanstate.py, Produktentscheidung 19.10. abends) -----------
    human: dict = {"state": {"mic_muted": False, "speaker_muted": False, "away": False},
                   "silent": False, "log": ReturnLog(_now), "pending": None}

    def on_human_state(state: dict) -> None:
        """Worker: Attribute der Menschen geändert. Ton aus/weg -> nichts beginnt zu sprechen,
        Audio-Ausgabe aus (Antworten nur als Text); zurück -> Zusammenfassung statt Wiederholung."""
        state = {**{k: bool(state.get(k)) for k in ("mic_muted", "speaker_muted", "away")},
                 **({"listen_only": True} if state.get("listen_only") else {})}
        was, now_silent = human["silent"], hs_silent(state)
        mic_was = human["state"].get("mic_muted")
        human["state"] = state
        agent.human_mic_muted = state["mic_muted"]
        agent.human_speaker_muted = state["speaker_muted"]   # Minutenzeile (minutelog.py): finals_ton_aus
        if bool(getattr(agent, "listen_only", False)) != bool(state.get("listen_only")):
            logger.info("[listen-only] %s", "an: Delta hört nur zu (Inhaber)" if state.get("listen_only") else "aus")
        agent.listen_only = bool(state.get("listen_only"))   # _user_turn_completed: keine Antwort, Mitschrift läuft
        if mic_was != state["mic_muted"] and not live and role["agent"]:
            with contextlib.suppress(RuntimeError):   # Hinweis "Mikro aus" in Deltas Grundlage
                asyncio.get_running_loop().create_task(_push_instructions())
        if now_silent == was:
            return
        human["silent"] = now_silent
        out = getattr(session, "output", None)
        with contextlib.suppress(Exception):
            out.set_audio_enabled(not now_silent)
        if now_silent:
            logger.info("[silent] niemand hört zu: Delta und Agenten schweigen")
            human["log"].start()
            human["pending"] = None
            _takt_abort("silent")
            return
        away_s, items = human["log"].end()
        # gesammelte Says: nicht nachsprechen (Zusammenfassung), Besitzer melden
        gone: dict = {}
        while queue:
            it = queue.popleft()
            _drop_pf(it)
            human["log"].mark_dropped(it["text"])
            _say_status(it["seq"], "dropped", owner=it["owner"], reason=MUTED)
            gone.setdefault(it["owner"], []).append(it["text"])
        for owner, texts in gone.items():
            _notify_dropped(owner, texts, MUTED)
        for it in merk.items():
            if it.meta.get("muted"):
                merk.dismiss(it.id)
        _unsaid_publish()
        opn = 0
        with contextlib.suppress(Exception):
            fn = solo_src.get("board")
            since = time.time() - away_s   # Item.created ist Wanduhr (decisions.Board.wall)
            opn = len([i for i in (list(fn()) if callable(fn) else []) if getattr(i, "created", 0) >= since])
        human["pending"] = return_instruction(away_s, items, en=call_lang.is_en(), open_decisions=opn)
        human["pending_items"] = items
        logger.info("[silent] zurück nach %.0f s, punkte=%d", away_s, len(items))
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().call_soon(_pump)

    agent.human_state = lambda: dict(human["state"])

    def status_takt_tick() -> None:
        """Vom Worker je statustakt.POLL_S: Frage oder Update sprechen, wenn fällig und Pause.
        v5 (v5mode): nie, Delta spricht nur als Antwort auf den Menschen (Takt, Solo-Stream,
        Board-Leerlauf, noch-dran, neue Infos, Merkliste, Rückkehr-Zusammenfassung)."""
        if v5mode.active():
            if delta_hub_on():   # Knotenpunkt: nur die Ansage-Liste (Ergebnis/Bestätigung), sonst still
                with contextlib.suppress(Exception):
                    _hub_tick()
            return
        if _held():   # Nutzer ist mitten in etwas ("warte mal"): nichts Ungefragtes
            return
        with contextlib.suppress(Exception):
            conversation_tick()
        if human["silent"]:
            return
        if _takt_off() or not role["agent"] or _address_active():
            return
        if tk["start"] is None:
            tk["start"] = _now()
        if _boardread_tick():   # Auf Nachfrage + Leerlauf: ein Board-Eintrag (boardread.py)
            return
        if solo_mode.first_person() and not live:  # Solo: Stream statt Takt-Frage/-Ansage
            _stream_tick()
            return
        with contextlib.suppress(Exception):  # offene Entscheidungen in die Zusammenfassung
            takt.on_decisions(list(solo_src["decisions"]()) if callable(solo_src["decisions"]) else [])
        ok, why = _takt_pause()
        names = [n for n in (_op_name(o) for o in (role["ops"] or [])) if n]  # alle Labels für die Frage
        act_ = takt.poll(pause=ok, name=_label(None), wait_reason=why, names=names or None)
        if act_ is not None and act_.kind == "frage" and human["state"].get("mic_muted"):
            takt.question_interrupted()   # Mikro aus: keine Frage, auf die er sprechen müsste
            return
        if act_ is not None and act_.kind == "update" and act_.info is not None and act_.info.kind == "decision" \
                and len(act_.infos or [act_.info]) == 1:
            # einzelne neue Frage: fester Satz, nie den Fragetext (Live-Bug 19.10. abends)
            from .statustakt import decision_sentence  # noqa: PLC0415

            _takt_say("bestaetigung", decision_sentence(act_.info.who))
            return
        if act_ is not None:
            for i in act_.infos or ([act_.info] if act_.info is not None else []):
                boardread.mark_read(i.kind, i.text, i.op)   # im Leerlauf nie noch einmal
            _takt_say(act_.kind, act_.text)

    def _takt_names() -> list[str]:
        return [n for n in [role["name"], *getattr(agent, "operator_names", [])] if n]

    def is_takt_command(text: str) -> bool:
        """Ist der Nutzer-Turn eine Takt-Umstellung? (ohne Wirkung). Eine Anrede an Delta
        vorn ("Data, keep me updated", FHQL 10.10.) zählt nicht mit."""
        if _takt_off() or not role["agent"]:
            return False
        text = strip_address(text)
        return parse_takt(text, answer=takt.answer_window(), names=_takt_names()) is not None

    def status_takt_command(text: str) -> bool:
        """Takt-Umstellung anwenden + fester Bestätigungssatz; True = erkannt (keine
        LLM-Antwort)."""
        if _takt_off() or not role["agent"]:
            return False
        text = strip_address(text)
        mode = parse_takt(text, answer=takt.answer_window(), names=_takt_names())
        if mode is None:
            return False
        takt.set_mode(mode)
        _takt_abort("umgestellt")
        _takt_say("bestaetigung", takt.confirm_line(mode))
        _takt_publish_soon("voice")  # Regler im Browser folgt der Sprach-Umstellung
        return True

    agent.operator_status_takt = status_takt_command

    def takt_agent_every(seconds: object) -> bool:
        """Join-Parameter status_every des Agenten (vh.status_every, Sekunden, 0 = nur auf
        Frage): gilt, solange kein Mensch gewählt hat; der Regler folgt."""
        ok = takt.set_agent_every(seconds)
        if ok:
            _takt_publish_soon()
        return ok

    # ----- Panels per Sprache (uivoice.py) -----------------------------------------
    def is_ui_command(text: str) -> bool:
        """Ist der Nutzer-Turn "zeig/schließ Statusboard/Log"? (ohne Wirkung)"""
        if _takt_off() or not role["agent"]:
            return False
        rest = strip_address(text)
        if parse_ui(rest) is not None or parse_ui_voice(rest, ui_state["last"]) is not None:
            return True
        from .uicmd import window_only  # noqa: PLC0415

        pend = ui_state["ask"]
        return pend is not None and _now() - pend[1] <= 30.0 and window_only(rest) is not None

    async def _ui_publish(changes: list[tuple[str, bool]]) -> None:
        ids = _human_ids()
        if room is None or not ids:
            return
        for panel, is_open in changes:
            try:
                await room.local_participant.publish_data(
                    payload=json.dumps({"panel": panel, "open": is_open, "via": "voice"}).encode(),
                    topic=TOPIC_UI, reliable=True, destination_identities=ids)
            except Exception as e:  # noqa: BLE001
                logger.warning("[ui-voice publish] %s", e)

    ui_state: dict = {"last": None, "ask": None}   # zuletzt gesteuertes Fenster, offene Rückfrage

    async def _ui_publish_v2(pkts: list[dict], owners: list[str] | None = None) -> None:
        ids = _human_ids()
        if room is None or not ids:
            return
        for pk in pkts:
            # Kanban-Fenster nur an die Konto-Inhaber (kanban_live.owners), nie an Gäste
            dest = [i for i in ids if i in (owners or [])] if ui_is_kanban(pk) else ids
            if not dest:
                continue
            try:
                await room.local_participant.publish_data(
                    payload=json.dumps(pk).encode(), topic=TOPIC_UI, reliable=True, destination_identities=dest)
            except Exception as e:  # noqa: BLE001
                logger.warning("[ui-voice publish] %s", e)

    def ui_apply(cmds: list[dict], via: str = "voice") -> str:
        """Seite steuern (uicmd v2): Pakete an die Menschen, -> fester Bestätigungssatz.
        UiError bei ungültigem Befehl (Werkzeug `ui`: Fehlertext an das Modell).
        Kanban-Fenster: nur bei einem Konto-Inhaber im Raum (agent.kanban_owners, Worker setzt es aus
        kanban_live), sonst entfällt der Befehl und der Satz sagt "Das Kanban sieht nur der Inhaber."."""
        pkts = [ui_packet(c, via) for c in cmds]
        owners: list[str] = []
        guest = False
        if any(ui_is_kanban(p) for p in pkts):
            fn = getattr(agent, "kanban_owners", None)
            with contextlib.suppress(Exception):
                owners = list(fn() or []) if callable(fn) else []
            if not owners:
                guest = True
                pkts = [p for p in pkts if not ui_is_kanban(p)]
                logger.info("[ui] kanban ohne Inhaber im Raum: entfällt via=%s", via)
        if not pkts:
            return ui_kanban_guest()
        logger.info("[ui] %s via=%s", " ".join(
            f"{p['cmd']}:{p.get('win') or p.get('preset') or p.get('project')}"
            f"{'=' + str(p.get('state') or p.get('slot')) if p.get('state') or p.get('slot') else ''}" for p in pkts), via)
        with contextlib.suppress(RuntimeError):  # kein laufender Loop (Unit-Test ohne Loop)
            asyncio.get_running_loop().create_task(_ui_publish_v2(pkts, owners))
        line = ui_confirm(pkts)
        return f"{line} {ui_kanban_guest()}".strip() if guest else line

    agent.operator_ui_apply = ui_apply

    def show_ref(raw: object) -> str:
        """Werkzeug show_ref (delta_tools): Delta spricht gleich über eine Karte oder Entscheidung;
        der Bezug wartet auf den Beginn seiner nächsten Antwort (worker: Sprechbeginn -> Seite).
        Code prüft, ob es sie gibt; sonst ignoriert (kein Fehler, Delta antwortet trotzdem)."""
        ref = _ref_ok(raw)
        if ref is None:
            logger.info("[show_ref] Bezug von Delta verworfen (unbekannt oder ungültig)")
            return "That does not exist, nothing is shown. Answer without it."
        agent.ref_pending = ref
        return "Shown to the user while you speak. Now answer."

    agent.operator_show_ref = show_ref

    def ui_voice_command(text: str) -> bool:
        """Panels anwenden: TOPIC_UI an die Menschen + fester Satz; True = erkannt (keine
        LLM-Antwort). Nur mit Agent im Raum (sonst gibt es keine Panels), nur Normal-Modus.
        Dazu die ganze Seite (uicmd v2): Fenstergröße, Layout, Lage, Fokus auf ein Projekt."""
        if _takt_off() or not role["agent"]:
            return False
        changes = parse_ui(strip_address(text))
        if not changes:
            from .uicmd import ASK, ask_sentence, window_only  # noqa: PLC0415

            rest = strip_address(text)
            cmds = parse_ui_voice(rest, ui_state["last"])
            pend = ui_state["ask"]
            if not cmds and pend is not None and _now() - pend[1] <= 30.0:
                w = window_only(rest)   # Antwort auf "Welches Fenster ...?"
                cmds = [{"cmd": "window", "win": w, "state": pend[0]}] if w else None
            if not cmds:
                return False
            ui_state["ask"] = None
            asks = [c for c in cmds if c.get("cmd") == ASK]
            todo = [c for c in cmds if c.get("cmd") != ASK]
            for c in todo:
                if c.get("win"):
                    ui_state["last"] = c["win"]
            _takt_abort("ui")
            line = ui_apply(todo, "voice") if todo else ""
            if asks:   # "das" unklar: kurze Rückfrage, die Antwort ("die Mitschrift") setzt es
                ui_state["ask"] = (asks[0]["state"], _now())
                line = f"{line} {ask_sentence(asks[0]['state'])}".strip()
            _takt_say("bestaetigung", line)
            return True
        logger.info("[ui-voice] %s", " ".join(f"{p}={'auf' if o else 'zu'}" for p, o in changes))
        with contextlib.suppress(RuntimeError):  # kein laufender Loop (Unit-Test ohne Loop)
            asyncio.get_running_loop().create_task(_ui_publish(changes))
        _takt_abort("ui")
        _takt_say("bestaetigung", confirm_ui(changes))
        return True

    agent.operator_ui_voice = ui_voice_command

    def fresh_update(op: str | None = None) -> str | None:
        """Schnittstelle für den "<Label> arbeitet dran"-Fallback (Produktentscheidung 10.10., 89WL): Turn-
        Instruktion (session.generate_reply(instructions=...)) aus der neuesten, noch nicht
        gesprochenen Aktivitäts- bzw. Board-Zeile von `op` (Identität; None = aller Agenten),
        konkret mit Inhalt, in der Call-Sprache; gilt danach als gesprochen (keine Wiederholung
        im Takt). None = nichts Frisches: dann lieber schweigen als eine Floskel."""
        return takt.fresh_update(op, name=_label(op), max_age=say_stale_s() or None)

    agent.delta_fresh_update = fresh_update

    # ----- Delta direkt angesprochen (delta_turn.py, Hook aus addressing, FHQL 10.10.) -----
    def delta_addressed(text: str) -> bool:
        """Der Mensch spricht Delta an ("Data, keep me updated ..."). True = Delta hat den
        Turn bedient (keine LLM-Antwort, kein Agent wird geweckt). Takt und Panels setzt
        Delta selbst; Fragen zum Stand beantwortet er aus dem Status (False: normaler
        Delta-Turn, ohne status_request); bei einem Auftrag sagt er "Ich prüfe das gerade."
        und der Agent übernimmt (nie "kann ich nicht")."""
        if _takt_off() or not role["agent"]:
            return False
        rest = strip_address(text)
        if not rest:
            return False
        if status_takt_command(rest) or ui_voice_command(rest):
            logger.info("[delta-addressed] takt/panel")
            return True
        with contextlib.suppress(Exception):
            if update_answer(rest) is not None:   # Update zu einem Thema: Delta antwortet aus dem Board
                logger.info("[delta-addressed] update-frage, delta antwortet aus dem board")
                return False
        if not delta_routes(rest):
            logger.info("[delta-addressed] delta antwortet aus dem Status")
            return False
        # Nie ablehnen (Produktentscheidung 19.10.): fester Haltesatz, der Auftrag geht an den Agenten (der
        # Nutzer-Turn ist schon in dessen `next`, bridge markiert ihn routed_by_delta). Danach
        # läuft das Gespräch weiter; antwortet der Agent nicht, sagt Delta nach ~15 s einmal,
        # dass er noch dran ist (conversation.StillOnIt). Mehrere Agenten (Produktentscheidung 20.10.): sagt,
        # wer es übernimmt ("Copilot übernimmt das."), Agent aus dem Folge-Kontext.
        from .delta_turn import route_who  # noqa: PLC0415

        who = None
        with contextlib.suppress(Exception):
            who = route_who(_roster()["agents"], lead=getattr(voices, "lead", None),
                            solo=solo_mode.first_person())
        _takt_say("bestaetigung", route_line(who))
        _hold_said(None)
        logger.info("[delta-addressed] auftrag -> an %d agent(en)", len(role["ops"] or []) or 1)
        return True

    agent.on_delta_addressed = delta_addressed

    # ----- Sofort-Bestätigung eines Nutzer-Turns an den Agenten (turnack.py, 20.10.) -----
    # Belegt (Prod-Log 20.10., flux-ember-tide-NETK): Delta schwieg nach einer langen Ansage
    # an Claude Code, weil drei Sperren griffen: Delta-Gate (llm_node, "Operator aktiv
    # (say_vor_0s)") ließ nur den Wartesatz zu, die globale Wartesatz-Drossel (outfilter.
    # WaitThrottle) hatte ihn schon verbraucht, und eine wartende Operator-say hatte Vorrang
    # (on_user_turn_completed, "Queue hat Vorrang"). Die Bestätigung ist kein Wartesatz: eigene
    # Drossel je Nutzer-Turn, Vorrang vor der Queue, nie über eine laufende Äußerung.
    ack_pool = AckPool()
    ack: dict = {"pending": None, "turn_at": None, "t0": None, "quiet": None, "handle": None, "turn_key": None}

    def _ack_blocked() -> str | None:
        """Grund, warum die Bestätigung gerade nicht beginnen darf (laufende Äußerung)."""
        if _cur_open():
            return "operator_spricht"
        if getattr(session, "agent_state", None) == "speaking" or _takt_open():
            return "delta_spricht"
        if user["speaking"] or getattr(session, "user_state", None) == "speaking":
            return "nutzer_spricht"
        return None

    def _ack_flush() -> bool:
        """Wartende Bestätigung sprechen, sobald nichts läuft. True = sie liegt noch an
        oder läuft gerade (die Queue wartet dahinter)."""
        p = ack["pending"]
        if p is None:
            return False
        text, at = p
        if _now() - at > ACK_STALE_S:
            ack["pending"] = None
            logger.info("[ack] entfällt (zu spät, %.1f s)", _now() - at)
            return False
        why = _ack_blocked()
        if why is not None:
            logger.info("[ack] wartet: %s", why)
            with contextlib.suppress(RuntimeError):
                _arm(0.2)   # Nachschauen, auch ohne Zustandswechsel
            return True
        ack["pending"] = None
        _takt_say("bestaetigung", text)   # Handle in tk: _delta_busy hält die Queue dahinter
        _hold_said(None)                  # danach "noch dran", falls der Agent schweigt
        logger.info("[ack] gesagt nach %.2f s (%d Zeichen)", _now() - at, len(text))
        return True

    def turn_ack(text: str) -> bool:
        """Normal-Modus: True = Delta bestätigt diesen Nutzer-Turn (geht an den Agenten),
        keine eigene LLM-Antwort. Code entscheidet, kein Modell."""
        if live or not role["agent"] or human["silent"] or not _reachable():
            return False
        from .uicmd import looks_like_ui  # noqa: PLC0415
        from .userstop import is_filler  # noqa: PLC0415

        rest = strip_address(text)
        if not enough_words(rest) or is_filler(rest) or stop_intent(rest):
            return False
        if (asks_repeat(rest) or is_status_question(rest) or asks_sources(rest)
                or is_question(rest) or looks_like_ui(rest)):
            return False   # Fragen beantwortet Delta selbst (Quellen) oder mit dem Wartesatz
        names = [n for n in (_op_name(o) for o in (role["ops"] or [])) if n]
        if not is_command(rest, names):
            # Live-Bug 21.10.: Beschwerde, Feststellung, Ausruf, Diktat ist kein Auftrag ->
            # keine Bestätigung (sonst Echo "Notiert: dauert sehr lange. Mach ich.")
            logger.info("[ack] kein Auftrag, keine Bestätigung")
            return False
        frm = user["turn_from"]
        if ack["turn_at"] is not None and (frm is None or ack["turn_at"] >= frm):
            logger.info("[ack] schon bestätigt (dieser Turn)")
            return True    # kein zweiter Haltesatz zum selben Turn
        ops = [o for o in (role["ops"] or []) if o]
        # nie Worte aus dem Nutzersatz (Live 23.10.: Wortsalat), der Zuständige mit Label (turnack._POOL)
        line = ack_pool.line(_label(ops[0]) if len(ops) == 1 else None, en=call_lang.is_en())
        ack["turn_at"] = _now()
        ack["pending"] = (line, _now())
        _ack_flush()
        return True

    agent.operator_turn_ack = turn_ack

    def stream_ack(text: str, turn_key: object = None) -> bool:
        """Delta-Strom + Knotenpunkt (Produktentscheidung 10.11.: „kein kurzes Konfirm … unter einer Sekunde“): jede echte
        Nutzer-Äußerung bekommt sofort, ohne LLM, genau EINE Quittung je Strom-Turn (`turn_key` =
        DeltaStream.started_at, Review AGT-R36: nie je Commit-Stück). Immer ohne Namen und ohne Weitergabe-
        Behauptung („Verstanden.“): wer übernimmt, sagt danach der echte ask_line. Direkt per session.say, nie
        über die Wartebank (sonst Reihenfolge falsch oder Wegfall nach ACK_STALE_S), nicht im Chat-Verlauf.
        Ausgelassen nur zu kurz/Füllwort/Stopp/Nutzer spricht noch, jeweils mit Grund im Log. Nicht quittiert
        (vorher entschieden, in _user_turn_completed): Delta direkt angesprochen, Board-Antwort, Helfer-Anrede."""
        def skip(why: str) -> bool:
            logger.info("[ack] strom: keine Quittung grund=%s", why)
            return False

        if not stream_ack_on():
            return skip("aus")
        if live:
            return skip("live")
        if human["silent"]:
            return skip("ton_aus")
        if not role["agent"]:
            return skip("kein_agent")
        if not delta_hub_on():
            return skip("kein_knotenpunkt")
        from .userstop import is_filler  # noqa: PLC0415

        rest = strip_address(text)
        if len(re.findall(r"\w+", rest or "")) < STREAM_ACK_MIN_WORDS:
            return skip("zu_kurz")
        if is_filler(rest):
            return skip("fuellwort")
        if stop_intent(rest):
            return skip("stopp")
        if turn_key is not None and ack.get("turn_key") == turn_key:
            return skip("schon_quittiert")
        if user["speaking"] or getattr(session, "user_state", None) == "speaking":
            return skip("nutzer_spricht")
        line = "Got it." if call_lang.is_en() else "Verstanden."
        try:
            h = session.say(line, allow_interruptions=True, add_to_chat_ctx=False)
        except TypeError:   # ältere Session-Fakes ohne add_to_chat_ctx
            h = session.say(line, allow_interruptions=True)
        except Exception as e:  # noqa: BLE001
            return skip(f"say_fehler:{type(e).__name__}")
        ack["turn_key"] = turn_key
        ack["turn_at"] = _now()   # N4: kein zusätzlicher Haltesatz zum selben Turn
        ack["handle"], ack["t0"], ack["quiet"] = h, _now(), user.get("quiet_since")
        logger.info("[ack] strom: quittung gesagt")
        return True

    agent.operator_stream_ack = stream_ack

    def perception_turn(text: str) -> bool:
        """True = reine Wahrnehmungsfrage, Delta hat sie mit festem Satz beantwortet (Code, kein
        Modell). Ton aus: nicht sprechen, der LLM-Weg entscheidet."""
        if human["silent"]:
            return False
        ans = perception_answer(text)
        if ans is None:
            return False
        logger.info("[perception] fester Satz (%d Zeichen)", len(ans))
        _takt_say("bestaetigung", ans)
        return True

    agent.operator_perception = perception_turn

    def _on_refusal() -> None:
        """Live: Gemini spricht ohne Satzfilter. Sagt Delta, dass er etwas nicht kann (Inhaber
        20.10.: "den Kontext kann ich nicht ..."), wird abgebrochen und einmal der Haltesatz
        gesagt; den Nutzer-Turn hat der Agent schon in `next`. Eine Operator-say bleibt."""
        if not live or not role["agent"]:
            return
        h = getattr(session, "current_speech", None)
        if h is None or id(h) in operator_handles or _is_done(h):
            return
        logger.info("[refusal-guard] Delta-Absage abgebrochen, Haltesatz")
        try:
            h.interrupt(force=True)
        except Exception as e:  # noqa: BLE001
            logger.debug("[refusal-guard] %s", e)
        wt = agent.wait_throttle
        if wt.allowed():
            wt.waited()
            _takt_say("bestaetigung", route_line())
            _hold_said(None)

    agent.on_refusal = _on_refusal

    def _on_prompt_leak() -> bool:
        """Live: Gemini liest Kern, Regeln oder Kontextzeilen vor (Live-Call 20.10.) ->
        abbrechen und einmal ein kurzer neutraler Satz. Eine Operator-say bleibt."""
        if not live:
            return False
        h = getattr(session, "current_speech", None)
        if h is None or id(h) in operator_handles or _is_done(h):
            return False
        logger.info("[prompt-leak] Delta-Antwort abgebrochen, neutraler Satz")
        try:
            h.interrupt(force=True)
        except Exception as e:  # noqa: BLE001
            logger.debug("[prompt-leak] %s", e)
        _takt_say("bestaetigung", leak_line())
        return True

    agent.on_prompt_leak = _on_prompt_leak

    def _on_number_list() -> bool:
        """Live: Gemini liest eine Nummernliste oder IDs vor (Live-Bug 21.10., vivid-ivory-spark)
        -> abbrechen und einmal "Details auf der Karte.". Eine Operator-say bleibt."""
        if not live:
            return False
        h = getattr(session, "current_speech", None)
        if h is None or id(h) in operator_handles or _is_done(h):
            return False
        logger.info("[numlist] Delta-Antwort abgebrochen, Board-Satz")
        try:
            h.interrupt(force=True)
        except Exception as e:  # noqa: BLE001
            logger.debug("[numlist] %s", e)
        _takt_say("bestaetigung", numlist_line())
        return True

    agent.on_number_list = _on_number_list

    def _user_addresses_delta(text: str) -> bool:
        from .addressing import addressed, names_of  # noqa: PLC0415

        try:
            return bool(addressed(text, names_of(_roster()))["delta"])
        except Exception:  # noqa: BLE001
            return False

    def _packet_from_human(packet: object) -> bool:
        """Absender laut Paket ein Mensch, auch wenn er noch nicht in remote_participants steht
        (Raum lucid-vivid-nova-Z3WT 06:39:38: Reconnect, Klick auf den Takt-Regler kam 0,5 s vor
        der Presence an und wurde als "kein Mensch" verworfen)."""
        from .humans import is_human as _is_human_ident

        p = getattr(packet, "participant", None)
        ident = getattr(p, "identity", "") or ""
        return bool(ident) and _is_human_ident(ident, getattr(p, "kind", None), getattr(p, "attributes", None) or {})

    def _human_ids() -> list[str]:
        from .humans import is_human as _is_human_ident

        out = []
        for p in (getattr(room, "remote_participants", None) or {}).values():
            if _is_human_ident(getattr(p, "identity", "") or "", getattr(p, "kind", None),
                               getattr(p, "attributes", None) or {}):
                out.append(p.identity)
        return out

    async def takt_publish(dest: list[str] | None = None, via: str | None = None) -> None:
        """Stand des Reglers an Menschen (dest, sonst alle Menschen im Raum): Stufe,
        every_min, every_sec, user_set, active, bei einer Sprach-Umstellung via=voice (Browser zeigt
        dann die Bestätigung). Nur Metadaten, nie Inhalte (statustakt.StatusTakt.state)."""
        if room is None:
            return
        ids = list(dest) if dest else _human_ids()
        if not ids:
            return
        state = takt.state(active=not _takt_off())
        if via:
            state["via"] = via
        try:
            await room.local_participant.publish_data(
                payload=json.dumps(state).encode(), topic=TOPIC_TAKT, reliable=True,
                destination_identities=ids)
        except Exception as e:  # noqa: BLE001
            logger.warning("[status-takt publish] %s", e)

    def _takt_publish_soon(via: str | None = None) -> None:
        with contextlib.suppress(RuntimeError):  # kein laufender Loop (Unit-Test ohne Loop)
            asyncio.get_running_loop().create_task(takt_publish(via=via))

    async def on_takt(packet: DataPacket) -> None:
        """Regler "Delta gibt Statusupdates:" (Browser, TOPIC_TAKT {stage}): nur von
        Menschen; gilt sofort und für den Rest des Calls (statustakt.set_stage). Hat der
        Mensch geklickt (via=click) und sich der Takt geändert, bestätigt Delta kurz per
        Stimme (Produktentscheidung 20.10.2026, Variante aus confirm_pool); der gemerkte Wert beim
        Call-Start (ohne via) bleibt still. Antwort: Stand an alle Menschen."""
        who = _sender(packet)
        if who not in _human_ids() and not _packet_from_human(packet):
            logger.info("[status-takt] regler ignoriert (kein Mensch)")
            return
        data = _decode(packet.data)
        data = data if isinstance(data, dict) else {}
        if data.get("get") is True:  # Browser sieht den Worker erst jetzt: Stand nur an ihn
            await takt_publish([who])
            return
        before = (takt.mode, takt.pull)
        if "every_min" in data:  # gemerkter Wert ohne Stufe (z. B. alle 10 Min per Sprache)
            ok, what = takt.set_every(data.get("every_min")), f"every_min={data.get('every_min')}"
        elif "every_sec" in data:  # gemerkter Sekunden-Takt (z. B. alle 15 Sekunden per Sprache)
            ok, what = takt.set_every_sec(data.get("every_sec")), f"every_sec={data.get('every_sec')}"
        else:
            stage = str(data.get("stage") or "").strip().lower()
            ok, what = takt.set_stage(stage), f"stufe={stage}"
        if not ok:
            logger.info("[status-takt] regler ungültiger wert")
            return
        _takt_abort("umgestellt")
        logger.info("[status-takt] regler %s", what)
        if (data.get("via") == "click" and (takt.mode, takt.pull) != before
                and not _takt_off() and not human["silent"]):
            _takt_say("bestaetigung", takt.confirm_line())
        await takt_publish()

    async def on_mode(packet: DataPacket) -> None:
        data = _decode(packet.data)
        mode = (data.get("mode") or "").strip().lower()
        agent.strict = mode == "strict"
        logger.info("[operator.mode] strict=%s", agent.strict)

    async def on_interrupt(packet: DataPacket) -> None:
        """Eigene Aussagen stoppen (laufend, gehalten, eingereiht) und als revise an den
        Absender melden. Spricht gerade ein anderer Operator, läuft er weiter; sonst wird
        auch eine Eigenantwort von Delta gestoppt."""
        owner = _sender(packet)
        other = _cur_owner() is not _NOBODY and _cur_owner() != owner
        unspoken, _pos = await _cancel_own(owner, "interrupted")
        if not other:
            _stop_session()
        logger.info("[operator.interrupt] %d ungesprochen (%s)", len(unspoken), owner or "-")
        if unspoken:
            await _ask_revise(unspoken, "", owner)

    async def on_inject(packet: DataPacket) -> None:
        data = _decode(packet.data)
        text = (data.get("text") or "").strip()
        if not text:
            return
        # Synthetic turn into the chat-context (NOT spoken). The agent ctx is
        # read-only, so copy → mutate → update_chat_ctx.
        ctx = agent.chat_ctx.copy()
        ctx.add_message(role=data.get("role", "user"), content=text)
        await agent.update_chat_ctx(ctx)
        logger.info("[operator.inject] len=%d", len(text))

    def is_operator_speech(handle: object, text: str) -> bool:
        """Stammt eine gesprochene Zeile vom Operator (rot) oder vom Agent selbst (blau)?"""
        if handle is not None and id(handle) in operator_handles:
            return True
        t = (text or "").strip()
        if not t or live:  # live: Gemini formuliert Operator-Vorgaben um -> nur Handle zählt
            return False
        return any(o == t or o.startswith(t) for o, _ow in operator_texts)

    def operator_owner_for(handle: object, text: str = "") -> str | None:
        """Identität des Operators hinter einer gesprochenen Zeile (Transkript: Name und
        Farbe je Operator), None = unbekannt."""
        if handle is not None and id(handle) in operator_handles:
            return operator_handles[id(handle)]
        t = (text or "").strip()
        if not t or live:
            return None
        for o, ow in reversed(operator_texts):
            if o == t or o.startswith(t):
                return ow
        return None

    def operator_text_for(handle: object) -> str | None:
        """Voller Text der Operator-Ausgabe hinter `handle` (für transcript.live beim
        Sprechbeginn), sonst None. Live-Modus: None, Gemini formuliert um, der Text
        steht erst nach dem Sprechen fest."""
        if live or handle is None or id(handle) not in operator_handles:
            return None
        for _seq, text, h, _o in pending:
            if h is handle:
                return text
        return None

    def operator_ref_for(handle: object) -> dict | None:
        """Bezug (Karte/Entscheidung) der Operator-Ausgabe hinter `handle`, beim Sprechbeginn noch
        einmal geprüft (die Karte kann inzwischen weg sein), sonst None. Auch im Live-Modus."""
        it = cur.get("item")
        if handle is None or it is None or cur.get("handle") is not handle or not it.get("ref"):
            return None
        return _ref_ok(it["ref"])

    return RelayHandlers(
        is_operator_speech=is_operator_speech,
        operator_text_for=operator_text_for,
        operator_owner_for=operator_owner_for,
        operator_ref_for=operator_ref_for,
        on_say=on_say, on_persona=on_persona, on_mode=on_mode,
        on_interrupt=on_interrupt, on_inject=on_inject,
        on_agent_presence=on_agent_presence,
        on_status=on_status, on_user_text=on_user_text,
        on_alive=on_alive, check_reach=check_reach, on_participants=on_participants, on_sessions=on_sessions,
        on_user_state=on_user_state, on_activity=on_activity,
        on_user_transcript=on_user_transcript,
        status_takt_tick=status_takt_tick, is_takt_command=is_takt_command,
        on_takt=on_takt, takt_publish=takt_publish, is_ui_command=is_ui_command, on_tell=on_tell, tells_abort=tells_abort, tell_after=_tell_after, tell_audio=lambda hd: tell_audio["played"].append(hd),
        fresh_update=fresh_update, quota_drop=quota_drop, relang=relang,
        set_decisions=set_decisions, decisions_changed=decisions_changed, context_tick=context_tick,
        set_delta_notes=set_delta_notes, delta_notes_changed=delta_notes_changed, on_card=on_card,
        set_roster=set_roster,
        set_kanban_context=set_kanban_context, set_goals_context=set_goals_context,
        kanban_changed=kanban_changed, takt_seed=takt_seed,
        set_card_context=set_card_context,
        set_decision_board=set_decision_board, decision_snapshot=decision_snapshot,
        helper_boards=helper_boards, helper_owners=helper_owners,
        solo_stream=solo_stream, on_op_visual=on_op_visual, takt_agent_every=takt_agent_every,
        on_unsaid=on_unsaid, unsaid_note=unsaid_note, on_human_state=on_human_state,
        set_say_tracker=set_say_tracker, resume_say=resume_say,
        idle_busy=idle_busy, auto_voice=auto, user_log=user_log,
    )


def topic_dispatch(handlers: RelayHandlers) -> dict[str, callable]:
    """Map operator.* topic → handler. Used by the worker's data-channel subscription."""
    return {
        TOPIC_SAY: handlers.on_say,
        TOPIC_PERSONA: handlers.on_persona,
        TOPIC_MODE: handlers.on_mode,
        TOPIC_INTERRUPT: handlers.on_interrupt,
        TOPIC_INJECT: handlers.on_inject,
        TOPIC_STATUS: handlers.on_status,
        TOPIC_ALIVE: handlers.on_alive,
        TOPIC_ACTIVITY: handlers.on_activity,
        TOPIC_TAKT: handlers.on_takt,
        delta_tell.TOPIC_TELL: handlers.on_tell,
        TOPIC_OP_VISUAL: handlers.on_op_visual,
        TOPIC_UNSAID: handlers.on_unsaid,
    }
