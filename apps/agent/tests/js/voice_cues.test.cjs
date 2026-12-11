// Sprach-Hinweise der Call-Seite (web/voice-cues.js), node --test mit Fake-Raum und Fake-Uhr.
// Läuft über apps/agent/tests/test_voice_cues.py in der normalen Suite.
// Geprüft: Clip-Zuordnung, nie Browser-Stimme, Delta-Übergabe (Deploy) still, kurzer Reconnect
// still, echte Joins/Leaves mit Clip, fehlender Clip / Autoplay blockiert = still + 1x debug.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const MOD = process.env.VH_VOICE_CUES || path.join(__dirname, '../../../../web/voice-cues.js');

const EV = { Connected: 'Connected', ParticipantConnected: 'ParticipantConnected',
  ParticipantDisconnected: 'ParticipantDisconnected', Reconnecting: 'Reconnecting',
  Reconnected: 'Reconnected', Disconnected: 'Disconnected' };
const flush = async () => { for (let i = 0; i < 5; i++) await new Promise((r) => setImmediate(r)); };

function setup(t, opt = {}) {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'], now: 1_000_000 });
  const plays = [], spoken = [], toasts = [], debug = [];
  let muted = false;
  globalThis.fetch = async (u) => (opt.missing ? { ok: false, blob: async () => null }
    : { ok: true, blob: async () => ({ size: 5000, u }) });
  globalThis.URL.createObjectURL = (b) => 'blob:' + b.u;
  globalThis.Audio = class {
    constructor(src) { this.src = src; this.l = {}; }
    addEventListener(e, f) { this.l[e] = f; }
    play() {
      if (opt.blocked) { const e = new Error('blocked'); e.name = 'NotAllowedError'; return Promise.reject(e); }
      plays.push({ src: this.src, vol: this.volume });
      setImmediate(() => this.l.ended && this.l.ended());
      return Promise.resolve();
    }
  };
  globalThis.speechSynthesis = { getVoices: () => [{ lang: 'de-DE', localService: true, default: true }],
    speak: (u) => spoken.push(u) };
  globalThis.SpeechSynthesisUtterance = class { constructor(x) { this.text = x; } };
  t.mock.method(console, 'debug', (...a) => debug.push(a.join(' ')));
  delete globalThis.VH_CALL_LANG; delete globalThis.lkRoom;
  delete require.cache[require.resolve(MOD)];
  const C = require(MOD);

  const parts = new Map(), h = {};
  const room = {
    remoteParticipants: parts,
    on(e, f) { (h[e] = h[e] || []).push(f); },
    emit(e, ...a) { (h[e] || []).forEach((f) => f(...a)); },
    join(identity, slot, name) { const p = { identity, slot, name: name || '' }; parts.set(identity, p); this.emit(EV.ParticipantConnected, p); },
    leave(identity) { const p = parts.get(identity); parts.delete(identity); this.emit(EV.ParticipantDisconnected, p); },
  };
  C.wire(room, EV, { slot: (p) => p.slot, label: (p) => p.name, toast: (x) => toasts.push(x), muted: () => muted });
  const tick = async (ms) => { t.mock.timers.tick(ms); await flush(); };
  const keys = () => C.log.map((e) => e.key);
  const clips = () => plays.map((p) => p.src.replace(/^blob:/, ''));
  return { C, room, tick, keys, clips, plays, spoken, toasts, debug, mute: (v) => { muted = v; },
    // Call läuft: Delta + Claude schon da, Settle-Fenster vorbei
    async start() {
      room.join('agent-AJ_d1', 'voice-ai'); room.join('claude-devbox-eb67', 'agent', 'Claude');
      room.emit(EV.Connected); await flush(); await tick(3000);
    } };
}

test('Clip-Zuordnung: vier feste englische Clips, nie Browser-Stimme', async (t) => {
  const s = setup(t);
  await s.start();
  assert.deepEqual(s.keys(), [], 'Anwesende beim Laden: keine Ansage');
  s.room.leave('agent-AJ_d1'); await s.tick(s.C.DELTA_SWAP_MS + 100);
  s.room.join('agent-AJ_d9', 'voice-ai'); await s.tick(100);
  s.room.join('codex-mbp-1', 'agent', 'Codex'); await s.tick(100);
  s.room.leave('codex-mbp-1'); await s.tick(s.C.REJOIN_MS + 100);
  assert.deepEqual(s.keys(), ['delta-left', 'delta-back', 'agent-joined', 'agent-left']);
  assert.deepEqual(s.clips(), ['/audio/cues/delta-left.mp3', '/audio/cues/delta-back.mp3',
    '/audio/cues/agent-joined.mp3', '/audio/cues/agent-left.mp3']);
  assert.ok(s.plays.every((p) => p.vol > 0 && p.vol <= 0.6), 'leise');
  assert.deepEqual(s.spoken, [], 'keine Web-Speech-Ansage, auch nicht für Namen');
  assert.deepEqual(s.toasts, ['Delta hat den Call verlassen', 'Delta ist zurück',
    'Codex ist dazugekommen', 'Codex hat den Call verlassen']);
});

