"""Power-Modellwahl (power_models.py, /api/account/power/models|model|prefs). Nur Fakes, kein Netz."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from agent import power, power_models, style_routes
from agent.tests.test_power import make_account

FILES = [{"path": "m-Q8_0.gguf", "size": 36e9}, {"path": "m-Q4_K_M.gguf", "size": 21e9},
         {"path": "mmproj-F16.gguf", "size": 1e9}, {"path": "mtp-m-Q4_0.gguf", "size": 1.2e9},
         {"path": "big-Q4_K_M-00001-of-00002.gguf", "size": 30e9}]


def test_pick_file_nimmt_q4_ohne_mmproj_mtp_split():
    assert power_models.pick_file(FILES)["path"] == "m-Q4_K_M.gguf"
    assert power_models.pick_file([{"path": "README.md", "size": 1}]) is None


def test_row_kompatibel_nur_mit_passender_arch_groesse_vorlage():
    m = {"id": "huihui-ai/X-abliterated-GGUF", "tags": ["gguf", "abliterated"], "gguf": {"architecture": "qwen35moe"}}
    r = power_models.row(m, {"path": "x-Q4_K_M.gguf", "size": 21e9})
    assert r["compatible"] and r["uncensored"] and r["size_gb"] == 21.0 and r["file"] == "x-Q4_K_M.gguf"
    assert not power_models.row({**m, "gguf": {"architecture": "rwkv"}}, {"path": "x-Q4_K_M.gguf", "size": 2e9})["compatible"]
    assert not power_models.row(m, {"path": "x-Q4_K_M.gguf", "size": 60e9})["compatible"]
    hermes = {**m, "id": "LuffyTheFox/Qwen3.6-Uncensored-Genesis-Hermes-GGUF"}
    assert not power_models.row(hermes, {"path": "x-Q4_K_M.gguf", "size": 20e9})["compatible"]


def test_ids_und_dateien_werden_geprueft():
    assert power_models.valid_id("huihui-ai/Huihui-Qwen3.6-35B-A3B-abliterated-MTP-GGUF")
    for bad in ("../etc", "a/../b", "x", "a/b/c", "", None, "a b/c"):
        assert not power_models.valid_id(bad)
    assert power_models.valid_file("sub/m-Q4_K_M.gguf")
    for bad in ("/etc/passwd.gguf", "../x.gguf", "x.bin", None):
        assert not power_models.valid_file(bad)


class _Resp:
    def __init__(self, data):
        self.data = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def raise_for_status(self):
        return None

    async def json(self):
        return self.data


class _Http:
    def __init__(self):
        self.calls = []

    def get(self, url, params=None, headers=None):
        self.calls.append(url)
        if url.endswith("/tree/main"):
            return _Resp([{"type": "file", **f} for f in FILES])
        return _Resp([
            {"id": "a/normal-GGUF", "downloads": 9, "tags": ["gguf"], "gguf": {"architecture": "qwen3"}},
            {"id": "b/x-abliterated-GGUF", "downloads": 5, "tags": ["gguf"], "gguf": {"architecture": "qwen3moe"}},
            {"id": "c/alt-abliterated-GGUF", "downloads": 99, "tags": ["gguf"], "gguf": {"architecture": "bert"}},
        ])

    async def close(self):
        return None


def test_search_filter_sortierung_cache():
    power_models._SEARCH.clear()
    power_models._FILES.clear()
    h = _Http()
    rows = asyncio.run(power_models.search("", "uncensored", http=h))
    assert [r["id"] for r in rows] == ["b/x-abliterated-GGUF", "c/alt-abliterated-GGUF"]   # kompatibel zuerst
    n = len(h.calls)
    asyncio.run(power_models.search("", "uncensored", http=h))
    assert len(h.calls) == n   # aus dem Speicher


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv(power.ENV_ON, "1")
    style_routes._HITS.clear()
    from agent.server import app

    return TestClient(app)


def test_prefs_fest_gespeichert_und_geprueft(client):
    acc, tok = make_account("prefs@example.com")
    h = {"X-Wallet-Token": tok}
    assert client.get("/api/account/power/prefs").status_code == 401
    r = client.get("/api/account/power/prefs", headers=h)
    assert r.json() == {"voice": "aiden", "thinking": False, "model": None}
    assert client.post("/api/account/power/prefs", headers=h, json={"voice": "Leda"}).status_code == 422
    assert client.post("/api/account/power/prefs", headers=h, json={"thinking": "ja"}).status_code == 422
    assert client.post("/api/account/power/prefs", headers=h, json={"voice": "ryan", "thinking": True}).status_code == 200
    assert client.post("/api/account/power", headers=h, json={"private_mode": True}).status_code == 200
    r = client.get("/api/account/power/prefs", headers=h)
    assert r.json()["voice"] == "ryan" and r.json()["thinking"] is True   # andere Konto-Route überschreibt nichts


def test_model_route_prueft_datei_und_speichert(client, monkeypatch):
    acc, tok = make_account("modell@example.com")
    h = {"X-Wallet-Token": tok}

    async def files(mid):
        return FILES

    async def search(q, flt):
        return [{"id": "b/x", "file": "m-Q4_K_M.gguf", "compatible": True}]

    monkeypatch.setattr(power_models, "files_of_session", files)
    monkeypatch.setattr(power_models, "search", search)
    assert client.post("/api/account/power/model", headers=h, json={"id": "../x", "file": "m.gguf"}).status_code == 422
    assert client.post("/api/account/power/model", headers=h, json={"id": "b/x", "file": "m-Q8_0.gguf"}).status_code == 200
    assert client.post("/api/account/power/model", headers=h, json={"id": "b/x", "file": "fehlt-Q4_K_M.gguf"}).status_code == 422
    r = client.post("/api/account/power/model", headers=h, json={"id": "b/x", "file": "m-Q4_K_M.gguf"})
    assert r.status_code == 200 and r.json()["applies"] == "next_start"
    r = client.get("/api/account/power/models?filter=uncensored", headers=h)
    assert r.status_code == 200 and r.json()["current"] == {"id": "b/x", "file": "m-Q4_K_M.gguf", "label": "x"}
    assert r.json()["models"][0]["id"] == "b/x"
