"""GPU auf Abruf (power_gpu.py, /api/account/power/gpu). Nur Fakes: kein RunPod, kein Netz, keine Kosten."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from agent import account_power, power, power_gpu, style_routes
from agent.billing import db, pricing

from .billing_helpers import credit, make_account, paid_account

KEY = "rp_TESTKEY_nie_echt_0123456789"
T0 = 1_800_000_000.0

TYPES = [
    {"id": "NVIDIA A40", "displayName": "A40", "memoryInGb": 48,
     "secure": {"uninterruptablePrice": 0.59, "stockStatus": "High"}, "eu": None},
    {"id": "NVIDIA RTX A6000", "displayName": "RTX A6000", "memoryInGb": 48,
     "secure": {"uninterruptablePrice": 0.79, "stockStatus": "High"}, "eu": None},
    {"id": "NVIDIA L40S", "displayName": "L40S", "memoryInGb": 48,
     "secure": {"uninterruptablePrice": 0.55, "stockStatus": None}, "eu": None},   # kein Bestand
    {"id": "NVIDIA RTX PRO 6000 Blackwell Server Edition", "displayName": "RTX PRO 6000", "memoryInGb": 96,
     "secure": {"uninterruptablePrice": 0.30, "stockStatus": "High"},
     "eu": {"uninterruptablePrice": 0.10, "stockStatus": "High"}},
    {"id": "NVIDIA RTX 4000 Ada Generation", "displayName": "RTX 4000 Ada", "memoryInGb": 20,
     "secure": {"uninterruptablePrice": 0.26, "stockStatus": "High"},
     "eu": {"uninterruptablePrice": 0.28, "stockStatus": "Medium"}},
    {"id": "NVIDIA RTX A5000", "displayName": "RTX A5000", "memoryInGb": 24,
     "secure": {"uninterruptablePrice": 0.20, "stockStatus": "High"},
     "eu": {"uninterruptablePrice": 0.36, "stockStatus": "Low"}},
    {"id": "NVIDIA RTX PRO 4000", "displayName": "RTX PRO 4000 Blackwell", "memoryInGb": 24,
     "secure": {"uninterruptablePrice": 0.15, "stockStatus": "High"},
     "eu": {"uninterruptablePrice": 0.15, "stockStatus": "High"}},
]


class FakeHttp:
    """Spielt RunPod GraphQL + REST + Health nach. Merkt sich jeden Aufruf."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict, object]] = []
        self.pods: dict[str, dict] = {}
        self.healthy: set[str] = set()
        self.fail_create_role: str | None = None
        self.fail_delete = False
        self.types = TYPES
        self._n = 0

    async def request(self, method, url, *, headers=None, json_body=None, timeout=20.0):
        self.calls.append((method, url, dict(headers or {}), json_body))
        if url == power_gpu.GRAPHQL:
            return 200, {"data": {"gpuTypes": self.types}}
        if method == "POST" and url == f"{power_gpu.REST}/pods":
            role = "llm" if "-llm-" in json_body["name"] else "voice"
            if self.fail_create_role == role:
                return 500, {"error": "boom"}
            self._n += 1
            pid = f"pod{role}{self._n:04d}"
            self.pods[pid] = json_body
            return 201, {"id": pid, "name": json_body["name"]}
        if method == "DELETE" and url.startswith(f"{power_gpu.REST}/pods/"):
            if self.fail_delete:
                return 500, None
            self.pods.pop(url.rsplit("/", 1)[-1], None)
            return 200, {}
        if method == "GET" and url == f"{power_gpu.REST}/pods":
            return 200, [{"id": k, "name": v["name"]} for k, v in self.pods.items()]
        if method == "GET" and url.endswith("/health"):
            return (200 if any(p in url for p in self.healthy) else 502), None
        return 404, None

    def bodies(self, method, prefix=""):
        return [c for c in self.calls if c[0] == method and c[1].startswith(prefix or c[1])]


