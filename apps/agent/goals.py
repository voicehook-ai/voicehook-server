"""Ziele je Konto (Neue Oberfläche nach Zielen, Variante B, Server-Teil).

Ein Ziel ist ein Vorhaben mit Fertig-Kriterium, quer über Agenten und Elementtypen. Speicher: Tabelle
`kanban_goal` in kanban.sqlite (neben den Karten, überlebt Call-Ende, hart je Konto löschbar).

Feld `goal` (Ziel-Nr, nie der Titel) tragen Kanban-Karte (kanban_card.goal) und Entscheidung
(kanban_decision.goal, Item.goal); status, activity und show tragen es im Paket an die Seite.
Zuordnungsvorrang, von oben nach unten (RANK):
  1. Mensch oder Delta ordnet um (`owner`, `delta`): gewinnt immer und bleibt, auch "ohne Ziel".
  2. Agent nennt `goal` im Aufruf (`agent`).
  3. Geerbt: das letzte `goal` aus `status` derselben Session (`inherit`), nur für NEUE Elemente.
  4. Sonst ohne Ziel.

Wer schreibt: Konto-Inhaber, Delta (Stimme des Inhabers) und EIGENE Agenten (signiertes Merkmal,
kanban_store.authorize: 403 not_owner_agent für jeden anderen Agenten, Gäste 403 owner_only). Ein
Agent ändert nur Ziele, die er selbst angelegt hat. Die Prüfung steht hier im Speicher, nicht in den
Routen: jeder Weg (HTTP, MCP, Datenkanal im Worker, Delta) läuft durch dieselben Funktionen.

Pakete an die Seite: `delta.goals` {op: reset | upsert | delete, ...} (package_*), nur an Menschen mit
signiertem vh.owner=1 DIESES Kontos wie delta.kanban.

Kein Inhalt im Log: nur Ziel-Nr, Weg und Anzahl (das Board ist öffentlich sichtbar).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time

from . import kanban_store as ks
from . import projects

log = logging.getLogger("agent.goals")

TITLE_MAX = 80
DONE_MAX = 200
PROJECTS = projects.PROJECTS
STATES = ("offen", "erreicht", "verworfen")
KINDS = ("owner", "delta", "agent")          # created_by.kind
FIELDS = ("title", "done_when", "project", "state", "pinned")
TOPIC = "delta.goals"
REF_MAX = 99_999
# Vorrang der Zuordnung (goal_by): höher gewinnt; Mensch und Delta stehen gleich hoch.
RANK = {"inherit": 1, "agent": 2, "owner": 3, "delta": 3}
HUMAN_BY = ("owner", "delta")
_UNSET = object()
# Leitsterne (Produktentscheidung 10.11.: "goals ... die als leitsterne gelten ... in der datenbank der calls fixieren"):
# Raum-Ziele (kanban_room_goal) vor angepinnten Konto-Zielen (kanban_goal.pinned), nur offene, höchstens 3.
# Ebenen abschaltbar (Rückweg): VOICEHOOK_GOALS_LEVELS = "room,pinned" (Standard) | "room" | "pinned" | "off".
LEVELS_ENV = "VOICEHOOK_GOALS_LEVELS"
LEVELS = ("room", "pinned")
_LEVEL_ALIAS = {"room": "room", "raum": "room", "call": "room", "pinned": "pinned", "pin": "pinned",
                "konto": "pinned", "account": "pinned"}
LEIT_MAX = 3
# Klick auf "Leitstern setzen" pinnt das Ziel ans Konto, damit es auch im nächsten Call gilt (ein Agent/Team 10.11.,
# Karte XXXXXXXX DoD 3). Kein eigener Deckel (wie der Pin-Knopf des Inhabers): über LEIT_MAX angepinnten
# entscheidet for_room_split (ältere zuerst, der Rest als `omitted` mit Grund); Ergebnis und Satz sagen es.
# Rückweg: VOICEHOOK_GOALS_PIN_ON_CLICK=0 (dann nur Raum-Bindung wie bis 11.11.).
PIN_ENV = "VOICEHOOK_GOALS_PIN_ON_CLICK"
PROPOSE_KINDS = ("goal_set", "goal_close")     # kanban_pending-Arten (kanban_store._resolve)
PING_TOPIC = "vh.goals"                       # Datenkanal: Leitsterne geändert (ohne Inhalt, jeder darf es hören)
LEIT_TOPIC = "delta.leitsterne"               # Worker -> Menschen: {goals}; Gäste nur {nr, title}


# --- Eingaben ----------------------------------------------------------------------------------

def check_ref(v: object) -> int | str | None:
    """`goal` eines Aufrufs (Agent): Ziel-Nr (ganze Zahl ab 1) oder Titel (höchstens TITLE_MAX). None, 0 und
    "" heißen "kein Ziel" (löschen bzw. nicht nennen). Alles andere: ValueError (die Aufrufer machen 422)."""
    if v is None or v == "" or v == 0:
        return None
    if isinstance(v, bool):
        raise ValueError("goal: number or title")
    if isinstance(v, int):
        if not 1 <= v <= REF_MAX:
            raise ValueError("goal: number or title")
        return v
    if isinstance(v, str):
        s = " ".join(v.split())
        if not s:
            return None
        if s.isdigit():
            return check_ref(int(s))
        if len(s) > TITLE_MAX:
            raise ValueError(f"goal: number or title (max {TITLE_MAX} chars)")
        return s
    raise ValueError("goal: number or title")


def _project(v: object) -> str:
    if v is None or (isinstance(v, str) and not v.strip()):
        return projects.SONSTIGES
    p = projects.normalize_project(v)
    if p is None:
        raise ks.KanbanError(422, "invalid_value", "project")
    return p


def _state(v: object) -> str:
    if not isinstance(v, str) or v not in STATES:
        raise ks.KanbanError(422, "invalid_value", "state")
    return v


def _by(a: ks.Actor) -> str:
    return {"owner": "owner", "delta_voice": "delta"}.get(a.kind, "agent")


def _created_by(a: ks.Actor) -> dict:
    kind = _by(a)
    if kind == "agent":
        return {"kind": "agent", "key": a.key, "label": a.label or a.key}
    return {"kind": kind, "key": a.key, "label": a.label or ("Delta" if kind == "delta" else "")}


# --- Zeilen ------------------------------------------------------------------------------------

def _public(r) -> dict:
    d = dict(r)
    return {"id": d["id"], "nr": d["nr"], "title": d["title"], "done_when": d["done_when"] or "",
            "project": d["project"], "state": d["state"], "pinned": bool(d.get("pinned") or 0),
            "created_by": json.loads(d["created_by"]),
            "created_at": d["created_at"], "updated_at": d["updated_at"], "closed_at": d["closed_at"]}


def _row(c, account: str, nr: object):
    if not isinstance(nr, int) or isinstance(nr, bool):
        raise ks.KanbanError(422, "invalid_value", "nr")
    r = c.execute("SELECT * FROM kanban_goal WHERE account = ? AND nr = ?", (account, nr)).fetchone()
    if r is None:
        raise ks.KanbanError(404, "unknown_goal")
    return r


def list_goals(account: str) -> list[dict]:
    with ks._ro() as c:
        return [_public(r) for r in c.execute("SELECT * FROM kanban_goal WHERE account = ? ORDER BY nr", (account,))]


def get_goal(account: str, nr: int) -> dict:
    with ks._ro() as c:
        return _public(_row(c, account, nr))


def resolve(account: str, ref: object, *, states: tuple = ("offen", "erreicht")) -> int | None:
    """Ziel-Nr zu `ref` (Nr oder Titel): None, wenn es das Ziel nicht gibt (der Aufruf gilt dann ohne Ziel,
    nie ein Fehler: ein Agent darf nichts anlegen, indem er einen Namen nennt). Titel über den normalisierten
    Schlüssel (wie topic_key), offene Ziele zuerst."""
    try:
        ref = check_ref(ref)
    except ValueError:
        return None
    if ref is None or not account:
        return None
    with ks._ro() as c:
        if isinstance(ref, int):
            r = c.execute("SELECT nr, state FROM kanban_goal WHERE account = ? AND nr = ?", (account, ref)).fetchone()
            return r["nr"] if r is not None and r["state"] in states else None
        rows = c.execute("SELECT nr, state FROM kanban_goal WHERE account = ? AND title_key = ?"
                         " ORDER BY (state = 'offen') DESC, nr", (account, ks.topic_key(ref))).fetchall()
    return next((r["nr"] for r in rows if r["state"] in states), None)


# --- Schreiben ---------------------------------------------------------------------------------

def create_goal(account: str, title: object, *, actor: ks.Actor | dict, done_when: object = None,
                project: object = None, now: float | None = None) -> dict:
    """Ziel anlegen (Klick-Pflicht: nur der Inhaber; Agenten und Delta schlagen per propose vor). Dublette
    (gleicher normalisierter Titel, Ziel noch offen) legt nichts an und gibt das vorhandene zurück.
    -> {result: created|same, goal}"""
    a = ks.actor(actor)
    ks._allow(a, "goal_create")
    now = time.time() if now is None else now
    t, key, done, proj = _new_fields(title, done_when, project)
    with ks._tx() as c:
        res = _create(c, account, t, key, done, proj, a, now)
    if res["result"] == "created":
        log.info("goal created nr=%s by=%s", res["goal"]["nr"], _by(a))
    return res


def _new_fields(title: object, done_when: object, project: object) -> tuple[str, str, str | None, str]:
    t = ks._text(title, TITLE_MAX, "title")
    key = ks.topic_key(t or "")
    if not key:
        raise ks.KanbanError(422, "invalid_value", "title")
    return t, key, ks._text(done_when, DONE_MAX, "done_when", required=False), _project(project)


def _create(c, account: str, t: str, key: str, done: str | None, proj: str, a: ks.Actor, now: float) -> dict:
    dup = c.execute("SELECT * FROM kanban_goal WHERE account = ? AND title_key = ? AND state = 'offen'",
                    (account, key)).fetchone()
    if dup is not None:
        return {"result": "same", "goal": _public(dup)}
    acc = ks._acct(c, account)
    nr = acc["next_goal"]
    c.execute("UPDATE kanban_account SET next_goal = next_goal + 1 WHERE account = ?", (account,))
    c.execute("INSERT INTO kanban_goal(account, nr, title, title_key, done_when, project, state, created_by,"
              " created_at, updated_at) VALUES (?,?,?,?,?,?,'offen',?,?,?)",
              (account, nr, t, key, done, proj, json.dumps(_created_by(a), ensure_ascii=False), now, now))
    return {"result": "created", "goal": _public(_row(c, account, nr))}


def update_goal(account: str, nr: int, fields: dict, *, actor: ks.Actor | dict, now: float | None = None) -> dict:
    """Titel, Fertig-Kriterium, Projekt, Zustand, Pin ändern (nur die genannten Felder). Ein Agent ändert nur
    Ziele, die er selbst angelegt hat (403 not_yours); Mensch und Delta jedes. Zustand (erreicht, verworfen,
    wieder offen) und Pin nur der Inhaber (Klick-Pflicht, 403 owner_only)."""
    a = ks.actor(actor)
    ks._allow(a, "goal_write")
    if not isinstance(fields, dict) or not fields or any(k not in FIELDS for k in fields):
        raise ks.KanbanError(400, "bad_request", "title, done_when, project, state or pinned")
    if "state" in fields:
        ks._allow(a, "goal_close")
    if "pinned" in fields:
        ks._allow(a, "goal_pin")
    now = time.time() if now is None else now
    sets: dict = {}
    if "title" in fields:
        t = ks._text(fields["title"], TITLE_MAX, "title")
        key = ks.topic_key(t or "")
        if not key:
            raise ks.KanbanError(422, "invalid_value", "title")
        sets.update(title=t, title_key=key)
    if "done_when" in fields:
        sets["done_when"] = ks._text(fields["done_when"], DONE_MAX, "done_when", required=False)
    if "project" in fields:
        sets["project"] = _project(fields["project"])
    if "state" in fields:
        sets["state"] = _state(fields["state"])
    if "pinned" in fields:
        if not isinstance(fields["pinned"], bool):
            raise ks.KanbanError(422, "invalid_value", "pinned")
        sets["pinned"] = int(fields["pinned"])
    with ks._tx() as c:
        r = _row(c, account, nr)
        if _by(a) == "agent" and json.loads(r["created_by"]).get("key") != a.key:
            raise ks.KanbanError(403, "not_yours")
        if "title_key" in sets:
            dup = c.execute("SELECT nr FROM kanban_goal WHERE account = ? AND title_key = ? AND state = 'offen'"
                            " AND nr != ?", (account, sets["title_key"], nr)).fetchone()
            if dup is not None:
                raise ks.KanbanError(409, "duplicate_goal", str(dup["nr"]))
        if "state" in sets:
            sets["closed_at"] = None if sets["state"] == "offen" else now
        sets["updated_at"] = now
        c.execute(f"UPDATE kanban_goal SET {', '.join(k + ' = ?' for k in sets)} WHERE account = ? AND nr = ?",  # noqa: S608 (feste Namen)
                  (*sets.values(), account, nr))
        row = _row(c, account, nr)
    log.info("goal updated nr=%s by=%s fields=%s", nr, _by(a), ",".join(sorted(fields)))
    return _public(row)


def delete_goal(account: str, nr: int, *, actor: ks.Actor | dict) -> dict:
    """Ziel löschen (nur Inhaber): Karten und Entscheidungen, die es trugen, stehen danach ohne Ziel.
    -> {cards: [Karten-Nr], decisions: [Entscheidungs-Id]}"""
    a = ks.actor(actor)
    ks._allow(a, "goal_delete")
    with ks._tx() as c:
        _row(c, account, nr)
        cards = [r["nr"] for r in c.execute("SELECT nr FROM kanban_card WHERE account = ? AND goal = ?", (account, nr))]
        decs = [r["decision_id"] for r in c.execute(
            "SELECT decision_id FROM kanban_decision WHERE account = ? AND goal = ?", (account, nr))]
        c.execute("UPDATE kanban_card SET goal = NULL, goal_by = NULL WHERE account = ? AND goal = ?", (account, nr))
        c.execute("UPDATE kanban_decision SET goal = NULL, goal_by = NULL WHERE account = ? AND goal = ?",
                  (account, nr))
        c.execute("DELETE FROM kanban_goal WHERE account = ? AND nr = ?", (account, nr))
    log.info("goal deleted nr=%s cards=%d decisions=%d", nr, len(cards), len(decs))
    return {"cards": cards, "decisions": decs}


def _may_set(cur_goal: int | None, cur_by: str | None, by: str) -> bool:
    """Darf eine Zuordnung mit Weg `by` die vorhandene (cur_by) ersetzen? Mensch/Delta immer; Agent solange
    nichts Höheres (Mensch) gilt; geerbt nur, wo noch nichts gesetzt wurde."""
    cur = RANK.get(cur_by or "", 0)
    if by in HUMAN_BY:
        return True
    if by == "agent":
        return cur <= RANK["agent"]
    return cur == 0


def _set_card(c, card: dict, goal: int | None, by: str, a: ks.Actor, now: float) -> bool:
    if not _may_set(card.get("goal"), card.get("goal_by"), by):
        return False
    if card.get("goal") == goal and card.get("goal_by") == by:
        return False
    c.execute("UPDATE kanban_card SET goal = ?, goal_by = ?, version = version + 1, updated_at = ? WHERE id = ?",
              (goal, by, now, card["id"]))
    evs: list = []
    ks._ev(evs, a, "goal", card["state"], card["state"], now, f"goal {goal}" if goal else "goal none")
    ks._write_events(c, card, evs)
    return True


def tag_card(account: str, nr: int, goal: int, by: str, *, actor: ks.Actor | dict, now: float | None = None) -> bool:
    """Karte `nr` dem Ziel `goal` zuordnen, wenn der Vorrang es erlaubt (Agent/Geerbt aus dem Spiegel).
    -> geändert? Ein unbekanntes Ziel ordnet nie zu."""
    if by not in ("agent", "inherit"):   # Mensch und Delta ordnen über assign um
        raise ks.KanbanError(422, "invalid_value", "goal_by")
    a = ks.actor(actor)
    ks._allow(a, "goal_write")
    now = time.time() if now is None else now
    with ks._tx() as c:
        if c.execute("SELECT 1 FROM kanban_goal WHERE account = ? AND nr = ?", (account, goal)).fetchone() is None:
            return False
        return _set_card(c, ks._load(c, account, nr), goal, by, a, now)


def assign(account: str, kind: str, ref: object, goal: int | None, *, actor: ks.Actor | dict,
           now: float | None = None) -> dict:
    """Mensch oder Delta ordnet ein Element um ("Karte 3 gehört zu Ziel 2"): gewinnt immer und bleibt.
    kind card (ref = Karten-Nr) oder decision (ref = Entscheidungs-Id). goal None = ohne Ziel (bleibt auch).
    -> {kind, ref, goal, goal_by, changed}"""
    a = ks.actor(actor)
    ks._allow(a, "goal_assign")
    if kind not in ("card", "decision"):
        raise ks.KanbanError(422, "invalid_value", "kind")
    if goal is not None and (not isinstance(goal, int) or isinstance(goal, bool)):
        raise ks.KanbanError(422, "invalid_value", "goal")
    now = time.time() if now is None else now
    by = _by(a)
    with ks._tx() as c:
        if goal is not None:
            _row(c, account, goal)
        if kind == "card":
            changed = _set_card(c, ks._load(c, account, ref), goal, by, a, now)
        else:
            r = c.execute("SELECT goal, goal_by FROM kanban_decision WHERE account = ? AND decision_id = ?",
                          (account, str(ref))).fetchone()
            if r is None:
                raise ks.KanbanError(404, "unknown_decision")
            changed = (r["goal"], r["goal_by"]) != (goal, by)
            c.execute("UPDATE kanban_decision SET goal = ?, goal_by = ? WHERE account = ? AND decision_id = ?",
                      (goal, by, account, str(ref)))
    log.info("goal assign kind=%s goal=%s by=%s changed=%s", kind, goal, by, changed)
    return {"kind": kind, "ref": ref, "goal": goal, "goal_by": by, "changed": changed}


# --- Reihenfolge und Pakete an die Seite --------------------------------------------------------

def order_goals(goals: list[dict], min_n: dict[int, int] | None = None) -> list[dict]:
    """Anzeigereihenfolge: offene Ziele nach ihrer kleinsten Entscheidungsnummer (beantwortete zählen mit,
    damit nichts springt; ohne Entscheidung zuletzt unter den offenen), dann nach Ziel-Nr. Erreichte wandern
    ans Ende, verworfene hinter sie. #1 steht so immer oben. `min_n`: Ziel-Nr -> kleinste Nummer."""
    min_n = min_n or {}
    tier = {"offen": 0, "erreicht": 1, "verworfen": 2}
    return sorted(goals, key=lambda g: (tier.get(g["state"], 3), min_n.get(g["nr"], float("inf")), g["nr"]))


