"""GPU-Lebenszyklus der eigenen Stimme (apps/agent/selfhost_gpu.py) gegen eine Fake-RunPod-API
(aiohttp, Port 0) und einen Fake-Sprachserver. Kein Netz, kein echter Pod, kein Key, keine Kosten.

Geprüft: Standard aus; Start bei Bedarf (EU, Secure, Key in den Pod), bis warm Google, dann
eigene Stimme; Leerlauf-Stop; ein Pod für alle Calls; Deckel USD und Stunden (harter Stop, kein
Neustart bis Tagesende); Neustart räumt verwaiste Pods auf und vergisst den gemerkten nicht;
EU-Fehlschlag -> Ausweich-Regionen bzw. Backoff; Serverless bevorzugt, bleibt er kalt -> Pod;
Worker melden Bedarf je Raum und geben ihn frei; Logs nur Metadaten. Jeder Test mit
Positivkontrolle.
"""

from __future__ import annotations

import logging
import time

import pytest
from aiohttp import web

from agent import selfhost_gpu as gpu
from agent import selfhost_tts

from .test_selfhost_tts import G_PCM, SH_PCM, FakeGoogle, FakeServer

TTS_KEY = "tts-key-not-secret"
RP_KEY = "rp-key-not-secret"


class FakeRunPod:
    """REST v1: POST/GET /pods, GET/DELETE /pods/{id}, PATCH /endpoints/{id}."""

    def __init__(self) -> None:
        self.pods: dict[str, dict] = {}
        self.created: list[dict] = []
        self.deleted: list[str] = []
        self.patched: list[tuple[str, dict]] = []
        self.auth: set[str] = set()
        self.reject_dcs: set[str] = set()   # Anlage scheitert, wenn eins davon gewünscht ist
        self.reject_cuda = False             # Anlage scheitert, wenn eine CUDA-Version verlangt wird
        self.create_cost: float | None = 1.19  # costPerHr in der Anlage-Antwort (None = fehlt)
        self.n = 0

    def _auth(self, req: web.Request) -> None:
        self.auth.add(req.headers.get("Authorization", ""))

    async def create(self, req: web.Request) -> web.Response:
        self._auth(req)
        body = await req.json()
        if set(body.get("dataCenterIds") or []) & self.reject_dcs:
            return web.json_response({"error": "no instances available"}, status=500)
        if self.reject_cuda and body.get("allowedCudaVersions"):
            return web.json_response({"error": "create pod: There are no instances currently available"}, status=500)
        self.n += 1
        pid = f"pod{self.n}"
        self.created.append(body)
        self.pods[pid] = {"id": pid, "name": body["name"], "desiredStatus": "RUNNING", "costPerHr": 1.19}
        resp = dict(self.pods[pid])
        if self.create_cost is None:
            resp.pop("costPerHr")
        return web.json_response(resp, status=201)

    async def list(self, req: web.Request) -> web.Response:
        self._auth(req)
        return web.json_response(list(self.pods.values()))

    async def get(self, req: web.Request) -> web.Response:
        self._auth(req)
        p = self.pods.get(req.match_info["id"])
        return web.json_response(p) if p else web.json_response({}, status=404)

    async def delete(self, req: web.Request) -> web.Response:
        self._auth(req)
        self.deleted.append(req.match_info["id"])
        self.pods.pop(req.match_info["id"], None)
        return web.Response(status=204)

    async def patch_ep(self, req: web.Request) -> web.Response:
        self._auth(req)
        self.patched.append((req.match_info["id"], await req.json()))
        return web.json_response({"id": req.match_info["id"]})


async def _serve(routes) -> tuple[web.AppRunner, str]:  # noqa: ANN001
    a = web.Application()
    routes(a)
    runner = web.AppRunner(a)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"


