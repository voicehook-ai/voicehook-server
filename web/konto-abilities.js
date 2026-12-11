/* Kontoseite /account: Abschnitt "Was Delta über deine Agenten weiß" (Produktentscheidung 27.10.2026), eigenständiges Modul.
   Einbinden mit <script src="/konto-abilities.js"></script> nach konto-vocab.js; hängt sich als eigenes Panel
   vor #sec-costs in #view-main. Nur angemeldet: X-Wallet-Token aus localStorage 'vh-wallet-v1'.
   Endpunkte: apps/agent/account_abilities.py (GET /api/me/abilities, POST /api/me/abilities/delete).
   Keine Gesprächsinhalte: nur Agent-Name + kurze Fähigkeit + Datum. Sprache wie konto-vocab.js. */
(function () {
  'use strict';
  var TOKEN_KEY = 'vh-wallet-v1';
  var LANG = (function () {
    var ok = function (v) { v = String(v || '').toLowerCase(); return v === 'de' || v === 'en' ? v : ''; };
    var v = '';
    try { v = ok(localStorage.getItem('vh.lang')); } catch (e) {}
    if (!v) try { v = ok(new URLSearchParams(location.search).get('lang')); } catch (e) {}
    return v || ((navigator.language || 'de').toLowerCase().indexOf('de') === 0 ? 'de' : 'en');
  })();
  var EN = {
    'Was Delta über deine Agenten weiß': 'What Delta knows about your agents',
    'Delta merkt sich, was deine Agenten können (z. B. „steuert deinen Browser“), und weiß es im nächsten Call sofort. Gespeichert wird nur Agent-Name, Fähigkeit und Datum, keine Gespräche. Einträge verfallen nach 90 Tagen ohne Erwähnung.':
      'Delta remembers what your agents can do (e.g. "controls your browser") and knows it right away in your next call. Only agent name, ability and date are stored, no conversations. Entries expire after 90 days without a mention.',
    'Noch nichts gemerkt.': 'Nothing remembered yet.', 'Löschen': 'Delete', 'Gelöscht.': 'Deleted.',
    'Bitte kurz warten.': 'Please wait a moment.', 'Das hat nicht geklappt.': 'That did not work.',
    'zuletzt': 'last seen', '{w} löschen': 'Delete {w}', '{n} Einträge': '{n} entries', '1 Eintrag': '1 entry',
    'vom Agenten gemeldet': 'reported by the agent'
  };
  var L = function (de) { return LANG === 'en' && EN[de] ? EN[de] : de; };
  var $ = function (id) { return document.getElementById(id); };
  var token = function () { try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; } };
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function day(iso) {
    var d = String(iso || '').slice(0, 10);
    if (d.length !== 10) return '';
    return LANG === 'en' ? d : d.slice(8, 10) + '.' + d.slice(5, 7) + '.' + d.slice(0, 4);
  }

  function api(method, path, body) {
    var h = { 'X-Wallet-Token': token() };
    if (body !== undefined) h['Content-Type'] = 'application/json';
    return fetch(path, { method: method, headers: h, cache: 'no-store', body: body === undefined ? undefined : JSON.stringify(body) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { return { ok: r.ok, status: r.status, d: d || {} }; }); })
      .catch(function () { return { ok: false, status: 0, d: {} }; });
  }

  var CSS = '' +
    '#sec-abilities .ab-row{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 0;min-width:0;}' +
    '#sec-abilities .ab-txt{min-width:0;font-size:12.5px;overflow-wrap:anywhere;}' +
    '#sec-abilities .ab-txt b{font-weight:600;}' +
    '#sec-abilities .ab-meta{display:block;color:var(--vh-fg-3);font-size:11px;}' +
    '#sec-abilities .x{appearance:none;font:inherit;width:36px;height:36px;border:0;border-radius:50%;background:transparent;color:var(--vh-fg-3);cursor:pointer;font-size:16px;line-height:1;flex:none;}' +
    '#sec-abilities .x:hover{color:var(--vh-fg-0);background:var(--vh-btn-bg-hover);}' +
    '#sec-abilities .x:focus-visible{outline:2px solid var(--vh-teal);outline-offset:1px;}';

  var HTML = '' +
    '<header><h2 id="h-abilities">' + esc(L('Was Delta über deine Agenten weiß')) + '</h2><span class="pill" id="abilities-pill"></span></header>' +
    '<p class="hint">' + esc(L('Delta merkt sich, was deine Agenten können (z. B. „steuert deinen Browser“), und weiß es im nächsten Call sofort. Gespeichert wird nur Agent-Name, Fähigkeit und Datum, keine Gespräche. Einträge verfallen nach 90 Tagen ohne Erwähnung.')) + '</p>' +
    '<div class="status" id="abilities-msg" role="status" aria-live="polite"></div>' +
    '<div class="list" id="abilities-list"></div>' +
    '<div class="empty" id="abilities-empty" hidden>' + esc(L('Noch nichts gemerkt.')) + '</div>';

  function setMsg(text, kind) { var el = $('abilities-msg'); el.textContent = text || ''; el.className = 'status' + (kind ? ' ' + kind : ''); }

  function paint(d) {
    var items = Array.isArray(d.items) ? d.items : [];
    $('abilities-pill').textContent = items.length === 1 ? L('1 Eintrag') : L('{n} Einträge').replace('{n}', items.length);
    $('abilities-list').innerHTML = items.map(function (i) {
      var label = i.who + ': ' + i.ability;
      return '<div class="item ab-row"><span class="ab-txt"><b>' + esc(i.who) + '</b>: ' + esc(i.ability) +
        '<span class="ab-meta">' + esc(L('zuletzt')) + ' ' + esc(day(i.last_seen)) +
        (i.source === 'declared' ? ' · ' + esc(L('vom Agenten gemeldet')) : '') + '</span></span>' +
        '<button class="x" type="button" data-id="' + esc(i.id) + '" aria-label="' + esc(L('{w} löschen').replace('{w}', label)) +
        '" title="' + esc(L('Löschen')) + '">&times;</button></div>';
    }).join('');
    $('abilities-empty').hidden = items.length > 0;
  }

  function mount(sec) {
    sec.addEventListener('click', function (e) {
      var b = e.target.closest ? e.target.closest('button.x') : null;
      if (!b) return;
      b.disabled = true;
      api('POST', '/api/me/abilities/delete', { ids: [parseInt(b.getAttribute('data-id'), 10)] }).then(function (r) {
        if (!r.ok) { b.disabled = false; setMsg(r.status === 429 ? L('Bitte kurz warten.') : L('Das hat nicht geklappt.'), 'err'); return; }
        paint(r.d);
        setMsg(L('Gelöscht.'), 'ok');
      });
    });
  }

  function init() {
    var main = $('view-main');
    if (!main || $('sec-abilities') || !token()) return;
    api('GET', '/api/me/abilities').then(function (r) {
      if (!r.ok || $('sec-abilities')) return;  // Gast/Fehler: Abschnitt bleibt weg
      var st = document.createElement('style');
      st.textContent = CSS;
      document.head.appendChild(st);
      var sec = document.createElement('section');
      sec.className = 'panel'; sec.id = 'sec-abilities'; sec.setAttribute('aria-labelledby', 'h-abilities');
      sec.innerHTML = HTML;
      var before = $('sec-costs');
      if (before && before.parentNode === main) main.insertBefore(sec, before); else main.appendChild(sec);
      mount(sec);
      paint(r.d);
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
