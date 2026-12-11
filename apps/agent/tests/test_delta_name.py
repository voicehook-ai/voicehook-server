"""Delta heißt nur "Delta" (Produktentscheidung 10.10.2026, deutscher Call: "Delta Agent" soll weg).

1. Kein gesprochener Text im Agenten-Code nennt Delta "Delta Agent" / "Delta-Agent".
   Geprüft werden alle String-Konstanten in apps/agent/*.py außer Docstrings.
2. Der Kern (Normal + Live, DE + EN) weist Delta an, sich nur "Delta" zu nennen.
"""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

from agent import core
from agent import lang as call_lang

AGENT_DIR = pathlib.Path(core.__file__).parent
DELTA_AGENT = re.compile(r"\bDelta[\s-]+Agent", re.IGNORECASE)


def _spoken_constants(path: pathlib.Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docs.add(id(body[0].value))
    return [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


def test_regex_trifft_varianten():
    for bad in ("Ich bin Delta Agent.", "der Delta-Agent", "delta agent"):
        assert DELTA_AGENT.search(bad)
    for ok in ("Ich bin Delta.", "Delta, dein Agent kommt", "Deltas Stimme"):
        assert not DELTA_AGENT.search(ok)


def test_kein_delta_agent_in_gesprochenen_texten():
    files = sorted(AGENT_DIR.glob("*.py"))
    assert files
    hits = [(f.name, s) for f in files for s in _spoken_constants(f) if DELTA_AGENT.search(s)]
    assert hits == []


@pytest.mark.parametrize("lang,rule", [("de", "Nenn dich nur Delta."),
                                       ("en", "Call yourself just Delta.")])
def test_kern_nennt_sich_nur_delta(lang, rule):
    prev = call_lang.current()
    call_lang.set_current(lang)
    try:
        for t in (core.core_normal(None), core.core_normal("Claude", "Inhaber"),
                  core.core_live("Claude")):
            assert rule in t
            assert not DELTA_AGENT.search(t)
    finally:
        call_lang.set_current(prev)


def test_kein_delta_agent_in_der_seite():
    """Chip-Fallback und Tooltip (vor dem i18n-Lauf sichtbar) heißen auch nur "Delta"."""
    web = AGENT_DIR.parents[1] / "web"
    for name in ("voice.html", "en.html"):
        assert not DELTA_AGENT.search((web / name).read_text(encoding="utf-8")), name
