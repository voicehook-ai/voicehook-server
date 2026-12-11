/* Admin-Funnel (23.10.): GET /api/admin/funnel -> Block "durations" als Tabelle.
   Der Admin-Schlüssel steht nur im Eingabefeld dieser Seite (Bearer-Header), nie in URL,
   Cookie oder localStorage. Nur Anzahlen und Dauern, keine Räume, keine Konten. */
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var ICON_MOON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>';
  var ICON_SUN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>';
  var btnTheme = $('btn-theme');
  function paintTheme() { btnTheme.innerHTML = document.body.classList.contains('theme-light') ? ICON_SUN : ICON_MOON; }
  btnTheme.addEventListener('click', function () {
    var light = document.body.classList.toggle('theme-light');
    try { localStorage.setItem('vh-theme-v1', light ? 'light' : 'dark'); } catch (e) {}
    paintTheme();
  });
  paintTheme();

  var NAMES = {
    landing: 'Landing', call_started: 'Call gestartet', setup_invite: 'Einrichtung/Einladung kopiert',
    agent_joined: 'Agent beigetreten', call_1min_agent: '1 Min mit Agent', login: 'Login/Signup', topup: 'Aufladung'
  };
  var data = null;
  var y = new Date(Date.now() - 86400000);
  $('day').value = y.toISOString().slice(0, 10);

  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function dur(s) {   // kompakt: 45 s, 1:05 min, 2:10 h, 3 d 4 h
    if (s == null) return '<span class="muted">-</span>';
    s = Math.round(Number(s) || 0);
    var p2 = function (n) { return (n < 10 ? '0' : '') + n; };
    if (s < 60) return s + ' s';
    if (s < 3600) return Math.floor(s / 60) + ':' + p2(s % 60) + ' min';
    if (s < 86400) return Math.floor(s / 3600) + ':' + p2(Math.floor((s % 3600) / 60)) + ' h';
    return Math.floor(s / 86400) + ' d ' + Math.floor((s % 86400) / 3600) + ' h';
  }
  function pct(r) { return r == null ? '<span class="muted">-</span>' : Math.round(r * 100) + ' %'; }
  function setMsg(t, kind) { var el = $('msg'); el.textContent = t || ''; el.className = 'status' + (kind ? ' ' + kind : ''); }

  function render() {
    var d = data && data.durations;
    if (!d) return;
    var src = $('src').value, pv = data.page_views_by_group, hs = data.home_from_subpage_referrer;
    var rows = [];
    Object.keys(d.transitions).forEach(function (k) {
      var t = d.transitions[k];
      var v = src ? (t.by_source && t.by_source[src]) : t;
      var parts = k.split('->');
      var label = esc(NAMES[parts[0]] || parts[0]) + ' <span class="to">&rarr; ' + esc(NAMES[parts[1]] || parts[1]) + '</span>';
      if (!v) v = { n: 0, base: 0, n_timed: 0, median_s: null, p75_s: null, drop_rate: null };
      var hi = v.drop_rate != null && v.drop_rate >= 0.5 ? ' hi' : '';
      rows.push('<tr><td class="step">' + label + '</td>' +
        '<td class="num" data-l="n / Basis">' + v.n + ' / ' + v.base + '</td>' +
        '<td class="num" data-l="Median">' + dur(v.median_s) + (v.n_timed ? ' <span class="muted">(' + v.n_timed + ')</span>' : '') + '</td>' +
        '<td class="num" data-l="p75">' + dur(v.p75_s) + '</td>' +
        '<td class="num drop' + hi + '" data-l="Abbruch">' + pct(v.drop_rate) + '</td></tr>');
    });
    $('rows').innerHTML = rows.join('');
    $('range').textContent = d.from === d.to ? d.to : d.from + ' bis ' + d.to;
    $('meta').textContent = d.rooms + ' Räume, ' + d.signups + ' Signups, Landing-Zahlen aus ' +
      (d.landing_days == null ? 0 : d.landing_days) + ' von ' + d.days + ' Tagen' +
      ', Aufladungen nicht zugeordnet: ' + (d.topups_unassigned || 0) + (src ? ', Quelle ' + src : ', alle Quellen') +
      // PR B: Summe über Tage mit verschiedenen Landing-Zählregeln sichtbar machen (home-v1 nur "/")
      (d.landing_rules && d.landing_rules.length > 1 ? '. Achtung: Zählregeln gemischt (' + d.landing_rules.join(', ') + ')' : '') +
      (pv ? '. Unterseiten (Browser, Tag ' + data.day + '): ' + Object.keys(pv).map(function (g) { return g + ' ' + pv[g]; }).join(', ') +
        // Deckel sichtbar (Prüfung #1010): zusammengefasst als "(weitere)" in page_views
        (data.page_views_hosts_folded ? ', ' + data.page_views_hosts_folded + ' Referrer-Hosts unter (weitere)' : '') +
        (data.page_views_campaigns_folded ? ', ' + data.page_views_campaigns_folded + ' Kampagnen unter (weitere)' : '') : '') +
      (hs ? '. Unterseite -> Startseite: ' + Object.keys(hs).map(function (g) { return g + ' ' + hs[g]; }).join(', ') : '');
    $('res').hidden = false;
  }

  function fillSources() {
    var d = data && data.durations, sel = $('src'), keep = sel.value, seen = {};
    if (!d) return;
    Object.keys(d.transitions).forEach(function (k) { Object.keys(d.transitions[k].by_source || {}).forEach(function (s) { seen[s] = 1; }); });
    sel.innerHTML = '<option value="">Alle Quellen</option>' + Object.keys(seen).sort().map(function (s) {
      return '<option value="' + esc(s) + '">' + esc(s) + '</option>';
    }).join('');
    sel.value = seen[keep] ? keep : '';
  }

  $('src').addEventListener('change', render);
  $('f').addEventListener('submit', function (e) {
    e.preventDefault();
    var key = $('key').value.trim();
    if (!key) { setMsg('Schlüssel fehlt.', 'err'); return; }
    var q = '?dur_days=' + encodeURIComponent($('days').value) + ($('day').value ? '&day=' + encodeURIComponent($('day').value) : '');
    $('go').disabled = true;
    setMsg('Lädt ...');
    fetch('/api/admin/funnel' + q, { headers: { Authorization: 'Bearer ' + key }, cache: 'no-store' })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { return { r: r, j: j }; }); })
      .then(function (x) {
        if (x.r.status === 401 || x.r.status === 404) { setMsg('Schlüssel ungültig.', 'err'); return; }
        if (!x.r.ok) { setMsg('Fehler ' + x.r.status + (x.j && x.j.detail ? ': ' + x.j.detail : ''), 'err'); return; }
        data = x.j;
        if (!data.durations) { setMsg('Antwort ohne Schrittdauern (Server älter als dieses Release).', 'err'); return; }
        fillSources();
        render();
        setMsg('');
      })
      .catch(function () { setMsg('Server nicht erreichbar.', 'err'); })
      .then(function () { $('go').disabled = false; });
  });
})();
