// Routes workspace: route list, map, linked elevation profile, and the Pacing Plan | Vertmaxxer | Info tabs.

import { h, clear, renderTable, tabs, dialog, confirmBox, promptBox, load, save } from './ui.js';
import { RouteMap } from './map.js';
import { chart, VGA } from './chart.js';
import * as planner from './planner.js';
import * as finder from './finder.js';

const GROUP = 'route'; // cursor-sync group for the profile and any strips under it

export async function mount(el, ctx) {
  const listBox = h('div', { id: 'route-list', class: 'route-list' });
  const listButtons = h('div', { class: 'button-row' },
    h('button', { type: 'button', onclick: () => importGpx(ctx) }, 'Import…'),
    h('button', { type: 'button', onclick: () => rename() }, 'Rename…'),
    h('button', { type: 'button', onclick: () => remove() }, 'Delete'));
  const listPane = h('div', { class: 'pane list-pane' }, listBox, listButtons);

  const mapEl = h('div', { id: 'route-map' });
  const metrics = h('div', { id: 'route-metrics', class: 'metrics-row' });
  const profileEl = h('div', { id: 'route-profile', class: 'profile-plot' });
  const profileStrip = h('div', { class: 'strip' }, h('div', { class: 'strip-head' }, h('span', {}, 'Elevation')), profileEl);
  const strips = h('div', { id: 'route-strips', class: 'strips' });
  const splits = h('div', { id: 'route-splits', class: 'splits' });

  const infoEl = h('div', { id: 'route-info', class: 'route-info' });
  const planEl = h('div', { id: 'route-plan' });
  const findEl = h('div', { id: 'route-find' });

  // Desktop: the centre holds the map, then the profile at a fixed height, then a region of its own that scrolls
  // (strips, splits), so switching on more output never shrinks the map; the compact route list sits above the
  // Pacing Plan | Vertmaxxer | Info tabs. Phone: the map is pinned at the top and everything else scrolls beneath it.
  const side = tabs([{ id: 'plan', label: 'Pacing Plan' }, { id: 'find', label: 'Vertmaxxer' }, { id: 'info', label: 'Info' }], { cls: 'side-tabs' });
  let phoneTabsReady = false;
  const phoneTabs = tabs([{ id: 'list', label: 'List' }, { id: 'plan', label: 'Pacing Plan' }, { id: 'find', label: 'Vertmaxxer' }, { id: 'splits', label: 'Splits' }],
    { cls: 'phone-tabs', onChange: () => phoneTabsReady && phoneTabs.el.scrollIntoView({ block: 'start' }) });
  phoneTabsReady = true;
  const lower = h('div', { class: 'centre-lower' });
  const centre = h('div', { class: 'centre' });
  const sideCol = h('div', { class: 'side-col' });
  const root = h('div', { class: 'routes' }, centre, sideCol);
  el.append(root);

  function layout(phone) {
    if (phone) {
      phoneTabs.panels.list.append(listPane, infoEl);
      phoneTabs.panels.plan.append(planEl);
      phoneTabs.panels.find.append(findEl);
      phoneTabs.panels.splits.append(splits);
      clear(lower, metrics, profileStrip, strips, phoneTabs.el);
      clear(centre, mapEl, lower);
      clear(root, centre);
    } else {
      side.panels.plan.append(planEl);
      side.panels.find.append(findEl);
      side.panels.info.append(infoEl);
      clear(lower, strips, splits);
      clear(centre, mapEl, metrics, profileStrip, lower);
      clear(sideCol, listPane, side.el);
      clear(root, centre, sideCol);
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

  // The Plan panel swaps in the planned track (its direction, smoothing and units) and an optional colouring.
  function showTrack(t, colouring = null) {
    const flipped = !track || t.lat.length !== track.lat.length || t.lat[0] !== track.lat[0];
    track = t;
    xs = t.dist_disp || t.dist_m;
    profile.setFormat({ x: t.x_format, y: t.y_format });
    profile.setData([xs, t.ele_disp || t.ele_m]);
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

  async function refresh(selectId = undefined, reselect = true) {
    const r = await ctx.api.get(ctx.p('/routes'));
    routes = r.routes;
    table = renderTable([
      { key: 'name', title: 'Name', tip: (rt) => rt.name },
      { key: 'distance_str', title: 'Dist', align: 'right', width: '64px' },
      { key: 'gain_str', title: 'Gain', align: 'right', width: '60px' },
      { key: 'source', title: 'Src', width: '40px', render: (rt) => SOURCE[rt.source] || rt.source, tip: (rt) => rt.source },
    ], routes, {
      onSelect: (rt) => select(rt.id),
      onActivate: () => rename(),
      onDelete: () => remove(),
      empty: 'No routes yet. Use Import… to add a GPX file.',
    });
    const hadKeys = listBox.contains(document.activeElement);
    clear(listBox, table.el);
    if (hadKeys) table.focus();
    ctx.bus.emit('route-list-changed', { routes });
    if (!reselect) return table.select(current?.id);
    const want = selectId !== undefined ? selectId : current?.id ?? remembered();
    if (want && routes.some((rt) => rt.id === want)) await select(want);
    else if (routes.length) await select(routes[0].id);
    else await select(null);
  }

  async function select(rid) {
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
    current = det;
    ctx.route = det;
    track = det.track;
    xs = track.dist_disp || track.dist_m;
    save('route:' + ctx.pid, rid);
    profile.clearSelect();
    profile.setFormat({ x: track.x_format, y: track.y_format });
    profile.setData([xs, track.ele_disp || track.ele_m]);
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
          row('Waypoints', String(current.waypoints.length))))),
      current.info?.length ? h('fieldset', {}, h('legend', {}, 'Details'),
        h('table', { class: 'kv' }, h('tbody', {}, current.info.map((r) => row(r.label, r.value))))) : null,
      h('div', { class: 'button-row' },
        h('a', { class: 'button', href: ctx.api.url(ctx.p(`/routes/${current.id}/gpx`)), download: current.name + '.gpx' }, 'Download GPX'),
        h('button', { type: 'button', onclick: () => rename() }, 'Rename…')));
  }

  async function rename() {
    if (!current) return;
    const name = await promptBox('New name for this route:', { title: 'Rename route', value: current.name });
    if (!name || name === current.name) return;
    await ctx.api.patch(ctx.p('/routes/' + current.id), { name });
    await refresh(current.id);
  }

  async function remove() {
    if (!current) return;
    if (!(await confirmBox(`Delete the route "${current.name}"? This cannot be undone.`, { title: 'Delete route', icon: 'warning', ok: 'Delete' }))) return;
    const id = current.id;
    await ctx.api.del(ctx.p('/routes/' + id));
    const i = routes.findIndex((rt) => rt.id === id);
    const next = routes[i + 1] || routes[i - 1];
    current = null;
    await refresh(next ? next.id : null);
    table.focus(); // the confirmation took the keyboard; give it back so the next key acts on the list
  }

  // ---- shared with the Plan and Vertmaxxer panels ----
  ctx.map = map;
  ctx.profile = profile;
  ctx.chartGroup = GROUP;
  ctx.route = null;
  ctx.slots = { metrics, strips, splits };
  ctx.showTrack = showTrack;
  ctx.cursorTo = cursorTo;
  ctx.selectRoute = (rid) => select(rid);
  ctx.refreshRoutes = (selectId) => refresh(selectId);
  ctx.bus.on('import-gpx', () => importGpx(ctx));
  // the list's gain follows the route smoothing; the Pacing Plan redraws the selected route itself
  ctx.bus.on('settings-changed', () => refresh(undefined, false));

  planner.mount(planEl, ctx);
  finder.mount(findEl, ctx);
  renderInfo();
  await refresh();
}

const SOURCE = { import: 'GPX', finder: 'Vmx', activity: 'Act' };

async function importGpx(ctx) {
  const file = h('input', { type: 'file', accept: '.gpx,application/gpx+xml', name: 'file' });
  const name = h('input', { type: 'text', name: 'name', placeholder: 'from the file', class: 'wide' });
  const err = h('div', { class: 'error-text' });
  const d = dialog({
    title: 'Import GPX',
    width: 380,
    body: [
      h('div', { class: 'field-row-stacked' }, h('label', {}, 'GPX file'), file),
      h('div', { class: 'field-row-stacked' }, h('label', {}, 'Name (optional)'), name),
      err,
    ],
    buttons: [{ label: 'Import', value: true, default: true }, { label: 'Cancel', value: false }],
    onButton: async (v) => {
      if (!v) return true;
      if (!file.files[0]) {
        err.textContent = 'Choose a GPX file first.';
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
