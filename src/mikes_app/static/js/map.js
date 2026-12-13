// MapLibre wrapper: raster basemaps, hillshade, the selected route, a searched network, a live route,
// a cursor linked to the profile, draggable start/end pins, point picking and a context menu.

import * as maplibregl from '../vendor/maplibre-gl/maplibre-gl.mjs';
import { h, clear, load, save, popupMenu, closeMenu, messageBox, dialog } from './ui.js';
import { api } from './api.js';

const OSM = '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a> contributors';

// Raster tiles here are 256 px; MapLibre assumes 512 unless told.
export const BASEMAPS = {
  usgs: {
    label: 'USGS Topo (US only)',
    tiles: ['https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}'],
    maxzoom: 16,
    attribution: 'Tiles courtesy of the <a href="https://www.usgs.gov/" target="_blank">U.S. Geological Survey</a>',
  },
  otm: {
    label: 'OpenTopoMap',
    tiles: ['a', 'b', 'c'].map((s) => `https://${s}.tile.opentopomap.org/{z}/{x}/{y}.png`),
    maxzoom: 17,
    attribution: `Map data ${OSM}, SRTM | Style &copy; <a href="https://opentopomap.org" target="_blank">OpenTopoMap</a> (<a href="https://creativecommons.org/licenses/by-sa/3.0/" target="_blank">CC-BY-SA</a>)`,
  },
  osm: {
    label: 'OpenStreetMap',
    tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
    maxzoom: 19,
    attribution: OSM,
  },
};

const TERRARIUM = {
  type: 'raster-dem',
  tiles: ['https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png'],
  encoding: 'terrarium',
  tileSize: 256,
  maxzoom: 15,
  attribution: 'Hillshade: <a href="https://registry.opendata.aws/terrain-tiles/" target="_blank">Mapzen Terrain Tiles</a> (AWS Open Data)',
};

const ROUTE_COLOR = '#ff00ff';
const EMPTY = { type: 'FeatureCollection', features: [] };

const line = (lat, lon, i0 = 0, i1 = lat.length - 1) => {
  const c = [];
  for (let i = i0; i <= i1; i++) if (lat[i] != null && lon[i] != null) c.push([lon[i], lat[i]]);
  return c;
};

export class RouteMap {
  /*
   * el: container. opts.units: 'imperial' | 'metric' for the scale bar. opts.viewKey: preference key under which
   * the view is kept, so a reload reopens the map where it was; `restored` says whether it did.
   * Callbacks, assignable later: onHover(index | null) when the pointer moves along the route (or a tap lands
   * on it); onMarkerDrag(which, {lat, lon}) after a pin is dragged.
   */
  constructor(el, { units = 'imperial', viewKey = 'mapview' } = {}) {
    this.el = el;
    this.onHover = null;
    this.onMarkerDrag = null;
    this._menus = [];
    this._data = { route: EMPTY, range: EMPTY, network: EMPTY, live: EMPTY };
    this._route = null;
    this._pins = {};
    this._ends = [];
    this._wpts = [];
    this._picking = null;
    this.loaded = false;

    el.classList.add('map-frame');
    this.toolbar = h('div', { class: 'toolbar map-toolbar' });
    this.hint = h('span', { class: 'map-hint' });
    const canvasBox = h('div', { class: 'map-canvas' });
    el.append(this.toolbar, h('div', { class: 'sunken-panel map-well' }, canvasBox));

    this.basemap = load('basemap', 'usgs');
    if (!(this.basemap in BASEMAPS)) this.basemap = 'usgs';
    this.hillshade = load('hillshade', false);
    const saved = load(viewKey);
    this.restored = Array.isArray(saved?.center) && saved.center.length === 2 && saved.center.every(Number.isFinite) && Number.isFinite(saved.zoom);

    try {
      this.map = new maplibregl.Map({
        container: canvasBox,
        style: this._style(),
        center: this.restored ? saved.center : [-98.5, 39.5],
        zoom: this.restored ? saved.zoom : 3,
        attributionControl: { compact: false },
        dragRotate: false,
        pitchWithRotate: false,
        touchPitch: false,
      });
    } catch (err) {
      this.map = null;
      canvasBox.append(h('div', { class: 'map-error' },
        'The map needs WebGL 2, which this browser did not provide. ', String(err.message || err)));
      return;
    }
    this.map.touchZoomRotate.disableRotation();
    this.map.on('moveend', () => {
      const c = this.map.getCenter();
      save(viewKey, { center: [c.lng, c.lat], zoom: this.map.getZoom() });
    });
    this.scale = new maplibregl.ScaleControl({ unit: units === 'metric' ? 'metric' : 'imperial' });
    this.map.addControl(this.scale, 'bottom-left');
    this._buildToolbar();
    this.map.on('load', () => {
      this.loaded = true;
      for (const k of Object.keys(this._data)) this.map.getSource(k).setData(this._data[k]);
      this._paintRoute();
    });
    this._bindPointer();
    new ResizeObserver(() => this.map.resize()).observe(canvasBox);
  }

