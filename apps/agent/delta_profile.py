"""Delta-Profil je Konto (Produktentscheidung 09.11., Call ember-orbit-pulse-BBJ6, Board Nr. 10 „Ja, Vorschlag plus mein
Klick“, Karte XXXXXXXX): „Das muss in jedem Call immer gleich und immer stabil aufm selben Stand sein. Nicht
davon abhängig sein, dass die Timo Session aktuell den richtigen Kontext hat und dann die Sachen von hinten
anträgt.“

Ein Profil je Konto in kanban.sqlite (0600, wie agent_keys): Regeln, ein Prompt-Zusatz, Dauer-Wissen (Graph-
Schicht dauer) und die Takt-Stufe. Jede Änderung erhöht die Version. Nur der Inhaber ändert direkt; eigene
Agenten legen Vorschläge an (pending), der Inhaber bestätigt oder verwirft. Entfernen deaktiviert nur (die
Historie bleibt). Jeder neue Call lädt das Profil beim Start (worker), die Version steht im Join-Status.
Reine Datenlogik, Texte nie im Log.
"""
from __future__ import annotations

import logging
import secrets
import time
from typing import Any

log = logging.getLogger("agent.delta_profile")

KINDS = ("rule", "prompt", "dauer")
PENDING_KINDS = (*KINDS, "takt")
TEXT_MAX = 1500   # bestehende Grenze für Agenten-Kontext (decide --context), keine neue Zahl
TAKT_STAGES = ("off", "ask", "30s", "1min", "2min", "5min", "live")   # = statustakt.STAGES

_SCHEMA = """
CREATE TABLE IF NOT EXISTS delta_profile_meta (
  account TEXT PRIMARY KEY, version INTEGER NOT NULL DEFAULT 0, takt_stage TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS delta_profile_item (
  id TEXT PRIMARY KEY, account TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
  source_kind TEXT NOT NULL, source_by TEXT NOT NULL DEFAULT '', source_via TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, confirmed_at REAL, confirmed_by TEXT, active INTEGER NOT NULL DEFAULT 0,
  pending INTEGER NOT NULL DEFAULT 0, proposed_by TEXT, deactivated_at REAL, deactivated_by TEXT,
  rejected_at REAL);
CREATE INDEX IF NOT EXISTS delta_profile_item_acct ON delta_profile_item(account, kind);
"""


class ProfileError(Exception):
    def __init__(self, code: int, error: str, detail: str = "") -> None:
        super().__init__(error)
        self.code, self.error, self.detail = code, error, detail


def _conn():
    from . import kanban_store as ks  # noqa: PLC0415  (gleiche Datei kanban.sqlite, 0600)

    c = ks.connect()
    c.executescript(_SCHEMA)
    return c


def _norm(text: object) -> str:
    return " ".join(str(text or "").split())


def _text(text: object) -> str:
    t = _norm(text)
    if not t:
        raise ProfileError(422, "invalid_value", "text empty")
    if len(t) > TEXT_MAX:
        raise ProfileError(422, "invalid_value", f"text longer than {TEXT_MAX}")
    return t


def _meta(c: Any, account: str) -> dict:
    r = c.execute("SELECT * FROM delta_profile_meta WHERE account = ?", (account,)).fetchone()
    if r is None:
        return {"version": 0, "takt_stage": None}
    return {"version": int(r["version"]), "takt_stage": r["takt_stage"]}


def _bump(c: Any, account: str, now: float) -> int:
    c.execute("INSERT INTO delta_profile_meta(account, version, updated_at) VALUES (?, 1, ?) "
              "ON CONFLICT(account) DO UPDATE SET version = version + 1, updated_at = excluded.updated_at",
              (account, now))
    return _meta(c, account)["version"]


def _check_version(c: Any, account: str, if_match: int | None) -> None:
    if if_match is not None and int(if_match) != _meta(c, account)["version"]:
        raise ProfileError(409, "version_conflict", str(_meta(c, account)["version"]))


def _item_view(r: Any) -> dict:
    return {"id": r["id"], "kind": r["kind"], "text": r["text"],
            "source": {"kind": r["source_kind"], "by": r["source_by"], "via": r["source_via"]},
            "created_at": r["created_at"], "confirmed_at": r["confirmed_at"], "confirmed_by": r["confirmed_by"],
            "active": bool(r["active"]), "deactivated_at": r["deactivated_at"], "deactivated_by": r["deactivated_by"],
            "proposed_by": r["proposed_by"]}


def _duplicate(c: Any, account: str, kind: str, text: str) -> bool:
    for r in c.execute("SELECT text FROM delta_profile_item WHERE account = ? AND kind = ? AND "
                       "(active = 1 OR pending = 1)", (account, kind)):
        if _norm(r["text"]).casefold() == text.casefold():
            return True
    return False


