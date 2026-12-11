"""Der Weck-Weg aus #1063 (Schalter VOICEHOOK_SOLO_AGENT_WAKE) für den Anrufer-Agenten aus #1085/#1088.

Vierter Abnahme-Lauf 08.12., Durchgang Erstkontakt, E3: der Anrufer-Agent hielt den Platz (caller_agent wahr),
Delta beantwortete den Auftrag selbst (Solo-Kern, Ich-Form), kein delta-route, der Agent bekam den Satz nur als
Mitschnitt. Die Frage von Ilka: greift der Schalter für ihn? Dieser Test belegt die Auswahl und das Ereignis mit
den echten Bausteinen des Workers (worker.is_operator_agent, deltaroute.gets_routes, solo_wake, bridge).

Grenze: `_solo_begin` selbst ist eine Funktion im Inneren des Worker-Einstiegs und hier nicht aufgerufen. Geprüft
ist, was sie zusammensetzt, und per Quelltext, dass sie es so zusammensetzt."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from agent import addressing, bridge, deltaroute, solo_wake, worker


def _teilnehmer(ident: str, **attrs: str):  # noqa: ANN202
    return SimpleNamespace(identity=ident, name=ident, kind=None, attributes=dict(attrs))


MENSCH = _teilnehmer("host-ab12", **{"vh.owner": "1"})
DELTA = SimpleNamespace(identity="agent-AJ_x1", name="agent-AJ_x1", kind=4, attributes={})
ANRUFER = _teilnehmer("claude-bridge-5b5b", **{"vh.role": "agent", "vh.name": "Claude", "vh.caller_agent": "1"})
ANRUFER_KONTO = _teilnehmer("claude-bridge-6c6c", **{"vh.role": "agent", "vh.name": "Claude",
                                                     "vh.caller_agent": "1", "vh.caller_konto": "1"})
GAST = _teilnehmer("gast-bridge-7d7d", **{"vh.role": "agent", "vh.name": "Gast"})
EIGENER = _teilnehmer("ilka-bridge-8e8e", **{"vh.role": "agent", "vh.name": "Ilka", "vh.owner_agent": "1"})


def _der_eine(teilnehmer: list) -> str | None:
    """Genau die Auswahl, die worker._solo_begin trifft."""
    return solo_wake.pick_main(
        teilnehmer, worker.is_visible_operator,
        lambda p: deltaroute.gets_routes(dict(getattr(p, "attributes", None) or {})))[0]   # Anrufer-Raum: Konto


def test_anrufer_agent_allein_im_raum_ist_der_eine_agent():
    assert _der_eine([MENSCH, DELTA, ANRUFER]) == ANRUFER.identity
    assert _der_eine([MENSCH, DELTA, ANRUFER_KONTO]) == ANRUFER_KONTO.identity     # auch im Raum mit Konto


def test_gegenproben_gast_nie_zwei_berechtigte_nie():
    # Auflage/Bodo #1133: Anrufer-Raum ist an ein Konto gebunden, ein Gast nie ohne Namen
    assert _der_eine([MENSCH, DELTA, GAST]) is None
    assert _der_eine([MENSCH, DELTA, ANRUFER, GAST]) == ANRUFER.identity   # Berechtigter vor Gast
    assert _der_eine([MENSCH, DELTA, ANRUFER, EIGENER]) in (ANRUFER.identity, EIGENER.identity)   # nie niemand
    assert _der_eine([MENSCH, DELTA]) is None                              # Delta selbst und der Mensch nie


def test_ereignis_kommt_beim_anrufer_agenten_als_wecken_an():
    """Das Paket für den Anrufer-Agenten: Satz der Person plus was Delta hörbar gesagt hat, kein Ausschnitt,
    keine Begründung. Die Bridge macht daraus ein Ereignis mit routed_by_delta (so wertet es E3)."""
    res = {"id": "t1", "ident": ANRUFER.identity, "text": "Bitte prüf die Rechnungen von gestern.",
           "speaker_owner": False, "delta_said": "Mach ich.", "delta_spoke": True, "delta_dropped": 0, "waited_s": 3.1}
    p = solo_wake.payload(res, "Claude", en=False)
    assert p["routed_by_delta"] is True and p["addressed_ids"] == [ANRUFER.identity]
    assert "why" not in p["delta_route"] and not p["delta_route"].get("excerpt")
    assert p["text"].startswith("Bitte prüf die Rechnungen von gestern.\n[voicehook: Du bist der eigene Haupt-Agent")
    assert "„Mach ich.“" in p["text"]
    ev = bridge.user_turn_event(p)
    assert ev["type"] == "user" and ev["routed_by_delta"] is True
    assert addressing.wakes_data_channel(p, ANRUFER.identity) is True
    assert addressing.wakes_data_channel(p, GAST.identity) is False


def test_schalter_standard_an(monkeypatch):
    monkeypatch.delenv(solo_wake.FLAG_ENV, raising=False)
    assert solo_wake.flag_on() is True


def test_worker_setzt_es_so_zusammen():
    """Kopplung an den Quelltext von worker._solo_begin: Schalter und Knotenpunkt, nur Turns, die allein an
    Delta gingen, und die Auswahl über gets_routes (seit #1085, vorher is_owner_agent)."""
    src = (Path(worker.__file__)).read_text()
    a = src.index("def _solo_begin(")
    body = src[a:src.index("def _address_fields(", a)]
    assert "_solo_wake.flag_on() and _addressing._delta_hub_on()" in body
    assert 'res.get("by") != "delta"' in body
    assert "from .deltaroute import gets_routes as _route_owner" in body
    assert "_solo_wake.pick_main(" in body and "is_visible_operator" in body   # Hausmeister nie (#1128)
