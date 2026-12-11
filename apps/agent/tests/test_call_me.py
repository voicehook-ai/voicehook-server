"""Agent ruft mich an, Teil 3 (Produktentscheidung 19.10.2026): call_me hinter Schalter + Regeln, Fake-Wähler.

Kein echter Anbieter: FakeProvider zeichnet Wählaufträge auf und liefert ein festes Ergebnis.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from agent import bridge, style_routes
from agent.billing import call_me, db, phone
from agent.server import app
from agent.tests._zeit import ruhe_jetzt

from .billing_helpers import make_account, paid_account

E164 = "+4915123456789"
ROOM = "r-callme"


class FakeProvider:
    def __init__(self, result: call_me.DialResult | None = None, exc: Exception | None = None):
        self.calls: list[call_me.DialRequest] = []
        self.result = result or call_me.DialResult(outcome="answered", ring_s=5, talk_s=90, usd=0.05)
        self.exc = exc

    async def dial(self, req: call_me.DialRequest) -> call_me.DialResult:
        self.calls.append(req)
        if self.exc:
            raise self.exc
        return self.result


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    style_routes._HITS.clear()
    call_me._locks.clear()
    call_me.set_provider(None)
    monkeypatch.setenv(call_me.FLAG_ENV, "1")
    yield
    call_me.set_provider(None)


def _prefs(**over) -> dict:
    p = {"enabled": True, "mode": "always", "daily_budget_eur": 0, "max_calls_per_day": 3,
         "reasons": ["done", "blocked", "decision", "scheduled"], "quiet_from": "00:00",
         "quiet_to": "00:00", "tz": "Europe/Berlin"}
    p.update(over)
    return p


def _ready(cents: int = 2000, **prefs) -> str:
    """Konto mit Guthaben, bestätigter Nummer, Freigabe, ohne Ruhezeit, Raum gebunden."""
    acc, _ = paid_account(cents) if cents else make_account()
    phone.set_phone(acc, E164)
    with db._Tx() as c:
        c.execute("UPDATE accounts SET phone_verified_at = ? WHERE id = ?", (datetime.now(UTC).isoformat(), acc))
    phone.save_prefs(acc, _prefs(**prefs))
    db.bind_room(ROOM, acc, "normal")
    return acc


def _run(acc, reason="done", message=None, room=ROOM):
    return asyncio.run(call_me.call_me(acc, room=room, reason=reason, message=message))


# ----- Schalter, Anbieter, Freigabe ---------------------------------------------------
def test_flag_off_by_default_refuses(monkeypatch):
    monkeypatch.delenv(call_me.FLAG_ENV)
    acc = _ready()
    fake = FakeProvider()
    call_me.set_provider(fake)
    assert _run(acc) == {"status": "refused", "why": "disabled"}
    assert fake.calls == []


def test_no_provider_refuses():
    assert _run(_ready()) == {"status": "refused", "why": "not_available"}


def test_prefs_enabled_defaults_off_and_requires_explicit_bool():
    acc, _ = paid_account(500)
    assert phone.get_prefs(acc)["enabled"] is False
    body = _prefs()
    body.pop("enabled")
    assert phone.save_prefs(acc, body)["enabled"] is False   # fehlt = aus
    with pytest.raises(phone.PhoneError):
        phone.save_prefs(acc, _prefs(enabled="yes"))


def test_migration_adds_enabled_column_default_off(tmp_path, monkeypatch):
    conn = db.connect()
    cols = {r[1]: r for r in conn.execute("PRAGMA table_info(call_prefs)").fetchall()}
    conn.close()
    assert "enabled" in cols and cols["enabled"][4] == "0"


@pytest.mark.parametrize("setup,why", [
    (lambda a: phone.save_prefs(a, _prefs(enabled=False)), "not_enabled"),
    (lambda a: phone.set_phone(a, "+4915199999999"), "no_phone"),      # neue Nummer = unbestätigt
    (lambda a: phone.save_prefs(a, _prefs(reasons=["blocked"])), "reason"),
])
def test_account_rules_refuse(setup, why):
    acc = _ready()
    setup(acc)
    fake = FakeProvider()
    call_me.set_provider(fake)
    assert _run(acc) == {"status": "refused", "why": why}
    assert fake.calls == []


def test_no_account_for_room_refuses():
    call_me.set_provider(FakeProvider())
    assert _run(None) == {"status": "refused", "why": "no_account"}


# ----- Ruhezeit, Tageszähler, Cooldown, Budget, Guthaben -----------------------------
def test_quiet_hours_wraps_midnight():
    p = {"quiet_from": "21:00", "quiet_to": "08:00", "tz": "Europe/Berlin"}
    at = lambda h, m=0: datetime(2026, 10, 19, h, m, tzinfo=UTC)  # noqa: E731  UTC+2 (Sommerzeit)
    assert call_me.in_quiet_hours(p, at(19, 30))      # 21:30 lokal
    assert call_me.in_quiet_hours(p, at(5, 59))       # 07:59 lokal
    assert not call_me.in_quiet_hours(p, at(6, 0))    # 08:00 lokal
    assert not call_me.in_quiet_hours({**p, "quiet_from": "08:00"}, at(1))   # gleich = keine Ruhezeit
    assert call_me.in_quiet_hours({"quiet_from": "12:00", "quiet_to": "14:00", "tz": "Europe/Berlin"}, at(11))


def test_quiet_hours_refuse():
    acc = _ready(**ruhe_jetzt())   # Fenster um jetzt: gilt zu jeder Uhrzeit
    call_me.set_provider(FakeProvider())
    assert _run(acc)["why"] == "quiet_hours"


def test_cooldown_then_daily_limit(monkeypatch):
    acc = _ready(max_calls_per_day=1)
    fake = FakeProvider()
    call_me.set_provider(fake)
    assert _run(acc)["status"] == "answered"
    assert _run(acc) == {"status": "refused", "why": "cooldown"}
    monkeypatch.setattr(call_me, "COOLDOWN_S", 0)
    assert _run(acc) == {"status": "refused", "why": "daily_limit"}
    assert len(fake.calls) == 1


def test_daily_budget_caps_talk_and_refuses_when_spent(monkeypatch):
    monkeypatch.setattr(call_me, "COOLDOWN_S", 0)
    acc = _ready(mode="daily_budget", daily_budget_eur=0.5)
    fake = FakeProvider(call_me.DialResult(outcome="answered", ring_s=3, talk_s=60, usd=0.2))
    call_me.set_provider(fake)
    assert _run(acc)["status"] == "answered"
    assert 0 < fake.calls[0].max_talk_s < call_me.MAX_TALK_S
    assert _run(acc) == {"status": "refused", "why": "daily_budget"}


def test_insufficient_wallet_refuses_before_dialing():
    acc = _ready(cents=0)
    fake = FakeProvider()
    call_me.set_provider(fake)
    assert _run(acc) == {"status": "refused", "why": "insufficient"}
    assert fake.calls == []


# ----- Wählen, Buchen, Fehler --------------------------------------------------------
def test_answered_books_from_wallet_and_uses_own_number_only():
    acc = _ready()
    before = db.balance_ueur(acc)
    fake = FakeProvider()
    call_me.set_provider(fake)
    out = _run(acc, message="  Build ist   fertig ")
    assert out["status"] == "answered" and out["billed_eur"] > 0
    req = fake.calls[0]
    assert req.e164 == E164 and req.room == ROOM and req.reason == "done" and req.message == "Build ist fertig"
    assert 0 < req.max_talk_s <= call_me.MAX_TALK_S
    assert db.balance_ueur(acc) < before
    log = phone.cost_log(acc)["phone_calls"]
    assert log[0]["outcome"] == "answered" and log[0]["reason"] == "done"


def test_provider_exception_logs_failed_attempt_without_charge():
    acc = _ready()
    before = db.balance_ueur(acc)
    call_me.set_provider(FakeProvider(exc=RuntimeError("sip down")))
    out = _run(acc)
    assert out["status"] == "failed" and out["billed_eur"] == 0
    assert db.balance_ueur(acc) == before
    assert phone.cost_log(acc)["phone_calls"][0]["outcome"] == "failed"


def test_bad_provider_outcome_counts_as_failed():
    acc = _ready()
    call_me.set_provider(FakeProvider(call_me.DialResult(outcome="weird")))
    assert _run(acc)["status"] == "failed"


def test_message_too_long_and_bad_reason():
    acc = _ready()
    call_me.set_provider(FakeProvider())
    with pytest.raises(ValueError):
        _run(acc, message="x" * 201)
    with pytest.raises(ValueError):
        _run(acc, reason="spam")


def test_number_and_message_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    acc = _ready()
    call_me.set_provider(FakeProvider())
    _run(acc, message="Geheimer Inhalt")
    assert E164 not in caplog.text and "5123456789" not in caplog.text and "Geheimer" not in caplog.text


def test_parallel_calls_same_account_dial_once():
    acc = _ready(max_calls_per_day=10)
    fake = FakeProvider()
    call_me.set_provider(fake)

    async def both():
        return await asyncio.gather(call_me.call_me(acc, room=ROOM, reason="done"),
                                    call_me.call_me(acc, room=ROOM, reason="done"))

    outs = asyncio.run(both())
    assert sorted(o["status"] for o in outs) == ["answered", "refused"]
    assert len(fake.calls) == 1


# ----- Bridge-Route + MCP-Tool -------------------------------------------------------
def _session(room=ROOM) -> str:
    tok, h = bridge.REGISTRY.new_token()

    async def make():   # Session merkt sich die laufende Schleife
        return bridge.Session(token_hash=h, room_name=room, identity="op", ip="1.2.3.4", room=None,
                              idle_timeout_s=0, max_s=None)

    bridge.REGISTRY.add(asyncio.run(make()))
    return tok


def test_bridge_route_resolves_account_from_room():
    acc = _ready()
    fake = FakeProvider()
    call_me.set_provider(fake)
    tok = _session()
    c = TestClient(app)
    r = c.post("/api/bridge/call_me", json={"reason": "blocked", "message": "Hilfe"},
               headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200 and r.json()["status"] == "answered"
    assert fake.calls[0].e164 == E164 and fake.calls[0].reason == "blocked"
    assert phone.cost_log(acc)["phone_calls"][0]["reason"] == "blocked"


def test_bridge_route_rejects_scheduled_and_unknown_room():
    call_me.set_provider(FakeProvider())
    c = TestClient(app)
    tok = _session()
    h = {"Authorization": f"Bearer {tok}"}
    assert c.post("/api/bridge/call_me", json={"reason": "scheduled"}, headers=h).status_code == 422
    assert c.post("/api/bridge/call_me", json={"reason": "done", "message": "x" * 201}, headers=h).status_code == 422
    assert c.post("/api/bridge/call_me", json={"reason": "done"}).status_code == 401
    other = _session("r-unbound")
    r = c.post("/api/bridge/call_me", json={"reason": "done"}, headers={"Authorization": f"Bearer {other}"})
    assert r.json() == {"status": "refused", "why": "no_account"}


def _tool_names() -> set[str]:
    from agent import mcp_server

    srv = mcp_server.build()
    return {t.name for t in asyncio.run(srv.list_tools())}


def test_mcp_tool_only_when_flag_on(monkeypatch):
    assert "call_me" in _tool_names()
    monkeypatch.delenv(call_me.FLAG_ENV)
    assert "call_me" not in _tool_names()


def test_dial_request_carries_account_display_name_for_speaker_label():
    """Telefon im Raum (20.10.): ohne Namen hieß der Teilnehmer "phone" und galt neben dem Browser
    als "Mensch ohne Namen" (keine Sprecher-Zeile). Der Kontoname geht als Teilnehmername mit."""
    acc = _ready()
    db.set_display_name(acc, "Inhaber")
    fake = FakeProvider()
    call_me.set_provider(fake)
    assert _run(acc)["status"] == "answered"
    assert fake.calls[0].name == "Inhaber"
    acc2 = _ready()
    fake2 = FakeProvider()
    call_me.set_provider(fake2)
    call_me._locks.clear()
    db.bind_room("r-2", acc2, "normal")
    assert _run(acc2, room="r-2")["status"] == "answered"
    assert fake2.calls[0].name == ""


# ----- Rückkehr beim Abheben, Abbuchung im Hintergrund -------------------------------
class GatedProvider:
    """Meldet das Abheben sofort, legt erst auf, wenn hangup gesetzt wird."""

    def __init__(self, result: call_me.DialResult | None = None):
        self.result = result or call_me.DialResult(outcome="answered", ring_s=5, talk_s=90, usd=0.05)
        self.hangup: asyncio.Event | None = None
        self.calls: list[call_me.DialRequest] = []

    async def dial(self, req: call_me.DialRequest) -> call_me.DialResult:
        self.calls.append(req)
        self.hangup = self.hangup or asyncio.Event()
        assert req.on_answered is not None
        req.on_answered(5.0)
        await self.hangup.wait()
        return self.result


async def _settle(n: int = 20) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


def test_returns_on_pickup_then_books_after_hangup():
    acc = _ready()
    before = db.balance_ueur(acc)
    prov = GatedProvider()
    call_me.set_provider(prov)

    async def go():
        prov.hangup = asyncio.Event()
        out = await call_me.call_me(acc, room=ROOM, reason="done", message="hallo", agent="ag-1")
        mid = (db.balance_ueur(acc), phone.cost_log(acc)["phone_calls"][0].copy())
        prov.hangup.set()
        await asyncio.gather(*list(call_me._bg_tasks))
        return out, mid

    out, mid = asyncio.run(go())
    assert out["ok"] is True and out["answered"] is True and out["status"] == "answered"
    assert mid[0] == before and mid[1]["outcome"] == "answered" and mid[1]["talk_s"] == 0
    assert prov.calls[0].agent == "ag-1" and prov.calls[0].message == "hallo"
    rows = phone.cost_log(acc)["phone_calls"]
    assert len(rows) == 1 and rows[0]["id"] == out["phone_call_id"]
    assert rows[0]["talk_s"] == 90
    assert db.balance_ueur(acc) < before


def test_request_cancel_after_pickup_still_books():
    acc = _ready()
    before = db.balance_ueur(acc)
    prov = GatedProvider()
    call_me.set_provider(prov)

    async def go():
        prov.hangup = asyncio.Event()
        async def request():   # wie der HTTP-Handler: antwortet, wird danach abgebrochen (Neustart)
            res = await call_me.call_me(acc, room=ROOM, reason="done")
            outs.append(res)
            await asyncio.sleep(3600)

        outs: list[dict] = []
        req = asyncio.create_task(request())
        await _settle()
        req.cancel()
        with pytest.raises(asyncio.CancelledError):
            await req
        out = outs[0]
        prov.hangup.set()
        await asyncio.gather(*list(call_me._bg_tasks))
        return out

    out = asyncio.run(go())
    assert phone.cost_log(acc)["phone_calls"][0]["talk_s"] == 90
    assert db.balance_ueur(acc) < before and out["answered"] is True


def test_cancel_before_pickup_dial_continues_and_books():
    acc = _ready()
    before = db.balance_ueur(acc)

    class Slow:
        async def dial(self, req):
            await asyncio.sleep(0.05)
            return call_me.DialResult(outcome="answered", ring_s=2, talk_s=30, usd=0.05)

    call_me.set_provider(Slow())

    async def go():
        t = asyncio.create_task(call_me.call_me(acc, room=ROOM, reason="done"))
        await _settle()
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        await asyncio.sleep(0.2)
        await asyncio.gather(*list(call_me._bg_tasks))

    asyncio.run(go())
    rows = phone.cost_log(acc)["phone_calls"]
    assert len(rows) == 1 and rows[0]["talk_s"] == 30
    assert db.balance_ueur(acc) < before


def test_loop_shutdown_after_pickup_leaves_row_and_books_measured():
    acc = _ready()
    prov = GatedProvider()
    call_me.set_provider(prov)

    async def go():
        prov.hangup = asyncio.Event()
        out = await call_me.call_me(acc, room=ROOM, reason="done")
        for t in list(call_me._bg_tasks):   # wie uvicorn beim Neustart
            t.cancel()
        await asyncio.gather(*list(call_me._bg_tasks), return_exceptions=True)
        return out

    out = asyncio.run(go())
    rows = phone.cost_log(acc)["phone_calls"]
    assert len(rows) == 1 and rows[0]["id"] == out["phone_call_id"] and rows[0]["outcome"] == "answered"


def test_no_answer_returns_without_background_task():
    acc = _ready()
    call_me.set_provider(FakeProvider(call_me.DialResult(outcome="no_answer", ring_s=30)))
    out = _run(acc)
    assert out["status"] == "no_answer" and "answered" not in out
    assert phone.cost_log(acc)["phone_calls"][0]["outcome"] == "no_answer"


# ----- Tests hängen nicht an der Uhr (CI rot 07.12. um Mitternacht Berliner Zeit) -------------------------------
@pytest.mark.parametrize("hhmm", ["00:00", "00:04", "11:59", "12:00", "21:30", "23:59"])
def test_ruhe_jetzt_gilt_zu_jeder_uhrzeit_auch_um_mitternacht(hhmm):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Europe/Berlin")
    now = datetime(2026, 12, 8, int(hhmm[:2]), int(hhmm[3:]), tzinfo=tz)
    prefs = {"tz": "Europe/Berlin", **ruhe_jetzt(now=now)}
    assert call_me.in_quiet_hours(prefs, now) is True


def test_ganzer_tag_laesst_sich_nicht_ausdruecken_die_minute_2359_bleibt_offen():
    """Warum die Tests ein Fenster um jetzt nehmen: der Bereich ist halboffen."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Europe/Berlin")
    prefs = {"tz": "Europe/Berlin", "quiet_from": "00:00", "quiet_to": "23:59"}
    assert call_me.in_quiet_hours(prefs, datetime(2026, 12, 8, 23, 58, tzinfo=tz)) is True
    assert call_me.in_quiet_hours(prefs, datetime(2026, 12, 8, 23, 59, tzinfo=tz)) is False
