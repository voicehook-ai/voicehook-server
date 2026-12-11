/* Fenster-Raster (Produktentscheidung 19.10.2026, Layout A + B): Aktivität, Entscheidungen, Statusboard und
   Mitschrift liegen am Desktop (ab 768 px, im Call) in den Slots eines Layouts.
     A  Knopf "Layout" oben rechts: Vorlagen Halb/Halb, Viertel 2x2, Drittel, Groß Mitte, Leiste Seite
        und die Zuordnung Fenster -> Slot (je Vorlage gemerkt).
     B  Kachel-Knopf in jedem Fensterkopf (wie das macOS-Popover am grünen Knopf): Hälfte, Drittel,
        Viertel, Groß Mitte, Leiste, Unten; Größe Minimiert/Mittel/Groß; Tauschen mit. Eine Wahl aus
        einer anderen Vorlage stellt die Vorlage um und ändert ihre Zuordnung.
   Standard: Groß Mitte mit Aktivität links, Entscheidungen in der Mitte, Status rechts, Mitschrift
   unten minimiert. Größe = Panel-Größen aus #467 (vhPanSet / vhTranscriptSet), "Groß" liegt in der
   freien Mitte zwischen belegten schmalen Seiten. Der Ring bleibt groß hinter den Fenstern (dunkles Glas),
   verdeckt rendert er sparsam wie Eco. Gemerkt je Besucher in localStorage vh-tiles-v1.
   Unter 768 px im Call: eine Spalte (dock.js, html.vh-narrow), Reihenfolge aus dieser Anordnung (order); Handy: Sheet.
   Geometrie und Hindernisse kommen aus dock.js (window.vhDock._x); dock.js ruft layout(). */
