#!/usr/bin/env python3
"""Bericht: Inline-Skripte in web/**/*.html zählen und auflisten (nur lesend).

  python3 scripts/csp_inline.py          # je Datei: Anzahl, Bytes, sha256
  python3 scripts/csp_inline.py --json   # dasselbe als JSON

Hintergrund: Die CSP läuft Report-Only mit script-src 'self'. Jedes Inline-Skript
(auch die importmap) erzeugt deshalb eine Meldung an /api/csp-report. Dieser Bericht
zeigt, was vor dem Scharfschalten ausgelagert oder per Hash/Nonce erlaubt werden muss.
Er ändert nichts und ist kein Gate: Web-PRs mit neuen Inline-Skripten bleiben grün.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
_SCRIPT = re.compile(r"<!--.*?-->|<script\b([^>]*)>(.*?)</script\s*>", re.I | re.S)  # Kommentare überspringen


def inline_scripts(web: Path = WEB) -> list[dict]:
    """[{file, line, type, bytes, sha256}] für jedes ausführbare Inline-Skript."""
    out = []
    for f in sorted(web.rglob("*.html")):
        if "vendor" in f.relative_to(web).parts:
            continue
        text = f.read_text(encoding="utf-8")
        for m in _SCRIPT.finditer(text):
            attrs, body = m.group(1), m.group(2)
            if attrs is None or re.search(r"\bsrc\s*=", attrs) or "ld+json" in attrs:
                continue
            raw = body.replace("\r\n", "\n").encode()
            kind = re.search(r'type\s*=\s*["\']?([\w/+-]+)', attrs)
            out.append({
                "file": str(f.relative_to(web.parent)),
                "line": text.count("\n", 0, m.start()) + 1,
                "type": kind.group(1) if kind else "classic",
                "bytes": len(raw),
                "sha256": "sha256-" + base64.b64encode(hashlib.sha256(raw).digest()).decode(),
            })
    return out


def main(argv: list[str]) -> int:
    rows = inline_scripts()
    if "--json" in argv:
        print(json.dumps(rows, indent=1))
        return 0
    for r in rows:
        print(f'{r["file"]}:{r["line"]}\t{r["type"]}\t{r["bytes"]} B\t{r["sha256"]}')
    files = len({r["file"] for r in rows})
    print(f"{len(rows)} Inline-Skripte in {files} Dateien ({len({r['sha256'] for r in rows})} verschiedene)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
