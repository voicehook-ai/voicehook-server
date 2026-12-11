"""Power-Modus (power.py, power_llm.py, power_stt.py, account_power.py). Nur Fakes und ein lokaler
aiohttp-Testserver auf 127.0.0.1, kein Anbieter, keine GPU, keine Kosten."""

from __future__ import annotations

import asyncio
import json
import types

import pytest
from aiohttp import web
from fastapi.testclient import TestClient

from agent import account_power, live, power, style_routes
from agent.billing import pricing
from agent.power_llm import PROVIDER, merge_system, parse_sse_line

from .billing_helpers import make_account


# ----- Konfiguration ---------------------------------------------------------------------------
def test_switch_default_off(monkeypatch):
    monkeypatch.delenv(power.ENV_ON, raising=False)
    assert not power.enabled()
    monkeypatch.setenv(power.ENV_ON, "1")
    assert power.enabled()


def test_endpoints_from_one_address():
    e = power.endpoints("https://gw.example.com/v1/")
    assert e["stt"] == "https://gw.example.com/v1/audio/transcriptions"
    assert e["tts"] == "https://gw.example.com/v1/audio/speech"
    assert e["health"] == "https://gw.example.com/health"
    assert e["chat"] == "https://gw.example.com/v1/chat/completions"


def test_env_and_account_settings(monkeypatch):
    monkeypatch.setenv(power.ENV_LLM_URL, "http://127.0.0.1:18080/")
    monkeypatch.setenv(power.ENV_COST, "0.6")
    monkeypatch.delenv(power.ENV_GW_URL, raising=False)
    s = power.env_settings()
    assert s.llm_url == "http://127.0.0.1:18080" and not s.has_gateway and s.cost_usd_per_h == 0.6
    assert not s.llm_guard   # Env = Betreiber, kein SSRF-Schutz nötig
    m = power.merged_settings({"gateway_url": "https://gw.example.com", "gateway_key": "k", "private_mode": True})
    assert m.gateway_url == "https://gw.example.com" and m.gateway_key == "k" and m.private_mode
    assert m.gateway_guard and m.cost_usd_per_h == 0.6   # Konto ohne Satz: Env
    assert power.merged_settings({"cost_usd_per_h": 0}).cost_usd_per_h == 0.0   # eigene Hardware
    monkeypatch.delenv(power.ENV_COST)
    assert power.env_settings().cost_usd_per_h is None
    assert m.llm_url == "http://127.0.0.1:18080"   # Env-LLM bleibt vorn
    monkeypatch.delenv(power.ENV_LLM_URL)
    m = power.merged_settings({"gateway_url": "https://gw.example.com", "gateway_key": "k"})
    assert m.llm_url == "https://gw.example.com" and m.llm_key == "k" and m.llm_guard


def test_private_mode_allowlist(monkeypatch):
    s = power.Settings(gateway_url="https://gpu.trusted.eu", llm_url="https://gpu.trusted.eu", private_mode=True)
    monkeypatch.delenv(power.ENV_PRIVATE_HOSTS, raising=False)
    assert power.private_check(s) == "private_keine_anbieter"
    monkeypatch.setenv(power.ENV_PRIVATE_HOSTS, "other.eu")
    assert power.private_check(s) == "private_host_nicht_erlaubt"
    monkeypatch.setenv(power.ENV_PRIVATE_HOSTS, "other.eu, GPU.trusted.eu")
    assert power.private_check(s) is None
    assert power.private_check(power.Settings(gateway_url="https://x.y")) is None   # Private aus
    # Private Mode braucht alle Teile lokal (sonst ginge das Denken bzw. Hören in die Cloud)
    assert power.private_check(power.Settings(gateway_url="https://gpu.trusted.eu", private_mode=True)) \
        == "private_unvollstaendig"


def test_parse_mode():
    assert power.parse_mode(b'{"mode":"power"}') == "power"
    assert power.parse_mode(b'{"mode":"live"}') == "live"
    assert power.parse_mode(b'{"mode":"x"}') is None
    assert power.parse_mode(b"kaputt") is None


def test_is_owner(monkeypatch):
    from agent import kanban_account

    attrs = {"vh.owner": "1", kanban_account.ATTR_OWNER_ACCT: kanban_account.tag("acc1")}
    p = types.SimpleNamespace(identity="h1", attributes=attrs)
    assert power.is_owner(p, "acc1", lambda _p: True)
    assert not power.is_owner(p, "acc2", lambda _p: True)
    assert not power.is_owner(p, "acc1", lambda _p: False)
    guest = types.SimpleNamespace(identity="g", attributes={})
    assert not power.is_owner(guest, "acc1", lambda _p: True)


# ----- Moduswechsel ----------------------------------------------------------------------------
class Rec:
    def __init__(self, *, health=True, build=None, settings=None, provider=None, can_swap=True, url_check=None):
        self.applied: list = []
        self.said: list[str] = []
        self.states: list[dict] = []
        self.modes: list[str] = []
        self.health_calls: list[str] = []
        self._health = health
        s = settings or power.Settings(gateway_url="https://gw.example.com", gateway_key="k",
                                       llm_url="https://gw.example.com", llm_key="k", cost_usd_per_h=0.6)

        async def _settings():
            return s

        async def _h(url, key, guard=False):
            self.health_calls.append(url)
            return self._health

        async def _uc(url):
            return None

        self.sw = power.PowerSwitch(
            settings=_settings, build=build or (lambda _s: {"llm": "L", "stt": "S", "tts": "T"}),
            apply=self.applied.append, say=self.said.append, publish=self.states.append,
            on_mode=lambda m, _s: self.modes.append(m), health=_h, url_check=url_check or _uc, provider=provider,
            can_swap=can_swap, gpu_poll_s=0)


