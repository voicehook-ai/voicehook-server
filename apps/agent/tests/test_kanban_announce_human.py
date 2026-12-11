"""Kanban-Ansagen menschlich (Produktentscheidung 06.11.2026: "noch sehr maschinell, alles einzeln vorgelesen"):
sammeln, gruppieren je Agent und Art, Häppchen (höchstens drei Aussagen), "wartet" zuerst, Delta
formuliert, ohne LLM ein gruppierter Satz; keine Kartennummern im Sprechtext."""

from __future__ import annotations

import re

from agent import kanban_delta as kd

ACC = "acc-1"


class Store:
    def __init__(self) -> None:
        self.marked: list[list] = []

    def mark_announced(self, account, ids, at, by):  # noqa: ANN001, ANN201
        self.marked.append(list(ids))

    def states(self):  # noqa: ANN201
        return []


def _ev(eid: int, nr: int, to: str, who: str, title: str, *, frm: str | None = "beauftragt",
        at: float = 1.0, proof: dict | None = None, note: str = "", assignee: str | None = None) -> dict:
    return {"event_id": eid, "nr": nr, "from_state": frm, "to_state": to, "actor_kind": "agent",
            "actor_label": who, "at": at, "note": note, "proof": proof, "eta": None,
            "card": {"nr": nr, "title": title, "state": to, "assignee": assignee}}


def _ten() -> list[dict]:
    """10 Ereignisse von 2 Agenten: Timo 4x fertig, 1x wartet; Kolja 3x übernommen, 2x fertig."""
    evs = [_ev(1, 651, "beendet", "Timo", "Brave-Suche einbauen", frm="in_arbeit", at=1),
           _ev(2, 652, "beendet", "Timo", "Login PR 812 reparieren", frm="in_arbeit", at=2),
           _ev(3, 653, "beendet", "Timo", "Logs aufräumen", frm="in_arbeit", at=3),
           _ev(4, 654, "beendet", "Timo", "Tests für Ansage", frm="in_arbeit", at=4),
           _ev(5, 655, "in_arbeit", "Kolja", "Postfächer einrichten", at=5),
           _ev(6, 656, "in_arbeit", "Kolja", "Mail-Vorlagen", at=6),
           _ev(7, 657, "in_arbeit", "Kolja", "Kalender anbinden", at=7),
           _ev(8, 658, "beendet", "Kolja", "DNS prüfen", frm="in_arbeit", at=8),
           _ev(9, 659, "beendet", "Kolja", "SPF setzen", frm="in_arbeit", at=9),
           _ev(10, 660, "wartet", "Timo", "Preisseite freigeben", frm="in_arbeit", at=10)]
    return evs


def _ann(*, hub=None, human=True):  # noqa: ANN001, ANN202
    st, said, t = Store(), [], [100.0]
    ann = kd.Announcer(store=st, account=lambda: ACC, say=said.append, busy=lambda: False,
                       human=human, hub=hub, clock=lambda: t[0])
    return ann, said, st, t


def test_zehn_ereignisse_haeppchen_rest_folgt():
    ann, said, st, t = _ann()
    ann.offer(_ten())
    assert not ann.pump() and said == []                 # Sammelfenster läuft
    t[0] += kd.WINDOW_S
    assert ann.pump() and len(said) == 1
    first = said[0]
    assert len(re.findall(r"[.?!](?:\s|$)", first.replace(" Dazu gleich mehr.", ""))) <= 3   # ≤ 3 Aussagen
    assert first.startswith("Timo braucht deine Entscheidung zu Preisseite freigeben.")       # Vorrang
    assert "Timo hat vier Sachen abgeschlossen, unter anderem Brave-Suche einbauen." in first
    assert "Kolja hat zwei Sachen abgeschlossen" in first
    assert first.endswith("Dazu gleich mehr.")
    assert sorted(st.marked[0]) == [1, 2, 3, 4, 8, 9, 10]   # announced_at nur für Gesagtes
    assert not ann.pump()                                 # nächste Pause erst nach dem Abstand
    t[0] += kd.CHUNK_GAP_S
    assert ann.pump() and said[1] == "Kolja hat drei Sachen übernommen, unter anderem Postfächer einrichten."
    assert sorted(st.marked[1]) == [5, 6, 7]
    assert not ann.pump() and len(said) == 2              # alles gesagt, nichts doppelt


def test_keine_ziffern_im_sprechtext():
    ann, said, _st, t = _ann()
    evs = _ten()
    evs[0]["proof"] = {"kind": "pr", "value": "640"}
    ann.offer(evs)
    t[0] += kd.WINDOW_S
    ann.pump()
    t[0] += kd.CHUNK_GAP_S
    ann.pump()
    assert len(said) == 2
    for line in said:
        assert not re.search(r"\d", line), line
        assert "Karte" not in line


