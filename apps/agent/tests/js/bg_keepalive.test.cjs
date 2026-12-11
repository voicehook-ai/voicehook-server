// Call läuft im Hintergrund weiter (Produktentscheidung 15.11., Ziel: Verhalten wie vor #607).
// Echte Verdrahtung aus web/voice.html (Datenschutz-Abschnitt, Neuaufbau, Disconnected-Handler,
// "Ton aktivieren", vhMicAllow) + echte web/call-privacy.js in einer vm mit Fake-Raum.
// Läuft über apps/agent/tests/test_call_privacy_web.py (voice.html und en.html).
// Geprüft: Standard -> hidden/freeze/pagehide lösen bei uns nichts aus; ?bgpause=1 -> alte Pause;
// livekit trennt beim Verlassen der verdeckten Seite -> genau EIN Neuaufbau bei Rückkehr, Mikro an;
// Endgültige Gründe (DUPLICATE_IDENTITY) und Trennen bei sichtbarer Seite beenden wie bisher;
// von livekit stumm geschaltetes / beendetes Mikro kommt bei Rückkehr zurück, Knopf zeigt den
// echten Zustand, einmal gleichzeitig; WebKit NotAllowedError -> Blockiert-Hinweis, Tipp holt es;
// Ton blockiert -> "Ton aktivieren" sofort.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const WEB = path.join(__dirname, '../../../../web');
const PRIV = fs.readFileSync(path.join(WEB, 'call-privacy.js'), 'utf8');
const HTML = fs.readFileSync(path.join(WEB, process.env.VH_PAGE || 'voice.html'), 'utf8');
function cut(a, b) {
  const i = HTML.indexOf(a);
  const j = HTML.indexOf(b, i + a.length);
  assert.ok(i > 0 && j > i, 'Abschnitt fehlt: ' + a.slice(0, 40));
  return HTML.slice(i, j);
}
const SECTION = cut('const VHP = window.vhPrivacy || null;', 'window.vhPrivacyState = ');
const SOUND = cut('let vhSoundGate = null;', '// Wire LiveKit room events that feed the transcript');
const REJOIN = cut('const VH_REJOIN_MAX_MS', '// ── Einladung kopieren');
const ALLOW = cut('async function vhMicAllow()', 'window.vhMicState = ');
const DISC_HEAD = '  room.on(RoomEvent.Disconnected, (reason) => {\n    // Neuaufbau läuft';
const DISC = cut(DISC_HEAD, '\n  });\n').slice('  room.on(RoomEvent.Disconnected, (reason) => {'.length);

const UA_DESK = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';
const UA_IOS_CHROME = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1';

function classes() {
  const s = new Set();
  return { toggle: (c, on) => (on ? s.add(c) : s.delete(c)), add: (c) => s.add(c), remove: (c) => s.delete(c), contains: (c) => s.has(c), has: (c) => s.has(c) };
}

