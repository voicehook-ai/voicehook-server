"""Kontext und Folgefragen je Eintrag (Produktentscheidung 20.10.2026, CLI voicehook-agent 0.21.4).

Jeder Status-Eintrag (doing, offen, erledigt), jede Aktivitätszeile und jede Entscheidung darf
verborgenes Material für Delta tragen: `context` (was, warum, Stand; bis CONTEXT_MAX Zeichen) und
`faq` (die wahrscheinlichsten Rückfragen mit vorbereiteter Antwort, [{q, a}], höchstens FAQ_MAX
Paare, je FAQ_CHARS Zeichen). Feldnamen exakt wie die CLI (relay.item_meta / clean_board_meta):

    operator.status    {doing, open[], done[], meta?: {doing?: {context?, faq?},
                                                       open?: [{..}], done?: [{..}]}}
                       (Listen in meta parallel zu open/done)
    operator.activity  {lines[], meta?: [{context?, faq?}, ...]}   (parallel zu lines)
    decide             {question, ..., context?, faq?: [{q, a}]}

Der Mensch sieht nichts davon (die Seite rendert meta nicht, Item.public ohne faq); Delta bekommt
es als Hintergrund-Abschnitt in seine Instructions (meta_text). Pflicht (CLI 0.21.4): fehlt
context oder fehlen die drei faq an einer Entscheidung oder einem Status-Eintrag, antwortet der
Server mit `warnings` im Ergebnis, nie mit einem Fehler (ein Call läuft).

Datenschutz: context und faq sind Gesprächsinhalte und kommen NIE ins Log; Texte werden wie
Activity gescrubbt (activity.scrub).
"""

from __future__ import annotations

import os

CONTEXT_MAX = 2000      # CLI relay.ITEM_CONTEXT_MAX
FAQ_MAX = 3             # CLI relay.ITEM_FAQ_MAX
FAQ_CHARS = 200         # CLI relay.FAQ_CHARS, je Frage und je Antwort
META_KINDS = ("doing", "open", "done")
META_BUDGET = 4000      # Zeichen Hintergrund je Board bzw. Feed in Deltas Instructions
LABEL_MAX = 30          # Eintrag in einer Warnung (wie CLI missing_meta)
WARN_ITEMS = 5

WARNING = ("context/faq missing for: {items}. Every decision and every status entry carries "
           "context (what, why, current state) and the 3 most likely follow-up questions with "
           "prepared answers (faq [{{q, a}}] x3); no answer yet: say who works on it and an ETA "
           "(\"in progress with <name>, result in about 10 min\"). The voicebot answers the "
           "person's follow-up questions from it.")


class MetaError(ValueError):
    """Ungültiges meta/context/faq (HTTP: 422). Meldung ohne Inhalte."""


def meta_budget() -> int:
    """VOICEHOOK_META_BUDGET (Default META_BUDGET); ungültig oder <= 0 -> Default."""
    try:
        n = int(os.environ.get("VOICEHOOK_META_BUDGET", META_BUDGET))
    except (TypeError, ValueError):
        return META_BUDGET
    return n if n > 0 else META_BUDGET


def _norm(v: object) -> str:
    """Eine Zeile, nur druckbare Zeichen (Länge wie die CLI: nach dem Zusammenziehen)."""
    s = "".join(" " if ch.isspace() else ch for ch in str(v or "") if ch.isspace() or ch.isprintable())
    return " ".join(s.split())


def _scrub(t: str) -> str:
    from .activity import scrub  # noqa: PLC0415

    return scrub(t)


# ---- streng (HTTP: Bridge, MCP, Relay) --------------------------------------------- #
def check_faq(v: object, field_name: str = "faq") -> list[dict]:
    """faq [{q, a}] streng: Liste, höchstens FAQ_MAX Paare, q und a Text 1..FAQ_CHARS. Sonst
    MetaError (nie still gekürzt). None -> []."""
    if v is None:
        return []
    if not isinstance(v, list):
        raise MetaError(f"{field_name}: list of {{q, a}}")
    if len(v) > FAQ_MAX:
        raise MetaError(f"{field_name}: max {FAQ_MAX} pairs")
    out = []
    for f in v:
        if not isinstance(f, dict) or not isinstance(f.get("q"), str) or not isinstance(f.get("a"), str):
            raise MetaError(f"{field_name}: each item {{q, a}} with text")
        q, a = _norm(f["q"]), _norm(f["a"])
        if not q or not a:
            raise MetaError(f"{field_name}: q and a must not be empty")
        if len(q) > FAQ_CHARS or len(a) > FAQ_CHARS:
            raise MetaError(f"{field_name}: q and a max {FAQ_CHARS} characters each")
        out.append({"q": _scrub(q), "a": _scrub(a)})
    return out


