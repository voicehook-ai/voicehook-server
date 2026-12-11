"""Status-Board des Agenten im Raum (operator.status, Produktentscheidung 02.10.2026).

Der Agent schickt bei jedem Taskwechsel das GANZE Board {doing, open[], done[], faq[]};
es ersetzt das vorherige an einem festen Platz in Deltas Instructions (nie anhängen,
damit der Kontext nicht wächst). Hartes Gesamtbudget board_budget() Zeichen (Default
BOARD_BUDGET = 2000, Env VOICEHOOK_BOARD_BUDGET, Normal und Live): zuerst fallen erledigte
Tasks weg, dann offene, zuletzt wird `doing` gekürzt.

Pull: fragt der Nutzer Delta nach dem Stand, schickt der Worker operator.status_request
an den Agenten (Code entscheidet per Muster, nicht das Modell).
"""

from __future__ import annotations

import os
import re

from . import lang as call_lang
from .entrymeta import board_entries, board_meta_list, board_meta_text
from .guide import cap_ref

BOARD_BUDGET = 2000    # Zeichen über doing + open + done (Produktentscheidung 02.10.: 600 war zu knapp)
DOING_MAX = 400        # doing: Zwischenstand + ETA (Produktentscheidung 02.10.: 120 war zu knapp)
ITEM_MAX = 200         # ein Listeneintrag (offen/erledigt)
LIST_MAX = 10          # Einträge je Liste vor der Budget-Kappung
FAQ_MAX = 6            # faq: Paare Frage -> kurze Antwort (Produktentscheidung 02.10.)
FAQ_ITEM_MAX = 200     # je Frage und je Antwort
_DONE_WORDS = {"fertig", "done", "erledigt", "nichts", "-", "nothing", "finished"}


def _clean(v: object, cap: int = ITEM_MAX) -> str:
    s = "".join(" " if ch.isspace() else ch for ch in str(v or "") if ch.isspace() or ch.isprintable())
    s = " ".join(s.split())
    return s[:cap].rstrip()


def _items(v: object) -> list[str]:
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        return []
    return [c for c in (_clean(x) for x in v[:LIST_MAX]) if c]


def entry_text(v: object) -> str:
    """Text eines Listeneintrags: String oder Objekt {text, proof?, card?} (done-Einträge, Konto-
    Kanban, kanban-schnittstellen.md Abschnitt 4); andere Typen sind leer, nie ihr repr."""
    if isinstance(v, dict):
        v = v.get("text")
    return _clean(v) if isinstance(v, str) else ""


def _indexed(v: object) -> list[tuple[int, str]]:
    """Wie _items, mit dem Index im Paket (meta-Listen der CLI sind parallel zu open/done)."""
    if isinstance(v, (str, dict)):
        v = [v]
    if not isinstance(v, list):
        return []
    return [(i, c) for i, c in ((i, entry_text(x)) for i, x in enumerate(v[:LIST_MAX])) if c]


def board_budget() -> int:
    """VOICEHOOK_BOARD_BUDGET (Default BOARD_BUDGET); ungültig oder <= 0 -> Default."""
    try:
        n = int(os.environ.get("VOICEHOOK_BOARD_BUDGET", BOARD_BUDGET))
    except (TypeError, ValueError):
        return BOARD_BUDGET
    return n if n > 0 else BOARD_BUDGET


def _faq(v: object) -> list[dict]:
    """faq: [{q, a}] (auch [[q, a]] oder "q::a"), höchstens FAQ_MAX Paare, je 200 Zeichen."""
    if not isinstance(v, list):
        return []
    out = []
    for x in v:
        if isinstance(x, dict):
            q, a = x.get("q", x.get("question")), x.get("a", x.get("answer"))
        elif isinstance(x, (list, tuple)) and len(x) == 2:
            q, a = x
        elif isinstance(x, str) and "::" in x:
            q, a = x.split("::", 1)
        else:
            continue
        q, a = _clean(q, FAQ_ITEM_MAX), _clean(a, FAQ_ITEM_MAX)
        if q and a:
            out.append({"q": q, "a": a})
        if len(out) >= FAQ_MAX:
            break
    return out


def _size(b: dict) -> int:
    return (len(b["doing"]) + sum(len(x) for x in b["open"]) + sum(len(x) for x in b["done"])
            + sum(len(f["q"]) + len(f["a"]) for f in b.get("faq", [])))


