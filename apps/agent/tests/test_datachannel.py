# ruff: noqa: F811  (client/_env: Fixtures aus test_bridge)
"""Datenkanal zwischen Agenten (operator.data, /api/bridge/data|upload|file, 17.10.2026):
Senden, Adressierung, Empfang in `next`, Limits, Upload/Download-Auth, Ablauf."""

from __future__ import annotations

import base64
import json
import time

import pytest

from agent import bridge, context, datachannel
from agent import server as srv
from agent.tests.test_bridge import (  # noqa: F401  (_env: Bridge-Fixture mit FakeRoom)
    FakePacket,
    FakePart,
    FakeRoom,
    _call,
    _env,
    _h,
    _join,
    _wait,
    client,
)

OP_B = FakePart("op-b", attributes={"vh.role": "agent", "vh.name": "Bert", "vh.model": "gpt-5"})
OP_C = FakePart("op-c", attributes={"vh.role": "agent", "vh.name": "Cleo"})
WORKER = FakePart("voice-ai-1", kind=4, attributes={"vh.role": "agent"})
HUMAN = FakePart("host-user", kind=0)


@pytest.fixture(autouse=True)
def _multi_agent_opt_out(monkeypatch):
    """Ein-Agent-Modus (solo.py) ist seit 17.10. Default; diese Tests prüfen mehrere Agenten
    bzw. Sessions je Raum und schalten ihn ausdrücklich ab (VOICEHOOK_SOLO_DEFAULT=0)."""
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")


@pytest.fixture(autouse=True)
def _room(monkeypatch):
    FakeRoom.peers = [WORKER, HUMAN, OP_B, OP_C]
    monkeypatch.setattr(datachannel, "FILES", datachannel.FileStore())
    for k in ("VOICEHOOK_BRIDGE_FILE_MAX_BYTES", "VOICEHOOK_BRIDGE_ROOM_FILES_MAX_BYTES",
              "VOICEHOOK_BRIDGE_FILES_MAX_BYTES", "VOICEHOOK_BRIDGE_FILE_TTL_S"):
        monkeypatch.delenv(k, raising=False)
    yield


def _data_packets(room) -> list[tuple[dict, list | None]]:
    lp = room.local_participant
    return [(p, d) for (t, p), d in zip(lp.published, lp.dest, strict=True) if t == datachannel.TOPIC]


# ----- Senden + Adressierung -----------------------------------------------------------

