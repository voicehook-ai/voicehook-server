// Besuchslernen (Produktentscheidung 26.11.2026): der Weg eines Besuchers vom Seitenaufruf bis zum ersten Gespräch
// und zur Zahlung (86 % der geöffneten Gratis-Räume bleiben stumm). Diese Datei sendet kleine feste
// Ereignisse an den EIGENEN Server (POST /api/besuch/e); der prüft sie noch einmal und gibt sie an
// PostHog (EU) weiter (apps/agent/besuchslernen.py). Hier läuft kein Skript eines Dritten.
// Beschreibung: docs/kundenlernen.md (Besuchslernen), Datenschutz: web/datenschutz.html 7.7.
//
// Grenzen (fest; apps/agent/tests/js/besuch.test.cjs, besuch_ablauf.test.cjs und
// test_besuchslernen.py halten sie):
//   - Stufe vom Server (GET /api/besuch/config): off = nichts, keine Leiste. consent = gesendet
//     wird nur nach "Einverstanden". all = vor einer Auswahl zusätzlich reine Zählung OHNE
//     Kennung; dafür wird nichts gespeichert und außer der eigenen Auswahl nichts gelesen.
//   - Nach "Einverstanden" liegen genau zwei eigene Einträge in localStorage: die Wahl mit Datum
//     (vh-besuch-v1) und EINE zufällige Kennung (vh_besuch_id; Zusatz ":k", sobald der Server sie
//     mit einem Konto verbunden hat). Kein Cookie, kein sessionStorage. Erst dann gehen auch
//     Wallet-Token und Browser-ID als Kopfzeilen mit (Konto, Ausnahmen).
//   - "Nein danke" und Global Privacy Control: gar nichts, auch keine Zählung. Nein, Widerruf,
//     Ablauf (365 Tage) und GPC löschen die Kennung.
//   - Wahl und Kennung werden vor JEDEM Senden frisch aus dem Speicher gelesen, nichts davon
//     lebt in einer Variablen. Ein Widerruf in einem anderen Fenster gilt darum sofort, ein Ja
//     dort mit dessen Kennung (sie wird VOR der Wahl geschrieben).
//   - Lässt sich die Wahl nicht speichern (localStorage fehlt oder wirft), wird nichts gesendet.
//   - Gesendet wird nur {e, p, id?}: Ereignis aus EVENTS, Werte aus festen Wortmengen, dazu die
//     Seitengruppe. build() ist die EINE Säuberung: nie Adresse, Pfad, Raum-Slug, Einladungs-Code,
//     Query-Werte (außer utm_source/utm_campaign als source/campaign), Titel, Text, E-Mail, Name;
//     vom Referrer nur der Host.
//   - Ein Versuch je Ereignis, keine Wiederholung, kein Puffer. Ein Fehler stört nie die Seite
//     oder einen Call: alles in try/catch, nichts wird im Startpfad abgewartet.
(() => {
  const CONFIG_URL = '/api/besuch/config';
  const EVENT_URL = '/api/besuch/e';
  const STORE_KEY = 'vh-besuch-v1';           // Wahl mit Datum
  const ID_KEY = 'vh_besuch_id';              // zufällige Kennung, nur nach einem Ja
  const WALLET_KEY = 'vh-wallet-v1';          // wie voice.html vhWalletToken(): nur lesen, nur nach einem Ja
  const ANON_KEY = 'vh-anon-v1';              // wie voice.html vhAnonId(): nur lesen, nur nach einem Ja
  const CONSENT_DAYS = 365;                   // danach fragt die Leiste neu, die Kennung wird gelöscht
  const ID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

  // ----- reine Logik (node --test) ---------------------------------------------------------
  const GROUPS = ['home', 'room', 'setup', 'guides', 'docs', 'login', 'aufladen', 'konto', 'legal', 'other'];
  const LEGAL = ['/datenschutz', '/privacy', '/impressum', '/imprint'];
  const WORD_RE = /^[a-z0-9_.-]{1,64}$/;      // wie kundenlernen _SOURCE_RE
  const HOST_RE = /^(?=.{4,80}$)[a-z0-9-]+(\.[a-z0-9-]+)+$/;
  const IPV4_RE = /^\d{1,3}(\.\d{1,3}){3}$/;
  const WORD = 'word', HOST = 'host', CENTS = 'cents';
  // Ereignis -> erlaubte Properties (dazu immer `group`). Der Server prüft dieselbe Liste noch einmal
  // (besuchslernen.EVENTS, test_besuchslernen.py vergleicht beide); docs/kundenlernen.md spiegelt sie.
  const EVENTS = {
    consent_given: {},
    page_viewed: { group: GROUPS, lang: ['de', 'en'], source: WORD, campaign: WORD, ref_host: HOST },
    cta_clicked: { name: ['start_call', 'start_delta', 'login', 'topup', 'copy_agent_guide', 'try_first'] },
    mic_prompted: { state: ['granted', 'prompt', 'denied', 'unknown'] },
    mic_granted: {},
    mic_denied: { reason: ['NotAllowedError', 'NotFoundError', 'NotReadableError', 'SecurityError',
                           'OverconstrainedError', 'AbortError', 'unsupported', 'other'] },
    room_joined: { mode: ['normal', 'live', 'invite'] },
    first_speech: {},
    agent_connected: { kind: ['delta', 'agent'] },
    call_left: { dur_bucket: ['<10s', '10-60s', '1-5m', '>5m'], reason: ['hangup', 'ended', 'page_close'] },
    checkout_clicked: { amount_cents: CENTS },
  };
  function pageGroup(pathname) {
    let p = String(pathname || '/');
    if (p.slice(-5) === '.html') p = p.slice(0, -5);
    if (p.length > 1 && p.slice(-1) === '/') p = p.slice(0, -1);
    if (p === '/' || p === '' || p === '/en' || p === '/voice') return 'home';
    if (p === '/r' || p.indexOf('/r/') === 0) return 'room';
    if (p === '/setup') return 'setup';
    if (p.indexOf('/guides/') === 0 || p.indexOf('/anleitung/') === 0) return 'guides';
    if (p.indexOf('/docs/') === 0) return 'docs';
    if (p === '/login') return 'login';
    if (p === '/aufladen') return 'aufladen';
    if (p === '/account' || p === '/konto') return 'konto';
    return LEGAL.indexOf(p) >= 0 ? 'legal' : 'other';
  }

  // Referrer nur als Host, ohne www.; die eigene Seite und alles Unlesbare zählen nicht.
  function refHost(referrer, ownHost) {
    try {
      if (!referrer) return '';
      const u = new URL(String(referrer));
      if (u.protocol !== 'https:' && u.protocol !== 'http:') return '';   // App-Kennungen (android-app://) sind kein Host
      let h = u.hostname.toLowerCase();
      if (h.indexOf('www.') === 0) h = h.slice(4);
      let own = String(ownHost || '').toLowerCase();
      if (own.indexOf('www.') === 0) own = own.slice(4);
      if (!h || h === own || IPV4_RE.test(h) || !HOST_RE.test(h)) return '';
      return h;
    } catch (_) { return ''; }
  }

  // utm_source / utm_campaign: klein, nur [a-z0-9_.-], nie IP- oder E-Mail-artig. Sonst ''.
  function word(v) {
    const s = String(v == null ? '' : v).trim().toLowerCase();
    return WORD_RE.test(s) && !IPV4_RE.test(s) ? s : '';
  }

  function durBucket(ms) {
    const s = Number(ms) / 1000;
    if (!(s >= 10)) return '<10s';
    if (s < 60) return '10-60s';
    return s < 300 ? '1-5m' : '>5m';
  }

  function cleanProps(event, props) {
    const spec = Object.prototype.hasOwnProperty.call(EVENTS, event) ? EVENTS[event] : null;
    const out = {};
    if (!spec || !props || typeof props !== 'object') return out;
    Object.keys(spec).forEach((k) => {
      const rule = spec[k], v = props[k];
      if (v == null) return;
      if (Array.isArray(rule)) { if (typeof v === 'string' && rule.indexOf(v) >= 0) out[k] = v; }
      else if (rule === WORD) { if (typeof v === 'string' && word(v) === v) out[k] = v; }
      else if (rule === HOST) { if (typeof v === 'string' && HOST_RE.test(v) && !IPV4_RE.test(v)) out[k] = v; }
      else if (rule === CENTS) { if (typeof v === 'number' && Number.isInteger(v) && v > 0 && v <= 10000000) out[k] = v; }
    });
    return out;
  }

  // DIE Säuberung: aus Ereignisname, gemeldeten Werten und dem Ort der Seite wird die Nutzlast
  // {e, p}. Rückgabe null = nichts senden. ctx = { pathname, search, referrer, hostname, lang }:
  // daraus entstehen nur die Seitengruppe und, für page_viewed, Sprache, Quelle, Kampagne und
  // der Host des Referrers. Alles andere von Adresse und Referrer bleibt hier hängen.
  function build(name, props, ctx) {
    try {
      if (!Object.prototype.hasOwnProperty.call(EVENTS, name)) return null;
      const c = ctx || {};
      let given = props;
      if (name === 'page_viewed') {
        let q = null;
        try { q = new URLSearchParams(String(c.search || '')); } catch (_) {}
        given = { lang: c.lang === 'en' ? 'en' : 'de',
          source: (q && word(q.get('utm_source'))) || undefined,
          campaign: (q && word(q.get('utm_campaign'))) || undefined,
          ref_host: refHost(c.referrer, c.hostname) || undefined };
      }
      const p = cleanProps(name, given);
      p.group = pageGroup(c.pathname);
      return { e: name, p };
    } catch (_) { return null; }
  }

  // Gespeicherte Wahl lesen: 'yes' | 'no' | '' (keine, unlesbar oder ein Ja älter als CONSENT_DAYS).
  function choiceOf(raw, nowMs) {
    try {
      const o = JSON.parse(String(raw || ''));
      if (!o || (o.c !== 'yes' && o.c !== 'no')) return '';
      if (o.c === 'no') return 'no';
      const t = Date.parse(String(o.t || ''));
      if (!Number.isFinite(t) || nowMs - t > CONSENT_DAYS * 86400000 || t - nowMs > 86400000) return '';
      return 'yes';
    } catch (_) { return ''; }
  }

  // Gespeicherte Kennung lesen: { id, linked } oder null. linked = der Server hat sie mit einem Konto verbunden.
  function parseId(raw) {
    const s = String(raw == null ? '' : raw);
    const linked = s.slice(-2) === ':k';
    const id = linked ? s.slice(0, -2) : s;
    return ID_RE.test(id) ? { id, linked } : null;
  }

  // Was darf dieses Fenster jetzt? 'none' (nichts), 'anon' (Zählung ohne Kennung), 'id' (mit Kennung).
  function modeOf(stage, choice, gpc, storable) {
    if (gpc || !storable || (stage !== 'consent' && stage !== 'all') || choice === 'no') return 'none';
    if (choice === 'yes') return 'id';
    return stage === 'all' ? 'anon' : 'none';
  }

  const TEXT = {
    // msg/short: Stufe consent (vorher wird nichts gemeldet). msgAll/shortAll: Stufe all, dort wird
    // schon ohne Klick anonym gezählt; die Leiste sagt das und fragt nur nach dem Verbinden.
    de: { msg: 'Dürfen wir auswerten, wie du voicehook nutzt? Ohne Gesprächsinhalte.', more: 'Datenschutz',
          short: 'Dürfen wir deine Nutzung auswerten?', moreShort: 'Mehr',
          msgAll: 'Wir zählen Aufrufe anonym. Dürfen wir zusätzlich deinen Weg über die Seiten verbinden? Ohne Gesprächsinhalte.',
          shortAll: 'Wir zählen anonym. Weg verbinden?',
          yes: 'Einverstanden', no: 'Nein danke', close: 'Schließen', aria: 'Auswertung erlauben',
          gpc: 'Dein Browser sendet das Signal Global Privacy Control. Darum werten wir nichts aus.' },
    en: { msg: 'May we measure how you use voicehook? No conversation content.', more: 'Privacy',
          short: 'May we measure your usage?', moreShort: 'More',
          msgAll: 'We count visits anonymously. May we also link your path across the pages? No conversation content.',
          shortAll: 'We count anonymously. Link your path?',
          yes: 'OK', no: 'No thanks', close: 'Close', aria: 'Allow usage measurement',
          gpc: 'Your browser sends the Global Privacy Control signal. So we measure nothing.' },
  };

  const api = { GROUPS, EVENTS, STORE_KEY, ID_KEY, EVENT_URL, CONFIG_URL, CONSENT_DAYS, pageGroup, refHost, word,
                durBucket, cleanProps, build, choiceOf, parseId, modeOf, TEXT, install };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof window !== 'undefined' && window.document) install(window);

  // ----- Browser (W = window; in den Ablauf-Tests ein Fenster-Modell) -------------------------
  function install(W) {
    const D = W.document;
    let stage = '';          // Antwort des Servers: off | consent | all ('' = noch keine)
    let cfgState = '';       // '' | 'pending' | 'done'
    let inCall = false;
    let bar = null;
    let viewed = false;      // page_viewed dieser Seite ist raus
    let owed = false;        // "Einverstanden" kam vor der Antwort des Servers: consent_given steht aus
    let noStore = false;     // Wahl ließ sich nicht speichern: auf dieser Seite nichts senden, nicht mehr fragen
    let booted = false;      // der erste Lauf von sync() (Laden der Seite) ist durch

    const gpc = () => { try { return W.navigator.globalPrivacyControl === true; } catch (_) { return false; } };
    const embedded = () => {
      try { if (W.top !== W.self) return true; } catch (_) { return true; }
      try { return !!(D.body && D.body.classList.contains('embed')); } catch (_) { return false; }
    };
    const lang = () => {
      try { return String(W.VH_LANG || D.documentElement.lang || 'de').slice(0, 2) === 'en' ? 'en' : 'de'; } catch (_) { return 'de'; }
    };
    // localStorage oder null (fehlt, gesperrt, wirft): dann gibt es keine Wahl und kein Senden.
    const store = () => {
      try { const s = W.localStorage; return s && typeof s.getItem === 'function' ? s : null; } catch (_) { return null; }
    };
    const getItem = (k) => { try { const s = store(); return s ? s.getItem(k) : null; } catch (_) { return null; } };
    const delItem = (k) => { try { const s = store(); if (s) s.removeItem(k); } catch (_) {} };
    // Schreiben und zurücklesen: nur was wirklich steht, gilt.
    const setItem = (k, v) => {
      try { const s = store(); if (!s) return false; s.setItem(k, v); return s.getItem(k) === v; } catch (_) { return false; }
    };
    const readChoice = () => choiceOf(getItem(STORE_KEY), Date.now());
    const writeChoice = (c) => setItem(STORE_KEY, JSON.stringify({ c, t: new Date().toISOString().slice(0, 10) }));
    const writeId = (id, linked) => setItem(ID_KEY, id + (linked ? ':k' : ''));
    function newId() {
      try { const u = W.crypto.randomUUID(); if (ID_RE.test(u)) return u; } catch (_) {}
      const b = new Uint8Array(16);
      try { W.crypto.getRandomValues(b); } catch (_) { for (let i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256); }
      b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
      const h = Array.prototype.map.call(b, (x) => (x + 256).toString(16).slice(1)).join('');
      return h.slice(0, 8) + '-' + h.slice(8, 12) + '-' + h.slice(12, 16) + '-' + h.slice(16, 20) + '-' + h.slice(20);
    }
    // Immer frisch aus dem Speicher, nie aus einer gemerkten Variablen.
    const mode = () => (noStore ? 'none' : modeOf(stage, readChoice(), gpc(), !!store()));
    // Kennung, wie sie JETZT im Speicher steht (jedes Fenster nimmt dieselbe). Fehlt sie trotz
    // gültigem Ja (von Hand gelöscht), entsteht eine neue; danach gilt wieder, was gespeichert ist.
    function currentId() {
      let raw = getItem(ID_KEY);
      if (!parseId(raw)) { if (!writeId(newId(), false)) return ''; raw = getItem(ID_KEY); }
      return parseId(raw) ? raw : '';
    }

    // Antwort des Servers auf ein Ereignis mit Kennung: verbunden merken oder Kennung erneuern.
    function answer(j, sent) {
      try {
        if (!j || getItem(ID_KEY) !== sent || readChoice() !== 'yes') return;   // inzwischen geändert: nichts tun
        const cur = parseId(sent);
        if (j.renew === true) writeId(newId(), false);
        else if (j.linked === true && cur && !cur.linked) writeId(cur.id, true);
      } catch (_) {}
    }

    // Ein Ereignis, ein Versuch. Ohne Erlaubnis (mode none) passiert nichts.
    function send(name, props) {
      try {
        const m = mode();
        if (m === 'none') return;
        const payload = build(name, props, { pathname: W.location.pathname, search: W.location.search,
          referrer: D.referrer, hostname: W.location.hostname, lang: lang() });
        if (!payload) return;
        const headers = { 'Content-Type': 'application/json' };
        let sent = '';
        if (m === 'id') {
          sent = currentId();
          if (!sent) return;   // Kennung nicht speicherbar: nicht senden
          payload.id = sent;
          const w = getItem(WALLET_KEY); if (w) headers['X-Wallet-Token'] = w;
          const a = getItem(ANON_KEY); if (a && /^[A-Za-z0-9_-]{8,128}$/.test(a)) headers['X-Anon-Id'] = a;
        }
        const body = JSON.stringify(payload);
        if (typeof W.fetch === 'function') {
          // fetch mit keepalive statt sendBeacon: überlebt das Verlassen der Seite genauso, kann aber
          // die Kopfzeilen tragen und die Antwort lesen.
          const r = W.fetch(EVENT_URL, { method: 'POST', keepalive: true, cache: 'no-store', credentials: 'same-origin', headers, body });
          if (sent && r && typeof r.then === 'function') {
            r.then((x) => (x && x.status === 200 ? x.json() : null)).then((j) => answer(j, sent)).catch(() => {});
          } else if (r && typeof r.catch === 'function') r.catch(() => {});
        } else if (W.navigator && typeof W.navigator.sendBeacon === 'function') {
          W.navigator.sendBeacon(EVENT_URL, new W.Blob([body], { type: 'application/json' }));
        }
      } catch (_) {}
    }

    function pageViewed() {
      if (viewed || embedded() || mode() === 'none') return;
      viewed = true;
      send('page_viewed');
    }

    function askConfig() {
      if (cfgState) return;
      cfgState = 'pending';
      const done = () => { cfgState = 'done'; sync(); };
      try {
        // Nach einem Ja mit denselben Merkmalen wie die anderen Aufrufe der Seite, damit der Server
        // Ausnahmen erkennt (Konto, VH_FREE_EXEMPT_KEYS). Ohne Ja wird dafür nichts gelesen.
        const h = {};
        if (readChoice() === 'yes') {
          const w = getItem(WALLET_KEY); if (w) h['X-Wallet-Token'] = w;
          const a = getItem(ANON_KEY); if (a && /^[A-Za-z0-9_-]{8,128}$/.test(a)) h['X-Anon-Id'] = a;
        }
        W.fetch(CONFIG_URL, { cache: 'no-store', credentials: 'same-origin', headers: h })
          .then((r) => (r.ok ? r.json() : null))
          .then((j) => { stage = j && (j.stage === 'consent' || j.stage === 'all') ? j.stage : 'off'; done(); })
          .catch(() => { stage = 'off'; done(); });
      } catch (_) { stage = 'off'; done(); }
    }

    // EIN Ort, der den Soll-Zustand aus dem frisch gelesenen Speicher herstellt. Läuft beim Laden,
    // nach der Antwort des Servers, nach jeder Wahl und bei storage/pageshow/sichtbar.
    function sync() {
      const first = !booted; booted = true;
      try {
        if (gpc()) {   // zählt als Nein; ein früheres Ja gilt nicht weiter
          const raw = getItem(STORE_KEY);
          if (raw !== null) { if (readChoice() !== 'no') delItem(STORE_KEY); delItem(ID_KEY); }
          owed = false;
          if (bar && !bar.vhForced) hideBar();
          return;
        }
        if (!store()) return;                   // Wahl wäre nicht speicherbar: nicht fragen, nichts senden
        const c = readChoice();
        if (c === 'yes') {
          if (bar && !bar.vhForced) hideBar();
          if (!cfgState) { askConfig(); return; }
          if (cfgState !== 'done') return;
          if (owed) { owed = false; send('consent_given'); }
          pageViewed();
          return;
        }
        owed = false;
        // Beim Laden: abgelaufenes Ja, Nein oder unlesbare Wahl heißt keine Kennung (ein frischer
        // Besucher ohne Eintrag wird dafür gar nicht erst angefasst). NUR beim Laden: später löscht
        // allein das Fenster, in dem "Nein danke" geklickt wird. Sonst könnte ein Fenster, das von
        // einem fremden Ja erst die Kennung und dann die Wahl sieht, die neue Kennung wegräumen.
        if (first && getItem(STORE_KEY) !== null) delItem(ID_KEY);
        if (c === 'no' || noStore) { if (bar && !bar.vhForced) hideBar(); return; }
        if (!cfgState) { askConfig(); return; }
        if (cfgState !== 'done' || stage === 'off') return;
        showBar(false);
        pageViewed();                           // Stufe all: Zählung ohne Kennung
      } catch (_) {}
    }

    // ----- Leiste ----------------------------------------------------------------------------
    const EDGE = 'var(--vh-btn-border-hov,var(--line,rgba(128,128,128,.55)))';
    const CSS = '#vh-besuch{position:fixed;z-index:2147483000;left:16px;bottom:calc(16px + env(safe-area-inset-bottom,0px));'
      + 'width:min(336px,calc(100vw - 32px));box-sizing:border-box;padding:12px 14px;border-radius:12px;'
      + 'font:12px/1.45 var(--vh-mono,var(--mono,ui-monospace,Menlo,monospace));'
      + 'color:var(--vh-fg-0,var(--fg-0,#f4f4f7));background:var(--vh-bg-0,var(--bg-0,#000));'
      + 'border:1px solid ' + EDGE + ';border-color:color-mix(in srgb,currentColor 38%,transparent);box-shadow:0 6px 24px rgba(0,0,0,.35)}'
      + '#vh-besuch p{margin:0 0 10px;padding:0;font:inherit;color:inherit}'
      + '#vh-besuch a{color:inherit;text-decoration:underline;white-space:nowrap}'
      + '#vh-besuch .vh-besuch-row{display:flex;gap:8px}'
      + '#vh-besuch button{flex:1 1 0;min-height:36px;padding:6px 10px;border-radius:999px;cursor:pointer;font:inherit;'
      + 'color:inherit;background:transparent;border:1px solid ' + EDGE + ';border-color:color-mix(in srgb,currentColor 60%,transparent)}'
      + '#vh-besuch button:hover,#vh-besuch button:focus-visible{border-color:currentColor}'
      + '#vh-besuch button:focus-visible,#vh-besuch a:focus-visible{outline:2px solid currentColor;outline-offset:2px}'
      + '#vh-besuch .vh-besuch-s{display:none}'
      // kompakt: eine Zeile Text, darunter die zwei Knöpfe
      + '#vh-besuch.vh-besuch-c,#vh-besuch.vh-besuch-n{padding:8px 10px;font-size:11px}'
      + '#vh-besuch.vh-besuch-c{left:8px;width:min(300px,calc(100vw - 16px))}'
      + '#vh-besuch.vh-besuch-c p,#vh-besuch.vh-besuch-n p{margin-bottom:6px}'
      + '#vh-besuch.vh-besuch-c button,#vh-besuch.vh-besuch-n button{min-height:30px;padding:4px 8px}'
      + '#vh-besuch.vh-besuch-c .vh-besuch-l,#vh-besuch.vh-besuch-n .vh-besuch-l{display:none}'
      + '#vh-besuch.vh-besuch-c .vh-besuch-s,#vh-besuch.vh-besuch-n .vh-besuch-s{display:inline}'
      // schmal: Spalte am Rand
      + '#vh-besuch.vh-besuch-n{width:132px;left:8px}'
      + '#vh-besuch.vh-besuch-n .vh-besuch-row{flex-direction:column;gap:6px}'
      + '#vh-besuch.vh-besuch-r{left:auto;right:16px}#vh-besuch.vh-besuch-c.vh-besuch-r,#vh-besuch.vh-besuch-n.vh-besuch-r{right:8px}'
      + '#vh-besuch.vh-besuch-t{bottom:auto;top:calc(12px + env(safe-area-inset-top,0px))}'
      + '@media (max-width:480px){#vh-besuch{left:12px;width:calc(100vw - 24px);padding:10px 12px}'
      + '#vh-besuch p{margin-bottom:8px}#vh-besuch button{min-height:34px}}';
    const SEL = 'button,a[href],input,select,textarea,label,summary,[role="button"],[role="tab"],[onclick]';
    const shown = (e) => {
      try { if (typeof e.checkVisibility === 'function') return e.checkVisibility({ opacityProperty: true, visibilityProperty: true }); } catch (_) {}
      const cs = W.getComputedStyle(e);
      return cs.visibility !== 'hidden' && cs.display !== 'none';
    };
    const inView = (r) => r.width >= 2 && r.height >= 2 && r.bottom > 0 && r.right > 0 && r.top < W.innerHeight && r.left < W.innerWidth;

    // Was die Leiste nicht verdecken soll: Bedienelemente (nie) und sichtbarer Text (möglichst nicht).
    function obstacles() {
      const controls = [], texts = [];
      const els = D.querySelectorAll(SEL);
      for (let i = 0; i < els.length; i++) {
        const e = els[i];
        if (bar.contains(e)) continue;
        const r = e.getBoundingClientRect();
        if (!inView(r) || !shown(e) || W.getComputedStyle(e).pointerEvents === 'none') continue;
        controls.push(r);
      }
      // Auf Seiten, die sich scrollen lassen (Texte, Anleitungen), läuft Text ohnehin unter der Leiste
      // durch: dort zählt er nicht als Hindernis, die Leiste bleibt unten.
      let scrolls = false;
      try { scrolls = D.documentElement.scrollHeight > W.innerHeight + 40; } catch (_) {}
      if (scrolls) return { controls, texts };
      try {
        const walker = D.createTreeWalker(D.body, 4);   // NodeFilter.SHOW_TEXT
        const range = D.createRange();
        let n, seen = 0;
        while ((n = walker.nextNode()) && seen < 6000) {
          seen++;
          const p = n.parentElement;
          if (!p || !/\S/.test(n.nodeValue || '') || bar.contains(p) || /^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|OPTION)$/.test(p.tagName)) continue;
          range.selectNodeContents(n);
          const r = range.getBoundingClientRect();
          if (inView(r) && shown(p)) texts.push(r);
        }
      } catch (_) {}
      return { controls, texts };
    }
    // Was die Leiste an ihrem jetzigen Platz verdeckt: [Bedienelemente, Texte, oberste Kante davon].
    function cover(ob) {
      const b = bar.getBoundingClientRect();
      const hit = (list) => { let n = 0, top = null;
        for (let i = 0; i < list.length; i++) { const r = list[i];
          if (r.right <= b.left || r.left >= b.right || r.bottom <= b.top || r.top >= b.bottom) continue;
          n++; if (top === null || r.top < top) top = r.top; }
        return [n, top]; };
      const c = hit(ob.controls), t = hit(ob.texts);
      const fits = b.top >= 0 && b.left >= 0 && b.bottom <= W.innerHeight && b.right <= W.innerWidth;
      return { c: c[0] + (fits ? 0 : 1000), t: t[0], top: c[1] === null ? t[1] : (t[1] === null ? c[1] : Math.min(c[1], t[1])) };
    }

    // Die Leiste sucht sich einen Platz: unten links, sonst darüber (über dem, was im Weg ist),
    // sonst unten rechts, sonst oben; erst in der normalen, dann in der kompakten (eine Zeile Text),
    // zuletzt in der schmalen Form. Auf kleinen Fenstern zuerst kompakt. Der erste Platz ohne
    // verdecktes Bedienelement und ohne verdeckten Text gewinnt. Gibt es keinen, gewinnt der Platz
    // ohne verdecktes Bedienelement mit dem wenigsten verdeckten Text.
    // Offener Dialog (z. B. Aufladen im Call-Fenster): die Leiste weicht, bis er zu ist. Billig,
    // darum auch nach Klicks; die Platzsuche selbst läuft dort nicht.
    function dialogOpen() {
      if (!bar) return false;
      let open = false;
      try {
        const dlgs = D.querySelectorAll('[aria-modal="true"]:not([hidden])');
        for (let i = 0; i < dlgs.length && !open; i++) {
          const r = dlgs[i].getBoundingClientRect();   // Sheets außerhalb des Fensters zählen nicht
          open = r.width > 1 && r.height > 1 && r.top < W.innerHeight && r.bottom > 0 && r.left < W.innerWidth && r.right > 0
            && W.getComputedStyle(dlgs[i]).visibility !== 'hidden';
        }
        bar.style.display = open ? 'none' : '';
      } catch (_) {}
      return open;
    }
    const placed = {};   // Fenstergröße -> gefundener Platz: je Größe wird nur einmal gesucht
    function place(fresh) {
      if (!bar) return;
      try {
        if (dialogOpen()) return;
        const size = W.innerWidth + 'x' + W.innerHeight;
        if (fresh !== true && placed[size]) { bar.className = placed[size].cls; bar.style.bottom = placed[size].bottom; return; }
        const ob = obstacles();
        const small = W.innerWidth <= 480 || W.innerHeight <= 480;
        const forms = small ? ['vh-besuch-c', '', 'vh-besuch-n'] : ['', 'vh-besuch-c', 'vh-besuch-n'];
        let best = null;
        const tryAt = (cls, bottom) => {
          bar.className = cls; bar.style.bottom = bottom;
          const k = cover(ob);
          if (!best || k.c < best.k.c || (k.c === best.k.c && k.t < best.k.t)) best = { cls, bottom, k };
          return k;
        };
        search:
        for (let f = 0; f < forms.length; f++) {
          const sides = ['', ' vh-besuch-r'];
          for (let s = 0; s < sides.length; s++) {
            const cls = (forms[f] + sides[s]).trim();
            let k = tryAt(cls, '');
            for (let n = 0; n < 14 && (k.c || k.t) && k.top !== null; n++) {   // darüber rücken
              const bottom = W.innerHeight - k.top + 6;
              if (bottom + bar.getBoundingClientRect().height > W.innerHeight - 6) break;
              k = tryAt(cls, bottom + 'px');
            }
            if (!k.c && !k.t) break search;
            k = tryAt((cls + ' vh-besuch-t').trim(), '');
            if (!k.c && !k.t) break search;
          }
        }
        if (best) { bar.className = best.cls; bar.style.bottom = best.bottom; placed[size] = { cls: best.cls, bottom: best.bottom }; }
      } catch (_) {}
    }
    let resizeT = 0;
    function onResize() {   // gebremst: erst wenn die Größe 150 ms steht
      try { if (resizeT && W.clearTimeout) W.clearTimeout(resizeT); } catch (_) {}
      resizeT = W.setTimeout(() => { resizeT = 0; place(); }, 150);
    }

    function hideBar() {
      if (!bar) return;
      try { bar.remove(); } catch (_) {}
      bar = null;
    }

    // forced = über "Auswahl ändern" geöffnet. Unter GPC nur der Hinweis mit "Schließen": dort
    // lässt sich kein Ja speichern (es würde später ohne Frage gelten).
    function showBar(forced) {
      if (bar || (!forced && (inCall || embedded()))) return;
      try {
        const t = TEXT[lang()];
        const note = gpc();
        if (!D.getElementById('vh-besuch-css')) {
          const st = D.createElement('style'); st.id = 'vh-besuch-css'; st.textContent = CSS;
          (D.head || D.documentElement).appendChild(st);
        }
        const el = D.createElement('div');
        el.id = 'vh-besuch'; el.setAttribute('role', 'region'); el.setAttribute('aria-label', t.aria);
        el.setAttribute('aria-live', 'polite');   // Screenreader sagen die Frage an, ohne zu unterbrechen
        el.vhForced = !!forced;
        const href = lang() === 'en' ? '/privacy#besuch' : '/datenschutz#besuch';
        const p = D.createElement('p');
        const part = (cls, text, more) => {
          const s = D.createElement('span'); s.className = cls;
          s.appendChild(D.createTextNode(text + ' '));
          const a = D.createElement('a'); a.href = href; a.textContent = more;
          s.appendChild(a); p.appendChild(s);
        };
        const all = stage === 'all';
        part('vh-besuch-l', note ? t.gpc : (all ? t.msgAll : t.msg), t.more);              // voller Satz
        part('vh-besuch-s', note ? t.gpc : (all ? t.shortAll : t.short), t.moreShort);     // kompakte Form: eine Zeile
        const row = D.createElement('div'); row.className = 'vh-besuch-row';
        const mk = (label, fn) => {
          const b = D.createElement('button'); b.type = 'button'; b.textContent = label;
          b.addEventListener('click', () => { hideBar(); try { fn(); } catch (_) {} });
          row.appendChild(b);
        };
        if (note) mk(t.close, () => {});
        else { mk(t.no, decline); mk(t.yes, accept); }
        // vorn im Dokument: mit der Tabulatortaste als Erstes erreichbar, ohne den Fokus zu nehmen.
        // Erst die leere Region einhängen, dann füllen: so gilt der Inhalt als Änderung (aria-live).
        D.body.insertBefore(el, D.body.firstChild);
        el.appendChild(p); el.appendChild(row);
        bar = el;
        place(true);
        W.setTimeout(() => place(true), 400); W.setTimeout(() => place(true), 1500);   // Seite baut sich noch auf
      } catch (_) {}
    }

    function accept() {
      if (gpc()) return;
      // Erst die Kennung, dann die Wahl: ein anderes Fenster, das das Ja sieht, findet sie schon vor.
      if (!writeId(newId(), false) || !writeChoice('yes')) { delItem(ID_KEY); noStore = true; return; }
      if (cfgState === 'done') send('consent_given'); else owed = true;
      sync();
    }

    function decline() {
      if (!writeChoice('no')) noStore = true;
      delItem(ID_KEY);
      sync();
    }

    // ----- Knöpfe (cta_clicked): feste Namen, nie Text oder Ziel des Knopfs -------------------
    const CTA = [
      ['#btn-vh-call:not(.on)', 'start_call'],
      ['#btn-vh-delta', 'start_delta'],
      ['a[href^="/login"]', 'login'],
      ['a[href^="/aufladen"]', 'topup'],
      ['.vh-act-copy,#vh-copy-snippet', 'copy_agent_guide'],
      ['#try-free', 'try_first'],
    ];
    function onClick(e) {
      try {
        const t = e.target;
        if (!t || !t.closest || (bar && bar.contains(t))) return;
        for (let i = 0; i < CTA.length; i++) {
          if (t.closest(CTA[i][0])) { send('cta_clicked', { name: CTA[i][1] }); return; }
        }
      } catch (_) {}
    }

    // ----- Schnittstelle für die Seiten ------------------------------------------------------
    W.vhBesuch = {
      // Ereignis melden. Ob und wie es rausgeht, entscheidet allein der Speicher in diesem Moment.
      track(name, props) {
        try {
          if (name === 'room_joined') { inCall = true; if (bar && !bar.vhForced) hideBar(); }
          if (name === 'call_left') { inCall = false; W.setTimeout(sync, 800); }   // Leiste nach dem Call wieder
          send(name, props);
        } catch (_) {}
      },
      open() { try { hideBar(); showBar(true); } catch (_) {} },   // "Auswahl ändern"
      state() { return { choice: readChoice(), stage, mode: mode(), gpc: gpc() }; },
      durBucket,
    };

    function boot() {
      try {
        D.addEventListener('click', (e) => {
          const o = e.target && e.target.closest ? e.target.closest('[data-besuch-open]') : null;
          if (o) { e.preventDefault(); W.vhBesuch.open(); }
        });
        D.addEventListener('click', onClick, true);
        D.addEventListener('click', () => { if (bar) W.setTimeout(dialogOpen, 80); });
        W.addEventListener('resize', onResize);
        // Wahl in einem anderen Fenster geändert (oder Speicher geleert): sofort nachziehen.
        W.addEventListener('storage', (e) => { if (!e || e.key == null || e.key === STORE_KEY || e.key === ID_KEY) sync(); });
        W.addEventListener('pageshow', sync);
        D.addEventListener('visibilitychange', () => { if (D.visibilityState !== 'hidden') sync(); });
        sync();
      } catch (_) {}
    }
    if (D.readyState === 'loading') D.addEventListener('DOMContentLoaded', boot);
    else boot();
    return W.vhBesuch;
  }
})();
