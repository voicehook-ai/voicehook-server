"""Handy-Layout B (PR #1157, Review Team 10.12.): Kanban-Deckel, Verlassen, ✕-Schlüssel, Tab-Falle, Bewegungsfrage.

Verhalten im Browser prüfen tests/e2e/mobile_pager_b.py und tests/e2e/plus_pill_phone.py. Hier ohne Browser:
die Deckel-Logik aus web/kanban.js per node (tests/js/kanban_cap.test.cjs) und die Verdrahtung in voice.html/en.html.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / "web"
JS_TEST = Path(__file__).parent / "js" / "kanban_cap.test.cjs"


def _src(name: str) -> str:
    return (WEB / name).read_text()


def test_kanban_cap_groups_first():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    r = subprocess.run([node, "--test", str(JS_TEST)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    assert "# fail 0" in r.stdout or "ℹ fail 0" in r.stdout


def test_kanban_cap_not_sliced_before_grouping():
    js = _src("kanban.js")
    assert "arr.slice(0, cap)" not in js, "Deckel schneidet wieder vor dem Gruppieren"
    assert "fill(list, arr, key, where, bud)" in js


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_leave_really_leaves(page):
    s = _src(page)
    m = re.search(r"function leaveCall\(\) \{(.*?)\n  \}", s, re.S)
    assert m, "leaveCall fehlt"
    body = m.group(1)
    assert "history.go(-2)" in body and "location.assign('/')" in body, "Verlassen navigiert nicht"
    assert "if (b && b.dataset.a === 'leave') leaveCall();" in s


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_invite_x_key_is_room_not_path(page):
    s = _src(page)
    m = re.search(r"function invKey\(\) \{ return 'vh-binv-off:' \+ (\w+)\(\); \}", s)
    assert m and m.group(1) == "invRoom", "✕-Schlüssel hängt nicht am Raum"
    room = re.search(r"function invRoom\(\) \{(.*?)\n  \}", s, re.S).group(1)
    assert "lkRoom" in room and "B.room" in room, "Raum wird nicht über den Call festgehalten"
    assert "'vh-binv-off:' + location.pathname" not in s


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_leave_dialog_tab_trap_and_no_motion_ask_on_hangup(page):
    s = _src(page)
    assert "if (e.key !== 'Tab' || $('vhb-leave').hidden) return;" in s, "Tab-Falle im Dialog fehlt"
    assert "if (t && !(t.id === 'btn-vh-call' && t.classList.contains('on'))) ask();" in s, "Auflegen fragt nach Bewegung"


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_ring_pauses_on_kanban_log_reduced_motion(page):
    s = _src(page)
    body = re.search(r"function ringHidden\(\) \{(.*?)\n  \}", s, re.S).group(1)
    assert "B.idx > 0" in body and "B.ov" in body and "vhb-kbd" in body, "Ring läuft hinter Kanban/Log weiter"
    assert "prefers-reduced-motion: reduce" in body
    assert "window.vhbRingHidden = ringHidden;" in s
    assert "if (window.vhbBg && window.vhbBg()) return !(window.vhbRingHidden && window.vhbRingHidden());" in s
    assert "document.hidden" in re.search(r"window.vhExpShouldRun = \(\) => \{(.*?)\n\};", s, re.S).group(1)


def test_lab_sleeps_on_long_cap():
    s = _src("lab/index.html")
    assert "if (cap >= 90) setTimeout(() => requestAnimationFrame(frame)" in s, "Lab weckt bei langem Deckel jedes Bild"
    assert "if (!run) { setTimeout(frame, 150); return; }" in s, "angehaltener Ring muss die rAF-Schleife verlassen"


def test_gate_counterprobe_switch():
    a = (ROOT / "scripts" / "abnahme.py").read_text()
    r = (ROOT / "scripts" / "abnahme_regress.py").read_text()
    assert 'return os.environ.get("VH_ABNAHME_RING_AUS") == "1"' in a and "rk, rs = ring_aus_kw()" in a
    assert '"vh-exp-ring-v1": "0", "vh-mode-v1": "speech"' in a
    assert "is_mobile=True, **ring_aus_kw())" in r


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_b_no_forced_layout_per_tick(page):
    """Gate 10.12. R3: erzwungene Layouts in B. Takt nur bei geänderter Signatur, Lesen gebündelt, A misst in B nicht."""
    s = _src(page)
    assert "var sg = layoutSig(); if (sg !== B.lsig) { B.lsig = sg; layoutSoon(); }" in s
    sig = re.search(r"function layoutSig\(\) \{(.*?)\n  \}", s, re.S).group(1)
    for bad in ("getBoundingClientRect", "offsetHeight", "clientWidth", "innerWidth", "innerHeight", "getComputedStyle"):
        assert bad not in sig, f"layoutSig liest Layout ({bad})"
    assert "function width() { if (!B.iw) B.iw = innerWidth; return B.iw; }" in s
    assert "if (!bOn) layout();" in s and "if (S.open && !bOn)" in s and "if (!H.classList.contains('vhb')) fitRing();" in s
    assert "S.th = H.classList.contains('vhb') ? S.peek : openH();" in s
    lay = re.search(r"  function layout\(\) \{\n    if \(!B.on\) return;(.*?)\n  \}", s, re.S).group(1)
    first_write = lay.index("setVar(")
    assert "getBoundingClientRect" not in lay[first_write:] and "offsetHeight" not in lay[first_write:], "Lesen nach Schreiben in layout()"


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_b_code_only_on_phone(page):
    """Desktop unverändert: beide Handy-Skripte kehren ohne html.vh-phone sofort zurück."""
    s = _src(page)
    n = s.count("  var H = document.documentElement;\n  if (!H.classList.contains('vh-phone')) return;")
    assert n >= 2, n


# ---- Bedingung Team 10.12.: VH_ABNAHME_RING_AUS nur von Hand, Gate misst ohne Schalter MIT Ring ----
RING_VAR = "VH_ABNAHME_RING_AUS"


def _load(name: str):
    import importlib.util  # noqa: PLC0415
    import sys  # noqa: PLC0415

    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location(f"_ring_{name}", ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_gate_ring_on_without_switch(monkeypatch):
    monkeypatch.delenv(RING_VAR, raising=False)
    assert _load("abnahme_regress").ring_aus_kw() == {}, "R3 ohne Schalter nicht mit Ring"
    a = _load("abnahme")
    assert a.ring_aus() is False and a.ring_aus_kw() == ({}, {}), "U5 ohne Schalter nicht mit Ring"
    for v in ("0", "", "true", "yes"):
        monkeypatch.setenv(RING_VAR, v)
        assert _load("abnahme_regress").ring_aus_kw() == {} and _load("abnahme").ring_aus_kw() == ({}, {}), v
    monkeypatch.setenv(RING_VAR, "1")   # Positivkontrolle: nur "1" schaltet ihn aus
    assert _load("abnahme_regress").ring_aus_kw() == {"reduced_motion": "reduce"}
    assert _load("abnahme").ring_aus_kw()[0] == {"reduced_motion": "reduce"}


def _py_sets_ring(path: Path, root: Path = ROOT) -> list[str]:
    import ast  # noqa: PLC0415

    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body:
            b0 = n.body[0]
            if isinstance(b0, ast.Expr) and isinstance(b0.value, ast.Constant) and isinstance(b0.value.value, str):
                docs.add(id(b0.value))
    reads = set()
    for n in ast.walk(tree):   # os.environ.get("VH_ABNAHME_RING_AUS") ist Lesen
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get"
                and isinstance(n.func.value, ast.Attribute) and n.func.value.attr == "environ" and n.args):
            reads.add(id(n.args[0]))
    bad = []
    for n in ast.walk(tree):
        if (isinstance(n, ast.Constant) and isinstance(n.value, str) and RING_VAR in n.value
                and id(n) not in docs and id(n) not in reads):
            bad.append(f"{path.relative_to(root)}:{n.lineno}")
    return bad


# Bewusste Ausnahme (Entscheidung 10.12., Ilka: "nicht still lockern"): GENAU EINE Stelle darf den Ring ausschalten,
# das D-Fenster in scripts/abnahme.py über den Seiten-Schalter (Konstante RING_D_AUS_JS: vhSetExp(false) und
# vhRingSet(false)). Grund: die D-Punkte messen Delta, nicht die Seite (Trace: Lab-Ring blockiert den Hauptthread bis
# 630 ms, erkannt − rms 529 -> 2 ms ohne Ring). U1–U5 und R3 bleiben MIT Ring. Jede andere Stelle, die den Ring per
# Env (VH_ABNAHME_RING_AUS) oder per Seiten-Schalter ausschaltet, bleibt ein Fehler.
RING_D_AUSNAHME = ("scripts/abnahme.py", "RING_D_AUS_JS")
_PAGE_RING_OFF = re.compile(r"vh(?:SetExp|RingSet)\(\s*(?:false|0)\s*\)")


def _page_ring_off(path: Path, root: Path = ROOT) -> list[str]:
    """Seiten-Schalter Ring aus (vhSetExp(false) / vhRingSet(false)) außerhalb der benannten Ausnahme."""
    import ast  # noqa: PLC0415

    txt = path.read_text(encoding="utf-8")
    hits = [i for i, ln in enumerate(txt.splitlines(), 1) if _PAGE_RING_OFF.search(ln)]
    if not hits:
        return []
    allowed: set[int] = set()
    rel = path.relative_to(root).as_posix()
    if path.suffix == ".py" and rel == RING_D_AUSNAHME[0]:
        for n in ast.walk(ast.parse(txt)):
            if (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == RING_D_AUSNAHME[1]
                                                  for t in n.targets)):
                allowed |= set(range(n.lineno, (n.end_lineno or n.lineno) + 1))
    return [f"{rel}:{i}" for i in hits if i not in allowed]


def _ring_scan(root: Path = ROOT) -> list[str]:
    bad: list[str] = []
    for d in ("scripts", "infra", ".github"):
        base = root / d
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if not p.is_file() or p.suffix in (".md", ".pyc") or "__pycache__" in p.parts:
                continue
            try:
                txt = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            bad += _page_ring_off(p, root)
            if RING_VAR not in txt:
                continue
            if p.suffix == ".py":
                bad += _py_sets_ring(p, root)
            else:   # Shell, systemd, YAML, Workflows: jede Nennung wäre ein Setzen
                bad += [f"{p.relative_to(root)}:{i}" for i, ln in enumerate(txt.splitlines(), 1) if RING_VAR in ln]
    return bad


def test_no_script_sets_ring_switch():
    bad = _ring_scan()
    assert not bad, f"Ring-Schalter wird gesetzt (außer der Ausnahme {RING_D_AUSNAHME}): {bad}"


def test_ring_ausnahme_existiert_und_ist_die_einzige(tmp_path):
    """Die Ausnahme ist wirklich da (sonst wäre sie tote Lockerung), und nur sie: dieselbe Zeile außerhalb der
    Konstante, in einer anderen Datei oder als Shell/Workflow wird gefunden (Positivkontrolle)."""
    src = (ROOT / RING_D_AUSNAHME[0]).read_text(encoding="utf-8")
    assert f"{RING_D_AUSNAHME[1]} = " in src and _PAGE_RING_OFF.search(src)
    (tmp_path / "scripts").mkdir()
    (tmp_path / ".github").mkdir()
    (tmp_path / "scripts" / "abnahme.py").write_text(
        'RING_D_AUS_JS = """() => { window.vhSetExp(false); window.vhRingSet(false); }"""\n'
        'ANDERS = "window.vhRingSet(false)"\n', encoding="utf-8")
    (tmp_path / "scripts" / "abnahme_regress.py").write_text('X = "vhSetExp(false)"\n', encoding="utf-8")
    (tmp_path / ".github" / "ci.yml").write_text("run: page.evaluate('vhRingSet(false)')\n", encoding="utf-8")
    assert sorted(_ring_scan(tmp_path)) == [".github/ci.yml:1", "scripts/abnahme.py:2", "scripts/abnahme_regress.py:1"]


def test_ring_switch_scan_catches_setting(tmp_path):
    """Positivkontrolle für den Scan: ein Setzen in Python wird gefunden, Lesen und Docstring nicht."""
    f = tmp_path / "x.py"
    f.write_text('"""Doku: VH_ABNAHME_RING_AUS=1 nur von Hand."""\nimport os\n'
                 'a = os.environ.get("VH_ABNAHME_RING_AUS")\nos.environ["VH_ABNAHME_RING_AUS"] = "1"\n', encoding="utf-8")
    assert _py_sets_ring(f, tmp_path) == ["x.py:4"]
