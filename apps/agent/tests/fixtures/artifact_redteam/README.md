Böse Beispieldateien für apps/agent/tests/test_artifact_redteam.py und tests/e2e/artifact_redteam_ui.py
(Red-Team der Artefakt-Karten, 22.10.2026). Nur Testdaten, keine echten Zugangsdaten oder Inhalte.
Große Dateien (Flate-Bombe, 2-MB-CSV, ReDoS-Markdown) erzeugen die Tests selbst.

- formula_injection.csv  Zellen mit = + - @ Tab CR, in Quotes, DDE in späterer Spalte
- bom_formula.csv        BOM vor =1+1
- xss_display.csv        HTML/Script in Zellen (Anzeige nur als Text)
- multiline_quotes.csv   Zeilenumbrüche in Quotes, nicht geschlossenes Quote
- xss_mix.md             raw HTML, javascript:/data:/vbscript:-Links in vielen Schreibweisen
- js_openaction.pdf      OpenAction-JavaScript, Launch, XFA-Script, javascript:-Link-Annotation
- cve_2024_4367_fontmatrix.pdf  FontMatrix-Injektion (pdf.js < 4.2.67)
- ps_function.pdf        PostScript-Funktion (Eval-Pfad, nur mit isEvalSupported)
- polyglot_ws_html.pdf   Leerraum vor %PDF-, danach HTML/Script (muss abgelehnt werden)
- polyglot_html_first.pdf HTML vor %PDF- (muss abgelehnt werden)
- giant_page.pdf         MediaBox 1 x 14400 (Canvas-Riese)
- pagetree_loop.pdf      zyklischer Seitenbaum
- benign.pdf             gültige Positivkontrolle
