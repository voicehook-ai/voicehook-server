"""Die ganze Call-Seite per Stimme und per Agent steuern (Inhaber, Live-Call 19.10.2026 abends).

"Mach die Entscheidungen groß", "Dreiteiler", "Aktivität nach links", "zeig mir jetzt nur noch
Voicehook": Delta (Sprache, Werkzeug `ui`) und der Operator-Agent (CLI `voicehook-agent ui ...`,
Bridge `POST /api/bridge/ui`, MCP-Tool `ui`) schicken dasselbe Datenpaket TOPIC_UI (v2) an die
Menschen im Raum; die Seite wendet es sofort an, über denselben Weg wie die eigenen Klicks
(Layout-Raster #473: vhTiles.setPreset/assign, Panel-Größen vhPanSet, Mitschrift vhTranscriptSet,
Panels vhOppSet, Karten vhCardsOpen). Angenommen nur vom Worker (Delta) und von Agenten des Raums
(vh.role=agent), nie von einem anderen Browser.

Schema v2 (stabil, siehe OPERATOR-PROTOCOL.md "UI control"):
  {"v":2, "cmd":"window", "win":W, "state":S}     W: log|dec|board|wrap|cards|ring|kanban
                                                  dazu bei kanban optional "card": N (Karte N groß, nur Ansicht)
                                                  S: open|close|min|medium|large|max
  {"v":2, "cmd":"layout", "preset":P}             P: halves|quarters|thirds|bigmid|bar
  {"v":2, "cmd":"move", "win":W, "slot":SL, "preset"?:P}   SL: l|m|r|b|tl|tr|bl|br|main|side
  {"v":2, "cmd":"focus", "project":"voicehook|produkt|kunden|sonstiges|all"}
  dazu "via": "voice"|"agent". Das alte {panel, open} bleibt gültig (uivoice.py).
Kanban (Konto-Kanban, kanban.js): nur beim Konto-Inhaber wirksam; der Worker schickt den Befehl nur an
Menschen mit signiertem vh.owner=1 (kanban_live.owners), ohne Inhaber im Raum gar nicht, und Delta sagt
KANBAN_GUEST. Die Seite prüft zusätzlich vhKbHas (Gastseite: keine Wirkung).
Sprache: deterministische Muster (parse_voice, kurze Äußerungen), nie ein Modellurteil. Logs nur
Befehl und Werte, nie Inhalte.
"""

from __future__ import annotations

import re

from . import lang as call_lang
from .projects import label as project_label
from .projects import normalize_project

WINDOWS = ("log", "dec", "board", "wrap", "cards", "ring", "kanban")
STATES = ("open", "close", "min", "medium", "large", "max")
PRESETS = ("halves", "quarters", "thirds", "bigmid", "bar")
SLOTS = {"halves": ("l", "r", "b"), "quarters": ("tl", "tr", "bl", "br", "b"),
         "thirds": ("l", "m", "r", "b"), "bigmid": ("l", "m", "r", "b"), "bar": ("main", "side", "b")}
ALL_SLOTS = ("l", "m", "r", "b", "tl", "tr", "bl", "br", "main", "side")
FOCUS_ALL = "all"

_WIN_ALIAS = {
    "log": "log", "activity": "log", "aktivitaet": "log", "aktivität": "log", "feed": "log",
    "aktivitaetslog": "log", "aktivitätslog": "log", "protokoll": "log",
    "dec": "dec", "decisions": "dec", "entscheidungen": "dec", "decision": "dec",
    "board": "board", "status": "board", "statusboard": "board",
    "wrap": "wrap", "transcript": "wrap", "transkript": "wrap", "chat": "wrap", "mitschrift": "wrap",
    "cards": "cards", "karten": "cards", "karte": "cards",
    "ring": "ring", "kringel": "ring",
    "kanban": "kanban", "aufgaben": "kanban", "tasks": "kanban", "todo": "kanban",
}
_STATE_ALIAS = {"open": "open", "show": "open", "auf": "open", "close": "close", "hide": "close",
                "zu": "close", "min": "min", "minimize": "min", "minimized": "min", "klein": "min",
                "medium": "medium", "normal": "medium", "mittel": "medium", "bottom": "medium",
                "large": "large", "big": "large", "gross": "large", "groß": "large", "expanded": "large",
                "max": "max", "maximize": "max", "maximized": "max"}
