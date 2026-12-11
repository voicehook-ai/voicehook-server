"""Zustand des Menschen im Call: Mikro aus, Ton aus, weg (Produktentscheidung 19.10.2026 abends, "Silent Mode").

Die Call-Seite meldet ihren Zustand (TOPIC_HUMAN an den Worker), der Worker setzt ihn am LiveKit-
Teilnehmer des Menschen als Attribute ATTR_MIC ("vh.mic_muted"), ATTR_SPEAKER ("vh.speaker_muted")
und ATTR_AWAY ("vh.away"), Werte "1"/"0" (Browser dürfen keine eigenen Attribute setzen). Alle sehen es als
kleine Pill am Chip ("stumm" / "hört nicht zu"); Worker und Bridge lesen es:
  - Ton aus oder weg (silent): Delta und alle operator.say beginnen NICHT zu sprechen. Says bleiben
    in der Queue und stehen sichtbar auf der Merkliste ("Nicht gesagt"); Takt, "noch dran" und
    Erinnerungen schweigen. Alles Sichtbare läuft weiter (Karten, Board, Entscheidungen, Text).
    Beim Zurückkommen: keine Wiederholung, sondern EINE Zusammenfassung, nach Dauer gestaffelt
    (ReturnLog.instruction): kurz weg = ein Satz; lange weg mit viel Neuem = gesprochene
    Zusammenfassung nach Projekt (was erledigt ist, was auf ihn wartet, offene Entscheidungen),
    etwa 30 bis 60 Sekunden, unterbrechbar. Die gesammelten Says gelten danach als verworfen
    (reason muted), ihre Besitzer bekommen operator.revise.
  - nur Mikro aus: Delta darf sprechen, wartet aber auf keine gesprochene Antwort (keine
    Rückfragen per Stimme, keine Takt-Frage).
Für Agenten: `next` trägt human_state {mic_muted, speaker_muted, away}; bei Wechsel kommt ein
Ereignis {type: "human_state", ...}. Mehrere Menschen: silent nur, wenn KEINER zuhört.
  - Delta hört nur zu (Karte XXXXXXXX, Kundentermin 09.12.: Delta antwortete hörbar auf Sätze an die
    Kundin): EIN Mensch allein, der Inhaber (signiert vh.owner=1), setzt ATTR_LISTEN für den ganzen Raum
    (Knopf im Menü oder "Delta, hör nur zu"). Wirkt wie "niemand hört zu" (silent) für alle, nur der
    Inhaber hebt es wieder auf ("Delta, du kannst wieder reden"); Sprechen hebt es NICHT auf. Mitschrift
    und Weitergabe an Agenten als Text laufen weiter. state_of trägt listen_only nur, wenn es gilt.
Reine Logik, keine Inhalte im Log.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from .activity import is_noise_activity

TOPIC_HUMAN = "delta.human"        # Seite -> Worker {mic_muted?, speaker_muted?, away?} (bool)
ATTR_MIC = "vh.mic_muted"
ATTR_SPEAKER = "vh.speaker_muted"
ATTR_AWAY = "vh.away"
ATTR_LISTEN = "vh.listen_only"     # nur am Inhaber gültig (signiertes vh.owner=1), gilt für den ganzen Raum
RETURN_MARK = "[Status-Rückkehr"   # Turn-Instruktion "[Status-Rückkehr N] ..." (N = höchstens Sätze)
SHORT_AWAY_S = 120.0               # bis dahin: ein Satz
LONG_AWAY_S = 600.0                # ab dahin (mit genug Neuem): Zusammenfassung nach Projekt
LONG_ITEMS = 4
ITEMS_MAX = 40


def _on(v: object) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def listen_from_meta(metadata: object) -> bool:
    """"Delta hört nur zu" aus den Raum-Metadaten (Schlüssel vh.listen_only). Raum-Metadaten schreibt nur der
    Server bzw. Worker (Admin-Recht), der Worker nur auf Wunsch des Inhabers; der Zustand übersteht Neuladen
    und Wiederbeitritt (Review #1139 B3)."""
    if not isinstance(metadata, str) or not metadata.strip():
        return False
    try:
        data = json.loads(metadata)
    except ValueError:
        return False
    return isinstance(data, dict) and _on(data.get(ATTR_LISTEN))


def merge_listen_meta(old: object, on: bool) -> str:
    """Raum-Metadaten mit vh.listen_only; andere Schlüssel (vh.lang, vh.solo, vh.ac, ...) bleiben."""
    data: dict = {}
    if isinstance(old, str) and old.strip():
        with contextlib.suppress(ValueError):
            parsed = json.loads(old)
            if isinstance(parsed, dict):
                data = parsed
    if on:
        data[ATTR_LISTEN] = 1
    else:
        data.pop(ATTR_LISTEN, None)
    return json.dumps(data, separators=(",", ":"))


def state_of(humans: Iterable[object], room_metadata: object = None) -> dict:
    """{mic_muted, speaker_muted, away} über alle Menschen: wahr nur, wenn es für ALLE gilt.
    Dazu listen_only=True (nur dann), wenn der Raum "Delta hört nur zu" trägt (Raum-Metadaten)."""
    hs = [dict(getattr(p, "attributes", None) or {}) for p in humans]
    out = {"mic_muted": False, "speaker_muted": False, "away": False}
    if hs:
        out = {"mic_muted": all(_on(a.get(ATTR_MIC)) for a in hs),
               "speaker_muted": all(_on(a.get(ATTR_SPEAKER)) or _on(a.get(ATTR_AWAY)) for a in hs),
               "away": all(_on(a.get(ATTR_AWAY)) for a in hs)}
    if listen_from_meta(room_metadata):
        out["listen_only"] = True
    return out


def silent(state: dict | None) -> bool:
    """Niemand hört zu (Ton aus oder weg) oder Delta hört nur zu: Delta und Agenten sprechen nicht."""
    return bool(state and (state.get("speaker_muted") or state.get("away") or state.get("listen_only")))


# Sprachbefehl des Inhabers, nur mit Anrede an Delta und nur als Aufforderung am Satzanfang (nach der
# Anrede "Delta,"). Fragen schalten nie (Review #1139 B1: "Delta, muss ich nur zuhören?").
_CMD_HEAD = r"^\W*(?:(?:hey|hi|hallo|ok|okay|also|so|und|ja|bitte|please)\W+)?(?:(?:delta|data|delter|dälta|della)\W+)?(?:bitte\s+|please\s+)?"
_LISTEN_ON = re.compile(
    _CMD_HEAD + r"(?:hör\w*\s+(?:jetzt\s+|ab\s+jetzt\s+|ab\s+sofort\s+)?(?:bitte\s+)?nur\s+(?:noch\s+)?zu"
    r"|(?:ab\s+jetzt\s+|ab\s+sofort\s+|jetzt\s+)?nur\s+(?:noch\s+)?zu(?:hören|hoeren)"
    r"|(?:just\s+|only\s+)?listen(?:[-\s]only)?(?:\s+now|\s+from\s+now\s+on)?(?!\s+to\b))\b", re.IGNORECASE)
_LISTEN_OFF = re.compile(
    _CMD_HEAD + r"(?:du\s+)?(?:(?:kannst|darfst)\s+(?:jetzt\s+)?wieder\s+(?:reden|sprechen|antworten)"
    r"|sprich\s+wieder|(?:you\s+)?(?:can|may)\s+(?:talk|speak|answer)\s+again|(?:talk|speak)\s+again)\b",
    re.IGNORECASE)
_QUESTION = re.compile(
    r"\?|^\W*(?:(?:delta|data|delter|dälta|della)\W+)?(?:wann|wie|was|warum|wieso|weshalb|wer|wo|ob|muss|müssen|soll|"
    r"sollen|darf|dürfen|kann\s+ich|können\s+wir|when|how|what|why|who|where|should|must|do|does|can\s+i|can\s+we)\b",
    re.IGNORECASE)

# Sprachbefehl hat Vorrang (Review #1139): nennt der Satz eine Sprache ("Delta, sprich wieder Deutsch",
# "sprich Englisch und hör nur zu"), schaltet er "nur zuhören" nie; es wechselt höchstens die Sprache.
_LANG_WORD = re.compile(r"\b(?:deutsch|german|englisch|english)\b", re.IGNORECASE)
_LISTEN_CLAUSE = re.compile(
    r"\s*(?:,\s*)?(?:\b(?:und|and)\s+)?(?:\bhör\w*\s+(?:jetzt\s+)?(?:bitte\s+)?nur\s+(?:noch\s+)?zu\b"
    r"|\bnur\s+(?:noch\s+)?zu(?:hören|hoeren)\b|\b(?:just\s+|only\s+)?listen(?:[-\s]only)?\b)", re.IGNORECASE)


def strip_listen(text: str | None) -> str:
    """Satz ohne "(und) hör nur zu"-Teil, für den Sprachbefehl ("sprich Englisch und hör nur zu" -> Englisch)."""
    return " ".join(_LISTEN_CLAUSE.sub(" ", text or "").split())


def listen_intent(text: str | None) -> str | None:
    """"on" ("Delta, hör nur zu"), "off" ("Delta, du kannst wieder reden") oder None. Nur mit Anrede an
    Delta, nur am Satzanfang, nie bei einer Frage; ob der Sprecher der Inhaber ist, prüft der Worker."""
    from .addressing import addressed  # noqa: PLC0415

    t = (text or "").strip()
    if not t or not addressed(t)["delta"] or _QUESTION.search(t) or _LANG_WORD.search(t):
        return None
    if _LISTEN_OFF.search(t):
        return "off"
    if _LISTEN_ON.search(t):
        return "on"
    return None
    if _LISTEN_OFF.search(t):
        return "off"
    if _LISTEN_ON.search(t):
        return "on"
    return None


@dataclass
class _Item:
    kind: str            # say | done | decision
    text: str
    who: str | None
    project: str | None


@dataclass
class ReturnLog:
    """Was während der Stille kam, für die Zusammenfassung beim Zurückkommen."""

    clock: Callable[[], float]
    since: float | None = None
    items: list[_Item] = field(default_factory=list)
    told: set = field(default_factory=set)       # schon zusammengefasst (kind, text), je Call
    carry: list[_Item] = field(default_factory=list)   # zurückgegeben, aber noch nicht gesprochen
    dropped: set = field(default_factory=set)    # wegen "muted" verworfene say-Texte (normalisiert)

    @staticmethod
    def norm(text: str | None) -> str:
        return " ".join((text or "").split())[:300]

    def mark_dropped(self, text: str | None) -> None:
        if self.norm(text):
            self.dropped.add(self.norm(text))

    def already(self, text: str | None) -> bool:
        """Gleicher Inhalt schon verworfen (muted) oder zusammengefasst: nicht nochmal."""
        t = self.norm(text)
        return bool(t) and (t in self.dropped or ("say", t) in self.told)

    def start(self) -> None:
        if self.since is None:
            self.since, self.items = self.clock(), list(self.carry)

    @property
    def active(self) -> bool:
        return self.since is not None

    def note(self, kind: str, text: str | None, who: str | None = None, project: str | None = None) -> None:
        t = " ".join((text or "").split())
        if self.since is None or not t:
            return
        if kind != "say" and is_noise_activity(t):   # Produktentscheidung 26.10.: Mithören/Warten/Board-Pflege nie nachtragen
            return
        if (kind, t[:300]) in self.told or any(i.kind == kind and i.text == t[:300] for i in self.items):
            return
        self.items.append(_Item(kind, t[:300], who, project))
        del self.items[:-ITEMS_MAX]

    def end(self) -> tuple[float, list[_Item]]:
        """-> (Dauer der Stille, Punkte); danach nicht mehr aktiv."""
        if self.since is None:
            return 0.0, []
        d, items = max(0.0, self.clock() - self.since), [i for i in self.items if (i.kind, i.text) not in self.told]
        self.since, self.items = None, []
        self.carry = list(items)
        return d, items

    def mark_told(self, items: list[_Item]) -> None:
        """Zusammenfassung wurde angestoßen: diese Punkte nie wieder zusammenfassen."""
        self.told.update((i.kind, i.text) for i in items)
        self.carry = []


def sentences_for(away_s: float, n_items: int) -> int:
    """Wie viele Sätze die Rückkehr-Zusammenfassung haben darf (gestaffelt nach Abwesenheit)."""
    if n_items <= 0:
        return 0
    if away_s < SHORT_AWAY_S or n_items <= 1:
        return 1
    if away_s < LONG_AWAY_S or n_items < LONG_ITEMS:
        return 2
    return 8   # ~30 bis 60 Sekunden


def instruction(away_s: float, items: list[_Item], *, en: bool, open_decisions: int = 0) -> str | None:
    """Turn-Instruktion für Deltas Zusammenfassung beim Zurückkommen; None ohne Neues."""
    from .projects import label as project_label  # noqa: PLC0415

    n = sentences_for(away_s, len(items) + (1 if open_decisions else 0))
    if n == 0:
        return None
    kinds_de = {"say": "gesagt", "done": "erledigt", "decision": "neue Entscheidung an den Nutzer"}
    kinds_en = {"say": "said", "done": "done", "decision": "new decision for the user"}
    kinds = kinds_en if en else kinds_de

    def one(i: _Item) -> str:
        proj = f"[{project_label(i.project, en)}] " if i.project and n > 2 else ""
        who = f"{i.who}, " if i.who else ""
        return f"{proj}{who}{kinds.get(i.kind, i.kind)}: \"{i.text}\""

    parts = "; ".join(one(i) for i in items)
    mins = max(1, int(round(away_s / 60)))
    dec = ((f" Open decisions waiting for the user: {open_decisions}." if en else
            f" Offene Entscheidungen, die auf ihn warten: {open_decisions}.") if open_decisions else "")
    mark = f"{RETURN_MARK} {n}]"
    if en:
        size = ("exactly one short sentence" if n == 1 else "at most two short sentences" if n == 2 else
                "a proper spoken summary of about 30 to 60 seconds, grouped by project: what got done, "
                "what is waiting for them, open decisions")
        return (f"{mark} The user is listening again after about {mins} minutes with the sound off. "
                f"Tell them now, in their language, {size} about what came in meanwhile; never replay it "
                f"word for word, summarize in their terms, no internal developer steps, no tool names, no "
                f"times. The only basis is this: {parts}.{dec}")
    size = ("genau einen kurzen Satz" if n == 1 else "höchstens zwei kurze Sätze" if n == 2 else
            "eine richtige gesprochene Zusammenfassung von etwa 30 bis 60 Sekunden, nach Projekt "
            "gegliedert: was erledigt ist, was auf ihn wartet, offene Entscheidungen")
    return (f"{mark} Der Nutzer hört nach etwa {mins} Minuten mit Ton aus wieder zu. Sag ihm jetzt in "
            f"seiner Sprache {size} dazu, was inzwischen kam; nie Wort für Wort wiederholen, in seinen "
            f"Worten zusammenfassen, keine internen Entwicklerschritte, keine Tool-Namen, keine "
            f"Uhrzeiten. Grundlage ist nur das hier: {parts}.{dec}")


def return_sentences(text: object) -> int | None:
    """Satzgrenze einer Rückkehr-Instruktion ("[Status-Rückkehr 8] ..."), sonst None."""
    if not isinstance(text, str) or not text.startswith(RETURN_MARK):
        return None
    try:
        return max(1, int(text[len(RETURN_MARK):].split("]", 1)[0].strip()))
    except ValueError:
        return 1