def check_context(v: object, field_name: str = "context", limit: int = CONTEXT_MAX) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str):
        raise MetaError(f"{field_name}: text")
    t = _norm(v)
    if len(t) > limit:
        raise MetaError(f"{field_name}: max {limit} characters")
    return _scrub(t) or None


def check_ttl(v: object, field_name: str = "ttl_s") -> float | None:
    """ttl_s eines Board-Eintrags (Board-Hygiene, Produktentscheidung 26.10.): optional, Sekunden > 0 ab dem ersten
    Auftauchen des Eintrags; danach ausgeblendet. Kein Default, keine Obergrenze."""
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v <= 0 or v == float("inf"):
        raise MetaError(f"{field_name}: number of seconds > 0")
    return float(v)


def check_meta(obj: object, where: str = "meta", *, ttl: bool = False) -> dict:
    """{context?, faq?, ttl_s?} eines Eintrags streng -> bereinigt ({} ohne Inhalt); sonst MetaError.
    ttl_s nur an Status-Board-Einträgen (ttl=True), nicht an Feed-Zeilen."""
    if obj is None:
        return {}
    # card (nur Board-Einträge): Kanban-Kartennummer, die die CLI ab 0.33.0 mitschickt (Hausmeister);
    # geprüft und nicht weitergereicht. Vorher 422 auf jedes Hausmeister-Board (Bug 28.10.).
    allowed = {"context", "faq", "ttl_s", "card"} if ttl else {"context", "faq"}
    if not isinstance(obj, dict) or set(obj) - allowed:
        raise MetaError(f"{where}: object {{context?, faq?{', ttl_s?, card?' if ttl else ''}}}")
    card = obj.get("card")
    if card is not None and (isinstance(card, bool) or not isinstance(card, int) or card < 1):
        raise MetaError(f"{where}.card: Kanban card number >= 1")
    return _pack(check_context(obj.get("context"), f"{where}.context"),
                 check_faq(obj.get("faq"), f"{where}.faq"),
                 check_ttl(obj.get("ttl_s"), f"{where}.ttl_s") if ttl else None)


def check_board_meta(meta: object, board: dict) -> dict | None:
    """Board-meta {doing?, open?, done?} streng (Listen höchstens so lang wie die des Boards)."""
    if meta is None:
        return None
    if not isinstance(meta, dict) or set(meta) - set(META_KINDS):
        raise MetaError("meta: object {doing?, open?, done?}")
    out: dict = {}
    if meta.get("doing") is not None:
        out["doing"] = check_meta(meta["doing"], "meta.doing", ttl=True)
    for k in ("open", "done"):
        v = meta.get(k)
        if v is None:
            continue
        items = board.get(k) if isinstance(board.get(k), list) else []
        if not isinstance(v, list) or len(v) > len(items):
            raise MetaError(f"meta.{k}: list aligned with {k} (max {len(items)} items)")
        out[k] = [check_meta(x, f"meta.{k}", ttl=True) for x in v]
    return out


# ---- nachsichtig (Datenkanal: kein Rückweg für einen Fehler) ------------------------ #
def clean_faq(v: object) -> list[dict]:
    if not isinstance(v, list):
        return []
    out = []
    for f in v:
        if not isinstance(f, dict):
            continue
        q, a = _norm(f.get("q"))[:FAQ_CHARS].rstrip(), _norm(f.get("a"))[:FAQ_CHARS].rstrip()
        if q and a:
            out.append({"q": _scrub(q), "a": _scrub(a)})
        if len(out) >= FAQ_MAX:
            break
    return out


def clean_meta(obj: object, *, ttl: bool = False) -> dict:
    """{context?, faq?, ttl_s?} eines Eintrags nachsichtig: gekappt statt abgelehnt, {} ohne Inhalt.
    ttl_s nur mit ttl=True (Status-Board-Einträge), ungültig = weggelassen."""
    if not isinstance(obj, dict):
        return {}
    ctx = obj.get("context")
    ctx = _scrub(_norm(ctx)[:CONTEXT_MAX].rstrip()) if isinstance(ctx, str) else ""
    t = None
    if ttl:
        try:
            t = check_ttl(obj.get("ttl_s"))
        except MetaError:
            t = None
    return _pack(ctx or None, clean_faq(obj.get("faq")), t)


