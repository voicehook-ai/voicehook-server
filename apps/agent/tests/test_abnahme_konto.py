"""Abnahme-Konto für R1 vorbereiten (Entscheidung Team 08.12., Weg B): BNetzA-Nummer, bestätigt, SMS frei.
Auflagen: Sicherung vorher, genau ein Konto, Zurücklesen, Rückweg, nie Nummer/Konto/Mail in der Ausgabe."""

from __future__ import annotations

import re
import sqlite3

import pytest

from agent import abnahme_konto as ak
from agent.billing import db, phone
from agent.tests.billing_helpers import make_account


@pytest.fixture
def state(monkeypatch, tmp_path):
    monkeypatch.setenv("VOICEHOOK_STATE_DIR", str(tmp_path))
    return tmp_path


def test_nummer_ist_aus_dem_bnetza_block_und_wird_angenommen():
    assert re.fullmatch(r"\+4917139200\d\d", ak.NUMMER)        # (0)171 39200 00 bis 99
    assert phone.normalize_phone(ak.NUMMER) == ak.NUMMER


def test_setzen_und_zurueck_nur_am_abnahme_konto(state, capsys):
    acc, _ = make_account("abnahme@voicehook.invalid")
    kunde, _ = make_account("kunde@example.com")
    phone.set_phone(kunde, "+491701234567")
    vorher = phone.get_prefs(kunde), phone.phone_state(kunde)
    assert ak.main(["setzen"]) == 0
    out = capsys.readouterr().out
    assert "stand: nummer=ja bestaetigt=ja sms_frei=ja nummer_ist_bnetza=ja" in out
    assert ak.NUMMER not in out and "3920000" not in out and acc not in out and "voicehook.invalid" not in out
    sicherungen = list(state.glob("billing.vor-abnahme-konto-*.sqlite"))
    assert len(sicherungen) == 1 and (sicherungen[0].stat().st_mode & 0o777) == 0o600
    with sqlite3.connect(str(sicherungen[0])) as c:            # die Sicherung ist der Stand VOR dem Schreiben
        assert c.execute("SELECT phone_e164 FROM accounts WHERE id = ?", (acc,)).fetchone()[0] is None
    assert (phone.get_prefs(kunde), phone.phone_state(kunde)) == vorher   # anderes Konto unberührt
    assert ak.main(["zurueck"]) == 0
    out = capsys.readouterr().out
    assert "stand: nummer=nein bestaetigt=nein sms_frei=nein" in out
    assert (phone.get_prefs(kunde), phone.phone_state(kunde)) == vorher


@pytest.mark.parametrize("mails", [[], ["a@voicehook.invalid", "b@voicehook.invalid"]])
def test_kein_oder_zwei_abnahme_konten_schreibt_nichts(state, capsys, mails):
    for m in mails:
        make_account(m)
    make_account("kunde@example.com")
    assert ak.main(["setzen"]) == 2 and ak.main(["zurueck"]) == 2
    assert f"{len(mails)} Konten" in capsys.readouterr().err
    assert list(state.glob("billing.vor-abnahme-konto-*")) == []
    conn = db.connect()
    try:
        assert conn.execute("SELECT COUNT(*) FROM accounts WHERE phone_e164 IS NOT NULL").fetchone()[0] == 0
    finally:
        conn.close()


@pytest.mark.parametrize("argv", [[], ["setzen", "x"], ["+491701234567"], ["SETZEN"], ["zurück"]])
def test_nur_die_zwei_festen_woerter(state, argv):
    make_account("abnahme@voicehook.invalid")
    assert ak.main(argv) == 2


def test_test_modus_erkennt_das_vorbereitete_konto(state, monkeypatch):
    """Zusammenspiel mit #1120: das vorbereitete Konto ist für notify_me ein Test-Konto."""
    from agent.billing import notify_me

    if not hasattr(notify_me, "is_test_account"):
        pytest.skip("#1120 noch nicht auf diesem Stand")
    acc, _ = make_account("abnahme@voicehook.invalid")
    ak.main(["setzen"])
    monkeypatch.setenv(notify_me.SMS_TEST_ACCOUNTS_ENV, acc)
    assert notify_me.is_test_account(acc)
