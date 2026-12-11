// Besuchslernen: Ablauf in web/besuch.js (Laden, Stufe, Wahl, Senden, Aufräumen) als Verhalten.
// Ein kleines Fenster-Modell: Dokument, localStorage mit Zugriffsprotokoll, fetch (Schalter und
// Ereignis-Endpunkt), Zeitgeber. Mehrere Fenster teilen sich einen Speicher und erfahren
// Änderungen wie im Browser: NACH der laufenden Aufgabe des schreibenden Fensters.
// Regressionsfälle aus den Prüfungen von PR #1011: B1, W1, K1, K3, K4, K6, K7, N3, N5. node --test.
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');
const B = require(path.join(__dirname, '..', '..', '..', '..', 'web', 'besuch.js'));

const TODAY = new Date().toISOString().slice(0, 10);
const YES = JSON.stringify({ c: 'yes', t: TODAY });
const NO = JSON.stringify({ c: 'no', t: TODAY });
const ID1 = '11111111-2222-4333-8444-555555555555';
const tick = () => new Promise((r) => setImmediate(r));
const settle = async () => { await tick(); await tick(); await tick(); };

// Gemeinsamer Speicher aller Fenster eines Browsers, mit Protokoll jedes Zugriffs.
function world(init) {
  const w = { data: new Map(Object.entries(init || {})), tabs: [], log: [], mute: false };
  w.keys = () => [...w.data.keys()].sort();
  w.get = (k) => (w.data.has(k) ? w.data.get(k) : null);
  // w.eager: die anderen Fenster erfahren JEDEN Schreibzugriff sofort, also auch den Zustand zwischen
  // zwei Schreibzugriffen (so in Chromium gemessen, wenn die Fenster in getrennten Prozessen laufen).
  w.emit = (from, key) => { if (w.mute) return;
    const go = () => w.tabs.forEach((t) => { if (t !== from) t.fire('storage', { key }); });
    if (w.eager) go(); else setImmediate(go); };
  w.writes = () => w.log.filter((x) => x[0] !== 'get').map((x) => x.join(':'));
  w.reads = () => [...new Set(w.log.filter((x) => x[0] === 'get').map((x) => x[1]))].sort();
  return w;
}

function node(tag) {
  const n = { tagName: tag, children: [], attrs: {}, style: {}, className: '', listeners: {}, parent: null, textContent: '' };
  n.setAttribute = (k, v) => { n.attrs[k] = v; };
  n.getAttribute = (k) => n.attrs[k];
  n.addEventListener = (t, f) => { (n.listeners[t] = n.listeners[t] || []).push(f); };
  n.appendChild = (c) => { c.parent = n; n.children.push(c); return c; };
  n.insertBefore = (c) => { c.parent = n; n.children.unshift(c); return c; };
  n.remove = () => { if (n.parent) n.parent.children = n.parent.children.filter((x) => x !== n); n.parent = null; };
  n.contains = (x) => x === n || n.children.some((c) => c.contains && c.contains(x));
  n.getBoundingClientRect = () => ({ left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 });
  n.classList = { contains: () => false };
  Object.defineProperty(n, 'firstChild', { get: () => n.children[0] || null });
  return n;
}

