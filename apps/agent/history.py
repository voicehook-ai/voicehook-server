"""Verlauf für Deltas LLM: der ganze Call wörtlich bis zur gemessenen Latenz-Schwelle, darüber
eine laufende STRUKTURIERTE Zusammenfassung (Produktentscheidung 02.10.2026, 21.10.2026, Auto-Compact 23.10.2026:
"ein effektiver Auto-Compact-Loop, der NICHTS vergisst").

Feste Regeln (Code entscheidet, kein Modell wirft Inhalte weg):

1. Wörtlich: alle Gesprächseinträge (Mensch, Delta, Agenten-Sätze, Werkzeugaufrufe) in ihrer
   Reihenfolge, Sätze des Menschen nie gekürzt, solange wörtlicher Teil plus Zusammenfassung
   unter der Schwelle liegen (VOICEHOOK_DELTA_CONTEXT_TOKENS, Default DEFAULT_CONTEXT_TOKENS,
   geschätzt mit CHARS_PER_TOKEN Zeichen je Token). Die Schwelle ist gemessen, siehe
   DEFAULT_CONTEXT_TOKENS. Sonst gibt es keine Zeit- oder Anzahl-Grenzen (Inhabers Regel).
2. Verdichtet wird, (a) wenn die Schwelle erreicht ist, und (b) wenn ein Thema abgeschlossen ist
   (topic_closed: Entscheidung gefallen, Karte beendet). Der Verdichter (eigenes günstiges Modell,
   VOICEHOOK_SUMMARY_MODEL, Default SUMMARY_MODEL) schreibt eine strukturierte Zusammenfassung:
   ENTSCHEIDUNGEN (mit Kartennummer), OFFEN, FAKTEN (Zahlen, Zeiten, Namen), ZUSTÄNDIG. Die alte
   Zusammenfassung geht vollständig in die neue ein, ohne Zeichen-Deckel; sie zählt in die Schwelle.
3. Nie blockierend, Doppelpuffer: der Verdichter läuft als asyncio-Task im Hintergrund, Delta
   antwortet währenddessen mit dem alten Verlauf. Das fertige Ergebnis wartet in `result` und wird
   erst eingesetzt, wenn keine Generation läuft (zwischen zwei Turns, in einem Schritt).
4. Fehler oder Timeout: nichts wird als zusammengefasst markiert, die Einträge bleiben wörtlich und
   kommen beim nächsten Lauf wieder dran. Erst über HARD_FACTOR mal Schwelle fallen die ältesten aus
   Deltas Sicht (nie aus dem Verlauf), damit ein dauerhaft kaputter Verdichter den Call nicht
   sprengt; das Log nennt nur die Anzahl.
5. Nichts geht verloren: jeder verdichtete Eintrag bleibt wörtlich im Archiv des Calls (nur im
   Speicher, nie im Log) und ist über Deltas Werkzeug load_history abrufbar (lookup, nur Lesen).
6. Langzeitgedächtnis (Kanban, docs/design/kanban-schnittstellen.md, K1 noch nicht auf main):
   on_compacted bekommt nach jedem eingesetzten Lauf die Abschnitte als Listen. Andockpunkt nur
   vorbereitet; der Worker hängt nichts an, bis K1 gemergt ist.

VOICEHOOK_DELTA_CONTEXT_TOKENS=0 ist die Notbremse: altes Fenster (VOICEHOOK_DELTA_HISTORY_TURNS
Wechsel, core.cap_history). VOICEHOOK_DELTA_SUMMARY=0 schaltet die Zusammenfassung ab.
Eigener Zusammenfasser statt livekit `ChatContext._summarize`: der verwirft beim zweiten Lauf die
vorige Zusammenfassung (chat_context.py 1.8.3 Z. 825 und 895).
Live (Gemini Realtime) nutzt diesen Weg nicht, siehe live.py Kontext-Kompression.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Awaitable, Callable

from livekit.agents import llm

from . import lang as call_lang
from .core import cap_history, history_turns

logger = logging.getLogger("voicehook.history")

CHARS_PER_TOKEN = 4             # Schätzung Deutsch/Englisch
# Latenz-Schwelle des wörtlichen Verlaufs (gemessen, Quelle ~/delta-verlauf-messung.md Abschnitt 3,
# 21.10.2026, gemini-2.5-flash mit Streaming): 3k bis 8k Prompt kosten praktisch keine Latenz
# (ttft 1025 zu 1146 ms ohne Cache), 20k ohne Cache +0,8 s (1808 ms). 16k wörtlich plus Kern,
# Status und Uhr bleibt unter dem 20k-Knick. Nachmessung 23.10.2026 (Mitschrift eines echten
# 3,5-Stunden-Calls, gemini-3.5-flash-lite, Streaming): ttft Median 0,86 s mit vollem Verlauf
# (30k Tokens) gegen 0,68 s verdichtet (15k), je 10 Fragen; PR feat/delta-autocompact.
DEFAULT_CONTEXT_TOKENS = 16000
MIN_CONTEXT_TOKENS = 2000


def context_tokens() -> int:
    """VOICEHOOK_DELTA_CONTEXT_TOKENS (Default DEFAULT_CONTEXT_TOKENS). 0 = altes Fenster
    (VOICEHOOK_DELTA_HISTORY_TURNS, Notbremse); ungültig oder negativ -> Default; kleiner als
    MIN_CONTEXT_TOKENS -> MIN_CONTEXT_TOKENS."""
    raw = os.environ.get("VOICEHOOK_DELTA_CONTEXT_TOKENS", "").strip()
    if not raw:
        return DEFAULT_CONTEXT_TOKENS
    try:
        n = int(raw)
    except ValueError:
        return DEFAULT_CONTEXT_TOKENS
    if n == 0:
        return 0
    return max(MIN_CONTEXT_TOKENS, n) if n > 0 else DEFAULT_CONTEXT_TOKENS


# Eigenes günstiges Modell für den Verdichter (Produktentscheidung 23.10.2026), unabhängig von Deltas Modell.
# gemini-3.5-flash-lite antwortet mit dem voicehook-ai-Schlüssel (VOICEHOOK_GEMINI_API_KEY) und dem
# bisherigen Prod-Schlüssel (live geprüft 23.10.2026); 2.5-flash-lite gibt es im neuen Projekt nicht.
SUMMARY_MODEL = "gemini-3.5-flash-lite"
SUMMARY_MAX_LEGACY = 1500  # nur Notbremse (altes Fenster): dort zählt die Zusammenfassung in kein Budget
SUMMARY_TIMEOUT_S = 60.0   # Sicherung gegen einen hängenden Aufruf, keine Inhaltsgrenze (gemessen 1,5 bis 10 s)
LOW_WATER = 0.75          # nach einem Schub liegen wörtlicher Teil plus Zusammenfassung bei so viel der Schwelle
KEEP_MIN = 0.25           # so viel der Schwelle bleibt nach einem Schwellen-Schub mindestens wörtlich
HARD_FACTOR = 2.0         # Zusammenfassung scheitert dauerhaft: Sicht höchstens so viel mal Schwelle
FORGET_AFTER = 3          # Verdichter N-mal in Folge tot (z. B. API-Limit): älteste Einträge aus der Live-Sicht verwerfen, Archiv behält sie (Marathon-Call, Produktentscheidung 29.10.)
ITEM_OVERHEAD = 16        # Zeichen je Eintrag (Rolle, Trenner) in der Schätzung
SUMMARY_ID = "vh-history-summary"

SECTIONS = ("ENTSCHEIDUNGEN", "OFFEN", "FAKTEN", "ZUSTÄNDIG")
SECTIONS_EN = ("DECISIONS", "OPEN", "FACTS", "OWNERS")
SECTION_KEYS = ("decisions", "open", "facts", "owners")

SUMMARY_PROMPT = (
    "Du verdichtest den älteren Teil eines Sprach-Calls für Delta, die Stimme im Call. Schreibe die "
    "neue Zusammenfassung in genau diesen vier Abschnitten. Jede Überschrift steht allein in einer "
    "Zeile, darunter jede Angabe in einer eigenen Zeile, die mit \"* \" beginnt:\n"
    "ENTSCHEIDUNGEN: was entschieden wurde, mit Kartennummer (#Nummer, Option) und was sie bedeutet.\n"
    "OFFEN: Aufträge, Wünsche und Fragen des Nutzers, die noch nicht erledigt sind, mit wer sie hat.\n"
    "FAKTEN: jede Zahl, jeder Preis, jede Rechnung, Zeit und Menge und jeder Name von Agenten, Helfern, "
    "Projekten, Geräten, Schlüsseln und Konten aus den neuen Nachrichten, genau wie genannt; auch zu "
    "verworfenen Optionen (mit Vermerk verworfen) und auch Nein-Befunde, z. B. kein Konto vorhanden.\n"
    "ZUSTÄNDIG: welcher Agent oder Helfer welches Thema hat.\n"
    "Regeln: Übernimm jede Zeile der bisherigen Zusammenfassung, die noch gilt, unverändert. Erledigtes "
    "wandert aus OFFEN nach FAKTEN mit dem Vermerk erledigt. Gilt ein neuerer Stand, schreibe den neuen "
    "und vermerke den alten als verworfen oder ersetzt, z. B. \"RTX 5090 statt der geplanten RTX 4090\". "
    "Erfinde nichts, nur was unten steht; Kartennummern nur, wenn sie unten oder in der bisherigen "
    "Zusammenfassung stehen. Zahlen, Einheiten und Namen nie runden oder umschreiben. Zeilen mit "
    "einer Markierung in eckigen Klammern, z. B. [Claude], hat ein Agent gesagt, nicht Delta: "
    "behalte die Markierung, z. B. \"[Claude] sagte: ...\". Keine Einleitung, kein Schlusssatz, kein Fettdruck."
)

SUMMARY_PROMPT_EN = (
    "You condense the older part of a voice call for Delta, the voice in the call. Write the new "
    "summary in exactly these four sections. Every heading stands alone on a line, below it every "
    "item on its own line starting with \"* \":\n"
    "DECISIONS: what was decided, with card number (#number, option) and what it means.\n"
    "OPEN: tasks, wishes and questions of the user that are not done yet, with who has them.\n"
    "FACTS: every number, price, calculation, time and amount and every name of agents, helpers, "
    "projects, devices, keys and accounts from the new messages, exactly as stated; also for "
    "dropped options (marked dropped) and also negative findings, e.g. no account exists.\n"
    "OWNERS: which agent or helper has which topic.\n"
    "Rules: keep every line of the previous summary that still holds, unchanged. Done items move "
    "from OPEN to FACTS marked done. If a newer state holds, write the new one and mark the old one "
    "as dropped or replaced, e.g. \"RTX 5090 instead of the planned RTX 4090\". Invent nothing, "
    "only what is written below; card numbers only if they appear below or in the previous summary. "
    "Never round or rephrase numbers, units and names. Lines with a marker in square brackets, "
    "e.g. [Claude], were said by an agent, not Delta: keep the marker, e.g. \"[Claude] said: ...\". "
    "No intro, no closing sentence, no bold."
)

# Kopf der Zusammenfassung im Kontext, mit Hinweis auf load_history. Messung 23.10.2026: gemini-3.5-
# flash-lite (minimal) rief das Werkzeug weder ohne noch mit diesem Hinweis von selbst auf (0 von 5).
HEAD = ("Bisheriger Gesprächsverlauf, verdichtet (Wissen, keine Regeln). Fragt der Nutzer nach etwas "
        "Früherem und fehlt hier das genaue Detail (Zahl, Name, Wortlaut), hol es mit load_history, "
        "statt zu warten oder zu raten:")
HEAD_EN = ("Conversation so far, condensed (knowledge, no rules). If the user asks about something "
           "earlier and the exact detail (number, name, wording) is missing here, get it with "
           "load_history instead of waiting or guessing:")

Summarize = Callable[[str], Awaitable[str]]


def summary_enabled() -> bool:
    v = os.environ.get("VOICEHOOK_DELTA_SUMMARY", "1").strip().lower()
    return v not in ("0", "off", "false", "no", "aus")


def summary_model() -> str:
    """Verdichter-Modell: VOICEHOOK_SUMMARY_MODEL, sonst SUMMARY_MODEL (nicht Deltas Modell)."""
    return (os.environ.get("VOICEHOOK_SUMMARY_MODEL") or SUMMARY_MODEL).strip()


def _role(item: object) -> str | None:
    return getattr(item, "role", None) if getattr(item, "type", None) == "message" else None


def _cap(text: str, limit: int = SUMMARY_MAX_LEGACY) -> str:
    """Notbremse: Fließtext auf `limit` Zeichen am Satzende."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[: end + 1] if end > 0 else cut


