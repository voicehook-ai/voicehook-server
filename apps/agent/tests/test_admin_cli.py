"""vh-admin credit: Gutschrift per Server-CLI (Produktentscheidung 20.10.2026, keine Browser-Admin-Seite).

Vorschau maskiert, Rückfrage y/N, gleiche Limits und Idempotenz wie POST /api/admin/credit
(gemeinsamer Kern agent.billing.admin_credit), append-only admin_credits, Gutschrift-Mail
(Resend gemockt), nie eine Klartext-Adresse in der Ausgabe."""

from __future__ import annotations

import os

import pytest

from agent import admin_cli
from agent.billing import db, mail

from .billing_helpers import make_account
from .test_billing import _env as _billing_env  # noqa: F401  (Stripe/LiveKit-Env, autouse)

MAIL = "dora.muster@example.org"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("VOICEHOOK_ADMIN_CREDIT_MAX_EUR", raising=False)
    monkeypatch.delenv("VOICEHOOK_ADMIN_CREDIT_DAILY_MAX_EUR", raising=False)
    monkeypatch.delenv("VH_ENV_FILE", raising=False)


@pytest.fixture
def outbox(monkeypatch):
    sent: list[tuple[str, dict]] = []
    monkeypatch.setenv("RESEND_SENDING_API_KEY", "re_test_sending_do_not_use")
    monkeypatch.setattr(mail, "send", lambda to, msg, **k: sent.append((to, msg)))
    return sent


@pytest.fixture
def target():
    acc, _wallet = make_account(MAIL)
    return acc


def _run(capsys, monkeypatch, args, answer: str | None = "y"):
    asked: list[str] = []

    def fake_input(prompt=""):
        asked.append(prompt)
        if answer is None:
            raise EOFError
        return answer

    monkeypatch.setattr("builtins.input", fake_input)
    rc = admin_cli.main(args)
    out = capsys.readouterr()
    return rc, out.out + out.err, asked


def _credits() -> list:
    conn = db.connect()
    try:
        return conn.execute("SELECT * FROM admin_credits").fetchall()
    finally:
        conn.close()


def test_preview_is_masked_then_books_and_mails(capsys, monkeypatch, target, outbox):
    rc, out, asked = _run(capsys, monkeypatch,
                          ["credit", "--account", target, "--eur", "20", "--reason", "Willkommensgutschrift"])
    assert rc == 0, out
    assert len(asked) == 1 and "y/N" in asked[0]
    assert "20,00 EUR" in out and "d***@e***.org" in out and target in out and "Willkommensgutschrift" in out
    assert MAIL not in out and "dora" not in out and "example.org" not in out
    assert db.balance_ueur(target) == 2000 * 10_000
    rows = _credits()
    assert len(rows) == 1 and rows[0]["amount_cents"] == 2000 and rows[0]["target_account_id"] == target
    assert rows[0]["admin_account_id"].startswith("cli:") and rows[0]["ip"].startswith("cli:")
    assert len(outbox) == 1 and outbox[0][0] == MAIL
    assert outbox[0][1]["subject"] == "voicehook: Gutschrift über 20,00 €"
    assert "Mail" in out and "gesendet" in out


def test_lookup_by_email_is_masked_too(capsys, monkeypatch, target, outbox):
    rc, out, _ = _run(capsys, monkeypatch,
                      ["credit", "--email", MAIL.upper(), "--eur", "5,50", "--reason", "Kulanz"])
    assert rc == 0, out
    assert MAIL not in out and MAIL.upper() not in out and "d***@e***.org" in out
    assert db.balance_ueur(target) == 550 * 10_000


@pytest.mark.parametrize("answer", ["", "n", "N", "nein", "yes please", None])
def test_anything_but_y_aborts_without_booking_or_mail(capsys, monkeypatch, target, outbox, answer):
    rc, out, _ = _run(capsys, monkeypatch,
                      ["credit", "--account", target, "--eur", "20", "--reason", "Willkommensgutschrift"],
                      answer=answer)
    assert rc == 1 and "Abgebrochen" in out
    assert db.balance_ueur(target) == 0 and _credits() == [] and outbox == []


def test_yes_flag_skips_prompt(capsys, monkeypatch, target, outbox):
    rc, out, asked = _run(capsys, monkeypatch,
                          ["credit", "--account", target, "--eur", "1", "--reason", "Test", "--yes"], answer=None)
    assert rc == 0, out
    assert asked == [] and db.balance_ueur(target) == 100 * 10_000


def test_same_command_twice_books_and_mails_once(capsys, monkeypatch, target, outbox):
    args = ["credit", "--account", target, "--eur", "20", "--reason", "Willkommensgutschrift", "--yes"]
    assert _run(capsys, monkeypatch, args)[0] == 0
    rc, out, _ = _run(capsys, monkeypatch, args)
    assert rc == 0 and "bereits gebucht" in out.lower()
    assert db.balance_ueur(target) == 2000 * 10_000 and len(_credits()) == 1 and len(outbox) == 1