_PRESET_ALIAS = {"halves": "halves", "haelften": "halves", "hälften": "halves", "halb": "halves",
                 "quarters": "quarters", "viertel": "quarters", "thirds": "thirds", "drittel": "thirds",
                 "dreiteiler": "thirds", "bigmid": "bigmid", "big": "bigmid", "gross-mitte": "bigmid",
                 "groß-mitte": "bigmid", "bar": "bar", "leiste": "bar", "sidebar": "bar"}
_SLOT_ALIAS = {"left": "l", "links": "l", "middle": "m", "mitte": "m", "center": "m", "right": "r",
               "rechts": "r", "bottom": "b", "unten": "b"}


class UiError(ValueError):
    """Ungültiger UI-Befehl (Bridge/MCP: 422 mit dieser Meldung)."""


def _key(v: object) -> str:
    return " ".join(str(v or "").strip().lower().split()).replace(" ", "-")


def _one(v: object, table: dict, allowed: tuple, what: str) -> str:
    k = _key(v)
    k = table.get(k, k)
    if k not in allowed:
        raise UiError(f"{what} must be one of {list(allowed)}")
    return k


def normalize(cmd: object) -> dict:
    """Befehl prüfen und auf die kanonische Form bringen (ohne v/via). UiError bei Fehlern."""
    if not isinstance(cmd, dict):
        raise UiError("invalid ui command")
    c = _key(cmd.get("cmd"))
    if c == "window":
        out = {"cmd": "window", "win": _one(cmd.get("win"), _WIN_ALIAS, WINDOWS, "win"),
               "state": _one(cmd.get("state"), _STATE_ALIAS, STATES, "state")}
        if cmd.get("card") not in (None, ""):   # eine Kanban-Karte groß (nur Ansicht)
            nr = cmd.get("card")
            if out["win"] != "kanban" or isinstance(nr, bool) or not isinstance(nr, int) or not 0 < nr < 10**6:
                raise UiError("card (number) only for win kanban")
            if out["state"] in ("close", "min"):
                raise UiError("card needs state open, medium, large or max")
            out["card"] = nr
        return out
    if c == "layout":
        return {"cmd": "layout", "preset": _one(cmd.get("preset"), _PRESET_ALIAS, PRESETS, "preset")}
    if c == "move":
        win = _one(cmd.get("win"), _WIN_ALIAS, WINDOWS[:4], "win")
        slot = _one(cmd.get("slot"), _SLOT_ALIAS, ALL_SLOTS, "slot")
        out = {"cmd": "move", "win": win, "slot": slot}
        if cmd.get("preset") not in (None, ""):
            p = _one(cmd.get("preset"), _PRESET_ALIAS, PRESETS, "preset")
            if slot not in SLOTS[p]:
                raise UiError(f"slot {slot} does not exist in preset {p} ({list(SLOTS[p])})")
            out["preset"] = p
        return out
    if c == "focus":
        raw = _key(cmd.get("project"))
        if raw in ("all", "alles", "none", "off", "aus", ""):
            return {"cmd": "focus", "project": FOCUS_ALL}
        p = normalize_project(cmd.get("project"))
        if p is None:
            raise UiError("project must be one of voicehook, produkt, kunden, sonstiges, all")
        return {"cmd": "focus", "project": p}
    raise UiError("cmd must be one of window, layout, move, focus")


def packet(cmd: dict, via: str) -> dict:
    """Datenpaket TOPIC_UI v2 aus einem geprüften Befehl."""
    return {"v": 2, **normalize(cmd), "via": via}