@pytest.fixture
async def rp():
    f = FakeRunPod()

    def routes(a: web.Application) -> None:
        a.router.add_post("/pods", f.create)
        a.router.add_get("/pods", f.list)
        a.router.add_get("/pods/{id}", f.get)
        a.router.add_delete("/pods/{id}", f.delete)
        a.router.add_patch("/endpoints/{id}", f.patch_ep)

    runner, url = await _serve(routes)
    f.url = url
    yield f
    await runner.cleanup()


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    for k in (selfhost_tts.ENV_URL, gpu.ENV_ENDPOINT, gpu.ENV_FALLBACK_DCS, gpu.ENV_MAX_H,
              gpu.ENV_MAX_USD, gpu.ENV_IDLE_MIN, gpu.ENV_DATACENTERS, gpu.ENV_GPU_TYPES):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    monkeypatch.setenv(gpu.ENV_RUNPOD_KEY, RP_KEY)
    monkeypatch.setenv(gpu.ENV_TTS_KEY, TTS_KEY)
    gpu._URL_CACHE.update(at=0.0, url=None)
    yield
    gpu._URL_CACHE.update(at=0.0, url=None)


class Clock:
    def __init__(self, t: float = 1_792_000_000.0) -> None:  # 2026, mitten am UTC-Tag egal
        self.t = t

    def __call__(self) -> float:
        return self.t


class Probe:
    def __init__(self) -> None:
        self.ready = False
        self.urls: list[str] = []

    async def __call__(self, url: str) -> bool:
        self.urls.append(url)
        return self.ready


def _ctl(rp: FakeRunPod, clock: Clock, probe: Probe, *, serverless: str | None = None,
         real_cost: bool = False) -> gpu.Controller:
    """real_cost: Posten GPU Leerlauf/Kaltstart wirklich in billing.sqlite (selfhost_cost);
    sonst ohne DB (Lebenszyklus-Tests laufen Stunden Uhrzeit in tausenden Ticks)."""
    api = gpu.RunPodAPI(RP_KEY, base=rp.url)
    bs: list = []
    if serverless:
        bs.append(gpu.ServerlessBackend(api, serverless))
    bs.append(gpu.PodBackend(api, TTS_KEY))
    if real_cost:
        return gpu.Controller(bs, probe, clock=clock)
    return gpu.Controller(bs, probe, clock=clock, active_calls=lambda _now: 0,
                          book_overhead=lambda **_kw: None)


async def _run(c: gpu.Controller, clock: Clock, seconds: float, step: float = gpu.TICK_S) -> list[dict]:
    out = []
    end = clock.t + seconds
    while clock.t < end:
        clock.t += step
        out.append(await c.tick())
    return out


# ----- Standard aus ---------------------------------------------------------------------------
def test_aus_ohne_runpod_key(monkeypatch):
    monkeypatch.delenv(gpu.ENV_RUNPOD_KEY)
    assert not gpu.enabled() and gpu.build_controller() is None
    assert not selfhost_tts.enabled() and selfhost_tts.choices() == []   # ohne URL: keine Stimmen
    gpu.touch("r1")
    assert gpu.read_state()["demand"] == {}                               # nichts gemerkt
    # Positivkontrolle: Key da -> an, Stimmen sichtbar, Bedarf gemerkt
    monkeypatch.setenv(gpu.ENV_RUNPOD_KEY, RP_KEY)
    assert gpu.enabled() and isinstance(gpu.build_controller(), gpu.Controller)
    assert selfhost_tts.enabled() and len(selfhost_tts.choices()) == 9
    gpu.touch("r1")
    assert "r1" in gpu.read_state()["demand"]


def test_ohne_tts_key_aus(monkeypatch):
    monkeypatch.delenv(gpu.ENV_TTS_KEY)
    assert not gpu.enabled() and not selfhost_tts.enabled()


def test_kaputter_deckel_sperrt(monkeypatch):
    monkeypatch.setenv(gpu.ENV_MAX_USD, "abc")
    monkeypatch.setenv(gpu.ENV_MAX_H, "x")
    assert gpu.max_usd() == 0.0 and gpu.max_gpu_s() == 0.0
    monkeypatch.setenv(gpu.ENV_MAX_USD, "2.5")
    assert gpu.max_usd() == 2.5


