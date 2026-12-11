"""Delta-Profil je Konto (Produktentscheidung 09.11., Board Nr. 10 „Ja, Vorschlag plus mein Klick“, Karte XXXXXXXX):
Regeln, Prompt-Zusatz, Dauer-Wissen und Takt-Stufe persistent je Konto, Version steigt je Änderung,
Agenten schlagen nur vor, der Inhaber bestätigt; Entfernen deaktiviert nur."""
from __future__ import annotations

from agent import agent_keys
from agent import delta_profile as dp

from .billing_helpers import make_account
from .test_bridge import _env, _h, client  # noqa: F401
from .test_kanban_routes import _iso, acc  # noqa: F401

R = "/api/account/delta-profile"


def test_inhaber_regeln_version_und_deaktivieren(client, acc):  # noqa: F811
    _a, h = acc
    r = client.get(R, headers=h)
    assert r.status_code == 200 and r.json()["version"] == 0 and r.json()["takt"]["stage"] is None
    assert r.json()["takt"]["stages"] == ["off", "ask", "30s", "1min", "2min", "5min", "live"]
    r = client.post(f"{R}/rules", headers=h, json={"text": "Delta sagt nur belegte Taten."})
    assert r.status_code == 201, r.text
    rid, v1 = r.json()["rule"]["id"], r.json()["version"]
    assert r.json()["rule"]["active"] is True and r.json()["rule"]["source"]["kind"] == "owner"
    assert client.post(f"{R}/rules", headers=h, json={"text": "delta sagt nur  belegte Taten."}).json()["error"] == "duplicate"
    r = client.delete(f"{R}/rules/{rid}", headers=h)
    assert r.status_code == 200 and r.json()["version"] == v1 + 1
    rules = client.get(R, headers=h).json()["rules"]
    assert [(x["id"], x["active"]) for x in rules] == [(rid, False)]   # bleibt sichtbar, ausgegraut
    assert rules[0]["deactivated_at"] is not None


def test_if_match_version_conflict(client, acc):  # noqa: F811
    _a, h = acc
    client.post(f"{R}/rules", headers=h, json={"text": "Regel eins"})
    r = client.post(f"{R}/rules", headers={**h, "If-Match": "0"}, json={"text": "Regel zwei"})
    assert r.status_code == 409 and r.json()["error"] == "version_conflict" and r.json()["detail"] == "1"
    assert client.post(f"{R}/rules", headers={**h, "If-Match": "1"}, json={"text": "Regel zwei"}).status_code == 201


def test_takt_und_prompt(client, acc):  # noqa: F811
    _a, h = acc
    assert client.put(f"{R}/takt", headers=h, json={"stage": "laut"}).json()["error"] == "invalid_value"
    r = client.put(f"{R}/takt", headers=h, json={"stage": "5min"})
    assert r.status_code == 200 and r.json()["takt"]["stage"] == "5min"
    client.put(f"{R}/prompt", headers=h, json={"text": "Sprich Inhaber mit Du an."})
    r = client.put(f"{R}/prompt", headers=h, json={"text": "Sprich kurz."})
    assert r.json()["prompt_addendum"]["text"] == "Sprich kurz."


def test_agent_schlaegt_vor_inhaber_bestaetigt(client, acc):  # noqa: F811
    a, h = acc
    _v, key = agent_keys.create(a, "Timo")
    r = client.post(f"{R}/pending", headers={**_h(key), "X-VH-Agent": "Timo"},
                    json={"kind": "rule", "text": "Nie ohne Beleg verteilt sagen."})
    assert r.status_code == 201, r.text
    p = r.json()["pending"]
    assert p["proposed_by"] == "Timo" and p["active"] is False and p["confirmed_at"] is None
    got = client.get(R, headers=h).json()
    assert [x["id"] for x in got["pending"]] == [p["id"]] and got["rules"] == []
    # Agent darf nicht direkt ändern
    assert client.post(f"{R}/rules", headers=_h(key), json={"text": "x"}).status_code == 401
    r = client.post(f"{R}/pending/{p['id']}/confirm", headers=h)
    assert r.status_code == 200 and r.json()["rule"]["active"] is True
    assert dp.active_for_call(a)["rules"] == ["Nie ohne Beleg verteilt sagen."]
    assert client.post(f"{R}/pending/{p['id']}/confirm", headers=h).json()["error"] == "not_found"


def test_fremder_schluessel_und_ablehnen(client, acc):  # noqa: F811
    a, h = acc
    _b, _bh = make_account("gast@example.com")
    _v2, foreign = agent_keys.create(_b, "fremd")
    r = client.post(f"{R}/pending", headers=_h(foreign), json={"kind": "rule", "text": "Fremd"})
    assert r.status_code == 201 and dp.view(a)["pending"] == []   # landet nur im eigenen Konto
    assert client.post(f"{R}/pending", headers=_h("vhak_falsch"), json={"text": "x"}).json()["error"] == "not_owner"
    _v, key = agent_keys.create(a, "Timo")
    p = client.post(f"{R}/pending", headers=_h(key), json={"kind": "takt", "text": "live"}).json()["pending"]
    assert client.post(f"{R}/pending/{p['id']}/reject", headers=h).status_code == 200
    assert dp.view(a)["pending"] == [] and dp.view(a)["takt"]["stage"] is None


def test_call_laedt_nur_aktive_bestaetigte(client, acc):  # noqa: F811
    a, h = acc
    client.post(f"{R}/rules", headers=h, json={"text": "Regel aktiv"})
    rid = client.post(f"{R}/rules", headers=h, json={"text": "Regel weg"}).json()["rule"]["id"]
    client.delete(f"{R}/rules/{rid}", headers=h)
    client.post(f"{R}/rules", headers=h, json={"kind": "dauer", "text": "Bonago ist Kunde seit Oktober."})
    client.put(f"{R}/takt", headers=h, json={"stage": "ask"})
    got = dp.active_for_call(a)
    assert got["rules"] == ["Regel aktiv"] and got["dauer"] == ["Bonago ist Kunde seit Oktober."]
    assert got["takt_stage"] == "ask" and got["version"] == dp.view(a)["version"]


def test_block_fuer_deltas_kontext():
    p = {"version": 7, "rules": ["Nur belegte Taten."], "dauer": ["Bonago ist Kunde."], "prompt": "Sprich kurz."}
    b = dp.block(p, en=False)
    assert "Delta-Profil v7" in b and "- Nur belegte Taten." in b and "Dauer-Wissen" in b and "Sprich kurz." in b
    assert dp.block({"version": 0, "rules": [], "dauer": [], "prompt": ""}, en=False) == ""
    assert dp.block(None) == ""


async def test_worker_laedt_profil_beim_start_und_takt():
    import inspect

    from agent import worker
    from agent.relay import RelayAgent, build_relay_handlers
    from agent.tests.test_multi_operator import QUIET, Session

    src = inspect.getsource(worker)
    assert "delta_profile.active_for_call" in src and "handlers.takt_seed(profile.get(\"takt_stage\"))" in src
    h = build_relay_handlers(Session(), RelayAgent(instructions="x"), room=None, live=False, say_quiet=QUIET, hold_s=30)
    assert h.takt_seed("5min") is True and h.takt_seed(None) is False and h.takt_seed("laut") is False
