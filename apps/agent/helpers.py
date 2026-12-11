"""Helfer-Übersicht für Delta (Produktentscheidung 19.10.2026 abends, zentraler Solo-Call mit ~20 Helfern).

Helfer-Sessions melden sich über den Activity-Relay: Feed-Zeilen
"HH:MM:SS relay: Helfer <Rechner>: <Session>: <Text>" im operator.activity des Agenten
(Bridge-Ringpuffer bzw. lokaler CLI-Relay, je 15 Zeilen ALLER Sessions gemischt) und eigene
Boards (operator.status mit sub). Bisher sah Delta nur den gemischten 15-Zeilen-Schnappschuss
im 800-Zeichen-Budget: bei vielen Helfern verdrängten sie sich gegenseitig und die eigenen
Zeilen des Agenten, und "was macht X?" ging ins Leere.

Hier: HelperFeed sammelt je Absender die letzten HELPER_LINES Zeilen aus JEDEM Paket (vor dem
Takt, der nur das letzte Paket im Fenster anwendet), helpers_block baut daraus und aus den
Helfer-Boards einen festen, begrenzten Abschnitt: je Helfer Name, Alter, Board-Kurzform und
letzte Zeilen, zuletzt aktive Helfer zuerst; was nicht ins Budget passt, steht nur mit Namen
bzw. als Anzahl da.
"""

from __future__ import annotations

import os
import re
from collections import deque
from collections.abc import Callable, Iterable

from .activity import _clean, speakable

HELPER_LINES = 3        # letzte Zeilen je Helfer im Kontext
HELPERS_BUDGET = 5000   # Zeichen für alle Helfer-Einträge (Env VOICEHOOK_HELPERS_BUDGET)
TEXT_MAX = 90           # eine Zeile bzw. ein Board-Eintrag im Kontext
DOING_MAX = 160
# Produktentscheidung 21.10.: "Router und Delta sehen alles, was ich sehe" - jeder offene und erledigte Eintrag
# eines Helfer-Boards steht im Kontext (vorher nur 2 offene, 1 erledigter). Passt nicht alles ins
# Budget, wird erst gekürzt (Stufen), dann erst fallen Helfer auf ihren Namen zurück.
# Stufe: (Eintrag, doing, letzte Zeilen)
LEVELS = ((TEXT_MAX, DOING_MAX, HELPER_LINES), (50, 90, 1), (30, 60, 0), (20, 40, 0))
SEEN_MAX = 600          # bekannte Feed-Zeilen (Schnappschüsse überlappen sich)
HELPER_STALE_S = 900    # Helfer ohne Zeile/Board seit 15 Min.: still, steht gekürzt mit Alter im Kontext
# (Produktentscheidung 21.10.: Delta weigerte sich, das Board eines inaktiven Helfers vorzulesen; still heißt nicht weg)

_RELAY = re.compile(r"^(?:\d{1,2}:\d{2}(?::\d{2})?\s+)?relay:\s+(?:Helfer|helper)\s+([^:]{1,40}):\s+"
                    r"(?:([^:]{1,40}):\s+)?(.*)$")


def parse_relay(line: object) -> tuple[str, str] | None:
    """Feed-Zeile einer Helfer-Session -> (Absender, Text), sonst None. Absender wie auf der
    Seite (voice.html vhRelayLine) und wie das sub der Helfer-Boards: "<Rechner>: <Session>"."""
    m = _RELAY.match(line.strip()) if isinstance(line, str) else None
    if not m:
        return None
    key = f"{m[1].strip()}: {m[2].strip()}" if m[2] else m[1].strip()
    text = m[3].strip()
    return (key, text) if key and text else None


def helper_name(key: object) -> str:
    """Name eines Helfers für Delta (Produktentscheidung 19.10.): der Session-Name (`from`) aus
    "<Rechner>: <Session>", nie der Rechner des Relay-Tokens (bei geteiltem Token oft falsch).
    Ohne Session-Teil der Schlüssel selbst."""
    s = str(key or "").strip()
    name = s.split(": ", 1)[1].strip() if ": " in s else ""
    return name or s