async def test_power_on_announces_once_and_back_to_live():
    r = Rec()
    await r.sw.request("power")
    assert r.applied == [{"llm": "L", "stt": "S", "tts": "T"}]
    assert r.said == [power.ANNOUNCE]
    assert [s["power"]["state"] for s in r.states] == ["startet", "bereit"]
    last = r.states[-1]
    assert last["mode"] == "power" and last["power"]["llm"] and last["power"]["stt"] and last["private"] is False
    assert r.health_calls == ["https://gw.example.com"]   # gleiche Adresse nur einmal geprüft
    await r.sw.request("power")   # schon an: keine zweite Ansage, kein zweiter Tausch
    assert r.said == [power.ANNOUNCE] and len(r.applied) == 1
    await r.sw.request("live")
    assert r.applied[-1] is None and r.modes == ["power", "live"]
    last = r.states[-1]
    assert last["mode"] == "live" and last["private"] is False
    assert {k: last["power"][k] for k in ("state", "progress", "eta_s")} == {"state": "aus", "progress": 0.0,
                                                                          "eta_s": None}


async def test_health_fail_stays_live_no_announcement():
    r = Rec(health=False)
    await r.sw.request("power")
    assert r.applied == [] and r.said == [] and r.modes == []
    assert r.states[-1]["mode"] == "live" and r.states[-1]["power"]["state"] == "fehler"
    assert r.states[-1]["power"]["reason"] == "nicht_erreichbar"


async def test_build_error_rolls_back():
    def boom(_s):
        raise RuntimeError("x")

    r = Rec(build=boom)
    await r.sw.request("power")
    assert r.said == [] and r.states[-1]["power"]["state"] == "fehler"


async def test_realtime_cannot_swap():
    r = Rec(can_swap=False)
    await r.sw.request("power")
    assert r.states[-1]["power"]["reason"] == "realtime" and r.applied == []


async def test_no_address_and_private_mode(monkeypatch):
    r = Rec(settings=power.Settings())
    await r.sw.request("power")
    assert r.states[-1]["power"]["reason"] == "keine_adresse"
    monkeypatch.delenv(power.ENV_PRIVATE_HOSTS, raising=False)
    r = Rec(settings=power.Settings(gateway_url="https://gw.example.com", private_mode=True, cost_usd_per_h=0))
    await r.sw.request("power")
    assert r.states[-1]["power"]["reason"] == "private_keine_anbieter" and r.states[-1]["private"] is True
    assert r.health_calls == []


class FakeGpu:
    def __init__(self, seq):
        self.seq = list(seq)
        self.started = self.stopped = 0

    async def start(self):
        self.started += 1

    async def stop(self):
        self.stopped += 1

    async def status(self):
        return self.seq.pop(0) if len(self.seq) > 1 else self.seq[0]


async def test_gpu_on_demand_progress_then_ready():
    gpu = FakeGpu([{"state": "startet", "progress": 0.5, "eta_s": 60}, {"state": "bereit"}])
    r = Rec(provider=gpu)
    await r.sw.request("power")
    assert gpu.started == 1
    assert any(s["power"]["progress"] == 0.5 and s["power"]["eta_s"] == 60 for s in r.states)
    assert r.states[-1]["power"]["state"] == "bereit" and r.said == [power.ANNOUNCE]
    await r.sw.request("live")
    assert gpu.stopped == 1


async def test_gpu_error():
    r = Rec(provider=FakeGpu([{"state": "fehler"}]))
    await r.sw.request("power")
    assert r.states[-1]["power"]["reason"] == "gpu_fehler" and r.said == []


async def test_model_swap_restores_only_swapped():
    calls = []
    agent = types.SimpleNamespace(update_options=lambda **kw: calls.append(kw))
    session = types.SimpleNamespace(llm="gem", stt="dg", tts="chirp")
    sw = power.ModelSwap(agent, session, close_delay=0)
    sw({"llm": "P"})
    sw(None)
    assert calls == [{"llm": "P"}, {"llm": "gem"}]
    sw(None)
    assert len(calls) == 2


# ----- Abrechnung --------------------------------------------------------------------------------
def test_cost_clock_books_gateway_hours():
    booked = []
    t = [100.0]
    c = power.CostClock(booked.append, clock=lambda: t[0])
    c._since, c.usd_per_h = t[0], 0.6   # ohne Loop-Task
    t[0] += 60
    assert c.tick() == pytest.approx(0.01)
    assert booked[0].seconds == 60 and booked[0].usd == pytest.approx(0.01)
    c.usd_per_h = 0.0   # eigene Hardware: nichts gebucht
    t[0] += 60
    assert c.tick() == 0 and len(booked) == 1


def _metric(kind, provider, **kw):
    cls = type(kind, (), {})
    m = cls()
    m.metadata = types.SimpleNamespace(model_provider=provider, model_name="power-local")
    for k, v in kw.items():
        setattr(m, k, v)
    return m


def test_power_metrics_cost_zero_gateway_charged():
    assert live.metric_cost_usd(_metric("LLMMetrics", PROVIDER, prompt_tokens=1000, completion_tokens=100)) == 0
    assert live.metric_cost_usd(_metric("STTMetrics", PROVIDER, audio_duration=60)) == 0
    assert live.metric_cost_usd(_metric("STTMetrics", "deepgram", audio_duration=60)) > 0
    assert live.metric_cost_usd(power.PowerGatewayMetrics(usd=0.01, seconds=60)) == 0.01
    assert live.metric_basis(power.PowerGatewayMetrics(usd=0.01, seconds=60)) == {"power_gateway_s": 60}
    assert "power_llm_in_tokens" in live.metric_basis(_metric("LLMMetrics", PROVIDER, prompt_tokens=5,
                                                              completion_tokens=1))