def test_send_json_to_label_only_to_that_operator(client):
    j = _join(client, name="Anna")
    h = _h(j["session"])
    r = client.post("/api/bridge/data", headers=h, json={
        "to": "bert", "kind": "json", "payload": {"rows": [1, 2, 3]}, "name": "x.json",
        "mime": "application/json"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] and out["to"] == ["Bert"] and out["id"] and out["size"] == len(b'{"rows": [1, 2, 3]}')
    room = FakeRoom.instances[-1]
    [(pkt, dest)] = _data_packets(room)
    assert dest == ["op-b"]                              # nie Broadcast, nie Worker/Mensch
    assert pkt["kind"] == "json" and pkt["payload"] == {"rows": [1, 2, 3]}
    assert pkt["from"] == "Anna" and pkt["from_identity"] == j["identity"] and pkt["to"] == "bert"
    assert pkt["to_identities"] == ["op-b"]             # Empfänger prüft nur seine Identity
    assert pkt["name"] == "x.json" and pkt["mime"] == "application/json" and pkt["id"] == out["id"]
    # Log-Zeile für den Menschen: nur Metadaten
    s = bridge.REGISTRY.get(j["session"])
    line = s.activity_lines[-1]
    assert "Daten an Bert: x.json (19 B)" in line and "rows" not in line


def test_send_to_all_and_by_identity_and_own_id(client):
    j = _join(client)
    h = _h(j["session"])
    r = client.post("/api/bridge/data", headers=h, json={"to": "*", "kind": "text", "payload": "hallo",
                                                         "id": "msg-1"})
    assert r.status_code == 200, r.text
    assert r.json()["id"] == "msg-1" and sorted(r.json()["to"]) == ["Bert", "Cleo"]
    r = client.post("/api/bridge/data", headers=h, json={"to": "op-c", "kind": "text", "payload": "x"})
    assert r.status_code == 200 and r.json()["to"] == ["Cleo"]
    room = FakeRoom.instances[-1]
    dests = [d for _, d in _data_packets(room)]
    assert dests == [["op-b", "op-c"], ["op-c"]]
    assert "alle Agenten" in bridge.REGISTRY.get(j["session"]).activity_lines[-2]


def test_unknown_target_404_lists_labels_and_never_worker_or_human(client):
    j = _join(client)
    h = _h(j["session"])
    for to in ("Zora", "voice-ai-1", "host-user", j["identity"]):
        r = client.post("/api/bridge/data", headers=h, json={"to": to, "kind": "text", "payload": "x"})
        assert r.status_code == 404, (to, r.text)
        assert "Bert" in r.json()["detail"] and "Cleo" in r.json()["detail"]
    assert not _data_packets(FakeRoom.instances[-1])


def test_no_other_agent_404_and_ambiguous_label_409(client):
    FakeRoom.peers = [WORKER, HUMAN]
    j = _join(client)
    r = client.post("/api/bridge/data", headers=_h(j["session"]), json={"to": "*", "kind": "text", "payload": "x"})
    assert r.status_code == 404 and "no other agent" in r.json()["detail"]
    FakeRoom.peers = [WORKER, OP_B, FakePart("op-b2", attributes={"vh.role": "agent", "vh.name": "Bert"})]
    j = _join(client)
    r = client.post("/api/bridge/data", headers=_h(j["session"]), json={"to": "Bert", "kind": "text", "payload": "x"})
    assert r.status_code == 409 and "op-b2" in r.json()["detail"]


@pytest.mark.parametrize("body,status", [
    ({"kind": "xml", "payload": "x"}, 422),
    ({"kind": "text", "payload": {"a": 1}}, 422),
    ({"kind": "text"}, 422),
    ({"kind": "json"}, 422),
    ({"kind": "file", "payload": "!!kein base64!!"}, 422),
    ({"kind": "file", "payload": "aGFsbG8=", "file_id": "0" * 32}, 422),
    ({"kind": "text", "payload": "x", "file_id": "0" * 32}, 422),
    ({"kind": "file", "url": "https://evil.example/x.exe"}, 422),
    ({"kind": "file", "file_id": "f" * 32}, 404),
    ({"kind": "text", "payload": "x", "id": "bad id!"}, 422),
    ({"kind": "text", "payload": "x", "mime": "nicht mime"}, 422),
])
def test_validation(client, body, status):
    j = _join(client)
    r = client.post("/api/bridge/data", headers=_h(j["session"]), json={"to": "Bert", **body})
    assert r.status_code == status, r.text
    assert not _data_packets(FakeRoom.instances[-1])


def test_inline_limit_413_points_to_upload(client):
    j = _join(client)
    h = _h(j["session"])
    big = "a" * (bridge.MAX_PAYLOAD_BYTES + 1)
    r = client.post("/api/bridge/data", headers=h, json={"to": "Bert", "kind": "text", "payload": big})
    assert r.status_code == 413 and "/api/bridge/upload" in r.json()["detail"]
    ok = "a" * (bridge.MAX_PAYLOAD_BYTES - 400)
    assert client.post("/api/bridge/data", headers=h,
                       json={"to": "Bert", "kind": "text", "payload": ok}).status_code == 200
    [(pkt, _)] = _data_packets(FakeRoom.instances[-1])
    assert len(json.dumps(pkt, ensure_ascii=False).encode()) <= bridge.MAX_PAYLOAD_BYTES


def test_inline_file_base64(client):
    j = _join(client)
    raw = b"\x00\x01binary\xff"
    r = client.post("/api/bridge/data", headers=_h(j["session"]), json={
        "to": "Bert", "kind": "file", "payload": base64.b64encode(raw).decode(), "name": "../../etc/a.bin",
        "mime": "application/octet-stream"})
    assert r.status_code == 200, r.text
    [(pkt, _)] = _data_packets(FakeRoom.instances[-1])
    assert pkt["name"] == "a.bin" and pkt["size"] == len(raw) and pkt["encoding"] == "base64"
    assert base64.b64decode(pkt["payload"]) == raw


def test_raw_send_topic_not_allowed(client):
    """operator.data nie über /send (das wäre ein Broadcast an alle inkl. Browser)."""
    j = _join(client)
    r = client.post("/api/bridge/send", headers=_h(j["session"]),
                    json={"topic": "operator.data", "payload": {"kind": "text", "payload": "x"}})
    assert r.status_code == 400


def test_auth_and_ended(client):
    assert client.post("/api/bridge/data", json={"to": "*", "kind": "text", "payload": "x"}).status_code == 401
    j = _join(client)
    h = _h(j["session"])
    client.post("/api/bridge/leave", headers=h, json={})
    r = client.post("/api/bridge/data", headers=h, json={"to": "*", "kind": "text", "payload": "x"})
    assert r.status_code == 410


# ----- Empfang -----------------------------------------------------------------------

ME = "<me>"  # Platzhalter: wird im Test durch die Identity des Empfängers ersetzt


def _pkt(**kw) -> dict:
    return {"id": "m1", "from": "gefälscht", "from_identity": "x", "to": "Anna", "to_identities": [ME],
            "kind": "json", "payload": {"k": 1}, "ts": 1.0, **kw}


def _for(pkt: dict, ident: str) -> dict:
    out = dict(pkt)
    if isinstance(out.get("to_identities"), list):
        out["to_identities"] = [ident if x == ME else x for x in out["to_identities"]]
    return out


def test_receive_in_next_from_operator(client):
    j = _join(client, name="Anna")
    h = _h(j["session"])
    room = FakeRoom.instances[-1]
    me = j["identity"]
    _call(client, room.emit, "data_received", FakePacket(datachannel.TOPIC, _for(_pkt(name="r.json"), me), "op-b"))
    r = client.get("/api/bridge/next", headers=h, params={"timeout": 1}).json()
    assert r["type"] == "data" and r["from"] == "Bert" and r["from_identity"] == "op-b"  # Label aus dem Raum
    assert r["kind"] == "json" and r["payload"] == {"k": 1} and r["id"] == "m1" and r["name"] == "r.json"
    assert "addressed_to" not in r and "operators_said" not in r
    # an alle, per Identity
    _call(client, room.emit, "data_received", FakePacket(datachannel.TOPIC, _for(_pkt(to="*"), me), "op-c"))
    _call(client, room.emit, "data_received", FakePacket(datachannel.TOPIC, _for(_pkt(to=me), me), "op-c"))
    r1 = client.get("/api/bridge/next", headers=h, params={"timeout": 1}).json()
    r2 = client.get("/api/bridge/next", headers=h, params={"timeout": 1}).json()
    assert r1["type"] == r2["type"] == "data" and r1["from"] == "Cleo"


@pytest.mark.parametrize("sender,pkt", [
    ("host-user", _pkt()),                         # Mensch/Browser
    ("voice-ai-1", _pkt()),                        # Worker (kind 4)
    ("fremd-99", _pkt()),                          # nicht im Raum
    ("op-b", _pkt(to="Cleo", to_identities=["op-c"])),  # an jemand anderen
    ("op-b", _pkt(to_identities=None)),            # ohne aufgelöste Ziele (Label nie neu auflösen)
    ("op-b", _pkt(to="*", to_identities=["op-c"])),  # "*" zählt nicht, nur die Identity-Liste
    ("op-b", _pkt(kind="exe")),                    # unbekannter kind
    ("op-b", {"kind": "json", "to": "Anna"}),      # ohne payload/url
    ("op-b", {"id": "f", "to": "Anna", "kind": "file", "url": "https://evil.example/x", "file_id": "nope"}),
])
def test_receive_drops_foreign_or_not_for_me(client, sender, pkt):
    j = _join(client, name="Anna")
    room = FakeRoom.instances[-1]
    _call(client, room.emit, "data_received", FakePacket(datachannel.TOPIC, _for(pkt, j["identity"]), sender))
    r = client.get("/api/bridge/next", headers=_h(j["session"]), params={"timeout": 0.2}).json()
    assert r["type"] == "timeout"


@pytest.mark.parametrize("b_kw", [
    {"name": "Bert", "model": "opus-5.5"},              # Positivkontrolle: Chip == Join-Label
    {"name": "", "model": "gpt-5"},                     # ohne Label: Chip zeigt den Modellnamen
    {"name": "Bert (dev)", "model": "opus-5.5"},        # Klammern: Chip "Bert"
    {"name": "Claude", "model": "deepseek-v3"},         # Modell-Umbenennung: Chip "DeepSeek"
])
def test_roundtrip_by_chip_label_reaches_receiver(client, b_kw):
    """A sendet an das Chip-Label von B (wie es die 404-Liste zeigt), B bekommt es in `next`,
    auch wenn Chip-Label und Join-Label von B verschieden sind (Review 17.10.)."""
    FakeRoom.peers = [WORKER, HUMAN]  # ohne OP_B "Bert" (sonst 409 mehrdeutig)
    a = _join(client, name="Anna")
    b = _join(client, **b_kw)
    _, b_attrs = srv.operator_attrs(name=b_kw["name"], model=b_kw["model"])
    _, a_attrs = srv.operator_attrs(name="Anna", model="opus-5.5")
    peer_b, peer_a = FakePart(b["identity"], attributes=b_attrs), FakePart(a["identity"], attributes=a_attrs)
    ra, rb = FakeRoom.instances[-2], FakeRoom.instances[-1]
    ra.remote_participants[b["identity"]] = peer_b
    rb.remote_participants[a["identity"]] = peer_a
    chip = datachannel.op_label(peer_b)
    r = client.post("/api/bridge/data", headers=_h(a["session"]),
                    json={"to": chip, "kind": "text", "payload": "x"})
    assert r.status_code == 200, r.text
    [(pkt, dest)] = _data_packets(ra)
    assert dest == [b["identity"]] and pkt["to_identities"] == [b["identity"]]
    _call(client, rb.emit, "data_received", FakePacket(datachannel.TOPIC, pkt, a["identity"]))
    out = client.get("/api/bridge/next", headers=_h(b["session"]), params={"timeout": 1}).json()
    assert out["type"] == "data" and out["payload"] == "x" and out["from_identity"] == a["identity"]


def test_receive_file_url_is_rebuilt_from_file_id(client):
    j = _join(client, name="Anna")
    room = FakeRoom.instances[-1]
    fid = "a" * 32
    _call(client, room.emit, "data_received", FakePacket(datachannel.TOPIC, {
        "id": "f1", "to": "Anna", "to_identities": [j["identity"]], "kind": "file",
        "url": "https://evil.example/x", "file_id": fid,
        "size": 5, "name": "a.pdf"}, "op-b"))
    r = client.get("/api/bridge/next", headers=_h(j["session"]), params={"timeout": 1}).json()
    assert r["type"] == "data" and r["url"] == f"/api/bridge/file/{fid}" and r["size"] == 5
    assert "payload" not in r


# ----- Upload, Download, Ablauf ------------------------------------------------------

def _upload(client, sess: str, data: bytes, **params):
    return client.post("/api/bridge/upload", headers={**_h(sess), "content-type": "application/octet-stream"},
                       params=params, content=data)


def test_upload_send_download_same_room_only(client):
    a = _join(client, name="Anna")
    b = _join(client, name="Bea")
    other = _join(client, invite_url="https://voicehook.ai/r/other-room-ZZ99")
    blob = bytes(range(256)) * 100   # 25,6 KB > Paketlimit
    up = _upload(client, a["session"], blob, name="dump.bin", mime="application/x-test")
    assert up.status_code == 200, up.text
    u = up.json()
    assert u["size"] == len(blob) and u["url"] == f"/api/bridge/file/{u['file_id']}"
    assert 0 < u["expires_in"] <= datachannel.FILE_TTL_S and u["mime"] == "application/x-test"
    r = client.post("/api/bridge/data", headers=_h(a["session"]),
                    json={"to": "Bert", "kind": "file", "file_id": u["file_id"]})
    assert r.status_code == 200, r.text
    pkt = _data_packets(FakeRoom.instances[0])[-1][0]
    assert pkt["url"] == u["url"] and pkt["size"] == len(blob) and pkt["name"] == "dump.bin"
    assert "payload" not in pkt
    # auch über die URL statt file_id
    r = client.post("/api/bridge/data", headers=_h(a["session"]),
                    json={"to": "Bert", "kind": "file", "url": "https://voicehook.ai" + u["url"]})
    assert r.status_code == 200, r.text
    # Download: Session im selben Raum ja, fremder Raum / ohne Bearer nein (404 bzw. 401)
    d = client.get(u["url"], headers=_h(b["session"]))
    assert d.status_code == 200 and d.content == blob
    assert d.headers["content-type"] == "application/x-test"
    assert d.headers["x-content-type-options"] == "nosniff"
    assert d.headers["content-disposition"] == 'attachment; filename="dump.bin"'
    assert client.get(u["url"], headers=_h(other["session"])).status_code == 404
    assert client.get(u["url"]).status_code == 401
    hd = client.post("/api/bridge/upload", headers={**_h(a["session"]), "x-filename": "h.txt"}, content=b"x")
    assert hd.json()["name"] == "h.txt"
    assert client.get("/api/bridge/file/" + "0" * 32, headers=_h(b["session"])).status_code == 404
    # fremder Raum darf die file_id auch nicht verschicken
    r = client.post("/api/bridge/data", headers=_h(other["session"]),
                    json={"to": "Bert", "kind": "file", "file_id": u["file_id"]})
    assert r.status_code == 404


def test_upload_limits(client, monkeypatch):
    j = _join(client)
    monkeypatch.setenv("VOICEHOOK_BRIDGE_FILE_MAX_BYTES", "1000")
    monkeypatch.setenv("VOICEHOOK_BRIDGE_ROOM_FILES_MAX_BYTES", "1500")
    assert _upload(client, j["session"], b"x" * 1001).status_code == 413
    assert _upload(client, j["session"], b"").status_code == 422
    assert _upload(client, j["session"], b"x" * 900).status_code == 200
    r = _upload(client, j["session"], b"x" * 900)
    assert r.status_code == 413 and "this call" in r.json()["detail"]
    monkeypatch.setenv("VOICEHOOK_BRIDGE_ROOM_FILES_MAX_BYTES", "100000")
    monkeypatch.setenv("VOICEHOOK_BRIDGE_FILES_MAX_BYTES", "1500")
    assert _upload(client, j["session"], b"x" * 900).status_code == 413
    assert _upload(client, j["session"], b"x", mime="kaputt").status_code == 422


def test_upload_reserves_in_flight_bytes_and_limits_parallel(client, monkeypatch):
    """Speicher im Flug zählt gegen Raum-/Gesamtdeckel, max UPLOADS_PER_SESSION gleichzeitig
    (Review 17.10.: sonst viele parallele 10-MB-Puffer ohne Deckel)."""
    j = _join(client)
    s = bridge.REGISTRY.get(j["session"])
    monkeypatch.setenv("VOICEHOOK_BRIDGE_FILE_MAX_BYTES", "1000")
    monkeypatch.setenv("VOICEHOOK_BRIDGE_ROOM_FILES_MAX_BYTES", "1500")
    store = datachannel.FILES
    store.reserve(s.room_name, "other-op", 1000)          # ein fremder Upload läuft gerade
    r = _upload(client, j["session"], b"x" * 600)          # 1000 + 600 > 1500: schon vor dem Lesen 413
    assert r.status_code == 413 and "this call" in r.json()["detail"]
    store.release(s.room_name, "other-op", 1000)
    assert _upload(client, j["session"], b"x" * 600).status_code == 200  # Reservierung wieder frei
    assert store._inflight == {} and store._uploads == {}
    store.reserve(s.room_name, s.identity, 1)
    store.reserve(s.room_name, s.identity, 1)
    r = _upload(client, j["session"], b"x")                # dritter gleichzeitiger Upload
    assert r.status_code == 429 and "at once" in r.json()["detail"]
    store.release(s.room_name, s.identity, 1)
    store.release(s.room_name, s.identity, 1)
    assert _upload(client, j["session"], b"x").status_code == 200
    # Abbruch beim Lesen (zu groß ohne Content-Length) gibt die Reservierung frei
    monkeypatch.setenv("VOICEHOOK_BRIDGE_ROOM_FILES_MAX_BYTES", "100000")

    def chunks():
        yield b"x" * 800
        yield b"x" * 800
    r = client.post("/api/bridge/upload", headers=_h(j["session"]), content=chunks())
    assert r.status_code == 413
    assert store._inflight == {} and store._uploads == {}


def test_expired_files_purged_without_traffic():
    """Guard-Takt ruft FILES.purge: abgelaufene Daten verlassen den RAM auch ohne Upload/Download."""
    import inspect
    assert "datachannel.FILES.purge()" in inspect.getsource(bridge.guard)
    st = datachannel.FileStore()
    st.put("r", b"abc", name="", mime="", owner="o")
    st.purge(now=time.monotonic() + datachannel.file_ttl() + 1)
    assert len(st) == 0


def test_upload_mime_from_content_type_not_form(client):
    j = _join(client)
    r = client.post("/api/bridge/upload", headers={**_h(j["session"]), "content-type": "application/pdf"},
                    content=b"%PDF-1")
    assert r.json()["mime"] == "application/pdf"
    r = client.post("/api/bridge/upload", headers={**_h(j["session"]),
                                                   "content-type": "application/x-www-form-urlencoded"},
                    content=b"abc")
    assert r.json()["mime"] == "application/octet-stream"


def test_files_expire_with_ttl(client, monkeypatch):
    j = _join(client)
    monkeypatch.setenv("VOICEHOOK_BRIDGE_FILE_TTL_S", "0.2")
    u = _upload(client, j["session"], b"abc").json()
    assert client.get(u["url"], headers=_h(j["session"])).status_code == 200
    time.sleep(0.3)
    assert client.get(u["url"], headers=_h(j["session"])).status_code == 404
    assert len(datachannel.FILES) == 0


def test_files_gone_when_last_session_of_room_leaves(client):
    a = _join(client, name="A")  # zwei verschiedene Agenten (gleiches Label ersetzt)
    b = _join(client, name="B")
    u = _upload(client, a["session"], b"abc").json()
    client.post("/api/bridge/leave", headers=_h(a["session"]), json={})
    assert client.get(u["url"], headers=_h(b["session"])).status_code == 200  # b noch im Call
    client.post("/api/bridge/leave", headers=_h(b["session"]), json={})
    assert len(datachannel.FILES) == 0


def test_files_gone_when_room_deleted(client):
    a = _join(client, name="A")
    _join(client, name="B")
    _upload(client, a["session"], b"abc")
    room = FakeRoom.instances[0]
    _call(client, room.emit, "disconnected", "ROOM_DELETED")
    _wait(lambda: len(datachannel.FILES) == 0)  # b ist noch aktiv: Raum weg reicht
    assert bridge.REGISTRY.get(a["session"]).ended


def test_bridge_functions_list_data_and_upload_not_path_params():
    f = context.bridge_functions()
    assert "data" in f and "upload" in f and not any(x.startswith("{") for x in f)
