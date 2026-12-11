/* Ziele im Call (NEUE-UI Increment 2, Variante B "Ziel-Leiste", Produktentscheidung 04.11.2026), nur hinter dem Beta-Schalter
   "Neue Oberfläche" (localStorage vh-beta-ui-v1) und nur für den Konto-Inhaber.
   Stand kommt vom Worker auf Topic delta.goals (nur an den Inhaber, Replay bei Beitritt):
     {op: "reset", goals} | {op: "upsert", goal} | {op: "delete", nr} | {op: "ack", cmd, ok, req?, nr?}
   Ziel: {nr, title, done_when, project, state: offen|erreicht|verworfen, created_by, min_n}.
   Ändern (nur Inhaber): delta.goals {op: create | update | delete | assign, ...} an den Worker, Antwort ack.
   Gäste bekommen kein delta.goals: dann bleibt alles aus, die Panels zeigen ihre gewohnte Ansicht.
   Hier: Ziel-Leiste links (Handy: Chips über dem Sheet), Filter "Alle Ziele / Ziel / Ohne Ziel", Ziel-Überschriften
   für die Panels (voice.html, decisions.js, kanban.js), "Ziel zuordnen", "+ Neues Ziel".
   Alle Texte sind fremde Inhalte: nur textContent, nie innerHTML, nie Log. */
