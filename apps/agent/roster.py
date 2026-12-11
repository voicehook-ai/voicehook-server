"""Zuständigkeits-Roster je Konto (Karte XXXXXXXX, Produktentscheidung 10.11.2026 im Call: Delta braucht in JEDEM Call
eine vollständige Übersicht, wer für was zuständig ist, „Permanent natürlich für jeden“).

Je Konto und Agent eine Zeile in kanban.sqlite (account_roster). Automatisch gefüllt: jeder signierte
eigene Agent des Kontos, der einem Call beitritt (kanban_live.is_owner_agent; Gäste nie). Die Zuständigkeit
kommt aus dem Session-Titel nach dem Namen („[R] 🛡️ Bodo · Head of Infrastructure & Security · devbox,
Secrets“ -> name Bodo, areas „Head of Infrastructure & Security · devbox, Secrets“). Gepflegte Zeilen
(source agent oder owner) schlagen die automatische; ein späterer Join ändert dann nur last_seen.
Nichts wird automatisch gelöscht: wer lange fehlt, steht mit „zuletzt gesehen“ da (keine stille Grenze).
Inhalte nie loggen, nur Anzahlen.
"""
from __future__ import annotations

import time
from typing import Any

SOURCES = ("auto", "agent", "owner")


class OwnerSet(ValueError):
    """Der Inhaber hat die Zeile gepflegt (source owner): ein Agent überschreibt sie nicht (Team 22.11.)."""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS account_roster (
  account TEXT NOT NULL, name TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', areas TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'auto', first_seen REAL, last_seen REAL, updated_at REAL NOT NULL,
  PRIMARY KEY (account, name));
"""


def _conn():
    from . import kanban_store as ks  # noqa: PLC0415  (gleiche Datei kanban.sqlite, 0600)

    c = ks.connect()
    c.executescript(_SCHEMA)
    return c


def _norm(s: object) -> str:
    return " ".join(str(s or "").split())


def split_label(label: str) -> tuple[str, str]:
    """Session-Titel -> (Name, Zuständigkeit). Name = Vorname (addressing.first_name) bzw. das erste
    Segment vor " · "; Zuständigkeit = alle weiteren Segmente."""
    from .addressing import first_name  # noqa: PLC0415

    lb = _norm(label)
    parts = [p.strip() for p in lb.split("·")]
    name = first_name(lb) or (parts[0] if parts else lb)
    areas = " · ".join(p for p in parts[1:] if p)
    return _norm(name)[:80], areas


def note_seen(account: str | None, label: str, *, now: float | None = None) -> str | None:
    """Agent des Kontos ist im Call: Zeile anlegen (source auto) bzw. last_seen nachziehen.
    Eine gepflegte Zuständigkeit (agent/owner) bleibt unverändert. -> Name oder None."""
    if not account or not _norm(label):
        return None
    name, areas = split_label(label)
    if not name:
        return None
    t = time.time() if now is None else now
    c = _conn()
    try:
        row = c.execute("SELECT source FROM account_roster WHERE account=? AND name=?", (account, name)).fetchone()
        if row is None:
            c.execute("INSERT INTO account_roster (account, name, label, areas, source, first_seen, last_seen, "
                      "updated_at) VALUES (?,?,?,?, 'auto', ?, ?, ?)", (account, name, _norm(label), areas, t, t, t))
        elif row[0] == "auto":
            c.execute("UPDATE account_roster SET label=?, areas=?, last_seen=?, updated_at=? WHERE account=? AND "
                      "name=?", (_norm(label), areas, t, t, account, name))
        else:
            c.execute("UPDATE account_roster SET label=?, last_seen=? WHERE account=? AND name=?",
                      (_norm(label), t, account, name))
        c.commit()
    finally:
        c.close()
    return name


def set_entry(account: str, name: str, areas: str, *, source: str, label: str = "",
              now: float | None = None) -> dict:
    """Zuständigkeit pflegen (Agent für sich, Inhaber für jeden; Import aus einer Quelle). Was der Inhaber
    gepflegt hat, gilt: jede andere Quelle (agent, auto) bekommt dann OwnerSet statt still zu überschreiben."""
    if source not in SOURCES:
        raise ValueError("source")
    n, a = _norm(name)[:80], _norm(areas)
    if not account or not n or not a:
        raise ValueError("account, name und areas nötig")
    t = time.time() if now is None else now
    c = _conn()
    try:
        # atomar (Team 22.11.): nur der Inhaber überschreibt eine Inhaber-Zeile; jede andere Quelle
        # (agent, auto) ändert sie nicht, changes() == 0 -> OwnerSet. Neue Zeile: changes() == 1.
        guard = "" if source == "owner" else " WHERE account_roster.source != 'owner'"
        c.execute("INSERT INTO account_roster (account, name, label, areas, source, first_seen, last_seen, updated_at)"
                  " VALUES (?,?,?,?,?, NULL, NULL, ?) ON CONFLICT(account, name) DO UPDATE SET areas=excluded.areas,"
                  " source=excluded.source, updated_at=excluded.updated_at,"
                  " label=CASE WHEN excluded.label != '' THEN excluded.label ELSE account_roster.label END" + guard,
                  (account, n, _norm(label), a, source, t))
        if c.execute("SELECT changes()").fetchone()[0] == 0:
            raise OwnerSet("vom Inhaber gepflegt")
        c.commit()
    finally:
        c.close()
    return {"name": n, "areas": a, "source": source}


def rows(account: str | None) -> list[dict[str, Any]]:
    """Ganzes Roster des Kontos, nach Name."""
    if not account:
        return []
    c = _conn()
    try:
        cur = c.execute("SELECT name, label, areas, source, first_seen, last_seen FROM account_roster "
                        "WHERE account=? ORDER BY name COLLATE NOCASE", (account,))
        return [{"name": r[0], "label": r[1], "areas": r[2], "source": r[3], "first_seen": r[4],
                 "last_seen": r[5]} for r in cur.fetchall()]
    finally:
        c.close()


def _day(ts: float | None) -> str:
    if not ts:
        return ""
    return time.strftime("%d.%m.", time.localtime(ts))


def absent_rows(roster: list[dict], present_names: set[str], en: bool) -> list[str]:
    """Zeilen für Deltas Zuständigkeitskarte: wer im Roster steht, aber nicht im Call ist."""
    low = {n.casefold() for n in present_names}
    out = []
    for r in roster:
        if r["name"].casefold() in low or not r.get("areas"):
            continue
        seen = _day(r.get("last_seen"))
        tail = (f"not in the call (last seen {seen})" if seen else "not in the call") if en else \
            (f"nicht im Call (zuletzt gesehen {seen})" if seen else "nicht im Call")
        out.append(f"{'agent' if en else 'Agent'} {r['name']}: "
                   f"{'responsible for' if en else 'zuständig für'} {r['areas']}; {tail}.")
    return out