# ----- Sprache (deterministisch, DE und EN) ------------------------------------------------
SHORT_MAX = 12
_W = r"[\wäöüß]+"
_WIN_PAT = (
    ("dec", re.compile(r"\b(?:entscheidungen|entscheidungs\s*-?\s*board|decisions?|decision\s*board)\b", re.I)),
    ("log", re.compile(r"\b(?:aktivität(?:en|slog)?|aktivitaet(?:en|slog)?|aktivitätsprotokoll|protokoll|"
                       r"activity(?:\s+(?:log|feed))?|log|feed)\b", re.I)),
    ("board", re.compile(r"\b(?:status\s*-?\s*board|statusboard|statustafel|(?<!kanban[\s-])board|status)\b", re.I)),
    ("wrap", re.compile(r"\b(?:transkript|mitschrift|transcript|chat)\b", re.I)),
    ("cards", re.compile(r"\b(?:karten|karte|cards?)\b", re.I)),
    ("ring", re.compile(r"\b(?:ring|kringel)\b(?![-\s]?lab)", re.I)),
    ("kanban", re.compile(r"\b(?:kanban(?:\s*-?\s*board)?|aufgaben|tasks|to\s*-?\s*dos?)\b", re.I)),
)
_STATE_PAT = (
    ("max", re.compile(r"\b(?:maximier\w*|maximi[sz]e|maximal|maximum|vollbild|full\s*screen|ganz\s+gro(?:ß|ss))\b", re.I)),
    ("large", re.compile(r"\b(?:gro(?:ß|ss)|größer|groesser|big(?:ger)?|large(?:r)?|vergr(?:ö|oe)ßer\w*|enlarge)\b", re.I)),
    ("min", re.compile(r"\b(?:minimier\w*|minimi[sz]e|klein(?:er)?|small(?:er)?|einklappen|collapse)\b", re.I)),
    ("medium", re.compile(r"\b(?:mittel|normal(?:\s+gro(?:ß|ss))?|medium)\b", re.I)),
    ("close", re.compile(r"\b(?:zu|weg|schlie(?:ß|ss)\w*|ausblenden|versteck\w*|close|hide|dismiss|off)\b|\baus\W*$"
                         r"|\bmach\w*\b.*\baus\b|\bblend\w*\b.*\baus\b", re.I)),   # "blende die Mitschrift aus" (Produktentscheidung 19.10.)
    ("open", re.compile(r"\b(?:auf|öffne\w*|oeffne\w*|zeig\w*|einblenden|open|show|display|bring\s+up)\b"
                        r"|\bblend\w*\b.*\bein\b|\b(?:an|ein|on)\W*$", re.I)),
)
_PRESET_PAT = (
    ("thirds", re.compile(r"\b(?:dreiteiler|drittel|dreiteilig|drei\s+spalten|thirds|three\s+columns)\b", re.I)),
    ("quarters", re.compile(r"\b(?:viertel|vierteiler|2\s*(?:x|mal)\s*2|quarters|four\s+tiles)\b", re.I)),
    ("halves", re.compile(r"\b(?:halb\s*(?:/|und)?\s*halb|hälften|haelften|zweiteiler|halves|half\s+and\s+half|split)\b", re.I)),
    ("bigmid", re.compile(r"\b(?:gro(?:ß|ss)\s+(?:in\s+der\s+)?mitte|big\s+(?:in\s+the\s+)?middle|big\s+center)\b", re.I)),
    ("bar", re.compile(r"\b(?:seitenleiste|leiste|sidebar|side\s+bar)\b", re.I)),
)
_SLOT_PAT = (
    ("tl", re.compile(r"\b(?:oben\s+links|top\s+left)\b", re.I)),
    ("tr", re.compile(r"\b(?:oben\s+rechts|top\s+right)\b", re.I)),
    ("bl", re.compile(r"\b(?:unten\s+links|bottom\s+left)\b", re.I)),
    ("br", re.compile(r"\b(?:unten\s+rechts|bottom\s+right)\b", re.I)),
    ("l", re.compile(r"\b(?:nach\s+links|links(?:\s+hin)?|to\s+the\s+left|left)\b", re.I)),
    ("r", re.compile(r"\b(?:nach\s+rechts|rechts(?:\s+hin)?|to\s+the\s+right|right)\b", re.I)),
    ("m", re.compile(r"\b(?:in\s+die\s+mitte|mitte|to\s+the\s+middle|middle|center)\b", re.I)),
    ("b", re.compile(r"\b(?:nach\s+unten|unten|to\s+the\s+bottom|bottom)\b", re.I)),
)
_MOVE_VERB = re.compile(r"\b(?:nach|in\s+die|schieb\w*|setz\w*|leg\w*|pack\w*|verschieb\w*|move|put|to\s+the|oben|unten)\b", re.I)
_LAYOUT_HINT = re.compile(r"\b(?:layout|ansicht|aufteilung|raster|anordnung|view|mach|stell|wechsel|switch|zeig)\w*", re.I)
_FOCUS = re.compile(r"\b(?:nur\s+(?:noch\s+)?|only\s+|fokus\s+(?:auf\s+)?|focus\s+(?:on\s+)?)(.+)$", re.I)
_FOCUS_ALL = re.compile(r"^\W*(?:(?:zeig\w*\s+(?:mir\s+)?(?:wieder\s+)?)?alles(?:\s+wieder)?(?:\s+zeigen)?|"
                        r"(?:show\s+)?(?:me\s+)?everything(?:\s+again)?|fokus\s+(?:aus|weg)|focus\s+off|"
                        r"(?:show\s+)?all\s+(?:projects|again))\W*$", re.I)
