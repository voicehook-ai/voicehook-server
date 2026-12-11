"""Eigene Stimme (experimentell), apps/agent/selfhost_tts.py + normalize_de.py.

Standard aus: ohne VOICEHOOK_SELFHOST_TTS_URL/_KEY keine Stimmen, keine Wirkung. Mit Env:
Auswahl, Namen, Sprache des Calls, Google-Rückfall gleichen Geschlechts, Health-Gate, und
gegen einen lokalen Fake-Sprachserver (aiohttp, Port 0, kein Netz, keine Kosten): Selfhost
spricht; Fehler/Timeout/kalter Server -> derselbe Satz kommt von Google. Jeder Test hat eine
Positivkontrolle.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp import web
from fastapi.testclient import TestClient
from livekit.agents import tts as lk_tts
from livekit.agents import utils

from agent import deltavoice, selfhost_tts, voice
from agent import lang as call_lang
from agent.normalize_de import normalize
from agent.server import app

URL_ENV, KEY_ENV = selfhost_tts.ENV_URL, selfhost_tts.ENV_KEY
KEY = "test-key-not-secret"
SH_PCM = b"\x11\x11" * 2400      # 0,1 s "Selfhost"-Audio
G_PCM = b"\x22\x22" * 2400       # 0,1 s "Google"-Audio


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.delenv(URL_ENV, raising=False)
    monkeypatch.delenv(KEY_ENV, raising=False)
    monkeypatch.delenv("VOICEHOOK_TTS_VOICE", raising=False)
    deltavoice.set_chosen(None)
    call_lang.set_current("de")
    yield
    deltavoice.set_chosen(None)
    call_lang.set_current("de")


def _on(monkeypatch, url: str = "http://127.0.0.1:9") -> None:
    monkeypatch.setenv(URL_ENV, url)
    monkeypatch.setenv(KEY_ENV, KEY)


# ----- Standard aus ---------------------------------------------------------------------------
def test_ohne_env_keine_stimmen_keine_wirkung(monkeypatch):
    assert not selfhost_tts.enabled()
    assert selfhost_tts.choices() == []
    assert deltavoice.parse("self-serena") is None
    assert TestClient(app).get("/api/voice/experimental").json() == {"voices": []}
    g = voice.build_tts()
    assert voice.session_tts(g) is g                       # Google unverändert
    # nur URL oder nur Key reicht nicht
    monkeypatch.setenv(URL_ENV, "http://x")
    assert not selfhost_tts.enabled() and deltavoice.parse("self-serena") is None
    # Positivkontrolle: beides gesetzt -> an
    monkeypatch.setenv(KEY_ENV, KEY)
    assert selfhost_tts.enabled() and deltavoice.parse("Self-Serena") == "self-serena"
    assert len(TestClient(app).get("/api/voice/experimental").json()["voices"]) == 9


def test_preishinweis_nur_mit_env(monkeypatch):
    _on(monkeypatch)
    c = TestClient(app)
    assert "price_hint" not in c.get("/api/voice/experimental").json()      # Standard: kein Hinweis
    for bad in ("", "abc", "0", "-1"):
        monkeypatch.setenv(selfhost_tts.ENV_PRICE_HINT, bad)
        assert "price_hint" not in c.get("/api/voice/experimental").json(), bad
    monkeypatch.setenv(selfhost_tts.ENV_PRICE_HINT, "0,7")                   # Komma geht auch
    assert c.get("/api/voice/experimental").json()["price_hint"] == 0.7
    monkeypatch.setenv(selfhost_tts.ENV_PRICE_HINT, "0.7")
    j = c.get("/api/voice/experimental").json()
    assert j["price_hint"] == 0.7 and len(j["voices"]) == 9
    monkeypatch.delenv(KEY_ENV)                                              # Stimmen aus -> kein Preis
    assert c.get("/api/voice/experimental").json() == {"voices": []}


def test_chirp_wahl_bleibt_wie_bisher(monkeypatch):
    _on(monkeypatch)
    assert deltavoice.parse("leda") == "Leda"
    assert deltavoice.parse("self-bogus") is None and deltavoice.parse("serena") is None
    assert deltavoice.choices()[0] == "Charon" and not any(c.startswith("self-") for c in deltavoice.choices())


# ----- Stimmenliste, Namen, Sprache ---------------------------------------------------------------
def test_stimmen_und_geschlecht(monkeypatch):
    _on(monkeypatch)
    by = {c["voice"]: c for c in selfhost_tts.choices()}
    assert [k for k, c in by.items() if c["gender"] == "f"] == [
        "self-serena", "self-vivian", "self-ono_anna", "self-sohee"]
    assert [k for k, c in by.items() if c["gender"] == "m"] == [
        "self-uncle_fu", "self-ryan", "self-aiden", "self-eric", "self-dylan"]
    assert by["self-ono_anna"]["label"] == "Ono Anna"
    # kundensichtbar keine Anbieter-/Modellnamen
    blob = repr(selfhost_tts.choices()).lower()
    assert "qwen" not in blob and "runpod" not in blob


def test_namen_und_session_stimme_in_call_sprache(monkeypatch):
    _on(monkeypatch)
    assert selfhost_tts.full_name("self-serena", "de-DE") == "de-DE-Selfhost-serena"
    assert deltavoice.short_of("de-DE-Selfhost-serena") == "self-serena"
    assert deltavoice.full_for("self-ryan", "en-US") == "en-US-Selfhost-ryan"
    assert deltavoice.full_for("Leda", "de-DE") == "de-DE-Chirp3-HD-Leda"      # Positivkontrolle
    deltavoice.set_chosen("self-serena")
    assert voice.session_voice() == "de-DE-Selfhost-serena"
    call_lang.set_current("en")
    assert voice.session_voice() == "en-US-Selfhost-serena"


def test_google_baut_nie_mit_selfhost_namen(monkeypatch):
    """Google kennt "Selfhost" nicht (400): build_tts nimmt Chirp gleichen Geschlechts."""
    _on(monkeypatch)
    t = voice.build_tts(voice="de-DE-Selfhost-serena")
    assert t._opts.voice.name == "de-DE-Chirp3-HD-Kore"
    assert voice.build_tts(voice="de-DE-Selfhost-ryan")._opts.voice.name == "de-DE-Chirp3-HD-Charon"
    assert voice.build_tts(voice="de-DE-Chirp3-HD-Leda")._opts.voice.name == "de-DE-Chirp3-HD-Leda"


# ----- Normalisierung --------------------------------------------------------------------------
@pytest.mark.parametrize("src,want", [
    ("am 29. Oktober", "am neunundzwanzigsten Oktober"),
    ("Donnerstag, der 29. Oktober", "Donnerstag, der neunundzwanzigste Oktober"),
    ("um 14 Uhr", "um vierzehn Uhr"),
    ("um 9:30 Uhr", "um neun Uhr dreißig"),
    ("Budget 1.250 Euro", "Budget eintausendzweihundertfünfzig Euro"),
    ("Kosten 12,50 €", "Kosten zwölf Euro fünfzig"),
    ("am 3.11.2026", "am dritten November zweitausendsechsundzwanzig"),
    ("Quote 3,5 %", "Quote drei Komma fünf Prozent"),
    ("der 2. Versuch", "der zweite Versuch"),
    ("12 von 14 grün", "zwölf von vierzehn grün"),
    ("Es gibt 3. Nicht mehr.", "Es gibt drei. Nicht mehr."),
    ("Ohne Zahl, bleibt  gleich.", "Ohne Zahl, bleibt gleich."),
])
def test_normalisierung(src, want):
    assert normalize(src) == want


# ----- Fake-Sprachserver + Fake-Google ---------------------------------------------------------
class FakeGoogle(lk_tts.TTS):
    """Google-Ersatz: liefert G_PCM, merkt sich Texte und update_options."""

    def __init__(self) -> None:
        super().__init__(capabilities=lk_tts.TTSCapabilities(streaming=False), sample_rate=24000,
                         num_channels=1)
        self.texts: list[str] = []
        self.opts: list[dict] = []

    def update_options(self, **kw) -> None:  # noqa: ANN003
        self.opts.append(kw)

    def synthesize(self, text, *, conn_options=None):  # noqa: ANN001, ANN201
        self.texts.append(text)
        return _GStream(tts=self, input_text=text,
                        conn_options=conn_options or lk_tts.tts.DEFAULT_API_CONNECT_OPTIONS)


class _GStream(lk_tts.ChunkedStream):
    async def _run(self, output_emitter) -> None:  # noqa: ANN001
        output_emitter.initialize(request_id=utils.shortuuid(), sample_rate=24000, num_channels=1,
                                  mime_type="audio/pcm")
        output_emitter.push(G_PCM)
        output_emitter.flush()


class FakeServer:
    def __init__(self) -> None:
        self.health_status = 200
        self.mode = "ok"          # ok | 500 | slow | vllm
        self.speech: list[dict] = []
        self.auth: list[str] = []
        # vllm: der Server hält das Satzende fest, bis der Test es freigibt (keine Wanduhr-
        # Fenster, die unter CI-Last auf devbox reißen)
        self.satzende = asyncio.Event()

    async def health(self, req: web.Request) -> web.Response:
        return web.Response(status=self.health_status, text="")

    async def speak(self, req: web.Request) -> web.StreamResponse:
        self.auth.append(req.headers.get("Authorization", ""))
        self.speech.append(await req.json())
        if self.mode == "500":
            return web.Response(status=500, text="boom")
        if self.mode == "slow":
            await asyncio.sleep(2.0)
        r = web.StreamResponse(headers={"content-type": "audio/pcm"})
        if self.mode == "vllm":
            # wie vLLM-Omni v0.18: ohne "stream": true kommt alles erst am Satzende,
            # mit stream: erstes Stück sofort, Rest am Satzende
            body = self.speech[-1]
            if body.get("stream") is not True:
                await self.satzende.wait()
            await r.prepare(req)
            await r.write(SH_PCM[:2400])
            await self.satzende.wait()
            await r.write(SH_PCM[2400:])
            await r.write_eof()
            return r
        await r.prepare(req)
        await r.write(SH_PCM)
        await r.write_eof()
        return r


@pytest.fixture
async def server(monkeypatch):
    fs = FakeServer()
    a = web.Application()
    a.router.add_get("/health", fs.health)
    a.router.add_post("/v1/audio/speech", fs.speak)
    runner = web.AppRunner(a)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    _on(monkeypatch, f"http://127.0.0.1:{port}")
    yield fs
    await runner.cleanup()


async def _routed(voice_full: str = "de-DE-Selfhost-serena", fa: float = 0.5):
    g = FakeGoogle()
    r = selfhost_tts.wrap(g)
    assert r is not g
    r.update_options(voice_name=voice_full, language=voice_full[:5])
    sh = r._selfhost
    sh.first_audio_timeout = fa
    await sh.health.refresh()
    return r, g, sh


async def _say(t, text: str) -> bytes:
    frame = await t.synthesize(text).collect()
    return bytes(frame.data)


async def test_selfhost_spricht_normalisiert_deutsch(server):
    r, g, sh = await _routed()
    assert sh.health.ok
    audio = await _say(r, "Am 29. Oktober um 14 Uhr.")
    assert audio.startswith(SH_PCM[:100]) and not g.texts
    body = server.speech[-1]
    assert body["voice"] == "serena" and body["language"] == "German"
    assert body["input"] == "Am neunundzwanzigsten Oktober um vierzehn Uhr."
    assert body["response_format"] == "pcm" and body["stream_format"] == "audio"
    assert body["stream"] is True
    assert body["model"] == selfhost_tts.DEFAULT_MODEL
    assert server.auth[-1] == f"Bearer {KEY}"
    # Google im Hintergrund schon auf Rückfall gleichen Geschlechts gestellt
    assert g.opts[-1] == {"voice_name": "de-DE-Chirp3-HD-Kore", "language": "de-DE"}
    # Positivkontrolle: zurück auf Chirp -> Google pur, Selfhost-Server bekommt nichts mehr
    n = len(server.speech)
    r.update_options(voice_name="de-DE-Chirp3-HD-Leda", language="de-DE")
    assert (await _say(r, "Hallo")).startswith(G_PCM[:100]) and len(server.speech) == n
    assert g.opts[-1] == {"voice_name": "de-DE-Chirp3-HD-Leda", "language": "de-DE"}
    await r.aclose()


async def test_englisch_ohne_normalisierung(server):
    r, g, sh = await _routed("en-US-Selfhost-ryan")
    await _say(r, "At 3 pm.")
    assert server.speech[-1]["language"] == "English" and server.speech[-1]["input"] == "At 3 pm."
    await r.aclose()


async def test_fehler_faellt_auf_google(server):
    server.mode = "500"
    r, g, sh = await _routed()
    audio = await _say(r, "Ein Satz.")
    assert audio.startswith(G_PCM[:100]) and g.texts == ["Ein Satz."]
    assert sh.health.fails == 1                  # Probe desselben Satzes zählt nicht doppelt
    await sh.health._task                        # sofortiger Health-Check nach erstem Fehler
    assert sh.health.ok                          # Health gesund -> nächster Satz probiert wieder
    assert (await _say(r, "Zweiter.")).startswith(G_PCM[:100])
    assert server.speech[-1]["input"] == "Zweiter."   # wirklich wieder selbst probiert
    # zweiter Fehler in Folge: Gate bleibt HEALTH_TTL_DOWN_S zu, kein neuer Versuch
    assert not sh.health.ok and sh.health.fails == 2 and sh.health.fresh()
    assert sh.health._task.done()                # kein neuer Check angestoßen
    await asyncio.sleep(0.05)                    # Recovery-Probe des Adapters ausklingen lassen
    n = len(server.speech)
    assert (await _say(r, "Dritter.")).startswith(G_PCM[:100]) and len(server.speech) == n
    await r.aclose()


async def test_einzelner_ausreisser_haelt_nicht_auf_google(server):
    """Ein Timeout (langer Satz) schließt das Gate nicht für 10 s: ist Health gesund, spricht
    schon der nächste Satz wieder selbst, und Erfolg setzt die Fehlerserie zurück."""
    server.mode = "slow"
    r, g, sh = await _routed(fa=0.3)
    assert (await _say(r, "Langer Satz.")).startswith(G_PCM[:100])
    assert sh.health.fails == 1
    await sh.health._task
    server.mode = "ok"
    assert (await _say(r, "Nächster Satz.")).startswith(SH_PCM[:100])   # sofort wieder selbst
    assert sh.health.fails == 0 and g.texts == ["Langer Satz."]
    # Positivkontrolle: zwei Ausreißer in Folge -> Gate bleibt zu, Google ohne Versuch
    server.mode = "slow"
    await _say(r, "A.")
    await sh.health._task
    await _say(r, "B.")
    n = len(server.speech)
    assert sh.health.fails == 2 and not sh.health.ok
    assert (await _say(r, "C.")).startswith(G_PCM[:100]) and len(server.speech) == n
    await r.aclose()


async def test_stream_flag_bringt_erstes_audio_frueh(server, monkeypatch):
    """vLLM-Omni v0.18 streamt nur mit "stream": true; ohne kommt das Audio erst am Satzende
    und reißt den Erstes-Audio-Timeout (Rückfall auf Google). Prüft das Server-Verhalten, daher
    ohne Jitter-Vorpuffer (der hält das erste Stück bewusst zurück, test_selfhost_jitter.py)."""
    monkeypatch.setenv(selfhost_tts.ENV_PREBUFFER, "0")
    server.mode = "vllm"
    r, g, sh = await _routed(fa=3.0)
    s = sh.synthesize("Ein langer deutscher Satz.")
    first = None
    async for _ev in s:
        first = _ev
        break
    # erstes Audio kam, obwohl der Server das Satzende noch festhält: echtes Streaming
    assert first is not None and not server.satzende.is_set()
    await s.aclose()
    assert server.speech[-1]["stream"] is True and server.speech[-1]["stream_format"] == "audio"
    server.satzende.set()
    assert (await _say(r, "Ganzer Satz.")).startswith(SH_PCM[:100]) and not g.texts
    # Positivkontrolle: derselbe Client ohne stream-Flag -> erstes Byte erst am Satzende, das nie
    # kommt -> Erstes-Audio-Timeout -> Google
    server.satzende = asyncio.Event()
    orig = sh.payload
    sh.payload = lambda text: {k: v for k, v in orig(text).items() if k != "stream"}
    sh.health.fails = 1                          # kein Sofort-Retry, Gate bleibt danach zu
    assert (await _say(r, "Ohne Stream.")).startswith(G_PCM[:100])
    assert "stream" not in server.speech[-1] and g.texts == ["Ohne Stream."]
    await r.aclose()


async def test_timeout_erstes_audio_faellt_schnell_auf_google(server):
    server.mode = "slow"
    r, g, sh = await _routed(fa=0.3)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    audio = await _say(r, "Ein Satz.")
    assert audio.startswith(G_PCM[:100]) and g.texts == ["Ein Satz."]
    assert loop.time() - t0 < 1.5                # nicht die 2 s des hängenden Servers
    await r.aclose()


async def test_kalter_server_sofort_google_dann_umschalten(server):
    server.health_status = 503                   # Kaltstart: Proxy antwortet, Modell noch nicht
    r, g, sh = await _routed()
    assert not sh.health.ok
    assert (await _say(r, "Erster Satz.")).startswith(G_PCM[:100])
    assert server.speech == []                   # gar nicht erst versucht, keine Wartezeit
    server.health_status = 200                   # warm
    sh.health.checked_at = 0.0                   # Cache abgelaufen
    sh.health.healthy()                          # stößt Prüfung an, blockiert nicht
    await sh.health.refresh()
    assert sh.health.ok
    assert (await _say(r, "Zweiter Satz.")).startswith(SH_PCM[:100])
    await r.aclose()


async def test_server_nicht_erreichbar(monkeypatch):
    _on(monkeypatch, "http://127.0.0.1:9")       # Port 9: niemand hört zu
    r, g, sh = await _routed()
    assert not sh.health.ok
    assert (await _say(r, "Satz.")).startswith(G_PCM[:100])
    await r.aclose()


# ----- Wahl kommt beim Agenten an (worker._on_voice_packet -> deltavoice.apply_pick) ----------
@pytest.mark.parametrize("solo", [False, True])
async def test_wahl_kommt_in_session_tts_an(monkeypatch, solo):
    """delta.voice {voice: "self-serena"} -> parse -> apply_pick -> Deltas Session-TTS spricht
    die eigene Stimme (Normal und Solo); zurück auf Standard -> Google/Charon."""
    from agent.opvoice import OperatorVoices

    _on(monkeypatch)
    g = FakeGoogle()
    session_tts = voice.session_tts(g)
    assert session_tts is not g
    voices = OperatorVoices(tts_factory=lambda v: FakeGoogle(), warm=False, delta="de-DE-Chirp3-HD-Charon")
    voices.default_tts = session_tts
    short = deltavoice.parse("self-serena")
    cur = deltavoice.apply_pick(short, voices, session_tts, None, solo=solo)
    assert cur == "de-DE-Selfhost-serena"
    assert session_tts.selfhost_voice == "de-DE-Selfhost-serena"
    assert voices.delta == "de-DE-Selfhost-serena"
    assert g.opts[-1] == {"voice_name": "de-DE-Chirp3-HD-Kore", "language": "de-DE"}  # Rückfall bereit
    # Positivkontrolle: Standard ("") -> wieder Google/Charon, Selfhost aus
    cur = deltavoice.apply_pick(deltavoice.parse(""), voices, session_tts, cur, solo=solo)
    assert cur == "de-DE-Chirp3-HD-Charon" and session_tts.selfhost_voice is None
    assert g.opts[-1] == {"voice_name": "de-DE-Chirp3-HD-Charon", "language": "de-DE"}
    await session_tts.aclose()
