/* Stimmen-Fenster (Inhaber-Entscheidung #22, 28.10.2026, Mockup A): Knopf "Stimme: <Name>" unter
   dem Ring (auch im Call sichtbar), öffnet ein Fenster mit allen Stimmen, gruppiert nach Anbieter
   (Google Chirp3-HD, Qwen), je Stimme Geschlecht, Sprache, Preis je Minute und
   Hörprobe. Filter Geschlecht und Sprache. Unten: "Übernehmen" = nur dieser Call (ab dem nächsten
   Satz), "Als Standard" = dieser und alle künftigen Calls (Gerät + Konto, wie die Wahl im Menü).
   Handy: Vollbild von unten. Daten: GET /api/voices (apps/agent/deltavoice.catalog). Die Seite
   (voice.html/en.html) stellt window.vhSvApi bereit; ohne sie bleibt alles aus. */
(function () {
  'use strict';
  const T = {
    de: {
      btn: 'Stimme: {v}', title: 'Stimme für Delta', close: 'Schließen', all: 'Alle', m: 'männlich', f: 'weiblich',
      de: 'Deutsch', en: 'Englisch', more: '+ {n} weitere anzeigen', less: 'weniger anzeigen',
      'g.google': 'Google Chirp3-HD', 'g.qwen': 'Qwen · selbst gehostet · experimentell',
      n: '{n} Stimmen', only: 'nur {l}', both: 'Deutsch + Englisch', allLang: 'alle Sprachen',
      price: '{p} ct/min', priceTip: '{p} Cent pro Minute, in der Delta spricht (Endpreis inkl. MwSt)', priceTipSelf: '{p} Cent pro Minute, solange die Grafikkarte läuft (Endpreis inkl. MwSt)', std: '{v} (Standard)', play: 'Hörprobe {v}',
      chosen: 'Gewählt: {v} · gilt ab dem nächsten Satz', chosenOff: 'Gewählt: {v}', apply: 'Übernehmen', applyTip: 'Nur für diesen Call, ab dem nächsten Satz',
      applyOff: 'Gilt ab dem nächsten Call', pickOwn: 'bitte wählen', setStd: 'Als Standard', setStdTip: 'Für diesen und alle künftigen Calls',
      none: 'Keine Stimme passt zum Filter.', err: 'Stimmen gerade nicht ladbar.', open: 'Stimmen-Auswahl öffnen',
      langCall: 'Im {l}en Call spricht {v} mit Google-Stimme gleichen Geschlechts.',
      'st.off': 'Grafikkarte aus · startet beim ersten Satz, bis dahin spricht Google',
      'st.starting': 'Stimme fährt hoch … bis dahin spricht Google', 'st.ready': 'läuft',
      'st.capped': 'Tageslimit erreicht · heute spricht Google', 'btnStarting': '{v} · wird geladen …',
      loading: 'Stimme wird geladen … wechselt automatisch, sobald bereit',
      loadingEta: 'Stimme startet, ca. {m} Min … bis dahin spricht Google, wechselt automatisch',
      'st.failed': 'Stimme konnte gerade nicht starten · Google spricht, neuer Versuch läuft',
      nocall: 'In diesem Call nicht verfügbar · gilt ab dem nächsten Call', btnNext: '{v} · ab nächstem Call',
      ackWait: '{v} · wird übernommen …', ackOk: '{v} ✓ übernommen', ackNone: '{v} · keine Bestätigung vom Call',
    },
    en: {
      btn: 'Voice: {v}', title: 'Voice for Delta', close: 'Close', all: 'All', m: 'male', f: 'female',
      de: 'German', en: 'English', more: '+ show {n} more', less: 'show less',
      'g.google': 'Google Chirp3-HD', 'g.qwen': 'Qwen · self-hosted · experimental',
      n: '{n} voices', only: '{l} only', both: 'German + English', allLang: 'all languages',
      price: '{p} ct/min', priceTip: '{p} euro cents per minute Delta speaks (final price incl. VAT)', priceTipSelf: '{p} euro cents per minute while the GPU runs (final price incl. VAT)', std: '{v} (default)', play: 'Preview {v}',
      chosen: 'Selected: {v} · applies from the next sentence', chosenOff: 'Selected: {v}', apply: 'Apply', applyTip: 'This call only, from the next sentence',
      applyOff: 'Applies from the next call', pickOwn: 'please choose', setStd: 'Set as default', setStdTip: 'For this and all future calls',
      none: 'No voice matches the filter.', err: 'Voices cannot be loaded right now.', open: 'Open voice selection',
      langCall: 'In an {l} call, {v} speaks with a Google voice of the same gender.',
      'st.off': 'GPU off · starts with the first sentence, Google speaks until then',
      'st.starting': 'Voice is starting … Google speaks until then', 'st.ready': 'running',
      'st.failed': 'Voice could not start just now · Google speaks, retrying',
      loadingEta: 'Voice is starting, about {m} min … Google speaks until then, switches automatically',
      'st.capped': 'Daily limit reached · Google speaks today', 'btnStarting': '{v} · loading …',
      loading: 'Voice is loading … switches automatically once ready',
      nocall: 'Not available in this call · applies from the next call', btnNext: '{v} · from next call',
      ackWait: '{v} · applying …', ackOk: '{v} ✓ applied', ackNone: '{v} · no confirmation from the call',
    },
  };
  const SHOW = 3;   // je Gruppe zuerst sichtbar
  let ack = null;   // {voice, st: wait|ok|none} nach Übernehmen/Als Standard im Call (sichtbare Bestätigung)
  let ackTimer = null;
  function ackStart(v) {
    if (ackTimer) clearTimeout(ackTimer);
    ack = { voice: v, st: 'wait' };
    ackTimer = setTimeout(() => {
      if (ack && ack.st === 'wait') { ack.st = 'none'; syncBtn(); ackTimer = setTimeout(() => { ack = null; syncBtn(); }, 6000); }
    }, 6000);
  }
  let refused = '';   // Worker hat diese Wahl im laufenden Call verworfen (delta.voice.ack ok:false)
  let pendingStd = '';   // eigene Stimme als Standard gewählt, GPU lädt noch (Drehkreis an der Zeile)
  let data = null, sel = '', callPick = '', open = false, filt = { g: 'all', l: '' }, more = {}, playing = null, playBtn = null;

  const api = () => window.vhSvApi || null;
  const lang = () => (api() && api().lang() === 'en') ? 'en' : 'de';
  const t = (k, v) => String((T[lang()] || T.de)[k] || k).replace(/\{(\w+)\}/g, (_, n) => (v && v[n] != null ? v[n] : ''));
  const fmt = (p) => p.toLocaleString(lang() === 'de' ? 'de-DE' : 'en-US', { maximumFractionDigits: 1, minimumFractionDigits: 1 });
  const el = (tag, cls, txt) => { const e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = txt; return e; };

  function voices() { return data ? data.groups.flatMap((g) => g.voices.map((v) => Object.assign({ group: g }, v))) : []; }
  function find(v) { return voices().find((x) => x.voice === v) || null; }
  function label(v) { const x = find(v); return x ? x.label : (v || ''); }
  function stdVoice() { const a = api(); const p = a ? a.pref() : ''; return p || (data && data.default[lang()]) || 'Charon'; }
  function current() { return (api() && api().inCall() && callPick) || stdVoice(); }
  // Musik/Power (Produktentscheidung 05.11.): nur eigene Qwen-Stimmen, Google nie anbieten
  const ownOnly = () => !!(window.vhMusicIsOn && window.vhMusicIsOn());
  const isGoogle = (v) => { const x = find(v); return !!(x && x.group && x.group.id === 'google'); };
  function shownGroups() { return data ? data.groups.filter((g) => !ownOnly() || g.id !== 'google') : []; }

  const CSS = `
#vh-voice-btn{appearance:none;display:flex;align-items:center;gap:6px;height:28px;min-height:28px;padding:0 12px;margin:8px auto 0;max-width:100%;box-sizing:border-box;
  border-radius:999px;border:1px solid color-mix(in srgb,var(--vh-teal,#38d6f5) 55%,transparent);background:var(--vh-btn-bg,rgba(255,255,255,.06));
  color:var(--vh-btn-fg,#e6f1f8);font:10.5px ui-monospace,Menlo,monospace;letter-spacing:.01em;cursor:pointer;flex-shrink:0;white-space:nowrap;
  backdrop-filter:var(--vh-btn-blur);-webkit-backdrop-filter:var(--vh-btn-blur);}
#vh-voice-btn{width:max-content;align-self:center;order:99;}
#vh-voice-btn[hidden]{display:none;}
/* Fester Platz (Produktentscheidung 29.10., Regression #772 riesig): klein wie die Status-Pillen "CLI aktiv"/"Bridge aktiv" (gleiche Hoehe,
   Schrift, Padding), nie eine volle Zeile, immer ganz unten in der Mitschrift. Raster: IN der Pillen-Zeile (Zeile 4, rechts). */
html.vh-tiles body.vh-transcript-min #vh-transcript-wrap.vh-tile-on:not(.vh-dock-on) > #vh-voice-btn:not([hidden]){
  grid-area:voice;justify-self:start;align-self:center;height:20px;min-height:20px;padding:0 9px;gap:5px;margin:3px 0 0 !important;font-size:10px;min-width:0;}
html.vh-tiles body.vh-transcript-min #vh-transcript-wrap.vh-tile-on:not(.vh-dock-on) > #vh-voice-btn svg{width:11px;height:11px;}
html.vh-tiles body:not(.vh-transcript-min):not(.vh-transcript-expanded) #vh-transcript-wrap.vh-tile-on:not(.vh-dock-on) > #vh-voice-btn{grid-row:4;grid-column:3;justify-self:start;align-self:center;height:20px;min-height:20px;padding:0 9px;gap:5px;font-size:10px;margin:0 !important;min-width:0;}
html.vh-tiles body:not(.vh-transcript-min):not(.vh-transcript-expanded) #vh-transcript-wrap.vh-tile-on:not(.vh-dock-on) > #vh-voice-btn svg{width:11px;height:11px;}
/* Ausserhalb des Rasters sitzt der Knopf IN der Pillen-Zeile (#vh-transport), direkt rechts neben "CLI aktiv" (place()) */
#vh-transport > #vh-voice-btn{margin:0;align-self:center;order:0;}
#vh-voice-btn svg{width:12px;height:12px;flex-shrink:0;}
#vh-voice-btn .vh-vb-t{overflow:hidden;text-overflow:ellipsis;}
#vh-voice-btn:hover{border-color:var(--vh-teal,#38d6f5);}
#vh-voice-btn:focus-visible{outline:2px solid var(--vh-teal,#38d6f5);outline-offset:2px;}
#vh-vw{position:fixed;inset:0;z-index:300;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,.55);}
#vh-vw[hidden]{display:none;}
#vh-vw .vh-vw-box{display:flex;flex-direction:column;width:min(560px,calc(100vw - 32px));max-height:min(820px,calc(100dvh - 48px));
  background:#0a1117;border:1px solid color-mix(in srgb,var(--vh-teal,#38d6f5) 45%,transparent);border-radius:18px;color:#e6f1f8;
  font:11px ui-monospace,Menlo,monospace;letter-spacing:0.02em;box-shadow:0 20px 60px rgba(0,0,0,.5);overflow:hidden;}
#vh-vw .vh-vw-hd{display:flex;align-items:center;justify-content:space-between;padding:12px 14px 4px 16px;}
#vh-vw h2{margin:0;font-size:13px;font-weight:700;}
#vh-vw .vh-vw-x{appearance:none;border:0;background:none;color:#7f97a8;font-size:15px;line-height:1;width:32px;height:32px;cursor:pointer;border-radius:6px;}
#vh-vw .vh-vw-x:hover{color:#e6f1f8;}
#vh-vw .vh-vw-f{display:flex;flex-wrap:wrap;gap:5px;padding:4px 16px 8px;}
#vh-vw .vh-vw-chip{appearance:none;height:24px;padding:0 10px;border-radius:12px;border:1px solid #1e2a35;background:#0d141b;color:#e6f1f8;font:inherit;font-size:10.5px;cursor:pointer;}
#vh-vw .vh-vw-chip[aria-pressed="true"]{background:#0f2a33;border-color:var(--vh-teal,#38d6f5);color:var(--vh-teal,#38d6f5);}
#vh-vw .vh-vw-sep{width:1px;background:#1e2a35;margin:4px 4px;}
#vh-vw .vh-vw-list{overflow-y:auto;padding:0 16px 10px;flex:1;min-height:0;}
#vh-vw .vh-vw-gh{display:flex;flex-wrap:wrap;gap:4px 14px;align-items:baseline;margin:10px 0 5px;font-size:10px;letter-spacing:.08em;color:#7f97a8;text-transform:uppercase;}
#vh-vw .vh-vw-gh b{color:#cfe0ea;font-weight:600;}
#vh-vw .vh-vw-gh span{letter-spacing:0;text-transform:none;}
#vh-vw .vh-vw-row{display:flex;align-items:center;gap:10px;min-height:32px;padding:0 4px 0 10px;margin:0 0 4px;border-radius:6px;border:1px solid #1e2a35;background:#0d141b;}
#vh-vw .vh-vw-row.on{border-color:var(--vh-teal,#38d6f5);background:#0f2a33;}
#vh-vw .vh-vw-pick{appearance:none;flex:1;min-width:0;display:flex;align-items:center;gap:8px;height:30px;border:0;background:none;color:inherit;font:inherit;font-size:11.5px;text-align:left;cursor:pointer;padding:0;}
#vh-vw .vh-vw-dot{width:12px;height:12px;border-radius:50%;border:2px solid #7f97a8;box-sizing:border-box;flex-shrink:0;display:grid;place-items:center;}
#vh-vw .vh-vw-row.on .vh-vw-dot{border-color:var(--vh-teal,#38d6f5);}
#vh-vw .vh-vw-row.on .vh-vw-dot::after{content:"";width:5px;height:5px;border-radius:50%;background:var(--vh-teal,#38d6f5);}
#vh-vw .vh-vw-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
#vh-vw .vh-vw-row.on .vh-vw-name{color:var(--vh-teal,#38d6f5);}
#vh-vw .vh-vw-meta{margin-left:auto;color:#7f97a8;font-size:10.5px;white-space:nowrap;}
#vh-vw .vh-vw-price{color:#e6f1f8;font-size:10.5px;white-space:nowrap;min-width:62px;text-align:right;}
#vh-vw .vh-vw-play{appearance:none;display:grid;place-items:center;width:28px;height:24px;padding:0;flex-shrink:0;border-radius:5px;border:1px solid #1e2a35;background:none;color:#e6f1f8;cursor:pointer;}
#vh-vw .vh-vw-play svg{width:9px;height:10px;display:block;margin-left:1px;}
#vh-vw .vh-vw-play.on{border-color:var(--vh-teal,#38d6f5);color:var(--vh-teal,#38d6f5);}
#vh-vw .vh-vw-play.vh-vw-noclip{visibility:hidden;}
#vh-vw .vh-vw-more{appearance:none;border:0;background:none;color:var(--vh-teal,#38d6f5);font:inherit;font-size:10.5px;cursor:pointer;padding:2px 0 2px;}
#vh-vw .vh-vw-row.vh-vw-refusedrow{flex-wrap:wrap;padding-bottom:6px;}
#vh-vw .vh-vw-refused{flex-basis:100%;padding:0 0 0 22px;color:#e86a5a;font-size:10.5px;}
#vh-vw .vh-vw-note{color:#7f97a8;font-size:10.5px;margin:4px 0;}
#vh-vw .vh-vw-row.vh-vw-loading{flex-wrap:wrap;padding-bottom:6px;}
#vh-vw .vh-vw-load{flex-basis:100%;display:flex;align-items:center;gap:7px;padding:0 0 0 22px;color:#e8c547;font-size:10.5px;}
#vh-vw .vh-vw-spin{width:11px;height:11px;border-radius:50%;border:2px solid rgba(232,197,71,.25);border-top-color:#e8c547;
  box-sizing:border-box;animation:vh-vw-rot .8s linear infinite;flex-shrink:0;}
@keyframes vh-vw-rot{to{transform:rotate(360deg);}}
@media (prefers-reduced-motion:reduce){#vh-vw .vh-vw-spin{animation:none;}}
#vh-vw .vh-vw-gpu{display:flex;align-items:center;gap:8px;color:#7f97a8;font-size:10.5px;margin:0 0 8px;}
#vh-vw .vh-vw-gpu::before{content:"";width:8px;height:8px;border-radius:50%;background:#7f97a8;flex-shrink:0;}
#vh-vw .vh-vw-gpu-starting{color:#e8c547;}
#vh-vw .vh-vw-gpu-starting::before{background:#e8c547;animation:vh-vw-pulse 1.2s ease-in-out infinite;}
#vh-vw .vh-vw-gpu-capped{color:#e86a5a;}
#vh-vw .vh-vw-gpu-capped::before{background:#e86a5a;}
#vh-voice-btn.vh-vb-starting{border-color:#e8c547;}
@keyframes vh-vw-pulse{50%{opacity:.3;}}
@media (prefers-reduced-motion:reduce){#vh-vw .vh-vw-gpu-starting::before{animation:none;}}
#vh-vw .vh-vw-ft{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:10px 16px;background:#0d141b;border-top:1px solid #1e2a35;}
#vh-vw .vh-vw-chosen{flex:1 1 200px;min-width:0;font-size:11px;}
#vh-vw .vh-vw-btn{appearance:none;height:30px;padding:0 12px;border-radius:6px;border:1px solid #1e2a35;background:none;color:#e6f1f8;font:inherit;font-size:11px;cursor:pointer;white-space:nowrap;}
#vh-vw .vh-vw-btn.go{background:var(--vh-teal,#38d6f5);border-color:var(--vh-teal,#38d6f5);color:#001018;font-weight:700;}
#vh-vw .vh-vw-btn:disabled{opacity:.4;cursor:not-allowed;}
@media (max-width:640px){
  #vh-vw{align-items:stretch;background:transparent;}
  #vh-vw .vh-vw-box{width:100vw;max-height:none;height:100dvh;border-radius:0;border:0;animation:vh-vw-up .22s ease-out;}
  #vh-vw .vh-vw-meta{display:none;}
  #vh-vw .vh-vw-row{min-height:40px;}
  #vh-vw .vh-vw-pick{height:38px;font-size:12px;}
  #vh-vw .vh-vw-play{width:36px;height:32px;}
  #vh-vw .vh-vw-chip{height:32px;font-size:11px;}
  #vh-vw .vh-vw-btn{height:40px;font-size:12px;}
  #vh-vw .vh-vw-x{width:40px;height:40px;}
  #vh-vw .vh-vw-price{min-width:0;}
  #vh-vw .vh-vw-ft{padding-bottom:max(14px,env(safe-area-inset-bottom));}
  #vh-vw .vh-vw-ft .vh-vw-btn{flex:1 1 0;}
}
@keyframes vh-vw-up{from{transform:translateY(100%);}to{transform:none;}}
@media (prefers-reduced-motion:reduce){#vh-vw .vh-vw-box{animation:none;}}
`;

  function mountBtn() {
    if (document.getElementById('vh-voice-btn')) return;
    const row = document.getElementById('vh-presence') || document.getElementById('vh-mode-row');
    if (!row) return;
    const b = el('button');
    b.type = 'button'; b.id = 'vh-voice-btn';
    b.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true" focusable="false"><path d="M11 5 6 9H3v6h3l5 4z"/><path d="M15.5 8.5a5 5 0 0 1 0 7M18.5 5.5a9 9 0 0 1 0 13"/></svg><span class="vh-vb-t"></span>';
    // Power an (power.js): Stimmen nur von der eigenen GPU (Qwen + eigene, Produktentscheidung 05.11.), also das Power-Fenster
    b.addEventListener('click', (e) => {
      if (window.vhPowerOn && window.vhPowerOn()) { e.stopPropagation(); if (window.vhPowerOpen) window.vhPowerOpen(); return; }
      openWin();
    });
    row.insertAdjacentElement('afterend', b);
    place();
    // Platz folgt Modus und Pillen-Zeile (Produktentscheidung 29.10.: unten direkt neben "CLI aktiv", in jedem Modus)
    let raf = 0;
    const mo = new MutationObserver(() => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; place(); }); });
    const tp = document.getElementById('vh-transport'), wrap = document.getElementById('vh-transcript-wrap');
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
    mo.observe(document.body, { attributes: true, attributeFilter: ['class'] });
    if (tp) mo.observe(tp, { attributes: true, attributeFilter: ['hidden', 'class'] });
    if (wrap) mo.observe(wrap, { attributes: true, attributeFilter: ['class'] });
  }
  function place() {
    const b = document.getElementById('vh-voice-btn'), tp = document.getElementById('vh-transport'), wrap = document.getElementById('vh-transcript-wrap');
    const row = document.getElementById('vh-presence');
    if (!b || !tp || !wrap || !row) return;
    const grid = wrap.classList.contains('vh-tile-on') && !wrap.classList.contains('vh-dock-on');
    const inTp = !grid && !tp.hidden && getComputedStyle(tp).display !== 'none';
    if (inTp && b.parentNode !== tp) tp.appendChild(b);
    else if (!inTp && b.parentNode === tp) row.insertAdjacentElement('afterend', b);
  }
  // GPU auf Abruf: Zustand der Grafikkarte der gewählten Stimme (off/starting/ready/capped)
  function gpuState(v) { const x = find(v); return x && x.group && x.group.state ? x.group.state : ''; }
  let poll = null;
  function schedulePoll() {
    if (poll) { clearTimeout(poll); poll = null; }
    const st = gpuState(current());
    const any = data && data.groups.some((g) => g.state === 'starting');
    if (st === 'starting' || (open && any) || (st && api() && api().inCall())) poll = setTimeout(load, 8000);
  }
  function syncBtn() {
    const b = document.getElementById('vh-voice-btn');
    if (!b) return;
    const a = api();
    const hid = !a || a.isLive();
    // Kein künstliches resize (Regression 28.10. nach #750: Ring und Layout hängen an resize);
    // tiles.js misst die Leiste per ResizeObserver ohnehin neu
    if (b.hidden !== hid) b.hidden = hid;
    const starting = gpuState(current()) === 'starting' && refused !== current();
    if (b.classList.contains('vh-vb-starting') !== starting) b.classList.toggle('vh-vb-starting', starting);
    // nur bei Änderung schreiben: tiles.js liest Änderungen in der Mitschrift-Leiste als "spricht gerade"
    const nx = refused && refused === current() && a && a.inCall();
    const pwv = window.vhPowerTts ? window.vhPowerTts() : null;   // Power mit eigener Stimme: die zeigen, nie Google
    const nm = pwv || (ownOnly() && isGoogle(current()) ? t('pickOwn') : label(current()));
    const ak = ack && ack.voice === current() ? { wait: 'ackWait', ok: 'ackOk', none: 'ackNone' }[ack.st] : '';
    // Reihenfolge: nicht verfügbar > Karte lädt > Bestätigung > Name
    const txt = t('btn', { v: nx ? t('btnNext', { v: nm }) : starting ? t('btnStarting', { v: nm }) : ak ? t(ak, { v: nm }) : nm }),
      tEl = b.querySelector('.vh-vb-t');
    if (tEl.textContent !== txt) tEl.textContent = txt;
    if (b.title !== t('open')) b.title = t('open');
    const al = t('open') + ' · ' + txt;
    if (b.getAttribute('aria-label') !== al) b.setAttribute('aria-label', al);
  }

  async function load() {
    try {
      const r = await fetch('/api/voices', { cache: 'no-store' });
      const j = r.ok ? await r.json() : null;
      data = (j && Array.isArray(j.groups)) ? { groups: j.groups.filter((g) => g && Array.isArray(g.voices)), default: j.default || {} } : null;
    } catch (_) { data = null; }
    syncBtn();
    if (open) render();
    schedulePoll();
  }

  function stopPlay() {
    if (playing) { try { playing.pause(); } catch (_) {} }
    playing = null;
    if (playBtn) playBtn.classList.remove('on');
    playBtn = null;
  }
  function clipLang(v) {   // Clip in der Sprache der Stimme (z. B. nur Deutsch), sonst der Seite
    const x = find(v), l = lang();
    return x && x.langs.length && !x.langs.includes(l) ? x.langs[0] : l;
  }
  function play(v, btn) {
    const again = playBtn === btn;
    stopPlay();
    if (again) return;
    const l = clipLang(v);
    const a = new Audio('/audio/voices/' + l + '/' + encodeURIComponent(v) + '.mp3');
    a.volume = 0.9; playing = a; playBtn = btn; btn.classList.add('on');
    window.__vwPlays = (window.__vwPlays || []).concat(a.src);
    const end = () => { if (playing === a) stopPlay(); };
    a.addEventListener('ended', end); a.addEventListener('error', end);
    const p = a.play(); if (p && p.catch) p.catch(end);
  }

  function chip(key, on, fn) {
    const c = el('button', 'vh-vw-chip', t(key));
    c.type = 'button'; c.setAttribute('aria-pressed', String(on)); c.dataset.f = key;
    c.addEventListener('click', fn);
    return c;
  }
  function langText(g) {
    const ls = [...new Set(g.voices.flatMap((v) => v.langs))];
    if (!ls.length) return t('allLang');
    if (ls.length > 1) return t('both');
    return t('only', { l: t(ls[0]) });
  }
  function fits(v) {
    if (filt.g !== 'all' && v.gender !== filt.g) return false;
    if (filt.l && v.langs.length && !v.langs.includes(filt.l)) return false;
    return true;
  }

  function render() {
    const box = document.getElementById('vh-vw');
    if (!box) return;
    const f = box.querySelector('.vh-vw-f'), list = box.querySelector('.vh-vw-list');
    f.textContent = '';
    [['all', 'all'], ['m', 'm'], ['f', 'f']].forEach(([k, g]) => f.appendChild(chip(k, filt.g === g, () => { filt.g = g; render(); })));
    f.appendChild(el('span', 'vh-vw-sep'));
    ['de', 'en'].forEach((l) => f.appendChild(chip(l, filt.l === l, () => { filt.l = filt.l === l ? '' : l; render(); })));
    list.textContent = '';
    if (!data) { list.appendChild(el('p', 'vh-vw-note', t('err'))); footer(); return; }
    const std = stdVoice();
    let any = false;
    shownGroups().forEach((g) => {
      const vs = g.voices.filter(fits);
      if (!vs.length) return;
      any = true;
      const h = el('div', 'vh-vw-gh'); h.dataset.group = g.id;
      h.appendChild(el('b', '', t('g.' + g.id)));
      h.appendChild(el('span', '', t('n', { n: g.voices.length }) + ' · ' + langText(g)));
      list.appendChild(h);
      const rowLoads = g.state === 'starting' && g.voices.some((v) => v.voice === current() || v.voice === pendingStd);
      if (g.state && g.state !== 'ready' && !rowLoads) {   // lädt die gewählte Stimme: Hinweis steht an der Zeile
        const s = el('p', 'vh-vw-gpu vh-vw-gpu-' + g.state, g.state === 'starting' && typeof g.eta_s === 'number'
          ? t('loadingEta', { m: Math.max(1, Math.ceil(g.eta_s / 60)) }) : t('st.' + g.state)); s.dataset.group = g.id;
        list.appendChild(s);
      }
      const open = more[g.id] || vs.some((v, i) => i >= SHOW && (v.voice === sel || v.voice === std));
      vs.slice(0, open ? vs.length : SHOW).forEach((v) => list.appendChild(row(g, v, std)));
      if (vs.length > SHOW) {
        const m = el('button', 'vh-vw-more', open ? t('less') : t('more', { n: vs.length - SHOW }));
        m.type = 'button'; m.dataset.group = g.id;
        m.addEventListener('click', () => { more[g.id] = !open; render(); });
        list.appendChild(m);
      }
      const nl = lang();
      if (g.voices.some((v) => v.voice === sel) && find(sel).langs.length && !find(sel).langs.includes(nl)) {
        list.appendChild(el('p', 'vh-vw-note', t('langCall', { l: nl === 'en' ? t('en').toLowerCase().replace(/isch$/, 'isch') : t('de'), v: label(sel) })));
      }
    });
    if (!any) list.appendChild(el('p', 'vh-vw-note', t('none')));
    footer();
  }
  function row(g, v, std) {
    const r = el('div', 'vh-vw-row' + (v.voice === sel ? ' on' : ''));
    const loading = g.state && g.state !== 'ready' && g.state !== 'capped' && g.state !== 'failed' && (v.voice === current() || v.voice === pendingStd);
    r.dataset.voice = v.voice; r.dataset.group = g.id;
    const b = el('button', 'vh-vw-pick');
    b.type = 'button'; b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', String(v.voice === sel));
    b.appendChild(el('span', 'vh-vw-dot'));
    b.appendChild(el('span', 'vh-vw-name', v.voice === std ? t('std', { v: v.label }) : v.label));
    b.appendChild(el('span', 'vh-vw-meta', (v.gender === 'f' ? 'w' : 'm') + ' · ' + (v.langs.length ? v.langs.join('/') : t('allLang'))));
    if (lang() === 'en') b.lastChild.textContent = (v.gender === 'f' ? 'f' : 'm') + ' · ' + (v.langs.length ? v.langs.join('/') : t('allLang'));
    b.addEventListener('click', () => { sel = v.voice; render(); });
    r.appendChild(b);
    const p = el('span', 'vh-vw-price', typeof g.price_ct_min === 'number' ? t('price', { p: fmt(g.price_ct_min) }) : '');
    if (typeof g.price_ct_min === 'number') p.title = t(g.self_hosted ? 'priceTipSelf' : 'priceTip', { p: fmt(g.price_ct_min) });
    r.appendChild(p);
    const pl = el('button', 'vh-vw-play' + (v.clip ? '' : ' vh-vw-noclip'));
    pl.innerHTML = '<svg viewBox="0 0 9 10" aria-hidden="true" focusable="false"><path d="M0 0v10l9-5z" fill="currentColor"/></svg>';
    pl.type = 'button'; pl.title = t('play', { v: v.label }); pl.setAttribute('aria-label', t('play', { v: v.label }));
    if (!v.clip) { pl.tabIndex = -1; pl.setAttribute('aria-hidden', 'true'); }
    pl.addEventListener('click', () => play(v.voice, pl));
    r.appendChild(pl);
    if (refused === v.voice && api() && api().inCall()) {
      r.classList.add('vh-vw-refusedrow');
      r.appendChild(el('span', 'vh-vw-refused', t('nocall')));
    } else if (loading) {
      r.classList.add('vh-vw-loading');
      const l = el('span', 'vh-vw-load');
      l.appendChild(el('span', 'vh-vw-spin'));
      l.appendChild(el('span', '', typeof g.eta_s === 'number' ? t('loadingEta', { m: Math.max(1, Math.ceil(g.eta_s / 60)) }) : t('loading')));
      r.appendChild(l);
    }
    return r;
  }
  function footer() {
    const box = document.getElementById('vh-vw');
    const ft = box.querySelector('.vh-vw-ft');
    const ap = ft.querySelector('.vh-vw-apply'), st = ft.querySelector('.vh-vw-std');
    const inCall = !!(api() && api().inCall());
    ft.querySelector('.vh-vw-chosen').textContent = t(inCall ? 'chosen' : 'chosenOff', { v: label(sel) });
    // Ohne Call (z. B. Musik): EIN Knopf "Übernehmen" = merken, gilt ab dem nächsten Call (Produktentscheidung 05.11.)
    ap.textContent = t('apply'); ap.disabled = inCall ? sel === current() : sel === stdVoice(); ap.title = inCall ? t('applyTip') : t('applyOff');
    st.hidden = !inCall; st.textContent = t('setStd'); st.disabled = sel === stdVoice(); st.title = t('setStdTip');
  }

  function build() {
    if (document.getElementById('vh-vw')) return;
    const w = el('div'); w.id = 'vh-vw'; w.hidden = true;
    w.setAttribute('role', 'dialog'); w.setAttribute('aria-modal', 'true'); w.setAttribute('aria-labelledby', 'vh-vw-title');
    w.innerHTML = '<div class="vh-vw-box"><div class="vh-vw-hd"><h2 id="vh-vw-title"></h2><button type="button" class="vh-vw-x">✕</button></div>'
      + '<div class="vh-vw-f" role="group"></div><div class="vh-vw-list" role="radiogroup"></div>'
      + '<div class="vh-vw-ft"><span class="vh-vw-chosen" aria-live="polite"></span>'
      + '<button type="button" class="vh-vw-btn vh-vw-std"></button><button type="button" class="vh-vw-btn go vh-vw-apply"></button></div></div>';
    w.addEventListener('click', (e) => { if (e.target === w) closeWin(); });
    w.querySelector('.vh-vw-x').addEventListener('click', closeWin);
    w.querySelector('.vh-vw-apply').addEventListener('click', () => {
      const a = api(); if (!a) return;
      if (!a.inCall()) { setStd(); return; }
      if (a.sendNow(sel)) {
        callPick = sel; ackStart(sel); syncBtn();
        if (gpuState(sel) && gpuState(sel) !== 'ready') { render(); load(); return; }
        closeWin();
      }
    });
    function setStd() {
      const a = api(); if (!a) return;
      a.pick(sel); callPick = ''; if (a.inCall()) ackStart(sel);
      if (gpuState(sel) && gpuState(sel) !== 'ready') {   // Stimme lädt: Fenster offen lassen, Drehkreis zeigen
        pendingStd = sel; syncBtn(); render(); load(); return;
      }
      syncBtn(); closeWin();
    }
    w.querySelector('.vh-vw-std').addEventListener('click', setStd);
    document.addEventListener('keydown', (e) => { if (open && e.key === 'Escape') closeWin(); });
    document.body.appendChild(w);
  }
  function openWin() {
    build();
    const w = document.getElementById('vh-vw');
    sel = current(); more = {}; filt = { g: 'all', l: lang() };
    if (ownOnly() && isGoogle(sel)) { const g = shownGroups().find((x) => x.voices.length); sel = g ? g.voices[0].voice : sel; }
    w.querySelector('h2').textContent = t('title');
    const x = w.querySelector('.vh-vw-x'); x.title = t('close'); x.setAttribute('aria-label', t('close'));
    w.hidden = false; open = true;
    document.documentElement.classList.add('vh-vw-open');
    render();
    load();
    try { x.focus(); } catch (_) {}
  }
  function closeWin() {
    const w = document.getElementById('vh-vw');
    if (!w) return;
    stopPlay(); w.hidden = true; open = false;
    document.documentElement.classList.remove('vh-vw-open');
    const b = document.getElementById('vh-voice-btn'); if (b) try { b.focus(); } catch (_) {}
  }

  function init() {
    const s = el('style'); s.textContent = CSS; document.head.appendChild(s);
    mountBtn();
    syncBtn();
    // Musik an/aus (Klasse vh-music-on): Knopftext nachziehen, Google dort nie zeigen
    let wasMusic = ownOnly();
    try { new MutationObserver(() => { const m = ownOnly(); if (m === wasMusic) return; wasMusic = m; syncBtn(); if (open) render(); }).observe(document.body, { attributes: true, attributeFilter: ['class'] }); } catch (_) {}
    load();
    // Wahl im Menü, Call-Ende, Sprache, Live-Modus: Knopf nachziehen
    window.addEventListener('vh-voice-changed', () => { if (!(api() && api().inCall())) callPick = ''; syncBtn(); if (open) render(); });
    // Stimmwahl angenommen oder verworfen (Worker, Live-Test 28.10.: Wahl still verworfen, alte Stimme blieb)
    window.addEventListener('vh-voice-ack', (e) => {
      const d = (e && e.detail) || {};
      if (typeof d.voice !== 'string') return;
      if (d.ok === false) { refused = d.voice; if (callPick === d.voice) callPick = ''; ack = null; }
      else {
        if (refused === d.voice) refused = '';
        if (ack && (ack.voice === d.voice || (!d.voice && ack.voice === stdVoice()))) {
          ack.st = 'ok';
          if (ackTimer) clearTimeout(ackTimer);
          ackTimer = setTimeout(() => { ack = null; syncBtn(); }, 4000);
        }
      }
      syncBtn(); if (open) render();
    });
    window.vhVoiceWindow = { open: openWin, close: closeWin, reload: load };
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
