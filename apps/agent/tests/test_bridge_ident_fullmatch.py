"""Identität und Raumname der Bridge: ein Zeilenumbruch am Ende passt nicht (Hinweis Team 08.12., #216).

`re.match` mit `^…$` lässt in Python "abc\\n" durch, weil `$` auch vor einem abschließenden Zeilenumbruch
passt. Jetzt `fullmatch`."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from agent import bridge_routes as br


@pytest.mark.parametrize("ident", ["claude-1\n", "a\nb", "\n", "a b", "a/b"])
def test_identity_mit_zeilenumbruch_oder_fremdem_zeichen_400(ident):
    with pytest.raises(HTTPException) as e:
        br._identity(br.JoinRequest(room="tide-bright-calm-AB12", identity=ident))
    assert e.value.status_code == 400


@pytest.mark.parametrize("ident", ["claude-1", "a.b_c-9", "x" * 128])
def test_gueltige_identitaet_bleibt_gueltig(ident):
    assert br._identity(br.JoinRequest(room="tide-bright-calm-AB12", identity=ident)) == ident


@pytest.mark.parametrize("room", ["tide-bright-calm-AB12\n", "a\nb"])
def test_raum_mit_zeilenumbruch_400(room):
    with pytest.raises(HTTPException) as e:
        br._room_and_invite(br.JoinRequest(room=room))
    assert e.value.status_code == 400


def test_gueltiger_raum_bleibt_gueltig():
    assert br._room_and_invite(br.JoinRequest(room="tide-bright-calm-AB12"))[0] == "tide-bright-calm-AB12"
    assert br._room_and_invite(br.JoinRequest(invite_url="tide-bright-calm-AB12"))[0] == "tide-bright-calm-AB12"


def test_kein_match_mit_dollar_mehr_in_der_datei():
    from pathlib import Path

    src = Path(br.__file__).read_text(encoding="utf-8")
    assert "_IDENT_RE.match(" not in src and "_ROOM_RE.match(" not in src