SUB_MAX = 64   # Helfer-Board (sub): CLI bis 40, Server-Relay "<Label>: <from>" bis 64
# Zustand einer Helfer-Session (Produktentscheidung 19.10.2026): liest die CLI direkt aus den Claude-Code-
# Hooks (voicehook-agent 0.19.0), nie aus dem, was der Agent schreibt. Die Seite zeigt ihn als
# Pille je Session, Delta in der Helfer-Übersicht. "wartet" (CLI 0.21.2): nur eine Warte-/Poll-
# Schleife läuft (vh-helper next, sleep, until-Schleife, Monitor), keine echte Arbeit.
HELPER_STATES = ("arbeitet", "wartet", "frage", "leerlauf", "problem")


def board_state(payload: object) -> str | None:
    """`state` eines Helfer-Boards (operator.status mit sub), sonst None (fehlt/ungültig)."""
    v = payload.get("state") if isinstance(payload, dict) else None
    return v if isinstance(v, str) and v in HELPER_STATES else None


def board_sub(payload: object) -> str | None | bool:
    """`sub` eines operator.status (Produktentscheidung 19.10.): eigenes Board je (Identität, sub) für eine
    Helfer-Session. None = kein sub (Haupt-Board), False = ungültig (Paket verwerfen), sonst
    der Absender als eine Zeile, gescrubbt wie Activity, 1-SUB_MAX Zeichen."""
    if not isinstance(payload, dict) or "sub" not in payload:
        return None
    v = payload.get("sub")
    s = " ".join(v.split()) if isinstance(v, str) else ""
    if not s or len(s) > SUB_MAX:
        return False
    from .activity import scrub  # noqa: PLC0415

    return scrub(s)


def normalize_board(payload: object) -> dict | None:
    """operator.status-Payload -> {doing, open, done} im Budget, oder None (löschen).

    Akzeptiert das Board als Dict und die Kurzform {"text": "..."} (= doing).
    Leer oder doing "fertig" ohne offene/erledigte Tasks löscht das Board.
    """
    if not isinstance(payload, dict):
        return None
    doing = _clean(payload.get("doing", payload.get("text", "")), DOING_MAX)
    open_, done = _indexed(payload.get("open")), _indexed(payload.get("done"))
    b = {"doing": doing, "open": [t for _i, t in open_], "done": [t for _i, t in done]}
    # Kontext und Folgefragen je Eintrag (entrymeta.py, CLI 0.21.4): an den Text des Eintrags
    # gebunden, damit die Budget-Kappung unten sie nicht verschiebt; nur für Delta
    entries = board_entries(payload, doing, open_, done)
    faq = _faq(payload.get("faq"))
    if faq:
        b["faq"] = faq
    if b["doing"].lower().rstrip(".!") in _DONE_WORDS:
        b["doing"] = ""
    if not (b["doing"] or b["open"] or b["done"] or faq):
        return None
    budget = board_budget()
    while _size(b) > budget and b.get("faq"):
        b["faq"].pop()             # faq zuerst (Produktentscheidung 02.10.), hinterste Frage zuerst
    if "faq" in b and not b["faq"]:
        del b["faq"]
    while _size(b) > budget and b["done"]:
        b["done"].pop(0)           # älteste erledigte zuerst
    while _size(b) > budget and b["open"]:
        b["open"].pop()            # hinterste offene zuerst
    if _size(b) > budget:
        b["doing"] = b["doing"][:budget].rstrip()
    meta = board_meta_list(entries, b) if entries else []
    if meta:
        b["meta"] = meta
    return b


def board_block(board: dict | None, nom: str, *, rules: bool = True, seen: set | None = None) -> str:
    """Fester Instructions-Abschnitt; leer ohne Board. `nom` = Name oder "dein Agent". rules=False:
    nur Daten mit kurzem Kopf, die Regeln (Wissen statt Sprechformel, FAQ, Erledigt-Regel, dritte
    Person) stehen einmal im festen Kopf (awareness.snapshot_rules); gleiche FAQ-Paare stehen nur
    einmal (`seen`: Hashes über alle Boards eines Kontexts)."""
    if not board:
        return ""
    # Neutraler Wissensblock, keine Sprechformel: "Kurz Moment, {Name} {doing}." las Delta
    # roh vor ("Kurz Moment, Claude Claude baut gerade ...", Produktentscheidung 02.10.).
    who = cap_ref(nom)
    from . import solo as solo_mode  # noqa: PLC0415

    if solo_mode.first_person():
        return _board_block_solo(board)
    if not rules:
        return _board_block_data(_dedupe_faq(board, set() if seen is None else seen), who)
    return _board_block_third(board, who, rules=rules)


