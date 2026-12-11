// Sprach-Hinweise der Call-Seite (Vorfall 19.10.2026): ein Deploy beendete Delta mitten im
// Call, der Mensch sprach ins Leere, weil jede Ansage über Delta läuft. Die Seite sagt deshalb
// SELBST an, wer geht und kommt, ohne Delta. Ton: NUR fest aufgenommene Clips (web/audio/cues/,
// Stimme wie Delta, scripts/gen_voice_cues.py), immer Englisch und kurz:
//   Delta geht      delta-left.mp3    "Delta left"
//   Delta kommt     delta-back.mp3    "Delta back"     (nur nach angesagtem "left")
//   Agent geht      agent-left.mp3    "Agent left"
//   Agent kommt     agent-joined.mp3  "Agent joined"
// Keine Browser-Stimme (Web Speech) mehr, auch nicht als Ersatz (Produktentscheidung 19.10.: "grässlich"):
// Clip fehlt oder Autoplay blockiert = still, einmal console.debug. Der Toast zeigt den Text
// in der Call-Sprache, mit Agent-Namen.
// Regeln:
//  - Delta-Übergabe (Deploy): Delta geht und ein neuer Delta ist binnen VH_CUE_DELTA_SWAP_MS da
//    (oder schon da) = still, auch kein "back". Erst danach "Delta left". Die Frist liegt unter
//    VH_AGENT_GONE_MS (30 s, voice.html), sonst endet der Call vor der Ansage.
//  - Agent geht und kommt binnen VH_CUE_REJOIN_MS zurück (gleiche Identität oder gleicher Name,
//    z. B. Bridge-Reconnect nach HTTP-Neustart) = still. Während einer Delta-Übergabe gilt für
//    Agents dieselbe Frist wie für Delta (der Deploy startet alles neu).
//  - keine Ansage für wer beim Laden schon da ist; keine während des eigenen Reconnects;
//    Ton aus (Lautsprecher-Knopf) = kein Ton, Toast bleibt.
// Einbindung: voice.html ruft window.vhCues.wire(room, RoomEvent, hooks) in vhWireRoomEvents.
// node --test: apps/agent/tests/js/voice_cues.test.cjs (module.exports, Fake-Raum).
(() => {
  const W = typeof window !== 'undefined' ? window : globalThis;
  const VH_CUE_DELTA_SWAP_MS = 25000; // Delta weg: so lange auf einen neuen Delta warten (Deploy)
  const VH_CUE_REJOIN_MS = 10000;     // Agent weg: so lange auf Rückkehr warten (Reconnect)
  const VH_CUE_SETTLE_MS = 2500;      // nach Connected: wer jetzt noch eintrifft, war schon da
  const VH_CUE_QUIET_MS = 5000;       // nach eigenem Reconnect: Raumabgleich ohne Ansage
  const VH_CUE_VOL = 0.5;             // leise: Hinweis, keine Durchsage
  const KEYS = ['delta-left', 'delta-back', 'agent-left', 'agent-joined'];
  const TEXT = {
    de: { 'delta-left': 'Delta hat den Call verlassen', 'delta-back': 'Delta ist zurück',
          'agent-left': '{name} hat den Call verlassen', 'agent-joined': '{name} ist dazugekommen', agent: 'Ein Agent' },
    en: { 'delta-left': 'Delta left the call', 'delta-back': 'Delta is back',
          'agent-left': '{name} left the call', 'agent-joined': '{name} joined', agent: 'An agent' },
  };
  const blobUrl = {};              // Clip-URL -> object URL | null (fehlt); beim Call-Start geladen: Deploy-fest
  const log = [];                  // Test-/Debug-Spur: {key, name, text, audio}
  let chain = Promise.resolve();   // Ansagen nacheinander, nie übereinander
  let deltaLeft = false;           // "Delta left" angesagt (gilt über einen Rejoin hinweg)
  let debugged = false;

  const lang = () => ((W.VH_CALL_LANG || W.VH_LANG) === 'en' ? 'en' : 'de');
  const clip = (key) => `/audio/cues/${key}.mp3`;
  function quiet(why) {
    if (debugged) return;
    debugged = true;
    try { console.debug('[vh-cues] Hinweis-Ton stumm:', why); } catch (_) {}
  }
  function preload() {
    KEYS.forEach((k) => {
      const u = clip(k);
      if (u in blobUrl || !W.fetch) return;
      blobUrl[u] = u;   // Platzhalter: kein Doppel-Fetch; bis zum Blob gilt die URL selbst
      W.fetch(u).then((r) => (r.ok ? r.blob() : null))
        .then((b) => { if (b && b.size) blobUrl[u] = URL.createObjectURL(b); else blobUrl[u] = null; })
        .catch(() => {});
    });
  }
  function playClip(key) {
    return new Promise((done) => {
      const u = clip(key);
      if (blobUrl[u] === null) { quiet('fehlt ' + u); done(); return; }
      let a;
      try { a = new W.Audio(blobUrl[u] || u); } catch (e) { quiet(e); done(); return; }
      a.volume = VH_CUE_VOL;
      const t = setTimeout(done, 6000);
      const end = () => { clearTimeout(t); done(); };
      const fail = (e) => { quiet((e && (e.name || e.type)) || 'error ' + u); end(); };
      a.addEventListener('ended', end); a.addEventListener('error', fail);
      try { const p = a.play(); if (p && p.catch) p.catch(fail); } catch (e) { fail(e); }
    });
  }
  function announce(key, name, hooks) {
    const T = TEXT[lang()];
    const text = T[key].replace('{name}', name || T.agent);
    let muted = false;
    try { muted = !!(hooks.muted && hooks.muted()); } catch (_) {}
    log.push({ key, name: name || '', text, audio: muted ? 'muted' : 'clip', at: Date.now() });
    try { if (hooks.toast) hooks.toast(text); } catch (_) {}
    if (muted) return;
    chain = chain.then(() => playClip(key));
  }

  function wire(room, RoomEvent, hooks) {
    hooks = hooks || {};
    const st = { live: true, readyAt: Infinity, quietUntil: 0, reconnecting: false, swapUntil: 0 };
    const known = new Map();     // identity -> {slot, label}
    const pending = new Map();   // 'delta' | 'op:<identity>' -> {timer, label}
    const slotOf = (p) => { try { return hooks.slot ? hooks.slot(p) : null; } catch (_) { return null; } };
    const labelOf = (p) => { try { return hooks.label ? hooks.label(p) : (p && p.name) || ''; } catch (_) { return ''; } };
    const current = () => st.live && (!W.lkRoom || W.lkRoom === room) && !st.reconnecting;
    const others = () => { try { return [...room.remoteParticipants.values()]; } catch (_) { return []; } };
    const deltaHere = () => others().some((p) => slotOf(p) === 'voice-ai');
    const agentHere = (id, label) => others().some((p) => slotOf(p) === 'agent'
      && (p.identity === id || (label && labelOf(p) === label)));
    const clearPending = () => { pending.forEach((x) => clearTimeout(x.timer)); pending.clear(); };
    const swap = () => { st.swapUntil = Date.now() + VH_CUE_DELTA_SWAP_MS; };
    const remember = (p) => {
      const slot = slotOf(p);
      if (slot === 'voice-ai' || slot === 'agent') known.set(p.identity, { slot, label: slot === 'agent' ? labelOf(p) : '' });
      return slot;
    };
    const seed = () => others().forEach(remember);

    function leaveLater(id, slot, label) {
      const k = slot === 'voice-ai' ? 'delta' : 'op:' + id;
      if (pending.has(k)) return;
      const ms = slot === 'voice-ai' ? VH_CUE_DELTA_SWAP_MS
        : Math.max(VH_CUE_REJOIN_MS, st.swapUntil - Date.now());
      const timer = setTimeout(() => {
        pending.delete(k);
        if (!current()) return;
        if (slot === 'voice-ai') {
          if (deltaHere() || deltaLeft) return;
          deltaLeft = true; announce('delta-left', '', hooks);
        } else if (!agentHere(id, label)) {
          announce('agent-left', label, hooks);
        }
      }, ms);
      pending.set(k, { timer, label });
    }
    // Rückkehr innerhalb der Frist (Delta: irgendein Delta; Agent: gleiche Identität oder Name): still
    function cancelLeave(id, slot, label) {
      if (slot === 'voice-ai') {
        const x = pending.get('delta');
        if (x) { clearTimeout(x.timer); pending.delete('delta'); return true; }
        return false;
      }
      for (const [k, x] of pending) {
        if (k === 'op:' + id || (label && x.label === label)) { clearTimeout(x.timer); pending.delete(k); return true; }
      }
      return false;
    }

    room.on(RoomEvent.Connected, () => {
      st.readyAt = Date.now() + VH_CUE_SETTLE_MS;
      preload();
      seed();
      // Rejoin nach angesagtem "left": Delta schon wieder da
      if (deltaLeft && deltaHere()) { deltaLeft = false; announce('delta-back', '', hooks); }
    });
    room.on(RoomEvent.ParticipantConnected, (p) => {
      if (!p) return;
      const slot = remember(p);
      // Übernahme (make-before-break): neuer Delta, während der alte noch da ist
      const takeover = slot === 'voice-ai'
        && others().some((o) => o !== p && o.identity !== p.identity && slotOf(o) === 'voice-ai');
      if (slot !== 'voice-ai' && slot !== 'agent') return;
      const label = slot === 'agent' ? labelOf(p) : '';
      const flap = cancelLeave(p.identity, slot, label);
      if (!st.live || st.reconnecting) return;
      if (slot === 'voice-ai') {
        if (flap || takeover) swap();   // Übergabe (vor oder nach dem Gehen des alten): Deploy-Fenster
        if (!flap && deltaLeft) { deltaLeft = false; announce('delta-back', '', hooks); }
        return;
      }
      if (flap || Date.now() < st.readyAt || Date.now() < st.quietUntil) return;
      announce('agent-joined', label, hooks);
    });
    room.on(RoomEvent.ParticipantDisconnected, (p) => {
      if (!p) return;
      const k = known.get(p.identity);
      const slot = (k && k.slot) || slotOf(p);
      if (slot !== 'voice-ai' && slot !== 'agent') return;
      if (!st.live || st.reconnecting || Date.now() < st.quietUntil) return;   // Abgleich danach (known bleibt)
      known.delete(p.identity);
      if (slot === 'voice-ai') {
        swap();
        if (deltaHere()) return;                                              // Übergabe an neuen Delta
      }
      leaveLater(p.identity, slot, (k && k.label) || labelOf(p));
    });
    room.on(RoomEvent.Reconnecting, () => { st.reconnecting = true; clearPending(); });
    const back = () => {
      st.reconnecting = false;
      st.quietUntil = Date.now() + VH_CUE_QUIET_MS;
      setTimeout(() => {
        if (!st.live) return;
        // Wer während des eigenen Reconnects ging, normal (mit Frist) ansagen; wer kam: still
        const here = new Set(others().map((p) => p.identity));
        [...known].forEach(([id, k]) => {
          if (here.has(id)) return;
          known.delete(id);
          if (k.slot === 'voice-ai' && deltaHere()) return;
          leaveLater(id, k.slot, k.label);
        });
        seed();
      }, VH_CUE_QUIET_MS + 50);
    };
    room.on(RoomEvent.Reconnected, back);
    if (RoomEvent.SignalReconnected) room.on(RoomEvent.SignalReconnected, back);
    room.on(RoomEvent.Disconnected, () => { st.live = false; clearPending(); });
  }

  const api = { wire, log, KEYS, clip, DELTA_SWAP_MS: VH_CUE_DELTA_SWAP_MS, REJOIN_MS: VH_CUE_REJOIN_MS,
                SETTLE_MS: VH_CUE_SETTLE_MS, VOL: VH_CUE_VOL };
  W.vhCues = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();
