"""vh.visual: Emotion und Form je Turn für den Kringel (Browser) und die Mac-Bubble.

Vertrag v1 (Topic `vh.visual`, JSON, docs/OPERATOR-PROTOCOL.md):
  {"v":1, "turn":"<id>", "speaker":"user|delta|<operator identity>",
   "emotion":{"label":..., "valence":-1..1, "arousal":0..1},
   "shape": null | <preset|polygon|path|multi, hold_ms 800..8000, label?>}

Quellen:
- Normal-Modus, Delta: das LLM beginnt jede Antwort mit `[emo:<label>][uemo:<label>]`
  und optional `[shape:<name>]`. `TagStripper` nimmt die Marken stream-sicher aus dem
  Text (auch über Chunk-Grenzen, auch mitten im Text), bevor TTS und Transkript ihn
  sehen. Daraus entstehen zwei Pakete: erst der Nutzer-Turn (uemo), dann Deltas Turn.
- Operator: `operator.say` darf `emotion` und `shape` mitschicken (normalize_*).
- Live-Modus und Operator-Sätze ohne Angabe: Lexikon im Browser (voice.html).
"""

from __future__ import annotations

import itertools
import json
import re
import secrets
import time
from collections.abc import AsyncIterable

TOPIC_VISUAL = "vh.visual"
VISUAL_VERSION = 1

# label -> (valence, arousal), wenn nur das Label bekannt ist
EMOTIONS: dict[str, tuple[float, float]] = {
    "neutral": (0.0, 0.3),
    "joy": (0.8, 0.6),
    "calm": (0.4, 0.2),
    "curious": (0.3, 0.5),
    "excited": (0.7, 0.9),
    "concerned": (-0.4, 0.5),
    "frustrated": (-0.7, 0.8),
    "sad": (-0.7, 0.3),
}
SHAPES = (
    "arrow_up", "arrow_right", "check", "cross", "question", "loop", "split3",
    "scale", "heart", "bolt", "one", "two", "three",
)
HOLD_MS_MIN, HOLD_MS_MAX, HOLD_MS_DEFAULT = 800, 8000, 2500

# Kurze Anweisung für den Normal-Kern (core.py). Bewusst knapp: kostet je Antwort
# einmal Prompt-Tokens und ~10 Ausgabe-Tokens für die Marken.
PROMPT_RULE = (
    "Beginne jede Antwort mit [emo:X][uemo:Y]: X ist der Ton deiner Antwort, Y die "
    "Stimmung des Nutzers, je eins von " + ", ".join(EMOTIONS) + ". Nur wenn du einen "
    "Ablauf, Vergleich, ein Ja oder Nein oder eine Aufzählung bis drei erklärst, folgt "
    "[shape:Z] mit Z aus " + ", ".join(SHAPES) + ". Die Marken werden nie gesprochen."
)
PROMPT_RULE_EN = (
    "Start every answer with [emo:X][uemo:Y]: X is the tone of your answer, Y the user's "
    "mood, each one of " + ", ".join(EMOTIONS) + ". Only when you explain a sequence, "
    "comparison, a yes or no or a list of up to three, add [shape:Z] with Z from "
    + ", ".join(SHAPES) + ". The tags are never spoken."
)

_turn_seq = itertools.count(1)
_turn_prefix = secrets.token_hex(2)


def new_turn_id(kind: str) -> str:
    """Eindeutige Turn-Kennung je Prozess, z. B. "u-3fa1-7" / "d-3fa1-8"."""
    return f"{kind}-{_turn_prefix}-{next(_turn_seq)}"


def _clamp(v: object, lo: float, hi: float, default: float) -> float:
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if f != f:  # NaN
        return default
    return max(lo, min(hi, f))


def normalize_emotion(raw: object) -> dict | None:
    """"joy" oder {"label":"joy", "valence":..., "arousal":...} -> Vertragsform, sonst None.
    Unbekanntes Label: None (lieber keine Färbung als eine falsche)."""
    if isinstance(raw, str):
        raw = {"label": raw}
    if not isinstance(raw, dict):
        return None
    label = str(raw.get("label") or "").strip().lower()
    if label not in EMOTIONS:
        return None
    dv, da = EMOTIONS[label]
    return {
        "label": label,
        "valence": round(_clamp(raw.get("valence"), -1.0, 1.0, dv), 2),
        "arousal": round(_clamp(raw.get("arousal"), 0.0, 1.0, da), 2),
    }


