// Merge-Logik "Meine Styles am Konto" (web/style-sync.js), node --test.
// Läuft über apps/agent/tests/test_style_sync_merge.py in der normalen Suite.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const S = require(process.env.VH_STYLE_SYNC || path.join(__dirname, '../../../../web/style-sync.js'));

let seq = 0;
const newId = () => 'new' + (++seq);
const st = (id, name, extra) => Object.assign({ id, name, t: 1000, pal: 'ice', palette: null,
  vals: { size: '0.155', brightness: '1' }, n: 4000, hd: true, akku: 'normal', akkuCustom: false, img: '' }, extra || {});
const ids = (list) => list.map(x => x.id);
const names = (list) => list.map(x => x.name);
const NOW = 5000;
const run = (o) => S.merge(Object.assign({ now: NOW, newId, meta: { base: {}, dead: {} }, seeds: [] }, o));

test('Vereinigung nach ID: lokal + Server, beides wird hochgeladen', () => {
  const r = run({ local: [st('a', 'live')], server: [st('b', 'wild')] });
  assert.deepEqual(ids(r.items), ['a', 'b']);
  assert.deepEqual(ids(r.push).sort(), ['a', 'b']);
  assert.equal(r.dirty, true);
  assert.deepEqual(r.added, ['b']);
});

test('Lesefehler (kein Array vom Server): nichts ändern, nichts senden', () => {
  const local = [st('a', 'live')];
  for (const server of [null, undefined, { items: [] }, 'x']) {
    const r = run({ local, server });
    assert.equal(r.ok, false);
    assert.equal(r.push, null);
    assert.equal(r.dirty, false);
    assert.deepEqual(r.items, local);
  }
});

test('Neuer gewinnt: nur dort geändert -> Server-Stand, nur hier geändert -> lokaler Stand', () => {
  const base = { a: 2000 };
  const r1 = run({ local: [st('a', 'alt', { u: 2000 })], server: [st('a', 'neu', { u: 3000 })], meta: { base, dead: {} } });
  assert.deepEqual(names(r1.items), ['neu']);
  assert.equal(r1.conflicts.length, 0);
  assert.equal(r1.dirty, false);
  const r2 = run({ local: [st('a', 'neu', { u: 3000 })], server: [st('a', 'alt', { u: 2000 })], meta: { base, dead: {} } });
  assert.deepEqual(names(r2.items), ['neu']);
  assert.deepEqual(names(r2.push), ['neu']);
  assert.equal(r2.dirty, true);
});

test('Regel 2: gleiche ID, abweichende Parameter, beide geändert -> beide behalten, Server als Kopie mit Zusatz', () => {
  const r = run({ local: [st('a', 'live', { vals: { size: '0.2' }, u: 4000 })],
                  server: [st('a', 'live', { vals: { size: '0.1' }, u: 3000 })], meta: { base: { a: 2000 }, dead: {} } });
  assert.equal(r.items.length, 2);
  assert.equal(r.items[0].id, 'a');
  assert.equal(r.items[0].vals.size, '0.2');           // lokale Fassung unverändert unter ihrer ID
  assert.equal(r.items[1].name, 'live (2)');            // Server-Fassung als Kopie
  assert.equal(r.items[1].vals.size, '0.1');
  assert.notEqual(r.items[1].id, 'a');
  assert.deepEqual(ids(r.push).sort(), ['a', r.items[1].id].sort());
  assert.equal(r.conflicts.length, 1);
});

test('Regel 2: nie abgeglichen (Erst-Upload) und abweichend -> beide behalten', () => {
  const r = run({ local: [st('a', 'live', { vals: { size: '0.2' } })], server: [st('a', 'live', { vals: { size: '0.1' } })] });
  assert.deepEqual(names(r.items), ['live', 'live (2)']);
});

test('Gleicher Name, andere ID -> beide behalten (nie nach Namen ersetzen)', () => {
  const r = run({ local: [st('a', 'live')], server: [st('b', 'live', { vals: { size: '0.3' } })] });
  assert.deepEqual(ids(r.items), ['a', 'b']);
});

test('Tombstone löscht abgeglichenes, seither unverändertes Item', () => {
  const r = run({ local: [st('a', 'live', { u: 2000 })], server: [{ id: 'a', del: true, u: 3000 }],
                  meta: { base: { a: 2000 }, dead: {} } });
  assert.deepEqual(r.items, []);
  assert.deepEqual(r.removed, ['a']);
  assert.deepEqual(r.push, [{ id: 'a', del: true, u: 3000 }]);
});

test('Regel 3: Tombstone löscht NIE ein lokales, noch nie hochgeladenes Item', () => {
  const r = run({ local: [st('a', 'live', { u: 2000 })], server: [{ id: 'a', del: true, u: 3000 }] });
  assert.deepEqual(ids(r.items), ['a']);
  assert.deepEqual(r.removed, []);
  assert.equal(r.push.find(e => e.id === 'a').del, undefined);   // wird wieder hochgeladen
});

test('Regel 3: Tombstone löscht kein seit dem Abgleich lokal geändertes Item', () => {
  const r = run({ local: [st('a', 'live neu', { u: 4000 })], server: [{ id: 'a', del: true, u: 3000 }],
                  meta: { base: { a: 2000 }, dead: {} } });
  assert.deepEqual(names(r.items), ['live neu']);
});

