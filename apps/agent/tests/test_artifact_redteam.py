"""Red-Team der Artefakt-Karten (Produktentscheidung 22.10.2026, Karte 188): PDF, CSV, Markdown im Call.

Böse Beispieldateien liegen unter tests/fixtures/artifact_redteam/ (klein, byte-genau) oder werden
hier erzeugt (Flate-Bombe, 2-MB-CSV, ReDoS-Markdown). Abgedeckt (Fund-IDs aus dem Red-Team):
  CSV-1  Download entschärft Formeln (= + - @ Tab CR, auch nach BOM/Leerzeichen/Quote, auch in
         späteren Spalten und nach einem fremden Trennzeichen), Zahlen bleiben; /api/bridge/file auch
  CSV-2  Server: harte Zeilen- und Spaltengrenze (Browser-Teil: js/artifact_redteam.test.cjs)
  PDF-01 Flate-Bombe (auch doppelt gepackt) und zu viele Seiten werden beim Upload abgelehnt
  PDF-02 Magic Bytes strikt am Dateianfang (kein Leerraum-Polyglot)
  PDF-03 PDF nie inline: immer Anhang, Anzeige nur über pdf.js im Canvas
  ZG-1   Signatur der Datei-URL nie im Access-Log, Datei-Antwort ohne Referrer und ohne Cache;
         Datei weg mit dem Call-Ende
  ZG-2   /api/card/file und /api/card/image prüfen den Bearer VOR dem Body (401 statt 422)
  ZG-3   ohne INVITE_SECRET keine fälschbare Standard-Signatur
Browser-Logik (Markdown-ReDoS, Linkify, CSV-Parser-Deckel, Bidi-Namen) läuft über node --test
in js/artifact_redteam.test.cjs; E2E headless: tests/e2e/artifact_redteam_ui.py.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import os
import re
import shutil
import subprocess
import zlib
from pathlib import Path

import pytest

from agent import bridge, callstate, cards
from agent import bridge_routes as br
from agent import helper_hub as helpers

from .test_bridge import FakeRoom, _env, _h, _join, client  # noqa: F401
from .test_helper_access import _cli_jwt

ROOT = Path(__file__).resolve().parents[3]
FIX = Path(__file__).parent / "fixtures" / "artifact_redteam"
JS_TEST = Path(__file__).parent / "js" / "artifact_redteam.test.cjs"
DANGER = ("=", "+", "-", "@", "\t", "\r")
NUM = re.compile(r"^[+-]?\d+([.,]\d+)?$")


def _fx(name: str) -> bytes:
    return (FIX / name).read_bytes()


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


@pytest.fixture(autouse=True)
def _iso(monkeypatch):
    monkeypatch.setenv("VOICEHOOK_SOLO_DEFAULT", "0")
    monkeypatch.setattr(FakeRoom, "metadata", "", raising=False)
    monkeypatch.setattr(bridge, "ACTIVITY_PUBLISH_S", 0)
    monkeypatch.setattr(helpers, "HUBS", helpers.Hubs())
    monkeypatch.setattr(helpers, "_room_ended", lambda room: None)
    monkeypatch.setattr(cards, "ACKS", cards.AckWaiter())
    monkeypatch.setattr(cards, "FETCHES", cards.FetchWaiter())
    monkeypatch.setattr(cards, "IMAGES", cards.ImageStore())
    br._CARD_IMAGE_SENDS.clear()


def _show(client, kind: str, data: bytes, name: str):  # noqa: F811
    j = _join(client)
    r = client.post("/api/bridge/show", headers=_h(j["session"]), json={"kind": kind, "data": _b64(data), "name": name})
    return j, r


def _card(client, kind: str, data: bytes, name: str) -> dict:  # noqa: F811
    _, r = _show(client, kind, data, name)
    assert r.status_code == 200, r.text
    return [p for t, p in FakeRoom.instances[-1].local_participant.published if t == cards.TOPIC][-1]


def _cells(text: str, sep: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text, newline=""), delimiter=sep))


def _lead(cell: str) -> str:
    """Erstes Zeichen, wie eine Tabellenkalkulation es sieht (BOM, Leerzeichen, Quote davor)."""
    s = cell.lstrip("﻿ \"")
    return s[:1]


def _assert_defused(text: str, sep: str) -> None:
    for row in _cells(text, sep):
        for cell in row:
            if NUM.match(cell.strip()):
                continue
            assert _lead(cell) not in DANGER, f"Formel im Download: {cell!r}"
            for other in ";,\t":
                for part in cell.split(other)[1:]:
                    p = part.lstrip(" \"")
                    assert NUM.match(p.strip()) or p[:1] not in DANGER, f"Formel nach {other!r}: {cell!r}"


# ---- CSV-1: Formel-Injection beim Download -------------------------------------------- #
def test_csv_download_defuses_formulas(client):  # noqa: F811
    evil = _fx("formula_injection.csv") + b"kontrolle;-5;+3,2\n"
    card = _card(client, "csv", evil, "leads.csv")
    d = client.get(card["url"] + "&dl=1")
    assert d.status_code == 200 and d.headers["content-disposition"].startswith("attachment;")
    assert d.headers["content-type"].startswith("text/csv")
    assert d.content != evil, "Download liefert die bösen Bytes unverändert"
    text = d.content.decode("utf-8")
    _assert_defused(text, ";")
    rows = _cells(text, ";")
    assert rows[0] == ["name", "wert", "notiz"]
    assert rows[1][0].startswith("'=HYPERLINK(")          # entschärft, Inhalt sonst erhalten
    assert rows[-1] == ["kontrolle", "-5", "+3,2"]           # Positivkontrolle: Zahlen bleiben
    dde = next(r for r in rows if r[0] == "x")
    assert dde[1].startswith("'=DDE(")                       # spätere Spalte auch
    assert any(r[0] == "'\t'=1+1" for r in rows)            # Tab am Anfang: auch für ein Tab-Import sicher


def test_csv_download_bom_and_foreign_separator(client):  # noqa: F811
    d = client.get(_card(client, "csv", _fx("bom_formula.csv"), "bom.csv")["url"] + "&dl=1")
    assert d.content.startswith(b"\xef\xbb\xbf")             # BOM bleibt (Excel erkennt UTF-8)
    text = d.content.decode("utf-8-sig")
    _assert_defused(text, ";")
    assert _cells(text, ";")[0][0] == "'=1+1"
    # Komma-Datei, aber deutsches Excel trennt an ';': "x;=1+1" wäre dort eine Formel
    evil = b"a,b\nx;=1+1,  @SUM(1),\" =2\"\r\n"
    d = client.get(_card(client, "csv", evil, "komma.csv")["url"] + "&dl=1")
    text = d.content.decode("utf-8")
    _assert_defused(text, ",")
    assert "\r\n" in text                                    # Zeilenende erhalten


def test_csv_view_is_raw_text_not_a_download(client):  # noqa: F811
    """Ohne dl=1 holt die Call-Seite den Originaltext für die Anzeige: text/plain, nie als
    .csv-Anhang (sonst öffnet ein Direktaufruf die ungefilterte Datei in Excel)."""
    evil = _fx("formula_injection.csv")
    g = client.get(_card(client, "csv", evil, "leads.csv")["url"])
    assert g.status_code == 200 and g.content == evil
    assert g.headers["content-type"].startswith("text/plain")
    assert not g.headers["content-disposition"].startswith("attachment")
    assert "sandbox" in g.headers["content-security-policy"] and g.headers["x-content-type-options"] == "nosniff"


def test_bridge_file_csv_defused(client):  # noqa: F811
    j = _join(client)
    evil = _fx("formula_injection.csv")
    up = client.post("/api/bridge/upload", headers={**_h(j["session"]), "content-type": "text/csv"},
                     params={"name": "leads.csv"}, content=evil)
    assert up.status_code == 200, up.text
    g = client.get(up.json()["url"], headers=_h(j["session"]))
    assert g.status_code == 200 and g.headers["content-disposition"].startswith("attachment;")
    _assert_defused(g.content.decode("utf-8"), ";")
    # andere Dateien bleiben byte-gleich
    up = client.post("/api/bridge/upload", headers={**_h(j["session"]), "content-type": "text/plain"},
                     params={"name": "notiz.txt"}, content=evil)
    assert client.get(up.json()["url"], headers=_h(j["session"])).content == evil


def test_bridge_file_csv_trailing_dot_defused(client):  # noqa: F811
    # Nachprüfung 22.10.: "evil.csv." umging die Endungsprüfung; Windows speichert es als evil.csv
    j = _join(client)
    evil = _fx("formula_injection.csv")
    for name in ("evil.csv.", "evil.csv ", "evil.CSV..", "evil.tsv. ."):
        up = client.post("/api/bridge/upload", headers={**_h(j["session"]), "content-type": "application/octet-stream"},
                         params={"name": name}, content=evil)
        assert up.status_code == 200, up.text
        g = client.get(up.json()["url"], headers=_h(j["session"]))
        assert g.status_code == 200, name
        _assert_defused(g.content.decode("utf-8"), ";")
        fn = g.headers["content-disposition"].split('filename="', 1)[1].rstrip('"')
        assert not fn.endswith((".", " ")), (name, fn)   # Endung bleibt, was geprüft wurde


def test_csv_defuse_unit():
    out = cards.defuse_csv(b"a;b\n=1;-5\n@x;'=y\n").decode()
    assert out == "a;b\n'=1;-5\n'@x;'=y\n"
    assert cards.defuse_csv(b"a,b\n1,2\n") == b"a,b\n1,2\n"     # nichts zu tun: byte-gleich
    # nicht geschlossenes Quote: nie Absturz, Rest bleibt eine Zelle und ist entschärft
    out = cards.defuse_csv(b'a;b\n"=1;2\n').decode()
    _assert_defused(out, ";")


# ---- CSV-2 (Server): harte Grenzen ------------------------------------------------------- #
def test_csv_server_rows_and_columns_capped(client):  # noqa: F811
    _, r = _show(client, "csv", b"a\n" * (cards.CSV_ROWS_MAX + 1), "rows.csv")
    assert r.status_code == 413 and "rows" in r.json()["detail"]
    _, r = _show(client, "csv", b";" * (cards.CSV_COLS_MAX + 1) + b"\n", "cols.csv")
    assert r.status_code == 413 and "columns" in r.json()["detail"]
    _, r = _show(client, "csv", b"a;b\n" * 1000, "ok.csv")
    assert r.status_code == 200, r.text


# ---- PDF ---------------------------------------------------------------------------------- #
def _pdf(stream: bytes, extra: str = "") -> bytes:
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R >>"]
    out = bytearray(b"%PDF-1.7\n")
    for n, o in enumerate(objs, 1):
        out += f"{n} 0 obj\n{o}\nendobj\n".encode()
    out += f"4 0 obj\n<< /Length {len(stream)} /Filter /FlateDecode {extra}>>\nstream\n".encode()
    out += stream + b"\nendstream\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"
    return bytes(out)


def test_pdf_magic_strict_no_polyglot():
    for bad in ("polyglot_ws_html.pdf", "polyglot_html_first.pdf"):
        with pytest.raises(ValueError, match="%PDF-"):
            cards.sniff_file("pdf", _fx(bad))
    for ok in ("benign.pdf", "js_openaction.pdf", "giant_page.pdf", "cve_2024_4367_fontmatrix.pdf"):
        assert cards.sniff_file("pdf", _fx(ok))[1] == "application/pdf"


def test_pdf_flate_bomb_rejected():
    small = _pdf(zlib.compress(b"BT /F1 24 Tf 72 700 Td (hallo) Tj ET\n" * 2000))
    assert cards.sniff_file("pdf", small)[0] == small         # Positivkontrolle: normales Flate geht
    bomb = _pdf(zlib.compress(b"\0" * (cards.PDF_INFLATE_MAX + 1024 * 1024), 9))
    assert len(bomb) < 1024 * 1024
    with pytest.raises(ValueError, match="unpacked"):
        cards.sniff_file("pdf", bomb)
    nested = _pdf(zlib.compress(zlib.compress(b"\0" * (cards.PDF_INFLATE_MAX + 1024 * 1024), 9), 9),
                  "/DecodeParms [null null] ")
    with pytest.raises(ValueError, match="unpacked"):
        cards.sniff_file("pdf", nested)


def test_pdf_page_limit():
    many = b"%PDF-1.4\n" + b"<< /Type /Page >>\n" * (cards.PDF_PAGES_MAX + 1) + b"%%EOF\n"
    with pytest.raises(ValueError, match="pages"):
        cards.sniff_file("pdf", many)
    # Seiten in einem gepackten Objekt-Stream zählen mit
    packed = _pdf(zlib.compress(b"<< /Type /Page >>" * (cards.PDF_PAGES_MAX + 1)))
    with pytest.raises(ValueError, match="pages"):
        cards.sniff_file("pdf", packed)
    ok = b"%PDF-1.4\n" + b"<< /Type /Pages >>\n" * 5000 + b"<< /Type /Page >>\n" * 10 + b"%%EOF\n"
    assert cards.sniff_file("pdf", ok)[0] == ok


def test_pdf_bomb_rejected_over_the_api(client):  # noqa: F811
    bomb = _pdf(zlib.compress(b"\0" * (cards.PDF_INFLATE_MAX + 1024 * 1024), 9))
    _, r = _show(client, "pdf", bomb, "bombe.pdf")
    assert r.status_code == 413 and "unpacked" in r.json()["detail"]


def test_pdf_never_inline(client):  # noqa: F811
    """Direktaufruf der Karten-URL darf nie den nativen Browser-Viewer öffnen (PDF-03)."""
    evil = _fx("js_openaction.pdf")
    card = _card(client, "pdf", evil, "aktion.pdf")
    for q in ("", "&dl=1"):
        g = client.get(card["url"] + q)
        assert g.status_code == 200 and g.content == evil
        assert g.headers["content-type"] == "application/pdf"
        assert g.headers["content-disposition"].startswith("attachment;"), q
        assert "sandbox" in g.headers["content-security-policy"] and g.headers["x-content-type-options"] == "nosniff"


# ---- Markdown: Server speichert, der Renderer entschärft --------------------------------- #
def test_md_delivered_as_attachment_only(client):  # noqa: F811
    evil = _fx("xss_mix.md")
    g = client.get(_card(client, "md", evil, "x.md")["url"])
    assert g.content == evil and g.headers["content-disposition"].startswith("attachment;")
    assert g.headers["content-type"].startswith("text/markdown")
    assert "sandbox" in g.headers["content-security-policy"]


# ---- Zugriff ------------------------------------------------------------------------------- #
def test_card_file_response_no_referrer_no_cache(client):  # noqa: F811
    card = _card(client, "csv", b"a;b\n1;2\n", "t.csv")
    g = client.get(card["url"] + "&dl=1")
    assert g.headers["referrer-policy"] == "no-referrer"
    assert "no-store" in g.headers["cache-control"]


def test_card_file_gone_with_call_end(client):  # noqa: F811
    j, r = _show(client, "csv", b"a;b\n1;2\n", "t.csv")
    card = [p for t, p in FakeRoom.instances[-1].local_participant.published if t == cards.TOPIC][-1]
    assert client.get(card["url"]).status_code == 200
    callstate.delete(j["room"])
    assert client.get(card["url"]).status_code == 404
    other = re.sub(r"^/api/card/[^/]+/", "/api/card/fremder-raum/", card["url"])
    assert client.get(other).status_code == 403


def test_caddy_log_redacts_card_signature():
    cf = (ROOT / "infra" / "caddy" / "Caddyfile.tmpl").read_text()
    q = re.search(r"request>uri query \{(.*?)\}", cf, re.S)
    assert q and re.search(r"^\s*replace s REDACTED\s*$", q.group(1), re.M), "Signatur s der Karten-URL im Log"


def test_caddy_caps_card_upload_body():
    cf = (ROOT / "infra" / "caddy" / "Caddyfile.tmpl").read_text()
    m = re.search(r"@cardup path ([^\n#]+)", cf)
    assert m and "/api/card/file" in m.group(1) and "/api/card/image" in m.group(1)
    assert re.search(r"request_body @cardup \{\s*max_size 16MB\s*\}", cf)


def test_card_upload_checks_bearer_before_body(client, monkeypatch):  # noqa: F811
    junk = b"{" + b"x" * 2_000_000                                     # kaputtes JSON, kein Bearer
    for path in ("/api/card/file", "/api/card/image"):
        r = client.post(path, content=junk, headers={"content-type": "application/json"})
        assert r.status_code == 401, (path, r.status_code)
    jwt = _cli_jwt(client, monkeypatch)
    big = b"x" * (br.CARD_BODY_MAX + 1)
    r = client.post("/api/card/file", content=big, headers={**_h(jwt), "content-type": "application/json"})
    assert r.status_code == 413
    r = client.post("/api/card/file", content=b"{bad", headers={**_h(jwt), "content-type": "application/json"})
    assert r.status_code == 422
    r = client.post("/api/card/file", headers=_h(jwt), json={"kind": "csv", "name": "z.csv", "data": _b64(b"a;b\n=1;2\n")})
    assert r.status_code == 200, r.text
    assert client.get(r.json()["url"] + "&dl=1").content == b"a;b\n'=1;2\n"


def test_no_forgeable_default_secret(monkeypatch):
    monkeypatch.delenv("INVITE_SECRET", raising=False)
    exp = 9_999_999_999
    forged = hmac.new(b"dev-card-secret", f"card|r1|{'a' * 16}|{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    assert not cards.verify("r1", "a" * 16, str(exp), forged, now=1.0)
    assert cards.verify("r1", "a" * 16, str(exp), cards.sign("r1", "a" * 16, exp), now=1.0)   # eigener Schlüssel geht


# ---- Browser-Code: statische Garantien + node-Fälle -------------------------------------- #
@pytest.mark.parametrize("page", ["voice.html", "en.html"])
def test_pdf_viewer_hardening_static(page):
    src = (ROOT / "web" / page).read_text()
    i = src.index("function vhCardPdf(")
    body = src[i:src.index("// CSV: Trennzeichen", i)]
    assert "isEvalSupported: false" in body and "enableXfa: false" in body
    assert "maxImageSize:" in body
    assert "VH_PDF_PAGES_MAX" in body and "VH_PDF_TIMEOUT_MS" in body and "VH_PDF_EDGE_MAX" in body
    assert "pdf.sandbox" not in src and "AnnotationLayer" not in src and "enableScripting: true" not in src
    cardsrc = src[src.index("const VH_CARD_ICONS"):src.index("function vhCardsList()")]
    for tag in ("<embed", "<object", "<iframe", "createElement('embed')", "createElement('object')",
                "createElement('iframe')", "innerHTML = c.", "innerHTML = txt", ".srcdoc"):
        assert tag not in cardsrc, tag


def test_card_js_redteam():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node fehlt")
    for page in ("voice.html", "en.html"):
        r = subprocess.run([node, "--test", str(JS_TEST)], capture_output=True, text=True, timeout=180,
                           env={**os.environ, "VH_PAGE": str(ROOT / "web" / page)})
        assert r.returncode == 0, page + "\n" + r.stdout[-6000:] + r.stderr[-2000:]
