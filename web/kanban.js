/* Konto-Kanban im Call (K4, Produktentscheidung 23.10.2026, kanban-konto.md 18, Schnittstellen 9 und 10c).
   Stand kommt vom Worker (kanban_live.py) auf Topic delta.kanban, nur an den Owner:
     {op: "reset", cards, states} | {op: "upsert", card} | {op: "delete", nr}
   Karten tragen zusätzlich `history` (Verlauf, älteste Zeilen ggf. weg, `history_more` zählt sie).
   Panel #vh-opp-kanban und Knopf #btn-vh-kanban steuert voice.html (vhOppRender/vhOppSet, Größe vhPanSet,
   Standard groß); Lage in Slots dock.js/tiles.js wie alle Panels. Hier nur Inhalt.
   Aufbau: Abschnitt "Entscheidungen" getrennt links (Produktentscheidung 06.11.: "die Entscheidungen in den offenen Entscheidungen
   eingebettet"): oben das Entscheidungsboard des Calls selbst (decisions.js zeichnet in den festen Knoten vhKbDecHost,
   offene, darunter "Beantwortet (n)" zugeklappt), darunter "aus früheren Calls" die Karten der Gruppe decision und
   ungesehene Abschluss-Karten, deren Entscheidung nicht im Board des Calls steht (per decision_id); dann die Arbeitsspalten in Tabellen-Reihenfolge (Beauftragt, In Arbeit, Fertig in Grün).
   Verworfen und verwaist sind Markierungen. Eine Karte je Anordnung, gleiches Thema als aufklappbare Gruppe.
   Alle Texte sind fremde Inhalte: nur textContent, Links nur http(s), nie innerHTML, nie Log.
   Gezeichnet wird nur bei Änderung; Scroll-Lage der Spalten und aufgeklappte Teile bleiben erhalten. */