# ----- Lebenszyklus -------------------------------------------------------------------------
async def test_start_warm_leerlauf_stop(rp, caplog):
    caplog.set_level(logging.INFO)
    clock, probe = Clock(), Probe()
    c = _ctl(rp, clock, probe)
    assert (await c.tick()).get("started") is None and rp.created == []   # kein Bedarf: nichts
    gpu.touch("raum-a", now=clock.t)
    out = await c.tick()
    assert out["started"] == "pod" and len(rp.created) == 1
    body = rp.created[0]
    assert body["cloudType"] == "SECURE" and body["interruptible"] is False
    assert body["dataCenterIds"] == gpu.DEFAULT_DATACENTERS.split(",")    # nur EU
    assert all(d.startswith("EU") for d in body["dataCenterIds"])
    assert body["env"] == {"VLLM_API_KEY": TTS_KEY} and body["ports"] == ["8091/http"]
    assert body["imageName"] == gpu.DEFAULT_IMAGE and body["name"].startswith(gpu.POD_PREFIX)
    assert gpu.DEFAULT_MODEL in body["dockerStartCmd"][0]
    assert rp.auth == {f"Bearer {RP_KEY}"}
    srv = gpu.read_state()["server"]
    assert srv["url"] == f"https://{srv['id']}-8091.proxy.runpod.net" and srv["usd_h"] == 1.19
    assert gpu.current_url() == srv["url"]
    # kalt: nicht bereit
    await _run(c, clock, 60)
    assert gpu.read_state()["server"]["ready_at"] is None
    probe.ready = True
    clock.t += 10
    out = await c.tick()
    assert out["ready"] == 70.0
    assert any("[tts-backend] gpu ready kind=pod cold_start_s=" in m for m in caplog.messages)
    # Bedarf endet; 9 Min später läuft er noch (Positivkontrolle), nach 10 Min aus
    outs = await _run(c, clock, 9 * 60 - 30)
    assert not any("stopped" in o for o in outs) and rp.deleted == []
    outs = await _run(c, clock, 120)
    assert [o["stopped"] for o in outs if "stopped" in o] == ["idle"]
    assert rp.deleted == [srv["id"]] and gpu.read_state()["server"] is None
    assert gpu.read_state()["gpu_s"] > 0 and gpu.read_state()["usd"] > 0
    assert not any(TTS_KEY in m or RP_KEY in m for m in caplog.messages)


async def test_ein_pod_fuer_alle_calls_und_keepalive(rp):
    clock, probe = Clock(), Probe()
    probe.ready = True
    c = _ctl(rp, clock, probe)
    gpu.touch("a", now=clock.t)
    gpu.touch("b", now=clock.t)
    await c.tick()
    for _ in range(30):                     # 30 Min, beide Räume melden je Minute Bedarf
        gpu.touch("a", now=clock.t)
        gpu.touch("b", now=clock.t)
        await _run(c, clock, 60)
    assert len(rp.created) == 1 and rp.deleted == []
    # Positivkontrolle: release beider Räume -> nach Leerlauf aus
    gpu.release("a")
    gpu.release("b")
    await _run(c, clock, 11 * 60)
    assert len(rp.deleted) == 1


async def test_deckel_usd_harter_stop_bis_tagesende(rp, monkeypatch):
    monkeypatch.setenv(gpu.ENV_MAX_USD, "0.5")       # 1,19 $/h -> ca. 25 Min
    clock, probe = Clock(1_792_000_000.0 - (1_792_000_000 % 86400) + 3600), Probe()  # 01:00 UTC
    probe.ready = True
    c = _ctl(rp, clock, probe)
    stops = []
    for _ in range(40):
        gpu.touch("a", now=clock.t)
        stops += [o["stopped"] for o in await _run(c, clock, 60) if "stopped" in o]
    assert stops == ["cap"] and len(rp.created) == 1
    st = gpu.read_state()
    assert 0.5 <= st["usd"] < 0.55 and st["capped_day"] == gpu.day_key(clock.t)
    # gleicher Tag: trotz Bedarf kein Neustart
    gpu.touch("a", now=clock.t)
    await _run(c, clock, 300)
    assert len(rp.created) == 1
    # Positivkontrolle: neuer UTC-Tag -> Start wieder erlaubt
    clock.t += 86400
    gpu.touch("a", now=clock.t)
    await c.tick()
    assert len(rp.created) == 2 and gpu.read_state()["usd"] < 0.01