// Ein Fenster. o: { world, ls: 'ok'|'null'|'throws'|'nowrite', gpc, path, search, stage (Text = sofort, undefined = hängt),
//                   onEvent(payload, headers) -> Antwort-JSON oder nichts (204) }
function tab(o) {
  o = o || {};
  const w = o.world || world();
  const t = { world: w, events: [], fetches: [], timers: [], cookieWrites: [], winL: {}, docL: {}, pendingCfg: [], beacons: 0, searches: 0 };
  const lsMode = o.ls || 'ok';
  const storage = {
    getItem: (k) => { w.log.push(['get', k]); return w.get(k); },
    setItem: (k, v) => { w.log.push(['set', k]); if (lsMode === 'nowrite') throw new Error('QuotaExceededError'); w.data.set(k, String(v)); w.emit(t, k); },
    removeItem: (k) => { w.log.push(['del', k]); if (w.data.has(k)) { w.data.delete(k); w.emit(t, k); } },
    key: (i) => { w.log.push(['key', i]); return [...w.data.keys()][i] || null; },
    get length() { return w.data.size; },
  };
  const D = { head: node('head'), body: node('body'), documentElement: { lang: o.lang || 'de' }, readyState: 'complete',
    referrer: o.referrer || '', visibilityState: 'visible' };
  let cookie = '';
  Object.defineProperty(D, 'cookie', { get: () => cookie, set: (v) => { t.cookieWrites.push(String(v)); cookie = String(v); } });
  D.createElement = (tag) => node(tag);
  D.createTextNode = (s) => ({ text: s, contains: () => false });
  D.getElementById = (id) => [...D.head.children, ...D.body.children].find((n) => n.id === id) || null;
  D.querySelectorAll = (sel) => { if (/^button,/.test(sel)) t.searches++; return []; };   // SEL der Platzsuche
  D.querySelector = () => null;
  D.createTreeWalker = () => ({ nextNode: () => null });
  D.createRange = () => ({});
  D.addEventListener = (ty, f) => { (t.docL[ty] = t.docL[ty] || []).push(f); };
  const sessionLog = [];
  const sessionStorage = { getItem: (k) => { sessionLog.push(k); return null; }, setItem: (k) => { sessionLog.push(k); }, removeItem: (k) => { sessionLog.push(k); }, key: () => null, length: 0 };
  const W = { document: D, navigator: { globalPrivacyControl: o.gpc === true ? true : undefined, sendBeacon: () => { t.beacons++; return true; } },
    location: { pathname: o.path || '/', search: o.search || '', origin: 'https://voicehook.ai', hostname: 'voicehook.ai' },
    sessionStorage, crypto: globalThis.crypto, innerHeight: 800, innerWidth: 1280,
    setTimeout: (f) => { t.timers.push(f); return t.timers.length; },
    getComputedStyle: () => ({}),
    addEventListener: (ty, f) => { (t.winL[ty] = t.winL[ty] || []).push(f); },
    fetch: (url, opts) => {
      opts = opts || {};
      t.fetches.push({ url, method: opts.method || 'GET', headers: opts.headers || {}, body: opts.body, keepalive: opts.keepalive });
      if (url === B.CONFIG_URL) {
        return new Promise((res) => { const go = (j) => res({ ok: j !== null, status: j === null ? 500 : 200, json: () => Promise.resolve(j) });
          if (o.stage !== undefined) go(typeof o.stage === 'string' ? { stage: o.stage } : o.stage); else t.pendingCfg.push(go); });
      }
      const payload = JSON.parse(opts.body);
      t.events.push({ e: payload.e, p: payload.p, id: payload.id, headers: opts.headers || {}, keys: Object.keys(payload).sort() });
      const ans = o.onEvent ? o.onEvent(payload, opts.headers || {}) : null;
      return Promise.resolve(ans ? { ok: true, status: 200, json: () => Promise.resolve(ans) } : { ok: true, status: 204, json: () => Promise.reject(new Error('leer')) });
    },
  };
  W.top = W; W.self = W;
  Object.defineProperty(W, 'localStorage', { get: () => { if (lsMode === 'throws') throw new Error('SecurityError'); return lsMode === 'null' ? null : storage; } });
  t.W = W; t.D = D; t.sessionLog = sessionLog;
  t.fire = (ty, ev) => { (t.winL[ty] || []).forEach((f) => f(ev || {})); (t.docL[ty] || []).forEach((f) => f(ev || {})); };
  t.answerConfig = async (j) => { t.pendingCfg.splice(0).forEach((go) => go(typeof j === 'string' ? { stage: j } : j)); await settle(); };
  t.bar = () => D.body.children.find((n) => n.id === 'vh-besuch') || null;
  t.buttons = () => { const b = t.bar(); return b ? b.children.find((c) => c.className === 'vh-besuch-row').children.map((x) => x.textContent) : []; };
  t.click = (label) => { const b = t.bar(); assert.ok(b, 'keine Leiste'); const btn = b.children.find((c) => c.className === 'vh-besuch-row').children.find((x) => x.textContent === label);
    assert.ok(btn, 'kein Knopf ' + label); btn.listeners.click.forEach((f) => f({})); };
  t.names = () => t.events.map((e) => e.e);
  t.posts = () => t.fetches.filter((f) => f.url === B.EVENT_URL);
  t.configs = () => t.fetches.filter((f) => f.url === B.CONFIG_URL);
  t.api = B.install(W);
  w.tabs.push(t);
  return t;
}

