// Datenschutz im Call (web/call-privacy.js), node --test mit Fake-Uhr und Fake-Kanal.
// Läuft über apps/agent/tests/test_call_privacy_web.py in der normalen Suite.
// Geprüft: Hintergrund pausiert sofort und legt nach der Frist auf, Rückkehr fragt nach,
// eingefrorener Timer legt beim Zurückkommen auf; zweiter Tab übernimmt, alter gibt ab,
// Hierher holen tauscht; Browser-ID bleibt; In-App-Browser und Anleitung je Browser;
// hängende Mikro-Anfrage endet nach der Frist als blockiert.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const P = require(process.env.VH_CALL_PRIVACY || path.join(__dirname, '../../../../web/call-privacy.js'));

const UA = {
  iphoneSafari: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1',
  iphoneChrome: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/126.0.6478.54 Mobile/15E148 Safari/604.1',
  iphoneWebview: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148',
  claudeIos: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Claude/1.250.0',
  xIos: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Twitter for iPhone/10.50',
  linkedinIos: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 [LinkedInApp]/9.29.1',
  androidChrome: 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36',
  androidWebview: 'Mozilla/5.0 (Linux; Android 14; Pixel 8; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/126.0.0.0 Mobile Safari/537.36',
  macChrome: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36',
  macSafari: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15',
  winFirefox: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:127.0) Gecko/20100101 Firefox/127.0',
  winEdge: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 Edg/126.0.0.0',
};

test('In-App-Browser erkannt, normale Browser nicht', () => {
  assert.equal(P.inApp(UA.claudeIos), 'claude');
  assert.equal(P.inApp(UA.xIos), 'x');
  assert.equal(P.inApp(UA.linkedinIos), 'linkedin');
  assert.equal(P.inApp(UA.iphoneWebview), 'webview');
  assert.equal(P.inApp(UA.androidWebview), 'webview');
  for (const k of ['iphoneSafari', 'iphoneChrome', 'androidChrome', 'macChrome', 'macSafari', 'winFirefox', 'winEdge']) {
    assert.equal(P.inApp(UA[k]), '', k);
  }
});

test('Anleitung je Browser', () => {
  assert.equal(P.micHelpKey(UA.iphoneSafari), 'ios-safari');
  assert.equal(P.micHelpKey(UA.iphoneChrome), 'ios-app');
  assert.equal(P.micHelpKey(UA.androidChrome), 'android');
  assert.equal(P.micHelpKey(UA.macChrome), 'chrome');
  assert.equal(P.micHelpKey(UA.winEdge), 'chrome');
  assert.equal(P.micHelpKey(UA.macSafari), 'safari');
  assert.equal(P.micHelpKey(UA.macSafari, 5), 'ios-safari');   // iPad meldet sich als Mac
  assert.equal(P.micHelpKey(UA.winFirefox), 'firefox');
  assert.equal(P.micHelpKey(UA.claudeIos), 'inapp');
  assert.equal(P.micHelpKey('curl/8'), 'other');
});

test('Handy/Tablet/In-App: Hintergrund-Pause an, Rechner aus', () => {
  assert.ok(P.isMobile(UA.iphoneSafari));
  assert.ok(P.isMobile(UA.androidChrome));
  assert.ok(P.isMobile(UA.claudeIos));
  assert.ok(P.isMobile(UA.macSafari, false, 5));
  assert.ok(!P.isMobile(UA.macChrome, false, 0));
  assert.ok(!P.isMobile(UA.winFirefox, false, 0));
});

function store() {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k), m };
}

test('Browser-ID: zufällig, bleibt im Speicher, ohne Speicher trotzdem eine', () => {
  const s = store();
  const a = P.browserId(s);
  assert.match(a, /^[a-z0-9]{16}$/);
  assert.equal(P.browserId(s), a);
  assert.notEqual(P.browserId(store()), a);
  const broken = { getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); } };
  assert.match(P.browserId(broken), /^[a-z0-9]{16}$/);
});

function bg(t, ms = 60000) {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'], now: 1_000_000 });
  const ev = [];
  const g = P.bgGuard({ ms, onPause: () => ev.push('pause'), onHangup: () => ev.push('hangup'), onReturn: (i) => ev.push('return:' + i.away_ms) });
  return { g, ev };
}

test('Hintergrund: sofort Pause, nach 60 s auflegen', (t) => {
  const { g, ev } = bg(t);
  g.start();
  g.hidden();
  assert.deepEqual(ev, ['pause']);
  t.mock.timers.tick(59_000);
  assert.deepEqual(ev, ['pause']);
  t.mock.timers.tick(1_000);
  assert.deepEqual(ev, ['pause', 'hangup']);
  assert.equal(g.state().active, false);
  g.visible();
  assert.deepEqual(ev, ['pause', 'hangup']);
});

