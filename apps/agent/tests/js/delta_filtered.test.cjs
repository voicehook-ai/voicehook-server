// Gefiltert (web/delta-filtered.js, Topic delta.filtered von Remo #924), node --test.
// Läuft über apps/agent/tests/test_delta_filtered_web.py in der normalen Suite.
// Geprüft: Besitzer sieht Eintrag mit Grund-Label, Nicht-Besitzer und fremder Absender sehen nichts,
// unbekannter Grund bleibt als Rohwert, neueste oben, Portionen ohne Obergrenze, Kürzen und Ganz-anzeigen.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const F = require(path.join(__dirname, '../../../../web/delta-filtered.js'));

const DE = { 'filt.r.dedupe': 'Wiederholung', 'filt.r.invented': 'erfunden', 'filt.r.leak': 'Prompt geschützt' };
const t = (k) => (DE[k] != null ? DE[k] : k);
const OWNER = { fromWorker: true, owner: true };
const pkt = (reason, text, at) => JSON.stringify({ reason, text, at });

test('Besitzer sieht Eintrag mit Grund', () => {
  const s = F.store();
  assert.equal(s.add(pkt('dedupe', 'Milan trägt die Daten ein.', 1762790400), OWNER), true);
  const v = s.view();
  assert.equal(v.n, 1);
  assert.equal(v.rows[0].text, 'Milan trägt die Daten ein.');
  assert.equal(v.rows[0].at, 1762790400 * 1000);
  assert.equal(F.label(v.rows[0].reason, t), 'Wiederholung');
});

test('Nicht-Besitzer und fremder Absender sehen nichts', () => {
  const s = F.store();
  assert.equal(s.add(pkt('dedupe', 'x', 1), { fromWorker: true, owner: false }), false);
  assert.equal(s.add(pkt('dedupe', 'x', 1), { fromWorker: false, owner: true }), false);
  assert.equal(s.add(pkt('dedupe', 'x', 1), null), false);
  assert.equal(s.add('kein json', OWNER), false);
  assert.equal(s.view().n, 0);
  assert.equal(s.size(), 0);
});

test('unbekannter Grund bleibt als Rohwert sichtbar', () => {
  const s = F.store();
  assert.equal(s.add(pkt('ganz_neu_x', 'Satz.', 5), OWNER), true);
  assert.equal(s.add(JSON.stringify({ text: 'ohne Grund' }), OWNER), true);
  const v = s.view();
  assert.equal(v.n, 2);
  assert.deepEqual(v.rows.map((r) => F.label(r.reason, t)).sort(), ['?', 'ganz_neu_x']);
  assert.equal(F.label('invented:notify,ticket', t), 'erfunden (notify, ticket)');
  assert.equal(F.label('access_refusal', t), 'access_refusal');   // Label fehlt im Wörterbuch: Rohwert
});

test('Prompt-Leak ohne Text', () => {
  const s = F.store();
  s.add(pkt('leak', '', 2), OWNER);
  const r = s.view().rows[0];
  assert.equal(r.text, '');
  assert.equal(F.label(r.reason, t), 'Prompt geschützt');
});

test('neueste oben, Portionen ohne Obergrenze', () => {
  const s = F.store();
  const N = F.STEP * 3 + 2;
  for (let i = 1; i <= N; i++) s.add(pkt('dedupe', 'Satz ' + i, i), OWNER);
  let v = s.view();
  assert.equal(v.n, N);
  assert.equal(v.rows.length, F.STEP);
  assert.equal(v.rows[0].text, 'Satz ' + N);
  assert.equal(v.rest, N - F.STEP);
  while (s.view().rest > 0) s.more();
  v = s.view();
  assert.equal(v.rows.length, N);
  assert.equal(v.rows[N - 1].text, 'Satz 1');
});

test('langer Text gekürzt, Klick zeigt ihn ganz', () => {
  const s = F.store();
  const long = 'Wort '.repeat(60).trim();
  s.add(pkt('dedupe', long, 1), OWNER);
  let r = s.view().rows[0];
  assert.equal(r.cut, true);
  assert.ok(r.show.length < long.length && r.show.endsWith('…'));
  s.toggle(r.id);
  r = s.view().rows[0];
  assert.equal(r.open, true);
  assert.equal(r.show, long);
});

test('reset leert je Call', () => {
  const s = F.store();
  s.add(pkt('dedupe', 'x', 1), OWNER);
  s.reset();
  assert.equal(s.view().n, 0);
});
