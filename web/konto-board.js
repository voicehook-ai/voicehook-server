/* Kontoseite, Tab "Kanban" (K5, Plan docs/design/kanban-konto.md Abschnitte 14, 18, 19, 22, 28;
   Format docs/design/kanban-schnittstellen.md; Mockup docs/design/kanban-konto-mockup.html A und D).
   Endpunkte: apps/agent/kanban_routes.py (Konto-Anmeldung, X-Wallet-Token wie konto.js).
   Spalten aus GET /api/account/kanban `states` (erweiterbar: neue Zustände werden eigene Spalten),
   links der Bereich "Offene Entscheidungen" (beantwortbar, Herkunft owner/click). Zustand
   `beendet` heißt "Fertig" (Label vom Server) und ist grün (--vh-ok). Karten mit gleichem Thema
   (topic_key) und gleichem Zuständigen stehen als aufklappbare Gruppe zusammen.
   Keine Gesprächsinhalte in der Konsole; alle Texte sind Daten (esc), nie HTML. */
(function () {
  'use strict';
  var TOKEN_KEY = 'vh-wallet-v1';
  var $ = function (id) { return document.getElementById(id); };
  var view = $('view-kanban');
  if (!view) return;

  var LANG = document.documentElement.lang === 'en' ? 'en' : 'de';
  var EN = {
    'Kanban': 'Kanban', 'Aktualisieren': 'Refresh', 'Agenten-Schlüssel': 'Agent keys', 'Schlüssel erzeugen': 'Create key',
    'Gespeichert im Konto': 'Stored in your account', 'Alle Karten löschen': 'Delete all cards', 'Filter': 'Filter', 'Spalte': 'Column',
    'Name des Agenten': 'Agent name', 'Kontobereiche': 'Account sections',
    'Alle': 'All', 'verwaist': 'orphaned', 'verworfen': 'discarded', 'neu': 'new', 'ohne Link': 'no link', 'aus Entscheidung': 'from decision', 'automatisch': 'automatic',
    'Offene Entscheidungen': 'Open decisions', 'Entscheidungen': 'Decisions', 'Entsch.': 'Decis.',
    'Fragen deiner Agenten und Abschluss-Karten. Abschluss-Karten zählen nicht als offen.': 'Questions from your agents and completion cards. Completion cards do not count as open.',
    'noch von keinem Agenten gepickt': 'not picked by any agent yet', 'gepickt, mit Agent und letztem Stand': 'picked, with agent and latest status',
    'immer mit Beleg': 'always with proof', 'Keine Karten.': 'No cards.', 'Keine offenen Entscheidungen.': 'No open decisions.',
    'Zuständig': 'Assignee', 'Pick': 'Pick', 'Stand': 'Status', 'ETA': 'ETA', 'Von': 'From', 'Gefragt': 'Asked', 'niemand': 'nobody',
    'noch nicht gepickt': 'not picked yet', 'Details': 'Details', 'Dein Wortlaut': 'Your words', 'Liste': 'Checklist', 'Verlauf': 'History',
    'In neuem Call aufgreifen': 'Pick up in a new call', 'Als Auftrag kopieren': 'Copy as task', 'Verschieben': 'Move', 'Neu zuweisen': 'Reassign',
    'Verwerfen': 'Discard', 'Wieder öffnen': 'Reopen', 'Löschen': 'Delete', 'Wirklich löschen?': 'Really delete?',
    'Wirklich alle Karten löschen?': 'Really delete all cards?', 'Ja': 'Yes', 'Nein': 'No', 'Gesehen': 'Seen',
    'Arbeit abgeschlossen': 'Work completed', 'Karte': 'Card', 'Entscheidung': 'Decision',
    'Läuft gerade im Call. Dort beantworten.': 'Running in a call right now. Answer it there.',
    'Gespeichert.': 'Saved.', 'Das hat nicht geklappt.': 'That did not work.', 'Gelöscht.': 'Deleted.', 'Kopiert.': 'Copied.',
    'Kopieren ging nicht. Bitte den Text markieren.': 'Copying failed. Please select the text.',
    'Die Karte wurde inzwischen geändert. Neuer Stand ist geladen.': 'The card changed in the meantime. The new state is loaded.',
    'Dieser Wechsel geht nicht.': 'This change is not possible.', 'Die Karte gibt es nicht mehr.': 'This card no longer exists.',
    'Zu viele Aktionen. Bitte kurz warten.': 'Too many actions. Please wait a moment.',
    'Neuer Call ist offen. Der Auftrag liegt in der Zwischenablage, füge ihn dort bei deinem Agenten ein.': 'A new call is open. The task is on your clipboard, paste it there for your agent.',
    'Neuer Call ist offen. Kopieren ging nicht, der Auftrag steht hier:': 'A new call is open. Copying failed, here is the task:',
    'Nur für Entwickler: Mit diesem Schlüssel pflegen deine eigenen Agenten ihre Karten auch nach dem Call (voicehook-agent login). Im Call brauchst du ihn nicht, der Agenten-Link deines Calls reicht. Agenten anderer Teilnehmer haben nie Zugriff.': 'Developers only: with this key your own agents keep their cards up to date after the call too (voicehook-agent login). You do not need it in a call, your call\'s agent link is enough. Agents of other participants never get access.',
    'Noch keine Schlüssel.': 'No keys yet.', 'Bitte einen Namen eingeben.': 'Please enter a name.',
    'Nur jetzt sichtbar. Danach zeigt die Liste nur das Ende.': 'Visible only now. After that the list shows only the end.',
    'Kopieren': 'Copy', 'Fertig': 'Done', 'erzeugt': 'created', 'zuletzt genutzt': 'last used', 'nie genutzt': 'never used', 'Schlüssel gelöscht.': 'Key deleted.',
    'Gespeichert werden nur Karten: Aufgaben, Entscheidungen, Stände, Belege und dein Wortlaut dazu, bis du sie löschst. Keine Mitschnitte, keine sonstigen Gesprächsinhalte. Löschen ist endgültig.': 'Only cards are stored: tasks, decisions, status updates, proof and your words for them, until you delete them. No recordings, no other conversation content. Deleting is permanent.',
    'Datenschutz': 'Privacy', 'Entscheidungen warten auf dich': 'decisions are waiting for you', 'Entscheidung wartet auf dich': 'decision is waiting for you', 'Ansehen': 'View',
    'Gruppe': 'Group', 'Karten': 'cards', 'von': 'of', 'abgehakt von': 'checked off by', 'weg seit': 'gone since',
    'Wartet auf Entscheidung': 'Waiting for decision', 'Danach': 'Then', 'Beleg': 'Proof', 'um': 'at', 'gepickt von': 'picked by',
    'Abschluss': 'Completion', 'wartet auf Gesehen': 'waiting for Seen',
    'Angelegt': 'Created', 'Zugewiesen': 'Assigned', 'Gepickt': 'Picked', 'Freigegeben': 'Released', 'Stand gemeldet': 'Status reported',
    'Punkt': 'Item', 'Beleg gemeldet': 'Proof reported', 'Markiert': 'Marked', 'Markierung weg': 'Mark removed',
    'Entscheidung verknüpft': 'Decision linked', 'Entscheidung beantwortet': 'Decision answered', 'Entscheidung widerrufen': 'Decision revoked',
    'Abschluss-Karte': 'Completion card', 'Abgehakt': 'Checked off', 'Wieder geöffnet': 'Reopened', 'Neu zugewiesen': 'Reassigned',
    'Zusammengeführt': 'Merged', 'Titel geändert': 'Title changed', 'Zustand': 'State', 'Lädt …': 'Loading …',
    'Karten von': 'Cards of', 'Alle Karten dieses Agenten löschen': 'Delete all cards of this agent', 'Wirklich alle Karten dieses Agenten löschen?': 'Really delete all cards of this agent?',
    'Mach weiter mit Karte': 'Continue with card', 'Option': 'Option', 'eigene Antwort': 'own answer', 'Letzter Stand': 'Latest status', 'Offen': 'Open'
  };
  var L = function (de) { return LANG === 'en' && EN[de] ? EN[de] : de; };
  if (LANG === 'en') {
    var walk = document.createTreeWalker(view, NodeFilter.SHOW_TEXT), tn;
    while ((tn = walk.nextNode())) { var tt = tn.nodeValue.trim(); if (tt && EN[tt]) tn.nodeValue = tn.nodeValue.replace(tt, EN[tt]); }
    view.querySelectorAll('[aria-label]').forEach(function (el) { var v = el.getAttribute('aria-label'); if (EN[v]) el.setAttribute('aria-label', EN[v]); });
    var nav = $('konto-tabs'); if (nav && EN[nav.getAttribute('aria-label')]) nav.setAttribute('aria-label', EN[nav.getAttribute('aria-label')]);
  }
  var LOC = LANG === 'de' ? 'de-DE' : 'en-IE';
  var tf = new Intl.DateTimeFormat(LOC, { hour: '2-digit', minute: '2-digit' });
  var df = new Intl.DateTimeFormat(LOC, { weekday: 'short', day: '2-digit', month: '2-digit' });
  function at(sec) {
    if (sec == null || isNaN(sec)) return '';
    var d = new Date(sec * 1000), now = new Date();
    return d.toDateString() === now.toDateString() ? tf.format(d) : df.format(d) + ' ' + tf.format(d);
  }
  // Link-Attribute: fremde Seiten noreferrer; eigene Seiten nur Origin als Referer (Funnel PR B, wie linkify.js)
  function relAttr(u) { try { if (new URL(u, location.href).origin === location.origin) return 'rel="noopener" referrerpolicy="origin"'; } catch (_) {} return 'rel="noopener noreferrer"'; }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  var token = function () { try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; } };

  function api(method, path, body) {
    var h = { 'X-Wallet-Token': token() };
    if (body !== undefined) h['Content-Type'] = 'application/json';
    return fetch(path, { method: method, headers: h, cache: 'no-store', body: body === undefined ? undefined : JSON.stringify(body) })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          if (r.status === 401) gate();
          return { ok: r.ok, status: r.status, d: d || {} };
        });
      })
      .catch(function () { return { ok: false, status: 0, d: {} }; });
  }
  function setMsg(id, text, kind) { var el = $(id); if (!el) return; el.textContent = text || ''; el.className = 'status' + (kind ? ' ' + kind : ''); }
  var ERR = { version_conflict: 'Die Karte wurde inzwischen geändert. Neuer Stand ist geladen.', invalid_transition: 'Dieser Wechsel geht nicht.',
    unknown_card: 'Die Karte gibt es nicht mehr.', rate_limited: 'Zu viele Aktionen. Bitte kurz warten.' };
  function errText(r) {
    if (r.d && r.d.detail === 'in_call') return L('Läuft gerade im Call. Dort beantworten.');
    return L(ERR[r.d && r.d.error] || 'Das hat nicht geklappt.');
  }

  var ICON_OK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
  var ICON_CALL = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 5h16v11H8l-4 4z"/></svg>';
  var ICON_COPY = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="8" y="8" width="12" height="12" rx="2"/><path d="M4 16V4h12"/></svg>';

  // ---- Zustand ----
  var S = { states: [], cards: [], decisions: [], agents: [], filter: 'all', showDisc: false, col: null, open: {}, hist: {}, confirm: null };
  var MARK = { verwaist: ['verwaist', 'stale'], verworfen: ['verworfen', 'mute'], neu: ['neu', ''], ohne_link: ['ohne Link', 'mute'],
    aus_entscheidung: ['aus Entscheidung', 'mute'], auto: ['automatisch', 'mute'] };
  var SUB = { beauftragt: 'noch von keinem Agenten gepickt', in_arbeit: 'gepickt, mit Agent und letztem Stand', beendet: 'immer mit Beleg' };
  function stateLabel(key) {
    var s = S.states.filter(function (x) { return x.key === key; })[0];
    if (!s) return key;
    return LANG === 'en' ? (s.label_en || s.label) : s.label;
  }
  function columns() {   // alle Zustände außer der Entscheidungsgruppe, in Server-Reihenfolge
    return S.states.filter(function (s) { return s.group !== 'decision'; });
  }
  function whoKey(c) { return (c.assignee && c.assignee.key) || (c.picked && c.picked.by_key) || ''; }
  function whoLabel(c) { return (c.assignee && c.assignee.label) || (c.picked && c.picked.by_label) || ''; }
  function visible(c) {
    if (!S.showDisc && c.marks.indexOf('verworfen') >= 0) return false;
    if (S.filter === 'all') return true;
    if (S.filter === ':verwaist') return c.marks.indexOf('verwaist') >= 0;
    if (S.filter === ':verworfen') return c.marks.indexOf('verworfen') >= 0;
    return whoKey(c) === S.filter || (c.picked && c.picked.by_key === S.filter);
  }
  function orderSentence(c) {
    var s = L('Mach weiter mit Karte') + ' ' + c.nr + ': ' + c.title;
    if (c.last && c.last.text) s += ' ' + L('Letzter Stand') + ': ' + c.last.text;
    return s;
  }

  // ---- Darstellung ----
  function proofHtml(p, closed) {
    if (!p && !closed) return '';
    var txt = '';
    if (p) {
      var v = String(p.value || '');
      if (p.kind === 'pr') txt = 'PR #' + esc(v.replace(/^#/, ''));
      else if ((p.kind === 'url' || p.kind === 'live') && /^https?:\/\//.test(v))
        txt = (p.kind === 'live' ? 'live: ' : '') + '<a href="' + esc(v) + '" target="_blank" ' + relAttr(v) + '>' + esc(v.replace(/^https?:\/\//, '')) + '</a>';
      else if (p.kind === 'decision' && /^#\d+ \w+$/.test(v)) {   // "#36 yes" -> "Entscheidung #36: Ja"
        var VD = { yes: 'Ja', no: 'Nein', option: 'Option', other: 'eigene Antwort', seen: 'Gesehen' }, parts = v.split(' ');
        txt = esc(L('Entscheidung') + ' ' + parts[0] + ': ' + L(VD[parts[1]] || parts[1]));
      } else txt = esc(v);
    }
    var h = p ? '<div class="prf">' + ICON_OK + '<span>' + txt + '</span><span class="t">' + esc(at(p.at)) + '</span></div>' : '';
    if (closed) h += '<div class="kv"><span class="k">' + esc(L('Abschluss')) + '</span><span class="v dim">' + esc(L('abgehakt von') + ' ' +
      (closed.answered_by_label || (LANG === 'en' ? 'you' : 'dir')) + ', ' + at(closed.at)) + '</span></div>';
    return h;
  }
  function cardHtml(c) {
    var marks = c.marks || [], orph = marks.indexOf('verwaist') >= 0, disc = marks.indexOf('verworfen') >= 0;
    var cls = 'kc' + (c.state === 'wartet' ? ' wait' : '') + (orph ? ' orph' : '') + (disc ? ' disc' : '');
    var pts = c.points || [], ndone = pts.filter(function (p) { return p.done; }).length;
    var hd = '<span class="nr">#' + c.nr + '</span>';
    marks.forEach(function (m) { if (MARK[m]) hd += '<span class="mk ' + MARK[m][1] + '">' + esc(L(MARK[m][0])) + '</span>'; });
    if (pts.length) hd += '<span class="mk">' + ndone + ' ' + esc(L('von')) + ' ' + pts.length + '</span>';
    (c.decisions || []).forEach(function (d) {
      if (d.state === 'open' && d.number != null) hd += '<span class="mk warm">' + esc(L('Entscheidung')) + ' #' + Number(d.number) + '</span>';
    });
    var kv = '';
    var who = whoLabel(c);
    kv += '<span class="k">' + esc(L(c.state === 'beendet' ? 'Von' : 'Zuständig')) + '</span><span class="v' + (orph ? ' stale' : who ? '' : ' dim') + '">' +
      esc(who || L('niemand')) + '</span>';
    if (c.state !== 'beendet') {
      kv += '<span class="k">' + esc(L('Pick')) + '</span><span class="v' + (c.picked ? '' : ' dim') + '">' +
        (c.picked ? esc(L('gepickt von') + ' ' + (c.picked.by_label || c.picked.by_key) + ' ' + L('um') + ' ' + at(c.picked.at)) : esc(L('noch nicht gepickt'))) + '</span>';
    }
    if (c.last && c.last.text) kv += '<span class="k">' + esc(L('Stand')) + '</span><span class="v">' + esc(c.last.text) + ' <span class="t">' + esc(at(c.last.at)) + '</span></span>';
    if (c.eta && c.state !== 'beendet') kv += '<span class="k">' + esc(L('ETA')) + '</span><span class="v">' + esc(c.eta) + '</span>';
    if (c.done_card && c.done_card.state === 'unseen') kv += '<span class="k">' + esc(L('Abschluss')) + '</span><span class="v dim">' +
      esc(L('Karte') + ' #' + c.done_card.number + ' ' + L('wartet auf Gesehen')) + '</span>';
    var quick = '';
    if (orph && !disc) quick += '<button class="btn small stale" type="button" data-act="reassign-open">' + esc(L('Neu zuweisen')) + '</button>';
    if (disc) quick += '<button class="btn small" type="button" data-act="undiscard">' + esc(L('Wieder öffnen')) + '</button>';
    var open = !!S.open[c.nr];
    return '<article class="' + cls + '" id="kc-' + c.nr + '" data-nr="' + c.nr + '">' +
      '<div class="kc-hd">' + hd + '</div>' +
      '<p class="kc-t">' + esc(c.title) + '</p>' +
      '<div class="kv">' + kv + '</div>' +
      (c.state === 'beendet' ? proofHtml(c.proof, c.closed) : '') +
      (quick ? '<div class="acts">' + quick + '</div>' : '') +
      '<button class="more" type="button" data-act="toggle" aria-expanded="' + open + '" aria-controls="kcm-' + c.nr + '">' + esc(L('Details')) + '</button>' +
      '<div class="kc-more" id="kcm-' + c.nr + '"' + (open ? '' : ' hidden') + '>' + (open ? moreHtml(c) : '') + '</div>' +
      '</article>';
  }
  var ACTION = { created: 'Angelegt', assigned: 'Zugewiesen', picked: 'Gepickt', released: 'Freigegeben', updated: 'Stand gemeldet',
    point: 'Punkt', proof: 'Beleg gemeldet', marked: 'Markiert', unmarked: 'Markierung weg', decision_linked: 'Entscheidung verknüpft',
    decision_answered: 'Entscheidung beantwortet', decision_revoked: 'Entscheidung widerrufen', done_card: 'Abschluss-Karte',
    closed: 'Abgehakt', reopened: 'Wieder geöffnet', reassigned: 'Neu zugewiesen', merged: 'Zusammengeführt', title: 'Titel geändert', state: 'Zustand' };
  function histLine(e) {
    var what = L(ACTION[e.action] || e.action);
    if (e.action === 'state' || ((e.action === 'reopened' || e.action === 'created') && e.to_state)) what += ': ' + stateLabel(e.to_state);
    if ((e.action === 'marked' || e.action === 'unmarked') && MARK[e.note]) what += ': ' + L(MARK[e.note][0]);
    var by = e.actor_label || (e.actor_kind === 'owner' ? (LANG === 'en' ? 'you' : 'du') : e.actor_kind === 'system' ? '' : e.actor_kind);
    return '<span><b>' + esc(at(e.at)) + '</b> ' + esc(what) + (by ? ' · ' + esc(by) : '') + '</span>';
  }
  function moreHtml(c) {
    var h = '';
    if (c.source && c.source.wording) h += '<div class="sub-h">' + esc(L('Dein Wortlaut')) + '</div><div class="wl">"' + esc(c.source.wording) + '"<small>' + esc(at(c.source.at)) + '</small></div>';
    if ((c.points || []).length) {
      h += '<div class="sub-h">' + esc(L('Liste')) + '</div><ul class="chk">' + c.points.map(function (p) {
        return '<li class="' + (p.done ? 'done' : '') + '"><label><input type="checkbox" data-act="point" data-idx="' + Number(p.idx) + '"' + (p.done ? ' checked' : '') +
          (c.closed ? ' disabled' : '') + '><span>' + esc(p.text) + (p.proof ? '<span class="pf">' + esc(L('Beleg')) + ': ' + esc(p.proof.value) + ' · ' + esc(at(p.proof.at)) + '</span>' : '') + '</span></label></li>';
      }).join('') + '</ul>';
    }
    var ev = S.hist[c.nr];
    h += '<div class="sub-h">' + esc(L('Verlauf')) + '</div><div class="hist">' + (ev ? ev.map(histLine).join('') : '<span>' + esc(L('Lädt …')) + '</span>') + '</div>';
    // Aktionen
    var acts = '<button class="btn small primary" type="button" data-act="call">' + ICON_CALL + esc(L('In neuem Call aufgreifen')) + '</button>' +
      '<button class="btn small" type="button" data-act="copy">' + ICON_COPY + esc(L('Als Auftrag kopieren')) + '</button>';
    var disc = c.marks.indexOf('verworfen') >= 0;
    if (c.state === 'beendet' || c.closed) acts += '<button class="btn small" type="button" data-act="reopen">' + esc(L('Wieder öffnen')) + '</button>';
    else if (!disc) acts += '<button class="btn small" type="button" data-act="discard">' + esc(L('Verwerfen')) + '</button>';
    var conf = S.confirm === 'card:' + c.nr;
    acts += '<button class="btn small' + (conf ? ' warm' : '') + '" type="button" data-act="delete">' + esc(L(conf ? 'Wirklich löschen?' : 'Löschen')) + '</button>';
    h += '<div class="acts">' + acts + '</div>';
    // Verschieben + Neu zuweisen
    var mv = '<option value="">' + esc(stateLabel(c.state)) + '</option>' + S.states.filter(function (s) {
      return s.key !== c.state && (s.key !== 'wartet' || c.open_decisions > 0);
    }).map(function (s) { return '<option value="' + esc(s.key) + '">' + esc(stateLabel(s.key)) + '</option>'; }).join('');
    var cur = c.assignee ? c.assignee.key : '';
    var ag = '<option value="">' + esc(L('niemand')) + '</option>';
    var seen = {};
    S.agents.concat(c.assignee ? [c.assignee] : []).forEach(function (a) {
      var k = (a.kind === 'helper' ? 'h:' : 'a:') + a.key;
      if (seen[k]) return; seen[k] = 1;
      ag += '<option value="' + esc(k) + '"' + (a.key === cur ? ' selected' : '') + '>' + esc(a.label || a.key) + '</option>';
    });
    var dis = c.closed ? ' disabled' : '';
    h += '<div class="row">' +
      '<label class="sel"><span class="lbl">' + esc(L('Verschieben')) + '</span><select data-act="move">' + mv + '</select></label>' +
      '<label class="sel"><span class="lbl">' + esc(L('Neu zuweisen')) + '</span><select data-act="assign"' + dis + '>' + ag + '</select></label></div>';
    return h;
  }
  function decHtml(d) {
    var isDone = d.card_type === 'done';
    var hd = isDone ? '<span class="mk okfill">' + esc(L('Arbeit abgeschlossen')) + '</span><span class="nr">#' + Number(d.number) + '</span>'
      : '<span class="nr">' + esc(L('Entscheidung')) + ' #' + Number(d.number) + '</span>';
    if (d.card != null) hd += '<button class="mk ' + (isDone ? 'ok' : 'warm') + '" type="button" data-act="goto" data-to="' + Number(d.card) + '">' + esc(L('Karte')) + ' #' + Number(d.card) + '</button>';
    var body = '<p class="kc-t">' + esc(d.question) + '</p>';
    if (isDone && d.summary) body += '<p class="hint">' + esc(d.summary) + '</p>';
    if (isDone && (d.evidence || []).length) body += '<div class="ev">' + d.evidence.map(function (e) {
      return e && e.url && /^https?:\/\//.test(e.url) ? '<a href="' + esc(e.url) + '" target="_blank" ' + relAttr(e.url) + '>' + esc(e.label || e.url) + '</a>' : '<span>' + esc(e && e.label) + '</span>';
    }).join('') + '</div>';
    var dis = d.in_call ? ' disabled' : '';
    var opts;
    if (isDone) opts = '<button class="btn small ok" type="button" data-act="answer" data-v="seen"' + dis + '>' + esc(L('Gesehen')) + '</button>';
    else if ((d.options || []).length) opts = d.options.map(function (o, i) {
      return '<button class="btn small' + (i === 0 ? ' primary' : '') + '" type="button" data-act="answer" data-v="option" data-o="' + i + '"' + dis + '>' + esc(o) + '</button>';
    }).join('');
    else opts = '<button class="btn small primary" type="button" data-act="answer" data-v="yes"' + dis + '>' + esc(L('Ja')) + '</button>' +
      '<button class="btn small" type="button" data-act="answer" data-v="no"' + dis + '>' + esc(L('Nein')) + '</button>';
    var kv = d.asked_by ? '<div class="kv"><span class="k">' + esc(L('Gefragt')) + '</span><span class="v">' + esc(d.asked_by) + ' <span class="t">' + esc(at(d.created)) + '</span></span></div>' : '';
    return '<article class="kc ' + (isDone ? 'done-card' : 'wait') + '" data-did="' + esc(d.id) + '">' +
      '<div class="kc-hd">' + hd + '</div>' + body + '<div class="opts">' + opts + '</div>' + kv +
      (d.in_call ? '<p class="hint warn">' + esc(L('Läuft gerade im Call. Dort beantworten.')) + '</p>' : '') + '</article>';
  }
  function groupCards(list) {   // gleiches Thema + gleicher Zuständiger -> eine Gruppe (Entscheidung 23.10.)
    var out = [], idx = {};
    list.forEach(function (c) {
      var k = (c.topic_key || ('#' + c.nr)) + '|' + whoKey(c);
      if (idx[k] == null) { idx[k] = out.length; out.push([c]); } else out[idx[k]].push(c);
    });
    return out.map(function (g) {
      if (g.length === 1) return cardHtml(g[0]);
      return '<details class="grp" open><summary>' + esc(L('Gruppe') + ' · ' + g.length + ' ' + L('Karten') + (whoLabel(g[0]) ? ' · ' + whoLabel(g[0]) : '')) +
        '</summary>' + g.map(cardHtml).join('') + '</details>';
    });
  }
  function byNewest(a, b) { return (b.updated_at || 0) - (a.updated_at || 0) || b.nr - a.nr; }

  function paintChips() {
    var all = S.cards.filter(function (c) { return S.showDisc || c.marks.indexOf('verworfen') < 0; });
    var agents = {}, orph = 0, disc = 0;
    S.cards.forEach(function (c) {
      var k = whoKey(c);
      if (k && !agents[k]) agents[k] = whoLabel(c) || k;
      if (c.marks.indexOf('verwaist') >= 0) orph++;
      if (c.marks.indexOf('verworfen') >= 0) disc++;
    });
    // Filter, dessen Chip es nicht mehr gibt (z. B. letzte verworfene Karte wieder geöffnet): zurück auf Alle
    if ((S.filter === ':verwaist' && !orph) || (S.filter === ':verworfen' && !disc) ||
        (S.filter !== 'all' && S.filter.charAt(0) !== ':' && !agents[S.filter])) S.filter = 'all';
    if (!disc) S.showDisc = false;
    all = S.cards.filter(function (c) { return S.showDisc || c.marks.indexOf('verworfen') < 0; });
    var h = '<button class="chip" type="button" data-f="all" aria-pressed="' + (S.filter === 'all') + '">' + esc(L('Alle')) + ' · ' + all.length + '</button>';
    Object.keys(agents).forEach(function (k) { h += '<button class="chip" type="button" data-f="' + esc(k) + '" aria-pressed="' + (S.filter === k) + '">' + esc(agents[k]) + '</button>'; });
    if (orph) h += '<button class="chip stale" type="button" data-f=":verwaist" aria-pressed="' + (S.filter === ':verwaist') + '">' + esc(L('verwaist')) + ' · ' + orph + '</button>';
    if (disc) h += '<button class="chip" type="button" data-f=":verworfen" aria-pressed="' + S.showDisc + '">' + esc(L('verworfen')) + ' · ' + disc + '</button>';
    $('kb-chips').innerHTML = h;
    var del = $('kb-agent-del');
    var isAgent = S.filter !== 'all' && S.filter.charAt(0) !== ':';
    del.hidden = !isAgent;
    if (isAgent) {
      var conf = S.confirm === 'agent:' + S.filter;
      del.innerHTML = '<button class="btn small' + (conf ? ' warm' : '') + '" type="button" id="kb-del-agent">' +
        esc(L(conf ? 'Wirklich alle Karten dieses Agenten löschen?' : 'Alle Karten dieses Agenten löschen')) + '</button>';
    } else del.innerHTML = '';
  }
  function paint() {
    paintChips();
    var cols = columns();
    var cards = S.cards.filter(visible);
    var decs = S.decisions;
    var openDecs = decs.filter(function (d) { return d.card_type !== 'done'; }).length;
    var waiting = cards.filter(function (c) { return c.state === 'wartet'; }).sort(byNewest);
    var keys = ['dec'].concat(cols.map(function (s) { return s.key; }));
    if (!S.col || keys.indexOf(S.col) < 0) S.col = openDecs ? 'dec' : (keys.indexOf('in_arbeit') >= 0 ? 'in_arbeit' : keys[1]);
    var board = $('kb-board');
    board.style.setProperty('--kb-cols', String(cols.length));
    var h = '<section class="col dec' + (S.col === 'dec' ? ' on' : '') + '" data-col="dec" aria-labelledby="kbh-dec"><header><h2 id="kbh-dec">' + esc(L('Offene Entscheidungen')) +
      '</h2><span class="n">' + openDecs + '</span></header><div class="sub">' + esc(L('Fragen deiner Agenten und Abschluss-Karten. Abschluss-Karten zählen nicht als offen.')) + '</div>' +
      (decs.length ? decs.map(decHtml).join('') : '<div class="empty">' + esc(L('Keine offenen Entscheidungen.')) + '</div>') +
      (waiting.length ? '<div class="sub-h">' + esc(stateLabel('wartet')) + '</div>' + groupCards(waiting).join('') : '') + '</section>';
    cols.forEach(function (s) {
      var list = cards.filter(function (c) { return c.state === s.key; }).sort(byNewest);
      h += '<section class="col' + (s.group === 'final' ? ' fin' : '') + (S.col === s.key ? ' on' : '') + '" data-col="' + esc(s.key) + '" aria-labelledby="kbh-' + esc(s.key) + '">' +
        '<header><h2 id="kbh-' + esc(s.key) + '">' + esc(stateLabel(s.key)) + '</h2><span class="n">' + list.length + '</span></header>' +
        (SUB[s.key] ? '<div class="sub">' + esc(L(SUB[s.key])) + '</div>' : '') +
        (list.length ? groupCards(list).join('') : '<div class="empty">' + esc(L('Keine Karten.')) + '</div>') + '</section>';
    });
    board.innerHTML = h;
    // Handy: Spaltenwahl + Hinweis auf wartende Entscheidungen
    var short = { dec: L('Entsch.') };
    $('kb-seg').innerHTML = keys.map(function (k) {
      var n = k === 'dec' ? openDecs : cards.filter(function (c) { return c.state === k; }).length;
      return '<button type="button" data-col="' + esc(k) + '" class="' + (k === 'dec' ? 'w' : '') + '" aria-pressed="' + (S.col === k) + '">' +
        esc(short[k] || stateLabel(k)) + ' ' + n + '</button>';
    }).join('');
    var ban = $('kb-banner');
    ban.hidden = !(openDecs && S.col !== 'dec');
    ban.innerHTML = openDecs ? '<span>' + openDecs + ' ' + esc(L(openDecs === 1 ? 'Entscheidung wartet auf dich' : 'Entscheidungen warten auf dich')) +
      '</span><button class="btn small" type="button" data-col="dec">' + esc(L('Ansehen')) + '</button>' : '';
  }

  // ---- Laden ----
  var loading = null;
  function load() {
    if (loading) return loading;
    loading = api('GET', '/api/account/kanban').then(function (r) {
      loading = null;
      if (!r.ok) { if (r.status !== 401) setMsg('kb-msg', errText(r), 'err'); return; }
      S.states = r.d.states || []; S.cards = r.d.cards || []; S.decisions = r.d.decisions_open || []; S.agents = r.d.agents || [];
      paint();
      Object.keys(S.open).forEach(function (nr) { if (S.open[nr]) loadHist(Number(nr)); });
    });
    return loading;
  }
  function loadHist(nr) {
    return api('GET', '/api/account/kanban/' + nr).then(function (r) {
      if (!r.ok) return;
      S.hist[nr] = r.d.events || [];
      var c = cardBy(nr); if (c && r.d.card) Object.assign(c, r.d.card);
      repaintCard(nr);
    });
  }
  function cardBy(nr) { return S.cards.filter(function (c) { return c.nr === nr; })[0]; }
  function repaintCard(nr) {
    var el = $('kc-' + nr), c = cardBy(nr);
    if (!el || !c) return;
    var tmp = document.createElement('div'); tmp.innerHTML = cardHtml(c);
    el.replaceWith(tmp.firstChild);
  }
  function upsert(card) {
    var i = S.cards.findIndex(function (c) { return c.nr === card.nr; });
    if (i >= 0) S.cards[i] = card; else S.cards.push(card);
  }
  function after(r, okText) {
    if (r.ok) {
      if (r.d.card) upsert(r.d.card);
      (r.d.cards || []).forEach(upsert);
      setMsg('kb-msg', L(okText || 'Gespeichert.'), 'ok');
      return load();
    }
    if (r.d && r.d.card) upsert(r.d.card);
    setMsg('kb-msg', errText(r), 'err');
    return load();
  }
  function patch(nr, body) {
    var c = cardBy(nr);
    if (c) body.version = c.version;
    return api('PATCH', '/api/account/kanban/' + nr, body).then(function (r) { return after(r); });
  }

  // ---- Zwischenablage ----
  function copy(text) {
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text).then(function () { return true; }, function () { return fallback(text); });
    return Promise.resolve(fallback(text));
  }
  function fallback(text) {
    var ta = document.createElement('textarea');
    ta.value = text; ta.setAttribute('readonly', ''); ta.style.position = 'fixed'; ta.style.top = '-1000px';
    document.body.appendChild(ta); ta.select();
    var ok = false; try { ok = document.execCommand('copy'); } catch (e) {}
    ta.remove(); return ok;
  }

  // ---- Ereignisse ----
  $('kb-chips').addEventListener('click', function (e) {
    var b = e.target.closest('[data-f]'); if (!b) return;
    var f = b.dataset.f;
    S.confirm = null;
    if (f === ':verworfen') { S.showDisc = !S.showDisc; if (!S.showDisc && S.filter === ':verworfen') S.filter = 'all'; else if (S.showDisc) S.filter = ':verworfen'; }
    else S.filter = f;
    paint();
  });
  $('kb-agent-del').addEventListener('click', function (e) {
    if (!e.target.closest('#kb-del-agent')) return;
    var k = S.filter;
    if (S.confirm !== 'agent:' + k) { S.confirm = 'agent:' + k; paintChips(); return; }
    S.confirm = null;
    api('DELETE', '/api/account/kanban?agent=' + encodeURIComponent(k)).then(function (r) {
      if (r.ok) S.filter = 'all';
      after(r, 'Gelöscht.');
    });
  });
  function pickCol(e) {
    var b = e.target.closest('[data-col]'); if (!b || b.tagName !== 'BUTTON') return;
    S.col = b.dataset.col; paint();
  }
  $('kb-seg').addEventListener('click', pickCol);
  $('kb-banner').addEventListener('click', pickCol);
  $('kb-reload').addEventListener('click', function () { setMsg('kb-msg', '', ''); load(); loadKeys(); });

  $('kb-board').addEventListener('click', function (e) {
    var b = e.target.closest('[data-act]'); if (!b || b.tagName === 'SELECT' || b.tagName === 'INPUT') return;
    var act = b.dataset.act;
    if (act === 'answer') {
      var art = b.closest('[data-did]'), did = art.dataset.did, body = { verdict: b.dataset.v };
      if (b.dataset.o != null) body.option = Number(b.dataset.o);
      art.querySelectorAll('button[data-act=answer]').forEach(function (x) { x.disabled = true; });
      api('POST', '/api/account/kanban/decisions/' + encodeURIComponent(did) + '/answer', body).then(function (r) { after(r); });
      return;
    }
    if (act === 'goto') {
      var to = Number(b.dataset.to), c0 = cardBy(to);
      if (!c0) return;
      if (!visible(c0)) { S.filter = 'all'; if (c0.marks.indexOf('verworfen') >= 0) S.showDisc = true; }
      S.col = c0.state === 'wartet' ? 'dec' : c0.state; S.open[to] = true; paint(); loadHist(to);
      var el = $('kc-' + to);
      if (el) { el.classList.add('hl'); el.scrollIntoView({ block: 'center', behavior: 'smooth' }); setTimeout(function () { el.classList.remove('hl'); }, 2400); }
      return;
    }
    var art2 = b.closest('[data-nr]'); if (!art2) return;
    var nr = Number(art2.dataset.nr), c = cardBy(nr); if (!c) return;
    if (act === 'toggle') {
      S.open[nr] = !S.open[nr]; repaintCard(nr);
      if (S.open[nr]) loadHist(nr);
      return;
    }
    if (act === 'reassign-open') {
      S.open[nr] = true; repaintCard(nr); loadHist(nr).then(function () {
        var s = document.querySelector('#kc-' + nr + ' select[data-act=assign]'); if (s) s.focus();
      });
      return;
    }
    if (act === 'copy') {
      copy(orderSentence(c)).then(function (ok) { setMsg('kb-msg', L(ok ? 'Kopiert.' : 'Kopieren ging nicht. Bitte den Text markieren.'), ok ? 'ok' : 'err'); });
      return;
    }
    if (act === 'call') {
      var text = orderSentence(c);
      var copied = copy(text);   // vor dem neuen Tab starten, solange diese Seite den Fokus hat
      var w = window.open('/', '_blank', 'noopener');
      copied.then(function (ok) {
        if (ok) setMsg('kb-msg', L('Neuer Call ist offen. Der Auftrag liegt in der Zwischenablage, füge ihn dort bei deinem Agenten ein.'), 'ok');
        else setMsg('kb-msg', L('Neuer Call ist offen. Kopieren ging nicht, der Auftrag steht hier:') + ' ' + text, 'err');
      });
      return w;
    }
    if (act === 'discard') { patch(nr, { marks: c.marks.concat(['verworfen']) }); return; }
    if (act === 'undiscard') { patch(nr, { marks: c.marks.filter(function (m) { return m !== 'verworfen'; }) }); return; }
    if (act === 'reopen') { patch(nr, { state: c.picked ? 'in_arbeit' : 'beauftragt' }); return; }
    if (act === 'delete') {
      if (S.confirm !== 'card:' + nr) { S.confirm = 'card:' + nr; repaintCard(nr); return; }
      S.confirm = null;
      api('DELETE', '/api/account/kanban/' + nr).then(function (r) {
        if (r.ok) { S.cards = S.cards.filter(function (x) { return x.nr !== nr; }); delete S.open[nr]; }
        after(r, 'Gelöscht.');
      });
    }
  });
  $('kb-board').addEventListener('change', function (e) {
    var el = e.target, art = el.closest('[data-nr]'); if (!art) return;
    var nr = Number(art.dataset.nr), c = cardBy(nr); if (!c) return;
    var act = el.dataset.act;
    if (act === 'move' && el.value) { patch(nr, { state: el.value }); return; }
    if (act === 'assign') {
      var v = el.value, a = null;
      if (v) {
        var kind = v.slice(0, 2) === 'h:' ? 'helper' : 'agent', key = v.slice(2);
        var src = S.agents.concat(c.assignee ? [c.assignee] : []).filter(function (x) { return x.key === key; })[0] || {};
        a = { key: key, label: src.label || key, kind: kind };
      }
      patch(nr, { assignee: a });
      return;
    }
    if (act === 'point') {
      el.disabled = true;
      api('POST', '/api/account/kanban/' + nr + '/points/' + Number(el.dataset.idx), { done: el.checked, version: c.version })
        .then(function (r) { after(r); if (S.open[nr]) loadHist(nr); });
    }
  });

  // ---- Agenten-Schlüssel (F2 = A) ----
  $('keys-hint').textContent = L('Nur für Entwickler: Mit diesem Schlüssel pflegen deine eigenen Agenten ihre Karten auch nach dem Call (voicehook-agent login). Im Call brauchst du ihn nicht, der Agenten-Link deines Calls reicht. Agenten anderer Teilnehmer haben nie Zugriff.');
  $('key-label').placeholder = LANG === 'en' ? 'e.g. laptop: docs' : 'z. B. laptop: doku';
  $('kb-privacy').innerHTML = esc(L('Gespeichert werden nur Karten: Aufgaben, Entscheidungen, Stände, Belege und dein Wortlaut dazu, bis du sie löschst. Keine Mitschnitte, keine sonstigen Gesprächsinhalte. Löschen ist endgültig.')) +
    ' <a href="' + (LANG === 'en' ? '/privacy' : '/datenschutz') + '">' + esc(L('Datenschutz')) + '</a>';
  var keyConfirm = null;
  function paintKeys(keys) {
    var box = $('key-list');
    if (!keys.length) { box.innerHTML = '<div class="empty">' + esc(L('Noch keine Schlüssel.')) + '</div>'; return; }
    box.innerHTML = keys.map(function (k) {
      var conf = keyConfirm === k.id;
      return '<div class="item"><span class="who"><span>' + esc(k.label) + '</span><span class="meta">vhak_…' + esc(k.hint) + ' · ' + esc(L('erzeugt')) + ' ' + esc(at(k.created_at)) +
        ' · ' + esc(k.last_used ? L('zuletzt genutzt') + ' ' + at(k.last_used) : L('nie genutzt')) + '</span></span>' +
        '<button class="btn small' + (conf ? ' warm' : '') + '" type="button" data-kid="' + esc(k.id) + '">' + esc(L(conf ? 'Wirklich löschen?' : 'Löschen')) + '</button></div>';
    }).join('');
  }
  var keysCache = [];
  // Nur für Entwickler-Konten (Server: developer). Kunden brauchen keinen Schlüssel: ihr Agent wird
  // über den Agenten-Link ihres eigenen Calls automatisch ihr eigener Agent (Produktentscheidung 28.10.).
  function loadKeys() { return api('GET', '/api/account/agent-keys').then(function (r) { $('sec-keys').hidden = !(r.ok && r.d.developer); if (r.ok && r.d.developer) { keysCache = r.d.keys || []; paintKeys(keysCache); } }); }
  $('key-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var label = $('key-label').value.trim();
    if (!label) { setMsg('key-msg', L('Bitte einen Namen eingeben.'), 'err'); return; }
    $('key-create').disabled = true;
    api('POST', '/api/account/agent-keys', { label: label }).then(function (r) {
      $('key-create').disabled = false;
      if (!r.ok || !r.d.token) { setMsg('key-msg', errText(r), 'err'); return; }
      $('key-label').value = '';
      setMsg('key-msg', '', '');
      var nb = $('key-new');
      nb.hidden = false;
      nb.innerHTML = '<span class="lbl">' + esc(r.d.key && r.d.key.label) + '</span><code id="key-token">' + esc(r.d.token) + '</code>' +
        '<p class="hint warn">' + esc(L('Nur jetzt sichtbar. Danach zeigt die Liste nur das Ende.')) + '</p>' +
        '<div class="row"><button class="btn small" type="button" id="key-copy">' + esc(L('Kopieren')) + '</button>' +
        '<button class="btn small" type="button" id="key-done">' + esc(L('Fertig')) + '</button></div>';
      loadKeys();
    });
  });
  $('key-new').addEventListener('click', function (e) {
    if (e.target.closest('#key-copy')) {
      copy($('key-token').textContent).then(function (ok) { setMsg('key-msg', L(ok ? 'Kopiert.' : 'Kopieren ging nicht. Bitte den Text markieren.'), ok ? 'ok' : 'err'); });
    } else if (e.target.closest('#key-done')) { $('key-new').hidden = true; $('key-new').innerHTML = ''; setMsg('key-msg', '', ''); }
  });
  $('key-list').addEventListener('click', function (e) {
    var b = e.target.closest('[data-kid]'); if (!b) return;
    var id = b.dataset.kid;
    if (keyConfirm !== id) { keyConfirm = id; paintKeys(keysCache); return; }
    keyConfirm = null;
    api('DELETE', '/api/account/agent-keys/' + encodeURIComponent(id)).then(function (r) {
      setMsg('key-msg', r.ok ? L('Schlüssel gelöscht.') : errText(r), r.ok ? 'ok' : 'err'); loadKeys();
    });
  });

  // ---- Alles löschen ----
  var allConfirm = false;
  $('kb-del-all').addEventListener('click', function () {
    var b = $('kb-del-all');
    if (!allConfirm) { allConfirm = true; b.textContent = L('Wirklich alle Karten löschen?'); b.classList.add('warm'); return; }
    allConfirm = false; b.textContent = L('Alle Karten löschen'); b.classList.remove('warm');
    api('DELETE', '/api/account/kanban?all=1').then(function (r) {
      setMsg('kb-del-msg', r.ok ? L('Gelöscht.') : errText(r), r.ok ? 'ok' : 'err');
      if (r.ok) { S.cards = []; S.open = {}; S.hist = {}; }
      load();
    });
  });

  // ---- Tabs ----
  var ready = false, loaded = false;
  function show(tab) {
    var kb = tab === 'kanban';
    $('view-main').hidden = kb; view.hidden = !kb;
    document.querySelectorAll('#konto-tabs [data-tab]').forEach(function (b) {
      var on = b.dataset.tab === tab; b.setAttribute('aria-pressed', String(on)); b.setAttribute('aria-selected', String(on));
    });
    if (kb || location.hash === '#kanban') {   // andere Sprungmarken (#phone aus konto.js) bleiben
      try { history.replaceState(null, '', location.pathname + location.search + (kb ? '#kanban' : '')); } catch (e) {}
    }
    if (kb && !loaded) { loaded = true; load(); loadKeys(); }
  }
  function gate() {
    view.hidden = true; $('konto-tabs').hidden = true;
    var g = $('view-gate'); if (g) g.hidden = false; var m = $('view-main'); if (m) m.hidden = true;
  }
  document.querySelectorAll('#konto-tabs [data-tab]').forEach(function (b) {
    b.addEventListener('click', function () { if (ready) show(b.dataset.tab); });
  });
  document.addEventListener('vh-konto-ready', function () {
    ready = true;
    $('konto-tabs').hidden = false;
    show(location.hash === '#kanban' ? 'kanban' : 'konto');
  });
  document.addEventListener('vh-konto-gate', gate);
  document.addEventListener('visibilitychange', function () { if (!document.hidden && ready && !view.hidden) load(); });
})();