class Clock:
    def __init__(self, t: float = T0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def gpu(monkeypatch):
    monkeypatch.setenv(power_gpu.ENV_ON, "1")
    monkeypatch.setenv(power_gpu.ENV_KEY, KEY)
    monkeypatch.setenv(power_gpu.ENV_ECO_START_CMD, '["bash", "/workspace/eco/start.sh"]')
    monkeypatch.setenv(power_gpu.ENV_ECO_APP_TGZ, "https://example.invalid/app.tgz")
    monkeypatch.setenv(power_gpu.ENV_VOICE_VOLUME, "testvolume01")
    for k in (power_gpu.ENV_IDLE_MIN, power_gpu.ENV_MAX_H, power_gpu.ENV_DAY_CAP, power_gpu.ENV_ECO_PORT):
        monkeypatch.delenv(k, raising=False)
    http, clock = FakeHttp(), Clock()
    p = power_gpu.Provider(http, clock=clock)
    power_gpu.set_provider(p)
    monkeypatch.setattr(power_gpu, "ensure_watcher", lambda p=None: None)   # Tests treiben tick() selbst
    # Standard in den Ablauf-Tests: Konto zahlt nicht (Ausnahme-Konto), Abrechnung eigene Tests unten
    monkeypatch.setattr(power_gpu, "billing_of", lambda acc: power_gpu.EXEMPT)
    yield p, http, clock
    power_gpu.set_provider(None)


async def _ready(p, http, clock, acc="acc_gpu"):
    await p.start(acc, 0.87)
    http.healthy = set(http.pods)
    clock.t += 300
    await p.tick()
    assert p.status()["state"] == power_gpu.READY


# ----- Angebot ---------------------------------------------------------------------------------
def test_angebot_guenstigste_passende_nie_blackwell():
    o = power_gpu.pick_offer(TYPES)
    assert o["llm"] == {"gpu": "NVIDIA A40", "usd_per_h": 0.59}           # L40S ohne Bestand, Blackwell nie
    assert o["voice"] == {"gpu": "NVIDIA RTX 4000 Ada Generation", "usd_per_h": 0.28}   # Preis in EU-RO-1
    assert o["total_usd_per_h"] == 0.87 and o["available"]
    assert o["price_user_per_min"] == round(0.87 * 0.8924 * 3 * 1.19 / 60, 4) and o["currency"] == "EUR"
    assert power_gpu.is_blackwell("NVIDIA RTX PRO 4000") and power_gpu.is_blackwell("NVIDIA B200")
    assert power_gpu.is_blackwell("NVIDIA GeForce RTX 5090") and not power_gpu.is_blackwell("NVIDIA A40")
    none = power_gpu.pick_offer([t for t in TYPES if "A40" not in t["id"] and "A6000" not in t["id"]])
    assert not none["available"] and none["total_usd_per_h"] is None


async def test_angebot_mit_key_im_header_nicht_in_url(gpu):
    p, http, _ = gpu
    o = await p.offer()
    m, url, h, _body = http.calls[-1]
    assert url == power_gpu.GRAPHQL and KEY not in url and h["Authorization"] == f"Bearer {KEY}"
    assert o["total_usd_per_h"] == 0.87
    await p.offer()
    assert len(http.calls) == 1   # 60 s im Speicher


async def test_angebot_rueckfall_ohne_rechenzentrum_filter(gpu, monkeypatch):
    p, http, _ = gpu
    orig = http.request

    async def strict(method, url, **kw):
        if url == power_gpu.GRAPHQL and "dataCenterId" in kw["json_body"]["query"]:
            return 400, {"errors": [{"message": "Unknown argument"}]}
        return await orig(method, url, **kw)

    monkeypatch.setattr(http, "request", strict)
    o = await p.offer()
    assert o["voice"] == {"gpu": "NVIDIA RTX 4000 Ada Generation", "usd_per_h": 0.26} and o["llm"]["gpu"] == "NVIDIA A40"


# ----- Start ------------------------------------------------------------------------------------
async def test_start_legt_zwei_pods_genau_so_an_key_nie_im_log(gpu, caplog):
    p, http, _ = gpu
    caplog.set_level(logging.DEBUG)
    st = await p.start("acc_gpu", 0.87)
    assert st["state"] == power_gpu.STARTING and set(st["pods"]) == {"llm", "voice"}
    llm, voice = [c[3] for c in http.calls if c[0] == "POST" and c[1].endswith("/pods")]
    assert llm["name"].startswith("vh-power-") and voice["name"].startswith("vh-power-")
    assert llm["imageName"] == "ghcr.io/ggml-org/llama.cpp:server-cuda" and llm["cloudType"] == "SECURE"
    assert llm["gpuTypeIds"] == ["NVIDIA A40"] and llm["dockerEntrypoint"] == []
    assert llm["ports"] == ["8000/http"]
    assert llm["dockerStartCmd"] == [
        "/app/llama-server", "-hf", "huihui-ai/Huihui-Qwen3.6-35B-A3B-abliterated-MTP-GGUF:Q4_K",
        "-c", "32768", "-np", "1", "-fa", "on", "--jinja", "--chat-template-kwargs", '{"enable_thinking":false}',
        "--spec-type", "draft-mtp", "--spec-draft-n-max", "6", "--temp", "0.7", "--top-p", "0.8",
        "--top-k", "20", "--min-p", "0", "--presence-penalty", "1.5", "--host", "0.0.0.0", "--port", "8000"]
    assert llm["env"] == {"LLAMA_API_KEY": power_gpu.derive_key(KEY)}
    assert len(power_gpu.derive_key(KEY)) == 40 and power_gpu.derive_key(KEY) != power_gpu.derive_gateway_key(KEY)
    assert voice["gpuTypeIds"] == ["NVIDIA RTX 4000 Ada Generation"] and voice["dataCenterIds"] == ["EU-RO-1"]
    assert voice["networkVolumeId"] == "testvolume01" and voice["cloudType"] == "SECURE"
    assert voice["imageName"] == "runpod/pytorch:2.8.0-py3.11-cuda12.8.1-cudnn-devel-ubuntu22.04"
    assert voice["dockerStartCmd"] == ["bash", "/workspace/eco/start.sh"]
    assert voice["env"] == {"V5_LLM": "none", "V5_GATEWAY_KEY": power_gpu.derive_gateway_key(KEY),
                            "V5_APP_TGZ": "https://example.invalid/app.tgz", "V5_TTS_UTIL": "0.3", "V5_BOOT": "1"}
    assert voice["dockerEntrypoint"] == []
    for secret in (KEY, power_gpu.derive_key(KEY), power_gpu.derive_gateway_key(KEY), "example.invalid"):
        assert secret not in caplog.text
    assert KEY not in str(st)


async def test_gewaehltes_modell_mit_datei_ohne_mtp(gpu):
    p, http, _ = gpu
    account_power.save_prefs("acc_m", model={"id": "b/Qwen3-30B-abliterated-GGUF", "file": "q-Q4_K_M.gguf"})
    await p.start("acc_m", 1.0)
    args = next(c[3] for c in http.calls if c[0] == "POST" and c[1].endswith("/pods"))["dockerStartCmd"]
    assert args[:5] == ["/app/llama-server", "-hf", "b/Qwen3-30B-abliterated-GGUF", "-hff", "q-Q4_K_M.gguf"]
    assert "--spec-type" not in args


async def test_preis_bestaetigung_und_doppelstart(gpu):
    p, http, _ = gpu
    with pytest.raises(power_gpu.GpuError) as e:
        await p.start("acc_gpu", 0.5)
    assert e.value.status == 409 and e.value.reason == "preis_geaendert" and e.value.offer["total_usd_per_h"] == 0.87
    assert not http.pods
    await p.start("acc_gpu", 0.87)
    n = len(http.pods)
    await p.start("acc_gpu", 0.87)   # gleiches Konto: nichts doppelt mieten
    assert len(http.pods) == n == 2
    with pytest.raises(power_gpu.GpuError) as e:
        await p.start("acc_anders", 0.87)
    assert e.value.reason == "belegt"


async def test_zweiter_pod_scheitert_erster_wird_geloescht(gpu):
    p, http, _ = gpu
    http.fail_create_role = "voice"
    with pytest.raises(power_gpu.GpuError):
        await p.start("acc_gpu", 0.87)
    assert not http.pods and p.status()["state"] == power_gpu.ERROR


async def test_ohne_eco_konfiguration_kein_pod(gpu, monkeypatch):
    p, http, _ = gpu
    monkeypatch.delenv(power_gpu.ENV_ECO_APP_TGZ)
    with pytest.raises(power_gpu.GpuError) as e:
        await p.start("acc_gpu", 0.87)
    assert e.value.reason == "eco_nicht_konfiguriert" and not http.pods


async def test_ohne_volume_kein_pod(gpu, monkeypatch):
    p, http, _ = gpu
    monkeypatch.delenv(power_gpu.ENV_VOICE_VOLUME)
    with pytest.raises(power_gpu.GpuError) as e:
        await p.start("acc_gpu", 0.87)
    assert e.value.reason == "eco_nicht_konfiguriert" and not http.pods


# ----- Watcher / Sicherheitsnetz ---------------------------------------------------------------
async def test_bereit_nach_health_und_eta(gpu):
    p, http, clock = gpu
    await p.start("acc_gpu", 0.87)
    clock.t += 60
    st = await p.tick()
    assert st["state"] == power_gpu.STARTING and 0 < st["eta_s"] <= 600
    assert st["urls"]["llm"].endswith("-8000.proxy.runpod.net") and KEY not in str(st)
    health = [c for c in http.calls if c[1].endswith("/health")]
    assert health and all(c[2]["Authorization"] != f"Bearer {KEY}" for c in health)
    http.healthy = set(http.pods)
    clock.t += 60
    assert (await p.tick())["state"] == power_gpu.READY


async def test_leerlauf_stopp_nur_ohne_power_call(gpu, monkeypatch):
    p, http, clock = gpu
    await _ready(p, http, clock)
    power_gpu.mark_use("raum1", True, now=clock.t)
    for _ in range(25):   # 25 min mit Herzschlag: bleibt an
        clock.t += 60
        power_gpu.mark_use("raum1", True, now=clock.t)
        assert (await p.tick())["state"] == power_gpu.READY
    power_gpu.mark_use("raum1", False, now=clock.t)
    clock.t += 9 * 60
    assert (await p.tick())["state"] == power_gpu.READY
    clock.t += 2 * 60
    st = await p.tick()
    assert st["state"] == power_gpu.OFF and st["reason"] == "leerlauf" and not http.pods


async def test_hoechstlaufzeit_auch_im_call(gpu):
    p, http, clock = gpu
    await _ready(p, http, clock)
    while clock.t - T0 < 2 * 3600 + 60:
        clock.t += 120
        power_gpu.mark_use("raum1", True, now=clock.t)
        st = await p.tick()
    assert st["state"] == power_gpu.OFF and st["reason"] == "hoechstlaufzeit" and not http.pods


async def test_tagesdeckel_stoppt_und_sperrt_start(gpu, monkeypatch):
    p, http, clock = gpu
    monkeypatch.setenv(power_gpu.ENV_DAY_CAP, "0.5")
    monkeypatch.setenv(power_gpu.ENV_IDLE_MIN, "600")
    await p.start("acc_gpu", 0.87)
    http.healthy = set(http.pods)
    while p.status()["state"] != power_gpu.OFF:   # 0,87 $/h unberechnet -> nach ~35 min Deckel
        clock.t += 60
        st = await p.tick()
    assert st["reason"] == "tagesdeckel" and st["cap_left_usd"] == 0 and not http.pods
    assert 30 * 60 <= clock.t - T0 <= 40 * 60
    with pytest.raises(power_gpu.GpuError) as e:
        await p.start("acc_gpu", 0.87)
    assert e.value.reason == "tagesdeckel" and not http.pods
    clock.t += 86400   # neuer Tag: wieder frei
    assert p.cap_left() == 0.5


async def test_zahlendes_konto_zaehlt_nicht_zum_deckel(gpu, monkeypatch):
    p, http, clock = gpu
    monkeypatch.setenv(power_gpu.ENV_DAY_CAP, "0.1")
    monkeypatch.setenv(power_gpu.ENV_IDLE_MIN, "600")
    monkeypatch.setattr(power_gpu, "billing_of", lambda acc: power_gpu.WALLET)
    acc, _ = paid_account(2000)
    await p.start(acc, 0.87)
    for _ in range(30):
        clock.t += 60
        await p.tick()
    assert p.cap_left() == 0.1 and p.status()["state"] != power_gpu.OFF


async def test_loeschen_scheitert_watcher_versucht_wieder(gpu):
    p, http, clock = gpu
    await p.start("acc_gpu", 0.87)
    http.fail_delete = True
    st = await p.stop()
    assert st["state"] == power_gpu.STOPPING and len(http.pods) == 2
    http.fail_delete = False
    clock.t += 30
    assert (await p.tick())["state"] == power_gpu.OFF and not http.pods


async def test_zustand_uebersteht_neustart(gpu):
    p, http, clock = gpu
    await p.start("acc_gpu", 0.87)
    pods = dict(p.status()["pods"])
    p2 = power_gpu.Provider(http, clock=clock)   # neuer Prozess, gleiche DB
    assert p2.status()["pods"] == pods and p2.status()["state"] == power_gpu.STARTING
    http.healthy = set(http.pods)
    clock.t += 120
    assert (await p2.tick())["state"] == power_gpu.READY
    clock.t += 11 * 60
    assert (await power_gpu.Provider(http, clock=clock).tick())["state"] == power_gpu.OFF
    assert not http.pods


async def test_waisen_nur_mit_praefix(gpu):
    p, http, _ = gpu
    http.pods["fremd00001"] = {"name": "inhaber-test"}
    http.pods["waise00001"] = {"name": "vh-power-llm-1"}
    await p.start("acc_gpu", 0.87)
    assert await p.sweep() == 1
    assert "fremd00001" in http.pods and "waise00001" not in http.pods and len(http.pods) == 3


# ----- power.py nimmt die Karte ----------------------------------------------------------------
async def test_power_nimmt_fertige_karte(gpu, monkeypatch):
    p, http, clock = gpu
    monkeypatch.delenv(power.ENV_PRIVATE_HOSTS, raising=False)
    monkeypatch.setenv(power.ENV_LLM_URL, "https://fest.example.com")
    assert power.gpu_card("acc_gpu") is None
    await p.start("acc_gpu", 0.87)
    assert power.merged_settings(None, account_id="acc_gpu").llm_url == "https://fest.example.com"   # noch nicht bereit
    await _ready_from_start(p, http, clock)
    pods = p.status()["pods"]
    s = power.merged_settings({"gateway_url": "https://gw.example.com", "gateway_key": "k", "private_mode": True},
                              account_id="acc_gpu")
    assert s.gpu_card and s.llm_url == f"https://{pods['llm']}-8000.proxy.runpod.net"
    assert s.gateway_url == f"https://{pods['voice']}-8000.proxy.runpod.net"
    assert s.llm_key == power_gpu.derive_key(KEY) and s.gateway_key == power_gpu.derive_gateway_key(KEY)
    assert s.cost_usd_per_h == 0.0 and s.private_mode and not s.gateway_guard   # keine Doppelbelastung
    assert power.private_check(s) is None   # Karten-Hosts sind erlaubt
    other = power.merged_settings(None, account_id="acc_anders")
    assert not other.gpu_card and other.llm_url == "https://fest.example.com"
    assert not power.merged_settings(None).gpu_card
    monkeypatch.setenv(power_gpu.ENV_ON, "0")
    assert not power.merged_settings(None, account_id="acc_gpu").gpu_card and power.private_hosts() == set()


async def _ready_from_start(p, http, clock):
    http.healthy = set(http.pods)
    clock.t += 300
    await p.tick()


# ----- Routen ------------------------------------------------------------------------------------
@pytest.fixture
def client(monkeypatch, gpu):
    monkeypatch.setenv(power.ENV_ON, "1")
    style_routes._HITS.clear()
    from agent.server import app

    return TestClient(app)


def test_routen_404_wenn_schalter_aus(client, monkeypatch):
    _, tok = make_account("gpuaus@example.com")
    h = {"X-Wallet-Token": tok}
    monkeypatch.delenv(power_gpu.ENV_ON)
    assert client.get("/api/account/power/gpu", headers=h).status_code == 404
    assert client.post("/api/account/power/gpu", headers=h, json={"action": "start"}).status_code == 404
    monkeypatch.setenv(power_gpu.ENV_ON, "1")
    monkeypatch.delenv(power.ENV_ON)
    assert client.get("/api/account/power/gpu", headers=h).status_code == 404


def test_routen_login_und_kontofreigabe(client, monkeypatch, gpu):
    _, http, _ = gpu
    acc, tok = make_account("gpufrei@example.com")
    h = {"X-Wallet-Token": tok}
    assert client.get("/api/account/power/gpu").status_code == 401
    monkeypatch.setenv(power_gpu.ENV_ACCOUNTS, "jemand_anders")
    r = client.get("/api/account/power/gpu", headers=h)
    assert r.status_code == 200 and r.json()["allowed"] is False and r.json()["offer"] is None
    assert client.post("/api/account/power/gpu", headers=h,
                       json={"action": "start", "confirm_usd_per_h": 0.87}).status_code == 403
    assert not http.pods
    monkeypatch.setenv(power_gpu.ENV_ACCOUNTS, f"x, {acc}")
    assert client.get("/api/account/power/gpu", headers=h).json()["allowed"] is True
    monkeypatch.setenv(power_gpu.ENV_ACCOUNTS, "*")
    assert client.get("/api/account/power/gpu", headers=h).json()["allowed"] is True


def test_route_start_nur_mit_gesehenem_preis_dann_stop(client, monkeypatch, gpu):
    _, http, _ = gpu
    monkeypatch.setenv(power_gpu.ENV_ACCOUNTS, "*")
    acc, tok = make_account("gpubuch@example.com")
    h = {"X-Wallet-Token": tok}
    r = client.get("/api/account/power/gpu", headers=h)
    body = r.json()
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert body["state"] == "off" and body["offer"]["total_usd_per_h"] == 0.87
    assert body["offer"]["llm"] == {"gpu": "NVIDIA A40", "usd_per_h": 0.59}
    assert body["model"]["id"] == power_gpu.DEFAULT_MODEL_ID and body["idle_stop_min"] == 10
    assert body["cap_left_usd"] == 5.0 and body["started_at"] is None
    assert client.post("/api/account/power/gpu", headers=h, json={"action": "start"}).status_code == 422
    assert client.post("/api/account/power/gpu", headers=h, json={"action": "x"}).status_code == 422
    r = client.post("/api/account/power/gpu", headers=h, json={"action": "start", "confirm_usd_per_h": 0.5})
    assert r.status_code == 409 and r.json()["detail"] == "preis_geaendert"
    assert r.json()["offer"]["total_usd_per_h"] == 0.87 and not http.pods
    r = client.post("/api/account/power/gpu", headers=h, json={"action": "start", "confirm_usd_per_h": 0.87})
    assert r.status_code == 200 and r.json()["state"] == "starting" and r.json()["mine"] is True
    assert r.json()["started_at"] and len(http.pods) == 2 and KEY not in r.text
    _, tok2 = make_account("gpufremd@example.com")
    r2 = client.get("/api/account/power/gpu", headers={"X-Wallet-Token": tok2})
    assert r2.json()["state"] == "busy" and r2.json()["offer"] is None
    assert client.post("/api/account/power/gpu", headers={"X-Wallet-Token": tok2},
                       json={"action": "stop"}).status_code == 409
    r = client.post("/api/account/power/gpu", headers=h, json={"action": "stop"})
    assert r.status_code == 200 and r.json()["state"] == "off" and not http.pods


# ----- Herunterfahren bei Inaktivität (End-to-End) ----------------------------------------------
def _deletes(http):
    return sorted(c[1].rsplit("/", 1)[-1] for c in http.calls if c[0] == "DELETE")


async def _run(p, clock, until, step=30.0, beat=None):
    while clock.t < until:
        clock.t += step
        if beat:
            power_gpu.mark_use(beat, True, now=clock.t)
        await p.tick()


async def test_e2e_ohne_call_nach_leerlauf_beide_pods_geloescht(gpu):
    p, http, clock = gpu
    await p.start("acc_gpu", 0.87)
    pods = sorted(p.status()["pods"].values())
    http.healthy = set(http.pods)
    clock.t += 30
    assert (await p.tick())["state"] == power_gpu.READY
    ready = clock.t
    await _run(p, clock, ready + 10 * 60 - 30)
    assert p.status()["state"] == power_gpu.READY and _deletes(http) == []
    await _run(p, clock, ready + 10 * 60 + 30)
    st = p.status()
    assert st["state"] == power_gpu.OFF and st["reason"] == "leerlauf" and st["pods"] == {}
    assert _deletes(http) == pods and not http.pods


async def test_e2e_call_haelt_karte_dann_leerlauf_nach_callende(gpu):
    p, http, clock = gpu
    await p.start("acc_gpu", 0.87)
    pods = sorted(p.status()["pods"].values())
    http.healthy = set(http.pods)
    await _run(p, clock, T0 + 60)
    assert p.status()["state"] == power_gpu.READY
    await _run(p, clock, T0 + 40 * 60, step=60, beat="raum-call")   # 40 min Call mit Herzschlag
    assert p.status()["state"] == power_gpu.READY and _deletes(http) == []
    power_gpu.mark_use("raum-call", False, now=clock.t)   # Call-Ende (Worker _gpu_use(False))
    end = clock.t
    await _run(p, clock, end + 10 * 60 - 30)
    assert p.status()["state"] == power_gpu.READY and _deletes(http) == []
    await _run(p, clock, end + 10 * 60 + 30)
    assert p.status()["state"] == power_gpu.OFF and p.status()["reason"] == "leerlauf"
    assert _deletes(http) == pods and not http.pods


async def test_e2e_abgestuerzter_worker_herzschlag_veraltet(gpu):
    p, http, clock = gpu
    await p.start("acc_gpu", 0.87)
    http.healthy = set(http.pods)
    await _run(p, clock, T0 + 60)
    power_gpu.mark_use("raum-tot", True, now=clock.t)   # Worker stirbt danach ohne Abmeldung
    last = clock.t
    await _run(p, clock, last + 10 * 60 + 60)
    assert p.status()["state"] == power_gpu.OFF and not http.pods


# ----- Abrechnung ab Sekunde 1 ------------------------------------------------------------------
def _usage(acc):
    conn = db.connect()
    try:
        rows = conn.execute("SELECT room, mode, usd, charge_ueur FROM usage WHERE account_id = ?"
                            " ORDER BY id", (acc,)).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def _expected_ueur(usd_h, secs):
    return usd_h * secs / 3600 * pricing.usd_eur() * 3.0 * (1 + pricing.vat_rate()) * 1e6


@pytest.fixture
def wallet(gpu, monkeypatch):
    monkeypatch.setattr(power_gpu, "billing_of", lambda acc: power_gpu.WALLET)
    monkeypatch.delenv("VOICEHOOK_POWER_GPU_PRICE_FACTOR", raising=False)
    return gpu


async def test_abrechnung_sekundengenau_vom_start_bis_loeschen(wallet):
    p, http, clock = wallet
    acc, _ = paid_account(2000)
    before = db.balance_ueur(acc)
    await p.start(acc, 0.87)
    http.healthy = set(http.pods)
    await _run(p, clock, T0 + 30)           # Hochfahren zählt, 30 s: noch keine volle Minute
    assert _usage(acc) == []
    await _run(p, clock, T0 + 60)
    rows = _usage(acc)
    assert len(rows) == 1 and rows[0]["mode"] == "power_gpu" and rows[0]["room"] == "power-gpu"
    assert rows[0]["charge_ueur"] == power_gpu.charge_ueur(0.87, 60)
    await _run(p, clock, T0 + 600, beat="raum1")   # Wechsel in Power ändert nichts am Takt
    clock.t = T0 + 617
    await p.stop()
    rows = _usage(acc)
    total = sum(r["charge_ueur"] for r in rows)
    assert abs(total - _expected_ueur(0.87, 617)) <= len(rows)   # nur Rundung je Buchung
    assert abs(sum(r["usd"] for r in rows) - 0.87 * 617 / 3600) < 1e-9
    assert db.balance_ueur(acc) == before - total and p.status()["billed_eur"] == round(total / 1e6, 4)
    clock.t += 3600
    await p.tick()
    assert sum(r["charge_ueur"] for r in _usage(acc)) == total   # nach dem Löschen nichts mehr


async def test_abrechnung_ueberlebt_absturz(wallet):
    p, http, clock = wallet
    acc, _ = paid_account(2000)
    await p.start(acc, 0.87)
    await _run(p, clock, T0 + 60)
    clock.t = T0 + 360                      # HTTP-Prozess war 5 min weg, Pods liefen weiter
    await power_gpu.Provider(http, clock=clock).tick()
    total = sum(r["charge_ueur"] for r in _usage(acc))
    assert abs(total - _expected_ueur(0.87, 360)) <= 2


async def test_kein_start_ohne_guthaben_fuer_zehn_minuten(wallet):
    p, http, _ = wallet
    acc, _ = make_account("gpuleer@example.com")
    with pytest.raises(power_gpu.GpuError) as e:
        await p.start(acc, 0.87)
    assert e.value.status == 402 and e.value.reason == "guthaben_zu_klein" and not http.pods
    need = power_gpu.charge_ueur(0.87, 600)
    assert 0.40e6 < need < 0.50e6   # 10 min A40 + RTX 4000 Ada brutto ~0,46 EUR
    credit(acc, 40)
    with pytest.raises(power_gpu.GpuError):
        await p.start(acc, 0.87)
    credit(acc, 10)
    assert (await p.start(acc, 0.87))["state"] == power_gpu.STARTING


async def test_guthaben_leer_stoppt_karte(wallet):
    p, http, clock = wallet
    acc, _ = paid_account(50)
    await p.start(acc, 0.87)
    http.healthy = set(http.pods)
    while p.status()["state"] != power_gpu.OFF and clock.t < T0 + 3600:
        clock.t += 60
        power_gpu.mark_use("raum1", True, now=clock.t)
        await p.tick()
    st = p.status()
    assert st["state"] == power_gpu.OFF and st["reason"] == "guthaben_leer" and not http.pods
    assert db.balance_ueur(acc) == 0 and 10 * 60 <= clock.t - T0 <= 12 * 60


async def test_keine_doppelbelastung_im_power_call(wallet):
    p, http, clock = wallet
    acc, _ = paid_account(2000)
    await p.start(acc, 0.87)
    http.healthy = set(http.pods)
    await _run(p, clock, T0 + 60)
    s = power.merged_settings(None, account_id=acc)
    assert s.gpu_card and s.cost_usd_per_h == 0.0
    booked = []
    t = [0.0]
    cc = power.CostClock(booked.append, clock=lambda: t[0])
    cc.start(s.cost_usd_per_h)
    t[0] = 3600.0
    cc.tick()
    assert booked == []   # der Call bucht für die Karte nichts, nur power_gpu.bill()


async def test_ausnahme_konto_zahlt_nicht_zaehlt_zum_deckel(gpu):
    p, http, clock = gpu   # Fixture: EXEMPT
    acc, _ = paid_account(2000)
    await p.start(acc, 0.87)
    await _run(p, clock, T0 + 600)
    await p.stop()
    assert _usage(acc) == [] and p.cap_left() < 5.0


def test_faktor_env_und_anzeige_wie_abbuchung(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_POWER_GPU_PRICE_FACTOR", raising=False)
    assert power_gpu.price_factor() == 3.0
    o = power_gpu.pick_offer(TYPES)
    assert o["price_user_per_min"] == round(power_gpu.charge_ueur(0.87, 60) / 1e6, 4)
    monkeypatch.setenv("VOICEHOOK_POWER_GPU_PRICE_FACTOR", "4")
    o4 = power_gpu.pick_offer(TYPES)
    assert o4["price_factor"] == 4.0 and o4["price_user_per_min"] == round(o["price_user_per_min"] * 4 / 3, 4)
    monkeypatch.setenv("VOICEHOOK_POWER_GPU_PRICE_FACTOR", "0")   # nie gratis: Rückfall auf 3
    assert power_gpu.price_factor() == 3.0


def test_route_zahlendes_konto_402_ohne_guthaben_und_felder(client, monkeypatch, gpu):
    _, http, _ = gpu
    monkeypatch.setenv(power_gpu.ENV_ACCOUNTS, "*")
    monkeypatch.setattr(power_gpu, "billing_of", lambda acc: power_gpu.WALLET)
    _, tok = make_account("gpuarm@example.com")
    h = {"X-Wallet-Token": tok}
    body = client.get("/api/account/power/gpu", headers=h).json()
    assert body["billing"] == "wallet" and body["billed_eur"] == 0.0
    assert body["offer"]["currency"] == "EUR" and body["offer"]["price_factor"] == 3.0
    assert body["offer"]["price_user_per_h"] == round(power_gpu.user_eur_per_h(0.87), 2)
    r = client.post("/api/account/power/gpu", headers=h, json={"action": "start", "confirm_usd_per_h": 0.87})
    assert r.status_code == 402 and r.json()["detail"] == "guthaben_zu_klein" and not http.pods