def view(account: str) -> dict:
    """Profil für Kontoseite (GET) und Call-Start: Regeln (auch deaktivierte, active false), Prompt-Zusatz,
    Dauer-Wissen, Takt-Stufe und offene Vorschläge (gleiches Format wie Regeln, plus proposed_by)."""
    c = _conn()
    try:
        m = _meta(c, account)
        rows = c.execute("SELECT * FROM delta_profile_item WHERE account = ? AND rejected_at IS NULL "
                         "ORDER BY created_at", (account,)).fetchall()
    finally:
        c.close()
    done = [r for r in rows if not r["pending"]]
    prompt = next((r for r in reversed(done) if r["kind"] == "prompt" and r["active"]), None)
    return {
        "version": m["version"],
        "rules": [_item_view(r) for r in done if r["kind"] == "rule"],
        "dauer": [_item_view(r) for r in done if r["kind"] == "dauer"],
        "prompt_addendum": {"text": prompt["text"], "updated_at": prompt["confirmed_at"]} if prompt else
        {"text": "", "updated_at": None},
        "takt": {"stage": m["takt_stage"], "stages": list(TAKT_STAGES), "default": None},
        "pending": [_item_view(r) for r in rows if r["pending"]],
    }


def active_for_call(account: str) -> dict:
    """Was ein neuer Call lädt: nur aktive, bestätigte Einträge plus Takt-Stufe und Version."""
    v = view(account)
    return {"version": v["version"], "rules": [r["text"] for r in v["rules"] if r["active"]],
            "dauer": [r["text"] for r in v["dauer"] if r["active"]],
            "prompt": v["prompt_addendum"]["text"], "takt_stage": v["takt"]["stage"]}


def add(account: str, kind: str, text: object, *, by: str, via: str = "click",
        if_match: int | None = None, now: float | None = None) -> tuple[int, dict]:
    """Inhaber legt direkt an (aktiv, bestätigt). Prompt-Zusatz ersetzt den bisherigen."""
    if kind not in KINDS:
        raise ProfileError(422, "invalid_value", "kind")
    t, now = _text(text), time.time() if now is None else now
    c = _conn()
    try:
        _check_version(c, account, if_match)
        if kind != "prompt" and _duplicate(c, account, kind, t):
            raise ProfileError(409, "duplicate")
        if kind == "prompt":
            c.execute("UPDATE delta_profile_item SET active = 0, deactivated_at = ?, deactivated_by = ? "
                      "WHERE account = ? AND kind = 'prompt' AND active = 1", (now, by, account))
        iid = "r_" + secrets.token_hex(4)
        c.execute("INSERT INTO delta_profile_item(id, account, kind, text, source_kind, source_by, source_via, "
                  "created_at, confirmed_at, confirmed_by, active) VALUES (?,?,?,?,?,?,?,?,?,?,1)",
                  (iid, account, kind, t, "owner", by, via, now, now, by))
        ver = _bump(c, account, now)
        r = c.execute("SELECT * FROM delta_profile_item WHERE id = ?", (iid,)).fetchone()
    finally:
        c.close()
    log.info("[delta-profile] add kind=%s version=%d", kind, ver)
    return ver, _item_view(r)


def edit(account: str, iid: str, text: object, *, by: str, if_match: int | None = None,
         now: float | None = None) -> tuple[int, dict]:
    t, now = _text(text), time.time() if now is None else now
    c = _conn()
    try:
        _check_version(c, account, if_match)
        r = c.execute("SELECT * FROM delta_profile_item WHERE id = ? AND account = ? AND pending = 0",
                      (iid, account)).fetchone()
        if r is None:
            raise ProfileError(404, "not_found")
        c.execute("UPDATE delta_profile_item SET text = ?, confirmed_at = ?, confirmed_by = ? WHERE id = ?",
                  (t, now, by, iid))
        ver = _bump(c, account, now)
        r = c.execute("SELECT * FROM delta_profile_item WHERE id = ?", (iid,)).fetchone()
    finally:
        c.close()
    return ver, _item_view(r)


def deactivate(account: str, iid: str, *, by: str, if_match: int | None = None,
               now: float | None = None) -> int:
    """Entfernen = deaktivieren (Historie bleibt, nie hart löschen)."""
    now = time.time() if now is None else now
    c = _conn()
    try:
        _check_version(c, account, if_match)
        n = c.execute("UPDATE delta_profile_item SET active = 0, deactivated_at = ?, deactivated_by = ? "
                      "WHERE id = ? AND account = ? AND pending = 0 AND active = 1", (now, by, iid, account)).rowcount
        if not n:
            raise ProfileError(404, "not_found")
        ver = _bump(c, account, now)
    finally:
        c.close()
    return ver