test('Stufe all, frisch: Zählung ohne Kennung, nichts gespeichert, nur die eigene Wahl gelesen', async () => {
  const t = tab({ stage: 'all', path: '/r/geheim-slug-123', search: '?invite=ABCDEF&name=Erika&utm_source=reddit' }); await settle();
  t.api.track('cta_clicked', { name: 'start_call', room: 'geheim-slug-123' });
  t.api.track('mic_denied', { reason: 'NotAllowedError' });
  assert.deepStrictEqual(t.names(), ['page_viewed', 'cta_clicked', 'mic_denied']);
  for (const e of t.events) {
    assert.deepStrictEqual(e.keys, ['e', 'p']);                               // keine Kennung
    assert.deepStrictEqual(e.headers, { 'Content-Type': 'application/json' }); // kein Wallet-Token, keine Browser-ID
  }
  assert.deepStrictEqual(t.events[0].p, { lang: 'de', source: 'reddit', group: 'room' });
  assert.ok(!JSON.stringify(t.events).match(/geheim|ABCDEF|Erika|invite|voicehook\.ai/));
  assert.deepStrictEqual(t.world.writes(), []);                               // kein Schreiben, kein Löschen
  assert.deepStrictEqual(t.world.reads(), [B.STORE_KEY]);                     // gelesen wird nur die eigene Wahl
  assert.deepStrictEqual([t.sessionLog.length, t.cookieWrites.length, t.beacons], [0, 0, 0]);
  assert.deepStrictEqual(t.configs()[0].headers, {});
  assert.ok(t.posts().every((f) => f.method === 'POST' && f.keepalive === true));
  assert.deepStrictEqual(t.buttons(), ['Nein danke', 'Einverstanden']);
  assert.strictEqual(t.bar().attrs.role, 'region'); assert.ok(t.bar().attrs['aria-label']);
  assert.strictEqual(t.D.body.firstChild, t.bar());                           // vorn im Dokument (Tastatur)
});

test('Stufe consent, frisch: Leiste, aber bis zum Ja keine einzige Sendung', async () => {
  const t = tab({ stage: 'consent' }); await settle();
  t.api.track('cta_clicked', { name: 'login' }); t.api.track('room_joined', { mode: 'normal' });
  assert.deepStrictEqual([t.posts().length, t.world.writes().length], [0, 0]);
  t.api.track('call_left', { dur_bucket: '<10s', reason: 'hangup' }); t.timers.splice(0).forEach((f) => f());
  t.click('Einverstanden'); await settle();
  assert.deepStrictEqual(t.names(), ['consent_given', 'page_viewed']);
  assert.ok(t.events.every((e) => e.id === t.world.get(B.ID_KEY)));
});

test('Stufe off, kaputte oder fehlende Antwort: keine Leiste, nichts gesendet, nichts gespeichert', async () => {
  for (const stage of ['off', { stage: 'ALLES' }, {}, null, { enabled: true }]) {
    const t = tab({ stage }); await settle();
    t.api.track('cta_clicked', { name: 'login' });
    assert.deepStrictEqual([t.bar(), t.posts().length, t.world.writes().length], [null, 0, 0], JSON.stringify(stage));
  }
});

