"""Teil 3 von Weg B (#1064, Sicherheitsblick Team 07.12.): Räume der Abnahme.

L1  Außerhalb der Rolle entsteht nie ein Raum mit dem Präfix abn- (auch kein frei gewählter Name), sonst
    lehnte der echte Worker einen Kunden-Call ab. Probe-Räume (probe-) bekommt nie jemand per Token.
L2  In der Rolle gibt es Zugang zu LiveKit nur für Räume mit dem Präfix, fail-closed dort, wo der Zugang
    ausgestellt wird (Teilnehmer-Token, Admin-JWT, twirp des Wächters). Die Kopie kennt echte Raumnamen.
Dazu: die Abnahme-Instanz dispatcht nur ihren eigenen Worker, legt keine Live-Räume an, und Wächter über alle
Räume sehen nur die eigenen.
"""

from __future__ import annotations

import pytest

from agent import abnahme_role, redispatch, slug, tokens
from agent import server as srv
from agent.billing import sip_dialer

ECHT = "lucid-flux-flux-J34G"
ABN = "abn-flux-nova-J34G"


@pytest.fixture
def abnahme(monkeypatch):
    monkeypatch.setenv(abnahme_role.ROLE_ENV, "abnahme")
    monkeypatch.setenv(abnahme_role.AGENT_NAME_ENV, abnahme_role.ABNAHME_AGENT_NAME)


@pytest.fixture
def prod(monkeypatch):
    monkeypatch.delenv(abnahme_role.ROLE_ENV, raising=False)
    monkeypatch.setenv(abnahme_role.AGENT_NAME_ENV, "voice-ai")


def _token(room: str) -> str:
    return tokens.mint_livekit_token(api_key="k", api_secret="s" * 32, room=room, identity="user-1", ttl_seconds=60)


# ----- L1: Präfix reserviert ---------------------------------------------------------------

def test_slug_ausserhalb_der_rolle_nie_mit_praefix(prod):
    assert "abn" not in slug.WORDS and "probe" not in slug.WORDS   # sonst könnte gen_slug das Präfix würfeln
    for _ in range(300):
        s = slug.gen_slug()
        assert slug.is_valid_slug(s) and not abnahme_role.is_abnahme_room(s)


def test_slug_in_der_rolle_immer_mit_praefix_und_gueltig(abnahme):
    for _ in range(50):
        s = slug.gen_slug()
        assert s.startswith(abnahme_role.ABNAHME_ROOM_PREFIX) and slug.is_valid_slug(s)   # Client nimmt ihn als Deeplink


def test_echter_betrieb_gibt_kein_token_fuer_einen_abn_raum(prod):
    with pytest.raises(tokens.ReservedRoom):
        _token(ABN)
    assert issubclass(tokens.ReservedRoom, tokens.ReservedIdentity)   # der vorhandene Handler macht daraus 400
    assert _token(ECHT)                                                # echte Räume wie bisher


@pytest.mark.parametrize("rolle", ["prod", "abnahme"])
def test_probe_raeume_bekommt_nie_jemand_per_token(rolle, request):
    request.getfixturevalue(rolle)
    with pytest.raises(tokens.ReservedRoom):
        _token("probe-0123456789ab")


# ----- L2: Abnahme nur auf eigenen Räumen, fail-closed ---------------------------------------

def test_abnahme_token_nur_fuer_abn_raeume(abnahme):
    assert _token(ABN)
    with pytest.raises(abnahme_role.AbnahmeBlocked):
        _token(ECHT)


def test_abnahme_admin_jwt_nur_fuer_abn_raeume(abnahme):
    assert srv._lk_admin_jwt("k", "s", ABN) and srv._lk_admin_jwt("k", "s", ABN, create=True)
    for kw in ({}, {"create": True}, {"list_rooms": True}):
        with pytest.raises(abnahme_role.AbnahmeBlocked):
            srv._lk_admin_jwt("k", "s", ECHT, **kw)      # Löschen, Daten senden, Dispatch, Anlegen: kein Zugang
    with pytest.raises(abnahme_role.AbnahmeBlocked):
        srv._lk_admin_jwt("k", "s", "")                    # roomAdmin ohne Raum
    with pytest.raises(abnahme_role.AbnahmeBlocked):
        srv._lk_admin_jwt("k", "s", "", create=True)       # Anlegen ohne Raum
    assert srv._lk_admin_jwt("k", "s", "", list_rooms=True)   # reines Auflisten ist erlaubt (liest nur)


def test_abnahme_twirp_des_waechters_nur_fuer_abn_raeume(abnahme, monkeypatch):
    def _boom(*a, **k):
        pytest.fail("Netzaufruf trotz gesperrtem Raum")
    monkeypatch.setattr(redispatch.urllib.request, "urlopen", _boom)
    for method, video in (("DeleteRoom", {"roomCreate": True}), ("RemoveParticipant", {"roomAdmin": True, "room": ECHT}),
                          ("ListParticipants", {"roomAdmin": True, "room": ECHT})):
        with pytest.raises(abnahme_role.AbnahmeBlocked):
            redispatch._twirp(method, {"room": ECHT}, video)


