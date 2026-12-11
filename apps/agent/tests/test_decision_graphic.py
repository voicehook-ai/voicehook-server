"""Grafik an der Entscheidungskarte (Produktentscheidung 06.11.2026, Punchliste 1): optionales Feld `graphic`.

Ein Agent bettet bei einer komplexen Frage eine kleine Skizze ein: SVG-Text oder PNG als
data:image/png;base64,..., höchstens dm.GRAPHIC_MAX Bytes. Die Seite zeigt sie nur als <img> (kein
Script, nichts wird geladen); der Server prüft trotzdem streng und antwortet 422 statt still zu
bereinigen. Red-Team: Script, Event-Handler, foreignObject, Entitäten, externe href/url(), Links,
Animation (set/animate können href umbiegen), CSS-Ausdrücke, eingebettete data:-Bilder, andere
data:-Typen, falsches PNG, zu groß, kein Text. Seite (Theme-Farben, Bereinigung im Browser):
tests/e2e/decision_punch_ui.py.
"""

from __future__ import annotations

import base64

import pytest

from agent import decisions as dm
from agent.tests.test_decisions import _board

SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 60">'
       '<rect x="4" y="4" width="50" height="30" rx="6" fill="none" stroke="currentColor"/>'
       '<path d="M60 20h40" stroke="var(--vh-acc)" stroke-width="2"/>'
       '<text x="10" y="54" fill="currentColor" font-size="10">A vs B</text></svg>')
PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40).decode()


def test_svg_and_png_pass_and_reach_the_page():
    b, _ = _board()
    it, _o, _ = b.apply("op-a", "dev2", {"question": "Welche Variante?", "options": ["A", "B"], "graphic": SVG})
    assert it.graphic == SVG and it.public()["graphic"] == SVG
    it2, _o, _ = b.apply("op-a", "dev2", {"question": "Logo so lassen?", "graphic": PNG})
    assert it2.public()["graphic"] == PNG


def test_without_graphic_no_field_and_listing_never_carries_it():
    b, _ = _board()
    it, _o, _ = b.apply("op-a", "dev2", {"question": "Ohne Bild?"})
    assert "graphic" not in it.public()
    it2, _o, _ = b.apply("op-a", "dev2", {"question": "Mit Bild?", "graphic": SVG})
    assert "graphic" not in it2.listing("op-a", 0.0)   # Agenten-Liste bleibt klein (LIST_MAX_BYTES)


def test_update_sets_and_empty_string_removes():
    b, _ = _board()
    it, _o, _ = b.apply("op-a", "dev2", {"question": "Update?"})
    b.apply("op-a", "dev2", {"id": it.id, "graphic": SVG})
    assert it.graphic == SVG
    b.apply("op-a", "dev2", {"id": it.id, "graphic": ""})
    assert it.graphic is None and "graphic" not in it.public()


def test_persisted_and_restored():
    b, _ = _board()
    it, _o, _ = b.apply("op-a", "dev2", {"question": "Bleibt das Bild?", "graphic": SVG})
    b2, _ = _board()
    b2.load_dict(b.to_dict())
    assert b2.items[it.id].public()["graphic"] == SVG


def test_done_card_rejects_graphic():
    b, _ = _board()
    with pytest.raises(dm.DecisionError) as e:
        b.apply("op-a", "dev2", {"card_type": "done", "title": "Login-Fix ist jetzt live für alle",
                                 "summary": "x", "graphic": SVG})
    assert e.value.status == 422


EVIL = [
    '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><SCRIPT >alert(1)</SCRIPT></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><rect/onclick=alert(1) /></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><div>x</div></foreignObject></svg>',
    '<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x "y">]><svg>&x;</svg>',
    '<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><image href="https://evil.test/t.png"/></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><use xlink:href="https://evil.test/s.svg#a"/></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:url(https://evil.test/x)"/></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><style>@import url(//evil.test/x.css);</style></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><a href="#x"><text>klick</text></a></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><set attributeName="href" to="javascript:alert(1)"/></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><animate attributeName="x" values="0;9"/></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><rect style="width:expression(alert(1))"/></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><image href="data:image/png;base64,iVBORw0KGgo="/></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><iframe src="x"/></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><text>javascript:alert(1)</text></svg>',
    '<svg xmlns="http://www.w3.org/2000/svg"><text>a\x00b</text></svg>',
    '<html><svg></svg></html>',
    'hallo',
    'data:image/svg+xml;base64,' + base64.b64encode(b"<svg></svg>").decode(),
    'data:text/html;base64,PHNjcmlwdD4=',
    'data:image/png;base64,' + base64.b64encode(b"GIF89a....").decode(),
    'data:image/png;base64,@@@@',
    '<svg xmlns="http://www.w3.org/2000/svg">' + "<g/>" * 2000 + "</svg>",   # zu groß
]


@pytest.mark.parametrize("bad", EVIL)
def test_red_team_rejected_with_422(bad):
    b, _ = _board()
    with pytest.raises(dm.DecisionError) as e:
        b.apply("op-a", "dev2", {"question": "Böse Grafik?", "graphic": bad})
    assert e.value.status == 422
    assert not [i for i in b.items.values() if i.graphic]


@pytest.mark.parametrize("bad", [123, ["<svg/>"], {"svg": "x"}, True])
def test_wrong_type_rejected(bad):
    with pytest.raises(dm.DecisionError) as e:
        dm.check_request({"question": "Typ?", "graphic": bad})
    assert e.value.status == 422


def test_public_drops_oversized_restored_graphic():
    b, _ = _board()
    it, _o, _ = b.apply("op-a", "dev2", {"question": "Alter Stand?"})
    it.graphic = "<svg>" + "x" * (dm.GRAPHIC_MAX + 10) + "</svg>"   # z. B. von Hand in callstate
    assert "graphic" not in it.public()