def _faq_key(f: object) -> str | None:
    if not isinstance(f, dict):
        return None
    import hashlib  # noqa: PLC0415

    norm = " ".join(f"{f.get('q', '')}|{f.get('a', '')}".lower().split())
    return hashlib.sha1(norm.encode()).hexdigest()


def _dedupe_faq(board: dict, seen: set) -> dict:
    """Kopie des Boards, in der jedes FAQ-Paar (Board-FAQ und Hintergrund je Eintrag) nur einmal
    vorkommt; `seen` wird fortgeschrieben (mehrere Agenten mit gleicher FAQ)."""
    def keep(faq: object) -> list:
        out = []
        for f in faq if isinstance(faq, list) else []:
            k = _faq_key(f)
            if k is None or k in seen:
                continue
            seen.add(k)
            out.append(f)
        return out
    b = dict(board)
    b["faq"] = keep(board.get("faq"))
    if isinstance(board.get("meta"), list):
        b["meta"] = [{**m, "faq": keep(m.get("faq"))} if isinstance(m, dict) and m.get("faq") else m
                     for m in board["meta"]]
    return b


def _board_block_data(board: dict, who: str) -> str:
    """Status eines Agenten nur als Daten (Regeln im festen Kopf)."""
    en = call_lang.is_en()
    fields = []
    if board.get("doing"):
        fields.append(("doing now: " if en else "macht gerade: ") + board["doing"].rstrip("."))
    if board.get("open"):
        fields.append(("open: " if en else "offen: ") + ", ".join(x.rstrip(".") for x in board["open"]))
    if board.get("done"):
        fields.append(("done: " if en else "erledigt: ") + ", ".join(x.rstrip(".") for x in board["done"]))
    out = ""
    if fields:
        out = (f" Status of {who}: " if en else f" Status von {who}: ") + "; ".join(fields) + "."
    if board.get("faq"):
        out += ((f" Likely questions and answers from {who}: " if en else
                 f" Wahrscheinliche Fragen und Antworten von {who}: ") + " ".join(
            (f"Question: {f['q'].rstrip('?')}? Answer: {f['a'].rstrip('.')}." if en else
             f"Frage: {f['q'].rstrip('?')}? Antwort: {f['a'].rstrip('.')}.") for f in board["faq"]))
    return out + board_meta_text(board, en=en)


def board_rules(*, en: bool) -> str:
    """Regeln der Agenten-Status und -Protokolle für den festen Kopf (statt je Agent im Block)."""
    if en:
        return (" A \"Status of <name>\" replaces any earlier status of that agent; it is knowledge, phrase "
                "your own natural sentences from it. Likely questions and answers belong to the status: if "
                "the user asks something like that, answer directly from them. A log \"Recently <name> did\" "
                "(latest work steps, oldest first, replaces any earlier one) is part of the status: from it "
                "you may tell what that agent is doing, always briefly summarized and concise, in the user's "
                "language, only what is written there, without exaggerating, no tool names, no times, never "
                "read a line out verbatim; if the user asks what it is doing, answer from the newest line, "
                "even if the status has no \"doing now\". Always speak about other agents and helpers in the "
                "third person, never as I.")
    return (" Ein \"Status von <Name>\" ersetzt jeden früheren Stand dieses Agenten; er ist Wissen, daraus "
            "formulierst du eigene, natürliche Sätze. Wahrscheinliche Fragen und Antworten gehören zum Status: "
            "fragt der Nutzer so etwas, antworte direkt daraus. Ein Protokoll \"Zuletzt hat <Name> gemacht\" "
            "(letzte Arbeitsschritte, älteste zuerst, ersetzt jedes frühere) gehört zum Status: daraus darfst "
            "du erzählen, was dieser Agent gerade macht, immer kurz zusammengefasst und bündig, in der Sprache "
            "des Nutzers, nur was dort steht, ohne zu übertreiben, keine Tool-Namen, keine Uhrzeiten, nie eine "
            "Zeile wörtlich vorlesen; fragt der Nutzer, was er gerade macht, antworte aus der neuesten Zeile, "
            "auch wenn im Status kein \"macht gerade\" steht. Von anderen Agenten und Helfern sprichst du "
            "immer in der dritten Person, nie als ich.")


