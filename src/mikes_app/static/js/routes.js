// Routes workspace: route list, map, linked elevation profile, and the Pacing Plan | Vertmaxxer | Info tabs.

import { h, clear, renderTable, tabs, dialog, confirmBox, promptBox, popupMenu, load, save, scrollHint, fullscreenButton } from './ui.js';
import { RouteMap } from './map.js';
import { chart, VGA } from './chart.js';
import * as planner from './planner.js';
import * as finder from './finder.js';

const GROUP = 'route'; // cursor-sync group for the profile and any strips under it
// Where a route's OpenStreetMap labels put it: a thin band under its elevation profile.
const SURFACE_COLOURS = { road: VGA.gray, trail: VGA.green, dirt: '#996633' };
const SURFACE_TIP = 'By OpenStreetMap, shown as a band along the bottom of the elevation profile: grey road, green trail, '
  + 'brown dirt (counted as trail). The band is thinner where the map shows no way or has no data yet, in the colour the '
  + 'plan counts it as: a short gap between two stretches of one surface as that surface, any other as most of the route.';
const ribbonOf = (surface) => (surface || []).map(([a, b, k, assumed]) => [a, b, SURFACE_COLOURS[k], assumed]);
const surfaceKey = () => h('span', { class: 'm-keys route-surfkey', title: SURFACE_TIP, hidden: true },
  [...Object.entries(SURFACE_COLOURS).map(([k, c]) => h('span', { class: 'm-key' }, h('i', { class: 'm-swatch ribbon', style: `--c: ${c}` }), k)),
    h('span', { class: 'm-key' }, h('i', { class: 'm-swatch ribbon thin', style: `--c: ${VGA.gray}` }), 'not on the map')]);

// The selected route's files. The timed ones GET the plan the route's saved settings give, which is the plan the
// Pacing Plan panel shows, so they work with any side tab open.
// Show route rid on the Routes and Planning tab, with `note` in the status bar once it is selected, and side tab
// `side` ('plan', 'find' or 'info') when given. Remembered too, so a tab that mounts only now opens them.
export function openRoute(ctx, rid, note = null, side = null) {
  if (note) {
    const off = ctx.bus.on('route-selected', (det) => {
      if (det?.id !== rid) return;
      off();
      ctx.status(note); // after the route's own line
    });
  }
  save('route:' + ctx.pid, rid);
  ctx.sideTab = side;
  ctx.showSide?.(side);
  ctx.refreshRoutes?.(rid);
  ctx.showTab('routes');
}

function exportItems(ctx, prefix = '') {
  const rid = ctx.route?.id;
  const get = (file) => () => planner.downloadFile(ctx, `/routes/${rid}/${file}`);
  return [
    { label: prefix + 'GPX', disabled: !rid, onClick: get('gpx') },
    { label: prefix + 'GPX with plan times', disabled: !rid, onClick: get('plan.gpx') },
    { label: prefix + 'Course (.fit) for the watch', disabled: !rid, onClick: get('course.fit') },
  ];
}

function exportButton(ctx) {
  const btn = h('button', { type: 'button', class: 'route-export', disabled: true, 'aria-haspopup': 'menu',
    title: 'Save the selected route: as stored, or timed by its pacing plan' }, 'Export ▾');
  btn.addEventListener('click', () => {
    const r = btn.getBoundingClientRect();
    popupMenu(r.left, r.bottom, exportItems(ctx));
  });
  ctx.bus.on('route-selected', (det) => (btn.disabled = !det));
  ctx.exportItems = (prefix) => exportItems(ctx, prefix); // the File menu's too, for a folded side column
  return btn;
}

