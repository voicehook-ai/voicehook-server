"""Karte XXXXXXXX (Nachprüfung Ilka/Bodo #1139): vh.lang und vh.listen_only teilen die Raum-Metadaten.

Verlorene Merges dürfen "Delta hört nur zu" nie ausschalten (fail-open im Kundentermin) und ein
ausgeschaltetes nie zurückbringen. Beide Schreiber laufen über roommeta.RoomMeta (Lock je Raum, Soll-Werte).
"""

from __future__ import annotations

import asyncio
import inspect
import json

from agent import worker
from agent.humanstate import listen_from_meta
from agent.roommeta import RoomMeta


class _Room:
    def __init__(self, metadata: str = "") -> None:
        self.metadata = metadata


def _meta(room: _Room, *, apply: bool):
    """write-Fake. apply=False: das Ereignis kommt (noch) nicht an, die lokale Kopie bleibt alt (Wettlauf)."""
    writes: list[str] = []

    async def write(meta: str) -> None:
        writes.append(meta)
        if apply:
            room.metadata = meta

    return RoomMeta(room, write=write), writes


def _lang(meta: str) -> str | None:
    return json.loads(meta).get("vh.lang")


def test_lang_write_keeps_listen_while_event_pending():
    """Inhaber schaltet "hört nur zu" an, die Kundin schaltet die Sprache, bevor das Ereignis da ist."""
    room = _Room('{"vh.lang":"de"}')
    rm, writes = _meta(room, apply=False)

    async def go():
        await rm.set_listen(True)
        await rm.set_lang("en")

    asyncio.run(go())
    assert listen_from_meta(writes[-1]) is True
    assert _lang(writes[-1]) == "en"


def test_listen_write_keeps_new_lang_while_event_pending():
    room = _Room('{"vh.lang":"de"}')
    rm, writes = _meta(room, apply=False)

    async def go():
        await rm.set_lang("en")
        await rm.set_listen(True)

    asyncio.run(go())
    assert _lang(writes[-1]) == "en" and listen_from_meta(writes[-1]) is True


def test_parallel_writers_both_survive():
    room = _Room('{"vh.lang":"de","vh.ac":1}')
    rm, writes = _meta(room, apply=False)

    async def go():
        await asyncio.gather(rm.set_listen(True), rm.set_lang("en"))

    asyncio.run(go())
    last = json.loads(writes[-1])
    assert last == {"vh.lang": "en", "vh.ac": 1, "vh.listen_only": 1}


def test_repair_sets_missing_listen_once():
    """Fremder Schreiber (z. B. server.py vh.solo) ersetzt die Metadaten ohne vh.listen_only."""
    room = _Room("")
    rm, writes = _meta(room, apply=True)

    async def go():
        await rm.set_listen(True)
        room.metadata = '{"vh.lang":"de","vh.solo":1}'       # Merge hat listen_only verloren
        assert await rm.repair() is True
        assert await rm.repair() is False                     # steht wieder: kein zweites Schreiben

    asyncio.run(go())
    assert len(writes) == 2
    assert json.loads(writes[-1]) == {"vh.lang": "de", "vh.solo": 1, "vh.listen_only": 1}
    assert rm.repairs == 1


def test_no_write_when_already_correct():
    room = _Room('{"vh.listen_only":1}')
    rm, writes = _meta(room, apply=True)                     # Worker-Neustart: Soll aus den Metadaten
    assert rm.listen_soll is True

    async def go():
        rm.on_metadata()
        await asyncio.sleep(0)
        return await rm.repair()

    assert asyncio.run(go()) is False
    assert writes == []


def test_off_never_revives_stale_listen():
    """Soll aus: ein veralteter lokaler Stand mit vh.listen_only=1 darf es nicht zurückbringen; aus steht ausdrücklich drin."""
    room = _Room('{"vh.lang":"de","vh.listen_only":1}')
    rm, writes = _meta(room, apply=False)                     # Ereignis zum Ausschalten noch unterwegs

    async def go():
        await rm.set_listen(False)
        await rm.set_lang("en")                               # lokale Kopie trägt noch listen_only=1

    asyncio.run(go())
    assert json.loads(writes[0])["vh.listen_only"] == "0"
    assert json.loads(writes[-1]) == {"vh.lang": "en", "vh.listen_only": "0"}
    assert listen_from_meta(writes[-1]) is False


