"""Karten im Call: `show` legt Text, Code, Link oder Bild in die Call-Seite, ohne Vorlesen
(Produktentscheidung 10.10.2026).

Text, Code und Link reisen als Datenpaket (Topic operator.card) an alle im Raum; der Worker
merkt sich die letzten CARDS_MAX je Call (boardcache.CardRing) und schickt sie einem neu
geladenen Browser erneut. Bilder sind zu groß für den Datenkanal: sie bleiben im Speicher
dieses Prozesses (IMAGES, je Raum höchstens CARDS_MAX, global IMAGES_MAX, Ablauf
IMAGE_TTL_S) und der Browser lädt sie über eine signierte, raumgebundene URL
(/api/card/<room>/<id>?e=&s=). Nie im Log (nur kind, Länge, seq).

Dauerhaft je Raum (Produktentscheidung 22.10.2026, VH-E109: nach Reload oder Deploy "Bild nicht mehr
verfügbar"): Bilder und Dateien liegen nicht mehr nur im Speicher von voicehook-http, sondern
unter $VOICEHOOK_STATE_DIR/cards/<room>/ (0600, wie callstate.py). Sie überleben einen Neustart,
enden mit dem Call (callstate.delete(room) löscht den Ordner) und spätestens nach IMAGE_TTL_S.
VH_BRIDGE_PERSIST=0 hält sie wie früher nur im Speicher.

Artefakte (Produktentscheidung 22.10.2026): neben Bildern auch PDF, CSV und Markdown (FILE_KINDS) mit
Dateiname und Größe, gleiche signierte URL; ?dl=1 liefert sie als Download. Die Seite lädt
eine Live-Karte (Bild oder Datei) und bestätigt sie; Karten, die der Server selbst in einen
CLI-Raum legt (Helfer ohne Bestätigung durch den Haupt-Join), gelten als gezeigt, sobald eine
Seite die Datei über die signierte URL geholt hat (FETCHES).

Bild angekommen (Produktentscheidung 21.10.2026: CLI meldete ok, Inhaber sah nichts): jede Call-Seite lädt
das Bild einer Live-Karte und meldet dem Absender {id, ok} auf ACK_TOPIC (nur an ihn). Wer eine
Bild-Karte publiziert (CLI selbst, die Bridge für eine Helfer-Karte), wartet bis ACK_WAIT_S und
meldet ok nur, wenn mindestens eine Seite das Bild geladen hat (AckWaiter, ack_result).

Grenzen: text max TEXT_MAX Zeichen, title max TITLE_MAX, das Paket höchstens
PACKET_MAX Bytes (zuverlässiges LiveKit-Datenpaket ~15 KiB; 4000 Zeichen in 4-Byte-UTF-8
wären 16 KB), SVG max SVG_MAX Bytes, Raster max RASTER_MAX Bytes dekodiert. Zu groß oder
falsch = ValueError (422), nie still gekürzt.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import zlib
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlparse

TEXT_MAX = 4000
TITLE_MAX = 80
# Unsichtbarer Bild-Kontext für Delta (28.10.): gleiche Grenze wie der Kartentext, die volle
# Tabellen-Abschrift passt; das Paket bleibt unter PACKET_MAX (make_card prüft die Bytes).
CONTEXT_MAX = TEXT_MAX
IMAGE_CONTEXT_MSG = ("kind image needs context: the full text of everything in the image (numbers, table "
                     "rows, labels), so the voicebot can answer questions about it")
CARDS_MAX = 20
PACKET_MAX = 14_000
SVG_MAX = 300 * 1024   # 19.10.: volle Diagramme (Swimlanes); nie im Datenkanal, nur per URL
RASTER_MAX = 1024 * 1024
IMAGES_MAX = 200
IMAGE_TTL_S = 12 * 3600    # so lange wie callstate.KEEP_S
FILE_KINDS = ("pdf", "csv", "md")
KINDS = ("text", "code", "link", "image", *FILE_KINDS)
PDF_MAX = 10 * 1024 * 1024        # 22.10.: Berichte, Präsentationen
TEXTFILE_MAX = 2 * 1024 * 1024    # CSV, Markdown (UTF-8)
# Red-Team 22.10. (Karte 188): harte Grenzen jenseits der Dateigröße
PDF_INFLATE_MAX = 64 * 1024 * 1024   # entpackt (alle Flate-Streams, auch verschachtelt): Flate-Bombe
PDF_PAGES_MAX = 2000
CSV_ROWS_MAX = 100_000
CSV_COLS_MAX = 1000                 # Trennzeichen je Zeile (; , Tab), konservativ auch in Quotes gezählt
NAME_MAX = 120
ROOM_FILES_MAX = 40               # Karten und Board-Anhänge je Raum auf Platte
FILE_MIME = {"pdf": "application/pdf", "csv": "text/csv; charset=utf-8",
             "md": "text/markdown; charset=utf-8"}
FILE_EXT = {"pdf": (".pdf",), "csv": (".csv",), "md": (".md", ".markdown")}
PANELS = ("board", "log", "cards", "decisions", "none")   # decisions: Decision Board (decisions.py)
TOPIC = "operator.card"
UI_TOPIC = "delta.ui"
ACK_TOPIC = "vh.card_ack"
ACK_WAIT_S = 15.0      # ein Handy braucht für 1 MB eine Weile
ACK_GRACE_S = 2.0      # nach dem ersten ok so lange auf die übrigen Menschen warten
FROM_MAX = 80          # Absender einer Helfer-Karte "<Relay-Label>: <from>"

_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
)
_SVG_HEAD = re.compile(rb"^\s*(<\?xml[^>]*\?>\s*)?(<!--.*?-->\s*)*(<!DOCTYPE[^>]*>\s*)?<svg[\s>]", re.S | re.I)


def _clean(v: object) -> str:
    """Steuerzeichen weg außer Zeilenumbruch und Tab (Code braucht Einrückung)."""
    s = str(v if v is not None else "")
    return "".join(ch for ch in s if ch in "\n\t" or ch.isprintable())


def check_link(url: str) -> str:
    u = url.strip()
    p = urlparse(u)
    if p.scheme.lower() not in ("http", "https") or not p.netloc or any(c.isspace() for c in u):
        raise ValueError("link must be one http(s) URL (no javascript:, data: or other schemes)")
    return u


# SVG darf alles zeichnen (Produktentscheidung 19.10.: Swimlanes, Pfeile, Beschriftungen), aber nichts
# ausführen oder nachladen: kein <script>, kein <foreignObject>, keine on*-Handler, keine
# Entitäten, Verweise nur innerhalb des Bildes (#id) oder als data:image. Das <img> mit
# sandbox-CSP würde das ohnehin nicht ausführen; hier wird es klar abgelehnt (422), nie
# still entfernt.
_SVG_BAD = (
    (re.compile(rb"<\s*script", re.I), "no <script>"),
    (re.compile(rb"<\s*foreignObject", re.I), "no <foreignObject>"),
    (re.compile(rb"<!ENTITY", re.I), "no entities"),
    (re.compile(rb"[\s\"'/]on[a-z]+\s*=", re.I), "no on* event attributes"),
    (re.compile(rb"javascript:", re.I), "no javascript:"),
    (re.compile(rb"@import", re.I), "no @import"),
)
_SVG_REF = re.compile(rb"""href\s*=\s*["']([^"']*)|url\(([^)]*)\)""", re.I)
_SVG_REF_OK = re.compile(rb"^(#|data:image/(png|jpeg|webp|gif)[;,])", re.I)


def check_svg(data: bytes) -> None:
    """ValueError, wenn das SVG etwas ausführen oder von außen laden würde."""
    for rx, what in _SVG_BAD:
        if rx.search(data):
            raise ValueError(f"svg must be a plain drawing: {what}")
    for m in _SVG_REF.finditer(data):
        ref = (m.group(1) if m.group(1) is not None else m.group(2)).strip().strip(b"\"'").strip()
        if ref and not _SVG_REF_OK.match(ref):
            raise ValueError("svg must be a plain drawing: references only to #ids or data:image, "
                             "nothing external")


_DATA_URL = re.compile(r"^data:([^,;]*)((?:;[^,;]*)*),", re.I)
_DATA_MIME_OK = ("image/png", "image/jpeg", "image/jpg", "image/webp", "image/svg+xml")
_B64_BAD = re.compile(r"[^A-Za-z0-9+/=]")


def _b64_bytes(s: str, limit: int = RASTER_MAX, what: str = "image") -> bytes:
    """base64 tolerant lesen (21.10.: ein umbrochenes oder abgeschriebenes JPEG bekam nur
    "image must be svg text or base64"): data:image/...;base64,-Präfix, Leerraum und
    Zeilenumbrüche, URL-safe Alphabet (-_) und fehlendes Padding sind erlaubt. Alles andere
    ist ValueError mit dem Grund. Was dekodiert wird, prüfen danach Magic Bytes."""
    m = _DATA_URL.match(s)
    if m:
        mime = m.group(1).strip().lower()
        if mime not in _DATA_MIME_OK or "base64" not in m.group(2).lower():
            raise ValueError("image data: URL must be data:image/png|jpeg|webp|svg+xml;base64,...")
        s = s[m.end():]
    s = "".join(s.split())
    if len(s) > (limit * 4) // 3 + 16:
        raise ValueError(f"{what} max {_size_txt(limit)} decoded")
    if "-" in s or "_" in s:
        if "+" in s or "/" in s:
            raise ValueError("image base64 mixes the standard (+/) and URL-safe (-_) alphabet")
        s = s.replace("-", "+").replace("_", "/")
    bad = _B64_BAD.search(s)
    if bad:
        raise ValueError(f"image base64 has an invalid character at position {bad.start()} "
                         "(allowed A-Z a-z 0-9 + / =, whitespace is ignored)")
    body = s.rstrip("=")
    if "=" in body or len(s) - len(body) > 2:
        raise ValueError("image base64 padding '=' only at the end (at most two)")
    if len(body) % 4 == 1:
        raise ValueError(f"image base64 is cut or garbled ({len(body)} characters, one too many "
                         "or missing); send the file with file_id instead of copying base64")
    try:
        return base64.b64decode(body + "=" * (-len(body) % 4), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("image must be svg text or base64 png/jpeg/webp") from None


def _size_txt(n: int) -> str:
    return f"{n // (1024 * 1024)} MB" if n >= 1024 * 1024 else f"{n // 1024} KB"


def file_name(name: object, kind: str) -> str:
    """Dateiname einer Datei-Karte: nur der letzte Pfadteil, ohne Steuerzeichen, höchstens
    NAME_MAX Zeichen, mit passender Endung (sonst angehängt). Leer -> "datei.<ext>"."""
    n = _clean(name).replace("\\", "/").split("/")[-1].strip()
    n = " ".join(n.split())[:NAME_MAX].strip(" .")
    exts = FILE_EXT[kind]
    if not n:
        n = "datei" + exts[0]
    if not n.lower().endswith(exts):
        n = n[:NAME_MAX - len(exts[0])] + exts[0]
    return n


def sniff_file(kind: str, data: bytes) -> tuple[bytes, str]:
    """Datei einer Artefakt-Karte prüfen -> (Bytes, Content-Type). PDF an %PDF- erkannt, CSV und
    Markdown nur als gültiges UTF-8 ohne NUL. Zu groß oder falsch = ValueError, nie gekürzt."""
    if kind == "pdf":
        if len(data) > PDF_MAX:
            raise ValueError(f"pdf max {_size_txt(PDF_MAX)}")
        if data[:5] != b"%PDF-":   # strikt am Anfang: kein Leerraum-Polyglot (PDF-02)
            raise ValueError("pdf must be a PDF file (starts with %PDF-)")
        _pdf_unpacked_check(data)
        return data, FILE_MIME["pdf"]
    if len(data) > TEXTFILE_MAX:
        raise ValueError(f"{kind} max {_size_txt(TEXTFILE_MAX)}")
    if not data.strip():
        raise ValueError(f"{kind} file is empty")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{kind} must be UTF-8 text") from None
    if b"\x00" in data:
        raise ValueError(f"{kind} must be text (no NUL bytes)")
    if kind == "csv":
        _csv_shape_check(data)
    return data, FILE_MIME[kind]


# ---- PDF: entpackte Größe und Seitenzahl (Red-Team PDF-01) ----------------------------- #
_PDF_STREAM = re.compile(rb"stream(?:\r\n|\r|\n)")
_PDF_PAGE = re.compile(rb"/Type\s*/Page(?![A-Za-z0-9])")
# LZW und RunLength packen ohne festen Deckel (Bombe ohne Flate); in Karten-PDFs nicht erlaubt
_PDF_BAD_FILTER = re.compile(rb"/(?:LZWDecode|RunLengthDecode|LZW|RL)(?![A-Za-z0-9])")


def _inflate(buf: bytes, budget: int) -> bytes | None:
    """zlib-Stream (Header wie pdf.js ihn verlangt) bis höchstens budget+1 Bytes entpacken.
    None = kein zlib oder kaputt (pdf.js scheitert daran ebenso, kein Wachstum)."""
    if len(buf) < 2 or (buf[0] & 0x0F) != 8 or ((buf[0] << 8) | buf[1]) % 31:
        return None
    try:
        return zlib.decompressobj().decompress(buf, budget + 1)
    except zlib.error:
        return None


def _pdf_unpacked_check(data: bytes) -> None:
    """Jeden Stream probeweise entpacken (Flate, auch Flate in Flate), Summe <= PDF_INFLATE_MAX,
    Seiten (/Type /Page, auch in gepackten Objekt-Streams) <= PDF_PAGES_MAX. Sonst ValueError.
    Der Viewer im Call (pdf.js) bekäme sonst aus 1 MB Datei 1 GB Content-Stream."""
    def bad(chunk: bytes) -> None:
        if _PDF_BAD_FILTER.search(chunk):
            raise ValueError("pdf uses LZW or RunLength compression; export it with Flate (standard)")

    bad(data)
    budget = PDF_INFLATE_MAX
    pages = len(_PDF_PAGE.findall(data))
    pos = 0
    while pages <= PDF_PAGES_MAX:
        m = _PDF_STREAM.search(data, pos)
        if m is None:
            break
        pos = m.end()
        if data[max(0, m.start() - 3):m.start()] == b"end":
            continue
        end = data.find(b"endstream", pos)
        seg = data[pos:end if end >= 0 else len(data)]
        for _ in range(4):   # Flate in Flate (Filter-Kette)
            out = _inflate(seg, budget)
            if out is None:
                break
            if len(out) > budget:
                raise ValueError(f"pdf max {_size_txt(PDF_INFLATE_MAX)} unpacked (compression bomb)")
            budget -= len(out)
            pages += len(_PDF_PAGE.findall(out))
            bad(out)
            seg = out
        if end >= 0:
            pos = end + 9
    if pages > PDF_PAGES_MAX:
        raise ValueError(f"pdf max {PDF_PAGES_MAX} pages")


# ---- CSV: Form und Formel-Entschärfung (Red-Team CSV-1, CSV-2) ------------------------- #
def _csv_shape_check(data: bytes) -> None:
    rows = max(data.count(b"\n"), data.count(b"\r"))
    if rows > CSV_ROWS_MAX:
        raise ValueError(f"csv max {CSV_ROWS_MAX} rows")
    for ln in data.replace(b"\r", b"\n").split(b"\n"):
        if len(ln) > CSV_COLS_MAX and max(ln.count(b";"), ln.count(b","), ln.count(b"\t")) > CSV_COLS_MAX:
            raise ValueError(f"csv max {CSV_COLS_MAX} columns")


_CSV_DANGER = frozenset("=+-@\t\r")
_CSV_NUM = re.compile(r"[+-]?\d+(?:[.,]\d+)?")
# Trennzeichen einer anderen Ländereinstellung (Excel trennt nach System: ; oder ,) oder ein
# Umbruch in der Zelle, danach (Leerzeichen/Quote) eine Formel: auch dort entschärfen
_CSV_INNER = re.compile(r'([;,\t\r\n])([ "]*)(?![+-]\d+(?:[.,]\d+)?(?:[;,\t\r\n" ]|$))([=+\-@\t\r])')


def _csv_sep(text: str) -> str:
    """Trennzeichen wie vhCsvRows im Browser: das häufigste aus ; Tab , in der ersten Zeile."""
    first = re.split(r"\r?\n", text[:65536], maxsplit=1)[0]
    sep = ","
    for b in (";", "\t", ","):
        if first.count(b) > first.count(sep):
            sep = b
    return sep


def _csv_parse(text: str, sep: str) -> list[list[str]]:
    """RFC 4180 wie vhCsvRows (Quotes, "" im Quote, CRLF/CR/LF), ohne Deckel, nie Ausnahme."""
    rows: list[list[str]] = []
    row: list[str] = []
    f: list[str] = []
    empty, q, i, n = True, False, 0, len(text)
    while i < n:
        ch = text[i]
        if q:
            if ch == '"':
                if i + 1 < n and text[i + 1] == '"':
                    f.append('"')
                    i += 1
                else:
                    q = False
            else:
                f.append(ch)
        elif ch == '"' and empty:
            q, empty = True, False
        elif ch == sep:
            row.append("".join(f))
            f, empty = [], True
        elif ch in "\r\n":
            if ch == "\r" and i + 1 < n and text[i + 1] == "\n":
                i += 1
            row.append("".join(f))
            rows.append(row)
            row, f, empty = [], [], True
        else:
            f.append(ch)
            empty = False
        i += 1
    if not empty or row:
        row.append("".join(f))
        rows.append(row)
    return rows


def _csv_cell(cell: str) -> str:
    inner = _CSV_INNER.sub(lambda m: m.group(1) + m.group(2) + "'" + m.group(3), cell)
    s = cell.lstrip(" \ufeff\"")
    if s[:1] in _CSV_DANGER and not _CSV_NUM.fullmatch(s.strip()):
        return "'" + inner
    return inner


def defuse_csv(data: bytes) -> bytes:
    """CSV für den Download entschärfen (OWASP CSV Injection): jede Zelle, die (nach BOM,
    Leerzeichen oder Quote) mit = + - @ Tab CR beginnt, bekommt ein führendes ', reine Zahlen
    (-5, +3,2) bleiben. Trennzeichen wie im Browser, Zeilenende und BOM bleiben. Nichts zu tun =
    byte-gleich. Kein UTF-8 (Datenkanal-Dateien): latin-1, damit jedes Byte erhalten bleibt."""
    import csv  # noqa: PLC0415
    import io  # noqa: PLC0415

    try:
        text, enc = data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        text, enc = data.decode("latin-1"), "latin-1"
    bom = text.startswith("\ufeff")
    body = text[1:] if bom else text
    sep = _csv_sep(body)
    rows = _csv_parse(body, sep)
    safe = [[_csv_cell(c) for c in r] for r in rows]
    if safe == rows:
        return data
    eol = "\r\n" if "\r\n" in body else ("\r" if "\r" in body and "\n" not in body else "\n")
    out = io.StringIO()
    csv.writer(out, delimiter=sep, quotechar='"', quoting=csv.QUOTE_MINIMAL, lineterminator=eol).writerows(safe)
    res = out.getvalue()
    if body and not body.endswith(("\n", "\r")) and res.endswith(eol):
        res = res[:-len(eol)]
    return (("\ufeff" if bom else "") + res).encode(enc)


def decode_file(kind: str, raw: str) -> bytes:
    """base64 einer Datei-Karte (tolerant wie Bilder: data:-Präfix, Umbrüche, URL-safe)."""
    s = (raw or "").strip()
    if not s:
        raise ValueError(f"{kind} data is empty")
    m = _DATA_URL.match(s)
    if m:
        if "base64" not in m.group(2).lower():
            raise ValueError("data: URL must be base64")
        s = s[m.end():]
    try:
        return _b64_bytes(s, PDF_MAX if kind == "pdf" else TEXTFILE_MAX, kind)
    except ValueError as e:
        raise ValueError(str(e).replace("image must be svg text or base64 png/jpeg/webp",
                                        f"{kind} data must be base64")) from None


def sniff_bytes(data: bytes) -> tuple[bytes, str]:
    """Bildbytes (dekodiertes base64 oder hochgeladene Datei) -> (Bytes, Content-Type).
    Magic Bytes entscheiden, nie die Angabe des Agenten; SVG nur nach check_svg."""
    if _SVG_HEAD.match(data):   # SVG als base64 (aus einer Datei: base64 < plan.svg), wie Text
        if len(data) > SVG_MAX:
            raise ValueError(f"svg max {SVG_MAX // 1024} KB")
        check_svg(data)
        return data, "image/svg+xml"
    if len(data) > RASTER_MAX:
        raise ValueError(f"image max {RASTER_MAX // 1024} KB decoded")
    for magic, ctype in _MAGIC:
        if data.startswith(magic):
            return data, ctype
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return data, "image/webp"
    raise ValueError("image must be png, jpeg, webp or svg (base64), or svg text")


def sniff_image(raw: str) -> tuple[bytes, str]:
    """Bild aus dem Tool-Argument: SVG als Text oder base64, PNG/JPEG/WebP als base64.
    -> (Bytes, Content-Type). Magic Bytes entscheiden, nie die Angabe des Agenten."""
    s = (raw or "").strip()
    if not s:
        raise ValueError("image is empty")
    if s.startswith("<"):
        data = s.encode("utf-8")
        if len(data) > SVG_MAX:
            raise ValueError(f"svg max {SVG_MAX // 1024} KB")
        if not _SVG_HEAD.match(data):
            raise ValueError("image text must be an <svg> document")
        check_svg(data)
        return data, "image/svg+xml"
    return sniff_bytes(_b64_bytes(s))


def make_card(*, seq: int, text: str | None, title: str | None, kind: str | None,
              image: str | None = None,
              image_bytes: bytes | None = None, data: str | None = None,
              data_bytes: bytes | None = None,
              name: str | None = None, context: str | None = None,
              need_context: bool = False) -> tuple[dict, bytes | None, str | None]:
    """Karte prüfen und bauen -> (card, Bild- bzw. Dateibytes oder None, Content-Type oder None).
    image_bytes: hochgeladene Datei (show file_id), gleiche Prüfung wie dekodiertes base64.
    data/data_bytes + name: Datei einer Artefakt-Karte (pdf, csv, md; data = base64).
    context (Produktentscheidung 28.10.): unsichtbarer Volltext des Inhalts für Delta (Zahlen, Tabellenzeilen,
    Beschriftungen), nie auf der Call-Seite; max CONTEXT_MAX Zeichen, nie gekürzt. need_context:
    ein Bild (kind image) ohne context ist ein 422 (show, Helfer-show)."""
    has_data = bool((data or "").strip()) or data_bytes is not None
    kind = (kind or ("image" if image or image_bytes is not None else "text")).strip().lower()
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {list(KINDS)}")
    text = _clean(text)
    title = " ".join(_clean(title).split())
    if len(text) > TEXT_MAX:
        raise ValueError(f"text max {TEXT_MAX} characters")
    if len(title) > TITLE_MAX:
        raise ValueError(f"title max {TITLE_MAX} characters")
    blob = ctype = None
    fname: str | None = None
    if kind in FILE_KINDS:
        if image or image_bytes is not None:
            raise ValueError(f"kind {kind} takes the file as data (base64) with name, not image")
        if not has_data:
            raise ValueError(f"kind {kind} needs the file: data (base64) and name")
        raw = data_bytes if data_bytes is not None else decode_file(kind, data or "")
        blob, ctype = sniff_file(kind, raw)
        fname = file_name(name, kind)
    elif has_data and kind == "image":
        if image or image_bytes is not None:
            raise ValueError("give either image or data, not both")
        blob, ctype = sniff_bytes(data_bytes if data_bytes is not None else _b64_bytes((data or "").strip()))
    elif has_data:
        raise ValueError("data only with kind image, pdf, csv or md")
    elif kind == "image":
        blob, ctype = sniff_bytes(image_bytes) if image_bytes is not None else sniff_image(image or "")
    elif image or image_bytes is not None:
        raise ValueError("image only with kind image")
    elif not text.strip():
        raise ValueError("text is empty")
    if kind == "link":
        text = check_link(text)
    ctx = _clean(context).strip()
    if len(ctx) > CONTEXT_MAX:
        raise ValueError(f"context max {CONTEXT_MAX} characters (got {len(ctx)}): shorten it, keep numbers and labels")
    if need_context and kind == "image" and not ctx:
        raise ValueError(IMAGE_CONTEXT_MSG)
    card = {"id": secrets.token_hex(8), "seq": seq, "kind": kind, "title": title, "text": text,
            "at": round(time.time(), 3)}
    if fname is not None and blob is not None:
        card.update({"name": fname, "size": len(blob)})
    if ctx:
        card["context"] = ctx
    if len(json.dumps(card, ensure_ascii=False).encode("utf-8")) + 400 > PACKET_MAX:
        raise ValueError(f"card too large for the call (max {PACKET_MAX} bytes UTF-8)")
    return card, blob, ctype


ATTACH_MAX = 8


def attach_list(v: object, room: str | None = None) -> list[dict]:
    """`attach` eines Status-Boards (22.10.): [{id, name, kind}] der Karten dieses Raums, die zum
    Board gehören (status --attach). Höchstens ATTACH_MAX; falsche Form = ValueError (422).
    Mit `room`: nur ids, deren Datei der Server für diesen Raum hat (sonst ValueError)."""
    if v is None:
        return []
    if not isinstance(v, list):
        raise ValueError("attach must be a list of {id, name, kind}")
    if len(v) > ATTACH_MAX:
        raise ValueError(f"attach max {ATTACH_MAX} files")
    out: list[dict] = []
    for a in v:
        if not isinstance(a, dict) or not isinstance(a.get("id"), str) or not _CID_OK.match(a["id"]):
            raise ValueError("attach entries need id (16 hex, from show)")
        kind = str(a.get("kind") or "").strip().lower()
        if kind not in KINDS:
            raise ValueError(f"attach kind must be one of {list(KINDS)}")
        name = " ".join(_clean(a.get("name")).split())[:NAME_MAX]
        if room is not None and IMAGES.get(room, a["id"]) is None and kind in ("image", *FILE_KINDS):
            raise ValueError(f"attach id {a['id']} is not a card of this call (show the file first)")
        out.append({"id": a["id"], "name": name, "kind": kind})
    return out


# ----- Bilder im Speicher, raumgebundene URL ------------------------------------------

_PROC_SECRET = secrets.token_bytes(32)


def _secret() -> bytes:
    """INVITE_SECRET; fehlt es (nur Fehlkonfiguration, Joins scheitern dann ohnehin), ein
    Zufallsschlüssel je Prozess statt eines festen, fälschbaren Werts (Red-Team ZG-3)."""
    v = os.environ.get("INVITE_SECRET")
    return v.encode() if v else _PROC_SECRET


def sign(room: str, cid: str, exp: int) -> str:
    msg = f"card|{room}|{cid}|{exp}".encode()
    return hmac.new(_secret(), msg, hashlib.sha256).hexdigest()[:32]


def image_url(room: str, cid: str, now: float | None = None) -> str:
    exp = int((now or time.time()) + IMAGE_TTL_S)
    return f"/api/card/{room}/{cid}?e={exp}&s={sign(room, cid, exp)}"


def verify(room: str, cid: str, exp: str, sig: str, now: float | None = None) -> bool:
    try:
        e = int(exp)
    except (TypeError, ValueError):
        return False
    if e < (now or time.time()):
        return False
    return hmac.compare_digest(sign(room, cid, e), str(sig or ""))


_ROOM_OK = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_CID_OK = re.compile(r"^[0-9a-f]{16}$")


class ImageStore:
    """Bilder und Dateien der Karten je Raum. Mit Persistenz (bridge_store.enabled) unter
    $VOICEHOOK_STATE_DIR/cards/<room>/<id>.bin + .json (Typ, Name, Zeit), sonst nur im Speicher.
    Je Raum höchstens ROOM_FILES_MAX, Ablauf IMAGE_TTL_S, global IMAGES_MAX im Speicher."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: OrderedDict[tuple[str, str], tuple[bytes, str, float, str]] = OrderedDict()
        self._pruned = 0.0

    @staticmethod
    def _dir() -> Path | None:
        from . import bridge_store  # noqa: PLC0415

        if not bridge_store.enabled():
            return None
        return bridge_store.db_path().parent / "cards"

    def _room_dir(self, room: str) -> Path | None:
        base = self._dir()
        if base is None or not _ROOM_OK.match(room or ""):
            return None
        return base / room

    def put(self, room: str, cid: str, data: bytes, ctype: str, name: str = "") -> None:
        now = time.time()
        with self._lock:
            self._items[(room, cid)] = (data, ctype, now, name)
            mine = [k for k in self._items if k[0] == room]
            for k in mine[:-ROOM_FILES_MAX]:
                del self._items[k]
            while len(self._items) > IMAGES_MAX:
                self._items.popitem(last=False)
        d = self._room_dir(room)
        if d is None or not _CID_OK.match(cid or ""):
            return
        try:
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
            for suffix, body in ((".bin", data),
                                 (".json", json.dumps({"ctype": ctype, "name": name, "at": now,
                                                     "ns": time.time_ns()}).encode())):
                tmp = d / f".{cid}{suffix}.tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(body)
                os.replace(tmp, d / f"{cid}{suffix}")
            metas = sorted(d.glob("*.json"), key=self._order)
            for old in metas[:-ROOM_FILES_MAX]:
                self._unlink(d, old.stem)
        except OSError as e:
            import logging  # noqa: PLC0415

            logging.getLogger("voicehook.cards").warning("[cards] store room=%s: %s", room, type(e).__name__)
        self.prune(now)

    @staticmethod
    def _order(m: Path) -> int:
        try:
            return int(json.loads(m.read_bytes()).get("ns") or 0)
        except (OSError, ValueError, AttributeError):
            return 0

    @staticmethod
    def _unlink(d: Path, cid: str) -> None:
        for suffix in (".bin", ".json"):
            with contextlib.suppress(OSError):
                (d / f"{cid}{suffix}").unlink()

    def _load(self, room: str, cid: str) -> tuple[bytes, str, float, str] | None:
        d = self._room_dir(room)
        if d is None or not _CID_OK.match(cid or ""):
            return None
        try:
            meta = json.loads((d / f"{cid}.json").read_bytes())
            data = (d / f"{cid}.bin").read_bytes()
        except (OSError, ValueError):
            return None
        if not isinstance(meta, dict):
            return None
        return data, str(meta.get("ctype") or ""), float(meta.get("at") or 0), str(meta.get("name") or "")

    def item(self, room: str, cid: str) -> tuple[bytes, str, str] | None:
        """-> (Bytes, Content-Type, Dateiname) oder None (unbekannt, abgelaufen)."""
        with self._lock:
            it = self._items.get((room, cid))
        if it is None:
            it = self._load(room, cid)   # nach Neustart von voicehook-http
            if it is not None:
                with self._lock:
                    self._items[(room, cid)] = it
        if it is None:
            return None
        if time.time() - it[2] > IMAGE_TTL_S:
            self.drop(room, cid)
            return None
        return it[0], it[1], it[3]

    def get(self, room: str, cid: str) -> tuple[bytes, str] | None:
        it = self.item(room, cid)
        return None if it is None else (it[0], it[1])

    def drop(self, room: str, cid: str) -> None:
        with self._lock:
            self._items.pop((room, cid), None)
        d = self._room_dir(room)
        if d is not None and _CID_OK.match(cid or ""):
            self._unlink(d, cid)

    def drop_room(self, room: str) -> None:
        """Call vorbei (callstate.delete): alle Bilder und Dateien des Raums weg."""
        with self._lock:
            for k in [k for k in self._items if k[0] == room]:
                del self._items[k]
        d = self._room_dir(room)
        if d is not None and d.is_dir():
            import shutil  # noqa: PLC0415

            shutil.rmtree(d, ignore_errors=True)

    def prune(self, now: float | None = None) -> None:
        """Abgelaufene Dateien aller Räume löschen (höchstens alle 10 Min.)."""
        now = time.time() if now is None else now
        if now - self._pruned < 600:
            return
        self._pruned = now
        base = self._dir()
        if base is None or not base.is_dir():
            return
        with contextlib.suppress(OSError):
            for d in base.iterdir():
                if not d.is_dir():
                    continue
                for m in d.glob("*.json"):
                    with contextlib.suppress(OSError):
                        if now - m.stat().st_mtime > IMAGE_TTL_S:
                            self._unlink(d, m.stem)
                with contextlib.suppress(OSError):
                    d.rmdir()   # nur wenn leer


IMAGES = ImageStore()


# ----- Bild angekommen: Rückmeldung der Call-Seiten ------------------------------------

class AckWaiter:
    """vh.card_ack der Call-Seiten je Bild-Karte (nur ids, auf die jemand wartet)."""

    def __init__(self) -> None:
        self._w: dict[str, dict] = {}

    def expect(self, cid: str) -> None:
        import asyncio  # noqa: PLC0415

        self._w[cid] = {"ok": set(), "bad": set(), "ev": asyncio.Event()}

    def note(self, payload: object, who: str | None) -> None:
        cid = payload.get("id") if isinstance(payload, dict) else None
        w = self._w.get(cid) if isinstance(cid, str) else None
        if w is None or not who:
            return
        (w["ok"] if payload.get("ok") is True else w["bad"]).add(who)
        w["ev"].set()

    async def wait(self, cid: str, humans: set[str], timeout: float | None = None,
                   grace: float | None = None) -> tuple[set[str], set[str]]:
        """-> (geladen, Fehler) als Identitäten: sobald alle Menschen geantwortet haben, `grace`
        nach dem ersten ok oder nach `timeout`. Vergisst die id danach."""
        import asyncio  # noqa: PLC0415

        w = self._w.get(cid)
        if w is None or not humans:   # nobody in the call who could load it
            self._w.pop(cid, None)
            return set(), set()
        loop = asyncio.get_running_loop()
        timeout = ACK_WAIT_S if timeout is None else timeout
        grace = ACK_GRACE_S if grace is None else grace
        end = loop.time() + timeout
        first_ok: float | None = None
        try:
            while True:
                if (w["ok"] | w["bad"]) >= humans:
                    break
                now = loop.time()
                if w["ok"] & humans and first_ok is None:
                    first_ok = now
                stop = end if first_ok is None else min(end, first_ok + grace)
                if now >= stop:
                    break
                w["ev"].clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(w["ev"].wait(), timeout=stop - now)
            return set(w["ok"]) & humans, set(w["bad"]) & humans
        finally:
            self._w.pop(cid, None)


ACKS = AckWaiter()


def ack_result(loaded: set[str], failed: set[str], humans: int) -> dict:
    """Ergebnis einer Bild-Karte nach dem Warten: {ok: True, shown, not_loaded?} oder
    {ok: False, type: no_human|not_shown, error}."""
    if loaded:
        return {"ok": True, "shown": len(loaded), **({"not_loaded": len(failed)} if failed else {})}
    if humans == 0:
        return {"ok": False, "type": "no_human",
                "error": "no human in the call: the image was not shown to anyone (the card is kept "
                         "and shows up when someone opens the call page)"}
    if failed:
        return {"ok": False, "type": "not_shown",
                "error": "the image did not load in the call page (server lost it, e.g. after a "
                         "restart): send it again"}
    return {"ok": False, "type": "not_shown",
            "error": f"no call page confirmed the image within {int(ACK_WAIT_S)} s (page not "
                     "reloaded since the update, or offline): ask the human to reload, then send again"}



# ----- Server-Karten: gezeigt, sobald eine Seite die Datei geholt hat -------------------

class FetchWaiter:
    """GET /api/card/<room>/<id> mit gültiger Signatur = eine Call-Seite hat die Datei geladen
    (Karten, die der Server selbst in einen CLI-Raum legt; dort kommt kein vh.card_ack an)."""

    def __init__(self) -> None:
        self._w: dict[str, dict] = {}

    def expect(self, cid: str) -> None:
        import asyncio  # noqa: PLC0415

        self._w[cid] = {"n": 0, "ev": asyncio.Event()}

    def note(self, cid: str) -> None:
        w = self._w.get(cid)
        if w is not None:
            w["n"] += 1
            w["ev"].set()

    async def wait(self, cid: str, timeout: float | None = None) -> int:
        """-> Anzahl Abrufe bis zum ersten (danach ACK_GRACE_S für weitere) oder bis timeout."""
        import asyncio  # noqa: PLC0415

        w = self._w.get(cid)
        if w is None:
            return 0
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(w["ev"].wait(), timeout=ACK_WAIT_S if timeout is None else timeout)
            if w["n"]:
                await asyncio.sleep(min(ACK_GRACE_S, 0.5))
            return int(w["n"])
        finally:
            self._w.pop(cid, None)


FETCHES = FetchWaiter()
