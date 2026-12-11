"""Update zu einem Thema bzw. Helfer: Delta antwortet selbst aus dem Board (Live-Bug 21.10.2026,
Raum vivid-ivory-spark-JSZ3, 11:35 bis 11:37 UTC).

Inhaber: "Delta, du sollst mir Update geben zur Produkt, hab ich jetzt schon dreimal gesagt.
Direkt weitergeben auch an die Voicehook Session." Dreimal: address by=context (an den Router),
"[ack] kein Auftrag", "[delta-gate] Operator aktiv": Delta schwieg. Die Bitte um ein Update zu
einem Thema war weder Stand-Frage (board.is_status_question) noch Board-Frage (boardread).

Code entscheidet, kein Modellurteil:
  update_topic   "Update zur Produkt", "was macht Steuern", "Stand bei Lager-Box",
                 "gib mir ein Update zu X" -> Thema ("Produkt"); echte Aufträge nie.
  forward_target "direkt weitergeben an die Voicehook Session" -> "Voicehook".
  find           Boards (Agent bzw. Helfer), deren Label ODER doing/open/done/context das Thema
                 enthält; tolerant (Groß/Klein, Leerzeichen/Bindestrich, Umlaute, STT-Varianten).
  answer         fester Satz mit Altershinweis aus den Treffern; ohne Treffer ehrliche Absage.
Logs nur Metadaten, nie Inhalte.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .conversation import _ACTION

FUZZY = 0.84          # Ähnlichkeit je Fenster (STT: "Sails Engine", "Salesengin")
TOPIC_MIN = 3         # kürzere Themen (norm) nie unscharf, nur exakt
ITEM_CHARS = 160
OPEN_MAX = 3
DONE_MAX = 2

_W = r"[\w][\w\-.']*"
_ART = r"(?:(?:der|dem|den|die|das|des|the|my|unsere\w*|meine\w*)\s+)?"
_TOPIC = rf"(?P<t>{_W}(?:\s+{_W}){{0,4}})"
_PREP = r"(?P<p>zu[rm]?|von|vom|f(?:ü|ue)r|(?:ü|ue)ber|bei|beim|in\s+sachen|aus|mit|um|on|about|for|of|with|from)"
_NOUN = r"(?:updates?|stand|status|zwischenstand|neuigkeiten|news|fortschritt|progress)"

_ASK = [
    # "Update zur Produkt", "du sollst mir Update geben zur Produkt", "Stand bei Lager-Box"
    re.compile(rf"\b{_NOUN}\s+(?:(?:geben|gibst|bitte|mal|kurz|holen)\s+){{0,2}}{_PREP}\s+{_ART}{_TOPIC}",
               re.IGNORECASE),
    # "wie ist der Stand bei X", "wie steht's mit X", "wie läuft es bei X"
    re.compile(rf"\bwie\s+(?:steht'?s|steht\s+es|l(?:ä|ae)uft'?s|l(?:ä|ae)uft\s+es|sieht'?s|sieht\s+es)"
               rf"\s+(?:(?:denn|gerade|jetzt|so)\s+)?(?:mit|um|bei|aus\s+bei)\s+{_ART}{_TOPIC}", re.IGNORECASE),
    # "was gibt's Neues bei X", "was ist neu bei X"
    re.compile(rf"\bwas\s+(?:gibt'?s|gibt\s+es|ist)\s+(?:(?:denn|so)\s+)?neu(?:es)?\s+{_PREP.replace('?P<p>', '')}\s+{_ART}{_TOPIC}",
               re.IGNORECASE),
    # "was macht Steuern", "was macht die Produkt" (schwach: nur mit Treffer, _WEAK)
    re.compile(rf"\bwas\s+(?:macht|tut|treibt)\s+{_ART}{_TOPIC}", re.IGNORECASE),
    # EN: "what's new with X", "how is X going"
    re.compile(rf"\bwhat(?:'?s|\s+is)\s+new\s+(?:with|on|at)\s+{_ART}{_TOPIC}", re.IGNORECASE),
]

_WEAK = 3   # Index des "was macht X"-Musters

# Füllwörter: beenden das Thema bzw. sind nie selbst eins
_STOP = {
    "hab", "habe", "hast", "ich", "du", "er", "sie", "es", "wir", "ihr", "man", "bitte", "mal", "jetzt",
    "gerade", "grad", "eigentlich", "denn", "doch", "so", "noch", "schon", "da", "dann", "und", "oder",
    "aber", "direkt", "auch", "heute", "kurz", "eben", "sagen", "sag", "geben", "gibst", "gib",
    "weitergeben", "weiter", "is", "are", "please", "now", "right", "and", "the", "a", "an",
    "das", "der", "die", "dem", "den", "dies", "diese", "dieser", "this", "that", "it", "you", "he",
    "she", "they", "we", "mir", "uns", "me", "us", "nichts", "nix", "was", "wie", "wo", "going",
    "läuft", "laeuft", "los", "dazu", "davon", "dabei", "damit", "drin", "dran", "hier", "there",
    "gerne", "gern", "bei", "zu", "zur", "zum", "von", "vom", "für", "fuer", "mit",
}

_FWD = re.compile(
    rf"\b(?:weiter\s*geben|weitergeben|weiterleiten|weiter\s*leiten|weiterreichen|forward|pass\s+(?:it\s+)?on)\s+"
    rf"(?:(?:auch|bitte|direkt|mal|gleich)\s+)*(?:an|zu|to)\s+{_ART}{_TOPIC}"
    rf"|\b(?:an|to)\s+{_ART}(?P<t2>{_W}(?:\s+{_W}){{0,3}})\s+(?:weiter\s*geben|weitergeben|weiterleiten|forward)",
    re.IGNORECASE)
_SESSION = re.compile(r"\s+(?:session|sitzung|helfer|helper|box|agent)\s*$", re.IGNORECASE)


def _trim(raw: str | None) -> str | None:
    words = []
    for w in re.split(r"\s+", (raw or "").strip()):
        w = w.strip(".,;:!?\"'")
        if not w or w.casefold() in _STOP:
            break
        words.append(w)
    t = " ".join(words)
    return t if t and norm(t) and not norm(t).isdigit() else None


def norm(s: str | None) -> str:
    """Vergleichsform: klein, Umlaute ausgeschrieben, nur Buchstaben/Ziffern."""
    t = (s or "").casefold().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return re.sub(r"[\W_]+", "", t)


def _without_forward(text: str) -> str:
    return _FWD.sub(" ", text or "")


def ask(text: str | None) -> tuple[str, bool, str] | None:
    """(Thema, ausdrücklich, Anrede-Phrase wie "zur Produkt"), wenn der Mensch ein Update/Stand/Neuigkeiten zu einem Thema will,
    sonst None. ausdrücklich = mit Update-Wort ("Update zur Produkt"); "was macht X" zählt
    nur, wenn ein Board bzw. Helfer passt (sonst "was macht Sinn"). Ein echter Bau-/Änder-
    Auftrag ("bau das Update für Steuern") ist es nie."""
    t = _without_forward(text or "")
    if not t.strip() or _ACTION.search(t):
        return None
    for i, rx in enumerate(_ASK):
        for m in rx.finditer(t):
            topic = _trim(m.group("t"))
            if topic:
                p = (m.groupdict().get("p") or "").casefold()
                en = p in {"on", "about", "for", "of", "with", "from"}
                lead = ("about" if en else (p if p in {"zur", "zum"} else "zu")) + " " + topic
                return topic, i != _WEAK, lead
    return None


def update_topic(text: str | None) -> str | None:
    """Nur das Thema aus ask()."""
    a = ask(text)
    return a[0] if a else None


def forward_target(text: str | None) -> str | None:
    """"direkt weitergeben an die Voicehook Session" -> "Voicehook" (Name eines Helfers), sonst None."""
    m = _FWD.search(text or "")
    if not m:
        return None
    raw = _SESSION.sub("", (m.group("t") or m.group("t2") or "").strip(" .,!?"))
    raw = re.split(r"[.,;!?]", raw)[0]
    return _trim(_SESSION.sub("", raw))


def _fuzzy_in(needle: str, hay: str) -> bool:
    if not needle or not hay:
        return False
    if needle in hay:
        return True
    n = len(needle)
    if n < TOPIC_MIN + 2 or len(hay) < n - 2:
        return False
    for size in {n - 1, n, n + 1}:
        if size <= 0 or size > len(hay):
            continue
        for i in range(0, len(hay) - size + 1):
            if SequenceMatcher(None, needle, hay[i:i + size]).ratio() >= FUZZY:
                return True
    return False


def name_matches(topic: str | None, name: str | None) -> bool:
    """Thema bzw. Weiterleit-Ziel passt zu einem Namen (Label, Helfer-Session), tolerant."""
    a, b = norm(topic), norm(name)
    if not a or not b:
        return False
    if a == b or (len(a) >= TOPIC_MIN and (a in b or b in a)):
        return True
    return _fuzzy_in(a, b) or (len(b) >= TOPIC_MIN + 2 and _fuzzy_in(b, a))


@dataclass
class Source:
    """Ein Board im Raum: Agent (helper False) bzw. Helfer, mit Label und Empfangszeit."""
    label: str | None
    board: dict | None
    at: float | None = None
    helper: bool = False
    key: str | None = None
    op: str | None = None
    lines: list[str] = field(default_factory=list)


def _texts(b: dict) -> list[str]:
    out = [b.get("doing") or "", *(b.get("open") or []), *(b.get("done") or [])]
    for m in b.get("meta") or []:
        if isinstance(m, dict):
            out += [str(m.get("context") or ""), str(m.get("item") or "")]
            for f in m.get("faq") or []:
                if isinstance(f, dict):
                    out += [str(f.get("q") or ""), str(f.get("a") or "")]
    return [str(x) for x in out if x]


def find(topic: str | None, sources: Iterable[Source]) -> list[Source]:
    """Boards, deren Label ODER Inhalt (doing/open/done/context) das Thema enthält."""
    t = norm(topic)
    if not t:
        return []
    hits = []
    for s in sources:
        b = s.board or {}
        if not b and not s.lines:
            continue
        if name_matches(topic, s.label) or any(_fuzzy_in(t, norm(x)) for x in [*_texts(b), *s.lines]):
            hits.append(s)
    return hits


def _cut(s: str, n: int = ITEM_CHARS) -> str:
    s = " ".join(str(s).split()).rstrip(".")
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _age(sec: float | None, en: bool) -> str:
    if sec is None:
        return "Stand unbekannt" if not en else "age unknown"
    if sec < 60:
        return "just now" if en else "Stand gerade eben"
    m = int(sec // 60)
    if m < 60:
        if en:
            return f"as of {m} minute{'s' if m != 1 else ''} ago"
        return f"Stand von vor {m} Minute{'n' if m != 1 else ''}"
    h = m // 60
    if en:
        return f"as of {h} hour{'s' if h != 1 else ''} ago"
    return f"Stand von vor {h} Stunde{'n' if h != 1 else ''}"


def _who(s: Source, en: bool) -> str:
    if s.helper:
        return (f"helper {s.label}" if en else f"Helfer {s.label}") if s.label else ("a helper" if en else "ein Helfer")
    return s.label or ("your agent" if en else "dein Agent")


def _one(s: Source, now: float, en: bool) -> str:
    b = s.board or {}
    parts = []
    if b.get("doing"):
        parts.append(("is doing: " if en else "macht gerade: ") + _cut(b["doing"]))
    if b.get("open"):
        parts.append(("open: " if en else "offen: ") + ", ".join(_cut(x) for x in b["open"][:OPEN_MAX]))
    if b.get("done"):
        parts.append(("done: " if en else "erledigt: ") + ", ".join(_cut(x) for x in b["done"][:DONE_MAX]))
    if not parts and s.lines:
        parts.append(("last line: " if en else "zuletzt: ") + _cut(s.lines[-1]))
    age = _age(None if s.at is None else max(0.0, now - s.at), en)
    head = _who(s, en)
    head = head[:1].upper() + head[1:]
    return f"{head}, {age}, " + "; ".join(parts) + "."


def _lead(topic: str, lead: str | None, en: bool) -> str:
    if en:
        return f"About {topic}"
    t = lead if lead and not lead.startswith("about") else f"zu {topic}"
    return t[:1].upper() + t[1:]


def answer(topic: str, hits: list[Source], now: float, *, en: bool = False, lead: str | None = None,
           forward_to: str | None = None) -> str:
    """Fester Antwortsatz aus den Treffern (neueste zuerst, höchstens zwei Boards)."""
    hits = sorted(hits, key=lambda s: -(s.at or 0.0))[:2]
    out = _lead(topic, lead, en) + ": " + " ".join(_one(s, now, en) for s in hits)
    if forward_to:
        out += f" The question goes to {forward_to} as well." if en else f" Die Frage geht auch an {forward_to}."
    return out


def no_board(topic: str, forward_to: str | None, *, en: bool = False, lead: str | None = None) -> str:
    """Ehrliche Absage ohne passendes Board; die Frage geht weiter (Router bzw. Helfer)."""
    if en:
        tail = f" The question goes to {forward_to}." if forward_to else " The question goes to your agent."
        return f"I have no status on the board about {topic}.{tail}"
    tail = f" Die Frage geht an {forward_to}." if forward_to else " Die Frage geht an deinen Agenten."
    return f"{_lead(topic, lead, en)} habe ich keinen Stand auf dem Board.{tail}"