# ----- Formen: Preset, frei (polygon, path), multi ------------------------------------
SHAPE_MAX_POINTS = 400      # je Shape (multi: alle Teilformen zusammen; reicht für einfache Diagramme)
SHAPE_MAX_BYTES = 2048      # je SVG-Pfad (d)
SHAPE_MAX_JSON = 12288      # je Shape als JSON, Notbremse (400 Punkte passen sicher hinein)
MULTI_MAX_ITEMS = 12        # Teilformen (Produktentscheidung 19.10.: Diagramm = Achsen + Balken + Trendlinie)
LABEL_MAX = 24
_PATH_TOKEN = re.compile(r"[MLQCZ]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|[\s,]+|.", re.S)
_PATH_ARGS = {"M": 2, "L": 2, "Q": 4, "C": 6, "Z": 0}
_LABEL_DROP = re.compile("[\U0001f000-\U0001faff\U00002600-\U000027bf\u200d\ufe0f<>]")


class ShapeError(ValueError):
    """Ungültige Form (wird verworfen, der Call läuft weiter)."""


def _coord(v: object) -> float:
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise ShapeError("coordinate not a number")
    f = float(v)
    if f != f or f in (float("inf"), float("-inf")):
        raise ShapeError("coordinate not finite")
    return round(max(0.0, min(1.0, f)), 4)


def _hold(raw: dict, hi: int) -> int:
    return int(_clamp(raw.get("hold_ms"), HOLD_MS_MIN, hi, HOLD_MS_DEFAULT))