_FILLER = frozenset(["bitte", "mal", "mir", "uns", "wir", "doch", "das", "den", "die", "dem", "der", "jetzt", "noch", "wieder", "ok", "okay", "kannst", "du", "könntest", "koenntest", "ich", "will", "möchte", "moechte", "gerne", "gern", "danke", "ja", "hey", "kurz", "schnell", "einmal", "sofort", "und", "auch", "bitteschön", "please", "the", "me", "my", "now", "again", "can", "could", "you", "would", "i", "want", "to", "quickly", "just", "hey", "thanks", "yes", "so", "lass", "let", "us", "make", "mach", "mache", "machen", "stell", "stelle", "wechsel", "wechsle", "switch", "zeig", "zeige", "show", "auf", "als", "ein", "eine", "einen"])


def _words(t: str) -> list[str]:
    return re.findall(_W, t.lower())


def _rest_ok(t: str, pats: list[re.Pattern]) -> bool:
    rest = t
    for p in pats:
        rest = p.sub(" ", rest)
    return all(w in _FILLER for w in _words(rest))


def _parse_one(text: str | None) -> list[dict] | None:
    """Eine kurze Steuerphrase -> [Befehl] (kanonisch, ohne v/via), sonst None. Nur eindeutige
    Fälle: eine Richtung bzw. ein Layout bzw. ein Fokus, sonst nur Füllwörter."""
    if not isinstance(text, str):
        return None
    t = " ".join(re.sub(r"[.!?,;:]+", " ", text.replace("’", "'")).split())
    words = _words(t)
    if not words or len(words) > SHORT_MAX:
        return None
    # Fokus: "zeig mir jetzt nur noch Voicehook", "nur Produkt", "alles"
    if _FOCUS_ALL.search(t):
        return [{"cmd": "focus", "project": FOCUS_ALL}]
    m = _FOCUS.search(t)
    if m:
        p = normalize_project(m.group(1))
        tail = re.sub(r"(?i)\b(?:an|anzeigen|zeigen|sehen|bitte|please)\b", " ", m.group(1))
        if p is not None and len(_words(tail)) <= 3:
            return [{"cmd": "focus", "project": p}]
        return None
    # Layout: "Dreiteiler", "mach Viertel", "Layout groß in der Mitte"
    presets = [k for k, p in _PRESET_PAT if p.search(t)]
    wins = [k for k, p in _WIN_PAT if p.search(t)]
    if len(presets) == 1 and not wins:
        if _rest_ok(t, [dict(_PRESET_PAT)[presets[0]], _LAYOUT_HINT]):
            return [{"cmd": "layout", "preset": presets[0]}]
        return None
    if len(wins) != 1:
        return None
    win = wins[0]
    if "bigmid" in presets:   # "Entscheidungen groß in der Mitte" = das Fenster groß
        t = dict(_PRESET_PAT)["bigmid"].sub(" groß ", t)
    win_pat = dict(_WIN_PAT)[win]
    # Lage: "Aktivität nach links", "Board oben rechts", "Entscheidungen in die Mitte"
    slots = [k for k, p in _SLOT_PAT if p.search(t)]
    if slots and win in WINDOWS[:4] and _MOVE_VERB.search(t):
        slot = slots[0]
        if _rest_ok(t, [win_pat, dict(_SLOT_PAT)[slot], _MOVE_VERB]):
            return [{"cmd": "move", "win": win, "slot": slot}]
        return None
    # Zustand: "mach die Entscheidungen auf/zu/groß", "Transkript minimieren"
    states = [k for k, p in _STATE_PAT if p.search(win_pat.sub(" ", t))]
    if "max" in states:
        states = ["max"]
    elif "large" in states and "open" in states:
        states = ["large"]   # "zeig die Entscheidungen groß"
    elif "min" in states and "close" in states:
        states = ["min"]
    if len(states) != 1:
        return None
    st = states[0]
    if _rest_ok(t, [win_pat, dict(_STATE_PAT)[st], dict(_STATE_PAT)["open"]]):
        return [{"cmd": "window", "win": win, "state": st}]
    return None


