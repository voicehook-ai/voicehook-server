"""Eigene geklonte Stimme im Power-Modus (Karte XXXXXXXX, Inhabers Hörurteil 10.11. 14:10). Nur Fakes:
kein RunPod, keine echte Referenz. Prüft Schalter je Konto, API, Auswahl, Upload beim Kartenstart."""
from __future__ import annotations

import json

import pytest

from agent import own_voice, power, power_gpu, selfhost_tts

from .test_power_gpu import _ready, gpu  # noqa: F401  (Fixture)


def _put(root, acc, vid="inhaber"):
    d = root / acc
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{vid}.wav").write_bytes(b"RIFF....WAVEfake")
    (d / f"{vid}.txt").write_text("Hallo, das ist meine Stimme.", encoding="utf-8")


@pytest.fixture
def refs(tmp_path, monkeypatch):
    _put(tmp_path, "acc_gpu")
    (tmp_path / "acc_gpu" / "ohne_text.wav").write_bytes(b"RIFF")          # ohne Transkript: zählt nicht
    monkeypatch.setenv(own_voice.ENV_DIR, str(tmp_path))
    monkeypatch.setenv(own_voice.ENV_ACCOUNTS, "acc_gpu")
    return tmp_path


def test_nur_vollstaendige_referenz_zaehlt(refs):
    assert own_voice.ids("acc_gpu") == ["inhaber"]


def test_stimme_gehoert_genau_einem_konto_auch_mit_stern(refs, monkeypatch):
    """Timo-Review #914 (Blocker): mit "*" durfte jedes Konto "inhaber" wählen. Jetzt nie."""
    monkeypatch.setenv(own_voice.ENV_ACCOUNTS, "*")
    assert own_voice.for_account("acc_b") == [] and not own_voice.is_own("inhaber", "acc_b")
    assert own_voice.ref_payload("inhaber", "acc_b") is None
    assert own_voice.is_own("inhaber", "acc_gpu") and own_voice.known("inhaber")
    assert own_voice.ids("../acc_gpu") == [] and own_voice.ids(".") == []      # kein Pfad-Trick


@pytest.mark.parametrize("raw,acc,ok", [("", "acc_gpu", False), ("acc_gpu", "acc_gpu", True),
                                         ("acc_gpu", "acc_x", False), ("*", "acc_x", True),
                                         ("a, acc_gpu ,b", "acc_gpu", True), ("*", None, False)])
def test_schalter_je_konto(monkeypatch, raw, acc, ok):
    monkeypatch.setenv(own_voice.ENV_ACCOUNTS, raw)
    assert own_voice.allowed(acc) is ok


def test_anderes_konto_sieht_nichts(refs):
    assert own_voice.for_account("acc_gpu") == [{"id": "inhaber", "label": "Inhaber", "gender": "m"}]
    assert own_voice.for_account("acc_x") == []


def test_tts_kennt_die_stimme_als_sprecher(refs):
    full = selfhost_tts.full_name(selfhost_tts.short_name("inhaber"), "de-DE")
    v = selfhost_tts.voice_of_full(full)
    assert v is not None and v.model_voice == "inhaber"
    assert selfhost_tts.voice_of_full("de-DE" + selfhost_tts.FULL_TAG + "fremd") is None


def test_power_paket_und_auswahl(refs, monkeypatch):
    assert power.parse_packet(json.dumps({"voice": "inhaber"}).encode()) == {"voice": "inhaber"}
    assert power.parse_packet(json.dumps({"voice": "fremd"}).encode()) == {}
    monkeypatch.setitem(power.OPTS, "voice", "inhaber")
    assert power.tts_voice() == "inhaber"


def test_ohne_referenz_keine_stimme(monkeypatch):
    monkeypatch.delenv(own_voice.ENV_DIR, raising=False)
    assert power.parse_packet(json.dumps({"voice": "inhaber"}).encode()) == {}
    assert own_voice.ref_payload("inhaber", "acc_gpu") is None


async def test_upload_beim_kartenstart_nur_fuer_das_konto(gpu, refs):  # noqa: F811
    p, http, clock = gpu
    await _ready(p, http, clock, acc="acc_gpu")
    ups = [c for c in http.calls if c[0] == "POST" and "/v1/voices/" in c[1]]
    assert len(ups) == 1 and ups[0][1].endswith("/v1/voices/inhaber")
    assert ups[0][3]["ref_text"] == "Hallo, das ist meine Stimme."
    assert ups[0][3]["ref_audio"].startswith("data:audio/wav;base64,")
    assert ups[0][2]["Authorization"].startswith("Bearer ")
    assert power_gpu.current("acc_gpu") is not None
    assert p.status()["state"] == power_gpu.READY
    voice_pod = next(b for b in http.pods.values() if "-voice-" in b["name"])
    assert voice_pod["env"]["V5_OWN_VOICE"] == "1"   # Base-Modell auf der Sprachkarte