async def test_kalter_pod_wird_nach_frist_ersetzt(rp):
    clock, probe = Clock(), Probe()                   # /health nie 200
    c = _ctl(rp, clock, probe)
    stops = []
    for _ in range(17):
        gpu.touch("a", now=clock.t)
        stops += [o["stopped"] for o in await _run(c, clock, 60) if "stopped" in o]
    assert stops == ["not_ready"] and len(rp.created) == 2   # nach 15 Min neu versucht


async def test_deckel_stunden(rp, monkeypatch):
    monkeypatch.setenv(gpu.ENV_MAX_H, "0.25")        # 15 Min
    monkeypatch.setenv(gpu.ENV_MAX_USD, "100")
    clock, probe = Clock(1_792_000_000.0 - (1_792_000_000 % 86400) + 3600), Probe()
    probe.ready = True
    c = _ctl(rp, clock, probe)
    stopped_at = None
    for i in range(30):
        gpu.touch("a", now=clock.t)
        if any(o.get("stopped") == "cap" for o in await _run(c, clock, 60)):
            stopped_at = i
            break
    assert stopped_at is not None and 13 <= stopped_at <= 15
    assert rp.deleted


async def test_neustart_raeumt_verwaiste_pods_auf(rp):
    clock, probe = Clock(), Probe()
    c1 = _ctl(rp, clock, probe)
    gpu.touch("a", now=clock.t)
    await c1.tick()
    kept = gpu.read_state()["server"]["id"]
    rp.pods["old1"] = {"id": "old1", "name": f"{gpu.POD_PREFIX}-dead", "desiredStatus": "RUNNING"}
    rp.pods["foreign"] = {"id": "foreign", "name": "jemand-anders", "desiredStatus": "RUNNING"}
    # Worker-/Dienst-Neustart: neuer Controller, gleicher Zustand auf Platte
    c2 = _ctl(rp, clock, probe)
    clock.t += 10
    gpu.touch("a", now=clock.t)
    out = await c2.tick()
    assert out["orphans"] == ["old1"] and rp.deleted == ["old1"]
    assert "foreign" in rp.pods and kept in rp.pods                  # fremd + gemerkt bleiben
    assert gpu.read_state()["server"]["id"] == kept and len(rp.created) == 1
    # Positivkontrolle: gemerkter Pod wird nach Leerlauf auch vom neuen Prozess gestoppt
    await _run(c2, clock, 11 * 60)
    assert kept in rp.deleted


async def test_pod_von_aussen_weg_wird_vergessen_und_neu_gestartet(rp):
    clock, probe = Clock(), Probe()
    c = _ctl(rp, clock, probe)
    gpu.touch("a", now=clock.t)
    await c.tick()
    first = gpu.read_state()["server"]["id"]
    rp.pods.pop(first)                                              # z. B. von Hand gelöscht
    clock.t += 10
    gpu.touch("a", now=clock.t)
    out = await c.tick()
    assert out.get("gone") and out.get("started") == "pod" and len(rp.created) == 2


async def test_eu_voll_dann_ausweichregion(rp, monkeypatch):
    rp.reject_dcs = {"EU-RO-1"}
    clock, probe = Clock(), Probe()
    c = _ctl(rp, clock, probe)
    gpu.touch("a", now=clock.t)
    out = await c.tick()
    assert out.get("start_failed") and rp.created == []
    # Backoff: im nächsten Tick kein neuer Versuch
    clock.t += 10
    gpu.touch("a", now=clock.t)
    await c.tick()
    assert rp.created == []
    # Positivkontrolle: Ausweich-Regionen konfiguriert -> Pod dort
    monkeypatch.setenv(gpu.ENV_FALLBACK_DCS, "US-TX-3")
    clock.t += gpu.START_BACKOFF_S
    gpu.touch("a", now=clock.t)
    out = await c.tick()
    assert out.get("started") == "pod" and rp.created[0]["dataCenterIds"] == ["US-TX-3"]
    assert gpu.read_state()["server"]["region"] == "fallback"


