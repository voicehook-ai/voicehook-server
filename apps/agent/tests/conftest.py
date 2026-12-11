"""Shared pytest setup — fake API keys so factories construct in CI without real creds."""

from __future__ import annotations

import os

# Apply once at import-time (before any test module imports a livekit plugin).
os.environ.setdefault("DEEPGRAM_API_KEY", "test-deepgram-key-do-not-use")
os.environ.setdefault("GOOGLE_API_KEY", "test-google-key-do-not-use")
os.environ.setdefault("GOOGLE_APPLICATION_CREDENTIALS", "/dev/null")


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_live_budget(tmp_path, monkeypatch):
    """Kein Test liest/schreibt je das echte Budget-Ledger der Box."""
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("VOICEHOOK_LIVE_BUDGET_USD_MONTH", raising=False)
    # Die Alt-Tests rechnen mit 1 EUR Gratis pro Tag als Einheit; der Code-Default ist
    # seit 02.10. 0,30 EUR (eigene Tests in test_free_pot.py / test_freetier.py).
    monkeypatch.setenv("VH_FREE_EUR_PER_DAY", "1.0")
    monkeypatch.delenv("VH_FREE_POT_EUR_MONTH", raising=False)
    # Gründer-Bonus (billing/founder_bonus.py) ist im Code an, die Alt-Tests rechnen ohne ihn
    # (Guthaben = Aufladung, Vorwarnung 60 s). Eigene Tests: test_founder_bonus.py.
    monkeypatch.setenv("VOICEHOOK_FOUNDER_BONUS", "0")
    # Kein Test liest je einen echten Secret-Store (Deploy-Helfer, nicht Teil dieses Repos).
    monkeypatch.setenv("BOXENV_ORBCTL", "/bin/false")
    # Kundenlernen (kundenlernen.py) ist in jedem Test aus: kein Test sendet je an PostHog.
    monkeypatch.delenv("VOICEHOOK_POSTHOG_KEY", raising=False)


@pytest.fixture(autouse=True)
def _selfhost_loudness_off(monkeypatch):
    """Alt-Tests der eigenen Stimme vergleichen rohe PCM-Bytes; Lautheit prüft test_selfhost_loudness."""
    monkeypatch.setenv("VOICEHOOK_SELFHOST_TTS_LOUDNESS", "0")


@pytest.fixture(autouse=True)
def _join_wait_follows_test_value(monkeypatch):
    """Claude-Clients warten im join länger (agent_call.join_wait_claude_s, 200 s). Die Tests
    kommen von 127.0.0.1 (oft als claude.ai-Egress gesetzt) und verkürzen JOIN_WAIT_S: die
    Claude-Wartezeit folgt hier diesem Wert. test_mcp_join_stay.py prüft den echten Wert."""
    from agent import agent_call

    monkeypatch.setattr(agent_call, "join_wait_claude_s", lambda: agent_call.JOIN_WAIT_S)


@pytest.fixture(autouse=True)
def _call_lang_de():
    """Call-Sprache (lang.py) ist Prozess-Zustand: jeder Test startet auf Deutsch."""
    from agent import lang

    lang.set_current(lang.DEFAULT)
    yield
    lang.set_current(lang.DEFAULT)


@pytest.fixture(autouse=True)
def _v5_off():
    """v5-Verhalten (v5mode.py) ist Prozess-Zustand wie die Call-Sprache: jeder Test startet ohne."""
    from agent import v5mode

    v5mode.set_active(False)
    yield
    v5mode.set_active(False)


@pytest.fixture(autouse=True)
def _solo_off():
    """Ein-Agent-Modus (solo.py) ist Prozess-Zustand wie die Call-Sprache: jeder Test startet
    ohne (der Worker setzt ihn erst beim Job-Start aus den Raum-Metadaten)."""
    from agent import solo

    solo.reset()
    yield
    solo.reset()


@pytest.fixture(autouse=True)
def _no_livekit_room_api(monkeypatch):
    """Kein Test spricht mit einem echten LiveKit (CreateRoom / ListParticipants).
    Operator-Gate: Standard "Mensch im Raum"; test_ghost_room.py prüft das Gate selbst."""
    import agent.server as srv

    monkeypatch.setattr(srv, "_ensure_room", lambda room: None)
    monkeypatch.setattr(srv, "_room_has_human", lambda room: True)
    srv._HUMAN_TOKEN_AT.clear()


@pytest.fixture(autouse=True)
def _no_stripe_reads(monkeypatch):
    """Kein Test liest je eine Session bei Stripe (Beleg-Link der Aufladungs-Mail)."""
    from agent.billing import stripe_api

    def _offline(*a, **k):
        raise stripe_api.StripeError("offline in tests")

    monkeypatch.setattr(stripe_api, "retrieve_checkout_session", _offline)


@pytest.fixture
def login_headers():
    """Angemeldeter Browser (Produktentscheidung 05.10.: Aufladen nur mit Login): echtes Konto mit
    bestätigter Mail über denselben Weg wie Magic-Link/Google/GitHub."""
    from agent.billing import db

    _acc, wallet = db.login_verified_email("kunde@example.com")
    return {"X-Wallet-Token": wallet}


@pytest.fixture(autouse=True)
def _voicebot_presence_fast(monkeypatch):
    """voicebot_left wartet im Betrieb 3 s auf eine Neuprüfung (bridge_routes, 22.10.); die
    Tests nehmen kurze Werte, eigene Tests in test_voicebot_presence.py setzen längere."""
    from agent import bridge_routes

    monkeypatch.setattr(bridge_routes, "VOICEBOT_LEFT_CONFIRM_S", 0.05)
    monkeypatch.setattr(bridge_routes, "VOICEBOT_WATCH_S", 0.05)


# Öffentliches Repo: Tests, die Deploy-/Infra-Dateien brauchen (nicht enthalten), überspringen.
collect_ignore = ["test_web_404_seo.py"]  # liest das Caddyfile schon beim Import
_OSS_SKIP = {
    ln.strip() for ln in (__import__("pathlib").Path(__file__).with_name("oss_skip.txt"))
    .read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")
}


def pytest_collection_modifyitems(config, items):
    mark = pytest.mark.skip(reason="braucht Deploy-/Infra-Dateien, die nicht in diesem Repo sind")
    for item in items:
        if item.nodeid.split("apps/agent/tests/")[-1] in _OSS_SKIP:
            item.add_marker(mark)