_SPLIT = re.compile(r"\s*(?:,|;|\bund\s+dann\b|\bund\b|\bdann\b|\bsowie\b|\band\s+then\b|\band\b|\bthen\b)\s*", re.I)
_PRONOUN = re.compile(r"\b(?:das|dies|dieses|es|den|die|ihn|sie|that|this|it)\b", re.I)
ASK = "ask"   # Rückfrage: welches Fenster ({"cmd": "ask", "state": ...})


def _state_only(clause: str) -> str | None:
    """Teilsatz ohne Fenster, nur Zustand ("und das maximal", "das groß") -> Zustand, sonst None."""
    st = [k for k, p in _STATE_PAT if p.search(clause)]
    if "max" in st:
        st = ["max"]
    elif "large" in st and "open" in st:
        st = ["large"]
    elif "min" in st and "close" in st:
        st = ["min"]
    if len(st) != 1 or not _rest_ok(clause, [dict(_STATE_PAT)[st[0]], dict(_STATE_PAT)["open"], _PRONOUN]):
        return None
    return st[0]


def parse_voice(text: str | None, last_win: str | None = None) -> list[dict] | None:
    """Steuerphrase -> [Befehl, ...] (kanonisch, ohne v/via), sonst None. Auch zusammengesetzt
    ("mach die Aktivität zu und die Entscheidungen groß") und mit Rückbezug ("Aktivität zu und das
    maximal", Live-Bug 19.10. abends): "das" = das zuletzt genannte Fenster, wurde es gerade
    geschlossen, das zuletzt gesteuerte (`last_win`); sonst [{"cmd": "ask", "state": ...}]."""
    one = _parse_one(text)
    if one is not None or not isinstance(text, str):
        return one
    t = " ".join(re.sub(r"[.!?]+", " ", text.replace("’", "'")).split())
    if len(_words(t)) > 2 * SHORT_MAX:
        return None
    clauses = [c for c in _SPLIT.split(t) if c and c.strip()]
    if not 2 <= len(clauses) <= 3:
        return None
    out: list[dict] = []
    named: str | None = None
    for c in clauses:
        cmds = _parse_one(c)
        if cmds is not None:
            out.extend(cmds)
            w = cmds[0].get("win")
            named = w or named
            continue
        st = _state_only(c)
        if st is None:
            return None
        target = named
        if target is not None and out and out[-1].get("win") == target and out[-1].get("state") == "close":
            target = last_win if last_win and last_win != named else None   # gerade zu: nicht dasselbe
        if target is None:
            out.append({"cmd": ASK, "state": st})
            continue
        out.append({"cmd": "window", "win": target, "state": st})
    return out or None


def ask_sentence(state: str) -> str:
    """Kurze Rückfrage, wenn "das" unklar ist."""
    return call_lang.pick(f"Welches Fenster soll {_STATE_DE.get(state, state)}: Aktivität, Entscheidungen, Status oder Mitschrift?",
                          f"Which window should be {_STATE_EN.get(state, state)}: activity, decisions, status or transcript?")


def window_only(text: str | None) -> str | None:
    """Antwort auf die Rückfrage: genau ein Fenster ("die Mitschrift") -> Fenster, sonst None."""
    t = " ".join(re.sub(r"[.!?,;:]+", " ", (text or "").replace("’", "'")).split())
    wins = [k for k, p in _WIN_PAT if p.search(t)]
    if len(wins) != 1 or len(_words(t)) > 4:
        return None
    return wins[0] if _rest_ok(t, [dict(_WIN_PAT)[wins[0]], _PRONOUN]) else None