def helper_item(line: object) -> tuple[str, str] | None:
    """Helfer-Zeile roh ("HH:MM:SS relay: Helfer <Rechner>: <Session>: <Text>") oder nach
    activity_desc ("Helfer <Rechner>: <Session>: <Text>") -> (Name, Text) mit Name =
    helper_name (Session, nie der Rechner), Text ohne Gedanken (\"\" = nur Gedanke); sonst None (Produktentscheidung 20.10.)."""
    if not isinstance(line, str):
        return None
    p = parse_relay(line) or parse_relay("relay: " + line.strip())
    if p is None:
        return None
    return helper_name(p[0]), speakable(p[1]) or ""   # "" = reiner Gedanke: nicht vorlesen


def helper_ident(key: object) -> str:
    """Identität eines Helfers im Call (Produktentscheidung 20.10.): nur der Session-Name (`from`), ohne das
    Label des Relay-Tokens. Nach einem Deploy schreibt der Haupt-Agent relay.json mit neuem
    Token und ggf. anderem Label neu ("devbox" vs. "laptop-01"); derselbe Helfer bleibt einer."""
    return " ".join(helper_name(key).split()).casefold()


def own_lines(lines: list[str] | None) -> list[str] | None:
    """Feed ohne Helfer-Zeilen (die stehen in der Helfer-Übersicht), None wenn leer."""
    out = [x for x in (lines or []) if parse_relay(x) is None]
    return out or None


def helpers_budget() -> int:
    try:
        n = int(os.environ.get("VOICEHOOK_HELPERS_BUDGET", HELPERS_BUDGET))
    except (TypeError, ValueError):
        return HELPERS_BUDGET
    return n if n > 0 else HELPERS_BUDGET


class HelperFeed:
    """Letzte Zeilen und letzte Aktivität je Helfer, aus allen operator.activity-Paketen.
    Geführt nach helper_ident (gleiches `from` = ein Helfer, Produktentscheidung 20.10.); `key` eines
    Eintrags ist der zuletzt gesehene volle Absender "<Label>: <from>"."""

    def __init__(self, clock: Callable[[], float], on_line: Callable[[str], None] | None = None,
                 on_item: Callable[[str, str], None] | None = None) -> None:
        self._clock = clock
        self._on_item = on_item   # (Helfername, Zeile): Belege für claimcheck
        self._on_line = on_line   # neue Helfer-Zeile (selfcheck.PeerLog: Dedupe gegen Helfer)
        self._lines: dict[str, deque[str]] = {}
        self._at: dict[str, float] = {}
        self._op: dict[str, str | None] = {}
        self._key: dict[str, str] = {}
        self._seen: dict[str, None] = {}

    def _id(self, key: str) -> str:
        """Identität zu `key`; ein neues Label desselben Helfers wird sein neuer Absender."""
        ident = helper_ident(key) or key
        self._key[ident] = key
        return ident

    def note(self, raw: object, op: str | None = None) -> bool:
        """Schnappschuss {lines:[...]} bzw. Zeilenliste: neue Helfer-Zeilen anhängen.
        -> True, wenn sich etwas geändert hat."""
        if isinstance(raw, dict):
            raw = raw.get("lines")
        if isinstance(raw, str):
            raw = raw.splitlines()
        if not isinstance(raw, list):
            return False
        snap = [c for c in (_clean(x) for x in raw[-50:]) if c]
        changed, now = False, self._clock()
        for line in snap:
            if line in self._seen:
                continue
            self._seen[line] = None
            p = parse_relay(line)
            if p is None:
                continue
            key, text = p
            text = speakable(text)   # Gedanken/Zweifel, Pfade und Dateinamen nie vorlesen (Produktentscheidung 20.10.)
            if not text:
                continue
            ident = self._id(key)
            self._lines.setdefault(ident, deque(maxlen=HELPER_LINES)).append(text)
            self._at[ident], self._op[ident] = now, op
            changed = True
            if self._on_line is not None:
                self._on_line(text)
            if self._on_item is not None:
                self._on_item(helper_name(key), text)
        if len(self._seen) > SEEN_MAX:   # nur behalten, was im Schnappschuss steht (Puffer läuft vorwärts)
            keep = set(snap)
            self._seen = {k: None for k in self._seen if k in keep}
        return changed

    def touch(self, key: str, op: str | None = None) -> None:
        """Board eines Helfers kam an: zählt als Aktivität (Reihenfolge der Übersicht)."""
        ident = self._id(key)
        self._at[ident] = self._clock()
        self._op.setdefault(ident, op)

    def forget_op(self, op: str) -> None:
        for ident in [k for k, o in self._op.items() if o == op]:
            self._lines.pop(ident, None)
            self._at.pop(ident, None)
            self._op.pop(ident, None)
            self._key.pop(ident, None)

    def lines(self, key: str) -> list[str]:
        return list(self._lines.get(helper_ident(key) or key, ()))

    def at(self, key: str) -> float | None:
        return self._at.get(helper_ident(key) or key)

    def entries(self, boards: dict[str, dict] | None = None) -> list[dict]:
        """[{key, board, lines, at}] für helpers_block: jeder Helfer (je `from`) genau einmal,
        mit Zeilen oder Board; bei mehreren Boards desselben Helfers das des neuesten Absenders."""
        by_id: dict[str, tuple[str, dict]] = {}
        for sub, b in (boards or {}).items():
            ident = helper_ident(sub) or sub
            if ident not in by_id or sub == self._key.get(ident):
                by_id[ident] = (sub, b)
        idents = list(dict.fromkeys([*self._lines, *by_id]))
        return [{"key": self._key.get(i) or by_id[i][0], "board": by_id.get(i, (None, None))[1],
                 "lines": list(self._lines.get(i, ())), "at": self._at.get(i),
                 "op": self._op.get(i)} for i in idents]