def helper_board_block(board: dict | None, sub: str) -> str:
    """Board einer Helfer-Session (operator.status mit sub, Produktentscheidung 19.10.): immer dritte Person
    mit Absender "Helfer <sub>", auch im Solo-Modus; leer ohne Board."""
    from .helpers import helper_name  # noqa: PLC0415

    if not board:
        return ""
    n = helper_name(sub)
    return _board_block_third(board, call_lang.pick(f"Helfer {n}", f"helper {n}"))


def _board_block_third(board: dict, who: str, *, rules: bool = True) -> str:
    if call_lang.is_en():
        return _board_block_en(board, who, rules=rules)
    fields = []
    if board["doing"]:
        fields.append(f"macht gerade: {board['doing'].rstrip('.')}")
    if board["open"]:
        fields.append("offen: " + ", ".join(x.rstrip(".") for x in board["open"]))
    if board["done"]:
        fields.append("erledigt: " + ", ".join(x.rstrip(".") for x in board["done"]))
    out = ""
    if fields:
        out = (f" Status von {who} (ersetzt jeden früheren Stand; Wissen, daraus formulierst du "
               f"eigene, natürliche Sätze): " + "; ".join(fields) + ".")
    if board.get("faq"):
        out += (f" Wahrscheinliche Fragen und Antworten von {who} (gehört zum Status; fragt der "
                "Nutzer so etwas, antworte direkt daraus): " + " ".join(
                    f"Frage: {f['q'].rstrip('?')}? Antwort: {f['a'].rstrip('.')}." for f in board["faq"]))
    out += board_meta_text(board, en=False)
    if fields and rules:
        out += " " + done_rule(solo=False)
    return out + f" Sprich von {who} immer in der dritten Person, nie als ich."


# Grounding "nur erledigt ist fertig" (Produktentscheidung 18.10., Live-Call: doing "CI für PR 409 läuft
# gerade" wurde zu "PR 409 ist durch und grün", doing "schließt die 2 offenen Demo-Positionen"
# zu "Ich habe sie geschlossen"). Gilt im Board-Block, im Solo-Kern und im Streaming.
DONE_RULE = ("Was unter {doing} oder offen steht, ist nicht fertig: sag es in der Gegenwart "
             "oder als Plan (z. B. \"{ich} dran\", \"läuft noch\"), nie in der Vergangenheit. "
             "Fertig ist nur, was wörtlich unter erledigt steht; grün, durch, gemergt, deployt "
             "oder geschlossen nennst du etwas nur, wenn genau das unter erledigt steht.")
DONE_RULE_EN = ("Anything under doing now or open is not finished: say it in the present or as a "
                "plan (e.g. \"{ich} on it\", \"still running\"), never in the past tense. Only "
                "what literally stands under done is finished; call something green, passed, "
                "merged, deployed or closed only if exactly that stands under done.")


def done_rule(*, solo: bool) -> str:
    """Die feste Regel in Call-Sprache; solo = Ich-Form, sonst dritte Person."""
    if call_lang.is_en():
        return DONE_RULE_EN.format(ich="I'm" if solo else "they're")
    return DONE_RULE.format(doing="machst gerade" if solo else "macht gerade",
                            ich="ich bin" if solo else "ist")


def _board_block_en(board: dict, who: str, *, rules: bool = True) -> str:
    fields = []
    if board["doing"]:
        fields.append(f"doing now: {board['doing'].rstrip('.')}")
    if board["open"]:
        fields.append("open: " + ", ".join(x.rstrip(".") for x in board["open"]))
    if board["done"]:
        fields.append("done: " + ", ".join(x.rstrip(".") for x in board["done"]))
    out = ""
    if fields:
        out = (f" Status of {who} (replaces any earlier status; knowledge, phrase your own "
               f"natural sentences from it): " + "; ".join(fields) + ".")
    if board.get("faq"):
        out += (f" Likely questions and answers from {who} (part of the status; if the user "
                "asks something like this, answer directly from it): " + " ".join(
                    f"Question: {f['q'].rstrip('?')}? Answer: {f['a'].rstrip('.')}." for f in board["faq"]))
    out += board_meta_text(board, en=True)
    if fields and rules:
        out += " " + done_rule(solo=False)
    return out + f" Always speak about {who} in the third person, never as I."


