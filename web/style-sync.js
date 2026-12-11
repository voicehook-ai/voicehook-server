// Meine Styles am Konto (Produktentscheidung 08.10.2026): reine Zusammenführ-Logik, ohne DOM und
// ohne Netz, damit sie für sich testbar ist (apps/agent/tests/js/style_sync.test.cjs).
// voice.html holt den Server-Stand (GET /api/me/styles), ruft merge() und schreibt das
// Ergebnis lokal und zum Server (PUT mit base_version).
//
// Regeln (nie lokale Arbeit verlieren):
//  - Vereinigung nach ID; gleiche Parameter = ein Style.
//  - Gleiche ID, abweichende Parameter: nur wenn genau EINE Seite seit dem letzten
//    Abgleich geändert wurde, gilt diese (normaler Sync). Haben beide geändert oder war
//    das Item hier nie abgeglichen: BEIDE behalten, die Server-Fassung als Kopie mit
//    Namenszusatz " (2)". Nie still ersetzen.
//  - Tombstone (auf anderem Gerät gelöscht) löscht hier nur, was auf diesem Gerät schon
//    mit dem Server abgeglichen war und seither unverändert ist. Ein nie hochgeladenes
//    oder seither geändertes lokales Item bleibt (und wird hochgeladen).
//    Ausnahme: unveränderte Vorbelegung (default-styles.js), die ist keine eigene Arbeit.
//  - Unveränderte Vorbelegungen werden nie hochgeladen.
//  - Lesefehler (server kein Array) -> nichts ändern, nichts senden.
(function (root) {
  'use strict';
  const PARAMS = ['name', 'pal', 'palette', 'vals', 'zoom', 'n', 'hd', 'akku', 'akkuCustom'];
  // Vorbelegung erkennen: Zoom und Vorschaubild zählen nicht (ältere Kopien ohne Zoom),
  // akku/hd/n schon (die Vorbelegung hat sie nie, selbst gespeicherte Styles immer).
  const SEED_PARAMS = ['name', 'pal', 'palette', 'vals', 'n', 'hd', 'akku', 'akkuCustom'];
  const NAME_MAX = 24;

  const nz = (v) => (v === undefined ? null : v);
  function canon(v) {
    v = nz(v);
    if (v === null || typeof v !== 'object') return JSON.stringify(v);
    if (Array.isArray(v)) return '[' + v.map(canon).join(',') + ']';
    return '{' + Object.keys(v).filter(k => v[k] !== undefined).sort()
      .map(k => JSON.stringify(k) + ':' + canon(v[k])).join(',') + '}';
  }
  const uOf = (it) => (it && (Number(it.u) || Number(it.t))) || 0;
  const same = (a, b, keys) => keys.every(k => canon(a[k]) === canon(b[k]));
  const sameParams = (a, b) => same(a, b, PARAMS);

  function seedMap(seeds) {
    const m = Object.create(null);
    (Array.isArray(seeds) ? seeds : []).forEach(s => { if (s && typeof s.id === 'string') m[s.id] = s; });
    return m;
  }
  function isSeed(it, seeds) {
    const s = it && seeds[it.id];
    return !!s && same(it, s, SEED_PARAMS);
  }
  function suffixName(name, used) {
    const base0 = String(name || '').trim() || '?';
    for (let k = 2; k < 1000; k++) {
      const suf = ' (' + k + ')';
      const cand = base0.slice(0, NAME_MAX - suf.length) + suf;
      if (!used.has(cand)) return cand;
    }
    return base0.slice(0, NAME_MAX);
  }
  // Form wie der Server sie speichert (style_routes.clean_style): nur bekannte Felder.
  function wire(it, maxImg) {
    const o = { id: it.id, name: String(it.name || '').trim().slice(0, NAME_MAX) };
    if (it.t != null) o.t = Number(it.t);
    if (it.u != null) o.u = Number(it.u);
    o.pal = nz(it.pal); o.palette = nz(it.palette); o.vals = it.vals || {};
    if (it.n != null) o.n = it.n;
    if (it.zoom != null) o.zoom = it.zoom;
    if (typeof it.hd === 'boolean') o.hd = it.hd;
    if (it.akku != null) o.akku = it.akku;
    if (typeof it.akkuCustom === 'boolean') o.akkuCustom = it.akkuCustom;
    if (typeof it.img === 'string') o.img = (maxImg && it.img.length > maxImg) ? '' : it.img;
    return o;
  }
  function normMeta(m) {
    m = m && typeof m === 'object' ? m : {};
    return { base: Object.assign({}, m.base || {}), dead: Object.assign({}, m.dead || {}) };
  }
  const byIdCanon = (list) => {
    const m = {};
    list.forEach(e => { m[e.id] = canon(e); });
    return canon(m);
  };

  // o = { local, server, meta: {base, dead}, seeds, now, newId, maxLive, maxImg, maxTombs }
  // -> { ok, items (neue lokale Liste), push (neue Server-Liste), meta, dirty (PUT nötig),
  //      localChanged, conflicts, removed, added, overflow }
  function merge(o) {
    const local = Array.isArray(o.local) ? o.local : [];
    const meta = normMeta(o.meta);
    if (!Array.isArray(o.server)) {
      return { ok: false, items: local, push: null, meta, dirty: false, localChanged: false,
               conflicts: [], removed: [], added: [], overflow: 0 };
    }
    const server = o.server.filter(e => e && typeof e.id === 'string');
    const now = o.now || Date.now();
    const newId = o.newId || (() => now.toString(36) + Math.floor(Math.random() * 1296).toString(36));
    const maxLive = o.maxLive || 100, maxImg = o.maxImg || 48000, maxTombs = o.maxTombs || 200;
    const seeds = seedMap(o.seeds);
    const S = new Map(server.map(e => [e.id, e]));
    const items = [], push = [], base = {}, dead = {};
    const conflicts = [], removed = [], added = [];
    const names = new Set(local.map(i => i.name));
    server.forEach(e => { if (!e.del) names.add(e.name); });
    const seen = new Set();
    const pushLive = (it, fromServer) => push.push({ e: wire(it, maxImg), srv: fromServer });

    for (const L of local) {
      if (!L || typeof L.id !== 'string') continue;
      seen.add(L.id);
      const s = S.get(L.id), b = meta.base[L.id], seed = isSeed(L, seeds);
      if (!s) {                               // Server kennt es nicht: behalten, hochladen
        items.push(L);
        if (!seed) pushLive(L, false);
        continue;
      }
      if (s.del) {
        const unchanged = b !== undefined && uOf(L) === b;
        if (unchanged || seed) { removed.push(L.id); push.push({ e: s, srv: true }); continue; }
        items.push(L); pushLive(L, false);    // nie abgeglichen oder seither geändert: bleibt
        continue;
      }
      if (sameParams(L, s)) {
        let keep = L;
        if (s.u != null && L.u !== s.u) keep = Object.assign({}, L, { u: s.u });
        if (!keep.img && s.img) keep = Object.assign({}, keep, { img: s.img });
        items.push(keep); push.push({ e: s, srv: true }); base[L.id] = uOf(s);
        continue;
      }
      const localChanged = b === undefined || uOf(L) !== b;
      const serverChanged = b === undefined || uOf(s) !== b;
      if (seed || !localChanged) {            // hier unverändert: Stand vom anderen Gerät
        items.push(s); push.push({ e: s, srv: true }); base[L.id] = uOf(s);
        continue;
      }
      if (!serverChanged) {                   // nur hier geändert
        items.push(L); pushLive(L, false); base[L.id] = b;
        continue;
      }
      // Konflikt: beide behalten, Server-Fassung als Kopie mit Zusatz
      const L2 = Object.assign({}, L, { u: Math.max(now, uOf(s) + 1, uOf(L)) });
      const copy = Object.assign({}, s, { id: newId(), name: suffixName(s.name, names), t: now, u: now });
      delete copy.del;
      names.add(copy.name);
      items.push(L2, copy); pushLive(L2, false); pushLive(copy, false);
      base[L.id] = uOf(s);
      conflicts.push({ id: L.id, copy: copy.id });
    }
    for (const s of server) {
      if (seen.has(s.id)) continue;
      if (s.del) { push.push({ e: s, srv: true }); continue; }
      const d = meta.dead[s.id];
      if (d !== undefined) {
        const b = meta.base[s.id];
        const okDel = b !== undefined ? uOf(s) === b : uOf(s) <= d;
        if (okDel) {                          // hier gelöscht, dort seither unverändert
          push.push({ e: { id: s.id, del: true, u: Math.max(Number(d) || now, uOf(s) + 1) }, srv: false });
          dead[s.id] = d;
          continue;
        }
        // dort nach dem Löschen geändert: Änderung gewinnt (nichts verlieren)
      }
      items.push(s); push.push({ e: s, srv: true }); base[s.id] = uOf(s); added.push(s.id);
    }
    // Hier gelöschte Vorbelegung, die der Server nie hatte: Tombstone, damit sie auch auf
    // den anderen Geräten verschwindet. Andere nie hochgeladene Löschungen: nichts zu tun.
    Object.keys(meta.dead).forEach(id => {
      if (!S.has(id) && !seen.has(id) && seeds[id]) {
        push.push({ e: { id, del: true, u: Number(meta.dead[id]) || now }, srv: false });
        dead[id] = meta.dead[id];
      }
    });
    // Grenzen: Server-Stand bleibt immer drin, neue lokale nur bis maxLive (Rest bleibt
    // lokal und unabgeglichen, also nie durch Tombstones löschbar).
    let live = push.filter(p => !p.e.del && p.srv).length, overflow = 0;
    const out = [];
    push.forEach(p => {
      if (p.e.del || p.srv) { out.push(p.e); return; }
      if (live < maxLive) { out.push(p.e); live++; } else overflow++;
    });
    const tombs = out.filter(e => e.del).sort((a, b) => uOf(b) - uOf(a)).slice(0, maxTombs);
    const keepT = new Set(tombs);
    const finalPush = out.filter(e => !e.del || keepT.has(e));
    return {
      ok: true, items, push: finalPush,
      meta: { base, dead },
      dirty: byIdCanon(finalPush) !== byIdCanon(server),
      localChanged: canon(items) !== canon(local),
      conflicts, removed, added, overflow,
    };
  }

  // Nach erfolgreichem PUT: abgeglichener Stand = gesendete Liste, Löschungen erledigt.
  function afterPush(meta, pushed) {
    const base = {};
    (pushed || []).forEach(e => { if (!e.del) base[e.id] = uOf(e); });
    return { base, dead: {} };
  }

  // Geteilten Style übernehmen: neue ID, Name bei Gleichstand mit Zusatz, nie ersetzen.
  function importShared(items, style, now, newId) {
    const used = new Set((items || []).map(i => i.name));
    const name = String((style && style.name) || '').trim().slice(0, NAME_MAX) || '?';
    const it = wire(Object.assign({}, style, { id: newId(), name: used.has(name) ? suffixName(name, used) : name }), 0);
    it.t = now; it.u = now;
    return it;
  }

  const api = { merge, afterPush, importShared, sameParams, isSeed: (it, seeds) => isSeed(it, seedMap(seeds)),
                suffixName, wire, canon, uOf, PARAMS };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.VHStyleSync = api;
})(typeof window !== 'undefined' ? window : globalThis);
