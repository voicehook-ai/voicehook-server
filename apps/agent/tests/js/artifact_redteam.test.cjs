// Red-Team der Artefakt-Karten im Browser (Produktentscheidung 22.10.2026): Markdown, CSV, Linkify, Dateiname.
// Die Funktionen kommen direkt aus web/voice.html (VH_PAGE, sonst voice.html) und laufen in einem
// kleinen Stub-DOM (nur createElement/TextNode/Fragment). Läuft über test_artifact_redteam.py.
// Böse Fälle: XSS-Mix (raw HTML, javascript:/data:/vbscript:-Links), ReDoS mit '[' und '](',
// ')'-Kaskade in Linkify, riesige Tabelle, '*a'-Kaskade, CSV mit 2 Mio. Spalten / 2-MB-Zelle /
// 1 Mio. Zeilen, Bidi-Override im Dateinamen. Zeitgrenzen großzügig (devbox ist oft ausgelastet);
// vor dem Fix lagen dieselben Fälle bei 10 s bis über 120 s.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const PAGE = process.env.VH_PAGE || path.join(__dirname, '../../../../web/voice.html');
const FIX = path.join(__dirname, '../fixtures/artifact_redteam');
const SRC = fs.readFileSync(PAGE, 'utf8');

function slice(start, end) {
  const i = SRC.indexOf(start);
  assert.ok(i >= 0, 'fehlt: ' + start);
  const j = SRC.indexOf(end, i);
  assert.ok(j > i, 'Ende fehlt: ' + end);
  return SRC.slice(i, j);
}
function line(start) { return slice(start, '\n'); }

// ---- Stub-DOM ------------------------------------------------------------------------------
class Node {
  constructor(tag, text) { this.tagName = tag; this.children = []; this._text = text || ''; this.attrs = {}; this.dataset = {}; this._after = []; }
  addEventListener() {}   // linkify.js hängt stopPropagation an (Klick auf Link löst nichts anderes aus)
  appendChild(c) { if (c.tagName === '#frag') { this.children.push(...c.children); c.children = []; } else this.children.push(c); return c; }
  append(...cs) { cs.forEach((c) => this.appendChild(c)); }
  after(c) { this._after.push(c); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] === undefined ? null : this.attrs[k]; }
  get textContent() { return this.tagName === '#text' ? this._text : this.children.map((c) => c.textContent).join(''); }
  set textContent(v) { if (this.tagName === '#text') this._text = String(v); else { this.children = []; if (v !== '') this.children.push(new Node('#text', String(v))); } }
  cloneNode(deep) {
    const n = new Node(this.tagName, this._text);
    for (const k of ['href', 'target', 'rel', 'className', 'title']) if (this[k] !== undefined) n[k] = this[k];
    Object.assign(n.attrs, this.attrs);
    if (deep) n.children = this.children.map((c) => c.cloneNode(true));
    return n;
  }
}
const document = {
  createElement: (t) => new Node(t.toLowerCase()),
  createTextNode: (s) => new Node('#text', String(s)),
  createDocumentFragment: () => new Node('#frag'),
};
function walk(n, f) { f(n); n.children.forEach((c) => walk(c, f)); n._after.forEach((c) => walk(c, f)); }
function count(n) { let k = 0; walk(n, (x) => { if (x.tagName !== '#text') k++; }); return k; }

// Zentrale Link-Funktion (web/linkify.js, #868): die Karten-Links laufen darüber, also mit prüfen, nicht umgehen
const LINKIFY = fs.readFileSync(path.join(path.dirname(PAGE), 'linkify.js'), 'utf8');
const code = [
  'var window = this;',
  LINKIFY,
  line('function vhCardLinkOk('),
  line('function vhMdLinkOk('),
  line('function vhCardName('),
  slice('// CSV: Trennzeichen erkennen', 'function vhCardsList()'),
  'this.api = { vhCardLinkOk, vhMdLinkOk, vhCardName, vhCsvRows, vhCsvInto, vhMdInline, vhMdInto, vhLinkify, vhCsvCache, vhMdCache };',
].join('\n');
const ctx = { document, URL, Map, Set, Math, Number, String, Array, Infinity, vhT: (k, o) => k + (o ? JSON.stringify(o) : '') };
vm.createContext(ctx);
vm.runInContext(code, ctx);
const A = ctx.api;

