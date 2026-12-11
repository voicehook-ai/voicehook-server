"""Gast am Agenten-Chip und im Board-Kopf (Produktentscheidung 12.11.: Heads treten immer mit Schlüssel bei).

Logik in tests/js/agent_guest.test.cjs (node --test, Funktionen direkt aus voice.html). Hier die
Verdrahtung in voice.html/en.html: nur Slot "agent", signiertes vh.owner_agent=1, reaktiv bei
participant_attributes_changed, Texte DE+EN ohne Gedankenstrich.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / "web"
JS_TEST = Path(__file__).parent / "js" / "agent_guest.test.cjs"


def _src(name: str = "voice.html") -> str:
    return (WEB / name).read_text()


def _fn(src: str, name: str, nxt: str) -> str:
    i = src.index(f"function {name}(")
    return src[i : src.index(nxt, i)]


def test_agent_guest_js():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    r = subprocess.run([node, "--test", str(JS_TEST)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
    assert "# fail 0" in r.stdout or "ℹ fail 0" in r.stdout


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_i18n_keys(page):
    src = _src(page)
    assert src.count("'pres.guest':") == 2
    assert "'pres.guest': 'Gast'" in src and "'pres.guest': 'guest'" in src


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_guest_only_signed_owner_attr(page):
    src = _src(page)
    g = _fn(src, "vhAgentGuestFor", "\n")
    assert "p.attributes['vh.owner_agent'] === '1'" in g
    chip = _fn(src, "vhAgentChipText", "\n}")
    assert "vhAgentGuestById[id] ? `${t} · ${vhT('pres.guest')}` : t" in chip


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_set_only_for_agent_slot_and_reactive(page):
    src = _src(page)
    rem = _fn(src, "vhRememberAgentLabel", "function vhAgentJoiningSet(")
    assert "vhAgentGuestById[p.identity] = g;" in rem
    assert "vhOppRender()" in rem  # Board-Kopf neu, wenn Gast per Attribut wechselt
    # Attribut-Änderung erreicht vhRememberAgentLabel nur für Slot "agent" (nie Delta/Worker/Caretaker)
    i = src.index("const vhRefreshAgentLabel = (p) => {")
    ref = src[i : src.index("};", i)]
    assert "vhPresenceSlotForP(p) !== 'agent'" in ref and "vhRememberAgentLabel(p);" in ref
    assert (
        "room.on(RoomEvent.ParticipantAttributesChanged, (_c, p) => vhRefreshAgentLabel(p))" in src
    )
    rm = _fn(src, "vhOpRemove", "function vhOpChip(")
    assert "delete vhAgentGuestById[id];" in rm


@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_board_head_marks_guest(page):
    head = _fn(_src(page), "vhOppHead", "function vhOppList(")
    assert "vhOppNm(lb, vhAgentGuestById[id] ? vhT('pres.guest') : '')" in head


def test_texts_without_dash():
    src = _src()
    for t in ("'pres.guest': 'Gast'", "'pres.guest': 'guest'"):
        assert "–" not in t and "—" not in t and t in src
