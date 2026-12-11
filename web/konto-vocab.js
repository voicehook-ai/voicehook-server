/* Kontoseite /konto: Abschnitt "Vokabular" (Produktentscheidung 19.10.2026), eigenständiges Modul.
   Einbinden in konto.html mit <script src="/konto-vocab.js"></script> (nach konto.js); es
   hängt sich als eigenes Panel vor #sec-costs in #view-main (sonst ans Ende) und braucht
   sonst nichts von konto.js. Nur angemeldet: X-Wallet-Token aus localStorage 'vh-wallet-v1'.
   Endpunkte: apps/agent/vocab.py (GET/POST /api/me/vocab, POST /api/me/vocab/delete).
   Sprache wie konto.js: vh.lang, sonst ?lang=, sonst Browser; Deutsch ist der Grundtext. */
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
    'Vokabular': 'Vocabulary',
    'Wörter, die die Spracherkennung in deinen Calls kennen soll: Namen, Produkte, Fachbegriffe. Dein Agent im Call kann hier ergänzen, löschen kannst nur du.':
      'Words the speech recognition should know in your calls: names, products, jargon. Your agent can add to this during a call, only you can delete.',
    'Wort': 'Word', 'Wird oft falsch gehört als (optional)': 'Often misheard as (optional)',
    'z. B. Trello': 'e.g. Trello', 'z. B. Erzähli': 'e.g. Erzähli', 'Hinzufügen': 'Add',
    'Wörter': 'Words', 'Korrekturen': 'Corrections', 'Noch keine Wörter.': 'No words yet.',
    'Noch keine Korrekturen.': 'No corrections yet.', 'Löschen': 'Delete', 'wird zu': 'becomes',
    'Hinzugefügt.': 'Added.', 'Schon in der Liste.': 'Already in the list.', 'Gelöscht.': 'Deleted.',
    'Bitte ein Wort eingeben.': 'Please enter a word.', 'Höchstens 50 Zeichen.': 'At most 50 characters.',
    'Falsch und richtig sind gleich.': 'Wrong and right are the same.', 'Liste ist voll.': 'The list is full.',
    'Bitte kurz warten.': 'Please wait a moment.', 'Das hat nicht geklappt.': 'That did not work.',
    'Gilt ab dem nächsten Call.': 'Applies from your next call.',
    '{n} Wörter': '{n} words', '1 Wort': '1 word', '{w} löschen': 'Delete {w}'
  };
  var L = function (de) { return LANG === 'en' && EN[de] ? EN[de] : de; };
  var TERM_MAX = 50;
  var $ = function (id) { return document.getElementById(id); };
  var token = function () { try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; } };
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }

  function api(method, path, body) {
    var h = { 'X-Wallet-Token': token() };
    if (body !== undefined) h['Content-Type'] = 'application/json';
    return fetch(path, { method: method, headers: h, cache: 'no-store', body: body === undefined ? undefined : JSON.stringify(body) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { return { ok: r.ok, status: r.status, d: d || {} }; }); })
      .catch(function () { return { ok: false, status: 0, d: {} }; });
  }

  var CSS = '' +
    '#sec-vocab .vc-form{display:grid;grid-template-columns:1fr 1fr auto;gap:8px;align-items:end;}' +
    '#sec-vocab .vc-form input{width:100%;}' +
    '#sec-vocab .chips{display:flex;flex-wrap:wrap;gap:6px;}' +
    '#sec-vocab .chip{display:inline-flex;align-items:center;gap:2px;min-height:36px;padding:0 2px 0 12px;border:1px solid var(--vh-btn-border-hov);border-radius:999px;font-size:12.5px;max-width:100%;}' +
    '#sec-vocab .chip span{overflow-wrap:anywhere;}' +
    '#sec-vocab .x{appearance:none;font:inherit;width:32px;height:32px;border:0;border-radius:50%;background:transparent;color:var(--vh-fg-3);cursor:pointer;font-size:16px;line-height:1;flex:none;}' +
    '#sec-vocab .x:hover{color:var(--vh-fg-0);background:var(--vh-btn-bg-hover);}' +
    '#sec-vocab .x:focus-visible{outline:2px solid var(--vh-teal);outline-offset:1px;}' +
    '#sec-vocab .fix{display:flex;align-items:center;gap:8px;min-width:0;font-size:12.5px;}' +
    '#sec-vocab .fix .w{color:var(--vh-fg-2);text-decoration:line-through;text-decoration-color:var(--vh-fg-3);overflow-wrap:anywhere;}' +
    '#sec-vocab .fix .a{color:var(--vh-fg-3);flex:none;}' +
    '#sec-vocab .fix .r{overflow-wrap:anywhere;}' +
    '#sec-vocab .list .item{padding:4px 0;}' +
    '@media (max-width:560px){#sec-vocab .vc-form{grid-template-columns:1fr;}#sec-vocab .vc-form .btn{width:100%;}}';

  var HTML = '' +
    '<header><h2 id="h-vocab">' + esc(L('Vokabular')) + '</h2><span class="pill" id="vocab-pill"></span></header>' +
    '<p class="hint">' + esc(L('Wörter, die die Spracherkennung in deinen Calls kennen soll: Namen, Produkte, Fachbegriffe. Dein Agent im Call kann hier ergänzen, löschen kannst nur du.')) + '</p>' +
    '<form class="vc-form" id="vocab-form" novalidate>' +
      '<label class="field"><span class="lbl">' + esc(L('Wort')) + '</span>' +
        '<input id="vocab-term" type="text" maxlength="' + TERM_MAX + '" autocomplete="off" spellcheck="false" placeholder="' + esc(L('z. B. Trello')) + '"></label>' +
      '<label class="field"><span class="lbl">' + esc(L('Wird oft falsch gehört als (optional)')) + '</span>' +
        '<input id="vocab-wrong" type="text" maxlength="' + TERM_MAX + '" autocomplete="off" spellcheck="false" placeholder="' + esc(L('z. B. Erzähli')) + '"></label>' +
      '<button class="btn" type="submit" id="vocab-add">' + esc(L('Hinzufügen')) + '</button>' +
    '</form>' +
    '<div class="status" id="vocab-msg" role="status" aria-live="polite"></div>' +
    '<div class="sub-h">' + esc(L('Wörter')) + '</div>' +
    '<div class="chips" id="vocab-terms"></div>' +
    '<div class="empty" id="vocab-terms-empty" hidden>' + esc(L('Noch keine Wörter.')) + '</div>' +
    '<div class="sub-h">' + esc(L('Korrekturen')) + '</div>' +
    '<div class="list" id="vocab-fixes"></div>' +
    '<div class="empty" id="vocab-fixes-empty" hidden>' + esc(L('Noch keine Korrekturen.')) + '</div>';

  function setMsg(text, kind) { var el = $('vocab-msg'); el.textContent = text || ''; el.className = 'status' + (kind ? ' ' + kind : ''); }

  function paint(d) {
    var terms = Array.isArray(d.terms) ? d.terms : [];
    var fixes = Array.isArray(d.fixes) ? d.fixes : [];
    $('vocab-pill').textContent = terms.length === 1 ? L('1 Wort') : L('{n} Wörter').replace('{n}', terms.length);
    $('vocab-terms').innerHTML = terms.map(function (t) {
      return '<span class="chip"><span>' + esc(t) + '</span><button class="x" type="button" data-term="' + esc(t) +
        '" aria-label="' + esc(L('{w} löschen').replace('{w}', t)) + '" title="' + esc(L('Löschen')) + '">&times;</button></span>';
    }).join('');
    $('vocab-terms-empty').hidden = terms.length > 0;
    $('vocab-fixes').innerHTML = fixes.map(function (f) {
      return '<div class="item"><span class="fix"><span class="w">' + esc(f.wrong) + '</span><span class="a" aria-label="' + esc(L('wird zu')) +
        '">&rarr;</span><span class="r">' + esc(f.right) + '</span></span><button class="x" type="button" data-wrong="' + esc(f.wrong) +
        '" aria-label="' + esc(L('{w} löschen').replace('{w}', f.wrong + ' → ' + f.right)) + '" title="' + esc(L('Löschen')) + '">&times;</button></div>';
    }).join('');
    $('vocab-fixes-empty').hidden = fixes.length > 0;
  }

  function errText(r) {
    if (r.status === 429) return L('Bitte kurz warten.');
    var det = String((r.d && r.d.detail) || '');
    if (r.status === 422 && det.indexOf('too many') === 0) return L('Liste ist voll.');
    if (r.status === 422 && det.indexOf('wrong equals right') >= 0) return L('Falsch und richtig sind gleich.');
    if (r.status === 422 && det.indexOf('too long') >= 0) return L('Höchstens 50 Zeichen.');
    return L('Das hat nicht geklappt.');
  }

  function mount(sec) {
    var form = $('vocab-form'), term = $('vocab-term'), wrong = $('vocab-wrong'), btn = $('vocab-add');
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var t = term.value.replace(/\s+/g, ' ').trim(), w = wrong.value.replace(/\s+/g, ' ').trim();
      if (!t) { setMsg(L('Bitte ein Wort eingeben.'), 'err'); term.focus(); return; }
      if (t.length > TERM_MAX || w.length > TERM_MAX) { setMsg(L('Höchstens 50 Zeichen.'), 'err'); return; }
      if (w && w.toLowerCase() === t.toLowerCase()) { setMsg(L('Falsch und richtig sind gleich.'), 'err'); wrong.focus(); return; }
      btn.disabled = true;
      api('POST', '/api/me/vocab', w ? { fixes: [{ wrong: w, right: t }] } : { terms: [t] }).then(function (r) {
        btn.disabled = false;
        if (!r.ok) { setMsg(errText(r), 'err'); return; }
        paint(r.d);
        var a = r.d.added || {};
        var any = (a.terms || 0) + (a.fixes || 0) > 0;
        setMsg(any ? L('Hinzugefügt.') + ' ' + L('Gilt ab dem nächsten Call.') : L('Schon in der Liste.'), any ? 'ok' : '');
        if (any) { term.value = ''; wrong.value = ''; term.focus(); }
      });
    });
    sec.addEventListener('click', function (e) {
      var b = e.target.closest ? e.target.closest('button.x') : null;
      if (!b) return;
      var body = b.hasAttribute('data-term') ? { terms: [b.getAttribute('data-term')] } : { fixes: [b.getAttribute('data-wrong')] };
      b.disabled = true;
      api('POST', '/api/me/vocab/delete', body).then(function (r) {
        if (!r.ok) { b.disabled = false; setMsg(errText(r), 'err'); return; }
        paint(r.d);
        setMsg(L('Gelöscht.'), 'ok');
      });
    });
  }

  function init() {
    var main = $('view-main');
    if (!main || $('sec-vocab') || !token()) return;
    api('GET', '/api/me/vocab').then(function (r) {
      if (!r.ok || $('sec-vocab')) return;  // Gast/Fehler: Abschnitt bleibt weg (konto.js zeigt den Login)
      var st = document.createElement('style');
      st.textContent = CSS;
      document.head.appendChild(st);
      var sec = document.createElement('section');
      sec.className = 'panel'; sec.id = 'sec-vocab'; sec.setAttribute('aria-labelledby', 'h-vocab');
      sec.innerHTML = HTML;
      var before = $('sec-costs');
      if (before && before.parentNode === main) main.insertBefore(sec, before); else main.appendChild(sec);
      mount(sec);
      paint(r.d);
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