export async function mount(el, ctx) {
  const listBox = h('div', { id: 'route-list', class: 'route-list' });
  const listButtons = h('div', { class: 'button-row' },
    h('button', { type: 'button', onclick: () => importRoute(ctx) }, 'Import…'),
    h('button', { type: 'button', onclick: () => rename() }, 'Rename…'),
    h('button', { type: 'button', onclick: () => remove() }, 'Delete'),
    exportButton(ctx));
  const listPane = h('div', { class: 'pane list-pane' }, listBox, listButtons);

  const mapEl = h('div', { id: 'route-map' });
  const metrics = h('div', { id: 'route-metrics', class: 'metrics-row' });
  const profileEl = h('div', { id: 'route-profile', class: 'profile-plot' });
  const profileStrip = h('div', { class: 'strip' });
  const surfKey = surfaceKey();
  profileStrip.append(h('div', { class: 'strip-head' }, h('span', {}, 'Elevation', fullscreenButton(profileStrip)), surfKey), profileEl);
  const strips = h('div', { id: 'route-strips', class: 'strips' });
  const splits = h('div', { id: 'route-splits', class: 'splits' });

  const infoEl = h('div', { id: 'route-info', class: 'route-info' });
  const planEl = h('div', { id: 'route-plan' });
  const findEl = h('div', { id: 'route-find' });

  // One box per plot; the Pacing Plan adds its strips' boxes.
  const showElev = h('input', { type: 'checkbox', id: 'show-elevation', checked: load('show-elevation', true) !== false });
  const showRow = h('div', { id: 'route-show', class: 'show-row' }, h('span', { class: 'show-label' }, 'Show'),
    h('div', { class: 'field-row' }, showElev, h('label', { for: 'show-elevation' }, 'Elevation')));
  const applyElev = () => (profileStrip.hidden = !showElev.checked);
  showElev.addEventListener('change', () => {
    save('show-elevation', showElev.checked);
    applyElev();
  });
  applyElev();

  // Desktop: the centre holds the map, the metrics, and Plots | Splits tabs that take what they need up to half
  // the height, so hiding plots gives the map the room; the compact route list sits above the Pacing Plan |
  // Vertmaxxer | Info tabs. Everything under the map, and the side column, each fold away on a handle. Phone: the
  // map is pinned at the top and everything else scrolls beneath it.
  let viewReady = false;
  const view = tabs([{ id: 'plots', label: 'Plots' }, { id: 'splits', label: 'Splits' }],
    { cls: 'view-tabs', onChange: (id) => viewReady && save('route-view', id) });
  view.select(load('route-view', 'plots'));
  viewReady = true;
  const open = { lower: load('pane-lower', true) !== false, side: load('pane-side', true) !== false };
  let dragged = false; // a drag on the bar under the map ends without the click that folds
  const handle = (pane, cls) => h('button', {
    type: 'button', class: 'pane-handle ' + cls, 'data-pane': pane,
    onclick: () => {
      if (dragged) return void (dragged = false);
      open[pane] = !open[pane];
      save('pane-' + pane, open[pane]);
      applyPanes();
    },
  });
  const lowerHandle = handle('lower', 'horizontal');
  const sideHandle = handle('side', 'vertical');
  // Dragging the bar under the map sets the map's height; the plots and splits take the rest.
  const MAP_MIN = 200, LOWER_MIN = 120; // the map's own min-height is 200 px
  let mapHeight = Number(load('map-height', 0)) || 0; // 0: as the layout gives it
  function applyMapHeight() {
    const sized = mapHeight > 0 && open.lower;
    centre.classList.toggle('sized', sized);
    if (sized) centre.style.setProperty('--map-h', `${mapHeight}px`);
  }
  lowerHandle.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0 || root.classList.contains('phone')) return;
    const y0 = ev.clientY, h0 = mapEl.getBoundingClientRect().height;
    let moved = false;
    lowerHandle.setPointerCapture(ev.pointerId);
    const move = (e) => {
      if (!moved && Math.abs(e.clientY - y0) < 4) return;
      if (!moved && !open.lower) {
        open.lower = true;
        save('pane-lower', true);
        applyPanes();
      }
      moved = true;
      const room = centre.getBoundingClientRect().height - lowerHandle.offsetHeight - LOWER_MIN;
      mapHeight = Math.round(Math.max(MAP_MIN, Math.min(room, h0 + e.clientY - y0)));
      applyMapHeight();
    };
    const up = () => {
      lowerHandle.removeEventListener('pointermove', move);
      lowerHandle.removeEventListener('pointerup', up);
      lowerHandle.removeEventListener('pointercancel', up);
      if (!moved) return;
      dragged = true;
      save('map-height', mapHeight);
    };
    lowerHandle.addEventListener('pointermove', move);
    lowerHandle.addEventListener('pointerup', up);
    lowerHandle.addEventListener('pointercancel', up);
  });
  function applyPanes() {
    root.classList.toggle('no-lower', !open.lower);
    root.classList.toggle('no-side', !open.side);
    applyMapHeight();
    lowerHandle.textContent = open.lower ? '▼' : '▲';
    lowerHandle.title = open.lower ? 'Drag to size the map; click to hide the plots and splits, leaving the map'
      : 'Show the plots and splits';
    sideHandle.textContent = open.side ? '▶' : '◀';
    sideHandle.title = open.side ? 'Hide the side panel' : 'Show the side panel';
  }
  const side = tabs([{ id: 'plan', label: 'Pacing Plan' }, { id: 'find', label: 'Vertmaxxer' }, { id: 'info', label: 'Info' }], { cls: 'side-tabs' });
  let phoneTabsReady = false;
  const phoneTabs = tabs([{ id: 'list', label: 'List' }, { id: 'plan', label: 'Pacing Plan' }, { id: 'find', label: 'Vertmaxxer' }, { id: 'splits', label: 'Splits' }],
    { cls: 'phone-tabs', onChange: () => phoneTabsReady && phoneTabs.el.scrollIntoView({ block: 'start' }) });
  phoneTabsReady = true;
  [view.panels.plots, ...Object.values(side.panels)].forEach(scrollHint);
  ctx.showSide = (id) => {
    if (!id) return;
    side.select(id);
    phoneTabs.select(id);
  };
  ctx.showSide(ctx.sideTab);
  const lower = h('div', { class: 'centre-lower' });
  const centre = h('div', { class: 'centre' });
  const sideCol = h('div', { class: 'side-col' });
  const root = h('div', { class: 'routes' }, centre, sideCol);
  el.append(root);
  applyPanes();

  function layout(phone) {
    if (phone) {
      phoneTabs.panels.list.append(listPane, infoEl);
      phoneTabs.panels.plan.append(planEl);
      phoneTabs.panels.find.append(findEl);
      phoneTabs.panels.splits.append(splits);
      clear(lower, metrics, showRow, profileStrip, strips, phoneTabs.el);
      clear(centre, mapEl, lower);
      clear(root, centre);
    } else {
      side.panels.plan.append(planEl);
      side.panels.find.append(findEl);
      side.panels.info.append(infoEl);
      clear(lower, showRow, profileStrip, strips);
      view.panels.plots.append(lower);
      view.panels.splits.append(splits);
      clear(centre, mapEl, lowerHandle, metrics, view.el);
      clear(sideCol, listPane, side.el);
      clear(root, centre, sideHandle, sideCol);
    }
    root.classList.toggle('phone', phone);
  }
  layout(ctx.phone);
  ctx.bus.on('layout', ({ phone }) => layout(phone));

  // ---- map and profile, linked both ways by track index ----
  // One saved view per profile, so switching profile reopens that profile's map, not the last one's.
  const map = new RouteMap(mapEl, { units: ctx.units, viewKey: 'mapview:' + ctx.pid });
  let track = null;
  let xs = null; // profile x values (display units when the server provides them)

  const idxOf = (xv) => {
    // binary search for the first point at or beyond xv
    let lo = 0, hi = xs.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (xs[mid] < xv) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  };

  const profile = chart(profileEl, {
    group: GROUP,
    zoom: true, // with onSelect: a drag selects; the Pacing Plan's Zoom to selection and double-click zoom
    series: [{ label: 'Elevation', color: VGA.navy, fill: VGA.silver }],
    onCursor: (x, i) => {
      map.setCursor(i == null ? null : track.lat[i], i == null ? null : track.lon[i]);
      ctx.bus.emit('route-cursor', { i });
    },
    onSelect: (x0, x1) => {
      if (x0 == null || !track) {
        range = null;
        map.setRange(null);
        return ctx.bus.emit('range-selected', null);
      }
      const i0 = idxOf(x0), i1 = idxOf(x1);
      range = { i0, i1, x0, x1 };
      map.setRange(i0, i1);
      ctx.bus.emit('range-selected', range);
    },
  });
  let range = null;
  // the map labels' band under the profile, keyed in its heading while there is one
  const setSurface = (surface) => {
    const r = ribbonOf(surface);
    profile.setRibbon(r);
    surfKey.hidden = !r.length;
  };

  // The Plan panel swaps in the planned track (its direction, smoothing and units) and an optional colouring, and
  // the map labels' surfaces in its direction.
  function showTrack(t, colouring = null, surface = null) {
    const flipped = !track || t.lat.length !== track.lat.length || t.lat[0] !== track.lat[0];
    track = t;
    xs = t.dist_disp || t.dist_m;
    profile.setFormat({ x: t.x_format, y: t.y_format });
    profile.setData([xs, t.ele_disp || t.ele_m]);
    setSurface(surface);
    map.setRoute(t, colouring ? { scalar: colouring.scalar, colours: colouring.stops } : {});
    if (flipped && range) {
      range = null;
      profile.clearSelect();
      ctx.bus.emit('range-selected', null);
    } else if (range) map.setRange(range.i0, range.i1);
  }

  function cursorTo(x) {
    profile.setCursor(x);
    const i = x == null || !xs ? null : idxOf(x);
    map.setCursor(i == null ? null : track.lat[i], i == null ? null : track.lon[i]);
  }
  map.onHover = (i) => {
    if (!track) return;
    profile.setCursor(i == null ? null : xs[i]);
    map.setCursor(i == null ? null : track.lat[i], i == null ? null : track.lon[i]);
    ctx.bus.emit('route-cursor', { i });
  };

  // ---- list ----
  let routes = [];
  let current = null; // RouteDetail
  let table = null;
  const remembered = () => load('route:' + ctx.pid);
  // After a reload (units, profile) the map reopens where it was; the first selection of the route it was showing
  // keeps that view instead of fitting.
  let keepViewFor = map.restored ? remembered() : null;

  // keys: give the list the keyboard as it is drawn (as it is when it had it already).
  async function refresh(selectId = undefined, reselect = true, keys = false) {
    const r = await ctx.api.get(ctx.p('/routes'));
    routes = r.routes;
    table = renderTable([
      { key: 'name', title: 'Name', tip: (rt) => rt.name },
      { key: 'distance_str', title: 'Dist', align: 'right', width: '64px' },
      { key: 'gain_str', title: 'Gain', align: 'right', width: '60px' },
      { key: 'source', title: 'Src', width: '40px', render: sourceLabel, tip: (rt) => rt.source },
    ], routes, {
      onSelect: (rt) => select(rt.id),
      onActivate: (rt) => rename(rt),
      onDelete: (rt) => remove(rt),
      empty: 'No routes yet. Use Import… to add a GPX or FIT file.',
    });
    const hadKeys = keys || listBox.contains(document.activeElement);
    clear(listBox, table.el);
    if (hadKeys) table.focus();
    ctx.bus.emit('route-list-changed', { routes });
    if (!reselect) return table.select(current?.id);
    const want = selectId !== undefined ? selectId : current?.id ?? remembered();
    if (want && routes.some((rt) => rt.id === want)) await select(want);
    else if (routes.length) await select(routes[0].id);
    else await select(null);
  }

  let selectSeq = 0;
  async function select(rid) {
    const my = ++selectSeq;
    range = null;
    if (rid !== current?.id) profile.resetZoom(); // a zoom belongs to one route
    const keepView = rid != null && rid === keepViewFor;
    keepViewFor = null;
    if (rid == null) {
      current = track = xs = null;
      ctx.route = null;
      map.setRoute(null);
      map.setWaypoints([]);
      profile.setData([[], []]);
      renderInfo();
      ctx.bus.emit('route-selected', null);
      return;
    }
    table?.select(rid);
    const det = await ctx.api.get(ctx.p('/routes/' + rid));
    if (my !== selectSeq) return; // superseded by a newer selection
    current = det;
    ctx.route = det;
    track = det.track;
    xs = track.dist_disp || track.dist_m;
    save('route:' + ctx.pid, rid);
    profile.clearSelect();
    profile.setFormat({ x: track.x_format, y: track.y_format });
    profile.setData([xs, track.ele_disp || track.ele_m]);
    setSurface(det.surface);
    map.setRoute(track);
    map.setWaypoints(det.waypoints);
    if (!keepView) map.fit();
    renderInfo();
    ctx.status(`${det.name}: ${det.distance_str}, ${det.gain_str} gain`);
    ctx.bus.emit('route-selected', det);
  }

  function renderInfo() {
    if (!current) return clear(infoEl, h('p', { class: 'muted' }, 'No route selected.'));
    const row = (k, v) => h('tr', {}, h('th', {}, k), h('td', {}, v));
    clear(infoEl,
      h('fieldset', {}, h('legend', {}, 'Route'),
        h('table', { class: 'kv' }, h('tbody', {},
          row('Name', current.name),
          row('Source', current.source),
          row('Created', current.created.replace('T', ' ').slice(0, 16)),
          row('Distance', current.distance_str),
          row('Gain', current.gain_str),
          ...(current.surface_str ? [h('tr', { title: SURFACE_TIP }, h('th', {}, 'Surface'), h('td', {}, current.surface_str))] : []),
          row('Waypoints', String(current.waypoints.length))))),
      current.info?.length ? h('fieldset', {}, h('legend', {}, 'Details'),
        h('table', { class: 'kv' }, h('tbody', {}, current.info.map((r) => row(r.label, r.value))))) : null,
      h('div', { class: 'button-row' },
        h('a', { class: 'button', href: ctx.api.url(ctx.p(`/routes/${current.id}/gpx`)), download: current.name + '.gpx' }, 'Download GPX'),
        h('button', { type: 'button', onclick: () => rename() }, 'Rename…')));
  }

  // rt: the list's row when a key acts on it; its detail (current) may still be loading.
  async function rename(rt = current) {
    if (!rt) return;
    const name = await promptBox('New name for this route:', { title: 'Rename route', value: rt.name });
    if (!name || name === rt.name) return;
    await ctx.api.patch(ctx.p('/routes/' + rt.id), { name });
    await refresh(rt.id);
  }

  async function remove(rt = current) {
    if (!rt) return;
    if (!(await confirmBox(`Delete the route "${rt.name}"? This cannot be undone.`, { title: 'Delete route', icon: 'warning', ok: 'Delete' }))) return;
    // Deselect it, so nothing asks for it again and replies still due for it (its detail, its plan) are dropped as
    // superseded; then let those requests finish, so none meets the route gone or half-deleted.
    await select(null);
    await ctx.api.settled(ctx.p('/routes/' + rt.id));
    try {
      await ctx.api.del(ctx.p('/routes/' + rt.id));
    } catch {
      return refresh(rt.id); // not deleted (the message box says why): select it again
    }
    const i = routes.findIndex((x) => x.id === rt.id);
    const next = routes[i + 1] || routes[i - 1];
    // the confirmation took the keyboard: the new list gets it, so the next key acts on the list
    await refresh(next ? next.id : null, true, true);
  }

  // ---- shared with the Plan and Vertmaxxer panels ----
  ctx.map = map;
  ctx.profile = profile;
  ctx.chartGroup = GROUP;
  ctx.route = null;
  ctx.slots = { metrics, strips, splits, show: showRow };
  ctx.showTrack = showTrack;
  ctx.cursorTo = cursorTo;
  ctx.selectRoute = (rid) => select(rid);
  ctx.refreshRoutes = (selectId) => refresh(selectId);
  ctx.bus.on('import-route', () => importRoute(ctx));
  // labels arrived: the selected route's band and its surface line, the plan (if any) redrawing its own
  ctx.bus.on('surfaces-changed', async () => {
    const rid = current?.id;
    if (!rid) return;
    const det = await ctx.api.get(ctx.p('/routes/' + rid), { quiet: true }).catch(() => null);
    if (!det || current?.id !== rid) return;
    Object.assign(current, { surface: det.surface, surface_str: det.surface_str });
    renderInfo();
    setSurface(det.surface);
    ctx.bus.emit('route-surfaces-changed', rid); // the plan redraws it in its own direction
  });
  // the list's gain follows the route smoothing; the Pacing Plan redraws the selected route itself
  ctx.bus.on('settings-changed', () => refresh(undefined, false));

  planner.mount(planEl, ctx);
  finder.mount(findEl, ctx);
  renderInfo();
  await refresh();
}