  _style() {
    const sources = { hillshade: TERRARIUM };
    const layers = [{ id: 'paper', type: 'background', paint: { 'background-color': '#f0eee8' } }];
    for (const [k, b] of Object.entries(BASEMAPS)) {
      sources[k] = { type: 'raster', tiles: b.tiles, tileSize: 256, maxzoom: b.maxzoom, attribution: b.attribution };
      layers.push({ id: k, type: 'raster', source: k, layout: { visibility: k === this.basemap ? 'visible' : 'none' } });
    }
    layers.push({
      id: 'hillshade', type: 'hillshade', source: 'hillshade',
      layout: { visibility: this.hillshade ? 'visible' : 'none' },
      // shadows only: highlights would wash out basemaps that carry their own relief shading
      paint: { 'hillshade-exaggeration': 0.4, 'hillshade-shadow-color': '#000000', 'hillshade-highlight-color': 'rgba(255,255,255,0)' },
    });
    for (const k of ['network', 'route', 'range', 'live']) sources[k] = { type: 'geojson', data: EMPTY };
    // The route is one short line per segment. Simplification discards lines shorter than a fraction of a pixel,
    // which is every segment of a track recorded a metre at a time, so the route and its range are kept whole.
    sources.route.tolerance = 0;
    sources.range.tolerance = 0;
    const ln = { 'line-join': 'round', 'line-cap': 'round' };
    layers.push(
      { id: 'net-road', type: 'line', source: 'network', filter: ['==', ['get', 'kind'], 'road'], layout: ln,
        paint: { 'line-color': '#7a7a7a', 'line-width': 1 } },
      { id: 'net-trail', type: 'line', source: 'network', filter: ['!=', ['get', 'kind'], 'road'], layout: ln,
        paint: { 'line-color': '#8a6a20', 'line-width': 1, 'line-dasharray': [2, 1] } },
      { id: 'range-casing', type: 'line', source: 'range', layout: ln, paint: { 'line-color': '#000000', 'line-width': 11 } },
      { id: 'range', type: 'line', source: 'range', layout: ln, paint: { 'line-color': '#ffff00', 'line-width': 9 } },
      { id: 'route-casing', type: 'line', source: 'route', layout: ln, paint: { 'line-color': '#ffffff', 'line-width': 6 } },
      { id: 'route', type: 'line', source: 'route', layout: ln, paint: { 'line-color': ROUTE_COLOR, 'line-width': 3 } },
      { id: 'route-hit', type: 'line', source: 'route', paint: { 'line-color': '#000000', 'line-width': 18, 'line-opacity': 0 } },
      { id: 'live-casing', type: 'line', source: 'live', layout: ln, paint: { 'line-color': '#ffffff', 'line-width': 7 } },
      { id: 'live', type: 'line', source: 'live', layout: ln, paint: { 'line-color': '#000080', 'line-width': 4 } },
    );
    return { version: 8, sources, layers };
  }

