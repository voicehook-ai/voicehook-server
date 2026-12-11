// Datenschutz im Call (Produktentscheidung 22.10.2026, Live-Call vom Handy über den In-App-Browser der
// Claude-App): der Browser wurde weggewischt, der Call lief im Hintergrund MIT OFFENEM MIKRO
// weiter; zwei Tabs desselben Menschen im selben Call erzeugten Rückkopplung; bei verweigertem
// Mikro hing die Seite ohne klare Anleitung. Reine Logik hier, die Call-Seite (voice.html)
// verdrahtet sie mit Raum, Knöpfen und Texten:
//   bgGuard   Seite unsichtbar (Handy, In-App-Browser): Mikro sofort pausieren, nach
//             BG_HANGUP_MS automatisch auflegen; beim Zurückkommen "Weiter im Call?", das Mikro
//             geht erst nach dem Klick wieder an. Kommt die Seite nach Ablauf der Frist zurück
//             (eingefrorener Timer), wird sofort aufgelegt.
//             Seit 15.11. (Inhaber: Mikro soll im Hintergrund an bleiben) verdrahtet voice.html
//             das nur noch mit ?bgpause=1 (Tests/Diagnose), Standard: Mikro bleibt an.
//   tabGuard  zweiter Tab desselben Browsers im selben Raum: der neue Tab übernimmt, der alte
//             wird stumm (Mikro UND Ton) und bietet "Hierher holen". Erkennung über eine
//             zufällige Browser-ID (localStorage) und BroadcastChannel, ohne Konto, ohne IP;
//             ohne BroadcastChannel über storage-Ereignisse.
//   inApp / micHelpKey / isMobile   Browser-Erkennung nur aus dem User-Agent (kein Netz).
// Keine Inhalte, keine Logs. node --test: apps/agent/tests/js/call_privacy.test.cjs.
(() => {
  const W = typeof window !== 'undefined' ? window : globalThis;
  const BG_HANGUP_MS = 60000;      // so lange darf der Call im Hintergrund weiterlaufen (Mikro aus)
  const GUM_TIMEOUT_MS = 8000;     // Mikro-Anfrage ohne Antwort (In-App-Browser): dann "blockiert"
  const ID_KEY = 'vh-browser-id';
  const CHANNEL = 'vh-call-tabs';
  const MSG_KEY = 'vh-call-tabs-msg';

  function rid(n) {
    const a = 'abcdefghijklmnopqrstuvwxyz0123456789';
    let s = '';
    try {
      const b = new Uint8Array(n);
      (W.crypto || globalThis.crypto).getRandomValues(b);
      b.forEach((x) => { s += a[x % a.length]; });
      return s;
    } catch (_) {}
    for (let i = 0; i < n; i++) s += a[Math.floor(Math.random() * a.length)];
    return s;
  }
  let memId = '';
  function browserId(storage) {
    try {
      let v = storage.getItem(ID_KEY);
      if (!v || !/^[a-z0-9]{8,32}$/.test(v)) { v = rid(16); storage.setItem(ID_KEY, v); }
      return v;
    } catch (_) {
      if (!memId) memId = rid(16);
      return memId;
    }
  }

  // In-App-Browser (WebView einer App): dort lässt sich das Mikro oft gar nicht erlauben.
  function inApp(ua) {
    ua = String(ua || '');
    if (/\bClaude(?:App)?\/[\d.]+|\bClaude-(?:iOS|Android)\b|\bAnthropic\b/i.test(ua)) return 'claude';
    if (/\bTwitter\b|TwitterAndroid/i.test(ua)) return 'x';
    if (/LinkedInApp/i.test(ua)) return 'linkedin';
    if (/FBAN|FBAV|FB_IAB|FBIOS/.test(ua)) return 'facebook';
    if (/Instagram/.test(ua)) return 'instagram';
    if (/\b(iPhone|iPad|iPod)\b/.test(ua) && /AppleWebKit/.test(ua) && !/Safari\//.test(ua)) return 'webview';
    if (/Android/.test(ua) && /; wv\)/.test(ua)) return 'webview';
    return '';
  }
  function isIOS(ua, touchPoints) {
    ua = String(ua || '');
    return /\b(iPhone|iPad|iPod)\b/.test(ua) || (/Macintosh/.test(ua) && (touchPoints || 0) > 1);
  }
  function isMobile(ua, coarse, touchPoints) {
    ua = String(ua || '');
    return !!(inApp(ua) || isIOS(ua, touchPoints) || /Android|Mobile/.test(ua) || coarse);
  }
  // Welche Anleitung zum Mikro-Erlauben passt (Schlüssel für die Texte der Seite).
  function micHelpKey(ua, touchPoints) {
    ua = String(ua || '');
    if (inApp(ua)) return 'inapp';
    if (isIOS(ua, touchPoints)) return /CriOS|FxiOS|EdgiOS|OPiOS/.test(ua) ? 'ios-app' : 'ios-safari';
    if (/Android/.test(ua)) return /Firefox/.test(ua) ? 'firefox' : 'android';
    if (/Firefox\//.test(ua)) return 'firefox';
    if (/Edg\/|Chrome\/|Chromium\//.test(ua)) return 'chrome';
    if (/Safari\//.test(ua)) return 'safari';
    return 'other';
  }

  // Hintergrund: hidden() pausiert sofort und startet die Frist, visible() fragt nach.
  function bgGuard(o) {
    const ms = () => (typeof o.ms === 'function' ? o.ms() : o.ms) || BG_HANGUP_MS;
    const now = o.now || (() => Date.now());
    const st = { active: false, paused: false, at: 0, timer: 0, ended: false };
    const fire = () => {
      clearTimeout(st.timer); st.timer = 0;
      if (!st.active || st.ended) return;
      st.ended = true; st.paused = false; st.active = false;
      o.onHangup && o.onHangup();
    };
    return {
      start() { clearTimeout(st.timer); Object.assign(st, { active: true, paused: false, at: 0, timer: 0, ended: false }); },
      stop() { clearTimeout(st.timer); Object.assign(st, { active: false, paused: false, timer: 0 }); },
      hidden() {
        if (!st.active || st.paused) return;
        st.paused = true; st.at = now();
        o.onPause && o.onPause();
        clearTimeout(st.timer);
        st.timer = setTimeout(fire, ms());
      },
      visible() {
        if (!st.active || !st.paused) return;
        if (now() - st.at >= ms()) { fire(); return; }   // Timer war eingefroren (iOS)
        clearTimeout(st.timer); st.timer = 0;
        o.onReturn && o.onReturn({ away_ms: now() - st.at });
      },
      resume() { st.paused = false; clearTimeout(st.timer); st.timer = 0; },
      state() { return { active: st.active, paused: st.paused, ended: st.ended }; },
    };
  }

  // Tabs: wer zuletzt beitritt (oder "Hierher holen" klickt), hat Mikro und Ton.
  function tabGuard(o) {
    const tab = o.tabId || rid(10);
    const bid = o.browserId || '';
    const st = { room: '', yielded: false };
    const ch = o.channel || null;
    const onMsg = (m) => {
      if (!m || typeof m !== 'object' || m.tab === tab || (bid && m.bid && m.bid !== bid)) return;
      if (m.t === 'claim' && st.room && m.room === st.room && !st.yielded) {
        st.yielded = true;
        o.onYield && o.onYield({ room: st.room });
      }
    };
    const post = (m) => {
      const msg = Object.assign({ tab, bid, at: Date.now() }, m);
      if (ch) { try { ch.postMessage(msg); return; } catch (_) {} }
      if (o.storage) { try { o.storage.setItem(MSG_KEY, JSON.stringify(msg)); o.storage.removeItem(MSG_KEY); } catch (_) {} }
    };
    if (ch) { try { ch.onmessage = (e) => onMsg(e && e.data); } catch (_) {} }
    const onStorage = (e) => {
      if (!e || e.key !== MSG_KEY || !e.newValue) return;
      try { onMsg(JSON.parse(e.newValue)); } catch (_) {}
    };
    if (!ch && o.target && o.target.addEventListener) o.target.addEventListener('storage', onStorage);
    return {
      tab, onStorage,
      claim(room) { st.room = String(room || ''); st.yielded = false; if (st.room) post({ t: 'claim', room: st.room }); },
      reclaim() { if (st.room) { st.yielded = false; post({ t: 'claim', room: st.room }); } },
      release() { st.room = ''; st.yielded = false; },
      state() { return { room: st.room, yielded: st.yielded }; },
    };
  }

  // Mikro-Anfrage mit Frist: hängt getUserMedia (In-App-Browser), gilt das Mikro als blockiert.
  // Kommt die Antwort später doch noch, ruft late(ok) die Seite auf.
  function withTimeout(p, ms, late) {
    let done = false;
    return new Promise((res, rej) => {
      const t = setTimeout(() => {
        if (done) return;
        done = true;
        const e = new Error('microphone request timed out');
        e.name = 'AbortError';
        rej(e);
        Promise.resolve(p).then(() => late && late(true), () => late && late(false));
      }, ms || GUM_TIMEOUT_MS);
      Promise.resolve(p).then((v) => { if (done) return; done = true; clearTimeout(t); res(v); },
        (e) => { if (done) return; done = true; clearTimeout(t); rej(e); });
    });
  }

  const api = { browserId, inApp, isIOS, isMobile, micHelpKey, bgGuard, tabGuard, withTimeout,
                BG_HANGUP_MS, GUM_TIMEOUT_MS, CHANNEL, ID_KEY, MSG_KEY };
  W.vhPrivacy = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();