async def test_serverless_bevorzugt_kalt_dann_pod(rp, monkeypatch):
    monkeypatch.setenv(gpu.ENV_SERVERLESS_WAIT_S, "120")
    clock, probe = Clock(), Probe()
    c = _ctl(rp, clock, probe, serverless="ep123")
    gpu.touch("a", now=clock.t)
    out = await c.tick()
    assert out["started"] == "serverless" and rp.patched == [("ep123", {"workersMin": 1})]
    assert gpu.read_state()["server"]["url"] == "https://ep123.api.runpod.ai" and rp.created == []
    stops = []
    for _ in range(20):
        gpu.touch("a", now=clock.t)
        stops += [o.get("stopped") for o in await _run(c, clock, 10) if o.get("stopped")]
    assert stops == ["not_ready"] and rp.patched[-1] == ("ep123", {"workersMin": 0})
    assert len(rp.created) == 1 and gpu.read_state()["server"]["kind"] == "pod"


async def test_serverless_warm_bleibt_serverless(rp):
    clock, probe = Clock(), Probe()
    probe.ready = True
    c = _ctl(rp, clock, probe, serverless="ep123")
    gpu.touch("a", now=clock.t)
    await c.tick()
    for _ in range(10):
        gpu.touch("a", now=clock.t)
        await _run(c, clock, 60)
    assert gpu.read_state()["server"]["kind"] == "serverless" and rp.created == []
    await _run(c, clock, 11 * 60)
    assert rp.patched[-1] == ("ep123", {"workersMin": 0}) and gpu.read_state()["server"] is None


async def test_loop_ueberlebt_fehler(monkeypatch):
    class Boom:
        n = 0

        async def tick(self):
            Boom.n += 1
            if Boom.n >= 3:
                raise SystemExit  # Schleife beenden (Test)
            raise RuntimeError("x")

    Boom.order = ["pod"]
    with pytest.raises(SystemExit):
        await gpu.loop(Boom(), tick_s=0)
    assert Boom.n == 3


# ----- Worker-Seite: Bedarf, URL aus Zustand, Umschalten ---------------------------------------
@pytest.fixture
async def speech(monkeypatch):
    fs = FakeServer()

    def routes(a: web.Application) -> None:
        a.router.add_get("/health", fs.health)
        a.router.add_post("/v1/audio/speech", fs.speak)

    runner, url = await _serve(routes)
    fs.url = url
    yield fs
    await runner.cleanup()


async def _say(t, text: str) -> bytes:  # noqa: ANN001
    return bytes((await t.synthesize(text).collect()).data)


async def test_worker_meldet_bedarf_spricht_google_bis_server_da(speech, caplog):
    caplog.set_level(logging.INFO)
    g = FakeGoogle()
    r = selfhost_tts.wrap(g)
    assert r is not g
    selfhost_tts.set_room(r, "raum-x")
    r.update_options(voice_name="de-DE-Selfhost-ryan", language="de-DE")
    assert "raum-x" in gpu.read_state()["demand"]                       # Bedarf gemeldet
    sh = r._selfhost
    await sh.health.refresh()
    assert not sh.health.ok                                            # kein Server: Google
    assert (await _say(r, "Erster Satz mit 3 Zahlen.")).startswith(G_PCM[:100])
    assert speech.speech == [] and g.opts[-1]["voice_name"] == "de-DE-Chirp3-HD-Charon"
    # GPU-Steuerung trägt den Server ein (warm) -> nächster Satz eigene Stimme
    with gpu._locked() as st:
        st["server"] = {"id": "p", "kind": "pod", "url": speech.url, "usd_h": 1.0, "started_at": 0,
                        "ready_at": 1}
    gpu._URL_CACHE.update(at=0.0, url=None)
    await sh.health.refresh()
    assert sh.health.ok
    assert (await _say(r, "Zweiter Satz.")).startswith(SH_PCM[:100])
    assert speech.speech[-1]["voice"] == "ryan" and speech.auth[-1] == f"Bearer {TTS_KEY}"
    msgs = [m for m in caplog.messages if m.startswith("[tts-backend]")]
    assert any("room=raum-x voice=ryan backend=google-fallback reason=not_ready" in m for m in msgs)
    assert any("room=raum-x voice=ryan backend=runpod cold_start_s=" in m for m in msgs)
    assert any("room=raum-x voice=ryan backend=runpod ttfb_ms=" in m for m in msgs)
    assert not any("Satz" in m or "Zahlen" in m for m in caplog.messages)   # nie Inhalte
    # Abwählen gibt den Bedarf frei
    r.update_options(voice_name="de-DE-Chirp3-HD-Leda", language="de-DE")
    assert "raum-x" not in gpu.read_state()["demand"]
    await r.aclose()


