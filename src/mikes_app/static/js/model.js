// Model tab: the fit form, the result picker and the activity library in a narrow left column; the results of a
// stored fit fill the rest.
// Every number and string shown comes from the server; this module only lays out and draws.

import { h, clear, load, save, saveBlob, tabs, dialog, messageBox, confirmBox, promptBox, popupMenu, renderTable, gapTap } from './ui.js';
import { chart, VGA, fmtValue } from './chart.js';
import { garminSync } from './garmin.js';
import { follow as followPlaces, question as placesQuestion } from './places.js';
import { follow as followSurfaces, question as surfacesQuestion } from './surfaces.js';
import { refitQuestion, mergeRefits } from './refit.js';
import { openRoute } from './routes.js';
import { equationsPanel } from './equations.js';
import { shareImage } from './share.js';
import { ApiError } from './api.js';

const SPORTS = [['run', 'Runs'], ['ride', 'Rides']];
const WINDOWS = [['boxcar', 'Boxcar'], ['exp', 'Exponential'], ['single', 'Every session']];
const CAD_FORMS = [['linear', 'linear'], ['quad', 'quadratic'], ['cubic', 'cubic'], ['none', 'none']];
const DEFAULT_DAYS = { run: 90, ride: 120 };
const SEND_TIP = "Add this activity's GPS track, with its recorded times, to the route list on Routes and Planning, to plan, export or compare against";
const SHARE_TIP = 'Save an image of this run to post: its numbers, and heart rate (measured and modeled under this fit), elevation, and pace and GAP against distance';
const SURFACE_COLOURS = { road: VGA.gray, trail: VGA.green, dirt: '#996633' };
const SURFACE_TIP = 'The band along the bottom: where OpenStreetMap puts this trail run, as the fit models it. Dirt counts as '
  + 'trail. The band is thin where the map shows no way or has no data yet, in the colour the fit counts that stretch as. '
  + 'A short gap between two stretches of one surface counts as that surface, any other gap as trail, the run\'s own surface.';
const STEEP_TIP = 'The grade factor is the quadratic up to ±25 % grade and its tangent line beyond, so it grows linearly on '
  + 'steep grades instead of ever faster. Off: the quadratic at every grade, as fits made before the option.';
const RUN_PD_TIP = 'Fit p_d, the effort below which the slow stage does not build, as run fits made before the option did. '
  + 'Off: p_d = 0, so the slow stage builds from any effort.';
const DEFAULTS = {
  sport: 'run', model: 'builtin', surface: 'road', kind: 'boxcar', days: '', from: '', until: '', robust: false, hourly: false,
  slow: true, cad_form: 'linear', threshold: false, fit_p_d: false, separate_curves: false, trail_delta: true, tau_hr: true, steep_linear: true, n_boot: 200, step_days: 7, showExcluded: true, tau: 'auto',
  quantity: 'HR_10', raw: false, level: '68', trendFrom: '', trendThrough: '',
  effFrom: '', effThrough: '', effCmp: '', effCmpFrom: '', effCmpThrough: '', effSurface: '', effMono: true, effCap: true, effSessions: '', effIn: 'gap',
  libSort: { key: 'date_str', dir: -1 },
};
const FILTER_TIP = 'Show only the activities whose date, type, place, heart-rate source or exclusion reason contain every '
  + 'word typed here. Hidden activities stay ticked. Esc clears the filter.';
const JOB_KINDS = new Set(['fit', 'rolling_fit', 'garmin_sync']);
const SESSION_GROUP = 'model-session';
const TREND_GROUP = 'model-trends';
const EFFORT_GROUP = 'model-efforts';
const EFFORT_SURFACES = [['road', 'Road'], ['trail', 'Trail'], ['all', 'All']];
// A joint fit's surfaces as the Grade adjustment view draws them: [points, band, line]
const SURFACE_LOOK = { road: [VGA.navy, VGA.navy, VGA.black], trail: [VGA.maroon, VGA.maroon, VGA.maroon] };
const COMPARE = [['', 'nothing'], ['all', 'all runs of this surface'], ['fit_range', "the fit's date range"], ['fit', "the fit's sessions"],
  ['42', 'last 6 weeks'], ['91', 'last 3 months'], ['182', 'last 6 months'], ['365', 'last 12 months'], ['dates', 'dates…']];
const OWN_TIP = 'The session fitted alone: its own gain, slow-stage gain and baseline, every other parameter held at the fit\'s.';
const EFFORT_SESSIONS = [['all', 'All dates'], ['range', "Fit's date range"], ['fit', "Only the fit's sessions"], ['custom', 'Custom dates']];

