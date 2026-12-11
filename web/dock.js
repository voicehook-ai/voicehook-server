/* Andock-Zonen (Produktentscheidung 10.10.2026): Statusboard, Aktivität, Entscheidungen und die
   Mitschrift (Panel unten mit den Teilnehmer-Chips) docken am Desktop in feste Zonen,
   keine Freiform. Ziehen am Griff blendet die erlaubten Zonen ein, Loslassen rastet in
   die nächste; dazu Zonen-Knöpfe im Kopf (Tastatur, Screenreader). Gemerkt je Gerät in
   localStorage vh-dock-v1.

   Zonen (zur Laufzeit aus den echten Hindernissen berechnet, nie fest verdrahtet):
     tr   rechts oben     rechte Spalte unter der Kopfzeile (heutiger Platz)
     br   rechts unten    untere Hälfte der rechten Spalte
     l    links           linke Spalte unter der Kopfzeile
     b    unten           Streifen zwischen Ring und Mitschrift (bzw. Bottom-Controls)
     mid  Mitte unten     nur die Mitschrift: ihr heutiger Platz (Standard)
   Hindernisse: Kopfzeile (inkl. show-Vorschau #vh-cards-pv, solange sichtbar), sichtbare
   Ring-Box (vhRingScreen), Gate-Pill mit Hinweis (#vh-join-gate, #vh-join-gate-hint),
   Bottom-Controls, Footer-Menü, Tagline und die Mitschrift,
   solange sie in "Mitte unten" steht. Dockt sie woanders an, wird ihr Platz frei.

   Platz-Regel: Mindestmaße je Sektion (Panels 240 x 150, Zone unten 120 hoch; Mitschrift
   300 breit und hoch genug für Chip-Zeile plus 3 Zeilen, gemessen). Reihenfolge
   Mitschrift > zuletzt geöffnetes Panel > Statusboard > Entscheidungen > Aktivität: jede
   Sektion bekommt ihre gemerkte Zone, sonst ihre Standardzone, sonst die erste freie Zone,
   die ihr Mindestmaß erfüllt. Passt sie nirgends, klappt sie zu ihrem Knopf oben zusammen
   (Markierung am Knopf); die gemerkte Wahl bleibt und greift wieder, sobald Platz ist.
   Stapeln: rechts und links untereinander, unten nebeneinander; die Mitschrift belegt eine
   Zone allein. Handy (html.vh-phone) und Fenster bis 640 px: unverändert (Bottom-Sheet).
   Erweiterbar: ein Chip-Zusatz in zweiter Zeile ändert nur die gemessene Mindesthöhe.

   Schmales Fenster (dev-3 23.10., Inhaber live bei 700 px): im Call unter NARROW = 768 px (Schwelle des Rasters,
   tiles.js MINW) und ohne Handy-Layout gilt html.vh-narrow, eine Spalte. Begründung: darunter hat das Raster keine
   Mitte und keine Andock-Zone neben dem Ring ihre 240 px (bei 700 px je 222 px), alles parkte, die Mitte blieb leer.
   Mitschrift und Panels liegen gestapelt in #vh-opp (die Mitschrift wird dort eingehängt), volle Breite, die Spalte
   scrollt; Reihenfolge aus der Anordnung im Raster (vhTiles.order: links vor rechts, oben vor unten). Ziehen ist hier
   aus: die Reihenfolge folgt der Anordnung, die beim Verbreitern exakt zurückkommt. Kein gespeicherter Zustand wird
   dabei geschrieben (vh-tiles-v1, vh-dock-v1 bleiben, wie sie sind). */
