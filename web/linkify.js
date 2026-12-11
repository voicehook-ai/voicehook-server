/* Klickbare Links überall auf der Oberfläche (Produktentscheidung 06.11.2026: "eigentlich überall auf der Oberfläche. Die dann im
   neuen Tab öffnen."). EINE Funktion für Entscheidungen, Statusboard, Aktivität, Kanban-Karten, Karten (show) und Mitschrift.
   Sicherheit: nur http/https (new URL normalisiert; javascript:, data:, relativ bleiben Text), Text nur als Textknoten,
   Links nur per DOM erzeugt (nie innerHTML aus Daten), target=_blank rel="noopener noreferrer" (eigene Seiten:
   rel=noopener, referrerPolicy=origin, nur der Origin geht mit). Ein Klick auf den Link
   löst nichts anderes aus (Karte groß, Antwort, Sektion klappen): stopPropagation. Satzzeichen am Ende gehören nicht zur
   URL, eine schließende Klammer nur, wenn sie in der URL geöffnet wurde; URL höchstens 2048 Zeichen (linear, Red-Team MD-2).
   Linktext gekürzt (Host + Pfadanfang), volle Adresse im Tooltip; opts.full: volle Adresse als Text (Karten aus show).
     vhLinkify(el, text, opts) -> Anzahl Links; hängt Text und Links an el an (opts.max: höchstens so viele Links)
     vhLinkifyNode(root, opts) -> Anzahl Links; vorhandene Textknoten unter root (nicht in a, button, Feldern) */
(function () {
  'use strict';
  var RE = /\bhttps?:\/\/[^\s<>"'`]+/gi, OPEN = { ')': '(', ']': '[', '}': '{' }, MAXLBL = 48;
  var SKIP = 'a, button, input, textarea, select, option, script, style, [contenteditable], [role="link"], .vh-nolink';
  function ok(u) { try { var x = new URL(u); return (x.protocol === 'http:' || x.protocol === 'https:') && !!x.host; } catch (_) { return false; } }
  function label(u) {
    try {
      var x = new URL(u), p = x.pathname === '/' ? '' : x.pathname;
      var s = x.host.replace(/^www\./i, '') + p + (x.search || x.hash ? '…' : '');
      try { s = decodeURI(s); } catch (_) {}
      return s.length > MAXLBL ? s.slice(0, MAXLBL - 1) + '…' : s;
    } catch (_) { return u; }
  }
  function stop(e) { e.stopPropagation(); }
  function anchor(u, opts) {
    var a = document.createElement('a');
    a.className = 'vh-link'; a.href = u; a.target = '_blank'; a.rel = 'noopener noreferrer';
    // Eigene Seiten (PR B Funnel): nur der Origin als Referer, nie Pfad/Invite (referrerPolicy
    // origin), damit admin_funnel den Klick als interne Navigation erkennt statt als Einstieg.
    try { if (new URL(u).origin === location.origin) { a.rel = 'noopener'; a.referrerPolicy = 'origin'; } } catch (_) {}
    a.textContent = opts && opts.full ? u : label(u);
    a.title = u;
    a.addEventListener('click', stop);
    a.addEventListener('keydown', stop);   // Enter am Link: keine Tastenkürzel der Seite
    return a;
  }
  // nächster Link ab Index: {at, u} oder null
  function next(text, from) {
    RE.lastIndex = from;
    var m;
    while ((m = RE.exec(text))) {
      var raw = m[0].slice(0, 2048), n = { '(': 0, ')': 0, '[': 0, ']': 0, '{': 0, '}': 0 };
      for (var k = 0; k < raw.length; k++) { var ch = raw[k]; if (ch in n) n[ch]++; }
      var end = raw.length;
      while (end > 0) {
        var c = raw[end - 1];
        if ('.,;:!?\'"'.indexOf(c) >= 0) { end--; continue; }
        if (c in OPEN && n[OPEN[c]] < n[c]) { n[c]--; end--; continue; }
        break;
      }
      var u = raw.slice(0, end);
      if (u.length > u.indexOf('//') + 2 && ok(u)) return { at: m.index, u: u };
      RE.lastIndex = m.index + Math.max(1, end);
    }
    return null;
  }
  function into(el, text, opts) {
    text = text == null ? '' : String(text);
    var max = opts && typeof opts.max === 'number' ? opts.max : Infinity, last = 0, cnt = 0, h;
    while (cnt < max && (h = next(text, last))) {
      if (h.at > last) el.appendChild(document.createTextNode(text.slice(last, h.at)));
      el.appendChild(anchor(h.u, opts));
      cnt++;
      last = h.at + h.u.length;
    }
    if (last < text.length) el.appendChild(document.createTextNode(text.slice(last)));
    return cnt;
  }
  function node(root, opts) {
    if (!root || !root.ownerDocument) return 0;
    var walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null), list = [], t;
    while ((t = walk.nextNode())) {
      if (!t.nodeValue || t.nodeValue.indexOf('://') < 0) continue;
      var p = t.parentElement;
      if (p && p.closest && p.closest(SKIP)) continue;
      list.push(t);
    }
    var cnt = 0;
    list.forEach(function (tn) {
      var f = document.createDocumentFragment(), n = into(f, tn.nodeValue, opts);
      if (!n) return;
      cnt += n;
      tn.parentNode.replaceChild(f, tn);
    });
    return cnt;
  }
  window.vhLinkify = into;
  window.vhLinkifyNode = node;
  window.vhLinkOk = ok;
})();
