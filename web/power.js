/* Power im Call (Produktentscheidung 05.11.2026). Unsichtbar, bis der Worker delta.mode_state schickt (nur mit
   VOICEHOOK_POWER=1, power.py); ohne Schalter ändert sich an der Seite nichts.
   - Knopf unten links: ein Klick schaltet Power an/aus (delta.mode {"mode"}), der Worker nimmt nur den Inhaber.
   - Ist die GPU beim Start kalt (eta_s), EINE Frage: warten oder solange mit Google sprechen (wait true/false).
   - Daneben ein kleiner Knopf öffnet das Power-Fenster: Stimme, Nachdenken, Modell (Suche, Filter, i-Hinweis).
   Felder laut Remo (05.11. 21:20): mode_state.power {voice, voice_label, thinking, model{id,file,label}, wait};
   delta.mode {mode?, wait?, thinking?, voice?}; GET /api/account/power/voices, GET .../models?q=&filter=,
   POST .../model {id,file}. Fehlt ein Endpunkt (404), bleibt der Abschnitt einfach weg.
   - "Power nicht verfügbar" + Server bietet GPU auf Abruf (#859, GET/POST /api/account/power/gpu): Klick fragt
     "Grafikkarte buchen?" mit Preis, bucht die vorgeschlagene Karte, zeigt den Start und geht bei ready in Power. */