def _label(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    t = " ".join(_LABEL_DROP.sub("", "".join(ch if ch.isprintable() else " " for ch in raw)).split())
    return t[:LABEL_MAX].rstrip() or None


def _polygon(raw: dict) -> tuple[dict, int]:
    pts = raw.get("points")
    if not isinstance(pts, list) or len(pts) < 2:
        raise ShapeError("polygon needs >= 2 points")
    if len(pts) > SHAPE_MAX_POINTS:
        raise ShapeError("too many points")
    out = []
    for p in pts:
        if not isinstance(p, list | tuple) or len(p) != 2:
            raise ShapeError("point must be [x, y]")
        out.append([_coord(p[0]), _coord(p[1])])
    return {"type": "polygon", "points": out, "closed": raw.get("closed") is True}, len(out)


def parse_path(d: object) -> tuple[str, int]:
    """SVG-Pfad nur mit M L Q C Z (absolut), Koordinaten 0..1 (geklemmt). Liefert den
    neu geschriebenen Pfad (nur Zahlen und diese Befehle) und die Zahl der Punkte."""
    if not isinstance(d, str) or not d.strip():
        raise ShapeError("path d missing")
    if len(d.encode("utf-8")) > SHAPE_MAX_BYTES:
        raise ShapeError("path too long")
    cmds: list[tuple[str, list[float]]] = []
    cur: list | None = None
    for tok in _PATH_TOKEN.findall(d):
        if tok.isspace() or tok.strip(" ,") == "":
            continue
        if tok in _PATH_ARGS:
            cur = [tok, []]
            cmds.append(cur)
            continue
        if cur is None:
            raise ShapeError("path must start with M")
        try:
            cur[1].append(_coord(float(tok)))
        except ValueError as e:
            raise ShapeError(f"bad path token {tok[:8]!r}") from e
    if not cmds or cmds[0][0] != "M":
        raise ShapeError("path must start with M")
    parts: list[str] = []
    npts = 0
    for c, args in cmds:
        k = _PATH_ARGS[c]
        if k == 0:
            if args:
                raise ShapeError("Z takes no arguments")
            parts.append("Z")
            continue
        if not args or len(args) % k:
            raise ShapeError(f"{c} needs {k} numbers per segment")
        # Wiederholte Argumentgruppen wie in SVG (M: weitere Paare sind L)
        for g in range(0, len(args), k):
            cmd = "L" if (c == "M" and g) else c
            parts.append(cmd + " " + " ".join(f"{v:g}" for v in args[g:g + k]))
            npts += k // 2
    if npts > SHAPE_MAX_POINTS:
        raise ShapeError("too many points")
    return " ".join(parts), npts


def _one(raw: object, *, nested: bool = False) -> tuple[dict, int]:
    """Eine Teilform (preset, polygon, path) ohne hold/label."""
    if isinstance(raw, str):
        raw = {"type": "preset", "name": raw}
    if not isinstance(raw, dict):
        raise ShapeError("shape must be an object")
    kind = str(raw.get("type") or "preset")
    if kind == "preset":
        name = str(raw.get("name") or "").strip().lower()
        if name not in SHAPES:
            raise ShapeError("unknown preset")
        return {"type": "preset", "name": name}, 0
    if kind == "polygon":
        return _polygon(raw)
    if kind == "path":
        d, n = parse_path(raw.get("d"))
        return {"type": "path", "d": d}, n
    if kind == "multi" and not nested:
        items = raw.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= MULTI_MAX_ITEMS:
            raise ShapeError(f"multi needs 1..{MULTI_MAX_ITEMS} items")
        out, total = [], 0
        for it in items:
            one, n = _one(it, nested=True)
            out.append(one)
            total += n
        if total > SHAPE_MAX_POINTS:
            raise ShapeError("too many points")
        return {"type": "multi", "items": out}, total
    raise ShapeError(f"unknown shape type {kind[:16]!r}")


def validate_shape(raw: object) -> dict:
    """Form nach Vertrag v1 prüfen, klemmen und neu aufbauen (nur bekannte Felder).
    Wirft ShapeError; normalize_shape schluckt ihn."""
    if isinstance(raw, dict):
        try:
            if len(json.dumps(raw, ensure_ascii=False).encode("utf-8")) > SHAPE_MAX_JSON:
                raise ShapeError("shape larger than 8 KB")
        except (TypeError, ValueError) as e:
            if isinstance(e, ShapeError):
                raise
            raise ShapeError("shape not serializable") from e
    shape, _n = _one(raw)
    src = raw if isinstance(raw, dict) else {}
    shape["hold_ms"] = _hold(src, HOLD_MS_MAX)
    label = _label(src.get("label"))
    if label:
        shape["label"] = label
    return shape


def normalize_shape(raw: object) -> dict | None:
    """Gültige Form (preset, polygon, path, multi) -> Vertragsform, sonst None."""
    if raw is None:
        return None
    try:
        return validate_shape(raw)
    except ShapeError:
        return None


class ShapeLimiter:
    """Höchstens 1 Form je `interval` s und Operator (Produktentscheidung 06.10.)."""

    def __init__(self, interval: float = 2.0, clock=None) -> None:  # noqa: ANN001
        self.interval = interval
        self._clock = clock or time.monotonic
        self._last: dict[str, float] = {}

    def allow(self, who: str | None) -> bool:
        key = who or "-"
        now = self._clock()
        last = self._last.get(key)
        if last is not None and now - last < self.interval:
            return False
        self._last[key] = now
        if len(self._last) > 64:
            self._last.pop(next(iter(self._last)))
        return True


def visual_payload(turn: str, speaker: str, emotion: object = None, shape: object = None) -> dict:
    """Ein vh.visual-Paket nach Vertrag v1 (Emotion fehlt -> neutral)."""
    emo = normalize_emotion(emotion) or normalize_emotion("neutral")
    return {"v": VISUAL_VERSION, "turn": str(turn), "speaker": str(speaker or "delta"),
            "emotion": emo, "shape": normalize_shape(shape)}


# ----- Marken im LLM-Stream ------------------------------------------------------------
_TAG_KEYS = ("emo", "uemo", "shape")
_TAG_STARTS = tuple(f"[{k}:" for k in _TAG_KEYS)
TAG_MAX = 32  # länger ist keine Marke mehr (kaputt): verwerfen statt sprechen
_TAG_RE = re.compile(r"^\[(emo|uemo|shape)\s*:\s*([a-z_0-9]+)\s*\]$", re.IGNORECASE)
_BARE_RE = re.compile(r"\[[a-z0-9_]*")  # angefangene nackte Marke, nur Kleinbuchstaben


class TagStripper:
    """Nimmt `[emo:..]`, `[uemo:..]`, `[shape:..]` stream-sicher aus dem Text.

    Ein `[` wird zurückgehalten, bis klar ist, ob eine Marke beginnt; andere Klammern
    (z. B. die Markierung "[Claude]") laufen unverändert durch. Steht in einer Marke vor
    dem `]` etwas anderes als Buchstabe, Ziffer oder `_` (oder ist sie länger als
    TAG_MAX), gilt sie als kaputt: verworfen, nie gesprochen, der Text danach läuft weiter. Gilt die erste Marke je Art; `decided` wird wahr,
    sobald echter Text kommt (dann sind die Präfix-Marken vollständig) oder bei flush.

    Nackte Marken (Live-Call 19.10.2026: "[neutral][neutral] Moment, ich schau kurz."):
    das LLM lässt den Schlüssel manchmal weg. `[label]` aus Kleinbuchstaben, Ziffern, `_`
    wird am Antwortanfang immer entfernt (bekannte Stimmung: erst emo, dann uemo; bekannte
    Form: shape), mitten im Text nur, wenn das Label eine bekannte Stimmung oder Form ist."""

    def __init__(self) -> None:
        self.tags: dict[str, str] = {}
        self.decided = False
        self._hold = ""
        self._skip = False  # Rest einer zu langen Marke (Labelzeichen) verwerfen

    def _apply(self, tag: str) -> None:
        m = _TAG_RE.match(tag)
        if m:
            self.tags.setdefault(m.group(1).lower(), m.group(2).lower())

    def feed(self, piece: str) -> str:
        if not piece:
            return ""
        out: list[str] = []
        for ch in piece:
            if self._skip:
                if _label_char(ch):
                    continue
                self._skip = False
                if ch == "]":
                    continue
            if self._hold:
                self._hold += ch
                h = self._hold
                low = h.lower()
                if any(s.startswith(low) for s in _TAG_STARTS):
                    continue  # noch Präfix einer Marke
                if any(low.startswith(s) for s in _TAG_STARTS):
                    if ch == "]":
                        self._apply(h)
                        self._hold = ""
                    elif not _label_char(ch):
                        # kaputte Marke ("[emo:joy Hallo"): verwerfen, das Zeichen
                        # danach gehört schon zum gesprochenen Text
                        self._hold = ""
                        self._take(ch, out)
                    elif len(h) > TAG_MAX:  # zu lang: samt restlicher Labelzeichen weg
                        self._hold = ""
                        self._skip = True
                    continue
                if len(h) <= TAG_MAX and _BARE_RE.fullmatch(h):
                    continue  # vielleicht nackte Marke ("[neutral]")
                if ch == "]" and len(h) > 2 and _BARE_RE.fullmatch(h[:-1]):
                    prefix = not self.decided and not "".join(out).strip()
                    if self._apply_bare(h[1:-1], prefix):
                        self._hold = ""
                        continue
                # keine Marke: Puffer freigeben (das neue Zeichen kann wieder "[" sein)
                self._hold = ""
                out.append(h[:-1])
                self._take(ch, out)
                continue
            self._take(ch, out)
        text = "".join(out)
        if text.strip():
            self.decided = True
        return text

    def _apply_bare(self, label: str, prefix: bool) -> bool:
        """Nackte Marke: True = entfernen. Nur am Antwortanfang wirkt sie auf den Kringel."""
        known = label in EMOTIONS or label in SHAPES
        if not (prefix or known):
            return False
        if prefix and label in EMOTIONS:
            self.tags.setdefault("emo" if "emo" not in self.tags else "uemo", label)
        elif prefix and label in SHAPES:
            self.tags.setdefault("shape", label)
        return True

    def _take(self, ch: str, out: list[str]) -> None:
        if ch == "[":
            self._hold = ch
        else:
            out.append(ch)

    def flush(self) -> str:
        """Streamende: unvollständige Marke verwerfen, sonst Rest freigeben."""
        h, self._hold = self._hold, ""
        prefix, self.decided = not self.decided, True
        low = h.lower()
        if not h or any(low.startswith(s) or s.startswith(low) for s in _TAG_STARTS):
            return ""
        if prefix and _BARE_RE.fullmatch(h):
            return ""  # angefangene nackte Marke vor jedem Text
        return h

    def emotion(self, key: str = "emo") -> dict | None:
        return normalize_emotion(self.tags.get(key, ""))

    def shape(self) -> dict | None:
        return normalize_shape(self.tags.get("shape", ""))


def _label_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


def strip_tags(text: str) -> tuple[str, dict[str, str]]:
    """Ganzer Text auf einmal (Tests, Nachbearbeitung)."""
    t = TagStripper()
    out = t.feed(text) + t.flush()
    return out, t.tags


async def tts_tag_filter(text: AsyncIterable[str]) -> AsyncIterable[str]:
    """TTS-Text-Transform (AgentSession.tts_text_transforms): zentrale Sperre, damit keine
    Marke je gesprochen wird, egal über welchen Pfad (session.say: operator.say, Begrüßung,
    Backchannel, Ansagen; opvoice nutzt dieselben Transforms). Der LLM-Pfad ist schon in
    RelayAgent._clean_stream bereinigt (dort auch Transkript und Kringel)."""
    t = TagStripper()
    async for chunk in text:
        out = t.feed(chunk)
        if out:
            yield out
    rest = t.flush()
    if rest:
        yield rest


def turn_payloads(tags: TagStripper | dict, *, user_turn: str | None = None,
                  delta_turn: str | None = None) -> list[dict]:
    """Pakete einer Delta-Antwort: erst Nutzer-Turn (uemo), dann Deltas Turn (emo, shape).
    Ohne gültige Marke entsteht für diesen Turn kein Paket."""
    t = tags.tags if isinstance(tags, TagStripper) else dict(tags)
    out: list[dict] = []
    uemo = normalize_emotion(t.get("uemo", ""))
    if uemo:
        out.append(visual_payload(user_turn or new_turn_id("u"), "user", uemo))
    emo, shape = normalize_emotion(t.get("emo", "")), normalize_shape(t.get("shape", ""))
    if emo or shape:
        out.append(visual_payload(delta_turn or new_turn_id("d"), "delta", emo, shape))
    return out
