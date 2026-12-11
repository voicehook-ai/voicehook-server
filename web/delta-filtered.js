// Gefiltert (stille Caps, Produktentscheidung 10.11., Remo #924): Sätze, die Deltas Ausgabefilter verworfen hat, kommen als
// Topic delta.filtered {reason, text, at} vom Worker, nur an den Besitzer (destination_identities). Reine Logik
// hier; voice.html zeichnet sie im Aktivitätslog als einklappbaren Abschnitt "Gefiltert · n".
// Regeln: nur vom Worker und nur beim Besitzer (vh.owner=1), neueste oben, keine Obergrenze (Portionen mit
// "mehr anzeigen"), unbekannter Grund bleibt als Rohwert sichtbar, nie verworfen.
// node --test: apps/agent/tests/js/delta_filtered.test.cjs.
(() => {
  const W = typeof window !== 'undefined' ? window : globalThis;
  const STEP = 5;     // Einträge je Portion ("mehr anzeigen" zeigt die nächsten)
  const CUT = 90;     // Zeichen, danach "…"; Klick zeigt den ganzen Satz
  // Gründe aus apps/agent/outfilter.py (_drop/_report); "invented:<arten>" trägt die Arten hinter dem Doppelpunkt
  const KNOWN = ['after_handoff', 'leak', 'leak_rest', 'handgriff', 'handgriff_cut', 'partial', 'numlist', 'nothing_new_open_cards', 'wait', 'dedupe',
    'peer', 'cannot', 'no_info', 'invented', 'claim', 'access_refusal', 'unknown_participant',
    'access_refusal_ability', 'cause', 'promise'];

  function parse(raw, now) {
    let o = raw;
    if (typeof raw === 'string') { try { o = JSON.parse(raw); } catch (_) { return null; } }
    if (!o || typeof o !== 'object') return null;
    const reason = String(o.reason == null ? '' : o.reason).trim() || '?';
    const text = String(o.text == null ? '' : o.text).replace(/[\u0000-\u001f]+/g, ' ').trim();
    const at = Number(o.at);
    return { reason, text, at: Number.isFinite(at) && at > 0 ? at * 1000 : (now == null ? Date.now() : now) };
  }

  // Kurzes Klartext-Label über t('filt.r.<grund>'); unbekannt: Rohwert
  function label(reason, t) {
    const r = String(reason == null ? '' : reason), i = r.indexOf(':'), base = i > 0 ? r.slice(0, i) : r;
    if (!KNOWN.includes(base) || typeof t !== 'function') return r;
    const s = t('filt.r.' + base);
    if (!s || s === 'filt.r.' + base) return r;
    const kinds = i > 0 ? r.slice(i + 1).split(',').map((x) => x.trim()).filter(Boolean) : [];
    return kinds.length ? s + ' (' + kinds.join(', ') + ')' : s;
  }

  function store() {
    let items = [], seq = 0, shown = STEP;
    const open = new Set();
    return {
      // ctx.fromWorker: Absender ist der Delta-Worker; ctx.owner: dieser Browser ist Besitzer
      add(raw, ctx) {
        if (!ctx || !ctx.fromWorker || !ctx.owner) return false;
        const e = parse(raw, ctx.now);
        if (!e) return false;
        e.id = ++seq;
        items.push(e);
        return true;
      },
      reset() { items = []; seq = 0; shown = STEP; open.clear(); },
      size() { return items.length; },
      toggle(id) { if (open.has(id)) open.delete(id); else open.add(id); },
      more() { shown += STEP; },
      view() {
        const rows = items.slice().sort((a, b) => b.at - a.at || b.id - a.id).slice(0, shown).map((e) => {
          const cut = e.text.length > CUT, full = open.has(e.id);
          return { id: e.id, at: e.at, reason: e.reason, text: e.text, cut, open: full,
            show: cut && !full ? e.text.slice(0, CUT).replace(/\s+\S*$/, '') + ' …' : e.text };
        });
        return { n: items.length, rows, rest: Math.max(0, items.length - rows.length) };
      },
    };
  }

  const api = { parse, label, store, KNOWN, STEP, CUT };
  W.vhFiltered = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();