(function () {
  'use strict';
  var H = document.documentElement, B = document.body;
  var $ = function (id) { return document.getElementById(id); };
  var D = window.vhDock && window.vhDock._x, WRAP = $('vh-transcript-wrap');
  if (!D || !WRAP) return;

  var KEY = 'vh-tiles-v1', MINW = 768;
  var WIN = ['log', 'dec', 'board', 'wrap', 'kanban'];   // kanban: Konto-Kanban (kanban.js), Standard groß
  var PRE = ['halves', 'quarters', 'thirds', 'bigmid', 'bar'];
  var SLOTS = { halves: ['l', 'r', 'b'], quarters: ['tl', 'tr', 'bl', 'br', 'b'], thirds: ['l', 'm', 'r', 'b'],
    bigmid: ['l', 'm', 'r', 'b'], bar: ['main', 'side', 'b'] };
  var DEFA = {
    halves: { log: 'l', dec: 'r', board: 'b', wrap: 'b', kanban: 'b' },
    quarters: { log: 'tl', dec: 'tr', board: 'bl', wrap: 'br', kanban: 'b' },
    thirds: { log: 'l', dec: 'm', board: 'r', wrap: 'b', kanban: 'b' },
    bigmid: { log: 'l', dec: 'm', board: 'r', wrap: 'b', kanban: 'b' },
    bar: { dec: 'main', log: 'side', board: 'side', wrap: 'b', kanban: 'b' }
  };
  // Optionen im Kachel-Menü (B): Zeile, Vorlage, Slot, Seite der Leiste
  var OPTS = [
    { row: 'half', id: 'half-l', p: 'halves', s: 'l' }, { row: 'half', id: 'half-r', p: 'halves', s: 'r' },
    { row: 'third', id: 'third-l', p: 'thirds', s: 'l' }, { row: 'third', id: 'third-m', p: 'thirds', s: 'm' }, { row: 'third', id: 'third-r', p: 'thirds', s: 'r' },
    { row: 'quarter', id: 'q-tl', p: 'quarters', s: 'tl' }, { row: 'quarter', id: 'q-tr', p: 'quarters', s: 'tr' },
    { row: 'quarter', id: 'q-bl', p: 'quarters', s: 'bl' }, { row: 'quarter', id: 'q-br', p: 'quarters', s: 'br' },
    { row: 'big', id: 'big-m', p: 'bigmid', s: 'm' },
    { row: 'bar', id: 'bar-l', p: 'bar', s: 'side', side: 'l' }, { row: 'bar', id: 'bar-r', p: 'bar', s: 'side', side: 'r' },
    { row: 'bottom', id: 'bottom', p: null, s: 'b' }
  ];

  try {
    var I = window.VH_I18N;
    if (I && I.de && I.en) {
      Object.assign(I.de, {
        'tl.btn': 'Layout', 'tl.pick': 'Layout wählen', 'tl.map': 'Fenster → Slot', 'tl.reset': 'Ansicht zurücksetzen',
        'tl.p.halves': 'Halb / Halb', 'tl.p.quarters': 'Viertel 2×2', 'tl.p.thirds': 'Drittel', 'tl.p.bigmid': 'Groß Mitte', 'tl.p.bar': 'Leiste Seite',
        'tl.w.log': 'Aktivität', 'tl.w.dec': 'Entscheidungen', 'tl.w.board': 'Statusboard', 'tl.w.wrap': 'Transkript', 'tl.w.kanban': 'Kanban',
        'tl.s.l': 'Links', 'tl.s.m': 'Mitte', 'tl.s.r': 'Rechts', 'tl.s.b': 'Unten', 'tl.s.tl': 'O. l.', 'tl.s.tr': 'O. r.',
        'tl.s.bl': 'U. l.', 'tl.s.br': 'U. r.', 'tl.s.main': 'Haupt', 'tl.s.side': 'Leiste',
        'tl.c.halves.l': 'Linke Hälfte', 'tl.c.halves.r': 'Rechte Hälfte', 'tl.c.thirds.l': 'Links · Drittel',
        'tl.c.thirds.m': 'Mitte · Drittel', 'tl.c.thirds.r': 'Rechts · Drittel', 'tl.c.quarters.tl': 'Oben links',
        'tl.c.quarters.tr': 'Oben rechts', 'tl.c.quarters.bl': 'Unten links', 'tl.c.quarters.br': 'Unten rechts',
        'tl.c.bigmid.l': 'Links · schmal', 'tl.c.bigmid.m': 'Mitte · groß', 'tl.c.bigmid.r': 'Rechts · schmal',
        'tl.c.bar.main': 'Haupt', 'tl.c.bar.side': 'Leiste', 'tl.c.b': 'Unten', 'tl.c.min': 'minimiert', 'tl.c.max': 'groß',
        'tl.menu': '{w} anordnen', 'tl.menuBtn': '{w} anordnen', 'tl.wbtn': 'Transkript anordnen',
        'tl.r.half': 'Hälfte', 'tl.r.third': 'Drittel', 'tl.r.quarter': 'Viertel', 'tl.r.big': 'Groß', 'tl.r.bar': 'Leiste', 'tl.r.bottom': 'Unten',
        'tl.o.half-l': 'links', 'tl.o.half-r': 'rechts', 'tl.o.third-l': 'links', 'tl.o.third-m': 'Mitte', 'tl.o.third-r': 'rechts',
        'tl.o.q-tl': 'o. l.', 'tl.o.q-tr': 'o. r.', 'tl.o.q-bl': 'u. l.', 'tl.o.q-br': 'u. r.', 'tl.o.big-m': 'Mitte',
        'tl.o.bar-l': 'links', 'tl.o.bar-r': 'rechts', 'tl.o.bottom': 'unten',
        'tl.size': 'Größe', 'tl.z.min': 'Minimiert', 'tl.z.bottom': 'Mittel', 'tl.z.expanded': 'Groß', 'tl.swap': 'Tauschen mit',
        'tl.pv': 'Vorschau: {t}'
      });
      Object.assign(I.en, {
        'tl.btn': 'Layout', 'tl.pick': 'Choose layout', 'tl.map': 'Window → slot', 'tl.reset': 'Reset view',
        'tl.p.halves': 'Half / half', 'tl.p.quarters': 'Quarters 2×2', 'tl.p.thirds': 'Thirds', 'tl.p.bigmid': 'Big middle', 'tl.p.bar': 'Side bar',
        'tl.w.log': 'Activity', 'tl.w.dec': 'Decisions', 'tl.w.board': 'Status board', 'tl.w.wrap': 'Transcript', 'tl.w.kanban': 'Kanban',
        'tl.s.l': 'Left', 'tl.s.m': 'Middle', 'tl.s.r': 'Right', 'tl.s.b': 'Bottom', 'tl.s.tl': 'T. l.', 'tl.s.tr': 'T. r.',
        'tl.s.bl': 'B. l.', 'tl.s.br': 'B. r.', 'tl.s.main': 'Main', 'tl.s.side': 'Bar',
        'tl.c.halves.l': 'Left half', 'tl.c.halves.r': 'Right half', 'tl.c.thirds.l': 'Left · third',
        'tl.c.thirds.m': 'Middle · third', 'tl.c.thirds.r': 'Right · third', 'tl.c.quarters.tl': 'Top left',
        'tl.c.quarters.tr': 'Top right', 'tl.c.quarters.bl': 'Bottom left', 'tl.c.quarters.br': 'Bottom right',
        'tl.c.bigmid.l': 'Left · narrow', 'tl.c.bigmid.m': 'Middle · large', 'tl.c.bigmid.r': 'Right · narrow',
        'tl.c.bar.main': 'Main', 'tl.c.bar.side': 'Side bar', 'tl.c.b': 'Bottom', 'tl.c.min': 'minimized', 'tl.c.max': 'large',
        'tl.menu': 'Arrange {w}', 'tl.menuBtn': 'Arrange {w}', 'tl.wbtn': 'Arrange transcript',
        'tl.r.half': 'Half', 'tl.r.third': 'Third', 'tl.r.quarter': 'Quarter', 'tl.r.big': 'Large', 'tl.r.bar': 'Side bar', 'tl.r.bottom': 'Bottom',
        'tl.o.half-l': 'left', 'tl.o.half-r': 'right', 'tl.o.third-l': 'left', 'tl.o.third-m': 'middle', 'tl.o.third-r': 'right',
        'tl.o.q-tl': 't. l.', 'tl.o.q-tr': 't. r.', 'tl.o.q-bl': 'b. l.', 'tl.o.q-br': 'b. r.', 'tl.o.big-m': 'middle',
        'tl.o.bar-l': 'left', 'tl.o.bar-r': 'right', 'tl.o.bottom': 'bottom',
        'tl.size': 'Size', 'tl.z.min': 'Minimized', 'tl.z.bottom': 'Medium', 'tl.z.expanded': 'Large', 'tl.swap': 'Swap with',
        'tl.pv': 'Preview: {t}'
      });
    }
  } catch (_) {}
  var T = D.T;

  // ── Zustand ────────────────────────────────────────────────────────────────
  var dflt = function () { var a = {}; PRE.forEach(function (p) { a[p] = Object.assign({}, DEFA[p]); }); return { p: 'bigmid', side: 'r', a: a }; };
  // Gespeicherter Layout-Zustand kaputt (Produktentscheidung 23.10.: Klick auf Entscheidungen änderte nur die Größe eines anderen
  // Panels): dann NUR den kaputten Schlüssel auf Standard, ohne Inhalte zu loggen. Design, Theme, Stile, Login bleiben.
  // Raster: unbekannte Vorlage/Seite/Slot, zwei Panels im selben Slot (Unten und die Leiste stapeln gewollt). Die
  // Mitschrift im Slot eines Panels ist NICHT kaputt: allein dorthin gezogen (#634) liegt sie dort, öffnet das Panel,
  // weicht sie aus (plan). Vorher setzte genau das die ganze Ansicht auf Standard zurück.
  var LKEYS = ['vh-tiles-v1', 'vh-dock-v1', 'vh-opp-v1', 'vh-pan-mode-v1', 'vh-tr-mode-v1'];
  var mapBad = function (p, m) {
    var seen = {};
    return WIN.some(function (k) {
      var s = m[k]; if (s === undefined) return false;
      if (SLOTS[p].indexOf(s) < 0) return true;
      if (k === 'wrap' || s === 'b' || (p === 'bar' && s === 'side')) return false;
      if (seen[s]) return true;
      seen[s] = 1; return false;
    });
  };
  var tilesBad = function (o) {
    if (!o || typeof o !== 'object' || Array.isArray(o)) return true;
    if ('p' in o && PRE.indexOf(o.p) < 0) return true;
    if ('side' in o && o.side !== 'l' && o.side !== 'r') return true;
    if (!o.a) return false;
    if (typeof o.a !== 'object') return true;
    return Object.keys(o.a).some(function (p) { var m = o.a[p]; return PRE.indexOf(p) < 0 || !m || typeof m !== 'object' || mapBad(p, m); });
  };
  var MODES = ['min', 'bottom', 'expanded'];
  var objOf = function (raw, ok) { var o = JSON.parse(raw); return !o || typeof o !== 'object' || Array.isArray(o) || !Object.keys(o).every(function (k) { return ok(o[k], k); }); };
  var CHECK = {
    'vh-tiles-v1': function (raw) { return tilesBad(JSON.parse(raw)); },
    'vh-opp-v1': function (raw) { return objOf(raw, function (v) { return typeof v === 'boolean'; }); },
    'vh-pan-mode-v1': function (raw) { return objOf(raw, function (v) { return MODES.indexOf(v) >= 0; }); },
    'vh-tr-mode-v1': function (raw) { return MODES.indexOf(raw) < 0 && raw !== 'hidden'; }
  };
  function checkStored() {
    Object.keys(CHECK).forEach(function (k) {
      var bad = false, raw = null;
      try { raw = localStorage.getItem(k); } catch (_) { return; }
      if (raw === null) return;
      try { bad = CHECK[k](raw); } catch (_) { bad = true; }
      if (bad) { try { localStorage.removeItem(k); console.info('vh layout: ' + k + ' zurückgesetzt'); } catch (_) {} }
    });
  }
  checkStored();
  var st = dflt(), stored = false;
  try {
    var raw = localStorage.getItem(KEY);
    if (raw) {
      stored = true;
      var o = JSON.parse(raw) || {};
      if (PRE.indexOf(o.p) >= 0) st.p = o.p;
      if (o.side === 'l' || o.side === 'r') st.side = o.side;
      if (o.a && typeof o.a === 'object') PRE.forEach(function (p) {
        var m = o.a[p]; if (!m || typeof m !== 'object') return;
        WIN.forEach(function (k) { if (SLOTS[p].indexOf(m[k]) >= 0) st.a[p][k] = m[k]; });
      });
    }
  } catch (_) {}
  var save = function () { try { localStorage.setItem(KEY, JSON.stringify(st)); stored = true; } catch (_) {} };
  var clone = function (S) { var a = {}; PRE.forEach(function (p) { a[p] = Object.assign({}, S.a[p]); }); return { p: S.p, side: S.side, a: a }; };

  var on = function () { return !H.classList.contains('vh-phone') && innerWidth >= MINW && D.active() && D.inCall(); };
  var trState = function () { return B.classList.contains('vh-transcript-expanded') ? 'expanded' : B.classList.contains('vh-transcript-min') ? 'min' : 'bottom'; };
  var sizeOf = function (k) {
    if (k === 'wrap') return trState();
    try { return window.vhPanMode ? window.vhPanMode(k) : 'bottom'; } catch (_) { return 'bottom'; }
  };
  function setSize(k, m) {
    try { if (k === 'wrap') window.vhTranscriptSet(m); else if (window.vhPanSet) window.vhPanSet(k, m); } catch (_) {}
  }
  var maxK = function () { try { return window.vhPanMax ? window.vhPanMax() : null; } catch (_) { return null; } };
  var vis = function (k) {
    if (k === 'wrap') return D.inCall() && !B.classList.contains('vh-music-on') && getComputedStyle(WRAP).display !== 'none';
    var p = D.pan(k); return !!p && !p.hidden;
  };

  // ── Geometrie ──────────────────────────────────────────────────────────────
  function cols(S) {
    if (S.p === 'halves') return [{ s: ['l'], f: 1 }, { s: ['r'], f: 1 }];
    if (S.p === 'quarters') return [{ s: ['tl', 'bl'], f: 1 }, { s: ['tr', 'br'], f: 1 }];
    if (S.p === 'thirds') return [{ s: ['l'], f: 1 }, { s: ['m'], f: 1 }, { s: ['r'], f: 1 }];
    if (S.p === 'bigmid') return [{ s: ['l'], n: 1 }, { s: ['m'], f: 1 }, { s: ['r'], n: 1 }];
    var side = { s: ['side'], n: 1 }, main = { s: ['main'], f: 1 };
    return S.side === 'l' ? [side, main] : [main, side];
  }
  function panMinH(k) {
    var p = D.pan(k), hd = p && p.querySelector('.vh-opp-hd'); if (!hd) return 46;
    var cs = getComputedStyle(p);
    return Math.ceil(hd.offsetHeight + (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0) + (parseFloat(cs.borderTopWidth) || 0) * 2);
  }
  var wrapH = function () { return parseFloat(getComputedStyle(H).getPropertyValue('--vh-wrap-h')) || 160; };
  // Minimierte Mitschrift: höchste gemessene Höhe (Ticker-Zeile ein/aus) bleibt stehen, sonst springen die
  // Fenster darüber jedes Mal mit, wenn der letzte Satz ein- oder ausblendet; neu gemessen nur bei Resize
  // Gemessen wird nur im echten Minimiert-Zustand mit Raster-Lage (sonst stand hier nach "groß -> klein" die
  // Höhe der großen Mitschrift, und alle Boards darüber wurden "ganz niedrig", Produktentscheidung 19.10.); höchstens 96 px (Chips, ein Satz, eine kleine Pill-Zeile; Produktentscheidung 19.10.)
  var wrapMinMax = 0, wrapMinW = 0, wrapMinSt = '';
  // Breite minimierte Leiste (Chips, Satz, Pills): Höhe gerechnet statt gemessen (kein Rückkoppeln während der
  // Ein-/Ausblende-Animation): Rand + Chip-Zeile + Satz (nur solange gesprochen wird) + Pill-Zeile (nur mit Inhalt)
  function minBarH() {
    var pr = $('vh-presence'), tk = $('vh-takt'), tp = $('vh-transport'), vb = $('vh-voice-btn');
    // scrollHeight = Inhaltshöhe, auch wenn die Zeile gerade (Animation, alte Höhe) zusammengedrückt ist
    var vis = function (e) { return !!e && !e.hidden && getComputedStyle(e).display !== 'none'; };
    var pills = Math.max(vis(tk) ? tk.scrollHeight : 0, vis(tp) ? tp.scrollHeight : 0, vis(vb) ? vb.offsetHeight : 0);
    return 13 + (pr ? pr.scrollHeight : 22) + (WRAP.classList.contains('vh-tr-live') ? 21 : 0) + (pills ? pills + 3 : 0);
  }
  function minH(k) {
    if (k !== 'wrap') return panMinH(k);
    // Höhe nach Inhalt (Chips, Satz, Pills; normal <= 96 px): brechen viele Agenten in mehrere Chip-Zeilen um,
    // wächst die kleine Mitschrift mit, statt dass Agenten und Pill "+" unten herausragen (Produktentscheidung 22.10.)
    if (trState() === 'min' && !WRAP.classList.contains('vh-dock-on')) return Math.min(Math.round(innerHeight / 2), minBarH());
    var stNow = trState();
    if (wrapMinW !== innerWidth || wrapMinSt !== stNow) { wrapMinW = innerWidth; wrapMinSt = stNow; wrapMinMax = 0; }
    var ok = stNow === 'min' && WRAP.classList.contains('vh-tile-on') && !WRAP.classList.contains('vh-tile-max');
    // Schmal (Leiste, vh-dock-on) stehen die Chips untereinander: Höhe nach Inhalt statt 96 px, sonst ragen
    // Agenten und Pill "+" unten aus der kleinen Mitschrift (Produktentscheidung 22.10.); höchstens die halbe Fensterhöhe
    if (ok) wrapMinMax = Math.max(wrapMinMax, Math.min(Math.round(innerHeight / 2), D.wrapNatMin()));
    return Math.max(40, wrapMinMax || 56);
  }
  function rowItemH(k, sz) {
    // Klein nie höher als mittel (dev-3 22.10.: Größen-Semantik bleibt); was dann nicht passt, scrollt in der Chipzeile
    if (sz === 'min') return k === 'wrap' ? Math.min(minH(k), wrapH()) : minH(k);
    return k === 'wrap' ? wrapH() : Math.round(Math.min(320, innerHeight * 0.3));
  }
  // Rein: Rechtecke je Fenster für Zustand S und Größen sz (keine DOM-Änderung)
  // Burger-Menü unten rechts offen (Produktentscheidung 19.10.: "macht groß und schiebt alles klein"): Boden bleibt, wo er
  // bei geschlossenem Menü war (keine Größe ändert sich), die Fenster sind solange ausgeblendet
  var footFloor = 0, footW = 0, footH = 0;
  var footOpen = function () { var m = $('vh-foot-menu'); return !!(m && !m.hidden); };
  function plan(S, sz) {
    var o = D.obstacles(), M = D.M, GAP = D.GAP, SG = D.SGAP, W = innerWidth, Hh = innerHeight;
    var top = o.hb + GAP, floor = Hh - M;
    var fo = footOpen();
    [o.bar, fo ? null : o.foot, o.tag].forEach(function (x) { if (x) floor = Math.min(floor, x.t - GAP); });
    if (fo && footFloor && footW === W && footH === Hh) floor = footFloor;
    else if (!fo) { footFloor = floor; footW = W; footH = Hh; }
    var L = o.rail ? Math.round(o.rail.r + GAP) : M, R = W - M, CW = R - L;   // Ziel-Leiste links (goals.js): Raster beginnt rechts davon
    var a = Object.assign({}, S.a[S.p]), mx = null, out = {}, rows = [];
    // Die Mitschrift übernimmt nie den Slot eines offenen Panels (Produktentscheidung 23.10. live: "man kann nicht mehr zwei Sachen
    // gleichzeitig öffnen, das Transkript schiebt das andere Ding nur runter"): liegt ihr Slot (allein dorthin gezogen,
    // #634) auf dem Slot eines offenen Panels, weicht sie solange in den ersten freien Slot der Vorlage aus
    // (nebeneinander), sonst an ihren gewohnten Platz unten. Ihre Zuordnung bleibt gemerkt: wird der Slot wieder frei,
    // kehrt sie dorthin zurück. Unten und die Leiste stapeln gewollt.
    var taken = function (s) { return WIN.some(function (k) { return k !== 'wrap' && sz._vis[k] && a[k] === s; }); };
    var stackS = function (s) { return s === 'b' || (S.p === 'bar' && s === 'side'); };
    if (!stackS(a.wrap) && taken(a.wrap)) a.wrap = SLOTS[S.p].filter(function (s) { return !stackS(s) && !taken(s); })[0] || 'b';
    WIN.forEach(function (k) { if (k !== 'wrap' && sz[k] === 'expanded' && sz._vis[k]) mx = mx || k; });
    // Ohne offenes Panel bleibt die Mitschrift an ihrem gewohnten Platz (wächst mit dem Text, Ring groß), aber nur,
    // solange ihr Slot "Unten" ist. Liegt sie in einem anderen Slot (gezogen, Kachel-Menü oder Viertel 2x2 mit
    // "Unten rechts"), gilt das Raster auch allein, in jeder Vorlage (Produktentscheidung 22.10. live: "Sobald nur das
    // Transkript offen ist, klebt es unten fest", vorher änderte Ziehen nur die Zuordnung, nie die Lage)
    var panels = WIN.some(function (k) { return k !== 'wrap' && sz._vis[k]; }) || (a.wrap !== 'b' && sz.wrap !== 'expanded');
    // Mitschrift groß (Vollbild) mit Panels (Produktentscheidung 19.10. live: "hängen Elemente von anderem dazwischen"):
    // wie ein großes Panel in der freien Mitte, deckend über den Fenstern dort, nie durchsichtig dazwischen
    if (sz.wrap === 'expanded' && sz._vis.wrap && panels) mx = 'wrap';
    else if (sz.wrap === 'expanded') sz._vis.wrap = false;   // ohne Panels: Vollbild wie bisher (CSS)
    var here = function (k) { return sz._vis[k] && k !== mx && (panels || k !== 'wrap'); };
    // Streifen unten
    var bot = WIN.filter(function (k) { return here(k) && a[k] === 'b'; }), rowH = 0;
    bot.forEach(function (k) { rowH = Math.max(rowH, rowItemH(k, sz[k])); });
    if (bot.length) {
      var bw = (CW - (bot.length - 1) * SG) / bot.length;
      bot.forEach(function (k, i) { var h = rowItemH(k, sz[k]); out[k] = { l: L + i * (bw + SG), t: floor - h, w: bw, h: h, slot: 'b' }; });
    }
    var cb = bot.length ? floor - rowH - GAP : floor, ch = cb - top;
    // Spalten
    var C = cols(S), SW = Math.max(240, Math.min(360, Math.round(CW * 0.24)));
    var fs = 0, nw = 0; C.forEach(function (c) { if (c.n) nw += SW; else fs += c.f; });
    var unit = (CW - nw - (C.length - 1) * GAP) / (fs || 1), x = L;
    C.forEach(function (c) { c.x = x; c.w = c.n ? SW : unit * c.f; x += c.w + GAP; });
    C.forEach(function (c) {
      var items = [];
      c.s.forEach(function (s) { WIN.forEach(function (k) { if (here(k) && a[k] === s) items.push(k); }); });
      c.items = items;
      if (!items.length) return;
      var mins = items.filter(function (k) { return sz[k] === 'min'; }), rest = items.length - mins.length;
      var mh = minH;
      if (mins.indexOf('wrap') >= 0) {
        // Klein nie höher als mittel an derselben Stelle (dev-3 22.10.): mittel teilte sich die Spalte mit den anderen
        // nicht minimierten Fenstern; was darüber hinaus geht, scrollt in der Chipzeile (presFit)
        var oth = mins.reduce(function (s, k) { return k === 'wrap' ? s : s + minH(k); }, 0) + (items.length - 1) * SG;
        var hw = Math.min(minH('wrap'), Math.max(80, (ch - oth) / (rest + 1)));
        mh = function (k) { return k === 'wrap' ? hw : minH(k); };
      }
      var used = mins.reduce(function (s, k) { return s + mh(k); }, 0) + (items.length - 1) * SG;
      var share = rest ? Math.max(80, (ch - used) / rest) : 0, y = top;
      items.forEach(function (k) {
        var h = sz[k] === 'min' ? mh(k) : share;
        out[k] = { l: c.x, t: y, w: c.w, h: h, slot: a[k] }; y += h + SG;
      });
    });
    // Groß (Produktentscheidung 19.10.: "Wenn du Sachen maximierst, musst du die anderen Sachen ausblenden und umgekehrt"):
    // nur das große Fenster, alle anderen ausgeblendet (hidden), Hintergrund und Ring bleiben; ganze Fläche
    // zwischen Kopfzeile und Knopfleiste, höchstens 1100 breit und mittig
    var hidden = [];
    if (mx) {
      hidden = Object.keys(out).filter(function (k) { return k !== mx; });
      hidden.forEach(function (k) { delete out[k]; });
      var w = Math.min(1100, CW), xl = L + (CW - w) / 2;
      out[mx] = { l: xl, t: top, w: w, h: floor - top, slot: a[mx], max: true };
    }
    Object.keys(out).forEach(function (k) { var q = out[k]; q.l = Math.round(q.l); q.t = Math.round(q.t); q.w = Math.round(q.w); q.h = Math.round(q.h); });
    return { r: out, top: top, floor: floor, cols: C, rowH: rowH, mx: mx, hb: o.hb, L: L, CW: CW, cb: cb, hidden: hidden, map: a };
  }
  function sizes(over) {
    var sz = { _vis: {} };
    WIN.forEach(function (k) { sz[k] = sizeOf(k); sz._vis[k] = vis(k); });
    if (over) Object.keys(over).forEach(function (k) { sz[k] = over[k]; if (over[k] === 'expanded' && k !== 'wrap') WIN.forEach(function (o) { if (o !== k && o !== 'wrap' && sz[o] === 'expanded') sz[o] = 'bottom'; }); });
    return sz;
  }

  // ── Anwenden ───────────────────────────────────────────────────────────────
  var sig = '', ringOn = false, lastPlan = null, firstDone = false;
  function placePan(k, q, sz) {
    var s = D.pan(k).style;
    s.setProperty('left', q.l + 'px'); s.setProperty('top', q.t + 'px'); s.setProperty('width', q.w + 'px');
    s.setProperty('right', 'auto'); s.setProperty('bottom', 'auto');
    if (sz === 'min') { s.setProperty('height', 'auto'); s.setProperty('max-height', q.h + 'px'); }
    else { s.setProperty('height', q.h + 'px'); s.setProperty('max-height', q.h + 'px'); }
  }
  function clearPanTile(k) {
    var p = D.pan(k); if (!p) return;
    ['left', 'top', 'bottom', 'right', 'width', 'height', 'max-height'].forEach(function (x) { p.style.removeProperty(x); });
  }
  function placeWrap(q) {
    var s = WRAP.style;
    s.setProperty('left', q.l + 'px'); s.setProperty('top', q.t + 'px'); s.setProperty('bottom', 'auto'); s.setProperty('right', 'auto');
    s.setProperty('transform', 'none'); s.setProperty('width', q.w + 'px'); s.setProperty('height', q.h + 'px');
    s.setProperty('max-height', 'none'); s.setProperty('min-height', '0');
    var narrow = q.w < 480 && !q.max;
    if (WRAP.classList.contains('vh-dock-on') !== narrow) WRAP.classList.toggle('vh-dock-on', narrow);
    if (!WRAP.classList.contains('vh-tile-on')) WRAP.classList.add('vh-tile-on');
    cls(WRAP, 'vh-tile-max', !!q.max);
  }
  function clearWrapTile() {
    ['left', 'top', 'bottom', 'right', 'width', 'height', 'max-height', 'min-height', 'transform'].forEach(function (x) { WRAP.style.removeProperty(x); });
    WRAP.classList.remove('vh-dock-on', 'vh-tile-on', 'vh-tile-max');
    presPin(false);
  }
  // ── Chipzeile im Panel (dev-3 22.10.) ─────────────────────────────────────
  // Ragt die Chipzeile (viele Agenten) oder die Einladungsbox aus dem Panel, weil die Höhengrenze erreicht ist
  // (klein: höchstens mittel, mittel: Platz der Lage), scrollt die Chipzeile im Panel (vh-pres-ovf, CSS). Pill "+"
  // und Mitschrift-Knopf bleiben dann außerhalb des Scrollbereichs angeheftet: schmal unter dem letzten sichtbaren
  // Chip, breit rechts in der ersten Chip-Zeile neben dem Mitschrift-Knopf. Ohne Überlauf bleibt alles wie es ist.
  var PRES = $('vh-presence'), PLUS = $('vh-pres-plus'), TRM = $('vh-tr-ctl'), BAN = $('vh-invite-banner');
  function presPin(v) {
    cls(WRAP, 'vh-pres-ovf', v);
    [PLUS, TRM].forEach(function (e) { if (e) { e.style.removeProperty('left'); e.style.removeProperty('top'); } });
    if (!v || !PRES) return;
    var pl = PRES.offsetLeft, pt = PRES.offsetTop, tl = pl + PRES.clientWidth - (TRM ? TRM.offsetWidth : 22);
    if (TRM) { TRM.style.setProperty('left', tl + 'px'); TRM.style.setProperty('top', pt + 'px'); }
    if (!PLUS) return;
    var dk = WRAP.classList.contains('vh-dock-on');
    PLUS.style.setProperty('left', (dk ? pl + (parseFloat(getComputedStyle(PRES).paddingLeft) || 0) : tl - 8 - PLUS.offsetWidth) + 'px');
    PLUS.style.setProperty('top', (dk ? pt + PRES.offsetHeight + 6 : pt) + 'px');
  }
  var shownEl = function (e) { return !!e && !e.hidden && WRAP.contains(e) && e.getClientRects().length > 0 && e.getBoundingClientRect().height > 0; };
  // Ragt etwas aus dem Panel (Chipzeile, Pill, Einladungsbox, Pills darunter)? Die Satz-Zeile liegt gewollt in ihrer Zeile.
  // Unten und seitlich (Runde 3, dev-3 23.10.: lange Namen ragten rechts aus Panel und Fenster, geprüft wurde nur unten);
  // seitlich zählt jeder Chip einzeln (die Chipzeile selbst bleibt so breit wie das Panel) und der Fensterrand.
  function presOver() {
    var w = WRAP.getBoundingClientRect(), cs = getComputedStyle(WRAP), bw = parseFloat(cs.borderLeftWidth) || 0;
    var lim = w.bottom - (parseFloat(cs.borderBottomWidth) || 0) + 0.5, L = Math.max(0, w.left + bw) - 0.5, Rr = Math.min(innerWidth, w.right - bw) + 0.5, over = false;
    var els = [PRES, PLUS, BAN, $('vh-takt'), $('vh-transport')].concat(PRES ? [].slice.call(PRES.querySelectorAll('.vh-pres-chip')) : []);
    els.forEach(function (e) { if (!shownEl(e)) return; var r = e.getBoundingClientRect(); if (r.bottom > lim || r.right > Rr || r.left < L) over = true; });
    return over;
  }
  var fitF = 0;
  function presFit() {
    fitF = 0;
    var ok = PRES && H.classList.contains('vh-tiles') && WRAP.classList.contains('vh-tile-on') && !WRAP.classList.contains('vh-tile-max') && trState() !== 'expanded';
    if (!ok) { if (WRAP.classList.contains('vh-pres-ovf')) presPin(false); return; }
    // Während das Panel gleitet (.2 s) nicht entscheiden: sonst kurz Scrollen und zurück; transitionend ruft wieder
    if (WRAP.getAnimations && WRAP.getAnimations().some(function (a) { return a.playState === 'running' && a.effect && a.effect.target === WRAP; })) return;
    // Immer vom Normalzustand aus prüfen (synchron, ohne Zwischenbild): angeheftet nur, solange es ohne nicht passt
    if (WRAP.classList.contains('vh-pres-ovf')) presPin(false);
    if (presOver()) presPin(true);
  }
  var presFitSoon = function () { if (!fitF) fitF = requestAnimationFrame(presFit); };
  var cls = function (el, c, v) { if (el.classList.contains(c) !== !!v) el.classList.toggle(c, !!v); };

  // Ring bleibt groß in der Mitte hinter den Fenstern (Produktentscheidung 19.10. abends, nach dem Live-Test von #473: kein kleiner
  // Ring oben links); die Panels sind dunkles Glas, der Ring scheint schwach durch. Decken Fenster den größten Teil
  // des Rings ab, rendert er sparsam wie Eco (vhRingMiniSet), sonst in der gewählten Stufe.
  function ring(P) {
    var home = null; try { home = window.vhRingScreenHome(); } catch (_) {}
    var cover = 0;
    if (home) {
      // Anteil der Ring-Box unter Fenstern, auf einem groben Raster gezählt (Überlappungen nur einmal)
      var n = 0, hit = 0, w = home.right - home.left, h = home.bottom - home.top;
      for (var i = 0; i < 12; i++) for (var j = 0; j < 12; j++) {
        var x = home.left + (i + 0.5) * w / 12, y = home.top + (j + 0.5) * h / 12; n++;
        if (Object.keys(P.r).some(function (k) { var q = P.r[k]; return x >= q.l && x <= q.l + q.w && y >= q.t && y <= q.t + q.h; })) hit++;
      }
      cover = n ? hit / n : 0;
    }
    var eco = cover >= 0.5;
    ringOn = eco ? { cover: Math.round(cover * 100) / 100 } : false;
    try { if (window.vhRingMiniSet) window.vhRingMiniSet(eco); } catch (_) {}
  }

  function layout() {
    if (!on()) return;
    if (mapBad(st.p, st.a[st.p])) { st = dflt(); try { localStorage.removeItem(KEY); console.info('vh layout: ' + KEY + ' zurückgesetzt'); } catch (_) {} }
    cls(H, 'vh-tiles', true);
    decorateAll();
    if (!firstDone && WIN.some(function (k) { return k !== 'wrap' && vis(k); })) {
      firstDone = true;
      // Erster Besuch mit Raster: Standard Groß Mitte, Mitschrift unten minimiert
      if (!stored) { save(); if (st.a[st.p].wrap === 'b' && trState() === 'bottom') setSize('wrap', 'min'); }
    }
    BTN.hidden = false;
    var sz = sizes(), P = plan(st, sz); P.sp = st.p;
    var sg = JSON.stringify([P.r, WIN.map(function (k) { return sz[k] + (sz._vis[k] ? 1 : 0); }), st, innerWidth, innerHeight, footOpen()]);
    lastPlan = P;
    if (sg !== sig) {
      sig = sg;
      var fo = footOpen();
      WIN.forEach(function (k) {
        var q = P.r[k], el = k === 'wrap' ? WRAP : D.pan(k);
        if (el) cls(el, 'vh-tile-hidden', fo || P.hidden.indexOf(k) >= 0);   // bleibt offen, nur unsichtbar (etwas groß / Menü offen)
        if (P.hidden.indexOf(k) >= 0) return;                           // Lage bleibt stehen (kein Springen beim Zurück)
        if (k === 'wrap') { if (q) placeWrap(q); else clearWrapTile(); }
        else if (q) placePan(k, q, sz[k]); else clearPanTile(k);
      });
      // Nach dem Anwenden ändert sich die gemessene Höhe der minimierten Mitschrift: einmal nachziehen
      requestAnimationFrame(function () { D.schedule(); });
    }
    presFitSoon();
    ring(P);
    label();
  }
  function release() {
    sig = ''; lastPlan = null;
    WIN.forEach(function (k) { var el = k === 'wrap' ? WRAP : D.pan(k); if (el) el.classList.remove('vh-tile-hidden'); if (k === 'wrap') clearWrapTile(); else clearPanTile(k); });
    ringOn = false; try { if (window.vhRingMiniSet) window.vhRingMiniSet(false); } catch (_) {}
    cls(H, 'vh-tiles', false);
    BTN.hidden = true; popOpen(false); menuOpen(null);
  }

  // ── Zuordnen ───────────────────────────────────────────────────────────────
  // k in Slot s der Vorlage p: liegt dort genau ein anderes Fenster und wird k's alter Slot frei,
  // tauschen die beiden; sonst stapelt k dazu. Rein auf S (für Vorschau und Anwenden).
  function assignOn(S, p, k, s) {
    var a = S.a[p], old = a[k];
    if (old === s) return [];
    var others = WIN.filter(function (o) { return o !== k && a[o] === s; });
    a[k] = s;
    var moved = [k];
    // Tauschen statt Stapeln: außer Unten und der Leiste hat jeder Slot genau ein Fenster (sonst gilt der Zustand als
    // kaputt, siehe mapBad); in die Leiste wird nur getauscht, wenn der alte Platz dann leer wäre (wie bisher)
    var stack = s === 'b' || (p === 'bar' && s === 'side');
    var oldFree = !WIN.some(function (o) { return o !== k && a[o] === old; });
    if (others.length === 1 && s !== 'b' && (!stack || oldFree)) { a[others[0]] = old; moved.push(others[0]); }
    return moved;
  }
  // Größe beim Wechsel in den Streifen unten bzw. heraus: unten = minimiert, oben = mittel
  function sizeRule(before, after, over) {
    var o = over || {};
    WIN.forEach(function (k) {
      var b0 = before[k] === 'b', b1 = after[k] === 'b', cur = o[k] || sizeOf(k);
      if (!b0 && b1 && cur !== 'min') o[k] = 'min';
      else if (b0 && !b1 && cur === 'min') o[k] = 'bottom';
    });
    return o;
  }
  function commit(S, over) {
    var before = Object.assign({}, st.a[st.p]);
    st = S; save();
    var ov = sizeRule(before, st.a[st.p], over);
    Object.keys(ov).forEach(function (k) { if (ov[k] !== sizeOf(k)) setSize(k, ov[k]); });
    sig = ''; D.schedule();
    renderPop();
  }
  // Slot, in dem k gerade liegt: die Mitschrift kann einem offenen Panel nach unten ausgewichen sein (plan)
  var effSlot = function (k) {
    var P = lastPlan; return k === 'wrap' && P && P.map && P.sp === st.p ? P.map.wrap : st.a[st.p][k];
  };
  function setPreset(p) {
    if (PRE.indexOf(p) < 0) return;
    var S = clone(st); S.p = p; commit(S);
  }
  // "Ansicht zurücksetzen" (Layout-Menü): genau die Layout-Schlüssel weg, Standard neu auslegen, ohne Neuladen und ohne
  // den Call zu berühren. Offene Panels bleiben offen (Öffnen ist kein Layout), Größen und Mitschrift auf normal.
  function resetView() {
    popOpen(false); menuOpen(null);
    st = dflt(); stored = false; firstDone = false;
    try { if (D.reset) D.reset(); } catch (_) {}
    try { ['board', 'log', 'dec'].forEach(function (k) { if (sizeOf(k) !== 'bottom') setSize(k, 'bottom'); }); } catch (_) {}
    try { if (trState() !== 'bottom') setSize('wrap', 'bottom'); } catch (_) {}
    LKEYS.forEach(function (k) { try { localStorage.removeItem(k); } catch (_) {} });
    sig = ''; D.schedule();
  }
  function assign(k, s) {
    if (WIN.indexOf(k) < 0 || SLOTS[st.p].indexOf(s) < 0) return;
    var S = clone(st); assignOn(S, S.p, k, s); commit(S);
  }
  function optState(k, opt) {
    var S = clone(st);
    if (opt.p) S.p = opt.p;
    if (opt.side) S.side = opt.side;
    if (S.p === st.p) S.a[S.p][k] = effSlot(k);
    assignOn(S, S.p, k, opt.s);
    return S;
  }
  function choose(k, id) {
    var opt = OPTS.filter(function (x) { return x.id === id; })[0]; if (!opt) return;
    var S = optState(k, opt), over = {};
    // aus "Groß" in einen Slot: wieder mittel, damit das Fenster dort auch liegt
    if (sizeOf(k) === 'expanded' && k !== 'wrap') over[k] = 'bottom';
    commit(S, over);
  }
  function swap(k, o) {
    var S = clone(st), a = S.a[S.p], x = a[k]; a[k] = a[o]; a[o] = x;
    var over = {}, sk = sizeOf(k), so = sizeOf(o);
    if (sk !== so && (x === 'b' || a[k] === 'b')) { over[k] = so; over[o] = sk; }
    commit(S, over);
  }
  var curOpt = function (k) {
    var s = effSlot(k);
    if (s === 'b') return 'bottom';
    var m = OPTS.filter(function (x) { return x.p === st.p && x.s === s && (!x.side || x.side === st.side); })[0];
    return m ? m.id : null;
  };

  // ── Bedienelemente ─────────────────────────────────────────────────────────
  var SV = function (inner, vb) { return '<svg viewBox="' + (vb || '0 0 28 18') + '" aria-hidden="true" focusable="false">' + inner + '</svg>'; };
  var rc = function (x, y, w, h, on) { return '<rect x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '" rx="1.4" class="' + (on ? 'on' : '') + '"/>'; };
  var PICON = {
    halves: rc(1, 1, 12.5, 16) + rc(14.5, 1, 12.5, 16),
    quarters: rc(1, 1, 12.5, 7.5) + rc(14.5, 1, 12.5, 7.5) + rc(1, 9.5, 12.5, 7.5) + rc(14.5, 9.5, 12.5, 7.5),
    thirds: rc(1, 1, 8, 16) + rc(10, 1, 8, 16) + rc(19, 1, 8, 16),
    bigmid: rc(1, 1, 5, 16) + rc(7, 1, 14, 16) + rc(22, 1, 5, 16),
    bar: rc(1, 1, 19, 16) + rc(21, 1, 6, 16)
  };
  // Mini-Bildschirm mit hervorgehobenem Bereich (Kachel-Menü)
  var OREG = {
    'half-l': [[0, 0, .5, 1]], 'half-r': [[.5, 0, .5, 1]], 'third-l': [[0, 0, .333, 1]], 'third-m': [[.333, 0, .334, 1]], 'third-r': [[.667, 0, .333, 1]],
    'q-tl': [[0, 0, .5, .5]], 'q-tr': [[.5, 0, .5, .5]], 'q-bl': [[0, .5, .5, .5]], 'q-br': [[.5, .5, .5, .5]], 'big-m': [[.22, 0, .56, 1]],
    'bar-l': [[0, 0, .24, 1]], 'bar-r': [[.76, 0, .24, 1]], 'bottom': [[0, .74, 1, .26]]
  };
  function oicon(id) {
    var s = '<rect x=".6" y=".6" width="30.8" height="20.8" rx="3" class="fr"/>';
    OREG[id].forEach(function (g) { s += '<rect x="' + (2.5 + g[0] * 27).toFixed(1) + '" y="' + (2.5 + g[1] * 17).toFixed(1) + '" width="' + Math.max(2, g[2] * 27 - 1).toFixed(1) + '" height="' + Math.max(2, g[3] * 17 - 1).toFixed(1) + '" rx="1.5" class="on"/>'; });
    return SV(s, '0 0 32 22');
  }
  var TICON = SV('<rect x="2.5" y="3.5" width="19" height="15" rx="2.2" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M12 3.5v15" stroke="currentColor" stroke-width="1.5"/><rect x="13.6" y="5.2" width="6.2" height="11.6" rx="1" fill="currentColor" opacity=".55"/>', '0 0 24 22');
  var mk = function (tag, c, txt) { var e = document.createElement(tag); if (c) e.className = c; if (txt != null) e.textContent = txt; return e; };

  // Knopf "Layout" in der Reihe oben rechts (Glas-Stil der Panel-Knöpfe)
  var BTN = mk('button', 'vh-opp-btn'); BTN.id = 'btn-vh-layout'; BTN.type = 'button'; BTN.hidden = true;
  BTN.setAttribute('aria-haspopup', 'dialog'); BTN.setAttribute('aria-expanded', 'false'); BTN.setAttribute('aria-controls', 'vh-tiles-pop');
  B.appendChild(BTN);
  var POP = mk('div'); POP.id = 'vh-tiles-pop'; POP.className = 'vh-tile-pop'; POP.setAttribute('role', 'dialog'); POP.hidden = true; B.appendChild(POP);
  var MENU = mk('div'); MENU.id = 'vh-tile-menu'; MENU.className = 'vh-tile-pop'; MENU.setAttribute('role', 'dialog'); MENU.hidden = true; B.appendChild(MENU);
  var PV = mk('div'); PV.id = 'vh-tile-pv'; PV.setAttribute('aria-hidden', 'true'); PV.hidden = true; PV.appendChild(mk('span')); B.appendChild(PV);
  // Kein Kachel-Knopf mehr je Fenster (Produktentscheidung 28.10.: "unintuitiv"): Fenster werden am Titel gezogen (dragStart unten),
  // Größe per Fensterknöpfe (voice.html vhWc*). Lage-Vorlagen und Zurücksetzen bleiben im Knopf "Layout" oben rechts.
  var WTB = null;

  function decorate(k) {
    var p = D.pan(k); if (!p || p._vhTile) return;
    p._vhTile = true;
  }
  function decorateAll() { WIN.forEach(function (k) { if (k !== 'wrap') decorate(k); }); }
  var tileBtn = function (k) { return k === 'wrap' ? WTB : (D.pan(k) && D.pan(k).querySelector('.vh-tile-btn')); };
  function label() {
    var bt = T('tl.btn');
    if (BTN.title !== bt) { BTN.title = bt; BTN.setAttribute('aria-label', bt); }
    var ic = SV(PICON[st.p]); if (BTN._ic !== st.p) { BTN.innerHTML = ic; BTN._ic = st.p; }
    WIN.forEach(function (k) {
      var b = tileBtn(k); if (!b) return;
      var t = k === 'wrap' ? T('tl.wbtn') : T('tl.menuBtn', { w: T('tl.w.' + k) });
      if (b.title !== t) { b.title = t; b.setAttribute('aria-label', t); }
    });
  }

  // Vorschau beim Zeigen auf eine Option: gestricheltes Ziel, nichts bewegt sich
  function preview(k, S, over, text) {
    if (!S) { PV.hidden = true; return; }
    var P = plan(S, sizes(over)), q = P.r[k];
    if (!q) { PV.hidden = true; return; }
    PV.style.left = q.l + 'px'; PV.style.top = q.t + 'px'; PV.style.width = q.w + 'px'; PV.style.height = q.h + 'px';
    PV.firstChild.textContent = T('tl.pv', { t: text });
    PV.hidden = false;
  }

  function seg(items, cur, onPick, onHover) {
    var g = mk('div', 'vh-tile-seg'); g.setAttribute('role', 'radiogroup');
    items.forEach(function (it) {
      var b = mk('button', 'vh-tile-sb', it.t); b.type = 'button'; b.setAttribute('role', 'radio');
      b.dataset.v = it.v; b.setAttribute('aria-checked', String(it.v === cur));
      b.addEventListener('click', function (e) { e.stopPropagation(); onPick(it.v); });
      if (onHover) {
        b.addEventListener('pointerenter', function () { onHover(it.v); }); b.addEventListener('focus', function () { onHover(it.v); });
        b.addEventListener('pointerleave', function () { preview(); }); b.addEventListener('blur', function () { preview(); });
      }
      g.appendChild(b);
    });
    return g;
  }
  // A: Vorlagen + Fenster -> Slot
  function renderPop() {
    if (POP.hidden) return;
    var foc = document.activeElement && POP.contains(document.activeElement) ? [document.activeElement.dataset.v, document.activeElement.dataset.k] : null;
    POP.textContent = '';
    POP.setAttribute('aria-label', T('tl.pick'));
    POP.appendChild(mk('div', 'vh-tile-h', T('tl.pick')));
    var pr = mk('div', 'vh-tile-pre'); pr.setAttribute('role', 'radiogroup'); pr.setAttribute('aria-label', T('tl.pick'));
    PRE.forEach(function (p) {
      var b = mk('button', 'vh-tile-pb'); b.type = 'button'; b.setAttribute('role', 'radio'); b.dataset.v = p; b.dataset.k = 'pre';
      b.setAttribute('aria-checked', String(p === st.p));
      b.innerHTML = SV(PICON[p]); b.appendChild(mk('span', '', T('tl.p.' + p)));
      b.addEventListener('click', function (e) { e.stopPropagation(); setPreset(p); });
      pr.appendChild(b);
    });
    POP.appendChild(pr);
    POP.appendChild(mk('div', 'vh-tile-h', T('tl.map')));
    WIN.forEach(function (k) {
      var row = mk('div', 'vh-tile-row'); row.appendChild(mk('span', 'vh-tile-nm', T('tl.w.' + k)));
      var g = seg(SLOTS[st.p].map(function (s) { return { v: s, t: T('tl.s.' + s) }; }), st.a[st.p][k],
        function (s) { assign(k, s); },
        function (s) { var S = clone(st); assignOn(S, S.p, k, s); preview(k, S, sizeRule(st.a[st.p], S.a[S.p]), T(s === 'b' ? 'tl.c.b' : 'tl.c.' + st.p + '.' + s)); });
      g.setAttribute('aria-label', T('tl.w.' + k));
      [].forEach.call(g.children, function (b) { b.dataset.k = k; });
      row.appendChild(g); POP.appendChild(row);
    });
    var rs = mk('div', 'vh-tile-seg vh-tile-reset'), rb = mk('button', 'vh-tile-sb', T('tl.reset'));
    rb.type = 'button'; rb.id = 'vh-tile-reset'; rb.dataset.k = 'reset'; rb.dataset.v = 'reset';
    rb.addEventListener('click', function (e) { e.stopPropagation(); resetView(); });
    rs.style.marginTop = '12px'; rs.appendChild(rb); POP.appendChild(rs);
    placePop();
    if (foc) { var f = [].filter.call(POP.querySelectorAll('button'), function (b) { return b.dataset.v === foc[0] && b.dataset.k === foc[1]; })[0]; if (f) f.focus({ preventScroll: true }); }
  }
  function placePop() {
    var r = BTN.getBoundingClientRect(), w = POP.offsetWidth || 420;
    POP.style.top = Math.round(r.bottom + 10) + 'px';
    POP.style.left = Math.round(Math.max(8, Math.min(innerWidth - w - 8, r.right - w + 40))) + 'px';
  }
  function popOpen(v) {
    v = !!v;
    if (v) menuOpen(null);
    POP.hidden = !v; BTN.setAttribute('aria-expanded', String(v)); cls(BTN, 'on', v);
    if (!v) { preview(); return; }
    renderPop();
    var c = POP.querySelector('.vh-tile-pb[aria-checked="true"]'); if (c) c.focus({ preventScroll: true });
  }
  BTN.addEventListener('click', function (e) { e.stopPropagation(); popOpen(POP.hidden); });

  // B: Kachel-Menü am Fenster
  var menuK = null;
  function renderMenu() {
    var k = menuK; if (!k) return;
    MENU.textContent = '';
    var name = T('tl.w.' + k);
    MENU.setAttribute('aria-label', T('tl.menu', { w: name }));
    MENU.appendChild(mk('div', 'vh-tile-h', T('tl.menu', { w: name })));
    var cur = curOpt(k), grid = mk('div', 'vh-tile-grid'), rowsSeen = [];
    OPTS.forEach(function (o) { if (rowsSeen.indexOf(o.row) < 0) rowsSeen.push(o.row); });
    rowsSeen.forEach(function (row) {
      grid.appendChild(mk('span', 'vh-tile-rl', T('tl.r.' + row)));
      var cell = mk('div', 'vh-tile-opts');
      OPTS.filter(function (o) { return o.row === row; }).forEach(function (o) {
        var b = mk('button', 'vh-tile-ob'); b.type = 'button'; b.dataset.v = o.id;
        b.setAttribute('aria-pressed', String(o.id === cur));
        b.innerHTML = oicon(o.id); b.appendChild(mk('span', '', T('tl.o.' + o.id)));
        var txt = T('tl.r.' + row) + ' ' + T('tl.o.' + o.id);
        b.setAttribute('aria-label', txt);
        b.addEventListener('click', function (e) { e.stopPropagation(); menuOpen(null); choose(k, o.id); });
        var hov = function () { var S = optState(k, o), ov = sizeRule(st.a[st.p], S.a[S.p]); if (sizeOf(k) === 'expanded') ov[k] = 'bottom'; preview(k, S, ov, txt); };
        b.addEventListener('pointerenter', hov); b.addEventListener('focus', hov);
        b.addEventListener('pointerleave', function () { preview(); }); b.addEventListener('blur', function () { preview(); });
        cell.appendChild(b);
      });
      grid.appendChild(cell);
    });
    MENU.appendChild(grid);
    MENU.appendChild(mk('div', 'vh-tile-h', T('tl.size')));
    var zs = seg(['min', 'bottom', 'expanded'].map(function (z) { return { v: z, t: T('tl.z.' + z) }; }), sizeOf(k),
      function (z) { menuOpen(null); setSize(k, z); sig = ''; D.schedule(); });
    zs.setAttribute('aria-label', T('tl.size')); MENU.appendChild(zs);
    MENU.appendChild(mk('div', 'vh-tile-h', T('tl.swap')));
    var ws = seg(WIN.filter(function (o) { return o !== k; }).map(function (o) { return { v: o, t: T('tl.w.' + o) }; }), null,
      function (o) { menuOpen(null); swap(k, o); },
      function (o) { var S = clone(st), a = S.a[S.p], x = a[k]; a[k] = a[o]; a[o] = x; preview(k, S, null, T('tl.w.' + o)); });
    ws.setAttribute('aria-label', T('tl.swap')); MENU.appendChild(ws);
    var r = tileBtn(k).getBoundingClientRect(), w = MENU.offsetWidth || 360, h = MENU.offsetHeight || 420;
    var top = r.bottom + 8; if (top + h > innerHeight - 8) top = Math.max(8, r.top - h - 8);
    MENU.style.top = Math.round(top) + 'px';
    MENU.style.left = Math.round(Math.max(8, Math.min(innerWidth - w - 8, r.right - w))) + 'px';
  }
  function menuOpen(k) {
    var prev = menuK; menuK = k || null;
    if (prev && prev !== menuK) { var pb = tileBtn(prev); if (pb) { pb.setAttribute('aria-expanded', 'false'); cls(pb, 'on', false); } }
    MENU.hidden = !menuK;
    if (!menuK) { preview(); return; }
    popOpen(false);
    var b = tileBtn(menuK); b.setAttribute('aria-expanded', 'true'); cls(b, 'on', true);
    renderMenu();
    var c = MENU.querySelector('.vh-tile-ob[aria-pressed="true"]') || MENU.querySelector('button'); if (c) c.focus({ preventScroll: true });
  }
  document.addEventListener('click', function (e) {
    var b = e.target && e.target.closest && e.target.closest('.vh-tile-btn'); if (!b) return;
    e.stopPropagation();
    if (dragClick) { dragClick = false; return; }   // Loslassen nach dem Ziehen ist kein Klick
    menuOpen(menuK === b.dataset.k ? null : b.dataset.k);
  }, true);
  document.addEventListener('pointerdown', function (e) {
    var t = e.target;
    if (!POP.hidden && !POP.contains(t) && !BTN.contains(t)) popOpen(false);
    if (menuK && !MENU.contains(t) && !(t.closest && t.closest('.vh-tile-btn'))) menuOpen(null);
  }, true);
  // Tastatur wie bei der Mitschrift: Pfeile wandern, Esc schließt und gibt den Fokus an den Knopf zurück
  function keys(box, close, back) {
    box.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); var bb = back(); close(); if (bb) bb.focus({ preventScroll: true }); return; }
      var dir = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
      if (e.key === 'Home' || e.key === 'End') dir = e.key === 'Home' ? -1e3 : 1e3;
      if (!dir) return;
      var all = [].slice.call(box.querySelectorAll('button')), i = all.indexOf(document.activeElement);
      var n = all[Math.max(0, Math.min(all.length - 1, i < 0 ? 0 : i + dir))]; if (n) { n.focus(); e.preventDefault(); }
    });
    box.addEventListener('focusout', function (e) {
      var to = e.relatedTarget; if (!to || box.contains(to) || to === back()) return;
      close();
    });
  }
  keys(POP, function () { popOpen(false); }, function () { return BTN; });
  keys(MENU, function () { menuOpen(null); }, function () { return menuK ? tileBtn(menuK) : null; });
  document.addEventListener('vh:lang', function () { label(); renderPop(); if (menuK) renderMenu(); });
  addEventListener('resize', function () { if (!POP.hidden) placePop(); if (menuK) menuOpen(null); });

  // ── Ziehen (Produktentscheidung 19.10.): jedes Fenster am Kopf in jeden Slot der gewählten Vorlage ─────────
  // Ziele = Slots der Vorlage (beim Ziehen eingeblendet), Ablegen auf einen belegten Slot tauscht.
  // Das Fenster folgt dem Zeiger nur per transform; die übrigen Fenster bleiben stehen, bis losgelassen wird.
  var OV = mk('div'); OV.id = 'vh-tile-ov'; OV.setAttribute('aria-hidden', 'true'); B.appendChild(OV);
  function slotRects() {
    var P = lastPlan; if (!P) return [];
    var out = [], GAP = D.GAP, colB = P.cb;
    P.cols.forEach(function (c) {
      var n = c.s.length, h = (colB - P.top - (n - 1) * GAP) / n;
      c.s.forEach(function (s, i) { out.push({ s: s, l: c.x, t: P.top + i * (h + GAP), w: c.w, h: h }); });
    });
    var bh = P.rowH || 56;
    out.push({ s: 'b', l: P.L, t: P.floor - bh, w: P.CW, h: bh, row: true });
    return out;
  }
  function hotSlot(tg, x, y) {
    var row = tg.filter(function (r) { return r.row && x >= r.l && x <= r.l + r.w && y >= r.t && y <= r.t + r.h; })[0];
    if (row) return row.s;
    var best = null, bd = 1e9;
    tg.forEach(function (r) {
      var dx = Math.max(r.l - x, 0, x - (r.l + r.w)), dy = Math.max(r.t - y, 0, y - (r.t + r.h)), d = Math.hypot(dx, dy);
      if (d < bd) { bd = d; best = r.s; }
    });
    return best;
  }
  function drawOv(tg, hot, cur) {
    OV.textContent = '';
    tg.forEach(function (r) {
      var d = mk('div', 'vh-tile-tgt' + (r.s === hot ? ' hot' : '') + (r.s === cur ? ' cur' : '')); d.dataset.s = r.s;
      d.style.left = Math.round(r.l) + 'px'; d.style.top = Math.round(r.t) + 'px'; d.style.width = Math.round(r.w) + 'px'; d.style.height = Math.round(r.h) + 'px';
      d.appendChild(mk('span', '', T(r.s === 'b' ? 'tl.c.b' : 'tl.c.' + st.p + '.' + r.s))); OV.appendChild(d);
    });
  }
  function drop(k, s) {
    var S = clone(st), a = S.a[S.p], old = a[k], eff = effSlot(k);
    if ((old === s && eff === s) || SLOTS[S.p].indexOf(s) < 0) return false;
    // Tauschen mit dem Fenster im Ziel-Slot; ein Panel tauscht auch mit einem geschlossenen Panel (sonst teilten sich
    // beide beim Öffnen den Slot), die Mitschrift nur mit offenen (sie weicht geschlossenen beim Öffnen aus, plan)
    var stk = s === 'b' || (S.p === 'bar' && s === 'side');
    var occ = WIN.filter(function (o) { return o !== k && a[o] === s && (vis(o) || (!stk && k !== 'wrap' && o !== 'wrap')); })[0];
    a[k] = s; if (occ) a[occ] = eff;
    var over = {}; if (k !== 'wrap' && sizeOf(k) === 'expanded') over[k] = 'bottom';
    commit(S, over); return true;
  }
  var pend = null, drag = null;
  var elOf = function (k) { return k === 'wrap' ? WRAP : D.pan(k); };
  function dragStart(e, k) {
    if (!on() || e.button !== 0 || drag) return;
    if (k !== 'wrap' && sizeOf(k) === 'expanded') return;
    pend = { k: k, x: e.clientX, y: e.clientY, id: e.pointerId, h: e.currentTarget || e.target };
  }
  function dragBegin(e) {
    var k = pend.k, el = elOf(k);
    popOpen(false); menuOpen(null);
    drag = { k: k, el: el, x0: pend.x, y0: pend.y, id: pend.id, h: pend.h, tg: slotRects(), cur: effSlot(k) };
    pend = null;
    try { drag.h.setPointerCapture(drag.id); } catch (_) {}
    drag.tf = el.style.transform;
    el.classList.add('vh-tile-ghost'); H.classList.add('vh-tile-drag');
    try { var sel = getSelection(); if (sel && sel.rangeCount) sel.removeAllRanges(); } catch (_) {}
    dragMove(e);
  }
  function dragMove(e) {
    var d = drag; d.el.style.transform = 'translate(' + Math.round(e.clientX - d.x0) + 'px, ' + Math.round(e.clientY - d.y0) + 'px)';
    var hot = hotSlot(d.tg, e.clientX, e.clientY);
    if (hot !== d.hot) { d.hot = hot; drawOv(d.tg, hot, d.cur); }
  }
  function dragEnd(e, cancel) {
    var d = drag; if (!d) return; drag = null;
    try { d.h.releasePointerCapture(d.id); } catch (_) {}
    OV.textContent = ''; H.classList.remove('vh-tile-drag'); d.el.classList.remove('vh-tile-ghost');
    if (d.k === 'wrap') d.el.style.setProperty('transform', 'none'); else d.el.style.removeProperty('transform');
    d.moved = true; lastDrag = Date.now(); dragClick = true;
    var s = cancel ? null : hotSlot(d.tg, e.clientX, e.clientY);
    sig = '';
    if (!(s && drop(d.k, s))) D.schedule();
  }
  var lastDrag = 0, dragClick = false;   // dragClick: der Klick direkt nach dem Loslassen (auch verspätet) zählt nicht
  document.addEventListener('pointerdown', function (e) {
    dragClick = false;
    if (!on() || !e.target.closest) return;
    var t = e.target, hd = t.closest('.vh-opp-pan > .vh-opp-hd');
    if (hd) { if (t.closest('button')) return; var p = hd.parentNode, k = p.id.replace('vh-opp-', ''); if (WIN.indexOf(k) >= 0) dragStart(e, k); return; }
    if (WRAP.contains(t) && (t.closest('#vh-tile-wbtn') || t === WRAP || t.id === 'vh-presence' || t.classList.contains('vh-pres-r'))) dragStart(e, 'wrap');
  });
  document.addEventListener('pointermove', function (e) {
    if (pend && e.pointerId === pend.id && Math.hypot(e.clientX - pend.x, e.clientY - pend.y) > 5) dragBegin(e);
    else if (drag && e.pointerId === drag.id) dragMove(e);
  });
  document.addEventListener('pointerup', function (e) { pend = null; if (drag) dragEnd(e, false); });
  document.addEventListener('pointercancel', function (e) { pend = null; if (drag) dragEnd(e, true); });
  addEventListener('blur', function () { pend = null; if (drag) dragEnd({ clientX: 0, clientY: 0 }, true); });
  addEventListener('keydown', function (e) { if (e.key === 'Escape' && drag) { e.stopImmediatePropagation(); dragEnd(e, true); } }, true);
  // Klick direkt nach dem Ziehen (Kachel-Knopf der Mitschrift) öffnet kein Menü
  document.addEventListener('click', function (e) { if ((dragClick || Date.now() - lastDrag < 250) && e.target.closest && e.target.closest('.vh-opp-hd')) { dragClick = false; e.stopPropagation(); e.preventDefault(); } }, true);

  // Reihenfolge im schmalen Fenster (dock.js, html.vh-narrow): aus der Anordnung der gewählten Vorlage, Spalten links
  // vor rechts, in der Spalte oben vor unten, der Streifen unten zuletzt; im selben Slot wie im Raster gestapelt.
  // Rein lesend: die Anordnung (vh-tiles-v1) bleibt unverändert und kommt beim Verbreitern exakt zurück.
  function order() {
    var a = st.a[st.p], so = [];
    cols(st).forEach(function (c) { so = so.concat(c.s); });
    so.push('b');
    return WIN.slice().sort(function (x, y) { return (so.indexOf(a[x]) - so.indexOf(a[y])) || (WIN.indexOf(x) - WIN.indexOf(y)); });
  }
  window.vhTiles = {
    on: on, layout: layout, release: release, order: order,
    state: function () { return clone(st); },
    setPreset: setPreset, assign: assign, reset: resetView, choose: choose, swap: swap, drop: drop, slots: slotRects,
    open: function (v) { popOpen(v !== false); }, menu: function (k) { menuOpen(k); },
    info: function () {
      if (!lastPlan) return null;
      var r = {}; Object.keys(lastPlan.r).forEach(function (k) { var q = lastPlan.r[k]; r[k] = [q.l, q.t, q.l + q.w, q.t + q.h]; });
      return { preset: st.p, side: st.side, map: Object.assign({}, st.a[st.p]), eff: Object.assign({}, lastPlan.map), rects: r, max: lastPlan.mx, hidden: lastPlan.hidden.slice(),
        ring: ringOn ? Object.assign({}, ringOn) : null };
    }
  };
  // Satz der minimierten Mitschrift nur, solange gesprochen wird, und 8 s nach dem letzten Wort (Produktentscheidung 19.10.:
  // "Wenn gerade keine Texte gesprochen werden, soll die Zeile verschwinden. Und das Layout soll den Platz freigeben.")
  var tk = $('vh-tr-ticker'), liveT = 0;
  if (tk) new MutationObserver(function () {
    if (!tk.textContent.trim()) return;
    clearTimeout(liveT);
    liveT = setTimeout(function () { cls(WRAP, 'vh-tr-live', false); sig = ''; D.schedule(); }, 8000);
    if (!WRAP.classList.contains('vh-tr-live')) { cls(WRAP, 'vh-tr-live', true); sig = ''; D.schedule(); }
  }).observe(tk, { childList: true, characterData: true, subtree: true });
  var fm = $('vh-foot-menu');
  if (fm) new MutationObserver(function () { sig = ''; D.schedule(); }).observe(fm, { attributes: true, attributeFilter: ['hidden'] });
  // Inhalt der minimierten Mitschrift ändert seine Höhe (Takt-Pill, "CLI aktiv", Chips brechen um): neu legen
  if (window.ResizeObserver) {
    var ro = new ResizeObserver(function () { if (on()) { sig = ''; D.schedule(); } });
    ['vh-presence', 'vh-takt', 'vh-transport', 'vh-tr-ticker'].forEach(function (id) { var el = $(id); if (el) ro.observe(el); });
    // Chipzeile im Panel: Panel, Chips (auch angeheftet, wenn nur der Inhalt wächst) und Einladungsbox
    var rf = new ResizeObserver(presFitSoon);
    [WRAP, PRES, PRES && PRES.querySelector('.vh-pres-r'), BAN].forEach(function (el) { if (el) rf.observe(el); });
  }
  WRAP.addEventListener('transitionend', function (e) { if (e.target === WRAP) presFitSoon(); });
  D.schedule();
})();