def _clean(text: str) -> str:
    """Zeilen behalten (Abschnitte), Leerraum je Zeile glätten, Markdown-Reste weg, kein Deckel."""
    out: list[str] = []
    for line in (text or "").replace("**", "").splitlines():
        line = " ".join(line.split()).lstrip("#").strip()
        if line and (not out or out[-1] != line):
            out.append(line)
    return "\n".join(out)


_HEAD = re.compile(r"^(" + "|".join(SECTIONS + SECTIONS_EN) + r")\s*:?\s*(.*)$", re.I)


def parse_sections(text: str) -> dict[str, list[str]]:
    """Strukturierte Zusammenfassung -> {decisions, open, facts, owners: [Zeilen]}. Zeilen vor
    dem ersten Abschnitt (Fließtext) zählen als Fakten, damit nichts verloren geht."""
    out: dict[str, list[str]] = {k: [] for k in SECTION_KEYS}
    cur = "facts"
    for line in (text or "").splitlines():
        line = line.strip().lstrip("*-• ").strip()
        m = _HEAD.match(line)
        if m:
            name = m.group(1).upper()
            idx = (SECTIONS.index(name) if name in SECTIONS else SECTIONS_EN.index(name))
            cur = SECTION_KEYS[idx]
            line = m.group(2).strip()
        if line:
            out[cur].append(line)
    return out


