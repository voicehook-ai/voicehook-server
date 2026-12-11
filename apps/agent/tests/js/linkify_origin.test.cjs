// linkify.js (Funnel PR B, Prüfung #1010): eigene Links schicken nur den Origin als Referer
// (rel=noopener, referrerPolicy=origin), fremde bleiben noopener noreferrer. Stub-DOM, über
// test_linkify_origin.py.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const WEB = path.join(__dirname, '../../../../web');

function linkifyAnchor(origin, url) {
  const made = [];
  const el = () => ({ children: [], appendChild(c) { this.children.push(c); return c; }, addEventListener() {} });
  const ctx = {
    URL, location: { origin },
    document: { createElement() { const a = el(); made.push(a); return a; }, createTextNode: (t) => ({ t }),
      createDocumentFragment: el },
  };
  ctx.window = ctx;
  vm.runInNewContext(fs.readFileSync(path.join(WEB, 'linkify.js'), 'utf8'), ctx);
  const root = el();
  ctx.vhLinkify(root, 'siehe ' + url + ' bitte');
  return made.find((a) => a.href === url);
}

test('linkify: eigener Link nur Origin als Referer, fremder Link noreferrer', () => {
  const own = linkifyAnchor('https://voicehook.ai', 'https://voicehook.ai/setup');
  assert.equal(own.rel, 'noopener');
  assert.equal(own.referrerPolicy, 'origin');
  for (const u of ['https://voicehook.ai.evil.example/setup', 'http://voicehook.ai/setup', 'https://www.voicehook.ai/setup']) {
    assert.equal(linkifyAnchor('https://voicehook.ai', u).rel, 'noopener noreferrer', u);   // nur exakt gleicher Origin
  }
  const ext = linkifyAnchor('https://voicehook.ai', 'https://example.org/x');
  assert.equal(ext.rel, 'noopener noreferrer');
  assert.equal(ext.referrerPolicy, undefined);
});