def _pack(ctx: str | None, faq: list[dict], ttl_s: float | None = None) -> dict:
    out: dict = {}
    if ctx:
        out["context"] = ctx
    if faq:
        out["faq"] = faq
    if ttl_s:
        out["ttl_s"] = ttl_s
    return out


def board_entries(payload: dict, doing: str, open_: list[tuple[int, str]],
                  done: list[tuple[int, str]]) -> dict[tuple[str, str], dict]:
    """meta eines operator.status -> {(kind, Eintragstext): {context?, faq?}}. open_/done =
    (Index im Paket, bereinigter Text) der übernommenen Einträge."""
    meta = payload.get("meta") if isinstance(payload, dict) else None
    if not isinstance(meta, dict):
        return {}
    out: dict[tuple[str, str], dict] = {}
    if doing:
        m = clean_meta(meta.get("doing"), ttl=True)
        if m:
            out[("doing", doing)] = m
    for kind, items in (("open", open_), ("done", done)):
        lst = meta.get(kind)
        if not isinstance(lst, list):
            continue
        for i, text in items:
            m = clean_meta(lst[i], ttl=True) if i < len(lst) else {}
            if m:
                out[(kind, text)] = m
    return out


def board_meta_list(entries: dict[tuple[str, str], dict], board: dict) -> list[dict]:
    """Gespeicherte Form im normalisierten Board: [{kind, item, context?, faq?}] nur für Einträge,
    die das Budget überlebt haben, Reihenfolge doing, offen, erledigt."""
    out = []
    for kind in META_KINDS:
        if kind == "doing":
            items = [board["doing"]] if board.get("doing") else []
        else:
            items = board.get(kind) or []
        for text in items:
            m = entries.get((kind, text))
            if m:
                out.append({"kind": kind, "item": text, **m})
    return out


def wire_board_meta(board: dict) -> dict | None:
    """Normalisiertes Board -> meta im Paketformat {doing?, open?, done?} (parallel zu den
    Listen), für Pakete, die der Server selbst publiziert (Relay-Helfer)."""
    lst = board.get("meta") if isinstance(board.get("meta"), list) else []
    if not lst:
        return None
    by = {(e.get("kind"), e.get("item")): {k: e[k] for k in ("context", "faq", "ttl_s") if e.get(k)} for e in lst}
    out: dict = {}
    if board.get("doing") and by.get(("doing", board["doing"])):
        out["doing"] = by[("doing", board["doing"])]
    for k in ("open", "done"):
        ms = [by.get((k, t)) or {} for t in board.get(k) or []]
        if any(ms):
            out[k] = ms
    return out or None


def activity_meta(payload: object, lines: list[str] | None) -> dict[str, dict]:
    """operator.activity meta (parallel zu payload.lines) -> {bereinigte Zeile: {context?, faq?}}
    für die Zeilen, die normalize_activity behalten hat."""
    if not isinstance(payload, dict) or not lines:
        return {}
    raw, meta = payload.get("lines"), payload.get("meta")
    if isinstance(raw, str):
        raw = raw.splitlines()
    if not isinstance(raw, list) or not isinstance(meta, list):
        return {}
    from .activity import _clean  # noqa: PLC0415

    keep = set(lines)
    out: dict[str, dict] = {}
    for i, x in enumerate(raw):
        if i >= len(meta):
            break
        c = _clean(x)
        if c in keep:
            m = clean_meta(meta[i])
            if m:
                out[c] = m
    return out


# ---- Pflicht: Warnung an den Agenten ------------------------------------------------ #
def _short(t: str) -> str:
    t = " ".join(str(t).split())
    return t if len(t) <= LABEL_MAX else t[:LABEL_MAX - 1] + "…"


def _complete(m: object) -> bool:
    return isinstance(m, dict) and bool(m.get("context")) and len(m.get("faq") or []) >= FAQ_MAX


def board_missing(payload: object) -> list[str]:
    """Einträge eines Status-Pakets (Paketformat) ohne context oder ohne FAQ_MAX faq."""
    if not isinstance(payload, dict):
        return []
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    out: list[str] = []
    doing = payload.get("doing")
    if isinstance(doing, str) and doing.strip() and not _complete(meta.get("doing")):
        out.append(_short(doing))
    for k in ("open", "done"):
        items = payload.get(k)
        if isinstance(items, str):
            items = [items]
        if not isinstance(items, list):
            continue
        ms = meta.get(k) if isinstance(meta.get(k), list) else []
        for i, item in enumerate(items):
            if isinstance(item, str) and item.strip() and not _complete(ms[i] if i < len(ms) else None):
                out.append(_short(item))
    return out