test('Ja: genau zwei eigene Einträge, ab dann mit Kennung und Merkmalen der Seite', async () => {
  const w = world({ 'vh-anon-v1': 'a1b2c3d4e5f60718293a4b5c6d7e8f90', 'vh-wallet-v1': 'vhw_test', 'vh-theme-v1': 'dark' });
  const t = tab({ world: w, stage: 'all', path: '/r/geheim-slug-123', search: '?invite=ABCDEF' }); await settle();
  assert.deepStrictEqual(t.names(), ['page_viewed']);
  t.click('Einverstanden'); await settle();
  assert.strictEqual(t.bar(), null);
  assert.deepStrictEqual(w.keys().filter((k) => /besuch/.test(k)), [B.STORE_KEY, B.ID_KEY].sort());
  const id = w.get(B.ID_KEY); assert.ok(B.parseId(id) && !B.parseId(id).linked);
  t.api.track('room_joined', { mode: 'invite' });
  assert.deepStrictEqual(t.names(), ['page_viewed', 'consent_given', 'room_joined']);   // page_viewed nicht doppelt
  assert.deepStrictEqual(t.events.map((e) => e.id), [undefined, id, id]);
  assert.deepStrictEqual(t.events[2].headers, { 'Content-Type': 'application/json', 'X-Wallet-Token': 'vhw_test', 'X-Anon-Id': 'a1b2c3d4e5f60718293a4b5c6d7e8f90' });
  assert.deepStrictEqual(t.events[2].keys, ['e', 'id', 'p']);
  assert.ok(![...w.data.values()].join(' ').match(/geheim|ABCDEF|invite|\/r\//));       // nichts von der Adresse im Speicher
  assert.deepStrictEqual([t.sessionLog.length, t.cookieWrites.length], [0, 0]);
  // K6: nächste Seite, Abruf der Stufe mit denselben Merkmalen; gleiche Kennung, keine Leiste
  const t2 = tab({ world: w, stage: 'all', path: '/setup' }); await settle();
  assert.deepStrictEqual(t2.configs()[0].headers, { 'X-Wallet-Token': 'vhw_test', 'X-Anon-Id': 'a1b2c3d4e5f60718293a4b5c6d7e8f90' });
  assert.deepStrictEqual([t2.bar(), t2.names(), t2.events[0].id], [null, ['page_viewed'], id]);
});

test('Nein: danach gar nichts, auch keine Zählung, kein Abruf beim nächsten Laden', async () => {
  const t = tab({ stage: 'all' }); await settle();
  const n = t.posts().length;
  t.click('Nein danke'); await settle();
  assert.deepStrictEqual(t.world.keys(), [B.STORE_KEY]); assert.strictEqual(t.world.get(B.STORE_KEY), NO);
  t.api.track('cta_clicked', { name: 'login' }); t.fire('pageshow');
  assert.deepStrictEqual([t.bar(), t.posts().length - n], [null, 0]);
  const t2 = tab({ world: t.world, stage: 'all' }); await settle();
  t2.api.track('cta_clicked', { name: 'login' });
  assert.deepStrictEqual([t2.bar(), t2.fetches.length], [null, 0]);
});

test('B1: Widerruf in Fenster B gilt in Fenster A sofort, mit und ohne storage-Ereignis', async () => {
  for (const mute of [false, true]) {
    const w = world();
    const a = tab({ world: w, stage: 'all' }); await settle(); a.click('Einverstanden'); await settle();
    const b = tab({ world: w, stage: 'all', path: '/datenschutz' }); await settle();
    const n = a.posts().length; assert.ok(n >= 2 && b.names().length === 1);
    w.mute = mute;
    b.api.open(); b.click('Nein danke'); await settle();
    assert.deepStrictEqual(w.keys(), [B.STORE_KEY]);                // Kennung weg, nur die Wahl bleibt
    a.api.track('cta_clicked', { name: 'start_call' }); a.api.track('room_joined', { mode: 'normal' });
    a.fire('pageshow'); a.fire('visibilitychange');
    assert.strictEqual(a.posts().length, n, 'mute=' + mute);         // auch keine Zählung ohne Kennung
    assert.deepStrictEqual(w.keys(), [B.STORE_KEY]);
    assert.strictEqual(a.api.state().mode, 'none');
  }
});

test('N5: ein Fenster, das ein fremdes Ja sieht, sendet mit der Kennung dieses Ja, nie mit einer eigenen', async () => {
  const w = world();
  const a = tab({ world: w, stage: 'all' }); await settle(); a.click('Einverstanden'); await settle();
  const b = tab({ world: w, stage: 'all' }); await settle();
  const alt = w.get(B.ID_KEY);
  b.api.open(); b.click('Nein danke'); await settle();
  let writes = w.log.length;
  b.api.open(); b.click('Einverstanden');
  // Reihenfolge im schreibenden Fenster: erst die Kennung, dann die Wahl
  assert.deepStrictEqual(w.log.slice(writes).filter((x) => x[0] === 'set').map((x) => x[1]), [B.ID_KEY, B.STORE_KEY]);
  await settle();
  const neu = w.get(B.ID_KEY); assert.ok(neu && neu !== alt);
  const n = a.events.length;
  a.api.track('cta_clicked', { name: 'login' });
  assert.deepStrictEqual(a.events.slice(n).map((e) => e.id), [neu]);   // A nimmt die gespeicherte Kennung
  assert.strictEqual(w.get(B.ID_KEY), neu);                            // und überschreibt sie nicht
  assert.ok(!JSON.stringify(a.events.slice(n)).includes(alt));
  // Fenster A sieht die Schreibzugriffe einzeln: erst die Kennung (Wahl noch "no"), dann die Wahl.
  w.eager = true;
  b.api.open(); b.click('Nein danke'); await settle();
  b.api.open(); b.click('Einverstanden'); await settle();
  const drei = w.get(B.ID_KEY);
  assert.ok(B.parseId(drei) && drei !== neu, 'A hat die Kennung des fremden Ja weggeräumt');
  assert.strictEqual(b.events[b.events.length - 1].id, drei);          // consent_given aus B
  a.api.track('cta_clicked', { name: 'login' });
  assert.deepStrictEqual([a.events[a.events.length - 1].id, w.get(B.ID_KEY)], [drei, drei]);
  w.eager = false;
  // realistisch verzögert: Fenster A sieht die Wahl "yes" schon, die Kennung fehlt noch (z. B. geleert).
  w.mute = true; w.data.delete(B.ID_KEY);
  a.api.track('cta_clicked', { name: 'topup' }); b.api.track('cta_clicked', { name: 'topup' });
  const ids = [a.events[a.events.length - 1].id, b.events[b.events.length - 1].id];
  assert.ok(B.parseId(ids[0]) && ids[0] === ids[1] && ids[0] === w.get(B.ID_KEY));   // eine neue, in beiden dieselbe
});

test('W1: Nein, während die Antwort des Servers aussteht, wird nicht überfahren', async () => {
  const w = world({ [B.STORE_KEY]: YES, [B.ID_KEY]: ID1 });
  const t = tab({ world: w });                                       // Stufe hängt
  assert.strictEqual(t.configs().length, 1);
  t.api.track('cta_clicked', { name: 'login' });                     // Stufe unbekannt: nichts
  t.api.open(); t.click('Nein danke');
  await t.answerConfig('all');
  t.api.track('cta_clicked', { name: 'login' });
  assert.deepStrictEqual([t.posts().length, t.bar()], [0, null]);
  assert.deepStrictEqual(w.keys(), [B.STORE_KEY]); assert.strictEqual(w.get(B.STORE_KEY), NO);
});

test('K1: unter GPC keine Leiste, kein Abruf, keine Zählung; "Auswahl ändern" zeigt nur den Hinweis', async () => {
  const t = tab({ stage: 'all', gpc: true }); await settle();
  t.api.track('cta_clicked', { name: 'login' });
  assert.deepStrictEqual([t.bar(), t.fetches.length, t.world.writes().length], [null, 0, 0]);
  t.api.open();
  assert.deepStrictEqual(t.buttons(), ['Schließen']);
  assert.match(JSON.stringify(t.bar().children[0].children.map((s) => s.children[0].text)), /Global Privacy Control/);
  t.click('Schließen'); await settle();
  assert.deepStrictEqual([t.bar(), t.world.keys().length, t.fetches.length], [null, 0, 0]);
  // früheres Ja: Ja und Kennung werden gelöscht; später ohne GPC wird wieder gefragt
  const w = world({ [B.STORE_KEY]: YES, [B.ID_KEY]: ID1, 'vh-theme-v1': 'dark' });
  const g = tab({ world: w, stage: 'all', gpc: true }); await settle();
  assert.deepStrictEqual([w.keys(), g.fetches.length], [['vh-theme-v1'], 0]);
  const later = tab({ world: w, stage: 'consent' }); await settle();
  assert.ok(later.bar()); assert.strictEqual(later.posts().length, 0);
  // ein gespeichertes Nein bleibt unter GPC stehen
  const w3 = world({ [B.STORE_KEY]: NO }); tab({ world: w3, stage: 'all', gpc: true }); await settle();
  assert.strictEqual(w3.get(B.STORE_KEY), NO);
});

test('K3: kein Puffer. Ein Ereignis geht sofort oder gar nicht, nach dem Nein nichts mehr', async () => {
  const t = tab({ stage: 'all' }); await settle(); t.click('Einverstanden'); await settle();
  t.api.track('cta_clicked', { name: 'start_delta' });
  const n = t.posts().length;                                        // schon draußen, ein Versuch
  t.api.open(); t.click('Nein danke'); await settle();
  t.api.track('room_joined', { mode: 'normal' }); t.timers.splice(0).forEach((f) => f()); await settle();
  assert.strictEqual(t.posts().length, n);
  // Fehler beim Senden: keine Wiederholung
  const f = tab({ stage: 'all' }); await settle();
  f.W.fetch = (url, opts) => { f.fetches.push({ url, method: opts.method }); return Promise.reject(new Error('Netz')); };
  f.api.track('cta_clicked', { name: 'login' }); await settle(); f.timers.splice(0).forEach((x) => x()); await settle();
  assert.strictEqual(f.fetches.filter((x) => x.url === B.EVENT_URL).length, 2);   // page_viewed + dieser eine Versuch
});

test('K4: Widerruf und erneutes Ja geben eine neue Kennung', async () => {
  const t = tab({ stage: 'all' }); await settle(); t.click('Einverstanden'); await settle();
  const alt = t.world.get(B.ID_KEY);
  t.api.open(); t.click('Nein danke'); await settle();
  assert.strictEqual(t.world.get(B.ID_KEY), null);
  t.api.open(); t.click('Einverstanden'); await settle();
  const neu = t.world.get(B.ID_KEY);
  assert.ok(B.parseId(neu) && neu !== alt);
  const last = t.events[t.events.length - 1];
  assert.deepStrictEqual([last.e, last.id], ['consent_given', neu]);
});

test('K7: Wahl über "Auswahl ändern" vor der Antwort des Servers', async () => {
  const nein = tab({ path: '/datenschutz' });
  nein.api.open(); nein.click('Nein danke');
  await nein.answerConfig('all');
  assert.deepStrictEqual([nein.bar(), nein.posts().length], [null, 0]);          // Leiste bleibt weg, keine Zählung
  const ja = tab({ path: '/datenschutz' });
  ja.api.open(); ja.click('Einverstanden');
  assert.strictEqual(ja.posts().length, 0);                                       // Stufe unbekannt: noch nichts
  await ja.answerConfig('consent');
  assert.deepStrictEqual(ja.names(), ['consent_given', 'page_viewed']);           // geht raus, sobald die Stufe da ist
  assert.ok(ja.events.every((e) => e.id === ja.world.get(B.ID_KEY)));
  const aus = tab({ path: '/datenschutz' });
  aus.api.open(); aus.click('Einverstanden');
  await aus.answerConfig('off');
  assert.strictEqual(aus.posts().length, 0);                                      // Stufe off: nichts
});

test('H: localStorage nicht nutzbar: keine Leiste, nichts gesendet, nie ein Cookie', async () => {
  for (const ls of ['null', 'throws']) {
    const t = tab({ stage: 'all', ls }); await settle();
    t.api.track('cta_clicked', { name: 'login' });
    assert.deepStrictEqual([t.bar(), t.fetches.length, t.cookieWrites.length, t.sessionLog.length], [null, 0, 0, 0], ls);
    t.api.open(); t.click('Einverstanden'); await settle();
    t.api.track('cta_clicked', { name: 'login' });
    assert.deepStrictEqual([t.posts().length, t.cookieWrites.length], [0, 0], ls);
  }
  // Schreiben wirft erst beim Versuch: weder Ja noch Nein lässt sich merken, auf dieser Seite danach nichts mehr
  for (const label of ['Einverstanden', 'Nein danke']) {
    const t = tab({ stage: 'all', ls: 'nowrite' }); await settle();
    const n = t.posts().length;
    t.click(label); await settle();
    t.api.track('cta_clicked', { name: 'login' }); t.fire('pageshow');
    assert.deepStrictEqual([t.posts().length - n, t.cookieWrites.length, t.bar(), t.api.state().mode], [0, 0, null, 'none'], label);
  }
});

test('Ablauf: ein Ja älter als 365 Tage gilt nicht, die Kennung wird gelöscht, es wird neu gefragt', async () => {
  const old = new Date(Date.now() - 367 * 86400000).toISOString().slice(0, 10);
  const w = world({ [B.STORE_KEY]: JSON.stringify({ c: 'yes', t: old }), [B.ID_KEY]: ID1 });
  const t = tab({ world: w, stage: 'all' }); await settle();
  assert.ok(t.bar());
  assert.strictEqual(w.get(B.ID_KEY), null);
  assert.deepStrictEqual(t.events.map((e) => [e.e, e.id]), [['page_viewed', undefined]]);   // bis zur neuen Wahl nur Zählung
});

test('N3: der Server verbindet oder weist zum Erneuern an; der Browser folgt nur für die Kennung, die er schickte', async () => {
  const w = world({ 'vh-wallet-v1': 'vhw_test' });
  let reply = { linked: true };
  const t = tab({ world: w, stage: 'all', onEvent: (p) => (p.id ? reply : null) }); await settle();
  t.click('Einverstanden'); await settle();
  const anon = w.get(B.ID_KEY).replace(/:k$/, '');
  assert.strictEqual(w.get(B.ID_KEY), anon + ':k');                  // verbunden gemerkt
  t.api.track('cta_clicked', { name: 'login' }); await settle();
  assert.strictEqual(t.events[t.events.length - 1].id, anon + ':k'); // der Server sieht den Vermerk
  reply = { renew: true };                                           // anderes Konto oder abgemeldet
  t.api.track('cta_clicked', { name: 'topup' }); await settle();
  const neu = w.get(B.ID_KEY);
  assert.ok(B.parseId(neu) && !B.parseId(neu).linked && neu !== anon);
  reply = null;
  t.api.track('cta_clicked', { name: 'login' }); await settle();
  assert.strictEqual(t.events[t.events.length - 1].id, neu);
  // Antwort kommt an, nachdem widerrufen wurde: nichts wird neu angelegt
  const w2 = world();
  let hold = null;
  const u = tab({ world: w2, stage: 'all' }); await settle();
  u.click('Einverstanden'); await settle();
  u.W.fetch = () => new Promise((res) => { hold = res; });
  u.api.track('cta_clicked', { name: 'login' });
  u.api.open(); u.click('Nein danke'); await settle();
  hold({ ok: true, status: 200, json: () => Promise.resolve({ renew: true }) }); await settle();
  assert.deepStrictEqual(w2.keys(), [B.STORE_KEY]);
});

test('im Call und eingebettet keine Leiste; nach dem Call kommt sie wieder', async () => {
  const t = tab({ stage: 'consent' }); await settle();
  t.api.track('room_joined', { mode: 'normal' });
  assert.strictEqual(t.bar(), null);
  t.fire('pageshow'); assert.strictEqual(t.bar(), null);
  t.api.track('call_left', { dur_bucket: '<10s', reason: 'hangup' });
  t.timers.splice(0).forEach((f) => f());
  assert.ok(t.bar());
  assert.deepStrictEqual([t.posts().length, t.world.keys().length], [0, 0]);
});

test('fremde Ereignisse und Werte kommen über die Schnittstelle nicht durch', async () => {
  const t = tab({ stage: 'all', path: '/r/geheim-slug-123' }); await settle(); t.click('Einverstanden'); await settle();
  const n = t.events.length;
  t.api.track('evil_event', { x: 'geheim' });
  t.api.track('$identify', { distinct_id: 'acc_0123456789abcdef01234567' });
  t.api.track('room_joined', { mode: 'invite', room: 'geheim-slug-123' });
  t.api.track('mic_denied', { reason: 'Permission denied by Erika' });
  const neu = t.events.slice(n);
  assert.deepStrictEqual(neu.map((e) => [e.e, e.p]), [['room_joined', { mode: 'invite', group: 'room' }], ['mic_denied', { group: 'room' }]]);
  assert.ok(!JSON.stringify(neu.map((e) => [e.e, e.p])).match(/geheim|Erika|ABCDEF/));
});

const barText = (t) => t.bar().children[0].children.map((span) => span.children[0].text.trim());

test('Leistentext: in Stufe all sagt er, dass schon anonym gezählt wird; in Stufe consent der bisherige', async () => {
  const all = tab({ stage: 'all' }); await settle();
  assert.deepStrictEqual(barText(all), [B.TEXT.de.msgAll, B.TEXT.de.shortAll]);
  assert.match(B.TEXT.de.msgAll, /zählen Aufrufe anonym/); assert.match(B.TEXT.en.msgAll, /count visits anonymously/);
  const con = tab({ stage: 'consent' }); await settle();
  assert.deepStrictEqual(barText(con), [B.TEXT.de.msg, B.TEXT.de.short]);
  const en = tab({ stage: 'all', lang: 'en' }); await settle();
  assert.deepStrictEqual([barText(en), en.buttons()], [[B.TEXT.en.msgAll, B.TEXT.en.shortAll], ['No thanks', 'OK']]);
  for (const t of [all, con, en]) assert.deepStrictEqual([t.bar().attrs.role, t.bar().attrs['aria-live']], ['region', 'polite']);
});

test('F7: Platzsuche nur beim Erscheinen, gebremst bei resize, je Fenstergröße einmal, nie nach Klicks', async () => {
  const t = tab({ stage: 'consent' }); await settle();
  assert.strictEqual(t.searches, 1);                                  // beim Erscheinen
  t.timers.splice(0).forEach((f) => f());                             // 400 ms und 1500 ms: Seite baut sich noch auf
  assert.strictEqual(t.searches, 3);
  for (let i = 0; i < 20; i++) t.fire('click', { target: null });     // Klicks auf der Seite
  t.timers.splice(0).forEach((f) => f());
  assert.strictEqual(t.searches, 3);
  let cleared = 0; t.W.clearTimeout = () => { cleared++; };
  for (let i = 0; i < 30; i++) t.fire('resize');                      // Ziehen am Fenster: 30 Ereignisse
  assert.deepStrictEqual([t.searches, cleared, t.timers.length], [3, 29, 30]);   // nichts sofort, je Ereignis wird die Frist neu gestellt
  t.timers.splice(-1).forEach((f) => f()); t.timers.length = 0;       // nur die letzte Frist läuft ab
  assert.strictEqual(t.searches, 3);                                  // gleiche Größe: Ergebnis gemerkt
  t.W.innerWidth = 640; t.W.innerHeight = 360;
  t.fire('resize'); t.timers.splice(-1).forEach((f) => f());
  assert.strictEqual(t.searches, 4);                                  // neue Größe: einmal suchen
  t.W.innerWidth = 1280; t.W.innerHeight = 800;
  t.fire('resize'); t.timers.splice(-1).forEach((f) => f());
  t.W.innerWidth = 640; t.W.innerHeight = 360;
  t.fire('resize'); t.timers.splice(-1).forEach((f) => f());
  assert.strictEqual(t.searches, 4);                                  // beide Größen bekannt
});

