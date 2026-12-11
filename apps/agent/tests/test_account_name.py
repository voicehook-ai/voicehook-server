"""Name im Call (Produktentscheidung 10.10.): optionaler Anzeigename des Kontos, max 22 Grapheme (422),
landet im LiveKit-Token des angemeldeten Browsers (Delta, Agenten, decision.by); ohne Namen
"Gast"; nie Teile der E-Mail; nie im Log."""

from __future__ import annotations

import base64
import json
import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient

from agent import billing_routes
from agent.billing import db
from agent.server import app

from .test_billing import _env as _billing_env  # noqa: F401  (Stripe/LiveKit-Env, kein Dispatch)
from .test_billing_r4 import H
from .test_logout import _login, outbox  # noqa: F401


@pytest.fixture(autouse=True)
def _name_env(monkeypatch):
    import agent.server as srv
    monkeypatch.setattr(srv, "_HOST_LIMIT", 10_000)
    billing_routes._LOGIN_HITS.clear()


@pytest.fixture
def client():
    return TestClient(app)


def _jwt_name(token: str) -> str | None:
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("name")


def test_set_name_limits_and_me(client, outbox, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    w = _login(client, "olli@x.de", outbox)
    hw = {**H, "x-wallet-token": w}
    assert client.post("/api/me/name", json={"name": "Inhaber"}).status_code == 401      # nicht angemeldet
    r = client.post("/api/me/name", headers=hw, json={"name": "x" * 23})
    assert r.status_code == 422 and "max 22" in r.json()["detail"]
    assert client.get("/api/me", headers=hw).json()["display_name"] is None            # nichts gekürzt gespeichert
    r = client.post("/api/me/name", headers=hw, json={"name": "  Inhaber  "})
    assert r.status_code == 200 and r.json() == {"ok": True, "display_name": "Inhaber"}
    assert client.post("/api/me/name", headers=hw, json={"name": "y" * 22}).status_code == 200   # genau 22 geht
    client.post("/api/me/name", headers=hw, json={"name": "Inhaber"})
    me = client.get("/api/me", headers=hw).json()
    assert me["display_name"] == "Inhaber" and "olli" not in (me["display_name"] or "")
    assert "Inhaber" not in caplog.text                                                   # nie im Log
    assert client.post("/api/me/name", headers=hw, json={"name": ""}).json()["display_name"] is None


def test_token_of_logged_in_browser_carries_the_name(client, outbox):  # noqa: F811
    w = _login(client, "olli2@x.de", outbox)
    hw = {**H, "x-wallet-token": w}
    r = client.post("/api/host-call", headers=hw, json={"identity": "host-ab12cd"})
    assert r.status_code == 200, r.text
    assert _jwt_name(r.json()["token"]) is None                                         # ohne Namen: keiner
    client.post("/api/me/name", headers=hw, json={"name": "Inhaber"})
    r = client.post("/api/host-call", headers=hw, json={"identity": "host-ab12cd"})
    assert _jwt_name(r.json()["token"]) == "Inhaber"
    r = client.post("/api/host-call", headers=H, json={"identity": "host-zz99"})        # Gast ohne Login
    assert r.status_code in (200, 402) and (r.status_code == 402 or _jwt_name(r.json()["token"]) is None)


def test_migration_adds_nullable_column(tmp_path, monkeypatch):
    p = tmp_path / "old.sqlite"
    con = sqlite3.connect(p)
    con.executescript(db._SCHEMA)                      # aktueller Stand ohne display_name (alter Prozess)
    assert "display_name" not in {r[1] for r in con.execute("PRAGMA table_info(accounts)").fetchall()}
    con.execute("INSERT INTO accounts (id, email, balance_ueur, created_at, updated_at) VALUES ('a1', 'x@y.de', 0, 't', 't')")
    con.commit()
    db._migrate(con)
    db._migrate(con)                                                                    # idempotent
    cols = {r[1]: r for r in con.execute("PRAGMA table_info(accounts)").fetchall()}
    assert "display_name" in cols and cols["display_name"][3] == 0                      # nullable
    assert con.execute("SELECT display_name FROM accounts WHERE id='a1'").fetchone()[0] is None


def test_invite_join_with_wallet_carries_name_and_charges_nothing(client, outbox, monkeypatch):  # noqa: F811
    """Angemeldet per Einladung beitreten: Name im Token, aber keine Raumbindung an das Konto."""
    import agent.server as srv
    from agent.tokens import mint_invite

    w = _login(client, "olli3@x.de", outbox)
    hw = {**H, "x-wallet-token": w}
    client.post("/api/me/name", headers=hw, json={"name": "Inhaber"})
    room = "calm-ember-tide-XTWQ"
    inv = mint_invite(room, 600, secret=srv.os.environ["INVITE_SECRET"])
    r = client.get(f"/api/token?room={room}&identity=gast-aa11&invite={inv}", headers=hw)
    assert r.status_code == 200, r.text
    assert _jwt_name(r.json()["token"]) == "Inhaber"
    assert db.room_binding(room) is None                                                # nichts gebucht