def set_takt(account: str, stage: object, *, if_match: int | None = None, now: float | None = None) -> int:
    s = str(stage or "").strip().lower()
    if s not in TAKT_STAGES:
        raise ProfileError(422, "invalid_value", "stage")
    now = time.time() if now is None else now
    c = _conn()
    try:
        _check_version(c, account, if_match)
        c.execute("INSERT INTO delta_profile_meta(account, version, takt_stage, updated_at) VALUES (?, 0, ?, ?) "
                  "ON CONFLICT(account) DO UPDATE SET takt_stage = excluded.takt_stage", (account, s, now))
        ver = _bump(c, account, now)
    finally:
        c.close()
    return ver


def propose(account: str, kind: str, text: object, *, by: str, now: float | None = None) -> dict:
    """Eigener Agent schlägt vor (nie direkt aktiv). Gleicher Text aktiv oder offen: duplicate."""
    if kind not in PENDING_KINDS:
        raise ProfileError(422, "invalid_value", "kind")
    if kind == "takt":
        t = str(text or "").strip().lower()
        if t not in TAKT_STAGES:
            raise ProfileError(422, "invalid_value", "stage")
    else:
        t = _text(text)
    now = time.time() if now is None else now
    c = _conn()
    try:
        if _duplicate(c, account, kind, t):
            raise ProfileError(409, "duplicate")
        pid = "p_" + secrets.token_hex(4)
        c.execute("INSERT INTO delta_profile_item(id, account, kind, text, source_kind, source_by, source_via, "
                  "created_at, pending, proposed_by) VALUES (?,?,?,?,?,?,?,?,1,?)",
                  (pid, account, kind, t, "agent", by, "api", now, by))
        r = c.execute("SELECT * FROM delta_profile_item WHERE id = ?", (pid,)).fetchone()
    finally:
        c.close()
    log.info("[delta-profile] vorschlag kind=%s", kind)
    return _item_view(r)


def confirm(account: str, pid: str, *, by: str, via: str = "click", now: float | None = None) -> tuple[int, dict]:
    now = time.time() if now is None else now
    c = _conn()
    try:
        r = c.execute("SELECT * FROM delta_profile_item WHERE id = ? AND account = ? AND pending = 1",
                      (pid, account)).fetchone()
        if r is None:
            raise ProfileError(404, "not_found")
        if r["kind"] == "takt":
            c.execute("UPDATE delta_profile_item SET pending = 0, confirmed_at = ?, confirmed_by = ?, active = 0 "
                      "WHERE id = ?", (now, by, pid))
            c.execute("INSERT INTO delta_profile_meta(account, version, takt_stage, updated_at) VALUES (?, 0, ?, ?) "
                      "ON CONFLICT(account) DO UPDATE SET takt_stage = excluded.takt_stage", (account, r["text"], now))
        else:
            if r["kind"] == "prompt":
                c.execute("UPDATE delta_profile_item SET active = 0, deactivated_at = ?, deactivated_by = ? "
                          "WHERE account = ? AND kind = 'prompt' AND active = 1", (now, by, account))
            c.execute("UPDATE delta_profile_item SET pending = 0, active = 1, confirmed_at = ?, confirmed_by = ?, "
                      "source_via = ? WHERE id = ?", (now, by, via, pid))
        ver = _bump(c, account, now)
        r = c.execute("SELECT * FROM delta_profile_item WHERE id = ?", (pid,)).fetchone()
    finally:
        c.close()
    log.info("[delta-profile] vorschlag bestätigt kind=%s version=%d", r["kind"], ver)
    return ver, _item_view(r)


def reject(account: str, pid: str, *, by: str, now: float | None = None) -> None:
    now = time.time() if now is None else now
    c = _conn()
    try:
        n = c.execute("UPDATE delta_profile_item SET pending = 0, rejected_at = ?, deactivated_by = ? "
                      "WHERE id = ? AND account = ? AND pending = 1", (now, by, pid, account)).rowcount
    finally:
        c.close()
    if not n:
        raise ProfileError(404, "not_found")


def block(profile: dict | None, en: bool | None = None) -> str:
    """Text für Deltas Kontext (vor den Regeln/Fakten des Calls): stehende Regeln, Dauer-Wissen und
    Prompt-Zusatz des Kontos mit Version. Leer ohne Einträge."""
    if not profile:
        return ""
    from . import lang as call_lang  # noqa: PLC0415

    en = call_lang.is_en() if en is None else en
    parts: list[str] = []
    if profile.get("rules"):
        head = (f"Standing rules of this account (Delta profile v{profile['version']}), apply in every call:" if en
                else f"Feste Regeln dieses Kontos (Delta-Profil v{profile['version']}), gelten in jedem Call:")
        parts.append(head + "".join(f"\n- {r}" for r in profile["rules"]))
    if profile.get("dauer"):
        parts.append(("Lasting knowledge of this account:" if en else "Dauer-Wissen dieses Kontos:")
                     + "".join(f"\n- {d}" for d in profile["dauer"]))
    if profile.get("prompt"):
        parts.append(("Account addendum: " if en else "Zusatz des Kontos: ") + profile["prompt"])
    return "\n\n".join(parts)
