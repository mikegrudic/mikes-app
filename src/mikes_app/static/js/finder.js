// Vertmaxxer panel: max-gain route searches (vertmaxxer) drawn live on the shared map, and summit side trips for the
// selected route. The server validates the options and supplies every number shown.

import * as maplibregl from '../vendor/maplibre-gl/maplibre-gl.mjs';
import { h, clear, load, save, dialog, messageBox, schemaForm } from './ui.js';
import { chart, VGA } from './chart.js';
import { curvesDialog } from './curves.js';

const LIVE = new Set(['queued', 'running']);
const KINDS = new Set(['route_search', 'spurify']);
const BUDGETS = [['distance', 'Distance'], ['time_gap', 'Time at GAP'], ['time_tap', 'Time at TAP'], ['time_pace', 'Time at pace'], ['climb', 'Climb target']];
const PACE_KEY = { time_gap: 'gap', time_tap: 'tap', time_pace: 'pace' };
const TAP_TIP = "Terrain-adjusted pace: GAP on roads; trail slower by the model's δ, so that its heart rate matches flat road";
const SURFACES = [['trails', 'Trails'], ['roads', 'Trails + roads'], ['roads_only', 'Roads only']];
const ENDS = [['point', 'At a point'], ['trailhead', 'At the best trailhead'], ['none', 'Back at the start']];
const LATLON = /^\s*(-?\d+(?:\.\d*)?)\s*[,\s]\s*(-?\d+(?:\.\d*)?)\s*$/;

const DEFAULTS = {
  starts: [''], budget: 'distance', distance: '', time: '', gap: '', tap: '', pace: '', climb: '', fit: '',
  topology: 'lollipop', repeatMin: '', endMode: 'point', end: '', surface: 'trails', maxRoad: '', minimize: false, sicko: false,
  timeLimit: '', roadCurve: '', trailCurve: '', advanced: {}, more: false, spurMode: 'extra', spurAmount: '',
};

const fmtLL = (p) => `${p.lat.toFixed(5)}, ${p.lon.toFixed(5)}`;
const parseLL = (s) => {
  const m = LATLON.exec(s || '');
  if (!m) return null;
  const lat = Number(m[1]), lon = Number(m[2]);
  return Math.abs(lat) <= 90 && Math.abs(lon) <= 180 ? { lat, lon } : null;
};
const num = (x) => (x === '' || x == null ? null : Number(x));