def group_decisions(items: list[dict]) -> list[list[dict]]:
    """Entscheidungen (Dicts mit `n` und `goal`) in Ziel-Gruppen: innerhalb eines Ziels strikt aufsteigend nach
    Nummer, die Gruppen nach ihrer kleinsten Nummer, "ohne Ziel" zuletzt. Eine gelesene bzw. beantwortete
    Entscheidung bleibt an ihrer Stelle."""
    groups: dict = {}
    for it in sorted(items, key=lambda i: i["n"]):
        groups.setdefault(it.get("goal"), []).append(it)
    named = sorted((g for k, g in groups.items() if k is not None), key=lambda g: g[0]["n"])
    return named + ([groups[None]] if None in groups else [])


def package_reset(goals: list[dict], min_n: dict[int, int] | None = None) -> dict:
    """`delta.goals` Replay (Beitritt, Konto gebunden): alle Ziele in Anzeigereihenfolge."""
    ordered = order_goals(goals, min_n)
    return {"op": "reset", "goals": [dict(g, min_n=(min_n or {}).get(g["nr"])) for g in ordered]}


def package_upsert(goal: dict, min_n: int | None = None) -> dict:
    return {"op": "upsert", "goal": dict(goal, min_n=min_n)}


def package_delete(nr: int) -> dict:
    return {"op": "delete", "nr": nr}


