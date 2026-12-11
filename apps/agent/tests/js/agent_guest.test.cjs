// Gast am Agenten-Chip (Produktentscheidung 12.11.: Heads treten immer mit Schlüssel bei), node --test.
// Läuft über apps/agent/tests/test_agent_guest_web.py. Holt vhAgentGuestFor und vhAgentChipText
// aus web/voice.html (Quelle, kein Nachbau) und prüft: ohne vh.owner_agent=1 steht Gast am Chip,
// mit '1' nicht; Attribut nachträglich gesetzt nimmt Gast weg.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SRC = fs.readFileSync(process.env.VH_VOICE_HTML || path.join(__dirname, '../../../../web/voice.html'), 'utf8');

function fn(name) {
  const i = SRC.indexOf(`function ${name}(`);
  assert.ok(i >= 0, name);
  let d = 0, j = SRC.indexOf('{', i);
  for (; j < SRC.length; j++) { if (SRC[j] === '{') d++; else if (SRC[j] === '}' && --d === 0) break; }
  return SRC.slice(i, j + 1);
}

function page(lang) {
  const dict = lang === 'en' ? { 'pres.guest': 'guest' } : { 'pres.guest': 'Gast' };
  const ctx = { vhAgentLabelById: {}, vhAgentGuestById: {}, vhOpEmoji: {}, vhAgentEmojiShow: true,
    vhBrandFromIdentity: (id) => id, vhT: (k) => dict[k] || k };
  vm.createContext(ctx);
  vm.runInContext(fn('vhAgentGuestFor') + '\n' + fn('vhAgentChipText'), ctx);
  // wie vhRememberAgentLabel: Label und Gast je Identität merken
  ctx.remember = (p) => { ctx.vhAgentLabelById[p.identity] = p.attributes['vh.name']; ctx.vhAgentGuestById[p.identity] = ctx.vhAgentGuestFor(p); };
  return ctx;
}

test('Agent ohne vh.owner_agent: Gast am Chip (DE)', () => {
  const c = page('de');
  c.remember({ identity: 'op-1', attributes: { 'vh.role': 'agent', 'vh.name': 'Remo' } });
  assert.equal(c.vhAgentChipText('op-1'), 'Remo · Gast');
});

test('Agent ohne vh.owner_agent: guest am Chip (EN)', () => {
  const c = page('en');
  c.remember({ identity: 'op-1', attributes: { 'vh.role': 'agent', 'vh.name': 'Remo' } });
  assert.equal(c.vhAgentChipText('op-1'), 'Remo · guest');
});

test('eigener Agent (vh.owner_agent=1): wie bisher, kein Gast', () => {
  const c = page('de');
  c.remember({ identity: 'op-2', attributes: { 'vh.role': 'agent', 'vh.name': 'Nele', 'vh.owner_agent': '1' } });
  assert.equal(c.vhAgentChipText('op-2'), 'Nele');
  c.vhOpEmoji['op-2'] = { e: '🔧' };
  assert.equal(c.vhAgentChipText('op-2'), '🔧 Nele');
});

test('andere Werte als "1" zählen nicht als Schlüssel', () => {
  const c = page('de');
  for (const v of ['0', 'true', '', 1]) assert.equal(c.vhAgentGuestFor({ attributes: { 'vh.owner_agent': v } }), true, String(v));
  assert.equal(c.vhAgentGuestFor({}), true);
});

test('Attribut kommt nach dem Beitritt: Gast verschwindet', () => {
  const c = page('de');
  const p = { identity: 'op-3', attributes: { 'vh.role': 'agent', 'vh.name': 'Timo' } };
  c.remember(p);
  assert.match(c.vhAgentChipText('op-3'), /Gast/);
  p.attributes = { ...p.attributes, 'vh.owner_agent': '1' };
  c.remember(p);
  assert.doesNotMatch(c.vhAgentChipText('op-3'), /Gast/);
});
