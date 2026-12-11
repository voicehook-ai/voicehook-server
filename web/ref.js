/* Bezug einer Aussage auf Karte/Entscheidung (Produktentscheidung 28.10.2026, apps/agent/sayref.py):
   Spricht ein Agent (say mit ref) oder Delta (Werkzeug show_ref) über eine Karte oder Entscheidung,
   schickt der Worker auf `transcript.live` phase=ref {id, ref:{kind:card|decision, id, n?}} beim
   Sprechbeginn und phase=ref_end am Ende bzw. Abbruch des Satzes (voice.html ruft vhRef.on/off).
   Hier: das passende Fenster öffnen, aber nur wenn es zu oder minimiert ist (offene Fenster, Layout und
   Größe des Nutzers bleiben, wie er sie hat), und die Karte/Entscheidung hervorheben (Klasse vh-ref-on,
   ref.css), solange der Satz läuft. Die Fenster zeichnen sich oft neu (decisions.js, Kartenliste):
   ein MutationObserver setzt die Klasse danach wieder. Ids nur [A-Za-z0-9_-], nie in Selektoren
   ungeprüft. Keine Inhalte, kein Log. */
(function () {
  'use strict';
  var OK = /^[A-Za-z0-9_-]{1,64}$/;
  var active = [];   // [{sid, ref}] in Reihenfolge des Sprechbeginns; die jüngste zählt
  var raf = 0;

  function $(id) { return document.getElementById(id); }
  function clean(ref) {
    if (!ref || typeof ref !== 'object' || !OK.test(String(ref.id || ''))) return null;
    if (ref.kind !== 'card' && ref.kind !== 'decision') return null;
    return { kind: ref.kind, id: String(ref.id), n: Number(ref.n) || 0 };
  }
  function selector(ref) {
    return ref.kind === 'decision'
      ? '#vh-opp-dec .vh-dec-it[data-id="' + ref.id + '"], #vh-kb-dech .vh-dec-it[data-id="' + ref.id + '"]'
      : '#vh-cards .vh-card-big[data-id="' + ref.id + '"], #vh-cards .vh-card-row[data-id="' + ref.id + '"]';
  }

  function mark() {
    raf = 0;
    var cur = active.length ? active[active.length - 1].ref : null;
    var want = cur ? Array.prototype.slice.call(document.querySelectorAll(selector(cur))) : [];
    Array.prototype.slice.call(document.querySelectorAll('.vh-ref-on')).forEach(function (e) {
      if (want.indexOf(e) < 0) e.classList.remove('vh-ref-on');
    });
    want.forEach(function (e) { if (!e.classList.contains('vh-ref-on')) e.classList.add('vh-ref-on'); });
    return want;
  }
  function soon() { if (!raf) raf = requestAnimationFrame(mark); }

  function reveal(ref) {
    var want = mark()[0];
    if (!want) return;
    try { want.scrollIntoView({ block: 'nearest', behavior: 'auto' }); } catch (_) {}
  }

  // Fenster öffnen, nur wenn zu/minimiert
  function openDecision(ref) {
    // Inhaber: das Board steht im Kanban (kanban.js vhKbDecHost); offen -> nichts umstellen
    var pan = (window.vhKbDecHost && window.vhKbDecHost()) || $('vh-opp-dec');
    if ((!pan || pan.hidden) && window.vhOppSet) window.vhOppSet('dec', true);
    try { if (window.vhPanMode && window.vhPanMode('dec') === 'min' && window.vhPanSet) window.vhPanSet('dec', 'bottom'); } catch (_) {}
    try { if (window.vhDecRevealId) window.vhDecRevealId(ref.id); } catch (_) {}   // Sektion aufklappen
  }
  function openCard(ref) {
    var ov = $('vh-cards');
    if (!ov || !window.vhCardsOpen) return;
    var big = ov.hidden ? null : ov.querySelector('.vh-card-big');
    if (ov.hidden) window.vhCardsOpen(true, ref.id);                       // zu: direkt auf diese Karte
    else if (big && big.dataset.id !== ref.id) window.vhCardsOpen(true, ref.id);   // eine andere groß: zur gemeinten
    // Liste offen: nichts umstellen, die Zeile wird nur hervorgehoben
  }

  function on(sid, raw) {
    var ref = clean(raw);
    if (!sid || !ref) return;
    active = active.filter(function (a) { return a.sid !== sid; });
    active.push({ sid: sid, ref: ref });
    try { if (ref.kind === 'decision') openDecision(ref); else openCard(ref); } catch (_) {}
    mark();
    // das Fenster zeichnet nach dem Öffnen nach: danach noch einmal setzen und ins Bild holen
    setTimeout(function () { reveal(ref); }, 120);
  }
  function off(sid) {
    var n = active.length;
    active = active.filter(function (a) { return a.sid !== sid; });
    if (active.length !== n) mark();
  }
  function clear() { active = []; mark(); }

  function watch() {
    if (!window.MutationObserver) return;
    var mo = new MutationObserver(function () { if (active.length) soon(); });
    ['vh-opp-dec', 'vh-opp-kanban', 'vh-cards'].forEach(function (id) {
      var el = $(id);
      if (el) mo.observe(el, { childList: true, subtree: true });
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', watch); else watch();

  window.vhRef = { on: on, off: off, clear: clear, active: function () { return active.map(function (a) { return a.ref; }); } };
})();