async def test_aclose_gibt_bedarf_frei():
    g = FakeGoogle()
    r = selfhost_tts.wrap(g, "de-DE-Selfhost-serena")
    selfhost_tts.set_room(r, "raum-y")
    assert "raum-y" in gpu.read_state()["demand"]
    assert r._keep is not None and not r._keep.done()                  # Keepalive läuft
    await r.aclose()
    assert "raum-y" not in gpu.read_state()["demand"] and r._keep is None


async def test_feste_url_hat_vorrang(speech, monkeypatch):
    monkeypatch.setenv(selfhost_tts.ENV_URL, speech.url)
    with gpu._locked() as st:
        st["server"] = {"id": "p", "kind": "pod", "url": "http://127.0.0.1:9", "usd_h": 1.0}
    assert selfhost_tts._base_url() == speech.url
    monkeypatch.delenv(selfhost_tts.ENV_URL)
    gpu._URL_CACHE.update(at=0.0, url=None)
    assert selfhost_tts._base_url() == "http://127.0.0.1:9"


# ----- Kosten: Preis aus der RunPod-API, Posten GPU Leerlauf/Kaltstart (selfhost_cost.py) ------
def _overhead_rows() -> list[dict]:
    from agent.billing import db

    conn = db.connect()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM selfhost_gpu_overhead ORDER BY day")]
    finally:
        conn.close()


async def test_leerlauf_kaltstart_eigener_posten_calls_tragen_den_rest(rp):
    from agent import selfhost_cost

    clock, probe = Clock(), Probe()
    c = _ctl(rp, clock, probe, real_cost=True)
    gpu.touch("raum-a", now=clock.t)
    assert (await c.tick())["started"] == "pod"
    srv_id = gpu.read_state()["server"]["id"]
    await _run(c, clock, 60)                       # kalt, noch kein Call mit aktiver Stimme
    probe.ready = True
    clock.t += 10
    assert "ready" in await c.tick()               # dieser Tick war noch Kaltstart
    [row] = _overhead_rows()
    assert row["server_id"] == srv_id and row["kind"] == "pod" and row["usd_h"] == 1.19
    assert row["cold_s"] == pytest.approx(70.0) and row["idle_s"] == 0.0
    assert row["usd"] == pytest.approx(70.0 * 1.19 / 3600)
    # Call spricht mit eigener Stimme (Herzschlag): diese Zeit trägt der Call, kein Posten
    selfhost_cost.heartbeat("raum-a", "job-1", now=clock.t)
    gpu.touch("raum-a", now=clock.t)
    await _run(c, clock, 60)
    [row] = _overhead_rows()
    assert row["cold_s"] == pytest.approx(70.0) and row["idle_s"] == 0.0
    # Positivkontrolle: Call weg, Server läuft weiter -> Leerlauf als Posten
    selfhost_cost.leave("raum-a", "job-1")
    await _run(c, clock, 60)
    [row] = _overhead_rows()
    assert row["idle_s"] == pytest.approx(60.0) and row["cold_s"] == pytest.approx(70.0)
    assert row["usd"] == pytest.approx(130.0 * 1.19 / 3600)
    # Summe Posten + Call-Zeit = gezählte Server-Zeit (Abgleich mit der RunPod-Rechnung)
    assert gpu.read_state()["gpu_s"] == pytest.approx(130.0 + 60.0)


