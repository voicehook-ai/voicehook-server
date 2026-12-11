"""Engine je Satz (Produktentscheidung 28.10.): Transkript zeigt, welche Engine wirklich spricht, und bei Ersatz
durch Google den Grund. Gegen den lokalen Fake-Sprachserver (kein Netz, keine Kosten)."""

from __future__ import annotations

from types import SimpleNamespace

from agent import selfhost_tts
from agent.tests.test_selfhost_tts import FakeGoogle, _reset, _say, server  # noqa: F401

FULL = "de-DE-Selfhost-ryan"


def _named(g, name: str):  # noqa: ANN001, ANN202
    g._opts = SimpleNamespace(voice=SimpleNamespace(name=name))
    return g


def test_reine_google_tts() -> None:
    g = _named(SimpleNamespace(), "de-DE-Chirp3-HD-Charon")
    assert selfhost_tts.engine_of(g) == {"engine": "google", "voice": "Charon"}
    assert selfhost_tts.engine_of(None) == {"engine": "google", "voice": ""}


async def test_qwen_spricht_dann_ersatz_mit_grund(server) -> None:  # noqa: ANN001, F811
    g = _named(FakeGoogle(), "de-DE-Chirp3-HD-Charon")
    r = selfhost_tts.wrap(g)
    r.update_options(voice_name=FULL, language="de-DE")
    await r._selfhost.health.refresh()
    await _say(r, "Hallo.")
    assert selfhost_tts.engine_of(r) == {"engine": "qwen", "voice": "Ryan"}
    server.mode = "500"   # Server-Fehler: Google spricht, mit Grund
    await _say(r, "Noch einer.")
    e = selfhost_tts.engine_of(r)
    assert e["engine"] == "google" and e["instead"] == "qwen" and e["reason"] == "error"
    await r.aclose()


async def test_vor_dem_ersten_satz_ersatz_mit_grund(server) -> None:  # noqa: ANN001, F811
    g = _named(FakeGoogle(), "de-DE-Chirp3-HD-Kore")
    r = selfhost_tts.wrap(g)
    r.update_options(voice_name="de-DE-Selfhost-serena", language="de-DE")
    e = selfhost_tts.engine_of(r)
    assert e["engine"] == "google" and e["voice"] == "Kore" and e["instead"] == "qwen" and e["reason"]
    # Positivkontrolle: zurück auf Google-Stimme -> kein Ersatz-Hinweis
    r.update_options(voice_name="de-DE-Chirp3-HD-Charon", language="de-DE")
    assert "instead" not in selfhost_tts.engine_of(r)
    await r.aclose()
