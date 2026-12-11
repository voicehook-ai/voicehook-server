"""MCP-Tool create_call (agent_call.py, Variante B: wer human_url öffnet, zahlt).

Echter uvicorn + offizieller MCP-SDK-Client, LiveKit gemockt (FakeRoom aus test_bridge).
Der "Mensch" ist der Browser-Weg: GET /api/token?room&identity&invite=<human-Einladung>
mit X-Anon-Id (wie voice.html für Agent-Call-Links)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from mcp import Client

from agent import agent_call, bridge, freetier, mcp_server
from agent import server as srv
from agent.tokens import mint_agent_call_invite, mint_invite, verify_invite

from .test_bridge import SECRET, FakeRoom, _env, live_server  # noqa: F401
from .test_mcp_server import _data, _run

ROOT = Path(__file__).resolve().parents[3]

ANON = "anon-opener-0123456789"
_REAL_HAS_HUMAN = srv._room_has_human  # vor dem autouse-Stub (conftest) gemerkt
OPENER_IP = "203.0.113.50"


@pytest.fixture(autouse=True)
def _agent_call_env(monkeypatch, _env):  # noqa: F811  (nach _env: dessen Dispatch-Stub ersetzen)
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "127.0.0.0/8")  # Ersteller = "claude.ai"
    monkeypatch.setattr(bridge, "DRAINING", False)
    monkeypatch.setattr(agent_call, "JOIN_WAIT_S", 0.5)
    monkeypatch.setattr(agent_call, "JOIN_POLL_S", 0.05)
    agent_call._HITS.clear()
    srv._HOST_HITS.clear()
    created: list[str] = []
    monkeypatch.setattr(srv, "_ensure_room", lambda room: created.append(room))
    dispatched: list[str] = []
    monkeypatch.setattr(srv, "_ensure_agent_dispatched", lambda room, *a, **k: dispatched.append(room))
    yield {"lk_rooms": created, "dispatched": dispatched}


@pytest.fixture
def mcp_url(live_server):  # noqa: F811
    return f"{live_server}/mcp"


def _invite(url: str) -> str:
    return parse_qs(urlparse(url).query)["invite"][0]


def _open(base: str, call: dict, *, anon: str = ANON, ip: str = OPENER_IP, invite_key: str = "human_url"):
    """Der Mensch öffnet den Link (Browser-Weg von voice.html)."""
    return httpx.get(f"{base}/api/token", timeout=10, params={
        "room": call["room"], "identity": "gast-abcd", "invite": _invite(call[invite_key])},
        headers={"X-Anon-Id": anon, "X-Forwarded-For": ip})


async def _create(c: Client, **kw) -> dict:
    return _data(await c.call_tool("create_call", kw))


# ----- Einladungen ----------------------------------------------------------------------

def test_agent_call_invites_roles_and_isolation():
    room, exp = "blau-tiger-wald-AB12", int(time.time()) + 600
    h = mint_agent_call_invite(room, exp, "h", secret=SECRET)
    o = mint_agent_call_invite(room, exp, "o", secret=SECRET)
    vh, vo = verify_invite(h, room, secret=SECRET), verify_invite(o, room, secret=SECRET)
    assert (vh.valid, vh.kind, vh.role) == (True, "ac", "h")
    assert (vo.valid, vo.kind, vo.role) == (True, "ac", "o")
    assert verify_invite(h, "other-room-ZZ99", secret=SECRET).reason == "room mismatch"
    assert verify_invite(h, room, secret=SECRET, now=exp + 1).reason == "expired"
    # Tag tauschen (h -> o) bricht die Signatur; klassische Einladung bleibt ohne kind
    p = h.split(".")
    p[2] = o.split(".")[2]
    assert verify_invite(".".join(p), room, secret=SECRET).reason == "bad signature"
    assert verify_invite(mint_invite(room, 60, secret=SECRET), room, secret=SECRET).kind == ""
    with pytest.raises(ValueError):
        mint_agent_call_invite(room, exp, "x", secret=SECRET)


# ----- Ende zu Ende ---------------------------------------------------------------------

def test_create_open_join_say_next_leave_and_opener_pays(live_server, mcp_url, _agent_call_env):  # noqa: F811
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            call = await _create(c, lang="de")
            st = {"call": call, "lk_before": list(_agent_call_env["lk_rooms"]),
                  "dispatched_before": list(_agent_call_env["dispatched"])}
            st["early"] = await _join(c, call["operator_invite_url"])        # niemand hat geöffnet
            st["fake_rooms_before"] = len(FakeRoom.instances)
            st["op_as_human"] = (await asyncio.to_thread(_open, live_server, call,
                                                         invite_key="operator_invite_url")).status_code
            r = await asyncio.to_thread(_open, live_server, call)
            st["open"] = r.status_code
            st["reload"] = (await asyncio.to_thread(_open, live_server, call)).status_code
            j = await _join(c, call["operator_invite_url"])
            st["join"] = j
            h = j["session"]
            s = bridge.REGISTRY.get(h)
            st["say"] = _data(await c.call_tool("say", {"session": h, "text": "Hallo, ich rufe an."}))
            s.loop.call_soon_threadsafe(s.room.emit, "data_received", _user("Hallo zurück"))
            st["next"] = _data(await c.call_tool("next", {"session": h, "timeout": 5}))
            st["leave"] = _data(await c.call_tool("leave", {"session": h, "say": "Tschüss"}))
            return st
    st = _run(go())
    call = st["call"]
    assert set(call) == {"human_url", "operator_invite_url", "room", "expires_in", "share_text"}
    assert call["human_url"] != call["operator_invite_url"]
    assert call["human_url"].startswith(f"https://voicehook.ai/r/{call['room']}?invite=")
    # "Tap to join" für genau diesen Raum (go=1), nur im Menschen-Link (Review-Fund 09.10.)
    hq, oq = parse_qs(urlparse(call["human_url"]).query), parse_qs(urlparse(call["operator_invite_url"]).query)
    assert hq["go"] == ["1"] and "go" not in oq
    assert urlparse(call["human_url"]).path == urlparse(call["operator_invite_url"]).path == f"/r/{call['room']}"
    assert 1790 <= call["expires_in"] <= 1800
    # vor dem Öffnen: kein LiveKit-Raum, kein Delta, keine Bridge-Verbindung, 409 mit Hinweis
    assert st["lk_before"] == [] and st["dispatched_before"] == [] and st["fake_rooms_before"] == 0
    assert st["early"]["status"] == "waiting_for_human" and st["early"]["retry"] is True  # kein Fehler
    assert st["early"]["reason"] == "not_opened" and 1700 <= st["early"]["expires_in"] <= 1800
    assert st["early"]["message"] == mcp_server.WAITING_FACT   # MCP sachlich (17.10.)
    assert st["early"]["share_text"].startswith("Hier ist der Link zu unserem Call: https://voicehook.ai/r/")
    assert "session" not in st["early"] and "_error" not in st["early"]
    link = re.search(r"https://\S+", st["early"]["share_text"]).group(0)   # frisch gemintet, Menschen-Link
    v = verify_invite(_invite(link), call["room"])
    assert v.valid and v.kind == "ac" and v.role == "h" and link.endswith("&go=1")
    assert st["op_as_human"] == 403
    assert st["open"] == 200 and st["reload"] == 200
    assert call["room"] in _agent_call_env["lk_rooms"] and call["room"] in _agent_call_env["dispatched"]
    # Kosten: Gratis-Merkmale des ÖFFNENDEN (Browser-ID + seine IP), nie des Erstellers
    mode, keys = freetier.room_keys(call["room"])
    assert mode == "normal" and keys == freetier.identity_keys(ANON, OPENER_IP)
    assert not set(keys) & set(freetier.identity_keys(None, "127.0.0.1"))
    assert "session" in st["join"] and st["join"]["room"] == call["room"]
    assert st["say"]["ok"] and st["next"]["type"] == "user" and st["leave"]["type"] == "leaving"


def test_join_waits_for_the_human_instead_of_409(live_server, mcp_url, monkeypatch):  # noqa: F811
    # Ohne Wanduhr-Obergrenze: auf dem überlasteten CI-Runner dauerte der erfolgreiche Join
    # 8,1 s (Run 39833504977, Grenze war < 8). Ob join auf den Menschen gewartet hat, belegt
    # die Reihenfolge (vor dem Öffnen nicht fertig), ob er nicht in den Timeout lief, das
    # Ergebnis (Timeout liefert waiting_for_human ohne session). JOIN_WAIT_S großzügig.
    monkeypatch.setattr(agent_call, "JOIN_WAIT_S", 60.0)

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            call = await _create(c)
            join = asyncio.create_task(_join(c, call["operator_invite_url"]))
            await asyncio.sleep(1.0)
            done_before_open = join.done()
            assert (await asyncio.to_thread(_open, live_server, call)).status_code == 200
            j = await join
            return j, done_before_open
    j, done_before_open = _run(go())
    assert not done_before_open                     # kein 409, join wartet auf den Menschen
    assert "session" in j and "status" not in j     # verbunden, nicht waiting_for_human


def test_unopened_call_expires_after_ttl(live_server, mcp_url, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VH_AGENT_CALL_TTL_S", "1")

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            call = await _create(c)
            await asyncio.sleep(1.3)
            opened = await asyncio.to_thread(_open, live_server, call)
            joined = await _join(c, call["operator_invite_url"])
            return call, opened, joined
    call, opened, joined = _run(go())
    assert call["expires_in"] <= 1
    assert opened.status_code == 410 and "call link expired" in opened.text
    assert "410: call link expired" in joined["_error"]
    assert freetier.room_keys(call["room"]) is None  # nie gebucht, nie angelegt


def test_prune_removes_old_rows(monkeypatch):
    monkeypatch.setenv("VH_AGENT_CALL_TTL_S", "60")
    now = time.time()
    agent_call.create("alt-tiger-wald-88U7", "de", now=now - 4000)  # abgelaufen + 1 h
    agent_call.create("neu-tiger-wald-98SF", "de", now=now)
    assert not agent_call.is_agent_call("alt-tiger-wald-88U7")
    assert agent_call.is_agent_call("neu-tiger-wald-98SF")


def test_opener_without_allowance_gets_402_and_link_stays_open(live_server, mcp_url):  # noqa: F811
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return await _create(c)
    call = _run(go())
    freetier.add_ueur(freetier.identity_keys(ANON, OPENER_IP), 10_000_000)  # Gratis heute leer
    r = _open(live_server, call)
    assert r.status_code == 402 and r.json()["detail"]["error"] == "free_limit"
    assert freetier.room_keys(call["room"]) is None
    r2 = _open(live_server, call, anon="anon-other-9876543210", ip="198.51.100.7")
    assert r2.status_code == 200  # jemand mit Kontingent kann ihn noch öffnen
    assert freetier.room_keys(call["room"])[1] == freetier.identity_keys("anon-other-9876543210",
                                                                        "198.51.100.7")


def test_lang_en_link_and_room_language(live_server, mcp_url, monkeypatch):  # noqa: F811
    langs = {}
    monkeypatch.setattr(srv, "_set_room_lang", lambda room, lang: langs.__setitem__(room, lang))

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return await _create(c, lang="en")
    call = _run(go())
    assert call["human_url"].endswith("&lang=en&go=1") and call["operator_invite_url"].endswith("&lang=en")
    assert _open(live_server, call).status_code == 200 and langs[call["room"]] == "en"


# ----- Ratenlimits ----------------------------------------------------------------------

def test_rate_limit_egress_network(mcp_url, monkeypatch):
    monkeypatch.setenv("VH_AGENT_CALL_EGRESS_H", "2")

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return [await _create(c) for _ in range(3)]
    res = _run(go())
    assert "room" in res[0] and "room" in res[1]
    assert res[2]["_error"].endswith("429: too many new calls from this network, try again later")


def test_rate_limit_per_ip_outside_egress_and_total(mcp_url, monkeypatch):
    monkeypatch.setenv("VH_BRIDGE_EGRESS_NETS", "160.79.104.0/21")
    monkeypatch.setenv("VH_AGENT_CALL_PER_IP_H", "1")

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return [await _create(c) for _ in range(2)]
    a, b = _run(go())
    assert "room" in a and b["_error"].endswith("429: too many new calls from this address, try again later")
    agent_call._HITS.clear()
    assert agent_call.rate_error("1.2.3.4", trusted=False) is None
    monkeypatch.setenv("VH_AGENT_CALL_TOTAL_H", "1")
    assert agent_call.rate_error("5.6.7.8", trusted=True) == "too many new calls, try again later"


def test_rate_limit_env_defaults(monkeypatch):
    for k in agent_call.DEFAULTS:
        monkeypatch.delenv(k, raising=False)
    assert {k: agent_call._limit(k) for k in agent_call.DEFAULTS} == {
        "VH_AGENT_CALL_PER_IP_H": 10, "VH_AGENT_CALL_EGRESS_H": 60, "VH_AGENT_CALL_TOTAL_H": 300}
    monkeypatch.setenv("VH_AGENT_CALL_TTL_S", "kaputt")
    assert agent_call.ttl_s() == 1800


# ----- Datenschutz ----------------------------------------------------------------------

def test_no_links_or_invites_in_logs(live_server, mcp_url, caplog):  # noqa: F811
    caplog.set_level("DEBUG")

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            call = await _create(c)
            early = await _join(c, call["operator_invite_url"])
            await asyncio.to_thread(_open, live_server, call, invite_key="operator_invite_url")
            await asyncio.to_thread(_open, live_server, call)
            j = await _join(c, call["operator_invite_url"])
            await c.call_tool("leave", {"session": j["session"]})
            return call, early, j
    call, early, j = _run(go())
    # nur Server-Logger; httpx/httpcore sind der Test-Client selbst (der Mensch im Browser)
    text = "\n".join(r.getMessage() for r in caplog.records
                     if not r.name.startswith(("httpx", "httpcore")))
    assert "[agent-call] created room=" in text and "[agent-call] opened room=" in text  # Positivkontrolle
    for secret in (call["human_url"], call["share_text"], call["operator_invite_url"], _invite(call["human_url"]),
                   _invite(call["operator_invite_url"]), j["session"]):
        assert secret not in text
    assert _invite(call["operator_invite_url"]) not in json.dumps(early)


# ----- Werkzeugliste --------------------------------------------------------------------

def test_create_call_tool_schema_and_annotations(mcp_url):
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return {t.name: t for t in (await c.list_tools()).tools}
    t = _run(go())["create_call"]
    a = t.annotations
    assert t.title and (a.read_only_hint, a.destructive_hint, a.open_world_hint) == (False, False, True)
    props = t.input_schema["properties"]
    assert set(props) == {"name", "lang", "mode", "solo"} and not t.input_schema.get("required")
    assert props["lang"]["enum"] == ["de", "en"] and props["lang"]["default"] == "de"
    assert "anguage of the person you are calling" in props["lang"]["description"]
    assert "the language of the person being called (de or en, default de)" in t.description
    assert props["mode"]["const"] == "normal"


async def _join(c: Client, url: str) -> dict:
    return _data(await c.call_tool("join", {"invite_url": url, "name": "Claude", "model": "claude-opus-5-5"}))


def _user(text: str):
    from .test_bridge import FakePacket
    return FakePacket("transcript", {"role": "user", "text": text}, "voice-ai-1")


# ----- Befund 09.10. (prime-cobalt-spark-WTWN): Agent zu spät, Mensch kurz weg ---------------

def test_join_long_poll_defaults_and_progress(live_server, mcp_url, monkeypatch):  # noqa: F811
    """join wartet per Long-Poll (Default 50 s, Claude-Clients länger: test_mcp_join_stay) mit Progress."""
    import inspect  # Defaults im Code (die Fixture verkürzt JOIN_WAIT_S)
    src = inspect.getsource(agent_call)
    assert "\nJOIN_WAIT_S = 50.0\n" in src and "\nJOIN_PROGRESS_S = 10.0\n" in src
    monkeypatch.setattr(agent_call, "JOIN_WAIT_S", 1.2)
    monkeypatch.setattr(agent_call, "JOIN_PROGRESS_S", 0.3)
    seen = []

    async def on_progress(p, t, m):
        seen.append((p, t, m))

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            call = await _create(c)
            r = await c.call_tool("join", {"invite_url": call["operator_invite_url"], "name": "C"},
                                  progress_callback=on_progress)
            return _data(r)
    res = _run(go())
    # MCP: Nachricht nur sachlich (Directory-Checkliste 17.10.), die Regel steht im Skill
    assert res["status"] == "waiting_for_human" and res["message"] == mcp_server.WAITING_FACT
    assert res["share_text"]
    assert len(seen) >= 2 and all(m == "waiting for the person to join" and t == 1.2 for _, t, m in seen)


def test_join_waits_while_person_is_away_then_409_left(live_server, mcp_url, monkeypatch):  # noqa: F811
    """Geöffnet, aber gerade kein Mensch im Raum (Schonfrist): join wartet, statt mit
    peers [] zu gelingen; kommt niemand, 409 "person left, call join again or stop"."""
    present = {"v": False}
    monkeypatch.setattr(srv, "_room_has_human", lambda room: present["v"])
    monkeypatch.setattr(agent_call, "JOIN_WAIT_S", 0.6)

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            call = await _create(c)
            assert (await asyncio.to_thread(_open, live_server, call)).status_code == 200
            away = await _join(c, call["operator_invite_url"])
            monkeypatch.setattr(agent_call, "JOIN_WAIT_S", 10.0)
            task = asyncio.create_task(_join(c, call["operator_invite_url"]))
            await asyncio.sleep(0.8)
            back = (await asyncio.to_thread(_open, live_server, call)).status_code  # gleicher Link
            present["v"] = True
            return away, back, await task, call
    away, back, joined, call = _run(go())
    assert away["status"] == "waiting_for_human" and away["reason"] == "left"
    assert away["message"] == "The person left the call; it stays open about 120 s for them to come back."
    assert back == 200 and "session" in joined and joined["room"] == call["room"]
    assert not FakeRoom.instances[:-1]  # vorher keine Bridge-Verbindung (kein leerer Erfolg)


def test_next_reports_human_left_and_rejoined_not_ended(live_server, mcp_url):  # noqa: F811
    from .test_bridge import FakePart

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            call = await _create(c)
            await asyncio.to_thread(_open, live_server, call)
            h = (await _join(c, call["operator_invite_url"]))["session"]
            s = bridge.REGISTRY.get(h)
            room = s.room
            human = room.remote_participants.pop("host-user")
            s.loop.call_soon_threadsafe(room.emit, "participant_disconnected", human)
            left = _data(await c.call_tool("next", {"session": h, "timeout": 3}))
            back = FakePart("gast-zurueck", kind=0)
            room.remote_participants[back.identity] = back
            s.loop.call_soon_threadsafe(room.emit, "participant_connected", back)
            rejoined = _data(await c.call_tool("next", {"session": h, "timeout": 3}))
            await c.call_tool("leave", {"session": h})
            return left, rejoined
    left, rejoined = _run(go())
    assert left["type"] == "human_left" and left["grace_s"] == 120 and "do not leave" in left["text"]
    assert rejoined["type"] == "human_rejoined"


def test_agent_leaving_or_second_human_is_no_human_left_event(live_server, mcp_url):  # noqa: F811
    from .test_bridge import FakePart

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            call = await _create(c)
            await asyncio.to_thread(_open, live_server, call)
            h = (await _join(c, call["operator_invite_url"]))["session"]
            s = bridge.REGISTRY.get(h)
            room = s.room
            delta = room.remote_participants["voice-ai-1"]
            s.loop.call_soon_threadsafe(room.emit, "participant_disconnected", delta)  # Agent, kein Mensch
            second = FakePart("gast-zwei", kind=0)
            room.remote_participants[second.identity] = second
            first = room.remote_participants.pop("host-user")
            s.loop.call_soon_threadsafe(room.emit, "participant_disconnected", first)  # anderer Mensch bleibt
            bot = _data(await c.call_tool("next", {"session": h, "timeout": 0.5}))  # 19.10.: Delta weg = voicebot_left
            r = _data(await c.call_tool("next", {"session": h, "timeout": 0.5}))
            await c.call_tool("leave", {"session": h})
            return bot, r
    bot, r = _run(go())
    assert bot["type"] == "voicebot_left" and r["type"] == "timeout"  # nie human_left


def test_create_room_body_keeps_room_for_the_whole_grace(monkeypatch):
    """LiveKit schloss den Raum 20 s nach dem letzten Menschen (departure timeout), vor der
    CallGuard-Frist: jetzt mindestens die längste Frist plus Puffer, Agent-Call markiert."""
    from agent import humans

    body = srv._create_room_body("x-y-z-ABCD")
    assert body["departureTimeout"] >= humans.agent_no_human_seconds() + 30
    srv._AGENT_CALL_ROOMS.add("a-b-c-ABCD")
    try:
        assert json.loads(srv._create_room_body("a-b-c-ABCD")["metadata"]) == {"vh.ac": 1}
        srv._set_room_lang("a-b-c-ABCD", "en")
        assert json.loads(srv._create_room_body("a-b-c-ABCD")["metadata"]) == {"vh.lang": "en", "vh.ac": 1}
    finally:
        srv._AGENT_CALL_ROOMS.discard("a-b-c-ABCD")
        srv._ROOM_LANG.pop("a-b-c-ABCD", None)


def test_open_marks_agent_call_room_for_create(live_server, mcp_url, monkeypatch):  # noqa: F811
    bodies = []
    monkeypatch.setattr(srv, "_ensure_room", lambda room: bodies.append(srv._create_room_body(room)))

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return await _create(c)
    call = _run(go())
    assert _open(live_server, call).status_code == 200
    assert json.loads(bodies[-1]["metadata"])["vh.ac"] == 1 and bodies[-1]["name"] == call["room"]


@pytest.mark.parametrize("human_present", [False, True])
def test_operator_join_dispatches_delta_only_with_a_human(monkeypatch, human_present):
    """Nach dem Auflegen (kein Mensch im Raum) erzeugt ein Operator-join keinen (zweiten)
    Delta, egal welcher Raum (normal, Review, Agent-Call: derselbe Weg in issue_token_get).
    Positivkontrolle: ist ein Mensch da, wird wie bisher dispatcht."""
    calls = []
    monkeypatch.setattr(srv, "_room_has_human", lambda room: human_present)
    monkeypatch.setattr(srv, "_ensure_agent_dispatched", lambda room, *a: calls.append(room))
    srv._dispatch_for_operator("blau-tiger-wald-AB12")
    assert calls == (["blau-tiger-wald-AB12"] if human_present else [])


def test_operator_join_after_hangup_creates_no_second_delta(live_server, monkeypatch):  # noqa: F811
    """Ende zu Ende über /api/token (Operator-Weg wie Bridge/CLI) in einem bezahlten Raum
    (host-call): Mensch weg -> kein Dispatch; Mensch da -> Dispatch (Positivkontrolle);
    der Mensch kann mit seinem Link wieder beitreten (Schonfrist)."""
    import threading

    done = threading.Event()
    calls = []

    def disp(room, *a):
        calls.append(room)
        done.set()
    monkeypatch.setattr(srv, "_ensure_agent_dispatched", disp)
    present = {"v": False}
    monkeypatch.setattr(srv, "_room_has_human", lambda room: present["v"])
    r = httpx.post(f"{live_server}/api/host-call", json={"identity": "host-1"},
                   headers={"X-Anon-Id": ANON, "X-Forwarded-For": OPENER_IP}, timeout=10)
    assert r.status_code == 200
    room, inv_url = r.json()["room"], r.json()["invite_url"]
    calls.clear()
    done.clear()
    op = {"room": room, "identity": "claude-bridge-1", "invite": "1", "op_invite": _invite(inv_url),
          "name": "Claude", "model": "m"}
    assert httpx.get(f"{live_server}/api/token", params=op, timeout=10).status_code == 200
    time.sleep(0.5)
    assert calls == []                                     # aufgelegt: kein zweiter Delta
    present["v"] = True
    assert httpx.get(f"{live_server}/api/token", params=op, timeout=10).status_code == 200
    assert done.wait(3) and calls == [room]                # Mensch da: wie bisher
    rejoin = httpx.get(f"{live_server}/api/token", timeout=10, params={
        "room": room, "identity": "gast-zurueck", "invite": _invite(inv_url)})
    assert rejoin.status_code == 200 and rejoin.json()["room"] == room   # Wieder-Join klappt


# ----- P0 10.10. (cobalt-keen-vivid-Y3MK): Neustart, Mensch ohne Mikro, Link-Hinweis ----------

@pytest.mark.parametrize(("lang", "hint"), [
    ("de", "Öffne ihn bitte in deinem normalen Browser (z. B. Rechtsklick, dann in Chrome oder "
           "Safari öffnen), nicht im internen Browser der App, sonst geht das Mikrofon nicht."),
    ("en", "Please open it in your normal browser (for example right click, then open in Chrome "
           "or Safari), not in the app's built-in browser, otherwise the microphone won't work.")])
def test_create_call_share_text_with_link_and_browser_hint(mcp_url, lang, hint):
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            return await _create(c, lang=lang), tools["create_call"].description
    call, desc = _run(go())
    intro = "Hier ist der Link zu unserem Call: " if lang == "de" else "Here is the link to our call: "
    # 16.10. (Inhaber): genau EIN Link in share_text, der Call-Link; kein Werbelink darunter
    assert call["share_text"] == f"{intro}{call['human_url']} {hint}"
    assert call["share_text"].count("http") == 1 and "utm_" not in call["share_text"]
    # Directory-Checkliste (17.10.): keine Verhaltensanweisung in Antwort und Beschreibung;
    # die Regeln (Link als letzte Nachricht, nie an Subagenten) stehen im MCP-Skill
    assert "instructions" not in call
    assert "MUST" not in desc and "never delegate" not in desc.lower()
    skill = (ROOT / "skills/voicehook-join-mcp/SKILL.md").read_text()
    assert "Never delegate `create_call` to a subagent" in skill
    # 19.10. (Inhaber, Live-Call nach #446): blockierender join versteckt den Link, nach dem Turn-Ende
    # schläft der Agent. Neu: Hintergrund-Watcher ZUERST, dann Turn mit dem Link als letzter Zeile.
    flat = " ".join(skill.split())
    assert "FIRST start the background watcher" in flat and "very last line" in flat
    assert "Never block in a foreground `join`" in flat and "run_in_background: true" in flat
    assert "SendUserFile / PushNotification" in flat
    assert "in the SAME turn, without waiting for a reply" not in flat and "about 2 minutes" not in flat
    ref = " ".join((ROOT / "skills/voicehook-join/REFERENCE.md").read_text().split())
    assert "## Background watcher after create_call" in ref and "/api/bridge/join" in ref
    # Beschreibung nennt den Ablauf sachlich (Directory-sicher)
    d = " ".join(desc.split())
    assert "up to 200 s in Claude clients, else 50 s" in d and "(410)" in d and "right away" not in d
    assert mcp_server.JOIN_STAY_RULE in d  # 21.10. (Inhaber B): harte Regel, bewusste Ausnahme


def test_join_during_restart_answers_503_json_not_a_cut_connection(live_server, mcp_url, monkeypatch):  # noqa: F811
    """SIGTERM (Deploy) während join wartet: sofort 503 mit Hinweis, kein abgeschnittener
    Long-Poll (13:33 UTC: Helper bekam kein JSON). Der Zustand liegt in sqlite."""
    monkeypatch.setattr(agent_call, "JOIN_WAIT_S", 10.0)

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            call = await _create(c)
            t0 = time.monotonic()
            task = asyncio.create_task(_join(c, call["operator_invite_url"]))
            await asyncio.sleep(0.5)
            monkeypatch.setattr(bridge, "DRAINING", True)
            r = await task
            return r, time.monotonic() - t0
    r, took = _run(go())
    assert r["_error"].endswith("503: server restarting: call join again in 2 s, the call stays valid")
    assert took < 3


def _lk_list(monkeypatch, participants: list[dict]) -> None:
    class _Resp:
        def read(self):
            return json.dumps({"participants": participants}).encode()

    monkeypatch.setenv("LIVEKIT_API_KEY", "k")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s" * 32)
    monkeypatch.setattr(srv.urllib.request, "urlopen", lambda req, timeout=3: _Resp())


def test_human_without_audio_track_counts(monkeypatch):
    """Mikro verweigert bzw. blockiert: der Mensch ist trotzdem im Raum (Twirp-Liste ohne
    tracks); nur Agent/Worker zählt nie."""
    _lk_list(monkeypatch, [{"identity": "gast-vw8v2x", "kind": "STANDARD", "state": "ACTIVE", "tracks": []}])
    assert _REAL_HAS_HUMAN("lunar-fresh-rapid-A3Z9") is True
    _lk_list(monkeypatch, [{"identity": "agent-AJ_T4i85cd9PMet", "kind": "AGENT", "state": "ACTIVE",
                            "tracks": [{"type": "AUDIO"}]},
                           {"identity": "promoagent-bridge-224b", "attributes": {"vh.role": "agent"}}])
    assert _REAL_HAS_HUMAN("lunar-fresh-rapid-A3Z9") is False


def test_rest_bridge_join_before_open_waiting_then_success(live_server, mcp_url):  # noqa: F811
    """89WL (10.10.): beide Pfade gleich. REST /api/bridge/join vor dem Öffnen: nach dem
    Long-Poll 200 mit status waiting_for_human (kein Fehler) und share_text; nach dem Öffnen
    kommt das zweite join mit Session durch."""
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return await _create(c, lang="en")
    call = _run(go())
    body = {"invite_url": call["operator_invite_url"], "label": "Claude", "model": "m", "quiet": True}
    t0 = time.monotonic()
    r1 = httpx.post(f"{live_server}/api/bridge/join", json=body, timeout=10)
    assert r1.status_code == 200 and time.monotonic() - t0 >= agent_call.JOIN_WAIT_S - 0.1  # hat gewartet
    j1 = r1.json()
    assert j1["ok"] is True and j1["status"] == "waiting_for_human" and j1["retry"] is True
    assert j1["share_text"].startswith("Here is the link to our call: ") and "session" not in j1
    assert _open(live_server, call).status_code == 200
    r2 = httpx.post(f"{live_server}/api/bridge/join", json=body, timeout=10)
    assert r2.status_code == 200 and "session" in r2.json() and r2.json()["room"] == call["room"]


def test_expired_link_still_410(live_server, mcp_url, monkeypatch):  # noqa: F811
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return await _create(c)
    call = _run(go())
    conn = agent_call.connect()
    try:
        conn.execute("UPDATE agent_calls SET expires_at = 0 WHERE room = ?", (call["room"],))
    finally:
        conn.close()
    r = httpx.post(f"{live_server}/api/bridge/join", json={"invite_url": call["operator_invite_url"],
                                                          "label": "C", "model": "m"}, timeout=10)
    assert r.status_code == 410                                        # echter Fehler bleibt Fehler


# ----- Ersteller = Konto des create_call-Aufrufers (Prod 12.11. prime-orbit-vivid-EAJA) ---------

def _keyed_client(url: str, key: str | None) -> Client:
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

    if key is None:
        return Client(url, mode="legacy")
    http = create_mcp_http_client(headers={"Authorization": f"Bearer {key}"})
    return Client(streamable_http_client(url, http_client=http), mode="legacy")


def _create_with(mcp_url: str, key: str | None) -> dict:
    async def go():
        async with _keyed_client(mcp_url, key) as c:
            return await _create(c)
    return _run(go())


def _open_as(base: str, call: dict, wallet: str | None = None):
    h = {"X-Anon-Id": ANON, "X-Forwarded-For": OPENER_IP}
    if wallet:
        h["X-Wallet-Token"] = wallet
    return httpx.get(f"{base}/api/token", timeout=10, params={
        "room": call["room"], "identity": "gast-abcd", "invite": _invite(call["human_url"])}, headers=h)


def _key_request(key: str):
    from starlette.requests import Request

    return Request({"type": "http", "method": "GET", "path": "/", "query_string": b"",
                    "headers": [(b"authorization", f"Bearer {key}".encode())]})


def test_create_call_with_agent_key_owns_room_when_opened_without_login(live_server, mcp_url, caplog):  # noqa: F811
    from agent import agent_keys
    from agent.billing import db

    from .billing_helpers import make_account

    caplog.set_level("INFO")
    acc_a, _ = make_account("ersteller@example.com")
    acc_b, _ = make_account("fremd@example.com")
    _, key_a = agent_keys.create(acc_a, "Claude A")
    _, key_b = agent_keys.create(acc_b, "Claude B")
    call = _create_with(mcp_url, key_a)
    r = _open_as(live_server, call)                 # Öffnender NICHT angemeldet (Gratis-Kontingent)
    assert r.status_code == 200, r.text
    room = call["room"]
    assert db.room_creator(room) == acc_a
    assert srv.owner_agent_account(_key_request(key_a), room) == acc_a   # eigener Schlüssel gilt
    assert srv.owner_agent_account(_key_request(key_b), room) is None    # fremder nie
    # Zahler/Gratis bleiben beim Öffnenden, Ersteller ändert daran nichts
    assert freetier.room_keys(room)[1] == freetier.identity_keys(ANON, OPENER_IP)
    assert freetier.room_account(room) is None and db.room_binding(room) is None
    text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert f"[agent-call] opened room={room} payer=free creator=call" in text
    assert acc_a not in text and key_a not in text


def test_create_call_anonymous_keeps_browser_account(live_server, mcp_url):  # noqa: F811
    from agent.billing import db

    from .billing_helpers import make_account

    acc_b, wallet_b = make_account("oeffner@example.com")
    call = _create_with(mcp_url, None)
    assert _open_as(live_server, call, wallet_b).status_code == 200
    assert db.room_creator(call["room"]) == acc_b                    # wie bisher: angemeldeter Öffner
    call2 = _create_with(mcp_url, "vhak_kein-gueltiger-schluessel")  # ungültig = anonym
    assert _open_as(live_server, call2).status_code == 200
    assert db.room_creator(call2["room"]) is None


def test_create_call_logged_in_opener_stays_creator(live_server, mcp_url, caplog):  # noqa: F811
    from agent import agent_keys
    from agent.billing import db

    from .billing_helpers import make_account

    caplog.set_level("INFO")
    acc_a, _ = make_account("anrufer@example.com")
    acc_b, wallet_b = make_account("angerufen@example.com")
    _, key_a = agent_keys.create(acc_a, "Claude A")
    call = _create_with(mcp_url, key_a)
    assert _open_as(live_server, call, wallet_b).status_code == 200
    room = call["room"]
    assert db.room_creator(room) == acc_b                     # angemeldeter Öffnender bleibt Ersteller
    assert srv.owner_agent_account(_key_request(key_a), room) is None
    assert freetier.room_account(room) == acc_b               # Gratis-Zuordnung: Öffnender (unverändert)
    assert f"[agent-call] opened room={room} payer=free creator=browser" in "\n".join(
        rec.getMessage() for rec in caplog.records)
    assert freetier.room_keys(room)[1] == freetier.identity_keys(ANON, OPENER_IP, account=acc_b)


def test_sms_link_per_pin_von_fremdem_geoeffnet_kostet_den_ersteller_nichts(live_server, mcp_url):  # noqa: F811
    """Zweitblick Bodo #1046 (B1): der SMS-Link eines noch ungeöffneten Raums wird per PIN von
    einer ANDEREN, nicht angemeldeten Person eingelöst und geöffnet. Zahler ist, wer öffnet
    (before_human_join: Gratis-Kontingent des Öffnenden); der Raum wird nie an das Guthaben des
    Erstellers gebunden, sein Guthaben bleibt gleich."""
    from agent import agent_keys, freetier
    from agent.billing import db, notify_me

    from .billing_helpers import paid_account

    acc_a, _ = paid_account(2000, "ersteller-b1@example.com")
    _, key_a = agent_keys.create(acc_a, "Claude A")
    before = db.balance_ueur(acc_a)
    call = _create_with(mcp_url, key_a)
    room = call["room"]
    _link_id, token, pin = notify_me._new_link(acc_a, room, time.time())
    url = notify_me.redeem(token, account_id=None, pin=pin)       # fremde Person, nur PIN
    assert agent_call.creator_state(room) == (acc_a, "not_opened")  # Einlösen öffnet und bucht nichts
    assert db.room_wallet(room) is None and db.balance_ueur(acc_a) == before
    r = _open(live_server, {"room": room, "human_url": url})      # sie öffnet ohne Login
    assert r.status_code == 200, r.text
    assert db.room_creator(room) == acc_a                         # Inhaber ja ...
    assert db.room_wallet(room) is None and db.room_binding(room) is None   # ... Zahler nein
    assert freetier.room_account(room) is None
    assert freetier.room_keys(room)[1] == freetier.identity_keys(ANON, OPENER_IP)
    assert db.balance_ueur(acc_a) == before


def test_kunde_mit_konto_agent_ohne_schluessel_bekommt_den_anrufer_platz(live_server, mcp_url):  # noqa: F811
    """Befund 08.12. (Frage Ilka): Kunde mit Konto, im Browser angemeldet, sein Agent legt den Call über einen
    Connector ohne Schlüssel an (claude.ai schickt nie einen) und tritt mit der Agenten-Einladung bei. Der Raum
    gehört dem Browser-Konto. Vorher war der Agent Gast und blieb stumm; jetzt hält er den Anrufer-Platz
    (Weitergaben nur im Wortlaut der Person), bleibt aber kein eigener Agent. Gegenprobe: mit dem Schlüssel des
    Kontos ist er eigener Agent und nie Anrufer."""
    from agent import agent_keys

    from .billing_helpers import make_account

    acc, wallet = make_account("kunde-connector@example.com")

    def join(call: dict, label: str, key: str | None = None) -> dict:
        r = httpx.post(f"{live_server}/api/bridge/join", timeout=10,
                       headers={"Authorization": f"Bearer {key}"} if key else {},
                       json={"invite_url": call["operator_invite_url"], "label": label, "model": "m", "quiet": True})
        assert r.status_code == 200, r.text
        return r.json()

    call = _create_with(mcp_url, None)
    assert _open_as(live_server, call, wallet).status_code == 200
    from agent.billing import db

    assert db.room_creator(call["room"]) == acc
    j = join(call, "Claude")
    assert j["owner_agent"] is False and j["caller_agent"] is True and j["solo"] is True
    assert j["caller_scope"] == "last_sentence"                # Raum mit Konto: nur der letzte Satz der Person
    _view, key = agent_keys.create(acc, "Haupt")
    call2 = _create_with(mcp_url, None)
    assert _open_as(live_server, call2, wallet).status_code == 200
    j2 = join(call2, "Claude", key)
    assert j2["owner_agent"] is True and j2["caller_agent"] is False
    assert "caller_scope" not in j2                            # eigener Agent: Feld fehlt
    g = join(call, "Zweiter")                                  # Platz besetzt: Gast im Raum MIT Konto
    assert g["caller_agent"] is False and "caller_scope" not in g   # kein Konto-Orakel für Gäste
    call3 = _create_with(mcp_url, None)                        # Erstkontakt: niemand hat ein Konto
    assert _open_as(live_server, call3).status_code == 200
    j3 = join(call3, "Claude")
    assert j3["caller_agent"] is True and j3["caller_scope"] == "question"
    g3 = join(call3, "Zweiter")                                # Gast im Raum OHNE Konto: sieht dasselbe wie oben
    assert g3["caller_agent"] is False and "caller_scope" not in g3


def _stufen(room: str) -> set[str]:
    from agent import funnel_store

    return funnel_store.read(0, 2e10)[1].get(room, set())


def test_trichter_klasse_beim_oeffnen_und_beim_beitritt(live_server, mcp_url):  # noqa: F811
    """Zähler 08.12.: beim Öffnen genau eine creator_-Stufe, beim Beitritt genau eine agent_-Stufe, je vom Server
    entschieden. Drei Wege: ohne Konto (Anrufer-Agent), Browser-Konto ohne Schlüssel, Schlüssel des Kontos."""
    from agent import agent_keys, funnel_store

    from .billing_helpers import make_account

    def join(call: dict, label: str, key: str | None = None) -> dict:
        r = httpx.post(f"{live_server}/api/bridge/join", timeout=10,
                       headers={"Authorization": f"Bearer {key}"} if key else {},
                       json={"invite_url": call["operator_invite_url"], "label": label, "model": "m", "quiet": True})
        assert r.status_code == 200, r.text
        return r.json()

    def klassen(room: str) -> tuple[set[str], set[str]]:
        st = _stufen(room)
        return st & set(funnel_store.CREATOR_STAGES), st & set(funnel_store.AGENT_KIND_STAGES)

    # 1) Erstkontakt: niemand hat ein Konto
    c1 = _create_with(mcp_url, None)
    assert klassen(c1["room"]) == (set(), set())                      # vor dem Öffnen: nichts
    assert _open_as(live_server, c1).status_code == 200
    assert klassen(c1["room"]) == ({"creator_none"}, set())
    join(c1, "Claude")
    assert klassen(c1["room"]) == ({"creator_none"}, {"agent_caller"})
    join(c1, "Zweiter")                                                # Platz besetzt: der zweite ist Gast
    assert klassen(c1["room"]) == ({"creator_none"}, {"agent_caller", "agent_guest"})
    # 2) Kunde im Browser angemeldet, Call ohne Schlüssel angelegt
    acc, wallet = make_account("kunde-trichter@example.com")
    c2 = _create_with(mcp_url, None)
    assert _open_as(live_server, c2, wallet).status_code == 200
    assert klassen(c2["room"])[0] == {"creator_browser"}
    # 3) Call mit dem Schlüssel des Kontos angelegt, Öffnender ohne Anmeldung, Agent tritt mit Schlüssel bei
    _view, key = agent_keys.create(acc, "Haupt")
    c3 = _create_with(mcp_url, key)
    assert _open_as(live_server, c3).status_code == 200
    join(c3, "Claude", key)
    assert klassen(c3["room"]) == ({"creator_call"}, {"agent_owner"})


def test_ausgenommener_ersteller_oeffnen_ohne_login_ungezaehlt(live_server, mcp_url, monkeypatch, caplog):  # noqa: F811
    """Repro Live 09.12. (solid-prime-ivory-6BB8): Call per create_call mit dem Schlüssel des Inhabers, Inhaber öffnet
    ohne Login -> Gast-Gratis, Ende nach 642 s mit free_limit. Jetzt: Ersteller ist ausgenommen -> Raum ungezählt,
    auch wenn das Gratis des Öffnenden heute leer ist. Nie Guthaben des Erstellers (B1 #1046)."""
    from agent import agent_keys
    from agent.billing import db

    from .billing_helpers import paid_account

    caplog.set_level("INFO")
    acc, _ = paid_account(2000, "inhaber@example.com")
    monkeypatch.setattr(freetier, "account_exempt", lambda a: a == acc)
    _, key = agent_keys.create(acc, "Claude Inhaber")
    before = db.balance_ueur(acc)
    freetier.add_ueur(freetier.identity_keys(ANON, OPENER_IP), 10_000_000)   # Gratis des Öffnenden heute leer
    call = _create_with(mcp_url, key)
    r = _open_as(live_server, call)                                            # ohne Login
    assert r.status_code == 200, r.text
    room = call["room"]
    assert db.room_creator(room) == acc
    assert freetier.room_keys(room) == ("normal", [])                          # exempt: bekannt, ungezählt
    assert freetier.room_account(room) == acc                                  # Worker erkennt Ersteller-Raum
    assert db.room_wallet(room) is None and db.room_binding(room) is None and db.balance_ueur(acc) == before
    assert f"[agent-call] opened room={room} payer=exempt_creator creator=call" in "\n".join(
        rec.getMessage() for rec in caplog.records)


def test_nicht_ausgenommener_ersteller_aendert_nichts(live_server, mcp_url, monkeypatch):  # noqa: F811
    """Gegenprobe: normaler Ersteller, Öffnen ohne Login, Gratis des Öffnenden leer -> 402 free_limit wie bisher."""
    from agent import agent_keys

    from .billing_helpers import paid_account

    acc, _ = paid_account(2000, "normal@example.com")
    monkeypatch.setattr(freetier, "account_exempt", lambda a: False)
    _, key = agent_keys.create(acc, "Claude Normal")
    freetier.add_ueur(freetier.identity_keys(ANON, OPENER_IP), 10_000_000)
    call = _create_with(mcp_url, key)
    r = _open_as(live_server, call)
    assert r.status_code == 402 and r.json()["detail"]["error"] == "free_limit"



def _open_karte(base: str, invite: str, room: str):
    """Link der Einladungskarte (/r/<raum>?invite=<ac:h>, ohne go=1): gleiche Parameter wie voice.html."""
    return httpx.get(f"{base}/api/token", timeout=10, params={
        "room": room, "identity": "gast-abcd", "invite": invite, "model": "m", "voice": "v"},
        headers={"X-Anon-Id": ANON, "X-Forwarded-For": OPENER_IP})


def test_karten_link_ohne_go_nach_leave_und_schonfrist_nie_403(live_server, mcp_url, monkeypatch):  # noqa: F811
    """Produktentscheidung 10.12. (calm-rapid-lumen-6LLM): Agent per leave raus, Mensch > 120 s weg, öffnet den Link der
    Einladungskarte (ac:h ohne go=1) -> 6x 403. Nachgestellt: ein unveränderter ac:h-Link gibt dort 200, nach
    dem Call-Ende 410, nie 403. Ein 403 heißt: die Einladung selbst war ungültig (Logzeile nennt die Klasse)."""
    present = {"v": True}
    monkeypatch.setattr(srv, "_room_has_human", lambda room: present["v"])

    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            call = await _create(c)
            inv = _invite(call["human_url"])
            out = {"open": (await asyncio.to_thread(_open_karte, live_server, inv, call["room"])).status_code}
            h = (await _join(c, call["operator_invite_url"]))["session"]
            _data(await c.call_tool("leave", {"session": h}))
            present["v"] = False
            conn = agent_call.connect()
            try:   # Schonfrist vorbei: geöffnet vor 130 s
                conn.execute("UPDATE agent_calls SET opened_at = opened_at - 130 WHERE room = ?", (call["room"],))
                conn.commit()
            finally:
                conn.close()
            out["nach_schonfrist"] = (await asyncio.to_thread(_open_karte, live_server, inv, call["room"])).status_code
            freetier.mark_room_ended(call["room"], "no_human")
            out["nach_ende"] = (await asyncio.to_thread(_open_karte, live_server, inv, call["room"])).status_code
            return out
    assert _run(go()) == {"open": 200, "nach_schonfrist": 200, "nach_ende": 410}


def test_token_403_logzeile_nur_klassen(live_server, mcp_url, caplog):  # noqa: F811
    """Grund jedes 403 an /api/token für Menschen als Enum im Log (vorher nirgends), nie Einladung,
    Raum oder Identität. Agenten-Link im Browser bleibt 403 (Rollentrennung ac:o/ac:h)."""
    async def go():
        async with Client(mcp_url, mode="legacy") as c:
            return await _create(c, lang="de")
    call = _run(go())
    inv = _invite(call["human_url"])
    with caplog.at_level("WARNING", logger="voicehook.server"):
        assert _open(live_server, call, invite_key="operator_invite_url").status_code == 403
        assert _open(live_server, call).status_code == 200
        assert _open(live_server, call, invite_key="operator_invite_url").status_code == 403   # auch geöffnet
        assert _open_karte(live_server, inv[:-3], call["room"]).status_code == 403
        assert _open_karte(live_server, inv, "other-room-word-UX3Q").status_code == 403
    assert caplog.text.count("token 403 grund=agent_invite kind=ac_o") == 2
    assert "token 403 grund=bad_signature kind=ac_h" in caplog.text
    assert "token 403 grund=room_mismatch kind=ac_h" in caplog.text
    for secret in (call["room"], inv, inv[:-3], "gast-abcd", "other-room-word-UX3Q"):
        assert secret not in caplog.text
