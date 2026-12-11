"""call_me-Telefon im selben Raum wie der Web-Call (Vorfall 20.10.2026 brisk-drift-amber-7U9D).

06:40:23 "phone" (LiveKit kind SIP) tritt bei, 06:40:30 abgehoben. RoomIO blieb am Browser
(gast-v7ytmo), 06:40:40 Mikro im Browser aus -> bis zum Auflegen (06:41:18) wurde gar nichts
transkribiert: das Telefon war nie Eingang, der Browser stumm. Regel jetzt (worker.follow_live_input):
  * ein hörbarer Browser-Mensch bleibt Eingang, das Telefon nimmt ihm nie die Spracherkennung weg
  * ist der Browser stumm (oder gar keiner da), hört Delta das Telefon
  * Browser wieder an oder Telefon aufgelegt -> sofort zurück auf den Browser
"""

from __future__ import annotations

from types import SimpleNamespace

import agent.worker as worker

SIP, STANDARD = 3, 0


class _Rio:
    def __init__(self, linked=None):
        self.linked_participant = linked
        self.set_calls: list[str] = []

    def set_participant(self, identity):
        self.set_calls.append(identity)


class _P:
    def __init__(self, identity, *, kind=STANDARD, mic=True, muted=False, attributes=None):
        self.identity, self.kind, self.attributes = identity, kind, dict(attributes or {})
        self.track_publications = (
            {"TR_mic": SimpleNamespace(kind=1, muted=muted)} if mic else {})


class _Room:
    def __init__(self, *ps):
        self.remote_participants = {p.identity: p for p in ps}


def _sess(rio):
    return SimpleNamespace(_room_io=rio)


def test_live_browser_keeps_input_when_phone_joins():
    browser, phone = _P("gast-v7ytmo"), _P("phone", kind=SIP)
    rio = _Rio(linked=browser)
    assert worker.follow_live_input(_sess(rio), _Room(browser, phone)) is False
    assert rio.set_calls == []


def test_muted_browser_hands_input_to_phone_leg():
    """Der Vorfall: Browser-Mikro aus (Spur stumm + vh.mic_muted=1), Telefon abgehoben."""
    browser = _P("gast-v7ytmo", muted=True, attributes={"vh.mic_muted": "1"})
    phone = _P("phone", kind=SIP)
    rio = _Rio(linked=browser)
    assert worker.follow_live_input(_sess(rio), _Room(browser, phone)) is True
    assert rio.set_calls == ["phone"]


def test_mic_muted_attribute_alone_counts_as_muted():
    browser = _P("gast-a", attributes={"vh.mic_muted": "1"})
    phone = _P("phone", kind=SIP)
    rio = _Rio(linked=browser)
    assert worker.follow_live_input(_sess(rio), _Room(browser, phone)) is True
    assert rio.set_calls == ["phone"]


def test_browser_unmuted_again_takes_input_back_from_phone():
    browser, phone = _P("gast-v7ytmo"), _P("phone", kind=SIP)
    rio = _Rio(linked=phone)
    assert worker.follow_live_input(_sess(rio), _Room(browser, phone)) is True
    assert rio.set_calls == ["gast-v7ytmo"]


def test_phone_stays_input_while_browser_is_still_muted():
    browser = _P("gast-v7ytmo", muted=True)
    phone = _P("phone", kind=SIP)
    rio = _Rio(linked=phone)
    assert worker.follow_live_input(_sess(rio), _Room(browser, phone)) is False
    assert rio.set_calls == []


def test_hangup_relinks_browser_immediately_even_if_still_muted():
    """Telefon weg: RoomIO hängt an niemandem -> sofort zurück an den Browser (stumm oder nicht),
    damit Entmuten sofort wieder transkribiert wird."""
    browser = _P("gast-v7ytmo", muted=True)
    phone = _P("phone", kind=SIP)
    rio = _Rio(linked=None)
    assert worker.follow_live_input(_sess(rio), _Room(browser)) is True
    assert rio.set_calls == ["gast-v7ytmo"]
    rio2 = _Rio(linked=phone)   # linked_participant zeigt noch auf den gegangenen
    assert worker.follow_live_input(_sess(rio2), _Room(browser)) is True
    assert rio2.set_calls == ["gast-v7ytmo"]


def test_phone_only_call_listens_to_phone():
    phone = _P("phone", kind=SIP)
    rio = _Rio(linked=None)
    assert worker.follow_live_input(_sess(rio), _Room(phone)) is True
    assert rio.set_calls == ["phone"]


def test_no_switch_between_browser_humans_and_never_to_agents():
    """Ohne Telefon bleibt alles wie bisher: stummer Host wird nicht gegen einen Gast getauscht."""
    host = _P("gast-host", muted=True)
    guest = _P("gast-guest")
    rio = _Rio(linked=host)
    assert worker.follow_live_input(_sess(rio), _Room(host, guest)) is False
    claude = _P("claude-x-1", attributes={"vh.role": "agent"})
    rio2 = _Rio(linked=host)
    assert worker.follow_live_input(_sess(rio2), _Room(host, claude)) is False
    assert worker.follow_live_input(_sess(None), _Room(host)) is False
    assert rio.set_calls == [] and rio2.set_calls == []


def test_entrypoint_wires_follow_live_input_to_mute_and_leave_events():
    import inspect

    src = inspect.getsource(worker)
    for ev in ("participant_connected", "participant_disconnected", "track_published",
               "track_unpublished", "track_muted", "track_unmuted",
               "participant_attributes_changed"):
        assert f'ctx.room.on("{ev}", _follow_input' in src, ev