export async function mount(el, ctx) {
  const key = 'model:' + ctx.pid;
  const st = { ...DEFAULTS, ...load(key, {}) };
  const keep = () => save(key, st);
  const uid = Math.random().toString(36).slice(2, 7);
  const charts = new Map(); // name -> chart, destroyed when redrawn
  const checked = new Set();
  let activities = [];
  let fits = [];
  let current = { run: null, ride: null };
  let fitId = null; // the fit whose results are shown
  let selectedAid = null;
  let selectedSport = null;
  let perfSort = { key: 'rms', dir: -1 };
  let ready = false; // the result tabs fire onChange while being built

  el.classList.add('model');
  const button = (label, onclick, attrs = {}) => h('button', { type: 'button', onclick, ...attrs }, label);
  // A control bound to st[name]. onchange runs after st is updated, so it is kept out of h(), which would
  // register it as a listener of its own ahead of this one.
  const check = (name, label, { onchange, ...attrs } = {}) => {
    const id = `m-${name}-${uid}`;
    const input = h('input', { type: 'checkbox', id, checked: !!st[name], ...attrs });
    input.addEventListener('change', () => { st[name] = input.checked; keep(); onchange?.(); });
    return h('span', { class: 'm-check' }, input, h('label', { for: id }, label));
  };
  const select = (name, options, { onchange, ...attrs } = {}) => {
    const s = h('select', { name, ...attrs }, options.map(([v, l]) => h('option', { value: v }, l)));
    s.value = String(st[name]);
    s.addEventListener('change', () => { st[name] = s.value; keep(); onchange?.(); });
    return s;
  };
  const input = (name, attrs = {}) => {
    const i = h('input', { type: 'text', value: st[name] ?? '', ...attrs });
    i.addEventListener('input', () => { st[name] = i.value; keep(); });
    return i;
  };
  const draw = (name, target, opts) => {
    charts.get(name)?.destroy();
    const c = chart(target, { zoom: true, ...opts });
    charts.set(name, c);
    return c;
  };

  // ---- activity library --------------------------------------------------------------------------------
  const sportSel = select('sport', SPORTS, { onchange: () => { checked.clear(); refreshActivities(); syncForm(); pickFitForSport(st.sport); } });
  const countEl = h('span', { class: 'm-count' });
  const tableBox = h('div', { class: 'm-table' });
  const checkedNote = h('span', { class: 'm-checked' });
  // not kept with the panel's state: a filter left from an earlier visit would seem to lose activities
  const filterIn = h('input', { type: 'text', class: 'm-filter', placeholder: 'Filter', title: FILTER_TIP, oninput: () => renderActivities() });
  filterIn.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && filterIn.value) { filterIn.value = ''; renderActivities(); }
  });
  const libBar = h('div', { class: 'toolbar' },
    sportSel,
    check('showExcluded', 'Excluded', { onchange: () => renderActivities() }),
    h('span', { class: 'm-grow' }),
    button('Import FIT…', () => importDialog()),
    button('Sync Garmin…', () => garminDialog()),
    filterIn);
  const growBtn = button('Add ticked to fit…', () => growFit(), { class: 'm-addticked' });
  const rowBar = h('div', { class: 'toolbar' },
    button('Exclude…', () => excludeSelected(), { id: `m-exclude-${uid}`, class: 'm-exclude' }),
    button('Include', () => annotate(selectedAid, { exclude: false })),
    button('Surface…', (ev) => surfaceMenu(ev)),
    button('Send to routes', () => sendToRoutes(selectedAid), { class: 'm-toroutes', title: SEND_TIP }),
    h('span', { class: 'm-grow' }),
    button('Clear ticks', () => { checked.clear(); renderActivities(); }),
    growBtn);
  const libFoot = h('div', { class: 'm-libfoot' }, countEl, checkedNote);

  let activitiesSeq = 0;
  async function refreshActivities() {
    const my = ++activitiesSeq;
    const r = await ctx.api.get(ctx.p(`/activities?sport=${st.sport}`));
    if (my !== activitiesSeq) return; // superseded, e.g. by a change of sport
    activities = r.activities;
    renderActivities();
    await refreshStrapDefault(); // it follows the library
  }

  let filteredOut = []; // activities the filter hides; their ticks still count
  // what the filter matches: the text shown, and the place's and the exclusion's tooltips
  const filterText = (a) => [a.date_str, a.type_str, a.place_str, a.place_tip, a.hr_source_str, a.exclude ? a.reason : '']
    .join('\n').toLowerCase();

  function renderActivities() {
    const words = filterIn.value.toLowerCase().split(/\s+/).filter(Boolean);
    const rows = [];
    filteredOut = [];
    for (const a of activities) {
      if (!st.showExcluded && a.exclude) continue;
      const t = filterText(a);
      (words.every((w) => t.includes(w)) ? rows : filteredOut).push(a);
    }
    const box = (a) => {
      const id = `m-cb-${a.id}-${uid}`;
      const cb = h('input', { type: 'checkbox', id, checked: checked.has(a.id) });
      cb.addEventListener('click', (ev) => ev.stopPropagation());
      cb.addEventListener('change', () => { cb.checked ? checked.add(a.id) : checked.delete(a.id); noteChecked(); });
      return h('span', { class: 'm-cb', onclick: (ev) => ev.stopPropagation() }, cb, h('label', { for: id }, ''));
    };
    // Flags and exclusion reasons are long: a one-character mark here, the text in its tooltip.
    const mark = (a) => (a.exclude ? '×' : a.flags_str ? '!' : '');
    const why = (a) => (a.exclude ? `Excluded: ${a.reason || 'yes'}` : '') + (a.flags_str ? `${a.exclude ? '\n' : ''}Left out by the selection rules: ${a.flags_str}` : '');
    const noun = st.sport === 'run' ? 'runs' : 'rides';
    // Sorted on the values, not the text shown. A first click puts the latest, longest or highest first; on the flag
    // column, the excluded, then the flagged.
    const cols = [
      { key: 'cb', title: '', width: '22px', render: box },
      { key: 'date_str', title: 'Date', tip: (a) => `${a.date_str} · ${a.distance_str}${a.place_str ? ` · ${a.place_tip}` : ''}`,
        sort: (a) => (a.start ? Date.parse(a.start) : null), desc: true },
      { key: 'type_str', title: 'Type', width: '64px', sort: true },
      { key: 'duration_str', title: 'Time', align: 'right', width: '42px', sort: (a) => a.timer_s, desc: true },
      { key: 'avg_hr_num_str', title: 'HR', align: 'right', width: '28px', tip: (a) => a.avg_hr_str, // bpm in the tooltip, for room
        sort: (a) => a.avg_hr, desc: true },
      { key: 'hr_source_str', title: 'Src', width: '36px', tip: (a) => a.hr_source_tip, sort: (a) => a.hr_source }, // strap / wrist / mixed
      // shown only where the column is wide enough (model.css); the Date tooltip names the place too
      { key: 'place_str', title: 'Place', width: '96px', cls: 'm-placecol', render: placeCell, tip: (a) => a.place_tip, sort: true },
      { key: 'bad', title: '', width: '14px', render: badMark, tip: (a) => a.bad_str },
      { key: 'mark', title: '!', width: '22px', render: mark, tip: why, sort: (a) => (a.exclude ? 2 : a.flags_str ? 1 : null), desc: true },
    ];
    const t = renderTable(cols, rows, {
      selected: selectedAid,
      onSelect: (a) => openSession(a.id),
      sort: st.libSort,
      onSort: (s) => { st.libSort = s; keep(); renderActivities(); },
      rowClass: (a) => (a.exclude ? 'm-excluded' : null),
      empty: filteredOut.length ? `No ${noun} match the filter.` : `No ${noun} yet. Import FIT files or sync Garmin.`,
    });
    clear(tableBox, t.el);
    const shown = words.length ? `${rows.length} of ${rows.length + filteredOut.length} ${noun}` : `${rows.length} ${noun}`;
    const excluded = activities.length - rows.length - filteredOut.length;
    countEl.textContent = shown + (excluded ? ` (${excluded} excluded hidden)` : '');
    noteChecked();
  }

  // A hatched square, as the plots shade them, for an activity with stretches flagged as bad data.
  const badMark = (a) => (a.bad?.length || a.n_bad ? h('i', { class: 'm-badmark' }) : '');
  // Where the activity starts, cut with an ellipsis to the column; the cell's tooltip has the full name.
  const placeCell = (a) => h('span', { class: 'm-place' }, a.place_str);

  function noteChecked() {
    const hidden = filteredOut.filter((a) => checked.has(a.id)).length;
    checkedNote.textContent = !checked.size ? 'Fit uses the selection rules'
      : `Fit uses the ${checked.size} ticked` + (hidden ? ` (${hidden} hidden by the filter)` : '');
    syncGrow();
  }

  async function annotate(aid, patch) {
    if (!aid) return messageBox('Select an activity in the table first.');
    await ctx.api.patch(ctx.p(`/activities/${aid}`), patch);
    await refreshActivities();
  }

  // The activity's GPS track, with its times, as a route; then the Routes and Planning tab with it selected.
  async function sendToRoutes(aid) {
    if (!aid) return messageBox('Select an activity in the table first.');
    let r;
    try {
      r = await ctx.api.post(ctx.p('/routes/from-activity'), { aid });
    } catch {
      return; // the message box has the reason
    }
    openRoute(ctx, r.id, r.existing ? `${r.name} was already in the route list.` : `${r.name} added to the route list.`);
  }

  async function excludeSelected() {
    if (!selectedAid) return messageBox('Select an activity in the table first.');
    const reason = await promptBox('Why is this activity left out of fits?', { title: 'Exclude', value: 'bad HR data' });
    if (reason) annotate(selectedAid, { exclude: true, reason });
  }

  function surfaceMenu(ev) {
    if (!selectedAid) return messageBox('Select an activity in the table first.');
    const r = ev.currentTarget.getBoundingClientRect();
    const a = activities.find((x) => x.id === selectedAid);
    popupMenu(r.left, r.bottom, [
      { label: 'From the FIT file', checked: !a?.surface_override, onClick: () => annotate(selectedAid, { surface: null }) },
      { label: 'Road', checked: a?.surface_override === 'road', onClick: () => annotate(selectedAid, { surface: 'road' }) },
      { label: 'Trail', checked: a?.surface_override === 'trail', onClick: () => annotate(selectedAid, { surface: 'trail' }) },
    ]);
  }

  // ---- fit form ------------------------------------------------------------------------------------------
  const modelSel = h('select', { name: 'model', class: 'm-wide' });
  modelSel.addEventListener('change', () => { st.model = modelSel.value; keep(); });
  const daysIn = input('days', { type: 'number', min: 1, step: 'any', class: 'm-num', placeholder: '91' });
  const untilIn = input('until', { type: 'date', class: 'm-date' });
  const fromIn = input('from', { type: 'date', class: 'm-date' });
  fromIn.title = 'Fit: only sessions from this date on are eligible. Rolling fit: the first window\'s end; each window still weights the sessions its kernel covers, which may be earlier. Blank: no lower bound (rolling fit: the first window ends one window length after the first session). '
    + "A rolling fit's checks (cross-validation, comparison, bootstrap) run on its newest window as a fit with no From date.";
  untilIn.title = 'The last day of the window (rolling: the last window end). Blank: today.';
  // a date input has no clear control in every browser; × empties it, restoring the default
  const clearer = (name, inp, what) => button('×', () => { inp.value = ''; st[name] = ''; keep(); },
    { class: 'm-clear', title: `Clear: ${what}`, 'aria-label': `Clear ${name === 'from' ? 'From' : 'Through'}` });
  const windowSel = select('kind', WINDOWS, { onchange: () => syncForm() });
  const daysLabel = h('label', {}, 'days');
  const surfaceSel = select('surface', [['road', 'Road'], ['trail', 'Trail'], ['both', 'Road + trail']], { onchange: () => syncForm() });
  surfaceSel.title = 'Road + trail: one fit of both, with one grade curve unless Separate grade curves is ticked';
  const lab = (text) => h('label', { class: 'm-lab' }, text);
  // a box of its own, so that the rides' remembered choice does not carry over to runs
  const runPdBox = check('fit_p_d', 'Threshold p_d');
  runPdBox.title = RUN_PD_TIP;
  const runOpts = h('div', { class: 'm-row' }, lab('Surface'), surfaceSel, runPdBox);
  // Road + trail only
  const separateBox = check('separate_curves', 'Separate grade curves', { onchange: () => syncForm() });
  separateBox.title = 'A grade curve for road runs and one for trail runs, the rest of the model shared. Off: one grade curve for every run.';
  const deltaBox = check('trail_delta', 'Trail offset Δ');
  deltaBox.title = 'Road and trail by stretch, from OpenStreetMap. A trail run’s road stretches take the road curve; its trail stretches '
    + 'take the trail curve and a fitted offset Δ, which the runs that switch surface determine. Off: each run is one surface throughout, '
    + 'as fits made before the option.';
  const bothOpts = h('div', { class: 'm-row' }, separateBox, deltaBox);
  const rideOpts = h('div', { class: 'm-row' }, lab('Cadence'), select('cad_form', CAD_FORMS), check('threshold', 'Threshold p_d'));
  const TAU_HR_TIP = 'The fast time constant depends on heart rate, rising and falling alike: τ(HR) = τ · exp(β_τ (HR − 145) / 10), '
    + 'with τ its value at 145 bpm. Off: one τ.';
  const TAU_DN_TIP = ' For rides it replaces τ↓, the time constant of falling heart rate; off, τ↓ is fitted beside τ.';
  const tauBox = check('tau_hr', 'τ depends on HR');
  const tauNote = h('span', { class: 'muted' }, 'in place of τ↓');
  const gradeBox = check('steep_linear', 'Linear on steep grades');
  gradeBox.title = STEEP_TIP;
  const tauOpts = h('div', { class: 'm-row' }, tauBox, tauNote, gradeBox);
  const bootIn = input('n_boot', { type: 'number', min: 0, max: 2000, step: 1, class: 'm-num' });
  const stepIn = input('step_days', { type: 'number', min: 1, step: 'any', class: 'm-num' });
  const jobLine = h('div', { class: 'm-jobline' });
  // runs only; until ticked or unticked here, the server's default, which depends on the library
  let strapDefault = false;
  let strapNote = '';
  const strapOn = () => st.strap_only ?? strapDefault;
  const STRAP_TIP = 'Fit only runs whose heart rate is from the chest strap (“strap” in the Src column); the others are still scored '
    + 'out-of-sample. It is a selection rule: ticked activities are fitted whatever their source.';
  const strapTitle = () => `${STRAP_TIP}\n${strapNote}${st.strap_only == null ? '' : ' Your choice here overrides it.'}`;
  const strapBox = check('strap_only', 'Chest strap only', { onchange: () => { strapBox.title = strapTitle(); } });
  strapBox.title = STRAP_TIP;
  async function refreshStrapDefault() {
    const d = await ctx.api.get(ctx.p('/fit-defaults'));
    [strapDefault, strapNote] = [d.strap_only, d.strap_note];
    strapBox.querySelector('input').checked = strapOn();
    strapBox.title = strapTitle();
  }
  const fitBtn = button('Fit', () => startFit('fit'), { class: 'default' });
  const rollBtn = button('Rolling fit', () => startFit('rolling_fit'));
  const form = h('fieldset', { class: 'm-form' }, h('legend', {}, 'Fit'),
    h('div', { class: 'm-row' }, lab('Model'), modelSel),
    runOpts, bothOpts, rideOpts, tauOpts,
    h('div', { class: 'm-row' }, lab('Window'), windowSel, daysIn, daysLabel),
    h('div', { class: 'm-row' }, lab('From'), fromIn, clearer('from', fromIn, 'no lower bound'),
      h('span', { class: 'muted', title: fromIn.title }, 'rolling: first window end')),
    h('div', { class: 'm-row' }, lab('Through'), untilIn, clearer('until', untilIn, 'today'), h('label', {}, 'Bootstrap'), bootIn),
    h('div', { class: 'm-row' }, check('robust', 'Robust loss'), check('hourly', 'Hourly baselines'), check('slow', 'Slow stage'), strapBox),
    h('div', { class: 'm-row' }, fitBtn, rollBtn, h('label', {}, 'every'), stepIn, h('label', {}, 'days')),
    jobLine);

  function syncForm() {
    runOpts.hidden = st.sport !== 'run';
    rideOpts.hidden = st.sport !== 'ride';
    strapBox.hidden = st.sport !== 'run';
    bothOpts.hidden = st.sport !== 'run' || st.surface !== 'both';
    deltaBox.hidden = !st.separate_curves;
    tauNote.hidden = st.sport !== 'ride';
    gradeBox.hidden = st.sport !== 'run';
    tauBox.title = TAU_HR_TIP + (st.sport === 'ride' ? TAU_DN_TIP : '');
    tauNote.title = tauBox.title;
    const single = st.kind === 'single';
    daysIn.disabled = single;
    daysLabel.textContent = st.kind === 'exp' ? 'days (τ)' : 'days';
    daysIn.placeholder = String(DEFAULT_DAYS[st.sport]);
    rollBtn.disabled = single;
    rollBtn.title = single ? 'A rolling fit needs a boxcar or exponential window' : '';
  }

  function fitParams() {
    const num = (v) => (v === '' || v == null ? null : Number(v));
    return {
      sport: st.sport,
      model: st.model,
      ids: checked.size ? [...checked] : null,
      surface: st.surface,
      window: { kind: st.kind, days: num(st.days), until: st.until || null, from: st.from || null },
      robust: st.robust, hourly: st.hourly, slow: st.slow, strap_only: st.sport === 'run' && strapOn(),
      cad_form: st.cad_form, threshold: st.threshold, fit_p_d: st.sport === 'run' ? st.fit_p_d : null,
      separate_curves: st.separate_curves,
      trail_delta: st.separate_curves && st.trail_delta,
      tau_hr: st.tau_hr,
      grade_form: st.sport === 'run' ? (st.steep_linear ? 'quad_linear' : 'quad') : null,
      n_boot: num(st.n_boot) ?? 200,
    };
  }

  async function startFit(kind, params) {
    const p = params || fitParams();
    if (kind === 'rolling_fit' && !params) p.grid = { step_days: Number(st.step_days) || 7 };
    const job = await ctx.jobs.start(kind, p);
    followJob(job);
  }

  function followJob(job) {
    jobLine.textContent = `${job.kind}: queued`;
    ctx.jobs.follow(job.id, {
      onEvent: (ev) => {
        if (ev.type === 'progress' && ev.message) jobLine.textContent = `${job.kind}: ${ev.message}`;
        if (ev.type === 'window') jobLine.textContent = `rolling fit: window through ${ev.date}${ev.cached ? ' (cached)' : ''}`;
      },
      onDone: (j) => { jobLine.textContent = j.status === 'done' ? '' : `${j.kind} ${j.status}${j.error ? ': ' + j.error : ''}`; },
    });
  }

  // ---- results -------------------------------------------------------------------------------------------
  const fitSel = h('select', { class: 'm-fitsel', 'aria-label': 'Result' });
  fitSel.addEventListener('change', () => showFit(fitSel.value));
  const pickFit = (id) => {
    fitSel.value = id || '';
    fitSel.title = fitSel.selectedOptions[0]?.textContent || ''; // the options are wider than the column
  };
  const currentBtn = button('Set as current', () => setCurrent());
  const renameBtn = button('Rename…', () => renameFit());
  const deleteBtn = button('Delete', () => deleteFit());
  const refitBtn = button('Refit…', () => refitFit(), { class: 'm-refit' });
  const resultBox = h('fieldset', { class: 'm-result' }, h('legend', {}, 'Result'),
    h('div', { class: 'm-row' }, fitSel), h('div', { class: 'm-row' }, currentBtn, renameBtn, deleteBtn, refitBtn));
  const views = tabs([
    { id: 'params', label: 'Parameters' },
    { id: 'sessions', label: 'Sessions' },
    { id: 'trends', label: 'Trends' },
    { id: 'curve', label: 'Grade adjustment' },
    { id: 'efforts', label: 'Best efforts' },
    { id: 'calib', label: 'Calibration' },
  ], { cls: 'm-views', onChange: (id) => { if (!ready) return; st.view = id; keep(); renderView(); } });
  const left = h('div', { class: 'm-left' }, form, resultBox, libBar, tableBox, libFoot, rowBar);
  clear(el, left, views.el);

  async function refreshFits(selectId) {
    const r = await ctx.api.get(ctx.p('/fits'));
    fits = r.fits;
    current = r.current;
    if (selectId) fitId = selectId;
    if (!fits.some((f) => f.id === fitId)) fitId = current[st.sport] || fits.find((f) => f.sport === st.sport)?.id || fits[0]?.id || null;
    // a fit made with another grade window or speed source than the profile's settings says so
    clear(fitSel, fits.length ? fits.map((f) => h('option', { value: f.id, title: [f.strap_note, f.settings_note].filter(Boolean).join('\n'), class: f.settings_differ ? 'm-settings-differ' : null },
      `${f.current ? '★ ' : ''}${f.name} — ${f.n_sessions} sessions${f.kind === 'rolling' ? ' in the newest window' : ''}, held-out ${f.heldout_str} (${f.created_str})${f.strap_only ? ` · ${f.strap_str}` : ''}${f.settings_mark ? ` · ${f.settings_mark}` : ''}`))
      : h('option', { value: '' }, 'No fits yet: press Fit'));
    pickFit(fitId);
    currentBtn.disabled = renameBtn.disabled = deleteBtn.disabled = !fitId;
    syncGrow();
    renderView();
  }

  // Refit, and Add ticked to fit when the fit was made from ticked sessions: both act on the fit selected under
  // Result, in its place.
  function syncGrow() {
    const f = fits.find((x) => x.id === fitId);
    refitBtn.disabled = !f || !!f.no_refit;
    refitBtn.title = !f ? '' : f.no_refit ? `“${f.name}” cannot be refitted in its place: ${f.no_refit}.`
      : 'Make this fit again in its place: the same sessions, settings and checks, with flagged stretches as they are now.';
    growBtn.disabled = !f || !!f.no_grow || !checked.size;
    growBtn.title = !f ? 'There is no fit to add to yet.'
      : f.no_grow ? `Sessions cannot be added to “${f.name}”: ${f.no_grow}.`
        : `Add the ticked activities to “${f.name}”, the fit selected under Result. It is made again with them, with `
          + 'its own settings and checks, and keeps its name and place.' + (checked.size ? '' : ' Tick the activities to add first.');
  }

  async function refitFit() {
    const f = fits.find((x) => x.id === fitId);
    if (!f) return;
    let r;
    try {
      r = await ctx.api.post(ctx.p(`/fits/${f.id}/refit`), {});
    } catch {
      return; // the message box has the reason
    }
    if (await confirmBox(r.question, { title: 'Refit', ok: 'Refit' })) await startFit('fit', r.params);
  }

  async function growFit() {
    const f = fits.find((x) => x.id === fitId);
    if (!f || !checked.size) return;
    let r;
    try {
      r = await ctx.api.post(ctx.p(`/fits/${f.id}/grow`), { ids: [...checked] });
    } catch {
      return; // the message box has the reason
    }
    if (!(await confirmBox(r.question, { title: 'Add sessions', ok: 'Add' }))) return;
    checked.clear();
    renderActivities();
    await startFit('fit', r.params);
  }

  function pickFitForSport(sport) {
    const f = fits.find((x) => x.id === fitId);
    if (f?.sport === sport) return;
    const id = current[sport] || fits.find((x) => x.sport === sport)?.id;
    if (id) showFit(id);
  }

  function showFit(id) {
    fitId = id;
    pickFit(id);
    syncGrow();
    renderView();
  }

  async function setCurrent() {
    const f = fits.find((x) => x.id === fitId);
    if (!f) return;
    await ctx.api.put(ctx.p('/fits/current'), { sport: f.sport, fid: f.id });
    refreshFits();
  }

  // an empty name gives the fit its automatic name back
  async function renameFit() {
    const f = fits.find((x) => x.id === fitId);
    if (!f) return;
    const name = await promptBox('Name (empty: the automatic name)', { title: 'Rename fit', value: f.name, allowEmpty: true });
    if (name === null) return;
    await ctx.api.patch(ctx.p(`/fits/${f.id}`), { name });
    await refreshFits();
    ctx.bus.emit('fits-changed');
  }

  async function deleteFit() {
    const f = fits.find((x) => x.id === fitId);
    if (!f || !(await confirmBox(`Delete the fit “${f.name}”?`, { title: 'Delete fit', icon: 'warning' }))) return;
    await ctx.api.del(ctx.p(`/fits/${f.id}`));
    fitId = null;
    refreshFits();
  }

  let viewToken = 0;
  async function renderView() {
    const id = views.current();
    const panel = views.panels[id];
    const token = ++viewToken;
    if (!fitId && id !== 'sessions') {
      clear(panel, h('p', { class: 'm-empty' }, 'No fit selected. Choose sessions and a window, then press Fit.'));
      return;
    }
    try {
      if (id === 'params') await renderParams(panel, token);
      else if (id === 'sessions') await renderSessions(panel, token);
      else if (id === 'trends') await renderTrends(panel, token);
      else if (id === 'curve') await renderCurve(panel, token);
      else if (id === 'efforts') await renderEfforts(panel, token);
      else if (id === 'calib') await renderCalibration(panel, token);
    } catch (e) {
      if (token === viewToken) clear(panel, h('p', { class: 'error-text' }, e.message));
    }
  }

  const kv = (rows) => h('table', { class: 'kv m-kv' }, h('tbody', {}, rows.map((r) => h('tr', { title: r.tip }, h('th', {}, r.color ? swatch(r.color) : null, r.label), h('td', {}, r.value)))));
  const simpleTable = (cols, rows, cls = '') => h('div', { class: 'sunken-panel m-tbl ' + cls },
    h('table', {}, h('thead', {}, h('tr', {}, cols.map((c) => h('th', { class: c.num ? 'num' : null }, c.title)))),
      h('tbody', {}, rows.map((r) => h('tr', { class: r.secondary ? 'm-secondary' : null }, cols.map((c) => h('td', { class: c.num ? 'num' : null, style: c.color ? `color: ${c.color}` : null }, r[c.key] ?? '')))))));
  const plotBox = (cls) => h('div', { class: 'm-plot ' + (cls || '') });
  // a parameter's colour, as the server assigns it, beside its name
  const swatch = (color) => h('i', { class: 'm-pswatch', style: `--c: ${color}` });
  const paramName = (p) => (p.color ? h('span', { class: 'm-pname', style: `--c: ${p.color}` }, swatch(p.color), p.name) : p.name);
  // Inline keys for a chart's heading: [[label, colour, 'line' | 'dash' | 'dot' | 'band68' | 'band95'], ...]
  const keys = (items) => h('span', { class: 'm-keys' }, items.map(([label, color, kind = 'line']) =>
    h('span', { class: 'm-key' }, h('i', { class: `m-swatch ${kind}`, style: `--c: ${color}` }), label)));
  // A heading line: a title on the left, keys on the right (in place of a legend row under the chart).
  const plotHead = (title, items, cls = 'm-plothead') => h('div', { class: cls }, h('span', { class: 'm-plottitle' }, title), items ? keys(items) : null);
  const keyOf = (s) => [s.label, s.color, s.dash ? 'dash' : 'line'];

  // Series and bands for a line with optional 68 / 95 % bands; returns {series, data, bands}.
  function banded(x, mid, b, color, label, lineColor = VGA.black) {
    const series = [{ label, color: lineColor, width: 2 }];
    const data = [x, mid];
    const bands = [];
    for (const level of ['95', '68']) {
      const lo = b[`lo${level}`], hi = b[`hi${level}`];
      if (!lo || !hi || lo.every((v) => v == null)) continue;
      series.push({ label: `${level} % low`, color, line: false }, { label: `${level} % high`, color, line: false });
      data.push(lo, hi);
      bands.push({ lower: data.length - 2, upper: data.length - 1, level: Number(level), color, of: 1 });
    }
    return { series, data, bands };
  }

  // ---- Parameters ----
  async function renderParams(panel, token) {
    const s = await ctx.api.get(ctx.p(`/fits/${fitId}`));
    if (token !== viewToken) return;
    const resp = plotBox('m-resp m-fill');
    const eqToggle = () => { st.eqOpen = st.eqOpen === false; keep(); renderView(); };
    clear(panel,
      s.equations ? equationsPanel(s.equations, { open: st.eqOpen !== false, onToggle: eqToggle }) : null,
      h('div', { class: 'm-cols' },
        h('div', {}, h('h4', {}, 'Fit'), kv(s.info)),
        h('div', {}, h('h4', {}, 'Held-out error against fixed grade adjustments'),
          s.comparison.length ? simpleTable([{ key: 'label', title: 'Grade adjustment' }, { key: 'rms_str', title: 'RMS', num: 1 },
            // a joint fit's held-out RMS on each surface
            ...(s.comparison[0].road_str ? [{ key: 'road_str', title: 'Road', num: 1 }] : []),
            ...(s.comparison[0].trail_str ? [{ key: 'trail_str', title: 'Trail', num: 1 }] : []),
            { key: 'median_str', title: 'Median |err|', num: 1 }, { key: 'delta_str', title: 'vs fitted', num: 1 }], s.comparison)
            : h('p', { class: 'muted' }, 'Not cross-validated.'))),
      h('h4', {}, 'Parameters'),
      simpleTable([{ key: 'name', title: 'Name' }, { key: 'label', title: 'Meaning' }, { key: 'value_str', title: 'Value', num: 1 },
        { key: 'sd_str', title: '± sd', num: 1 }, { key: 'interval_str', title: '68 % interval', num: 1 }], s.params.map((p) => ({ ...p, name: paramName(p) }))),
      s.derived.length ? [h('h4', {}, s.derived.some((d) => d.key.endsWith('_trail'))
        ? 'Derived quantities (road at its typical baseline, trail the trail offset above it)' : 'Derived quantities (at the typical baseline)'),
        simpleTable([{ key: 'label', title: 'Quantity' }, { key: 'value_str', title: 'Value', num: 1 },
          { key: 'sd_str', title: '± sd', num: 1 }, { key: 'interval_str', title: '68 % interval', num: 1 }], s.derived),
        s.derived_note ? h('p', { class: 'm-note' }, s.derived_note) : null] : null,
      s.response ? [plotHead(s.response.title,
        [['best fit', VGA.black], ['68 %', VGA.navy, 'band68'], ['95 %', VGA.navy, 'band95']], 'm-plothead m-h4'), resp] : null,
      h('p', { class: 'm-note' }, s.band_note));
    if (s.response) {
      const r = s.response;
      const b = banded(r.x, r.mid, r, VGA.navy, 'Steady HR');
      draw('resp', resp, { ...b, x: { label: r.x_label, format: r.x_format, ...r.x_axis }, y: { label: 'bpm', format: r.y_format } });
    }
  }

  // ---- Sessions: performance table and one session's plot ----
  const sessHead = h('div', { class: 'm-sesshead' });
  const sessStats = h('div', { class: 'm-sessstats' });
  const sessNums = h('div', { class: 'm-sessnums' });
  const sessOwn = h('div', { class: 'm-sessown' }); // the session fitted alone
  const sessBad = h('div', { class: 'm-sessbad' });
  // Each plot is a strip: a heading line with its keys, then the chart; only the bottom chart labels the time axis.
  const strip = (cls, plot) => {
    const head = h('div', { class: 'm-plothead' });
    return { el: h('div', { class: 'm-strip ' + cls }, head, plot), head };
  };
  const hrBox = plotBox('m-hr');
  const resBox = plotBox('m-res');
  const hrStrip = strip('m-s-hr', hrBox);
  const resStrip = strip('m-s-res', resBox);
  const inBox = h('div', { class: 'm-inputs' });
  const perfBox = h('div', { class: 'm-perf' });
  const sideHandle = h('button', { type: 'button', class: 'pane-handle vertical m-sidehandle', onclick: () => { st.sessSide = !sideOpen(); keep(); foldSide(); } });
  const sideOpen = () => st.sessSide !== false;
  const sessPane = h('div', { class: 'm-session' },
    h('div', { class: 'm-sessplots' }, hrStrip.el, resStrip.el, inBox), sideHandle, h('div', { class: 'm-sessside' }, sessHead, sessStats, sessNums, sessOwn, sessBad));
  function foldSide() {
    sessPane.classList.toggle('m-side-folded', !sideOpen());
    sideHandle.textContent = sideOpen() ? '▶' : '◀';
    sideHandle.title = sideOpen() ? 'Hide the session details' : 'Show the session details';
  }
  foldSide();
  let perfRows = [];
  let perfFor = null;

  async function renderSessions(panel, token) {
    if (!panel.contains(perfBox)) clear(panel, perfBox, sessPane);
    if (!fitId) {
      clear(perfBox, h('p', { class: 'm-empty' }, 'No fit yet. Fit one to see how well it models each session.'));
      return;
    }
    if (perfFor !== fitId) {
      clear(perfBox, h('p', { class: 'muted' }, 'Computing errors for every session under this fit…'));
      const r = await ctx.api.get(ctx.p(`/fits/${fitId}/sessions`));
      if (token !== viewToken) return;
      perfRows = r.sessions;
      perfBox.style.setProperty('--hc', r.colors.h); // the baseline column in the baseline's colour
      perfFor = fitId;
    }
    drawPerf();
    const f = fits.find((x) => x.id === fitId);
    // the activity's statistics show even when the selected fit is of the other sport and cannot plot it
    let stats = null;
    if (selectedAid && f) stats = drawStats(selectedAid, fitId);
    else clear(sessStats);
    if (selectedAid && f && f.sport === selectedSport) await drawSession(selectedAid, fitId);
    else {
      clear(sessHead, h('p', { class: 'muted' }, selectedAid && f ? `Not plotted: the selected fit is for ${f.sport}s.`
        : 'Select a session in either table to plot it under this fit.'));
      clear(sessNums);
      clear(sessOwn);
      clear(sessBad);
    }
    await stats;
  }

  let statsToken = 0;
  async function drawStats(aid, fid) {
    const token = ++statsToken;
    let s;
    try {
      s = await ctx.api.get(ctx.p(`/fits/${fid}/sessions/${aid}/stats`), { quiet: true });
    } catch (e) {
      if (token === statsToken) clear(sessStats, h('p', { class: 'error-text' }, e.message));
      return;
    }
    if (token !== statsToken) return;
    // a run under a run fit, which models its heart rate
    const sameSport = fits.find((x) => x.id === fid)?.sport === s.values.sport;
    const runFit = s.values.sport === 'run' && sameSport;
    const medalRow = h('div', { class: 'm-medals', hidden: true });
    clear(sessStats, h('fieldset', {}, h('legend', {}, 'Activity'), kv(s.rows), medalRow, s.note ? h('p', { class: 'm-note' }, s.note) : null,
      h('div', { class: 'button-row' }, h('button', { type: 'button', class: 'm-sendroute', title: SEND_TIP, onclick: () => sendToRoutes(aid) }, 'Send to routes'),
        runFit ? h('button', { type: 'button', class: 'm-share', title: SHARE_TIP, onclick: (ev) => share(ev.currentTarget, fid, aid) }, 'Share image…') : null)),
    s.laps ? lapsBox(s.laps, sameSport, runFit ? (ev) => share(ev.currentTarget, fid, aid, { laps: true }) : null) : null);
    if (sameSport) drawMedals(medalRow, aid, fid, token);
  }

  // The watch's laps; a click on one zooms the plots to it when they show this session.
  function lapsBox(t, plotted, onShare) {
    const zoom = (r) => charts.get('hr')?.zoomTo(r.from_min, r.to_min);
    const show = t.columns.map((c) => c.panel);
    return h('fieldset', { class: 'm-laps' }, h('legend', {}, 'Laps'),
      h('div', { class: 'm-lapscroll' }, h('table', { class: 'm-laptable' },
        h('thead', {}, h('tr', {}, t.columns.filter((c, j) => show[j]).map((c) => h('th', { title: c.tip }, c.label, h('div', { class: 'm-lapunit' }, c.unit || ' '))))),
        h('tbody', {}, t.rows.map((r) => h('tr', plotted ? { class: 'm-lapzoom', title: `${r.tip}. Click to zoom the plots to this lap.`, onclick: () => zoom(r) } : { title: r.tip },
          r.cells.filter((c, j) => show[j]).map((c) => h('td', {}, c))))))),
      onShare ? h('div', { class: 'button-row' }, h('button', { type: 'button', class: 'm-lapshare', title: 'Save the laps table as an image to post', onclick: onShare }, 'Laps image…')) : null);
  }

  // The records the session set, without holding up the rest: the first look under a fit reads every earlier
  // session.
  async function drawMedals(row, aid, fid, token) {
    const m = await ctx.api.get(ctx.p(`/fits/${fid}/sessions/${aid}/medals`), { quiet: true }).catch(() => null);
    if (token !== statsToken || !m?.medals.length) return;
    clear(row, h('span', { class: 'm-medals-label', title: m.tip }, 'Records'), m.medals.map((x) =>
      h('button', { type: 'button', class: 'm-medal', title: `${x.tip} Click to show it.`, onclick: () => openSessionAt(aid, x.from_min, x.to_min) },
        medalIcon(), x.name)));
    row.hidden = false;
  }

  // A small medal: a ribbon over a gold disc.
  function medalIcon() {
    const el = h('span', { class: 'medal', 'aria-hidden': 'true' });
    el.innerHTML = '<svg width="11" height="14" viewBox="0 0 11 14"><path d="M1 0h3l2.5 5h-3z" fill="#000080"/>'
      + '<path d="M10 0H7L4.5 5h3z" fill="#800000"/><circle cx="5.5" cy="9.5" r="4" fill="#ffd700" stroke="#000"/></svg>';
    return el;
  }

  async function share(btn, fid, aid, opts = {}) {
    btn.disabled = true;
    try {
      await shareImage(ctx, fid, aid, opts);
    } catch (e) {
      if (!(e instanceof ApiError)) messageBox(e.message, { title: 'Share image', icon: 'error' }); // the API's errors have shown already
    } finally {
      btn.disabled = false;
    }
  }

  function drawPerf() {
    const cols = [
      { key: 'start', title: 'Date', render: (r) => r.date_str, width: '108px', desc: true },
      { key: 'type_str', title: 'Type', width: '84px' },
      { key: 'place_str', title: 'Place', width: '104px', cls: 'm-perfplace', render: placeCell, tip: (r) => r.place_tip },
      { key: 'timer_s', title: 'Time', render: (r) => r.duration_str, align: 'right', width: '58px', desc: true },
      { key: 'rms', title: 'RMS', render: (r) => r.rms_str, align: 'right', width: '52px', desc: true },
      { key: 'mean', title: 'Mean', render: (r) => r.mean_str, align: 'right', width: '52px' },
      { key: 'rms_heldout', title: 'Held-out', render: (r) => r.rms_heldout_str, align: 'right', width: '62px', desc: true },
      { key: 'rms_own', title: 'Alone', render: (r) => r.rms_own_str, align: 'right', width: '48px', desc: true, tip: () => OWN_TIP },
      { key: 'baseline', title: 'Baseline', render: (r) => r.baseline_str, align: 'right', width: '62px', cls: 'm-hcol' },
      { key: 'n_bad', title: 'Bad', render: (r) => (r.n_bad ? [badMark(r), ` ${r.n_bad}`] : ''), tip: (r) => r.bad_str, width: '36px' },
      { key: 'status', title: 'Sample', render: (r) => [r.status, r.bad_mark ? h('span', { class: 'm-differs' }, ` · ${r.bad_mark}`) : null],
        tip: (r) => (r.bad_differs ? 'Its flagged stretches are not the ones this fit left out: Refit… under Result applies them.' : null) },
    ].map((c) => ({ sort: true, ...c }));
    const t = renderTable(cols, perfRows, {
      selected: selectedAid, onSelect: (r) => openSession(r.id), empty: 'No sessions.',
      sort: perfSort, onSort: (s) => { perfSort = s; drawPerf(); },
    });
    clear(perfBox, h('div', { class: 'm-perfhead' },
      h('b', {}, 'Errors of every session under this fit'), h('span', { class: 'muted' }, ' — click a column to sort, a row to plot it.')), t.el);
  }

  // Show a session under the chosen fit, or under the current fit of its sport when the chosen one is of the
  // other sport.
  function openSession(aid) {
    const a = activities.find((x) => x.id === aid);
    const f = fits.find((x) => x.id === fitId);
    selectedAid = aid;
    selectedSport = a?.sport || f?.sport || st.sport;
    if (!f || f.sport !== selectedSport) {
      const fid = current[selectedSport] || fits.find((x) => x.sport === selectedSport)?.id;
      if (fid) {
        fitId = fid;
        pickFit(fid);
      }
    }
    if (views.current() !== 'sessions') views.select('sessions');
    else renderView();
  }

  let sessToken = 0;
  let shown = null; // the session drawn, as the server sent it
  const SESSION_CHARTS = ['hr', 'res', 'in1', 'in2'];
  async function drawSession(aid, fid) {
    const token = ++sessToken;
    clear(sessHead, h('span', { class: 'muted' }, 'Loading session…'));
    let s;
    try {
      s = await ctx.api.get(ctx.p(`/fits/${fid}/sessions/${aid}`), { quiet: true });
    } catch (e) {
      if (token === sessToken) clear(sessHead, h('p', { class: 'error-text' }, e.message));
      return;
    }
    if (token !== sessToken) return;
    shown = s;
    clear(sessHead, h('b', {}, `${s.date_str} · ${s.type_str}`), h('span', { class: `m-status ${s.status}` }, s.status), h('p', { class: 'm-statusline' }, s.status_str),
      s.bad_note ? h('p', { class: 'm-statusline m-badnote' }, s.bad_note) : null);
    clear(sessNums, h('fieldset', {}, h('legend', {}, 'This session'), kv(s.numbers)));
    clear(sessOwn, s.own_numbers ? h('fieldset', { title: OWN_TIP }, h('legend', {}, 'Fitted alone'), kv(s.own_numbers)) : null);
    drawBadList(s);
    const series = [{ label: 'Measured', color: VGA.black }, { label: s.status === 'in-sample' ? 'Model (in-sample)' : 'Model (out-of-sample)', color: VGA.navy, width: 2 }];
    const data = [s.t_min, s.hr, s.model];
    if (s.heldout) { series.push({ label: 'Held-out (CV)', color: VGA.maroon, dash: [4, 2] }); data.push(s.heldout); }
    if (s.own) { series.push({ label: 'Fitted alone', color: VGA.green }); data.push(s.own); }
    const rs = [{ label: 'Model − measured', color: VGA.navy }];
    const rd = [s.t_min, s.residual];
    if (s.residual_heldout) { rs.push({ label: 'Held-out − measured', color: VGA.maroon }); rd.push(s.residual_heldout); }
    if (s.residual_own) { rs.push({ label: 'Alone − measured', color: VGA.green }); rd.push(s.residual_own); }
    const want = s.inputs.filter((i) => i.key !== 'grade');
    const grade = s.inputs.find((i) => i.key === 'grade');
    const in1Series = want.map((i, k) => ({ label: i.label, color: [VGA.gray, VGA.teal, VGA.navy][k + (want.length === 1 ? 2 : 0)] || VGA.green, width: i.key === 'gap' ? 2 : 1, format: i.format }));
    // every strip in place before any chart measures its box
    const badKey = [...(s.bad.some((b) => !b.auto) ? [['flagged as bad data', VGA.gray, 'hatch']] : []),
      ...(s.bad.some((b) => b.auto) ? [['found automatically', VGA.maroon, 'hatch auto']] : [])];
    clear(hrStrip.head, h('span', { class: 'm-plottitle' }, 'Heart rate, bpm'), keys([...series.map(keyOf), ...badKey]));
    clear(resStrip.head, h('span', { class: 'm-plottitle' }, 'Error, bpm'), rs.length > 1 ? keys(rs.map(keyOf)) : null);
    const in1 = strip('m-s-in', plotBox('m-in'));
    clear(in1.head, want.length === 1 ? h('span', { class: 'm-plottitle' }, want[0].label) : keys(in1Series.map(keyOf)));
    const in2 = grade ? strip('m-s-grade', plotBox('m-in')) : null;
    // where the map labels put the run, as the fit models it, in a thin band under the grade
    const ribbon = (s.surface_band || []).map(([a, b, k, assumed]) => [a, b, SURFACE_COLOURS[k], assumed]);
    const bandKey = ribbon.length ? h('span', { class: 'm-surfkey', title: SURFACE_TIP },
      keys([...Object.entries(SURFACE_COLOURS).map(([k, c]) => [k, c, 'ribbon']), ['not on the map', VGA.gray, 'ribbon thin']])) : null;
    if (in2) clear(in2.head, h('span', { class: 'm-plottitle' }, grade.label), bandKey);
    else {
      charts.get('in2')?.destroy();
      charts.delete('in2');
    }
    clear(inBox, in1.el, in2?.el);

    // a drag on any of them selects a stretch, offering to zoom to it or flag it
    const common = { group: SESSION_GROUP, spans: s.bad.map((b) => (b.auto ? [b.from_min, b.to_min, VGA.maroon] : [b.from_min, b.to_min])), onSelect: pickStretch };
    const x = { format: s.t_format, bare: true };
    const bottom = { label: 'minutes', format: s.t_format };
    draw('hr', hrBox, { ...common, series, data, x, y: { format: s.hr_format } });
    rs.push({ label: 'zero', color: VGA.gray, dash: [2, 2], tip: false });
    rd.push(s.t_min.map(() => 0));
    // the short strips label at least three round values
    draw('res', resBox, { ...common, series: rs, data: rd, x, y: { format: s.residual_format, minTicks: 3 } });
    draw('in1', in1.el.lastChild, { ...common, series: in1Series, data: [s.t_min, ...want.map((i) => i.values)], x: grade ? x : bottom, y: { minTicks: 3, ...s.inputs_axis } });
    if (in2) draw('in2', in2.el.lastChild, { ...common, ribbon, series: [{ label: grade.label, color: VGA.olive, format: grade.format }], data: [s.t_min, grade.values], x: bottom, y: { minTicks: 3 } });
    if (pendingZoom?.aid === aid) {
      const z = pendingZoom;
      pendingZoom = null;
      charts.get('hr').zoomTo(z.from, z.to);
    }
  }

  // Open a session in the Sessions view, zoomed to [from, to] minutes.
  let pendingZoom = null;
  function openSessionAt(aid, from, to) {
    pendingZoom = { aid, from, to };
    openSession(aid);
  }

  // ---- stretches flagged as bad data ----
  let lastUp = null; // where the last drag ended: the menu opens there
  document.addEventListener('mouseup', (ev) => { lastUp = { x: ev.clientX, y: ev.clientY }; }, true);
  const clearSelections = () => SESSION_CHARTS.forEach((k) => charts.get(k)?.clearSelect());

  function pickStretch(x0, x1) {
    const s = shown;
    if (x0 == null || !s?.t_min.length) return;
    const lo = Math.max(x0, s.t_min[0]), hi = Math.min(x1, s.t_min[s.t_min.length - 1]);
    if (!(hi > lo)) return clearSelections();
    const range = `${fmtValue(lo, s.t_format)}–${fmtValue(hi, s.t_format)}`;
    const at = lastUp || { x: innerWidth / 2, y: innerHeight / 2 };
    popupMenu(at.x, at.y, [
      { label: `Zoom to ${range}`, onClick: () => charts.get('hr')?.zoomTo(lo, hi) },
      { label: 'Flag as bad data…', onClick: () => flagStretch(s, lo, hi, range) },
    ], { onClose: clearSelections });
  }

  async function flagStretch(s, lo, hi, range) {
    const reason = h('input', { type: 'text', class: 'wide', placeholder: 'strap dropout, GPS under trees, …' });
    const v = await dialog({
      title: 'Flag as bad data',
      body: h('div', {},
        h('p', { class: 'm-dlgtext' }, `Leave ${range} of this session out of every fit made from now on. Fits already made keep what they used until you refit.`),
        h('div', { class: 'field-row-stacked' }, h('label', {}, 'Reason (optional)'), reason)),
      buttons: [{ label: 'Flag', value: true, default: true }, { label: 'Cancel', value: false }],
    }).result;
    if (v !== true) return;
    await setBad(s, [...s.bad.filter((b) => !b.auto), { from: lo * 60, to: hi * 60, reason: reason.value.trim() }]);
  }

  async function setBad(s, bad) {
    await ctx.api.patch(ctx.p(`/activities/${s.id}`), { bad: bad.map(({ from, to, reason }) => ({ from, to, reason })) });
    perfFor = null;
    await refreshActivities();
    if (views.current() === 'sessions') await renderView();
  }

  // Flagged stretches can be removed; those found automatically (values no person produces) cannot.
  function drawBadList(s) {
    const manual = s.bad.filter((b) => !b.auto);
    const rows = s.bad.map((b) => h('tr', { class: b.auto ? 'm-badauto' : null },
      h('td', { class: 'm-badrange' }, h('i', { class: 'm-badmark' + (b.auto ? ' auto' : '') }), ` ${b.range_str}`, h('span', { class: 'muted' }, ` (${b.length_str})`),
        b.auto ? h('div', { class: 'm-badreason' }, `automatic: ${b.reason}`) : b.reason ? h('div', { class: 'm-badreason' }, b.reason) : null),
      h('td', {}, b.auto ? null : h('button', { type: 'button', class: 'm-badremove', title: 'Use this stretch again in fits made from now on', onclick: () => setBad(s, manual.filter((x) => x !== b)) }, 'Remove'))));
    clear(sessBad, h('fieldset', {}, h('legend', {}, 'Flagged as bad data'),
      rows.length ? h('table', { class: 'm-badlist' }, h('tbody', {}, rows)) : h('p', { class: 'muted m-badnone' }, 'Nothing flagged.'),
      ctx.phone ? null : h('p', { class: 'm-note' }, 'Drag across a plot to select a stretch, then zoom to it or flag it. Double-click a plot to see all of it.')));
  }

  // The y range of a chart of estimates with whiskers: every estimate and trend, and each whisker as far as four
  // typical (median) half-widths from its estimate, so that one poorly determined session does not flatten the rest.
  function whiskerRange(seriesList, level) {
    const half = [];
    for (const s of seriesList) s.value.forEach((v, j) => { if (v != null && s[`lo${level}`][j] != null) half.push((s[`hi${level}`][j] - s[`lo${level}`][j]) / 2); });
    if (!half.length) return undefined;
    const reach = 4 * half.sort((a, b) => a - b)[Math.floor(half.length / 2)];
    let lo = Infinity, hi = -Infinity;
    for (const s of seriesList) {
      s.value.forEach((v, j) => {
        if (v == null) return;
        lo = Math.min(lo, v, Math.max(s[`lo${level}`][j] ?? v, v - reach));
        hi = Math.max(hi, v, Math.min(s[`hi${level}`][j] ?? v, v + reach));
      });
      for (const v of s.trend?.mid || []) if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
    }
    const pad = 0.06 * (hi - lo || 1);
    return [lo - pad, hi + pad];
  }

  // ---- Trends ----
  async function renderTrends(panel, token) {
    const tauIn = h('input', { type: 'text', value: st.tau, class: 'm-num', 'aria-label': 'Trend bandwidth' });
    const apply = () => { st.tau = tauIn.value.trim() || 'auto'; keep(); renderView(); };
    tauIn.addEventListener('change', apply);
    const t = await ctx.api.get(ctx.p(`/fits/${fitId}/trends?tau=${encodeURIComponent(st.tau)}`));
    if (token !== viewToken) return;
    const parts = [rangeBar()];
    const r = t.rolling;
    if (r) {
      const list = st.raw ? r.params : r.derived;
      if (!list.some((q) => q.key === st.quantity)) st.quantity = list[0]?.key;
      const qSel = h('select', {}, list.map((q) => h('option', { value: q.key }, q.label + (st.raw ? ` (${q.key})` : ''))));
      qSel.value = st.quantity;
      qSel.addEventListener('change', () => { st.quantity = qSel.value; keep(); renderView(); });
      const lvl = h('select', {}, h('option', { value: '68' }, '68 % band'), h('option', { value: '95' }, '95 % band'), h('option', { value: 'both' }, 'Both bands'));
      lvl.value = st.level;
      lvl.addEventListener('change', () => { st.level = lvl.value; keep(); renderView(); });
      const box = plotBox('m-roll m-fill');
      const q = list.find((x) => x.key === st.quantity);
      const pc = st.raw && q?.color; // a raw parameter is drawn in its own colour
      parts.push(h('div', { class: 'toolbar' }, h('label', {}, 'Rolling '), qSel, lvl,
        check('raw', 'Raw parameters', { onchange: () => renderView() }), h('span', { class: 'm-grow' }),
        keys([['window estimate', pc || VGA.black], ['68 % band', pc || VGA.navy, 'band68'], ['95 % band', pc || VGA.navy, 'band95']])), box,
      h('p', { class: 'm-note' }, r.note));
      if (q) {
        const b = { ...q };
        if (st.level === '68') b.lo95 = b.hi95 = null;
        if (st.level === '95') b.lo68 = b.hi68 = null;
        const ch = banded(r.x, q.mid, b, pc || VGA.navy, q.label, pc || VGA.black);
        ch.series[0].label = q.label;
        ch.whiskers = [{ mid: 1 }];
        setTimeout(() => draw('roll', box, { ...ch, group: TREND_GROUP, onZoom: trendZoomed, x: { time: true, format: t.x_format }, y: { label: q.unit || q.key, format: q.format } }));
      }
    }
    // each session's own fit: a square per session with its interval as a whisker, and the smoothed trend
    const ru = t.runs;
    let drawRuns = null;
    if (ru) {
      const list = st.runRaw || !ru.derived.length ? ru.params : ru.derived;
      if (!list.some((q) => q.key === st.runQuantity)) st.runQuantity = list[0]?.key;
      const qSel = h('select', { 'aria-label': 'Quantity by session' }, list.map((q) => h('option', { value: q.key }, q.label + (st.runRaw ? ` (${q.key})` : ''))));
      qSel.value = st.runQuantity;
      qSel.addEventListener('change', () => { st.runQuantity = qSel.value; keep(); renderView(); });
      const lvl = h('select', { 'aria-label': 'Interval by session' }, h('option', { value: '68' }, '68 % interval'), h('option', { value: '95' }, '95 % interval'), h('option', { value: 'both' }, 'Both'));
      lvl.value = st.level;
      lvl.addEventListener('change', () => { st.level = lvl.value; keep(); renderView(); });
      const q = list.find((x) => x.key === st.runQuantity);
      const looks = (q?.series || []).map((s) => (s.surface ? SURFACE_LOOK[s.surface] : [(st.runRaw && q.color) || VGA.black, VGA.navy, VGA.black]));
      const box = plotBox('m-runs m-fill');
      parts.push(h('div', { class: 'toolbar' }, h('label', {}, 'Session by session '), qSel, lvl,
        check('runRaw', 'Raw parameters', { onchange: () => renderView() }), h('span', { class: 'm-grow' }),
        keys((q?.series || []).map((s, i) => [`${s.surface || 'session'}, fitted alone`, looks[i][0], 'dot']))), box,
      h('p', { class: 'm-note' }, ru.note));
      if (q) {
        const series = [], data = [ru.x], bands = [], whiskers = [];
        const levels = st.level === 'both' ? ['95', '68'] : [st.level];
        q.series.forEach((s, i) => {
          const [dot, band, line] = looks[i];
          const notes = s.value.map((v, j) => (v == null || s.lo68[j] == null ? null
            : levels.map((lv) => `${lv} %: ${fmtValue(s[`lo${lv}`][j], q.format)} to ${fmtValue(s[`hi${lv}`][j], q.format)}`).join('; ')));
          series.push({ label: q.series.length > 1 ? `${s.label}, alone` : 'Fitted alone', color: dot, line: false, notes });
          data.push(s.value);
          const mid = data.length - 1;
          for (const lv of levels) {
            series.push({ label: `${lv} % low`, color: dot, line: false, tip: false }, { label: `${lv} % high`, color: dot, line: false, tip: false });
            data.push(s[`lo${lv}`], s[`hi${lv}`]);
            whiskers.push({ mid, lo: data.length - 2, hi: data.length - 1, color: dot });
          }
          if (!s.trend) return;
          const b = banded(ru.x, s.trend.mid, s.trend, band, q.series.length > 1 ? `${s.label} trend` : 'Trend', line);
          const off = data.length - 1;
          series.push(...b.series);
          data.push(...b.data.slice(1));
          for (const bd of b.bands) bands.push({ ...bd, lower: bd.lower + off, upper: bd.upper + off, of: bd.of + off });
        });
        drawRuns = () => draw('runs', box, { series, data, bands, whiskers, group: TREND_GROUP, onZoom: trendZoomed, x: { time: true, format: t.x_format },
          y: { label: q.unit || q.key, format: q.format, range: whiskerRange(q.series, levels[0]) } });
      }
    }
    // a joint fit's surfaces apart, each with its own trend; any other fit's sessions together
    const sf = t.surfaces;
    const groups = sf ? sf.series.map((s) => ({ ...s, look: SURFACE_LOOK[s.surface] }))
      : [{ label: 'Session', h: t.baselines.h, trend: t.trend, look: [t.colors.h, VGA.navy, VGA.black] }];
    const keyItems = sf ? groups.flatMap((g) => [[`${g.surface} baseline`, g.look[0], 'dot'],
      ...(g.trend ? [[`${g.surface} trend`, g.look[2]], ['68 %', g.look[1], 'band68'], ['95 %', g.look[1], 'band95']] : [])])
      : [['session baseline', t.colors.h, 'dot'], ['trend', VGA.black], ['68 %', VGA.navy, 'band68'], ['95 %', VGA.navy, 'band95']];
    const summary = (tr, lead) => `${lead} ${tr.tau_str}; scatter ${tr.scatter_str}; forecast for today ${tr.forecast_str}. `;
    const bbox = plotBox('m-base m-fill');
    parts.push(h('div', { class: 'toolbar' }, h('label', {}, 'Baselines and trend; bandwidth '), tauIn,
      h('label', {}, ' days or “auto” '), button('Apply', apply), button('Auto', () => { tauIn.value = 'auto'; apply(); }), h('span', { class: 'm-grow' }),
      keys(keyItems)),
    bbox,
    h('p', { class: 'm-note' }, sf ? groups.map((g) => `${g.label}: ${g.trend ? summary(g.trend, 'timescale') : `${g.note}. `}`).join('')
      : t.trend ? summary(t.trend, 'Timescale') : '', t.trend_note));
    clear(panel, parts);
    // baselines as points at session times, each trend at the same times
    const x = sf ? sf.x : t.baselines.x;
    const series = [];
    const data = [x];
    const bands = [];
    const whiskers = [];
    for (const g of groups) {
      series.push({ label: `${g.label} baseline`, color: g.look[0], line: false });
      data.push(g.h);
      whiskers.push({ mid: data.length - 1 });
      if (!g.trend) continue;
      const b = banded(x, g.trend.mid, g.trend, g.look[1], sf ? `${g.label} trend` : 'Trend', g.look[2]);
      const off = data.length - 1;
      series.push(...b.series);
      data.push(...b.data.slice(1));
      for (const bd of b.bands) bands.push({ ...bd, lower: bd.lower + off, upper: bd.upper + off, of: bd.of + off });
    }
    setTimeout(() => {
      drawRuns?.();
      draw('base', bbox, { series, data, bands, whiskers, group: TREND_GROUP, onZoom: trendZoomed, x: { time: true, format: t.x_format }, y: { label: 'bpm', format: t.y_format } });
      applyTrendRange();
    });
  }

  // The Trends charts' x range: From and Through here, independent of the fit's own dates; a drag-zoom fills them,
  // and clearing them or a double-click shows everything.
  const trendFromIn = h('input', { type: 'date', class: 'm-date', 'aria-label': 'Show from' });
  const trendThroughIn = h('input', { type: 'date', class: 'm-date', 'aria-label': 'Show through' });
  for (const [inp, k] of [[trendFromIn, 'trendFrom'], [trendThroughIn, 'trendThrough']]) {
    inp.addEventListener('change', () => { st[k] = inp.value; keep(); applyTrendRange(); });
  }
  const rangeBar = () => {
    trendFromIn.value = st.trendFrom;
    trendThroughIn.value = st.trendThrough;
    return h('div', { class: 'toolbar m-range' }, h('label', {}, 'Show from '), trendFromIn, h('label', {}, ' through '), trendThroughIn,
      button('All', () => { st.trendFrom = st.trendThrough = trendFromIn.value = trendThroughIn.value = ''; keep(); applyTrendRange(); }),
      ctx.phone ? null : h('span', { class: 'muted' }, ' drag on a chart to zoom, double-click for all'));
  };
  const dayStart = (d) => new Date(`${d}T00:00:00`).getTime() / 1000;
  const isoDay = (sec) => {
    const d = new Date(sec * 1000);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  };
  let settingRange = false;
  function applyTrendRange() {
    const c = charts.get('base') || charts.get('roll');
    if (!c) return;
    settingRange = true;
    try {
      if (!st.trendFrom && !st.trendThrough) return c.resetZoom();
      const [lo, hi] = c.xRange();
      c.zoomTo(st.trendFrom ? dayStart(st.trendFrom) : lo, st.trendThrough ? dayStart(st.trendThrough) + 86400 : hi);
    } finally {
      settingRange = false;
    }
  }
  function trendZoomed(x0, x1) {
    if (settingRange) return;
    st.trendFrom = x0 == null ? '' : isoDay(x0);
    st.trendThrough = x1 == null ? '' : isoDay(x1);
    trendFromIn.value = st.trendFrom;
    trendThroughIn.value = st.trendThrough;
    keep();
  }

  // ---- Grade curve ----
  async function renderCurve(panel, token) {
    const c = await ctx.api.get(ctx.p(`/fits/${fitId}/curve`)).catch((e) => ({ error: e.message }));
    if (token !== viewToken) return;
    if (c.error) {
      clear(panel, h('p', { class: 'm-empty' }, c.error));
      return;
    }
    const fBox = plotBox('m-curve m-fill');
    const mBox = plotBox('m-minutes');
    // a joint fit has a road and a trail curve, each published on its own; any other fit one curve
    const curves = c.curves ? Object.entries(c.curves) : [[null, c]];
    const look = { null: [VGA.black, VGA.navy, 'fitted'], road: [VGA.black, VGA.navy, 'road'], trail: [VGA.maroon, VGA.maroon, 'trail'] };
    const pub = c.published.map((p) => h('div', { class: 'm-row' }, `Published as “${p.name}”` + (p.curve ? ` (${p.curve} curve)` : ''),
      button('Set as current road', () => setCurve('road', p.id), { disabled: c.current.road === p.id }),
      button('Set as current trail', () => setCurve('trail', p.id), { disabled: c.current.trail === p.id }),
      c.current.road === p.id ? h('b', {}, ' current road') : null, c.current.trail === p.id ? h('b', {}, ' current trail') : null));
    const support = c.curves ? curves.map(([k, v]) => `${k} ${v.support_str}`).join('; ') : c.support_str;
    const keyItems = curves.flatMap(([k]) => [[look[k][2], look[k][0]], ['68 %', look[k][1], 'band68'], ['95 %', look[k][1], 'band95']]);
    clear(panel, h('div', { class: 'toolbar' }, curves.map(([k]) => button(k ? `Publish ${k} curve…` : 'Publish…', () => publishDialog(c, k))),
      h('span', { class: 'muted' }, ` Data cover ${support}.` + (c.form_str ? ` ${c.form_str}` : ''))),
      pub, plotHead('Grade factor', [...keyItems,
        ['Strava', VGA.gray, 'dash'], ['Garmin', VGA.teal, 'dash'], ['Minetti', VGA.olive, 'dash']], 'm-plothead m-h4'), fBox,
      h('h4', {}, 'Minutes of moving data per grade'), mBox, h('p', { class: 'm-note' }, c.estimator_str));
    const gg = c.comparators.grade;
    const at = (v, arr) => gg.map((g) => { const i = v.grade.indexOf(g); return i < 0 || arr == null ? null : arr[i]; });
    const b = { series: [], data: [gg], bands: [] };
    for (const [k, v] of curves) {
      const one = banded(gg, at(v, v.f), { lo68: at(v, v.lo68), hi68: at(v, v.hi68), lo95: at(v, v.lo95), hi95: at(v, v.hi95) },
        look[k][1], k ? `Fitted, ${k}` : 'Fitted', look[k][0]);
      const off = b.data.length - 1;
      b.series.push(...one.series);
      b.data.push(...one.data.slice(1));
      b.bands.push(...one.bands.map((bd) => ({ ...bd, lower: bd.lower + off, upper: bd.upper + off, of: bd.of + off })));
    }
    b.series.push({ label: 'Strava', color: VGA.gray, dash: [4, 3] }, { label: 'Garmin', color: VGA.teal, dash: [2, 2] }, { label: 'Minetti', color: VGA.olive, dash: [6, 2] });
    b.data.push(c.comparators.strava, c.comparators.garmin, c.comparators.minetti);
    const minutes = { series: curves.map(([k]) => ({ label: k ? `minutes, ${k}` : 'minutes', color: look[k][1], step: 'after' })),
      data: [gg, ...curves.map(([, v]) => at(v, v.minutes))] };
    setTimeout(() => {
      // both charts span exactly the grades with data; the server sets the limits
      draw('curve', fBox, { ...b, group: 'model-curve', x: { label: 'grade, %', range: c.x_range, format: c.x_format }, y: { label: 'factor', range: c.y_range, format: c.y_format } });
      draw('minutes', mBox, { ...minutes, group: 'model-curve', x: { label: 'grade, %', range: c.x_range, format: c.x_format }, y: { label: 'min', format: c.minutes_format } });
    });
  }

  async function setCurve(surface, cid) {
    await ctx.api.put(ctx.p('/curves/current'), { [surface]: cid });
    ctx.bus.emit('curves-changed');
  }

  async function publishDialog(c, curve = null) {
    const f = fits.find((x) => x.id === fitId);
    const name = h('input', { type: 'text', value: (f ? `${f.name}` : 'Fitted grade adjustment') + (curve ? `, ${curve} curve` : ''), class: 'wide' });
    const surface = h('select', {}, h('option', { value: '' }, '(none)'), h('option', { value: 'road' }, 'Road'), h('option', { value: 'trail' }, 'Trail'));
    surface.value = curve || c.surface || '';
    const id = `m-cur-${uid}`;
    const cur = h('input', { type: 'checkbox', id, checked: true });
    const v = await dialog({
      title: curve ? `Publish the ${curve} grade adjustment` : 'Publish grade adjustment',
      body: h('div', {},
        h('div', { class: 'field-row-stacked' }, h('label', {}, 'Name'), name),
        h('div', { class: 'field-row' }, h('label', {}, 'Surface '), surface),
        h('div', { class: 'field-row' }, cur, h('label', { for: id }, 'Make it the current grade adjustment for that surface'))),
      buttons: [{ label: 'Publish', value: true, default: true }, { label: 'Cancel', value: false }],
    }).result;
    if (v !== true) return;
    const r = await ctx.api.post(ctx.p(`/fits/${fitId}/publish`), { name: name.value, surface: surface.value || null, make_current: cur.checked, curve: curve || 'road' });
    ctx.status(`Published “${r.curve.name}”`);
    ctx.bus.emit('curves-changed');
  }

  // ---- Best efforts ----
  // Which sessions: all dates, the fit's date range, exactly the fit's sessions, or typed dates (editing a date
  // makes them custom); optionally a second set to compare.
  const sessSel = h('select', { 'aria-label': 'Sessions', title: "Fit's date range: the dates the selected fit covers, as a date filter only. "
    + 'The Surface choice still applies, and sessions in those dates that the fit left out are included.\n'
    + "Only the fit's sessions: exactly those it was fitted to, whatever their dates and surface." },
  EFFORT_SESSIONS.map(([v, l]) => h('option', { value: v }, l)));
  sessSel.addEventListener('change', () => {
    st.effSessions = sessSel.value;
    if (sessSel.value === 'all') st.effFrom = st.effThrough = '';
    keep();
    renderView();
  });
  const effMode = () => st.effSessions || (st.effFrom || st.effThrough ? 'custom' : 'all');
  const effFromIn = h('input', { type: 'date', class: 'm-date', 'aria-label': 'Sessions from' });
  const effThroughIn = h('input', { type: 'date', class: 'm-date', 'aria-label': 'Sessions through' });
  const cmpSel = h('select', { 'aria-label': 'Compare with' }, COMPARE.map(([v, l]) => h('option', { value: v }, l)));
  const cmpFromIn = h('input', { type: 'date', class: 'm-date', 'aria-label': 'Compare from' });
  const cmpThroughIn = h('input', { type: 'date', class: 'm-date', 'aria-label': 'Compare through' });
  const cmpDates = h('span', { class: 'm-cmpdates' }, cmpFromIn, h('label', {}, ' through '), cmpThroughIn);
  // runs of one surface; until chosen here, the selected fit's
  const surfSel = h('select', { 'aria-label': 'Surface' }, EFFORT_SURFACES.map(([v, l]) => h('option', { value: v }, l)));
  const surfBox = h('span', { class: 'm-effsurf' }, h('label', {}, 'Surface '), surfSel);
  // runs' pace: GAP, or TAP when the fit has a Tap (the server says why not, and answers in GAP)
  const effIn = gapTap('Pace', st.effIn, (v) => { st.effIn = v; keep(); renderView(); });
  const effInBox = h('span', { class: 'm-effin' }, h('label', {}, 'Pace '), effIn.el);
  for (const [inp, k] of [[surfSel, 'effSurface'], [cmpSel, 'effCmp'], [cmpFromIn, 'effCmpFrom'], [cmpThroughIn, 'effCmpThrough']]) {
    inp.addEventListener('change', () => { st[k] = inp.value; keep(); renderView(); });
  }
  for (const inp of [effFromIn, effThroughIn]) {
    inp.addEventListener('change', () => {
      [st.effSessions, st.effFrom, st.effThrough] = ['custom', effFromIn.value, effThroughIn.value];
      keep();
      renderView();
    });
  }
  const effortsBar = () => {
    const mode = effMode();
    sessSel.value = mode;
    if (mode === 'all' || mode === 'custom') {
      effFromIn.value = st.effFrom;
      effThroughIn.value = st.effThrough;
    }
    effFromIn.disabled = effThroughIn.disabled = surfSel.disabled = mode === 'fit';
    const ride = fits.find((f) => f.id === fitId)?.sport === 'ride';
    cmpSel.querySelector('option[value=all]').textContent = ride ? 'all rides' : 'all runs of this surface';
    cmpSel.value = st.effCmp;
    cmpFromIn.value = st.effCmpFrom;
    cmpThroughIn.value = st.effCmpThrough;
    cmpDates.hidden = st.effCmp !== 'dates';
    surfBox.hidden = fits.find((f) => f.id === fitId)?.sport !== 'run';
    if (st.effSurface) surfSel.value = st.effSurface;
    const capBox = check('effCap', 'Capability estimate', { onchange: () => renderView() });
    capBox.hidden = effInBox.hidden = surfBox.hidden; // runs only
    return h('div', { class: 'toolbar m-range' }, surfBox, effInBox, h('label', {}, 'Sessions '), sessSel,
      h('span', { class: 'm-effdates' }, effFromIn, h('label', {}, '–'), effThroughIn), // so later labels are not greyed with them
      h('label', { class: 'm-cmplabel' }, 'Compare with '), cmpSel, cmpDates,
      check('effMono', 'Monotone', { onchange: () => renderView() }), capBox);
  };
  // per range: the main curve with bands, its points naming their sessions (the monotone curve, or the observed one
  // when Monotone is off), and with the monotone one the observed curve thin and dotted
  const LINE_STYLE = [{ color: VGA.black, band: VGA.navy, width: 3 }, { color: VGA.maroon, band: VGA.maroon, width: 1 }];
  const CAP_STYLE = { color: VGA.teal, beyond: VGA.silver, dash: [6, 4] };

  // The capability estimate: solid where tested, dashed elsewhere, its band lighter past the longest run. Its
  // value and band show at the cursor from an undrawn series.
  function addCapability(m, cap) {
    const reg = cap.regime;
    const tested = (i) => reg[i] === 'tested';
    const inRange = (i) => tested(i) || reg[i] === 'untested';
    let lastIn = -1;
    reg.forEach((r, i) => { if (inRange(i)) lastIn = i; });
    const only = (ys, keep) => ys.map((v, i) => (keep(i) ? v : null));
    m.series.push({ label: cap.label, color: CAP_STYLE.color, line: false });
    m.data.push(cap.y);
    const at = m.data.length - 1;
    const band = (keep, color) => {
      for (const level of ['95', '68']) {
        m.series.push({ label: `${level} % low`, color, line: false }, { label: `${level} % high`, color, line: false });
        m.data.push(only(cap[`lo${level}`], keep), only(cap[`hi${level}`], keep));
        m.bands.push({ lower: m.data.length - 2, upper: m.data.length - 1, level: Number(level), color, of: at });
      }
    };
    band(inRange, CAP_STYLE.color);
    band((i) => reg[i] === 'beyond' || i === lastIn, CAP_STYLE.beyond); // joined to the first at the longest run
    // the dashes reach into the tested points either side, so the two pieces join
    const dashed = (i) => reg[i] && (!tested(i) || [i - 1, i + 1].some((j) => reg[j] && !tested(j)));
    m.series.push({ label: `${cap.label}, tested`, color: CAP_STYLE.color, width: 2, tip: false },
      { label: `${cap.label}, untested`, color: CAP_STYLE.color, width: 2, dash: CAP_STYLE.dash, tip: false });
    m.data.push(only(cap.y, tested), only(cap.y, dashed));
    m.items.push([cap.label, CAP_STYLE.color], ['untested', CAP_STYLE.color, 'dash'], ['68 %', CAP_STYLE.color, 'band68'],
      ['95 %', CAP_STYLE.color, 'band95'], [cap.beyond, CAP_STYLE.beyond, 'band68'], [cap.anchor.note, CAP_STYLE.color, 'dot']);
  }

  async function renderEfforts(panel, token) {
    const bar = effortsBar();
    if (!panel.querySelector('.m-eff')) clear(panel, bar, h('p', { class: 'muted' }, 'Finding the best efforts…'));
    else panel.replaceChild(bar, panel.firstChild);
    const q = effortsQuery();
    const e = await ctx.api.get(ctx.p(`/fits/${fitId}/efforts?${q}`), { quiet: true }).catch((err) => ({ error: err.message }));
    if (token !== viewToken) return;
    if (e.in_force?.surface) surfSel.value = e.in_force.surface;
    if (e.mode) effIn.set(e.mode, e.tap_why);
    if (e.in_force && (effMode() === 'range' || effMode() === 'fit')) {
      // the dates in force, from the selected fit
      effFromIn.value = e.in_force.from || '';
      effThroughIn.value = e.in_force.through || '';
    }
    if (e.error || !e.x.length) {
      clear(panel, bar, h('p', { class: e.error ? 'error-text' : 'm-empty' }, e.error || 'No sessions in this range.'));
      return;
    }
    // a click on a line opens the session that set the point
    const build = (mainYs, observed, banded) => {
      const series = [], data = [e.x], bands = [], items = [], lineOf = {};
      e.lines.forEach((ln, li) => {
        const sty = LINE_STYLE[li];
        series.push({ label: ln.label, color: sty.color, width: sty.width, notes: ln.notes });
        data.push(mainYs[li]);
        const at = data.length - 1;
        lineOf[at] = ln;
        items.push([ln.label, sty.color]);
        if (!banded) return;
        for (const level of ['95', '68']) {
          if (!ln[`lo${level}`]) continue;
          series.push({ label: `${level} % low`, color: sty.band, line: false }, { label: `${level} % high`, color: sty.band, line: false });
          data.push(ln[`lo${level}`], ln[`hi${level}`]);
          bands.push({ lower: data.length - 2, upper: data.length - 1, level: Number(level), color: sty.band, of: at });
        }
        if (ln.bands) items.push(['68 %', sty.band, 'band68'], ['95 %', sty.band, 'band95']);
      });
      e.lines.forEach((ln, li) => {
        if (!ln.observed) return; // the monotone curve is off: the observed one is the main line
        const sty = LINE_STYLE[li];
        series.push({ label: ln.observed.label, color: sty.color, width: 1, dash: [1, 2] });
        data.push(observed[li]);
        items.push([ln.observed.label, sty.color, 'dash']);
      });
      return { series, data, bands, items, lineOf };
    };
    const pick = (lineOf) => (i, k) => {
      const ln = lineOf[k];
      if (ln?.aid[i]) openSessionAt(ln.aid[i], ln.from_min[i], ln.to_min[i]);
    };
    const x = { label: 'duration', log: true, ticks: e.x_ticks, range: e.x_range, format: e.x_format };
    const main = build(e.lines.map((ln) => ln.y), e.lines.map((ln) => ln.observed?.y), true);
    if (e.capability) addCapability(main, e.capability);
    const box = plotBox('m-eff m-fill');
    const plots = [plotHead(e.title, main.items, 'm-plothead m-h4'), box];
    // the fit's sessions that are no longer usable, said under the toolbar
    const top = [bar, e.sessions_note ? h('p', { class: 'm-note m-efflost' }, e.sessions_note) : null];
    // the runs' wide table goes under the plot; the rides' narrow one beside it, in a folding column
    if (!e.table) clear(panel, top, plots, h('p', { class: 'm-note' }, e.note));
    else if (e.sport !== 'ride') clear(panel, top, plots, effortsTable(e.table, q, false), h('p', { class: 'm-note' }, e.note));
    else {
      const open = st.effTable !== false;
      const handle = h('button', { type: 'button', class: 'pane-handle vertical m-sidehandle', title: open ? 'Hide the table' : 'Show the table',
        onclick: () => { st.effTable = !open; keep(); renderView(); } }, open ? '▶' : '◀');
      clear(panel, top, h('div', { class: 'm-effpane' + (open ? '' : ' m-side-folded') }, h('div', { class: 'm-effplots' }, plots), handle,
        open ? h('div', { class: 'm-effside' }, effortsTable(e.table, q, true)) : null), h('p', { class: 'm-note' }, e.note));
    }
    setTimeout(() => {
      draw('efforts', box, { ...main, group: EFFORT_GROUP, onPick: pick(main.lineOf), x,
        y: { label: e.y_label, format: e.y_format, invert: e.y_invert, ticks: e.y_ticks || undefined, range: e.y_range || undefined } });
    });
  }

  const effortsQuery = () => new URLSearchParams({ mode: st.effIn, sessions: effMode(), monotone: st.effMono ? 'true' : 'false', capability: st.effCap ? 'true' : 'false', surface: st.effSurface, from: st.effFrom, through: st.effThrough, compare: st.effCmp, cmp_from: st.effCmpFrom, cmp_through: st.effCmpThrough });

  // The table from the monotone curve; a row opens the session that set it. Under a plot it folds under its
  // heading; in a side column the column folds instead.
  function effortsTable(t, q, side) {
    const open = side || st.effTable !== false;
    const fold = side ? null : h('button', { type: 'button', class: 'm-fold', title: open ? 'Hide the table' : 'Show the table',
      onclick: () => { st.effTable = !open; keep(); renderView(); } }, open ? '▼' : '▶');
    const head = h('div', { class: 'm-plothead m-h4 m-efftablehead' }, h('span', { class: 'm-plottitle' }, fold, fold ? ' ' : null, t.title),
      button('Save CSV…', () => saveEffortsCsv(q)));
    if (!open) return head;
    const rows = t.rows.map((r) => h('tr', { class: r.aid ? 'm-pickable' : 'm-uncovered', title: r.aid ? 'Open the session that set it' : null,
      onclick: () => r.aid && openSessionAt(r.aid, r.from_min, r.to_min) },
    t.columns.map((c) => h('td', { class: c.num ? 'num' : null }, r[c.key] ?? ''))));
    return h('div', { class: 'm-efftablebox' }, head,
      h('div', { class: 'sunken-panel m-tbl m-efftable' }, h('table', {},
        h('thead', {}, h('tr', {}, t.columns.map((c) => h('th', { class: c.num ? 'num' : null }, c.title)))), h('tbody', {}, rows))),
      h('p', { class: 'm-note' }, t.note));
  }

  async function saveEffortsCsv(q) {
    let r;
    try {
      r = await fetch(ctx.api.url(ctx.p(`/fits/${fitId}/efforts.csv?${q}`)));
    } catch {
      return messageBox("Cannot reach the Mike's App server.", { title: 'Save CSV', icon: 'error' });
    }
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      return messageBox(j.error || `${r.status} ${r.statusText}`, { title: 'Save CSV', icon: 'error' });
    }
    const m = /filename\*=utf-8''([^;]+)/i.exec(r.headers.get('Content-Disposition') || '');
    saveBlob(await r.blob(), m ? decodeURIComponent(m[1]) : 'best efforts.csv');
  }

  // ---- Calibration ----
  async function renderCalibration(panel, token) {
    const c = await ctx.api.get(ctx.p(`/fits/${fitId}/calibration?tau=${encodeURIComponent(st.tau)}`));
    if (token !== viewToken) return;
    const zBox = plotBox('m-z m-fill');
    const fc = c.forecasts;
    // a joint fit's sessions each on its own surface's trend, coloured by surface
    const zs = c.trend?.surfaces?.map((s) => ({ ...s, label: `z, ${s.surface}`, color: SURFACE_LOOK[s.surface][0] }))
      || [{ label: 'z', z: c.trend?.z, color: VGA.navy }];
    clear(panel,
      h('h4', {}, 'Baseline trend: one-step-ahead forecasts of each session'),
      c.trend ? [kv([{ label: 'z-score spread', value: c.trend.z_sd_str }, { label: 'Coverage', value: c.trend.coverage_str },
        { label: 'Timescale', value: c.trend.tau_str }]),
      c.trend.surfaces ? h('div', { class: 'toolbar' }, keys(zs.map((s) => [s.surface, s.color, 'dot']))) : null, zBox] : h('p', { class: 'muted' }, c.note),
      h('h4', {}, 'Recorded forecast errors of new sessions (out-of-sample)'),
      fc.length ? simpleTable([{ key: 'date_str', title: 'Date' }, { key: 'baseline_str', title: 'Baseline', num: 1, color: c.colors.h },
        { key: 'baseline_forecast_str', title: 'Forecast', num: 1 }, { key: 'z_str', title: 'z', num: 1 },
        { key: 'rms_forecast_str', title: 'HR RMS (forecast)', num: 1 }, { key: 'mean_forecast_str', title: 'Mean', num: 1 },
        { key: 'rms_fitted_str', title: 'HR RMS (own baseline)', num: 1 }], fc)
        : h('p', { class: 'muted' }, 'None yet. Each run or ride imported or synced while a fit is current gets one, before any fit uses it.'));
    if (c.trend) {
      const x = c.trend.x;
      setTimeout(() => draw('z', zBox, {
        series: [...zs.map((s) => ({ label: s.label, color: s.color, line: false })),
          { label: '+1', color: VGA.gray, dash: [2, 2], tip: false }, { label: '−1', color: VGA.gray, dash: [2, 2], tip: false }],
        data: [x, ...zs.map((s) => s.z), x.map(() => 1), x.map(() => -1)], whiskers: zs.map((s, i) => ({ mid: i + 1 })),
        x: { time: true, format: c.x_format }, y: { label: 'z', format: c.y_format },
      }));
    }
  }

  // ---- importing and syncing ---------------------------------------------------------------------------
  async function importDialog() {
    const file = h('input', { type: 'file', multiple: true, accept: '.fit,.FIT,.zip' });
    const v = await dialog({
      title: 'Import FIT files',
      body: h('div', { class: 'field-row-stacked' }, h('label', {}, 'FIT files, or zips of them as Garmin Connect exports them:'), file),
      buttons: [{ label: 'Import', value: true, default: true }, { label: 'Cancel', value: false }],
    }).result;
    if (v !== true || !file.files.length) return;
    const files = [...file.files];
    const out = { added: [], skipped: [], forecasts: [], refit: null, grow: null };
    // several files per request, so the server decodes them in parallel; batches keep the progress line moving
    const BATCH = 16;
    for (let i = 0; i < files.length; i += BATCH) {
      const batch = files.slice(i, i + BATCH);
      ctx.status(`Importing ${i + 1}–${i + batch.length} of ${files.length}…`);
      const r = await ctx.api.upload(ctx.p('/activities'), { files: batch });
      out.added.push(...r.added);
      out.skipped.push(...r.skipped);
      out.forecasts.push(...r.forecasts);
      if (r.refit) out.refit = mergeRefits(out.refit, r.refit);
      if (r.grow) out.grow = { ...(out.grow || {}), ...r.grow };
      followPlaces(ctx, r.places_job); // the server looks up new starts once the user has agreed to that
      out.ask_places ||= r.ask_places; // or, the first time, the message asks
      followSurfaces(ctx, r.surfaces_job); // new trail runs are labelled road or trail, likewise
      out.ask_surfaces ||= r.ask_surfaces;
    }
    ctx.status(`Imported ${out.added.length} of ${files.length}`);
    await refreshActivities();
    await arrived(out);
  }

  // Report what arrived and offer, never force, to fit the current fit again with it: a refit of its newest
  // window, or for a fit made from ticked sessions, the new ones added to it.
  async function arrived(out) {
    const n = out.count ?? out.added.length;
    const lines = [`${n} new ${n === 1 ? 'activity' : 'activities'}.`];
    for (const s of out.skipped.slice(0, 8)) lines.push(`Skipped ${s.name}: ${s.reason}`);
    if (out.skipped.length > 8) lines.push(`… and ${out.skipped.length - 8} more skipped.`);
    for (const f of out.forecasts) lines.push(`${f.date_str}: forecast HR error ${f.rms_forecast_str} RMS (baseline ${f.baseline_str}, forecast ${f.baseline_forecast_str})`);
    if (out.forecasts.length) refreshPerfLater();
    // the one-time questions whether to look up places and to download map tiles, in the first message only
    const asks = () => [placesQuestion(ctx, out.ask_places), surfacesQuestion(ctx, out.ask_surfaces)];
    if (!out.refit) return messageBox([lines.join('\n'), ...asks()], { title: 'Import' });
    for (const [sport, params] of Object.entries(out.refit)) {
      const q = refitQuestion({ [sport]: params }, out.grow);
      const ok = await confirmBox([`${lines.join('\n')}\n\n${q.text}`, ...asks()], { title: 'New sessions', ok: q.ok, cancel: 'Not now' });
      if (ok) await startFit('fit', params);
    }
  }

  const refreshPerfLater = () => { perfFor = null; };

  async function garminDialog() {
    const job = await garminSync(ctx);
    if (job) followJob(job);
  }

  ctx.bus.on('job-finished', async (job) => {
    if (!JOB_KINDS.has(job.kind)) return;
    if (job.status !== 'done' && job.status !== 'stopped') return;
    let res = null;
    try {
      res = await ctx.jobs.result(job.id);
    } catch {
      /* no result */
    }
    if (job.kind === 'garmin_sync') {
      await refreshActivities(); // the sync's message and refit offer are garmin.js's
      if (res?.forecasts?.length) perfFor = null;
    } else if (res?.fit_id) {
      perfFor = null;
      await refreshFits(res.fit_id);
    }
  });
  ctx.bus.on('layout', () => renderView());
  ctx.bus.on('curves-changed', () => views.current() === 'curve' && renderView());
  ctx.bus.on('settings-changed', () => refreshFits());
  ctx.bus.on('fits-changed', () => refreshFits()); // e.g. Profile > Delete all fits
  ctx.bus.on('places-changed', async () => {
    perfFor = null;
    await refreshActivities();
    if (views.current() === 'sessions') renderView();
  });
  // new map labels change how a fit with the trail offset models trail runs
  ctx.bus.on('surfaces-changed', () => {
    perfFor = null;
    if (views.current() === 'sessions') renderView();
  });

  // ---- start -----------------------------------------------------------------------------------------
  syncForm();
  noteChecked();
  const models = (await ctx.api.get('/models')).models;
  clear(modelSel, models.map((m) => h('option', { value: m.id, disabled: m.problems.length > 0, title: m.problems.join('\n') }, m.name)));
  modelSel.value = models.some((m) => m.id === st.model && !m.problems.length) ? st.model : 'builtin';
  await refreshActivities();
  ready = true;
  await refreshFits();
  if (st.view && st.view !== views.current()) views.select(st.view);
  for (const j of ctx.jobs.active()) if (JOB_KINDS.has(j.kind)) followJob(j);
}
