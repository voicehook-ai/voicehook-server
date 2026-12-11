#!/usr/bin/env python3
"""Prüft die Kanban-Migration Stufe 1 (Entscheidungen kanonisch, Entscheidung 32) an einer KOPIE.

Kopiert NICHT selbst: arbeitet nur auf dem übergebenen Pfad, den vorher jemand kopiert hat
(z. B. `sqlite3 /opt/voicehook/state/kanban.sqlite ".backup /tmp/kanban-kopie.sqlite"`).
Führt dieselbe Migration aus wie kanban_store.connect() (kanban_store.init_schema) und gibt
nur Metadaten aus: Anzahl Konten und Entscheidungen, max number je Konto vor/nach, number
unverändert, call_number == number, next_dec > max, PRAGMA integrity_check. Keine Inhalte; Konten nur als kurzer Hash.

    .venv/bin/python scripts/kanban_migrate_check.py /pfad/zur/kopie.sqlite [--json]

Exit 0 = ok, 1 = Prüfung fehlgeschlagen, 2 = Datei fehlt.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps"))

from agent import kanban_store as ks  # noqa: E402


def _h(account: str) -> str:
    return hashlib.sha256(account.encode()).hexdigest()[:10]


def _tables(c) -> set[str]:
    return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _max_by_account(c) -> dict[str, tuple[int | None, int]]:
    if "kanban_decision" not in _tables(c):
        return {}
    return {r[0]: (r[1], r[2]) for r in
            c.execute("SELECT account, MAX(number), COUNT(*) FROM kanban_decision GROUP BY account")}


def _numbers(c) -> dict[tuple[str, str], int | None]:
    if "kanban_decision" not in _tables(c):
        return {}
    return {(r[0], r[1]): r[2] for r in c.execute("SELECT account, decision_id, number FROM kanban_decision")}


def check(path: Path) -> dict:
    c = sqlite3.connect(str(path), isolation_level=None)
    c.row_factory = sqlite3.Row
    try:
        version_before = c.execute("PRAGMA user_version").fetchone()[0]
        before = _max_by_account(c)
        nums_before = _numbers(c)   # nur im Speicher, wird nie ausgegeben
        migrated = version_before < ks.SCHEMA_VERSION
        ks.init_schema(c)
        after = _max_by_account(c)
        next_dec = {r[0]: r[1] for r in c.execute("SELECT account, next_dec FROM kanban_account")}
        integrity = "; ".join(r[0] for r in c.execute("PRAGMA integrity_check"))
        per = []
        for acc in sorted(after):
            mx, n = after[acc]
            rows = c.execute("SELECT decision_id, number, call_number FROM kanban_decision WHERE account = ?",
                             (acc,)).fetchall()
            unchanged = all(nums_before.get((acc, r[0]), r[1]) == r[1] for r in rows)
            cn_eq = all(r[2] == r[1] for r in rows if (acc, r[0]) in nums_before)
            nd = next_dec.get(acc)
            per.append({"account": _h(acc), "n": n, "max_before": before.get(acc, (None, 0))[0],
                        "max_after": mx, "numbers_unchanged": unchanged, "call_number_eq": cn_eq,
                        "next_dec": nd, "next_dec_ok": nd is not None and nd > (mx or 0)})
        callnr_missing = c.execute("SELECT COUNT(*) FROM kanban_decision WHERE call_number IS NULL"
                                   " AND number IS NOT NULL").fetchone()[0]
        version_after = c.execute("PRAGMA user_version").fetchone()[0]
        n_dec = c.execute("SELECT COUNT(*) FROM kanban_decision").fetchone()[0]
        n_acc = len(set(next_dec) | set(after))
    finally:
        c.close()
    ok = (integrity == "ok" and version_after >= ks.SCHEMA_VERSION
          and all(x["next_dec_ok"] and x["numbers_unchanged"] and x["call_number_eq"] for x in per))
    return {"ok": ok, "migrated": migrated, "user_version_before": version_before,
            "user_version_after": version_after, "accounts": n_acc, "decisions": n_dec,
            "call_number_null": callnr_missing, "integrity": integrity, "per_account": per}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("path", help="Pfad zur KOPIE von kanban.sqlite (wird verändert)")
    ap.add_argument("--json", action="store_true", help="Ausgabe als JSON")
    a = ap.parse_args(argv)
    p = Path(a.path)
    if not p.is_file():
        print(f"Datei fehlt: {p}", file=sys.stderr)
        return 2
    out = check(p)
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print(f"ok={out['ok']} migriert={out['migrated']} user_version {out['user_version_before']}"
              f" -> {out['user_version_after']} Konten={out['accounts']} Entscheidungen={out['decisions']}"
              f" call_number_null={out['call_number_null']} integrity={out['integrity']}")
        for x in out["per_account"]:
            print(f"  konto {x['account']}: n={x['n']} max vorher={x['max_before']} nachher={x['max_after']}"
                  f" unverändert={x['numbers_unchanged']} call_number=number={x['call_number_eq']} next_dec={x['next_dec']} ok={x['next_dec_ok']}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