# --- Leitsterne: Raum-Ziele und angepinnte Ziele ------------------------------------------------

def levels() -> tuple[str, ...]:
    """Aktive Ebenen aus VOICEHOOK_GOALS_LEVELS (Standard beide). off/0/aus = keine Leitsterne."""
    raw = os.environ.get(LEVELS_ENV)
    if raw is None or not raw.strip():
        return LEVELS
    v = raw.strip().lower()
    if v in ("0", "off", "aus", "none", "false", "nein"):
        return ()
    got = {_LEVEL_ALIAS.get(x.strip()) for x in v.replace(";", ",").split(",")}
    out = tuple(lv for lv in LEVELS if lv in got)
    return out or LEVELS   # Tippfehler: lieber beide als stillschweigend keine


def _leit(r, src: str) -> dict:
    return {"nr": r["nr"], "title": r["title"], "done_when": r["done_when"] or "", "source": src,
            "pinned": bool(r["pinned"])}


def for_room(account: str | None, room: str | None, *, lv: tuple[str, ...] | None = None) -> list[dict]:
    """DIE Quelle der Leitsterne eines Calls: Raum-Ziele (in der Reihenfolge des Setzens) vor angepinnten
    Konto-Zielen (nach Nr) vor leer; nur offene Ziele, jedes einmal, höchstens LEIT_MAX.
    -> [{nr, title, done_when, source: room|pinned}]"""
    return for_room_split(account, room, lv=lv)[0]