function ms(f) { const t = process.hrtime.bigint(); const r = f(); return [Number(process.hrtime.bigint() - t) / 1e6, r]; }
function md(txt, id) { const box = document.createElement('div'); A.vhMdInto(box, txt, id); return box; }
const OK_TAGS = new Set(['div', 'p', 'h1', 'h2', 'h3', 'h4', 'strong', 'em', 'code', 'pre', 'a', 'ul', 'ol', 'li',
  'blockquote', 'table', 'tr', 'th', 'td', 'hr', '#text', '#frag']);

// ---- Markdown ------------------------------------------------------------------------------
test('Markdown XSS-Mix: nur erlaubte Tags, Links nur http/https/mailto, HTML bleibt Text', () => {
  const box = md(fs.readFileSync(path.join(FIX, 'xss_mix.md'), 'utf8'));
  const bad = [], hrefs = [];
  walk(box, (n) => { if (!OK_TAGS.has(n.tagName)) bad.push(n.tagName); if (n.tagName === 'a') hrefs.push(n.href); });
  assert.deepEqual(bad, []);
  for (const h of hrefs) assert.match(h, /^(https?:|mailto:)/i, h);
  assert.ok(hrefs.length >= 1, 'Positivkontrolle: https-Link bleibt klickbar');
  assert.ok(box.textContent.includes('<script>alert(1)</script>'));
});

test('Markdown-Links: mailto ja, javascript in allen Schreibweisen nein', () => {
  const box = md('[m](mailto:a@b.example) [M](MAILTO:x@y.example) [j](javascript:alert(1)) [k]( javascript:alert(1)) [t](java\tscript:x) [d](data:text/html,x) [g](https://ok.example/a)');
  const hrefs = []; walk(box, (n) => { if (n.tagName === 'a') hrefs.push(n.href); });
  assert.deepEqual(hrefs, ['mailto:a@b.example', 'MAILTO:x@y.example', 'https://ok.example/a']);
  assert.equal(A.vhMdLinkOk('mailto:a@b.example'), true);
  assert.equal(A.vhMdLinkOk('\u0001javascript:alert(1)'), false);
  assert.equal(A.vhCardLinkOk('mailto:a@b.example'), false);   // Link-Karten bleiben http(s)
});

test('ReDoS: viele "[" ohne "]" bleiben linear (MD-1)', () => {
  const [t, box] = ms(() => md('x['.repeat(100000)));
  assert.ok(t < 3000, `${t} ms`);
  assert.ok(box.textContent.length >= 100000);
  const [t2] = ms(() => md('[a](x'.repeat(40000)));
  assert.ok(t2 < 3000, `${t2} ms`);
  const [t3] = ms(() => md('`a'.repeat(100000) + '\n\n' + '**a'.repeat(60000) + '\n\n' + '_a'.repeat(100000)));
  assert.ok(t3 < 3000, `${t3} ms`);
});

test('ReDoS: URL mit tausenden ")" bleibt linear (MD-2), Link ohne Klammerrest', () => {
  const [t, box] = ms(() => md('http://a' + ')'.repeat(200000)));
  assert.ok(t < 3000, `${t} ms`);
  const el = document.createElement('div');
  const [t2] = ms(() => A.vhLinkify(el, 'siehe https://ok.example/x' + ')'.repeat(100000)));
  assert.ok(t2 < 3000, `${t2} ms`);
  const a = el.children.find((n) => n.tagName === 'a');
  assert.equal(a.href, 'https://ok.example/x');
  const ok = document.createElement('div');
  A.vhLinkify(ok, 'Wiki (https://de.wikipedia.org/wiki/A_(B)). Ende');
  assert.equal(ok.children.find((n) => n.tagName === 'a').href, 'https://de.wikipedia.org/wiki/A_(B)');
  assert.ok(box.textContent.length > 0);
});