test('Hier gelöscht: Tombstone wird gesendet; dort nach dem Löschen geändert: bleibt', () => {
  const r1 = run({ local: [], server: [st('a', 'live', { u: 2000 })], meta: { base: { a: 2000 }, dead: { a: 2500 } } });
  assert.deepEqual(r1.items, []);
  assert.deepEqual(r1.push, [{ id: 'a', del: true, u: 2500 }]);
  const r2 = run({ local: [], server: [st('a', 'live', { u: 2600 })], meta: { base: { a: 2000 }, dead: { a: 2500 } } });
  assert.deepEqual(ids(r2.items), ['a']);
});

const SEED = { id: 'mux6v0xy9m', name: 'live', t: 1, pal: 'ice', palette: null, vals: { size: '0.155' }, img: 'data:image/webp;base64,AAAA', zoom: 0.5 };

test('Vorbelegung (unverändert) wird nie hochgeladen', () => {
  const copy = JSON.parse(JSON.stringify(SEED));
  const older = Object.assign({}, copy); delete older.zoom;          // Kopie von vor dem Zoom-Hotfix
  for (const it of [copy, older]) {
    const r = run({ local: [it], server: [], seeds: [SEED] });
    assert.deepEqual(r.push, []);
    assert.equal(r.dirty, false);
    assert.deepEqual(ids(r.items), [SEED.id]);                       // lokal bleibt sie
  }
});

test('Vorbelegung umbenannt oder Inhabers Original (mit Akku/HD/Partikelzahl) wird hochgeladen', () => {
  const renamed = Object.assign({}, SEED, { name: 'live!', u: 3000 });
  const original = Object.assign({}, SEED, { n: 4000, hd: true, akku: 'ultra', akkuCustom: false });
  for (const it of [renamed, original]) {
    const r = run({ local: [it], server: [], seeds: [SEED] });
    assert.deepEqual(ids(r.push), [SEED.id]);
  }
});

test('Vorbelegung hier, Inhabers Original auf dem Server: Server gewinnt ohne Kopie', () => {
  const original = Object.assign({}, SEED, { n: 4000, hd: true, akku: 'ultra', u: 9000 });
  const r = run({ local: [Object.assign({}, SEED)], server: [original], seeds: [SEED] });
  assert.equal(r.items.length, 1);
  assert.equal(r.items[0].akku, 'ultra');
});

test('Gelöschte Vorbelegung: Tombstone geht hoch, anderes Gerät verliert die unveränderte Vorbelegung', () => {
  const r1 = run({ local: [], server: [], seeds: [SEED], meta: { base: {}, dead: { [SEED.id]: 2000 } } });
  assert.deepEqual(r1.push, [{ id: SEED.id, del: true, u: 2000 }]);
  const r2 = run({ local: [Object.assign({}, SEED)], server: r1.push, seeds: [SEED] });
  assert.deepEqual(r2.items, []);
});

test('Idempotent: Ergebnis noch einmal zusammenführen -> nichts zu senden, lokal gleich', () => {
  const r1 = run({ local: [st('a', 'live'), st('c', 'x')], server: [st('b', 'wild'), { id: 'z', del: true, u: 1 }] });
  const meta = S.afterPush(r1.meta, r1.push);
  const r2 = run({ local: r1.items, server: r1.push, meta });
  assert.equal(r2.dirty, false);
  assert.equal(r2.localChanged, false);
  // Reihenfolge auf dem Server egal
  const r3 = run({ local: r1.items, server: r1.push.slice().reverse(), meta });
  assert.equal(r3.dirty, false);
});

test('Grenze: Server-Stand bleibt, neue lokale nur bis maxLive (Rest bleibt lokal)', () => {
  const local = [st('l1', 'a'), st('l2', 'b'), st('l3', 'c')];
  const r = run({ local, server: [st('s1', 's')], maxLive: 2 });
  assert.equal(r.push.filter(e => !e.del).length, 2);
  assert.ok(r.push.some(e => e.id === 's1'));
  assert.equal(r.overflow, 2);
  assert.equal(r.items.length, 4);
});

test('Zu großes Vorschaubild geht ohne Bild hoch, lokal bleibt es', () => {
  const big = 'data:image/png;base64,' + 'A'.repeat(60000);
  const r = run({ local: [st('a', 'live', { img: big })], server: [] });
  assert.equal(r.push[0].img, '');
  assert.equal(r.items[0].img, big);
});

test('Übernehmen eines geteilten Styles: neue ID, Namenskonflikt -> Zusatz, nichts ersetzt', () => {
  const mine = [st('a', 'live'), st('b', 'live (2)')];
  const it = S.importShared(mine, { name: 'live', pal: 'fire', palette: null, vals: { size: '0.1' } }, 7000, newId);
  assert.equal(it.name, 'live (3)');
  assert.ok(!['a', 'b'].includes(it.id));
  assert.equal(it.u, 7000);
  const it2 = S.importShared(mine, { name: 'neu', pal: 'fire', palette: null, vals: {} }, 7000, newId);
  assert.equal(it2.name, 'neu');
  assert.equal(S.suffixName('x'.repeat(24), new Set()), 'x'.repeat(20) + ' (2)');
});