test('Delta-Übergabe beim Deploy: alter geht, neuer binnen 20 s = still (auch kein back)', async (t) => {
  const s = setup(t);
  await s.start();
  s.room.leave('agent-AJ_d1'); await s.tick(20_000);
  s.room.join('agent-AJ_d2', 'voice-ai'); await s.tick(60_000);
  assert.deepEqual(s.keys(), []);
  assert.deepEqual(s.plays, []);
});

test('Delta-Übernahme (neuer vor dem Gehen des alten da) = still', async (t) => {
  const s = setup(t);
  await s.start();
  s.room.join('agent-AJ_d2', 'voice-ai'); await s.tick(2000);
  s.room.leave('agent-AJ_d1'); await s.tick(60_000);
  assert.deepEqual(s.keys(), []);
});

test('Delta weg länger als die Übergabe-Frist: "Delta left", vor dem Call-Ende (30 s)', async (t) => {
  const s = setup(t);
  await s.start();
  s.room.leave('agent-AJ_d1'); await s.tick(s.C.DELTA_SWAP_MS - 1000);
  assert.deepEqual(s.keys(), [], 'nicht vor der Frist');
  await s.tick(1100);
  assert.deepEqual(s.keys(), ['delta-left']);
  assert.ok(s.C.DELTA_SWAP_MS < 30_000, 'Ansage kommt vor VH_AGENT_GONE_MS');
});

test('Agent: kurzer Reconnect gleicher Identität (< 10 s) = still', async (t) => {
  const s = setup(t);
  await s.start();
  s.room.leave('claude-devbox-eb67'); await s.tick(9000);
  s.room.join('claude-devbox-eb67', 'agent', 'Claude'); await s.tick(30_000);
  assert.deepEqual(s.keys(), []);
});

test('Agent: Rejoin mit neuer Identität, gleicher Name, binnen Frist = still', async (t) => {
  const s = setup(t);
  await s.start();
  s.room.leave('claude-devbox-eb67'); await s.tick(5000);
  s.room.join('claude-devbox-ff01', 'agent', 'Claude'); await s.tick(30_000);
  assert.deepEqual(s.keys(), []);
});

test('Agent: Reconnect während einer Delta-Übergabe darf länger dauern (Deploy) = still', async (t) => {
  const s = setup(t);
  await s.start();
  s.room.leave('agent-AJ_d1'); s.room.leave('claude-devbox-eb67'); await s.tick(8000);
  s.room.join('agent-AJ_d2', 'voice-ai'); await s.tick(10_000);
  s.room.join('claude-devbox-eb67', 'agent', 'Claude'); await s.tick(60_000);
  assert.deepEqual(s.keys(), []);
});

test('Agent: echtes Gehen (> 10 s weg) = "Agent left", echter Join = "Agent joined"', async (t) => {
  const s = setup(t);
  await s.start();
  s.room.leave('claude-devbox-eb67'); await s.tick(s.C.REJOIN_MS - 500);
  assert.deepEqual(s.keys(), []);
  await s.tick(600);
  s.room.join('hermes-vm-9f', 'agent', 'Hermes'); await s.tick(100);
  assert.deepEqual(s.keys(), ['agent-left', 'agent-joined']);
  assert.deepEqual(s.toasts, ['Claude hat den Call verlassen', 'Hermes ist dazugekommen']);
});

test('Englischer Call: Toast englisch, gleicher Clip', async (t) => {
  const s = setup(t);
  globalThis.VH_CALL_LANG = 'en';
  await s.start();
  s.room.join('codex-x', 'agent', 'Codex'); await s.tick(100);
  assert.deepEqual(s.toasts, ['Codex joined']);
  assert.deepEqual(s.clips(), ['/audio/cues/agent-joined.mp3']);
});

test('Clip fehlt: still, kein Browser-TTS, genau 1x console.debug', async (t) => {
  const s = setup(t, { missing: true });
  await s.start();
  s.room.join('codex-x', 'agent', 'Codex'); await s.tick(100);
  s.room.join('hermes-y', 'agent', 'Hermes'); await s.tick(100);
  assert.deepEqual(s.keys(), ['agent-joined', 'agent-joined']);
  assert.deepEqual(s.plays, []);
  assert.deepEqual(s.spoken, []);
  assert.equal(s.debug.length, 1, s.debug);
});

test('Autoplay blockiert: still, kein Browser-TTS, genau 1x console.debug', async (t) => {
  const s = setup(t, { blocked: true });
  await s.start();
  s.room.join('codex-x', 'agent', 'Codex'); await s.tick(100);
  s.room.leave('codex-x'); await s.tick(s.C.REJOIN_MS + 100);
  assert.deepEqual(s.keys(), ['agent-joined', 'agent-left']);
  assert.deepEqual(s.spoken, []);
  assert.equal(s.debug.length, 1, s.debug);
  assert.match(s.debug[0], /NotAllowedError/);
});

test('Ton aus: kein Clip, Toast bleibt', async (t) => {
  const s = setup(t);
  await s.start();
  s.mute(true);
  s.room.join('codex-x', 'agent', 'Codex'); await s.tick(100);
  assert.deepEqual(s.C.log.map((e) => e.audio), ['muted']);
  assert.deepEqual(s.plays, []);
  assert.deepEqual(s.toasts, ['Codex ist dazugekommen']);
});
