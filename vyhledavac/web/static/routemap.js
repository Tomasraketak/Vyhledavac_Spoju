/* Interaktivní mapa celé trasy spoje (pěšky / kolo / bus / vlak / MHD + přestupy).
 *
 * Bez externích knihoven a CDN: skládá standardní Web Mercator dlaždice
 * z lokální proxy /api/map-tile/{z}/{x}/{y}.png (Mapy.cz nebo OpenStreetMap)
 * a nad ně kreslí přesné vektorové SVG trasy, nácestné zastávky a přestupy.
 */
(() => {
  'use strict';

  const TILE = 256;
  const MIN_Z = 4;
  const MAX_Z = 16;
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);

  const LEG_STYLE = {
    train:   { color: '#1f6b52', darkColor: '#58ae90', width: 4.4, dash: '' },
    bus:     { color: '#c48312', darkColor: '#e0aa42', width: 4.4, dash: '' },
    metro:   { color: '#35659a', darkColor: '#86b1dd', width: 4.2, dash: '' },
    tram:    { color: '#35659a', darkColor: '#86b1dd', width: 4.0, dash: '' },
    ferry:   { color: '#35659a', darkColor: '#86b1dd', width: 4.0, dash: '6 4' },
    bike:    { color: '#c2410c', darkColor: '#fb923c', width: 3.8, dash: '9 5' },
    walk:    { color: '#4d6158', darkColor: '#a6b8af', width: 3.4, dash: '4 5' },
    unknown: { color: '#1f6b52', darkColor: '#58ae90', width: 4.0, dash: '' },
  };

  function isDark() {
    const meta = document.querySelector('meta[name="color-scheme"]');
    const c = meta ? meta.content : '';
    if (c === 'dark') return true;
    if (c === 'light') return false;
    return !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
  }

  function legColor(mode) {
    const s = LEG_STYLE[mode] || LEG_STYLE.unknown;
    return isDark() ? s.darkColor : s.color;
  }

  function latLonToWorld(lat, lon, z) {
    const scale = TILE * Math.pow(2, z);
    const clamped = Math.max(-85.0511, Math.min(85.0511, lat));
    const sin = Math.sin(clamped * Math.PI / 180);
    const x = (lon + 180) / 360 * scale;
    const y = (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * scale;
    return { x, y };
  }

  function worldToLatLon(wx, wy, z) {
    const scale = TILE * Math.pow(2, z);
    const lon = wx / scale * 360 - 180;
    const n = Math.PI - 2 * Math.PI * wy / scale;
    const lat = 180 / Math.PI * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
    return { lat, lon };
  }

  function boundsOfPoints(pts) {
    if (!pts || !pts.length) return null;
    let minLa = Infinity, maxLa = -Infinity, minLo = Infinity, maxLo = -Infinity;
    for (const [la, lo] of pts) {
      if (la < minLa) minLa = la;
      if (la > maxLa) maxLa = la;
      if (lo < minLo) minLo = lo;
      if (lo > maxLo) maxLo = lo;
    }
    return [minLa, minLo, maxLa, maxLo];
  }

  function modeTitle(mode) {
    return ({
      train: 'Vlak', bus: 'Autobus', metro: 'Metro', tram: 'Tramvaj',
      ferry: 'Loď', bike: 'Na kole', walk: 'Pěšky',
    })[mode] || 'Spoj';
  }

  function mount(container, data) {
    if (!container || !data || !data.bounds) return;
    const legs = data.legs || [];
    const markers = data.markers || [];
    const attrText = data.tileMode === 'mapy' ? '© Seznam.cz, a.s. (Mapy.com)' : '© přispěvatelé OpenStreetMap';
    const defaultTip = 'Přetažením posunete mapu · najetím na zastávky a přestupy zobrazíte podrobnosti';

    const legChips = legs.filter(l => l.points && l.points.length).map(l => {
      const col = legColor(l.mode);
      const label = l.line || modeTitle(l.mode);
      return `<button type="button" class="rm-leg-btn" data-rm-leg="${l.index}" title="Přiblížit: ${esc(l.from)} → ${esc(l.to)}">`
        + `<span class="rm-swatch ${l.mode === 'walk' ? 'dashed' : (l.mode === 'bike' ? 'bike' : '')}" style="background:${col}"></span>`
        + `<span>${esc(label)}</span></button>`;
    }).join('');

    container.innerHTML = `
      <div class="rm-head">
        <div class="rm-head-left">
          <span class="rm-title">Mapa celé trasy</span>
          <div class="rm-leg-bar">
            <button type="button" class="rm-leg-btn active" data-rm-fit="all">Celá trasa</button>
            ${legChips}
          </div>
        </div>
        <div class="rm-tools">
          <button type="button" class="rm-tool-btn" data-rm-zoom="in" aria-label="Přiblížit" title="Přiblížit">+</button>
          <button type="button" class="rm-tool-btn" data-rm-zoom="out" aria-label="Oddálit" title="Oddálit">−</button>
          <button type="button" class="rm-tool-btn" data-rm-expand aria-label="Zvětšit mapu" title="Zvětšit / zmenšit výšku mapy">⤢</button>
        </div>
      </div>
      <div class="rm-stage" tabindex="0" aria-label="Interaktivní mapa trasy">
        <div class="rm-tiles" aria-hidden="true"></div>
        <svg class="rm-svg" xmlns="http://www.w3.org/2000/svg"></svg>
        <div class="rm-attr">${esc(attrText)}</div>
      </div>
      <div class="rm-tip">${esc(defaultTip)}</div>
    `;

    const stage = container.querySelector('.rm-stage');
    const tilesEl = container.querySelector('.rm-tiles');
    const svgEl = container.querySelector('.rm-svg');
    const tipEl = container.querySelector('.rm-tip');

    const state = {
      z: 10,
      lat: (data.bounds[0] + data.bounds[2]) / 2,
      lon: (data.bounds[1] + data.bounds[3]) / 2,
      activeLeg: null,
      dragging: false,
      dragStartX: 0,
      dragStartY: 0,
      dragCenterWx: 0,
      dragCenterWy: 0,
    };

    function viewportSize() {
      const r = stage.getBoundingClientRect();
      return { w: Math.max(240, Math.round(r.width) || 640), h: Math.max(220, Math.round(r.height) || 340) };
    }

    function fitBounds(b) {
      if (!b) return;
      const { w, h } = viewportSize();
      const pad = 48;
      const usableW = Math.max(80, w - pad * 2);
      const usableH = Math.max(80, h - pad * 2);
      const [minLa, minLo, maxLa, maxLo] = b;
      let chosen = MAX_Z;
      for (let z = MAX_Z; z >= MIN_Z; z--) {
        const p1 = latLonToWorld(maxLa, minLo, z);
        const p2 = latLonToWorld(minLa, maxLo, z);
        const dx = Math.abs(p2.x - p1.x);
        const dy = Math.abs(p2.y - p1.y);
        if (dx <= usableW && dy <= usableH) {
          chosen = z;
          break;
        }
        chosen = z;
      }
      state.z = Math.max(MIN_Z, Math.min(MAX_Z, chosen));
      const p1 = latLonToWorld(maxLa, minLo, state.z);
      const p2 = latLonToWorld(minLa, maxLo, state.z);
      const mid = worldToLatLon((p1.x + p2.x) / 2, (p1.y + p2.y) / 2, state.z);
      state.lat = mid.lat;
      state.lon = mid.lon;
    }

    function project(lat, lon, center, w, h) {
      const p = latLonToWorld(lat, lon, state.z);
      return [w / 2 + (p.x - center.x), h / 2 + (p.y - center.y)];
    }

    function draw() {
      const { w, h } = viewportSize();
      const center = latLonToWorld(state.lat, state.lon, state.z);
      const maxTile = Math.pow(2, state.z);

      // 1. Dlaždice mapy
      const leftWx = center.x - w / 2;
      const topWy = center.y - h / 2;
      const x0 = Math.floor(leftWx / TILE);
      const x1 = Math.floor((leftWx + w) / TILE);
      const y0 = Math.floor(topWy / TILE);
      const y1 = Math.floor((topWy + h) / TILE);

      const tileImgs = [];
      for (let ty = y0; ty <= y1; ty++) {
        if (ty < 0 || ty >= maxTile) continue;
        for (let tx = x0; tx <= x1; tx++) {
          const wx = ((tx % maxTile) + maxTile) % maxTile;
          const sx = Math.round(tx * TILE - leftWx);
          const sy = Math.round(ty * TILE - topWy);
          tileImgs.push(
            `<img class="rm-tile" src="/api/map-tile/${state.z}/${wx}/${ty}.png" alt="" draggable="false" `
            + `style="left:${sx}px;top:${sy}px" onerror="this.style.opacity='0'">`
          );
        }
      }
      tilesEl.innerHTML = tileImgs.join('');

      // 2. Vektorová vrstva (SVG)
      svgEl.setAttribute('viewBox', `0 0 ${w} ${h}`);
      svgEl.setAttribute('width', String(w));
      svgEl.setAttribute('height', String(h));

      const halo = isDark() ? 'rgba(23,22,21,0.85)' : 'rgba(255,255,255,0.92)';
      const parts = [];

      // Trasy jednotlivých úseků (nejdřív podkladové lemování, pak barevné čáry)
      for (const leg of legs) {
        if (!leg.points || leg.points.length < 2) continue;
        const ptsStr = leg.points.map(([la, lo]) => {
          const [sx, sy] = project(la, lo, center, w, h);
          return `${sx.toFixed(1)},${sy.toFixed(1)}`;
        }).join(' ');
        const st = LEG_STYLE[leg.mode] || LEG_STYLE.unknown;
        const col = legColor(leg.mode);
        const dim = state.activeLeg !== null && state.activeLeg !== leg.index;
        const opacity = dim ? '0.28' : '0.96';
        const dash = st.dash ? ` stroke-dasharray="${st.dash}"` : '';
        const info = `${leg.line || modeTitle(leg.mode)}: ${leg.from} → ${leg.to}`;
        parts.push(
          `<polyline points="${ptsStr}" fill="none" stroke="${halo}" stroke-width="${st.width + 3.2}" `
          + `stroke-linecap="round" stroke-linejoin="round" opacity="${opacity}"/>`
        );
        parts.push(
          `<polyline class="rm-hit-leg" data-tip="${esc(info)}" points="${ptsStr}" fill="none" stroke="${col}" `
          + `stroke-width="${st.width}" stroke-linecap="round" stroke-linejoin="round" opacity="${opacity}"${dash}/>`
        );
      }

      // Nácestné zastávky (jemné tečky podél trasy)
      for (const leg of legs) {
        const col = legColor(leg.mode);
        const dim = state.activeLeg !== null && state.activeLeg !== leg.index;
        for (const st of leg.stops || []) {
          if (st.kind !== 'mid') continue;
          const [sx, sy] = project(st.lat, st.lon, center, w, h);
          if (sx < -12 || sx > w + 12 || sy < -12 || sy > h + 12) continue;
          const tip = `${st.name}${st.time ? ' (' + st.time + ')' : ''} · ${leg.line || modeTitle(leg.mode)}`;
          parts.push(
            `<circle class="rm-stop-dot" data-tip="${esc(tip)}" cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="3.6" `
            + `fill="${isDark() ? '#211f1e' : '#ffffff'}" stroke="${col}" stroke-width="2" opacity="${dim ? '0.35' : '1'}"/>`
          );
        }
      }

      // Hlavní body: start, nástup, přestupy, výstup, cíl
      const labelBoxes = [];
      function placeLabel(sx, sy, text, accent) {
        const tw = Math.min(180, text.length * 6.5 + 14);
        const th = 20;
        const bx = Math.max(6, Math.min(w - tw - 6, sx + 12));
        const by = Math.max(6, Math.min(h - th - 6, sy - 10));
        // Zabráníme překrývání štítků.
        for (const o of labelBoxes) {
          if (bx < o.x + o.w + 4 && bx + tw + 4 > o.x && by < o.y + o.h + 4 && by + th + 4 > o.y) return '';
        }
        labelBoxes.push({ x: bx, y: by, w: tw, h: th });
        const bg = accent ? '#ec3013' : (isDark() ? 'rgba(23,22,21,0.92)' : 'rgba(255,255,255,0.94)');
        const fg = accent ? '#ffffff' : (isDark() ? '#f3f2f2' : '#18181b');
        const bd = accent ? '#ec3013' : (isDark() ? '#52525b' : '#d4d4d8');
        const short = text.length > 26 ? text.slice(0, 25) + '…' : text;
        return `<g class="rm-label" pointer-events="none">`
          + `<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${tw.toFixed(1)}" height="${th}" rx="2" fill="${bg}" stroke="${bd}" stroke-width="1"/>`
          + `<text x="${(bx + 7).toFixed(1)}" y="${(by + 13.5).toFixed(1)}" fill="${fg}" font-size="11" font-weight="700" font-family="system-ui, sans-serif">${esc(short)}</text></g>`;
      }

      for (const mk of markers) {
        const [sx, sy] = project(mk.lat, mk.lon, center, w, h);
        const tip = `${mk.name}${mk.detail ? ' · ' + mk.detail : ''}`;
        if (mk.kind === 'start' || mk.kind === 'end') {
          const isStart = mk.kind === 'start';
          const fill = isStart ? '#15803d' : '#ec3013';
          const letter = isStart ? 'A' : 'B';
          parts.push(
            `<g class="rm-marker" data-tip="${esc(tip)}">`
            + `<circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="10.5" fill="${fill}" stroke="#ffffff" stroke-width="2.5"/>`
            + `<text x="${sx.toFixed(1)}" y="${(sy + 4).toFixed(1)}" text-anchor="middle" fill="#ffffff" font-size="11" font-weight="800" font-family="system-ui, sans-serif">${letter}</text></g>`
          );
          parts.push(placeLabel(sx, sy, mk.name, false));
        } else if (mk.kind === 'transfer') {
          parts.push(
            `<g class="rm-marker" data-tip="${esc(tip)}">`
            + `<circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="8.5" fill="#ffffff" stroke="#ec3013" stroke-width="3"/>`
            + `<circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="3" fill="#ec3013"/></g>`
          );
          parts.push(placeLabel(sx, sy, `Přestup: ${mk.name}`, true));
        } else {
          // board / alight
          parts.push(
            `<g class="rm-marker" data-tip="${esc(tip)}">`
            + `<circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="6.8" fill="#ffffff" stroke="#18181b" stroke-width="2.5"/>`
            + `<circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="2.2" fill="#18181b"/></g>`
          );
          parts.push(placeLabel(sx, sy, mk.name, false));
        }
      }

      svgEl.innerHTML = parts.join('');
    }

    function setActiveChip(key) {
      container.querySelectorAll('.rm-leg-btn').forEach(btn => {
        const match = key === 'all' ? btn.dataset.rmFit === 'all' : btn.dataset.rmLeg === String(key);
        btn.classList.toggle('active', match);
      });
    }

    // Ovládání tlačítek (přiblížení, oddálení, celá trasa, jednotlivé úseky, zvětšení)
    container.addEventListener('click', ev => {
      const fitBtn = ev.target.closest('[data-rm-fit]');
      if (fitBtn) {
        ev.stopPropagation();
        state.activeLeg = null;
        setActiveChip('all');
        fitBounds(data.bounds);
        tipEl.textContent = defaultTip;
        draw();
        return;
      }
      const legBtn = ev.target.closest('[data-rm-leg]');
      if (legBtn) {
        ev.stopPropagation();
        const idx = Number(legBtn.dataset.rmLeg);
        const leg = legs.find(l => l.index === idx);
        if (!leg || !leg.points || !leg.points.length) return;
        state.activeLeg = idx;
        setActiveChip(idx);
        fitBounds(boundsOfPoints(leg.points));
        tipEl.textContent = `${leg.line || modeTitle(leg.mode)}: ${leg.from} → ${leg.to}`;
        draw();
        return;
      }
      const zBtn = ev.target.closest('[data-rm-zoom]');
      if (zBtn) {
        ev.stopPropagation();
        const delta = zBtn.dataset.rmZoom === 'in' ? 1 : -1;
        state.z = Math.max(MIN_Z, Math.min(MAX_Z, state.z + delta));
        draw();
        return;
      }
      const expBtn = ev.target.closest('[data-rm-expand]');
      if (expBtn) {
        ev.stopPropagation();
        stage.classList.toggle('tall');
        draw();
        return;
      }
      const hit = ev.target.closest('[data-tip]');
      if (hit) {
        ev.stopPropagation();
        tipEl.textContent = hit.dataset.tip;
      }
    });

    svgEl.addEventListener('mousemove', ev => {
      const hit = ev.target.closest('[data-tip]');
      if (hit) tipEl.textContent = hit.dataset.tip;
    });

    // Posun mapy tažením myší / prstem
    stage.addEventListener('pointerdown', ev => {
      if (ev.button !== 0) return;
      state.dragging = true;
      state.dragStartX = ev.clientX;
      state.dragStartY = ev.clientY;
      const c = latLonToWorld(state.lat, state.lon, state.z);
      state.dragCenterWx = c.x;
      state.dragCenterWy = c.y;
      stage.classList.add('dragging');
      stage.setPointerCapture(ev.pointerId);
    });
    stage.addEventListener('pointermove', ev => {
      if (!state.dragging) return;
      const dx = ev.clientX - state.dragStartX;
      const dy = ev.clientY - state.dragStartY;
      const next = worldToLatLon(state.dragCenterWx - dx, state.dragCenterWy - dy, state.z);
      state.lat = Math.max(-84, Math.min(84, next.lat));
      state.lon = ((next.lon + 540) % 360) - 180;
      draw();
    });
    const endDrag = () => { state.dragging = false; stage.classList.remove('dragging'); };
    stage.addEventListener('pointerup', endDrag);
    stage.addEventListener('pointercancel', endDrag);

    stage.addEventListener('dblclick', ev => {
      ev.preventDefault();
      if (state.z < MAX_Z) {
        state.z += 1;
        draw();
      }
    });

    stage.addEventListener('wheel', ev => {
      if (!ev.ctrlKey && !ev.metaKey) return;
      ev.preventDefault();
      const nextZ = state.z + (ev.deltaY < 0 ? 1 : -1);
      if (nextZ >= MIN_Z && nextZ <= MAX_Z) {
        state.z = nextZ;
        draw();
      }
    }, { passive: false });

    fitBounds(data.bounds);
    draw();
  }

  window.RouteMap = { mount };
})();
