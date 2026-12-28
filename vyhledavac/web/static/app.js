/* Vyhledávač spojů – webové rozhraní.
 *
 * Server posílá přes Server-Sent Events celý stav hledání po každé změně
 * (dopravce začal, poslal mezistav, skončil, selhal). Všechno, co jde
 * udělat bez nového hledání – řazení, druhy dopravy, přestupy, dopravci,
 * "jen se známou cenou", "skrýt dražší i pomalejší", měna – se počítá
 * tady v prohlížeči, takže přepnutí je okamžité.
 */
(() => {
  'use strict';

  // ---- pomůcky -------------------------------------------------------------
  const $ = sel => document.querySelector(sel);
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  const icon = (name, size = 16, cls = '') => {
    const body = (window.ICONS || {})[name];
    if (!body) return `<span style="display:block;width:${size}px;height:${size}px"></span>`;
    return `<svg class="i ${cls}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
  };
  const pl = (n, one, few, many) => n === 1 ? one : (n >= 2 && n <= 4 ? few : many);
  const minutes = iso => new Date(iso).getTime() / 60000;
  const hhmm = iso => iso ? iso.slice(11, 16) : '';
  const dayOf = iso => iso ? iso.slice(0, 10) : '';
  const dur = m => { m = Math.round(m); const h = Math.floor(m / 60), r = m % 60; return h ? `${h} h ${r} min` : `${r} min`; };
  const DAYS = ['neděle', 'pondělí', 'úterý', 'středa', 'čtvrtek', 'pátek', 'sobota'];
  const store = {
    get(k, d) { try { const v = localStorage.getItem('vs.' + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem('vs.' + k, JSON.stringify(v)); } catch (e) { /* bez úložiště to jde taky */ } },
  };

  // Druhy dopravy: vlak / autobus / MHD. Pěšky a kolo se nepočítají jako přestup.
  const MODE = {
    train: { icon: 'train-front', group: 'train', name: 'Vlak' },
    bus: { icon: 'bus', group: 'bus', name: 'Autobus' },
    metro: { icon: 'train-front-tunnel', group: 'city', name: 'Metro' },
    tram: { icon: 'tram-front', group: 'city', name: 'Tramvaj' },
    ferry: { icon: 'ship', group: 'city', name: 'Loď' },
    bike: { icon: 'bike', group: 'bike', name: 'Na kole' },
    walk: { icon: 'footprints', group: 'walk', name: 'Pěšky' },
    unknown: { icon: 'train-front', group: 'train', name: 'Spoj' },
  };
  const modeOf = leg => MODE[leg.mode] || MODE.unknown;
  const isAccess = leg => leg && (leg.mode === 'walk' || leg.mode === 'bike');
  const fmtDist = m => m == null ? '' : (m >= 1000 ? `${(m / 1000).toFixed(1).replace('.', ',')} km` : `${Math.round(m)} m`);
  const ALL_GROUPS = ['train', 'bus', 'city'];
  const RISKY_TRANSFER = 3;   // min – kratší přestup označíme jako riskantní

  // Druh místa v našeptávači.
  const PLACE_KIND = {
    c: { icon: 'map-pin', name: 'obec' },
    t: { icon: 'train-front', name: 'vlak' },
    b: { icon: 'bus', name: 'autobus' },
    a: { icon: 'map-pin', name: 'adresa' },
  };
  const zonesText = z => !z || !z.length ? '' : (z.length === 1 ? `zóna ${z[0]}` : `zóny ${z.join(', ')}`);
  // "Jihomoravský kraj · IDS JMK · zóna 100" – nebo stát u zahraničí.
  // Přesahy: místo patří i do jiného systému ("také IDESKA zóna 932").
  const alsoText = p => Object.entries((p && p.systems) || {}).map(([s, z]) => `také ${s}${z.length ? ' ' + z.join(', ') : ''}`).join(' · ');
  const placeMeta = p => p ? (p.country ? [p.country, p.local] : [p.kraj, p.ids, zonesText(p.zones), alsoText(p)]).filter(Boolean).join(' · ') : '';

  // ---- stav ----------------------------------------------------------------
  const MAX_PAX = 9;
  function loadPax() {
    const saved = store.get('pax', null);
    if (Array.isArray(saved) && saved.length) {
      return saved.slice(0, MAX_PAX).map(p => ({
        age: Math.max(0, Math.min(120, parseInt(p.age, 10) || 0)), isic: !!p.isic, skFree: !!p.skFree, dTicket: !!p.dTicket, klima: !!p.klima,
        inKarta: ['25', '50', '100'].includes(String(p.inKarta)) ? String(p.inKarta) : '',
      }));
    }
    return [{ age: store.get('age', 26), isic: store.get('isic', false), skFree: store.get('skFree', false), dTicket: false, klima: false, inKarta: '' }];
  }
  // Předplatné IDS: [{pax: index cestujícího | 'all', system: 'PID', zones: 'P, 0, B'}]
  function loadPasses() {
    const saved = store.get('passes', []);
    return Array.isArray(saved) ? saved.filter(e => e && typeof e.system === 'string').slice(0, 20).map(e => ({
      pax: e.pax === 'all' ? 'all' : Math.max(0, parseInt(e.pax, 10) || 0),
      system: e.system, zones: String(e.zones || ''),
    })) : [];
  }
  const pad = n => String(n).padStart(2, '0');
  const isoDate = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const todayIso = () => isoDate(new Date());
  const addDaysIso = n => { const d = new Date(); d.setDate(d.getDate() + n); return isoDate(d); };
  const weekendIso = () => { const d = new Date(); const delta = (6 - d.getDay() + 7) % 7 || 7; d.setDate(d.getDate() + delta); return isoDate(d); };
  const nowTime = () => { const d = new Date(); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; };
  function loadRoutes() {
    const saved = store.get('routes', []);
    return Array.isArray(saved) ? saved.filter(r => r && r.from && r.to).slice(0, 5) : [];
  }
  const S = {
    meta: null,
    providersOn: null,            // Set jmen – nastaví se po načtení meta
    sheet: null,                  // otevřený panel: pax | sources | ways | settings
    filtersOpen: false,           // filtry na úzké obrazovce
    problemsOpen: false,
    offersOpen: false,
    catalogCountry: '',
    catalogType: '',
    catalogQuery: '',
    catalogItems: null,
    catalogLoading: false,
    diagOpen: false,
    trace: [],                    // průběh rozhodování (načte se až v diagnostice)
    hacksOn: new Set(store.get('hacks', ['split_ticket', 'ids_ticket', 'idos_complete', 'obb_partial', 'hub_transfer', 'cd_europe_border', 'cd_europe_beyond', 'regional_pass', 'night_train'])),
    // Cestující: [{age, isic, skFree, dTicket}] – starší verze ukládala jednoho do kořene.
    pax: loadPax(),
    passes: loadPasses(),
    routes: loadRoutes(),
    modes: [...ALL_GROUPS],
    maxT: 'any',
    buffer: 0,
    onlyPriced: store.get('onlyPriced', false),
    // pouze spojení (jízdní řád) bez zjišťování cen a bez travel hacků
    connectionsOnly: store.get('connectionsOnly', false),
    // Přístup na zastávku / ze zastávky (Mapy.cz): 'none' | 'walk' | 'bike'
    originAccess: store.get('originAccess', 'none'),
    destinationAccess: store.get('destinationAccess', 'none'),
    originCoords: null,
    destinationCoords: null,
    maxOriginMin: store.get('maxOriginMin', ''),
    maxDestMin: store.get('maxDestMin', ''),
    mapyOpen: false,
    mapyBusy: false,
    // jen regionální vlaky v Německu a Rakousku – posílá se se hledáním (ptá se tak i DB a ÖBB)
    regional: store.get('regional', false),
    pareto: store.get('pareto', true),
    sameDep: store.get('sameDep', true),   // skrýt horší spoje se stejným odjezdem
    sort: store.get('sort', 'earliest'),
    off: new Set(),               // vypnutí dopravci (podle jména na úseku)
    open: null,
    stopsOpen: new Set(),
    routeMaps: new Map(),         // id spoje -> {status, data, error}
    cur: store.get('cur', 'CZK'),
    data: null,                   // poslední snímek ze serveru
    searching: false,
    sid: null,
    es: null,
    clientError: '',
    // Cenový kalendář (±3 dny)
    calData: null,
    calLoading: false,
    calId: null,
    calEs: null,
    calError: '',
  };

  // Hack s jízdenkami IDS přibyl později – zapnout ho jednou i těm, kdo už
  // mají výběr hacků uložený.
  if (!store.get('idsHackOffered', false)) {
    S.hacksOn.add('ids_ticket');
    store.set('idsHackOffered', true);
    store.set('hacks', [...S.hacksOn]);
  }
  // Přestupy v Praze/Brně, Včasná Evropa a regionální jízdenky – také jednou zapnout.
  if (!store.get('euroHacksOffered3', false)) {
    ['idos_complete', 'obb_partial', 'hub_transfer', 'cd_europe_border', 'cd_europe_beyond', 'regional_pass'].forEach(h => S.hacksOn.add(h));
    store.set('euroHacksOffered3', true);
    store.set('hacks', [...S.hacksOn]);
  }
  // Noční vlaky – synchronizace s výchozím nastavením na serveru.
  if (!store.get('nightHackOffered', false)) {
    S.hacksOn.add('night_train');
    store.set('nightHackOffered', true);
    store.set('hacks', [...S.hacksOn]);
  }

  // ---- formulář ------------------------------------------------------------
  const form = $('#search-form');
  const fFrom = $('#f-from'), fTo = $('#f-to'), fDate = $('#f-date'), fTime = $('#f-time'), fRet = $('#f-ret');

  function initForm() {
    const last = store.get('last', null);
    fFrom.value = last ? last.from : 'Praha';
    fTo.value = last ? last.to : 'Brno';
    fDate.value = todayIso();
    fTime.value = nowTime();
    fRet.value = store.get('roundTrip', '');
    $('#swap-btn').innerHTML = icon('arrow-left-right', 18);
    suggester(fFrom);
    suggester(fTo);
  }

  function remember(from, to) {
    const history = store.get('history', []).filter(n => n !== from && n !== to);
    store.set('history', [from, to, ...history].slice(0, 20));
    store.set('last', { from, to });
    const entry = { from, to, originAccess: S.originAccess, destinationAccess: S.destinationAccess };
    S.routes = [entry, ...S.routes.filter(r => !(r.from === from && r.to === to && (r.originAccess || 'none') === S.originAccess && (r.destinationAccess || 'none') === S.destinationAccess))].slice(0, 5);
    store.set('routes', S.routes);
  }

  // ---- našeptávač zastávek a adres -------------------------------------------
  // Jeden seznam pod aktivním polem. Leží mimo formulář,
  // pozice se počítá z buňky pole.
  const sugBox = document.createElement('div');
  sugBox.className = 'suggest';
  sugBox.id = 'suggest-list';
  sugBox.setAttribute('role', 'listbox');
  sugBox.hidden = true;
  document.body.appendChild(sugBox);
  const sug = { input: null, items: [], active: -1, seq: 0, timer: null };

  function highlight(name, q) {
    // Zvýraznit začátky slov, které odpovídají dotazu (bez ohledu na diakritiku).
    const fold = t => t.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
    const words = fold(q).split(/[^a-z0-9]+/).filter(Boolean);
    if (!words.length) return esc(name);
    const folded = fold(name);
    const marks = new Array(name.length).fill(false);
    words.forEach(w => {
      const re = new RegExp(`(^|[^a-z0-9])(${w})`, 'g');   // slova jsou jen [a-z0-9]
      let m;
      while ((m = re.exec(folded))) { const start = m.index + m[1].length; for (let i = start; i < start + w.length; i++) marks[i] = true; }
    });
    let out = '', on = false;
    for (let i = 0; i < name.length; i++) {
      if (marks[i] !== on) { out += marks[i] ? '<mark>' : '</mark>'; on = marks[i]; }
      out += esc(name[i]);
    }
    return out + (on ? '</mark>' : '');
  }

  function placeSub(p) {
    if (p.kind === 'a') {
      return [p.label || 'adresa', p.location, 'Mapy.cz'].filter(Boolean).join(' · ');
    }
    const parts = [p.country && p.kind === 'c' ? 'město' : PLACE_KIND[p.kind] ? PLACE_KIND[p.kind].name : ''];
    if (p.obec && p.obec !== p.name) parts.push(p.obec);
    if (p.okres && p.kind === 'c' && p.okres !== p.name && p.kraj !== 'Hlavní město Praha') parts.push(`okres ${p.okres}`);
    parts.push(placeMeta(p));
    return parts.filter(Boolean).join(' · ');
  }

  function renderSuggest() {
    const { input, items, active } = sug;
    if (!input || !items.length || document.activeElement !== input) { closeSuggest(); return; }
    const q = input.value;
    sugBox.innerHTML = items.map((p, i) => {
      if (p.history) {
        return `<div class="sg-item" role="option" id="sg-${i}" data-i="${i}" aria-selected="${i === active}">
          <span class="sg-icon">${icon('rotate-ccw', 16)}</span><span class="sg-text"><span class="sg-name">${esc(p.name)}</span><span class="sg-sub">nedávno hledané</span></span></div>`;
      }
      const k = PLACE_KIND[p.kind] || PLACE_KIND.c;
      return `<div class="sg-item" role="option" id="sg-${i}" data-i="${i}" aria-selected="${i === active}">
        <span class="sg-icon">${icon(k.icon, 16)}</span>
        <span class="sg-text"><span class="sg-name">${highlight(p.name, q)}</span><span class="sg-sub">${esc(placeSub(p))}</span></span></div>`;
    }).join('');
    const cell = input.closest('.place') || input;
    const r = cell.getBoundingClientRect();
    const maxW = Math.max(220, window.innerWidth - 16);
    const width = Math.min(Math.max(r.width, 320), maxW);
    const left = Math.max(8, Math.min(r.left, window.innerWidth - width - 8));
    sugBox.style.left = `${left + window.scrollX}px`;
    sugBox.style.top = `${r.bottom + window.scrollY}px`;
    sugBox.style.width = `${width}px`;
    sugBox.hidden = false;
    input.setAttribute('aria-expanded', 'true');
    if (active >= 0) input.setAttribute('aria-activedescendant', `sg-${active}`);
    else input.removeAttribute('aria-activedescendant');
  }

  function closeSuggest() {
    sugBox.hidden = true;
    if (sug.input) { sug.input.setAttribute('aria-expanded', 'false'); sug.input.removeAttribute('aria-activedescendant'); }
    sug.items = []; sug.active = -1;
  }

  async function loadSuggest(input) {
    const q = input.value.trim();
    const seq = ++sug.seq;
    if (!q) {
      sug.items = store.get('history', []).slice(0, 8).map(name => ({ name, history: true }));
      sug.active = -1; sug.input = input;
      return renderSuggest();
    }
    try {
      const res = await fetch(`/api/stations?q=${encodeURIComponent(q)}&limit=10&addresses=1`);
      const data = await res.json();
      if (seq !== sug.seq || sug.input !== input) return;      // mezitím psal dál
      sug.items = data.places || [];
      sug.active = -1;
      renderSuggest();
    } catch (e) { /* bez našeptávače se dá hledat taky */ }
  }

  function pickSuggest(i) {
    const p = sug.items[i];
    if (!p || !sug.input) return;
    sug.input.value = p.name;
    const isOrigin = sug.input === fFrom;
    const hasCoords = p.lat != null && p.lon != null;
    if (isOrigin) {
      S.originCoords = hasCoords ? { lat: p.lat, lon: p.lon } : null;
      if (p.kind === 'a' && S.originAccess === 'none') {
        S.originAccess = 'walk';
        persistOptions();
        renderControls();
        toast('Vybrána adresa – zapnuto „Na zastávku: Pěšky“ (lze přepnout na Kolo).');
      }
    } else {
      S.destinationCoords = hasCoords ? { lat: p.lat, lon: p.lon } : null;
      if (p.kind === 'a' && S.destinationAccess === 'none') {
        S.destinationAccess = 'walk';
        persistOptions();
        renderControls();
        toast('Vybrána adresa – zapnuto „Ze zastávky: Pěšky“ (lze přepnout na Kolo).');
      }
    }
    const next = isOrigin ? fTo : fDate;
    closeSuggest();
    next.focus();
  }

  function suggester(input) {
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-controls', 'suggest-list');
    input.setAttribute('aria-expanded', 'false');
    input.setAttribute('spellcheck', 'false');
    input.addEventListener('input', () => {
      if (input === fFrom) S.originCoords = null;
      else if (input === fTo) S.destinationCoords = null;
      sug.input = input;
      clearTimeout(sug.timer);
      sug.timer = setTimeout(() => loadSuggest(input), 110);
    });
    input.addEventListener('focus', () => { sug.input = input; loadSuggest(input); });
    input.addEventListener('blur', () => setTimeout(() => { if (document.activeElement !== input) closeSuggest(); }, 120));
    input.addEventListener('keydown', ev => {
      if (sugBox.hidden || sug.input !== input) {
        if (ev.key === 'ArrowDown') { loadSuggest(input); ev.preventDefault(); }
        return;
      }
      const n = sug.items.length;
      if (ev.key === 'ArrowDown') { sug.active = (sug.active + 1) % n; renderSuggest(); ev.preventDefault(); }
      else if (ev.key === 'ArrowUp') { sug.active = sug.active <= 0 ? n - 1 : sug.active - 1; renderSuggest(); ev.preventDefault(); }
      else if (ev.key === 'Enter' && sug.active >= 0) { pickSuggest(sug.active); ev.preventDefault(); }
      else if (ev.key === 'Escape') { closeSuggest(); ev.preventDefault(); }
      else if (ev.key === 'Tab' && sug.active >= 0) { pickSuggest(sug.active); }
    });
  }

  // mousedown místo click – jinak pole ztratí fokus dřív, než se výběr zapíše
  sugBox.addEventListener('mousedown', ev => {
    const item = ev.target.closest('.sg-item');
    if (!item) return;
    ev.preventDefault();
    pickSuggest(Number(item.dataset.i));
  });
  window.addEventListener('resize', () => { if (!sugBox.hidden) renderSuggest(); });

  // ---- hledání -------------------------------------------------------------
  function buildRequestBody() {
    const providers = S.providersOn ? [...S.providersOn] : [];
    const trainsOnly = S.modes.length === 1 && S.modes[0] === 'train';
    return {
      from: fFrom.value.trim(), to: fTo.value.trim(), date: fDate.value, time: fTime.value,
      passengers: S.pax.map((p, i) => ({ age: Number(p.age), isic: p.isic, skFree: p.skFree, dTicket: p.dTicket, klima: p.klima, inKarta: p.inKarta || '', passes: passesFor(i) })),
      providers, hacks: S.connectionsOnly ? [] : [...S.hacksOn], regional: S.regional,
      trainsOnly,
      connectionsOnly: S.connectionsOnly,
      roundTrip: S.connectionsOnly ? null : (fRet.value || null),
      originAccess: S.originAccess,
      destinationAccess: S.destinationAccess,
      originCoords: S.originAccess !== 'none' ? S.originCoords : null,
      destinationCoords: S.destinationAccess !== 'none' ? S.destinationCoords : null,
      maxOriginMinutes: S.maxOriginMin ? Number(S.maxOriginMin) : null,
      maxDestinationMinutes: S.maxDestMin ? Number(S.maxDestMin) : null,
    };
  }

  async function startSearch(ev, fresh = false) {
    if (ev) ev.preventDefault();
    if (!S.providersOn) return toast('Načítám nastavení, zkuste to za okamžik.');
    const body = buildRequestBody();
    if (fresh === true) body.fresh = true;
    if (!body.providers.length) return toast('Vyberte alespoň jeden zdroj dat.');
    store.set('roundTrip', fRet.value);
    if (!body.from || !body.to) return toast('Vyplňte odkud a kam.');
    // Pokud uživatel změnil trasu, zavřeme starý cenový kalendář pro jinou trasu.
    if (S.calData && S.calData.query && (S.calData.query.from !== body.from || S.calData.query.to !== body.to)) {
      closeCalendar();
    }
    closeStream();
    S.clientError = '';
    S.searching = true;
    S.open = null;
    S.stopsOpen.clear();
    S.routeMaps.clear();
    S.off.clear();
    S.problemsOpen = false;
    S.trace = [];
    S.data = {
      done: false,
      query: {
        from: body.from, to: body.to, departure: `${body.date}T${body.time}`,
        roundTrip: body.roundTrip, trainsOnly: body.trainsOnly, connectionsOnly: body.connectionsOnly,
        originAccess: body.originAccess, destinationAccess: body.destinationAccess,
      },
      providers: body.providers.map(name => ({ name, status: 'running', detail: 'hledám…' })),
      problems: [], journeys: [],
    };
    remember(body.from, body.to);
    renderQuickBar();
    renderResults();
    let res;
    try {
      res = await fetch('/api/search', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    } catch (e) {
      return failClient('Server vyhledávače neodpovídá. Běží ještě okno s programem?');
    }
    const json = await res.json().catch(() => ({}));
    if (!res.ok) return failClient(json.error || 'Hledání se nepodařilo spustit.');
    S.sid = json.id;
    const es = new EventSource(`/api/search/${json.id}/events`);
    S.es = es;
    es.onmessage = msg => {
      const data = JSON.parse(msg.data);
      if (data.id !== S.sid) return;
      S.data = data;
      if (data.done) { S.searching = false; closeStream(); announce(); }
      scheduleResults();
    };
    es.onerror = () => {
      if (S.es !== es) return;
      closeStream();
      if (S.searching) failClient('Spojení se serverem se přerušilo. Zobrazuji, co stihlo dorazit.');
    };
  }

  // Snímky chodí rychleji, než má smysl kreslit – nejvýš jednou za snímek obrazovky.
  let resultsPlanned = false;
  function scheduleResults() {
    if (document.hidden || resultsPlanned) { if (document.hidden) renderResults(); return; }
    resultsPlanned = true;
    requestAnimationFrame(() => { resultsPlanned = false; renderResults(); });
  }

  // Čtečce obrazovky řekneme výsledek jednou, ne každý přibylý řádek.
  const SORT_NAMES = { earliest: 'podle odjezdu', cheapest: 'od nejlevnějšího', fastest: 'od nejrychlejšího', fewest: 'podle počtu přestupů' };
  function announce() {
    const n = visibleJourneys().length;
    $('#status').textContent = `${n} ${pl(n, 'spoj', 'spoje', 'spojů')}, seřazeno ${SORT_NAMES[S.sort]}.`;
  }

  function failClient(message) {
    S.searching = false;
    S.clientError = message;
    if (S.data) S.data.done = true;
    renderResults();
  }

  function closeStream() {
    if (S.es) { S.es.close(); S.es = null; }
  }

  async function cancelSearch() {
    if (!S.sid) return;
    try { await fetch(`/api/search/${S.sid}/cancel`, { method: 'POST' }); } catch (e) { /* server stejně skončí */ }
  }

  // ---- cenový kalendář (±3 dny) -------------------------------------------
  async function startCalendar() {
    if (!S.providersOn) return toast('Načítám nastavení, zkuste to za okamžik.');
    const body = buildRequestBody();
    if (!body.from || !body.to) return toast('Vyplňte odkud a kam.');
    if (!body.providers.length) return toast('Vyberte alespoň jeden zdroj dat.');
    body.days = 7;
    closeCalStream();
    S.calError = '';
    S.calLoading = true;
    S.calId = null;
    S.calData = {
      done: false,
      query: { from: body.from, to: body.to, date: body.date, trainsOnly: body.trainsOnly },
      providers: [],
      days: [],
    };
    remember(body.from, body.to);
    renderQuickBar();
    renderCalendar();
    let res;
    try {
      res = await fetch('/api/calendar', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    } catch (e) {
      S.calLoading = false;
      S.calError = 'Server vyhledávače neodpovídá.';
      return renderCalendar();
    }
    const json = await res.json().catch(() => ({}));
    if (!res.ok) {
      S.calLoading = false;
      S.calError = json.error || 'Cenový kalendář se nepodařilo spustit.';
      return renderCalendar();
    }
    S.calId = json.id;
    const es = new EventSource(`/api/calendar/${json.id}/events`);
    S.calEs = es;
    es.onmessage = msg => {
      const data = JSON.parse(msg.data);
      if (data.id !== S.calId) return;
      S.calData = data;
      if (data.error) S.calError = data.error;
      if (data.done) { S.calLoading = false; closeCalStream();  }
      renderCalendar();
    };
    es.onerror = () => {
      if (S.calEs !== es) return;
      closeCalStream();
      if (S.calLoading) {
        S.calLoading = false;
        S.calError = 'Spojení se serverem se přerušilo.';
        renderCalendar();
      }
    };
  }

  function closeCalStream() {
    if (S.calEs) { S.calEs.close(); S.calEs = null; }
  }

  async function cancelCalendar() {
    if (!S.calId) return;
    try { await fetch(`/api/calendar/${S.calId}/cancel`, { method: 'POST' }); } catch (e) { /* server stejně skončí */ }
  }

  function closeCalendar() {
    if (S.calLoading) cancelCalendar();
    closeCalStream();
    S.calLoading = false;
    S.calId = null;
    S.calData = null;
    S.calError = '';
  }

  // ---- odvozená data spoje --------------------------------------------------
  function enrich(j) {
    // HAFAS vkládá i nulové "přesuny" v rámci jedné stanice – nic neříkají
    // a schovaly by box s přestupem mezi vlaky.
    const legs = j.legs.filter(l => !(l.mode === 'walk' && l.from === l.to && minutes(l.arr) - minutes(l.dep) < 1));
    j = { ...j, legs };
    const vehicles = legs.filter(l => !isAccess(l));
    const waits = [];
    for (let i = 1; i < vehicles.length; i++) {
      const prev = vehicles[i - 1], next = vehicles[i];
      waits.push({ at: next.from, gap: Math.round(minutes(next.dep) - minutes(prev.arr)), prev, next });
    }
    return {
      ...j, vehicles, waits,
      depM: minutes(j.dep), arrM: minutes(j.arr),
      realTransfers: Math.max(0, vehicles.length - 1),
      minWait: waits.length ? Math.min(...waits.map(w => w.gap)) : Infinity,
      groups: [...new Set(vehicles.map(v => modeOf(v).group))],
      carriers: vehicles.length ? [...new Set(vehicles.map(v => v.carrier || j.provider))] : [j.provider],
      walkMin: j.legs.filter(l => l.mode === 'walk').reduce((s, l) => s + minutes(l.arr) - minutes(l.dep), 0),
      bikeMin: j.legs.filter(l => l.mode === 'bike').reduce((s, l) => s + minutes(l.arr) - minutes(l.dep), 0),
      accessDistM: j.legs.filter(isAccess).reduce((s, l) => s + (l.distanceM || 0), 0),
    };
  }

  // Obohacení spojů ze serveru kešujeme po dobu jednoho snímku (S.data).
  const enrichedCache = { src: null, list: [] };
  function getEnriched() {
    const raw = S.data ? S.data.journeys : null;
    if (!raw || !raw.length) return [];
    if (enrichedCache.src !== raw) {
      enrichedCache.src = raw;
      enrichedCache.list = raw.map(enrich);
    }
    return enrichedCache.list;
  }

  // Se zpáteční jízdenkou se řadí podle ceny tam i zpět.
  const priceKey = j => j.roundTrip ? j.roundTrip.price : (j.price == null ? Infinity : j.price * (roundTripOn() ? 2 : 1));
  const roundTrip = j => j.roundTrip;
  function roundTripOn() { return !!(S.data && S.data.query && S.data.query.roundTrip); }
  function connectionsOnlyOn() { return !!(S.data && S.data.query && S.data.query.connectionsOnly); }
  const SORTERS = {
    fastest: (a, b) => a.minutes - b.minutes || a.depM - b.depM,
    fewest: (a, b) => a.realTransfers - b.realTransfers || a.minutes - b.minutes,
    cheapest: (a, b) => priceKey(a) - priceKey(b) || a.depM - b.depM,
    earliest: (a, b) => a.depM - b.depM || a.minutes - b.minutes,
  };

  function visibleJourneys() {
    const connOnly = connectionsOnlyOn();
    const activeSort = connOnly && S.sort === 'cheapest' ? 'earliest' : S.sort;
    return getEnriched()
      .filter(j => j.groups.every(g => S.modes.includes(g)))
      .filter(j => S.maxT === 'any' || j.realTransfers <= Number(S.maxT))
      .filter(j => j.realTransfers === 0 || j.minWait >= S.buffer)
      .filter(j => !j.carriers.some(c => S.off.has(c)))
      .filter(j => connOnly || !S.onlyPriced || j.price != null)
      .filter(j => connOnly || !S.pareto || !j.dominated)
      .filter(sameDepartureFilter())
      .sort(SORTERS[activeSort]);
  }

  // Spoje se stejným odjezdem: nechat jen ty, které za něco stojí.
  //  - přijede později a není levnější -> pryč (levnější pozdější zůstane),
  //  - stejný příjezd i cena -> zůstane ten s méně přestupy,
  //  - pořád shoda -> přímý prodej u dopravce před e-shopem IDOS, jinak náhodně jeden (náhoda je pevná po dobu načtené stránky,
  //    ať výběr při každém překreslení neposkakuje).
  // Neznámou cenu nelze porovnat, takový spoj se kvůli ceně neskrývá.
  const TIE_SALT = Math.random().toString(36).slice(2);
  function tieRank(id) {
    let h = 2166136261;
    for (const c of TIE_SALT + id) { h ^= c.charCodeAt(0); h = Math.imul(h, 16777619); }
    return h >>> 0;
  }

  function beats(b, a) {
    // Je spoj b (se stejným odjezdem) lepší než a natolik, že a skryjeme?
    const known = a.price != null && b.price != null;
    if (b.arrM < a.arrM) return known && b.price <= a.price;
    if (b.arrM > a.arrM) return false;
    // stejný příjezd
    if (known && b.price !== a.price) return b.price < a.price;
    if (!known && (a.price != null || b.price != null)) return false;
    if (b.realTransfers !== a.realTransfers) return b.realTransfers < a.realTransfers;
    // stejná jízdenka za stejnou cenu: radši přímo u dopravce než přes IDOS
    if ((a.provider === 'IDS') !== (b.provider === 'IDS')) return a.provider === 'IDS';
    return tieRank(b.id) < tieRank(a.id);
  }

  function sameDepartureFilter() {
    if (!S.sameDep) return () => true;
    let groups = null;
    let srcList = null;
    return (j, _, list) => {
      if (list !== srcList) {
        srcList = list;
        groups = new Map();
        for (const item of list) {
          let g = groups.get(item.depM);
          if (!g) { g = []; groups.set(item.depM, g); }
          g.push(item);
        }
      }
      const group = groups.get(j.depM);
      if (!group || group.length < 2) return true;
      return !group.some(o => o !== j && beats(o, j));
    };
  }

  // ---- peníze --------------------------------------------------------------
  function money(czk) {
    if (czk == null) return '';
    if (S.cur === 'EUR') {
      const rate = (S.meta && S.meta.eurRate) || 25;
      return (czk / rate).toFixed(2).replace('.', ',') + ' €';
    }
    return Math.round(czk).toLocaleString('cs-CZ') + ' Kč';
  }

  function priceText(j) {
    if (j.price != null) return money(j.price);
    if (connectionsOnlyOn()) return 'Pouze spojení';
    // známá je jen část jízdenek – zbytek je potřeba koupit u dopravce
    if (j.knownPrice != null) return 'od ' + money(j.knownPrice) + ' + ?';
    return { sold_out: 'Vyprodáno', not_bookable: 'Nelze koupit online' }[j.fareStatus] || 'Cena neznámá';
  }

  function bestFare(j) {
    if (!j.fares || !j.fares.length) return null;
    if (j.price != null) {
      const avail = j.fares.find(f => f.czk != null && f.status === 'available' && Math.abs(f.czk - j.price) < 0.5);
      if (avail) return avail;
      const match = j.fares.find(f => f.czk != null && Math.abs(f.czk - j.price) < 0.5);
      if (match) return match;
    }
    const priced = j.fares.filter(f => f.czk != null).sort((a, b) => a.czk - b.czk);
    return priced[0] || j.fares[0];
  }

  function originalFare(j) {
    // Cena v cizí měně: ukážeme i originál, ať je vidět, co dopravce účtuje.
    const fare = bestFare(j);
    if (!fare || fare.currency === 'CZK' || fare.currency === S.cur) return '';
    return `${fare.amount.toFixed(2).replace('.', ',')} ${fare.currency === 'EUR' ? '€' : fare.currency}`;
  }

  // ---- vykreslení ----------------------------------------------------------
  // Stránka se skládá z několika boxů. Každý se přepíše, jen když se jeho
  // obsah opravdu změnil – snímky ze serveru chodí i několikrát za sekundu
  // a uživatel mezitím může klikat, psát nebo číst rozbalený detail.
  function put(el, html) {
    if (!el || el.vsHtml === html) return;
    el.vsHtml = html;
    const act = el.contains(document.activeElement) ? document.activeElement : null;
    el.innerHTML = html;
    if (act && act.dataset && act.dataset.act) {
      const same = [...el.querySelectorAll(`[data-act="${act.dataset.act}"]`)]
        .find(x => x.dataset.key === act.dataset.key && (x.type !== 'radio' || x.value === act.value));
      if (same) same.focus({ preventScroll: true });
    }
  }

  const transfersText = n => n ? `${n} ${pl(n, 'přestup', 'přestupy', 'přestupů')}` : 'přímý spoj';
  const listed = (names, max = 3) => names.length <= max ? names.join(', ').replace(/, ([^,]*)$/, ' a $1')
    : `${names.slice(0, max).join(', ')} a ${pl(names.length - max, 'jeden další', `${names.length - max} další`, `${names.length - max} dalších`)}`;
  const dayLabel = iso => { const d = new Date(iso + 'T12:00'); return isNaN(d) ? iso : `${DAYS[d.getDay()]} ${d.getDate()}. ${d.getMonth() + 1}. ${d.getFullYear()}`; };

  function render() {
    renderControls();
    renderResults();
  }

  function renderControls() {
    document.querySelectorAll('#cur-seg input').forEach(i => { i.checked = i.value === S.cur; });
    renderAccessBar();
    renderMapyPanel();
    renderQuickBar();
    renderSheet();
  }

  function accessSeg(name, current, ariaLabel) {
    const opts = [
      ['none', 'Zastávka', null],
      ['walk', 'Pěšky', 'footprints'],
      ['bike', 'Na kole', 'bike'],
    ];
    return `<div class="seg seg-dark access-seg" role="radiogroup" aria-label="${ariaLabel}">${opts.map(([v, label, ic]) =>
      `<label><input type="radio" name="${name}" value="${v}" data-act="seg" data-key="${name}" ${current === v ? 'checked' : ''}><span>${ic ? icon(ic, 13) : ''}${label}</span></label>`
    ).join('')}</div>`;
  }

  function renderAccessBar() {
    const box = $('#access-bar');
    if (!box) return;
    fFrom.placeholder = S.originAccess !== 'none' ? 'Adresa (např. Domanín 87)' : 'Zastávka nebo obec';
    fTo.placeholder = S.destinationAccess !== 'none' ? 'Adresa (např. Telč, náměstí)' : 'Zastávka nebo obec';
    const mapyInfo = S.meta && S.meta.mapy ? S.meta.mapy : { configured: false };
    const mapyLabel = mapyInfo.configured ? 'Mapy.cz API ✓' : 'Mapy.cz API';
    put(box, `<div class="access-group"><span class="access-label">Na zastávku</span>${accessSeg('originAccess', S.originAccess, 'Na zastávku')}</div>`
      + `<div class="access-group"><span class="access-label">Ze zastávky</span>${accessSeg('destinationAccess', S.destinationAccess, 'Ze zastávky')}</div>`
      + `<button type="button" class="access-mapy-btn ${mapyInfo.configured ? 'on' : ''}" data-act="mapy-toggle" aria-expanded="${S.mapyOpen}" title="Nastavení Mapy.cz REST API klíče a časových limitů chůze/kola"><span class="dot"></span>${icon('map', 13)}<span>${mapyLabel}</span>${icon(S.mapyOpen ? 'chevron-up' : 'chevron-down', 13)}</button>`);
  }

  function renderMapyPanel() {
    const box = $('#mapy-panel');
    if (!box) return;
    if (!S.mapyOpen) { put(box, ''); return; }
    const m = (S.meta && S.meta.mapy) || { configured: false, source: null, masked: '' };
    const statusText = m.source === 'env'
      ? `Aktivní z proměnné prostředí <code>MAPY_CZ_API_KEY</code> (<code>${esc(m.masked)}</code>).`
      : m.source === 'file'
        ? `Uložen lokálně (<code>${esc(m.masked)}</code>).`
        : 'Klíč není nastaven – cesta z adresy i mapa celé trasy fungují i bez něj (odhad + OpenStreetMap + odkazy do Mapy.com); s bezplatným klíčem získáte přesné pěší/cyklo trasy, podklady Mapy.cz a našeptávač adres.';
    put(box, `<div class="mapy-panel-box">
      <div class="mapy-cell">
        <span class="mapy-title">Mapy.cz REST API klíč</span>
        <span class="mapy-hint">${statusText}</span>
        <div class="mapy-key-row">
          <input type="password" id="mapy-key-input" placeholder="Vložte Mapy.cz API klíč…" autocomplete="off" ${S.mapyBusy ? 'disabled' : ''}>
          <button type="button" class="btn main" data-act="mapy-save" ${S.mapyBusy ? 'disabled' : ''}>Uložit klíč</button>
          ${m.source === 'file' ? `<button type="button" class="btn" data-act="mapy-clear" ${S.mapyBusy ? 'disabled' : ''}>Smazat</button>` : ''}
        </div>
        <span class="mapy-hint">Klíč získáte zdarma na <a href="https://developer.mapy.com/" target="_blank" rel="noopener">developer.mapy.com</a> (250 000 kreditů/měsíc zdarma). Ukládá se jen lokálně.</span>
      </div>
      <div class="mapy-cell">
        <span class="mapy-title">Limity cesty na zastávku / ze zastávky</span>
        <div class="mapy-limits">
          <label>Na zastávku max. <input type="number" min="5" max="180" value="${esc(S.maxOriginMin)}" placeholder="auto" data-act="max-origin-min"> min</label>
          <label>Ze zastávky max. <input type="number" min="5" max="180" value="${esc(S.maxDestMin)}" placeholder="auto" data-act="max-dest-min"> min</label>
        </div>
        <span class="mapy-hint">Při volbě <strong>Pěšky</strong> nebo <strong>Na kole</strong> vyhledávač zkusí jak nejbližší zastávku, tak blízké přestupní uzly (např. dojet na kole z Domanína do Třeboně na rychlý bus/vlak) a srovná čas i cenu.</span>
      </div>
    </div>`);
  }

  function renderResults() {
    const list = S.data ? visibleJourneys() : [];
    $('#main').dataset.state = S.data ? 'results' : 'idle';
    renderFilters();
    renderResultsHead(list);
    renderProgress();
    renderCalendar();
    renderProblems();
    renderHints();
    renderOffers();
    renderTabs(list);
    renderList(list);
    renderEmpty(list);
    if (S.sheet === 'sources' || S.sheet === 'settings') renderSheet();
    $('#submit-btn').textContent = S.searching ? 'Hledám…' : 'Najít spoje';
    $('#submit-btn').disabled = S.searching;
    $('#cancel-btn').hidden = !S.searching;
  }

  // ---- řádek pod hledáním: rychlý výběr dne a co se má hledat -----------------
  function renderQuickBar() {
    const curD = fDate.value, curT = fTime.value;
    const quick = (act, key, label, on) => `<button type="button" class="quick" data-act="${act}" data-key="${key}" aria-pressed="${on}">${label}</button>`;
    const open = (key, label) => `<button type="button" class="opt" data-act="sheet" data-key="${key}" aria-haspopup="dialog">${label}</button>`;
    const total = S.meta ? S.meta.providers.length : 0;
    const totalEu = S.meta && S.meta.euTickets ? S.meta.euTickets.total : 0;
    const ways = S.hacksOn.size + (S.regional ? 1 : 0);
    put($('#under'), `<div class="under-group" role="group" aria-label="Rychlý výběr dne a času">
        <span class="under-sub">${quick('qdate', todayIso(), 'Dnes', curD === todayIso())}${quick('qdate', addDaysIso(1), 'Zítra', curD === addDaysIso(1))}${quick('qdate', addDaysIso(2), 'Pozítří', curD === addDaysIso(2))}${quick('qdate', weekendIso(), 'Víkend', curD === weekendIso())}</span>
        <span class="under-sub">${quick('qtime', 'now', 'Teď', false)}${quick('qtime', '08:00', '8:00', curT === '08:00')}${quick('qtime', '14:00', '14:00', curT === '14:00')}</span>
      </div>
      <div class="under-group" role="group" aria-label="Co a pro koho hledat">
        ${open('pax', `${icon('user', 16)}${esc(passengerSummary())}`)}
        ${open('sources', `${icon('train-front', 16)}${S.providersOn ? `${S.providersOn.size} z ${total} dopravců` : 'Dopravci'}`)}
        ${open('ways', `${icon('ticket', 16)}${S.connectionsOnly ? 'Bez cen' : `Úspory: ${ways}`}`)}
        ${open('offers', `${icon('star', 16)}Evropské slevy${totalEu ? ` (${totalEu})` : ''}`)}
        <button type="button" class="opt" data-act="connections-only" aria-pressed="${S.connectionsOnly}" title="Rychlé hledání: jen jízdní řád, bez cen a levnějších kombinací">${icon('clock', 16)}Jen jízdní řád</button>
      </div>`);
  }

  // ---- drobné ovládací prvky -------------------------------------------------
  function seg(name, current, options, label) {
    return `<div class="seg" role="radiogroup" aria-label="${label}">${options.map(([v, text]) =>
      `<label><input type="radio" name="${name}" value="${v}" data-act="seg" data-key="${name}" ${String(current) === String(v) ? 'checked' : ''}><span>${text}</span></label>`).join('')}</div>`;
  }
  function toggle(act, key, on, label, note = '') {
    return `<button type="button" class="switch" role="switch" aria-checked="${on}" data-act="${act}" data-key="${esc(key)}"><i class="track"></i><span>${label}${note ? `<small>${note}</small>` : ''}</span></button>`;
  }
  const sw = (key, on, label, note) => toggle('switch', key, on, label, note);

  // ---- filtry ----------------------------------------------------------------
  function activeFilters() {
    return (S.modes.length !== ALL_GROUPS.length) + (S.maxT !== 'any') + (S.buffer > 0) + S.onlyPriced + (S.off.size > 0);
  }

  function renderFilters() {
    if (!S.data) { put($('#filters'), ''); return; }
    const n = activeFilters();
    const mode = (key, label, ic) => `<button type="button" class="mode ${key}" data-act="mode" data-key="${key}" aria-pressed="${S.modes.includes(key)}">${icon(ic, 18)}<span>${label}</span></button>`;
    // Dopravci z výsledků a jejich nejnižší cena
    const carriers = new Map();
    getEnriched().forEach(j => j.carriers.forEach(name => {
      const c = carriers.get(name) || { price: Infinity, count: 0 };
      c.count++;
      if (j.carriers.length === 1) c.price = Math.min(c.price, priceKey(j));
      carriers.set(name, c);
    }));
    const rows = [...carriers].sort((a, b) => a[1].price - b[1].price || a[0].localeCompare(b[0], 'cs')).map(([name, c]) =>
      `<button type="button" class="carrier" role="switch" aria-checked="${!S.off.has(name)}" data-act="carrier" data-key="${esc(name)}"><i class="tick">${icon('check', 13)}</i><span>${esc(name)}</span><em>${isFinite(c.price) ? `od ${money(c.price)}` : ''}</em></button>`).join('');
    put($('#filters'), `<button type="button" class="filters-toggle" data-act="filters" aria-expanded="${S.filtersOpen}">${icon('sliders-horizontal', 17)}Filtry${n ? ` (${n})` : ''}${icon(S.filtersOpen ? 'chevron-up' : 'chevron-down', 17)}</button>
      <div class="filters-body" ${S.filtersOpen ? 'data-open' : ''}>
        <section><h2>Čím se jede</h2><div class="modes">${mode('train', 'Vlak', 'train-front')}${mode('bus', 'Autobus', 'bus')}${mode('city', 'MHD', 'tram-front')}</div></section>
        <section><h2>Přestupy</h2>${seg('maxT', S.maxT, [['any', 'Libovolně'], ['0', 'Žádný'], ['1', 'Do 1'], ['2', 'Do 2']], 'Počet přestupů')}
          <h3>Na přestup aspoň</h3>${seg('buffer', S.buffer, [[0, 'Cokoliv'], [3, '3 min'], [5, '5 min'], [10, '10 min']], 'Nejkratší čas na přestup')}</section>
        <section><h2>Co skrýt</h2>
          ${connectionsOnlyOn() ? '' : sw('onlyPriced', S.onlyPriced, 'Spoje bez ceny')}
          ${connectionsOnlyOn() ? '' : sw('pareto', S.pareto, 'Dražší a zároveň pomalejší')}
          ${sw('sameDep', S.sameDep, 'Horší ze stejného odjezdu')}</section>
        ${rows ? `<section><h2>Dopravci</h2><div class="carriers">${rows}</div></section>` : ''}
        ${n ? '<button type="button" class="btn" data-act="reset">Zrušit filtry</button>' : ''}
      </div>`);
  }

  // ---- hlavička výsledků --------------------------------------------------------
  function recentRoutes() {
    return S.routes.map((r, i) => `<li><button type="button" class="route" data-act="recent-route" data-key="${i}"><span>${esc(r.from)}</span>${icon('arrow-right', 16)}<span>${esc(r.to)}</span></button><button type="button" class="x" data-act="recent-del" data-key="${i}" aria-label="Odebrat trasu ${esc(r.from)} – ${esc(r.to)}">${icon('x', 15)}</button></li>`).join('');
  }

  const TIPS = [['Praha', 'Vídeň'], ['Brno', 'Mnichov'], ['Ostrava', 'Krakov'], ['Praha', 'Amsterdam']];

  function renderResultsHead(list) {
    const head = $('#results-head');
    if (!S.data) {
      const countries = S.meta ? new Set(S.meta.providers.flatMap(p => p.countries || [])).size : 0;
      put(head, `${S.routes.length ? `<section class="recent"><h2>Naposledy jste hledali</h2><ul>${recentRoutes()}</ul></section>` : `<section class="recent"><h2>Zkuste třeba</h2><ul>${TIPS.map((t, i) => `<li><button type="button" class="route" data-act="tip" data-key="${i}"><span>${t[0]}</span>${icon('arrow-right', 16)}<span>${t[1]}</span></button></li>`).join('')}</ul></section>`}
        <section class="intro"><h2>Jedno hledání, všichni dopravci</h2>
          <p>Zeptám se najednou ${S.meta ? `${S.providersOn.size} dopravců a prodejců${countries > 1 ? ` z ${countries} zemí` : ''}` : 'všech zapnutých dopravců'}. Spoje se ukazují hned, jak přicházejí, a ceny se doplňují za běhu.</p>
          <p>Potom zkusím cestu poskládat levněji: rozdělit jízdenku, přestoupit jinde nebo použít jízdenku kraje.</p></section>`);
      return;
    }
    const q = S.data.query, day = dayOf(q.departure);
    const n = list.length, hidden = S.data.journeys.length - n;
    put(head, `<div class="head"><h2>${esc(q.from)} – ${esc(q.to)}</h2>
      <div class="head-day"><button type="button" class="x" data-act="day" data-key="-1" aria-label="O den dříve" ${day <= todayIso() ? 'disabled' : ''}>${icon('chevron-down', 18, 'left')}</button>
        <span>${esc(dayLabel(day))}, od ${hhmm(q.departure)}</span>
        <button type="button" class="x" data-act="day" data-key="1" aria-label="O den později">${icon('chevron-down', 18, 'right')}</button>
        <button type="button" class="btn" data-act="calendar" ${S.calLoading ? 'aria-busy="true"' : ''}>${icon('bar-chart-2', 16)}Ceny v okolních dnech</button></div>
      <p class="head-count">${n} ${pl(n, 'spoj', 'spoje', 'spojů')}${hidden > 0 ? `, ${hidden} ${pl(hidden, 'skrytý', 'skryté', 'skrytých')} filtrem <button type="button" class="link" data-act="reset-all">Ukázat všechny</button>` : ''}</p></div>`);
  }

  // ---- průběh: kdo už odpověděl ----------------------------------------------
  function providerStatus(name) {
    return (S.data && S.data.providers.find(p => p.name === name)) || null;
  }

  function renderProgress() {
    if (!S.data) { put($('#progress'), ''); return; }
    const all = S.data.providers, waiting = all.filter(p => p.status === 'running').map(p => p.name);
    const done = all.length - waiting.length, ok = all.filter(p => p.status === 'ok').length;
    const cached = all.filter(p => p.cached).length;
    let text;
    if (S.searching && waiting.length) text = `Odpovědělo ${done} z ${all.length}. Čekám na ${listed(waiting)}.`;
    else if (S.searching) text = `Všichni odpověděli. Zkouším cestu poskládat levněji${S.data.hacks && S.data.hacks.total ? ` (${S.data.hacks.done} z ${S.data.hacks.total} způsobů hotovo)` : ''}.`;
    else text = `${ok} z ${all.length} dopravců ${pl(ok, 'má', 'mají', 'má')} na téhle trase spoje.${cached ? ` Odpovědi z poslední hodiny jsem použil znovu (${cached}).` : ''}`;
    put($('#progress'), `<div class="progress ${S.searching ? 'on' : ''}">
      ${S.searching ? `<div class="bar-track ${waiting.length ? '' : 'busy'}" role="progressbar" aria-label="Průběh hledání" aria-valuemin="0" aria-valuemax="${all.length}" aria-valuenow="${done}"><i style="inline-size:${all.length ? Math.round(done / all.length * 100) : 0}%"></i></div>` : ''}
      <p>${esc(text)} <button type="button" class="link" data-act="sheet" data-key="sources">Kdo jak odpověděl</button>${!S.searching && cached ? ' <button type="button" class="link" data-act="refresh">Zjistit ceny znovu</button>' : ''}</p></div>`);
  }

  function renderProblems() {
    const raw = [...(S.data ? S.data.problems : [])];
    const own = S.clientError ? `<div class="alert" role="alert">${icon('triangle-alert', 18)}<p>${esc(S.clientError)}</p></div>` : '';
    // „Nejezdí tam“ není chyba – patří do přehledu dopravců, ne mezi potíže.
    // Poznámky typu `soft` (např. nalezené nástupní uzly Mapy.cz) zobrazíme klidně jako informaci, ne jako červenou chybu.
    const soft = raw.filter(p => p.kind === 'soft');
    const bad = raw.filter(p => p.kind !== 'not_served' && p.kind !== 'soft');
    const softHtml = soft.length
      ? `<div class="soft-notes">${soft.map(p => `<p class="soft-note">${icon('info', 15)}<span><strong>${esc(p.provider)}:</strong> ${esc(p.message)}</span></p>`).join('')}</div>`
      : '';
    if (!bad.length) { put($('#problems'), own + softHtml); return; }
    const names = [...new Set(bad.map(p => p.provider))];
    put($('#problems'), `${own}${softHtml}<div class="problems"><button type="button" class="problems-head" data-act="problems" aria-expanded="${S.problemsOpen}">${icon('triangle-alert', 16)}<span>${esc(listed(names))}: ${pl(names.length, 'odpověď se nepodařila', 'odpovědi nejsou úplné', 'odpovědi nejsou úplné')}</span>${icon(S.problemsOpen ? 'chevron-up' : 'chevron-down', 16)}</button>
      ${S.problemsOpen ? `<ul>${bad.map(p => `<li><strong>${esc(p.provider)}</strong><span>${esc(p.message)}</span>${p.canDisable && S.providersOn && S.providersOn.has(p.provider) ? `<button class="link" type="button" data-act="disable" data-key="${esc(p.provider)}">Příště se neptat</button>` : ''}</li>`).join('')}</ul>` : ''}</div>`);
  }

  function renderHints() {
    const q = S.data && S.data.query;
    if (!q || S.searching) { put($('#hints'), ''); return; }
    const hints = [];
    if (q.trainsOnly && !(S.modes.length === 1 && S.modes[0] === 'train')) hints.push('Hledal jsem jen vlaky. Autobusy a MHD přidá nové hledání.');
    if (!!q.connectionsOnly !== !!S.connectionsOnly) hints.push(S.connectionsOnly ? 'Jen jízdní řád platí od dalšího hledání.' : 'Tyhle výsledky jsou bez cen. Ceny zjistí nové hledání.');
    if ((q.originAccess || 'none') !== S.originAccess || (q.destinationAccess || 'none') !== S.destinationAccess) {
      hints.push('Změnili jste dopravu na zastávku / ze zastávky – nové hledání přepočítá trasy i blízké uzly.');
    }
    put($('#hints'), hints.map(h => `<div class="hint"><p>${h}</p><button type="button" class="btn" data-act="research">Hledat znovu</button></div>`).join(''));
  }

  // ---- evropské slevy a jízdenky pro trasu -----------------------------------
  function offerPriceLine(o) {
    if (o.price === 0) return '<strong class="offer-price free">Zdarma</strong>';
    const czk = o.priceCzk != null ? money(o.priceCzk) : '';
    const orig = o.priceLabel || '';
    if (o.currency === 'CZK' || !czk) return `<strong class="offer-price">${esc(orig || czk)}</strong>`;
    return `<strong class="offer-price">${esc(orig)} <small>(≈ ${esc(czk)})</small></strong>`;
  }

  function offerCard(o) {
    const isFree = o.type === 'free_travel' || o.price === 0;
    const saveBadge = o.paysBackNow
      ? `<span class="offer-save">Vyplatí se už na této cestě!</span>`
      : o.estimatedSavingCzk && o.estimatedSavingCzk >= 20
        ? `<span class="offer-save">Odhad úspory až ${esc(money(o.estimatedSavingCzk))}</span>`
        : '';
    return `<article class="offer-card ${isFree ? 'is-free' : ''} ${o.paysBackNow ? 'is-hot' : ''}">
      <div class="offer-top">
        <span class="offer-badge ${isFree ? 'free' : ''}">${esc(o.typeLabel)}</span>
        <span class="offer-cc">${esc(o.countryName || o.country)}</span>
        ${offerPriceLine(o)}
      </div>
      <h4>${esc(o.name)}</h4>
      <p class="offer-issuer">${esc(o.issuer)}${o.discountPercent ? ` · sleva ${o.discountPercent} %` : ''}</p>
      ${saveBadge}
      ${o.note ? `<p class="offer-note">${esc(o.note)}</p>` : ''}
      ${o.url ? `<a class="offer-link" href="${esc(o.url)}" target="_blank" rel="noopener">Podrobnosti u dopravce ${icon('arrow-up-right', 13)}</a>` : ''}
    </article>`;
  }

  function renderOffers() {
    const box = $('#offers');
    if (!box) return;
    const offers = (S.data && S.data.offers) || [];
    if (!offers.length || connectionsOnlyOn()) { put(box, ''); return; }
    const totalEu = S.meta && S.meta.euTickets ? S.meta.euTickets.total : 0;
    const teasers = offers.slice(0, 3).map(o => {
      const cls = (o.type === 'free_travel' || o.price === 0) ? 'free' : (o.paysBackNow ? 'hot' : '');
      const val = o.price === 0 ? 'Zdarma' : (o.priceLabel || '');
      return `<span class="offer-pill ${cls}">${esc(o.name.length > 34 ? o.name.slice(0, 33) + '…' : o.name)}${val ? ` · ${esc(val)}` : ''}</span>`;
    }).join('');
    put(box, `<section class="offers-box" aria-label="Evropské slevy a jízdenky pro tuto trasu">
      <div class="offers-head">
        <button type="button" class="offers-toggle" data-act="offers-toggle" aria-expanded="${S.offersOpen}">
          ${icon('lightbulb', 16)}
          <span class="offers-title">Slevy a síťové jízdenky na trase (${offers.length})</span>
          ${S.offersOpen ? '' : `<span class="offers-teasers">${teasers}</span>`}
          ${icon(S.offersOpen ? 'chevron-up' : 'chevron-down', 16)}
        </button>
        <button type="button" class="link offers-all" data-act="sheet" data-key="offers">Katalog${totalEu ? ` (${totalEu})` : ''}</button>
      </div>
      ${S.offersOpen ? `<div class="offers-grid">${offers.map(offerCard).join('')}</div>` : ''}
    </section>`);
  }

  // ---- řazení --------------------------------------------------------------------
  function renderTabs(list) {
    if (!S.data || !list.length) { put($('#tabs'), ''); return; }
    const best = key => list.reduce((b, j) => (!b || SORTERS[key](j, b) < 0 ? j : b), null);
    const connOnly = connectionsOnlyOn();
    const active = connOnly && S.sort === 'cheapest' ? 'earliest' : S.sort;
    const cheap = priceKey(best('cheapest')), few = best('fewest').realTransfers;
    const tabs = [
      ['earliest', 'Podle odjezdu', hhmm(best('earliest').dep)],
      ...(connOnly ? [] : [['cheapest', roundTripOn() ? 'Nejlevnější tam i zpět' : 'Nejlevnější', isFinite(cheap) ? money(cheap) : 'bez ceny']]),
      ['fastest', 'Nejrychlejší', dur(best('fastest').minutes)],
      ['fewest', 'Nejméně přestupů', few ? transfersText(few) : 'přímo'],
    ];
    put($('#tabs'), `<div class="tabs" role="group" aria-label="Řazení">${tabs.map(([k, label, val]) =>
      `<button type="button" data-act="sort" data-key="${k}" aria-pressed="${active === k}"><span>${label}</span><strong>${esc(val)}</strong></button>`).join('')}</div>`);
  }

  // ---- grafikon: společná časová osa výsledků ---------------------------------------
  // Všechny spoje leží na jedné ose podle skutečného odjezdu a příjezdu.
  const localMinutes = iso => Date.parse(iso.slice(0, 16) + 'Z') / 60000;

  function timeScale(list) {
    if (!list.length) return null;
    const shift = localMinutes(list[0].dep) - list[0].depM;       // časové pásmo osy
    const deps = list.map(j => j.depM), arrs = list.map(j => j.arrM).sort((a, b) => a - b);
    const from = Math.min(...deps) + shift;
    // Pár spojů na dlouho (noční přestup) nesmí zmáčknout všechny ostatní.
    const usual = arrs[Math.floor((arrs.length - 1) * 0.9)];
    const to = Math.max(usual, Math.max(...deps) + 60) + shift;
    const most = window.innerWidth < 720 ? 5 : 9;
    const step = [30, 60, 120, 180, 240, 360, 720, 1440, 2880].find(s => (to - from) / s <= most - 1) || 2880;
    const t0 = Math.floor(from / step) * step, t1 = Math.max(Math.ceil(to / step) * step, t0 + step);
    return { t0, t1, step, shift, at: m => (m + shift - t0) / (t1 - t0) * 100 };
  }

  function renderAxis(sc) {
    if (!sc) { put($('#axis'), ''); return; }
    const ticks = [];
    let lastPct = -999;
    const minGap = window.innerWidth < 540 ? 15 : 8;
    for (let t = sc.t0; t < sc.t1; t += sc.step) {
      const pct = (t - sc.t0) / (sc.t1 - sc.t0) * 100;
      if (pct - lastPct < minGap) continue;
      lastPct = pct;
      const d = new Date(t * 60000), midnight = t % 1440 === 0;
      const cls = [midnight ? 'midnight' : '', pct <= 2 ? 'edge-start' : (pct >= 94 ? 'edge-end' : '')].filter(Boolean).join(' ');
      ticks.push(`<span class="${cls}" style="left:${pct.toFixed(2)}%">${midnight ? `${d.getUTCDate()}. ${d.getUTCMonth() + 1}.` : `${d.getUTCHours()}:${pad(d.getUTCMinutes())}`}</span>`);
    }
    put($('#axis'), `<div class="axis-row"><div class="axis-ticks">${ticks.join('')}</div></div>`);
  }

  function track(j, sc) {
    const beyond = sc.at(j.arrM) > 100.5;
    const maxR = beyond ? (window.innerWidth < 520 ? 91.5 : 94.5) : 100;
    const clampSpan = (a, b) => {
      const l = Math.max(0, sc.at(a));
      const r = Math.min(maxR, sc.at(b));
      return l >= maxR ? null : { l, r: Math.max(l + 0.6, Math.min(maxR, r)) };
    };
    const threadSpan = clampSpan(j.depM, j.arrM);
    const parts = threadSpan ? [`<i class="thread" style="left:${threadSpan.l.toFixed(2)}%;width:${Math.max(0.6, threadSpan.r - threadSpan.l).toFixed(2)}%"></i>`] : [];

    // Předem spočítáme pozice úseků a hlídáme, aby se sousední pruhy nepřekrývaly
    // (typicky krátký úsek pěšky/na kole před autobusem na 24h ose).
    const runs = [];
    for (const v of j.legs) {
      const rawL = sc.at(minutes(v.dep));
      if (rawL >= 100) continue;
      const l = Math.max(0, Math.min(maxR - 1.2, rawL));
      const r = Math.min(maxR, sc.at(minutes(v.arr)));
      runs.push({ v, l, r: Math.max(l, r) });
    }
    let prevEnd = -1;
    const GAP = 0.28;
    for (let i = 0; i < runs.length; i++) {
      const cur = runs[i];
      const next = runs[i + 1];
      let l = cur.l;
      if (prevEnd >= 0 && l < prevEnd + GAP) l = prevEnd + GAP;
      if (l >= maxR - 0.3) continue;
      let r = Math.max(l + 0.7, cur.r);
      if (next && next.l > l + 0.45) r = Math.min(r, next.l - GAP);
      r = Math.min(maxR, r);
      const w = Math.max(0.45, r - l);
      prevEnd = l + w;
      parts.push(`<i class="run ${modeOf(cur.v).group}" style="left:${l.toFixed(2)}%;width:${w.toFixed(2)}%"><b>${esc(shortLine(cur.v))}</b></i>`);
    }
    if (beyond) parts.push(`<i class="beyond">${icon('arrow-right', 14)}</i>`);
    return `<div class="track-row" aria-hidden="true" style="--step:${(sc.step / (sc.t1 - sc.t0) * 100).toFixed(3)}%">${parts.join('')}</div>`;
  }

  // ---- řádek spoje -----------------------------------------------------------------
  function legLabel(leg) { return (leg.line || modeOf(leg).name).replace(/^0+(?=\d)/, ''); }

  // Do pruhu na ose jen druh a číslo: „RJ 1031 RegioJet“ -> „RJ 1031“
  function shortLine(leg) { const label = legLabel(leg), m = /^\S{1,4} \d+/.exec(label); return m ? m[0] : label; }

  // „Brno, ÚAN Zvonařka (stan. 5)“ -> „Brno, ÚAN Zvonařka“
  function shortStation(name) { return String(name || '').replace(/\s*\([^)]*\)\s*$/, ''); }

  // Zdroj „IDS“ prodává přes e-shop IDOS nebo podle tarifu kraje – v nabídce píšeme IDOS.
  function sellerName(j) { return j.provider === 'IDS' ? 'IDOS' : j.provider; }

  function badge(leg) {
    const m = modeOf(leg);
    if (isAccess(leg)) {
      const min = Math.max(1, Math.round(minutes(leg.arr) - minutes(leg.dep)));
      const dist = leg.distanceM != null ? ` · ${fmtDist(leg.distanceM)}` : '';
      return `<span class="ride ${m.group}" title="${esc(m.name)}: ${esc(leg.from)} → ${esc(leg.to)}">${icon(m.icon, 14)}${min} min${dist}</span>`;
    }
    return `<span class="ride ${m.group}" title="${esc(leg.carrier || '')}">${icon(m.icon, 14)}${esc(legLabel(leg))}</span>`;
  }

  function routeStrip(j) {
    const first = j.legs[0], last = j.legs[j.legs.length - 1];
    const parts = [`<span class="stn">${esc(shortStation(first.from))}</span>`];
    if (!j.vehicles.length && isAccess(first)) {
      parts.push(badge(first));
      parts.push(`<span class="stn">${esc(shortStation(last.to))}</span>`);
      return `<div class="strip">${parts.join('')}</div>`;
    }
    if (isAccess(first) && j.vehicles.length) {
      parts.push(badge(first));
      parts.push(`<span class="change">${esc(shortStation(first.to))}</span>`);
    }
    j.vehicles.forEach((v, i) => {
      if (i) {
        const w = j.waits[i - 1], risk = w.gap < RISKY_TRANSFER;
        parts.push(`<span class="change ${risk ? 'risk' : ''}">${risk ? icon('triangle-alert', 13) : ''}${esc(shortStation(w.at))} ${dur(w.gap)}</span>`);
      }
      parts.push(badge(v));
    });
    if (last !== first && isAccess(last) && j.vehicles.length) {
      parts.push(`<span class="change">${esc(shortStation(last.from))}</span>`);
      parts.push(badge(last));
    }
    parts.push(`<span class="stn">${esc(shortStation(last.to))}</span>`);
    return `<div class="strip">${parts.join('')}</div>`;
  }

  function computePicks(list) {
    if (list.length < 2) return { cheapest: null, fastest: null, value: null };
    let cheapest = null, fastest = null;
    for (const j of list) {
      if (isFinite(priceKey(j)) && (!cheapest || priceKey(j) < priceKey(cheapest) || (priceKey(j) === priceKey(cheapest) && j.minutes < cheapest.minutes))) {
        cheapest = j;
      }
      if (!fastest || j.minutes < fastest.minutes || (j.minutes === fastest.minutes && priceKey(j) < priceKey(fastest))) {
        fastest = j;
      }
    }
    let valueId = null;
    const priced = list.filter(j => isFinite(priceKey(j)));
    if (priced.length >= 2 && cheapest && fastest && cheapest.id !== fastest.id) {
      const minP = Math.min(...priced.map(priceKey)), maxP = Math.max(...priced.map(priceKey));
      const minD = Math.min(...priced.map(j => j.minutes)), maxD = Math.max(...priced.map(j => j.minutes));
      const spanP = (maxP - minP) || 1, spanD = (maxD - minD) || 1;
      let best = null, bestScore = Infinity;
      for (const j of priced) {
        const sc = (priceKey(j) - minP) / spanP + (j.minutes - minD) / spanD;
        if (sc < bestScore) { bestScore = sc; best = j; }
      }
      if (best && best.id !== cheapest.id && best.id !== fastest.id) valueId = best.id;
    }
    return { cheapest: cheapest ? cheapest.id : null, fastest: fastest ? fastest.id : null, value: valueId };
  }

  function journeyRow(j, picks, sc) {
    const isOpen = S.open === j.id;
    const first = j.vehicles[0] || j.legs[0];
    const days = Math.round((new Date(dayOf(j.arr)) - new Date(dayOf(j.dep))) / 86400000);
    const tags = [];
    if (picks.cheapest === j.id) tags.push('<span class="pick">Nejlevnější</span>');
    if (picks.fastest === j.id) tags.push('<span class="pick">Nejrychlejší</span>');
    if (picks.value === j.id) tags.push('<span class="pick">Nejlepší poměr ceny a času</span>');
    if (j.hack) tags.push(`<span class="tag">${icon('lightbulb', 13)}Levnější kombinace jízdenek</span>`);
    if (j.legs.some(l => l.reservation)) tags.push('<span class="tag">Povinná místenka</span>');
    if (first && first.stops[0] && first.stops[0].platform) tags.push(`<span class="tag">Nástupiště ${esc(first.stops[0].platform)}</span>`);
    const seats = (j.fares.find(f => f.seats != null) || {}).seats;
    if (seats != null && seats <= 6) tags.push(`<span class="tag warn">${pl(seats, 'Zbývá 1 místo', `Zbývají ${seats} místa`, `Zbývá ${seats} míst`)}</span>`);
    const connOnly = connectionsOnlyOn();
    const pending = !connOnly && j.price == null && S.searching && (providerStatus(j.provider) || {}).status === 'running';
    const orig = j.price != null ? originalFare(j) : '';
    const amount = pending ? '<span class="pending">Zjišťuji cenu…</span>' : connOnly && j.price == null ? '' : esc(priceText(j));
    return `<div class="jr-main">
        <button type="button" class="jr-hit" data-act="toggle" data-key="${esc(j.id)}" aria-expanded="${isOpen}" aria-label="${isOpen ? 'Skrýt' : 'Ukázat'} podrobnosti spoje ${hhmm(j.dep)} až ${hhmm(j.arr)}, ${esc(j.provider)}"></button>
        <div class="jr-times"><div class="clock">${hhmm(j.dep)}<i>–</i>${hhmm(j.arr)}${days > 0 ? `<sup title="Příjezd o ${days} ${pl(days, 'den', 'dny', 'dní')} později">+${days}</sup>` : ''}</div>
          <div class="jr-dur">${dur(j.minutes)}, ${transfersText(j.realTransfers)}</div></div>
        <div class="jr-line">${track(j, sc)}${routeStrip(j)}${tags.length ? `<div class="tags">${tags.join('')}</div>` : ''}</div>
        <div class="jr-price"><div class="amount ${j.price == null ? 'unknown' : ''} ${picks.cheapest === j.id ? 'best' : ''}">${amount}</div>
          ${j.roundTrip ? `<div class="rt">tam i zpět <strong>${money(j.roundTrip.price)}</strong></div>` : ''}
          <div class="seller">${esc(sellerName(j))}${orig ? ` <span>(${orig})</span>` : ''}</div>
          ${j.link ? `<a class="buy" href="${esc(j.link)}" target="_blank" rel="noopener">${j.price != null ? 'Koupit' : 'Otevřít web'}</a>` : ''}</div>
      </div>${isOpen ? journeyDetail(j) : ''}`;
  }

  // Řádky se drží podle id spoje: beze změny zůstanou ve stránce tak, jak jsou
  // (včetně fokusu), přepíše se jen ten, kterému třeba přibyla cena.
  const rowsById = new Map();
  function renderList(list) {
    const box = $('#list'), picks = computePicks(list), sc = timeScale(list);
    renderAxis(sc);
    const keep = new Set();
    let next = box.firstElementChild;
    for (const j of list) {
      keep.add(j.id);
      let el = rowsById.get(j.id);
      if (!el) { el = document.createElement('article'); el.className = 'jr'; rowsById.set(j.id, el); }
      put(el, journeyRow(j, picks, sc));
      el.classList.toggle('open', S.open === j.id);
      if (el === next) next = next.nextElementSibling;
      else box.insertBefore(el, next);
    }
    for (const [id, el] of rowsById) if (!keep.has(id)) { el.remove(); rowsById.delete(id); }
    mountOpenRouteMap();
  }

  function mountOpenRouteMap(force = false) {
    if (!S.open || !window.RouteMap) return;
    const entry = S.routeMaps.get(S.open);
    if (!entry || entry.status !== 'ready' || !entry.data || !entry.data.bounds) return;
    const row = rowsById.get(S.open);
    const host = row ? row.querySelector('[data-route-map]') : null;
    if (!host) return;
    if (!force && host.vsMapData === entry.data) return;
    host.vsMapData = entry.data;
    window.RouteMap.mount(host, entry.data);
  }

  // ---- podrobnosti spoje ----------------------------------------------------------
  function placeInfo(p) {
    const text = placeMeta(p);
    return text ? `<small title="${esc(p.idsName || p.country || '')}">${esc(text)}</small>` : '';
  }

  function routeMapBlock(j) {
    const entry = S.routeMaps.get(j.id);
    if (!entry || entry.status === 'loading') {
      return `<div class="route-map-wrap"><div class="rm-status">${icon('loader-circle', 15, 'spin')}<span>Načítám mapu celé trasy včetně zastávek a přestupů…</span></div></div>`;
    }
    if (entry.status === 'error') {
      return `<div class="route-map-wrap"><div class="rm-status">${icon('triangle-alert', 15)}<span>${esc(entry.error || 'Mapu se nepodařilo načíst.')}</span><button type="button" class="link" data-act="route-map-retry" data-key="${esc(j.id)}">Zkusit znovu</button></div></div>`;
    }
    if (!entry.data || !entry.data.bounds) {
      return `<div class="route-map-wrap"><div class="rm-status">${icon('map', 15)}<span>Pro tento spoj se nepodařilo určit polohu zastávek na mapě.</span></div></div>`;
    }
    return `<div class="route-map-wrap" data-route-map="${esc(j.id)}"></div>`;
  }

  async function ensureRouteMap(id, force = false) {
    const prev = S.routeMaps.get(id);
    if (!force && prev && (prev.status === 'loading' || prev.status === 'ready')) return;
    const j = findJourney(id);
    if (!j || !j.legs || !j.legs.length) return;
    S.routeMaps.set(id, { status: 'loading', data: null, error: '' });
    if (S.open === id) renderResults();
    try {
      const res = await fetch('/api/route-map', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ legs: j.legs }),
      });
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        S.routeMaps.set(id, { status: 'error', data: null, error: json.error || 'Mapu se nepodařilo načíst.' });
      } else {
        S.routeMaps.set(id, { status: 'ready', data: json, error: '' });
      }
    } catch (e) {
      S.routeMaps.set(id, { status: 'error', data: null, error: 'Server neodpovídá při načítání mapy.' });
    }
    if (S.open === id) renderResults();
  }

  function journeyDetail(j) {
    const steps = [];
    j.legs.forEach((leg, i) => {
      const length = dur(minutes(leg.arr) - minutes(leg.dep));
      if (isAccess(leg)) {
        const isBike = leg.mode === 'bike';
        const distTxt = leg.distanceM != null ? `, ${fmtDist(leg.distanceM)}` : '';
        const mapHtml = leg.mapLink
          ? `<a class="map-link" href="${esc(leg.mapLink)}" target="_blank" rel="noopener">Trasa na Mapy.cz ${icon('arrow-up-right', 12)}</a>`
          : '';
        steps.push(`<li class="walk ${isBike ? 'bike' : ''}"><time>${hhmm(leg.dep)}</time><div>${icon(isBike ? 'bike' : 'footprints', 16)} ${isBike ? 'Na kole' : 'Pěšky'} ${length}${distTxt}: ${esc(leg.from)} – ${esc(leg.to)}${mapHtml}</div></li>`);
      } else {
        const m = modeOf(leg), key = j.id + '#' + i, mid = leg.stops.slice(1, -1), on = S.stopsOpen.has(key);
        const end = leg.stops[leg.stops.length - 1];
        const plat = s => s && s.platform ? `<span class="plat">nástupiště ${esc(s.platform)}</span>` : '';
        steps.push(`<li class="leg ${m.group}">
          <div class="at"><time>${hhmm(leg.dep)}</time><div><strong>${esc(leg.from)}</strong>${plat(leg.stops[0])}${placeInfo(leg.fromInfo)}</div></div>
          <div class="during">${badge(leg)}<span>${esc(leg.carrier || j.provider)}, ${length}</span>${leg.reservation ? '<span class="tag">Povinná místenka</span>' : ''}
            ${mid.length ? `<button type="button" class="link" data-act="stops" data-key="${esc(key)}" aria-expanded="${on}">${on ? 'Skrýt zastávky' : `${mid.length} ${pl(mid.length, 'zastávka', 'zastávky', 'zastávek')} cestou`}</button>` : ''}
            ${on ? `<ol class="stops">${mid.map(s => `<li><time>${hhmm(s.arr || s.dep)}</time>${esc(s.name)}</li>`).join('')}</ol>` : ''}</div>
          <div class="at"><time>${hhmm(leg.arr)}</time><div><strong>${esc(leg.to)}</strong>${leg.stops.length > 1 ? plat(end) : ''}${placeInfo(leg.toInfo)}</div></div>
        </li>`);
      }
      const next = j.legs[i + 1];
      if (next && !isAccess(leg) && !isAccess(next)) {
        const gap = Math.round(minutes(next.dep) - minutes(leg.arr));
        if (gap > 0) {
          const risk = gap < RISKY_TRANSFER;
          steps.push(`<li class="wait ${risk ? 'risk' : ''}"><div>${icon(risk ? 'triangle-alert' : 'clock', 15)} ${dur(gap)} na přestup${risk ? `. Při zpoždění hrozí, že ${esc(legLabel(next))} ujede.` : ''}</div></li>`);
        }
      }
    });

    const connOnly = connectionsOnlyOn(), fare = bestFare(j), rows = [];
    if (!connOnly || j.price != null) rows.push(['Cena', priceText(j) + (originalFare(j) ? ` (${originalFare(j)})` : '')]);
    if (j.roundTrip) rows.push(['Tam i zpět', `${money(j.roundTrip.price)}: ${j.roundTrip.how.join('; ')}${j.roundTrip.saving ? `, ušetříte ${money(j.roundTrip.saving)}` : ''}`]);
    // "od" je u ÖBB jen předložka k ceně ("od 22 €"), jako tarif nic neříká.
    const fareLabel = fare && fare.label !== 'od' ? fare.label : '';
    if (fare && (fare.tariff || fareLabel)) rows.push(['Tarif', [fareLabel, fare.tariff].filter(Boolean).join(', ')]);
    if (j.bikeMin) rows.push(['Na kole', dur(j.bikeMin)]);
    if (j.walkMin) rows.push(['Pěšky', dur(j.walkMin)]);
    if (j.accessDistM) rows.push(['Vzdálenost pěšky / kolo', fmtDist(j.accessDistM)]);
    const rides = j.legs.filter(l => !isAccess(l));
    const startInfo = (rides[0] || j.legs[0]).fromInfo, endInfo = (rides[rides.length - 1] || j.legs[j.legs.length - 1]).toInfo;
    const zoneOf = p => p && p.zones && p.zones.length ? `${p.ids} ${p.zones.join(', ')}` : '';
    if (zoneOf(startInfo) || zoneOf(endInfo)) rows.push(['Tarifní zóny', `${zoneOf(startInfo) || '?'} – ${zoneOf(endInfo) || '?'}`]);
    rows.push(['Zdroj', j.provider]);

    // Další tarify a třídy (RegioJet Low Cost / Standard / Business, ÖBB 1. třída …)
    const fares = (j.fares || []).filter(f => f.czk != null).sort((a, b) => a.czk - b.czk)
      .filter((f, i, arr) => !i || Math.abs(f.czk - arr[i - 1].czk) > 0.5 || f.label !== arr[i - 1].label || f.tariff !== arr[i - 1].tariff);
    const faresHtml = fares.length > 1 ? `<h3>Tarify a třídy</h3><dl>${fares.map((f, i) => {
      const name = [f.label && f.label !== 'od' ? f.label : '', f.tariff].filter(Boolean).join(', ') || `Tarif ${i + 1}`;
      return `<div><dt>${esc(name)}${f.seats != null && f.seats <= 6 ? ` (${f.seats} ${pl(f.seats, 'místo', 'místa', 'míst')})` : ''}</dt><dd>${esc(money(f.czk))}</dd></div>`;
    }).join('')}</dl>` : '';
    const segments = j.segments.length ? `<h3>Jízdenky ke koupi</h3><ol class="tickets">${j.segments.map(s =>
      `<li><div>${esc(s.from)} – ${esc(s.to)}<small>${esc(s.provider)}</small></div><strong>${esc(s.priceLabel)}</strong>${s.link ? `<a href="${esc(s.link)}" target="_blank" rel="noopener">Koupit</a>` : ''}</li>`).join('')}</ol>` : '';
    // cena tam i zpět je v souhrnu – poznámka „↔ …“ by ji jen opakovala
    const notes = j.notes.filter(n => !(j.roundTrip && n.startsWith('↔'))).map(n => `<p class="note">${esc(n)}</p>`).join('');
    return `<div class="detail">${routeMapBlock(j)}<ol class="itin">${steps.join('')}</ol>
      <aside class="ticket"><dl>${rows.map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>
        ${notes}${segments}${faresHtml}
        ${!connOnly && j.price == null && j.fareStatus === 'unknown' ? '<p class="note">Cenu tento zdroj neuvádí. Ověřte ji u dopravce.</p>' : ''}
        <div class="ticket-tools">${j.link ? `<a class="btn main" href="${esc(j.link)}" target="_blank" rel="noopener">${j.price != null ? 'Koupit' : 'Otevřít'} u ${esc(sellerName(j))}</a>` : ''}
          <button class="btn" type="button" data-act="copy-itin" data-key="${esc(j.id)}">${icon('copy', 15)}Kopírovat</button>
          <button class="btn" type="button" data-act="export-ics" data-key="${esc(j.id)}">${icon('calendar-plus', 15)}Do kalendáře</button></div>
      </aside></div>`;
  }

  function formatItineraryText(j) {
    const first = j.legs[0], last = j.legs[j.legs.length - 1];
    const d = new Date(dayOf(j.dep) + 'T12:00');
    const dateStr = isNaN(d) ? dayOf(j.dep) : `${DAYS[d.getDay()]} ${d.getDate()}. ${d.getMonth() + 1}. ${d.getFullYear()}`;
    const lines = [
      `${first.from} → ${last.to} (${dateStr})`,
      `Čas: ${hhmm(j.dep)}–${hhmm(j.arr)} (${dur(j.minutes)}, ${j.realTransfers ? pl(j.realTransfers, '1 přestup', `${j.realTransfers} přestupy`, `${j.realTransfers} přestupů`) : 'přímé'})`,
      connectionsOnlyOn() && j.price == null ? `Zdroj: ${j.provider} (pouze spojení bez cen)` : `Cena: ${priceText(j)} · ${j.provider}`,
    ];
    if (j.roundTrip) lines.push(`Tam i zpět: ${money(j.roundTrip.price)} (${j.roundTrip.how.join('; ')})`);
    lines.push('');
    j.legs.forEach((leg, i) => {
      if (isAccess(leg)) {
        const who = leg.mode === 'bike' ? 'Na kole' : 'Pěšky';
        const dist = leg.distanceM != null ? `, ${fmtDist(leg.distanceM)}` : '';
        lines.push(`  • ${hhmm(leg.dep)}–${hhmm(leg.arr)} ${who} (${dur(minutes(leg.arr) - minutes(leg.dep))}${dist}): ${leg.from} → ${leg.to}`);
        if (leg.mapLink) lines.push(`    Mapy.cz: ${leg.mapLink}`);
      } else {
        lines.push(`  • ${hhmm(leg.dep)} ${leg.from} → ${hhmm(leg.arr)} ${leg.to} [${legLabel(leg)}, ${leg.carrier || j.provider}]`);
      }
      const next = j.legs[i + 1];
      if (next && !isAccess(leg) && !isAccess(next)) {
        const gap = Math.round(minutes(next.dep) - minutes(leg.arr));
        if (gap > 0) lines.push(`    ↳ přestup ${gap} min (${next.from})`);
      }
    });
    if (j.notes && j.notes.length) {
      lines.push('');
      j.notes.forEach(n => lines.push(`Poznámka: ${n}`));
    }
    if (j.link) lines.push('', `Koupit / detail: ${j.link}`);
    return lines.join('\n');
  }

  function downloadIcs(j) {
    const icsUtc = iso => new Date(iso).toISOString().replace(/[-:]/g, '').replace(/\.\d{3}/, '');
    const icsEsc = s => String(s || '').replace(/\\/g, '\\\\').replace(/\n/g, '\\n').replace(/;/g, '\\;').replace(/,/g, '\\,');
    const first = j.legs[0], last = j.legs[j.legs.length - 1];
    const uid = `vs-${j.id.replace(/[^a-zA-Z0-9]/g, '').slice(0, 24)}-${Date.now()}@vyhledavac`;
    const summary = `${first.from} → ${last.to} (${j.provider}${j.price != null ? ', ' + priceText(j) : ''})`;
    const lines = [
      'BEGIN:VCALENDAR',
      'VERSION:2.0',
      'PRODID:-//Vyhledavac Spoju//CS',
      'CALSCALE:GREGORIAN',
      'BEGIN:VEVENT',
      `UID:${uid}`,
      `DTSTAMP:${icsUtc(new Date().toISOString())}`,
      `DTSTART:${icsUtc(j.dep)}`,
      `DTEND:${icsUtc(j.arr)}`,
      `SUMMARY:${icsEsc(summary)}`,
      `LOCATION:${icsEsc(first.from)}`,
      `DESCRIPTION:${icsEsc(formatItineraryText(j))}`,
    ];
    if (j.link) lines.push(`URL:${j.link}`);
    lines.push('END:VEVENT', 'END:VCALENDAR', '');
    const blob = new Blob([lines.join('\r\n')], { type: 'text/calendar;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `spoj-${dayOf(j.dep)}-${hhmm(j.dep).replace(':', '')}.ics`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function renderEmpty(list) {
    const box = $('#empty');
    if (!S.data || list.length) { put(box, ''); return; }
    if (S.searching) { put(box, `<div class="skeleton" aria-hidden="true">${'<div></div>'.repeat(5)}</div>`); return; }
    const total = S.data.journeys.length;
    if (total) {
      put(box, `<div class="empty"><h3>Filtry skryly všechny spoje</h3><p>Našel jsem ${total} ${pl(total, 'spoj', 'spoje', 'spojů')}. Povolte další druhy dopravy, dopravce nebo kratší přestupy.</p><button class="btn main" type="button" data-act="reset-all">Ukázat všechny</button></div>`);
      return;
    }
    const names = kind => [...new Set(S.data.problems.filter(p => kind.includes(p.kind)).map(p => p.provider))];
    const failed = names(['error', 'blocked']), away = names(['not_served']);
    let text = 'V tuhle dobu tu nic nejede. Zkuste jiný čas nebo den.';
    if (failed.length) text = `Neodpověděli: ${failed.join(', ')}. Zkuste hledat znovu nebo zapněte další dopravce.`;
    else if (away.length) text = `Vybraní dopravci tuhle trasu neobsluhují (${listed(away, 5)}). Zapněte další.`;
    put(box, `<div class="empty"><h3>Žádný spoj jsem nenašel</h3><p>${esc(text)}</p><button class="btn main" type="button" data-act="research">Hledat znovu</button> <button class="btn" type="button" data-act="sheet" data-key="sources">Vybrat dopravce</button></div>`);
  }

  // ---- cenový kalendář ------------------------------------------------------------
  const WD_SHORT = ['po', 'út', 'st', 'čt', 'pá', 'so', 'ne'];

  function renderCalendar() {
    const box = $('#calendar');
    if (!S.calData && !S.calLoading && !S.calError) { put(box, ''); return; }
    const days = (S.calData && S.calData.days) || [];
    const priced = days.filter(d => d.price != null), prices = priced.map(d => d.price);
    const minP = prices.length ? Math.min(...prices) : null, maxP = prices.length ? Math.max(...prices) : null;
    const chosen = fDate.value, chosenDay = priced.find(d => d.date === chosen);
    const label = d => { const o = new Date(d.date + 'T12:00'); return `${WD_SHORT[d.weekday] || ''} ${o.getDate()}. ${o.getMonth() + 1}.`; };
    const cols = days.map(d => {
      const busy = d.status === 'pending' || d.status === 'running', best = minP != null && d.price != null && d.price - minP < 0.5;
      const height = d.price == null ? 0 : maxP > minP ? Math.round(20 + (d.price - minP) / (maxP - minP) * 80) : 50;
      return `<button type="button" class="day ${best ? 'best' : ''} ${d.weekday >= 5 ? 'weekend' : ''}" data-act="cal-pick" data-key="${esc(d.date)}" aria-pressed="${d.date === chosen}">
        <span class="day-bar"><i class="${busy ? 'busy' : ''}" style="block-size:${busy ? 30 : height}%"></i></span>
        <strong>${busy ? '…' : d.price != null ? esc(money(d.price)) : 'bez ceny'}</strong><span>${esc(label(d))}</span><small>${d.price != null ? esc(d.provider) : ''}</small></button>`;
    }).join('');
    let foot = '';
    if (minP != null) {
      const best = priced.find(d => d.price - minP < 0.5), save = chosenDay ? chosenDay.price - minP : 0;
      foot = `Nejlevněji ${esc(label(best))} za ${esc(money(minP))} (${esc(best.provider)})${save >= 1 ? `, o ${esc(money(save))} méně než ve vybraný den` : ''}. Kliknutím na den najdete jeho spoje.`;
    } else if (!S.calLoading && days.length) foot = 'Rychlí dopravci tu ceny nemají. Zkuste úplné hledání pro jeden den.';
    put(box, `<section class="cal" aria-label="Ceny v okolních dnech"><header><h3>Ceny v okolních dnech</h3>
        ${S.calLoading ? '<button type="button" class="link" data-act="cal-cancel">Zastavit</button>' : ''}
        <button type="button" class="x" data-act="cal-close" aria-label="Zavřít ceny v okolních dnech">${icon('x', 17)}</button></header>
      ${S.calError ? `<p class="cal-err">${esc(S.calError)}</p>` : ''}${cols ? `<div class="cal-days">${cols}</div>` : S.calError ? '' : '<p>Ptám se rychlých dopravců na sedm dní…</p>'}
      ${foot ? `<p>${foot}</p>` : ''}</section>`);
  }

  // ---- cestující ------------------------------------------------------------------
  function passengerCategory(p) {
    const age = Number(p.age);
    if (age < 6) return 'dítě do 6 let';
    if (age < 15) return 'dítě 6–14 let';
    if (age < 18) return 'mladistvý 15–17 let';
    if (age >= 65) return 'senior 65+';
    if (p.isic && age < 26) return 'student s ISIC';
    return 'dospělý';
  }

  // Předplatné zóny cestujícího pro server: {"PID": "P, 0, B, 1"}.
  function passesFor(i) {
    const out = {};
    S.passes.filter(e => (e.pax === 'all' || e.pax === i) && e.zones.trim()).forEach(e => {
      out[e.system] = out[e.system] ? `${out[e.system]}, ${e.zones}` : e.zones;
    });
    return out;
  }
  const activePasses = () => S.passes.filter(e => e.zones.trim() && (e.pax === 'all' || e.pax < S.pax.length));

  function passengerSummary() {
    if (S.pax.length > 1) return `${S.pax.length} ${S.pax.length < 5 ? 'cestující' : 'cestujících'}`;
    const p = S.pax[0], cards = [p.isic && 'ISIC', p.inKarta && `In Karta ${p.inKarta}`, p.skFree && 'SK zdarma', p.dTicket && 'D-Ticket', p.klima && 'KlimaTicket', activePasses().length && 'předplatné'].filter(Boolean);
    return `1 cestující, ${p.age} let${cards.length ? ` (${cards.join(', ')})` : ''}`;
  }

  // ---- postranní panel --------------------------------------------------------------
  const sheet = $('#sheet');
  const SHEETS = {
    pax: ['Kdo jede', paxSheet], sources: ['Dopravci', sourcesSheet],
    ways: ['Jak ušetřit', waysSheet], offers: ['Evropské slevy a jízdenky', offersSheet],
    settings: ['Nastavení', settingsSheet],
  };

  function renderSheet() {
    if (!S.sheet) return;
    const [title, body] = SHEETS[S.sheet];
    put($('#sheet-body'), `<header><h1 id="sheet-title">${title}</h1><button type="button" class="x" data-act="sheet-close" aria-label="Zavřít">${icon('x', 20)}</button></header>${body()}`);
  }

  let catalogSeq = 0;
  let catalogTimer = null;
  async function loadCatalogOffers() {
    const seq = ++catalogSeq;
    S.catalogLoading = true;
    if (S.sheet === 'offers') renderSheet();
    const qs = new URLSearchParams();
    if (S.catalogCountry) qs.set('country', S.catalogCountry);
    if (S.catalogType) qs.set('type', S.catalogType);
    if (S.catalogQuery.trim()) qs.set('q', S.catalogQuery.trim());
    if (S.pax.length === 1 && S.pax[0].age != null) qs.set('age', String(S.pax[0].age));
    qs.set('passengers', String(S.pax.length));
    if (fDate.value) qs.set('date', fDate.value);
    qs.set('limit', '80');
    try {
      const res = await fetch(`/api/offers?${qs.toString()}`);
      const data = await res.json();
      if (seq !== catalogSeq) return;
      S.catalogItems = data.offers || [];
      if (data.summary && S.meta) S.meta.euTickets = data.summary;
    } catch (e) {
      if (seq !== catalogSeq) return;
      S.catalogItems = [];
    } finally {
      if (seq === catalogSeq) {
        S.catalogLoading = false;
        if (S.sheet === 'offers') renderSheet();
      }
    }
  }

  function offersSheet() {
    const meta = (S.meta && S.meta.euTickets) || { total: 0, countries: [], types: [] };
    const countryOpts = `<option value="">Všechny země (${meta.total || 0})</option>`
      + meta.countries.map(c => `<option value="${esc(c.code)}"${S.catalogCountry === c.code ? ' selected' : ''}>${esc(c.name)} (${c.count})</option>`).join('');
    const typeOpts = `<option value="">Všechny typy</option>`
      + meta.types.map(t => `<option value="${esc(t.key)}"${S.catalogType === t.key ? ' selected' : ''}>${esc(t.label)} (${t.count})</option>`).join('');
    const items = S.catalogItems;
    const body = S.catalogLoading && !items
      ? `<p class="hint-text">${icon('loader-circle', 15, 'spin')} Načítám katalog evropských slev…</p>`
      : items && items.length
        ? `<p class="hint-text">Zobrazeno ${items.length} ${pl(items.length, 'nabídka', 'nabídky', 'nabídek')} pro ${esc(passengerSummary())}.</p><div class="offers-list">${items.map(offerCard).join('')}</div>`
        : '<p class="hint-text">Pro zadaný filtr jsem žádnou slevu nenašel.</p>';
    return `<p class="hint-text">Katalog evropských síťových jízdenek, slevových karet, cenových stropů a bezplatné dopravy. Vyhledávač je automaticky zohledňuje při hledání spojů.</p>
      <div class="catalog-filters">
        <select data-act="cat-country" aria-label="Země">${countryOpts}</select>
        <select data-act="cat-type" aria-label="Typ slevy">${typeOpts}</select>
        <input type="search" value="${esc(S.catalogQuery)}" placeholder="Hledat město, kartu, dopravce…" data-act="cat-q" aria-label="Hledat v katalogu slev">
      </div>
      ${body}`;
  }

  function paxSheet() {
    const rows = S.pax.map((p, i) => `<fieldset class="person"><legend>${S.pax.length > 1 ? `${i + 1}. cestující` : 'Cestující'}</legend>
        <div class="person-top"><label class="age"><input type="number" inputmode="numeric" min="0" max="120" value="${esc(p.age)}" data-act="age" data-key="${i}" aria-label="Věk"> let</label><span>${esc(passengerCategory(p))}</span>
        ${S.pax.length > 1 ? `<button type="button" class="x" data-act="pax-del" data-key="${i}" aria-label="Odebrat ${i + 1}. cestujícího">${icon('x', 17)}</button>` : ''}</div>
        <label class="pick-row">In Karta ČD <select data-act="pax-in" data-key="${i}">${[['', 'nemám'], ['25', 'sleva 25 %'], ['50', 'sleva 50 %'], ['100', 'IN 100 (síťová)']].map(([v, t]) => `<option value="${v}"${(p.inKarta || '') === v ? ' selected' : ''}>${t}</option>`).join('')}</select></label>
        ${toggle('pax-isic', i, p.isic, 'ISIC', p.isic && Number(p.age) >= 26 ? 'Slevu dává jen do 26 let. Počítám cenu pro dospělého.' : 'Studentské jízdné do 26 let')}
        ${toggle('pax-sk', i, p.skFree, 'Vlaky ZSSK zdarma', S.providersOn && !S.providersOn.has('ZSSK') && p.skFree ? 'Uplatní ji jen ZSSK. Zapněte ji v Dopravcích.' : 'Registrovaní studenti do 26 let a senioři od 62')}
        ${toggle('pax-dt', i, p.dTicket, 'Deutschlandticket', 'Regionální vlaky, autobusy a MHD v Německu')}
        ${toggle('pax-klima', i, p.klima, 'KlimaTicket Ö', 'Všechny vlaky, autobusy a MHD v Rakousku')}</fieldset>`).join('');
    return `${rows}${S.pax.length < MAX_PAX ? `<button type="button" class="btn" data-act="pax-add">${icon('plus', 16)}Přidat cestujícího</button>` : ''}
      <p class="hint-text">Cena je vždy za celou skupinu. ZSSK a ÖBB umějí cenu jen pro jednoho, ÖBB vždy pro dospělého bez slevy.</p>${passesSection()}`;
  }

  function passesSection() {
    const systems = S.meta && S.meta.idsSystems ? S.meta.idsSystems : [];
    if (!systems.length) return '';
    const example = name => (systems.find(x => x.name === name) || {}).example || '';
    const opt = (value, label, on) => `<option value="${esc(value)}"${on ? ' selected' : ''}>${esc(label)}</option>`;
    const rows = S.passes.map((e, i) => `<div class="pass-row">
        ${S.pax.length > 1 ? `<select data-act="pass-pax" data-key="${i}" aria-label="Komu předplatné patří">${opt('all', 'všichni', e.pax === 'all')}${S.pax.map((p, k) => opt(k, `${k + 1}. cestující`, e.pax === k)).join('')}</select>` : ''}
        <select data-act="pass-sys" data-key="${i}" aria-label="Dopravní systém">${systems.map(x => opt(x.name, x.name, x.name === e.system)).join('')}</select>
        <input type="text" value="${esc(e.zones)}" placeholder="zóny, např. ${esc(example(e.system))}" data-act="pass-zones" data-key="${i}" aria-label="Předplacené zóny" autocomplete="off">
        <button type="button" class="x" data-act="pass-del" data-key="${i}" aria-label="Odebrat předplatné">${icon('x', 17)}</button></div>`).join('');
    return `<section><h2>Předplatné MHD a krajů</h2>${rows}
      <button type="button" class="btn" data-act="pass-add">${icon('plus', 16)}Přidat předplatné</button>
      <p class="hint-text">Uvnitř svých zón jedete zdarma, počítám jen doplatek. Zóny oddělte čárkou, <strong>*</strong> znamená celou síť. Zónu zastávky ukazuje našeptávač.</p></section>`;
  }

  function waysSheet() {
    const hacks = (S.meta ? S.meta.hacks : []).map(h => sw('hack:' + h.name, S.hacksOn.has(h.name), esc(h.label))).join('');
    return `<p class="hint-text">Po odpovědi dopravců zkouším cestu poskládat levněji. Změny platí od dalšího hledání.</p>
      ${S.connectionsOnly ? '<p class="note">Je zapnuté Jen jízdní řád, takže se teď ceny ani úspory nehledají.</p>' : ''}
      <section><h2>Co zkoušet</h2>${hacks}</section>
      <section><h2>Regionální vlaky</h2>${sw('regional', S.regional, 'V Německu a Rakousku jen regionální', 'Platí v nich Deutschlandticket, Einfach-Raus-Ticket a zemské jízdenky. Bez ICE, IC, EC, railjetů a nočních vlaků.')}</section>`;
  }

  const STATUS_ICON = { ok: 'check', error: 'triangle-alert', blocked: 'ban', empty: 'circle-slash', running: 'loader-circle' };

  function sourcesSheet() {
    if (!S.meta || !S.providersOn) return '<p>Načítám seznam dopravců…</p>';
    const row = p => {
      const on = S.providersOn.has(p.name), st = providerStatus(p.name);
      const notes = [p.browser && (S.meta.playwright ? 'pomalejší, otevírá prohlížeč' : 'chybí prohlížeč Chromium'), !p.prices && !/bez cen/.test(p.label) && 'bez cen'].filter(Boolean);
      const state = st ? `<em class="st is-${st.status}">${STATUS_ICON[st.status] ? icon(STATUS_ICON[st.status], 14, st.status === 'running' ? 'spin' : '') : ''}${esc(st.status === 'error' ? 'chyba' : st.detail)}</em>` : '';
      return `<div class="source">${toggle('provider', p.name, on, esc(p.name), esc([p.label !== p.name && p.label, ...notes].filter(Boolean).join(', ')))}${state}</div>`;
    };
    const groups = (S.meta.regions || [{ key: '', label: 'Dopravci' }]).map(r => {
      const list = S.meta.providers.filter(p => (p.region || '') === r.key);
      if (!list.length) return '';
      const n = list.filter(p => S.providersOn.has(p.name)).length;
      return `<section><div class="region"><h2>${esc(r.label)}</h2><button type="button" class="link" data-act="prov-region" data-key="${esc(r.key)}">${n === list.length ? 'Vypnout všechny' : 'Zapnout všechny'}</button></div>${list.map(row).join('')}</section>`;
    }).join('');
    return `<div class="sheet-tools"><button type="button" class="btn" data-act="prov-fast">Jen rychlí</button><button type="button" class="btn" data-act="prov-all">Zapnout všechny</button></div>
      <p class="hint-text">Dopravce, který trasu neobsluhuje, se hledání nezdrží. Ceny si pamatuju hodinu, aby se weby dopravců nepřetěžovaly.</p>${groups}`;
  }

  function settingsSheet() {
    const theme = document.querySelector('meta[name="color-scheme"]').content;
    const cfg = S.mcpConfig;
    const code = (title, text, key) => `<h3>${title}</h3><pre>${esc(text)}</pre><button class="btn" type="button" data-act="mcp-copy" data-key="${key}">${icon('copy', 15)}Kopírovat</button>`;
    return `<section><h2>Vzhled</h2>${seg('theme', theme === 'light dark' ? 'system' : theme, [['system', `Podle systému`], ['light', 'Světlý'], ['dark', 'Tmavý']], 'Vzhled')}</section>
      <section><h2>Když něco nefunguje</h2><p class="hint-text">Soubor s diagnostikou obsahuje průběh posledního hledání. Pošlete ho místo snímků obrazovky.</p>
        <div class="sheet-tools">${S.sid ? `<button class="btn" type="button" data-act="diag-download">${icon('download', 15)}Stáhnout diagnostiku</button>` : ''}<button class="btn" type="button" data-act="diag" aria-expanded="${S.diagOpen}">${S.diagOpen ? 'Skrýt' : 'Zobrazit'} diagnostiku</button></div>
        ${S.diagOpen ? `<pre>${esc(diagText())}</pre><button class="btn" type="button" data-act="diag-copy">${icon('copy', 15)}Kopírovat</button>` : ''}</section>
      <section><h2>Hledání z Clauda</h2><p class="hint-text">Vyhledávač jde připojit jako MCP server do Claude Desktop, Claude Code nebo Antigravity. Ve Windows stačí ve složce programu spustit <strong>Pripojit-Claude.bat</strong>, nastavení doplní sám.</p>
        ${cfg ? code('Claude Desktop a Antigravity', JSON.stringify(cfg.stdio, null, 2), 'stdio') + code('Claude Code', cfg.claudeCodeCommand, 'claudeCode') + code('Streamable HTTP', `${cfg.http.startCommand}\n\n${JSON.stringify({ mcpServers: cfg.http.mcpServers }, null, 2)}`, 'http')
          : '<button class="btn" type="button" data-act="mcp-show">Zobrazit nastavení</button>'}</section>`;
  }

  // Průběh rozhodování programu je dlouhý – stahuje se, jen když si ho někdo otevře.
  async function loadTrace() {
    if (!S.sid || !S.diagOpen) return;
    const sid = S.sid;
    try {
      const data = await fetch(`/api/search/${sid}/trace`).then(r => r.json());
      if (sid !== S.sid) return;
      S.trace = data.trace || [];
      renderSheet();
    } catch (e) { /* diagnostika se obejde i bez něj */ }
  }

  function diagText() {
    const lines = [];
    const m = S.meta;
    if (!m) return 'Nastavení ze serveru se nenačetlo – server neběží nebo neodpovídá.';
    const v = m.version || {};
    lines.push(v.fingerprint
      ? `Verze serveru: větev ${v.branch || '?'}, commit ${v.commit || '?'}, otisk ${v.fingerprint}, spuštěn ${v.started || '?'}`
      : 'Verze serveru: neznámá – běží starší verze programu (před přidáním diagnostiky). Zavřete všechna okna aplikace a spusťte ji znovu.');
    if (S.staleServer) lines.push('POZOR: server byl mezitím vyměněn za jinou verzi – obnovte stránku (F5).');
    if (v.log) lines.push(`Záznam serveru: ${v.log}`);
    const names = m.providers.map(p => p.name);
    lines.push(`Zdroje, které server zná: ${names.join(', ')}`);
    const on = S.providersOn ? [...S.providersOn] : [];
    lines.push(`Zapnuté zdroje: ${on.join(', ') || '–'}`);
    const off = names.filter(n => !on.includes(n));
    if (off.length) lines.push(`Vypnuté zdroje: ${off.join(', ')} (zapnete v panelu Dopravci)`);
    lines.push(`Zapnuté hacky: ${S.hacksOn ? [...S.hacksOn].join(', ') || '–' : '–'}`);
    const errors = Object.entries(m.loadErrors || {});
    lines.push(errors.length ? `Moduly, které se nenačetly:\n${errors.map(([k, e]) => `  ${k}: ${e}`).join('\n')}` : 'Všechny moduly se načetly.');
    lines.push(`Prohlížeč pro ZSSK a OneTicket (Playwright): ${m.playwright ? 'ano' : 'ne'}`);
    if (m.mapy) lines.push(`Mapy.cz REST API: ${m.mapy.configured ? `ano (${m.mapy.source})` : 'ne (odhad + OSM + odkazy)'}`);
    if (S.data) {
      const q = S.data.query || {};
      lines.push('', `Poslední hledání: ${q.from} → ${q.to}, ${q.departure}${S.data.done ? '' : ' (běží)'}`);
      for (const p of S.data.providers || []) {
        lines.push(`  ${p.name}: ${p.status}${p.detail ? ` – ${p.detail}` : ''}${p.elapsed != null ? ` (${p.elapsed} s)` : ''}`);
      }
      for (const p of S.data.problems || []) lines.push(`  ! ${p.provider}: ${p.message}${p.raw ? ` [${p.raw}]` : ''}`);
      lines.push(`  Spojení ze serveru: ${(S.data.journeys || []).length}`);
      if (S.trace.length) {
        lines.push('', 'Jak program přemýšlel (lomy jízdenek, dotazy na dopravce):');
        for (const t of S.trace) lines.push(`  ${t}`);
      }
    }
    if (S.clientError) lines.push(`Chyba v prohlížeči: ${S.clientError}`);
    return lines.join('\n');
  }

  function uiSummary() {
    const total = S.data ? S.data.journeys.length : 0;
    const lines = [
      `Zobrazeno ${visibleJourneys().length} z ${total} spojení, řazení ${S.sort}, měna ${S.cur}`,
      `Přístup: na zastávku ${S.originAccess}, ze zastávky ${S.destinationAccess}`,
      `Filtry: druhy ${[...S.modes].join(', ') || '–'}, přestupy ${S.maxT}, rezerva +${S.buffer} min, pouze spojení (bez cen) ${S.connectionsOnly ? 'ano' : 'ne'}, jen s cenou ${S.onlyPriced ? 'ano' : 'ne'}, regionální ${S.regional ? 'ano' : 'ne'}, skrýt dražší i pomalejší ${S.pareto ? 'ano' : 'ne'}, skrýt horší se stejným odjezdem ${S.sameDep ? 'ano' : 'ne'}`,
      `Skrytí dopravci: ${[...S.off].join(', ') || '–'}`,
      `Zapnuté zdroje v prohlížeči: ${S.providersOn ? [...S.providersOn].join(', ') : '–'}`,
      `Prohlížeč: ${navigator.userAgent}`,
    ];
    if (S.staleServer) lines.push('POZOR: server byl mezitím vyměněn za jinou verzi.');
    if (S.clientError) lines.push(`Chyba v prohlížeči: ${S.clientError}`);
    return lines.join('\n');
  }

  function downloadDiag() {
    if (!S.sid) { toast('Nejdřív něco vyhledejte.'); return; }
    const a = document.createElement('a');
    a.href = `/api/search/${S.sid}/diagnostics.txt?ui=${encodeURIComponent(uiSummary())}`;
    a.download = '';
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  let toastTimer = null;
  function toast(text, ic = 'info') {
    const el = $('#toast');
    el.innerHTML = icon(ic, 18) + `<span>${esc(text)}</span>`;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, 2800);
  }

  // ---- akce ----------------------------------------------------------------
  async function saveMapyKey(keyVal) {
    S.mapyBusy = true;
    renderMapyPanel();
    try {
      const res = await fetch('/api/settings/mapy-key', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ apiKey: keyVal }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        toast(data.error || 'Klíč se nepodařilo uložit.');
      } else {
        if (S.meta) S.meta.mapy = data.mapy;
        toast(keyVal ? 'Mapy.cz API klíč uložen.' : 'Mapy.cz API klíč smazán.', 'check');
      }
    } catch (e) {
      toast('Server neodpovídá – klíč nebyl uložen.');
    } finally {
      S.mapyBusy = false;
      renderControls();
    }
  }

  function persistOptions() {
    if (S.providersOn) store.set('providers', [...S.providersOn]);
    store.set('hacks', [...S.hacksOn]);
    store.set('pax', S.pax);
    store.set('passes', S.passes);
    store.set('onlyPriced', S.onlyPriced);
    store.set('connectionsOnly', S.connectionsOnly);
    store.set('originAccess', S.originAccess);
    store.set('destinationAccess', S.destinationAccess);
    store.set('maxOriginMin', S.maxOriginMin);
    store.set('maxDestMin', S.maxDestMin);
    store.set('regional', S.regional);
    store.set('pareto', S.pareto);
    store.set('sameDep', S.sameDep);
    store.set('sort', S.sort);
    store.set('cur', S.cur);
  }

  function findJourney(id) {
    return getEnriched().find(j => j.id === id) || (S.data && S.data.journeys.find(j => j.id === id));
  }

  const ACTIONS = {
    mode(key) {
      // Všechno zapnuté: první kliknutí vybere jen tenhle druh dopravy.
      const m = S.modes.length === ALL_GROUPS.length ? [key] : S.modes.includes(key) ? S.modes.filter(x => x !== key) : [...S.modes, key];
      S.modes = m.length ? m : [...ALL_GROUPS];
    },
    'connections-only'() { S.connectionsOnly = !S.connectionsOnly; },
    'mapy-toggle'() { S.mapyOpen = !S.mapyOpen; },
    'mapy-save'() {
      const inp = $('#mapy-key-input');
      const val = inp ? inp.value.trim() : '';
      if (!val) { toast('Vložte prosím Mapy.cz API klíč.'); return false; }
      saveMapyKey(val);
      return false;
    },
    'mapy-clear'() { saveMapyKey(''); return false; },
    sheet(key) {
      S.sheet = key;
      renderSheet();
      if (!sheet.open) sheet.showModal();
      sheet.scrollTop = 0;
      if (key === 'offers') loadCatalogOffers();
      return false;
    },
    'sheet-close'() { sheet.close(); return false; },
    filters() { S.filtersOpen = !S.filtersOpen; },
    problems() { S.problemsOpen = !S.problemsOpen; },
    'offers-toggle'() { S.offersOpen = !S.offersOpen; },
    day(key) {
      const d = new Date(dayOf(S.data.query.departure) + 'T12:00');
      d.setDate(d.getDate() + Number(key));
      if (isoDate(d) < todayIso()) return false;
      fDate.value = isoDate(d);
      startSearch();
      return false;
    },
    tip(key) { [fFrom.value, fTo.value] = TIPS[Number(key)]; startSearch(); return false; },
    diag() { S.diagOpen = !S.diagOpen; loadTrace(); },
    'mcp-show'() {
      fetch('/api/mcp-config').then(r => r.json()).then(cfg => { S.mcpConfig = cfg; renderSheet(); }, () => toast('Nastavení se nepodařilo načíst.'));
      return false;
    },
    qdate(key) { fDate.value = key; },
    qtime(key) { fTime.value = key === 'now' ? nowTime() : key; },
    'recent-route'(key) {
      const r = S.routes[Number(key)];
      if (!r) return;
      fFrom.value = r.from;
      fTo.value = r.to;
      S.originCoords = null;
      S.destinationCoords = null;
      if (r.originAccess) S.originAccess = r.originAccess;
      if (r.destinationAccess) S.destinationAccess = r.destinationAccess;
      persistOptions();
      renderControls();
      startSearch();
      return false;
    },
    'recent-del'(key) {
      S.routes.splice(Number(key), 1);
      store.set('routes', S.routes);
    },
    calendar() { startCalendar(); return false; },
    'cal-cancel'() { cancelCalendar(); return false; },
    'cal-close'() { closeCalendar();  renderCalendar(); return false; },
    'cal-pick'(key) {
      fDate.value = key;
      const day = S.calData && S.calData.days && S.calData.days.find(d => d.date === key);
      if (key !== todayIso() && day && day.departure && hhmm(day.departure) < fTime.value) {
        fTime.value = '05:00';
      }
      renderQuickBar();
      renderCalendar();
      startSearch();
      return false;
    },
    research() { startSearch(); return false; },
    switch(key) {
      if (key.startsWith('hack:')) {
        const name = key.slice(5);
        S.hacksOn.has(name) ? S.hacksOn.delete(name) : S.hacksOn.add(name);
      } else { S[key] = !S[key]; }
    },
    sort(key) { S.sort = key; announce(); },
    carrier(key) { S.off.has(key) ? S.off.delete(key) : S.off.add(key); },
    reset() { S.modes = [...ALL_GROUPS]; S.maxT = 'any'; S.buffer = 0; S.onlyPriced = false; S.off.clear(); },
    'reset-all'() { ACTIONS.reset(); S.pareto = false; S.sameDep = false; },
    'pax-add'() { if (S.pax.length < MAX_PAX) S.pax.push({ age: 26, isic: false, skFree: false, dTicket: false, klima: false, inKarta: '' }); },
    'pax-del'(key) {
      const k = Number(key);
      if (S.pax.length <= 1) return;
      S.pax.splice(k, 1);
      S.passes = S.passes.filter(e => e.pax !== k).map(e => (e.pax !== 'all' && e.pax > k ? { ...e, pax: e.pax - 1 } : e));
    },
    'pass-add'() {
      const systems = S.meta && S.meta.idsSystems ? S.meta.idsSystems : [];
      if (systems.length && S.passes.length < 20) S.passes.push({ pax: S.pax.length > 1 ? 'all' : 0, system: systems.some(x => x.name === 'PID') ? 'PID' : systems[0].name, zones: '' });
    },
    'pass-del'(key) { S.passes.splice(Number(key), 1); },
    'pax-isic'(key) { const p = S.pax[Number(key)]; if (p) p.isic = !p.isic; },
    'pax-sk'(key) { const p = S.pax[Number(key)]; if (p) p.skFree = !p.skFree; },
    'pax-klima'(key) { const p = S.pax[Number(key)]; if (p) p.klima = !p.klima; },
    'pax-dt'(key) { const p = S.pax[Number(key)]; if (p) p.dTicket = !p.dTicket; },
    provider(key) { S.providersOn.has(key) ? S.providersOn.delete(key) : S.providersOn.add(key); },
    'prov-fast'() { S.providersOn = new Set(S.meta.providers.filter(p => !p.browser).map(p => p.name)); },
    'prov-region'(key) {
      const list = S.meta.providers.filter(p => (p.region || '') === key).map(p => p.name);
      const allOn = list.every(n => S.providersOn.has(n));
      list.forEach(n => allOn ? S.providersOn.delete(n) : S.providersOn.add(n));
    },
    'prov-all'() { S.providersOn = new Set(S.meta.providers.map(p => p.name)); },
    disable(key) { S.providersOn.delete(key); toast(`${key} je vypnutý pro další hledání.`); },
    toggle(key) {
      S.open = S.open === key ? null : key;
      if (S.open) ensureRouteMap(S.open);
    },
    'route-map-retry'(key) { ensureRouteMap(key, true); return false; },
    'diag-download'() { downloadDiag(); return false; },
    refresh() { startSearch(null, true); return false; },
    'diag-copy'() {
      navigator.clipboard.writeText(diagText()).then(() => toast('Diagnostika je ve schránce.'), () => toast('Kopírování se nepovedlo – označte text ručně.'));
      return false;
    },
    'mcp-copy'(key) {
      if (!S.mcpConfig) return false;
      const text = key === 'claudeCode'
        ? S.mcpConfig.claudeCodeCommand
        : key === 'http'
          ? JSON.stringify({ mcpServers: S.mcpConfig.http.mcpServers }, null, 2)
          : JSON.stringify(S.mcpConfig.stdio, null, 2);
      navigator.clipboard.writeText(text).then(
        () => toast('Konfigurace MCP zkopírována do schránky.', 'copy'),
        () => toast('Kopírování se nepovedlo – označte text ručně.')
      );
      return false;
    },
    'copy-itin'(key) {
      const j = findJourney(key);
      if (!j) return false;
      navigator.clipboard.writeText(formatItineraryText(j)).then(
        () => toast('Itinerář zkopírován do schránky.', 'copy'),
        () => toast('Kopírování se nepovedlo.')
      );
      return false;
    },
    'export-ics'(key) {
      const j = findJourney(key);
      if (!j) return false;
      downloadIcs(j);
      toast('Soubor .ics stažen – stačí ho otevřít v kalendáři.', 'calendar-plus');
      return false;
    },
    stops(key) { S.stopsOpen.has(key) ? S.stopsOpen.delete(key) : S.stopsOpen.add(key); },
  };

  document.addEventListener('click', ev => {
    const el = ev.target.closest('[data-act]');
    if (!el || el.tagName === 'INPUT' || el.tagName === 'SELECT') return;
    const act = ACTIONS[el.dataset.act];
    if (!act) return;
    ev.stopPropagation();
    const res = act(el.dataset.key);
    persistOptions();
    if (res !== false) render();
  });
  document.addEventListener('keydown', ev => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key === 'Enter') {
      ev.preventDefault();
      closeSuggest();
      startSearch();
      return;
    }
    if (ev.key === 'Escape') {
      if (!sugBox.hidden) { closeSuggest(); return; }
      if (S.mapyOpen) { S.mapyOpen = false; renderControls(); return; }
    }
  });
  document.addEventListener('change', ev => {
    const el = ev.target;
    if (el.dataset.key === 'theme') {
      // Bez uložené hodnoty stránka následuje systém.
      const pinned = el.value !== 'system';
      document.querySelector('meta[name="color-scheme"]').content = pinned ? el.value : 'light dark';
      try { pinned ? localStorage.setItem('vs.theme', el.value) : localStorage.removeItem('vs.theme'); } catch (e) { /* jen pohodlí */ }
      mountOpenRouteMap(true);
    } else if (el.dataset.act === 'pax-in') {
      const p = S.pax[Number(el.dataset.key)];
      if (p) p.inKarta = el.value;
    } else if (el.dataset.act === 'seg') {
      S[el.dataset.key] = el.dataset.key === 'buffer' ? Number(el.value) : el.value;
    } else if (el.dataset.act === 'max-origin-min' || el.dataset.act === 'max-dest-min') {
      const raw = el.value.trim();
      const val = raw ? String(Math.max(5, Math.min(180, parseInt(raw, 10) || 0))) : '';
      if (el.dataset.act === 'max-origin-min') S.maxOriginMin = val;
      else S.maxDestMin = val;
    } else if (el.dataset.act === 'age') {
      const v = Math.max(0, Math.min(120, parseInt(el.value, 10) || 0));
      const p = S.pax[Number(el.dataset.key) || 0];
      if (p) p.age = v;
    } else if (el.dataset.act === 'pass-pax' || el.dataset.act === 'pass-sys' || el.dataset.act === 'pass-zones') {
      const e = S.passes[Number(el.dataset.key)];
      if (!e) return;
      if (el.dataset.act === 'pass-pax') e.pax = el.value === 'all' ? 'all' : Number(el.value);
      else if (el.dataset.act === 'pass-sys') e.system = el.value;
      else e.zones = el.value.slice(0, 200);
    } else if (el.dataset.act === 'cat-country') {
      S.catalogCountry = el.value;
      loadCatalogOffers();
      return;
    } else if (el.dataset.act === 'cat-type') {
      S.catalogType = el.value;
      loadCatalogOffers();
      return;
    } else if (el.name === 'cur') {
      S.cur = el.value;
    } else return;
    persistOptions();
    render();
  });
  document.addEventListener('input', ev => {
    const el = ev.target;
    if (el && el.dataset && el.dataset.act === 'cat-q') {
      S.catalogQuery = el.value;
      clearTimeout(catalogTimer);
      catalogTimer = setTimeout(() => {
        const pos = el.selectionStart;
        loadCatalogOffers().then(() => {
          const inp = document.querySelector('[data-act="cat-q"]');
          if (inp && document.activeElement !== inp) {
            inp.focus({ preventScroll: true });
            if (pos != null) try { inp.setSelectionRange(pos, pos); } catch (e) {}
          }
        });
      }, 180);
    }
  });

  form.addEventListener('submit', startSearch);
  fDate.addEventListener('change', () => { renderQuickBar(); if (S.calData) renderCalendar(); });
  fTime.addEventListener('change', renderQuickBar);
  $('#cancel-btn').addEventListener('click', cancelSearch);
  $('#swap-btn').addEventListener('click', () => {
    const a = fFrom.value; fFrom.value = fTo.value; fTo.value = a;
    const acc = S.originAccess; S.originAccess = S.destinationAccess; S.destinationAccess = acc;
    const coords = S.originCoords; S.originCoords = S.destinationCoords; S.destinationCoords = coords;
    const lim = S.maxOriginMin; S.maxOriginMin = S.maxDestMin; S.maxDestMin = lim;
    persistOptions();
    renderControls();
  });
  sheet.addEventListener('close', () => { S.sheet = null; $('#sheet-body').vsHtml = null; });
  // Klik vedle panelu ho zavře i tam, kde prohlížeč nezná closedby.
  if (!('closedBy' in HTMLDialogElement.prototype)) {
    const outside = e => { const b = sheet.getBoundingClientRect(); return e.clientX < b.left || e.clientX > b.right || e.clientY < b.top || e.clientY > b.bottom; };
    let pressed = false;
    sheet.addEventListener('pointerdown', e => { pressed = outside(e); });
    sheet.addEventListener('pointerup', e => { if (pressed && outside(e)) sheet.close(); });
  }
  let resizeTimer = null;
  window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(renderResults, 150); });

  // Server se sám ukončí, když se prohlížeč delší dobu neozve.
  // Ping zároveň hlídá verzi: když spouštěč vymění server za novější (po
  // aktualizaci), stránka se sama obnoví, ať nezůstane u starého kódu.
  setInterval(() => {
    fetch('/api/ping').then(r => r.json()).then(r => {
      const mine = S.meta && S.meta.version && S.meta.version.fingerprint;
      if (!mine || !r.version || r.version === mine) return;
      if (!S.searching && !S.calLoading) location.reload();
      else if (!S.staleServer) { S.staleServer = true; toast('Program byl aktualizován – po hledání obnovte stránku (F5).'); }
    }).catch(() => {});
  }, 20000);

  // ---- start ---------------------------------------------------------------
  initForm();
  render();
  fetch('/api/meta').then(r => r.json()).then(meta => {
    S.meta = meta;
    const saved = store.get('providers', null);
    const names = meta.providers.map(p => p.name);
    S.providersOn = new Set(saved ? saved.filter(n => names.includes(n)) : meta.providers.filter(p => p.default).map(p => p.name));
    // Nově přidaní dopravci (např. Bileto, Arriva) se zapnou i uloženému výběru.
    // (Starší verze si „známé“ dopravce uložila dřív, než zapnula PKP, Leo Express
    // a IDS – proto nový klíč a jednorázové zapnutí všech dopravců přidaných od té doby.)
    const known = store.get('providersKnown2', null);
    const added = ['Bileto', 'Arriva', 'PKP', 'MÁV', 'DB', 'NS', 'Trenitalia', 'OUIGO', 'SNCF', 'Vy', 'DSB', 'SJ', 'BDŽ', 'CP', 'Srbijavoz', 'SBB', 'Renfe', 'Eurostar',
      'EuropeanSleeper', 'CFR', 'SŽ', 'HŽPP', 'LeoExpress', 'IDS', 'Plánovač', 'MHD', 'TCDD', 'IrishRail', 'Citylink', 'ScottishCitylink'];
    if (saved) meta.providers.filter(p => p.default && (Array.isArray(known) ? !known.includes(p.name) : added.includes(p.name)))
      .forEach(p => S.providersOn.add(p.name));
    // ČD dřív potřebovaly prohlížeč a ve výchozím výběru nebyly; teď odpovídají
    // přímo za pár sekund – jednou je zapneme i uloženému výběru.
    if (saved && names.includes('ČD') && !store.get('cdHttpOffered', false)) S.providersOn.add('ČD');
    store.set('cdHttpOffered', true);
    store.set('providersKnown2', names);
    persistOptions();
    render();
  }).catch(() => failClient('Nepodařilo se načíst nastavení ze serveru.'));
})();
