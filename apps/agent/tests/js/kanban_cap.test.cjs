// Handy-Deckel im Kanban (Review Team 10.12.): erst nach Thema gruppieren, dann kürzen.
// Zieht fill/fillPlain aus web/kanban.js und führt sie mit kleinen DOM-Stubs aus.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const src = fs.readFileSync(path.join(__dirname, '..', '..', '..', '..', 'web', 'kanban.js'), 'utf8');
const a = src.indexOf('  function fill(list, arr, colKey, where, bud)');
const b = src.indexOf('  function col(key, title');
assert.ok(a > 0 && b > a, 'fill/fillPlain nicht gefunden');
const body = src.slice(a, b);

function run(cards, cap, shut) {
  const mk = (cls, txt) => ({ cls: cls || '', txt: txt || '', kids: [], dataset: {}, appendChild(k) { this.kids.push(k); return k; },
    setAttribute() {}, addEventListener() {}, set innerHTML(_) {} });
  const ctx = {
    window: {}, grpShut: shut || {}, ver: 0, draw() {},
    str: (v) => (v == null ? '' : String(v)),
    el: (tag, cls, txt) => mk(cls, txt),
    card: (c) => ({ card: c.nr }),
    T: (k, o) => k + ':' + (o && o.n),
  };
  vm.createContext(ctx);
  vm.runInContext(body + '\nthis.fill = fill;', ctx);
  const list = mk('list');
  const bud = cap < cards.length ? { left: cap, hidden: 0 } : null;
  ctx.fill(list, cards, 'col', 'kb', bud);
  const shown = [], heads = [];
  const walk = (n) => { if (n.card != null) shown.push(n.card); if (n.cls && n.cls.indexOf('vh-kb-gh') === 0) heads.push(n.kids.find((k) => k.txt).txt); (n.kids || []).forEach(walk); };
  walk(list);
  return { shown, heads, hidden: bud ? bud.hidden : 0 };
}

const cards = [];
for (let i = 0; i < 28; i++) cards.push({ nr: i, topic_key: 'solo' + i });
for (let i = 0; i < 6; i++) cards.push({ nr: 100 + i, topic_key: 'grp' });   // Gruppe über die Grenze 30 hinweg
for (let i = 0; i < 4; i++) cards.push({ nr: 200 + i, topic_key: 'solo-b' + i });

test('Gruppenkopf zählt alle Karten des Themas, auch über den Deckel hinaus', () => {
  const r = run(cards, 30);
  assert.deepStrictEqual(r.heads, ['kb.grp:6']);
});

test('genau cap Karten gezeichnet, Rest vollständig als ausgeblendet gezählt', () => {
  const r = run(cards, 30);
  assert.strictEqual(r.shown.length, 30);
  assert.strictEqual(r.hidden, cards.length - 30);
  assert.strictEqual(r.shown.length + r.hidden, cards.length);
});

test('Gruppe bleibt ein Block: ihre Karten stehen zusammen unter einem Kopf', () => {
  const r = run(cards, 30);
  const g = r.shown.filter((n) => n >= 100 && n < 200);
  assert.deepStrictEqual(g, [100, 101]);
  const r2 = run(cards, 60);
  assert.deepStrictEqual(r2.shown.filter((n) => n >= 100 && n < 200), [100, 101, 102, 103, 104, 105]);
  assert.strictEqual(r2.hidden, 0);
});

test('Gruppe ganz hinter dem Deckel: kein Kopf, alle Karten gezählt', () => {
  const r = run(cards, 10);
  assert.deepStrictEqual(r.heads, []);
  assert.strictEqual(r.shown.length, 10);
  assert.strictEqual(r.hidden, cards.length - 10);
});

test('ohne Deckel (Desktop) alles gezeichnet', () => {
  const r = run(cards, Infinity);
  assert.strictEqual(r.shown.length, cards.length);
  assert.deepStrictEqual(r.heads, ['kb.grp:6']);
});