export async function mount(el, ctx) {
  el.classList.add('finder');
  let schema;
  try {
    schema = await ctx.api.get(`/finder/schema?units=${ctx.units}`, { quiet: true });
  } catch (e) {
    const why = e.status === 503 ? e.message : `The route finder is unavailable: ${e.message}`;
    clear(el, h('p', { class: 'error-text' }, why));
    return;
  }
  const u = schema.units;
  const topo = Object.fromEntries(schema.topologies.map((t) => [t.id, t]));
  const key = 'finder:' + ctx.pid;
  const st = { ...DEFAULTS, ...load(key, {}) };
  if (!topo[st.topology]) st.topology = DEFAULTS.topology;
  if (!st.starts?.length) st.starts = [''];
  const keep = () => save(key, st);
  const uid = Math.random().toString(36).slice(2, 7);

  // An input bound to st[name] (or to st[name()] when name is a function).
  const field = (name, attrs = {}) => {
    const k = () => (typeof name === 'function' ? name() : name);
    const input = h('input', { type: 'text', value: st[k()] ?? '', ...attrs });
    input.addEventListener('input', () => { st[k()] = input.value; keep(); });
    input.refresh = () => (input.value = st[k()] ?? '');
    return input;
  };
  const numField = (name, attrs = {}) => field(name, { type: 'number', step: 'any', min: 0, ...attrs });
  const button = (label, onclick, attrs = {}) => h('button', { type: 'button', onclick, ...attrs }, label);

  // ---- start ----
  let current = 0; // the start row that Pick on map and My location fill
  const startRows = h('div', { class: 'finder-starts' });
  function renderStarts() {
    current = Math.min(current, st.starts.length - 1);
    clear(startRows, st.starts.map((v, i) => {
      const input = h('input', { type: 'text', name: 'start', value: v, placeholder: 'lat, lon', autocomplete: 'off', 'aria-label': `Start ${i + 1}` });
      input.addEventListener('focus', () => { current = i; markCurrent(); });
      input.addEventListener('input', () => { st.starts[i] = input.value; keep(); drawPins(); });
      return h('div', { class: 'field-row finder-start' },
        st.starts.length > 1 ? h('label', {}, `Start ${i + 1}`) : null, input,
        st.starts.length > 1 ? button('×', () => { st.starts.splice(i, 1); keep(); renderStarts(); }, { class: 'finder-x', title: 'Remove this start' }) : null);
    }));
    markCurrent();
    drawPins();
  }
  const markCurrent = () => [...startRows.children].forEach((r, i) => r.classList.toggle('current', i === current && st.starts.length > 1));
  const setStart = (i, pos) => {
    st.starts[i] = fmtLL(pos);
    keep();
    renderStarts();
  };
  async function locate() {
    try {
      setStart(current, await ctx.map.locate());
    } catch (e) {
      messageBox(e.message, { title: 'My location', icon: 'warning' });
    }
  }
  async function pickStart() {
    const i = current;
    const at = await ctx.map.pick('Click the map to set the start. Esc cancels.');
    if (at) setStart(i, at);
  }
  const startBox = h('fieldset', { class: 'finder-start-box' }, h('legend', {}, 'Start'),
    button('My location', locate, { class: 'finder-locate', title: 'Start where this device is' }),
    startRows,
    h('div', { class: 'button-row' },
      button('Pick on map', pickStart),
      button('My location', locate, { class: 'finder-locate-small', title: 'Start where this device is' }),
      button('Add start', () => { st.starts.push(''); current = st.starts.length - 1; keep(); renderStarts(); }, { title: 'Several starts: the search uses the best' })));

  // ---- budget ----
  const paceKey = () => PACE_KEY[st.budget] || 'pace';
  const budgetSel = h('select', { 'aria-label': 'Budget' }, BUDGETS.map(([id, label]) => h('option', { value: id }, label)));
  budgetSel.value = st.budget;
  const tapOpt = budgetSel.querySelector('option[value=time_tap]');
  const tapNote = h('p', { class: 'finder-desc finder-tap-note' });
  const paceInput = field(paceKey, { placeholder: 'M:SS', class: 'finder-clock', 'aria-label': 'Pace' });
  const paceUnit = h('span');
  const budgetRows = {
    distance: h('div', { class: 'field-row' }, numField('distance', { class: 'finder-num', 'aria-label': 'Distance' }), h('span', {}, u.dist)),
    time: h('div', { class: 'field-row' }, field('time', { placeholder: 'H:MM', class: 'finder-clock', 'aria-label': 'Time' }), h('span', {}, 'at'), paceInput, paceUnit),
    climb: h('div', { class: 'field-row' }, numField('climb', { class: 'finder-num', 'aria-label': 'Climb target' }), h('span', {}, u.climb)),
  };
  function showBudget() {
    const kind = st.budget.startsWith('time') ? 'time' : st.budget;
    for (const [k, row] of Object.entries(budgetRows)) row.hidden = k !== kind;
    paceInput.refresh();
    paceUnit.textContent = st.budget === 'time_gap' ? `${u.pace} GAP` : st.budget === 'time_tap' ? `${u.pace} TAP` : u.pace;
    tapNote.textContent = st.budget === 'time_tap' && model && !model.tap ? model.why : '';
  }
  budgetSel.addEventListener('change', () => { st.budget = budgetSel.value; keep(); showBudget(); });
  const budgetBox = h('fieldset', { class: 'finder-budget' }, h('legend', {}, 'Budget'),
    h('div', { class: 'field-row' }, budgetSel), Object.values(budgetRows), tapNote);

  // ---- shape and end ----
  const topoSel = h('select', { 'aria-label': 'Shape' }, schema.topologies.map((t) => h('option', { value: t.id }, t.id)));
  topoSel.value = st.topology;
  const topoDesc = h('p', { class: 'finder-desc' });
  const endSel = h('select', { 'aria-label': 'End' }, ENDS.map(([id, label]) => h('option', { value: id }, label)));
  endSel.value = st.endMode;
  const endInput = field('end', { placeholder: 'lat, lon', name: 'end', autocomplete: 'off' });
  endInput.addEventListener('input', () => drawPins());
  const endPoint = h('div', { class: 'field-row' }, endInput, button('Pick', async () => {
    const at = await ctx.map.pick('Click the map to set the end. Esc cancels.');
    if (at) setEnd(at);
  }));
  const endBox = h('div', { class: 'finder-end' }, h('div', { class: 'field-row' }, h('label', {}, 'End'), endSel), endPoint);
  const setEnd = (pos) => {
    st.end = fmtLL(pos);
    st.endMode = 'point';
    endSel.value = 'point';
    endInput.refresh();
    keep();
    showShape();
  };
  const takesEnd = () => topo[st.topology].takes_end;
  // Shown with the repeat shape only. An earlier version kept it among the advanced options.
  if (st.advanced.repeat_min != null && !st.repeatMin) st.repeatMin = String(st.advanced.repeat_min);
  delete st.advanced.repeat_min;
  const repeatRow = h('div', { class: 'field-row finder-repeat', title: schema.schema.properties.repeat_min.description },
    h('label', {}, 'Shortest stretch'),
    numField('repeatMin', { class: 'finder-num', placeholder: String(schema.repeat_min), 'aria-label': 'Shortest stretch to lap' }),
    h('span', {}, u.dist));
  function showShape() {
    const t = topo[st.topology];
    topoDesc.textContent = t.description;
    repeatRow.hidden = st.topology !== 'repeat';
    endBox.hidden = !t.takes_end;
    endSel.querySelector('option[value=none]').hidden = st.topology !== 'any';
    if (st.topology !== 'any' && st.endMode === 'none') endSel.value = st.endMode = 'point';
    endPoint.hidden = st.endMode !== 'point';
    timeLimit.placeholder = String(t.time_limit_s);
    drawPins();
  }
  topoSel.addEventListener('change', () => { st.topology = topoSel.value; keep(); showShape(); });
  endSel.addEventListener('change', () => { st.endMode = endSel.value; keep(); showShape(); });
  const shapeBox = h('fieldset', {}, h('legend', {}, 'Shape'), h('div', { class: 'field-row' }, topoSel), topoDesc, repeatRow, endBox);

  // ---- surface ----
  const maxRoad = numField('maxRoad', { max: 1, step: 0.05, class: 'finder-num', placeholder: String(schema.max_road_fraction), 'aria-label': 'Max road fraction' });
  const surfaceBox = h('fieldset', {}, h('legend', {}, 'Surface'),
    SURFACES.map(([id, label]) => h('div', { class: 'field-row' },
      h('input', { type: 'radio', name: 'surface-' + uid, id: `sf-${id}-${uid}`, value: id, checked: st.surface === id,
        onchange: () => { st.surface = id; keep(); maxRoad.disabled = id !== 'trails'; } }),
      h('label', { for: `sf-${id}-${uid}` }, label))),
    h('div', { class: 'field-row' }, h('label', {}, 'Max road fraction'), maxRoad));
  maxRoad.disabled = st.surface !== 'trails';

  // ---- options ----
  const check = (name, label, title, onchange) => {
    const id = `fo-${name}-${uid}`;
    return h('div', { class: 'field-row', title },
      h('input', { type: 'checkbox', id, checked: !!st[name], onchange: (ev) => { st[name] = ev.target.checked; keep(); onchange?.(ev.target.checked); } }),
      h('label', { for: id }, label));
  };
  const timeLimit = numField('timeLimit', { class: 'finder-num', 'aria-label': 'Time limit' });
  // The search's model, a run fit (by default the current one, ★): its own curves are the default grade
  // adjustments, and its TAP gives the time-at-TAP budget.
  const modelSel = h('select', { 'aria-label': 'Model' });
  const modelDetail = h('p', { class: 'finder-model-detail' }); // the chosen fit in full: names can repeat
  let fitRows = [];
  const showModelDetail = () => {
    const f = fitRows.find((x) => (modelSel.value ? x.id === modelSel.value : x.current));
    modelDetail.textContent = f ? `${f.name}: ${f.detail}` : '';
  };
  modelSel.addEventListener('change', () => { st.fit = modelSel.value; keep(); showModelDetail(); loadModel(); });
  const roadCurve = h('select', { 'aria-label': 'Road grade adjustment' });
  const trailCurve = h('select', { 'aria-label': 'Trail grade adjustment' });
  const advBtn = button('Advanced…', advancedDialog);
  const optionsBox = h('fieldset', {}, h('legend', {}, 'Options'),
    check('minimize', 'Minimize (flattest route)', schema.schema.properties.minimize.description),
    check('sicko', 'Sicko: every bump counts', schema.schema.properties.sicko.description, (on) => {
      if (on && st.topology !== 'any') {
        topoSel.value = st.topology = 'any';
        keep();
        showShape();
      }
    }),
    h('div', { class: 'field-row' }, h('label', {}, 'Time limit'), timeLimit, h('span', {}, 's')),
    h('div', { class: 'field-row' }, h('label', {}, 'Model'), modelSel),
    modelDetail,
    h('div', { class: 'field-row' }, h('label', {}, 'Road grade adjustment'), roadCurve),
    h('div', { class: 'field-row' }, h('label', {}, 'Trail grade adjustment'), trailCurve),
    h('div', { class: 'button-row' }, advBtn,
      h('button', { type: 'button', title: 'Every grade adjustment: import, delete, clean up, and set the current road and trail ones',
        onclick: () => curvesDialog(ctx) }, 'Grade adjustments…')));

  let model = null; // GET /finder/model: the model's name, its own curves' names, and whether it gives a TAP
  let curveList = [], currentCurves = null;
  async function loadCurves() {
    try {
      const r = await ctx.api.get(ctx.p('/curves'), { quiet: true });
      curveList = r.curves;
      currentCurves = r.current;
    } catch {
      /* no curve library: the server uses the model's or the profile's current curves */
    }
    showCurves();
  }
  // The first option is the default: the model's own curves, or without a run fit the profile's current ones.
  function showCurves() {
    for (const [sel, surface, k] of [[roadCurve, 'road', 'roadCurve'], [trailCurve, 'trail', 'trailCurve']]) {
      const own = model?.curves?.[surface] || model?.curves?.road;
      const curName = curveList.find((c) => c.id === currentCurves?.[surface])?.name;
      const first = own ? "The model's" : curName ? `Current (${curName})` : 'Current';
      clear(sel, h('option', { value: '', title: own || null }, first), curveList.map((c) => h('option', { value: c.id }, c.name)));
      sel.value = curveList.some((c) => c.id === st[k]) ? st[k] : '';
      sel.onchange = () => { st[k] = sel.value; keep(); };
    }
  }

  async function loadFits() {
    let fits = [];
    try {
      fits = (await ctx.api.get(ctx.p('/predict/fits?sport=run'), { quiet: true })).fits;
    } catch {
      /* the search then takes the current run fit, if any */
    }
    const cur = fits.find((f) => f.current);
    clear(modelSel, fits.length
      ? [h('option', { value: '', title: cur?.detail || '' }, cur ? `Current: ${cur.name} ★ · ${cur.detail}` : 'Current: none'),
        ...fits.map((f) => h('option', { value: f.id, title: f.detail }, `${f.name} · ${f.detail}`))]
      : h('option', { value: '' }, 'No run fit'));
    modelSel.disabled = !fits.length;
    if (st.fit && !fits.some((f) => f.id === st.fit)) { st.fit = ''; keep(); } // a deleted fit: the current one
    modelSel.value = st.fit;
    fitRows = fits;
    showModelDetail();
    await loadModel();
  }

  async function loadModel() {
    try {
      model = await ctx.api.get(ctx.p(`/finder/model${st.fit ? `?fit=${encodeURIComponent(st.fit)}` : ''}`), { quiet: true });
    } catch {
      model = null;
    }
    tapOpt.disabled = !!model && !model.tap;
    tapOpt.title = model && !model.tap ? model.why : TAP_TIP;
    showCurves();
    showBudget();
  }

  // The smoothing field is the profile's search setting (also under Settings…), so it is never a search option here.
  delete st.advanced.smooth;
  const advancedSet = () => Object.entries(st.advanced).filter(([k, v]) => schema.advanced.includes(k) && v !== schema.defaults[k]).length;
  const advLabel = () => (advBtn.textContent = advancedSet() ? `Advanced… (${advancedSet()} set)` : 'Advanced…');
  function advancedDialog() {
    const props = Object.fromEntries(schema.advanced.map((k) => [k, schema.schema.properties[k]]));
    const smoothing = ctx.settings?.search_smooth_m ?? null;
    const form = schemaForm({ properties: props, $defs: schema.schema.$defs }, { ...st.advanced, smooth: smoothing });
    const setSmoothing = async (m) => {
      if (m == null || m === smoothing) return;
      const r = await ctx.api.put(ctx.p('/settings'), { search_smooth_m: m });
      ctx.settings = r.settings;
      ctx.bus.emit('settings-changed', ctx.settings);
    };
    dialog({
      title: 'Advanced search options',
      width: 470,
      body: form.el,
      buttons: [{ label: 'OK', value: 'ok', default: true }, { label: 'Defaults', value: 'reset' }, { label: 'Cancel', value: false }],
      onButton: async (v) => {
        try {
          if (v === 'ok') {
            const { smooth, ...rest } = form.values();
            await setSmoothing(smooth);
            st.advanced = rest;
          }
          if (v === 'reset') {
            await setSmoothing(schema.search_smooth_default);
            st.advanced = {};
          }
        } catch {
          return false; // the message box has the reason
        }
        keep();
        advLabel();
        return true;
      },
    });
  }

  // ---- search and progress ----
  const searchBtn = button('Search', () => search(), { class: 'default finder-search' });
  const stopBtn = button('Stop', () => stop(), { class: 'finder-stop', hidden: true });
  const goRow = h('div', { class: 'button-row finder-go' }, searchBtn, stopBtn);
  const gainEl = h('td'), boundEl = h('td'), elapsedEl = h('td'), scoreEl = h('td');
  // The bound is on the score, what the search maximises: the gain less the turnaround costs. Shown where they differ.
  const SCORE_TIP = 'What the search maximises, and what its bound is on: the gain less the turnaround costs';
  const scoreRow = h('tr', { hidden: true, title: SCORE_TIP }, h('th', {}, 'Score'), scoreEl);
  const statusEl = h('p', { class: 'finder-status' });
  const chartEl = h('div', { class: 'finder-chart' });
  const progBox = h('fieldset', { class: 'finder-progress', hidden: true }, h('legend', {}, 'Search'),
    h('table', { class: 'kv' }, h('tbody', {},
      h('tr', {}, h('th', {}, 'Gain'), gainEl), scoreRow, h('tr', {}, h('th', {}, 'Bound'), boundEl), h('tr', {}, h('th', {}, 'Elapsed'), elapsedEl))),
    chartEl, statusEl);
  let job = null, gotRoute = false, stopping = false, clock = null;
  let nets = {}, latestNet = 0, pendingRoute = null, trace = [[], [], [], []];
  // The y range fits the gains and the bound after its first value: the search's first bound is a loose one, often
  // ten times the gain, and its line may run off the top. Not from zero.
  const yRange = () => {
    const bounds = trace[2].filter((v) => v != null);
    const vals = [...trace[1], ...trace[3], ...(bounds.length > 1 ? bounds.slice(1) : bounds)].filter(Number.isFinite);
    if (!vals.length) return [0, 1];
    const lo = Math.min(...vals), hi = Math.max(...vals);
    const pad = Math.max(0.08 * (hi - lo), 0.01 * hi, 1);
    return [lo - pad, hi + pad];
  };
  const plot = chart(chartEl, {
    height: 110,
    series: [{ label: 'Gain', color: VGA.navy, step: 'after', width: 2 }, { label: 'Bound', color: VGA.maroon, step: 'after', dash: [4, 3] },
      { label: 'Score', color: VGA.teal, step: 'after' }],
    x: { label: 'seconds', format: schema.chart?.x_format },
    y: { label: u.climb, format: schema.chart?.y_format, range: () => yRange() },
  });

  function body() {
    const b = { ...st.advanced, start: st.starts.filter((s) => s.trim()) };
    if (st.budget === 'distance') b.distance = num(st.distance);
    else if (st.budget === 'climb') b.gain_target = num(st.climb);
    else {
      b.time = st.time.trim() || null;
      b[paceKey()] = st[paceKey()].trim() || null;
    }
    b.topology = st.topology;
    if (st.topology === 'repeat') b.repeat_min = num(st.repeatMin);
    if (takesEnd() && st.endMode === 'point') b.end = st.end.trim() ? [st.end] : null;
    if (takesEnd() && st.endMode === 'trailhead') b.end_trailheads = true;
    b.roads = st.surface === 'roads';
    b.roads_only = st.surface === 'roads_only';
    if (st.surface === 'trails') b.max_road_fraction = num(st.maxRoad);
    b.minimize = st.minimize;
    b.sicko = st.sicko;
    b.time_limit_s = num(st.timeLimit);
    b.fit = st.fit || null;
    b.road_curve = st.roadCurve || null;
    b.trail_curve = st.trailCurve || null;
    return b;
  }

  async function search() {
    if (job) return;
    let j;
    try {
      j = await ctx.api.post(ctx.p('/finder/search'), body());
    } catch {
      return; // the message box has the server's reason
    }
    begin(j);
  }

  function setRunning(on) {
    searchBtn.disabled = on;
    stopBtn.hidden = !on;
    spurBtn.disabled = on || !ctx.route;
    el.classList.toggle('running', on);
  }

  function begin(j) {
    job = j;
    gotRoute = stopping = false;
    nets = {};
    latestNet = 0;
    pendingRoute = null;
    trace = [[], [], [], []];
    plot.setData(trace);
    gainEl.textContent = boundEl.textContent = scoreEl.textContent = '—';
    scoreRow.hidden = true;
    statusEl.textContent = j.kind === 'spurify' ? 'Adding side trips…' : 'Starting…';
    statusEl.classList.remove('error-text');
    stopBtn.textContent = 'Stop';
    progBox.hidden = false;
    chartEl.hidden = j.kind === 'spurify';
    setRunning(true);
    const t0 = Date.parse(j.started || j.created);
    const tick = () => {
      const s = Number.isFinite(t0) ? Math.max(0, Math.floor((Date.now() - t0) / 1000)) : 0;
      elapsedEl.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
    };
    clearInterval(clock);
    clock = setInterval(tick, 1000);
    tick();
    ctx.bus.emit('job-started', j);
    ctx.jobs.refresh(); // the status bar shows it now and reports its end, failures included
    ctx.jobs.follow(j.id, { onEvent: (ev) => onEvent(j.id, ev), onDone });
  }

  function onEvent(jid, ev) {
    if (job?.id !== jid) return;
    if (ev.type === 'progress' && ev.message && !stopping) statusEl.textContent = ev.message;
    else if (ev.type === 'network') loadNetwork(jid, ev.n);
    else if (ev.type === 'route') {
      gotRoute = true;
      gainEl.textContent = ev.gain_str;
      boundEl.textContent = ev.bound_str;
      if (ev.status) statusEl.textContent = ev.status;
      // the score only where it differs from the gain (a shape with turnarounds); else no line
      for (const [t, g, b, sc] of ev.trace) {
        trace[0].push(t);
        trace[1].push(g);
        trace[2].push(b);
        trace[3].push(sc != null && Math.abs(sc - g) > 0.05 ? sc : null);
      }
      const scored = ev.score_m != null && Math.abs(ev.score_m - ev.gain_m) > 0.05;
      scoreRow.hidden = !scored;
      scoreEl.textContent = scored ? ev.score_str : '';
      plot.setData(trace);
      drawRoute(ev);
    }
  }

  function drawRoute(ev) {
    const net = nets[ev.network];
    if (!net) {
      pendingRoute = ev;
      return;
    }
    ctx.map.setLiveRoute(ev.edges.map((i) => net.edges[i]));
  }

  async function loadNetwork(jid, n) {
    latestNet = Math.max(latestNet, n);
    let net;
    try {
      net = await ctx.api.get(ctx.p(`/finder/jobs/${jid}/network/${n}`), { quiet: true });
    } catch {
      return;
    }
    if (job?.id !== jid || n !== latestNet) return;
    const first = !Object.keys(nets).length;
    nets[n] = net;
    ctx.map.setNetwork(net.edges);
    if (first) ctx.map.fit({ lat: net.bbox.lat, lon: net.bbox.lon });
    if (pendingRoute?.network === n) drawRoute(pendingRoute);
  }

  async function stop() {
    if (!job) return;
    const jid = job.id;
    if (stopping || !(gotRoute || job.kind === 'spurify')) {
      await ctx.jobs.kill(jid); // nothing to keep yet, or a second press
      return;
    }
    stopping = true;
    stopBtn.textContent = 'Kill';
    stopBtn.title = 'Stop requested; Kill ends the search now without a route';
    statusEl.textContent = 'Stopping; the best route so far will be kept…';
    await ctx.jobs.stop(jid);
  }

  async function onDone(j) {
    if (job?.id !== j.id) return;
    clearInterval(clock);
    job = null;
    setRunning(false);
    ctx.map.setLiveRoute(null);
    ctx.map.setNetwork(null);
    if (j.status === 'done' || j.status === 'stopped') {
      let r = null;
      try {
        r = await ctx.api.get(ctx.p(`/jobs/${j.id}/result`), { quiet: true });
      } catch {
        /* no result */
      }
      if (r?.route_id) {
        statusEl.textContent = `${r.stopped ? 'Stopped early; kept' : 'Added'} “${r.name}”.`;
        await ctx.refreshRoutes(r.route_id);
      } else {
        statusEl.textContent = r?.message || 'Stopped.';
      }
    } else if (j.status === 'failed') {
      // the status bar's job watcher shows the message in a box too
      statusEl.textContent = j.error || 'The search failed.';
      statusEl.classList.add('error-text');
    } else {
      statusEl.textContent = 'Search cancelled.';
    }
  }

  // ---- summit side trips on the selected route ----
  const spurName = h('p', { class: 'finder-desc' });
  const spurBtn = button('Add summit side trips…', () => spurifyDialog(), { title: 'Keep this route and add out-and-back trips to named summits' });
  const spurBox = h('fieldset', { class: 'finder-spur' }, h('legend', {}, 'Selected route'), spurName, spurBtn);
  const showRoute = (r) => {
    spurName.textContent = r ? `${r.name}: ${r.distance_str}, ${r.gain_str}` : 'No route selected.';
    spurBtn.disabled = !r || !!job;
  };
  ctx.bus.on('route-selected', showRoute);
  ctx.bus.on('curves-changed', () => loadCurves());
  ctx.bus.on('fits-changed', () => loadFits());
  ctx.bus.on('job-finished', (j) => /fit/.test(j.kind) && loadFits());

  function spurifyDialog() {
    const r = ctx.route;
    if (!r || job) return;
    const err = h('div', { class: 'error-text' });
    const amount = h('input', { type: 'number', step: 'any', min: 0, value: st.spurAmount, class: 'finder-num', 'aria-label': 'Distance' });
    const limit = h('input', { type: 'number', step: 'any', min: 1, value: 60, class: 'finder-num', 'aria-label': 'Time limit' });
    const radio = (id, label) => h('div', { class: 'field-row' },
      h('input', { type: 'radio', name: 'spur-' + uid, id: `sp-${id}-${uid}`, value: id, checked: st.spurMode === id, onchange: () => (st.spurMode = id) }),
      h('label', { for: `sp-${id}-${uid}` }, label));
    dialog({
      title: 'Add summit side trips',
      width: 360,
      body: [
        h('p', {}, `Keeps “${r.name}” (${r.distance_str}) and adds out-and-back trips that turn around at named summits.`),
        radio('extra', 'Extra distance'), radio('budget', 'Total distance'),
        h('div', { class: 'field-row' }, amount, h('span', {}, u.dist)),
        h('div', { class: 'field-row' }, h('label', {}, 'Time limit'), limit, h('span', {}, 's')),
        err,
      ],
      buttons: [{ label: 'Search', value: true, default: true }, { label: 'Cancel', value: false }],
      onButton: async (v) => {
        if (!v) return true;
        st.spurAmount = amount.value;
        keep();
        try {
          const j = await ctx.api.post(ctx.p(`/routes/${r.id}/spurify`), { [st.spurMode]: num(amount.value), time_limit_s: num(limit.value) ?? 60 }, { quiet: true });
          begin(j);
          return true;
        } catch (e) {
          err.textContent = e.message;
          return false;
        }
      },
    });
  }

  // ---- start and end pins, shown while this panel is ----
  const pins = [];
  let visible = true;
  function drawPins() {
    for (const m of pins) m.remove();
    pins.length = 0;
    const map = ctx.map?.map;
    if (!map || !visible) return;
    const add = (text, label, cls, onMove) => {
      const p = parseLL(text);
      if (!p) return;
      const mk = new maplibregl.Marker({ element: h('div', { class: `map-pin ${cls} finder-pin`, title: label }, label), draggable: true, anchor: 'bottom' })
        .setLngLat([p.lon, p.lat]).addTo(map);
      mk.on('dragend', () => {
        const ll = mk.getLngLat();
        onMove({ lat: ll.lat, lon: ll.lng });
      });
      pins.push(mk);
    };
    st.starts.forEach((s, i) => add(s, st.starts.length > 1 ? `S${i + 1}` : 'S', 'start', (p) => setStart(i, p)));
    if (takesEnd() && st.endMode === 'point') add(st.end, 'E', 'end', setEnd);
  }
  new IntersectionObserver((entries) => {
    const v = entries.some((e) => e.isIntersecting);
    if (v !== visible) {
      visible = v;
      drawPins();
    }
  }).observe(el);
  ctx.map?.addContextItems((at) => [
    { label: 'Start a search here', onClick: () => setStart(current, at) },
    { label: 'End the search here', onClick: () => setEnd(at), disabled: !takesEnd() },
  ]);

  // ---- layout: on a phone, location, budget and Search first; the rest behind "More options" ----
  const more = h('div', { class: 'finder-more' }, shapeBox, surfaceBox, optionsBox);
  const moreBtn = button('', () => {
    st.more = !st.more;
    keep();
    showMore();
  }, { class: 'finder-more-toggle' });
  const showMore = () => {
    el.classList.toggle('more-open', st.more);
    moreBtn.textContent = st.more ? 'Fewer options ▴' : 'More options ▾';
  };
  clear(el, startBox, budgetBox, goRow, progBox, moreBtn, more, spurBox);

  renderStarts();
  showBudget();
  showShape();
  showMore();
  advLabel();
  showRoute(ctx.route);
  await Promise.all([loadCurves(), loadFits()]);

  // A search still running (after a reload, or from another device) is picked up where it is.
  try {
    const r = await ctx.api.get(ctx.p('/jobs?active=1'), { quiet: true });
    const j = r.jobs.find((x) => KINDS.has(x.kind) && LIVE.has(x.status));
    if (j && !job) begin(j);
  } catch {
    /* the status bar reports an unreachable server */
  }
}