(function () {
  'use strict';
  var EN = (document.documentElement.lang || '').slice(0, 2) === 'en';
  var TX = EN ? {
    power: 'Power', live: 'Back to Live', starting: 'Power starting', ready: 'Power on', failed: 'Power not available', what: 'What is Power?', whatTx: 'Delta runs on a GPU rented in the cloud for you, with an open model. Costs more than normal mode.',
    title: 'Run Delta on your own GPU', more: 'Power settings',
    askT: 'Your model is starting', askWait: 'Wait until my model is ready', askGoogle: 'Talk with Google meanwhile',
    min: 'approx. {n} min', voice: 'Voice', think: 'Thinking', model: 'Model', change: 'Change',
    search: 'Search models', all: 'All', uncensored: 'Uncensored', info: 'Runs on your own GPU. Only compatible models are listed.',
    none: 'No matches', noModels: 'Model choice is not available yet', hfDown: 'Model list unavailable right now (Hugging Face), try again later', nextStart: 'Applies from the next GPU start', noFit: 'does not fit the GPU', badModel: 'This model cannot be used', ownGpu: ' (own GPU)', close: 'Close',
    bookT: 'Book a GPU?', bookPrice: 'approx. {p} ¢/min while the GPU runs', bookIdle: 'Stops after {n} min without a conversation',
    book: 'Book', cancel: 'Cancel', newPrice: 'The price has changed', card: 'GPU', since: 'running since {t}',
    stop: 'Stop', stopT: 'Stop the GPU?', noCard: 'No GPU free right now',
    why: { busy: 'The GPU is in use right now', belegt: 'The GPU is in use right now', tagesdeckel: 'Daily limit reached',
      hoechstlaufzeit: 'Maximum runtime reached', leerlauf: 'Stopped after idle time', start_timeout: 'The GPU did not start in time',
      stoppt_noch: 'The GPU is still stopping, try again shortly', preis_geaendert: 'The price has changed', '': 'Booking did not work' }
  } : {
    power: 'Power', live: 'Zurück zu Live', starting: 'Power startet', ready: 'Power an', failed: 'Power nicht verfügbar', what: 'Was ist Power?', whatTx: 'Delta läuft auf einer Grafikkarte, die für dich in der Cloud gemietet wird, mit einem offenen Modell. Kostet mehr als der normale Modus.',
    title: 'Delta auf deiner eigenen Grafikkarte', more: 'Power-Einstellungen',
    askT: 'Dein Modell startet', askWait: 'Warten, bis mein Modell bereit ist', askGoogle: 'Solange mit Google sprechen',
    min: 'ca. {n} Min.', voice: 'Stimme', think: 'Nachdenken', model: 'Modell', change: 'Ändern',
    search: 'Modelle suchen', all: 'Alle', uncensored: 'Unzensiert', info: 'Läuft auf deiner eigenen Grafikkarte. Nur passende Modelle stehen in der Liste.',
    none: 'Nichts gefunden', noModels: 'Modellwahl ist noch nicht verfügbar', hfDown: 'Modellliste gerade nicht erreichbar (Hugging Face), bitte später nochmal', nextStart: 'Gilt ab dem nächsten Start der Karte', noFit: 'passt nicht auf die Karte', badModel: 'Dieses Modell geht nicht', ownGpu: ' (eigene GPU)', close: 'Schließen',
    bookT: 'Grafikkarte buchen?', bookPrice: 'ca. {p} ct/min, solange die Karte läuft', bookIdle: 'Stoppt nach {n} Min ohne Gespräch',
    book: 'Buchen', cancel: 'Abbrechen', newPrice: 'Der Preis hat sich geändert', card: 'Karte', since: 'läuft seit {t}',
    stop: 'Stoppen', stopT: 'Karte stoppen?', noCard: 'Gerade ist keine Karte frei',
    why: { busy: 'Die Karte ist gerade belegt', belegt: 'Die Karte ist gerade belegt', tagesdeckel: 'Tageslimit erreicht',
      hoechstlaufzeit: 'Höchstlaufzeit erreicht', leerlauf: 'Im Leerlauf gestoppt', start_timeout: 'Die Karte ist nicht rechtzeitig gestartet',
      stoppt_noch: 'Die Karte stoppt noch, gleich nochmal versuchen', preis_geaendert: 'Der Preis hat sich geändert', '': 'Buchen hat nicht geklappt' }
  };
  var st = null, btn = null, gear = null, panel = null, ask = null, wantPower = false, asked = false;
  var flt = 'all', qTimer = null, voicesLoaded = false, prefs = {};
  // GPU auf Abruf (Remo #859): gpu = letzte Antwort von GET /api/account/power/gpu, null = Route fehlt/Gast/nicht freigegeben
  var gpu = null, booking = false, bookDlg = null, gpuTimer = null, tipTimer = null, gpuChecked = false;

  function ctx() { return window.vhDecCtx || null; }
  function pw() { return (st && st.power) || {}; }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

  function css() {
    var s = document.createElement('style');
    s.textContent =
      '#vh-power-wrap{position:fixed;left:16px;bottom:16px;z-index:60;display:flex;align-items:center;gap:6px;max-width:calc(100vw - 32px);}' +
      '#vh-power-wrap[hidden]{display:none;}' +
      // Knöpfe hell/dunkel (Produktentscheidung 06.11., Punchliste 8): Fläche und Schrift aus den Theme-Tokens wie die Call-Knöpfe,
      // Rand in Stilfarbe (--vh-pan-acc, hell abgedunkelt); keine festen Farben mehr
      '#vh-power-btn,#vh-power-gear{display:inline-flex;align-items:center;gap:8px;padding:9px 14px;border-radius:999px;' +
      'border:1px solid color-mix(in srgb,var(--vh-pan-acc,#8f7bff) 55%,transparent);background:var(--vh-btn-bg,rgba(0,0,0,.42));' +
      'color:var(--vh-btn-fg,rgba(255,255,255,.85));backdrop-filter:var(--vh-btn-blur);-webkit-backdrop-filter:var(--vh-btn-blur);' +
      'font-family:inherit;font-size:12px;font-weight:400;line-height:1.2;cursor:pointer;min-width:0;transition:color .2s,border-color .2s,background .2s;}' +
      '#vh-power-btn:hover,#vh-power-gear:hover{background:var(--vh-btn-bg-hover,rgba(0,0,0,.58));color:var(--vh-btn-fg-hov,#fff);border-color:var(--vh-pan-acc,#8f7bff);}' +
      '#vh-power-gear{padding:9px 10px;}' +
      '#vh-power-btn,#vh-power-gear,#vh-power-i{height:38px;box-sizing:border-box;padding-top:0;padding-bottom:0;}' +
      '#vh-power-i{display:inline-grid;place-items:center;width:26px;height:26px;padding:0;border-radius:50%;border:1px solid var(--vh-btn-border-hov,rgba(255,255,255,.3));' +
      'background:var(--vh-btn-bg,rgba(0,0,0,.42));color:var(--vh-btn-fg,rgba(255,255,255,.85));font:italic 600 13px Georgia,serif;cursor:help;flex:0 0 26px;}' +
      '#vh-power-tip{position:fixed;z-index:62;width:min(280px,calc(100vw - 32px));padding:10px 12px;border-radius:10px;' +
      'border:1px solid var(--vh-teal,#8f7bff);background:rgba(20,18,30,.97);color:#fff;font-family:inherit;font-size:13px;line-height:1.4;}' +
      '#vh-power-tip[hidden]{display:none;}' +
      '#vh-power-wrap.vh-pw-compact #vh-power-btn{width:38px;padding:0;justify-content:center;}' +
      '#vh-power-wrap.vh-pw-compact #vh-power-btn span,#vh-power-wrap.vh-pw-compact #vh-power-i{display:none;}' +
      '.vh-pw-what{display:none;}#vh-power-wrap.vh-pw-compact~.vh-pw-p .vh-pw-what,body.vh-pw-compact-on .vh-pw-what{display:block;}' +
      '#vh-power-btn svg,#vh-power-gear svg{width:16px;height:16px;flex-shrink:0;}' +
      '#vh-power-btn[data-state="bereit"]{background:color-mix(in srgb,var(--vh-pan-acc,#8f7bff) 24%,var(--vh-btn-bg,transparent));border-color:var(--vh-pan-acc,#8f7bff);color:var(--vh-btn-fg-hov,#fff);}' +
      '#vh-power-btn[data-state="fehler"]{border-color:rgba(229,72,77,.6);opacity:.6;}' +
      '#vh-power-btn[aria-disabled="true"]{cursor:default;}' +
      '#vh-power-btn[data-state="startet"]{opacity:.85;}' +
      '#vh-power-btn .vh-pw-r::before{content:"· ";}' +
      '#vh-power-btn .vh-pw-r{font-weight:400;opacity:.8;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}' +
      '#vh-power-btn:focus-visible,#vh-power-gear:focus-visible{outline:2px solid var(--vh-pan-acc,#8f7bff);outline-offset:2px;}' +
      '.vh-pw-p button:focus-visible{outline:2px solid #fff;outline-offset:2px;}' +
      '.vh-pw-p{position:fixed;left:16px;bottom:64px;z-index:61;width:min(340px,calc(100vw - 32px));max-height:min(70vh,520px);' +
      'overflow:auto;padding:14px;border-radius:14px;border:1px solid var(--vh-teal,#8f7bff);background:rgba(20,18,30,.97);' +
      'color:#fff;font-family:inherit;font-size:14px;box-shadow:0 10px 40px rgba(0,0,0,.5);}' +
      '.vh-pw-p[hidden]{display:none;}' +
      '.vh-pw-row[hidden],.vh-pw-p .vh-pw-note[hidden]{display:none;}' +
      '.vh-pw-row{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:0 0 12px;}' +
      '.vh-pw-row label,.vh-pw-k{opacity:.8;}' +
      '.vh-pw-p select,.vh-pw-p input[type=search]{flex:1;min-width:0;padding:7px 9px;border-radius:8px;border:1px solid rgba(255,255,255,.2);' +
      'background:rgba(255,255,255,.06);color:#fff;font-family:inherit;font-size:14px;}' +
      '.vh-pw-p select option{color:#000;}' +
      '.vh-pw-sw{appearance:none;width:40px;height:22px;border-radius:999px;background:rgba(255,255,255,.2);position:relative;cursor:pointer;flex-shrink:0;}' +
      '.vh-pw-sw::after{content:"";position:absolute;top:3px;left:3px;width:16px;height:16px;border-radius:50%;background:#fff;transition:left .15s;}' +
      '.vh-pw-sw:checked{background:var(--vh-teal,#8f7bff);}.vh-pw-sw:checked::after{left:21px;}' +
      '.vh-pw-m{display:flex;align-items:center;gap:8px;min-width:0;}' +
      '.vh-pw-ml{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600;}' +
      '.vh-pw-i{flex:0 0 20px;padding:0;width:20px;height:20px;border-radius:50%;border:1px solid rgba(255,255,255,.4);background:none;color:#fff;font:italic 600 12px/1 serif;cursor:help;flex-shrink:0;}' +
      '.vh-pw-btn{padding:6px 12px;border-radius:999px;border:1px solid var(--vh-teal,#8f7bff);background:none;color:#fff;font-family:inherit;font-size:13px;cursor:pointer;flex-shrink:0;}' +
      '.vh-pw-btn[aria-pressed="true"]{background:var(--vh-teal,#8f7bff);}' +
      '.vh-pw-note{font-size:12px;opacity:.7;margin:-4px 0 12px;}' +
      '.vh-pw-list{list-style:none;margin:8px 0 0;padding:0;}' +
      '.vh-pw-list button{display:block;width:100%;text-align:left;padding:8px 10px;margin:0 0 4px;border-radius:8px;border:1px solid rgba(255,255,255,.12);' +
      'background:rgba(255,255,255,.04);color:#fff;font-family:inherit;font-size:13px;cursor:pointer;}' +
      '.vh-pw-list button[aria-current="true"]{border-color:var(--vh-teal,#8f7bff);}' +
      '.vh-pw-list small{display:block;opacity:.65;margin-top:2px;}' +
      '.vh-pw-list button:disabled{opacity:.4;cursor:not-allowed;}' +
      '.vh-pw-ask{position:fixed;inset:0;z-index:62;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,.45);}' +
      '.vh-pw-ask[hidden]{display:none;}' +
      '.vh-pw-ask>div{width:min(360px,calc(100vw - 32px));padding:18px;border-radius:14px;background:rgba(20,18,30,.98);' +
      'border:1px solid var(--vh-teal,#8f7bff);color:#fff;font-family:inherit;text-align:center;}' +
      '.vh-pw-ask p{margin:0 0 14px;font-size:16px;font-weight:600;}' +
      '.vh-pw-ask button{display:block;width:100%;margin:8px 0 0;padding:11px 14px;border-radius:999px;border:1px solid var(--vh-teal,#8f7bff);' +
      'background:none;color:#fff;font-family:inherit;font-size:14px;font-weight:600;cursor:pointer;}' +
      '.vh-pw-ask button.vh-pw-pri{background:var(--vh-teal,#8f7bff);}' +
      '.vh-pw-ask button:disabled{opacity:.4;cursor:not-allowed;}' +
      '.vh-pw-ask .vh-pw-bl{margin:-6px 0 6px;font-size:14px;font-weight:400;opacity:.85;}.vh-pw-ask .vh-pw-bl[hidden]{display:none;}';
    document.head.appendChild(s);
  }

  // ── Senden ────────────────────────────────────────────────────────────────
  function sendObj(obj) {
    var c = ctx(); if (!c) return false;
    var room = c.room && c.room(), w = c.worker && c.worker();
    if (!room || !w || room.state !== 'connected') return false;
    try {
      room.localParticipant.publishData(new TextEncoder().encode(JSON.stringify(obj)),
        { reliable: true, topic: 'delta.mode', destinationIdentities: [w] });
      return true;
    } catch (_) { return false; }
  }
  function send(mode, extra) {
    var o = { mode: mode };
    if (mode === 'power') { if (prefs.voice) o.voice = prefs.voice; if (typeof prefs.thinking === 'boolean') o.thinking = prefs.thinking; }
    if (extra) for (var k in extra) o[k] = extra[k];
    wantPower = mode === 'power';
    if (!sendObj(o)) return;
    var s = pw().state;
    if (wantPower && (!st || !s || s === 'aus' || s === 'fehler')) draw({ mode: 'live', power: { state: 'startet', progress: 0 } });
  }

  // ── Knopf ─────────────────────────────────────────────────────────────────
  var ICO = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg>';
  var ICO_GEAR = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true" focusable="false"><path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/></svg>';

  function make() {
    if (btn) return btn;
    css();
    var wrap = el('div'); wrap.id = 'vh-power-wrap'; wrap.hidden = true;
    btn = el('button'); btn.type = 'button'; btn.id = 'vh-power-btn'; btn.title = TX.title;
    btn.addEventListener('click', function (e) {
      e.stopPropagation();
      var s = pw().state, inPower = !!(st && st.mode === 'power'), on = inPower || wantPower;
      // Produktentscheidung 06.11.: Klick auf "nicht verfügbar" löst nichts aus. Hängt der Call noch im Power-Modus, führt er zurück zu Live.
      // Neu (Produktentscheidung 06.11.): dann selbst eine Karte buchen, sofern der Server das anbietet (#859). Ohne Route bleibt alles wie bisher.
      if (s === 'fehler' && !inPower) { if (!booking) gpuClick(); return; }
      if (on) {
        send('live');
        st = { mode: 'live', power: Object.assign({}, pw(), { state: 'aus', reason: '' }) };
        draw(st); voiceBtnSync();
        return;
      }
      send('power');
    });
    gear = el('button'); gear.type = 'button'; gear.id = 'vh-power-gear'; gear.title = TX.more;
    gear.setAttribute('aria-label', TX.more); gear.setAttribute('aria-expanded', 'false'); gear.innerHTML = ICO_GEAR;
    gear.addEventListener('click', function (e) { e.stopPropagation(); togglePanel(); });
    var info = el('button', null, 'i'); info.type = 'button'; info.id = 'vh-power-i';
    info.title = TX.whatTx; info.setAttribute('aria-label', TX.what); info.setAttribute('aria-expanded', 'false');
    var tip = el('div', null, TX.whatTx); tip.id = 'vh-power-tip'; tip.hidden = true; tip.setAttribute('role', 'tooltip');
    function showTip(on) {
      tip.hidden = !on; info.setAttribute('aria-expanded', on ? 'true' : 'false');
      if (on) { var r = wrap.getBoundingClientRect(); tip.style.left = r.left + 'px'; tip.style.bottom = (innerHeight - r.top + 8) + 'px'; }
    }
    info.addEventListener('mouseenter', function () { showTip(true); });
    info.addEventListener('mouseleave', function () { showTip(false); });
    info.addEventListener('click', function (e) { e.stopPropagation(); showTip(tip.hidden); });
    document.addEventListener('click', function () { showTip(false); });
    info.removeAttribute('title');   // eigene Blase statt doppeltem Browser-Tooltip
    wrap.appendChild(btn); wrap.appendChild(info); wrap.appendChild(gear);
    document.body.appendChild(wrap); document.body.appendChild(tip);
    window.addEventListener('resize', place);
    setInterval(place, 1000);   // Call-Leiste wechselt Größe/Lage ohne Ereignis (Modi, Mitschrift)
    document.addEventListener('click', function (e) {
      if (panel && !panel.hidden && !panel.contains(e.target) && e.target !== gear && !gear.contains(e.target)) togglePanel(false);
    });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && panel && !panel.hidden) togglePanel(false); });
    return btn;
  }

  // Höhe wie die Call-Knöpfe unten (Stumm, Auflegen). Nie über anderen Knöpfen oder der Mitschrift (Produktentscheidung 06.11.):
  // Kandidaten der Reihe nach (Call-Zeile, Stimme-Zeile, über allem), der erste freie gewinnt.
  var OBST = ['btn-mute', 'btn-vh-call', 'btn-speaker', 'vhm-text', 'vh-voice-btn', 'vh-transcript-wrap', 'vh-burger', 'vh-join-gate'];
  function boxes(skip) {
    return OBST.map(function (id) { return id === skip ? null : document.getElementById(id); }).filter(function (e) {
      if (!e) return false; var r = e.getBoundingClientRect(), c = getComputedStyle(e);
      return r.width > 0 && r.height > 0 && c.visibility !== 'hidden' && c.display !== 'none' && r.bottom > innerHeight * 0.45;
    }).map(function (e) { return e.getBoundingClientRect(); }).concat(chips());
  }
  // Verbindungs-Chips ("MCP aktiv") und der Updates-Chip stehen in derselben Zeile bzw. direkt darüber: nie überdecken
  function chips() {
    return [].slice.call(document.querySelectorAll('#vh-transport .vh-tp-chip, #vh-takt-chip')).filter(function (e) {
      var r = e.getBoundingClientRect(), c = getComputedStyle(e); return r.width > 0 && r.height > 0 && c.visibility !== 'hidden' && c.display !== 'none';
    }).map(function (e) { return e.getBoundingClientRect(); });
  }
  function place() {
    var wrap = btn && btn.parentNode; if (!wrap || wrap.hidden) return;
    wrap.classList.toggle('vh-pw-compact', innerWidth < 600);
    document.body.classList.toggle('vh-pw-compact-on', innerWidth < 600);
    wrap.style.left = '16px';
    // Handy: die Chip-Zeile rückt ein (voice.html, body.vh-pw-row), dann ist links in der Zeile Platz
    var tp = document.getElementById('vh-transport');
    document.body.classList.toggle('vh-pw-row', innerWidth < 600 && !!tp && getComputedStyle(tp).display !== 'none');
    var bx = boxes(), H = 38, W = wrap.getBoundingClientRect().width;
    // Stimme-Zeile liegt in der Mitschrift-Box: dort zählt die Box nicht, nur die echten Knöpfe
    var bxRow = boxes('vh-transcript-wrap');
    function free(left, bottom, inRow) {
      var top = innerHeight - bottom - H;
      if (left + W > innerWidth - 8) return false;
      return !(inRow ? bxRow : bx).some(function (r) { return r.left < left + W + 3 && r.right > left - 3 && r.top < top + H + 3 && r.bottom > top - 3; });
    }
    function rowB(e) { var r = e && e.getBoundingClientRect(); return r && r.height ? Math.round(innerHeight - r.bottom + (r.height - H) / 2) : null; }
    var mute = document.getElementById('btn-mute'), vb = document.getElementById('vh-voice-btn');
    var cand = [], cb = rowB(mute), vbB = rowB(vb);
    if (cb != null) cand.push([16, cb]);
    if (vbB != null) { cand.push([16, vbB, 1]); cand.push([Math.round(vb.getBoundingClientRect().right + 8), vbB, 1]); }
    cand.push([16, 16]);
    var top = Math.min.apply(null, bx.map(function (r) { return r.top; }).concat([innerHeight - 8]));
    if (innerHeight - top + 8 < innerHeight * 0.5) cand.push([16, Math.round(innerHeight - top + 8)]);
    var pick = cand[0] || [16, 16];
    for (var i = 0; i < cand.length; i++) { if (cand[i][1] >= 8 && free(cand[i][0], cand[i][1], cand[i][2])) { pick = cand[i]; break; } }
    wrap.style.left = pick[0] + 'px'; wrap.style.bottom = pick[1] + 'px';
    if (panel) { panel.style.bottom = (pick[1] + H + 8) + 'px'; panel.style.left = Math.min(pick[0], Math.max(16, innerWidth - 16 - panel.offsetWidth)) + 'px'; }
  }

  function draw(o) {
    var b = make(), p = (o && o.power) || {}, s = p.state || 'aus';
    var label = TX.power, rest = '';
    if (booking && o.mode !== 'power' && (s === 'fehler' || s === 'aus')) {
      s = 'startet'; label = TX.starting;   // Karte gebucht, bootet noch (GET-Polling)
      if (gpu && gpu.eta_s > 0) rest = TX.min.replace('{n}', Math.max(1, Math.round(gpu.eta_s / 60)));
    } else if (s === 'startet') {
      label = TX.starting;
      if (typeof p.progress === 'number') rest = Math.round(Math.max(0, Math.min(1, p.progress)) * 100) + ' %';
    } else if (s === 'bereit' && o.mode === 'power') {
      label = TX.ready; rest = TX.live;
    } else if (s === 'fehler') {
      label = TX.failed;   // Produktentscheidung 06.11.: nur "Power nicht verfügbar", kein Technik-Grund
    }
    b.dataset.state = s;
    b.innerHTML = ICO + '<span></span>' + (rest ? '<span class="vh-pw-r"></span>' : '');
    b.children[1].textContent = label;
    b.setAttribute('aria-label', label + (rest ? ' · ' + rest : '')); b.title = label;
    if (rest) b.children[2].textContent = rest;
    b.setAttribute('aria-pressed', o.mode === 'power' ? 'true' : 'false');
    b.setAttribute('aria-disabled', s === 'fehler' && o.mode !== 'power' && !gpu ? 'true' : 'false');
    b.parentNode.hidden = false;
    place();
  }

  // ── Frage beim kalten Start: warten oder solange Google ────────────────────
  function maybeAsk(o) {
    var p = (o && o.power) || {};
    if (p.state !== 'startet') { if (ask) ask.hidden = true; if (p.state === 'bereit' || p.state === 'aus') asked = false; return; }
    if (asked || !wantPower || !(p.eta_s > 15)) return;
    asked = true;
    if (!ask) {
      ask = el('div', 'vh-pw-ask'); ask.setAttribute('role', 'dialog'); ask.setAttribute('aria-modal', 'true');
      var box = el('div'), t = el('p'), w = el('button', 'vh-pw-pri'), g = el('button');
      w.type = g.type = 'button';
      w.addEventListener('click', function () { ask.hidden = true; sendObj({ mode: 'power', wait: true }); });
      g.addEventListener('click', function () { ask.hidden = true; sendObj({ mode: 'power', wait: false }); });
      box.appendChild(t); box.appendChild(w); box.appendChild(g); ask.appendChild(box);
      document.body.appendChild(ask);
    }
    var n = Math.max(1, Math.round(p.eta_s / 60));
    ask.querySelector('p').textContent = TX.askT;
    ask.children[0].children[1].textContent = TX.askWait + ' (' + TX.min.replace('{n}', n) + ')';
    ask.children[0].children[2].textContent = TX.askGoogle;
    ask.hidden = false;
    try { ask.children[0].children[1].focus(); } catch (_) {}
  }

  // ── Power-Fenster: Stimme, Nachdenken, Modell ─────────────────────────────
  // Anmeldung läuft über X-Wallet-Token (vhPayHeaders der Seite), nicht über Cookies: ohne ihn 401 (Live-Test 06.11.)
  function api(path, opt) {
    var o = Object.assign({ credentials: 'same-origin' }, opt || {}), h = {};
    try { if (typeof window.vhPayHeaders === 'function') h = window.vhPayHeaders(); } catch (_) {}
    o.headers = Object.assign({}, h, o.headers || {});
    return fetch(path, o)
      .then(function (r) { if (!r.ok) throw new Error(String(r.status)); return r.json(); });
  }

  // ── Karte buchen (GPU auf Abruf, Remo #859) ──────────────────────────────
  // GET/POST /api/account/power/gpu. 404 (Schalter aus), 401 (Gast) oder allowed=false -> gpu = null, nichts zu sehen.
  function gpuReq(body) {
    var o = { credentials: 'same-origin', headers: {} };
    try { if (typeof window.vhPayHeaders === 'function') o.headers = window.vhPayHeaders(); } catch (_) {}
    if (body) { o.method = 'POST'; o.headers = Object.assign({}, o.headers, { 'Content-Type': 'application/json' }); o.body = JSON.stringify(body); }
    return fetch('/api/account/power/gpu', o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) { return { ok: r.ok, status: r.status, j: j || {} }; });
    });
  }
  function gpuLoad() {
    return gpuReq().then(function (r) {
      gpu = r.ok && r.j.allowed ? r.j : null;
      if (!gpu) booking = false;
      return gpu;
    }).catch(function () { return gpu; });
  }
  function redraw() { draw(st || { mode: 'live', power: { state: 'fehler' } }); syncGpuRow(); }
  function say(t) {   // kurzer Hinweis in der Blase über dem Knopf (Muster i-Blase)
    var tip = document.getElementById('vh-power-tip'), wrap = btn && btn.parentNode; if (!tip || !wrap) return;
    tip.textContent = t; tip.hidden = false;
    var r = wrap.getBoundingClientRect(); tip.style.left = r.left + 'px'; tip.style.bottom = (innerHeight - r.top + 8) + 'px';
    clearTimeout(tipTimer); tipTimer = setTimeout(function () { tip.hidden = true; tip.textContent = TX.whatTx; }, 5000);
  }
  function why(reason) { return TX.why[reason] || TX.why['']; }
  function gpuClick() {
    gpuLoad().then(function (g) {
      if (!g) return;   // wie bisher: ohne Wirkung
      if (g.state === 'ready' && g.mine) { booking = false; send('power'); return; }
      if (g.state === 'starting' && g.mine) { booking = true; redraw(); gpuPoll(); return; }
      if (g.state === 'off' || g.state === 'error') { askBook(g.offer, false); return; }
      say(why(g.state === 'busy' ? 'busy' : g.reason));   // busy, stopping
    });
  }
  function cents(p) { var c = Math.round(p * 1000) / 10; return String(c).replace('.', EN ? '.' : ','); }
  function dlg() {
    if (bookDlg) return bookDlg;
    bookDlg = el('div', 'vh-pw-ask'); bookDlg.id = 'vh-pw-book'; bookDlg.setAttribute('role', 'dialog'); bookDlg.setAttribute('aria-modal', 'true');
    var box = el('div'), t = el('p'), l1 = el('div', 'vh-pw-bl'), l2 = el('div', 'vh-pw-bl'), ok = el('button', 'vh-pw-pri'), no = el('button', null, TX.cancel);
    t.id = 'vh-pw-book-t'; l1.id = 'vh-pw-book-p'; l2.id = 'vh-pw-book-n'; ok.id = 'vh-pw-book-ok'; no.id = 'vh-pw-book-no';
    ok.type = no.type = 'button';
    no.addEventListener('click', function () { bookDlg.hidden = true; });
    bookDlg.addEventListener('click', function (e) { e.stopPropagation(); if (e.target === bookDlg) bookDlg.hidden = true; });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && bookDlg && !bookDlg.hidden) bookDlg.hidden = true; });
    box.appendChild(t); box.appendChild(l1); box.appendChild(l2); box.appendChild(ok); box.appendChild(no); bookDlg.appendChild(box);
    document.body.appendChild(bookDlg);
    return bookDlg;
  }
  function showDlg(title, l1, l2, okText, okOn, onOk) {
    var d = dlg(), ok = d.querySelector('#vh-pw-book-ok');
    d.querySelector('#vh-pw-book-t').textContent = title;
    var a = d.querySelector('#vh-pw-book-p'), b = d.querySelector('#vh-pw-book-n');
    a.textContent = l1 || ''; a.hidden = !l1; b.textContent = l2 || ''; b.hidden = !l2;
    ok.textContent = okText; ok.disabled = !okOn; ok.onclick = function () { if (!ok.disabled) { ok.disabled = true; onOk(); } };
    d.hidden = false;
    try { (okOn ? ok : d.querySelector('#vh-pw-book-no')).focus(); } catch (_) {}
  }
  // Preis nur aus offer.price_user_per_min (USD/min), nie selbst gerechnet. Fehlt er: kein Preis, Knopf aus.
  function askBook(offer, again) {
    var g = gpu || {}, pm = offer && offer.price_user_per_min;
    var has = typeof pm === 'number' && pm > 0 && offer.available !== false && typeof offer.total_usd_per_h === 'number';
    var l1 = has ? TX.bookPrice.replace('{p}', cents(pm)) : (offer && offer.available === false ? TX.noCard : '');
    var l2 = g.idle_stop_min > 0 ? TX.bookIdle.replace('{n}', Math.round(g.idle_stop_min)) : '';
    showDlg(again ? TX.newPrice : TX.bookT, l1, l2, TX.book, has, function () { book(offer, again); });
  }
  function book(offer, again) {
    gpuReq({ action: 'start', confirm_usd_per_h: offer.total_usd_per_h }).then(function (r) {
      var d = r.j.detail;
      if (r.ok) {
        bookDlg.hidden = true; gpu = r.j;
        if (gpu.state === 'ready') { booking = false; send('power'); }
        else if (gpu.state === 'starting') { booking = true; redraw(); gpuPoll(); }
        else { booking = false; redraw(); say(why(gpu.reason)); }
        return;
      }
      if (r.status === 409 && d === 'preis_geaendert' && r.j.offer && !again) {   // neuer Preis: einmal neu bestätigen, nie still buchen
        if (gpu) gpu.offer = r.j.offer;
        askBook(r.j.offer, true); return;
      }
      bookDlg.hidden = true; booking = false; redraw(); say(why(typeof d === 'string' ? d : ''));
    }).catch(function () { bookDlg.hidden = true; booking = false; redraw(); say(why('')); });
  }
  function gpuPoll() {
    clearTimeout(gpuTimer);
    gpuTimer = setTimeout(function () {
      if (!booking) return;
      gpuLoad().then(function (g) {
        if (!booking && !g) { redraw(); return; }
        if (!booking) return;
        if (g.state === 'ready') { booking = false; redraw(); send('power'); return; }
        if (g.state === 'starting') { redraw(); gpuPoll(); return; }
        booking = false; redraw(); say(why(g.state === 'busy' ? 'busy' : g.reason));   // error/busy/off: wieder "nicht verfügbar"
      });
    }, window.vhPowerPollMs || 5000);
  }
  function hhmm(iso) {
    var d = new Date(iso); if (isNaN(d)) return '';
    return ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2);
  }
  // Zeile im Power-Fenster: "Karte: läuft seit … · Stoppen", nur für die eigene, laufende Karte
  function syncGpuRow() {
    var row = document.getElementById('vh-pw-gpu'); if (!row) return;
    var on = !!(gpu && gpu.mine && gpu.state === 'ready');
    row.hidden = !on;
    if (on) row.querySelector('.vh-pw-ml').textContent = gpu.started_at ? TX.since.replace('{t}', hhmm(gpu.started_at)) : '';
  }
  function askStop() {
    showDlg(TX.stopT, '', '', TX.stop, true, function () {
      gpuReq({ action: 'stop' }).then(function (r) {
        bookDlg.hidden = true;
        if (r.ok) gpu = r.j.allowed ? r.j : null; else say(why(typeof r.j.detail === 'string' ? r.j.detail : ''));
        booking = false; syncGpuRow();
      }).catch(function () { bookDlg.hidden = true; say(why('')); });
    });
  }

  function buildPanel() {
    panel = el('div', 'vh-pw-p'); panel.id = 'vh-power-panel'; panel.hidden = true;
    panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-label', TX.more);

    var rv = el('div', 'vh-pw-row'); rv.dataset.part = 'voice'; rv.hidden = true;
    var lv = el('label', null, TX.voice); lv.htmlFor = 'vh-pw-voice';
    var sv = el('select'); sv.id = 'vh-pw-voice';
    sv.addEventListener('change', function () { prefs.voice = sv.value; savePrefs({ voice: sv.value }); sendObj({ voice: sv.value }); });
    rv.appendChild(lv); rv.appendChild(sv);

    var rt = el('div', 'vh-pw-row');
    var lt = el('label', null, TX.think); lt.htmlFor = 'vh-pw-think';
    var ct = el('input', 'vh-pw-sw'); ct.type = 'checkbox'; ct.id = 'vh-pw-think'; ct.setAttribute('role', 'switch');
    ct.addEventListener('change', function () { prefs.thinking = ct.checked; savePrefs({ thinking: ct.checked }); sendObj({ thinking: ct.checked }); });
    rt.appendChild(lt); rt.appendChild(ct);

    var rm = el('div', 'vh-pw-row');
    var mm = el('div', 'vh-pw-m');
    mm.appendChild(el('span', 'vh-pw-k', TX.model));
    var ml = el('span', 'vh-pw-ml', '…'); ml.id = 'vh-pw-ml'; mm.appendChild(ml);
    var info = el('button', 'vh-pw-i', 'i'); info.type = 'button'; info.title = TX.info; info.setAttribute('aria-label', TX.info);
    info.addEventListener('click', function (e) { e.stopPropagation(); note.hidden = !note.hidden; });
    mm.appendChild(info);
    var ch = el('button', 'vh-pw-btn', TX.change); ch.type = 'button'; ch.setAttribute('aria-expanded', 'false');
    rm.appendChild(mm); rm.appendChild(ch);
    var note = el('p', 'vh-pw-note', TX.info); note.hidden = true;
    var nx = el('p', 'vh-pw-note', TX.nextStart); nx.id = 'vh-pw-next'; nx.hidden = true;

    var pick = el('div'); pick.hidden = true;
    var rs = el('div', 'vh-pw-row');
    var q = el('input'); q.type = 'search'; q.placeholder = TX.search; q.setAttribute('aria-label', TX.search);
    rs.appendChild(q);
    var rf = el('div', 'vh-pw-row'); rf.style.justifyContent = 'flex-start';
    [['all', TX.all], ['uncensored', TX.uncensored]].forEach(function (f) {
      var b = el('button', 'vh-pw-btn', f[1]); b.type = 'button'; b.dataset.f = f[0];
      b.setAttribute('aria-pressed', f[0] === flt ? 'true' : 'false');
      b.addEventListener('click', function () {
        flt = f[0];
        rf.querySelectorAll('button').forEach(function (x) { x.setAttribute('aria-pressed', x.dataset.f === flt ? 'true' : 'false'); });
        loadModels(q.value);
      });
      rf.appendChild(b);
    });
    var list = el('ul', 'vh-pw-list'); list.id = 'vh-pw-list';
    pick.appendChild(rs); pick.appendChild(rf); pick.appendChild(list);
    q.addEventListener('input', function () { clearTimeout(qTimer); qTimer = setTimeout(function () { loadModels(q.value); }, 300); });
    ch.addEventListener('click', function () {
      pick.hidden = !pick.hidden; ch.setAttribute('aria-expanded', pick.hidden ? 'false' : 'true');
      if (!pick.hidden) { loadModels(q.value); try { q.focus(); } catch (_) {} }
    });

    panel.appendChild(el('p', 'vh-pw-note vh-pw-what', TX.whatTx));   // Handy: i-Knopf fehlt, Erklärung steht hier
    var rg = el('div', 'vh-pw-row'); rg.id = 'vh-pw-gpu'; rg.hidden = true;
    var gm = el('div', 'vh-pw-m'); gm.appendChild(el('span', 'vh-pw-k', TX.card)); gm.appendChild(el('span', 'vh-pw-ml'));
    var gs = el('button', 'vh-pw-btn', TX.stop); gs.type = 'button'; gs.id = 'vh-pw-gpu-stop';
    gs.addEventListener('click', function (e) { e.stopPropagation(); askStop(); });
    rg.appendChild(gm); rg.appendChild(gs);
    panel.appendChild(rg);
    panel.appendChild(rv); panel.appendChild(rt); panel.appendChild(rm); panel.appendChild(nx); panel.appendChild(note); panel.appendChild(pick);
    panel.addEventListener('click', function (e) { e.stopPropagation(); });
    document.body.appendChild(panel);
  }

  function loadVoices() {
    if (voicesLoaded) return;
    api('/api/account/power/voices').then(function (j) {
      var sv = document.getElementById('vh-pw-voice'), all = (j.own || []).concat(j.voices || []);
      if (!sv || !all.length) return;
      sv.innerHTML = '';
      all.forEach(function (v) { var o = el('option', null, v.label || v.id); o.value = v.id; sv.appendChild(o); });
      voicesLoaded = true;
      syncPanel();
      sv.parentNode.hidden = false;
    }).catch(function () {});
  }

  function errText(e) {
    var c = String((e && e.message) || '');
    return c === '502' ? TX.hfDown : c === '422' ? TX.badModel : TX.noModels;
  }
  function loadModels(q) {
    var list = document.getElementById('vh-pw-list'); if (!list) return;
    api('/api/account/power/models?q=' + encodeURIComponent(q || '') + '&filter=' + flt).then(function (j) {
      var ms = j.models || [], cur = j.current || (pw().model || {});
      list.innerHTML = '';
      if (!ms.length) { list.appendChild(el('li', 'vh-pw-note', TX.none)); return; }
      ms.slice(0, 20).forEach(function (m) {
        var li = el('li'), b = el('button'), fit = m.compatible !== false; b.type = 'button';
        b.appendChild(document.createTextNode(m.label || m.id));
        var meta = [m.size_gb ? m.size_gb + ' GB' : '', (m.tags || []).join(', '), fit ? '' : TX.noFit].filter(Boolean).join(' · ');
        if (meta) b.appendChild(el('small', null, meta));
        if (cur && cur.id === m.id && (!cur.file || cur.file === m.file)) b.setAttribute('aria-current', 'true');
        if (!fit) b.disabled = true;   // Remo: nicht passende Modelle ausgegraut zeigen
        b.addEventListener('click', function () {
          api('/api/account/power/model', { method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: m.id, file: m.file }) }).then(function (r) {
            var c = (r && r.current) || m, ml = document.getElementById('vh-pw-ml'), nx = document.getElementById('vh-pw-next');
            if (ml) ml.textContent = c.label || m.label || m.id;
            if (nx) { nx.textContent = TX.nextStart; nx.hidden = false; }
            prefs.model = c; list.parentNode.hidden = true;
            var ch = panel.querySelector('.vh-pw-btn[aria-expanded]'); if (ch) ch.setAttribute('aria-expanded', 'false');
          }).catch(function (e) { var nx = document.getElementById('vh-pw-next'); if (nx) { nx.textContent = errText(e); nx.hidden = false; } });
        });
        li.appendChild(b); list.appendChild(li);
      });
    }).catch(function (e) { list.innerHTML = ''; list.appendChild(el('li', 'vh-pw-note', errText(e))); });
  }

  // Fest gespeicherte Vorgaben (Remo #847: GET/POST /api/account/power/prefs {voice, thinking} -> {voice, thinking, model})
  function loadPrefs() {
    return api('/api/account/power/prefs').then(function (j) { prefs = j || {}; syncPanel(); }).catch(function () {});
  }
  function savePrefs(o) {
    api('/api/account/power/prefs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(o) })
      .then(function (j) { if (j) prefs = j; }).catch(function () {});
  }

  function syncPanel() {
    if (!panel) return;
    // Laufender Call zuerst, sonst die gespeicherten Vorgaben
    var p = pw(), ml = document.getElementById('vh-pw-ml'), ct = document.getElementById('vh-pw-think'), sv = document.getElementById('vh-pw-voice');
    var mo = p.model || prefs.model;
    if (ml) ml.textContent = (mo && (mo.label || mo.id)) || '–';
    if (ct) ct.checked = typeof p.thinking === 'boolean' ? p.thinking : !!prefs.thinking;
    var v = p.voice || prefs.voice;
    if (sv && v) sv.value = v;
  }

  function togglePanel(open) {
    if (!panel) buildPanel();
    var o = open == null ? panel.hidden : open;
    panel.hidden = !o;
    if (gear) gear.setAttribute('aria-expanded', o ? 'true' : 'false');
    if (o) { syncPanel(); loadVoices(); loadPrefs(); syncGpuRow(); gpuLoad().then(syncGpuRow); }
  }

  // ── Eingang ──────────────────────────────────────────────────────────────
  window.vhPowerOnPacket = function (o) {
    if (!o || typeof o !== 'object') return;
    st = o;
    if (o.mode === 'live' && o.power && o.power.state !== 'startet') wantPower = false;
    draw(o);
    // Einmal je Call nachsehen, ob man selbst eine Karte buchen kann: dann ist "nicht verfügbar" klickbar
    if (o.power && o.power.state === 'fehler' && !gpuChecked) { gpuChecked = true; gpuLoad().then(function () { if (st) draw(st); }); }
    maybeAsk(o);
    syncPanel();
    voiceBtnSync();
  };
  // Beschriftung der Stimme im Transkript, solange Power mit eigener Stimme läuft (sonst null).
  window.vhPowerTts = function () {
    var p = pw();
    if (!st || st.mode !== 'power' || p.state !== 'bereit' || !p.tts) return null;
    if (p.voice_label) return String(p.voice_label);
    var v = String(p.voice || 'Aiden');
    return v.charAt(0).toUpperCase() + v.slice(1) + TX.ownGpu;
  };
  window.vhPowerOn = function () { return !!(st && st.mode === 'power' && pw().state === 'bereit'); };
  window.vhPowerOpen = function () { togglePanel(true); };
  function voiceBtnSync() { try { window.dispatchEvent(new Event('vh-voice-changed')); } catch (_) {} }
  window.vhPowerReset = function () {
    st = null; wantPower = false; asked = false; booking = false; gpuChecked = false; clearTimeout(gpuTimer);
    if (bookDlg) bookDlg.hidden = true;
    if (btn) btn.parentNode.hidden = true;
    if (panel) panel.hidden = true;
    if (ask) ask.hidden = true;
    voiceBtnSync();
  };
})();