function page({ search = '', ua = UA_DESK, coarse = false, perm = 'granted', track = 'live', muted = false,
  restart = 'ok', canPlay = true } = {}) {
  const ev = [], timers = [], docL = {}, winL = {}, body = [];
  const on = (m) => (n, f) => { (m[n] = m[n] || []).push(f); };
  const off = (m) => (n, f) => { m[n] = (m[n] || []).filter((x) => x !== f); };
  let connects = 0;
  function makeRoom(trackState, isMuted) {
    const mst = { readyState: trackState, enabled: true, stop() { this.readyState = 'ended'; } };
    const pub = { isMuted, track: null };
    const tr = {
      mediaStreamTrack: mst,
      restartTrack: async () => {
        ev.push('restartTrack');
        if (restart === 'denied') { const e = new Error('denied'); e.name = 'NotAllowedError'; restart = 'ok'; throw e; }
        tr.mediaStreamTrack = { readyState: 'live', enabled: true, stop() {} };
      },
    };
    pub.track = tr;
    const room = {
      name: 'r', state: 'connected', canPlaybackAudio: canPlay, remoteParticipants: new Map(),
      onPageLeave: () => { ev.push('lk-leave'); },
      localParticipant: {
        identity: 'h', audioTrackPublications: new Map([['a', pub]]),
        setMicrophoneEnabled: async (en) => {
          ev.push('setMic:' + en);
          if (en) { pub.isMuted = false; if (tr.mediaStreamTrack.readyState !== 'live') tr.mediaStreamTrack = { readyState: 'live', enabled: true, stop() {} }; }
          else pub.isMuted = true;
        },
      },
      startAudio: async () => { ev.push('startAudio'); if (!room.canPlaybackAudio) throw new Error('blocked'); },
      disconnect: () => { ev.push('disconnect'); room.state = 'disconnected'; },
      connect: async () => { connects += 1; ev.push('connect'); await null; },
      pub,
    };
    return room;
  }
  const room = makeRoom(track, muted);
  const btn = { classList: classes(), title: '', attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } };
  const ctx = {
    console: { warn: (...a) => ev.push('warn:' + a.join(' ')), log() {} },
    URLSearchParams, Date, Promise, Error, Map, Set, WeakSet, Array, Number, String, Object, JSON,
    setTimeout: (f, ms) => { timers.push(ms); return timers.length; }, clearTimeout() {},
    location: { search, pathname: '/r/r' },
    navigator: { userAgent: ua, onLine: true, maxTouchPoints: coarse ? 5 : 0, permissions: { query: async () => ({ state: perm }) } },
    matchMedia: (q) => ({ matches: q === '(pointer: coarse)' ? coarse : q === '(any-pointer: fine)' ? !coarse : false }),
    document: {
      hidden: false, title: 'voicehook', addEventListener: on(docL), removeEventListener: off(docL),
      createElement: () => ({ style: {}, setAttribute() {}, addEventListener() {}, remove() { body.splice(body.indexOf(this), 1); } }),
      body: { appendChild: (el) => body.push(el) },
    },
    VH_PHONE: false, lkRoom: room, lkConnected: true, vhMicOff: false, vhMicBlocked: false,
    vhSpeakerOff: false, vhTuoToast: null, btnMute: btn, err: { dataset: {}, textContent: '' },
    vhRemoteAudioEls: new Set(), VH_INVITE: '', VH_AGENT_GONE_MS: 1000,
    vhTaktOwe: null, vhTaktChosen: false, vhOweData: [],
    vhT: (k) => k, vhToast: (t) => ev.push('toast:' + t), vhEndCall: () => { ev.push('endCall'); ctx.lkConnected = false; ctx.lkRoom = null; },
    vhMicStart: async () => { ev.push('micStart'); return true; },
    vhMicBlockedSet: (b) => { ctx.vhMicBlocked = b; ev.push('blocked:' + b); },
    vhMicCaptureDefaults: () => ({}), vhHookTrackToAnalyser: () => ev.push('hook'),
    vhMicDenied: (e) => !!e && e.name === 'NotAllowedError',
    vhHumanSend() {}, vhSpeakerApply() {}, vhLiveErrShow() {}, vhTrLog() {}, vhTaktOweCurrent() {},
    vhAgentWatchClear() {}, vhPresenceReset() {}, vhRemoteAudioClear() {}, vhFunnelRoomSet() {},
    vhRoomOptions: () => ({}), vhWireRoomEvents() {}, vhRoomResync() {}, vhTaktAsk() {}, vhOweFlushData() {},
    vhAgentPresent: () => true, vhAgentWatchArm() {}, vhAgentReconnHintSet() {}, vhIsEnded: () => false,
    vhEndedError: () => new Error('ended'), vhNameHeaders: () => ({}), vhJoinGatePlace() {},
    fetch: async () => ({ ok: false, status: 500 }),
  };
  ctx.LivekitClient = {
    Room: function Room() { const r = makeRoom('live', false); ctx.__newRooms.push(r); return r; },
    RoomEvent: {}, Track: {}, DisconnectReason: { 0: 'UNKNOWN_REASON', 1: 'CLIENT_INITIATED', 2: 'DUPLICATE_IDENTITY' },
  };
  ctx.__newRooms = [];
  ctx.window = ctx;
  ctx.addEventListener = on(winL); ctx.removeEventListener = off(winL);
  vm.createContext(ctx);
  vm.runInContext(PRIV, ctx);
  vm.runInContext([SECTION, SOUND, REJOIN, ALLOW,
    'function __disc(room, reason) {' + DISC + '\n}',
    "vhLastJoin = { url: 'wss://x', token: 't', room: 'r', identity: 'h' };",
    'window.__p = { vhBg, vhGuardStart, vhMicAllow, vhMuteBtnSync, vhMicLive, get pause() { return VH_BG_PAUSE; }, get mobile() { return VH_BG_MOBILE; }, get reacq() { return vhMicReacq; }, get rejoin() { return vhRejoin; } };',
  ].join('\n'), ctx);
  const fire = (m, n, e) => (m[n] || []).forEach((f) => f(e || { type: n }));
  const flush = async (n = 6) => { for (let i = 0; i < n; i++) await new Promise((r) => setImmediate(r)); };
  return { ctx, ev, timers, room, btn, body, p: ctx.__p, docL, winL, newRooms: ctx.__newRooms,
    disc: (reason) => ctx.__disc(room, reason),
    hide: () => { ctx.document.hidden = true; fire(docL, 'visibilitychange'); },
    show: () => { ctx.document.hidden = false; fire(docL, 'visibilitychange'); },
    freeze: () => { fire(docL, 'freeze'); },
    resume: () => fire(docL, 'resume'),
    pagehide: (persisted) => fire(winL, 'pagehide', { type: 'pagehide', persisted }),
    pageshow: (persisted) => fire(winL, 'pageshow', { type: 'pageshow', persisted }),
    flush };
}
const ours = (ev) => ev.filter((e) => !e.startsWith('startAudio'));

