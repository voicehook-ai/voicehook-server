// Besuchslernen: reine Logik aus web/besuch.js (Säuberung build, Seitengruppen, Wahl, Modus). node --test.
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');
const B = require(path.join(__dirname, '..', '..', '..', '..', 'web', 'besuch.js'));

// Der Ort einer Seite mit allem, was nie raus darf.
const CTX = { pathname: '/r/geheim-slug-123', search: '?invite=ABCDEF&name=Erika&utm_source=Reddit&utm_campaign=launch1&utm_term=geheim&q=suchwort',
  referrer: 'https://www.reddit.com/r/ClaudeAI/comments/abc/geheim?x=1', hostname: 'voicehook.ai', lang: 'de',
  title: 'Raum geheim', href: 'https://voicehook.ai/r/geheim-slug-123?invite=ABCDEF' };
const SECRETS = ['geheim', 'ABCDEF', 'invite', 'Erika', 'erika', 'example.com', '/r/', '203.0.113', 'comments', 'ClaudeAI', 'suchwort', 'gesagt', 'voicehook.ai', 'http'];
const leak = (o) => SECRETS.filter((s) => JSON.stringify(o).includes(s));

test('Seitengruppen: nur die feste Liste, Raum-Slug nie sichtbar', () => {
  const cases = { '/': 'home', '': 'home', '/en': 'home', '/en/': 'home', '/voice.html': 'home', '/en.html': 'home',
    '/r/geheim-slug-123': 'room', '/r/x/': 'room', '/setup': 'setup', '/setup.html': 'setup',
    '/guides/talk-to-claude-code-by-voice': 'guides', '/anleitung/ki-ruft-dich-an': 'guides', '/docs/mcp': 'docs',
    '/login': 'login', '/aufladen': 'aufladen', '/account': 'konto', '/konto': 'konto', '/datenschutz': 'legal',
    '/privacy': 'legal', '/impressum': 'legal', '/imprint': 'legal', '/device': 'other', '/admin-funnel.html': 'other',
    '/rooms': 'other', '/s/abc': 'other' };
  for (const [p, g] of Object.entries(cases)) assert.strictEqual(B.pageGroup(p), g, p);
  for (const p of Object.keys(cases)) assert.ok(B.GROUPS.includes(B.pageGroup(p)));
});

test('Referrer nur als Host, eigene Seite und Unlesbares zählen nicht', () => {
  assert.strictEqual(B.refHost('https://www.reddit.com/r/ClaudeAI/comments/abc/geheim?x=1', 'voicehook.ai'), 'reddit.com');
  assert.strictEqual(B.refHost('https://news.ycombinator.com/item?id=1', 'voicehook.ai'), 'news.ycombinator.com');
  assert.strictEqual(B.refHost('https://voicehook.ai/r/geheim', 'voicehook.ai'), '');
  assert.strictEqual(B.refHost('https://www.voicehook.ai/', 'voicehook.ai'), '');
  assert.strictEqual(B.refHost('http://192.168.1.20/intern', 'voicehook.ai'), '');
  assert.strictEqual(B.refHost('http://localhost:3000/', 'voicehook.ai'), '');
  assert.strictEqual(B.refHost('android-app://com.slack/', 'voicehook.ai'), '');
  assert.strictEqual(B.refHost('', 'voicehook.ai'), '');
  assert.strictEqual(B.refHost('kein url', 'voicehook.ai'), '');
});

test('utm-Werte: nur kurze Wörter, nie E-Mail, IP oder freier Text', () => {
  assert.strictEqual(B.word('Reddit'), 'reddit');
  assert.strictEqual(B.word('show_hn-2026.11'), 'show_hn-2026.11');
  for (const bad of ['erika@example.com', '203.0.113.9', 'zwei worte', 'a/b', '', null, undefined, 'x'.repeat(65), 'ä']) {
    assert.strictEqual(B.word(bad), '', String(bad));
  }
});

test('Dauer-Eimer', () => {
  assert.deepStrictEqual([0, 9999, 10000, 59999, 60000, 299999, 300000, 3600000, NaN, -5].map(B.durBucket),
    ['<10s', '<10s', '10-60s', '10-60s', '1-5m', '1-5m', '>5m', '>5m', '<10s', '<10s']);
});

test('Säuberung: page_viewed trägt nur Gruppe, Sprache, Quelle, Kampagne, Referrer-Host, egal was gemeldet wird', () => {
  const out = B.build('page_viewed', { group: 'geheim', lang: 'xx', source: 'geheim', url: CTX.href, title: CTX.title }, CTX);
  assert.deepStrictEqual(out, { e: 'page_viewed', p: { lang: 'de', source: 'reddit', campaign: 'launch1', ref_host: 'reddit.com', group: 'room' } });
  assert.deepStrictEqual(B.build('page_viewed', null, { pathname: '/', search: '', referrer: '', hostname: 'voicehook.ai', lang: 'en' }),
    { e: 'page_viewed', p: { lang: 'en', group: 'home' } });
  const odd = B.build('page_viewed', {}, { pathname: '/login', search: '?utm_source=erika@example.com&utm_campaign=zwei%20worte', referrer: 'http://203.0.113.9/x', hostname: 'voicehook.ai' });
  assert.deepStrictEqual(odd, { e: 'page_viewed', p: { lang: 'de', group: 'login' } });
});

