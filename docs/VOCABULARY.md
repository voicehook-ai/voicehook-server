# Eigenes Vokabular (Spracherkennung je Konto)

Jedes angemeldete Konto hat eine private Wortliste und eine Korrektur-Liste. Beides gilt in
jedem Call, den das Konto bezahlt oder angemeldet erstellt hat. Code: `apps/agent/vocab.py`.

## API (nur angemeldet, nur das eigene Konto)

`GET /api/me/vocab` liefert `{terms, fixes: [{wrong, right}], limits}`.

`POST /api/me/vocab` mit `{"terms": [...], "fixes": [{"wrong": "...", "right": "..."}]}`
fügt hinzu. Doppelte (Groß/Klein egal) werden ignoriert, eine schon
bekannte Fehlhörung behält ihr erstes Ziel. Jede Korrektur trägt `right` auch in die
Wortliste ein. Antwort: der neue Stand plus `added: {terms, fixes}`.

Anmeldung wie bei den anderen `/api/me/*`-Routen: Header `X-Wallet-Token` eines angemeldeten Kontos.
Wortliste aus einer Datei (ein Begriff je Zeile) einspielen:

```sh
jq -R -s '{terms: (split("\n") | map(select(length > 0)))}' liste.txt \
  | curl -sS -X POST https://voicehook.ai/api/me/vocab \
      -H "X-Wallet-Token: $VH_WALLET" -H 'Content-Type: application/json' --data-binary @- \
  | jq .added
```

`POST /api/me/vocab/delete` mit `{"terms": [...], "fixes": ["<falsch>", ...]}` löscht eigene
Einträge (Kontoseite `/konto`, Modul `web/konto-vocab.js`).

## Operator-Agent im Call (ohne Login des Menschen)

`POST /api/bridge/vocab` (gleicher Body wie `POST /api/me/vocab`), MCP-Tool `add_vocab`, CLI
`voicehook-agent vocab add "Trello" --wrong "Erzähli"`. Bearer = Bridge-/MCP-Session oder
LiveKit-Token einer per WebRTC verbundenen CLI (`vh.role` agent). Ziel ist das Konto, das
den Call bezahlt (aktive Wallet-Bindung, sonst angemeldeter Ersteller), genau wie beim
Laden im Worker. Nur hinzufügen, nie lesen oder löschen; Antwort nur Anzahlen
(`added`, `total`, `call_left`, `reloaded`). Grenzen: 20 Einträge je Anfrage, 100 je Call,
10 Anfragen je Call in 10 Minuten. Gast-Call ohne Konto: 409. Beendeter Call: 410.
Audit: Tabelle `vocab_audit` (Zeit, Konto, Raum, Quelle, Operator-Identität, Anzahlen),
nie Begriffe.

Danach schickt der Server dem Voicebot ein leeres LiveKit-Datenpaket (Topic `vh.vocab`,
vom Server, nur an Teilnehmer kind AGENT). Der Worker liest die Liste selbst aus der DB:
Korrekturen gelten sofort (beide Modi), im Normal-Modus gehen die Keyterms per
`update_options` an Deepgram (das Plugin verbindet den Stream neu, deshalb erst in einer
Sprechpause). Die Live-Wortliste (System-Instruktion) gilt ab dem nächsten Call. Änderungen
auf der Kontoseite gelten ab dem nächsten Call.

## Wirkung im Call

- Normal-Modus: bis zu 100 Begriffe gehen als Deepgram-nova-3-`keyterm` an die Erkennung
  (Deepgram-Grenze: 100 Begriffe, 500 Token je Anfrage). Ziele von Korrekturen zuerst,
  dann die Wortliste in ihrer Reihenfolge.
- Live-Modus: die ganze Wortliste steht in der System-Instruktion von Gemini Live.
- Beide Modi: die Korrektur-Liste wird auf das Nutzer-Transkript angewandt, bevor es an
  Delta, den Browser und die Agenten geht (ganze Wörter, Groß/Klein egal, ein Durchgang).

## Grenzen und Datenschutz

Höchstens 500 Begriffe und 500 Korrekturen, je 50 Zeichen. Der Worker lädt die Liste beim
Job-Start serverseitig; sie steht nie in Raum-Metadaten oder anderen für Teilnehmer
sichtbaren Kanälen. Logs enthalten nur Anzahlen, nie Begriffe.