  _set(key, fc) {
    this._data[key] = fc;
    if (this.loaded) this.map.getSource(key).setData(fc);
  }

  _buildToolbar() {
    const btn = (label, title, fn) => h('button', { type: 'button', title, onclick: fn }, label);
    this.layersBtn = btn('Layers ▾', 'Basemap and hillshade', () => this._layerPicker());
    this.toolbar.append(
      this.layersBtn,
      btn('+', 'Zoom in', () => this.map.zoomIn({ duration: 0 })),
      btn('−', 'Zoom out', () => this.map.zoomOut({ duration: 0 })),
      btn('Fit', 'Zoom to the route', () => this.fit()),
      btn('Go to…', 'Go to coordinates or a place', () => this.goTo()),
      btn('My location', 'Show where this device is', () => this.locate().catch((e) => messageBox(e.message, { title: 'My location', icon: 'warning' }))),
      this.hint,
    );
  }

  _layerPicker() {
    if (this._picker) {
      this._picker.remove();
      this._picker = null;
      return;
    }
    const radios = Object.entries(BASEMAPS).map(([k, b]) => {
      const id = 'bm-' + k;
      return h('div', { class: 'field-row' },
        h('input', { type: 'radio', name: 'basemap', id, value: k, checked: k === this.basemap, onchange: () => this.setBasemap(k) }),
        h('label', { for: id }, b.label));
    });
    const hs = h('div', { class: 'field-row' },
      h('input', { type: 'checkbox', id: 'bm-hillshade', checked: this.hillshade, onchange: (ev) => this.setHillshade(ev.target.checked) }),
      h('label', { for: 'bm-hillshade' }, 'Hillshade'));
    this._picker = h('div', { class: 'window layer-picker' },
      h('div', { class: 'title-bar' }, h('div', { class: 'title-bar-text' }, 'Map layers'),
        h('div', { class: 'title-bar-controls' }, h('button', { 'aria-label': 'Close', type: 'button', onclick: () => this._layerPicker() }))),
      h('div', { class: 'window-body' }, h('fieldset', {}, h('legend', {}, 'Basemap'), radios), hs));
    this.el.append(this._picker);
  }

  setBasemap(key) {
    if (!this.map || !(key in BASEMAPS)) return;
    for (const k of Object.keys(BASEMAPS)) this.map.setLayoutProperty(k, 'visibility', k === key ? 'visible' : 'none');
    this.basemap = key;
    save('basemap', key);
  }

  setHillshade(on) {
    if (!this.map) return;
    this.map.setLayoutProperty('hillshade', 'visibility', on ? 'visible' : 'none');
    this.hillshade = !!on;
    save('hillshade', !!on);
  }

  setUnits(units) {
    this.scale?.setUnit(units === 'metric' ? 'metric' : 'imperial');
  }

  /*
   * The selected route. points: {lat: [], lon: []} or null. Optional per-point colouring:
   * scalar: [value per point] (null for none) and colours: [[value, '#rrggbb'], ...] stops, interpolated linearly.
   * Segment i runs from point i to i + 1 and takes scalar[i].
   */
  setRoute(points, { scalar = null, colours = null } = {}) {
    this._route = points && points.lat?.length ? points : null;
    this._colouring = scalar && colours ? { scalar, colours } : null;
    for (const m of this._ends) m.remove();
    this._ends = [];
    this._set('range', EMPTY);
    if (!this._route) {
      this._set('route', EMPTY);
      return;
    }
    const { lat, lon } = this._route;
    const feats = [];
    for (let i = 0; i < lat.length - 1; i++) {
      if (lat[i] == null || lat[i + 1] == null) continue;
      const props = { i };
      if (scalar && scalar[i] != null) props.v = scalar[i];
      feats.push({ type: 'Feature', properties: props, geometry: { type: 'LineString', coordinates: [[lon[i], lat[i]], [lon[i + 1], lat[i + 1]]] } });
    }
    this._set('route', { type: 'FeatureCollection', features: feats });
    this._paintRoute();
    if (this.map) {
      const n = lat.length - 1;
      this._ends = [
        new maplibregl.Marker({ element: h('div', { class: 'route-end start', title: 'Start' }) }).setLngLat([lon[0], lat[0]]).addTo(this.map),
        new maplibregl.Marker({ element: h('div', { class: 'route-end finish', title: 'Finish' }) }).setLngLat([lon[n], lat[n]]).addTo(this.map),
      ];
    }
  }

