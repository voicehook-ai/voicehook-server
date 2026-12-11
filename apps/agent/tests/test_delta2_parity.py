"""Abgleich alter Worker gegen Delta 2 (Review #970, GATE-7): jede Funktion des alten Workers ist bewertet.
Rot, wenn (1) der alte Worker ein Topic, eine RPC oder ein Raum-Ereignis ohne Bewertung hat, (2) eine Bewertung „da“
sagt, Delta 2 es im Code aber nicht hat, (3) Delta 2 es hat, die Bewertung aber noch „fehlt“ sagt, (4) „weg“ oder
„fehlt“ ohne Grund steht oder (5) ein Wert nicht aufgelöst werden konnte."""

import importlib.util
import sys
from pathlib import Path

_P = Path(__file__).resolve().parents[3] / "scripts" / "delta2_parity.py"
_spec = importlib.util.spec_from_file_location("delta2_parity", _P)
par = importlib.util.module_from_spec(_spec)
sys.modules["delta2_parity"] = par
_spec.loader.exec_module(par)

from agent.delta2.parity import PARITY, VISIBLE  # noqa: E402


def test_every_entry_of_the_old_worker_is_rated_and_ratings_hold():
    rows = par.table()
    assert rows, "Abgleich leer: die Extraktion findet nichts"
    unresolved = [f"{k}:{v}" for k, v, _o, _n in rows if v.startswith("?")]
    assert not unresolved, f"nicht aufgelöst: {unresolved}"
    missing = [f"{k}:{v}" for k, v, o, _n in rows if o and f"{k}:{v}" not in PARITY]
    assert not missing, f"ohne Bewertung in delta2/parity.py: {missing}"
    have = {f"{k}:{v}": n for k, v, _o, n in rows}
    wrong_da = [key for key, (st, _w) in PARITY.items() if st == "da" and not have.get(key)]
    assert not wrong_da, f"„da“, aber nicht im Delta-2-Code: {wrong_da}"
    stale = [key for key, (st, _w) in PARITY.items() if st == "fehlt" and have.get(key)]
    assert not stale, f"Delta 2 hat es, Bewertung sagt noch „fehlt“: {stale}"


def test_ratings_are_valid_and_explained():
    for key, (st, why) in PARITY.items():
        assert st in ("da", "weg", "fehlt"), key
        assert why.strip(), f"{key}: Grund fehlt"
        assert key.split(":", 1)[0] in ("topic", "rpc", "room"), key


def test_no_rating_for_entries_that_do_not_exist():
    keys = {f"{k}:{v}" for k, v, _o, _n in par.table()}
    ghost = sorted(set(PARITY) - keys)
    assert not ghost, f"Bewertung ohne Eintrag im Code (umbenannt oder weg?): {ghost}"


def test_every_weg_is_visible():
    """Review #971: „weg“ darf nicht still bleiben."""
    weg = {k for k, (st, _w) in PARITY.items() if st == "weg"}
    assert weg == set(VISIBLE), f"weg ohne Spalte sichtbar oder sichtbar ohne weg: {weg ^ set(VISIBLE)}"
    from agent.delta2.worker import UNSUPPORTED

    agent_topics = {k.split(":", 1)[1] for k in weg if k.split(":", 1)[1].startswith("operator.")}
    assert agent_topics == set(UNSUPPORTED), "jedes weg-Topic eines Agenten bekommt eine Antwort"
    assert "delta-rule" in UNSUPPORTED["operator.persona"]