(function () {
  'use strict';
  var H = document.documentElement, B = document.body;
  var $ = function (id) { return document.getElementById(id); };
  var OPP = $('vh-opp'), WRAP = $('vh-transcript-wrap'), PRES = $('vh-presence');
  if (!OPP || !WRAP) return;

  var KEY = 'vh-dock-v1';
  var M = 18, GAP = 10, SGAP = 8, PW = 320;
  var MIN_PW = 240, MIN_PH = 150, MIN_BH = 120, MIN_WW = 300;
  var DEF = { wrap: 'mid', board: 'tr', log: 'tr', dec: 'br', kanban: 'l' };   // kanban: Konto-Kanban (kanban.js), Standard groß
  var PRIO = ['board', 'dec', 'log', 'kanban'];
  var ZP = ['tr', 'l', 'br', 'b'], ZW = ['mid', 'l', 'tr', 'br'], ORDER = ['tr', 'br', 'l', 'b'];
  var ZK = { tr: 'dock.tr', l: 'dock.l', br: 'dock.br', b: 'dock.b', mid: 'dock.mid' };

  // Texte (DE/EN) in VH_I18N, damit vhT und die Sprachumschaltung sie kennen
  try {
    var D = window.VH_I18N;
    if (D && D.de && D.en) {
      Object.assign(D.de, {
        'dock.tr': 'Rechts oben', 'dock.l': 'Links', 'dock.br': 'Rechts unten', 'dock.b': 'Unten', 'dock.mid': 'Mitte unten',
        'dock.to': 'Andocken: {z}', 'dock.grp': 'Panel andocken', 'dock.grip': 'Ziehen zum Andocken',
        'dock.wrap': 'Mitschrift andocken', 'dock.parked': 'Kein Platz in diesem Fenster. Fenster vergrößern oder ein Panel schließen.',
        'dock.full': 'Kein Platz', 'dock.fullTo': 'Andocken: {z} (kein Platz)',
        'dock.rejected': 'Kein Platz in {z}. Erst ein Panel dort verschieben oder schließen.',
        'dock.reset': 'Anordnung zurücksetzen', 'dock.resetDone': 'Anordnung zurückgesetzt.'
      });
      Object.assign(D.en, {
        'dock.tr': 'Top right', 'dock.l': 'Left', 'dock.br': 'Bottom right', 'dock.b': 'Bottom', 'dock.mid': 'Bottom center',
        'dock.to': 'Dock: {z}', 'dock.grp': 'Dock panel', 'dock.grip': 'Drag to dock',
        'dock.wrap': 'Dock transcript', 'dock.parked': 'No room in this window. Enlarge the window or close a panel.',
        'dock.full': 'No room', 'dock.fullTo': 'Dock: {z} (no room)',
        'dock.rejected': 'No room in {z}. Move or close a panel there first.',
        'dock.reset': 'Reset layout', 'dock.resetDone': 'Layout reset.'
      });
    }
  } catch (_) {}
  var T = function (k, v) { try { return window.vhT ? window.vhT(k, v) : k; } catch (_) { return k; } };

  var dflt = function () { return { wrap: 'mid', board: 'tr', log: 'tr', dec: 'br', kanban: 'l', t: {} }; };
  var st = dflt(), repair = false;
  try {
    var raw = localStorage.getItem(KEY), o = JSON.parse(raw || '{}');
    // Alter Stand (1708daa, ohne Zeitstempel) oder ungültige Werte: beim ersten Andock-Lauf im
    // Call mit der tatsächlichen Anzeige abgleichen (gespeichert == angezeigt), ohne Reset-Knopf
    if (raw && (!o || typeof o !== 'object' || !o.t || ['wrap', 'board', 'log', 'dec', 'kanban'].some(function (k) { return k in o && (k === 'wrap' ? ZW : ZP).indexOf(o[k]) < 0; }))) repair = true;
    ['wrap', 'board', 'log', 'dec', 'kanban'].forEach(function (k) { if ((k === 'wrap' ? ZW : ZP).indexOf(o[k]) >= 0) st[k] = o[k]; });
    if (o.t && typeof o.t === 'object') Object.keys(o.t).forEach(function (k) { if (typeof o.t[k] === 'number') st.t[k] = o.t[k]; });
    if (raw && (!o || typeof o !== 'object' || Array.isArray(o))) throw new Error('kaputt');
  } catch (_) {
    // nicht lesbar: nur diesen Schlüssel auf Standard (Produktentscheidung 23.10.: kaputter Zustand blockierte die Knöpfe)
    try { localStorage.removeItem(KEY); console.info('vh layout: ' + KEY + ' zurückgesetzt'); } catch (_) {}
  }
  var save = function () { try { localStorage.setItem(KEY, JSON.stringify(st)); } catch (_) {} };
  var freshOpen = {}, resetting = false;

  var pan = function (k) { return $('vh-opp-' + k); };
  var isMax = function (k) { var p = pan(k); return !!p && !p.hidden && p.classList.contains('vh-pan-max'); };
  var btnOf = function (k) { return $('btn-vh-' + k); };
  var keys = function () { return ['board', 'log', 'dec', 'kanban'].filter(function (k) { return !!pan(k); }); };
  var shown = function (e) {
    if (!e || e.hidden) return false;
    var cs = getComputedStyle(e); return cs.display !== 'none' && cs.visibility !== 'hidden';
  };
  var rect = function (e) {
    if (!shown(e)) return null;
    var b = e.getBoundingClientRect(); return b.width > 0 && b.height > 0 ? { l: b.left, t: b.top, r: b.right, b: b.bottom } : null;
  };
  var NARROW = 768;
  var inCall = function () { return !!(PRES && PRES.classList.contains('vh-in-call')); };
  var narrow = function () { return !H.classList.contains('vh-phone') && innerWidth < NARROW && inCall(); };
  var active = function () { return !H.classList.contains('vh-phone') && innerWidth > 640 && !narrow(); };
  // Klasse nur setzen, wenn sie sich ändert (H und B werden beobachtet: kein Dauer-Neulegen)
  var cls = function (el, c, v) { if (el.classList.contains(c) !== !!v) el.classList.toggle(c, !!v); };
  var wrapDockable = function () {
    return active() && inCall() && !B.classList.contains('vh-transcript-expanded') && !B.classList.contains('vh-music-on');
  };

  // ── Geometrie ──────────────────────────────────────────────────────────────
  var HEAD_IDS = ['btn-info', 'btn-vh-design', 'btn-vh-lang', 'btn-vh-account', 'btn-theme', 'label',
    'btn-vh-board', 'btn-vh-log', 'btn-vh-dec', 'btn-vh-kanban', 'btn-vh-tr', 'btn-vh-ring', 'btn-vh-layout', 'vh-cards-pv', 'vh-unsaid'];   // Chip unter dem Logo (22.10.)
  function obstacles() {
    var hb = 52;
    HEAD_IDS.forEach(function (id) { var r = rect($(id)); if (r && r.t < 120) hb = Math.max(hb, r.b); });
    var ring = null;
    // Standardgröße des Styles statt aktueller Box: Nutzer-Zoom (Regler, Mausrad, Pinch) und das
    // Wiegen der Kamera ändern die Zonen nicht, der Ring liegt dann unter den Panels
    try {
      var x = (window.vhRingScreenHome || window.vhRingScreen)();
      // Die Kamera wiegt leicht (vhSimStep, gemessen unter 1 %): 1,5 % Rand, damit der Ring nie unter ein Panel kommt
      var mx = Math.max(4, (x.right - x.left) * 0.015), my = Math.max(4, (x.bottom - x.top) * 0.015);
      ring = { l: x.left - mx, t: x.top - my, r: x.right + mx, b: x.bottom + my };
    } catch (_) {}
    // Gate-Pill und iOS-Hinweis (#246: unter der Ring-Box, wandert mit Style/Resize), solange sichtbar
    var gate = [rect($('vh-join-gate')), rect($('vh-join-gate-hint'))].filter(Boolean);
    // rail: Ziel-Leiste links (goals.js, Beta, nur Inhaber): die Spalten beginnen rechts von ihr
    return { hb: hb, ring: ring, bar: rect($('vh-bottom-bar')), foot: rect($('vh-foot')), tag: rect($('tagline')), gate: gate, rail: rect($('vh-goal-rail')) };
  }
  // wm: Rechteck der Mitschrift in "Mitte unten" (oder null, wenn sie woanders andockt)
  function zones(wm) {
    var W = innerWidth, Hh = innerHeight, o = obstacles(), top = o.hb + GAP;
    var lows = [o.bar, o.foot, o.tag, wm].concat(o.gate).filter(Boolean);
    var floorFor = function (l, r) {
      var b = Hh - M; lows.forEach(function (x) { if (x.l < r && x.r > l) b = Math.min(b, x.t - GAP); }); return b;
    };
    var rx = W - M - PW; if (o.ring && o.ring.r + GAP > rx) rx = o.ring.r + GAP;
    var col = { l: rx, t: top, w: W - M - rx }; col.h = floorFor(rx, W - M) - top;
    var ML = o.rail ? Math.round(o.rail.r + GAP) : M;   // linker Rand der Spalte: neben der Ziel-Leiste
    var lw = PW; if (o.ring && o.ring.l - GAP < ML + lw) lw = o.ring.l - GAP - ML;
    var L = { l: ML, t: top, w: lw }; L.h = floorFor(ML, ML + lw) - top;
    var bt = (o.ring ? o.ring.b : top) + GAP, bb, bl, br;
    o.gate.forEach(function (g) { if (g.b + GAP > bt) bt = g.b + GAP; });
    if (wm) { bb = wm.t - GAP; bl = wm.l; br = wm.r; }
    else {
      var fl = Hh - M; [o.bar, o.tag].forEach(function (x) { if (x) fl = Math.min(fl, x.t); });
      bb = fl - GAP; var ww = Math.min(560, W * 0.82); bl = (W - ww) / 2; br = bl + ww;
    }
    // seitlich zwischen die Spalten klemmen: Zonen überlappen sich nie (1024 px)
    if (L.w >= MIN_PW && L.t < bb && L.t + L.h > bt) bl = Math.max(bl, L.l + L.w + GAP);
    if (col.w >= MIN_PW && col.t < bb && col.t + col.h > bt) br = Math.min(br, col.l - GAP);
    var Bz = { l: bl, t: bt, w: br - bl, h: bb - bt };
    return { col: col, l: L, b: Bz, top: top, o: o };
  }
  // Fußabdruck "Mitte unten" (Ziel beim Ziehen der Mitschrift, wenn sie gerade woanders steht)
  function midFoot() {
    var w = Math.min(560, innerWidth * 0.82), h = WRAP._vhMidH || 176;
    return { l: (innerWidth - w) / 2, t: innerHeight - 64 - h, w: w, h: h };
  }
  var wrapMinH = 170;
  function measureWrapMin() {
    var tr = $('vh-transcript'); if (!tr) return;
    var wr = WRAP.getBoundingClientRect(), tq = tr.getBoundingClientRect();
    if (wr.height < 20) return;
    var cs = getComputedStyle(tr), lh = parseFloat(cs.lineHeight) || 17;
    var pad = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0) + (parseFloat(cs.borderTopWidth) || 0) * 2;
    wrapMinH = Math.ceil(wr.height - tq.height + pad + 3 * lh * 1.25);
  }

  // ── Zuteilung ──────────────────────────────────────────────────────────────
  // Regel (Produktentscheidung 10.10.): Stapeln, solange alles passt; ein Andocken, das ein anderes Element
  // verdrängen würde, wird abgelehnt (Rahmen "Kein Platz", Knopf aus, Rückmeldung). Nur bei
  // Fenster-Resize fällt ein Element ohne Platz zurück, die gemerkte Wahl bleibt.
  // Reihenfolge bei Platzmangel: wer zuerst da war (Öffnen in dieser Sitzung, dann Zeitpunkt des
  // Andockens), behält seinen Platz; Neues weicht aus. So ist die Zuteilung deterministisch und
  // ein Reload zeigt exakt denselben Zustand.
  var minH = function (k) { return k === 'wrap' ? wrapMinH : MIN_PH; };
  var minW = function (k) { return k === 'wrap' ? MIN_WW : MIN_PW; };
  var seq = {}, seqN = 0;   // Öffnungsreihenfolge in dieser Sitzung (0 = beim Laden offen)
  function zoneOk(Z, z, k) {
    if (z === 'mid') return k === 'wrap';
    if (z === 'b') return k !== 'wrap' && Z.b.w >= MIN_PW && Z.b.h >= MIN_BH;
    var r = z === 'l' ? Z.l : Z.col;
    return r.w >= minW(k) && r.h >= minH(k);
  }
  function fits(Z, occ, z, k) {
    if (!zoneOk(Z, z, k)) return false;
    if (z === 'mid') return true;
    var it = occ[z].concat([k]);
    var sumH = function (a) { return a.reduce(function (s, x) { return s + minH(x); }, 0) + Math.max(0, a.length - 1) * SGAP; };
    var wOk = function (a, w) { return a.every(function (x) { return w >= minW(x); }); };
    if (z === 'b') return it.length * MIN_PW + (it.length - 1) * SGAP <= Z.b.w;
    if (z === 'l') return wOk(it, Z.l.w) && sumH(it) <= Z.l.h;
    var tr = z === 'tr' ? it : occ.tr, br = z === 'br' ? it : occ.br;
    return wOk(it, Z.col.w) && sumH(tr) + sumH(br) + (tr.length && br.length ? GAP : 0) <= Z.col.h;
  }
  var rank = function (S, k) { return [seq[k] || 0, (S.t && S.t[k]) || 0, k === 'wrap' ? -1 : PRIO.indexOf(k)]; };
  var cmp = function (S) { return function (a, b) { var x = rank(S, a), y = rank(S, b); for (var i = 0; i < 3; i++) if (x[i] !== y[i]) return x[i] - y[i]; return 0; }; };
  // Zuteilung für einen Zustand S auf gegebener Geometrie G (rein, keine DOM-Änderung)
  function assignOn(Z, S, items, wfix) {
    var occ = { tr: [], br: [], l: [], b: [], mid: [] }, eff = {};
    items.slice().sort(cmp(S)).forEach(function (k) {
      var c = k === 'wrap' ? [wfix] : [S[k], DEF[k]].concat(ORDER), z = null;
      for (var i = 0; i < c.length && !z; i++) if ((k === 'wrap' ? ZW : ZP).indexOf(c[i]) >= 0 && fits(Z, occ, c[i], k)) z = c[i];
      eff[k] = z; if (z) occ[z].push(k);
    });
    // Reihenfolge im Stapel: Mitschrift oben, dann feste Panel-Reihenfolge (stabil, kein Springen)
    var rk = function (k) { return k === 'wrap' ? -1 : PRIO.indexOf(k); };
    Object.keys(occ).forEach(function (z) { occ[z].sort(function (a, b) { return rk(a) - rk(b); }); });
    return { occ: occ, eff: eff };
  }
  function assign(G, S) {
    var items = G.open.slice();
    if (G.wd && S.wrap !== 'mid') {
      var A = assignOn(G.Zs, S, items.concat(['wrap']), S.wrap);
      if (A.eff.wrap === S.wrap) return { A: A, wz: S.wrap, Z: G.Zs };
    }
    var A2 = assignOn(G.Zm, S, items, null);
    if (G.wd) { A2.eff.wrap = 'mid'; }
    return { A: A2, wz: G.wd ? 'mid' : null, Z: G.Zm };
  }

  // ── Anwenden ───────────────────────────────────────────────────────────────
  var last = null, dragging = null, stats = { layouts: 0, applied: 0, rejects: 0 }, lastRej = null, sig = '';
  function clearPan(p) {
    ['left', 'top', 'bottom', 'right', 'width', 'max-height', 'z-index'].forEach(function (x) { p.style.removeProperty(x); });
    p.classList.remove('vh-dock-parked', 'vh-dock-ghost');
  }
  function clearWrap() {
    ['left', 'top', 'bottom', 'right', 'width', 'height', 'max-height', 'min-height', 'transform', 'z-index'].forEach(function (x) { WRAP.style.removeProperty(x); });
    WRAP.classList.remove('vh-dock-on', 'vh-dock-ghost', 'vh-dock-min');
  }
  var wrapMin = function () { return B.classList.contains('vh-transcript-min'); };
  // Natürliche Höhe der eingeklappten Mitschrift: Unterkante des letzten sichtbaren Kinds
  function wrapNatMin() {
    var wr = WRAP.getBoundingClientRect(), bot = wr.top, cs = getComputedStyle(WRAP);
    [].forEach.call(WRAP.children, function (c) {
      if (c === WB) return; var q = c.getBoundingClientRect(); if (q.height > 0 && shown(c)) bot = Math.max(bot, q.bottom);
    });
    // Chipzeile scrollt im Panel (tiles.js, vh-pres-ovf): natürliche Höhe = sichtbare + weggescrollte Teile, Pill darunter
    var ex = 0;
    if (WRAP.classList.contains('vh-pres-ovf')) {
      ['vh-presence', 'vh-invite-banner'].forEach(function (id) { var e = document.getElementById(id); if (e && shown(e)) ex += Math.max(0, e.scrollHeight - e.clientHeight); });
      var pl = document.getElementById('vh-pres-plus'); if (pl && shown(pl)) bot = Math.max(bot, pl.getBoundingClientRect().bottom);
    }
    return Math.ceil(bot + ex - wr.top + (parseFloat(cs.paddingBottom) || 0) + (parseFloat(cs.borderBottomWidth) || 0));
  }
  function setWrap(r) {
    var s = WRAP.style;
    s.setProperty('left', Math.round(r.l) + 'px'); s.setProperty('top', Math.round(r.t) + 'px');
    s.setProperty('bottom', 'auto'); s.setProperty('right', 'auto'); s.setProperty('transform', 'none');
    s.setProperty('width', Math.round(r.w) + 'px'); s.setProperty('height', Math.round(r.h) + 'px');
    s.setProperty('max-height', 'none'); s.setProperty('min-height', '0');
    WRAP.classList.add('vh-dock-on');
    WRAP.classList.toggle('vh-dock-min', wrapMin());
  }
  var natOf = function (k) { return k === 'wrap' ? (wrapMin() ? (WRAP._vhNatMin || wrapMinH) : 1e9) : pan(k).scrollHeight; };
  // Stapel in einer Zone: Höhe nach Inhalt, zu viel Inhalt teilt sich die Höhe (Wasserstand)
  function stackV(items, r, fromBottom) {
    var n = items.length; if (!n) return;
    var nat = items.map(natOf);
    var avail = r.h - (n - 1) * SGAP, alloc = nat.slice(), idx = nat.map(function (_, i) { return i; }).sort(function (a, b) { return nat[a] - nat[b]; });
    var rest = avail;
    idx.forEach(function (i, j) { var share = rest / (n - j); alloc[i] = Math.floor(Math.min(nat[i], share)); rest -= alloc[i]; });
    var y = fromBottom ? r.t + r.h : r.t;
    var seqi = fromBottom ? items.map(function (_, i) { return n - 1 - i; }) : items.map(function (_, i) { return i; });
    seqi.forEach(function (i) {
      var k = items[i], h = alloc[i];
      if (fromBottom) y -= h;
      if (k === 'wrap') setWrap({ l: r.l, t: y, w: r.w, h: h });
      else {
        var p = pan(k), s = p.style;
        s.setProperty('left', Math.round(r.l) + 'px'); s.setProperty('width', Math.round(r.w) + 'px');
        s.setProperty('right', 'auto'); s.setProperty('max-height', Math.max(40, h) + 'px');
        if (fromBottom) { s.setProperty('top', 'auto'); s.setProperty('bottom', Math.round(innerHeight - (y + h)) + 'px'); }
        else { s.setProperty('bottom', 'auto'); s.setProperty('top', Math.round(y) + 'px'); }
      }
      y = fromBottom ? y - SGAP : y + h + SGAP;
    });
  }
  function stackH(items, r) {
    var n = items.length; if (!n) return;
    var w = (r.w - (n - 1) * SGAP) / n;
    items.forEach(function (k, i) {
      var s = pan(k).style;
      s.setProperty('left', Math.round(r.l + i * (w + SGAP)) + 'px'); s.setProperty('width', Math.floor(w) + 'px');
      s.setProperty('right', 'auto'); s.setProperty('top', 'auto');
      s.setProperty('bottom', Math.round(innerHeight - (r.t + r.h)) + 'px'); s.setProperty('max-height', Math.round(r.h) + 'px');
    });
  }
  // Geometrie einmal je Lauf: Zonen mit Mitschrift in der Mitte (Zm) und ohne (Zs).
  // Inline-Stile werden nie zum Messen entfernt (scrollTop von Panel und Mitschrift blieben sonst
  // nicht stehen); gedockte Mitschrift: Mitte-Rechteck aus dem letzten Stand in der Mitte.
  function geom() {
    var wd = wrapDockable(), wm;
    if (WRAP.classList.contains('vh-dock-on')) {
      var f = midFoot(); wm = WRAP._vhMid || { l: f.l, t: f.t, r: f.l + f.w, b: f.t + f.h };
      if (wd) { if (!wrapMin()) measureWrapMin(); WRAP._vhNatMin = wrapNatMin(); }
    } else {
      wm = rect(WRAP);
      if (wm) { WRAP._vhMid = wm; WRAP._vhMidH = wm.b - wm.t; if (wd && !wrapMin()) measureWrapMin(); }
    }
    if (wd && wrapMin()) wrapMinH = Math.max(40, WRAP._vhNatMin || 60);
    // Großes Panel (Panel-Größen, voice.html vhPanSet) liegt als Ebene in der Mitte: keine Zone
    var open = keys().filter(function (k) { return !pan(k).hidden && !isMax(k); });
    // Vollbild-Mitschrift liegt als Ebene über allem: kein Hindernis für die Zonen
    var wmZ = B.classList.contains('vh-transcript-expanded') ? null : wm;
    return { wd: wd, wm: wm, open: open, Zm: zones(wmZ), Zs: wd ? zones(null) : null };
  }
  // Großes Panel (Produktentscheidung 19.10.): freie Mitte zwischen den belegten Seitenspalten (links Zone l, rechts
  // tr/br), so breit wie die Vollbild-Mitschrift (höchstens 880 px), möglichst auf der Fenstermitte;
  // oben unter der Kopfzeile, unten über Mitschrift (Mitte unten), Zone unten, Knopfleiste und Footer.
  // Ohne belegte Seiten ist das genau die Lage der Vollbild-Mitschrift; bleibt beim späteren Raster gültig.
  function maxRect(Z, occ, wm) {
    var W = innerWidth, o = Z.o, l = M, r = W - M;
    if (occ.l.length) l = Z.l.l + Z.l.w + GAP;
    if (occ.tr.length || occ.br.length) r = Z.col.l - GAP;
    if (r - l < 480) { l = M; r = W - M; }   // Mitte zu schmal (z. B. 1024 px, beide Seiten belegt): groß geht vor, liegt darüber
    var w = Math.max(0, Math.min(880, r - l)), x = Math.max(l, Math.min(r - w, (W - w) / 2));
    var lows = [o.bar, o.foot, o.tag, wm].filter(Boolean), b = innerHeight - M;
    if (occ.b.length) lows.push({ l: Z.b.l, t: Z.b.t, r: Z.b.l + Z.b.w, b: Z.b.t + Z.b.h });
    lows.forEach(function (q) { if (q.l < x + w && q.r > x) b = Math.min(b, q.t - GAP); });
    return { l: Math.round(x), t: Math.round(Z.top), w: Math.round(w), h: Math.round(b - Z.top) };
  }
  // Würde k in z angenommen, ohne irgendein anderes Element zu verschieben?
  function accept(G, cur, k, z) {
    var S = Object.assign({}, st, { t: Object.assign({}, st.t) });
    S[k] = z; S.t[k] = Date.now() + 1;
    var R = assign(G, S), was = cur.A.eff, now = R.A.eff;
    if ((k === 'wrap' ? R.wz : now[k]) !== z) return false;
    var items = G.open.concat(G.wd ? ['wrap'] : []);
    for (var i = 0; i < items.length; i++) {
      var o = items[i]; if (o === k) continue;
      var a = o === 'wrap' ? cur.wz : was[o], b = o === 'wrap' ? R.wz : now[o];
      if (a !== b) return false;
    }
    return true;
  }
  // Fenster-Raster (Produktentscheidung 19.10., web/tiles.js): ist es an (Desktop ab 768 px im Call), legt es
  // Panels und Mitschrift in die Slots des gewählten Layouts; die Zonen-Zuteilung ruht dann.
  var tilesWas = false;
  var tilesOn = function () { try { return !!(window.vhTiles && window.vhTiles.on()); } catch (_) { return false; } };
  // Parken (vh-dock-parked) gilt nur für die Andock-Zonen: in jedem anderen Layout wieder weg. Vorher blieb es nach
  // "schmal (alles geparkt) -> breit (Raster)" am Panel hängen: html.vh-dock .vh-dock-parked = display none, das
  // Entscheidungs-Panel war offen, aber unsichtbar, und der Knopf schloss es beim Klick (Produktentscheidung 23.10., zwei Belege)
  function unpark() {
    keys().forEach(function (k) { var p = pan(k); if (p.classList.contains('vh-dock-parked')) p.classList.remove('vh-dock-parked'); });
    freshOpen = {};   // im Raster/schmal geöffnet: kein späteres Überschreiben der gemerkten Zone (vh-dock-v1)
  }
  // ── Schmal: eine Spalte ────────────────────────────────────────────────────
  var LBL = $('label'), wrapHome = null, narrowBig = null;
  function narrowApply() {
    if (tilesWas) { tilesWas = false; try { window.vhTiles.release(); } catch (_) {} }
    if (H.classList.contains('vh-dock')) { H.classList.remove('vh-dock'); keys().forEach(function (k) { clearPan(pan(k)); }); }
    unpark(); menuOpen(false);
    if (!wrapHome) { clearWrap(); wrapHome = { p: WRAP.parentNode, n: WRAP.nextSibling }; }
    if (WRAP.parentNode !== OPP) OPP.appendChild(WRAP);
    cls(H, 'vh-narrow', true);
    syncButtons(null, null); last = null; sig = '';
    var ord = ['wrap', 'log', 'dec', 'board'];
    try { if (window.vhTiles && window.vhTiles.order) ord = window.vhTiles.order(); } catch (_) {}
    // "groß" (Panel oder Mitschrift) steht oben in der Spalte und füllt sie; beim Großmachen dorthin gescrollt
    var big = B.classList.contains('vh-transcript-expanded') ? 'wrap' : (keys().filter(isMax)[0] || null);
    // Mitschrift IMMER zuerst (Produktentscheidung 26.10., Karte 11); nur ein bewusst groß gemachtes Panel geht davor
    ord = ['wrap'].concat(ord.filter(function (k) { return k !== 'wrap'; }));
    if (big) ord = [big].concat(ord.filter(function (k) { return k !== big; }));
    ord.forEach(function (k, i) { var el = k === 'wrap' ? WRAP : pan(k); if (el && el.style.order !== String(i)) el.style.order = String(i); });
    if (big !== narrowBig) { narrowBig = big; if (big) OPP.scrollTop = 0; }
    // Spalte zwischen Kopf (zweite Knopfreihe) und Knopfleiste; "groß" = sichtbare Spaltenhöhe
    var o = obstacles(), top = Math.round(o.hb + 8), fl = innerHeight;
    [o.bar, o.foot, o.tag].forEach(function (x) { if (x) fl = Math.min(fl, x.t); });
    var bot = Math.round(innerHeight - fl + 8), ch = Math.max(160, innerHeight - top - bot);
    var v = { '--vh-nar-top': top + 'px', '--vh-nar-bot': bot + 'px', '--vh-nar-h': ch + 'px', '--vh-nar-ph': Math.max(220, Math.round(ch * 0.72)) + 'px' };
    Object.keys(v).forEach(function (k) { if (H.style.getPropertyValue(k) !== v[k]) H.style.setProperty(k, v[k]); });
  }
  function narrowRelease() {
    cls(H, 'vh-narrow', false); narrowBig = null;
    ['--vh-nar-top', '--vh-nar-bot', '--vh-nar-h', '--vh-nar-ph'].forEach(function (k) { H.style.removeProperty(k); });
    keys().forEach(function (k) { pan(k).style.removeProperty('order'); });
    WRAP.style.removeProperty('order');
    if (wrapHome) {
      var h = wrapHome; wrapHome = null;
      if (h.n && h.n.parentNode === h.p) h.p.insertBefore(WRAP, h.n); else h.p.appendChild(WRAP);
    }
    sig = '';
  }
  // Titel (#label, mittig) nie unter den Kopf-Knöpfen (Produktentscheidung 23.10.: "9+" über "voicehook" bei 700 px): ragt die
  // Knopfreihe rechts in den Titel, rückt er nach links, so wenig wie nötig (mindestens 16 px Rand). Breit (1280)
  // bleibt er mittig wie bisher. Schmal stehen die Panel-Knöpfe in der zweiten Reihe (CSS html.vh-narrow).
  var HEAD_BTNS = ['btn-info', 'btn-vh-design', 'btn-vh-lang', 'btn-vh-account', 'btn-theme', 'btn-vh-board', 'btn-vh-log',
    'btn-vh-dec', 'btn-vh-tr', 'btn-vh-ring', 'btn-vh-layout'];
  function labelFit() {
    if (!LBL) return;
    var s = LBL.style, x = null;
    if (!H.classList.contains('vh-phone')) {
      var lr = LBL.getBoundingClientRect(), w = lr.width, minL = innerWidth;
      if (w > 0) {
        HEAD_BTNS.forEach(function (id) { var r = rect($(id)); if (r && r.t < lr.bottom && r.b > lr.top) minL = Math.min(minL, r.l); });
        var cx = (innerWidth - w) / 2, want = minL - 12 - w;
        if (want < cx - 0.5) x = Math.max(16, Math.floor(want));
      }
    }
    var L = x === null ? '' : x + 'px';
    if (s.left !== L) {
      if (x === null) { s.removeProperty('left'); s.removeProperty('transform'); }
      else { s.setProperty('left', L); s.setProperty('transform', 'none'); }
    }
  }
  function layout() { layout0(); labelFit(); }
  function layout0() {
    sched = 0;
    if (dragging) return;
    if (narrow()) { narrowApply(); return; }
    if (wrapHome || H.classList.contains('vh-narrow')) narrowRelease();
    if (tilesOn()) {
      cls(H, 'vh-dock', true);
      if (!tilesWas) { tilesWas = true; menuOpen(false); }
      unpark();
      syncButtons(null, null); last = null; sig = '';
      try { window.vhTiles.layout(); } catch (e) { try { console.warn('tiles', e); } catch (_) {} }
      return;
    }
    if (tilesWas) {
      tilesWas = false;
      try { window.vhTiles.release(); } catch (_) {}
      keys().forEach(function (k) { clearPan(pan(k)); }); clearWrap();
    }
    if (!active()) {
      if (H.classList.contains('vh-dock')) { H.classList.remove('vh-dock'); keys().forEach(function (k) { clearPan(pan(k)); }); clearWrap(); }
      unpark();
      syncButtons(null, null); last = null; sig = ''; return;
    }
    cls(H, 'vh-dock', true);
    stats.layouts++;
    var t0 = performance.now();
    var tr = $('vh-transcript'), h0 = tr ? tr.clientHeight : 0;
    var atEnd = !!tr && (tr._vhPin === true || tr.scrollHeight - tr.scrollTop - tr.clientHeight < 24);
    var G = geom(), C = assign(G, st), Z = C.Z, occ = C.A.occ, eff = C.A.eff;
    // Neu geöffnetes Panel ohne Platz in seiner gemerkten Zone: die tatsächliche Zone wird
    // gemerkt (Nutzeraktion), damit Anzeige und vh-dock-v1 nie auseinanderlaufen
    var dirty = false;
    G.open.forEach(function (k) { if ((freshOpen[k] || repair) && eff[k] && eff[k] !== st[k]) { st[k] = eff[k]; dirty = true; } delete freshOpen[k]; });
    // Abgleich über mehrere Läufe: kehrt die Mitschrift in die Mitte zurück, stimmt die Mitte-Lage
    // erst im nächsten Bild (schedule2); bis dahin bleibt der Abgleich aktiv
    if (repair && G.wd) {
      if (C.wz && C.wz !== st.wrap) st.wrap = C.wz;
      ['wrap'].concat(G.open).forEach(function (k) { if (!st.t[k]) st.t[k] = Date.now() - 1000 + rank(st, k)[2]; });
      repair = repair === true ? 2 : repair - 1; if (repair <= 0) repair = false; dirty = true;
    }
    if (dirty && !resetting) save();
    // Nur anwenden, wenn sich Eingaben oder Ergebnis geändert haben (kein Dauer-Reflow, kein Flackern)
    var nat = occ.tr.concat(occ.br, occ.l, occ.b).map(function (k) { return k + ':' + Math.round(natOf(k) / 4); }).join(',');
    var mk = keys().filter(isMax)[0] || null, mr = mk ? maxRect(Z, occ, !C.wz || C.wz === 'mid' ? G.wm : null) : null;
    var parts = [eff, C.wz, [Z.col, Z.l, Z.b].map(function (r) { return [r.l, r.t, r.w, r.h].map(Math.round); }), nat, innerWidth, innerHeight, wrapMin(), mk, mr];
    var sg = JSON.stringify(parts);
    if (sg !== sig) {
      try { var old = sig ? JSON.parse(sig) : []; stats.why = parts.map(function (x, i) { return JSON.stringify(x) !== JSON.stringify(old[i]) ? i : -1; }).filter(function (i) { return i >= 0; }).join(','); stats.whyNat = nat; } catch (_) {}
      sig = sg; stats.applied++;
      keys().forEach(function (k) {
        var p = pan(k), parked = G.open.indexOf(k) >= 0 && !eff[k];
        if (!eff[k]) clearPan(p);
        p.classList.toggle('vh-dock-parked', parked);
      });
      if (!C.wz || C.wz === 'mid') {
        if (WRAP.classList.contains('vh-dock-on')) { clearWrap(); sig = ''; schedule2(); }
      }
      var col = Z.col, both = occ.tr.length && occ.br.length;
      if (both) {
        var need = function (a) { return a.reduce(function (s, x) { return s + minH(x); }, 0) + Math.max(0, a.length - 1) * SGAP; };
        // Höhe nach Inhalt teilen: wer weniger braucht als die Hälfte, bekommt nur das
        var natS = function (a) { return a.reduce(function (s, x) { return s + natOf(x); }, 0) + Math.max(0, a.length - 1) * SGAP; };
        var avail = col.h - GAP, half = Math.round(avail / 2), nt = natS(occ.tr), nb = natS(occ.br);
        var th = nb < half ? avail - nb : nt < half ? nt : half;
        th = Math.max(need(occ.tr), Math.min(th, avail - need(occ.br)));
        stackV(occ.tr, { l: col.l, t: col.t, w: col.w, h: th }, false);
        stackV(occ.br, { l: col.l, t: col.t + th + GAP, w: col.w, h: col.h - th - GAP }, true);
      } else {
        stackV(occ.tr, col, false);
        stackV(occ.br, col, true);
      }
      stackV(occ.l, Z.l, false);
      stackH(occ.b, Z.b);
      if (mk && mr) {
        var ms = pan(mk).style;
        ms.setProperty('left', mr.l + 'px'); ms.setProperty('top', mr.t + 'px'); ms.setProperty('width', mr.w + 'px');
        ms.setProperty('right', 'auto'); ms.setProperty('bottom', Math.round(innerHeight - mr.t - mr.h) + 'px'); ms.setProperty('max-height', 'none');
      }
    }
    last = { Z: Z, A: C.A, wz: C.wz, open: G.open, G: G };
    syncButtons(last, G);
    if (tr && atEnd && tr.clientHeight !== h0) {
      if (window.vhTrScrollEnd) { try { window.vhTrScrollEnd(tr); } catch (_) {} } else tr.scrollTop = tr.scrollHeight;
    }
    stats.maxMs = Math.max(stats.maxMs || 0, Math.round((performance.now() - t0) * 10) / 10);
  }
  var sched = 0;
  function schedule() { if (!sched) sched = requestAnimationFrame(layout); }
  // nach der Rückkehr in die Mitte: im nächsten Bild mit der echten Mitte-Lage neu rechnen
  function schedule2() { requestAnimationFrame(function () { schedule(); }); }

  // ── Bedienelemente ─────────────────────────────────────────────────────────
  var ICON = {
    tr: '<rect x="10" y="1.6" width="4.4" height="4.6" rx=".8" fill="currentColor"/>',
    l: '<rect x="1.6" y="1.6" width="4.2" height="8.8" rx=".8" fill="currentColor"/>',
    br: '<rect x="10" y="5.8" width="4.4" height="4.6" rx=".8" fill="currentColor"/>',
    b: '<rect x="4.2" y="7" width="7.6" height="3.4" rx=".8" fill="currentColor"/>',
    mid: '<rect x="3.6" y="7.4" width="8.8" height="3" rx=".8" fill="currentColor"/>'
  };
  var zsvg = function (z) {
    return '<svg viewBox="0 0 16 12" aria-hidden="true" focusable="false"><rect x=".6" y=".6" width="14.8" height="10.8" rx="1.6" fill="none" stroke="currentColor" stroke-width="1"/>' + ICON[z] + '</svg>';
  };
  var GRIP = '<svg viewBox="0 0 10 14" aria-hidden="true" focusable="false"><g fill="currentColor"><circle cx="3" cy="3" r="1.1"/><circle cx="7" cy="3" r="1.1"/><circle cx="3" cy="7" r="1.1"/><circle cx="7" cy="7" r="1.1"/><circle cx="3" cy="11" r="1.1"/><circle cx="7" cy="11" r="1.1"/></g></svg>';
  function mkZoneBtn(k, z) {
    var b = document.createElement('button');
    b.type = 'button'; b.className = 'vh-dock-b'; b.dataset.z = z; b.dataset.k = k; b.innerHTML = zsvg(z);
    b.addEventListener('click', function (e) { e.stopPropagation(); place(k, z); if (k === 'wrap') menuOpen(false); });
    return b;
  }
  var RESET = '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M3.5 8a4.5 4.5 0 1 0 1.4-3.3" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/><path d="M4.6 2.2v2.7h2.7" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  function mkReset() {
    var b = document.createElement('button');
    b.type = 'button'; b.className = 'vh-dock-b vh-dock-reset'; b.innerHTML = RESET;
    b.addEventListener('click', function (e) { e.stopPropagation(); resetAll(); menuOpen(false); });
    return b;
  }
  function decorate(k) {
    var p = pan(k); if (!p || p._vhDock) return;
    var hd = p.querySelector('.vh-opp-hd'); if (!hd) return;
    p._vhDock = true; p.dataset.dock = k;
    var g = document.createElement('span'); g.className = 'vh-dock-grip'; g.innerHTML = GRIP; g.setAttribute('aria-hidden', 'true');
    hd.insertBefore(g, hd.firstChild);
    var m = document.createElement('div'); m.className = 'vh-dock-menu'; m.setAttribute('role', 'group');
    ZP.forEach(function (z) { m.appendChild(mkZoneBtn(k, z)); });
    var x = hd.querySelector('.vh-opp-mode') || hd.querySelector('.vh-opp-x');   // Zonen vor Größe und Schließen
    hd.insertBefore(m, x);
    hd.addEventListener('pointerdown', function (e) { startDrag(e, k, hd); });
  }
  // Mitschrift: Griff-Knopf links in der Chip-Zeile (Gegenstück zum Mitschrift-Knopf rechts),
  // Klick öffnet ein kleines Zonen-Menü, Ziehen dockt direkt.
  var WB = document.createElement('button'), WM = document.createElement('div');
  WB.type = 'button'; WB.id = 'vh-dock-wbtn'; WB.innerHTML = GRIP;
  WB.setAttribute('aria-haspopup', 'true'); WB.setAttribute('aria-expanded', 'false'); WB.setAttribute('aria-controls', 'vh-dock-wmenu');
  WM.id = 'vh-dock-wmenu'; WM.className = 'vh-dock-menu'; WM.setAttribute('role', 'group'); WM.hidden = true;
  ZW.forEach(function (z) { WM.appendChild(mkZoneBtn('wrap', z)); });
  WM.appendChild(mkReset());
  WRAP.appendChild(WB); B.appendChild(WM);
  function menuOpen(on) {
    WM.hidden = !on; WB.setAttribute('aria-expanded', String(!!on));
    if (on) {
      var r = WB.getBoundingClientRect(), mh = 34, mw = 5 * 30 + 12;
      var top = r.top - mh - 6 < 8 ? r.bottom + 6 : r.top - mh - 6;
      WM.style.left = Math.round(Math.min(innerWidth - mw - 8, Math.max(8, r.left))) + 'px'; WM.style.top = Math.round(top) + 'px';
      var cur = WM.querySelector('.vh-dock-b[aria-pressed="true"]') || WM.querySelector('.vh-dock-b:not(:disabled)');
      if (cur) cur.focus({ preventScroll: true });
    }
  }
  // _vhMoved unterdrückt nur den Klick direkt nach einem echten Ziehen; jedes neue Drücken
  // setzt es zurück (vorher blieb es nach einem Ziehen ohne Klick hängen und schluckte den
  // nächsten Klick: "Mitschrift lässt sich nicht andocken")
  WB.addEventListener('click', function (e) { e.stopPropagation(); if (WB._vhMoved) { WB._vhMoved = false; return; } menuOpen(WM.hidden); });
  WB.addEventListener('pointerdown', function (e) { WB._vhMoved = false; startDrag(e, 'wrap', WB); });
  document.addEventListener('pointerdown', function (e) { if (!WM.hidden && !WM.contains(e.target) && e.target !== WB && !WB.contains(e.target)) menuOpen(false); }, true);
  WM.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') { e.stopPropagation(); menuOpen(false); WB.focus({ preventScroll: true }); return; }
    if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
    var all = [].slice.call(WM.querySelectorAll('.vh-dock-b:not(:disabled)')), i = all.indexOf(document.activeElement);
    var n = all[(i + (e.key === 'ArrowRight' ? 1 : all.length - 1)) % all.length]; if (n) { n.focus(); e.preventDefault(); }
  });

  function label() {
    document.querySelectorAll('.vh-dock-b').forEach(function (b) {
      var s = T('dock.to', { z: T(ZK[b.dataset.z]) }); b.title = s; b.setAttribute('aria-label', s);
    });
    document.querySelectorAll('.vh-opp .vh-dock-menu, .vh-opp-pan .vh-dock-menu').forEach(function (m) { m.setAttribute('aria-label', T('dock.grp')); });
    WM.setAttribute('aria-label', T('dock.wrap'));
    WB.title = T('dock.wrap'); WB.setAttribute('aria-label', T('dock.wrap'));
    var pk = $('vh-dock-parked'); if (pk) pk.textContent = T('dock.parked');
    document.querySelectorAll('.vh-dock-reset').forEach(function (b) { b.title = T('dock.reset'); b.setAttribute('aria-label', T('dock.reset')); });
  }
  var PK = document.createElement('span'); PK.id = 'vh-dock-parked'; PK.className = 'vh-opp-sr'; PK.hidden = true; B.appendChild(PK);
  // Knopf aus, wenn die Zone geometrisch nicht passt oder dort kein Platz ist (Annahme würde
  // ein anderes Element verdrängen); Grund im title bzw. aria-label
  function syncButtons(C, G) {
    var eff = C ? C.A.eff : {};
    document.querySelectorAll('.vh-dock-b[data-z]').forEach(function (b) {
      var k = b.dataset.k, z = b.dataset.z;
      var cur = k === 'wrap' ? (C && C.wz ? C.wz : 'mid') : (eff[k] || st[k]);
      b.setAttribute('aria-pressed', String(cur === z));
      var ok = true;
      if (C && G && cur !== z && (k === 'wrap' ? G.wd : G.open.indexOf(k) >= 0)) ok = accept(G, C, k, z);
      b.disabled = !ok;
      var s = T(ok ? 'dock.to' : 'dock.fullTo', { z: T(ZK[z]) });
      if (b.title !== s) { b.title = s; b.setAttribute('aria-label', s); }
    });
    WB.hidden = !(C && C.wz);
    if (WB.hidden && !WM.hidden) menuOpen(false);
    keys().forEach(function (k) {
      var b = btnOf(k); if (!b) return;
      var parked = !!(C && C.open.indexOf(k) >= 0 && !eff[k]);
      b.classList.toggle('vh-dock-parked', parked);
      if (parked) b.setAttribute('aria-describedby', 'vh-dock-parked'); else if (b.getAttribute('aria-describedby') === 'vh-dock-parked') b.removeAttribute('aria-describedby');
    });
  }
  // Andocken: angenommen nur, wenn es niemanden verdrängt; sonst abgelehnt mit Rückmeldung,
  // Zustand bleibt unverändert (vh-dock-v1 == Anzeige)
  var MSG = document.createElement('div'); MSG.id = 'vh-dock-msg'; MSG.setAttribute('role', 'status'); MSG.setAttribute('aria-live', 'polite'); MSG.hidden = true; B.appendChild(MSG);
  var msgT = 0;
  function say(text) {
    MSG.textContent = text; MSG.hidden = false; clearTimeout(msgT);
    msgT = setTimeout(function () { MSG.hidden = true; }, 2600);
  }
  function place(k, z) {
    var allowed = k === 'wrap' ? ZW : ZP; if (allowed.indexOf(z) < 0 || !active()) return false;
    sig = ''; layout();
    var C = last, G = C && C.G, cur = k === 'wrap' ? (C && C.wz) : (C && C.A.eff[k]);
    if (C && G && cur !== z && !accept(G, C, k, z)) {
      stats.rejects++; lastRej = { k: k, z: z, n: stats.rejects };
      say(T('dock.rejected', { z: T(ZK[z]) }));
      return false;
    }
    st[k] = z; st.t[k] = Date.now();
    save(); sig = ''; layout();
    return true;
  }
  function resetAll() {
    try { localStorage.removeItem(KEY); } catch (_) {}
    // Standardzonen; was dort im aktuellen Fenster keinen Platz hat, bekommt die angezeigte
    // Ausweichzone als gemerkte Zone (gespeichert == angezeigt). vh-dock-v1 bleibt gelöscht,
    // bis der Nutzer wieder andockt.
    st = dflt(); sig = ''; repair = 3; resetting = true; layout();
    setTimeout(function () { resetting = false; try { localStorage.removeItem(KEY); } catch (_) {} }, 400);
    try { localStorage.removeItem(KEY); } catch (_) {}
    say(T('dock.resetDone'));
  }

  // ── Ziehen ─────────────────────────────────────────────────────────────────
  var OV = document.createElement('div'); OV.id = 'vh-dock-ov'; OV.setAttribute('aria-hidden', 'true'); B.appendChild(OV);
  // Ziele beim Ziehen: jede geometrisch passende Zone; "full", wenn Annahme verdrängen würde
  function targets(k) {
    var out = [], C = last, G = C && C.G;
    if (!G) return out;
    var cur = k === 'wrap' ? C.wz : C.A.eff[k];
    var add = function (z, r) { out.push({ z: z, l: r.l, t: r.t, w: r.w, h: r.h, full: z !== cur && !accept(G, C, k, z), cur: z === cur }); };
    var halves = function (z, r) {
      var half = Math.round((r.h - GAP) / 2);
      if (z === 'tr') add(z, { l: r.l, t: r.t, w: r.w, h: half });
      else add(z, { l: r.l, t: r.t + half + GAP, w: r.w, h: r.h - half - GAP });
    };
    if (k === 'wrap') {
      if (!G.wd) return out;
      var f = midFoot(); add('mid', f);
      ['l', 'tr', 'br'].forEach(function (z) {
        if (!zoneOk(G.Zs, z, 'wrap')) return;
        if (z === 'l') add(z, G.Zs.l); else halves(z, G.Zs.col);
      });
      return out;
    }
    var Z = C.Z;
    ZP.forEach(function (z) {
      if (!zoneOk(Z, z, k)) return;
      if (z === 'tr' || z === 'br') halves(z, Z.col); else add(z, z === 'l' ? Z.l : Z.b);
    });
    return out;
  }
  function nearest(tg, x, y) {
    var best = null, bd = 1e9;
    tg.forEach(function (r) {
      var dx = Math.max(r.l - x, 0, x - (r.l + r.w)), dy = Math.max(r.t - y, 0, y - (r.t + r.h)), d = Math.hypot(dx, dy);
      if (d < bd) { bd = d; best = r.z; }
    });
    return best;
  }
  function drawTargets(tg, hot) {
    OV.textContent = '';
    tg.forEach(function (r) {
      var d = document.createElement('div'); d.className = 'vh-dock-tgt' + (r.z === hot ? ' hot' : '') + (r.full ? ' full' : ''); d.dataset.z = r.z;
      d.style.left = Math.round(r.l) + 'px'; d.style.top = Math.round(r.t) + 'px'; d.style.width = Math.round(r.w) + 'px'; d.style.height = Math.round(r.h) + 'px';
      var s = document.createElement('span'); s.textContent = T(ZK[r.z]) + (r.full ? ' · ' + T('dock.full') : ''); d.appendChild(s); OV.appendChild(d);
    });
  }
  var pend = null;
  function startDrag(e, k, handle) {
    if (!active() || e.button !== 0 || tilesOn()) return;
    if (k !== 'wrap' && e.target.closest && e.target.closest('button')) return;
    if (k !== 'wrap' && isMax(k)) return;   // großes Panel liegt fest in der Mitte
    if (k === 'wrap' && !wrapDockable()) return;
    pend = { k: k, x: e.clientX, y: e.clientY, id: e.pointerId, handle: handle };
  }
  function beginDrag(e) {
    var k = pend.k, el = k === 'wrap' ? WRAP : pan(k), b = el.getBoundingClientRect();
    menuOpen(false);
    dragging = { k: k, el: el, dx: pend.x - b.left, dy: pend.y - b.top, w: b.width, h: b.height, tg: targets(k), handle: pend.handle, id: pend.id };
    try { pend.handle.setPointerCapture(pend.id); } catch (_) {}
    pend = null;
    var s = el.style;
    if (k === 'wrap') { s.setProperty('transform', 'none'); s.setProperty('bottom', 'auto'); s.setProperty('right', 'auto'); s.setProperty('height', Math.round(b.height) + 'px'); s.setProperty('max-height', 'none'); }
    else { s.setProperty('bottom', 'auto'); s.setProperty('right', 'auto'); s.setProperty('max-height', Math.round(b.height) + 'px'); }
    s.setProperty('width', Math.round(b.width) + 'px');
    el.classList.add('vh-dock-ghost'); H.classList.add('vh-dock-drag');
    clearSel();
    moveDrag(e);
  }
  function moveDrag(e) {
    var d = dragging, s = d.el.style;
    s.setProperty('left', Math.round(e.clientX - d.dx) + 'px'); s.setProperty('top', Math.round(e.clientY - d.dy) + 'px');
    var hot = nearest(d.tg, e.clientX, e.clientY);
    if (hot !== d.hot) { d.hot = hot; drawTargets(d.tg, hot); }
  }
  function clearSel() { try { var sel = window.getSelection(); if (sel && sel.rangeCount) sel.removeAllRanges(); } catch (_) {} }
  function endDrag(e, cancel) {
    var d = dragging; if (!d) return; dragging = null;
    H.classList.remove('vh-dock-drag'); OV.textContent = ''; d.el.classList.remove('vh-dock-ghost');
    try { d.handle.releasePointerCapture(d.id); } catch (_) {}
    clearSel();
    if (d.k === 'wrap') { WB._vhMoved = true; if (!WRAP.classList.contains('vh-dock-on')) clearWrap(); }
    var z = cancel ? null : nearest(d.tg, e.clientX, e.clientY);
    sig = '';
    if (z && z !== (d.k === 'wrap' ? (last && last.wz) : (last && last.A.eff[d.k]))) place(d.k, z); else layout();
  }
  document.addEventListener('pointermove', function (e) {
    if (pend && e.pointerId === pend.id && Math.hypot(e.clientX - pend.x, e.clientY - pend.y) > 4) beginDrag(e);
    else if (dragging) moveDrag(e);
  });
  document.addEventListener('pointerup', function (e) { pend = null; if (dragging) endDrag(e, false); });
  document.addEventListener('pointercancel', function (e) { pend = null; if (dragging) endDrag(e, true); });
  // Verlorener Zeiger (Fenster verlassen, Alt-Tab, Systemgeste): Ziehen sauber abbrechen, nie hängen lassen
  document.addEventListener('lostpointercapture', function (e) { if (dragging && e.pointerId === dragging.id) endDrag(e, true); }, true);
  addEventListener('blur', function () { pend = null; if (dragging) endDrag({ clientX: 0, clientY: 0 }, true); });
  // Kein natives Ziehen (markierter Text, Bilder) aus Kopf und Griff: das erzeugte ein halb
  // durchsichtiges Zieh-Bild des Panels ("Statusboard doppelt") und brach unser Ziehen ab
  document.addEventListener('dragstart', function (e) {
    if (active() && e.target && e.target.closest && e.target.closest('.vh-opp-pan, #vh-transcript-wrap') && (dragging || pend || H.classList.contains('vh-dock'))) {
      if (e.target.closest('.vh-opp-hd, #vh-dock-wbtn') || dragging || pend) e.preventDefault();
    }
  }, true);
  addEventListener('keydown', function (e) { if (e.key === 'Escape' && dragging) { e.stopImmediatePropagation(); endDrag(e, true); } }, true);

  // ── Beobachter ─────────────────────────────────────────────────────────────
  keys().forEach(decorate);
  label();
  var vis = {};
  function watchPanels() {
    keys().forEach(function (k) {
      decorate(k);
      var p = pan(k); if (p._vhObs) return; p._vhObs = true; vis[k] = !p.hidden;
      new MutationObserver(function () {
        var now = !p.hidden;
        if (now && !vis[k]) { seq[k] = ++seqN; freshOpen[k] = true; }
        vis[k] = now; schedule();
      }).observe(p, { attributes: true, attributeFilter: ['hidden'] });
      new MutationObserver(schedule).observe(p, { childList: true, subtree: true, characterData: true });
    });
    label();
  }
  watchPanels();
  // Entscheidungen (#270) kann später ins DOM kommen
  new MutationObserver(function () { if (keys().some(function (k) { return !pan(k)._vhObs; })) watchPanels(); }).observe(OPP, { childList: true });
  new MutationObserver(schedule).observe(B, { attributes: true, attributeFilter: ['class'] });
  new MutationObserver(schedule).observe(H, { attributes: true, attributeFilter: ['class'] });
  if (PRES) new MutationObserver(schedule).observe(PRES, { attributes: true, attributeFilter: ['class'] });
  ['btn-vh-board', 'btn-vh-log', 'btn-vh-dec', 'btn-vh-kanban', 'btn-vh-tr', 'btn-vh-ring', 'btn-vh-layout', 'vh-cards-pv'].forEach(function (id) {
    var el = $(id); if (el) new MutationObserver(schedule).observe(el, { attributes: true, attributeFilter: ['hidden'] });
  });
  // Chip "Nicht zu Wort gekommen": kommt, geht oder wandert (style.top) -> Fenster rücken darunter
  var un = $('vh-unsaid'); if (un) new MutationObserver(schedule).observe(un, { attributes: true, attributeFilter: ['hidden', 'style'] });
  addEventListener('resize', schedule);
  addEventListener('vh:cards-preview', schedule);
  document.addEventListener('vh:lang', function () { label(); schedule(); });
  if (window.ResizeObserver) {
    var ro = new ResizeObserver(function () { if (!WRAP.classList.contains('vh-dock-on')) schedule(); });
    ro.observe(WRAP);
    ['vh-bottom-bar', 'tagline'].forEach(function (id) { var el = $(id); if (el) ro.observe(el); });
    // Inhalt der Mitschrift (Chip-Zeile, einklappbarer Regler #vh-takt): Mindesthöhe neu messen,
    // auch wenn die gedockte Mitschrift selbst die Größe behält
    var ri = new ResizeObserver(function () { if (WRAP.classList.contains('vh-dock-on')) schedule(); });
    ['vh-presence', 'vh-takt'].forEach(function (id) { var el = $(id); if (el) ri.observe(el); });
  }
  // Ring ändert die Größe (Style, Zoom, Wischen; #246) oder die Gate-Pill wandert: Zonen nachziehen, gedrosselt
  var ringSig = '';
  setInterval(function () {
    if (!active() || dragging) return;
    // Hysterese 4 px: kleine Bewegungen der Ring-Box lösen keine Neuberechnung aus (kein Flackern)
    var o = obstacles(), sg = [o.ring, o.gate[0]].map(function (r) { return r ? [r.l, r.t, r.r, r.b].map(function (v) { return Math.round(v / 4); }).join(',') : '-'; }).join('|');
    if (sg !== ringSig) { ringSig = sg; schedule(); }
  }, 500);
  schedule();

  // Für Tests und Diagnose
  window.vhDock = {
    state: function () { var o = Object.assign({}, st); delete o.t; return o; },
    narrow: function () { return H.classList.contains('vh-narrow'); },
    layout: function () { layout(); return window.vhDock.info(); },
    info: function () {
      if (!last && tilesOn()) return { tiles: true, zones: {}, eff: {}, wrapZone: null, max: keys().filter(isMax)[0] || null };
      if (!last) return null;
      var r = function (x) { return [Math.round(x.l), Math.round(x.t), Math.round(x.l + x.w), Math.round(x.t + x.h)]; };
      var Z = last.Z, o = {};
      ['tr', 'br', 'l', 'b'].forEach(function (z) { o[z] = { ok: zoneOk(Z, z, 'board'), box: r(z === 'l' ? Z.l : z === 'b' ? Z.b : Z.col) }; });
      return { zones: o, wrapZone: last.wz || 'mid', eff: Object.assign({}, last.A.eff), wrapMinH: wrapMinH, top: Z.top,
        max: keys().filter(isMax)[0] || null };
    },
    targets: targets, place: place, reset: resetAll,
    // Für das Fenster-Raster (tiles.js): dieselben Hindernisse und Helfer, kein zweiter Satz
    _x: { obstacles: obstacles, pan: pan, keys: keys, active: active, inCall: inCall, wrapNatMin: wrapNatMin,
      shown: shown, rect: rect, schedule: schedule, M: M, GAP: GAP, SGAP: SGAP, T: T,
      reset: function () { st = dflt(); repair = 3; sig = ''; try { localStorage.removeItem(KEY); } catch (_) {} } },
    stats: function () { return Object.assign({}, stats); },
    lastReject: function () { return lastRej; }
  };
})();