test('Säuberung: jedes Ereignis trägt nur {e, p}, Werte außerhalb der Wortmenge und fremde Schlüssel fallen weg', () => {
  for (const name of Object.keys(B.EVENTS)) {
    const bad = { room: 'geheim-slug-123', invite: 'ABCDEF', email: 'erika@example.com', text: 'das habe ich gesagt', url: CTX.href, id: 'geheim' };
    for (const k of Object.keys(B.EVENTS[name])) bad[k] = 'Geheim Slug/123?invite=ABCDEF';   // passt in keine Wortmenge
    const out = B.build(name, bad, Object.assign({}, CTX, { search: '?invite=ABCDEF&name=Erika', referrer: '' }));
    assert.deepStrictEqual(Object.keys(out).sort(), ['e', 'p'], name);
    assert.deepStrictEqual(leak(out), [], name);
    const allowed = new Set([...Object.keys(B.EVENTS[name]), 'group']);
    for (const k of Object.keys(out.p)) assert.ok(allowed.has(k), name + '.' + k);
    assert.strictEqual(out.p.group, 'room');
  }
  assert.strictEqual(B.build('mic_denied', { reason: 'NotAllowedError' }, CTX).p.reason, 'NotAllowedError');
  assert.strictEqual(B.build('mic_denied', { reason: 'Permission denied by user Erika' }, CTX).p.reason, undefined);
  assert.deepStrictEqual(B.build('call_left', { dur_bucket: '1-5m', reason: 'hangup' }, CTX).p, { dur_bucket: '1-5m', reason: 'hangup', group: 'room' });
  assert.strictEqual(B.build('checkout_clicked', { amount_cents: 2000 }, CTX).p.amount_cents, 2000);
  for (const v of ['2000', 20.5, -1, 0, 1e9, NaN]) assert.ok(!('amount_cents' in B.build('checkout_clicked', { amount_cents: v }, CTX).p), String(v));
});

test('Säuberung: fremde Ereignisse gehen nie raus, kaputter Kontext führt nie zu einer Adresse', () => {
  for (const name of ['$pageview', '$identify', '$autocapture', 'irgendwas', '', undefined, null, 'constructor', 'toString', '__proto__', 'hasOwnProperty']) {
    assert.strictEqual(B.build(name, {}, CTX), null, String(name));
  }
  assert.deepStrictEqual(B.build('first_speech', {}, undefined), { e: 'first_speech', p: { group: 'home' } });
  assert.deepStrictEqual(B.build('first_speech', {}, { pathname: '/r/geheim-slug-123?invite=ABCDEF' }), { e: 'first_speech', p: { group: 'room' } });
});

test('Wahl: Ja gilt 365 Tage, Nein bleibt, Unlesbares ist keine Wahl', () => {
  const now = Date.parse('2026-11-26T12:00:00Z');
  const c = (o) => B.choiceOf(typeof o === 'string' ? o : JSON.stringify(o), now);
  assert.strictEqual(c({ c: 'yes', t: '2026-11-26' }), 'yes');
  assert.strictEqual(c({ c: 'yes', t: '2025-11-27' }), 'yes');
  assert.strictEqual(c({ c: 'yes', t: '2025-11-25' }), '');
  assert.strictEqual(c({ c: 'yes', t: '2027-01-01' }), '');   // Datum in der Zukunft: nicht trauen
  assert.strictEqual(c({ c: 'yes' }), '');
  assert.strictEqual(c({ c: 'no', t: '2020-01-01' }), 'no');
  assert.strictEqual(c({ c: 'no' }), 'no');
  for (const bad of ['', 'yes', '{', 'null', '[]', '{"c":"maybe"}']) assert.strictEqual(c(bad), '', bad);
  assert.strictEqual(B.choiceOf(null, now), '');
  assert.strictEqual(B.CONSENT_DAYS, 365);
});

test('Modus: was ein Fenster darf, hängt nur an Stufe, Wahl, GPC und Speicher', () => {
  const m = B.modeOf;
  assert.deepStrictEqual(['', 'yes', 'no'].map((c) => m('all', c, false, true)), ['anon', 'id', 'none']);
  assert.deepStrictEqual(['', 'yes', 'no'].map((c) => m('consent', c, false, true)), ['none', 'id', 'none']);
  for (const stage of ['off', '', undefined, 'ALL', 'irgendwas']) for (const c of ['', 'yes', 'no']) assert.strictEqual(m(stage, c, false, true), 'none');
  for (const stage of ['all', 'consent']) for (const c of ['', 'yes', 'no']) {
    assert.strictEqual(m(stage, c, true, true), 'none');    // GPC
    assert.strictEqual(m(stage, c, false, false), 'none');  // Wahl nicht speicherbar
  }
});

test('Kennung: nur eine UUID, optional mit dem Zusatz :k', () => {
  assert.deepStrictEqual(B.parseId('11111111-2222-4333-8444-555555555555'), { id: '11111111-2222-4333-8444-555555555555', linked: false });
  assert.deepStrictEqual(B.parseId('11111111-2222-4333-8444-555555555555:k'), { id: '11111111-2222-4333-8444-555555555555', linked: true });
  for (const bad of ['', null, 'acc_0123456789abcdef01234567', 'erika@example.com', '11111111-2222-4333-8444-555555555555:x', 'geheim-slug-123']) assert.strictEqual(B.parseId(bad), null, String(bad));
});

test('Texte: zwei gleichwertige Knöpfe, ein Satz, DE und EN, ohne Gedankenstriche', () => {
  assert.deepStrictEqual([B.TEXT.de.yes, B.TEXT.de.no, B.TEXT.en.yes, B.TEXT.en.no], ['Einverstanden', 'Nein danke', 'OK', 'No thanks']);
  for (const l of ['de', 'en']) for (const v of Object.values(B.TEXT[l])) assert.ok(v && !/[–—]/.test(v));
});