def for_room_split(account: str | None, room: str | None, *,
                   lv: tuple[str, ...] | None = None) -> tuple[list[dict], list[dict]]:
    """Wie for_room, aber mit dem sichtbaren Deckel (keine stillen Caps): -> (leitsterne, ausgelassen); jedes
    ausgelassene Ziel {nr, title, source, reason} trägt den Grund ("max LEIT_MAX Leitsterne je Call")."""
    lv = levels() if lv is None else lv
    if not account or not lv:
        return [], []
    out: list[dict] = []
    seen: set[int] = set()
    with ks._ro() as c:
        rows: list[tuple] = []
        if "room" in lv and room:
            rows += [(r, "room") for r in c.execute(
                "SELECT g.* FROM kanban_room_goal rg JOIN kanban_goal g ON g.account = rg.account AND g.nr = rg.goal_nr"
                " WHERE rg.account = ? AND rg.room = ? AND g.state = 'offen' ORDER BY rg.set_at, g.nr", (account, room))]
        if "pinned" in lv:
            rows += [(r, "pinned") for r in c.execute(
                "SELECT * FROM kanban_goal WHERE account = ? AND pinned = 1 AND state = 'offen' ORDER BY nr", (account,))]
    for r, src in rows:
        if r["nr"] not in seen:
            seen.add(r["nr"])
            out.append(_leit(r, src))
    over = [{"nr": g["nr"], "title": g["title"], "source": g["source"], "reason": f"max {LEIT_MAX} Leitsterne je Call"}
            for g in out[LEIT_MAX:]]
    if over:
        log.info("goal for_room omitted=%s reason=max_%d", [g["nr"] for g in over], LEIT_MAX)
    return out[:LEIT_MAX], over