(function () {
  'use strict';
  var D = window.VH_I18N;
  if (D && D.de && D.en) {
    Object.assign(D.de, {
      'kb.old': '{n} Karten ohne Bewegung seit 7 Tagen ausgeblendet · zeigen', 'kb.oldHide': 'Ältere Karten ausblenden', 'kb.more': '{n} weitere zeigen · {m} ausgeblendet',
      'kb.title': 'Kanban', 'kb.btn': 'Kanban ein/aus', 'kb.cnt': '{n} Karten', 'kb.cnt1': '1 Karte', 'kb.wait': '{n} warten auf dich',
      'kb.decH': 'Entscheidungen', 'kb.decEarlier': 'aus früheren Calls ({n})', 'kb.full': 'Ganzes Kanban', 'kb.empty': 'keine Karten', 'kb.none': 'Noch keine Karten in diesem Konto.',
      'kb.st.beauftragt': 'Beauftragt', 'kb.st.in_arbeit': 'In Arbeit', 'kb.st.wartet': 'Wartet auf deine Entscheidung', 'kb.st.beendet': 'Fertig',
      'kb.mk.verworfen': 'verworfen', 'kb.mk.verwaist': 'verwaist', 'kb.mk.auto': 'automatisch', 'kb.mk.ohne_link': 'ohne Link',
      'kb.mk.aus_entscheidung': 'aus Entscheidung', 'kb.mk.neu': 'neu',
      'kb.pts': '{d} von {n}', 'kb.ptsAria': '{d} von {n} Punkten erledigt', 'kb.eta': 'ETA {t}',
      'kb.who': 'Zuständig', 'kb.nobody': 'niemand zugewiesen', 'kb.picked': 'gepickt {t}', 'kb.pickedBy': 'gepickt von {w} {t}',
      'kb.notPicked': 'noch nicht gepickt', 'kb.gone': 'weg, neu zuweisbar', 'kb.last': 'Stand', 'kb.proof': 'Beleg',
      'kb.pr': 'PR #{n}', 'kb.decRef': 'Entscheidung #{n}', 'kb.closed': 'abgehakt von {w} {t}',
      'kb.doneCard': 'Abschluss-Karte Nummer {n}', 'kb.dcUnseen': 'noch nicht gesehen', 'kb.dcSeen': 'gesehen',
      'kb.doneH': 'Arbeit abgeschlossen', 'kb.card': 'Karte #{n}', 'kb.decOpen': 'Nummer {n} beantworten', 'kb.decShow': 'Nummer {n} öffnen',
      'kb.decNo': 'Entscheidung #{n}', 'kb.decMissing': 'Frage wird auf dem Entscheidungsboard nachgepflegt',
      'kb.wording': 'Wortlaut', 'kb.history': 'Verlauf', 'kb.points': 'Punkte', 'kb.histMore': '{n} ältere Einträge nicht übertragen',
      'kb.wAria': 'Wortlaut zu Karte {n}', 'kb.hAria': 'Verlauf zu Karte {n}', 'kb.you': 'dein Satz',
      'kb.grp': 'Gleiches Thema · {n} Karten', 'kb.grpAria': 'Thema mit {n} Karten auf- oder zuklappen',
      'kb.h.created': 'angelegt', 'kb.h.picked': 'gepickt', 'kb.h.released': 'freigegeben', 'kb.h.reopened': 'wieder geöffnet',
      'kb.h.updated': 'Stand gemeldet', 'kb.h.point': 'Punkt erledigt', 'kb.h.reassigned': 'neu zugewiesen', 'kb.h.merged': 'zusammengeführt',
      'kb.h.closed': 'abgehakt', 'kb.h.decision_linked': 'Entscheidung verknüpft', 'kb.h.decision_answered': 'Entscheidung beantwortet',
      'kb.h.decision_revoked': 'Entscheidung widerrufen', 'kb.h.marked': 'markiert: {m}', 'kb.h.unmarked': 'Markierung weg: {m}',
      'kb.h.move': '{a} → {b}', 'kb.h.other': 'geändert'
    });
    Object.assign(D.en, {
      'kb.old': '{n} cards without activity for 7 days hidden · show', 'kb.oldHide': 'Hide older cards', 'kb.more': 'Show {n} more · {m} hidden',
      'kb.title': 'Kanban', 'kb.btn': 'Show/hide Kanban', 'kb.cnt': '{n} cards', 'kb.cnt1': '1 card', 'kb.wait': '{n} waiting for you',
      'kb.decH': 'Decisions', 'kb.decEarlier': 'from earlier calls ({n})', 'kb.full': 'Whole Kanban', 'kb.empty': 'no cards', 'kb.none': 'No cards in this account yet.',
      'kb.st.beauftragt': 'Assigned', 'kb.st.in_arbeit': 'In progress', 'kb.st.wartet': 'Waiting for your decision', 'kb.st.beendet': 'Done',
      'kb.mk.verworfen': 'discarded', 'kb.mk.verwaist': 'orphaned', 'kb.mk.auto': 'automatic', 'kb.mk.ohne_link': 'no link',
      'kb.mk.aus_entscheidung': 'from decision', 'kb.mk.neu': 'new',
      'kb.pts': '{d} of {n}', 'kb.ptsAria': '{d} of {n} points done', 'kb.eta': 'ETA {t}',
      'kb.who': 'Owner', 'kb.nobody': 'nobody assigned', 'kb.picked': 'picked {t}', 'kb.pickedBy': 'picked by {w} {t}',
      'kb.notPicked': 'not picked yet', 'kb.gone': 'gone, can be reassigned', 'kb.last': 'Status', 'kb.proof': 'Proof',
      'kb.pr': 'PR #{n}', 'kb.decRef': 'Decision #{n}', 'kb.closed': 'checked off by {w} {t}',
      'kb.doneCard': 'Completion card number {n}', 'kb.dcUnseen': 'not seen yet', 'kb.dcSeen': 'seen',
      'kb.doneH': 'Work completed', 'kb.card': 'Card #{n}', 'kb.decOpen': 'Answer number {n}', 'kb.decShow': 'Open number {n}',
      'kb.decNo': 'Decision #{n}', 'kb.decMissing': 'Question is being restored on the decision board',
      'kb.wording': 'Wording', 'kb.history': 'History', 'kb.points': 'Points', 'kb.histMore': '{n} older entries not transferred',
      'kb.wAria': 'Wording of card {n}', 'kb.hAria': 'History of card {n}', 'kb.you': 'your words',
      'kb.grp': 'Same topic · {n} cards', 'kb.grpAria': 'Expand or collapse topic with {n} cards',
      'kb.h.created': 'created', 'kb.h.picked': 'picked', 'kb.h.released': 'released', 'kb.h.reopened': 'reopened',
      'kb.h.updated': 'status reported', 'kb.h.point': 'point done', 'kb.h.reassigned': 'reassigned', 'kb.h.merged': 'merged',
      'kb.h.closed': 'checked off', 'kb.h.decision_linked': 'decision linked', 'kb.h.decision_answered': 'decision answered',
      'kb.h.decision_revoked': 'decision revoked', 'kb.h.marked': 'marked: {m}', 'kb.h.unmarked': 'mark removed: {m}',
      'kb.h.move': '{a} → {b}', 'kb.h.other': 'changed'
    });
  }
  var T = function (k, v) { try { return window.vhT ? window.vhT(k, v) : k; } catch (_) { return k; } };
  var Tq = function (k, v, dflt) { var s = T(k, v); return s === k ? dflt : s; };   // Schlüssel unbekannt: Server-Text
  var SEED = [{ key: 'beauftragt', group: 'work' }, { key: 'in_arbeit', group: 'work' },
    { key: 'wartet', group: 'decision' }, { key: 'beendet', group: 'final' }];
  var MARKS = ['neu', 'verwaist', 'verworfen', 'auto', 'ohne_link', 'aus_entscheidung'];

  var cards = new Map();   // nr -> Karte
  var states = SEED.slice();
  var has = false, ver = 0, drawn = -1, lastLang = '';
  // Nur aktuelle Karten (Produktentscheidung 08.12.: 1827 Karten, "Kanban zeigt nur aktuelle Karten"): ohne Bewegung seit
  // OLD_S ausgeblendet, sichtbar gezählt mit Knopf zum Einblenden; wartende Entscheidungen bleiben immer. Nur Ansicht.
  var OLD_S = 7 * 86400, showOld = false, oldN = 0;
  var KB_CAP = 30, capOf = {};   // Handy: Karten je Spalte, "weitere zeigen" erhöht um KB_CAP
  var isPhone = function () { return document.documentElement.classList.contains('vh-phone'); };
  var lastAt = function (c) { return Math.max(num(c.updated_at), num(c.last && c.last.at), num(c.picked && c.picked.at)); };
  var exp = {};            // nr -> {w: Wortlaut offen, h: Verlauf offen}
  var grpShut = {};        // Spalte + Thema -> zugeklappt
  var live = {}, liveSig = '', earlierN = 0;   // IDs im Entscheidungsboard des Calls (decisions.js), frühere Einträge
  var decOnly = false;      // Einzelspalte: nur der Abschnitt Entscheidungen (voice.html vhKbSingle)
  var decHost = null;      // fester Knoten des Abschnitts: decisions.js zeichnet hinein, übersteht das Neuzeichnen hier

  var panel = function () { return document.getElementById('vh-opp-kanban'); };
  var el = function (tag, cls, txt) { var e = document.createElement(tag); if (cls) e.className = cls; if (txt != null) e.textContent = String(txt); return e; };
  var num = function (v) { var n = Number(v); return isFinite(n) ? n : 0; };
  var str = function (v) { return typeof v === 'string' ? v : v == null ? '' : String(v); };
  var lang = function () { return window.VH_LANG === 'en' ? 'en-GB' : 'de-DE'; };
  // Uhrzeit heute, sonst Wochentag und Datum (wie die Kontoseite im Mockup: "Di 20.10.")
  // Formatierer je Sprache einmal anlegen: toLocale*String baut bei jedem Aufruf einen neuen, das kostete beim
  // Öffnen eines vollen Boards (300 Karten, mehrere Zeiten je Karte) rund ein Drittel der Zeichenzeit (Produktentscheidung 08.12.)
  var fmt = {};
  function fmtFor(kind) {
    var L = lang(), k = L + kind;
    if (!fmt[k]) fmt[k] = new Intl.DateTimeFormat(L, kind === 't' ? { hour: '2-digit', minute: '2-digit' }
      : { weekday: 'short', day: '2-digit', month: '2-digit' });
    return fmt[k];
  }
  function when(at) {
    var t = num(at); if (!t) return '';
    var d = new Date(t * 1000), now = new Date();
    return fmtFor(d.toDateString() === now.toDateString() ? 't' : 'd').format(d);
  }
  function stLabel(key) {
    var s = states.filter(function (x) { return x.key === key; })[0];
    return Tq('kb.st.' + key, null, (s && s.label) || key);
  }
  var safeUrl = function (u) { u = str(u).trim(); return /^https?:\/\/[^\s]+$/i.test(u) ? u : null; };

  // ── Daten ────────────────────────────────────────────────────────────────
  function put(c) {
    if (!c || typeof c !== 'object' || !isFinite(Number(c.nr))) return;
    cards.set(Number(c.nr), c);
  }
  window.vhKbOnPacket = function (o) {
    if (!o || typeof o !== 'object') return;
    if (o.op === 'reset') {
      cards.clear();
      if (Array.isArray(o.states) && o.states.length) {
        states = o.states.filter(function (s) { return s && typeof s.key === 'string'; })
          .map(function (s) { return { key: s.key, label: str(s.label), group: str(s.group) }; });
      }
      (Array.isArray(o.cards) ? o.cards : []).forEach(put);
      var first = !has; has = true; ver++;
      if (first) ctxRender();
    } else if (o.op === 'upsert') { put(o.card); has = true; ver++; }
    else if (o.op === 'delete') { cards.delete(Number(o.nr)); ver++; }
    else return;
    draw();
    lbSync();
  };
  var ctxRender = function () { try { if (window.vhKbCtx && window.vhKbCtx.render) window.vhKbCtx.render(); } catch (_) {} };
  window.vhKbHas = function () { return has; };
  window.vhKbWaitN = function () { var n = 0; cards.forEach(function (c) { if (isWait(c)) n++; }); return n; };
  window.vhKbSync = function () { draw(); };
  window.vhKbRedraw = function () { ver++; draw(); };
  window.vhKbCards = function () { return Array.from(cards.values()); };   // Tests, Diagnose
  if (window.vhGoals) window.vhGoals.src('kanban', function () { return Array.from(cards.values()).map(function (c) { return c.goal; }); });
  document.addEventListener('vh:lang', function () { ver++; draw(); });

  var grpOf = function (key) { var s = states.filter(function (x) { return x.key === key; })[0]; return s ? s.group : (key === 'wartet' ? 'decision' : 'work'); };
  var isWait = function (c) { return grpOf(c.state) === 'decision' && (c.marks || []).indexOf('verworfen') < 0; };
  var dcUnseen = function (c) { return !!(c.done_card && c.done_card.state === 'unseen' && num(c.done_card.number)); };

  // ── Entscheidungs-Panel: zur Frage springen (beantwortet wird nur dort, mit Countdown) ──
  function jump(id, n) {
    var hb = window.vhKbDecHost ? window.vhKbDecHost() : null;
    if (hb) {   // Inhaber: die Frage steht im Abschnitt Entscheidungen hier
      try { if (window.vhDecRevealId) window.vhDecRevealId(id); } catch (_) {}
      setTimeout(function () { flash(hb, id, n); }, 120);
      return;
    }
    try {
      // Kanban groß: Entscheidungen groß davor (immer nur eines groß); sonst einfach öffnen
      var big = window.vhPanMax && window.vhPanMax() === 'kanban';
      if (window.vhOppSet) window.vhOppSet('dec', true);
      if (big && window.vhPanSet) window.vhPanSet('dec', 'expanded');
    } catch (_) {}
    setTimeout(function () { flash(document.getElementById('vh-opp-dec'), id, n); }, 120);
  }
  function flash(pd, id, n) {
    if (!pd) return;
    var it = null;
    pd.querySelectorAll('.vh-dec-it').forEach(function (e) { if (!it && (e.dataset.id === id)) it = e; });
    if (!it) pd.querySelectorAll('.vh-dec-it').forEach(function (e) { if (!it && n && (e.querySelector('.vh-dec-no') || {}).textContent === '#' + n) it = e; });
    if (!it) return;
    try { it.scrollIntoView({ block: 'nearest' }); } catch (_) {}
    it.classList.add('vh-kb-flash');
    setTimeout(function () { it.classList.remove('vh-kb-flash'); }, 1600);
  }

  // ── Zeichnen ─────────────────────────────────────────────────────────────
  function pill(cls, txt) { return el('span', 'vh-kb-mk ' + cls, txt); }
  function toggle(nr, which, label, aria, region) {
    var on = !!(exp[nr] && exp[nr][which]);
    var b = el('button', 'vh-kb-tg' + (on ? ' on' : ''));
    b.type = 'button'; b.setAttribute('aria-expanded', String(on)); b.setAttribute('aria-controls', region);
    b.setAttribute('aria-label', aria); b.dataset.kbf = nr + ':' + which;
    b.innerHTML = '<svg viewBox="0 0 12 12" aria-hidden="true" focusable="false"><path d="m4 2.5 3.5 3.5L4 9.5"/></svg>';
    b.appendChild(el('span', null, label));
    b.addEventListener('click', function (e) {
      e.stopPropagation();
      exp[nr] = exp[nr] || {}; exp[nr][which] = !exp[nr][which]; ver++; draw();
    });
    return b;
  }
  function proofEl(p) {
    if (!p || typeof p !== 'object') return null;
    var box = el('div', 'vh-kb-prf'), v = str(p.value), u = safeUrl(v), k = str(p.kind);
    box.appendChild(el('span', 'vh-kb-k', T('kb.proof')));
    var val;
    if ((k === 'url' || k === 'live') && u) {
      val = el('a', 'vh-kb-v', (k === 'live' ? 'live: ' : '') + u.replace(/^https?:\/\//i, ''));
      val.href = u; val.target = '_blank'; val.rel = 'noopener noreferrer';
      try { if (new URL(u, location.href).origin === location.origin) { val.rel = 'noopener'; val.referrerPolicy = 'origin'; } } catch (_) {} // eigene Seite: nur Origin als Referer (Funnel PR B, wie linkify.js)
    } else if (k === 'pr' && /^\d+$/.test(v)) val = el('span', 'vh-kb-v', T('kb.pr', { n: v }));
    else if (k === 'decision' && /^\d+$/.test(v)) val = el('span', 'vh-kb-v', T('kb.decRef', { n: v }));
    else val = el('span', 'vh-kb-v', v);
    box.appendChild(val);
    if (p.at) box.appendChild(el('span', 'vh-kb-tm', when(p.at)));
    return box;
  }
  function histText(h) {
    var a = str(h.action), m = str(h.note);
    if (a === 'marked' || a === 'unmarked') return T('kb.h.' + a, { m: Tq('kb.mk.' + m, null, m) });
    if (a === 'created') return T('kb.h.created') + (h.to ? ' · ' + stLabel(h.to) : '');
    if (h.from && h.to && h.from !== h.to && (a === 'state' || a === 'moved' || a === 'proof' || !Tq('kb.h.' + a, null, ''))) {
      return T('kb.h.move', { a: stLabel(h.from), b: stLabel(h.to) });
    }
    return Tq('kb.h.' + a, null, T('kb.h.other'));
  }
  function history(c, box) {
    var hs = Array.isArray(c.history) ? c.history : null;
    if (num(c.history_more) > 0) box.appendChild(el('div', 'vh-kb-hmore', T('kb.histMore', { n: num(c.history_more) })));
    var ul = el('ul', 'vh-kb-hist');
    var row = function (at, txt, by, note) {
      var li = el('li'); li.appendChild(el('span', 'vh-kb-tm', when(at)));
      var tx = el('span', 'vh-kb-ht', txt + (by ? ' · ' + by : '')); li.appendChild(tx);
      if (note) li.appendChild(el('span', 'vh-kb-hn', note));
      ul.appendChild(li);
    };
    if (hs) {
      hs.forEach(function (h) {
        if (!h || typeof h !== 'object') return;
        var a = str(h.action), note = (a === 'marked' || a === 'unmarked') ? '' : str(h.note);
        row(h.at, histText(h), str(h.by), note);
      });
    } else {   // ohne Verlauf vom Server: was die Karte selbst trägt
      if (c.picked) row(c.picked.at, T('kb.h.picked'), str(c.picked.by_label), '');
      if (c.last) row(c.last.at, T('kb.h.updated'), str(c.last.by_label), str(c.last.text));
      if (c.closed) row(c.closed.at, T('kb.h.closed'), str(c.closed.answered_by_label), '');
    }
    if (ul.firstChild) box.appendChild(ul);
  }
  function points(c, box) {
    var ps = Array.isArray(c.points) ? c.points : [];
    if (!ps.length) return;
    box.appendChild(el('div', 'vh-kb-sub', T('kb.points')));
    var ul = el('ul', 'vh-kb-pts-l');
    ps.forEach(function (p) {
      if (!p || typeof p !== 'object') return;
      var li = el('li', p.done ? 'done' : '', str(p.text));
      if (p.done && p.proof) { var pf = proofEl(p.proof); if (pf) li.appendChild(pf); }
      ul.appendChild(li);
    });
    box.appendChild(ul);
  }
  function decList(c, box) {
    (Array.isArray(c.decisions) ? c.decisions : []).forEach(function (d) {
      if (!d || (d.state !== 'open' && d.state !== 'unseen') || live[str(d.id)]) return;   // steht im Board des Calls
      var row = el('div', 'vh-kb-dec');
      var hd = el('div', 'vh-kb-ch');
      hd.appendChild(el('span', 'vh-kb-nr', T('kb.decNo', { n: num(d.number) })));
      row.appendChild(hd);
      if (d.question) row.appendChild(el('div', 'vh-kb-q', str(d.question)));
      var b = el('button', 'vh-kb-btn', T('kb.decOpen', { n: num(d.number) }));
      b.type = 'button';
      b.addEventListener('click', function (e) { e.stopPropagation(); jump(str(d.id), num(d.number)); });
      row.appendChild(b);
      box.appendChild(row);
    });
    if (isWait(c) && !num(c.open_decisions)) box.appendChild(el('div', 'vh-kb-m vh-kb-warm', T('kb.decMissing')));
  }
  // full: Großansicht (Lightbox): Wortlaut, Punkte und Verlauf immer offen, keine Aufklapp-Knöpfe
  function card(c, where, full) {
    var nr = Number(c.nr), marks = Array.isArray(c.marks) ? c.marks : [];
    var fin = grpOf(c.state) === 'final';
    var cls = 'vh-kb-card' + (marks.indexOf('verwaist') >= 0 ? ' orph' : '') + (marks.indexOf('verworfen') >= 0 ? ' disc' : '')
      + (where === 'dec' ? ' wait' : '') + (fin ? ' fin' : '');
    var a = el('article', cls); a.dataset.nr = String(nr);
    // Kopf: Nummer, Markierungen, Punkte, rechts ETA bzw. Zeit
    var hd = el('div', 'vh-kb-ch');
    hd.appendChild(el('span', 'vh-kb-nr', '#' + nr));
    MARKS.forEach(function (m) { if (marks.indexOf(m) >= 0) hd.appendChild(pill('mk-' + m, T('kb.mk.' + m))); });
    var ps = Array.isArray(c.points) ? c.points : [];
    if (ps.length > 1 || (ps.length === 1 && ps[0] && ps[0].text !== c.title)) {
      var dn = ps.filter(function (p) { return p && p.done; }).length;
      var pp = pill('mk-pts', T('kb.pts', { d: dn, n: ps.length })); pp.setAttribute('aria-label', T('kb.ptsAria', { d: dn, n: ps.length }));
      hd.appendChild(pp);
    }
    var right = c.eta && !fin ? T('kb.eta', { t: str(c.eta) }) : when(c.updated_at);
    if (right) hd.appendChild(el('span', 'vh-kb-r', right));
    a.appendChild(hd);
    a.appendChild(el('div', 'vh-kb-t', str(c.title)));
    if (window.vhGoals && window.vhGoals.grouping() && !window.vhGoals.norm(c.goal)) a.appendChild(window.vhGoals.assignBtn('card', nr, '#' + nr));   // "Ohne Ziel": Ziel zuordnen
    // Zuständig und Pick
    var who = el('div', 'vh-kb-m');
    var as = c.assignee, pk = c.picked;
    if (as && as.label) {
      var nm = el('span', 'vh-kb-who' + (marks.indexOf('verwaist') >= 0 ? ' stale' : ''));
      nm.appendChild(el('span', 'vh-kb-dot')); nm.appendChild(document.createTextNode(str(as.label)));
      who.appendChild(nm);
    } else if (!pk) who.appendChild(el('span', 'vh-kb-dim', T('kb.nobody')));
    if (pk) {
      var pt = pk.by_label && (!as || pk.by_label !== as.label) ? T('kb.pickedBy', { w: str(pk.by_label), t: when(pk.at) }) : T('kb.picked', { t: when(pk.at) });
      who.appendChild(el('span', 'vh-kb-dim', (who.firstChild ? ' · ' : '') + pt));
    } else if (as && as.label && !fin) who.appendChild(el('span', 'vh-kb-dim', ' · ' + T('kb.notPicked')));
    if (marks.indexOf('verwaist') >= 0) who.appendChild(el('span', 'vh-kb-stale', ' · ' + T('kb.gone')));
    a.appendChild(who);
    if (c.last && c.last.text && !fin) {
      var ls = el('div', 'vh-kb-m');
      ls.appendChild(el('span', 'vh-kb-lt', str(c.last.text)));
      if (c.last.at) ls.appendChild(el('span', 'vh-kb-tm', ' ' + when(c.last.at)));
      a.appendChild(ls);
    }
    if (fin) { var pf = proofEl(c.proof); if (pf) a.appendChild(pf); }
    if (c.closed) a.appendChild(el('div', 'vh-kb-m vh-kb-ok', T('kb.closed', { w: str(c.closed.answered_by_label || ''), t: when(c.closed.at) })));
    if (where === 'dec') decList(c, a);
    // Abschluss-Karte (Teil 7): Verknüpfung, Klick springt aufs Entscheidungsboard
    if (c.done_card && num(c.done_card.number)) {
      var dc = el('button', 'vh-kb-link', T('kb.doneCard', { n: num(c.done_card.number) }) + ' · '
        + T(c.done_card.state === 'unseen' ? 'kb.dcUnseen' : 'kb.dcSeen'));
      dc.type = 'button';
      dc.addEventListener('click', function (e) { e.stopPropagation(); jump(str(c.done_card.decision_id), num(c.done_card.number)); });
      a.appendChild(dc);
    }
    // Aufklappbar: Inhabers Wortlaut, Verlauf (mit Punkten)
    var src = c.source && c.source.wording ? c.source : null;
    var tgs = el('div', 'vh-kb-tgs'), wid = 'vh-kb-w-' + nr, hid = 'vh-kb-h-' + nr;
    if (!full) {
      if (src) tgs.appendChild(toggle(nr, 'w', T('kb.wording'), T('kb.wAria', { n: nr }), wid));
      tgs.appendChild(toggle(nr, 'h', T('kb.history'), T('kb.hAria', { n: nr }), hid));
      a.appendChild(tgs);
      // Klick auf die Karte (nicht auf Knopf/Link): Großansicht (Produktentscheidung 06.11.: "im Detail lesen")
      a.addEventListener('click', function (e) {
        if (e.target && e.target.closest && e.target.closest('button, a, input, select, textarea')) return;
        try { var sel = window.getSelection && window.getSelection(); if (sel && String(sel) && a.contains(sel.anchorNode)) return; } catch (_) {}
        show(nr);
      });
    }
    if (full) { wid += '-lb'; hid += '-lb'; }
    if (src && (full || (exp[nr] && exp[nr].w))) {
      var q = el('blockquote', 'vh-kb-src'); q.id = wid;
      q.appendChild(el('div', 'vh-kb-qt', '„' + str(src.wording) + '“'));
      if (src.at) q.appendChild(el('div', 'vh-kb-tm', T('kb.you') + ' · ' + when(src.at)));
      a.appendChild(q);
    }
    if (full || (exp[nr] && exp[nr].h)) {
      var hb = el('div', 'vh-kb-det'); hb.id = hid;
      points(c, hb);
      history(c, hb);
      a.appendChild(hb);
    }
    try { if (window.vhLinkifyNode) window.vhLinkifyNode(a); } catch (_) {}   // http(s)-Links klickbar, neuer Tab (linkify.js)
    return a;
  }
  // ── Großansicht einer Karte (Lightbox von voice.html, wie Karten aus show) ───
  var lbKey = function (nr) { return 'kb:' + nr; };
  var shownNr = null;
  function lbSpec(nr) {
    return {
      key: lbKey(nr), kind: 'kanban',
      title: T('kb.card', { n: nr }),   // Titel steht groß in der Karte selbst
      time: function () { var c = cards.get(nr); return c ? stLabel(c.state) : ''; }(),
      build: function () {
        var c = cards.get(nr); if (!c) return null;
        var a = card(c, grpOf(c.state) === 'decision' ? 'dec' : 'work', true);
        a.classList.add('vh-kb-full');
        return a;
      }
    };
  }
  function show(nr) {
    nr = Number(nr);
    if (!has || !cards.has(nr) || !window.vhLightboxShow) return false;
    shownNr = nr;
    return window.vhLightboxShow(lbSpec(nr));
  }
  function lbSync() {   // offene Großansicht folgt dem Stand (Karte geändert bzw. weg)
    if (shownNr == null || !window.vhLightboxExt) return;
    if (!window.vhLightboxExt(lbKey(shownNr))) { shownNr = null; return; }
    if (!cards.has(shownNr)) { shownNr = null; if (window.vhLightboxClose) window.vhLightboxClose(); return; }
    window.vhLightboxShow(lbSpec(shownNr));
  }
  window.vhKbShow = show;   // Klick auf eine Karte, Delta (delta.ui window kanban + card): nur Ansicht
  function doneItem(c) {   // ungesehene Abschluss-Karte im Entscheidungsbereich (zählt nicht als offen)
    var a = el('article', 'vh-kb-card fin vh-kb-dc'); a.dataset.dc = String(c.nr);
    var hd = el('div', 'vh-kb-ch');
    hd.appendChild(pill('mk-done', T('kb.doneH')));
    hd.appendChild(el('span', 'vh-kb-nr', '#' + num(c.done_card.number)));
    hd.appendChild(el('span', 'vh-kb-r', T('kb.card', { n: c.nr })));
    a.appendChild(hd);
    a.appendChild(el('div', 'vh-kb-t', str(c.title)));
    var b = el('button', 'vh-kb-btn', T('kb.decShow', { n: num(c.done_card.number) }));
    b.type = 'button';
    b.addEventListener('click', function (e) { e.stopPropagation(); jump(str(c.done_card.decision_id), num(c.done_card.number)); });
    a.appendChild(b);
    try { if (window.vhLinkifyNode) window.vhLinkifyNode(a); } catch (_) {}
    return a;
  }
  // Karten einer Spalte, gleiches Thema (topic_key, mindestens zwei) als aufklappbare Gruppe
  // bud (Handy-Deckel): { left: Karten, die noch gezeichnet werden, hidden: übersprungene }. Erst gruppieren, dann
  // kürzen (Review Team 10.12.): Gruppen-Köpfe zählen immer alle Karten des Themas, gekürzt wird innerhalb der Gruppe.
  function fill(list, arr, colKey, where, bud) {
    var gg = window.vhGoals && window.vhGoals.grouping() ? window.vhGoals : null;   // Ziele (goals.js, Beta, nur Inhaber)
    if (gg) {
      gg.group(arr, function (c) { return c.goal; }).forEach(function (G) {
        if (bud && bud.left <= 0) { bud.hidden += G.items.length; return; }
        list.appendChild(gg.head(G.nr)); fillPlain(list, G.items, colKey, where, bud);
      });
      return;
    }
    fillPlain(list, arr, colKey, where, bud);
  }
  function fillPlain(list, arr, colKey, where, bud) {
    var by = {};
    arr.forEach(function (c) { var k = str(c.topic_key); if (k) (by[k] = by[k] || []).push(c); });
    var done = {};
    arr.forEach(function (c) {
      var k = str(c.topic_key), g = k && by[k] && by[k].length > 1 ? by[k] : null;
      if (!g) {
        if (bud && bud.left <= 0) { bud.hidden++; return; }
        list.appendChild(card(c, where)); if (bud) bud.left--; return;
      }
      if (done[k]) return; done[k] = true;
      if (bud && bud.left <= 0) { bud.hidden += g.length; return; }
      var gk = colKey + '\t' + k, shut = !!grpShut[gk];
      var box = el('div', 'vh-kb-grp');
      var hb = el('button', 'vh-kb-gh' + (shut ? '' : ' on')); hb.type = 'button';
      hb.setAttribute('aria-expanded', String(!shut)); hb.setAttribute('aria-label', T('kb.grpAria', { n: g.length }));
      hb.dataset.kbf = 'g:' + gk;
      hb.innerHTML = '<svg viewBox="0 0 12 12" aria-hidden="true" focusable="false"><path d="m4 2.5 3.5 3.5L4 9.5"/></svg>';
      hb.appendChild(el('span', null, T('kb.grp', { n: g.length })));
      hb.addEventListener('click', function (e) { e.stopPropagation(); grpShut[gk] = !grpShut[gk]; ver++; draw(); });
      box.appendChild(hb);
      if (shut) { var t = el('div', 'vh-kb-gt', str(g[0].title)); box.appendChild(t); if (bud) bud.left--; }
      else g.forEach(function (x) {
        if (bud && bud.left <= 0) { bud.hidden++; return; }
        box.appendChild(card(x, where)); if (bud) bud.left--;
      });
      list.appendChild(box);
    });
  }
  function col(key, title, cls, arr, extra, where) {
    var c = el('section', 'vh-kb-col ' + cls); c.dataset.col = key;
    var h = el('header');
    h.appendChild(el('h3', null, title));
    h.appendChild(el('span', 'vh-kb-n', String(arr.length)));
    c.appendChild(h);
    var list = el('div', 'vh-kb-list'); list.dataset.col = key;
    // Handy: je Spalte zuerst KB_CAP Karten, darunter "n weitere zeigen" mit Zahl (keine stillen Caps). Ein volles Board
    // (1500 Karten, 27 000 Knoten) blockierte beim Öffnen 0,5 s und mehr, im Handy-Layout B ist das Kanban dauernd offen.
    var cap = isPhone() ? (capOf[key] || KB_CAP) : Infinity, bud = cap < arr.length ? { left: cap, hidden: 0 } : null;
    fill(list, arr, key, where, bud);
    if (bud && bud.hidden > 0) {
      var rest = bud.hidden;
      var mb = el('button', 'vh-kb-btn vh-kb-moreb', T('kb.more', { n: Math.min(KB_CAP, rest), m: rest })); mb.type = 'button'; mb.dataset.kbf = 'more:' + key;
      mb.addEventListener('click', function (e) { e.stopPropagation(); capOf[key] = cap + KB_CAP; ver++; draw(); });
      list.appendChild(mb);
    }
    (extra || []).forEach(function (e) { list.appendChild(e); });
    if (!list.firstChild) list.appendChild(el('div', 'vh-kb-empty', T('kb.empty')));
    c.appendChild(list);
    return c;
  }
  // ── Abschnitt Entscheidungen ──────────────────────────────────────────────
  function dechost() {
    if (decHost) return decHost;
    decHost = el('div', 'vh-kb-dech'); decHost.id = 'vh-kb-dech';
    // Klick auf eine Entscheidung (nicht auf Knopf, Feld, Link, Sektionskopf): Großansicht wie die Kanban-Karten
    decHost.addEventListener('click', function (e) {
      var t = e.target;
      if (!t || !t.closest || t.closest('button, a, input, select, textarea, form, [data-sec]')) return;
      var it = t.closest('.vh-dec-it'); if (!it || !decHost.contains(it) || !it.dataset.id) return;
      try { var sel = window.getSelection && window.getSelection(); if (sel && String(sel) && it.contains(sel.anchorNode)) return; } catch (_) {}
      if (window.vhDecShow) window.vhDecShow(it.dataset.id);
    });
    return decHost;
  }
  // decisions.js zeichnet hier hinein, solange das Kanban des Inhabers offen ist (sonst null: Panel wie bisher)
  // Nur wenn der Abschnitt wirklich zu sehen ist (live 06.11.: Inhaber sah keine einzige Entscheidung): Panel offen und
  // gerendert, nicht minimiert, nicht von einer Kachel verdeckt (visibility); sonst null -> voice.html zeigt das Panel
  window.vhKbDecHost = function () {
    var p = panel();
    if (!has || !decHost || !p || p.hidden || !p.contains(decHost) || p.classList.contains('vh-pan-min')) return null;
    if (!decHost.getClientRects().length) return null;
    try { if (getComputedStyle(decHost).visibility === 'hidden') return null; } catch (_) {}
    return decHost;
  };
  var decN = function () { var n = 0; try { n = window.vhDecOpenN ? window.vhDecOpenN() : 0; } catch (_) {} return n + earlierN; };
  // Karte der Gruppe decision gehört nach "aus früheren Calls", wenn eine ihrer offenen Fragen nicht im Board des Calls steht
  var earlier = function (c) {
    var ds = (Array.isArray(c.decisions) ? c.decisions : []).filter(function (d) { return d && (d.state === 'open' || d.state === 'unseen'); });
    return !ds.length || ds.some(function (d) { return !live[str(d.id)]; });
  };
  function decCol(waits, dcs, decKeys) {
    var c = el('section', 'vh-kb-col vh-kb-dec-col'); c.dataset.col = 'dec';
    var h = el('header');
    h.appendChild(el('h3', null, T('kb.decH')));
    h.appendChild(el('span', 'vh-kb-n', String(decN())));
    c.appendChild(h);
    c.appendChild(el('div', 'vh-kb-colsub', decKeys.map(stLabel).join(', ')));
    var list = el('div', 'vh-kb-list'); list.dataset.col = 'dec';
    list.appendChild(dechost());
    if (waits.length || dcs.length) {
      list.appendChild(el('div', 'vh-kb-sub vh-kb-earlier', T('kb.decEarlier', { n: waits.length + dcs.length })));
      fill(list, waits, 'dec', 'dec');
      dcs.forEach(function (e) { list.appendChild(e); });
    }
    c.appendChild(list);
    return c;
  }
  window.vhKbDecOnly = function (on) { on = !!on; if (on === decOnly) return; decOnly = on; ver++; draw(); };
  window.vhKbDecOnlyIs = function () { return decOnly; };
  // Entscheidungen im Blick (voice.html: neue offene Entscheidung, Knopf/Tab Entscheidungen): Abschnitt ist die erste Spalte
  window.vhKbDecFocus = function () {
    draw();
    var p = panel(), row = p && p.querySelector('.vh-kb');
    if (row) row.scrollLeft = 0;
  };
  var order = function (a, b) {
    var da = (a.marks || []).indexOf('verworfen') >= 0 ? 1 : 0, db = (b.marks || []).indexOf('verworfen') >= 0 ? 1 : 0;
    if (da !== db) return da - db;
    return num(b.updated_at) - num(a.updated_at) || num(b.nr) - num(a.nr);
  };
  function draw() {
    var p = panel(); if (!p) return;
    var L = window.VH_LANG || '';
    if (L !== lastLang) { lastLang = L; drawn = -1; }
    var cnt = p.querySelector('.vh-kb-cnt'), allRaw = Array.from(cards.values());
    var waitN = allRaw.filter(isWait).length;   // Knopf-Zahl: alle wartenden, unabhängig vom Fokus
    var all = window.vhFocusCard ? allRaw.filter(window.vhFocusCard) : allRaw;   // Fokus (voice.html): Karten des Projekts/der Session
    var cut = Date.now() / 1000 - OLD_S, nOld = 0;
    all = all.filter(function (c) { var at = lastAt(c), old = !isWait(c) && at > 0 && at < cut; if (old) nOld++; return showOld || !old; });
    if (nOld !== oldN) { oldN = nOld; ver++; }
    if (cnt) {
      var wn = all.filter(isWait).length, t = (all.length === 1 ? T('kb.cnt1') : T('kb.cnt', { n: all.length })) + (wn ? ' · ' + T('kb.wait', { n: wn }) : '');
      if (cnt.textContent !== t) cnt.textContent = t;
      cnt.hidden = !has;
    }
    var bn = document.querySelector('#btn-vh-kanban .vh-kb-bn');
    if (bn) { var bt = waitN ? String(waitN) : ''; if (bn.textContent !== bt) bn.textContent = bt; bn.hidden = !waitN; }
    // Board des Calls geändert (andere IDs): frühere Einträge neu abgleichen; Zahl im Abschnittskopf laufend
    var ids = window.vhDecIds ? window.vhDecIds() : [], sg = ids.join('\n');
    if (sg !== liveSig) { liveSig = sg; live = {}; ids.forEach(function (i) { live[i] = true; }); ver++; }
    var dn = p.querySelector('.vh-kb-dec-col > header .vh-kb-n');
    if (dn) { var dt = String(decN()); if (dn.textContent !== dt) dn.textContent = dt; }
    if (p.hidden || drawn === ver) return;
    drawn = ver;
    var body = p.querySelector('.vh-opp-body'); if (!body) return;
    // Lage merken: Scroll je Spalte, Zeile, Fokus
    var sc = {}, row0 = body.querySelector('.vh-kb'), sx = row0 ? row0.scrollLeft : 0;
    body.querySelectorAll('.vh-kb-list').forEach(function (l) { sc[l.dataset.col] = l.scrollTop; });
    var fa = document.activeElement, fk = fa && body.contains(fa) && fa.dataset ? fa.dataset.kbf : null;
    var dfa = fa && decHost && decHost.contains(fa) ? fa : null;   // Fokus im Entscheidungsboard (z. B. eigene Antwort)
    body.textContent = '';
    var row = el('div', 'vh-kb');
    // Offene Entscheidungen (getrennt), dann Arbeitsspalten in Tabellen-Reihenfolge
    var decKeys = states.filter(function (s) { return s.group === 'decision'; }).map(function (s) { return s.key; });
    var waits = all.filter(function (c) { return decKeys.indexOf(c.state) >= 0 && earlier(c); }).sort(order);
    var dcs = all.filter(function (c) { return dcUnseen(c) && !live[str(c.done_card.decision_id)]; }).sort(order).map(doneItem);
    earlierN = waits.length + dcs.length;
    row.appendChild(decCol(waits, dcs, decKeys));
    p.classList.toggle('vh-kb-deconly', decOnly);
    if (decOnly) {   // Einzelspalte: Knopf zur vollen Ansicht, sonst nichts
      var fb = el('button', 'vh-kb-btn vh-kb-fullb', T('kb.full')); fb.type = 'button'; fb.dataset.kbf = 'full';
      fb.addEventListener('click', function (e) { e.stopPropagation(); if (window.vhKbSingle) window.vhKbSingle(false); else window.vhKbDecOnly(false); });
      body.appendChild(fb);
      body.appendChild(row);
      finish(body, row, sx, sc, fk, dfa);
      return;
    }
    var known = {};
    states.forEach(function (s) {
      known[s.key] = true;
      if (s.group === 'decision') return;
      var arr = all.filter(function (c) { return c.state === s.key; }).sort(order);
      row.appendChild(col(s.key, stLabel(s.key), s.group === 'final' ? 'vh-kb-fin-col' : '', arr, null, 'work'));
    });
    // unbekannter Zustand ohne Tabellenzeile: eigene Spalte mit dem Schlüssel (erweiterbar, nichts geht verloren)
    all.forEach(function (c) { if (!known[c.state]) known[c.state] = 'x'; });
    Object.keys(known).forEach(function (k) {
      if (known[k] !== 'x') return;
      row.appendChild(col(k, stLabel(k), '', all.filter(function (c) { return c.state === k; }).sort(order), null, 'work'));
    });
    body.appendChild(row);
    if (!all.length && !oldN) body.insertBefore(el('div', 'vh-kb-none', T('kb.none')), row);
    if (oldN) {   // ausgeblendete Karten nie still: Zahl und Knopf vor den Spalten
      var ob = el('button', 'vh-kb-btn vh-kb-oldb', showOld ? T('kb.oldHide') : T('kb.old', { n: oldN })); ob.type = 'button'; ob.dataset.kbf = 'old';
      ob.addEventListener('click', function (e) { e.stopPropagation(); showOld = !showOld; ver++; draw(); });
      body.insertBefore(ob, row);
    }
    finish(body, row, sx, sc, fk, dfa);
  }
  function finish(body, row, sx, sc, fk, dfa) {
    row.scrollLeft = sx;
    body.querySelectorAll('.vh-kb-list').forEach(function (l) { if (sc[l.dataset.col]) l.scrollTop = sc[l.dataset.col]; });
    if (fk) { var f = body.querySelector('[data-kbf="' + (window.CSS && CSS.escape ? CSS.escape(fk) : fk) + '"]'); if (f) try { f.focus({ preventScroll: true }); } catch (_) {} }
    if (dfa && decHost.contains(dfa) && document.activeElement !== dfa && window.vhDecRefocus) window.vhDecRefocus(function () { dfa.focus({ preventScroll: true }); });
    if (window.vhDecSync) window.vhDecSync();
  }
})();
