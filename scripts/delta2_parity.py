"""Abgleich alter Worker gegen Delta 2 (Review #970, GATE-7): welche Datenkanal-Topics, RPC-Methoden und
Raum-Ereignisse der alte Worker behandelt und ob Delta 2 sie hat. Die Liste kommt aus dem Code (ast), nicht aus dem
Gedächtnis; die Bewertung je Eintrag steht in apps/agent/delta2/parity.py, der Test test_delta2_parity.py wird rot,
sobald ein Eintrag ohne Bewertung auftaucht oder eine Bewertung nicht mehr stimmt.

Aufruf: python scripts/delta2_parity.py [--markdown]"""

from __future__ import annotations

import argparse
import ast
import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPS = ROOT / "apps"
sys.path.insert(0, str(APPS))

# Module, die ein Worker benutzt; ihre RPCs zählen, wenn der Worker ihren Hub registriert
RPC_MODULES = {"decisions": "agent.decisions", "deltanotes": "agent.deltanotes", "kanban_live": "agent.kanban_live"}
# Gemeinsame Bausteine des alten Workers, die eine RPC selbst registrieren: ein AUFRUF zählt (nie ein Kommentar)
BUILDER_RPCS = {"_build_qnet": ("agent.question_check", "RPC_CHECK")}
OLD_FILES = ["agent/worker.py", "agent/relay.py"]
D2_DIR = "agent/delta2"


def _mod_for(path: Path) -> str:
    rel = path.relative_to(APPS).with_suffix("")
    return ".".join(rel.parts)


