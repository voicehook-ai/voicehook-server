/* Kontoseite /konto (Agent ruft mich an, Teil 1, Produktentscheidung 18.10.2026).
   Nur angemeldet: X-Wallet-Token aus localStorage 'vh-wallet-v1' (wie aufladen.html).
   Endpunkte: apps/agent/account_routes.py. Versand des Bestätigungscodes kommt mit der
   Telefonie-Phase; bis dahin meldet der Server verify_available=false und die Knöpfe
   bleiben aus. Der Rückruf-Knopf wird frühestens 60 s nach "Code senden" aktiv. */
(function () {
  'use strict';
  var TOKEN_KEY = 'vh-wallet-v1';
  var $ = function (id) { return document.getElementById(id); };

  // ---- Sprache (Produktentscheidung 19.10.: EN-Version) wie aufladen.html: eigene Wahl (localStorage vh.lang),
  // sonst ?lang=, sonst Browser. Deutsch steht im HTML, EN ersetzt per Wörterbuch (DE-Text -> EN).
  var LANG = (function () {
    var ok = function (v) { v = String(v || '').toLowerCase(); return v === 'de' || v === 'en' ? v : ''; };
    var v = '';
    try { v = ok(localStorage.getItem('vh.lang')); } catch (e) {}
    if (!v) try { v = ok(new URLSearchParams(location.search).get('lang')); } catch (e) {}
    return v || ((navigator.language || 'de').toLowerCase().indexOf('de') === 0 ? 'de' : 'en');
  })();
  var EN = {
    'voicehook · Konto & Anrufe': 'voicehook · Account & calls', 'Konto & Anrufe': 'Account & calls', 'Konto': 'Account',
    'Hell oder dunkel': 'Light or dark', 'Anmelden': 'Log in',
    'Melde dich an, um dein Konto, deine Telefonnummer und deine Kosten zu sehen.': 'Log in to see your account, your phone number and your costs.',
    'E-Mail': 'Email', 'Anzeigen': 'Show', 'Verbergen': 'Hide', 'Guthaben': 'Credit', 'Aufladen': 'Top up',
    'Telefonnummer': 'Phone number', 'keine Nummer': 'no number', 'bestätigt': 'confirmed', 'nicht bestätigt': 'not confirmed',
    'Unter dieser Nummer ruft dich dein Agent an. Nur deutsche Nummern (+49).': 'Your agent calls you at this number. German numbers only (+49).',
    'Telefonnummer ohne +49': 'Phone number without +49', 'Neue Nummer': 'New number', 'Speichern': 'Save',
    'Code senden': 'Send code', 'SMS kommt nicht an? Bitte anrufen': 'No SMS? Call me instead',
    'Bestätigung per SMS-Code kommt mit der Telefonie.': 'Confirming by SMS code comes with phone calling.',
    'Heute keine Versuche mehr. Morgen geht es wieder.': 'No attempts left today. Try again tomorrow.',
    '6-stelliger Code': '6-digit code', 'Bestätigungscode': 'Confirmation code', 'Bestätigen': 'Confirm',
    'Anrufregeln': 'Call rules', 'Wann darf dein Agent anrufen?': 'When may your agent call you?',
    'Immer': 'Always', 'Mit Tagesbudget': 'With daily budget', 'Tagesbudget in Euro': 'Daily budget in euros',
    'Anrufe pro Tag, höchstens': 'Calls per day, at most', 'Weniger': 'Fewer', 'Mehr': 'More', 'Anlässe': 'Reasons',
    'Aufgabe fertig': 'Task done', 'Agent hängt fest': 'Agent is stuck', 'Entscheidung nötig': 'Decision needed',
    'Vereinbarter Termin': 'Scheduled appointment', 'Termin': 'Appointment',
    'Ruhezeit': 'Quiet hours', 'In dieser Zeit ruft dein Agent nicht an und schickt keine SMS.': 'Your agent will not call or text you during this time.',
    'Nicht anrufen zwischen': 'Do not call between', 'und': 'and', 'Keine Ruhezeit': 'No quiet hours',
    'Anrufe zahlst du nur aus deinem aufgeladenen Guthaben, nie aus den Gratis-Minuten.': 'Calls are paid only from your topped-up credit, never from your free minutes.',
    'Regeln speichern': 'Save rules', 'Mein Agent darf mich anrufen': 'My agent may call me', 'Termine': 'Appointments', '7 Tage': '7 days', '30 Tage': '30 days', 'Bezahlt': 'Paid', 'bezahlt': 'paid',
    'Call': 'call', 'Calls': 'calls', 'Dein Konto ist freigestellt: Abgebucht wurde nichts.': 'Your account is exempt: nothing was charged.',
    'Großer Betrag: so viel hätten die Calls zum Kundenpreis gekostet. Darunter: was tatsächlich von deinem Guthaben abgebucht wurde.': 'Large amount: what the calls would have cost at customer prices. Below: what was actually taken from your credit.', 'Heute': 'Today', 'Morgen': 'Tomorrow', 'Anruf': 'Call', 'Schnellwahl': 'Quick pick',
    'Lege fest, wann dein Agent dich anrufen soll. Die Anrufe starten, sobald die Telefonie freigeschaltet ist.': 'Set when your agent should call you. Calls start once phone calling is switched on.',
    'Datum und Uhrzeit': 'Date and time', 'Hinzufügen': 'Add', 'Kostenlog': 'Cost log',
    'Jeder Call mit Gesprächs- und Telefonkosten, neueste zuerst.': 'Every call with conversation and phone costs, newest first.',
    'Datum': 'Date', 'Art': 'Type', 'Dauer': 'Duration', 'Gespräch': 'Conversation', 'Telefon': 'Phone', 'Summe': 'Total',
    'Anlass': 'Reason', 'Ergebnis': 'Result', 'Kosten': 'Cost', 'Noch keine Calls.': 'No calls yet.',
    'Anrufversuche': 'Call attempts', 'Mehr laden': 'Load more', 'Gespräch live': 'Live conversation',
    'läuft': 'running', 'angenommen': 'answered', 'nicht angenommen': 'not answered', 'besetzt': 'busy',
    'fehlgeschlagen': 'failed', 'Guthaben zu niedrig': 'credit too low', 'abgebrochen': 'cancelled',
    'SMS gesendet': 'SMS sent', 'SMS fehlgeschlagen': 'SMS failed',
    'Bitte eine deutsche Nummer eingeben.': 'Please enter a German number.', 'Diese Nummer sieht nicht richtig aus.': 'This number does not look right.',
    'Sonder-, Service- und Auskunftsnummern gehen nicht.': 'Premium-rate, service and directory numbers are not allowed.',
    'Bitte eine Nummer eingeben.': 'Please enter a number.', 'Nummer gespeichert.': 'Number saved.', 'Das hat nicht geklappt.': 'That did not work.',
    'Bestätigung kommt mit der Telefonie.': 'Confirmation comes with phone calling.', 'Heute keine Versuche mehr.': 'No attempts left today.',
    'Bitte kurz warten.': 'Please wait a moment.', 'Versand fehlgeschlagen. Bitte später noch einmal.': 'Sending failed. Please try again later.',
    'Der Code stimmt nicht.': 'The code is not correct.', 'Der Code ist abgelaufen. Fordere einen neuen an.': 'The code has expired. Request a new one.',
    'Zu viele Versuche. Fordere einen neuen Code an.': 'Too many attempts. Request a new code.', 'Fordere zuerst einen Code an.': 'Request a code first.',
    'Wir rufen dich an und sagen den Code an.': 'We will call you and read out the code.', 'Code ist per SMS unterwegs.': 'Code is on its way by SMS.',
    'Nummer bestätigt.': 'Number confirmed.', 'Tagesbudget zwischen 0,50 und 100 Euro.': 'Daily budget between 0.50 and 100 euros.',
    'Bitte Ruhezeit von und bis angeben.': 'Please enter quiet hours from and to.', 'Gespeichert.': 'Saved.', 'Bitte Eingaben prüfen.': 'Please check your input.',
    'Keine Termine.': 'No appointments.', 'Absagen': 'Cancel', 'Termin abgesagt.': 'Appointment cancelled.',
    'Bitte Datum und Uhrzeit wählen.': 'Please pick a date and time.', 'Termin gespeichert.': 'Appointment saved.',
    'Zu viele offene Termine.': 'Too many open appointments.', 'Bitte einen Zeitpunkt in der Zukunft wählen.': 'Please pick a time in the future.',
    'Dein Agent meldet sich': 'Your agent needs you', 'Zum Call': 'Join the call',
    'Gib die PIN aus der SMS ein, dann geht es zurück in den Call.': 'Enter the PIN from the SMS to get back into the call.',
    '4-stellige PIN': '4-digit PIN', 'PIN aus der SMS': 'PIN from the SMS', 'Öffne den Call …': 'Opening the call …',
    'Die PIN stimmt nicht.': 'The PIN is not correct.',
    'Dieser Link ist abgelaufen oder schon benutzt.': 'This link has expired or was already used.',
    'Der Call ist schon beendet.': 'The call has already ended.', 'Zu viele Versuche. Bitte kurz warten.': 'Too many attempts. Please wait a moment.'
  };
  var L = function (de) { return LANG === 'en' && EN[de] ? EN[de] : de; };
  document.documentElement.lang = LANG;
  if (LANG === 'en') {
    document.title = L(document.title);
    var walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), n;
    while ((n = walk.nextNode())) {
      var t = n.nodeValue.trim();
      if (t && EN[t]) n.nodeValue = n.nodeValue.replace(t, EN[t]);
    }
    document.querySelectorAll('[placeholder],[aria-label],[title]').forEach(function (el) {
      ['placeholder', 'aria-label', 'title'].forEach(function (a) { var v = el.getAttribute(a); if (v && EN[v]) el.setAttribute(a, EN[v]); });
    });
  }
  var LOC = LANG === 'de' ? 'de-DE' : 'en-IE';
  var token = function () { try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; } };
  var eur = new Intl.NumberFormat(LOC, { style: 'currency', currency: 'EUR', minimumFractionDigits: 2, maximumFractionDigits: 2 });
  var eurFine = new Intl.NumberFormat(LOC, { style: 'currency', currency: 'EUR', minimumFractionDigits: 2, maximumFractionDigits: 4 });
  var dtf = new Intl.DateTimeFormat(LOC, { day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit' });
  var tr = function (m) { Object.keys(m).forEach(function (k) { m[k] = L(m[k]); }); return m; };
  var REASON = tr({ done: 'Aufgabe fertig', blocked: 'Agent hängt fest', decision: 'Entscheidung nötig', scheduled: 'Termin' });
  var OUTCOME = tr({ pending: 'läuft', answered: 'angenommen', no_answer: 'nicht angenommen', busy: 'besetzt',
    failed: 'fehlgeschlagen', insufficient: 'Guthaben zu niedrig', cancelled: 'abgebrochen',
    sms_sent: 'SMS gesendet', sms_failed: 'SMS fehlgeschlagen' });
  var MODE = tr({ normal: 'Gespräch', live: 'Gespräch live', phone: 'Telefon' });

  // ---- Theme-Schalter (gleicher Schlüssel wie voice.html) ----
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

  // ---- API ----
  function api(method, path, body) {
    var h = { 'X-Wallet-Token': token() };
    if (body !== undefined) h['Content-Type'] = 'application/json';
    return fetch(path, { method: method, headers: h, cache: 'no-store', body: body === undefined ? undefined : JSON.stringify(body) })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          if (r.status === 401) showGate();
          return { ok: r.ok, status: r.status, d: d || {} };
        });
      })
      .catch(function () { return { ok: false, status: 0, d: {} }; });
  }
  function setMsg(id, text, kind) { var el = $(id); el.textContent = text || ''; el.className = 'status' + (kind ? ' ' + kind : ''); }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function when(iso) { var t = Date.parse(iso); return isNaN(t) ? '' : dtf.format(new Date(t)); }
  function dur(s) { s = Math.max(0, Math.round(Number(s) || 0)); var m = Math.floor(s / 60); return m ? m + ' min ' + (s % 60) + ' s' : s + ' s'; }

  function showGate() { $('view-main').hidden = true; $('view-gate').hidden = false; try { document.dispatchEvent(new CustomEvent('vh-konto-gate')); } catch (e) {} }

  // ---- Konto + E-Mail ----
  var emailMasked = '', emailShown = false;
  function paintEmail(text) { $('acct-email').textContent = text || ''; $('email-toggle').textContent = L(emailShown ? 'Verbergen' : 'Anzeigen'); $('email-toggle').setAttribute('aria-pressed', String(emailShown)); }
  $('email-toggle').addEventListener('click', function () {
    if (emailShown) { emailShown = false; paintEmail(emailMasked); return; }
    api('GET', '/api/me/email').then(function (r) {
      if (r.ok && r.d.email) { emailShown = true; paintEmail(r.d.email); }
    });
  });

  // ---- Telefonnummer ----
  var phoneState = {}, callTimer = null;
  function paintPhone(s) {
    phoneState = s || {};
    var pill = $('phone-pill');
    if (!s.has_phone) { pill.textContent = L('keine Nummer'); pill.className = 'pill'; }
    else if (s.verified) { pill.textContent = L('bestätigt'); pill.className = 'pill ok'; }
    else { pill.textContent = L('nicht bestätigt'); pill.className = 'pill warn'; }
    $('phone-in').placeholder = s.has_phone ? L('Neue Nummer') : '151 2345 6789';
    $('phone-saved').hidden = !s.phone_masked;
    $('phone-saved').textContent = s.phone_masked ? (LANG === 'en' ? 'Saved: ' : 'Gespeichert: ') + s.phone_masked : '';
    $('verify-box').hidden = !s.has_phone || !!s.verified;
    var avail = !!s.verify_available, left = Number(s.sends_left_today || 0);
    $('code-send').disabled = !avail || left <= 0;
    if (!avail) $('verify-note').textContent = L('Bestätigung per SMS-Code kommt mit der Telefonie.');
    else if (left <= 0) $('verify-note').textContent = L('Heute keine Versuche mehr. Morgen geht es wieder.');
    else $('verify-note').textContent = LANG === 'en' ? left + (left === 1 ? ' attempt' : ' attempts') + ' left today.'
      : 'Noch ' + left + (left === 1 ? ' Versuch' : ' Versuche') + ' heute.';
    paintCallButton(s.call_fallback_in_s);
  }
  function paintCallButton(inS) {
    var b = $('code-call');
    if (callTimer) { clearInterval(callTimer); callTimer = null; }
    var avail = !!phoneState.verify_available && Number(phoneState.sends_left_today || 0) > 0;
    if (!avail || inS == null) { b.disabled = true; b.textContent = L('SMS kommt nicht an? Bitte anrufen'); return; }
    var until = Date.now() + Math.max(0, inS) * 1000;
    var tick = function () {
      var rest = Math.ceil((until - Date.now()) / 1000);
      if (rest > 0) { b.disabled = true; b.textContent = (LANG === 'en' ? 'Call me, in ' : 'Bitte anrufen, in ') + rest + ' s'; }
      else { b.disabled = false; b.textContent = L('SMS kommt nicht an? Bitte anrufen'); clearInterval(callTimer); callTimer = null; }
    };
    tick(); if (until > Date.now()) callTimer = setInterval(tick, 1000);
  }
  var PHONE_ERR = tr({ 'only +49': 'Bitte eine deutsche Nummer eingeben.', 'invalid number': 'Diese Nummer sieht nicht richtig aus.',
    'number type not allowed': 'Sonder-, Service- und Auskunftsnummern gehen nicht.' });
  $('phone-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var raw = $('phone-in').value.trim().replace(/^\+?49|^0049/, '').replace(/^0/, '');
    if (!raw) { setMsg('phone-msg', L('Bitte eine Nummer eingeben.'), 'err'); return; }
    api('PUT', '/api/account/phone', { phone: '+49' + raw, lang: LANG }).then(function (r) {
      if (r.ok) { $('phone-in').value = ''; paintPhone(r.d); setMsg('phone-msg', L('Nummer gespeichert.'), 'ok'); }
      else setMsg('phone-msg', PHONE_ERR[r.d.detail] || L('Das hat nicht geklappt.'), 'err');
    });
  });
  var VERIFY_ERR = tr({ not_available: 'Bestätigung kommt mit der Telefonie.', daily_limit: 'Heute keine Versuche mehr.',
    too_early: 'Bitte kurz warten.', send_failed: 'Versand fehlgeschlagen. Bitte später noch einmal.',
    wrong_code: 'Der Code stimmt nicht.', expired: 'Der Code ist abgelaufen. Fordere einen neuen an.',
    too_many_attempts: 'Zu viele Versuche. Fordere einen neuen Code an.', no_code: 'Fordere zuerst einen Code an.' });
  function send(channel) {
    api('POST', '/api/account/phone/verify/send', { channel: channel, lang: LANG }).then(function (r) {
      if (r.ok) {
        $('code-form').hidden = false; $('code-in').focus();
        paintPhone(Object.assign({}, phoneState, r.d));
        setMsg('phone-msg', L(channel === 'call' ? 'Wir rufen dich an und sagen den Code an.' : 'Code ist per SMS unterwegs.'), 'ok');
      } else setMsg('phone-msg', VERIFY_ERR[r.d.detail] || L('Das hat nicht geklappt.'), 'err');
    });
  }
  $('code-send').addEventListener('click', function () { send('sms'); });
  $('code-call').addEventListener('click', function () { send('call'); });
  $('code-form').addEventListener('submit', function (e) {
    e.preventDefault();
    api('POST', '/api/account/phone/verify/check', { code: $('code-in').value }).then(function (r) {
      if (r.ok) { paintPhone(r.d); $('code-form').hidden = true; setMsg('phone-msg', L('Nummer bestätigt.'), 'ok'); }
      else setMsg('phone-msg', VERIFY_ERR[r.d.detail] || L('Das hat nicht geklappt.'), 'err');
    });
  });

  // ---- Anrufregeln ----
  var prefs = { mode: 'always', max_calls_per_day: 3, max_calls_cap: 10 };
  function setMode(m) {
    prefs.mode = m;
    document.querySelectorAll('#prefs-form .seg button').forEach(function (b) { b.setAttribute('aria-pressed', String(b.dataset.mode === m)); });
    $('budget-field').hidden = m !== 'daily_budget';
  }
  function setMax(n) {
    var cap = prefs.max_calls_cap || 10;
    prefs.max_calls_per_day = Math.max(1, Math.min(cap, n));
    $('max-out').textContent = String(prefs.max_calls_per_day);
    $('max-dec').disabled = prefs.max_calls_per_day <= 1; $('max-inc').disabled = prefs.max_calls_per_day >= cap;
  }
  function paintPrefs(p) {
    prefs = Object.assign(prefs, p);
    setMode(p.mode); setMax(p.max_calls_per_day);
    $('calls-enabled').checked = !!p.enabled;   // Freigabe je Konto, Default aus (19.10.)
    if (p.daily_budget_eur > 0) $('budget-in').value = String(p.daily_budget_eur);
    document.querySelectorAll('#reasons input').forEach(function (i) { i.checked = (p.reasons || []).indexOf(i.value) >= 0; });
    $('quiet-from').value = p.quiet_from; $('quiet-to').value = p.quiet_to;
    paintQuiet();
  }
  function paintQuiet() {   // Klartext der Ruhezeit, damit von/bis nicht als Anrufzeit gelesen wird
    var a = $('quiet-from').value, b = $('quiet-to').value;
    $('quiet-sum').textContent = !a || !b || a === b ? L('Keine Ruhezeit')
      : LANG === 'en' ? 'Quiet ' + a + '–' + b + ': no calls, no SMS' : 'Ruhe ' + a + '–' + b + ' Uhr: keine Anrufe, keine SMS';
  }
  $('quiet-from').addEventListener('input', paintQuiet);
  $('quiet-to').addEventListener('input', paintQuiet);
  document.querySelectorAll('#prefs-form .seg button').forEach(function (b) { b.addEventListener('click', function () { setMode(b.dataset.mode); }); });
  $('max-dec').addEventListener('click', function () { setMax(prefs.max_calls_per_day - 1); });
  $('max-inc').addEventListener('click', function () { setMax(prefs.max_calls_per_day + 1); });
  var PREF_ERR = tr({ daily_budget_eur: 'Tagesbudget zwischen 0,50 und 100 Euro.', 'quiet hours': 'Bitte Ruhezeit von und bis angeben.' });
  $('prefs-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var reasons = []; document.querySelectorAll('#reasons input:checked').forEach(function (i) { reasons.push(i.value); });
    var body = { enabled: $('calls-enabled').checked, mode: prefs.mode, daily_budget_eur: prefs.mode === 'daily_budget' ? Number(String($('budget-in').value).replace(',', '.')) || 0 : 0,
      max_calls_per_day: prefs.max_calls_per_day, reasons: reasons,
      quiet_from: $('quiet-from').value, quiet_to: $('quiet-to').value,
      tz: (Intl.DateTimeFormat().resolvedOptions().timeZone) || 'Europe/Berlin', lang: LANG };
    api('PUT', '/api/account/call-prefs', body).then(function (r) {
      if (r.ok) { paintPrefs(r.d); setMsg('prefs-msg', L('Gespeichert.'), 'ok'); }
      else setMsg('prefs-msg', PREF_ERR[r.d.detail] || L('Bitte Eingaben prüfen.'), 'err');
    });
  });

  // ---- Termine ----
  // Klartext "Heute, 20:55" statt nackter Datumsfelder (19.10.: Termin landete zwei Tage später)
  var tf = new Intl.DateTimeFormat(LOC, { hour: '2-digit', minute: '2-digit' });
  var df = new Intl.DateTimeFormat(LOC, { weekday: 'short', day: '2-digit', month: '2-digit' });
  function dayLabel(t) {
    var d = new Date(t), now = new Date();
    var day = function (x) { return new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime(); };
    var diff = Math.round((day(d) - day(now)) / 86400000);
    var dpart = diff === 0 ? L('Heute') : diff === 1 ? L('Morgen') : df.format(d);
    return dpart + ', ' + tf.format(d) + (LANG === 'en' ? '' : ' Uhr');
  }
  function localValue(t) {   // datetime-local erwartet lokale Zeit ohne Zone
    return new Date(t - new Date(t).getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  }
  function paintPreview() {
    var t = Date.parse($('sched-in').value);
    $('sched-preview').textContent = isNaN(t) ? '' : L('Anruf') + ': ' + dayLabel(t);
  }
  function setIn(minutes) {
    var t = Date.now() + minutes * 60000;
    $('sched-in').value = localValue(t - (t % 60000));
    paintPreview();
  }
  $('sched-in').addEventListener('input', paintPreview);
  document.querySelectorAll('#sched-quick [data-in]').forEach(function (b) {
    b.addEventListener('click', function () { setIn(Number(b.dataset.in)); });
  });
  function paintSched(items) {
    var box = $('sched-list');
    if (!items.length) { box.innerHTML = '<div class="empty">' + esc(L('Keine Termine.')) + '</div>'; return; }
    box.innerHTML = items.map(function (i) {
      return '<div class="item"><span>' + esc(dayLabel(Date.parse(i.at))) + '</span>' +
        (i.status === 'pending' ? '<button class="btn small" type="button" data-cancel="' + Number(i.id) + '">' + esc(L('Absagen')) + '</button>' : '<span class="pill">' + esc(L('läuft')) + '</span>') + '</div>';
    }).join('');
  }
  function loadSched() { return api('GET', '/api/account/scheduled-calls').then(function (r) { if (r.ok) paintSched(r.d.items || []); }); }
  $('sched-list').addEventListener('click', function (e) {
    var b = e.target.closest('[data-cancel]'); if (!b) return;
    b.disabled = true;
    api('DELETE', '/api/account/scheduled-calls/' + b.dataset.cancel).then(function (r) {
      setMsg('sched-msg', L(r.ok ? 'Termin abgesagt.' : 'Das hat nicht geklappt.'), r.ok ? 'ok' : 'err'); loadSched();
    });
  });
  $('sched-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var v = $('sched-in').value, t = Date.parse(v);
    if (!v || isNaN(t)) { setMsg('sched-msg', L('Bitte Datum und Uhrzeit wählen.'), 'err'); return; }
    api('POST', '/api/account/scheduled-calls', { at: new Date(t).toISOString() }).then(function (r) {
      if (r.ok) { setIn(5); setMsg('sched-msg', L('Termin gespeichert.'), 'ok'); loadSched(); }
      else setMsg('sched-msg', L(r.status === 409 ? 'Zu viele offene Termine.' : 'Bitte einen Zeitpunkt in der Zukunft wählen.'), 'err');
    });
  });

  // ---- Kostenlog ----
  var costOffset = 0;
  function costRow(c) {
    return '<tr><td class="when">' + esc(when(c.started_at)) + '</td><td data-l="">' + esc(MODE[c.mode] || c.mode) + '</td>' +
      '<td class="num" data-l="">' + esc(dur(c.duration_s)) + '</td>' +
      '<td class="num" data-l="' + esc(L('Gespräch')) + '">' + esc(eurFine.format(c.agent_eur)) + '</td>' +
      '<td class="num" data-l="' + esc(L('Telefon')) + '">' + esc(c.phone_eur ? eurFine.format(c.phone_eur) : '-') + '</td>' +
      '<td class="num" data-l="' + esc(L('Summe')) + '"><b>' + esc(eurFine.format(c.total_eur)) + '</b></td>' +
      '<td class="num" data-l="' + esc(L('Bezahlt')) + '">' + esc(eurFine.format(c.paid_eur || 0)) + '</td></tr>';
  }
  function paintSums(s) {   // "hätte gekostet" (Kundenpreis) gegen bezahlt, heute / 7 / 30 Tage
    if (!s) return;
    var exempt = false;
    document.querySelectorAll('#cost-sums .sum').forEach(function (el) {
      var x = s[el.dataset.k]; if (!x) return;
      el.querySelector('.would').textContent = eur.format(x.would_cost_eur);
      el.querySelector('.paid').textContent = L('bezahlt') + ' ' + eur.format(x.paid_eur);
      el.querySelector('.meta').textContent = x.calls + ' ' + L(x.calls === 1 ? 'Call' : 'Calls') + ' · ' +
        Math.round(x.minutes) + ' min';
      if (x.exempt_calls > 0) exempt = true;
    });
    $('cost-sums').hidden = false; $('cost-sums-hint').hidden = false;
    $('cost-exempt').hidden = !exempt;
  }
  function phoneRow(p) {
    return '<tr><td class="when">' + esc(when(p.started_at)) + '</td><td data-l="">' + esc(REASON[p.reason] || p.reason) + '</td>' +
      '<td data-l="">' + esc(OUTCOME[p.outcome] || p.outcome) + '</td><td class="num" data-l="' + esc(L('Gespräch')) + '">' + esc(dur(p.talk_s)) + '</td>' +
      '<td class="num" data-l="' + esc(L('Kosten')) + '">' + esc(eurFine.format(p.billed_eur)) + '</td></tr>';
  }
  function loadCosts(more) {
    return api('GET', '/api/account/costs?limit=25&offset=' + costOffset).then(function (r) {
      if (!r.ok) return;
      var calls = r.d.calls || [], ph = r.d.phone_calls || [];
      if (!more) paintSums(r.d.summary);
      $('costs-body').insertAdjacentHTML('beforeend', calls.map(costRow).join(''));
      $('phone-body').insertAdjacentHTML('beforeend', ph.map(phoneRow).join(''));
      var anyCalls = $('costs-body').children.length > 0;
      $('costs-tbl').hidden = !anyCalls; $('costs-empty').hidden = anyCalls;
      if (ph.length || $('phone-body').children.length) $('phone-log').hidden = false;
      costOffset = r.d.next_offset == null ? costOffset : r.d.next_offset;
      $('costs-more').hidden = r.d.next_offset == null;
    });
  }
  $('costs-more').addEventListener('click', function () { loadCosts(true); });

  // ---- Einmal-Link aus der SMS (notify_me): /konto?l=<token>, nur per POST eingelöst ----
  var LINK_ERR = { wrong_pin: 'Die PIN stimmt nicht.', expired: 'Dieser Link ist abgelaufen oder schon benutzt.',
    call_ended: 'Der Call ist schon beendet.', rate_limited: 'Zu viele Versuche. Bitte kurz warten.' };
  function redeem(tok, pin) {
    var h = { 'Content-Type': 'application/json' };
    if (token()) h['X-Wallet-Token'] = token();
    setMsg('link-msg', L('Öffne den Call …'), '');
    return fetch('/api/account/call-link', { method: 'POST', headers: h, cache: 'no-store',
      body: JSON.stringify(pin ? { token: tok, pin: pin } : { token: tok }) })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { return { ok: r.ok, d: d || {} }; }); })
      .catch(function () { return { ok: false, d: {} }; })
      .then(function (r) {
        if (r.ok && r.d.url) { location.replace(r.d.url); return; }
        var why = r.d.detail;
        if (why === 'pin_required') { setMsg('link-msg', '', ''); $('link-pin').focus(); return; }
        setMsg('link-msg', L(LINK_ERR[why] || 'Das hat nicht geklappt.'), 'err');
        if (why === 'expired' || why === 'call_ended') $('link-form').hidden = true;
      });
  }
  function initLink() {
    var tok = '';
    try { tok = new URLSearchParams(location.search).get('l') || ''; } catch (e) {}
    if (!tok) return false;
    try { history.replaceState(null, '', location.pathname); } catch (e) {}   // Token nicht im Verlauf lassen
    $('view-link').hidden = false;
    $('link-form').addEventListener('submit', function (e) {
      e.preventDefault();
      var pin = $('link-pin').value.replace(/[^0-9]/g, '');
      if (pin.length === 4) redeem(tok, pin);
    });
    if (token()) redeem(tok, null);   // angemeldet: ohne PIN, wenn es das Konto des Links ist
    return true;
  }

  // ---- Start ----
  function init() {
    if (initLink()) return;
    if (!token()) { showGate(); return; }
    api('GET', '/api/me').then(function (r) {
      if (!r.ok || !r.d.email_verified) { showGate(); return; }
      $('view-main').hidden = false;
      try { document.dispatchEvent(new CustomEvent('vh-konto-ready')); } catch (e) {}   // Tab Kanban (konto-board.js)
      emailMasked = r.d.email_masked || ''; paintEmail(emailMasked);
      $('acct-bal').textContent = r.d.balance_eur == null ? '' : eur.format(r.d.balance_eur);
      api('GET', '/api/account/phone').then(function (p) { if (p.ok) paintPhone(p.d); });
      api('GET', '/api/account/call-prefs').then(function (p) { if (p.ok) paintPrefs(p.d); });
      var minAt = new Date(Date.now() + 2 * 60000 - new Date().getTimezoneOffset() * 60000);
      $('sched-in').min = minAt.toISOString().slice(0, 16);
      setIn(5);   // Vorbelegung: heute, in 5 Minuten (lokale Zeit)
      loadSched(); loadCosts(false);
      paintQuiet();
      if (location.hash === '#phone') {   // Menü "Telefon & Benachrichtigungen" (19.10.)
        var sec = $('sec-phone');
        setTimeout(function () { sec.scrollIntoView({ block: 'start' }); $('phone-in').focus({ preventScroll: true }); }, 0);
      }
    });
  }
  init();
})();
