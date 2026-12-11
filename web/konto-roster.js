/* Kontoseite /account: Abschnitt "Wer ist wofür zuständig" (Zuständigkeits-Roster, Trello XXXXXXXX, Skizze mit
   Team 22.11.), eigenständig wie konto-devices.js. Hängt sich als Panel vor #sec-costs in #view-main.
   Je Zeile: Name, Zuständigkeit, Herkunft (aus dem Namen / vom Agenten / von dir), zuletzt im Call.
   Bearbeiten direkt in der Zeile: Ändern -> Feld (vorausgefüllt) -> Speichern; Abbrechen oder Esc bricht ab.
   Kein Löschen, kein Anlegen von Hand (Zeilen entstehen beim ersten Join eines eigenen Agenten; Gäste nie,
   roster.note_seen nimmt nur is_owner_agent). Endpunkte: apps/agent/roster_routes.py
   (GET /api/account/roster, PUT /api/account/roster/{name}). Nur angemeldet. */
(function () {
  'use strict';
  var TOKEN_KEY = 'vh-wallet-v1';
  var MAX = 1500;   // = roster_routes.AREAS_MAX; darüber lehnt der Server ab (422), nie gekürzt
  var LANG = (function () {
    var ok = function (v) { v = String(v || '').toLowerCase(); return v === 'de' || v === 'en' ? v : ''; };
    var v = '';
    try { v = ok(localStorage.getItem('vh.lang')); } catch (e) {}
    if (!v) try { v = ok(new URLSearchParams(location.search).get('lang')); } catch (e) {}
    return v || ((navigator.language || 'de').toLowerCase().indexOf('de') === 0 ? 'de' : 'en');
  })();
  var EN = {
    'Wer ist wofür zuständig': 'Who is in charge of what',
    'Delta kennt diese Liste in jedem Call, auch für Agenten, die gerade nicht dabei sind. Ein Agent steht hier nach seinem ersten Call.':
      'Delta knows this list in every call, also for agents that are not in it. An agent shows up here after its first call.',
    'Noch kein Agent war in einem Call. Sobald einer beitritt, steht er hier.': 'No agent has been in a call yet. As soon as one joins, it shows up here.',
    'aus dem Namen': 'from the name', 'vom Agenten': 'by the agent', 'von dir': 'by you',
    'zuletzt im Call am': 'last in a call on', 'noch nie im Call': 'never in a call', 'Ändern': 'Edit',
    'Speichern': 'Save', 'Abbrechen': 'Cancel', 'Zuständig für': 'In charge of', 'Gespeichert.': 'Saved.',
    'Bitte etwas eintragen.': 'Please enter something.', 'Das hat nicht geklappt.': 'That did not work.',
    'Bitte kurz warten.': 'Please wait a moment.', 'zu lang, höchstens {max} Zeichen': 'too long, at most {max} characters',
    '{n} Agenten': '{n} agents', '1 Agent': '1 agent'
  };
  var L = function (de) { return LANG === 'en' && EN[de] ? EN[de] : de; };
  var SRC = { auto: 'aus dem Namen', agent: 'vom Agenten', owner: 'von dir' };
  var $ = function (id) { return document.getElementById(id); };
  var token = function () { try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; } };
  var dtf = new Intl.DateTimeFormat(LANG === 'de' ? 'de-DE' : 'en-IE', { day: '2-digit', month: '2-digit', year: '2-digit' });
  function day(ts) { var n = Number(ts); return n > 0 ? dtf.format(new Date(n * 1000)) : ''; }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function api(method, path, body) {
    var h = { 'X-Wallet-Token': token() };
    if (body !== undefined) h['Content-Type'] = 'application/json';
    return fetch(path, { method: method, headers: h, cache: 'no-store', body: body === undefined ? undefined : JSON.stringify(body) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { return { ok: r.ok, status: r.status, d: d || {} }; }); })
      .catch(function () { return { ok: false, status: 0, d: {} }; });
  }
  var CSS = '' +
    '#sec-roster .item{align-items:flex-start;}' +
    '#sec-roster .item .who{display:flex;flex-direction:column;gap:4px;min-width:0;flex:1 1 auto;}' +
    '#sec-roster .item .who b{font-weight:600;font-size:13px;overflow-wrap:anywhere;display:flex;gap:8px;align-items:center;flex-wrap:wrap;}' +
    '#sec-roster .item .areas{font-size:13px;color:var(--vh-fg-0);overflow-wrap:anywhere;}' +
    '#sec-roster .item .meta{font-size:11px;color:var(--vh-fg-3);}' +
    '#sec-roster .item .btn{flex:none;}' +
    '#sec-roster .edit{display:flex;flex-direction:column;gap:6px;width:100%;}' +
    '#sec-roster .edit .row > input{flex:1 1 220px;}' +
    '#sec-roster .edit .count{font-size:11px;color:var(--vh-warm);}' +
    // Handy (Team 22.11.): Feld über die ganze Breite, darunter Speichern und Abbrechen nebeneinander
    '@media (max-width:560px){#sec-roster .edit .row > input{flex:1 1 100%;}#sec-roster .edit .row > .btn{flex:1 1 0;}}';
  var HTML = '' +
    '<header><h2 id="h-roster">' + esc(L('Wer ist wofür zuständig')) + '</h2><span class="pill" id="ro-pill"></span></header>' +
    '<p class="hint">' + esc(L('Delta kennt diese Liste in jedem Call, auch für Agenten, die gerade nicht dabei sind. Ein Agent steht hier nach seinem ersten Call.')) + '</p>' +
    '<div class="status" id="ro-msg" role="status" aria-live="polite"></div>' +
    '<div class="list" id="ro-list"></div>';
  var cache = [], editing = null, busy = false;
  function setMsg(text, kind) { var el = $('ro-msg'); el.textContent = text || ''; el.className = 'status' + (kind ? ' ' + kind : ''); }
  function sorted() {
    return cache.slice().sort(function (a, b) {
      return (Number(b.last_seen) || 0) - (Number(a.last_seen) || 0) || String(a.name).localeCompare(String(b.name));
    });
  }
  // Zeichen wie der Server (Python len = Codepunkte, Team 22.11.), nicht UTF-16-Einheiten
  function chars(v) { return [...String(v)].length; }
  function tooLong(v) { return chars(v) > MAX; }
  function countText(v) { return L('zu lang, höchstens {max} Zeichen').replace('{max}', MAX) + ' (' + chars(v) + ' / ' + MAX + ')'; }
  function paint() {
    $('ro-pill').textContent = cache.length === 1 ? L('1 Agent') : L('{n} Agenten').replace('{n}', cache.length);
    var box = $('ro-list');
    if (!cache.length) { box.innerHTML = '<div class="empty">' + esc(L('Noch kein Agent war in einem Call. Sobald einer beitritt, steht er hier.')) + '</div>'; return; }
    box.innerHTML = sorted().map(function (r) {
      var seen = day(r.last_seen);
      var head = '<b>' + esc(r.name) + ' <span class="pill' + (r.source === 'owner' ? ' ok' : '') + '">' + esc(L(SRC[r.source] || SRC.auto)) + '</span></b>';
      var meta = '<span class="meta">' + esc(seen ? L('zuletzt im Call am') + ' ' + seen : L('noch nie im Call')) + '</span>';
      if (editing === r.name) {
        return '<div class="item"><div class="edit">' + head +
          '<div class="row"><input type="text" id="ro-in" autocomplete="off" aria-label="' + esc(L('Zuständig für') + ': ' + r.name) + '" value="' + esc(r.areas) + '">' +
          '<button class="btn primary small" type="button" data-act="save">' + esc(L('Speichern')) + '</button>' +
          '<button class="btn small" type="button" data-act="cancel">' + esc(L('Abbrechen')) + '</button></div>' +
          '<span class="count" id="ro-count" aria-live="polite"' + (tooLong(r.areas || '') ? '' : ' hidden') + '>' + esc(countText(r.areas || '')) + '</span>' +
          meta + '</div></div>';
      }
      return '<div class="item"><span class="who">' + head + '<span class="areas">' + esc(r.areas) + '</span>' + meta + '</span>' +
        '<button class="btn small" type="button" data-edit="' + esc(r.name) + '">' + esc(L('Ändern')) + '</button></div>';
    }).join('');
    var inp = $('ro-in');
    if (inp) { inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); onInput(); }
  }
  function onInput() {
    var inp = $('ro-in'), c = $('ro-count'); if (!inp || !c) return;
    var long = tooLong(inp.value);
    c.hidden = !long; c.textContent = long ? countText(inp.value) : '';
    var sv = document.querySelector('#ro-list [data-act="save"]'); if (sv) sv.disabled = long || busy;
  }
  function cancel() { editing = null; paint(); }
  function save() {
    var inp = $('ro-in'); if (!inp || busy) return;
    var v = inp.value.split(/\s+/).join(' ').trim();
    if (!v) { setMsg(L('Bitte etwas eintragen.'), 'err'); return; }
    if (tooLong(v)) { onInput(); return; }
    var name = editing; busy = true; onInput();
    api('PUT', '/api/account/roster/' + encodeURIComponent(name), { areas: v }).then(function (x) {
      busy = false;
      if (!x.ok) {
        setMsg(x.status === 429 ? L('Bitte kurz warten.') : (x.status === 422 && tooLong(v) ? countText(v) : L('Das hat nicht geklappt.')), 'err');
        onInput(); return;
      }
      editing = null; setMsg(L('Gespeichert.'), 'ok'); load();
    });
  }
  function load() {
    return api('GET', '/api/account/roster').then(function (r) {
      if (!r.ok) return false;
      cache = Array.isArray(r.d.roster) ? r.d.roster : [];
      paint();
      return true;
    });
  }
  function init() {
    var main = $('view-main');
    if (!main || $('sec-roster') || !token()) return;
    api('GET', '/api/account/roster').then(function (r) {
      if (!r.ok || $('sec-roster')) return;
      var st = document.createElement('style'); st.textContent = CSS; document.head.appendChild(st);
      var sec = document.createElement('section');
      sec.className = 'panel'; sec.id = 'sec-roster'; sec.setAttribute('aria-labelledby', 'h-roster');
      sec.innerHTML = HTML;
      var before = $('sec-costs');
      if (before && before.parentNode === main) main.insertBefore(sec, before); else main.appendChild(sec);
      cache = Array.isArray(r.d.roster) ? r.d.roster : [];
      paint();
      var list = $('ro-list');
      list.addEventListener('click', function (e) {
        var t = e.target.closest ? e.target.closest('button') : null; if (!t) return;
        if (t.hasAttribute('data-edit')) { editing = t.getAttribute('data-edit'); setMsg(''); paint(); return; }
        if (t.getAttribute('data-act') === 'cancel') cancel();
        if (t.getAttribute('data-act') === 'save') save();
      });
      list.addEventListener('input', function (e) { if (e.target && e.target.id === 'ro-in') onInput(); });
      list.addEventListener('keydown', function (e) {
        if (!e.target || e.target.id !== 'ro-in') return;
        if (e.key === 'Escape') { e.preventDefault(); cancel(); }
        if (e.key === 'Enter') { e.preventDefault(); save(); }
      });
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