def titles_only(rows: list[dict]) -> list[dict]:
    """Für Gäste (Mensch ohne vh.owner): nur Nr und Titel, nie das Fertig-Kriterium."""
    return [{"nr": g["nr"], "title": g["title"]} for g in rows]


def call_id(room: str | None) -> int | None:
    """Zeile in call_ledger (billing.sqlite) des laufenden Calls, sobald ein Zwischenstand steht; sonst None
    (der Raumname ist je Call eindeutig, die Zuordnung bleibt über room nachweisbar). Fehler -> None."""
    if not room:
        return None
    with contextlib.suppress(Exception):
        from .billing import db  # noqa: PLC0415

        conn = db.connect()
        try:
            r = conn.execute("SELECT id FROM call_ledger WHERE room = ? ORDER BY id DESC LIMIT 1", (room,)).fetchone()
        finally:
            conn.close()
        return int(r[0]) if r is not None else None
    return None


def _bind(c, account: str, room: str, nr: int, by: str, now: float, cid: int | None) -> bool:
    """Ziel `nr` an den Raum binden (Raum-Ziel), wenn der Raum noch Platz hat (LEIT_MAX offene). -> gebunden?"""
    if c.execute("SELECT 1 FROM kanban_room_goal WHERE account = ? AND room = ? AND goal_nr = ?",
                 (account, room, nr)).fetchone() is not None:
        return True
    n = c.execute("SELECT COUNT(*) FROM kanban_room_goal rg JOIN kanban_goal g ON g.account = rg.account AND"
                  " g.nr = rg.goal_nr WHERE rg.account = ? AND rg.room = ? AND g.state = 'offen'",
                  (account, room)).fetchone()[0]
    if n >= LEIT_MAX:
        return False
    c.execute("INSERT INTO kanban_room_goal(account, room, goal_nr, call_id, set_by, set_at) VALUES (?,?,?,?,?,?)",
              (account, room, nr, cid, by, now))
    return True


