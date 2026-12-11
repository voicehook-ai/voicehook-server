"""Rückwirkend: Stufe "login" (und "signup") für Räume, deren Konto schon in Gratis-/Wallet-/
Ledger-Daten steht, in funnel.sqlite festhalten (23.10., Schrittdauern).

Warum: free_rooms hält nur 7 Tage (freetier._KEEP_DAYS). Danach weiß der Funnel nicht mehr,
dass ein Raum ein Konto hatte. Neue Räume merken das seit diesem PR selbst (funnel_store.label
mit account, /api/room/pay, POST /api/funnel/event stage=login). Für die Räume davor schreibt
dieses Skript dieselbe Markierung nach: nur Stufe und Zeitpunkt, kein Konto in funnel.sqlite. Der
Zeitpunkt ist der Zeitpunkt der Verknüpfung (Raum angelegt bzw. Wallet gebunden bzw. erster
Ledger-Start).

Idempotent: INSERT OR IGNORE. Zweiter Lauf = gleicher Stand ("neu" 0).
Liest freetier.sqlite und billing.sqlite nur (mode=ro), schreibt nur funnel.sqlite.
Aufruf auf der Box: vh-admin funnel-backfill (Vorschau) bzw. vh-admin funnel-backfill --apply.
"""

from __future__ import annotations

import sqlite3

from . import admin_funnel, funnel_store


def candidates() -> dict[str, tuple[str, float]]:
    """{Raum: (Konto, Zeitpunkt der Verknüpfung)} für etikettierte Räume, nur lesend."""
    tl = funnel_store.timeline(0.0, float("inf"))
    if not tl:
        return {}
    state = admin_funnel._state_dir()
    out: dict[str, tuple[str, float]] = {}
    fpath = state / "freetier.sqlite"
    if fpath.exists():
        fconn = admin_funnel._ro(fpath)
        try:
            for room, acc in fconn.execute("SELECT room, account FROM free_rooms WHERE account IS NOT NULL"):
                if room in tl:
                    out[room] = (acc, tl[room]["created_at"])
        finally:
            fconn.close()
    bpath = state / "billing.sqlite"
    if bpath.exists():
        bconn = admin_funnel._ro(bpath)
        try:
            for room, acc, created in bconn.execute("SELECT room, account_id, created_at FROM room_wallets"):
                t = admin_funnel._iso_ts(created)
                if room in tl and acc and t is not None and (room not in out or t < out[room][1]):
                    out[room] = (acc, max(t, tl[room]["created_at"]))
            try:
                rows = bconn.execute("SELECT room, account_id, MIN(started_at) FROM call_ledger"
                                     " WHERE account_id IS NOT NULL GROUP BY room, account_id").fetchall()
            except sqlite3.OperationalError:
                rows = []
            for room, acc, st in rows:
                t = admin_funnel._iso_ts(st)
                if room in tl and room not in out and t is not None:
                    out[room] = (acc, max(t, tl[room]["created_at"]))
        finally:
            bconn.close()
    return out


def run(apply: bool = False) -> dict[str, int]:
    """-> {"rooms": Räume mit Konto, "new": davon ohne login-Stufe (werden mit apply geschrieben)}."""
    cand = candidates()
    tl = funnel_store.timeline(0.0, float("inf"))
    # Ausnahme-Konten bekommen statt login die Stufe internal (funnel_store._login): auch das ist
    # erledigt, sonst meldet jeder weitere Lauf dieselben Räume als neu (Prod 27.10.: 92 von 92 intern)
    todo = {r: v for r, v in cand.items()
            if not {"login", "internal"} & set(tl.get(r, {}).get("stages", {}))}
    if apply:
        for room, (acc, t) in sorted(todo.items()):
            funnel_store.mark_login(room, acc, account_created=admin_funnel.account_created_ts(acc), now=t)
    return {"rooms": len(cand), "new": len(todo)}