async def test_kein_upload_fuer_fremdes_konto(gpu, refs, monkeypatch):  # noqa: F811
    monkeypatch.setenv(own_voice.ENV_ACCOUNTS, "acc_anderes")
    p, http, clock = gpu
    await _ready(p, http, clock, acc="acc_gpu")
    assert not [c for c in http.calls if "/v1/voices/" in c[1]]
    voice_pod = next(b for b in http.pods.values() if "-voice-" in b["name"])
    assert "V5_OWN_VOICE" not in voice_pod["env"]


def test_konto_api_own_liste_und_wahl(refs, monkeypatch):
    from fastapi.testclient import TestClient

    from agent import style_routes
    from agent.server import app

    from .billing_helpers import make_account

    monkeypatch.setenv(power.ENV_ON, "1")
    style_routes._HITS.clear()
    client = TestClient(app)
    acc, tok = make_account("olli-stimme@example.com")
    _acc2, tok2 = make_account("fremd-stimme@example.com")
    _put(refs, acc)
    monkeypatch.setenv(own_voice.ENV_ACCOUNTS, "*")             # Funktion für alle, Stimme nur für acc
    h, h2 = {"X-Wallet-Token": tok}, {"X-Wallet-Token": tok2}
    assert client.get("/api/account/power/voices", headers=h).json()["own"] == [
        {"id": "inhaber", "label": "Inhaber", "gender": "m"}]
    assert client.get("/api/account/power/voices", headers=h2).json()["own"] == []
    assert client.post("/api/account/power/prefs", headers=h2, json={"voice": "inhaber"}).status_code == 422
    assert client.post("/api/account/power/prefs", headers=h, json={"voice": "inhaber"}).status_code == 200
    assert client.get("/api/account/power/prefs", headers=h).json()["voice"] == "inhaber"
    monkeypatch.setenv(own_voice.ENV_ACCOUNTS, "")            # Schalter aus: sichtbar zurück auf Standard
    assert client.get("/api/account/power/prefs", headers=h).json()["voice"] == "aiden"


async def test_gateway_neustart_laedt_referenz_neu(gpu, refs):  # noqa: F811
    """Timo-Review #914: nach einem Gateway-Neustart ist die RAM-Referenz weg; die Box merkt das an
    GET /v1/voices und lädt neu hoch. Review #914: altes Gateway (404) -> nie bei jedem Tick neu."""
    p, http, clock = gpu
    await _ready(p, http, clock, acc="acc_gpu")
    ups = lambda: len([c for c in http.calls if c[0] == "POST" and "/v1/voices/" in c[1]])  # noqa: E731
    n = ups()
    for _ in range(3):
        clock.t += 30
        await p.tick()                               # Fake kennt /v1/voices nicht (404): kein Upload, gemeldet
    assert ups() == n
    assert p.status()["parts"]["own_voices"] == "gateway 404"
    orig = http.request
    have: list[str] = []

    async def gw(method, url, **kw):
        if method == "GET" and url.endswith("/v1/voices"):
            return 200, {"voices": list(have)}
        return await orig(method, url, **kw)

    http.request = gw
    clock.t += 30
    await p.tick()                                   # neues Gateway nach Neustart ohne Stimme: neu hochladen
    assert ups() == n + 1
    have.append("inhaber")
    clock.t += 30
    await p.tick()                                   # Gateway hat sie: kein weiterer Upload
    assert ups() == n + 1


def test_menue_nimmt_geklonte_stimme_nie_an(refs, monkeypatch):
    """Review #914: deltavoice.parse kennt kein Konto. Darum nie eine geklonte Stimme über das Menü,
    auch nicht bei laufendem Qwen; nur die Power-Wahl (Worker prüft own_voice.is_own)."""
    from agent import deltavoice

    monkeypatch.setattr(selfhost_tts, "available", lambda v: v is not None)
    assert deltavoice.parse(selfhost_tts.short_name("inhaber")) is None
    assert deltavoice.parse(selfhost_tts.short_name("aiden")) == selfhost_tts.short_name("aiden")   # Positivkontrolle