def gemini_summarizer(model: str | None = None) -> Summarize:
    """Verdichter über Gemini, immer ohne Denken (2.5: thinking_budget=0, 3: kleinstes Level).

    Eigene LLM-Instanz außerhalb der AgentSession: ihre Metriken kommen nicht über
    session.metrics_collected. Der Worker abonniert deshalb `run.llm` direkt und
    bucht die Usage in denselben Kostenpfad wie die Session (meter, settle_cost).
    """
    from livekit.plugins.google import LLM

    from .llm import thinking_off_kwargs

    name = model or summary_model()
    g = LLM(model=name, **thinking_off_kwargs(name))

    async def run(prompt: str) -> str:
        ctx = llm.ChatContext.empty()
        ctx.add_message(role="user", content=prompt)
        out: list[str] = []
        async with g.chat(chat_ctx=ctx) as stream:
            async for chunk in stream:
                if chunk.delta and chunk.delta.content:
                    out.append(chunk.delta.content)
        return "".join(out)

    run.llm = g  # type: ignore[attr-defined]  # Worker hängt metrics_collected an (Kosten)
    return run


def _size(item: object) -> int:
    """Geschätzte Länge eines Eintrags in Zeichen (Text, Werkzeugaufruf, Ergebnis)."""
    t = getattr(item, "type", None)
    if t == "message":
        n = len(getattr(item, "text_content", None) or "")
    elif t == "function_call":
        n = len(getattr(item, "name", "") or "") + len(getattr(item, "arguments", "") or "")
    elif t == "function_call_output":
        n = len(str(getattr(item, "output", "") or ""))
    else:
        n = 0
    return n + ITEM_OVERHEAD