def _cut(s: str, n: int) -> str:
    s = " ".join(str(s).split()).rstrip(".")
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _age(sec: float | None, en: bool) -> str:
    if sec is None:
        return ""
    if sec < 60:
        return "just now" if en else "gerade eben"
    m = int(sec // 60)
    if m < 60:
        return f"{m} min ago" if en else f"vor {m} Min."
    return f"{m // 60} h ago" if en else f"vor {m // 60} Std."


# Zustand aus den Claude-Code-Hooks (CLI 0.19.0, board.HELPER_STATES)
_STATE_DE = {"arbeitet": "arbeitet", "wartet": "wartet (nur Warteschleife, keine Arbeit)",
             "frage": "wartet auf eine Antwort von dir",
             "leerlauf": "Leerlauf, wartet auf einen Auftrag", "problem": "hat ein Problem (Fehler in Folge)"}
_STATE_EN = {"arbeitet": "working", "wartet": "waiting (poll loop only, no work)",
             "frage": "waiting for your answer",
             "leerlauf": "idle, waiting for a task", "problem": "has a problem (repeated errors)"}


def _items(xs: list, n: int) -> str:
    return ", ".join(_cut(x, n) for x in xs)


def _stale_entry(e: dict, now: float, en: bool, lvl: tuple = LEVELS[0]) -> str:
    """Stiller Helfer (länger als HELPER_STALE_S ohne Zeile/Board): gekürzt, mit Alter. Board
    vollständig in Kurzform, von den Zeilen nur die letzte."""
    name = ("helper " if en else "Helfer ") + helper_name(e["key"])
    age = _age(max(0.0, now - e["at"]), en)
    head = (f"{name} (last updated {age}, quiet since)" if en else
            f"{name} (zuletzt aktualisiert {age}, seitdem still)")
    parts = []
    b = e.get("board") or {}
    if b.get("doing"):
        parts.append(("last doing: " if en else "machte zuletzt: ") + _cut(b["doing"], lvl[0]))
    if b.get("open"):
        parts.append(("open: " if en else "offen: ") + _items(b["open"], lvl[0]))
    if b.get("done"):
        parts.append(("done: " if en else "erledigt: ") + _items(b["done"], lvl[0]))
    if e.get("lines") and lvl[2]:
        parts.append(("last line: " if en else "letzte Zeile: ") + _cut(e["lines"][-1], lvl[0]))
    if not parts:
        parts.append("no status" if en else "kein Status")
    return f"{head}: " + "; ".join(parts) + "."


def _entry(e: dict, now: float, en: bool, lvl: tuple = LEVELS[0]) -> str:
    name = ("helper " if en else "Helfer ") + helper_name(e["key"])
    age = _age(None if e.get("at") is None else max(0.0, now - e["at"]), en)
    parts = []
    b = e.get("board") or {}
    if b.get("state") in _STATE_EN:
        parts.append(("state: " + _STATE_EN[b["state"]]) if en else ("Zustand: " + _STATE_DE[b["state"]]))
    if b.get("doing"):
        parts.append(("doing now: " if en else "macht gerade: ") + _cut(b["doing"], lvl[1]))
    if b.get("open"):
        parts.append(("open: " if en else "offen: ") + _items(b["open"], lvl[0]))
    if b.get("done"):
        parts.append(("done: " if en else "erledigt: ") + _items(b["done"], lvl[0]))
    lines = (e.get("lines") or [])[-lvl[2]:] if lvl[2] else []
    if lines:
        parts.append(("latest lines: " if en else "letzte Zeilen: ") + " / ".join(_cut(x, lvl[0]) for x in lines))
    if not parts:
        parts.append("no status" if en else "kein Status")
    return f"{name}{f' ({age})' if age else ''}: " + "; ".join(parts) + "."


def helper_empty(e: dict) -> bool:
    """Geister-Board (Messung 23.10.): kein Zustand außer Leerlauf, keine Board-Einträge, kein
    Hintergrund, keine Zeilen. Steht nicht in Deltas Kontext, bis der Helfer etwas meldet; ein
    stiller Helfer mit Inhalt bleibt."""
    b = e.get("board") or {}
    if e.get("lines") or any(b.get(k) for k in ("doing", "open", "done", "faq", "meta")):
        return False
    return b.get("state") in (None, "", "leerlauf")


def _helpers_head(en: bool) -> str:
    if en:
        return (" Status of the helper sessions (each helper with its status and latest lines, most "
                "recently active first; replaces any earlier one; part of the status; helpers work for "
                "the user, they are not you and not the agent in the call): ")
    return (" Stand der Helfer-Sessions (je Helfer sein Status und seine letzten Zeilen, zuletzt "
            "aktive zuerst; ersetzt jeden früheren Stand; gehört zum Status; Helfer arbeiten für "
            "den Nutzer, sie sind nicht du und nicht der Agent im Call): ")


def _helpers_tail(en: bool, solo: bool) -> str:
    if en:
        return (" If the user asks what a helper is doing or how far it is, answer yourself from that "
                "helper's entry right away, no holding line, and name it; for a helper not listed here "
                "say you have nothing from it. A quiet helper (\"last updated ... ago\") is no reason to "
                "refuse: when asked, tell its last status like any other and say how old it is, never say "
                "you cannot tell it because it is inactive; on your own you mention only fresh ones. Never "
                "read lines out verbatim, no tool names, no times.")
    return (" Fragt der Nutzer, was ein Helfer macht oder wie weit die Arbeit ist, antworte selbst und sofort "
            "aus dem Eintrag dieses Helfers, ohne Wartesatz, und nenn den Namen; zu einem Namen, "
            "der hier nicht steht, sag, dass "
            "du dazu nichts hast. Ein stiller Eintrag (\"zuletzt aktualisiert vor ...\") ist kein Grund "
            "abzulehnen: auf Nachfrage erzählst du den letzten Stand wie jeden anderen und sagst, wie "
            "alt der Stand ist, nie, dass du ihn nicht vorlesen kannst, weil er inaktiv ist; von dir aus erwähnst "
            "du nur frische. Nie Zeilen wörtlich vorlesen, keine Tool-Namen, keine Uhrzeiten.")


def done_tail(en: bool, solo: bool) -> str:
    """Erledigt-Regel und dritte Person (wie bisher am Ende des Helfer-Blocks)."""
    from .board import done_rule  # noqa: PLC0415

    third = ((" Speak of helpers in the third person (\"<name> ...\")." if solo
              else " Speak of helpers in the third person.") if en else
             (" Sprich von Helfern in der dritten Person (\"<Name> ...\")." if solo
              else " Sprich von Helfern in der dritten Person."))
    return " " + done_rule(solo=False) + third


def helpers_rules(en: bool, solo: bool) -> str:
    """Regeln des Helfer-Blocks für den festen, cachebaren Kopf (einmal, ohne Daten). Die
    Erledigt-Regel steht in awareness.snapshot_rules einmal für Board und Helfer."""
    from .board import done_rule  # noqa: PLC0415

    return (_helpers_head(en).replace("Stand der Helfer-Sessions (", "Der Block \"Stand der Helfer-Sessions\" (")
            .replace("Status of the helper sessions (", "The block \"Status of the helper sessions\" (")
            .rstrip(": ") + "." + _helpers_tail(en, solo) + done_tail(en, solo).replace(" " + done_rule(solo=False), ""))


def helpers_block(entries: Iterable[dict], *, now: float, en: bool, solo: bool, budget: int | None = None,
                  rules: bool = True) -> str:
    """Fester Instructions-Abschnitt "Stand der Helfer"; leer ohne Helfer. Zuletzt aktive Helfer
    zuerst, je Helfer ALLE offenen und erledigten Board-Einträge; passt es nicht ins `budget`, erst
    kürzer (LEVELS), dann der Rest nur mit Namen (falls die passen) bzw. Anzahl. Leere Helfer
    (helper_empty) fehlen, bis sie etwas melden. rules=False: nur kurzer Kopf, die Regeln stehen
    einmal im festen Kopf (helpers_rules über awareness.snapshot_rules)."""
    from .entrymeta import board_meta_parts, meta_section  # noqa: PLC0415

    # Still (länger als HELPER_STALE_S ohne Zeile oder Board, Produktentscheidung 21.10.): bleibt im Kontext,
    # nach den frischen, gekürzt und mit "zuletzt aktualisiert vor X"; nie als aktuell erzählt
    def _stale(e: dict) -> bool:
        return e.get("at") is not None and now - e["at"] > HELPER_STALE_S

    items = sorted((e for e in entries if not helper_empty(e)), key=lambda e: (_stale(e), -(e.get("at") or 0.0)))
    if not items:
        return ""
    budget = helpers_budget() if budget is None else budget
    # gröbste Stufe, bei der alle Helfer passen; sonst die gröbste und der Rest nur mit Namen
    for lvl in LEVELS:
        texts = [_stale_entry(e, now, en, lvl) if _stale(e) else _entry(e, now, en, lvl) for e in items]
        if sum(len(t) + 1 for t in texts) <= budget:
            break
    shown, used, rest, meta = [], 0, [], []
    for e, t in zip(items, texts, strict=True):
        if not rest and used + len(t) <= budget:
            shown.append(t)
            used += len(t) + 1
            # Kontext und Folgefragen je Eintrag (entrymeta.py): eigenes Budget, nach den Einträgen
            name = ("helper " if en else "Helfer ") + helper_name(e["key"])
            if not _stale(e):
                meta += board_meta_parts(e.get("board"), en, prefix=f"{name}, ")
        else:
            rest.append(helper_name(e["key"]))
    out = " ".join(shown)
    if rest:
        names = ", ".join(rest)
        if used + len(names) <= budget + 200:
            out += (f" More helpers without details: {names}." if en else
                    f" Weitere Helfer ohne Details: {names}.")
        else:
            out += f" Plus {len(rest)} more helpers." if en else f" Dazu {len(rest)} weitere Helfer."
    if not rules:
        label = (" Status of the helper sessions (most recently active first): " if en else
                 " Stand der Helfer-Sessions (zuletzt aktive zuerst): ")
        return label + out + meta_section(meta, en)
    head, tail = _helpers_head(en), _helpers_tail(en, solo)
    return head + out + meta_section(meta, en) + tail + done_tail(en, solo)