def test_wartet_hat_vorrang_auch_wenn_spaeter():
    ann, said, _st, t = _ann()
    evs = [_ev(i, 700 + i, "beendet", f"Agent{chr(64 + i)}", f"Aufgabe {chr(64 + i)}", frm="in_arbeit", at=i)
           for i in range(1, 5)]
    evs.append(_ev(9, 709, "wartet", "Kolja", "Budget freigeben", frm="in_arbeit", at=99))
    ann.offer(evs)
    t[0] += kd.WINDOW_S
    assert ann.pump()
    assert said[0].startswith("Kolja braucht deine Entscheidung zu Budget freigeben.")


def test_fallback_gruppiert_und_einzeln_mit_kurzem_beleg():
    g = kd.group_events([(1, _ev(1, 5, "beendet", "Timo", "Brave-Suche", frm="in_arbeit",
                                 proof={"kind": "live", "value": "https://x"}), "done")])
    assert kd.chunk_text(g, False) == "Timo ist fertig mit Brave-Suche, das ist schon live."
    g = kd.group_events([(1, _ev(1, 5, "in_arbeit", "Kolja", "Postfächer"), "picked"),
                         (2, _ev(2, 6, "in_arbeit", "Kolja", "Mails"), "picked")])
    assert kd.chunk_text(g, False) == "Kolja hat zwei Sachen übernommen, unter anderem Postfächer."
    orphan = _ev(3, 7, "in_arbeit", "", "Kalender", note="verwaist", assignee="Remo")
    assert kd.chunk_text(kd.group_events([(3, orphan, "orphaned")]), False) == "Remo ist weg, Kalender ist jetzt verwaist."
    assert kd.chunk_text(g, True) == "Kolja took on two things, including Postfächer."


def test_delta_formuliert_ueber_knotenpunkt():
    calls: list[tuple] = []
    ann, said, st, t = _ann(hub=lambda k, txt, i: calls.append((k, txt, i)) or True)
    ann.offer(_ten())
    t[0] += kd.WINDOW_S
    assert ann.pump() and said == [] and len(calls) == 1
    key, text, i = calls[0]
    assert key == "kanban 1,10,2,3,4,8,9"                  # je Häppchen eindeutig (hub dedupliziert)
    assert text.startswith("Timo braucht deine Entscheidung")   # Text für delta.notice
    assert i.startswith("[Status-Takt 2]")                 # eigener Delta-Turn, höchstens zwei Sätze
    assert "- Timo: eine Sache(n) wartet auf die Entscheidung des Nutzers (Preisseite freigeben)" in i
    assert "Keine Kartennummern" in i and "gleich noch mehr" in i
    assert not re.search(r"\b6\d\d\b", i)                  # keine Kartennummern in den Daten
    assert sorted(st.marked[0]) == [1, 2, 3, 4, 8, 9, 10]


def test_knotenpunkt_aus_oder_fehler_faellt_auf_gruppensatz():
    def boom(*_a):  # noqa: ANN002, ANN202
        raise RuntimeError("kein LLM")

    for hub in (lambda *_a: False, boom, None):            # aus (#852 Schalter), Fehler, fehlt
        ann, said, _st, t = _ann(hub=hub)
        ann.offer(_ten()[:2])
        t[0] += kd.WINDOW_S
        assert ann.pump() and said == ["Timo hat zwei Sachen abgeschlossen, unter anderem Brave-Suche einbauen."]


def test_gast_und_rede_sperren_weiter():
    st, said, flag = Store(), [], {"busy": True, "guest": False}
    ann = kd.Announcer(store=st, account=lambda: ACC, say=said.append, busy=lambda: flag["busy"],
                       guest_listening=lambda: flag["guest"], human=True, clock=lambda: 1e6)
    ann.offer(_ten()[:1])
    ann._first_at = 0.0
    assert not ann.pump() and st.marked == []              # nie über laufende Rede
    flag.update(busy=False, guest=True)
    assert not ann.pump() and st.marked == []              # Gast-Agent im Raum: nicht vorlesen
    flag["guest"] = False
    assert ann.pump() and st.marked == [[1]]


def test_schalter_aus_altes_verhalten(monkeypatch):
    monkeypatch.setenv(kd.HUMAN_FLAG, "0")
    assert not kd.human_on()
    monkeypatch.delenv(kd.HUMAN_FLAG)
    assert kd.human_on()                                   # Standard an
    ann, said, _st, _t = _ann(human=False)
    ann.offer(_ten()[:2])
    assert ann.pump()                                      # kein Fenster, alles in einer Äußerung
    assert said == ["Karte 651 ist fertig. Karte 652 ist fertig."]