def room_goals(account: str, room: str) -> list[int]:
    with ks._ro() as c:
        return [r["goal_nr"] for r in c.execute(
            "SELECT goal_nr FROM kanban_room_goal WHERE account = ? AND room = ? ORDER BY set_at, goal_nr", (account, room))]


def set_room_goals(account: str, room: str, nrs: object, *, actor: ks.Actor | dict,
                   now: float | None = None) -> list[dict]:
    """PUT /api/bridge/goals: die Raum-Ziele des Calls ersetzen (nur vorhandene offene Ziele, höchstens
    LEIT_MAX, [] = keine). Inhaber, Delta und eigene Agenten; Gäste und fremde Agenten 403. -> for_room"""
    a = ks.actor(actor)
    ks._allow(a, "goal_bind")
    if not room:
        raise ks.KanbanError(400, "bad_request", "room")
    if not isinstance(nrs, list) or any(not isinstance(n, int) or isinstance(n, bool) or n < 1 for n in nrs):
        raise ks.KanbanError(422, "invalid_value", "goals")
    want = list(dict.fromkeys(nrs))
    if len(want) > LEIT_MAX:
        raise ks.KanbanError(422, "invalid_value", f"goals (max {LEIT_MAX})")
    now = time.time() if now is None else now
    cid = call_id(room) if want else None
    with ks._tx(room) as c:
        for n in want:
            if _row(c, account, n)["state"] != "offen":
                raise ks.KanbanError(409, "goal_closed", str(n))
        marks = ",".join("?" * len(want))
        c.execute("DELETE FROM kanban_room_goal WHERE account = ? AND room = ?"  # noqa: S608 (nur Platzhalter)
                  + (f" AND goal_nr NOT IN ({marks})" if want else ""), (account, room, *want))
        for i, n in enumerate(want):
            c.execute("INSERT OR IGNORE INTO kanban_room_goal(account, room, goal_nr, call_id, set_by, set_at)"
                      " VALUES (?,?,?,?,?,?)", (account, room, n, cid, _by(a), now + i * 1e-3))
    log.info("goal room set n=%d by=%s", len(want), _by(a))
    return for_room(account, room)


# --- Vorschlag (Agent, Delta) -> decide-Karte, Klick des Inhabers ----------------------------------

def _s(en: bool, de: str, en_: str) -> str:
    return en_ if en else de


