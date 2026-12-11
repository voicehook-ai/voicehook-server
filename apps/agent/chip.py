"""Agenten-Chip im Call: ein Label plus optional ein Emoji (Produktentscheidung 09.10.2026).

Der Chip zeigt nur noch "[Emoji ]Label" statt "Name · Modell". Hartes Limit für den
ganzen Chip: 24 Zeichen inklusive Emoji und Leerzeichen, also Label höchstens
LABEL_MAX = 22 Grapheme. Zu lang wird abgelehnt (422 bzw. Tool-Error), nie still gekürzt.

Das Emoji wählt das Modell selbst (Zustand, Gedanke, Stimmung); einzige Grenze ist die
kuratierte Liste EMOJIS. Es reist im Status-Board (operator.status, Felder `emoji` und
`emoji_at`), damit der Worker es wie das Board an neu geladene Browser erneut schickt.
Leerer String löscht das Emoji, fehlendes Feld lässt es stehen.
"""

from __future__ import annotations

import time
import unicodedata

LABEL_MAX = 22   # Grapheme; Emoji + Leerzeichen + Label <= 24
CHIP_MAX = 24
LABEL_TOO_LONG = f"label max {LABEL_MAX} characters (chip max {CHIP_MAX} incl. emoji)"
EMOJI_HINT = ("Pick the emoji that best shows your current state, thought or mood. "
              "Your own choice, change it whenever it changes.")

# 150 verbreitete Emojis (Gesichter und Stimmungen zuerst, dann Gesten, Herzen,
# Symbole, Arbeit und Dinge). Reihenfolge ist nur Anzeige-Reihenfolge im Schema.
EMOJIS: tuple[str, ...] = (
    # Gesichter und Stimmungen
    "😀", "😃", "😄", "😁", "😆", "😅", "🤣", "😂", "🙂", "🙃", "😉", "😊", "😇", "🥰",
    "😍", "🤩", "😜", "🤪", "🤗", "🤭", "🤫", "🤔", "🤐", "🤨", "😐", "😶", "😏", "😒",
    "🙄", "😬", "😌", "😔", "😴", "😵", "🤯", "🤠", "🥳", "😎", "🤓", "🧐", "😕", "😟",
    "🙁", "😮", "😯", "😲", "😳", "🥺", "😨", "😰", "😥", "😢", "😭", "😱", "😞", "😩",
    "😫", "🥱", "😤", "😠", "😡", "🤬", "😈", "🤖", "🙈",
    # Gesten und Menschen
    "👍", "👎", "👌", "✌️", "🤞", "🤟", "🤙", "👈", "👉", "👆", "👇", "☝️", "👋", "✋",
    "👏", "🙌", "🤲", "🙏", "💪", "🫡", "🫶", "🤝", "✍️", "👀", "🧠", "🤷", "🤦", "🧘",
    "🏃",
    # Herzen und Symbole
    "❤️", "💙", "💚", "💛", "💜", "🖤", "💔", "💯", "💥", "💫", "💤", "💬", "💭", "✨",
    "⭐", "🔥", "⚡", "🌈",
    # Status, Arbeit und Dinge
    "✅", "❌", "❓", "❗", "⚠️", "🚧", "🚫", "⏳", "⏰", "🔄", "🔨", "🛠️", "🔧", "⚙️",
    "🔍", "🔒", "🔑", "📌", "📝", "📋", "📊", "📈", "📦", "🔔", "💡", "🎯", "🚀", "🏁",
    "🎉", "🏆", "🧪", "🧩", "🐛", "💻", "🎧", "☕", "🌙", "☀️",
)

_VS = ("︎", "️")


def _bare(s: str) -> str:
    """Vergleichsform: ohne Variantenselektor (Agenten schicken ⚠ oder ⚠️)."""
    for v in _VS:
        s = s.replace(v, "")
    return s


_BY_BARE = {_bare(e): e for e in EMOJIS}


def grapheme_len(s: str) -> int:
    """Grapheme zählen (Näherung der erweiterten Graphem-Cluster ohne Zusatzpaket):
    kombinierende Zeichen, Variantenselektoren, Hautton-Modifikatoren, Tag-Zeichen und
    Keycap hängen am Vorgänger, ZWJ verbindet zwei Zeichen, Flaggen sind Paare."""
    n, joined, ri_open = 0, False, False
    for ch in s:
        cp = ord(ch)
        if joined:
            joined = False
            continue
        if cp == 0x200D:
            joined = True
            continue
        if (0xFE00 <= cp <= 0xFE0F or 0x1F3FB <= cp <= 0x1F3FF or 0xE0020 <= cp <= 0xE007F
                or cp == 0x20E3 or unicodedata.category(ch) in ("Mn", "Me", "Mc")):
            continue
        if 0x1F1E6 <= cp <= 0x1F1FF:
            if ri_open:
                ri_open = False
                continue
            ri_open = True
            n += 1
            continue
        ri_open = False
        n += 1
    return n


def normalize_emoji(v: object) -> str | None:
    """Emoji aus der Liste in kanonischer Form, "" = löschen. ValueError außerhalb der Liste."""
    s = str(v if v is not None else "").strip()
    if not s:
        return ""
    e = _BY_BARE.get(_bare(s))
    if e is None:
        raise ValueError("emoji not in the allowed list (see the emoji enum of the status tool)")
    return e


def check_label(label: str) -> str:
    """Bereinigtes Label prüfen: höchstens LABEL_MAX Grapheme, sonst ValueError."""
    if grapheme_len(label) > LABEL_MAX:
        raise ValueError(LABEL_TOO_LONG)
    return label


def board_with_emoji(payload: dict, emoji: str, emoji_at: float | None) -> dict:
    """operator.status-Payload um den aktuellen Emoji-Stand ergänzen (immer beide Felder,
    damit Browser und Worker-Wiederholung den vollständigen Stand haben)."""
    out = {k: v for k, v in payload.items() if k not in ("emoji", "emoji_at")}
    out["emoji"] = emoji
    if emoji and emoji_at:
        out["emoji_at"] = round(emoji_at, 3)
    return out


def now() -> float:
    return time.time()