test('Hintergrund: Rückkehr vor der Frist fragt nach, kein Auflegen, Mikro bleibt bis resume pausiert', (t) => {
  const { g, ev } = bg(t);
  g.start(); g.hidden();
  t.mock.timers.tick(10_000);
  g.visible();
  assert.deepEqual(ev, ['pause', 'return:10000']);
  t.mock.timers.tick(120_000);
  assert.deepEqual(ev, ['pause', 'return:10000']);   // Timer gestoppt
  assert.equal(g.state().paused, true);              // erst der Klick (resume) gibt frei
  g.hidden();                                         // noch pausiert: keine zweite Pause
  assert.deepEqual(ev, ['pause', 'return:10000']);
  g.resume();
  g.hidden();
  assert.deepEqual(ev, ['pause', 'return:10000', 'pause']);
});

test('Hintergrund: eingefrorener Timer (iOS) legt beim Zurückkommen sofort auf', (t) => {
  const { g, ev } = bg(t);
  g.start(); g.hidden();
  t.mock.timers.setTime(1_000_000 + 61_000);   // Uhr läuft weiter, Timer feuerte nicht
  g.visible();
  assert.deepEqual(ev, ['pause', 'hangup']);
});

test('Hintergrund: außerhalb eines Calls nichts, stop räumt den Timer ab', (t) => {
  const { g, ev } = bg(t);
  g.hidden(); g.visible();
  assert.deepEqual(ev, []);
  g.start(); g.hidden(); g.stop();
  t.mock.timers.tick(120_000);
  assert.deepEqual(ev, ['pause']);
});

test('Hintergrund: Frist konfigurierbar', (t) => {
  const { g, ev } = bg(t, 5000);
  g.start(); g.hidden();
  t.mock.timers.tick(5000);
  assert.deepEqual(ev, ['pause', 'hangup']);
});

function bus() {
  const chans = [];
  return () => {
    const c = { onmessage: null, postMessage(m) { chans.filter((x) => x !== c).forEach((x) => x.onmessage && x.onmessage({ data: JSON.parse(JSON.stringify(m)) })); } };
    chans.push(c);
    return c;
  };
}

test('Zweiter Tab im selben Raum: neuer übernimmt, alter gibt ab; Hierher holen tauscht', () => {
  const ch = bus();
  const y = { a: 0, b: 0 };
  const a = P.tabGuard({ browserId: 'bid1', channel: ch(), onYield: () => y.a++ });
  const b = P.tabGuard({ browserId: 'bid1', channel: ch(), onYield: () => y.b++ });
  a.claim('orbit-prime-brisk-57DM');
  assert.deepEqual(y, { a: 0, b: 0 });
  b.claim('orbit-prime-brisk-57DM');
  assert.deepEqual(y, { a: 1, b: 0 });
  assert.equal(a.state().yielded, true);
  assert.equal(b.state().yielded, false);
  a.reclaim();
  assert.deepEqual(y, { a: 1, b: 1 });
  assert.equal(a.state().yielded, false);
  assert.equal(b.state().yielded, true);
});

test('Tabs: anderer Raum, beendeter Call oder fremde Browser-ID lösen nichts aus', () => {
  const ch = bus();
  let n = 0;
  const a = P.tabGuard({ browserId: 'bid1', channel: ch(), onYield: () => n++ });
  const b = P.tabGuard({ browserId: 'bid1', channel: ch() });
  const c = P.tabGuard({ browserId: 'other', channel: ch() });
  a.claim('room-a');
  b.claim('room-b');
  c.claim('room-a');
  assert.equal(n, 0);
  a.release();
  b.claim('room-a');
  assert.equal(n, 0);
});

test('Tabs ohne BroadcastChannel: storage-Ereignis als Ersatz', () => {
  const s = store();
  const listeners = [];
  const target = { addEventListener: (k, f) => listeners.push(f) };
  let n = 0;
  const a = P.tabGuard({ browserId: 'bid1', storage: s, target, onYield: () => n++ });
  a.claim('room-a');
  // anderer Tab schreibt; der Browser liefert das storage-Ereignis nur an die anderen Tabs
  const b = P.tabGuard({ browserId: 'bid1', storage: { setItem: (k, v) => listeners.forEach((f) => f({ key: k, newValue: v })), removeItem() {} } });
  b.claim('room-a');
  assert.equal(n, 1);
});

test('Mikro-Anfrage hängt: nach der Frist AbortError, späte Antwort meldet sich', async () => {
  let resolveLate;
  const hang = new Promise((r) => { resolveLate = r; });
  const late = [];
  await assert.rejects(P.withTimeout(hang, 20, (ok) => late.push(ok)), (e) => e.name === 'AbortError');
  resolveLate();
  await new Promise((r) => setTimeout(r, 5));
  assert.deepEqual(late, [true]);
  assert.equal(await P.withTimeout(Promise.resolve(7), 50), 7);
  await assert.rejects(P.withTimeout(Promise.reject(Object.assign(new Error('x'), { name: 'NotAllowedError' })), 50),
    (e) => e.name === 'NotAllowedError');
});