def test_explicit_request_id_conflict(capsys, monkeypatch, target, outbox):
    base = ["credit", "--account", target, "--request-id", "cli-test-0001-abcd", "--reason", "Kulanz", "--yes"]
    assert _run(capsys, monkeypatch, base + ["--eur", "2"])[0] == 0
    rc, out, _ = _run(capsys, monkeypatch, base + ["--eur", "3"])
    assert rc != 0 and "conflict" in out
    assert db.balance_ueur(target) == 200 * 10_000 and len(outbox) == 1


@pytest.mark.parametrize("eur", ["0", "-5", "50.01", "51", "1.234", "abc", "nan", "inf", ""])
def test_amount_limits_same_as_web(capsys, monkeypatch, target, outbox, eur):
    rc, _out, asked = _run(capsys, monkeypatch,
                           ["credit", "--account", target, "--eur", eur, "--reason", "Kulanz"])
    assert rc != 0 and asked == [] and _credits() == [] and outbox == []


def test_per_credit_cap_from_env(capsys, monkeypatch, target, outbox):
    monkeypatch.setenv("VOICEHOOK_ADMIN_CREDIT_MAX_EUR", "10")
    assert _run(capsys, monkeypatch, ["credit", "--account", target, "--eur", "11", "--reason", "Kulanz"])[0] != 0
    assert _run(capsys, monkeypatch, ["credit", "--account", target, "--eur", "10", "--reason", "Kulanz"])[0] == 0


def test_daily_cap_shared_with_web(capsys, monkeypatch, target, outbox):
    monkeypatch.setenv("VOICEHOOK_ADMIN_CREDIT_DAILY_MAX_EUR", "30")
    ok = _run(capsys, monkeypatch, ["credit", "--account", target, "--eur", "20", "--reason", "Eins", "--yes"])
    assert ok[0] == 0
    rc, out, _ = _run(capsys, monkeypatch, ["credit", "--account", target, "--eur", "20", "--reason", "Zwei", "--yes"])
    assert rc != 0 and "daily_cap" in out
    assert db.balance_ueur(target) == 2000 * 10_000 and len(outbox) == 1


def test_reason_required(capsys, monkeypatch, target, outbox):
    for reason in ["", "  ", "ab", "x" * 201]:
        rc, _o, asked = _run(capsys, monkeypatch, ["credit", "--account", target, "--eur", "1", "--reason", reason])
        assert rc != 0 and asked == []
    assert _credits() == []


def test_unknown_or_unverified_target(capsys, monkeypatch, outbox):
    rc, out, asked = _run(capsys, monkeypatch, ["credit", "--account", "acc_nope", "--eur", "1", "--reason", "Kulanz"])
    assert rc != 0 and asked == [] and "nicht gefunden" in out
    rc, out, asked = _run(capsys, monkeypatch,
                          ["credit", "--email", "nobody@example.org", "--eur", "1", "--reason", "Kulanz"])
    assert rc != 0 and asked == [] and "nobody@example.org" not in out


def test_exactly_one_target(capsys, monkeypatch, target):
    with pytest.raises(SystemExit):
        admin_cli.main(["credit", "--account", target, "--email", MAIL, "--eur", "1", "--reason", "Kulanz"])
    with pytest.raises(SystemExit):
        admin_cli.main(["credit", "--eur", "1", "--reason", "Kulanz"])
    assert MAIL not in capsys.readouterr().err


def test_mail_failure_is_reported_but_booking_stays(capsys, monkeypatch, target):
    monkeypatch.setenv("RESEND_SENDING_API_KEY", "re_test_sending_do_not_use")

    def boom(to, msg, **k):
        raise mail.MailError(f"resend 500 for {to}")

    monkeypatch.setattr(mail, "send", boom)
    rc, out, _ = _run(capsys, monkeypatch,
                      ["credit", "--account", target, "--eur", "1", "--reason", "Kulanz", "--yes"])
    assert rc == 0 and "nicht gesendet" in out and MAIL not in out
    assert db.balance_ueur(target) == 100 * 10_000


def test_env_file_loaded_without_overriding(tmp_path, capsys, monkeypatch, target, outbox):
    env = tmp_path / ".env"
    env.write_text("# c\nVOICEHOOK_ADMIN_CREDIT_MAX_EUR='5'\nVOICEHOOK_PUBLIC_URL=https://other.test\n")
    monkeypatch.setenv("VH_ENV_FILE", str(env))
    try:
        rc, _o, _ = _run(capsys, monkeypatch, ["credit", "--account", target, "--eur", "6", "--reason", "Kulanz"])
        assert rc != 0 and os.environ["VOICEHOOK_ADMIN_CREDIT_MAX_EUR"] == "5"
        assert os.environ["VOICEHOOK_PUBLIC_URL"] == "https://vh.test"
    finally:
        os.environ.pop("VOICEHOOK_ADMIN_CREDIT_MAX_EUR", None)


@pytest.mark.parametrize(("cents", "text"), [(2000, "20,00 EUR"), (5, "0,05 EUR"), (-150, "-1,50 EUR"), (0, "0,00 EUR")])
def test_eur_format_handles_negative_balance(cents, text):
    assert admin_cli._eur(cents) == text