def test_explicit_foreign_value_is_adopted_not_reverted():
    """Ein anderer Schreiber setzt ausdrücklich "0" bzw. 1: neuer Soll, kein Zurückdrehen, kein Schreiben."""
    room = _Room("")
    rm, writes = _meta(room, apply=True)

    async def go():
        await rm.set_listen(True)
        room.metadata = '{"vh.listen_only":"0"}'
        rm.on_metadata()
        await asyncio.sleep(0.01)
        assert rm.listen_soll is False
        room.metadata = '{"vh.listen_only":1}'
        rm.on_metadata()
        await asyncio.sleep(0.01)
        assert rm.listen_soll is True

    asyncio.run(go())
    assert len(writes) == 1


def test_two_jobs_different_soll_converge_without_loop():
    """Übergabe oder hängender alter Job: zwei RoomMeta auf demselben Raum mit verschiedenem Soll."""
    room = _Room('{"vh.lang":"de"}')
    writes: list[str] = []
    jobs: list[RoomMeta] = []

    async def write(meta: str) -> None:
        writes.append(meta)
        await asyncio.sleep(0)
        room.metadata = meta
        for j in jobs:                                        # LiveKit schickt das Ereignis an beide
            j.on_metadata()

    a, b = RoomMeta(room, write=write), RoomMeta(room, write=write)
    jobs += [a, b]

    async def go():
        await a.set_listen(True)
        await b.set_listen(False)
        for _ in range(20):
            await asyncio.sleep(0.005)
        n = len(writes)
        room.metadata = '{"vh.lang":"de","vh.solo":1}'        # fremder Schreiber verliert den Schlüssel
        for j in jobs:
            j.on_metadata()
        for _ in range(20):
            await asyncio.sleep(0.005)
        return n

    n = asyncio.run(go())
    assert n == 2                                             # keine Reparatur gegeneinander
    assert a.listen_soll == b.listen_soll is False            # konvergiert auf den letzten ausdrücklichen Wert
    assert len(writes) - n <= 2                               # nach Verlust: höchstens ein Schreiben je Job
    assert a.listen_soll == b.listen_soll
    assert "vh.listen_only" in json.loads(writes[-1])


def test_never_set_means_untouched():
    """Nie geschaltet (Soll unbekannt): keine Reparatur, kein Schreiben, Schlüssel bleibt wie er ist."""
    room = _Room('{"vh.lang":"de"}')
    rm, writes = _meta(room, apply=True)
    assert rm.listen_soll is None
    assert asyncio.run(rm.repair()) is False
    assert writes == []


def test_repair_no_loop_on_failing_write():
    room = _Room("")
    calls: list[str] = []

    async def write(meta: str) -> None:
        calls.append(meta)
        await asyncio.sleep(0.01)                             # Netz: andere Ereignisse kommen dazwischen
        if len(calls) > 1:
            raise RuntimeError("lk down")

    rm = RoomMeta(room, write=write)

    async def go():
        await rm.set_listen(True)                             # Ereignis kommt nie an
        results = await asyncio.gather(rm.repair(), rm.repair(), rm.repair())
        return results

    res = asyncio.run(go())
    assert res.count(True) == 0 and len(calls) == 2           # höchstens ein Reparaturversuch gleichzeitig


def test_worker_uses_one_writer_for_both_keys():
    src = inspect.getsource(worker)
    assert "room_meta = RoomMeta(ctx.room, write=_put_room_metadata)" in src
    assert "await room_meta.set_lang(call_lang.from_room_metadata(meta))" in src
    assert "await room_meta.set_listen(on)" in src
    assert 'ctx.room.on("room_metadata_changed", room_meta.on_metadata)' in src
    assert "merge_listen_meta(getattr(ctx.room" not in src