const SOURCE = { import: 'GPX', finder: 'Vmx', activity: 'Act' };
const sourceLabel = (rt) =>
  rt.source === 'import' && rt.format && rt.format !== 'gpx' ? rt.format.toUpperCase() : SOURCE[rt.source] || rt.source;

// A GPX file, a FIT course or activity, or a KML or KMZ file
async function importRoute(ctx) {
  const file = h('input', { type: 'file', accept: '.gpx,.fit,.kml,.kmz,application/gpx+xml', name: 'file' });
  const name = h('input', { type: 'text', name: 'name', placeholder: 'from the file', class: 'wide' });
  const err = h('div', { class: 'error-text' });
  const d = dialog({
    title: 'Import route',
    width: 380,
    body: [
      h('div', { class: 'field-row-stacked' }, h('label', {}, 'GPX, FIT or KML file'), file),
      h('div', { class: 'field-row-stacked' }, h('label', {}, 'Name (optional)'), name),
      err,
    ],
    buttons: [{ label: 'Import', value: true, default: true }, { label: 'Cancel', value: false }],
    onButton: async (v) => {
      if (!v) return true;
      if (!file.files[0]) {
        err.textContent = 'Choose a GPX or FIT file first.';
        return false;
      }
      err.textContent = 'Uploading…';
      try {
        const s = await ctx.api.upload(ctx.p('/routes'), { file: file.files[0], name: name.value.trim() || null }, { quiet: true });
        await ctx.refreshRoutes(s.id);
        ctx.status(`Imported ${s.name}`);
        return true;
      } catch (e) {
        err.textContent = e.message;
        return false;
      }
    },
  });
  await d.result;
}