(function () {
  'use strict';
  var D = window.VH_I18N;
  if (D && D.de && D.en) {
    Object.assign(D.de, {
      'gl.title': 'Ziele', 'gl.all': 'Alle Ziele', 'gl.none': 'Ohne Ziel', 'gl.q': '{n} offen', 'gl.new': '+ Neues Ziel',
      'gl.newT': 'Ziel', 'gl.newDw': 'fertig wenn …', 'gl.dw': 'fertig wenn: {t}', 'gl.assign': 'Ziel zuordnen',
      'gl.assignAria': 'Ziel zuordnen: {t}', 'gl.done': 'erreicht', 'gl.fail': 'Hat nicht geklappt', 'gl.goal': 'Ziel {n}',
      'gl.chips': 'Ziele', 'gl.cancel': 'Abbrechen',
      'gl.leit': 'Leitsterne', 'gl.pin': 'Leitstern {n} anpinnen: gilt in jedem Call', 'gl.unpin': 'Leitstern {n} lösen'
    });
    Object.assign(D.en, {
      'gl.title': 'Goals', 'gl.all': 'All goals', 'gl.none': 'No goal', 'gl.q': '{n} open', 'gl.new': '+ New goal',
      'gl.newT': 'Goal', 'gl.newDw': 'done when …', 'gl.dw': 'done when: {t}', 'gl.assign': 'Assign goal',
      'gl.assignAria': 'Assign goal: {t}', 'gl.done': 'reached', 'gl.fail': 'Did not work', 'gl.goal': 'Goal {n}',
      'gl.chips': 'Goals', 'gl.cancel': 'Cancel',
      'gl.leit': 'Guiding stars', 'gl.pin': 'Pin guiding star {n}: applies in every call', 'gl.unpin': 'Unpin guiding star {n}'
    });
  }
  var T = function (k, v) { try { return window.vhT ? window.vhT(k, v) : k; } catch (_) { return k; } };
  var H = document.documentElement;
  var BETA_KEY = 'vh-beta-ui-v1', FOCUS_KEY = 'vh-goal-focus-v1';
  var goals = new Map();      // nr -> Ziel
  var known = false;          // delta.goals angekommen = Inhaber dieses Kontos
  var focus = null;           // null = alle, 0 = ohne Ziel, sonst Ziel-Nr
  var srcs = {};              // Quelle -> () => [Ziel-Nr je Element] (Zählung)
  var reqN = 0, failT = 0, formOpen = false;
  try { var f0 = sessionStorage.getItem(FOCUS_KEY); if (f0 !== null && f0 !== '' && isFinite(Number(f0))) focus = Number(f0); } catch (_) {}

  var el = function (tag, cls, txt) { var e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = String(txt); return e; };
  var int = function (v) { var n = Number(v); return isFinite(n) && n > 0 ? Math.floor(n) : 0; };
  var betaOn = function () { try { return localStorage.getItem(BETA_KEY) === '1'; } catch (_) { return false; } };
  var ctx = function () { return window.vhDecCtx || null; };
  var live = function () { var c = ctx(), r = c && c.room ? c.room() : null; return !!(r && (r.state === 'connected' || r.state === 'reconnecting')); };

  // ── Daten ────────────────────────────────────────────────────────────────
  function put(g) {
    if (!g || typeof g !== 'object') return;
    var nr = int(g.nr); if (!nr) return;
    var st = g.state === 'erreicht' || g.state === 'verworfen' ? g.state : 'offen';
    goals.set(nr, { nr: nr, title: String(g.title == null ? '' : g.title).replace(/\s+/g, ' ').trim().slice(0, 80),
      done_when: String(g.done_when == null ? '' : g.done_when).replace(/\s+/g, ' ').trim().slice(0, 200),
      project: typeof g.project === 'string' ? g.project : '', state: st,
      min_n: Number(g.min_n) > 0 ? Number(g.min_n) : null });
  }
  var shownGoal = function (g) { return !!g && g.state !== 'verworfen'; };
  // Ziel-Nr eines Elements -> gültige Nr oder 0 (gelöschtes oder verworfenes Ziel = "ohne Ziel")
  function norm(nr) { var n = int(nr); return n && shownGoal(goals.get(n)) ? n : 0; }
  // Anzeigereihenfolge wie der Server (goals.order_goals): offene vor erreichten, darin kleinste Entscheidungsnummer
  // (beantwortete zählen mit), dann Ziel-Nr
  function order() {
    var tier = { offen: 0, erreicht: 1 };
    var mn = function (g) {
      var a = Infinity, b = Infinity;
      try { if (window.vhDecGoalMin) { var m = window.vhDecGoalMin(g.nr); if (m > 0) a = m; } } catch (_) {}
      if (g.min_n) b = g.min_n;
      return Math.min(a, b);
    };
    return Array.from(goals.values()).filter(shownGoal).sort(function (x, y) {
      var tx = tier[x.state] || 0, ty = tier[y.state] || 0;
      if (tx !== ty) return tx - ty;
      var mx = mn(x), my = mn(y);
      if (mx !== my) return mx < my ? -1 : 1;
      return x.nr - y.nr;
    });
  }
  var shown = function () { return betaOn() && known && live(); };
  var grouping = function () { return shown() && goals.size > 0; };
  var keep = function (nr) { return focus === null || focus === (int(nr) || 0); };
  function count(nr) {
    var n = 0;
    Object.keys(srcs).forEach(function (k) { try { srcs[k]().forEach(function (g) { if (norm(g) === nr) n++; }); } catch (_) {} });
    return n;
  }
  var openQ = function (nr) { try { return window.vhDecOpenGoal ? window.vhDecOpenGoal(nr) : 0; } catch (_) { return 0; } };
  // Elemente nach Ziel gruppieren: [{nr, items}] in Anzeigereihenfolge, "ohne Ziel" (0) zuletzt, nur was der Filter zeigt
  function group(list, goalOf) {
    var by = new Map();
    list.forEach(function (x) { var n = norm(goalOf(x)); if (!by.has(n)) by.set(n, []); by.get(n).push(x); });
    var out = [];
    order().forEach(function (g) { if (by.has(g.nr) && keep(g.nr)) out.push({ nr: g.nr, items: by.get(g.nr) }); });
    if (by.has(0) && keep(0)) out.push({ nr: 0, items: by.get(0) });
    return out;
  }
  // Ziel-Überschrift einer Gruppe in einem Panel
  function head(nr) {
    var g = nr ? goals.get(nr) : null;
    var h = el('div', 'vh-gh' + (nr ? '' : ' ng') + (g && g.state === 'erreicht' ? ' fin' : ''));
    h.setAttribute('role', 'heading'); h.setAttribute('aria-level', '3'); h.dataset.goal = String(nr);
    if (g) {
      h.appendChild(el('span', 'vh-gh-n', 'Z' + g.nr));
      h.appendChild(el('span', 'vh-gh-t', g.title));
      h.setAttribute('aria-label', T('gl.goal', { n: g.nr }) + ': ' + g.title);
    } else h.appendChild(el('span', 'vh-gh-t', T('gl.none')));
    return h;
  }

  // ── Senden ───────────────────────────────────────────────────────────────
  function send(obj) {
    var c = ctx(); if (!c) return false;
    var room = c.room && c.room(), w = c.worker && c.worker();
    if (!room || !w || room.state !== 'connected') return false;
    try {
      var p = room.localParticipant.publishData(new TextEncoder().encode(JSON.stringify(obj)),
        { reliable: true, topic: 'delta.goals', destinationIdentities: [w] });
      if (p && p.catch) p.catch(function () {});
      return true;
    } catch (_) { return false; }
  }
  function fail() {
    var r = document.getElementById('vh-goal-rail'); if (r) r.classList.add('vh-gfail');
    var c = document.getElementById('vh-goal-chips'); if (c) c.classList.add('vh-gfail');
    clearTimeout(failT);
    failT = setTimeout(function () { ['vh-goal-rail', 'vh-goal-chips'].forEach(function (id) { var e = document.getElementById(id); if (e) e.classList.remove('vh-gfail'); }); }, 2500);
  }
  function create(title, doneWhen) {
    title = String(title || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    if (!title) return false;
    var o = { op: 'create', title: title, req: ++reqN };
    doneWhen = String(doneWhen || '').replace(/\s+/g, ' ').trim().slice(0, 200);
    if (doneWhen) o.done_when = doneWhen;
    if (!send(o)) { fail(); return false; }
    return true;
  }
  function assign(kind, ref, nr) {
    if (!send({ op: 'assign', kind: kind, ref: ref, goal: nr || 0, req: ++reqN })) fail();
  }

  // ── Paket ────────────────────────────────────────────────────────────────
  function onPacket(o) {
    if (!o || typeof o !== 'object') return;
    if (o.op === 'ack') { if (o.ok === false) fail(); return; }
    if (o.op === 'reset') { goals.clear(); (Array.isArray(o.goals) ? o.goals : []).forEach(put); }
    else if (o.op === 'upsert') put(o.goal);
    else if (o.op === 'delete') { var nr = int(o.nr); goals.delete(nr); if (focus === nr) setFocus(null, true); }
    else return;
    known = true;
    if (focus !== null && focus > 0 && !norm(focus)) setFocus(null, true);
    changed();
  }
  function reset() {
    goals.clear(); known = false; formOpen = false;
    leit = []; leitOwner = false;
    menuClose(); render(); place(); leitSync();
  }

  // ── Filter ───────────────────────────────────────────────────────────────
  function setFocus(nr, quiet) {
    focus = nr === null || nr === undefined ? null : int(nr);
    try { if (focus === null) sessionStorage.removeItem(FOCUS_KEY); else sessionStorage.setItem(FOCUS_KEY, String(focus)); } catch (_) {}
    if (!quiet) changed();
  }
  // alle Panels neu zeichnen (vorhandene Fokus-Mechanik: Statusboard/Aktivität per vhOppRender, Entscheidungen, Kanban, Karten)
  function redrawPanels() {
    try { if (window.vhGoalsCtx && window.vhGoalsCtx.render) window.vhGoalsCtx.render(); } catch (_) {}
    try { if (window.vhDecRedraw) window.vhDecRedraw(); } catch (_) {}
    try { if (window.vhKbRedraw) window.vhKbRedraw(); } catch (_) {}
    try { if (window.vhGoalsCtx && window.vhGoalsCtx.cards) window.vhGoalsCtx.cards(); } catch (_) {}
  }
  function changed() { render(); place(); redrawPanels(); leitSync(); }
  function sync() { render(); place(); redrawPanels(); leitSync(); }   // Beta-Schalter, Sprache, Call-Start/-Ende

  // ── Auswahlmenü "Ziel zuordnen" ──────────────────────────────────────────
  var menu = null, menuFor = null;
  function menuClose() {
    if (menu && menu.parentNode) menu.parentNode.removeChild(menu);
    if (menuFor) { menuFor.setAttribute('aria-expanded', 'false'); }
    menu = null; menuFor = null;
  }
  function menuOpen(btn, kind, ref) {
    menuClose();
    var gs = order().filter(function (g) { return g.state === 'offen'; });
    if (!gs.length) return;
    menu = el('div', 'vh-gmenu'); menu.setAttribute('role', 'menu');
    gs.forEach(function (g) {
      var b = el('button', 'vh-gmenu-i'); b.type = 'button'; b.setAttribute('role', 'menuitem');
      b.appendChild(el('span', 'vh-gh-n', 'Z' + g.nr)); b.appendChild(el('span', 'vh-gmenu-t', g.title));
      b.addEventListener('click', function (e) { e.stopPropagation(); menuClose(); assign(kind, ref, g.nr); });
      menu.appendChild(b);
    });
    document.body.appendChild(menu);
    btn.setAttribute('aria-expanded', 'true'); menuFor = btn;
    var r = btn.getBoundingClientRect(), w = menu.offsetWidth, h = menu.offsetHeight;
    var left = Math.max(8, Math.min(innerWidth - w - 8, r.left)), top = r.bottom + 4;
    if (top + h > innerHeight - 8) top = Math.max(8, r.top - h - 4);
    menu.style.left = Math.round(left) + 'px'; menu.style.top = Math.round(top) + 'px';
    var f = menu.querySelector('button'); if (f) try { f.focus({ preventScroll: true }); } catch (_) {}
  }
  document.addEventListener('pointerdown', function (e) { if (menu && !menu.contains(e.target) && e.target !== menuFor) menuClose(); }, true);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && menu) { var b = menuFor; menuClose(); if (b) try { b.focus({ preventScroll: true }); } catch (_) {} } });
  // Knopf "Ziel zuordnen" für ein Element ohne Ziel (kind: decision | card; ref: id bzw. Karten-Nr)
  function assignBtn(kind, ref, label) {
    var b = el('button', 'vh-gassign', T('gl.assign')); b.type = 'button';
    b.setAttribute('aria-haspopup', 'menu'); b.setAttribute('aria-expanded', 'false');
    b.setAttribute('aria-label', T('gl.assignAria', { t: label || '' }));
    b.addEventListener('click', function (e) { e.stopPropagation(); if (menuFor === b) menuClose(); else menuOpen(b, kind, ref); });
    return b;
  }

  // ── "+ Neues Ziel": ein Feld Titel, optional "fertig wenn", Enter = fertig ─
  function formEl() {
    var f = el('form', 'vh-gnewf'); f.setAttribute('autocomplete', 'off');
    var t = el('input', 'vh-gin'); t.type = 'text'; t.maxLength = 80; t.placeholder = T('gl.newT'); t.setAttribute('aria-label', T('gl.newT'));
    var d = el('input', 'vh-gin vh-gin-dw'); d.type = 'text'; d.maxLength = 200; d.placeholder = T('gl.newDw'); d.setAttribute('aria-label', T('gl.newDw'));
    var close = function () { formOpen = false; render(); place(); };
    f.addEventListener('submit', function (e) {
      e.preventDefault();
      if (!t.value.trim()) { try { t.focus(); } catch (_) {} return; }
      if (create(t.value, d.value)) close();
    });
    f.addEventListener('keydown', function (e) { if (e.key === 'Escape') { e.stopPropagation(); close(); } });
    f.appendChild(t); f.appendChild(d);
    var ok = el('button', 'vh-gin-ok'); ok.type = 'submit'; ok.hidden = true; f.appendChild(ok);   // Enter löst submit aus
    return f;
  }
  function newBtn() {
    var b = el('button', 'vh-gnew', T('gl.new')); b.type = 'button'; b.setAttribute('aria-expanded', String(formOpen));
    b.addEventListener('click', function () { formOpen = !formOpen; render(); place(); if (formOpen) { var i = document.querySelector('.vh-gnewf .vh-gin'); if (i) try { i.focus({ preventScroll: true }); } catch (_) {} } });
    return b;
  }

  // ── Leiste (Laptop) und Chips (Handy) ────────────────────────────────────
  var rail = null, chips = null;
  var phone = function () { return H.classList.contains('vh-phone'); };
  var narrow = function () { return H.classList.contains('vh-narrow'); };
  function pick(nr) { setFocus(focus === nr ? null : nr); }
  function railItem(nr, g) {
    var on = focus === nr, b = el('button', 'vh-gi' + (on ? ' on' : '') + (nr === 0 ? ' ng' : '') + (g && g.state === 'erreicht' ? ' fin' : ''));
    b.type = 'button'; b.setAttribute('aria-pressed', String(on)); b.dataset.goal = String(nr);
    b.appendChild(el('span', 'vh-gn', nr === 0 ? '?' : String(nr)));
    var x = el('div', 'vh-gx');
    x.appendChild(el('div', 'vh-goal-t', nr === 0 ? T('gl.none') : g.title));
    if (g && g.done_when) x.appendChild(el('div', 'vh-goal-dw', T('gl.dw', { t: g.done_when })));
    var q = nr ? openQ(nr) : 0, meta = el('div', 'vh-gmeta');
    if (q) meta.appendChild(el('span', 'vh-gcnt q', T('gl.q', { n: q })));
    if (g && g.state === 'erreicht') meta.appendChild(el('span', 'vh-gcnt', T('gl.done')));
    if (meta.firstChild) x.appendChild(meta);
    b.appendChild(x);
    b.addEventListener('click', function () { pick(nr); });
    return b;
  }
  function allItem() {
    var on = focus === null, b = el('button', 'vh-gi vh-gi-all' + (on ? ' on' : '')); b.type = 'button'; b.setAttribute('aria-pressed', String(on));
    b.dataset.goal = 'all';
    b.appendChild(el('span', 'vh-gn', '∗'));
    var x = el('div', 'vh-gx'); x.appendChild(el('div', 'vh-goal-t', T('gl.all'))); b.appendChild(x);
    b.addEventListener('click', function () { setFocus(null); });
    return b;
  }
  function chip(nr, g) {
    var on = focus === nr, b = el('button', 'vh-gchip' + (on ? ' on' : '') + (nr === 0 ? ' ng' : '') + (g && g.state === 'erreicht' ? ' fin' : ''));
    b.type = 'button'; b.setAttribute('aria-pressed', String(on)); b.dataset.goal = String(nr);
    if (nr === 0) { b.appendChild(el('span', null, T('gl.none'))); var c0 = count(0); if (c0) b.appendChild(el('span', 'vh-gcq', String(c0))); }
    else {
      b.appendChild(el('b', null, String(nr))); b.appendChild(el('span', 'vh-gct', g.title));
      var q = openQ(nr); if (q) b.appendChild(el('span', 'vh-gcq', String(q)));
    }
    b.addEventListener('click', function () { pick(nr); });
    return b;
  }
  function render() {
    var on = shown();
    // Laptop: Leiste links; schmal (Einspalten-Layout) und Handy: Chips
    var wantRail = on && !phone() && !narrow(), wantChips = on && (phone() || narrow());
    if (!wantRail) { if (rail && rail.parentNode) rail.parentNode.removeChild(rail); rail = null; }
    if (!wantChips) { if (chips && chips.parentNode) chips.parentNode.removeChild(chips); chips = null; }
    if (H.classList.contains('vh-goals-rail') !== wantRail) H.classList.toggle('vh-goals-rail', wantRail);
    if (!on) return;
    var list = order(), c0 = count(0);
    var fk = document.activeElement && document.activeElement.dataset && document.activeElement.closest && document.activeElement.closest('#vh-goal-rail, #vh-goal-chips') ? document.activeElement.dataset.goal : null;
    if (wantRail) {
      if (!rail) {
        rail = el('section', 'vh-opp-pan vh-goal-rail'); rail.id = 'vh-goal-rail'; rail.setAttribute('aria-label', T('gl.title'));
        document.body.appendChild(rail);
      }
      rail.textContent = '';
      var hd = el('div', 'vh-opp-hd'); hd.appendChild(el('span', 'vh-opp-ttl', T('gl.title') + (list.length ? ' · ' + list.length : '')));
      rail.appendChild(hd);
      var body = el('div', 'vh-opp-body');
      body.appendChild(allItem());
      list.forEach(function (g) { body.appendChild(railItem(g.nr, g)); });
      if (c0 || focus === 0) body.appendChild(railItem(0, null));
      body.appendChild(formOpen ? formEl() : newBtn());
      rail.appendChild(body);
      if (fk) { var f = rail.querySelector('[data-goal="' + fk + '"]'); if (f) try { f.focus({ preventScroll: true }); } catch (_) {} }
    }
    if (wantChips) {
      if (!chips) {
        chips = el('div', 'vh-gchips'); chips.id = 'vh-goal-chips'; chips.setAttribute('role', 'group'); chips.setAttribute('aria-label', T('gl.chips'));
        document.body.appendChild(chips);
      }
      chips.textContent = '';
      var row = el('div', 'vh-gchips-row');
      var all = el('button', 'vh-gchip' + (focus === null ? ' on' : '')); all.type = 'button'; all.dataset.goal = 'all';
      all.setAttribute('aria-pressed', String(focus === null)); all.textContent = T('gl.all');
      all.addEventListener('click', function () { setFocus(null); });
      row.appendChild(all);
      list.forEach(function (g) { row.appendChild(chip(g.nr, g)); });
      if (c0 || focus === 0) row.appendChild(chip(0, null));
      var plus = el('button', 'vh-gchip vh-gchip-new', '+'); plus.type = 'button'; plus.setAttribute('aria-label', T('gl.new')); plus.setAttribute('aria-expanded', String(formOpen));
      plus.addEventListener('click', function () { formOpen = !formOpen; render(); place(); if (formOpen) { var i = document.querySelector('.vh-gnewf .vh-gin'); if (i) try { i.focus({ preventScroll: true }); } catch (_) {} } });
      row.appendChild(plus);
      chips.appendChild(row);
      if (formOpen) chips.appendChild(formEl());
      if (fk) { var fc = chips.querySelector('[data-goal="' + fk + '"]'); if (fc) try { fc.focus({ preventScroll: true }); } catch (_) {} }
    }
  }

  // ── Lage ─────────────────────────────────────────────────────────────────
  var lastSig = '';
  function place() {
    var X = window.vhDock && window.vhDock._x;
    if (rail) {
      var top = 62, floor = innerHeight - 18;
      try {
        var o = X ? X.obstacles() : null;
        if (o) { top = Math.round(o.hb + X.GAP); [o.bar, o.foot, o.tag].forEach(function (x) { if (x) floor = Math.min(floor, x.t - X.GAP); }); }
      } catch (_) {}
      var s = rail.style;
      s.left = '18px'; s.top = top + 'px'; s.width = '214px'; s.height = Math.max(120, Math.round(floor - top)) + 'px';
    }
    if (chips) {
      // Handy: über dem Sheet (#vhm-ts.vhm-full); ohne Sheet ausblenden. Schmal: unter der Kopfzeile
      var ts = document.getElementById('vhm-ts'), open = !!(ts && ts.classList.contains('vhm-full'));
      var cs = chips.style;
      if (phone()) {
        chips.hidden = !open;
        if (open) {
          var r = ts.getBoundingClientRect();
          cs.left = '0'; cs.right = '0'; cs.top = 'auto'; cs.bottom = Math.max(0, Math.round(innerHeight - r.top + 6)) + 'px';
        }
      } else {
        chips.hidden = false;
        var hb = 52; try { var o2 = X ? X.obstacles() : null; if (o2) hb = o2.hb; } catch (_) {}
        cs.left = '18px'; cs.right = '18px'; cs.bottom = 'auto'; cs.top = Math.round(hb + 6) + 'px';
      }
    }
    var sg = [!!rail, !!chips, rail ? rail.offsetWidth : 0].join();
    if (sg !== lastSig) {   // Raster legt neu: Platz der Leiste (zweiter Lauf nach dem Einblenden, falls ein Panel noch animiert)
      lastSig = sg;
      var relayout = function () { try { if (X && X.schedule) X.schedule(); window.dispatchEvent(new Event('resize')); } catch (_) {} };
      relayout(); setTimeout(relayout, 350);
    }
  }
  window.addEventListener('resize', function () { if (!rail && !chips) return; render(); place(); });
  (function () {
    var t = 0, again = function () { clearTimeout(t); t = setTimeout(function () { if (rail || chips) place(); }, 60); };
    try { new MutationObserver(function () { if (!rail && !chips) return; var w = shown(); if ((!!rail || !!chips) !== w || !!rail !== (w && !phone() && !narrow())) { render(); } again(); }).observe(H, { attributes: true, attributeFilter: ['class'] }); } catch (_) {}
    document.addEventListener('transitionend', function (e) { if (chips && e.target && e.target.id === 'vhm-ts') again(); });
    document.addEventListener('vh:lang', function () { render(); place(); });
  })();

  // ── Leitsterne: schmale Lese-Leiste (alle Oberflächen, Produktentscheidung 10.11.) ────
  // Stand vom Worker auf delta.leitsterne {goals: [{nr, title, done_when?, source?, pinned?}]} (kanban_live.leitsterne):
  // Inhaber mit Fertig-Kriterium und Pin-Knopf, Gäste nur Titel. Nur lesen; Pin geht als delta.goals update an den Worker.
  // Mit Beta-Leiste (Neue Oberfläche) zeigt die Ziel-Leiste die Ziele schon: dann bleibt diese Leiste weg.
  var leit = [], leitOwner = false, bar = null;
  function onLeit(o) {
    if (!o || typeof o !== 'object' || !Array.isArray(o.goals)) return;
    leit = o.goals.slice(0, 3).map(function (g) {
      return { nr: int(g && g.nr), title: String((g && g.title) == null ? '' : g.title).replace(/\s+/g, ' ').trim().slice(0, 80),
        done_when: String((g && g.done_when) == null ? '' : g.done_when).replace(/\s+/g, ' ').trim().slice(0, 200),
        pinned: !!(g && g.pinned), owner: !!(g && typeof g.source === 'string') };
    }).filter(function (g) { return g.nr && g.title; });
    leitOwner = leit.some(function (g) { return g.owner; });
    renderLeit(); placeLeit();
  }
  function pin(g) {
    if (!send({ op: 'update', nr: g.nr, pinned: !g.pinned, req: ++reqN })) { fail(); return; }
    g.pinned = !g.pinned; renderLeit();
  }
  function renderLeit() {
    var want = leit.length > 0 && live() && !shown();
    if (!want) { if (bar && bar.parentNode) bar.parentNode.removeChild(bar); bar = null; return; }
    if (!bar) {
      bar = el('div', 'vh-gchips vh-leit'); bar.id = 'vh-leit'; bar.setAttribute('role', 'group');
      document.body.appendChild(bar);
    }
    bar.setAttribute('aria-label', T('gl.leit'));
    bar.textContent = '';
    var row = el('div', 'vh-gchips-row');
    row.appendChild(el('span', 'vh-leit-ttl', T('gl.leit')));
    leit.forEach(function (g) {
      var c = el('span', 'vh-gchip vh-leit-i' + (g.pinned ? ' on' : '')); c.dataset.goal = String(g.nr);
      c.appendChild(el('b', null, String(g.nr))); c.appendChild(el('span', 'vh-gct', g.title));
      if (g.done_when) c.title = T('gl.dw', { t: g.done_when });
      if (leitOwner) {
        var b = el('button', 'vh-leit-pin', '📌'); b.type = 'button'; b.setAttribute('aria-pressed', String(g.pinned));
        b.setAttribute('aria-label', T(g.pinned ? 'gl.unpin' : 'gl.pin', { n: g.nr }));
        b.addEventListener('click', function (e) { e.stopPropagation(); pin(g); });
        c.appendChild(b);
      }
      row.appendChild(c);
    });
    bar.appendChild(row);
  }
  function placeLeit() {
    if (!bar) return;
    var X = window.vhDock && window.vhDock._x, hb = 52;
    try { var o = X ? X.obstacles() : null; if (o && o.hb) hb = o.hb; } catch (_) {}
    // freie Spanne zwischen Panels, die in Höhe der Leiste stehen (Statusboard rechts, Panel links): nie verdecken
    var top = Math.round(hb + 6), lo = 18, hi = innerWidth - 18, mid = innerWidth / 2;
    ['vh-topnotes', 'vh-ss-abox'].forEach(function (id) {   // "Alle Projekte" und Zähler darunter (Handy: unter der Kopfzeile)
      var e = document.getElementById(id); if (!e || e.hidden) return;
      var r = e.getBoundingClientRect(); if (r.width > 2 && r.height > 2 && r.top < 160) top = Math.max(top, Math.round(r.bottom + 6));
    });
    try {
      document.querySelectorAll('.vh-opp-pan').forEach(function (p) {
        if (p === bar || p.hidden || p.id === 'vh-goal-rail') return;
        var r = p.getBoundingClientRect();
        if (r.width < 2 || r.height < 2 || r.top > top + 38 || r.bottom < top) return;
        if (r.left >= mid) hi = Math.min(hi, r.left - 8); else if (r.right <= mid) lo = Math.max(lo, r.right + 8);
      });
    } catch (_) {}
    if (hi - lo < 160) { lo = 18; hi = innerWidth - 18; }   // kein Platz daneben: volle Breite (Handy)
    var s = bar.style;
    s.left = Math.round(lo) + 'px'; s.right = Math.round(innerWidth - hi) + 'px'; s.bottom = 'auto'; s.top = top + 'px';
  }
  setInterval(function () { if (bar) placeLeit(); }, 800);   // Panels wandern (Raster, Fenster auf/zu)
  function leitSync() { renderLeit(); placeLeit(); }
  window.addEventListener('resize', function () { if (bar) placeLeit(); });
  document.addEventListener('vh:lang', leitSync);
  (function () { try { new MutationObserver(function () { if (!!bar !== (leit.length > 0 && live() && !shown())) leitSync(); }).observe(H, { attributes: true, attributeFilter: ['class'] }); } catch (_) {} })();

  window.vhGoals = {
    onLeit: onLeit, leit: function () { return leit.slice(); },
    onPacket: onPacket, reset: reset, sync: sync, shown: shown, grouping: grouping, keep: keep, norm: norm, order: order,
    group: group, head: head, assignBtn: assignBtn, focus: function () { return focus; }, setFocus: setFocus,
    src: function (name, fn) { srcs[name] = fn; }, count: count, create: create, assign: assign, changed: changed,
    title: function (nr) { var g = goals.get(int(nr)); return g ? g.title : ''; }
  };
})();