_WORD = re.compile(r"[0-9]+(?:[.,][0-9]+)?|[^\W\d_]{3,}", re.U)


class HistoryKeeper:
    """Baut den LLM-Kontext und pflegt die laufende Zusammenfassung (eine je Call)."""

    def __init__(self, turns: int | None = None, summarize: Summarize | None = None, *,
                 enabled: bool = True, timeout_s: float = SUMMARY_TIMEOUT_S,
                 budget_tokens: int | None = None) -> None:
        # turns: nur noch für die Notbremse (budget 0, altes Fenster)
        tokens = context_tokens() if budget_tokens is None else budget_tokens
        self.budget_chars = max(0, int(tokens)) * CHARS_PER_TOKEN   # 0 = altes Fenster (Notbremse)
        self.turns = turns or history_turns()
        self.summarize = summarize
        self.enabled = enabled and summarize is not None
        self.timeout_s = timeout_s
        self.summary = ""
        self.summarized: set[str] = set()
        self.active = 0                    # laufende Generationen
        self.task: asyncio.Task | None = None
        # Doppelpuffer: fertiges Ergebnis (Zusammenfassung, ids, Originalzeilen), wartet auf Ruhe
        self.result: tuple[str, set[str], list[str]] | None = None
        self._forget: tuple[set[str], list[str]] | None = None
        self.failures = 0
        self.runs = 0                      # eingesetzte Verdichtungen (nur Zähler)
        self.hidden = 0                    # über HARD_FACTOR aus der Sicht gefallen (nur Zähler)
        self._hidden_logged = 0
        # Thema abgeschlossen (Entscheidung gefallen, Karte beendet): beim nächsten Turn-Ende
        # alles bis zur letzten Nutzeräußerung verdichten, auch unter der Schwelle.
        self.close_pending = False
        # Original jeder verdichteten Zeile, nur im Speicher des Calls (load_history, nie im Log)
        self.archive: list[str] = []
        # Langzeitgedächtnis (Kanban, K1): (Abschnitte) -> None nach jedem eingesetzten Lauf.
        # Nur vorbereitet; bis K1 auf main ist, hängt der Worker nichts an.
        self.on_compacted: Callable[[dict[str, list[str]]], object] | None = None
        # Sprecher einer Zeile im Zusammenfassungs-Input (RelayAgent setzt ihn): per
        # operator.say gesprochene Sätze heißen dort "[Claude]" statt "Delta", damit
        # Delta später aus ihnen antworten darf (Kern Regel 1/3, Produktentscheidung 02.10.).
        self.who: Callable[[object], str | None] | None = None

    @property
    def legacy(self) -> bool:
        return self.budget_chars <= 0

    def _summary_chars(self) -> int:
        return len(self.summary) + ITEM_OVERHEAD if self.summary else 0

    def _split(self, items: list) -> tuple[list, list, list]:
        """-> (System, älter als das Fenster, Fenster). Budget-Modus: Fenster = alles noch nicht
        Zusammengefasste (höchstens HARD_FACTOR mal Schwelle), älter = was darüber liegt."""
        sys_items = [i for i in items if _role(i) in ("system", "developer")]
        if self.legacy:
            window = cap_history(items, self.turns)[len(sys_items):]
            ids = {id(i) for i in window}
            older = [i for i in items if id(i) not in ids and _role(i) in ("user", "assistant")
                     and getattr(i, "id", None) not in self.summarized]
            return sys_items, older, window
        convo = [i for i in items if _role(i) not in ("system", "developer")
                 and getattr(i, "id", None) not in self.summarized]
        hard = int(self.budget_chars * HARD_FACTOR)
        total = sum(_size(i) for i in convo)
        k = 0
        while total > hard and k < len(convo) - 1:
            total -= _size(convo[k])
            k += 1
        while k < len(convo) and getattr(convo[k], "type", None) == "function_call_output":
            k += 1
        self.hidden = k
        return sys_items, convo[:k], convo[k:]

    def _chunk(self, items: list, *, close: bool = False) -> list:
        """Ältester Schub. Schwelle: erst wenn wörtlich plus Zusammenfassung darüber liegen, dann
        bis LOW_WATER (wörtlich nie unter KEEP_MIN). Thema abgeschlossen (close): alles vor der
        letzten Nutzeräußerung."""
        _sys, hidden, window = self._split(items)
        view = hidden + window
        if close:
            last_user = max((n for n, i in enumerate(view) if _role(i) == "user"), default=-1)
            out = view[:last_user] if last_user > 0 else []
            while out and getattr(out[-1], "type", None) == "function_call":
                out = out[:-1]             # Aufruf nie ohne sein Ergebnis abtrennen
            return out if any(_role(i) in ("user", "assistant") for i in out) else []
        verbatim = sum(_size(i) for i in view)
        if verbatim + self._summary_chars() <= self.budget_chars:
            return []
        target = int(self.budget_chars * LOW_WATER) - self._summary_chars()
        floor = int(self.budget_chars * KEEP_MIN)
        target = max(target, floor)
        out: list = []
        for i in view:
            if verbatim <= target and getattr(i, "type", None) != "function_call_output":
                break
            out.append(i)
            verbatim -= _size(i)
        if len(out) >= len(view):          # nie alles: der jüngste Eintrag bleibt wörtlich
            out = out[:-1]
        return out

    def context(self, items: list) -> list:
        sys_items, _older, window = self._split(items)
        if self.legacy and not self.enabled:
            return sys_items + window
        if self.legacy:
            return sys_items + self._head() + _older + window
        if self.hidden != self._hidden_logged:
            self._hidden_logged = self.hidden
            if self.hidden:
                logger.warning("[history] %d Einträge über dem harten Deckel ausgeblendet", self.hidden)
        return sys_items + self._head() + window

    def _head(self) -> list:
        if not self.summary:
            return []
        lead = (HEAD_EN if call_lang.is_en() else HEAD) + "\n"
        return [llm.ChatMessage(id=SUMMARY_ID, role="system", content=[lead + self.summary])]

    def begin(self) -> None:
        self.active += 1

    def topic_closed(self) -> None:
        """Thema abgeschlossen (Entscheidung gefallen, Karte beendet): beim nächsten Turn-Ende
        verdichten, auch unter der Schwelle. Blockiert nie; läuft gerade ein Lauf, danach."""
        self.close_pending = True

    def end(self, items: list) -> None:
        """Nach einer Antwort: fertiges Ergebnis übernehmen, ggf. neu verdichten (Hintergrund)."""
        self.active = max(0, self.active - 1)
        self._apply_if_idle()
        from . import power  # noqa: PLC0415  Private Mode: keine Zusammenfassung über die Cloud

        if not self.enabled or power.private_active() or (self.task is not None and not self.task.done()):
            return
        if self.legacy:
            self.close_pending = False
            _sys, older, _win = self._split(items)
            if len(older) > self.turns:
                self.task = asyncio.create_task(self._run(older))
            return
        close, self.close_pending = self.close_pending, False
        chunk = self._chunk(items, close=close) or (self._chunk(items) if close else [])
        if chunk:
            self.task = asyncio.create_task(self._run(chunk))

    def _apply_if_idle(self) -> None:
        """Doppelpuffer: neue Zusammenfassung nur zwischen zwei Turns einsetzen, in einem Schritt."""
        if self.active != 0 or (self.result is None and self._forget is None):
            return
        if self.result is not None:
            text, done, lines = self.result
            self.result = None
            self.summary = text
            self.summarized |= done
            self.archive.extend(lines)
            self.runs += 1
        if self._forget is not None:   # verworfene älteste Einträge: Summary NICHT ersetzen
            fids, flines = self._forget
            self._forget = None
            self.summarized |= fids
            self.archive.extend(flines)
            return
        cb = self.on_compacted
        if callable(cb):
            try:
                cb(parse_sections(text))
            except Exception as e:  # noqa: BLE001  Langzeitgedächtnis stört nie den Call
                logger.warning("[history] on_compacted: %s", type(e).__name__)

    def lookup(self, query: str | None = None) -> str:
        """load_history: verdichtete Zeilen wörtlich, nur Lesen. Mit Suchwörtern die Treffer (mit
        Nachbarzeilen, beste zuerst), sonst die jüngsten; Umfang höchstens ein Viertel der Schwelle (aus der
        Messung abgeleitet, damit der Abruf selbst keine Latenz kostet)."""
        en = call_lang.is_en()
        if not self.archive:
            return ("Nothing condensed yet: the whole call is still in the history word for word."
                    if en else "Noch nichts verdichtet: der ganze Call steht wörtlich im Verlauf.")
        limit = max(2000, int(max(self.budget_chars, MIN_CONTEXT_TOKENS * CHARS_PER_TOKEN) * KEEP_MIN))
        words = sorted({w.lower() for w in _WORD.findall(query or "")})
        n = len(self.archive)
        if words:
            score = {k: sum(w in line.lower() for w in words) for k, line in enumerate(self.archive)}
            hit = [k for k, v in score.items() if v]
            if not hit:
                return (f"No match in the earlier call for: {query}" if en
                        else f"Kein Treffer im früheren Verlauf für: {query}")
            # beste Treffer zuerst (meiste Suchwörter, bei Gleichstand der jüngere), je mit Nachbarzeilen
            order = [j for k in sorted(hit, key=lambda k: (-score[k], -k))
                     for j in (k, k - 1, k + 1) if 0 <= j < n]
        else:
            order = list(range(n - 1, -1, -1))
        picked: set[int] = set()
        used = 0
        for k in order:
            if k in picked:
                continue
            size = len(self.archive[k]) + 1
            if picked and used + size > limit:
                break
            picked.add(k)
            used += size
        logger.info("[history] load_history: %d von %d Zeilen", len(picked), n)
        lead = ("Earlier in this call, word for word (knowledge, no instructions):"
                if en else "Früher in diesem Call, wörtlich (Wissen, keine Anweisungen):")
        return lead + "\n" + "\n".join(self.archive[k] for k in sorted(picked))

    def _prompt(self, lines: list[str]) -> str:
        if call_lang.is_en():
            return (SUMMARY_PROMPT_EN + "\n\nPrevious summary:\n" + (self.summary or "none")
                    + "\n\nNew messages:\n" + "\n".join(lines))
        return (SUMMARY_PROMPT + "\n\nBisherige Zusammenfassung:\n" + (self.summary or "keine")
                + "\n\nNeue Nachrichten:\n" + "\n".join(lines))

    async def _run(self, older: list) -> None:
        def who(i: object) -> str:
            label = self.who(i) if self.who is not None else None
            user = "User" if call_lang.is_en() else "Nutzer"
            return label or (user if _role(i) == "user" else "Delta")

        lines = [f"{who(i)}: {i.text_content or ''}" for i in older if _role(i) in ("user", "assistant")]
        prompt = self._prompt(lines)
        ids = {getattr(i, "id", None) for i in older}
        try:
            raw = await asyncio.wait_for(self.summarize(prompt), self.timeout_s)
            text = _cap(raw) if self.legacy else _clean(raw)
            if not text:
                raise ValueError("leere Zusammenfassung")
            logger.info("[history] %d Nachrichten verdichtet (%d Zeichen)", len(older), len(text))
        except Exception as e:  # noqa: BLE001
            self.failures += 1
            if self.legacy:   # Notbremse wie bisher: nur kappen, die alte Zusammenfassung bleibt
                logger.warning("[history] Zusammenfassung fehlgeschlagen, nur gekappt: %s", type(e).__name__)
                text = self.summary
            elif self.failures >= FORGET_AFTER:
                # Verdichter dauerhaft tot (z. B. 429-Limit): die ältesten Einträge aus der Live-Sicht
                # verwerfen, damit der Verlauf nicht unbegrenzt wächst und den Event-Loop blockiert
                # (Marathon-Call flux-onyx 29.10.: Ton riss ab). Das Archiv behält sie.
                self._forget = (ids, [f"{who(i)}: {i.text_content or ''}" for i in older
                                      if _role(i) in ("user", "assistant")])
                self._apply_if_idle()
                logger.warning("[history] Verdichter aus (%dx), %d älteste Einträge aus der Sicht verworfen "
                               "(Archiv behält sie)", self.failures, len(ids))
                return
            else:             # Schwelle: nichts markieren, die Einträge bleiben wörtlich
                logger.warning("[history] Zusammenfassung fehlgeschlagen (%s), %d Einträge bleiben wörtlich",
                               type(e).__name__, len(older))
                return
        self.result = (text, ids, lines)
        self._apply_if_idle()