def decision_missing(req: object) -> list[str]:
    """Neue Entscheidung ohne context oder ohne FAQ_MAX faq -> [Frage gekürzt]; Ändern/Löschen
    (id) prüft nichts."""
    if not isinstance(req, dict) or req.get("id") or req.get("delete"):
        return []
    q = req.get("question")
    if not isinstance(q, str) or not q.strip():
        return []
    return [] if _complete(req) else [_short(q)]


def warnings_for(missing: list[str]) -> list[str]:
    if not missing:
        return []
    items = "; ".join(missing[:WARN_ITEMS]) + (f" (+{len(missing) - WARN_ITEMS} more)"
                                                if len(missing) > WARN_ITEMS else "")
    return [WARNING.format(items=items)]


# ---- Deltas Instructions ------------------------------------------------------------ #
def _faq_text(faq: list[dict], en: bool) -> str:
    return " ".join((f"Question: {f['q'].rstrip('?')}? Answer: {f['a'].rstrip('.')}." if en else
                     f"Frage: {f['q'].rstrip('?')}? Antwort: {f['a'].rstrip('.')}.") for f in faq)


def entry_text(label: str, m: dict, en: bool) -> str:
    bits = [f"{label}:"]
    if m.get("context"):
        bits.append(("Context: " if en else "Kontext: ") + m["context"].rstrip(".") + ".")
    if m.get("faq"):
        bits.append(_faq_text(m["faq"], en))
    return " ".join(bits)


def _kind_label(kind: str, item: str, en: bool) -> str:
    names = ({"doing": "doing now", "open": "open", "done": "done"} if en else
             {"doing": "macht gerade", "open": "offen", "done": "erledigt"})
    return f"{names.get(kind, kind)} \"{item.rstrip('.')}\""


def _budgeted(parts: list[str], budget: int) -> str:
    out, used = [], 0
    for t in parts:
        if used + len(t) > budget:
            break
        out.append(t)
        used += len(t) + 1
    return " ".join(out)


def board_meta_parts(board: dict | None, en: bool, prefix: str = "") -> list[str]:
    """Hintergrund je Board-Eintrag: doing zuerst, dann offen, dann erledigt (neueste zuerst)."""
    lst = (board or {}).get("meta")
    if not isinstance(lst, list) or not lst:
        return []
    order = {"doing": 0, "open": 1, "done": 2}
    done = [e for e in lst if isinstance(e, dict) and e.get("kind") == "done"][::-1]
    rest = sorted((e for e in lst if isinstance(e, dict) and e.get("kind") != "done"),
                  key=lambda e: order.get(e.get("kind"), 3))
    return [entry_text(prefix + _kind_label(str(e.get("kind", "")), str(e.get("item", "")), en), e, en)
            for e in [*rest, *done] if e.get("context") or e.get("faq")]   # ttl_s allein ist kein Hintergrund


def meta_section(parts: list[str], en: bool, budget: int | None = None) -> str:
    body = _budgeted(parts, meta_budget() if budget is None else budget)
    if not body:
        return ""
    return ((" Background per entry (context and prepared answers, only for you, never read out "
             "verbatim): " if en else
             " Hintergrund je Eintrag (Kontext und vorbereitete Antworten, nur für dich, nie wörtlich "
             "vorlesen): ") + body)


def board_meta_text(board: dict | None, en: bool, budget: int | None = None) -> str:
    """Hintergrund zu den Board-Einträgen bis `budget` Zeichen; leer ohne meta."""
    return meta_section(board_meta_parts(board, en), en, budget)


def activity_meta_text(lines: list[str] | None, meta: dict[str, dict] | None, en: bool,
                       budget: int | None = None) -> str:
    """Hintergrund zu Feed-Zeilen (neueste zuerst) bis `budget` Zeichen; leer ohne meta."""
    if not lines or not meta:
        return ""
    from .activity import activity_desc  # noqa: PLC0415

    parts = []
    for line in reversed(lines):
        m = meta.get(line)
        if m:
            desc = activity_desc(line) or line
            parts.append(entry_text(("line " if en else "Zeile ") + f"\"{desc.rstrip('.')}\"", m, en))
    body = _budgeted(parts, meta_budget() if budget is None else budget)
    if not body:
        return ""
    return ((" Background per log line (context and prepared answers, only for you, never read "
             "out verbatim): " if en else
             " Hintergrund je Protokollzeile (Kontext und vorbereitete Antworten, nur für dich, nie "
             "wörtlich vorlesen): ") + body)