def test_power_factor_is_three(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_PRICE_FACTOR_POWER", raising=False)
    monkeypatch.setenv("VOICEHOOK_PRICE_FACTOR_LIVE", "2")
    assert pricing.factor("power") == 3.0
    assert pricing.charge_ueur(0.01, "power") == round(0.01 * pricing.usd_eur() * 3 * (1 + pricing.vat_rate()) * 1e6)
    assert pricing.charge_ueur(0.01, "power") > pricing.charge_ueur(0.01, "live")


def test_wallet_charges_with_power_factor(monkeypatch):
    from agent.worker import WalletCharger

    w = WalletCharger("room-x", "live")
    got = []
    monkeypatch.setattr(w, "charge_ueur", lambda ueur, usd: got.append(ueur) or False)
    w.price_mode = "power"
    w.charge(0.01)
    assert got == [pricing.charge_ueur(0.01, "power")]


# ----- Adapter gegen lokalen Testserver ----------------------------------------------------------
@pytest.fixture
async def gw():
    seen: dict = {"auth": [], "bodies": []}
    mode = {"chat": "ok", "stt": "ok"}

    async def chat(req):
        seen["auth"].append(req.headers.get("Authorization"))
        seen["bodies"].append(await req.json())
        if mode["chat"] == "500":
            return web.Response(status=500)
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(req)
        if mode["chat"] == "tool":
            for d in ({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "zeige", "arguments": '{"t":'}}]},
                      {"tool_calls": [{"index": 0, "function": {"arguments": '"A"}'}}]}):
                await resp.write(f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n".encode())
        else:
            for t in ("Hal", "lo."):
                await resp.write(f"data: {json.dumps({'choices': [{'delta': {'content': t}}]})}\n\n".encode())
            await resp.write(b'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":2,"total_tokens":9}}\n\n')
        await resp.write(b"data: [DONE]\n\n")
        return resp

    async def stt(req):
        seen["auth"].append(req.headers.get("Authorization"))
        if mode["stt"] == "500":
            return web.Response(status=500)
        form = await req.post()
        seen["wav"] = form["file"].file.read()[:4]
        return web.json_response({"text": "hallo welt"})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", chat)
    app.router.add_post("/v1/audio/transcriptions", stt)
    async def health(_req):
        return web.json_response({"ok": True})

    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    yield types.SimpleNamespace(url=f"http://127.0.0.1:{port}", seen=seen, mode=mode)
    await runner.cleanup()


def test_merge_system_and_sse():
    msgs = [{"role": "system", "content": "A"}, {"role": "user", "content": "u"},
            {"role": "system", "content": "B"}]
    assert merge_system(msgs) == [{"role": "system", "content": "A"}, {"role": "user", "content": "u"},
                                  {"role": "user", "content": "[System] B"}]
    assert parse_sse_line(b"data: [DONE]") is True
    assert parse_sse_line(b": ping") is None
    assert parse_sse_line(b'data: {"a":1}') == {"a": 1}


@pytest.fixture(autouse=True)
def _full_context(monkeypatch):
    """Die Tests hier prüfen den vollen Kontext; den schlanken Prompt prüfen die test_lean_* selbst."""
    monkeypatch.setenv("VOICEHOOK_POWER_LEAN", "0")


def test_lean_messages_short_fixed_head():
    from agent.power_llm import LEAN_TURNS, lean_messages

    msgs = [{"role": "system", "content": "riesiger v5-Kopf"}, {"role": "assistant", "content": "alt"},
            {"role": "user", "content": "Frage"}, {"role": "system", "content": "Graph"},
            {"role": "assistant", "content": "Antwort"}]
    out = lean_messages(msgs, today="Donnerstag, 05.11.2026")
    assert out[0]["role"] == "system" and "web_search" in out[0]["content"] and "05.11.2026" in out[0]["content"]
    assert "riesiger" not in out[0]["content"] and "Graph" not in json.dumps(out)
    assert [m["role"] for m in out[1:]] == ["user", "assistant"]   # beginnt mit der Person
    long = [{"role": "user" if i % 2 == 0 else "assistant", "content": str(i)} for i in range(40)]
    assert len(lean_messages(long, today="x")) <= LEAN_TURNS + 1
    assert lean_messages(msgs, today="x")[0] == lean_messages(msgs + msgs, today="x")[0]   # Kopf fest (Cache)


def test_one_search_per_turn():
    from agent.power_llm import searched_this_turn

    assert not searched_this_turn([{"role": "user", "content": "DAX?"}])
    assert searched_this_turn([{"role": "user", "content": "DAX?"}, {"role": "assistant", "tool_calls": []},
                               {"role": "tool", "content": "Treffer"}])
    assert not searched_this_turn([{"role": "tool", "content": "alt"}, {"role": "user", "content": "neu"}])


async def test_lean_body_only_web_search(gw, monkeypatch):
    from livekit.agents import function_tool

    from agent.power_llm import PowerLLM

    monkeypatch.setenv("VOICEHOOK_POWER_LEAN", "1")

    @function_tool(name="web_search", description="Suche")
    async def ws(query: str) -> str:
        return ""

    @function_tool(name="ask_agent", description="Weitergeben")
    async def ask(text: str) -> str:
        return ""

    p = PowerLLM(url=gw.url)
    await _collect(p.chat(chat_ctx=_ctx(), tools=[ws, ask]))
    await p.aclose()
    body = gw.seen["bodies"][0]
    assert [t["function"]["name"] for t in body["tools"]] == ["web_search"]
    assert [m["role"] for m in body["messages"]] == ["system", "user"] and "Kopf" not in body["messages"][0]["content"]


async def _collect(stream):
    text, tools, usage = "", [], None
    async with stream:
        async for ch in stream:
            if ch.delta and ch.delta.content:
                text += ch.delta.content
            if ch.delta and ch.delta.tool_calls:
                tools += ch.delta.tool_calls
            if ch.usage:
                usage = ch.usage
    return text, tools, usage


def _ctx():
    from livekit.agents import llm

    c = llm.ChatContext()
    c.add_message(role="system", content="Kopf")
    c.add_message(role="user", content="Hi")
    c.add_message(role="system", content="Graph")
    return c


async def test_power_llm_streams_text_with_bearer(gw):
    from agent.power_llm import PowerLLM

    p = PowerLLM(url=gw.url, key="geheim")
    text, tools, usage = await _collect(p.chat(chat_ctx=_ctx()))
    await p.aclose()
    assert text == "Hallo." and not tools and usage.prompt_tokens == 7
    assert gw.seen["auth"] == ["Bearer geheim"]
    body = gw.seen["bodies"][0]
    assert body["stream"] is True and [m["role"] for m in body["messages"]] == ["system", "user", "user"] and body["messages"][-1]["content"] == "[System] Graph"


async def test_power_llm_without_key_and_tool_calls(gw):
    from agent.power_llm import PowerLLM

    gw.mode["chat"] = "tool"
    p = PowerLLM(url=gw.url)
    _, tools, _ = await _collect(p.chat(chat_ctx=_ctx()))
    await p.aclose()
    assert gw.seen["auth"] == [None]
    assert [(t.name, t.arguments, t.call_id) for t in tools] == [("zeige", '{"t":"A"}', "c1")]


def _fake_llm(text):
    from livekit.agents import llm
    from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS

    class S(llm.LLMStream):
        async def _run(self):
            self._event_ch.send_nowait(llm.ChatChunk(id="f", delta=llm.ChoiceDelta(role="assistant", content=text)))

    class F(llm.LLM):
        def chat(self, *, chat_ctx, tools=None, conn_options=DEFAULT_API_CONNECT_OPTIONS, **_kw):
            return S(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)

    return F()


async def test_llm_fallback_to_gemini_on_error(gw):
    from livekit.agents import llm

    from agent.power_llm import PowerLLM

    gw.mode["chat"] = "500"
    fb = llm.FallbackAdapter([PowerLLM(url=gw.url), _fake_llm("Gemini hier.")], attempt_timeout=2,
                             max_retry_per_llm=0)
    text, _, _ = await _collect(fb.chat(chat_ctx=_ctx()))
    assert text == "Gemini hier."
    await power.close_models({"llm": fb})


async def test_llm_fallback_on_unreachable():
    from livekit.agents import llm

    from agent.power_llm import PowerLLM

    fb = llm.FallbackAdapter([PowerLLM(url="http://127.0.0.1:9"), _fake_llm("Rückfall.")], attempt_timeout=2,
                             max_retry_per_llm=0)
    text, _, _ = await _collect(fb.chat(chat_ctx=_ctx()))
    assert text == "Rückfall."
    await power.close_models({"llm": fb})


def _buffer():
    from livekit import rtc

    return [rtc.AudioFrame(b"\x00\x00" * 1600, 16000, 1, 1600)]


async def test_gateway_stt_recognize(gw):
    from agent.power_stt import GatewaySTT

    s = GatewaySTT(url=gw.url, key="k", timeout=3)
    ev = await s.recognize(_buffer())
    await s.aclose()
    assert ev.alternatives[0].text == "hallo welt"
    assert gw.seen["auth"] == ["Bearer k"] and gw.seen["wav"] == b"RIFF"
    assert s.provider == PROVIDER and not s.capabilities.streaming


async def test_gateway_stt_error_raises(gw):
    from livekit.agents import APIError
    from livekit.agents.types import APIConnectOptions

    from agent.power_stt import GatewaySTT

    gw.mode["stt"] = "500"
    s = GatewaySTT(url=gw.url, timeout=3)
    with pytest.raises(APIError):
        await s.recognize(_buffer(), conn_options=APIConnectOptions(max_retry=0))
    await s.aclose()


async def test_check_health(gw):
    assert await power.check_health(gw.url)
    assert not await power.check_health("http://127.0.0.1:9", timeout=0.5)


async def test_build_models_partial(monkeypatch):
    """Nur LLM-Adresse: nur das Denken wird getauscht, STT/TTS bleiben (Teilbetrieb)."""
    m = power.build_models(power.Settings(llm_url="http://127.0.0.1:9"), fallback_llm=_fake_llm("x"),
                           fallback_stt=None, fallback_tts=None, vad=None)
    assert set(m) == {"llm"}
    await power.close_models(m)


# ----- Worker-Anbindung --------------------------------------------------------------------------
class FakeRoom:
    def __init__(self):
        self.name = "room-1"
        self.handlers: dict[str, list] = {}
        self.sent: list[tuple[str, dict, list]] = []
        self.remote_participants: dict = {}
        room = self

        class LP:
            async def publish_data(self, payload, topic, reliable=True, destination_identities=None):
                room.sent.append((topic, json.loads(payload), destination_identities))

        self.local_participant = LP()

    def on(self, ev, fn):
        self.handlers.setdefault(ev, []).append(fn)


async def test_install_power_owner_only_and_price_mode(monkeypatch):
    from agent import kanban_account, worker

    room = FakeRoom()
    ctx = types.SimpleNamespace(room=room, add_shutdown_callback=lambda fn: None)
    owner_attrs = {"vh.owner": "1", kanban_account.ATTR_OWNER_ACCT: kanban_account.tag("acc1")}
    owner = types.SimpleNamespace(identity="o", attributes=owner_attrs, kind=None)
    guest = types.SimpleNamespace(identity="g", attributes={}, kind=None)
    monkeypatch.setattr(kanban_account, "account_for_room", lambda r: "acc1")
    monkeypatch.setattr(worker, "is_human", lambda p: True)
    monkeypatch.setattr(worker, "human_identities", lambda r: ["o", "g"])
    monkeypatch.setattr(account_power, "load", lambda acc: None)
    monkeypatch.setenv(power.ENV_LLM_URL, "http://127.0.0.1:9")
    monkeypatch.setenv(power.ENV_COST, "3600")   # 1 USD/s: Buchung beim Zurückschalten sichtbar
    applied = []
    agent = types.SimpleNamespace(update_options=lambda **kw: applied.append(kw))
    said = []
    session = types.SimpleNamespace(llm="gem", stt="dg", tts="chirp",
                                    say=lambda t, allow_interruptions=True: said.append(t))
    wallet = types.SimpleNamespace(price_mode="live")
    free = types.SimpleNamespace(price_mode="live")

    async def ok(url, key="", guard=False, timeout=3):
        return True

    monkeypatch.setattr(power, "check_health", ok)
    monkeypatch.setattr(worker, "build_llm", lambda **kw: _fake_llm("g"))
    booked = []
    sw = worker._install_power(ctx, session=session, agent=agent, rt=False, wallet=wallet, free=free,
                               kb_live=None, book=lambda m: booked.append((m.usd, wallet.price_mode)))
    sw._health = ok
    room.remote_participants = {"o": owner}

    def pkt(p, mode):
        return types.SimpleNamespace(topic=power.TOPIC_MODE, participant=p, data=json.dumps({"mode": mode}).encode())

    for fn in room.handlers["data_received"]:
        fn(pkt(guest, "power"))
    await asyncio.sleep(0.05)
    assert applied == [] and said == []
    for fn in room.handlers["data_received"]:
        fn(pkt(owner, "power"))
    for _ in range(50):
        if said:
            break
        await asyncio.sleep(0.02)
    assert said == [power.ANNOUNCE] and set(applied[0]) == {"llm"}
    assert wallet.price_mode == "power" and free.price_mode == "power"
    states = [b for t, b, _ in room.sent if t == power.TOPIC_STATE]
    assert states[-1]["mode"] == "power" and states[-1]["power"]["state"] == "bereit"
    await asyncio.sleep(0.05)
    await sw.request("live")
    assert applied[-1] == {"llm": "gem"} and wallet.price_mode == "live"
    assert booked and booked[-1][1] == "power"   # erst gebucht (Power-Faktor), dann umgeschaltet
    # Beitritt: Stand an genau diesen Menschen
    room.sent.clear()
    for fn in room.handlers["participant_connected"]:
        fn(guest)
    await asyncio.sleep(0.02)
    assert room.sent and room.sent[-1][0] == power.TOPIC_STATE and room.sent[-1][2] == ["g"]
    await asyncio.sleep(0)


# ----- Konto-Route -------------------------------------------------------------------------------
@pytest.fixture
def client(monkeypatch):
    from agent import power_net
    from agent.server import app

    monkeypatch.setenv(power.ENV_ON, "1")
    monkeypatch.setitem(power_net.resolver, "fn", lambda host: {"gw.example.com": ["93.184.216.34"],
                                                                "intern.example.com": ["10.1.2.3"]}[host])
    style_routes._HITS.clear()
    return TestClient(app)


def test_account_power_404_when_switch_off(client, monkeypatch):
    acc, tok = make_account("aus@example.com")
    monkeypatch.delenv(power.ENV_ON)
    h = {"X-Wallet-Token": tok}
    assert client.get("/api/account/power", headers=h).status_code == 404
    assert client.post("/api/account/power", headers=h, json={"gateway_key": "x"}).status_code == 404
    assert account_power.load(acc) is None   # nichts geschrieben


@pytest.mark.parametrize("url", ["https://127.0.0.1", "https://169.254.169.254/latest", "https://10.0.0.5",
                                 "https://[::1]", "https://intern.example.com", "https://gw.example.com:8443",
                                 "https://100.64.1.1", "https://[fd00::1]"])
def test_account_power_rejects_internal(client, url):
    _, tok = make_account(f"ssrf{abs(hash(url))}@example.com")
    r = client.post("/api/account/power", headers={"X-Wallet-Token": tok}, json={"gateway_url": url})
    assert r.status_code == 422


def test_account_power_requires_login(client):
    assert client.get("/api/account/power").status_code == 401
    assert client.post("/api/account/power", json={}).status_code == 401


def test_account_power_roundtrip_key_never_returned(client):
    acc, tok = make_account("power@example.com")
    h = {"X-Wallet-Token": tok}
    r = client.get("/api/account/power", headers=h)
    assert r.status_code == 200 and r.json()["key_set"] is False and r.json()["gateway_url"] == ""
    assert r.headers["cache-control"] == "no-store"
    assert client.post("/api/account/power", headers=h, json={"gateway_url": "http://gw.example.com"}).status_code == 422
    assert client.post("/api/account/power", headers=h,
                       json={"gateway_url": "https://u:p@gw.example.com"}).status_code == 422
    assert client.post("/api/account/power", headers=h, json={"private_mode": "ja"}).status_code == 422
    r = client.post("/api/account/power", headers=h,
                    json={"gateway_url": "https://gw.example.com/", "gateway_key": "geheim", "private_mode": True})
    assert r.status_code == 200
    body = r.json()
    assert body["gateway_url"] == "https://gw.example.com" and body["key_set"] is True and body["private_mode"]
    assert "geheim" not in r.text and "gateway_key" not in body
    assert account_power.load(acc)["gateway_key"] == "geheim"
    r = client.post("/api/account/power", headers=h, json={"private_mode": False})   # Key bleibt
    assert r.json()["key_set"] is True and r.json()["private_mode"] is False
    r = client.post("/api/account/power", headers=h, json={"gateway_key": ""})
    assert r.json()["key_set"] is False
    assert r.json()["cost_usd_per_h"] is None
    r = client.post("/api/account/power", headers=h, json={"cost_usd_per_h": 0})
    assert r.json()["cost_usd_per_h"] == 0.0 and account_power.load(acc)["cost_usd_per_h"] == 0.0
    assert client.post("/api/account/power", headers=h, json={"cost_usd_per_h": -1}).status_code == 422
    assert client.post("/api/account/power", headers=h, json={"cost_usd_per_h": True}).status_code == 422
    r = client.post("/api/account/power", headers=h, json={"cost_usd_per_h": None})
    assert r.json()["cost_usd_per_h"] is None


# ----- Echter Server (nur auf Wunsch): VOICEHOOK_POWER_LLM_TESTS=1 + VOICEHOOK_POWER_LLM_URL --------
@pytest.mark.skipif(not __import__("os").environ.get("VOICEHOOK_POWER_LLM_TESTS"), reason="echter Power-LLM-Server")
async def test_real_power_llm_switch_and_fallback(monkeypatch):
    import os

    monkeypatch.setenv(power.ENV_COST, "0")
    from livekit.agents import function_tool

    assert os.environ["VOICEHOOK_POWER_LLM_URL"]
    applied, said = [], []
    sw = power.PowerSwitch(settings=lambda: _aw(power.env_settings()),
                           build=lambda s: power.build_models(s, fallback_llm=_fake_llm("RUECKFALL"),
                                                              fallback_stt=None, fallback_tts=None, vad=None),
                           apply=applied.append, say=said.append, publish=lambda b: None)
    await sw.request("power")
    assert said == [power.ANNOUNCE] and set(applied[0]) == {"llm"}
    fb = applied[0]["llm"]

    @function_tool
    async def zeige_karte(titel: str) -> str:
        """Zeigt eine Karte mit Titel auf der Seite."""
        return "ok"

    text, _, usage = await _collect(fb.chat(chat_ctx=_ctx()))
    assert text and text != "RUECKFALL" and usage is not None
    from livekit.agents import llm

    c = llm.ChatContext()
    c.add_message(role="user", content="Zeig mir bitte eine Karte mit dem Titel Einkauf.")
    _, tools, _ = await _collect(fb.chat(chat_ctx=c, tools=[zeige_karte]))
    assert tools and tools[0].name == "zeige_karte"
    await power.close_models({"llm": fb})


async def _aw(v):
    return v


async def test_live_swap_in_running_session(gw):
    """Gegen echtes livekit-agents 1.8.3: laufende Session, Agent.update_options tauscht das Denken für
    den nächsten Turn; Fehler des Power-LLM -> Rückfall im selben Turn; live stellt das Original zurück."""
    from livekit.agents import Agent, llm

    from agent.llmguard import KeepAliveSession
    from agent.power_llm import PowerLLM

    s = KeepAliveSession(llm=_fake_llm("Gemini."))
    agent = Agent(instructions="x")
    await s.start(agent)

    async def turn() -> str:
        await asyncio.wait_for(s.run(user_input="frage"), 5)
        return [m.text_content for m in s.history.messages() if m.role == "assistant"][-1]

    assert await turn() == "Gemini."
    swap = power.ModelSwap(agent, s, close_delay=0)
    fb = llm.FallbackAdapter([PowerLLM(url=gw.url), _fake_llm("Rückfall.")], attempt_timeout=2, max_retry_per_llm=0)
    swap({"llm": fb})
    assert await turn() == "Hallo."
    gw.mode["chat"] = "500"
    assert await turn() == "Rückfall."
    swap(None)
    assert await turn() == "Gemini."
    await asyncio.sleep(0.05)
    assert fb._llm_instances[0]._http is None or fb._llm_instances[0]._http.closed   # aufgeräumt
    await s.aclose()


# ----- Review PR 819 -----------------------------------------------------------------------------
class SlowGpu(FakeGpu):
    def __init__(self):
        super().__init__([{"state": "startet", "progress": 0.1, "eta_s": 300}])


async def test_live_cancels_running_start_without_announcement():
    gpu = SlowGpu()
    r = Rec(provider=gpu)
    r.sw._gpu_poll = 0.01
    t = asyncio.create_task(r.sw.request("power"))
    await asyncio.sleep(0.05)
    assert r.states[-1]["power"]["state"] == "startet"
    await asyncio.wait_for(r.sw.request("live"), 1)   # wartet nicht auf die GPU
    await asyncio.wait_for(t, 1)
    assert r.said == [] and r.applied == []
    assert r.states[-1]["mode"] == "live" and r.states[-1]["power"]["state"] == "aus" and gpu.stopped == 1


async def test_cancel_after_apply_rolls_back():
    r = Rec()
    gate = asyncio.Event()

    async def slow_emit(body):
        r.states.append(body)
        if body["power"]["state"] == "bereit":
            await gate.wait()

    r.sw._publish = slow_emit
    t = asyncio.create_task(r.sw.request("power"))
    await asyncio.sleep(0.05)
    assert r.applied and r.applied[0] is not None   # schon getauscht, Ansage noch nicht
    await asyncio.wait_for(r.sw.request("live"), 1)
    await t
    assert r.said == [] and r.applied[-1] is None and r.sw.st.mode == "live"


async def test_concurrent_power_requests_announce_once():
    r = Rec()
    await asyncio.gather(r.sw.request("power"), r.sw.request("power"), r.sw.request("power"))
    await r.sw.request("power")
    assert r.said == [power.ANNOUNCE] and len(r.applied) == 1


async def test_no_hourly_rate_rejected():
    r = Rec(settings=power.Settings(llm_url="https://gw.example.com"))
    await r.sw.request("power")
    assert r.states[-1]["power"]["reason"] == "kein_stundensatz" and r.applied == []


async def test_blocked_account_address_rejected():
    async def blocked(url):
        return "adresse_gesperrt"

    r = Rec(settings=power.Settings(gateway_url="https://x.example.com", gateway_guard=True, cost_usd_per_h=0),
            url_check=blocked)
    await r.sw.request("power")
    assert r.states[-1]["power"]["reason"] == "adresse_gesperrt" and r.health_calls == []


async def test_private_runtime_failure_no_cloud_until_live():
    r = Rec(settings=power.Settings(gateway_url="https://g.eu", llm_url="https://g.eu", private_mode=True,
                                    cost_usd_per_h=0))
    import os
    os.environ[power.ENV_PRIVATE_HOSTS] = "g.eu"
    try:
        await r.sw.request("power")
    finally:
        del os.environ[power.ENV_PRIVATE_HOSTS]
    assert r.states[-1]["power"]["state"] == "bereit" and r.states[-1]["private"] is True
    r.sw.runtime_failure("stt")
    await asyncio.sleep(0.01)
    last = r.states[-1]
    assert last["mode"] == "power" and last["power"]["state"] == "fehler" and last["power"]["reason"] == "stt_ausgefallen"
    assert r.applied == [{"llm": "L", "stt": "S", "tts": "T"}]   # nichts still auf Cloud zurückgestellt
    await r.sw.request("live")   # Zustimmung der Seite
    assert r.applied[-1] is None and r.states[-1]["mode"] == "live"


async def test_private_build_has_no_cloud_fallback():
    from livekit.agents import llm, stt

    from agent.power_llm import PowerLLM

    errs = []
    s = power.Settings(gateway_url="https://g.eu", llm_url="https://g.eu", private_mode=True, gateway_guard=True,
                       llm_guard=True, cost_usd_per_h=0)
    m = power.build_models(s, fallback_llm=None, fallback_stt=None, fallback_tts=None,
                           vad=types.SimpleNamespace(), on_error=errs.append)
    assert not isinstance(m["llm"], llm.FallbackAdapter) and m["llm"].guard
    assert isinstance(m["stt"], stt.StreamAdapter) and not isinstance(m["stt"], stt.FallbackAdapter)
    inner = getattr(m["tts"], "_wrapped_tts", m["tts"])
    assert inner.provider == "selfhost" and inner.follow_redirects is False
    m["llm"].emit("error", types.SimpleNamespace(recoverable=False))
    assert errs == ["llm"]
    assert isinstance(PowerLLM(url="https://x"), llm.LLM)


async def test_keepalive_ignores_power_stt_tts_errors_only_when_private():
    from agent.llmguard import KeepAliveSession

    s = KeepAliveSession()
    s.power_private_active = True
    s._on_error(types.SimpleNamespace(type="stt_error", recoverable=False, error=None))
    s._on_error(types.SimpleNamespace(type="tts_error", recoverable=False, error=None))
    assert s._stt_error_counts == 0 and s._tts_error_counts == 0
    s.power_private_active = False
    s._on_error(types.SimpleNamespace(type="stt_error", recoverable=False, error=None))
    assert s._stt_error_counts == 1


@pytest.mark.parametrize("url,ok", [
    ("https://127.0.0.1", False), ("https://169.254.169.254", False), ("https://10.0.0.5", False),
    ("https://[::1]", False), ("https://100.64.0.1", False), ("https://[fd00::1]", False),
    ("https://224.0.0.1", False), ("https://[::ffff:127.0.0.1]", False), ("http://93.184.216.34", False),
    ("https://93.184.216.34:8443", False), ("https://u:p@93.184.216.34", False),
    ("https://93.184.216.34", True), ("https://93.184.216.34:443/v1", True)])
def test_ssrf_static(url, ok):
    from agent import power_net

    assert (power_net.check_static(url) is None) is ok


def test_ssrf_resolved_private_host_and_box_ip(monkeypatch):
    from agent import power_net

    monkeypatch.setitem(power_net.resolver, "fn", lambda h: {"evil.example.com": ["93.184.216.34", "10.0.0.1"],
                                                             "good.example.com": ["93.184.216.34"]}[h])
    assert power_net.check_resolved("https://evil.example.com") == "adresse_gesperrt"
    assert power_net.check_resolved("https://good.example.com") is None
    monkeypatch.setenv(power_net.ENV_BOX_IPS, "93.184.216.34")
    assert power_net.check_resolved("https://good.example.com") == "adresse_gesperrt"

    def boom(_h):
        raise OSError("nx")

    monkeypatch.setitem(power_net.resolver, "fn", boom)
    assert power_net.check_resolved("https://good.example.com") == "nicht_aufloesbar"


async def test_guarded_session_refuses_loopback_at_connect(gw):
    """DNS-Rebinding: der Resolver prüft die Adresse, mit der aiohttp tatsächlich verbindet."""
    port = gw.url.rsplit(":", 1)[1]
    assert await power.check_health(f"http://localhost:{port}")
    assert not await power.check_health(f"http://localhost:{port}", guard=True)


@pytest.fixture
async def odd():
    async def redirect(_req):
        raise web.HTTPFound("http://127.0.0.1:9/")

    async def idle(req):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(req)
        await resp.write(f"data: {json.dumps({'choices': [{'delta': {'content': 'Hal'}}]})}\n\n".encode())
        for _ in range(40):   # Keep-Alive-Kommentare, aber kein Token mehr
            await resp.write(b": ping\n\n")
            await asyncio.sleep(0.05)
        return resp

    app = web.Application()
    app.router.add_get("/health", redirect)
    app.router.add_post("/r/v1/chat/completions", redirect)
    app.router.add_post("/v1/chat/completions", idle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    await runner.cleanup()


async def test_no_redirects_followed(odd):
    from livekit.agents import APIError
    from livekit.agents.types import APIConnectOptions

    from agent.power_llm import PowerLLM

    assert not await power.check_health(odd)
    p = PowerLLM(url=f"{odd}/r")
    with pytest.raises(APIError):
        await _collect(p.chat(chat_ctx=_ctx(), conn_options=APIConnectOptions(max_retry=0)))
    await p.aclose()


async def test_idle_without_token_aborts(odd):
    from livekit.agents import APIError
    from livekit.agents.types import APIConnectOptions

    from agent.power_llm import PowerLLM

    p = PowerLLM(url=odd, idle_s=0.3)
    t0 = asyncio.get_running_loop().time()
    with pytest.raises(APIError):
        await _collect(p.chat(chat_ctx=_ctx(), conn_options=APIConnectOptions(max_retry=0)))
    assert asyncio.get_running_loop().time() - t0 < 1.5
    await p.aclose()


async def test_private_blocks_side_models():
    """Private Mode: v5-Graph-Pflege, Zusammenfassung, Bild-Abschrift rufen keine Cloud auf."""
    from agent import cardctx, history

    calls = []

    async def summarize(prompt):
        calls.append("sum")
        return "x"

    hk = history.HistoryKeeper(1, summarize)
    power.set_private(True)
    try:
        hk.close_pending = True
        hk.end([])
        assert hk.task is None

        async def tr(*a, **k):
            calls.append("card")
            return "t"

        ctxs = types.SimpleNamespace(has_context=lambda c: False, claim=lambda c: calls.append("claim") or True)
        assert await cardctx.transcribe_card("r", "c1", ctxs, tr) is False
        from agent.v5graph import Maintainer, RoomGraph

        async def ask(*a):
            calls.append("graph")
            return {}

        m = Maintainer(RoomGraph(), ask)
        m.note("Nutzer", "hallo")
        await m.tick()
    finally:
        power.set_private(False)
    assert calls == []


def test_merge_system_spaetere_systemzeilen_bleiben_hinten():
    # Prefix-Cache: der wechselnde Live-Update-Hinweis darf nicht vor den Verlauf wandern
    msgs = [{"role": "system", "content": "KOPF"}, {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"}, {"role": "system", "content": "HINWEIS"}]
    out = merge_system(msgs)
    assert out[0] == {"role": "system", "content": "KOPF"}
    assert out[-1] == {"role": "user", "content": "[System] HINWEIS"}
    assert [m["role"] for m in out] == ["system", "user", "assistant", "user"]


def test_split_clauses_schneidet_am_komma_ab_vier_woertern():
    parts = [c[0] for c in power.split_clauses(
        "Ja, das Wetter in Berlin wird morgen sonnig, bei bis zu zehn Grad. Laut wetter.de bleibt es trocken.")]
    assert parts[0] == "Ja, das Wetter in Berlin wird morgen sonnig,"
    assert parts[1] == "bei bis zu zehn Grad."
    assert parts[-1].endswith("trocken.")
    long = " ".join(["wort"] * 30)
    assert all(len(p.split()) <= power.CLAUSE_MAX_WORDS + 1 for p in (c[0] for c in power.split_clauses(long)))


def test_interim_adapter_meldet_zwischenstaende():
    from agent.power_stt import GatewaySTT, InterimAdapter

    class V:
        def stream(self):
            raise AssertionError("nicht im Test")

    a = InterimAdapter(stt=GatewaySTT(url="https://gw.example", key="k"), vad=V())
    assert a.capabilities.streaming is True and a.capabilities.interim_results is True


def test_pause_laenger_mit_eigener_spracherkennung(monkeypatch):
    from agent import deltastream

    monkeypatch.delenv("VOICEHOOK_POWER_MIN_SILENCE_S", raising=False)
    power.set_gateway_stt(True)
    try:
        assert deltastream.min_silence_s() == 0.8
    finally:
        power.set_gateway_stt(False)
    assert deltastream.min_silence_s() != 0.8 or power.DEFAULT_MIN_SILENCE_S == 0.8


def test_paket_mit_thinking_und_stimme():
    import json as _j

    pk = power.parse_packet(_j.dumps({"mode": "power", "thinking": True, "voice": "serena", "wait": False,
                                      "x": 1}).encode())
    assert pk == {"mode": "power", "thinking": True, "voice": "serena", "wait": False}
    assert power.parse_packet(_j.dumps({"voice": "de-DE-Chirp3-HD-Leda"}).encode()) == {}
    assert power.parse_packet(b"kaputt") == {}


def test_zustand_zeigt_echte_stimme_ohne_google(monkeypatch):
    monkeypatch.setitem(power.OPTS, "voice", "serena")
    monkeypatch.setitem(power.OPTS, "thinking", True)
    p = power.PowerState().payload()["power"]
    assert p["voice"] == "serena" and p["voice_label"] == "Serena · eigene GPU" and p["thinking"] is True
    assert "Google" not in p["voice_label"]


def test_thinking_im_llm_body(monkeypatch):
    from agent import power_llm

    monkeypatch.setitem(power.OPTS, "thinking", True)
    assert power_llm._thinking() is True
