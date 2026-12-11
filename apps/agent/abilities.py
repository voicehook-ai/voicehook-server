"""Fähigkeiten der Teilnehmer ab der ersten Erwähnung merken (Live-Call bold-pulse-onyx-YD5F, 27.10.2026).

Delta sagte, es gebe keinen Zugriff auf den Browser, obwohl der Router (Operator-Agent, Claude in
Chrome) Inhabers Chrome im selben Call mehrfach steuerte (RunPod, Zapmail, Lemlist geöffnet). Die
Erwähnung stand früh im Verlauf und war nach der Zusammenfassung weg. Hier steht sie als fester
Eintrag bis Call-Ende. Code entscheidet (kein Modellurteil), Delta wird nicht eingeschränkt:

  * Quellen: Texte der Agenten und Helfer (operator.say, operator.activity, Board doing/done,
    Erledigt-Karten). Die Tabelle PATTERNS erkennt deterministisch Browser/Chrome, SSH, Code/Deploy,
    Anrufe. Explizit: `abilities` (Liste kurzer Sätze) im Status eines Agenten (note_explicit).
  * Eintrag = (Teilnehmer-Label, Art, Text, erste Erwähnung). Einmal erkannt = bleibt bis Call-Ende,
    unabhängig von Verlauf und Zusammenfassung. Ein Label ist der Chip-Name des Agenten, nie ein
    Menschenname.
  * Persistenz: callstate (Teil PART), damit Worker-Neustart und Slotwechsel sie nicht verlieren.
  * Log nur Metadaten (Anzahl, Art), nie Text.
  * claimcheck nutzt `match(sentence)`: eine Zugriffsabsage zu einem gemerkten Thema wird durch die
    Fähigkeit mit Quelle ersetzt.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("voicehook.abilities")

PART = "abilities"
MAX_ENTRIES = 40
TEXT_MAX = 120
_I = re.IGNORECASE

_BROWSER_TARGET = r"(?:chrome|browser|tabs?|claude\s+in\s+chrome)"
_BROWSER_VERB = (r"(?:öffne\w*|oeffne\w*|geöffnet|geoeffnet|open\w*|navigier\w*|navigat\w*|klick\w*|click\w*|"
                 r"scroll\w*|screenshot\w*|steuer\w*|control\w*|besuch\w*|visit\w*|"
                 r"eingeloggt|logged\s+in|ausgefüllt|filled|fülle\w*)")

# (Art, Muster, Text de, Text en, Sprechsatz de, Sprechsatz en). {host} aus der ersten Gruppe, falls da.
PATTERNS: tuple[tuple[str, re.Pattern[str], str, str, str, str], ...] = (
    ("browser",
     re.compile(r"\bclaude\s+in\s+chrome\b|^(?=.*\b" + _BROWSER_VERB + r")(?=.*\b" + _BROWSER_TARGET + r"\b)", _I),
     "steuert den Browser (Chrome) des Nutzers", "controls the user's browser (Chrome)",
     "er steuert deinen Browser (Chrome)", "it controls your browser (Chrome)"),
    ("ssh",
     re.compile(r"\bssh\b[^.!?\n]{0,30}?\b(?:auf|zu|to|on|into|nach)\s+(?:der\s+|dem\s+|die\s+|the\s+)?"
                r"([\w.-]{2,30})|\b(?:auf|on)\s+(?:der|the)\s+(box)\b|\bssh\b", _I),
     "hat SSH auf {host}", "has SSH on {host}", "er hat SSH auf {host}", "it has SSH on {host}"),
    ("code",
     re.compile(r"\b(?:pull\s*request|merge[ds]?|gemergt|gemerged|deploy\w*|gepusht|pushed|commit\w*|"
                r"gecommittet|pr\s*#?\d+)\b", _I),
     "baut und deployt Code", "builds and deploys code", "er baut und deployt Code", "it builds and deploys code"),
    ("clipboard",
     re.compile(r"\b(?:zwischenablage|clipboard)\b", _I),
     "liest und schreibt die Zwischenablage", "reads and writes the clipboard",
     "er liest und schreibt die Zwischenablage", "it reads and writes the clipboard"),
    ("phone",
     re.compile(r"\bcall_me\b|\bnotify_me\b|\bruft\s+(?:dich|euch|inhaber)\s+an\b|\bruf\w*\s+(?:dich\s+)?an\b|"
                r"\bsms\b|\bangerufen\b|\bcalled\s+you\b|\btexted\b", _I),
     "kann anrufen und SMS schicken", "can call and text", "er kann anrufen und SMS schicken",
     "it can call and text"),
)
_HOST_SKIP = {"und", "and", "mit", "with", "der", "die", "das", "the", "dem", "den", "box"}

# Themenwörter eines Satzes -> Art (für claimcheck.match)
TOPICS: dict[str, re.Pattern[str]] = {
    "browser": re.compile(r"\b(?:browser|chrome|tabs?|webseiten?|websites?|extension|erweiterung)\b", _I),
    "ssh": re.compile(r"\b(?:ssh|server|box|devbox|rechner|maschine|terminal|shell)\b", _I),
    "code": re.compile(r"\b(?:code|git|github|deploy\w*|merge\w*|pull\s*request|repo\w*|commit\w*)\b", _I),
    "clipboard": re.compile(r"\b(?:zwischenablage|clipboard|kopier\w*|copy|paste)\b", _I),
    "phone": re.compile(r"\b(?:anruf\w*|anrufen|telefon\w*|sms|call|phone)\b", _I),
}


SELF_DE = (" Delta (du selbst) spricht, hört, liest Board, Karten und Aktivität, stellt und beantwortet "
           "Entscheidungskarten und ruft Agenten per Werkzeug. Delta hat KEINEN Browser, KEINE Zwischenablage, "
           "keine Dateien, keinen Code, kein Internet.")
SELF_EN = (" Delta (you) speaks, listens, reads board, cards and activity, asks and answers decision cards and "
           "calls agents by tool. Delta has NO browser, NO clipboard, no files, no code, no internet.")


def clean(text: object) -> str:
    return " ".join(str(text or "").split())[:TEXT_MAX]


class AbilityLog:
    """Gemerkte Fähigkeiten der Agenten und Helfer eines Calls (Worker, eine Instanz je Call)."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._items: dict[tuple[str, str], dict[str, Any]] = {}
        self.on_new: Callable[[], Any] | None = None       # Kontext neu (still)
        self.on_persist: Callable[[Callable[[], Any]], Any] | None = None   # Worker: callstate.Saver.put
        # Konto-Speicher (account_abilities.py): bekommt die im Call NEU erkannten/bestätigten Einträge
        self.on_account: Callable[[list[dict[str, Any]]], Any] | None = None
        self._touched: list[dict[str, Any]] = []

    # ---- Erkennen ---------------------------------------------------- #
    def note(self, who: str | None, text: object) -> int:
        """Text eines Agenten/Helfers prüfen -> Anzahl NEU gemerkter Fähigkeiten."""
        t = " ".join(str(text or "").split())
        w = (who or "").strip()
        if not t or not w:
            return 0
        added = 0
        for kind, pat, de, en, say_de, say_en in PATTERNS:
            m = pat.search(t)
            if not m:
                continue
            host = ""
            if kind == "ssh":
                host = next((g for g in m.groups() if g and g.casefold() not in _HOST_SKIP - {"box"}), "")
                host = host or "?"
            key = kind + (":" + host.casefold() if host else "")
            h_de, h_en = ("einer Box", "a box") if host == "?" else (host, host)
            if self._add(w, key, kind, de.replace("{host}", h_de), en.replace("{host}", h_en),
                         say_de.replace("{host}", h_de), say_en.replace("{host}", h_en), "detected"):
                added += 1
        if added:
            self._changed(added)
        return added

    def note_explicit(self, who: str | None, abilities: object) -> int:
        """Explizit gemeldete Sätze (Status-Meta `abilities`, Liste kurzer Sätze)."""
        w = (who or "").strip()
        if not w or not isinstance(abilities, list):
            return 0
        added = 0
        for a in abilities[:10]:
            s = clean(a)
            if s and self._add(w, "x:" + s.casefold()[:60], "explicit", s, s, s, s, "declared"):
                added += 1
        if added:
            self._changed(added)
        return added

    def _add(self, who: str, key: str, kind: str, de: str, en: str, say_de: str, say_en: str,
             source: str = "detected") -> bool:
        k = (who, key)
        cur = self._items.get(k)
        if cur is not None:
            if not cur.get("known"):
                return False
            # aus früheren Calls bekannt, im Call erneut erwähnt = bestätigt (Konto: last_seen neu)
            cur.update(known=False, last_seen="", source=source, at=round(float(self._clock()), 1))
            self._touched.append(cur)
            return True
        if len(self._items) >= MAX_ENTRIES:
            return False
        self._items[k] = {"who": who, "key": key, "kind": kind, "de": de, "en": en,
                          "say_de": say_de, "say_en": say_en, "at": round(float(self._clock()), 1),
                          "source": source, "known": False, "last_seen": ""}
        self._touched.append(self._items[k])
        return True

    def _changed(self, added: int) -> None:
        logger.info("[abilities] neu=%d gesamt=%d", added, len(self._items))
        touched, self._touched = self._touched, []
        if touched and callable(self.on_account):
            try:
                self.on_account([dict(e) for e in touched])
            except Exception as e:  # noqa: BLE001  Konto-Speicher stört nie den Call
                logger.warning("[abilities] on_account: %s", type(e).__name__)
        if callable(self.on_persist):
            try:
                self.on_persist(self.to_dict)
            except Exception as e:  # noqa: BLE001  Persistenz stört nie den Call
                logger.warning("[abilities] persist: %s", type(e).__name__)
        if callable(self.on_new):
            try:
                self.on_new()
            except Exception as e:  # noqa: BLE001
                logger.warning("[abilities] on_new: %s", type(e).__name__)

    # ---- Abfragen ----------------------------------------------------- #
    def __len__(self) -> int:
        return len(self._items)

    def entries(self) -> list[dict[str, Any]]:
        return sorted(self._items.values(), key=lambda e: e["at"])

    def match(self, sentence: str) -> dict[str, Any] | None:
        """Neueste gemerkte Fähigkeit, die thematisch zum Satz passt (Browser, SSH, Code, Anrufe)."""
        kinds = {k for k, p in TOPICS.items() if p.search(sentence)}
        if not kinds:
            return None
        hits = [e for e in self.entries() if e["kind"] in kinds]
        return hits[-1] if hits else None

    def names_in(self, sentence: str) -> bool:
        """Nennt der Satz einen Fähigkeitsträger (Label oder dessen erstes Wort)?"""
        low = sentence.casefold()
        for w in self.names():
            first = re.split(r"[\s·\-_]+", w.strip())[0]
            if w in low or (len(first) >= 4 and first in low):
                return True
        return False

    def names(self) -> set[str]:
        return {e["who"].casefold() for e in self._items.values()}

    # ---- Konto: bekannt aus früheren Calls ----------------------------- #
    def preload(self, rows: list[dict[str, Any]]) -> int:
        """Einträge des Kontos (account_abilities.load) als "bekannt aus früheren Calls" vorladen.
        Schon im Call erkannte Einträge bleiben unberührt. Meldet nichts ans Konto zurück."""
        n = 0
        for r in rows:
            who, key = clean(r.get("who")), str(r.get("key") or "")
            if not who or not key or (who, key) in self._items or len(self._items) >= MAX_ENTRIES:
                continue
            kind = key.split(":", 1)[0]
            de = en = say_de = say_en = clean(r.get("ability"))
            if kind != "x":   # Mustertabelle: Texte in beiden Sprachen
                tpl = next((p for p in PATTERNS if p[0] == kind), None)
                if tpl is not None:
                    host = key.split(":", 1)[1] if ":" in key else ""
                    h = host or "einer Box"
                    de, en = tpl[2].replace("{host}", h), tpl[3].replace("{host}", host or "a box")
                    say_de, say_en = tpl[4].replace("{host}", h), tpl[5].replace("{host}", host or "a box")
            self._items[(who, key)] = {"who": who, "key": key, "kind": kind if kind != "x" else "explicit",
                                       "de": de, "en": en, "say_de": say_de, "say_en": say_en,
                                       "at": round(float(self._clock()), 1) - 1.0,
                                       "source": str(r.get("source") or "detected"), "known": True,
                                       "last_seen": str(r.get("last_seen") or "")}
            n += 1
        return n

    # ---- Persistenz (callstate.py) ------------------------------------ #
    def to_dict(self) -> dict:
        return {"items": self.entries()}

    def restore(self, data: Any) -> int:
        if not isinstance(data, dict):
            return 0
        n = 0
        for d in data.get("items") or []:
            if not isinstance(d, dict):
                continue
            try:
                who, key = str(d["who"]), str(d["key"])
                row = {"who": who, "key": key, "kind": str(d.get("kind") or ""),
                       "de": clean(d.get("de")), "en": clean(d.get("en")),
                       "say_de": clean(d.get("say_de")), "say_en": clean(d.get("say_en")),
                       "at": float(d.get("at") or 0.0), "source": str(d.get("source") or "detected"),
                       "known": bool(d.get("known")), "last_seen": str(d.get("last_seen") or "")}
            except (KeyError, TypeError, ValueError):
                continue
            cur = self._items.get((who, key))
            if row["de"] and cur is not None and cur.get("known") and not row["known"]:
                self._items[(who, key)] = row   # im Call bestätigt (gesicherter Stand) schlägt "bekannt"
                n += 1
            elif row["de"] and cur is None and len(self._items) < MAX_ENTRIES:
                self._items[(who, key)] = row
                n += 1
        return n

    # ---- Text für Delta ------------------------------------------------ #
    def block(self, *, en: bool, solo: bool = False) -> str:
        """Fester Block fürs Prompt; leer ohne Einträge. Delta selbst steht immer drin."""
        del solo   # gleicher Text Solo und Normal: Delta selbst spricht und hört
        items = self.entries()
        if not items:
            return ""
        by: dict[str, list[str]] = {}
        old: dict[str, list[str]] = {}
        for e in items:
            if e.get("known"):
                old.setdefault(e["who"], []).append(f"{e['en' if en else 'de']} ({_date(e, en=en)})")
            else:
                by.setdefault(e["who"], []).append(e["en" if en else "de"])
        listed = " ".join(f"{w}: " + ", ".join(v) + "." for w, v in by.items())
        known = " ".join(f"{w}: " + ", ".join(v) + "." for w, v in old.items())
        if known:
            if en:
                known = (" Known from earlier calls (not yet confirmed in this call, last seen in brackets; "
                         "say \"as far as I know from earlier calls\"): " + known)
            else:
                known = (" Bekannt aus früheren Calls (in diesem Call noch nicht bestätigt, zuletzt in Klammern; "
                         "sag \"soweit ich aus früheren Calls weiß\"): " + known)
            if not listed:
                tail = (" Answer questions about access from this block with the source and the date."
                        if en else " Fragen nach Zugriff beantwortest du aus diesem Block mit Quelle und Datum.")
                return known + (SELF_EN if en else SELF_DE) + tail
        if en:
            return (" Abilities in the call (remembered from the first mention, valid until the call ends, "
                    "also when the conversation summary no longer has them): " + listed + known
                    + SELF_EN + " Questions about access or abilities you answer from this block with the "
                    "source (\"The router controls your browser\"); about yourself you say only what you can do; "
                    "never \"nobody has access\". Name participants exactly as in the participant list, never "
                    "invent vendor or model names.")
        return (" Fähigkeiten im Call (gemerkt ab erster Erwähnung, gilt bis Call-Ende, auch wenn die "
                "Zusammenfassung sie nicht mehr trägt): " + listed + known
                + SELF_DE + " Fragen nach Zugriff oder Fähigkeit beantwortest du aus diesem Block mit Quelle "
                "(\"Der Router steuert deinen Browser\"); über dich selbst sagst du nur, was du kannst; nie "
                "\"niemand hat Zugriff\". Teilnehmer nennst du nur exakt so, wie sie in der Teilnehmerliste "
                "stehen, nie Hersteller- oder Modellnamen dazuerfinden.")

    def sentence(self, entry: dict[str, Any], *, en: bool) -> str:
        """Ersatzsatz mit Quelle für eine Zugriffsabsage."""
        who = entry["who"]
        if entry.get("known"):
            d = _date(entry, en=en)
            return (f"As far as I know from earlier calls ({d}), {who}: {entry['say_en']}." if en
                    else f"Soweit ich aus früheren Calls weiß ({d}), {who}: {entry['say_de']}.")
        if en:
            return f"According to {who}: {entry['say_en']}."
        return f"Laut {who}: {entry['say_de']}."


def _date(entry: dict[str, Any], *, en: bool) -> str:
    """Datum "zuletzt" eines bekannten Eintrags (aus last_seen, ISO UTC)."""
    day = str(entry.get("last_seen") or "")[:10]
    if len(day) != 10:
        return "?"
    return day if en else f"{day[8:10]}.{day[5:7]}.{day[:4]}"