async def test_posten_fehler_bricht_tick_nicht(rp):
    clock, probe = Clock(), Probe()

    def boom(**_kw):  # noqa: ANN003, ANN202
        raise RuntimeError("db weg")

    api = gpu.RunPodAPI(RP_KEY, base=rp.url)
    c = gpu.Controller([gpu.PodBackend(api, TTS_KEY)], probe, clock=clock,
                       active_calls=lambda _now: 0, book_overhead=boom)
    gpu.touch("raum-a", now=clock.t)
    assert (await c.tick())["started"] == "pod"
    await _run(c, clock, 30)
    assert gpu.read_state()["gpu_s"] == pytest.approx(30.0) and _overhead_rows() == []
    # Positivkontrolle: mit funktionierender Buchung entsteht der Posten
    seen: list[dict] = []
    c._book_overhead = lambda **kw: seen.append(kw)
    await _run(c, clock, 10)
    assert [(k["phase"], k["seconds"], k["usd_h"]) for k in seen] == [("cold", 10.0, 1.19)]


async def test_preis_aus_runpod_api_statt_env(rp, monkeypatch):
    from agent import selfhost_cost

    monkeypatch.setenv(selfhost_cost.ENV_RATE, "0.5")
    assert selfhost_cost.rate_usd_per_h() == 0.5          # kein Server: Env
    clock, probe = Clock(), Probe()
    c = _ctl(rp, clock, probe)
    gpu.touch("raum-a", now=clock.t)
    await c.tick()
    gpu._URL_CACHE.update(at=0.0)
    assert gpu.current_usd_h() == 1.19
    assert selfhost_cost.rate_usd_per_h() == 1.19         # costPerHr des gestarteten Pods
    # Positivkontrolle: fester Endpunkt (Handbetrieb) -> Env bleibt der Preis
    monkeypatch.setenv(selfhost_tts.ENV_URL, "http://127.0.0.1:1")
    assert selfhost_cost.rate_usd_per_h() == 0.5


async def test_preis_wird_nachgezogen_wenn_anlage_ihn_nicht_nennt(rp, monkeypatch):
    from agent import selfhost_cost

    monkeypatch.setenv(selfhost_cost.ENV_RATE, "0.5")
    rp.create_cost = None
    clock, probe = Clock(), Probe()
    c = _ctl(rp, clock, probe)
    gpu.touch("raum-a", now=clock.t)
    await c.tick()
    pid = gpu.read_state()["server"]["id"]
    assert gpu.read_state()["server"]["usd_h"] == 0.0
    gpu._URL_CACHE.update(at=0.0)
    assert selfhost_cost.rate_usd_per_h() == 0.5          # Preis unbekannt: Env als Rückfall
    rp.pods[pid]["costPerHr"] = 0.89
    clock.t += gpu.TICK_S
    await c.tick()                                        # Statusabfrage liest costPerHr
    assert gpu.read_state()["server"]["usd_h"] == 0.89
    gpu._URL_CACHE.update(at=0.0)
    assert selfhost_cost.rate_usd_per_h() == 0.89


async def test_kein_cuda13_host_ausweich_image(rp):  # noqa: ANN001
    """Live 28.10.: kein RunPod-Host mit CUDA 13 frei -> Ausweich-Image ohne CUDA-Pflicht."""
    rp.reject_cuda = True
    api = gpu.RunPodAPI(RP_KEY, base=rp.url)
    srv = await gpu.PodBackend(api, TTS_KEY).start()
    assert srv["image"] == "fallback" and rp.created[-1]["imageName"] == gpu.DEFAULT_IMAGE_FALLBACK
    assert "allowedCudaVersions" not in rp.created[-1]
    # Positivkontrolle: CUDA-13-Host frei -> neues Image mit CUDA-Pflicht
    rp.reject_cuda = False
    srv = await gpu.PodBackend(api, TTS_KEY).start()
    assert srv["image"] == "main" and rp.created[-1]["imageName"] == gpu.DEFAULT_IMAGE
    assert rp.created[-1]["allowedCudaVersions"]