for (const [name, opts] of [['Rechner', {}], ['iPhone Chrome', { ua: UA_IOS_CHROME, coarse: true }]]) {
  test(`Standard (${name}): hidden lässt Mikro an, kein Auflegen geplant`, () => {
    const t = page(opts);
    assert.equal(t.p.pause, false);
    t.p.vhGuardStart(t.room);
    t.hide();
    assert.deepEqual(t.ev, []);
    assert.deepEqual(t.timers, []);
    assert.equal(t.p.vhBg.state().active, false);
  });
  test(`Standard (${name}): freeze und pagehide lösen bei uns nichts aus (livekit-Standard bleibt)`, () => {
    const t = page(opts);
    t.hide(); t.freeze(); t.pagehide(true); t.pagehide(false);
    assert.deepEqual(t.ev, []);
    assert.equal(t.room.pub.track.mediaStreamTrack.readyState, 'live');
  });
}

test('livekit-Interna unangetastet: keine Raum-Option disconnectOnPageLeave, kein Entfernen des freeze-Hörers', () => {
  assert.doesNotMatch(HTML, /disconnectOnPageLeave\s*:/);
  assert.doesNotMatch(HTML, /removeEventListener\('freeze'/);
});

test('?bgpause=1: alte Pause (Mikro aus, Auflegen geplant), freeze und pagehide legen auf', () => {
  const t = page({ search: '?go=1&bgpause=1' });
  assert.equal(t.p.pause, true);
  t.p.vhGuardStart(t.room);
  t.hide();
  assert.ok(t.ev.includes('setMic:false'));
  assert.deepEqual(t.timers, [60000]);
  const f = page({ search: '?bgpause=1', ua: UA_IOS_CHROME, coarse: true });
  f.freeze();
  assert.ok(f.ev.includes('endCall'));
  const h = page({ search: '?bgpause=1', ua: UA_IOS_CHROME, coarse: true });
  h.pagehide(true);
  assert.ok(h.ev.includes('endCall'));
});

for (const [how, back] of [['sichtbar + resume', (t) => { t.show(); t.resume(); }],
  ['pageshow persisted + sichtbar', (t) => { t.ctx.document.hidden = false; t.pageshow(true); t.show(); }]]) {
  test(`freeze -> livekit trennt (CLIENT_INITIATED) -> zurück (${how}): genau EIN Neuaufbau, Mikro an`, async () => {
    const t = page({ ua: UA_IOS_CHROME, coarse: true });
    t.hide(); t.freeze();
    t.room.state = 'disconnected';
    t.disc('CLIENT_INITIATED');   // so trennt livekits onPageLeave
    assert.ok(t.p.rejoin, 'Neuaufbau vorgemerkt');
    assert.ok(!t.ev.includes('endCall'));
    assert.deepEqual(t.timers, [], 'kein Versuch, solange verdeckt');
    back(t);
    await t.flush();
    assert.equal(t.newRooms.length, 1, 'genau ein neuer Raum');
    assert.equal(t.ctx.lkRoom, t.newRooms[0]);
    assert.equal(t.ctx.lkConnected, true);
    assert.equal(t.p.rejoin, null);
    assert.ok(t.p.vhMicLive(t.ctx.lkRoom), 'Mikro live im neuen Raum');
    t.p.vhMuteBtnSync();
    assert.equal(t.btn.classList.contains('muted'), false);
    assert.equal(t.btn.title, 'mute.live');
  });
}

test('Trennen bei sichtbarer Seite (CLIENT_INITIATED) und endgültige Gründe beenden wie bisher', () => {
  const v = page();
  v.disc('CLIENT_INITIATED');
  assert.ok(v.ev.includes('endCall'));
  assert.equal(v.p.rejoin, null);
  const d = page({ ua: UA_IOS_CHROME, coarse: true });
  d.hide();
  d.disc('DUPLICATE_IDENTITY');
  assert.ok(d.ev.includes('endCall'));
  assert.equal(d.p.rejoin, null);
});

test('zurück: Mikro von livekit stumm geschaltet (Neustart im Hintergrund gescheitert) -> entmutet, Knopf echt', async () => {
  const t = page({ ua: UA_IOS_CHROME, coarse: true, track: 'ended', muted: true });
  t.p.vhMuteBtnSync();
  assert.equal(t.btn.classList.contains('muted'), true, 'Knopf zeigt nicht "live", solange stumm');
  assert.equal(t.btn.title, 'mute.reacq');
  t.show();
  await t.flush();
  assert.ok(ours(t.ev).includes('setMic:true'));
  assert.ok(!t.ev.includes('restartTrack'), 'stumm: entmuten statt restartTrack');
  assert.ok(t.p.vhMicLive(t.room));
  assert.equal(t.btn.classList.contains('muted'), false);
  assert.equal(t.btn.title, 'mute.live');
});

test('zurück: Spur beendet (nicht stumm) -> restartTrack, einmal gleichzeitig', async () => {
  const t = page({ ua: UA_IOS_CHROME, coarse: true, track: 'ended' });
  t.show(); t.resume(); t.pageshow(true);
  assert.equal(t.p.reacq, true);
  await t.flush();
  assert.deepEqual(ours(t.ev).filter((e) => e === 'restartTrack' || e.startsWith('setMic')), ['restartTrack']);
  assert.ok(t.p.vhMicLive(t.room));
  assert.equal(t.p.reacq, false);
});

test('zurück: Mikro live -> nichts; selbst stumm -> bleibt stumm', async () => {
  const t = page({ ua: UA_IOS_CHROME, coarse: true });
  t.show(); await t.flush();
  assert.deepEqual(ours(t.ev), []);
  const o = page({ ua: UA_IOS_CHROME, coarse: true, track: 'ended', muted: true });
  o.ctx.vhMicOff = true;
  o.show(); await o.flush();
  assert.deepEqual(ours(o.ev), []);
});

test('WebKit: Neuholen ohne Tipp scheitert (NotAllowedError) -> Blockiert-Hinweis + Log, Tipp holt das Mikro', async () => {
  const t = page({ ua: UA_IOS_CHROME, coarse: true, track: 'ended', restart: 'denied' });
  t.show(); await t.flush();
  assert.ok(t.ev.includes('blocked:true'));
  assert.ok(t.ev.some((e) => e.startsWith('warn:[voicehook] mikro nach hintergrund fehlgeschlagen:')));
  t.ev.length = 0;
  await t.p.vhMicAllow();   // Tipp auf "Mikro erlauben" bzw. den Mikro-Knopf
  await t.flush();
  assert.ok(t.ev.includes('restartTrack') && t.ev.includes('blocked:false') && t.ev.includes('toast:mic.ok'));
  assert.ok(t.p.vhMicLive(t.room));
});

test('zurück: Erlaubnis entzogen -> Blockiert-Hinweis statt Neustart', async () => {
  const t = page({ ua: UA_IOS_CHROME, coarse: true, track: 'ended', perm: 'denied' });
  t.show(); await t.flush();
  assert.ok(t.ev.includes('blocked:true'));
  assert.ok(!t.ev.includes('restartTrack'));
});

test('zurück: Ton blockiert (iOS braucht Tipp) -> "Ton aktivieren" sofort', () => {
  const t = page({ ua: UA_IOS_CHROME, coarse: true, canPlay: false });
  t.show();
  assert.equal(t.body.length, 1, 'Knopf "Ton aktivieren" eingeblendet');
  assert.equal(t.body[0].id, 'vh-sound-gate');
  assert.equal(t.body[0].textContent, 'sound.gate');
  const ok = page({ ua: UA_IOS_CHROME, coarse: true });
  ok.show();
  assert.equal(ok.body.length, 0);
});

test('ohne Call: zurück tut nichts', () => {
  const t = page();
  t.ctx.lkConnected = false; t.ctx.lkRoom = null;
  t.resume(); t.show(); t.pagehide(false);
  assert.deepEqual(t.ev, []);
});
