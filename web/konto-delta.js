/* Kontoseite /account: Abschnitt "Delta-Regeln" mit Takt-Regler (Trello XXXXXXXX, Inhaber: "Ja, Vorschlag plus mein Klick").
   Eigenständiges Modul wie konto-vocab.js / konto-abilities.js: hängt sich als Panel vor #sec-costs in #view-main.
   Nur angemeldet: X-Wallet-Token aus localStorage 'vh-wallet-v1'.
   Endpunkte: apps/agent/delta_profile_routes.py (GET /api/account/delta-profile, POST/DELETE …/rules,
   PUT …/takt, POST …/pending/{id}/confirm|reject). Schreiben mit If-Match: <version>; 409 version_conflict ->
   neu laden und das kurz sagen. Texte nur über textContent (kein innerHTML). Textgrenze gilt nur serverseitig.
   Takt-Stufen: dieselben Texte wie web/voice.html (takt.*). Sprache wie konto-vocab.js.
   Direktlink: /account#delta-regeln scrollt hierher (für Agenten-Vorschläge). */
(function () {
  'use strict';
  var TOKEN_KEY = 'vh-wallet-v1';
  var BASE = '/api/account/delta-profile';
  var LANG = (function () {
    var ok = function (v) { v = String(v || '').toLowerCase(); return v === 'de' || v === 'en' ? v : ''; };
    var v = '';
    try { v = ok(localStorage.getItem('vh.lang')); } catch (e) {}
    if (!v) try { v = ok(new URLSearchParams(location.search).get('lang')); } catch (e) {}
    return v || ((navigator.language || 'de').toLowerCase().indexOf('de') === 0 ? 'de' : 'en');
  })();
  // Takt-Texte 1:1 aus web/voice.html (takt.<stage>, takt.<stage>Title, takt.ok.<stage>, takt.label)
  var TAKT = {
    de: { label: 'Delta gibt Statusupdates:', aria: 'Wie oft Delta sagt, was deine KI gerade macht',
      off: 'Aus', ask: 'Nur auf Frage', '30s': '30 s', '1min': '1 Min', '2min': '2 Min', '5min': '5 Min', live: 'Laufend',
      offTitle: 'Delta sagt nicht von sich aus, was deine KI macht, und fragt sie auch nicht danach',
      askTitle: 'Delta sagt den Stand nur, wenn du danach fragst',
      '30sTitle': 'Delta fasst alle 30 Sekunden kurz zusammen, was deine KI Neues macht',
      '1minTitle': 'Delta fasst einmal pro Minute kurz zusammen, was deine KI Neues macht (Standard)',
      '2minTitle': 'Delta fasst alle 2 Minuten kurz zusammen, was deine KI Neues macht',
      '5minTitle': 'Delta fasst alle 5 Minuten kurz zusammen, was deine KI Neues macht',
      liveTitle: 'Delta meldet sich, sobald deine KI etwas Neues macht, höchstens einmal pro Minute',
      'ok.off': 'Gemerkt: Delta gibt jetzt keine Statusupdates.',
      'ok.ask': 'Gemerkt: Delta gibt jetzt nur auf Frage Statusupdates.',
      'ok.30s': 'Gemerkt: Delta gibt jetzt alle 30 Sekunden Statusupdates.',
      'ok.1min': 'Gemerkt: Delta gibt jetzt einmal pro Minute Statusupdates.',
      'ok.2min': 'Gemerkt: Delta gibt jetzt alle 2 Min Statusupdates.',
      'ok.5min': 'Gemerkt: Delta gibt jetzt alle 5 Min Statusupdates.',
      'ok.live': 'Gemerkt: Delta gibt jetzt laufend Statusupdates.' },
    en: { label: 'Delta status updates:', aria: 'How often Delta tells you what your AI is doing',
      off: 'Off', ask: 'On question', '30s': '30 s', '1min': '1 min', '2min': '2 min', '5min': '5 min', live: 'Live',
      offTitle: 'Delta does not say on its own what your AI is doing and does not ask it either',
      askTitle: 'Delta gives the status only when you ask',
      '30sTitle': 'Every 30 seconds Delta briefly sums up what is new with your AI',
      '1minTitle': 'Once a minute Delta briefly sums up what is new with your AI (default)',
      '2minTitle': 'Every 2 minutes Delta briefly sums up what is new with your AI',
      '5minTitle': 'Every 5 minutes Delta briefly sums up what is new with your AI',
      liveTitle: 'Delta speaks up as soon as your AI does something new, at most once a minute',
      'ok.off': 'Saved: Delta now gives no status updates.',
      'ok.ask': 'Saved: Delta now gives status updates only when asked.',
      'ok.30s': 'Saved: Delta now gives status updates every 30 seconds.',
      'ok.1min': 'Saved: Delta now gives status updates once a minute.',
      'ok.2min': 'Saved: Delta now gives status updates every 2 min.',
      'ok.5min': 'Saved: Delta now gives status updates every 5 min.',
      'ok.live': 'Saved: Delta now gives live status updates.' }
  }[LANG];
  var EN = {
    'Delta-Regeln': 'Delta rules',
    'Was Delta in jedem deiner Calls beachtet. Gilt ab dem nächsten Call.': 'What Delta keeps to in every one of your calls. Applies from your next call.',
    'Vorschläge der Agenten': 'Suggestions from your agents', 'Übernehmen': 'Accept', 'Ablehnen': 'Decline',
    'von {w}': 'from {w}', 'Statusupdates': 'Status updates', 'Noch nicht gewählt, es gilt der Standard.': 'Not chosen yet, the default applies.',
    'Aktive Regeln': 'Active rules',
    'Neue Regel': 'New rule', 'Hinzufügen': 'Add', 'Noch keine Regeln.': 'No rules yet.', 'Deaktiviert': 'Deactivated',
    'Deaktivieren': 'Deactivate', '{w} deaktivieren': 'Deactivate {w}', 'Wissen': 'Knowledge', 'Prompt-Zusatz': 'Prompt addition',
    '{n} aktiv': '{n} active', 'Hinzugefügt.': 'Added.', 'Deaktiviert.': 'Deactivated.', 'Übernommen.': 'Accepted.',
    'Abgelehnt.': 'Declined.', 'Schon in der Liste.': 'Already in the list.', 'Bitte eine Regel eingeben.': 'Please enter a rule.',
    'Inzwischen geändert, neu geladen. Bitte noch einmal.': 'Changed in the meantime, reloaded. Please try again.',
    'Nicht mehr da, neu geladen.': 'No longer there, reloaded.', 'Text zu lang.': 'Text too long.',
    'Bitte kurz warten.': 'Please wait a moment.', 'Bitte neu anmelden.': 'Please sign in again.',
    'Das hat nicht geklappt.': 'That did not work.'
  };
  var L = function (de) { return LANG === 'en' && EN[de] ? EN[de] : de; };
  var $ = function (id) { return document.getElementById(id); };
  var token = function () { try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; } };
  var state = { version: 0, stages: [] };

  // DOM nur über createElement + textContent
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }
  function btn(cls, text, act, id) {
    var b = el('button', cls, text);
    b.type = 'button';
    b.setAttribute('data-act', act);
    if (id) b.setAttribute('data-id', id);
    return b;
  }

  function api(method, path, body, withVersion) {
    var h = { 'X-Wallet-Token': token() };
    if (body !== undefined) h['Content-Type'] = 'application/json';
    if (withVersion) h['If-Match'] = String(state.version);
    return fetch(path, { method: method, headers: h, cache: 'no-store', body: body === undefined ? undefined : JSON.stringify(body) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { return { ok: r.ok, status: r.status, d: d || {} }; }); })
      .catch(function () { return { ok: false, status: 0, d: {} }; });
  }

  var CSS = '' +
    '#sec-delta .dl-row{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 0;min-width:0;}' +
    '#sec-delta .dl-txt{min-width:0;font-size:12.5px;overflow-wrap:anywhere;display:flex;align-items:baseline;gap:7px;flex-wrap:wrap;}' +
    '#sec-delta .dl-off .dl-txt{color:var(--vh-fg-3);text-decoration:line-through;text-decoration-color:var(--vh-fg-3);}' +
    '#sec-delta .dl-off .mk{opacity:.6;}' +
    '#sec-delta .dl-sug{display:flex;flex-direction:column;align-items:stretch;gap:8px;padding:8px 0;min-width:0;}' +
    '#sec-delta .dl-sug .wl .mk{margin-right:7px;}' +
    '#sec-delta .dl-takt{flex-wrap:wrap;}' +
    '#sec-delta .dl-takt button{flex:1 1 auto;min-width:0;padding:0 8px;white-space:nowrap;}' +
    '#sec-delta .x{appearance:none;font:inherit;width:36px;height:36px;border:0;border-radius:50%;background:transparent;color:var(--vh-fg-3);cursor:pointer;font-size:16px;line-height:1;flex:none;}' +
    '#sec-delta .x:hover{color:var(--vh-fg-0);background:var(--vh-btn-bg-hover);}' +
    '#sec-delta .x:focus-visible{outline:2px solid var(--vh-teal);outline-offset:1px;}' +
    '@media (max-width:560px){#sec-delta .dl-takt button{flex:1 1 calc(25% - 3px);white-space:normal;line-height:1.25;padding:4px 2px;}#sec-delta .dl-add .btn{flex:1 1 100%;}}';

  function setMsg(text, kind) { var m = $('delta-msg'); m.textContent = text || ''; m.className = 'status' + (kind ? ' ' + kind : ''); }

  function build(sec) {
    var hd = el('header');
    var h2 = el('h2', '', L('Delta-Regeln')); h2.id = 'h-delta';
    var pill = el('span', 'pill'); pill.id = 'delta-pill';
    hd.appendChild(h2); hd.appendChild(pill);
    sec.appendChild(hd);
    sec.appendChild(el('p', 'hint', L('Was Delta in jedem deiner Calls beachtet. Gilt ab dem nächsten Call.')));
    var msg = el('div', 'status'); msg.id = 'delta-msg'; msg.setAttribute('role', 'status'); msg.setAttribute('aria-live', 'polite');
    sec.appendChild(msg);

    // 1. Vorschläge der Agenten (nur wenn welche offen sind)
    var sug = el('div', 'field'); sug.id = 'delta-sug'; sug.hidden = true;
    sug.appendChild(el('div', 'sub-h', L('Vorschläge der Agenten')));
    var sugList = el('div', 'list'); sugList.id = 'delta-pending';
    sug.appendChild(sugList);
    sec.appendChild(sug);

    // 2. Takt
    var tk = el('div', 'field');
    var tl = el('span', 'lbl', TAKT.label); tl.id = 'l-delta-takt';
    var seg = el('div', 'seg dl-takt'); seg.id = 'delta-takt'; seg.setAttribute('role', 'group');
    seg.setAttribute('aria-labelledby', 'l-delta-takt'); seg.setAttribute('title', TAKT.aria);
    var tnote = el('p', 'hint'); tnote.id = 'delta-takt-note';
    tk.appendChild(tl); tk.appendChild(seg); tk.appendChild(tnote);
    sec.appendChild(tk);

    // 3. Regeln: anlegen, aktiv, darunter ausgegraut deaktiviert
    var rf = el('div', 'field');
    rf.appendChild(el('div', 'sub-h', L('Aktive Regeln')));
    var form = el('form', 'row dl-add'); form.id = 'delta-form'; form.noValidate = true;
    var inp = el('input'); inp.id = 'delta-in'; inp.type = 'text'; inp.autocomplete = 'off';
    inp.placeholder = L('Neue Regel'); inp.setAttribute('aria-label', L('Neue Regel'));
    var add = el('button', 'btn', L('Hinzufügen')); add.type = 'submit'; add.id = 'delta-add';
    form.appendChild(inp); form.appendChild(add);
    rf.appendChild(form);
    var list = el('div', 'list'); list.id = 'delta-rules';
    var empty = el('div', 'empty', L('Noch keine Regeln.')); empty.id = 'delta-empty'; empty.hidden = true;
    rf.appendChild(list); rf.appendChild(empty);
    var offH = el('div', 'sub-h', L('Deaktiviert')); offH.id = 'delta-off-h'; offH.hidden = true;
    var off = el('div', 'list'); off.id = 'delta-off';
    rf.appendChild(offH); rf.appendChild(off);
    sec.appendChild(rf);
  }

  function kindMark(kind) {
    if (kind === 'dauer') return el('span', 'mk mute', L('Wissen'));
    if (kind === 'prompt') return el('span', 'mk mute', L('Prompt-Zusatz'));
    if (kind === 'takt') return el('span', 'mk', L('Statusupdates'));
    return null;
  }

  function ruleRow(it) {
    var row = el('div', 'item dl-row' + (it.active ? '' : ' dl-off'));
    row.setAttribute('data-id', it.id);
    var txt = el('span', 'dl-txt');
    var mk = kindMark(it.kind);
    if (mk) txt.appendChild(mk);
    txt.appendChild(el('span', '', it.text));
    row.appendChild(txt);
    if (it.active) {
      var x = btn('x', '×', 'off', it.id);
      x.setAttribute('aria-label', L('{w} deaktivieren').replace('{w}', it.text));
      x.title = L('Deaktivieren');
      row.appendChild(x);
    }
    return row;
  }

  function paint(d) {
    state.version = d.version || 0;
    var takt = d.takt || {};
    state.stages = Array.isArray(takt.stages) ? takt.stages : [];
    var items = [].concat(Array.isArray(d.rules) ? d.rules : [], Array.isArray(d.dauer) ? d.dauer : [])
      .sort(function (a, b) { return (a.created_at || 0) - (b.created_at || 0); });
    var on = items.filter(function (i) { return i.active; });
    var offs = items.filter(function (i) { return !i.active; });
    $('delta-pill').textContent = L('{n} aktiv').replace('{n}', on.length);
    $('delta-rules').replaceChildren.apply($('delta-rules'), on.map(ruleRow));
    $('delta-empty').hidden = on.length > 0;
    $('delta-off').replaceChildren.apply($('delta-off'), offs.map(ruleRow));
    $('delta-off-h').hidden = offs.length === 0;

    var pend = Array.isArray(d.pending) ? d.pending : [];
    $('delta-sug').hidden = pend.length === 0;
    $('delta-pending').replaceChildren.apply($('delta-pending'), pend.map(function (p) {
      var row = el('div', 'item dl-sug'); row.setAttribute('data-id', p.id);
      var wl = el('div', 'wl');
      var mk = kindMark(p.kind);
      if (mk) wl.appendChild(mk);
      wl.appendChild(document.createTextNode(p.kind === 'takt' ? (TAKT[p.text] || p.text) : p.text));
      var by = p.proposed_by || (p.source && p.source.by) || '';
      if (by) wl.appendChild(el('small', '', L('von {w}').replace('{w}', by)));
      var acts = el('div', 'acts');
      acts.appendChild(btn('btn small primary', L('Übernehmen'), 'confirm', p.id));
      acts.appendChild(btn('btn small', L('Ablehnen'), 'reject', p.id));
      row.appendChild(wl); row.appendChild(acts);
      return row;
    }));

    var cur = takt.stage || null;
    $('delta-takt').replaceChildren.apply($('delta-takt'), state.stages.map(function (s) {
      var b = btn('', TAKT[s] || s, 'takt', s);
      b.setAttribute('aria-pressed', s === cur ? 'true' : 'false');
      if (TAKT[s + 'Title']) b.title = TAKT[s + 'Title'];
      return b;
    }));
    $('delta-takt-note').textContent = cur ? (TAKT[cur + 'Title'] || '') : L('Noch nicht gewählt, es gilt der Standard.');
  }

  function load() {
    return api('GET', BASE).then(function (r) { if (r.ok) paint(r.d); return r; });
  }

  // Fehler -> kurzer Satz; 409 Versionskonflikt und 404 laden neu
  function fail(r) {
    var code = (r.d && r.d.error) || '';
    if (code === 'version_conflict') { load(); setMsg(L('Inzwischen geändert, neu geladen. Bitte noch einmal.'), 'err'); return; }
    if (code === 'not_found') { load(); setMsg(L('Nicht mehr da, neu geladen.'), 'err'); return; }
    if (code === 'duplicate') { setMsg(L('Schon in der Liste.'), ''); return; }
    if (code === 'rate_limited' || r.status === 429) { setMsg(L('Bitte kurz warten.'), 'err'); return; }
    if (code === 'auth_missing' || r.status === 401) { setMsg(L('Bitte neu anmelden.'), 'err'); return; }
    if (code === 'invalid_value' && String(r.d.detail || '').indexOf('longer') >= 0) { setMsg(L('Text zu lang.'), 'err'); return; }
    setMsg(L('Das hat nicht geklappt.'), 'err');
  }

  function mount(sec) {
    var form = $('delta-form'), inp = $('delta-in'), add = $('delta-add');
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var t = inp.value.replace(/\s+/g, ' ').trim();
      if (!t) { setMsg(L('Bitte eine Regel eingeben.'), 'err'); inp.focus(); return; }
      add.disabled = true;
      api('POST', BASE + '/rules', { text: t, kind: 'rule' }, true).then(function (r) {
        add.disabled = false;
        if (!r.ok) { fail(r); return; }
        inp.value = '';
        load().then(function () { setMsg(L('Hinzugefügt.'), 'ok'); });
      });
    });
    sec.addEventListener('click', function (e) {
      var b = e.target.closest ? e.target.closest('button[data-act]') : null;
      if (!b || b.disabled) return;
      var act = b.getAttribute('data-act'), id = b.getAttribute('data-id');
      var req, okText;
      if (act === 'off') { req = api('DELETE', BASE + '/rules/' + encodeURIComponent(id), undefined, true); okText = L('Deaktiviert.'); }
      else if (act === 'confirm') { req = api('POST', BASE + '/pending/' + encodeURIComponent(id) + '/confirm'); okText = L('Übernommen.'); }
      else if (act === 'reject') { req = api('POST', BASE + '/pending/' + encodeURIComponent(id) + '/reject'); okText = L('Abgelehnt.'); }
      else if (act === 'takt') {
        if (b.getAttribute('aria-pressed') === 'true') return;
        req = api('PUT', BASE + '/takt', { stage: id }, true); okText = TAKT['ok.' + id] || '';
      } else return;
      b.disabled = true;
      req.then(function (r) {
        b.disabled = false;
        if (!r.ok) { fail(r); return; }
        load().then(function () { setMsg(okText, 'ok'); });
      });
    });
  }

  function init() {
    var main = $('view-main');
    if (!main || $('sec-delta') || !token()) return;
    api('GET', BASE).then(function (r) {
      if (!r.ok || $('sec-delta')) return;  // Gast/Fehler: Abschnitt bleibt weg (konto.js zeigt den Login)
      var st = document.createElement('style');
      st.textContent = CSS;
      document.head.appendChild(st);
      var sec = document.createElement('section');
      sec.className = 'panel'; sec.id = 'sec-delta'; sec.setAttribute('aria-labelledby', 'h-delta');
      build(sec);
      var before = $('sec-costs');
      if (before && before.parentNode === main) main.insertBefore(sec, before); else main.appendChild(sec);
      mount(sec);
      paint(r.d);
      if (location.hash === '#delta-regeln') setTimeout(function () { sec.scrollIntoView({ block: 'start' }); }, 0);
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