test('Riesige Markdown-Tabelle und *a-Kaskade: Knoten gedeckelt, Hinweis gekürzt (MD-3)', () => {
  const wide = '|' + 'a|'.repeat(300000) + '\n|' + '-|'.repeat(300000) + '\n' + ('|' + 'b|'.repeat(1000) + '\n').repeat(500);
  const [t, box] = ms(() => md(wide));
  assert.ok(t < 4000, `${t} ms`);
  assert.ok(count(box) <= 6000, 'Knoten ' + count(box));
  let tr = 0, maxCells = 0;
  walk(box, (n) => { if (n.tagName === 'tr') { tr++; maxCells = Math.max(maxCells, n.children.length); } });
  assert.ok(maxCells <= 50 && tr <= 201, `${tr} Zeilen, ${maxCells} Zellen`);
  const [t2, box2] = ms(() => md('*a'.repeat(300000)));
  assert.ok(t2 < 4000, `${t2} ms`);
  assert.ok(count(box2) <= 6000, 'Knoten ' + count(box2));
  const [, box3] = ms(() => md(('- *x* [l](https://ok.example)\n').repeat(2000)));
  assert.ok(count(box3) <= 6000, 'Knoten ' + count(box3));
  let cut = false; walk(box3, (n) => { if (n.textContent === 'cards.cut') cut = true; });
  assert.ok(cut, 'Hinweis "gekürzt"');
});

test('Markdown-DOM je Karte gecacht: zweiter Aufbau parst nicht neu', () => {
  const txt = '# T\n\n' + 'Absatz mit *kursiv* und https://ok.example\n\n'.repeat(200);
  const a = md(txt, 'aaaaaaaaaaaaaaaa');
  assert.ok(A.vhMdCache.has('aaaaaaaaaaaaaaaa'));
  const b = md('ANDERER TEXT', 'aaaaaaaaaaaaaaaa');
  assert.equal(b.textContent, a.textContent);
});

// ---- CSV -----------------------------------------------------------------------------------
test('CSV-Parser: 2 Mio. Spalten, 2-MB-Zelle, 1 Mio. Zeilen gedeckelt und schnell (CSV-2)', () => {
  let [t, r] = ms(() => A.vhCsvRows(';'.repeat(2000000) + '\nx\n', 21));
  assert.ok(t < 3000, `cols ${t} ms`);
  assert.ok(r.rows[0].length <= 50, 'Spalten ' + r.rows[0].length);
  assert.equal(r.total, 2);
  [t, r] = ms(() => A.vhCsvRows('a;' + 'x'.repeat(2000000) + '\n1;2\n', 21));
  assert.ok(t < 3000, `cell ${t} ms`);
  assert.ok(r.rows[0][1].length <= 500, 'Zelle ' + r.rows[0][1].length);
  [t, r] = ms(() => A.vhCsvRows('a;b\n'.repeat(1000000), 21));
  assert.ok(t < 3000, `rows ${t} ms`);
  assert.equal(r.rows.length, 21);
  assert.equal(r.total, 1000000);
  // Quote-Zustand zählt auch nach dem Deckel richtig: Zeilenumbruch im Quote ist keine Zeile
  r = A.vhCsvRows('h\n' + 'x\n'.repeat(30) + '"a\nb"\nz\n', 5);
  assert.equal(r.total, 33);
});

test('CSV-Anzeige: Formeln und HTML nur als Text, Original unverändert, Ergebnis gecacht', () => {
  const box = document.createElement('div');
  A.vhCsvInto(box, fs.readFileSync(path.join(FIX, 'formula_injection.csv'), 'utf8'), 'bbbbbbbbbbbbbbbb');
  const cells = []; walk(box, (n) => { if (n.tagName === 'td' || n.tagName === 'th') cells.push(n.textContent); });
  assert.ok(cells.some((c) => c.startsWith('=HYPERLINK(')), 'Anzeige zeigt das Original');
  assert.ok(A.vhCsvCache.has('bbbbbbbbbbbbbbbb'));
  const box2 = document.createElement('div');
  A.vhCsvInto(box2, fs.readFileSync(path.join(FIX, 'xss_display.csv'), 'utf8'));
  const tags = []; walk(box2, (n) => tags.push(n.tagName));
  assert.ok(tags.every((x) => ['div', 'table', 'thead', 'tbody', 'tr', 'th', 'td', '#text'].includes(x)), tags.join(','));
  assert.ok(box2.textContent.includes('<script>alert(2)</script>'));
});

// ---- Dateiname -----------------------------------------------------------------------------
test('Dateiname: Bidi-Override, Null-Breite, C0/C1 entfernt (CSV-3)', () => {
  assert.equal(A.vhCardName('evil‮csv.exe'), 'evilcsv.exe');
  assert.equal(A.vhCardName('a​b⁦c⁩d﻿e\u0085f\u0007g'), 'abcdefg');
  assert.equal(A.vhCardName('Bericht Q3.pdf'), 'Bericht Q3.pdf');
  assert.equal(A.vhCardName(42), '');
  assert.equal(A.vhCardName('x'.repeat(500)).length, 120);
});