def propose(account: str, room: str | None, *, actor: ks.Actor | dict, title: object = None,
            done_when: object = None, nr: object = None, state: object = None, en: bool = False,
            now: float | None = None) -> dict:
    """Leitstern vorschlagen (goal_set: title + done_when) bzw. erreicht/verworfen vorschlagen (goal_close:
    nr + state). Legt NUR den kanban_pending-Eintrag an; der Worker legt die Frage per Hub.create_kanban
    (click_only) aufs Board und ruft link_pending. Wirkung erst mit dem Klick des Inhabers (_resolve_goal).
    -> {pending_id, ask: {question, options, context}}"""
    a = ks.actor(actor)
    ks._allow(a, "goal_propose")
    now = time.time() if now is None else now
    who = a.label or {"owner": "Inhaber", "delta": "Delta"}.get(_by(a), a.key)
    with ks._tx(room) as c:
        if nr is None:
            t, key, done, _p = _new_fields(title, done_when, None)
            dup = c.execute("SELECT nr FROM kanban_goal WHERE account = ? AND title_key = ? AND state = 'offen'",
                            (account, key)).fetchone()
            kind = "goal_set"
            payload = {"title": t, "done_when": done, "room": room, "by": who,
                       **({"nr": dup["nr"]} if dup is not None else {})}
            question = _s(en, f"Leitstern setzen: {t}?", f"Set guiding star: {t}?")
            options = [_s(en, "Ja, setzen", "Yes, set it"), _s(en, "Nein", "No")]
            ctx = " ".join(x for x in (
                _s(en, f"Fertig, wenn {done}.", f"Done when {done}.") if done else "",
                _s(en, f"Vorschlag von {who}.", f"Proposed by {who}."),
                (_s(en, "Gilt für diesen und die nächsten Calls.", "Applies to this call and the next ones.")
                 if pin_on_click() else _s(en, "Gilt für diesen Call.", "Applies to this call."))) if x)
        else:
            if not isinstance(nr, int) or isinstance(nr, bool):
                raise ks.KanbanError(422, "invalid_value", "nr")
            st = _state(state)
            if st == "offen":
                raise ks.KanbanError(422, "invalid_value", "state")
            g = _row(c, account, nr)
            if g["state"] != "offen":
                raise ks.KanbanError(409, "goal_closed", str(nr))
            kind = "goal_close"
            payload = {"nr": nr, "state": st, "room": room, "by": who}
            question = (_s(en, f"Leitstern {nr} erreicht: {g['title']}?", f"Guiding star {nr} reached: {g['title']}?")
                        if st == "erreicht" else
                        _s(en, f"Leitstern {nr} verwerfen: {g['title']}?", f"Drop guiding star {nr}: {g['title']}?"))
            options = [_s(en, "Ja", "Yes"), _s(en, "Nein", "No")]
            ctx = " ".join(x for x in (
                _s(en, f"Fertig, wenn {g['done_when']}.", f"Done when {g['done_when']}.") if g["done_when"] else "",
                _s(en, f"Vorschlag von {who}.", f"Proposed by {who}.")) if x)
        sentence = _s(en, "Der Leitstern steht als Nummer {num} auf dem Board. Er gilt erst nach deinem Klick.",
                      "The guiding star is number {num} on the board. It counts only after your click.")
        out = ks._ask(c, account, room, question, options, kind, payload, now, context=ctx, sentence=sentence)
    log.info("goal propose kind=%s by=%s", kind, _by(a))
    return out


def pin_on_click(env: dict | None = None) -> bool:
    """Klick pinnt nur, wenn PIN_ENV nicht aus ist UND die Ebene "pinned" aktiv ist (sonst läse kein Folgecall
    das angepinnte Ziel, und der Satz "gilt auch in den nächsten Calls" wäre falsch)."""
    raw = str((os.environ if env is None else env).get(PIN_ENV, "1")).strip().lower()
    return raw not in ("0", "off", "aus", "false", "nein", "no") and "pinned" in levels()


def _pin(c, account: str, nr: int, now: float) -> int:
    """Ziel `nr` anpinnen (in der Transaktion von _resolve) -> Zahl der offenen angepinnten Ziele danach."""
    c.execute("UPDATE kanban_goal SET pinned = 1, updated_at = ? WHERE account = ? AND nr = ? AND pinned = 0",
              (now, account, nr))
    return c.execute("SELECT COUNT(*) AS n FROM kanban_goal WHERE account = ? AND pinned = 1 AND state = 'offen'",
                     (account,)).fetchone()["n"]