def _resolve(node: ast.AST, mod, aliases: dict[str, str]) -> list[str]:
    """Konstante oder String -> Wert(e). Unbekanntes -> '?<Quelltext>' (sichtbar, nie still weg)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return [v for e in node.elts for v in _resolve(e, mod, aliases)]
    src = ast.unparse(node)
    local = aliases.get(f"={src}")   # lokal importierte Konstante, Schleifenvariable, self.KONSTANTE
    if local is not None:
        return list(local)
    try:
        if isinstance(node, ast.Name):
            v = getattr(mod, node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            base = aliases.get(node.value.id) or getattr(getattr(mod, node.value.id, None), "__name__", None)
            v = getattr(importlib.import_module(base), node.attr) if base else getattr(getattr(mod, node.value.id), node.attr)
        else:
            return [f"?{src}"]
    except Exception:  # noqa: BLE001
        return [f"?{src}"]
    if isinstance(v, str):
        return [v]
    if isinstance(v, (tuple, list, set, frozenset)) and all(isinstance(x, str) for x in v):
        return list(v)
    if isinstance(v, dict) and v and all(isinstance(x, str) for x in v):   # topic in {topic: ...}
        return list(v)
    return [f"?{src}"]


def _aliases(tree: ast.AST, modname: str) -> dict[str, str]:
    """`from . import x as y` / `from .x import y` in Funktionen: Name -> Modul (für Attribut-Konstanten)."""
    out: dict[str, str] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:
                parts = modname.split(".")[: -n.level]
                base = ".".join(parts + ([n.module] if n.module else []))
            for a in n.names:
                full = f"{base}.{a.name}"
                try:
                    importlib.import_module(full)
                    out[a.asname or a.name] = full
                except Exception:  # noqa: BLE001
                    try:   # kein Modul: eine Konstante aus dem Modul (from .decisions import TOPIC_VOTE)
                        v = getattr(importlib.import_module(base), a.name)
                        if isinstance(v, str):
                            out[f"={a.asname or a.name}"] = (v,)
                        elif isinstance(v, (tuple, list, frozenset, set)) and all(isinstance(x, str) for x in v):
                            out[f"={a.asname or a.name}"] = tuple(v)
                    except Exception:  # noqa: BLE001
                        pass
        # for ev in ("a", "b"): room.on(ev, ...)
        if isinstance(n, ast.For) and isinstance(n.target, ast.Name) and isinstance(n.iter, (ast.Tuple, ast.List)):
            vals = tuple(e.value for e in n.iter.elts if isinstance(e, ast.Constant) and isinstance(e.value, str))
            if vals:
                out[f"={n.target.id}"] = vals
        # Klassenkonstante X = ("a", "b") -> self.X
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) and isinstance(
                n.value, (ast.Tuple, ast.List)):
            vals = tuple(e.value for e in n.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str))
            if vals and len(vals) == len(n.value.elts):
                out[f"=self.{n.targets[0].id}"] = vals
    return out


def scan(files: list[Path]) -> dict[str, set[str]]:
    """-> {"topic": {...}, "rpc": {...}, "room": {...}} für die gegebenen Dateien."""
    found = {"topic": set(), "rpc": set(), "room": set()}
    hubs: set[str] = set()
    for f in files:
        modname = _mod_for(f)
        mod = importlib.import_module(modname)
        src = f.read_text(encoding="utf-8")
        tree = ast.parse(src)
        al = _aliases(tree, modname)
        for n in ast.walk(tree):
            # x.topic == Y / x.topic in (Y, Z) / topic == Y (Variable heißt topic)
            if isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], (ast.Eq, ast.In)):
                left = n.left
                is_topic = (isinstance(left, ast.Attribute) and left.attr == "topic") or (
                    isinstance(left, ast.Name) and left.id == "topic")
                if is_topic:
                    for v in _resolve(n.comparators[0], mod, al):
                        found["topic"].add(v)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
                # room.on("ereignis", ...) / session.on(...) zählt nicht, nur Raum
                if n.func.attr == "on" and n.args and "room" in ast.unparse(n.func.value):
                    for v in _resolve(n.args[0], mod, al):
                        found["room"].add(v)
                if n.func.attr == "register" and isinstance(n.func.value, ast.Name):
                    hubs.add(n.func.value.id)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in BUILDER_RPCS:
                bm, bname = BUILDER_RPCS[n.func.id]
                found["rpc"].add(getattr(importlib.import_module(bm), bname))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "reg" and n.args:
                for v in _resolve(n.args[0], mod, al):
                    found["rpc"].add(v)
            # Topic-Tabelle (relay.topic_dispatch): Schlüssel eines dict-Rückgabewerts
            if isinstance(n, ast.FunctionDef) and n.name == "topic_dispatch":
                for r in ast.walk(n):
                    if isinstance(r, ast.Dict):
                        for k in r.keys:
                            if k is not None:
                                for v in _resolve(k, mod, al):
                                    found["topic"].add(v)
            # Topic-Konstanten in KNOWN_TOPICS (Delta 2)
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "KNOWN_TOPICS" for t in n.targets):
                for v in _resolve(n.value, mod, al):
                    found["topic"].add(v)
        # benutzte Hubs: deren RPCs zählen (decisions.Hub, deltanotes.Hub, KanbanLive)
        for key, m in RPC_MODULES.items():
            uses = (f"from ..{key} import" in src or f"from .{key} import" in src or f"{key}." in src)
            if uses:
                rm = importlib.import_module(m)
                for name in ("RPC_METHOD", "RPC_LIST", "RPC_TASKS"):
                    if isinstance(getattr(rm, name, None), str):
                        found["rpc"].add(getattr(rm, name))
    del hubs
    return found


def old_files() -> list[Path]:
    return [APPS / f for f in OLD_FILES]


def d2_files() -> list[Path]:
    return sorted(p for p in (APPS / D2_DIR).glob("*.py") if p.name not in ("__init__.py", "parity.py"))


def table() -> list[tuple[str, str, bool, bool]]:
    old, new = scan(old_files()), scan(d2_files())
    rows = []
    for kind in ("topic", "rpc", "room"):
        for v in sorted(old[kind] | new[kind]):
            rows.append((kind, v, v in old[kind], v in new[kind]))
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--markdown", action="store_true")
    a = ap.parse_args(argv)
    from agent.delta2.parity import PARITY

    rows = table()
    if a.markdown:
        print("| Art | Eintrag | alt | Delta 2 | Bewertung | Grund |\n|---|---|---|---|---|---|")
    for kind, v, o, n in rows:
        st, why = PARITY.get(f"{kind}:{v}", ("UNBEWERTET", ""))
        if a.markdown:
            print(f"| {kind} | `{v}` | {'ja' if o else '-'} | {'ja' if n else '-'} | {st} | {why} |")
        else:
            print(f"{kind:5} {v:40} alt={'ja' if o else '- '} d2={'ja' if n else '- '} {st:10} {why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
