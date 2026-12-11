"""SIP-Wähler (billing/sip_dialer.py, Produktentscheidung 19.10.2026): twirp gefälscht, kein Netz.

FakeTwirp ersetzt die HTTP-Schicht (Transport.call), eine Fake-Uhr ersetzt Zeit und Schlaf:
Klingeln, Abheben, Auflegen und SIP-Fehler sind deterministisch.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import threading
import urllib.error

import pytest

from agent.billing import call_me, sip_dialer
from agent.billing.sip_dialer import LiveKitSipProvider, TwirpError

ROOM = "r-sip"
E164 = "+4915123456789"


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.t += s


class FakeTwirp:
    """create: Exception zum Werfen oder Sekunden bis zum Abheben; present_polls: so viele
    ListParticipants-Antworten mit "phone", danach ohne (aufgelegt)."""

    def __init__(self, clock: Clock, *, create: float | Exception = 4.0, present_polls: int = 3,
                 list_errors: list[Exception] | None = None):
        self.clock, self.create, self.present_polls = clock, create, present_polls
        self.list_errors = list(list_errors or [])
        self.calls: list[tuple[str, str, dict, dict, float]] = []
        self.removed = threading.Event()

    def call(self, service, method, body, grants, timeout):
        self.calls.append((service, method, body, grants, timeout))
        if method == "CreateSIPParticipant":
            if isinstance(self.create, Exception):
                self.clock.t += 30
                raise self.create
            self.clock.t += self.create
            return {"participant_identity": "phone", "sip_call_id": "SCL_x"}
        if method == "ListParticipants":
            if self.list_errors:
                raise self.list_errors.pop(0)
            if self.present_polls > 0:
                self.present_polls -= 1
                return {"participants": [{"identity": "voice-ai"}, {"identity": "phone"}]}
            return {"participants": [{"identity": "voice-ai"}]}
        if method == "RemoveParticipant":
            self.removed.set()
            return {}
        raise AssertionError(method)

    def methods(self) -> list[str]:
        return [c[1] for c in self.calls]


def _req(**over) -> call_me.DialRequest:
    d = {"e164": E164, "room": ROOM, "reason": "done", "message": "fertig", "max_talk_s": 300}
    d.update(over)
    return call_me.DialRequest(**d)


def _dial(fake: FakeTwirp, clock: Clock, req: call_me.DialRequest | None = None, **kw):
    p = LiveKitSipProvider("ST_test", fake, clock=clock, sleep=clock.sleep, **kw)
    return asyncio.run(p.dial(req or _req()))


def test_answered_measures_ring_and_talk(monkeypatch):
    monkeypatch.setenv(call_me.EST_USD_PER_MIN_ENV, "0.06")
    clock = Clock()
    fake = FakeTwirp(clock, create=4.0, present_polls=30)   # 30 Polls à 2 s = 60 s im Raum
    res = _dial(fake, clock)
    assert res.outcome == "answered"
    assert res.ring_s == 4.0
    assert res.talk_s == 62.0                     # Abwesenheit wird beim 31. Poll gesehen
    assert res.usd == pytest.approx(62 / 60 * 0.06)
    svc, method, body, grants, timeout = fake.calls[0]
    assert (svc, method) == ("SIP", "CreateSIPParticipant")
    assert grants == {"sip": {"call": True}}
    assert body == {"sip_trunk_id": "ST_test", "sip_call_to": E164, "room_name": ROOM,
                    "participant_identity": "phone", "participant_name": "phone",
                    "wait_until_answered": True, "hide_phone_number": True,
                    "play_dialtone": False, "ringing_timeout": "30s", "max_call_duration": "300s",
                    "participant_attributes": {"vh.call_reason": "done",
                                               "vh.call_message": "fertig"}}
    assert timeout >= 30 + 10                     # HTTP wartet länger als das Klingeln
    lp = [c for c in fake.calls if c[1] == "ListParticipants"]
    assert lp[0][0] == "RoomService" and lp[0][3] == {"video": {"roomAdmin": True, "room": ROOM}}
    assert "RemoveParticipant" not in fake.methods()


@pytest.mark.parametrize("meta,msg,code,outcome", [
    ({"sip_status_code": "486", "sip_status": "Busy Here"}, "", "unavailable", "busy"),
    ({"sip_status_code": "600"}, "", "unavailable", "busy"),
    ({"sip_status_code": "480"}, "", "unavailable", "no_answer"),
    ({"sip_status_code": "408"}, "", "deadline_exceeded", "no_answer"),
    ({"sip_status_code": "487"}, "", "canceled", "no_answer"),
    ({}, "sip status: 486: Busy Here", "unavailable", "busy"),      # nur im Text
    ({}, "client timeout", "deadline_exceeded", "no_answer"),        # Klingel-Timeout
    ({"sip_status_code": "403"}, "", "permission_denied", "failed"),
    ({"sip_status_code": "503"}, "", "unavailable", "failed"),
    ({}, "requested trunk does not exist", "not_found", "failed"),
    ({}, "", "unauthenticated", "failed"),
])
def test_sip_errors_map_to_outcomes(meta, msg, code, outcome):
    clock = Clock()
    fake = FakeTwirp(clock, create=TwirpError(code, msg, meta, 400))
    res = _dial(fake, clock)
    assert res.outcome == outcome
    assert res.talk_s == 0 and res.usd == 0
    assert res.ring_s == 30.0
    assert fake.methods() == ["CreateSIPParticipant"]


def test_room_gone_ends_call():
    clock = Clock()
    fake = FakeTwirp(clock, present_polls=2,
                     list_errors=[TwirpError("unavailable", "x"), TwirpError("not_found", "room")])
    res = _dial(fake, clock)
    assert res.outcome == "answered" and res.talk_s == 4.0   # Fehler -> weiter, not_found -> Ende


def test_overrun_hangs_up_itself():
    clock = Clock()
    fake = FakeTwirp(clock, present_polls=10_000)
    res = _dial(fake, clock, _req(max_talk_s=60))
    assert res.outcome == "answered"
    assert fake.removed.wait(2)
    rm = [c for c in fake.calls if c[1] == "RemoveParticipant"][0]
    assert rm[2] == {"room": ROOM, "identity": "phone"}
    assert res.talk_s <= 60 + 2


def test_cancel_after_answer_hangs_up():
    clock = Clock()
    fake = FakeTwirp(clock, present_polls=10_000)
    p = LiveKitSipProvider("ST_test", fake, clock=clock, sleep=clock.sleep)

    async def go():
        task = asyncio.create_task(p.dial(_req(max_talk_s=10**7)))
        while "ListParticipants" not in fake.methods():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert fake.removed.wait(2)


def test_no_room_never_dials():
    clock = Clock()
    fake = FakeTwirp(clock)
    assert _dial(fake, clock, _req(room="")).outcome == "failed"
    assert _dial(fake, clock, _req(max_talk_s=0)).outcome == "failed"
    assert fake.calls == []


def test_no_number_or_message_in_log(caplog):
    clock = Clock()
    fake = FakeTwirp(clock, create=TwirpError("unavailable", "", {"sip_status_code": "486"}))
    with caplog.at_level("INFO", logger="voicehook.sip_dialer"):
        _dial(fake, clock, _req(message="geheime Nachricht"))
        _dial(FakeTwirp(clock), clock, _req(message="geheime Nachricht"))
    assert caplog.records
    assert "4915123456789" not in caplog.text and "geheime" not in caplog.text


def test_install_needs_flag_and_trunk(monkeypatch):
    call_me.set_provider(None)
    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    monkeypatch.delenv(call_me.FLAG_ENV, raising=False)
    monkeypatch.setenv(sip_dialer.TRUNK_ENV, "ST_x")
    assert sip_dialer.install() is False and not call_me.provider_available()
    monkeypatch.setenv(call_me.FLAG_ENV, "1")
    monkeypatch.setenv(sip_dialer.TRUNK_ENV, "")
    assert sip_dialer.install() is False and not call_me.provider_available()
    monkeypatch.delenv("LIVEKIT_API_SECRET")
    monkeypatch.setenv(sip_dialer.TRUNK_ENV, "ST_x")
    assert sip_dialer.install() is False and not call_me.provider_available()
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s")
    try:
        assert sip_dialer.install() is True and call_me.provider_available()
        assert isinstance(call_me._provider, LiveKitSipProvider)
        assert call_me._provider.trunk_id == "ST_x"
    finally:
        call_me.set_provider(None)


# ------------------------------------------------------------ HTTP-Schicht (urllib gefälscht)
class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _claims(token: str) -> dict:
    p = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))


def test_http_twirp_request_and_sip_grant(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout):
        seen.update(url=req.full_url, body=json.loads(req.data), auth=req.headers["Authorization"],
                    timeout=timeout)
        return _Resp(b'{"sip_call_id": "SCL_1"}')

    monkeypatch.setattr(sip_dialer.urllib.request, "urlopen", fake_urlopen)
    t = sip_dialer.HttpTwirp("http://127.0.0.1:7880/", "APIk", "sec")
    assert t.call("SIP", "CreateSIPParticipant", {"a": 1}, {"sip": {"call": True}}, 50) == {
        "sip_call_id": "SCL_1"}
    assert seen["url"] == "http://127.0.0.1:7880/twirp/livekit.SIP/CreateSIPParticipant"
    assert seen["body"] == {"a": 1} and seen["timeout"] == 50
    c = _claims(seen["auth"].removeprefix("Bearer "))
    assert c["iss"] == "APIk" and c["sip"] == {"call": True} and c["exp"] > c["nbf"]


def test_http_twirp_error_carries_sip_meta(monkeypatch):
    body = json.dumps({"code": "unavailable", "msg": "sip status: 486: Busy Here",
                       "meta": {"sip_status_code": "486", "sip_status": "Busy Here"}}).encode()

    def fake_urlopen(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 503, "x", {}, io.BytesIO(body))

    monkeypatch.setattr(sip_dialer.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(TwirpError) as ei:
        sip_dialer.HttpTwirp("http://x", "k", "s").call("SIP", "CreateSIPParticipant", {}, {}, 5)
    assert ei.value.code == "unavailable" and ei.value.status == 503
    assert sip_dialer.classify(ei.value) == "busy"


def test_http_twirp_timeout_is_no_answer(monkeypatch):
    def fake_urlopen(req, timeout):
        raise TimeoutError

    monkeypatch.setattr(sip_dialer.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(TwirpError) as ei:
        sip_dialer.HttpTwirp("http://x", "k", "s").call("SIP", "CreateSIPParticipant", {}, {}, 5)
    assert sip_dialer.classify(ei.value) == "no_answer"


def test_http_twirp_unreachable_is_failed(monkeypatch):
    def fake_urlopen(req, timeout):
        raise urllib.error.URLError(ConnectionRefusedError())

    monkeypatch.setattr(sip_dialer.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(TwirpError) as ei:
        sip_dialer.HttpTwirp("http://x", "k", "s").call("SIP", "CreateSIPParticipant", {}, {}, 5)
    assert sip_dialer.classify(ei.value) == "failed"


def test_participant_name_is_account_name_identity_stays_phone():
    clock = Clock()
    fake = FakeTwirp(clock, create=1.0, present_polls=1)
    assert _dial(fake, clock, _req(name="Inhaber")).outcome == "answered"
    body = fake.calls[0][2]
    assert body["participant_identity"] == "phone" and body["participant_name"] == "Inhaber"


def test_attributes_carry_message_reason_and_agent_and_on_answered_fires_early():
    clock = Clock()
    fake = FakeTwirp(clock, create=4.0, present_polls=5)
    seen: list[tuple[float, list[str]]] = []
    req = _req(message="Build fertig", reason="decision", agent="claude-1",
               on_answered=lambda ring: seen.append((ring, fake.methods())))
    res = _dial(fake, clock, req)
    assert res.outcome == "answered"
    attrs = fake.calls[0][2]["participant_attributes"]
    assert attrs == {"vh.call_reason": "decision", "vh.call_message": "Build fertig",
                     "vh.call_from": "claude-1"}
    assert seen == [(4.0, ["CreateSIPParticipant"])]   # vor dem ersten Poll, nicht nach dem Auflegen