def resolve_goal(c, account: str, kind: str, payload: dict, opt: int | None, who: ks.Actor, now: float) -> dict:
    """Antwort auf goal_set/goal_close (aus kanban_store._resolve, in dessen Transaktion). Klick-Pflicht:
    wirkt nur mit Herkunft Inhaber/Klick, sonst 403 owner_only (Delta sagt "nur per Klick")."""
    if who.kind != "owner":
        raise ks.KanbanError(403, "owner_only")
    if opt != 0:
        return {"result": "goal_discarded" if kind == "goal_set" else "goal_unchanged"}
    room = payload.get("room") or None
    if kind == "goal_set":
        nr = payload.get("nr")
        if isinstance(nr, int):
            r = c.execute("SELECT state FROM kanban_goal WHERE account = ? AND nr = ?", (account, nr)).fetchone()
            if r is None or r["state"] != "offen":
                nr = None
        result = "goal_bound" if nr else "goal_created"
        if not nr:
            t, key, done, proj = _new_fields(payload.get("title"), payload.get("done_when"), None)
            nr = _create(c, account, t, key, done, proj, who, now)["goal"]["nr"]
        bound = bool(room) and _bind(c, account, room, nr, "owner", now, call_id(room))
        out = {"result": result, "goal_nr": nr, "bound": bound}
        reasons = []
        if room and not bound:                       # Deckel sichtbar: Raum hat schon LEIT_MAX offene Ziele
            reasons.append(f"room_full (max {LEIT_MAX} Leitsterne je Call)")
        if pin_on_click():
            out["pinned"] = True
            n = _pin(c, account, nr, now)
            if n > LEIT_MAX:                         # sichtbar: in Folgecalls gelten die ältesten LEIT_MAX
                out["pinned_open"] = n
                reasons.append(f"pinned_over ({n} angepinnt, in Folgecalls gelten die {LEIT_MAX} ältesten)")
        if reasons:
            out["reason"] = "; ".join(reasons)
        log.info("goal %s nr=%s bound=%s pinned=%s", result, nr, bound, out.get("pinned"))
        return out
    nr, st = payload.get("nr"), payload.get("state")
    g = c.execute("SELECT state FROM kanban_goal WHERE account = ? AND nr = ?", (account, nr)).fetchone()
    if g is None or st not in ("erreicht", "verworfen"):
        return {"result": "goal_unchanged", "goal_nr": nr}
    c.execute("UPDATE kanban_goal SET state = ?, closed_at = ?, updated_at = ? WHERE account = ? AND nr = ?",
              (st, now, now, account, nr))
    log.info("goal closed nr=%s state=%s", nr, st)
    return {"result": "goal_reached" if st == "erreicht" else "goal_dropped", "goal_nr": nr}


# --- Auslieferung: Delta-Block, Hinweis und next-Ereignis an Agenten -------------------------------

def _clean(t: str) -> str:
    return " ".join(str(t or "").split()).rstrip(" .!?")


def delta_block(rows: list[dict], *, en: bool = False, guest: bool = False) -> str:
    """Block "Leitsterne" für Deltas Instruktionen (direkt nach dem Kern): höchstens LEIT_MAX Ziel-Zeilen,
    dazu wie Delta sie nutzt. Gast im Raum: nur die Titel. Leer ohne Leitsterne."""
    if not rows:
        return ""
    head = _s(en, "Leitsterne dieses Calls (die gemeinsame Richtung aller Agenten):",
              "Guiding stars of this call (the shared direction of all agents):")
    lines = []
    for g in rows[:LEIT_MAX]:
        dw = "" if guest or not g.get("done_when") else _s(en, f" Fertig, wenn {_clean(g['done_when'])}.",
                                                          f" Done when {_clean(g['done_when'])}.")
        lines.append(_s(en, f"Leitstern {g['nr']}: {_clean(g['title'])}.{dw}",
                        f"Guiding star {g['nr']}: {_clean(g['title'])}.{dw}"))
    rules = _s(en,
               "Bei der Begrüßung nennst du nur den ersten Leitstern in einem kurzen Satz, ohne Erklärung. Leitsterne "
               "trägst du einzeln vor, nie als Liste. Schweift das Gespräch deutlich vom Leitstern ab, fragst du einmal "
               "nach, ob das dazu gehört, danach nicht wieder. Am Ende des Calls fasst du je Leitstern in einem Satz "
               "zusammen, was erreicht ist. Setzen, erreicht und verworfen entscheidet nur der Inhaber per Klick: du "
               "schlägst es höchstens mit goal_propose vor.",
               "When greeting, name only the first guiding star in one short sentence, without explaining. Present "
               "guiding stars one at a time, never as a list. If the conversation clearly drifts away, ask once whether "
               "it belongs to it, then not again. At the end of the call, sum up per guiding star in one sentence what "
               "was reached. Setting, reached and dropped are decided only by the owner with a click: you only propose "
               "it with goal_propose.")
    if guest:
        rules += _s(en, " Ein Gast ist im Call: nenne nur die Titel.", " A guest is in the call: name only the titles.")
    return "\n".join([head, *lines, rules])


def hint_line(rows: list[dict]) -> str:
    """Kurzer Hinweis an Agenten (join context, next-Ereignis goals), Englisch wie die Regeln."""
    if not rows:
        return "No guiding stars (goals) set for this call."
    stars = "; ".join(f"#{g['nr']} {_clean(g['title'])}" for g in rows[:LEIT_MAX])
    return (f"Guiding stars (goals) of this call: {stars}. Assign your step to one when it fits "
            "(goal: N on status/decide); never required.")


def event(rows: list[dict]) -> dict:
    """next-Ereignis {type: goals} nach jeder Änderung (Muster wire_context)."""
    return {"type": "goals", "role": "system", "goals": [dict(g) for g in rows], "text": hint_line(rows),
            "ts": time.time()}
