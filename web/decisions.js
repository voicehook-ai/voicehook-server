/* Decision Board im Browser (Produktentscheidung 10.10.2026, Worker: apps/agent/decisions.py).
   Stand kommt vom Worker auf Topic delta.decisions ({op: reset|upsert|delete}), Klicks gehen
   als delta.decide {id, verdict, option?} an ihn (der Erste zählt, entscheidet der Worker).
   Fragen, Optionen und Namen sind fremde Inhalte: nur textContent, nie innerHTML, nie Log.
   Panel #vh-opp-dec und Knopf #btn-vh-dec steuert voice.html (vhOppRender/vhOppSet); hier
   nur Inhalt, Zähler und Klicks. Gerendert wird nur bei Änderung (Klicks gehen nicht im
   Sekunden-Takt des Panels verloren), der Änderungs-Countdown aktualisiert nur seinen Text. */
(function () {
  'use strict';
  var D = window.VH_I18N;
  if (D) {
    Object.assign(D.de, {
      'dec.btn': 'Entscheidungen ein/aus', 'dec.btnNone': 'Entscheidungen: keine offenen', 'dec.none': 'keine offenen Entscheidungen', 'dec.title': 'Entscheidungen',
      'dec.open': 'offen', 'dec.history': 'Verlauf', 'dec.empty': 'noch keine Entscheidungen',
      'dec.auto': 'automatisch erkannt', 'dec.autoTip': 'Vom Server aus einer Meldung des Agenten erkannt; nur ein Mensch beantwortet sie',
      'dec.rec': 'Empfehlung', 'dec.opt': 'Option {l}: {t}', 'dec.yes': 'Ja', 'dec.no': 'Nein',
      'dec.res.yes': 'ja', 'dec.res.no': 'nein', 'dec.res.option': 'Option {l}: {t}',
      'dec.res.other': 'eigene Antwort: „{t}“', 'dec.res.void': 'gegenstandslos (Anleger hat den Call verlassen)',
      'dec.stale': 'veraltet', 'dec.staleTip': 'Der Agent, der gefragt hat, ist nicht mehr im Call', 'dec.dismiss': 'Ausblenden (nur in diesem Browser)',
      'dec.answered': 'Beantwortet ({n})', 'dec.own': 'eigene Antwort …',
      'dec.undo': 'sendet in {n} s', 'dec.cancel': 'Abbrechen', 'dec.edit': 'Antwort ändern', 'dec.sent': 'gesendet', 'dec.newBelow': '{n} neue unten',
      'dec.undoTip': 'Noch einmal klicken bricht ab', 'dec.ownAria': 'Eigene Antwort zu #{n} (Enter sendet, Esc leert)',
      'dec.meta': '{by} · {t}', 'dec.change': 'noch {n} s änderbar', 'dec.mine': 'deine Wahl', 'dec.you': 'Du',
      'dec.deliv.ok': 'beim Helfer angekommen', 'dec.deliv.pending': 'noch nicht beim Helfer angekommen',
      'dec.via.click': 'per Klick', 'dec.via.voice': 'per Stimme über Delta',
      'dec.via.helper': 'von Helfer {n}', 'dec.via.agent': 'von Agent {n}',
      'dec.q': 'Nummer {n} von {a}: {q}',
      'dec.more': 'Details zu #{n}', 'dec.faq': 'Rückfragen',
      'dec.ver.ok': 'Stand {c} · aktuell', 'dec.ver.reload': 'Stand {c} · Update verfügbar: Seite neu laden',
      'dec.ver.cli': 'Stand {c} · Update verfügbar: {who} CLI {v} → {l}',
      'dec.fin': 'Arbeit abgeschlossen', 'dec.seen': 'Gesehen', 'dec.live': 'live', 'dec.ev': 'Belege',
      'dec.ask': 'Rückfrage', 'dec.reply': 'Antwort …', 'dec.replyAria': 'Antwort auf die Rückfrage zu #{n} (Enter sendet mit Gesehen)',
      'dec.seenAria': '#{n} als gesehen abhaken', 'dec.finQ': 'Nummer {n}, Arbeit abgeschlossen von {a}: {q}',
      'dec.res.seen': 'gesehen', 'dec.res.seenReply': 'gesehen, Antwort: „{t}“', 'dec.evOpen': '{l} (öffnet in neuem Tab)',
      'dec.gfx': 'Grafik zu #{n}', 'dec.gfxOpen': 'Grafik zu #{n} groß zeigen',
      'dec.kbd': '↑↓ Karten · ←→ Option · Enter entscheiden · Tippen = eigene Antwort', 'dec.kbdX': 'Hinweis ausblenden'
    });
    Object.assign(D.en, {
      'dec.btn': 'Show/hide decisions', 'dec.btnNone': 'Decisions: none open', 'dec.none': 'no open decisions', 'dec.title': 'Decisions',
      'dec.open': 'open', 'dec.history': 'history', 'dec.empty': 'no decisions yet',
      'dec.auto': 'detected automatically', 'dec.autoTip': 'Detected by the server in a message of the agent; only a human answers it',
      'dec.rec': 'recommended', 'dec.opt': 'Option {l}: {t}', 'dec.yes': 'Yes', 'dec.no': 'No',
      'dec.res.yes': 'yes', 'dec.res.no': 'no', 'dec.res.option': 'option {l}: {t}',
      'dec.res.other': 'own answer: “{t}”', 'dec.res.void': 'obsolete (the agent who asked left the call)',
      'dec.stale': 'outdated', 'dec.staleTip': 'The agent who asked is no longer in the call', 'dec.dismiss': 'Hide (this browser only)',
      'dec.answered': 'Answered ({n})', 'dec.own': 'own answer …',
      'dec.undo': 'sending in {n} s', 'dec.cancel': 'Cancel', 'dec.edit': 'Change answer', 'dec.sent': 'sent', 'dec.newBelow': '{n} new below',
      'dec.undoTip': 'Click again to cancel', 'dec.ownAria': 'Own answer for #{n} (Enter sends, Esc clears)',
      'dec.meta': '{by} · {t}', 'dec.change': '{n} s left to change', 'dec.mine': 'your choice', 'dec.you': 'You',
      'dec.deliv.ok': 'delivered to the helper', 'dec.deliv.pending': 'not delivered to the helper yet',
      'dec.via.click': 'by click', 'dec.via.voice': 'by voice via Delta',
      'dec.via.helper': 'from helper {n}', 'dec.via.agent': 'from agent {n}',
      'dec.q': 'Number {n} from {a}: {q}',
      'dec.more': 'Details for #{n}', 'dec.faq': 'Follow-up questions',
      'dec.ver.ok': 'Version {c} · up to date', 'dec.ver.reload': 'Version {c} · update available: reload the page',
      'dec.ver.cli': 'Version {c} · update available: {who} CLI {v} → {l}',
      'dec.fin': 'Work completed', 'dec.seen': 'Seen', 'dec.live': 'live', 'dec.ev': 'Evidence',
      'dec.ask': 'Follow-up question', 'dec.reply': 'Reply …', 'dec.replyAria': 'Reply to the follow-up question of #{n} (Enter sends with Seen)',
      'dec.seenAria': 'Mark #{n} as seen', 'dec.finQ': 'Number {n}, work completed by {a}: {q}',
      'dec.res.seen': 'seen', 'dec.res.seenReply': 'seen, reply: “{t}”', 'dec.evOpen': '{l} (opens in a new tab)',
      'dec.gfx': 'Graphic for #{n}', 'dec.gfxOpen': 'Show graphic for #{n} large',
      'dec.kbd': '↑↓ cards · ←→ option · Enter decides · Type = own answer', 'dec.kbdX': 'Hide hint'
    });
  }
  var T = function (k, v) { return window.vhT ? window.vhT(k, v) : k; };
  var LETTERS = 'ABC';
  var SVG_NS = 'http://www.w3.org/2000/svg';
  var UP = ['M7 10v12', 'M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z'];
  var CHECK = ['M20 6 9 17l-5-5'];
  var DOWN = ['M17 14V2', 'M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z'];

  var items = new Map();     // id -> item (vom Worker) + _until (ms, Ende des Änderungsfensters)
  var pending = {};          // id -> ms (Klick gesendet, Antwort steht aus)
  var drafts = {};   // Entwürfe der eigenen Antwort je Frage (Textfeld an der Karte)
  // Sende-Countdown (Produktentscheidung 19.10.: "läuft auf null und schickt trotzdem ab"; "muss sofort abbrechen, wenn ich da
  // wieder draufklick"): ein Klick merkt die Antwort UNDO_MS lang vor, erst dann geht sie raus. Derselbe Knopf noch
  // einmal = abbrechen (nichts geht raus), eine andere Wahl oder Text = ersetzt und startet neu, "Abbrechen" ebenso.
  // "Antwort ändern" an einer beantworteten Frage (auch später): neue Wahl mit demselben Countdown, geht als
  // geänderte Antwort (change: true) an die fragende Session.
  var UNDO_MS = 5000, undo = {}, edit = {};
  // Aufgeklappte Details je Frage (Produktentscheidung 21.10.): übersteht Neuzeichnen und Updates
  var expanded = {};
  var CHEV = ['m6 9 6 6 6-6'];
  var version = 0, drawn = -1, drawnLang = null, drawnSig = null, drawnKeys = null, timer = null;
  var refocus = false;   // draw() setzt den Fokus zurück: kein Anhalten des Countdowns (ownField)

  function ctx() { return window.vhDecCtx || null; }
  function me() { var c = ctx(); return c && c.me ? c.me() : null; }
  function lang() { return window.VH_LANG || document.documentElement.lang || 'de'; }
  // http(s)-Links in Frage, Details, Kurzbericht klickbar (linkify.js, neuer Tab; Knöpfe und Felder bleiben Text)
  function lk(box) { try { if (window.vhLinkifyNode) window.vhLinkifyNode(box); } catch (_) {} return box; }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function icon(paths) {
    var s = document.createElementNS(SVG_NS, 'svg');
    s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('fill', 'none'); s.setAttribute('stroke', 'currentColor');
    s.setAttribute('stroke-width', '1.8'); s.setAttribute('stroke-linecap', 'round'); s.setAttribute('stroke-linejoin', 'round');
    s.setAttribute('aria-hidden', 'true'); s.setAttribute('focusable', 'false');
    paths.forEach(function (d) { var p = document.createElementNS(SVG_NS, 'path'); p.setAttribute('d', d); s.appendChild(p); });
    return s;
  }
  // Versions-Hinweis (Produktentscheidung 18.10., apps/agent/version.py): Stand des Servers aus
  // GET /api/version; "Update verfügbar", wenn seit dem Laden neu deployt wurde (Seite neu
  // laden) oder ein Agent im Raum eine CLI unter cli_latest hat (Attribut vh.cli).
  var ver = { first: null, cur: null };
  function verFetch() {
    try {
      fetch('/api/version', { cache: 'no-store' }).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) {
        if (!d || typeof d.server_commit !== 'string' || d.server_commit === 'unknown') return;
        if (!ver.first) ver.first = d.server_commit;
        ver.cur = d; verLine();
      }).catch(function () {});
    } catch (_) {}
  }
  function verNum(v) {
    var m = /^\s*v?(\d+)\.(\d+)(?:\.(\d+))?/.exec(v || '');
    return m ? [Number(m[1]), Number(m[2]), Number(m[3] || 0)] : null;
  }
  function verLess(a, b) {
    for (var i = 0; i < 3; i++) { if (a[i] !== b[i]) return a[i] < b[i]; }
    return false;
  }
  function verText() {
    var d = ver.cur;
    if (!d) return null;
    var c = String(d.server_commit).slice(0, 7);
    if (ver.first && d.server_commit !== ver.first) return T('dec.ver.reload', { c: c });
    var latest = verNum(d.cli_latest), c2 = ctx(), room = c2 && c2.room ? c2.room() : null;
    if (latest && room && room.remoteParticipants) {
      var hit = null;
      room.remoteParticipants.forEach(function (p) {
        var a = (p && p.attributes) || {}, v = verNum(a['vh.cli']);
        if (!hit && a['vh.role'] === 'agent' && v && verLess(v, latest)) {
          var lbl = c2.agentLabelLive ? c2.agentLabelLive(p.identity) : null;
          hit = { who: lbl || a['vh.name'] || p.name || 'Agent', v: a['vh.cli'] };
        }
      });
      if (hit) return T('dec.ver.cli', { c: c, who: hit.who, v: hit.v, l: d.cli_latest });
    }
    return T('dec.ver.ok', { c: c });
  }
  function verLine() {   // nur Text der vorhandenen Zeile, kein Neuzeichnen des Boards
    var t = verText();
    document.querySelectorAll('#vh-opp-dec .vh-dec-ver, .vh-kb-dech .vh-dec-ver').forEach(function (e) {
      e.hidden = !t; if (t && e.textContent !== t) e.textContent = t;
    });
  }
  function verEl() { var e = el('div', 'vh-dec-ver', verText() || ''); e.hidden = !verText(); return e; }
  verFetch();
  setInterval(verFetch, 5 * 60 * 1000);
  window.vhDecVerRefresh = verFetch;   // sofort neu abfragen (Tests, Diagnose)

  // Veraltete Karten (Server: orphan = Anleger weg, kein Nachfolger): per X nur in diesem Browser ausblenden
  // (Produktentscheidung 26.10.), je Raum in localStorage; der Server behält die Karte. Gilt nur, solange sie offen ist.
  var dismissed = null, dismissedRoom = '';
  function roomName() { try { var c = ctx(), r = c && c.room ? c.room() : null; return r && r.name ? String(r.name) : ''; } catch (_) { return ''; } }
  function dismissKey(room) { return 'vh-dec-dismissed-v1:' + room; }
  function dismissedSet() {
    var room = roomName();
    if (dismissed && dismissedRoom === room) return dismissed;
    dismissed = {}; dismissedRoom = room;
    try { var a = JSON.parse(localStorage.getItem(dismissKey(room)) || '[]'); if (Array.isArray(a)) a.slice(-200).forEach(function (id) { dismissed[String(id)] = true; }); } catch (_) {}
    return dismissed;
  }
  function dismiss(id) {
    var d = dismissedSet(); d[id] = true;
    try { localStorage.setItem(dismissKey(dismissedRoom), JSON.stringify(Object.keys(d).slice(-200))); } catch (_) {}
    bump();
  }
  function hid(it) { return it.orphan === true && it.state === 'open' && !!dismissedSet()[it.id]; }
  function openCount() { var n = 0; items.forEach(function (it) { if (it.state === 'open' && !hid(it)) n++; }); return n; }
  // Abschlussmeldungen (card_type done, Produktentscheidung 23.10.): zählen nie als offen, halten das Panel aber sichtbar
  function unseenCount() { var n = 0; items.forEach(function (it) { if (it.state === 'unseen' && !hid(it)) n++; }); return n; }
  function isFin(it) { return it.card_type === 'done'; }
  function hhmm(sec) {
    try { return new Date(sec * 1000).toLocaleTimeString(lang() === 'en' ? 'en-GB' : 'de-DE', { hour: '2-digit', minute: '2-digit' }); }
    catch (_) { return ''; }
  }
  function result(it) {
    var o = it.options || [];
    if (it.verdict === 'option' && it.option != null && o[it.option] != null) return T('dec.res.option', { l: LETTERS[it.option], t: o[it.option] });
    if (it.verdict === 'other') return T('dec.res.other', { t: String(it.text || '') });
    if (it.verdict === 'void') return T('dec.res.void');
    if (it.verdict === 'seen') return it.text ? T('dec.res.seenReply', { t: String(it.text) }) : T('dec.res.seen');
    return T(it.verdict === 'yes' ? 'dec.res.yes' : 'dec.res.no');
  }
  // Label wie auf dem Chip, solange der Agent im Call ist (gleiche Quelle), sonst das des Workers
  function agentOf(it) {
    if (it.sender) return T('opp.helper', { n: window.vhHelperName ? window.vhHelperName(it.sender) : it.sender });   // Frage einer Helfer-Session (Relay)
    var c = ctx(), nm = null;
    try { nm = c && c.agentLabelLive ? c.agentLabelLive(it.op) : null; } catch (_) {}
    return nm || it.agent || 'Agent';
  }

  function send(obj) {
    var c = ctx(); if (!c) return false;
    var room = c.room && c.room(), w = c.worker && c.worker();
    if (!room || !w || room.state !== 'connected') return false;
    try {
      room.localParticipant.publishData(new TextEncoder().encode(JSON.stringify(obj)),
        { reliable: true, topic: 'delta.decide', destinationIdentities: [w] });
      return true;
    } catch (_) { return false; }
  }
  // rev: Stand der Karte, den der Browser gerendert hat (Sicherheitsreview 19.11.); der Worker verwirft
  // den Klick, wenn sich Frage/Optionen inzwischen geändert haben, und schickt den echten Stand
  function vote(id, verdict, option, text, change, rev) {
    var obj = { id: id, verdict: verdict };
    if (typeof rev === 'number') obj.rev = rev;
    if (verdict === 'option') obj.option = option;
    if (verdict === 'other' || (verdict === 'seen' && text)) obj.text = text;
    if (change) obj.change = true;
    if (!send(obj)) return;
    pending[id] = Date.now();
    bump();
    setTimeout(function () { if (pending[id] && Date.now() - pending[id] >= 4000) { delete pending[id]; bump(); } }, 4100);
  }

  function stage(it, verdict, option, text) {
    var u = undo[it.id], o = option == null ? null : option, t = text || '';
    if (u && u.verdict === verdict && u.option === o && u.text === t) { unstage(it.id); return; }   // noch einmal = abbrechen
    if (u) clearTimeout(u.t);
    var nu = { verdict: verdict, option: o, text: t, until: Date.now() + UNDO_MS, change: it.state === 'decided', rev: it.rev };
    nu.t = setTimeout(function () { fire(it.id); }, UNDO_MS);
    undo[it.id] = nu; armTimer(); bump();
  }
  function unstage(id) { var u = undo[id]; if (u) clearTimeout(u.t); delete undo[id]; bump(); }
  function fire(id) {
    var u = undo[id]; if (!u) return;
    delete undo[id]; delete edit[id];
    vote(id, u.verdict, u.option, u.text, u.change, u.rev);
    bump();
  }
  // angezeigte Wahl: die vorgemerkte (pend), sonst die gesendete
  function choice(it) {
    var u = undo[it.id];
    if (u) return { verdict: u.verdict, option: u.option, text: u.text, pend: true };
    if (it.state === 'decided' && !edit[it.id]) return { verdict: it.verdict, option: it.option, text: it.text || '' };
    return null;
  }
  // Details (Produktentscheidung 21.10.2026: "Aufklapppfeil rechts neben dem Text ... ordentlich formatiert ... nur das, was relevant
  // für den Leser ist"): context und faq vom Worker (decisions.page_details, nur an Menschen). Fremder Text: nur
  // textContent. Erkannte Abschnitte (Was / Warum / Bei Ja / Bei Nein, englisch What / Why / If yes / If no) als Marke,
  // Zeilen mit "- " als Stichpunkte, langer Fließtext in kurze Absätze, FAQ als Frage/Antwort-Liste.
  var LBL = /(^|[\s.;!?])(bei\s+ja|bei\s+nein|wenn\s+ja|wenn\s+nein|was|warum|wieso|ja|nein|if\s+yes|if\s+no|on\s+yes|on\s+no|what|why|yes|no)\s*(?::|->|\u2192)\s*/gi;
  var LBL_NAME = { 'bei ja': 'Bei Ja', 'wenn ja': 'Bei Ja', 'ja': 'Bei Ja', 'bei nein': 'Bei Nein', 'wenn nein': 'Bei Nein', 'nein': 'Bei Nein',
    'was': 'Was', 'warum': 'Warum', 'wieso': 'Warum', 'what': 'What', 'why': 'Why',
    'if yes': 'If yes', 'on yes': 'If yes', 'yes': 'If yes', 'if no': 'If no', 'on no': 'If no', 'no': 'If no' };
  function cleanCtx(v) {
    if (typeof v !== 'string') return '';
    return v.split(/\r?\n/).map(function (l) { return l.replace(/\s+/g, ' ').trim(); }).filter(Boolean).slice(0, 12).join('\n').slice(0, 1500);
  }
  function cleanFaq(v) {
    var out = [];
    if (!Array.isArray(v)) return out;
    v.forEach(function (f) {
      if (out.length >= 3 || !f || typeof f.q !== 'string' || typeof f.a !== 'string') return;
      var q = f.q.replace(/\s+/g, ' ').trim().slice(0, 200), a = f.a.replace(/\s+/g, ' ').trim().slice(0, 200);
      if (q && a) out.push({ q: q, a: a });
    });
    return out;
  }
  function hasDet(it) {
    if (isFin(it)) return it.state !== 'unseen' && !!(it.summary || (it.evidence && it.evidence.length));
    if (it.auto) return false;
    var c = it.context && it.context.replace(/\s+/g, ' ').trim();
    return !!(it.faq && it.faq.length) || (!!c && c !== it.q.replace(/\s+/g, ' ').trim());
  }
  // eine Zeile -> Abschnitte [{l: Marke|null, t}]
  function segments(line) {
    var out = [], last = 0, lbl = null, m;
    LBL.lastIndex = 0;
    while ((m = LBL.exec(line))) {
      var at = m.index + m[1].length, pre = line.slice(last, at).trim();
      if (pre || lbl) out.push({ l: lbl, t: pre });
      lbl = LBL_NAME[m[2].toLowerCase().replace(/\s+/g, ' ')] || m[2];
      last = LBL.lastIndex;
    }
    var rest = line.slice(last).trim();
    if (rest || lbl) out.push({ l: lbl, t: rest });
    return out;
  }
  // langer Fließtext: Absätze aus ganzen Sätzen, je höchstens etwa 220 Zeichen
  function paras(t) {
    if (t.length <= 240) return [t];
    var sent = t.match(/[^.!?]+(?:[.!?]+|$)\s*/g) || [t], out = [], cur = '';
    sent.forEach(function (x) {
      if (cur && (cur + x).length > 220) { out.push(cur.trim()); cur = ''; }
      cur += x;
    });
    if (cur.trim()) out.push(cur.trim());
    return out;
  }
  function details(it) {
    var d = el('div', 'vh-dec-det'); d.id = 'vh-dec-det-' + it.id;
    d.setAttribute('role', 'region'); d.setAttribute('aria-label', T('dec.more', { n: it.n }));
    if (isFin(it)) { finBody(d, it); d.hidden = !expanded[it.id]; return d; }
    var ul = null;
    (it.context || '').split('\n').forEach(function (line) {
      var b = /^(?:[-*\u2022]|\d{1,2}[.)])\s+(.+)$/.exec(line);
      if (b) {
        if (!ul) { ul = el('ul', 'vh-dec-ul'); d.appendChild(ul); }
        ul.appendChild(el('li', null, b[1]));
        return;
      }
      ul = null;
      segments(line).forEach(function (sg) {
        paras(sg.t || '').forEach(function (t, i) {
          var p = el('p', 'vh-dec-p');
          if (sg.l && i === 0) { p.appendChild(el('b', 'vh-dec-lbl', sg.l)); if (t) p.appendChild(document.createTextNode(' ')); }
          if (t) p.appendChild(document.createTextNode(t));
          if (p.firstChild) d.appendChild(p);
        });
      });
    });
    if (it.faq && it.faq.length) {
      d.appendChild(el('div', 'vh-dec-faqh', T('dec.faq')));
      var dl = el('dl', 'vh-dec-faq');
      it.faq.forEach(function (f) { dl.appendChild(el('dt', null, f.q)); dl.appendChild(el('dd', null, f.a)); });
      d.appendChild(dl);
    }
    d.hidden = !expanded[it.id];
    return d;
  }
  // Pfeil rechts neben dem Fragetext (im Kopf, rechts schwebend) und die Details direkt darunter; Umschalten an Ort
  // und Stelle (kein Neuzeichnen: Fokus und Scroll bleiben), Tastatur über den nativen Knopf (Enter, Leertaste)
  function addDetails(box, it) {
    if (!hasDet(it)) return;
    var q = box.querySelector('.vh-dec-q'), d = details(it), open = !!expanded[it.id];
    var b = el('button', 'vh-dec-more' + (open ? ' on' : '')); b.type = 'button';
    b.setAttribute('aria-expanded', String(open)); b.setAttribute('aria-controls', d.id);
    b.setAttribute('aria-label', T('dec.more', { n: it.n })); b.title = T('dec.more', { n: it.n });
    b.appendChild(icon(CHEV));
    b.addEventListener('click', function (e) {
      e.stopPropagation();
      var on = !expanded[it.id];
      if (on) expanded[it.id] = true; else delete expanded[it.id];
      b.setAttribute('aria-expanded', String(on)); b.classList.toggle('on', on); d.hidden = !on;
    });
    q.insertBefore(b, q.firstChild);
    q.parentNode.insertBefore(d, q.nextSibling);
  }
  // Grafik an der Karte (Produktentscheidung 06.11., Punchliste 1; Server: decisions.check_graphic): nur als <img> (kein Script, nichts
  // wird nachgeladen), dazu dieselbe Prüfung wie der Server noch einmal hier. Farben: currentColor und
  // var(--vh-fg|acc|muted|warm|ok|bg) setzt die Seite vor dem Zeichnen auf die Theme-Farben (hell/dunkel), neu beim
  // Theme-Wechsel. Klein in der Karte (Klick öffnet die Vollansicht), groß in der Vollansicht.
  var GFX_MAX = 6000;
  var GFX_PNG = /^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/;
  var GFX_HEAD = /^\s*(<\?xml[^>]*\?>\s*)?<svg[\s>]/i;
  var GFX_BAD = /<\s*(?:script|foreignObject|iframe|embed|object|audio|video|a|animate\w*|set|handler|listener)\b|<!ENTITY|<!DOCTYPE|<\?xml-stylesheet|[\s"'/]on[a-z]+\s*=|javascript:|@import|expression\s*\(|-moz-binding|behavior\s*:/i;
  function cleanGraphic(v) {
    if (typeof v !== 'string') return null;
    var s = v.trim();
    if (!s || s.length > GFX_MAX) return null;
    if (/^data:/i.test(s)) return GFX_PNG.test(s) ? s : null;
    if (!GFX_HEAD.test(s) || GFX_BAD.test(s) || /[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(s)) return null;
    var rx = /href\s*=\s*["']([^"']*)|url\(([^)]*)\)/gi, m;
    while ((m = rx.exec(s))) {
      var ref = (m[1] != null ? m[1] : m[2]).trim().replace(/^["']|["']$/g, '').trim();
      if (ref && ref.charAt(0) !== '#') return null;
    }
    return s;
  }
  var gfxProbe = null;
  function themeColor(expr, dflt) {   // var(--...) -> berechnete Farbe (rgb()/color()), nur harmlose Zeichen
    try {
      if (!gfxProbe) { gfxProbe = document.createElement('span'); gfxProbe.hidden = true; gfxProbe.setAttribute('aria-hidden', 'true'); }
      if (!gfxProbe.isConnected) document.body.appendChild(gfxProbe);
      gfxProbe.style.color = ''; gfxProbe.style.color = expr;
      var c = getComputedStyle(gfxProbe).color;
      return /^[a-z0-9 .,()/%-]+$/i.test(c) ? c : dflt;
    } catch (_) { return dflt; }
  }
  function gfxSrc(g) {
    if (g.charAt(0) !== '<' && !/^\s*</.test(g)) return g;   // PNG data-URL unverändert
    var fg = themeColor('var(--vh-btn-fg-hov)', '#888');
    var pal = { fg: fg, acc: themeColor('var(--vh-pan-acc)', fg), muted: themeColor('var(--vh-btn-fg)', fg),
      warm: themeColor('var(--vh-warm)', fg), ok: themeColor('var(--vh-kb-ok, var(--vh-ok, #5fd39a))', fg), bg: themeColor('var(--vh-btn-bg)', 'transparent') };
    var svg = g.replace(/var\(\s*--vh-(fg|acc|muted|warm|ok|bg)\s*(?:,[^)]*)?\)/g, function (_m, k) { return pal[k]; })
      .replace(/currentColor/gi, fg);
    return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
  }
  function graphicEl(it) {
    if (!it.graphic) return null;
    var b = el('button', 'vh-dec-gfx'); b.type = 'button';
    b.title = T('dec.gfxOpen', { n: it.n }); b.setAttribute('aria-label', T('dec.gfxOpen', { n: it.n }));
    var im = el('img'); im.alt = T('dec.gfx', { n: it.n }); im.decoding = 'async'; im.draggable = false;
    im.referrerPolicy = 'no-referrer'; im.src = gfxSrc(it.graphic);
    b.appendChild(im);
    b.addEventListener('click', function (e) {   // klein: Vollansicht; in der Vollansicht ohne Wirkung
      e.stopPropagation();
      if (b.closest('.vh-dec-full')) return;
      lbShow(it.id);
    });
    return b;
  }
  function addGraphic(box, it) {
    var g = graphicEl(it); if (!g) return;
    var q = box.querySelector('.vh-dec-q'), d = box.querySelector('.vh-dec-det');
    var after = d && d.previousSibling === q ? d : q;
    box.insertBefore(g, after ? after.nextSibling : box.firstChild);
  }
  // Theme-Wechsel (body.theme-light): Grafiken mit den neuen Farben neu zeichnen
  var lastLight = null;
  try {
    new MutationObserver(function () {
      var l = document.body.classList.contains('theme-light');
      if (l === lastLight) return;
      lastLight = l;
      var any = false; items.forEach(function (it) { if (it.graphic) any = true; });
      if (any) bump();
    }).observe(document.body, { attributes: true, attributeFilter: ['class'] });
    lastLight = document.body.classList.contains('theme-light');
  } catch (_) {}
  function header(it) {
    var q = el('div', 'vh-dec-q');
    q.appendChild(el('span', 'vh-dec-no', '#' + it.n));
    q.appendChild(document.createTextNode(' · '));
    q.appendChild(el('span', 'vh-dec-ag', agentOf(it)));
    if (it.auto) {   // question_check.py (Produktentscheidung 20.10.): Server hat die Frage aus einer Meldung erkannt
      q.appendChild(document.createTextNode(' '));
      var a = el('span', 'vh-dec-auto', T('dec.auto')); a.title = T('dec.autoTip'); q.appendChild(a);
    }
    var xb = null;
    if (it.orphan === true && it.state === 'open') {   // Anleger weg: sichtbar markiert, per X lokal wegklickbar
      q.appendChild(document.createTextNode(' '));
      var sl = el('span', 'vh-dec-auto vh-dec-stale', T('dec.stale')); sl.title = T('dec.staleTip'); q.appendChild(sl);
      xb = el('button', 'vh-dec-x'); xb.type = 'button'; xb.appendChild(icon(['M18 6 6 18', 'm6 6 12 12']));
      xb.title = T('dec.dismiss'); xb.setAttribute('aria-label', T('dec.dismiss') + ' #' + it.n);
      xb.addEventListener('click', function (e) { e.stopPropagation(); dismiss(it.id); });
    }
    q.appendChild(document.createTextNode(': ' + it.q));
    if (xb) q.appendChild(xb);   // X am Zeilenende, nicht zwischen Marke und Fragetext
    q.setAttribute('aria-label', isFin(it) ? T('dec.finQ', { n: it.n, a: agentOf(it), q: it.q })
      : T('dec.q', { n: it.n, a: agentOf(it), q: it.q }) + (it.auto ? ' (' + T('dec.auto') + ')' : ''));
    return q;
  }
  // Kurzbericht und Belege einer Abschlussmeldung (fremder Text: nur textContent; Links nur http(s), per DOM)
  function finBody(box, it) {
    String(it.summary || '').split('\n').forEach(function (line) { if (line) box.appendChild(el('p', 'vh-dec-fin-s', line)); });
    if (it.evidence && it.evidence.length) {
      var ul = el('ul', 'vh-dec-ev'); ul.setAttribute('aria-label', T('dec.ev'));
      it.evidence.forEach(function (e) {
        var li = el('li');
        if (e.url) {
          var a = el('a', 'vh-dec-ev-a', e.label); a.href = e.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
          try { if (new URL(e.url, location.href).origin === location.origin) { a.rel = 'noopener'; a.referrerPolicy = 'origin'; } } catch (_) {} // eigene Seite: nur Origin als Referer (Funnel PR B, wie linkify.js)
          a.title = T('dec.evOpen', { l: e.label }); li.appendChild(a);
        } else li.appendChild(el('span', null, e.label));
        ul.appendChild(li);
      });
      box.appendChild(ul);
    }
  }
  // Kartentyp "Arbeit abgeschlossen" (Produktentscheidung 23.10.2026): eigene Form, in Stilfarbe getönt; keine Pflicht-Entscheidung,
  // nur "Gesehen" (Sende-Countdown wie die übrigen Knöpfe), optional Antwort auf die Rückfrage (Enter = Gesehen mit Text)
  function finEntry(it, now) {
    var box = el('div', 'vh-dec-it vh-dec-fin'); box.setAttribute('role', 'listitem'); box.dataset.id = it.id;
    var hd = el('div', 'vh-dec-fin-hd');
    var ic = icon(CHECK); ic.setAttribute('class', 'vh-dec-fin-ic'); hd.appendChild(ic);
    hd.appendChild(el('span', 'vh-dec-fin-k', T('dec.fin')));
    hd.appendChild(document.createTextNode(' · '));
    hd.appendChild(el('span', 'vh-dec-no', '#' + it.n));
    hd.appendChild(document.createTextNode(' · '));
    hd.appendChild(el('span', 'vh-dec-ag', agentOf(it)));
    if (it.live) { hd.appendChild(document.createTextNode(' ')); hd.appendChild(el('span', 'vh-dec-live', T('dec.live'))); }
    box.appendChild(hd);
    var t = el('div', 'vh-dec-fin-t vh-dec-q', it.q);
    t.setAttribute('aria-label', T('dec.finQ', { n: it.n, a: agentOf(it), q: it.q }));
    box.appendChild(t);
    finBody(box, it);
    if (it.ask) {
      var ask = el('p', 'vh-dec-fin-ask');
      ask.appendChild(el('b', 'vh-dec-lbl', T('dec.ask')));
      ask.appendChild(document.createTextNode(' ' + it.ask));
      box.appendChild(ask);
    }
    var busy = !!pending[it.id], acts = el('div', 'vh-dec-acts'), c = choice(it);
    var b = el('button', 'vh-dec-seen'); b.type = 'button'; b.dataset.ch = 'seen';
    b.appendChild(icon(CHECK)); b.appendChild(el('span', null, T('dec.seen')));
    b.setAttribute('aria-label', T('dec.seenAria', { n: it.n }));
    var sel = !!c && c.verdict === 'seen';
    if (sel) { b.classList.add(c.pend ? 'pend' : 'sel'); if (c.pend) b.title = T('dec.undoTip'); }
    b.setAttribute('aria-pressed', String(sel));
    b.disabled = busy;
    b.addEventListener('click', function (e) { e.stopPropagation(); stage(it, 'seen'); });
    acts.appendChild(b);
    if (it.ask) acts.appendChild(ownField(it, busy, true));
    var u = undo[it.id];
    if (u) {
      var h = el('span', 'vh-dec-undo'); h.dataset.until = String(u.until); h.textContent = T('dec.undo', { n: Math.max(0, Math.ceil((u.until - now) / 1000)) }); acts.appendChild(h);
      var cb = el('button', 'vh-dec-cancel', T('dec.cancel')); cb.type = 'button';
      cb.addEventListener('click', function (e) { e.stopPropagation(); unstage(it.id); });
      acts.appendChild(cb);
    }
    box.appendChild(acts);
    return lk(box);
  }
  // Ja/Nein-Frage (Default, Produktentscheidung 10.10.): zwei Knöpfe mit Daumen-Icon und Text
  function yesNo(it, yes, busy) {
    var v = yes ? 'yes' : 'no';
    var b = el('button', 'vh-dec-th ' + v);
    b.type = 'button'; b.dataset.ch = v;
    b.appendChild(icon(yes ? UP : DOWN));
    b.appendChild(el('span', 'vh-dec-yn', T(yes ? 'dec.yes' : 'dec.no')));
    var c = choice(it), sel = !!c && c.verdict === v;
    if (sel) b.classList.add(c.pend ? 'pend' : 'sel');
    if (sel && c.pend) b.title = T('dec.undoTip');
    b.setAttribute('aria-pressed', String(sel));
    b.disabled = !!busy;
    b.addEventListener('click', function (e) { e.stopPropagation(); stage(it, v); });
    return b;
  }
  function openEntry(it, now) {
    if (isFin(it)) return finEntry(it, now);
    var box = el('div', 'vh-dec-it' + (it.state === 'decided' ? ' mine' : ''));
    box.setAttribute('role', 'listitem'); box.dataset.id = it.id;
    box.appendChild(header(it));
    addDetails(box, it);
    addGraphic(box, it);
    var busy = !!pending[it.id], o = it.options || [];
    if (o.length) {
      var row = el('div', 'vh-dec-row');
      o.forEach(function (t, i) {
        var b = el('button', 'vh-dec-opt'); b.type = 'button'; b.dataset.ch = 'o' + i;
        b.appendChild(el('span', 'vh-dec-l', LETTERS[i]));
        b.appendChild(el('span', 'vh-dec-t', t));
        var lbl = T('dec.opt', { l: LETTERS[i], t: t });
        if (it.rec === i) { b.classList.add('rec'); b.appendChild(el('span', 'vh-dec-rec', T('dec.rec'))); lbl += ' (' + T('dec.rec') + ')'; }
        var c = choice(it), sel = !!c && c.verdict === 'option' && c.option === i;
        if (sel) b.classList.add(c.pend ? 'pend' : 'sel');
        if (sel && c.pend) b.title = T('dec.undoTip');
        b.setAttribute('aria-pressed', String(sel)); b.setAttribute('aria-label', lbl);
        b.disabled = busy;
        b.addEventListener('click', function (e) { e.stopPropagation(); stage(it, 'option', i); });
        row.appendChild(b);
      });
      box.appendChild(row);
    }
    var acts = el('div', 'vh-dec-acts');
    if (!o.length) {   // Optionsfrage: die Optionen sind die Auswahl, keine Daumen
      acts.appendChild(yesNo(it, true, busy));
      acts.appendChild(yesNo(it, false, busy));
    }
    acts.appendChild(ownField(it, busy));
    var u = undo[it.id];
    if (u || edit[it.id]) {   // Countdown bzw. Ändern läuft: sichtbar abbrechen
      if (u) { var h = el('span', 'vh-dec-undo'); h.dataset.until = String(u.until); h.textContent = T('dec.undo', { n: Math.max(0, Math.ceil((u.until - now) / 1000)) }); acts.appendChild(h); }
      var cb = el('button', 'vh-dec-cancel', T('dec.cancel')); cb.type = 'button';
      cb.addEventListener('click', function (e) { e.stopPropagation(); delete edit[it.id]; unstage(it.id); });
      acts.appendChild(cb);
    } else if (it.state === 'decided') acts.appendChild(el('span', 'vh-dec-hint', T('dec.sent')));
    if (acts.childNodes.length) box.appendChild(acts);
    return lk(box);
  }
  // Eigene Antwort (Produktentscheidung 19.10.): kleines Textfeld neben Ja/Nein bzw. den Optionen, wird beim Fokus breit;
  // Enter sendet verdict "other" + Text, Esc leert (zweites Esc verlässt das Feld). Entwurf übersteht Neuzeichnen.
  function ownField(it, busy, reply) {
    var f = el('form', 'vh-dec-own'); f.noValidate = true;
    var inp = el('input', 'vh-dec-own-in'); inp.type = 'text'; inp.maxLength = 200; inp.autocomplete = 'off';
    inp.placeholder = T(reply ? 'dec.reply' : 'dec.own'); inp.setAttribute('aria-label', T(reply ? 'dec.replyAria' : 'dec.ownAria', { n: it.n }));
    inp.dataset.id = it.id; inp.value = drafts[it.id] || ''; inp.disabled = busy;
    if (it.state === 'decided' && it.verdict === 'other' && !inp.value) inp.placeholder = String(it.text || T('dec.own'));
    // Fokus, Tippen ins Feld (auch Touch) hält einen laufenden Countdown an (Produktentscheidung 21.10.): die vorgemerkte Wahl
    // fällt weg, nichts geht raus; Blur startet nichts neu, erst Enter bzw. ein neuer Klick merkt wieder vor.
    // Fokus, den draw() nach dem Neuzeichnen zurücksetzt (refocus), zählt nicht.
    inp.addEventListener('focus', function () { if (!refocus && undo[it.id]) unstage(it.id); });
    inp.addEventListener('input', function () { if (inp.value) drafts[it.id] = inp.value; else delete drafts[it.id]; if (undo[it.id]) unstage(it.id); });
    inp.addEventListener('keydown', function (e) {
      e.stopPropagation();   // keine Tastenkürzel der Seite beim Tippen (Esc schaltet sonst die Mitschrift)
      if (e.key === 'Escape') { e.preventDefault(); if (inp.value) { inp.value = ''; delete drafts[it.id]; } else inp.blur(); }
    });
    f.addEventListener('submit', function (e) {
      e.preventDefault(); e.stopPropagation();
      var t = inp.value.replace(/\s+/g, ' ').trim().slice(0, 200);
      if (!t) return;
      var full = !!f.closest('.vh-dec-full');   // Vollansicht: danach die nächste offene Karte (Punchliste 6)
      delete drafts[it.id];
      inp.value = '';
      stage(it, reply ? 'seen' : 'other', null, t);
      if (full && undo[it.id]) lbAdvance(it.id);
    });
    f.appendChild(inp);
    return f;
  }
  function doneEntry(it) {
    var box = el('div', 'vh-dec-it done'); box.setAttribute('role', 'listitem'); box.dataset.id = it.id;
    box.appendChild(header(it));
    addDetails(box, it);
    addGraphic(box, it);
    var r = el('div', 'vh-dec-res');
    r.appendChild(el('b', null, result(it)));
    // eigene Entscheidung: "Du"/"You" (by_id = eigene Identität), sonst der Name vom Worker bzw. "Gast"
    var by = it.by_id && it.by_id === me() ? T('dec.you') : (it.by || '');
    // Herkunft (answered_by/answered_via vom Worker, Produktentscheidung 23.10.): per Klick, per Stimme über Delta, von Helfer/Agent
    var sb = it.answered_by;
    if (sb === 'helper' || sb === 'agent') by = T('dec.via.' + sb, { n: it.answered_by_label || it.by || '' });
    else if (sb === 'delta_voice' || it.answered_via === 'voice') by += ' · ' + T('dec.via.voice');
    else if (it.answered_via === 'click') by += ' · ' + T('dec.via.click');
    r.appendChild(document.createTextNode(' · ' + T('dec.meta', { by: by, t: hhmm(it.at || 0) })));
    if (it.by_id && it.by_id === me() && !isFin(it)) {   // eigene Antwort später noch ändern (geht als geänderte Antwort raus)
      var eb = el('button', 'vh-dec-editb', T('dec.edit')); eb.type = 'button';
      eb.addEventListener('click', function (e) { e.stopPropagation(); edit[it.id] = true; bump(); });
      r.appendChild(eb);
    }
    box.appendChild(r);
    // Zustell-Quittung je Helfer-Karte (Inhaber Karte 9): ist die Antwort beim antwortenden Helfer
    // angekommen? Nur für Helfer-Karten (sender); Haupt-Agent-Karten bekommen keine Zeile.
    if (it.sender) {
      var dl = el('div', 'vh-dec-deliv' + (it.delivered ? ' ok' : ''));
      dl.textContent = T(it.delivered ? 'dec.deliv.ok' : 'dec.deliv.pending');
      box.appendChild(dl);
    }
    return lk(box);
  }

  function counters() {
    var n = openCount();
    var b = document.querySelector('#btn-vh-dec .vh-dec-n');
    if (b) { b.hidden = n === 0; b.textContent = n > 9 ? '9+' : String(n); }
    var c = document.querySelector('#vh-opp-dec .vh-dec-cnt');
    if (c) { c.hidden = n === 0; c.textContent = '· ' + n; }
  }
  // Offen und Verlauf einer Gruppe (Agent bzw. ein Helfer) in `box`
  // Zwei Blöcke (Produktentscheidung 19.10.): oben alle OFFENEN Fragen je Absender, darunter alle BEANTWORTETEN je Absender
  // unter denselben Namen, zugeklappt ("Beantwortet (n)"). Beim Halten (Zeiger/Fokus im Panel) bleibt eine
  // gerade beantwortete Frage an ihrem Platz oben, bis der Zeiger weg ist.
  var doneOpen = false, drawnOpen = {}, nextOpen = {};
  // Strikt nach Kartennummer aufsteigend, neue unten (Produktentscheidung 29.10.). Nummer = Zaehler des Servers (decisions.py,
  // Item.number, je Call ab 1); Karten ohne gueltige Nummer (n fehlt/0) stehen hinter denen mit Nummer, nach Eintreffzeit.
  var seqN = 0;
  function byNum(a, b) {
    var an = a.n > 0 ? 0 : 1, bn = b.n > 0 ? 0 : 1;
    return (an - bn) || (an ? 0 : (a.n - b.n)) || ((a._seq || 0) - (b._seq || 0)) || (a.n - b.n);
  }
  // Scroll-Anker + Hinweis "N neue unten" (Produktentscheidung 29.10.): das Panel baut sich bei jeder Aenderung neu auf; die gerade
  // gelesene Karte bleibt an ihrer Stelle, neue Karten ausserhalb des sichtbaren Bereichs zaehlt der Hinweis.
  var newIds = {}, scroller = null, hintEl = null;
  function scrollerOf(body) {
    for (var e = body; e && e !== document.body; e = e.parentElement) {
      var oy = getComputedStyle(e).overflowY;
      if ((oy === 'auto' || oy === 'scroll') && e.scrollHeight > e.clientHeight) return e;
    }
    return body.parentElement;
  }
  function anchorOf(sc, body) {
    if (!sc || sc.scrollTop <= 0) return null;
    var top = sc.getBoundingClientRect().top, hd = sc.querySelector(':scope > .vh-opp-hd'), lim = top + (hd ? hd.getBoundingClientRect().height : 0), out = [];
    var its = body.querySelectorAll('.vh-dec-it');
    for (var i = 0; i < its.length && out.length < 6; i++) {
      var r = its[i].getBoundingClientRect();
      if (r.bottom > lim + 1) out.push([its[i].dataset.id, r.top - top]);
    }
    return out;
  }
  function restoreAnchor(sc, body, anc) {
    if (!anc || !anc.length) return;
    var top = sc.getBoundingClientRect().top;
    for (var i = 0; i < anc.length; i++) {
      var e = body.querySelector('.vh-dec-it[data-id="' + anc[i][0] + '"]');
      if (!e) continue;
      var d = (e.getBoundingClientRect().top - top) - anc[i][1];
      if (Math.abs(d) > 0.5) sc.scrollTop += d;
      return;
    }
  }
  function hintUpdate(body) {
    var sc = scroller; if (!sc || !body) return;
    var bottom = sc.getBoundingClientRect().bottom, n = 0;
    Object.keys(newIds).forEach(function (id) {
      var it = items.get(id), e = it && body.querySelector('.vh-dec-it[data-id="' + id + '"]');
      if (!e) { if (!it) delete newIds[id]; return; }
      var r = e.getBoundingClientRect();
      if (r.top < bottom - 4) { delete newIds[id]; return; }   // im sichtbaren Bereich: gesehen
      n++;
    });
    if (!n) { if (hintEl && hintEl.parentNode) hintEl.parentNode.removeChild(hintEl); hintEl = null; return; }
    if (!hintEl || !hintEl.parentNode) {
      hintEl = el('button', 'vh-dec-newb'); hintEl.type = 'button';
      hintEl.addEventListener('click', function (ev) {
        ev.stopPropagation();
        var b = hintEl && hintEl.parentNode, t = null;
        if (b) Object.keys(newIds).forEach(function (id) { var e = b.querySelector('.vh-dec-it[data-id="' + id + '"]'); if (e && (!t || t.compareDocumentPosition(e) & 2)) t = e; });
        if (t && scroller) {   // erste neue Karte unter den Kopf des Panels (sticky), ohne Animation
          var hd = scroller.querySelector(':scope > .vh-opp-hd');
          scroller.scrollTop += t.getBoundingClientRect().top - scroller.getBoundingClientRect().top - (hd ? hd.getBoundingClientRect().height : 0) - 4;
        }
        newIds = {};
        if (hintEl && hintEl.parentNode) hintEl.parentNode.removeChild(hintEl);
        hintEl = null;
      });
      body.appendChild(hintEl);
    }
    hintEl.textContent = T('dec.newBelow', { n: n });
    if (hintEl.nextSibling) body.appendChild(hintEl);   // immer letztes Kind
  }
  function onScroll() { var b = scroller && scroller.querySelector('.vh-opp-body'); if (b) hintUpdate(b); }
  var isOpen = function (it, now, held) { return (it.state === 'open' || it.state === 'unseen') ? !hid(it) : (!!undo[it.id] || !!edit[it.id]); };
  function openList(box, group, now, held) {
    // Fragen zuerst nach Nummer, Abschlussmeldungen darunter (zählen nicht zur Reihenfolge der offenen)
    var open = group.filter(function (it) { return isOpen(it, now, held); }).sort(function (a, b) { return (isFin(a) - isFin(b)) || byNum(a, b); });
    if (!open.length) return;
    var ul = el('div', 'vh-dec-list'); ul.setAttribute('role', 'list');
    open.forEach(function (it) {
      nextOpen[it.id] = true;
      ul.appendChild(it.state === 'open' || it.state === 'unseen' || undo[it.id] || edit[it.id] ? openEntry(it, now) : doneEntry(it));
    });
    box.appendChild(ul);
  }
  function doneList(box, done) {
    done.sort(byNum);   // nach Nummer (Produktentscheidung 21.10.), stabil bei Updates
    var ul = el('div', 'vh-dec-list'); ul.setAttribute('role', 'list');
    done.forEach(function (it) { ul.appendChild(doneEntry(it)); });
    box.appendChild(ul);
  }
  // Sektionen je Absender (Produktentscheidung 19.10. abends): oben je Agent im Call (Reihenfolge der Chips),
  // darunter jeder Helfer in der Reihenfolge seines ersten Auftretens (auch ohne Frage, dann mit
  // Hinweis); Kopf mit Name, Zeit der letzten Frage/Antwort, einklappbar (voice.html vhSecMake)
  function lastAt(group) {
    var m = 0;
    group.forEach(function (it) { m = Math.max(m, Number(it.at) || 0, Number(it.created) || 0); });
    return m ? m * 1000 : 0;
  }
  // Sektion ohne offene Frage erscheint gar nicht (Produktentscheidung 19.10.: sonst lauter leere Zeilen); offen zählt
  // wie in isOpen auch die eigene Antwort im Änderungsfenster; Beantwortetes steht im Block darunter (doneBlock).
  function section(body, key, helper, group, now, keep, held) {
    // keep: beim Halten bleibt eine gezeigte Sektion stehen, auch wenn ihre letzte Frage entschieden ist
    if (!keep && !group.some(function (it) { return isOpen(it, now, held); })) return false;
    var made = window.vhSecMake ? window.vhSecMake('dec', key, helper, lastAt(group)) : null;
    var sec = made ? made.sec : el('div', 'vh-opp-sec' + (helper ? ' vh-grp' : ''));
    if (!made || made.open) openList(sec, group, now, held);
    body.appendChild(sec);
    return true;
  }
  // Block 2: beantwortete Fragen je Absender, zugeklappt; aufgeklappt mit denselben Sektionsköpfen (eigener Zuklapp-Zustand)
  function doneBlock(body, ops, hs, byOp, byHelper, now, held) {
    var groups = [], n = 0;
    ops.forEach(function (op) { var d = (byOp[op] || []).filter(function (it) { return !isOpen(it, now, held) && !hid(it); }); if (d.length) { groups.push([op, false, d]); n += d.length; } });
    hs.forEach(function (k) { var d = (byHelper[k] || []).filter(function (it) { return !isOpen(it, now, held) && !hid(it); }); if (d.length) { groups.push([k, true, d]); n += d.length; } });
    if (!n) return;
    var hb = el('button', 'vh-dec-done-hd'); hb.type = 'button'; hb.setAttribute('aria-expanded', String(doneOpen));
    hb.appendChild(el('span', 'vh-sec-tw', doneOpen ? '\u25be' : '\u25b8'));
    hb.appendChild(document.createTextNode(T('dec.answered', { n: n })));
    hb.addEventListener('click', function (e) { e.stopPropagation(); doneOpen = !doneOpen; bump(); });
    body.appendChild(hb);
    if (!doneOpen) return;
    groups.forEach(function (g) {
      var made = window.vhSecMake ? window.vhSecMake('decdone', g[0], g[1], lastAt(g[2])) : null;
      var sec = made ? made.sec : el('div', 'vh-opp-sec' + (g[1] ? ' vh-grp' : ''));
      sec.classList.add('vh-dec-done-sec');
      if (!made || made.open) doneList(sec, g[2]);
      body.appendChild(sec);
    });
  }
  // Ziele (goals.js, Variante B): je Ziel eine Überschrift, darunter alle Fragen dieses Ziels strikt aufsteigend nach
  // Nummer (offene und beantwortete in einer Reihe: die gelesene Karte bleibt an ihrer Stelle stehen); Ziele nach
  // ihrer kleinsten Nummer, "Ohne Ziel" zuletzt mit "Ziel zuordnen" je Frage
  function goalList(body, gg, now, held) {
    var all = [];
    items.forEach(function (it) { if (!hid(it)) all.push(it); });
    gg.group(all, function (it) { return it.goal; }).forEach(function (G) {
      body.appendChild(gg.head(G.nr));
      var ul = el('div', 'vh-dec-list'); ul.setAttribute('role', 'list');
      G.items.sort(byNum).forEach(function (it) {
        var op = isOpen(it, now, held);
        if (op) nextOpen[it.id] = true;
        var box = op ? openEntry(it, now) : doneEntry(it);
        if (!G.nr) box.appendChild(gg.assignBtn('decision', it.id, '#' + it.n));
        ul.appendChild(box);
      });
      body.appendChild(ul);
    });
  }
  window.vhDecGoalMin = function (nr) {   // kleinste Nummer einer Frage dieses Ziels (beantwortete zählen mit)
    var m = 0;
    items.forEach(function (it) { if (it.goal === nr && it.n > 0 && (!m || it.n < m)) m = it.n; });
    return m;
  };
  window.vhDecOpenGoal = function (nr) {
    var n = 0;
    items.forEach(function (it) { if (it.goal === nr && it.state === 'open' && !hid(it)) n++; });
    return n;
  };
  if (window.vhGoals) window.vhGoals.src('dec', function () { var a = []; items.forEach(function (it) { if (!hid(it)) a.push(it.goal); }); return a; });
  function draw(body) {
    var now = Date.now(), c = ctx(), byOp = {}, byHelper = {};
    var ops = [], hs = [];
    try { ops = (c && c.ops ? c.ops() : []).slice(); } catch (_) {}
    try { hs = (window.vhSecHelpers ? window.vhSecHelpers() : []).slice(); } catch (_) {}
    items.forEach(function (it) {
      if (it.sender) {
        // derselbe Helfer unter neuem Rechner-Label (Produktentscheidung 20.10.): Frage steht unter seinem aktuellen Absender
        var hk = canon(it.sender);
        if (!byHelper[hk]) { byHelper[hk] = []; if (hs.indexOf(hk) < 0) hs.push(hk); }
        byHelper[hk].push(it);
        return;
      }
      var k = it.op || '';
      if (!byOp[k]) { byOp[k] = []; if (ops.indexOf(k) < 0) ops.push(k); }
      byOp[k].push(it);
    });
    // Halten (Produktentscheidung 19.10.): Zeiger/Finger/Fokus im Panel -> keine Sektion verschwindet oder
    // springt; neue kommen unten dazu, der Rest erst nach dem Verlassen (voice.html vhSecHeld)
    var held = false;
    try { held = !!(window.vhSecHeld && window.vhSecHeld('dec')); } catch (_) {}
    var was = held && drawnKeys ? drawnKeys : { ops: [], hs: [] };
    if (held && drawnKeys) {
      ops = was.ops.concat(ops.filter(function (k) { return was.ops.indexOf(k) < 0; }));
      hs = was.hs.concat(hs.filter(function (k) { return was.hs.indexOf(k) < 0; }));
    }
    var keepFocus = document.activeElement && body.contains(document.activeElement) ? document.activeElement : null;
    var keepCaret = keepFocus && keepFocus.classList.contains('vh-dec-own-in') ? [keepFocus.dataset.id, keepFocus.selectionStart, keepFocus.selectionEnd] : null;
    var focusKey = keepFocus ? [keepFocus.closest('.vh-dec-it') && keepFocus.closest('.vh-dec-it').dataset.id, keepFocus.className, keepFocus.getAttribute('aria-label'), keepFocus.dataset ? keepFocus.dataset.sec : null] : null;
    var sc0 = scrollerOf(body), anc = anchorOf(sc0, body);
    if (sc0 !== scroller) { if (scroller) scroller.removeEventListener('scroll', onScroll); scroller = sc0; if (scroller) scroller.addEventListener('scroll', onScroll, { passive: true }); }
    hintEl = null;
    body.textContent = '';
    var gg = window.vhGoals && window.vhGoals.grouping() ? window.vhGoals : null;   // Ziele (goals.js, Beta, nur Inhaber)
    if (!gg && !ops.length && !hs.length) { drawnKeys = { ops: [], hs: [] }; body.appendChild(el('div', 'vh-dec-empty', T('dec.empty'))); body.appendChild(verEl()); return; }
    var shown = { ops: [], hs: [] };   // gezeigte Sektionen (bleiben beim Halten stehen)
    nextOpen = {};
    if (gg) goalList(body, gg, now, held);
    else {
      ops.forEach(function (op) { if (section(body, op, false, byOp[op] || [], now, was.ops.indexOf(op) >= 0, held)) shown.ops.push(op); });
      hs.forEach(function (key) { if (section(body, key, true, byHelper[key] || [], now, was.hs.indexOf(key) >= 0, held)) shown.hs.push(key); });
      doneBlock(body, ops, hs, byOp, byHelper, now, held);
    }
    drawnOpen = nextOpen;
    drawnKeys = shown;
    if (!body.firstChild) body.appendChild(el('div', 'vh-dec-empty', T(items.size ? 'dec.none' : 'dec.empty')));
    body.appendChild(verEl());
    restoreAnchor(sc0, body, anc);
    hintUpdate(body);
    if (keepCaret) {   // Tippen im Textfeld: Fokus und Cursor bleiben
      var fi = body.querySelector('.vh-dec-own-in[data-id="' + keepCaret[0] + '"]');
      if (fi && !fi.disabled) { refocus = true; try { fi.focus({ preventScroll: true }); fi.setSelectionRange(keepCaret[1], keepCaret[2]); } catch (_) {} refocus = false; }
    } else if (focusKey && focusKey[3]) {   // Tastatur auf einem Sektionskopf: Fokus bleibt dort
      var hd = Array.prototype.find.call(body.querySelectorAll('[data-sec]'), function (x) { return x.dataset.sec === focusKey[3]; });
      if (hd) try { hd.focus({ preventScroll: true }); } catch (_) {}
    } else if (focusKey && focusKey[0]) {   // Tastatur: Fokus bleibt auf demselben Knopf
      var box = body.querySelector('.vh-dec-it[data-id="' + focusKey[0] + '"]');
      var btn = box && Array.prototype.find.call(box.querySelectorAll('button'), function (x) { return x.getAttribute('aria-label') === focusKey[2]; });
      if (btn && !btn.disabled) try { btn.focus({ preventScroll: true }); } catch (_) {}
    }
  }
  function tick() {   // Änderungsfenster: Countdown-Text, am Ende neu einsortieren
    var now = Date.now(), any = false, expired = false;
    items.forEach(function (it) {
      if (it.state === 'decided' && !it.locked && it.by_id === me() && it._until) {
        if (it._until > now) any = true; else if (!it._expired) { it._expired = true; expired = true; }
      }
    });
    if (expired) bump();
    if (Object.keys(undo).length) any = true;
    document.querySelectorAll('#vh-opp-dec .vh-dec-undo, .vh-kb-dech .vh-dec-undo, .vh-dec-full .vh-dec-undo').forEach(function (h) {
      var u = Number(h.dataset.until) || 0;
      h.textContent = T('dec.undo', { n: Math.max(0, Math.ceil((u - now) / 1000)) });
    });
    if (!any && timer) { clearInterval(timer); timer = null; }
  }
  function armTimer() { if (!timer) timer = setInterval(tick, 500); }

  function bump() {
    version++;
    var c = ctx();
    if (c && c.render) { try { c.render(); } catch (_) { window.vhDecSync(); } } else window.vhDecSync();
    try { if (window.vhDecOverlaySync) window.vhDecOverlaySync(); } catch (_) {}   // NEUE-UI V2: Entscheidungs-Overlay
    lbSync();
  }

  // Inhaber (Produktentscheidung 06.11.: "die Entscheidungen in den offenen Entscheidungen eingebettet"): dasselbe Board zeichnet
  // in den Abschnitt "Entscheidungen" im Kanban (kanban.js, vhKbDecHost), solange der offen ist; Gäste: Panel wie bisher
  function host() { try { return window.vhKbDecHost ? window.vhKbDecHost() : null; } catch (_) { return null; } }
  var drawnBody = null;
  // Großansicht einer Entscheidung (Lightbox von voice.html wie die Kanban-Karten, #856): dieselbe Karte mit
  // denselben Knöpfen (stage/Countdown/vote), folgt jeder Änderung; Klick daneben, X oder Esc schließt
  var lbId = null;
  // Tastatur in der Vollansicht (Produktentscheidung 06.11., Punchliste 2/5/6): ↑↓ wechselt zwischen den offenen Karten, ←→ wählt
  // die Option (Fokus auf dem Knopf), Enter entscheidet (derselbe Sende-Countdown wie ein Klick) und zeigt sofort die
  // nächste offene Karte; ein druckbares Zeichen landet im Feld "eigene Antwort", Enter sendet es. Einmaliger Hinweis
  // unten (gemerkt in localStorage, wegklickbar), nicht am Handy (keine Tastatur).
  var TIP_KEY = 'vh-dec-kbd-tip-v1', tipOn = false;
  function lbOpenList() {   // offene Karten wie im Board: Fragen nach Nummer, Abschlussmeldungen darunter
    var a = [];
    items.forEach(function (it) { if ((it.state === 'open' || it.state === 'unseen') && !hid(it)) a.push(it); });
    var cur = items.get(lbId);
    if (cur && a.indexOf(cur) < 0) a.push(cur);
    return a.sort(function (x, y) { return (isFin(x) - isFin(y)) || byNum(x, y); });
  }
  function lbBox() { var lb = document.getElementById('vh-lb'); return lb && lb.querySelector('.vh-dec-full'); }
  function lbNav(dir) {
    var a = lbOpenList(), i = a.indexOf(items.get(lbId)), j = i + dir;
    if (i < 0 || j < 0 || j >= a.length) return;   // am Ende: kein Sprung
    lbShow(a[j].id);
  }
  // nach einer Entscheidung: nächste offene Karte ohne vorgemerkte Antwort (erst die mit höherer Nummer, dann von vorn)
  function lbAdvance(fromId) {
    if (lbId !== fromId) return;
    var a = lbOpenList().filter(function (it) { return it.id !== fromId && !undo[it.id] && !pending[it.id] && it.state !== 'decided'; });
    if (!a.length) return;
    var cur = items.get(fromId), next = cur ? a.filter(function (it) { return byNum(it, cur) > 0; })[0] : null;
    lbShow((next || a[0]).id);
  }
  function lbKey(e) {
    var w = lbBox(); if (!w || e.altKey || e.ctrlKey || e.metaKey) return false;
    var a = document.activeElement, inField = !!(a && (a.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)));
    var k = e.key;
    if (k === 'ArrowUp' || k === 'ArrowDown') {
      if (inField && a.value) return false;   // Text im Feld: Pfeile bleiben dort
      e.preventDefault(); lbNav(k === 'ArrowDown' ? 1 : -1); return true;
    }
    if (k === 'ArrowLeft' || k === 'ArrowRight') {
      if (inField || e.shiftKey) return false;
      var bs = Array.prototype.filter.call(w.querySelectorAll('[data-ch]'), function (b) { return !b.disabled; });
      if (!bs.length) return false;
      e.preventDefault();
      var i = bs.indexOf(a), it = items.get(lbId), d = k === 'ArrowRight' ? 1 : -1, j;
      if (i < 0) {   // noch nichts gewählt: die Empfehlung, sonst die erste bzw. letzte
        var r = it && it.rec != null ? bs.findIndex(function (b) { return b.dataset.ch === 'o' + it.rec; }) : -1;
        j = r >= 0 ? r : (d > 0 ? 0 : bs.length - 1);
      } else j = Math.max(0, Math.min(bs.length - 1, i + d));
      try { bs[j].focus({ preventScroll: true }); } catch (_) {}
      return true;
    }
    if (k === 'Enter') {
      if (!a || !w.contains(a) || !a.dataset || !a.dataset.ch || a.disabled) return false;   // Feld, Abbrechen, X: wie immer
      e.preventDefault();
      var id = lbId;
      a.click();   // stage(): Countdown wie ein Klick; derselbe Knopf noch einmal bricht ab
      if (undo[id]) lbAdvance(id);
      return true;
    }
    if (k.length === 1 && k !== ' ' && !inField) {   // Tippen = eigene Antwort
      var f = w.querySelector('.vh-dec-own-in');
      if (!f || f.disabled) return false;
      e.preventDefault();
      try { f.focus({ preventScroll: true }); } catch (_) {}
      f.value = (f.value + k).slice(0, f.maxLength > 0 ? f.maxLength : 200);
      try { f.setSelectionRange(f.value.length, f.value.length); } catch (_) {}
      f.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    }
    return false;
  }
  function tipEl() {
    var t = el('div', 'vh-dec-kbd'); t.setAttribute('role', 'note');
    t.appendChild(el('span', null, T('dec.kbd')));
    var x = el('button', 'vh-dec-kbd-x'); x.type = 'button'; x.title = T('dec.kbdX'); x.setAttribute('aria-label', T('dec.kbdX'));
    x.appendChild(icon(['M18 6 6 18', 'm6 6 12 12']));
    x.addEventListener('click', function (e) { e.stopPropagation(); tipOn = false; if (t.parentNode) t.parentNode.removeChild(t); });
    t.appendChild(x);
    return t;
  }
  function lbSpec(id) {
    var it0 = items.get(id);
    return {
      key: 'dec:' + id, kind: 'decision',
      title: T('dec.title') + (it0 && it0.n ? ' #' + it0.n : ''),
      time: it0 ? hhmm(Number(it0.created) || Number(it0.at) || 0) : '',
      onKey: lbKey,
      build: function () {
        var it = items.get(id); if (!it) return null;
        var now = Date.now(), w = el('div', 'vh-dec-full');
        w.appendChild(isOpen(it, now, false) ? openEntry(it, now) : doneEntry(it));
        w.querySelectorAll('[id]').forEach(function (e) { e.id += '-lb'; });   // keine doppelten IDs neben dem Abschnitt
        w.querySelectorAll('[aria-controls]').forEach(function (e) { e.setAttribute('aria-controls', e.getAttribute('aria-controls') + '-lb'); });
        if (tipOn) w.appendChild(tipEl());
        return w;
      }
    };
  }
  function lbShow(id) {
    if (!items.has(id) || !window.vhLightboxShow) return false;
    var was = lbId != null && window.vhLightboxExt && window.vhLightboxExt('dec:' + lbId);
    if (!was) {   // erstes Öffnen: Tastatur-Hinweis einmal (gemerkt), nicht am Handy
      tipOn = false;
      var seen = true; try { seen = localStorage.getItem(TIP_KEY) === '1'; } catch (_) {}
      if (!seen && !document.documentElement.classList.contains('vh-phone')) {
        tipOn = true;
        try { localStorage.setItem(TIP_KEY, '1'); } catch (_) {}
      }
    }
    lbId = id;
    return window.vhLightboxShow(lbSpec(id));
  }
  function lbSync() {
    if (lbId == null || !window.vhLightboxExt) return;
    if (!window.vhLightboxExt('dec:' + lbId)) { lbId = null; tipOn = false; return; }
    if (!items.has(lbId)) { lbId = null; if (window.vhLightboxClose) window.vhLightboxClose(); return; }
    // Fokus (Knopf bzw. Textfeld) übersteht das Neuzeichnen
    var lb = document.getElementById('vh-lb'), a = document.activeElement, fk = null;
    if (lb && a && lb.contains(a) && a.closest('.vh-dec-full')) fk = [a.className, a.getAttribute('aria-label'), a.selectionStart, a.selectionEnd];
    window.vhLightboxShow(lbSpec(lbId));
    if (fk && lb) {
      var f = Array.prototype.find.call(lb.querySelectorAll('.vh-dec-full button, .vh-dec-full input'), function (x) { return x.className === fk[0] && x.getAttribute('aria-label') === fk[1]; });
      if (f && !f.disabled) { refocus = true; try { f.focus({ preventScroll: true }); if (fk[2] != null && f.setSelectionRange) f.setSelectionRange(fk[2], fk[3]); } catch (_) {} refocus = false; }
    }
  }
  window.vhDecShow = lbShow;   // Klick auf eine Entscheidung im Kanban-Abschnitt (kanban.js)
  // Fokus nach dem Umhängen des Abschnitts zurücksetzen, ohne dass das Feld den Countdown anhält (ownField)
  window.vhDecRefocus = function (fn) { refocus = true; try { fn(); } catch (_) {} refocus = false; };
  window.vhDecIds = function () { return Array.from(items.keys()); };   // kanban.js: frühere Calls ohne doppelte

  // NEUE-UI V2 (Produktentscheidung 29.10.): erste offene Entscheidung mit >=2 Optionen, noch nicht
  // vorgemerkt/entschieden; fuer das A/B-Overlay ueber der Call-Seite.
  window.vhDecActiveChoice = function () {
    var best = null;
    items.forEach(function (it) {
      if (it.state !== 'open' || hid(it) || undo[it.id]) return;
      var o = it.options || [];
      if (o.length < 2) return;
      if (!best || it.n < best.n) best = it;
    });
    if (!best) return null;
    return { id: best.id, n: best.n, question: best.q || '', options: (best.options || []).slice(), rev: best.rev };
  };
  // Antwort per Option-Index aus dem Overlay (gleicher Weg wie die Panel-Knoepfe: stage -> undo -> fire).
  // rev: der Stand, den das Overlay angezeigt hat (vhDecActiveChoice); der Worker verwirft einen anderen
  window.vhDecVoteOption = function (id, idx, rev) {
    var it = items.get(id);
    if (!it || !it.options || it.options[idx] == null) return false;
    vote(id, 'option', idx, '', it.state === 'decided', rev);   // Overlay: sofort senden (keine 5s-Undo)
    return true;
  };

  window.vhDecSync = function () {
    counters();
    var body = host();
    if (!body) {
      var p = document.getElementById('vh-opp-dec');
      if (!p || p.hidden) return;
      body = p.querySelector('.vh-opp-body');
    }
    if (!body) return;
    var c = ctx(), sig = '';   // neue Sektion (Agent kommt, Helfer meldet sich zum ersten Mal): neu zeichnen
    try { sig = (c && c.ops ? c.ops() : []).join('\n') + '\u0001' + (window.vhSecHelpers ? window.vhSecHelpers() : []).join('\n'); } catch (_) {}
    if (drawn === version && drawnLang === lang() && drawnSig === sig && drawnBody === body) { verLine(); return; }
    drawn = version; drawnLang = lang(); drawnSig = sig; drawnBody = body;
    draw(body);
  };
  window.vhDecHas = function () { return items.size > 0; };
  window.vhDecOpenN = function () { return openCount(); };
  // Panel sichtbar halten (voice.html): offene Fragen plus ungesehene Abschlussmeldungen; der Zähler bleibt offen-only
  window.vhDecShowN = function () { return openCount() + unseenCount(); };
  // Zustand im Statusboard (voice.html vhStPill): offene Fragen eines Absenders; Sprung zur ersten davon
  // Helfer: Frage gehört zum aktuellen Absender desselben Helfers (vhHelperCanon, Produktentscheidung 20.10.)
  var canon = function (s) { try { return window.vhHelperCanon ? window.vhHelperCanon(s) || s : s; } catch (_) { return s; } };
  var mineOf = function (kind, key) { return function (it) { return it.state === 'open' && !hid(it) && (kind === 'h' ? !!it.sender && canon(it.sender) === key : (!it.sender && it.op === key)); }; };
  window.vhDecOpenFor = function (kind, key) { var n = 0, f = mineOf(kind, key); items.forEach(function (it) { if (f(it)) n++; }); return n; };
  window.vhDecFocus = function (kind, key) {
    try { if (window.vhSecUnfold) window.vhSecUnfold('dec|' + key); } catch (_) {}
    bump();
    setTimeout(function () {
      var f = mineOf(kind, key), first = null;
      items.forEach(function (it) { if (f(it) && (!first || it.n < first.n)) first = it; });
      var box = first && (host() || document.getElementById('vh-opp-dec') || document).querySelector('.vh-dec-it[data-id="' + first.id + '"]');
      if (!box) return;
      try { box.scrollIntoView({ block: 'center' }); } catch (_) {}
      var b = box.querySelector('button, input'); if (b) try { b.focus({ preventScroll: true }); } catch (_) {}
    }, 80);
  };   // offene Fragen (Panel blendet sich bei 0 aus)
  // Bezug einer Aussage (web/ref.js, sayref.py): Sektion der Frage aufklappen, damit sie sichtbar ist
  window.vhDecRevealId = function (id) {
    var it = items.get(id);
    if (!it) return false;
    try { if (window.vhSecUnfold) window.vhSecUnfold('dec|' + (it.sender || it.op || '')); } catch (_) {}
    bump();
    return true;
  };
  window.vhDecRedraw = function () { bump(); };
  window.vhDecReset = function () { items.clear(); pending = {}; newIds = {}; drawnKeys = null; bump(); };
  window.vhDecAsk = function () { send({ get: true }); };
  window.vhDecOnPacket = function (o) {
    if (!o || typeof o !== 'object') return;
    if (o.op === 'reset') { items.clear(); pending = {}; newIds = {}; }
    else if (o.op === 'delete' && typeof o.id === 'string') { items.delete(o.id); delete pending[o.id]; delete expanded[o.id]; }
    else if (o.op === 'upsert' && o.item && typeof o.item === 'object' && typeof o.item.id === 'string') {
      var it = o.item, prev = items.get(it.id);
      var live = function (x) { return x && (x.state === 'open' || x.state === 'unseen'); };
      var fresh = live(it) && !live(prev) && Date.now() / 1000 - (Number(it.created) || 0) < 120;
      it.n = Number(it.n) || 0; it.q = String(it.q || ''); it.auto = it.auto === true;
      it.goal = Math.max(0, Math.floor(Number(it.goal)) || 0);   // Ziel-Nr (goals.py), 0 = ohne Ziel
      it.delivered = it.delivered === true;   // Zustell-Quittung je Helfer-Karte (Inhaber Karte 9)
      it.sender = typeof it.sender === 'string' && it.sender.trim() ? it.sender.replace(/\s+/g, ' ').trim().slice(0, 64) : null;
      if (it.sender && window.vhHelperNote) window.vhHelperNote(it.sender);   // fester Platz ab der ersten Frage
      it.orphan = it.orphan === true;
      it.options = Array.isArray(it.options) ? it.options.slice(0, 3).map(String) : [];
      it.context = cleanCtx(it.context); it.faq = cleanFaq(it.faq);
      it.graphic = cleanGraphic(it.graphic);   // Grafik (Punchliste 1): nur geprüftes SVG bzw. PNG, sonst weg
      it.rec = (typeof it.rec === 'number' && it.rec >= 0 && it.rec < it.options.length) ? it.rec : null;
      if (it.card_type === 'done') {   // Abschlussmeldung: nur Text, Links nur http(s)
        it.summary = cleanCtx(it.summary).slice(0, 600);
        it.evidence = (Array.isArray(it.evidence) ? it.evidence : []).filter(function (e) { return e && typeof e.label === 'string' && e.label.trim(); })
          .slice(0, 5).map(function (e) {
            var u = typeof e.url === 'string' && /^https?:\/\/[^\s]+$/i.test(e.url.trim()) ? e.url.trim() : null;
            return { label: e.label.replace(/\s+/g, ' ').trim().slice(0, 80), url: u };
          });
        it.live = it.live === true;
        it.ask = typeof it.ask === 'string' ? it.ask.replace(/\s+/g, ' ').trim().slice(0, 160) : '';
        it.context = ''; it.faq = []; it.options = []; it.rec = null; it.graphic = null;
      } else it.card_type = 'decision';
      if (it.state === 'decided' && !it.locked && typeof it.change_s === 'number') {
        it._until = Date.now() + it.change_s * 1000; armTimer();
      } else if (prev && prev._until && it.state === 'decided' && !it.locked) it._until = prev._until;
      it._seq = prev && prev._seq ? prev._seq : ++seqN;
      if (!prev && live(it) && Date.now() / 1000 - (Number(it.created) || 0) < 120) newIds[it.id] = true;
      items.set(it.id, it);
      delete pending[it.id];
      if (fresh) reveal('dec|' + (it.sender || it.op || ''));
    } else return;
    bump();
  };
  // Neue offene Frage (Produktentscheidung 19.10.): ihre Sektion klappt auf und ein minimiertes Panel kommt zurück auf
  // mittel, damit die Frage sichtbar ist; nie unter dem Zeiger (beim Halten erst 2 s nach dem Verlassen)
  var revealQ = {}, revealT = 0;
  function reveal(id) {
    revealQ[id] = true;
    clearTimeout(revealT);
    var run = function () {
      var held = false;
      try { held = !!(window.vhSecHeld && window.vhSecHeld('dec')); } catch (_) {}
      if (held) { revealT = setTimeout(run, 500); return; }
      var ids = Object.keys(revealQ); revealQ = {};
      try { ids.forEach(function (x) { if (window.vhSecUnfold) window.vhSecUnfold(x); }); } catch (_) {}
      try { if (window.vhPanMode && window.vhPanMode('dec') === 'min' && window.vhPanSet) window.vhPanSet('dec', 'bottom'); } catch (_) {}
      bump();
    };
    revealT = setTimeout(run, 0);
  }
  document.addEventListener('vh:lang', function () { bump(); });
})();