def _board_block_solo(board: dict) -> str:
    """Solo (solo.py): dein eigener Status, Ich-Form; nur noch nicht Vorgelesenes (ReadOnce)."""
    en = call_lang.is_en()
    fields = []
    if board.get("doing"):
        fields.append(("doing now: " if en else "machst gerade: ") + board["doing"].rstrip("."))
    if board.get("open"):
        fields.append(("open: " if en else "offen: ") + ", ".join(x.rstrip(".") for x in board["open"]))
    if board.get("done"):
        fields.append(("done: " if en else "erledigt: ") + ", ".join(x.rstrip(".") for x in board["done"]))
    out = ""
    if fields:
        out = ((" Your status (new, not read out yet; phrase it in first person, as I): "
                if en else
                " Dein Status (neu, noch nicht vorgelesen; erzähl es in der Ich-Form): ")
               + "; ".join(fields) + ".")
    if board.get("faq"):
        out += ((" Likely questions and your answers (part of the status): " if en else
                 " Wahrscheinliche Fragen und deine Antworten (gehört zum Status): ") + " ".join(
            (f"Question: {f['q'].rstrip('?')}? Answer: {f['a'].rstrip('.')}." if en else
             f"Frage: {f['q'].rstrip('?')}? Antwort: {f['a'].rstrip('.')}.") for f in board["faq"]))
    out += board_meta_text(board, en=en)
    if fields:
        out += " " + done_rule(solo=True)
    return out


def status_sentence(board: dict | None, nom: str) -> str | None:
    """Ein gesprochener Satz zum neuen Stand (Antwort auf eine Nachfrage). Solo: Ich-Form."""
    if not board or not board["doing"]:
        return None
    from . import solo as solo_mode  # noqa: PLC0415

    if solo_mode.first_person():
        doing = board["doing"].strip().rstrip(".")
        if call_lang.is_en():
            return f"Right now I'm on this: {doing}."
        return f"Ich bin gerade dran: {doing}."
    doing = board["doing"].rstrip(".")
    who = cap_ref(nom)
    if doing.lower().startswith(nom.lower()):    # "Claude baut ..." nicht zu "Claude Claude"
        doing = doing[len(nom):].lstrip(" ,:")
    return f"{who} {doing}."


# Nachfrage nach dem Stand des Agenten (deutsch, umgangssprachlich).
_STATUS_Q = re.compile(
    r"\bwas\s+(?:macht|tut|treibt)\s+(?:\w+\s+){0,2}(?:gerade|grad|eigentlich|jetzt|da)\b"
    r"|\bwie\s+weit\s+(?:bist|ist|seid|sind)\b"
    r"|\b(?:wie\s+ist\s+der|was\s+ist\s+der|gib\s+mir\s+den|und\s+der)\s+(?:stand|status)\b"
    r"|\bwo\s+(?:stehst|steht)\s+(?:du|\w+)\b"
    r"|\b(?:status|zwischenstand|fortschritt)\s*\??\s*$"
    # Englisch (Call-Sprache en)
    r"|\bwhat\s+(?:is|'s)\s+(?:\w+\s+){0,2}(?:doing|working\s+on|up\s+to)\b"
    r"|\bwhat\s*'s\s+(?:\w+\s+){0,2}(?:doing|working\s+on|up\s+to)\b"
    r"|\bhow\s+far\s+(?:along\s+)?(?:is|are)\b|\bhow\s+(?:is|'s)\s+it\s+going\b"
    r"|\b(?:what\s*(?:is|'s)\s+the|give\s+me\s+(?:a|the)|any)\s+(?:status|update|progress)\b"
    r"|\bwhere\s+(?:are|is)\s+(?:you|\w+)\s+(?:at|with)\b"
    r"|^\W*(?:any\s+)?(?:update|progress)\W*$",
    re.IGNORECASE,
)


# Solo (solo.py): der Nutzer spricht den Agenten mit du an ("was machst du gerade").
_STATUS_Q_SOLO = re.compile(
    r"\bwas\s+(?:machst|tust|treibst)\s+du\b|\bworan\s+(?:arbeitest|sitzt)\s+du\b"
    r"|\bwhat\s+are\s+you\s+(?:doing|working\s+on|up\s+to)\b|\bwhat\s*'re\s+you\s+doing\b",
    re.IGNORECASE,
)


def is_status_question(text: str) -> bool:
    if _STATUS_Q.search(text or ""):
        return True
    from . import solo as solo_mode  # noqa: PLC0415

    return solo_mode.first_person() and bool(_STATUS_Q_SOLO.search(text or ""))