  _paintRoute() {
    if (!this.loaded) return;
    let color = ROUTE_COLOR;
    if (this._colouring) {
      const stops = this._colouring.colours.flat();
      color = ['case', ['has', 'v'], ['interpolate', ['linear'], ['get', 'v'], ...stops], '#808080'];
    }
    this.map.setPaintProperty('route', 'line-color', color);
  }

  // Highlight points i0..i1 of the route, or clear with null.
  setRange(i0, i1) {
    if (i0 == null || !this._route) return this._set('range', EMPTY);
    const c = line(this._route.lat, this._route.lon, i0, i1);
    this._set('range', c.length > 1 ? { type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: c } } : EMPTY);
  }

  // edges: [{lat: [], lon: [], kind: 'road' | 'trail'}] or null. Drawn dim, under the route.
  setNetwork(edges) {
    const feats = (edges || []).map((e) => ({
      type: 'Feature', properties: { kind: e.kind }, geometry: { type: 'LineString', coordinates: line(e.lat, e.lon) },
    }));
    this._set('network', { type: 'FeatureCollection', features: feats });
  }

  // The best route so far of a search in progress: {lat, lon}, a list of them (pieces drawn as one), or null.
  setLiveRoute(points) {
    if (Array.isArray(points)) {
      const parts = points.map((p) => line(p.lat, p.lon)).filter((c) => c.length > 1);
      return this._set('live', parts.length ? { type: 'Feature', properties: {}, geometry: { type: 'MultiLineString', coordinates: parts } } : EMPTY);
    }
    const c = points ? line(points.lat, points.lon) : [];
    this._set('live', c.length > 1 ? { type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: c } } : EMPTY);
  }

  // Waypoints with labels: [{lat, lon, name, aid}], aid for an aid station. HTML markers, so no glyph server is needed.
  setWaypoints(wpts) {
    for (const m of this._wpts) m.remove();
    this._wpts = [];
    if (!this.map) return;
    for (const w of wpts || []) {
      const el = h('div', { class: w.aid ? 'waypoint aid' : 'waypoint' },
        h('span', { class: 'waypoint-dot' }), w.name ? h('span', { class: 'waypoint-label' }, w.name) : null);
      this._wpts.push(new maplibregl.Marker({ element: el, anchor: 'left', offset: [-4, 0] }).setLngLat([w.lon, w.lat]).addTo(this.map));
    }
  }

  // Cursor marker linked to the profile; null hides it.
  setCursor(lat, lon) {
    if (!this.map) return;
    if (lat == null) {
      this._cursor?.remove();
      this._cursor = null;
      return;
    }
    if (!this._cursor) this._cursor = new maplibregl.Marker({ element: h('div', { class: 'map-cursor' }) });
    this._cursor.setLngLat([lon, lat]).addTo(this.map);
  }

  // Start / end pin: which = 'start' | 'end'; pos {lat, lon} or null. Draggable pins report via onMarkerDrag.
  setMarker(which, pos, { draggable = false } = {}) {
    if (!this.map) return;
    this._pins[which]?.remove();
    delete this._pins[which];
    if (!pos) return;
    const el = h('div', { class: 'map-pin ' + which, title: which === 'start' ? 'Start' : 'End' }, which === 'start' ? 'S' : 'E');
    const m = new maplibregl.Marker({ element: el, draggable, anchor: 'bottom' }).setLngLat([pos.lon, pos.lat]).addTo(this.map);
    m.on('dragend', () => {
      const ll = m.getLngLat();
      this.onMarkerDrag?.(which, { lat: ll.lat, lon: ll.lng });
    });
    this._pins[which] = m;
  }

  // Context menu items: fn({lat, lon}) -> [{label, onClick, disabled} | {separator: true}]. Providers are
  // called in the order added; separators go between their groups.
  addContextItems(fn) {
    this._menus.push(fn);
  }

  // Resolves to {lat, lon} at the next click or tap on the map, or null on Escape.
  pick(message = 'Click the map to choose a point. Esc cancels.') {
    if (!this.map) return Promise.resolve(null);
    this._picking?.(null);
    return new Promise((resolve) => {
      const canvas = this.map.getCanvas();
      const esc = (ev) => ev.key === 'Escape' && done(null);
      const done = (v) => {
        this._picking = null;
        canvas.style.cursor = '';
        this.el.classList.remove('picking');
        this.hint.textContent = '';
        document.removeEventListener('keydown', esc);
        resolve(v);
      };
      this._picking = done;
      canvas.style.cursor = 'crosshair';
      this.el.classList.add('picking');
      this.hint.textContent = message;
      document.addEventListener('keydown', esc);
    });
  }

  // Device position as {lat, lon, accuracy_m}; also marks it and centres the map there.
  locate() {
    // The desktop window (pywebview) never answers a location request: the system gives it no location.
    if ('pywebview' in window) {
      return Promise.reject(new Error('The desktop window cannot get this device\'s location. My location needs a ' +
        'browser on a device that can find its location; here, use Go to… with a place name or coordinates.'));
    }
    if (!window.isSecureContext) {
      return Promise.reject(new Error('This browser does not share its location with the app at this address. My ' +
        'location works in a browser on the computer running the app, at localhost.'));
    }
    if (!navigator.geolocation) return Promise.reject(new Error('This browser has no location service.'));
    return new Promise((resolve, reject) => {
      navigator.geolocation.getCurrentPosition(
        (p) => {
          const pos = { lat: p.coords.latitude, lon: p.coords.longitude, accuracy_m: p.coords.accuracy };
          if (this.map) {
            if (!this._here) this._here = new maplibregl.Marker({ element: h('div', { class: 'map-here', title: 'You are here' }) });
            this._here.setLngLat([pos.lon, pos.lat]).addTo(this.map);
            this.map.jumpTo({ center: [pos.lon, pos.lat], zoom: Math.max(this.map.getZoom(), 13) });
          }
          resolve(pos);
        },
        (e) => reject(new Error(e.code === 1 ? 'Location permission was denied.' : 'Could not get a location fix: ' + e.message)),
        { enableHighAccuracy: true, timeout: 20000, maximumAge: 30000 },
      );
    });
  }

  // Dialog: type coordinates or a place name; the server parses the one and looks up the other.
  goTo() {
    if (!this.map) return;
    const input = h('input', { type: 'text', class: 'wide', autocomplete: 'off', spellcheck: false, placeholder: '42.31273, -74.18982' });
    const msg = h('div', { class: 'goto-msg' });
    const list = h('div', { class: 'sunken-panel goto-results', hidden: true });
    const d = dialog({
      title: 'Go to',
      width: 420,
      body: [
        h('div', { class: 'field-row-stacked' }, h('label', {}, 'Coordinates or a place name'), input),
        msg,
        list,
        h('p', { class: 'goto-credit' }, 'Search by ', h('a', { href: 'https://nominatim.openstreetmap.org/', target: '_blank' }, 'OpenStreetMap Nominatim')),
      ],
      buttons: [{ label: 'Go', value: true, default: true }, { label: 'Cancel', value: false }],
      onButton: async (v) => {
        if (!v) return true;
        const q = input.value.trim();
        list.hidden = true;
        if (!q) {
          msg.textContent = 'Type coordinates or a place name.';
          return false;
        }
        msg.textContent = 'Searching…';
        let rs;
        try {
          rs = (await api.get('/geocode?q=' + encodeURIComponent(q), { quiet: true })).results;
        } catch (e) {
          msg.textContent = e.message;
          return false;
        }
        if (rs.length === 1) {
          this.showPlace(rs[0]);
          return true;
        }
        if (!rs.length) {
          msg.textContent = `No places found for “${q}”.`;
          return false;
        }
        msg.textContent = `${rs.length} places match. Choose one:`;
        const rows = rs.map((r) => h('tr', { title: r.name, onclick: () => { this.showPlace(r); d.close(true); } }, h('td', {}, r.name)));
        clear(list, h('table', { class: 'interactive' }, h('tbody', {}, rows)));
        list.hidden = false;
        return false;
      },
    });
    return d.result;
  }

  // Move to a geocode result ({name, lat, lon, bbox: [s, w, n, e] | null}) and mark it. The mark goes with the
  // next one or a click on it; right-click or long press on it opens the map's menu for that point.
  showPlace(r) {
    if (!this.map) return;
    this.clearPlace();
    if (r.bbox) {
      const [s, w, n, e] = r.bbox;
      const pad = Math.min(40, this.map.getContainer().clientWidth / 8, this.map.getContainer().clientHeight / 8);
      this.map.fitBounds([[w, s], [e, n]], { padding: pad, duration: 0, maxZoom: 15 });
    } else this.map.jumpTo({ center: [r.lon, r.lat], zoom: 14 });
    const el = h('div', { class: 'map-place', title: `${r.name} (click to remove)` },
      h('span', { class: 'map-place-dot' }), h('span', { class: 'map-place-label' }, r.name));
    el.addEventListener('click', (ev) => {
      ev.stopPropagation();
      if (Date.now() - this._menuAt < 700) return; // the click that ends a long press
      if (this._picking) return this._picking({ lat: r.lat, lon: r.lon });
      this.clearPlace();
    });
    el.addEventListener('contextmenu', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      this._openMenu(ev.clientX, ev.clientY, { lat: r.lat, lng: r.lon });
    });
    this._place = new maplibregl.Marker({ element: el, anchor: 'left', offset: [-6, 0] }).setLngLat([r.lon, r.lat]).addTo(this.map);
  }

  clearPlace() {
    this._place?.remove();
    this._place = null;
  }

  // Zoom to the given points ({lat, lon}), else the route, else the live route.
  fit(points = null) {
    if (!this.map) return;
    const p = points || this._route || this._liveBounds();
    if (!p || !p.lat?.length) return;
    let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
    for (let i = 0; i < p.lat.length; i++) {
      if (p.lat[i] == null) continue;
      w = Math.min(w, p.lon[i]); e = Math.max(e, p.lon[i]);
      s = Math.min(s, p.lat[i]); n = Math.max(n, p.lat[i]);
    }
    if (w === Infinity) return;
    const pad = Math.min(40, this.map.getContainer().clientWidth / 8, this.map.getContainer().clientHeight / 8);
    this.map.fitBounds([[w, s], [e, n]], { padding: pad, duration: 0, maxZoom: 16 });
  }

  _liveBounds() {
    const g = this._data.live.geometry;
    const cs = g?.type === 'MultiLineString' ? g.coordinates.flat() : g?.coordinates;
    return cs ? { lon: cs.map((c) => c[0]), lat: cs.map((c) => c[1]) } : null;
  }

  resize() {
    this.map?.resize();
  }

  _bindPointer() {
    const map = this.map;
    // Route hover -> nearest route point among the segments under the pointer.
    const nearest = (pt) => {
      if (!this._route) return null;
      const box = [[pt.x - 9, pt.y - 9], [pt.x + 9, pt.y + 9]];
      const feats = map.queryRenderedFeatures(box, { layers: ['route-hit'] });
      let best = null, bd = Infinity;
      for (const f of feats) {
        for (const j of [f.properties.i, f.properties.i + 1]) {
          const q = map.project([this._route.lon[j], this._route.lat[j]]);
          const d = (q.x - pt.x) ** 2 + (q.y - pt.y) ** 2;
          if (d < bd) { bd = d; best = j; }
        }
      }
      return best;
    };
    let pending = null;
    let hovering = false;
    map.on('mousemove', (ev) => {
      if (!this.onHover || this._picking) return;
      if (pending) { pending = ev.point; return; }
      pending = ev.point;
      requestAnimationFrame(() => {
        const i = nearest(pending);
        pending = null;
        if (i != null) { hovering = true; this.onHover(i); }
        else if (hovering) { hovering = false; this.onHover(null); }
      });
    });
    // MapLibre's mouseout also fires when the pointer passes onto a marker, so use the container's mouseleave.
    map.getContainer().addEventListener('mouseleave', () => { if (hovering) { hovering = false; this.onHover?.(null); } });

    map.on('click', (ev) => {
      if (Date.now() - this._menuAt < 700) return; // the click that ends a long press
      if (this._picking) return this._picking({ lat: ev.lngLat.lat, lon: ev.lngLat.lng });
      const i = nearest(ev.point);
      if (i != null) this.onHover?.(i);
    });

    this._menuAt = 0;
    const openMenu = (x, y, lngLat) => {
      if (Date.now() - this._menuAt < 700) return; // a long press can also produce a native contextmenu
      this._menuAt = Date.now();
      const at = { lat: lngLat.lat, lon: lngLat.lng };
      const items = [];
      for (const fn of this._menus) {
        const group = fn(at) || [];
        if (group.length && items.length) items.push({ separator: true });
        items.push(...group);
      }
      if (items.length) items.push({ separator: true });
      items.push({ label: `Copy ${at.lat.toFixed(5)}, ${at.lon.toFixed(5)}`, onClick: () => navigator.clipboard?.writeText(`${at.lat.toFixed(5)}, ${at.lon.toFixed(5)}`) });
      popupMenu(x, y, items);
    };
    this._openMenu = openMenu;
    map.on('contextmenu', (ev) => {
      ev.preventDefault();
      const r = map.getContainer().getBoundingClientRect();
      openMenu(r.left + ev.point.x, r.top + ev.point.y, ev.lngLat);
    });
    // Long press for touch screens; iOS Safari has no contextmenu event.
    const box = map.getContainer();
    let timer = null, start = null;
    const cancel = () => { clearTimeout(timer); timer = null; };
    box.addEventListener('touchstart', (ev) => {
      cancel();
      if (ev.touches.length !== 1) return;
      const t = ev.touches[0];
      start = [t.clientX, t.clientY];
      timer = setTimeout(() => {
        const r = box.getBoundingClientRect();
        openMenu(start[0], start[1], map.unproject([start[0] - r.left, start[1] - r.top]));
      }, 600);
    }, { passive: true });
    box.addEventListener('touchmove', (ev) => {
      const t = ev.touches[0];
      if (timer && (ev.touches.length > 1 || Math.hypot(t.clientX - start[0], t.clientY - start[1]) > 8)) cancel();
    }, { passive: true });
    box.addEventListener('touchend', cancel);
    box.addEventListener('touchcancel', cancel);
    map.on('movestart', (ev) => ev.originalEvent && closeMenu()); // user pans close it; resizes do not
  }
}