def test_abnahme_darf_eigene_raeume_ueber_den_waechter_weg_loeschen(abnahme, monkeypatch):
    """Review #1077: DeleteRoom trägt den Raum nur im Aufruf, nicht im Zugang. Für abn-Räume muss das in
    der Rolle gehen (Aufräumen nach dem Lauf), für echte nie."""
    seen = []

    class _R:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"{}"
    monkeypatch.setattr(redispatch.urllib.request, "urlopen", lambda req, timeout=5: seen.append(req.full_url) or _R())
    redispatch._twirp("DeleteRoom", {"room": ABN}, {"roomCreate": True})
    assert len(seen) == 1
    with pytest.raises(abnahme_role.AbnahmeBlocked):
        redispatch._twirp("DeleteRoom", {"room": ECHT}, {"roomCreate": True})
    assert len(seen) == 1


def test_vokabular_spricht_nur_eigene_raeume_an(abnahme, monkeypatch):
    """Review #1077: die Raumliste kommt aus der Kopie und kann echte Räume enthalten. Kein 500, kein Zugang."""
    from agent import vocab

    def _boom(*a, **k):
        pytest.fail("LiveKit-Aufruf für einen echten Raum aus der Abnahme")
    monkeypatch.setattr(srv, "_lk_participants", _boom)
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    assert vocab.notify_room(ECHT) is False
    assert vocab._lk_live([ECHT]) == set()


def test_abnahme_kein_sip_zugang(abnahme):
    with pytest.raises(abnahme_role.AbnahmeBlocked):
        sip_dialer.mint_jwt("k", "s", {"sip": {"call": True}})


def test_echter_betrieb_unveraendert(prod, monkeypatch):
    assert srv._lk_admin_jwt("k", "s", ECHT) and srv._lk_admin_jwt("k", "s", "", list_rooms=True)
    assert srv._lk_admin_jwt("k", "s", ECHT, create=True) and sip_dialer.mint_jwt("k", "s", {"sip": {"call": True}})
    seen = []

    class _R:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"{}"
    monkeypatch.setattr(redispatch.urllib.request, "urlopen", lambda req, timeout=5: seen.append(req.full_url) or _R())
    redispatch._twirp("DeleteRoom", {"room": ECHT}, {"roomCreate": True})
    assert len(seen) == 1


# ----- Wächter sehen nur eigene Räume ---------------------------------------------------------

def test_waechter_sieht_nur_eigene_raeume(monkeypatch, request):
    monkeypatch.setattr(redispatch, "_twirp", lambda *a, **k: {"rooms": [{"name": ECHT}, {"name": ABN}, {"name": "fresh-tide-onyx-AB12"}]})
    request.getfixturevalue("prod")
    assert redispatch._lk_rooms() == [ECHT, "fresh-tide-onyx-AB12"]      # nie Nach-Dispatch oder Löschen im Prüf-Gespräch
    monkeypatch.setenv(abnahme_role.ROLE_ENV, "abnahme")
    assert redispatch._lk_rooms() == [ABN]


@pytest.mark.parametrize("rolle", ["prod", "abnahme"])
def test_probe_raeume_sieht_kein_waechter(rolle, request):
    request.getfixturevalue(rolle)
    assert abnahme_role.own_rooms(["probe-0123456789ab"]) == []


# ----- Worker-Auswahl in der Rolle ------------------------------------------------------------

def test_abnahme_dispatcht_nur_den_eigenen_worker(abnahme, monkeypatch):
    monkeypatch.setattr(srv, "_stored_room_mode", lambda room: "live")           # gespeicherte Raum-Art aus der Kopie
    srv._set_room_agent(ABN, srv.LIVE_AGENT_NAME, 60)                            # gemerkte Zuordnung
    try:
        assert srv._agent_for(ABN) == srv.DISPATCH_AGENT_NAME
        assert srv._agent_for(ECHT) == srv.DISPATCH_AGENT_NAME
    finally:
        srv._ROOM_AGENT.pop(ABN, None)


def test_echter_betrieb_waehlt_den_worker_wie_bisher(prod, monkeypatch):
    monkeypatch.setattr(srv, "_stored_room_mode", lambda room: "live")
    assert srv._agent_for(ECHT) == srv.LIVE_AGENT_NAME


def test_abnahme_legt_keine_live_raeume_an():
    """Beide Live-Routen setzen den Live-Worker direkt, an _agent_for vorbei: in der Rolle antworten sie 404,
    bevor ein Raum entsteht (Quelltext-Prüfung, die Routen brauchen sonst Schlüssel und Budget)."""
    import inspect

    src = inspect.getsource(srv)
    block = 'if http_role() == "abnahme":   # Live-Räume bekämen den echten Worker voice-ai-live: in der Abnahme nie\n        raise HTTPException(status_code=404, detail="not found")\n    room = gen_slug()\n    _set_room_agent(room, LIVE_AGENT_NAME, CALL_LEASE_S)'
    assert src.count(block) == 2
    assert src.count("_set_room_agent(room, LIVE_AGENT_NAME, CALL_LEASE_S)") == 2   # keine dritte Stelle ohne Sperre
