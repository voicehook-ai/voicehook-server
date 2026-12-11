/* Kontoseite /account: Abschnitt "Verbundene Rechner" (Session Watcher, Produktentscheidung 28.10.2026), eigenständig
   wie konto-vocab.js. Hängt sich als Panel vor #sec-costs in #view-main. Liste: Name, zuletzt
   genutzt, "Trennen" (mit Rückfrage). Endpunkte: apps/agent/device_routes.py
   (GET /api/account/devices, DELETE /api/account/devices/{id}). Nur angemeldet. */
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
    'Verbundene Rechner': 'Connected computers',
    'Rechner, auf denen der Session Watcher von voicehook-agent läuft. Er meldet sich in jedem deiner Calls automatisch und bindet deine laufenden Sessions an. Neue Rechner verbindest du auf dem Rechner selbst, hier bestätigst du nichts.':
      'Computers running the voicehook-agent Session Watcher. It joins each of your calls automatically and connects your running sessions. You connect new computers on the computer itself, nothing to set up here.',
    'Noch keine Rechner verbunden.': 'No computers connected yet.', 'verbunden': 'connected', 'zuletzt genutzt': 'last used',
    'noch nie genutzt': 'never used', 'Trennen': 'Disconnect', 'Wirklich trennen?': 'Really disconnect?',
    'Getrennt.': 'Disconnected.', 'Das hat nicht geklappt.': 'That did not work.', 'Bitte kurz warten.': 'Please wait a moment.',
    '{n} Rechner': '{n} computers', '1 Rechner': '1 computer'
  };
  var L = function (de) { return LANG === 'en' && EN[de] ? EN[de] : de; };
  var $ = function (id) { return document.getElementById(id); };
  var token = function () { try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; } };
  var dtf = new Intl.DateTimeFormat(LANG === 'de' ? 'de-DE' : 'en-IE', { day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit' });
  function at(ts) { var n = Number(ts); return n > 0 ? dtf.format(new Date(n * 1000)) : ''; }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function api(method, path) {
    return fetch(path, { method: method, headers: { 'X-Wallet-Token': token() }, cache: 'no-store' })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { return { ok: r.ok, status: r.status, d: d || {} }; }); })
      .catch(function () { return { ok: false, status: 0, d: {} }; });
  }
  var CSS = '' +
    '#sec-devices .item .who{display:flex;flex-direction:column;gap:2px;min-width:0;}' +
    '#sec-devices .item .who b{font-weight:600;font-size:13px;overflow-wrap:anywhere;}' +
    '#sec-devices .item .meta{font-size:11px;color:var(--vh-fg-3);}' +
    '#sec-devices .item .btn{flex:none;}' +
    '#sec-devices .btn.warm{border-color:var(--vh-warm);color:var(--vh-warm);}';
  var HTML = '' +
    '<header><h2 id="h-devices">' + esc(L('Verbundene Rechner')) + '</h2><span class="pill" id="dev-pill"></span></header>' +
    '<p class="hint">' + esc(L('Rechner, auf denen der Session Watcher von voicehook-agent läuft. Er meldet sich in jedem deiner Calls automatisch und bindet deine laufenden Sessions an. Neue Rechner verbindest du auf dem Rechner selbst, hier bestätigst du nichts.')) + '</p>' +
    '<div class="status" id="dev-msg" role="status" aria-live="polite"></div>' +
    '<div class="list" id="dev-list"></div>';
  var cache = [], confirmId = null;
  function setMsg(text, kind) { var el = $('dev-msg'); el.textContent = text || ''; el.className = 'status' + (kind ? ' ' + kind : ''); }
  function paint() {
    $('dev-pill').textContent = cache.length === 1 ? L('1 Rechner') : L('{n} Rechner').replace('{n}', cache.length);
    var box = $('dev-list');
    if (!cache.length) { box.innerHTML = '<div class="empty">' + esc(L('Noch keine Rechner verbunden.')) + '</div>'; return; }
    box.innerHTML = cache.map(function (d) {
      var conf = confirmId === d.id;
      return '<div class="item"><span class="who"><b>' + esc(d.name) + '</b><span class="meta">' + esc(L('verbunden')) + ' ' + esc(at(d.created_at)) +
        ' · ' + esc(d.last_used ? L('zuletzt genutzt') + ' ' + at(d.last_used) : L('noch nie genutzt')) + '</span></span>' +
        '<button class="btn small' + (conf ? ' warm' : '') + '" type="button" data-did="' + esc(d.id) + '">' + esc(L(conf ? 'Wirklich trennen?' : 'Trennen')) + '</button></div>';
    }).join('');
  }
  function load() {
    return api('GET', '/api/account/devices').then(function (r) {
      if (!r.ok) return false;
      cache = Array.isArray(r.d.devices) ? r.d.devices : [];
      paint();
      return true;
    });
  }
  function init() {
    var main = $('view-main');
    if (!main || $('sec-devices') || !token()) return;
    api('GET', '/api/account/devices').then(function (r) {
      if (!r.ok || $('sec-devices')) return;
      var st = document.createElement('style'); st.textContent = CSS; document.head.appendChild(st);
      var sec = document.createElement('section');
      sec.className = 'panel'; sec.id = 'sec-devices'; sec.setAttribute('aria-labelledby', 'h-devices');
      sec.innerHTML = HTML;
      var before = $('sec-costs');
      if (before && before.parentNode === main) main.insertBefore(sec, before); else main.appendChild(sec);
      cache = Array.isArray(r.d.devices) ? r.d.devices : [];
      paint();
      $('dev-list').addEventListener('click', function (e) {
        var b = e.target.closest ? e.target.closest('[data-did]') : null; if (!b) return;
        var id = b.getAttribute('data-did');
        if (confirmId !== id) { confirmId = id; paint(); return; }
        confirmId = null; b.disabled = true;
        api('DELETE', '/api/account/devices/' + encodeURIComponent(id)).then(function (x) {
          setMsg(x.ok ? L('Getrennt.') : L(x.status === 429 ? 'Bitte kurz warten.' : 'Das hat nicht geklappt.'), x.ok ? 'ok' : 'err');
          load();
        });
      });
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