def test_qwen_switch_off(monkeypatch):
    """Produktentscheidung 28.10.: Qwen verzerrt -> VOICEHOOK_QWEN_TTS=off schaltet Qwen ab."""
    monkeypatch.setenv("VOICEHOOK_RUNPOD_API_KEY", "rk")
    monkeypatch.setenv("VOICEHOOK_SELFHOST_TTS_KEY", "tk")
    assert gpu.enabled() and selfhost_tts.qwen_enabled()
    monkeypatch.setenv("VOICEHOOK_QWEN_TTS", "off")
    assert not gpu.enabled()
    assert not selfhost_tts.qwen_enabled()


async def test_start_scheitert_zeigt_failed_und_kaltstart_gibt_eta(tmp_path, monkeypatch):
    """Produktentscheidung 29.10.: Autostart sichtbar machen. Start scheitert -> "failed" (nicht ewig
    "fährt hoch"); gemessener Kaltstart -> Restzeit für "ca. X Min"."""
    path = tmp_path / "g.json"
    now = [1000.0]

    class Boom:
        kind = "pod"
        fail = True

        async def start(self):
            if self.fail:
                raise gpu.ApiError("status 500 not enough free GPUs")
            return {"id": "p", "url": "https://k", "usd_h": 0.89, "region": "pod"}

        async def alive(self, srv):
            return True

        async def stop(self, srv):
            return None

        async def orphans(self, keep):
            return []

    b = Boom()
    ready = [False]

    async def probe(url):
        return ready[0]

    c = gpu.Controller([b], probe, path=path, clock=lambda: now[0], active_calls=lambda t: 1,
                       book_overhead=lambda **k: None)
    with gpu._locked(path) as st:
        st.setdefault("demand", {})["room"] = now[0]
    await c.tick()
    st = gpu.read_state(path)
    assert st.get("start_failed_at") and not st.get("server")
    b.fail = False
    now[0] += gpu.START_BACKOFF_S + 1
    with gpu._locked(path) as st:
        st["demand"]["room"] = now[0]
    await c.tick()
    st = gpu.read_state(path)
    assert "start_failed_at" not in st and st["server"]["ready_at"] is None and not st.get("last_cold_s")
    now[0] += 120
    ready[0] = True
    with gpu._locked(path) as st:
        st["demand"]["room"] = now[0]
    await c.tick()
    assert gpu.read_state(path)["server"]["ready_at"]
    with gpu._locked(path) as st:
        assert st["last_cold_s"] == 120.0 and "start_failed_at" not in st


async def test_neustart_zaehlt_luecke_nicht_und_heilt_unmoeglichen_deckel(tmp_path, monkeypatch):
    """Bug 29.10.: 17 h ohne laufende Steuerung landeten im Tageszähler (62335 s), Deckel sprang,
    die eigene Stimme war gesperrt. Erster Tick nach Neustart zählt die Lücke nicht; mehr GPU-Sekunden
    als der Tag hat, setzt den Zähler neu und hebt den Deckel auf."""
    import calendar
    import json as _json

    path = tmp_path / "g.json"
    nine = calendar.timegm(time.strptime("2026-10-29 09:00", "%Y-%m-%d %H:%M"))
    path.write_text(_json.dumps({"server": {"id": "p", "kind": "pod", "url": "https://k", "usd_h": 0.89,
                                            "started_at": nine - 61200, "ready_at": nine - 61000},
                                 "day": "2026-10-29", "gpu_s": 62335.0, "usd": 15.4, "capped_day": "2026-10-29",
                                 "last_tick": nine - 61200, "demand": {}}))

    class Pod:
        kind = "pod"

        async def start(self):
            return {"id": "p", "url": "https://k", "usd_h": 0.89, "region": "pod"}

        async def alive(self, srv):
            return True

        async def stop(self, srv):
            return None

        async def orphans(self, keep):
            return []

    booked = []
    c = gpu.Controller([Pod()], lambda url: True, path=path, clock=lambda: nine, active_calls=lambda t: 0,
                       book_overhead=lambda **k: booked.append(k))
    await c.tick()
    st = _json.loads(path.read_text())
    assert st.get("capped_day") != "2026-10-29" and st["gpu_s"] < 60   # Deckel weg, Lücke nicht gezählt
    assert not booked or all(k["seconds"] < 60 for k in booked)       # keine Phantom-Leerlaufkosten
