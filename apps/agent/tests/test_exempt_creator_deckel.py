"""Auflage #1135: ungezählte Agent-Calls eines ausgenommenen Erstellers (ohne Login geöffnet) haben eine harte
Höchstdauer, eine eigene Ledger-Kategorie (fällt in der Kostenübersicht auf) und zeigen dem Browser keine Rohkosten
(der Öffnende kann ein Fremder mit durchgereichtem Link sein)."""
from agent import freetier
from agent import worker as w
from agent.billing import ledger

KEYS = ["k1"]


def test_free_budget_erkennt_ersteller_raum_und_admin_raum_nicht():
    freetier.register_room("ec-room", "normal", KEYS, exempt=True, account="acc-inhaber")
    freetier.register_room("admin-room", "normal", KEYS, exempt=True)
    freetier.register_room("gratis-room", "normal", KEYS, account="acc-x")
    ec, admin, gratis = (w.FreeBudget(r, "normal") for r in ("ec-room", "admin-room", "gratis-room"))
    for f in (ec, admin, gratis):
        f.lookup()
    assert ec.exempt and ec.creator_exempt
    assert admin.exempt and not admin.creator_exempt
    assert not gratis.exempt and not gratis.creator_exempt


def test_hoechstdauer_nur_fuer_ersteller_raeume():
    assert w.call_cap_seconds(None, False) is None                      # unverändert: kein Deckel
    assert w.call_cap_seconds(1800.0, False) == 1800.0
    assert w.call_cap_seconds(None, True) == w.EXEMPT_CREATOR_MAX_S == 4 * 3600.0
    assert w.call_cap_seconds(1800.0, True) == 1800.0                   # strengerer Admin-Deckel gewinnt


def test_worker_setzt_deckel_und_rohkosten_sperre():
    import inspect

    src = inspect.getsource(w)
    assert "max_seconds=call_cap_seconds(max_call_seconds(), free.creator_exempt)" in src
    assert "if free.exempt and not free.creator_exempt:" in src
    assert "exempt_creator=free.creator_exempt" in src


def test_ledger_kategorie():
    assert "exempt_creator" in ledger.PAYER_CATEGORIES
    assert ledger.payer_category(operator=True, owner=True, wallet=False, free=False,
                                 exempt_creator=True) == "exempt_creator"
    assert ledger.payer_category(operator=True, owner=False, wallet=False, free=False) == "operator"   # Admin wie bisher