def looks_like_ui(text: str | None) -> bool:
    """Klingt nach Seitensteuerung (Fenster-/Layout-Wort plus Zustand/Lage/Layout)? Dann antwortet
    Delta selbst (Werkzeug ui), nie "ich bin beschäftigt" und nie an den Agenten."""
    t = text or ""
    win = any(p.search(t) for _k, p in _WIN_PAT) or any(p.search(t) for _k, p in _PRESET_PAT) or bool(
        re.search(r"\b(?:layout|fenster|window|panel)\w*", t, re.I))
    act = any(p.search(t) for _k, p in _STATE_PAT) or any(p.search(t) for _k, p in _SLOT_PAT) or bool(
        re.search(r"\b(?:layout|dreiteiler|viertel|leiste)\b", t, re.I))
    return win and act


# ----- Bestätigung (fester Satz, Delta behauptet nichts Falsches) ------------------------------
_WIN_DE = {"log": ("Aktivität", "ist"), "dec": ("Entscheidungen", "sind"), "board": ("Status", "ist"),
           "wrap": ("Mitschrift", "ist"), "cards": ("Karten", "sind"), "ring": ("Ring", "ist"),
           "kanban": ("Kanban", "ist")}
_WIN_EN = {"log": "Activity", "dec": "Decisions", "board": "Status", "wrap": "Transcript", "cards": "Cards", "ring": "Ring",
           "kanban": "Kanban"}
_STATE_DE = {"open": "auf", "close": "zu", "min": "klein", "medium": "mittel", "large": "groß", "max": "groß"}
_STATE_EN = {"open": "open", "close": "closed", "min": "small", "medium": "medium", "large": "large", "max": "large"}
_PRESET_DE = {"halves": "Halb und halb", "quarters": "Viertel", "thirds": "Dreiteiler", "bigmid": "Groß in der Mitte", "bar": "Leiste"}
_PRESET_EN = {"halves": "Half and half", "quarters": "Quarters", "thirds": "Thirds", "bigmid": "Big in the middle", "bar": "Side bar"}
_SLOT_DE = {"l": "links", "m": "in der Mitte", "r": "rechts", "b": "unten", "tl": "oben links", "tr": "oben rechts",
            "bl": "unten links", "br": "unten rechts", "main": "im Hauptfeld", "side": "in der Leiste"}
_SLOT_EN = {"l": "on the left", "m": "in the middle", "r": "on the right", "b": "at the bottom", "tl": "top left",
            "tr": "top right", "bl": "bottom left", "br": "bottom right", "main": "in the main area", "side": "in the side bar"}


def _confirm_one(c: dict, en: bool) -> str:
    if c["cmd"] == "window" and c["win"] == "ring":
        on = c["state"] not in ("close", "min")
        return ("Ring on" if on else "Ring off") if en else ("Ring an" if on else "Ring aus")
    if c["cmd"] == "window" and c.get("card"):
        return f"Kanban, card {c['card']}" if en else f"Kanban, Karte {c['card']}"
    if c["cmd"] == "window":
        name = _WIN_EN[c["win"]] if en else _WIN_DE[c["win"]][0]
        return f"{name} {(_STATE_EN if en else _STATE_DE)[c['state']]}"
    if c["cmd"] == "layout":
        return f"Layout {(_PRESET_EN if en else _PRESET_DE)[c['preset']]}"
    if c["cmd"] == "move":
        name = _WIN_EN[c["win"]] if en else _WIN_DE[c["win"]][0]
        return f"{name} {(_SLOT_EN if en else _SLOT_DE)[c['slot']]}"
    if c.get("project") == FOCUS_ALL:
        return "Showing everything" if en else "Wieder alles"
    return f"Only {project_label(c['project'], True)}" if en else f"Nur {project_label(c['project'])}"


def kanban_guest() -> str:
    """Fester Satz, wenn kein Konto-Inhaber im Raum ist (Gastseite ohne Kanban): Delta sagt ihn."""
    return call_lang.pick("Das Kanban sieht nur der Inhaber.", "Only the account owner can see the Kanban.")


def is_kanban(c: dict) -> bool:
    return c.get("cmd") == "window" and c.get("win") == "kanban"


def confirm(cmds: list[dict]) -> str:
    """Kurze feste Bestätigung in 2 bis 4 Wörtern je Befehl ("Aktivität zu, Mitschrift groß."),
    Live-Feedback Produktentscheidung 19.10. abends."""
    en = call_lang.is_en()
    parts = [_confirm_one(c, en) for c in cmds if c.get("cmd") != ASK]
    return (", ".join(parts) + ".") if parts else ""
