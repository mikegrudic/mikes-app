// Predict tab: a workout (typed, imported or saved) or a route with its saved pacing plan, a fit, a date and a
// baseline -> the HR forecast with stippled bands and a table per step. Every number comes from the server.

import { h, clear, load, save, debounce, dialog, confirmBox, promptBox, renderTable, gapTap } from './ui.js';
import { chart, VGA } from './chart.js';
import { openRoute } from './routes.js';

const SYNTAX = [
  ['10min easy', 'a duration, then an effort: easy, jog, recovery, threshold, rest'],
  ['5x', 'repeat the indented lines below it'],
  ['  3min @ 6:30/mi', 'a pace (runs), also /km'],
  ['  3min @ 5k', 'a race pace (runs): 3k, 5k, 10k'],
  ['  1:30 jog', 'a duration as m:ss, also h:mm:ss'],
  ['2mi @ 7:00/mi +4%', 'a distance (runs), with a treadmill grade'],
  ['8min @ 250W 90rpm', 'watts and cadence (rides)'],
  ['20min @ 88%', '% of FTP, or of threshold speed for runs'],
  ['10min @ 55% -> 75%', 'a ramp'],
];
const RACES = ['3k', '5k', '10k'];
const START = { run: '10min easy\n5x\n  3min @ 6:30/mi\n  90s jog\n10min easy\n', ride: '10min @ 50% -> 70%\n3x\n  8min @ 95%\n  4min @ 50%\n10min easy\n' };

let uid = 0;
const id = (s) => `pred-${s}-${++uid}`;

function radio(name, value, label, checked) {
  const input = h('input', { type: 'radio', name, value, id: id('r'), checked });
  return { input, el: [input, h('label', { for: input.id }, label)] };
}

function row(label, ...controls) {
  const first = controls.find((c) => c instanceof HTMLElement && /^(INPUT|SELECT|TEXTAREA)$/.test(c.tagName));
  if (first && !first.id) first.id = id('in');
  return h('div', { class: 'field-row pred-row' }, h('label', { class: 'pred-label', for: first?.id }, label), controls);
}

export function mount(el, ctx) {
  let source = load('predict-source', 'workout');
  let sport = load('predict-sport', 'run');
  let wid = null; // the saved workout being edited
  let settings = null;
  let lastResult = null;
  let parseSeq = 0;
  let predictSeq = 0;
  let previewChart = null;
  let compareChart = null;
  const resultCharts = [];

  // ---- source ----
  const srcName = id('src');
  const srcWorkout = radio(srcName, 'workout', 'Workout', source === 'workout');
  const srcRoute = radio(srcName, 'route', 'Route + plan', source === 'route');
  for (const r of [srcWorkout, srcRoute]) r.input.addEventListener('change', () => setSource(r.input.value));

  // ---- workout editor ----
  const savedSel = h('select', { class: 'pred-saved' });
  savedSel.addEventListener('change', () => openWorkout(savedSel.value || null));
  const btn = (label, onclick, title) => h('button', { type: 'button', onclick, title }, label);
  const newBtn = btn('New', () => newWorkout());
  const saveBtn = btn('Save', () => saveWorkout(false));
  const saveAsBtn = btn('Save as…', () => saveWorkout(true));
  const delBtn = btn('Delete', () => deleteWorkout());
  const importBtn = btn('Import…', () => importWorkout(), 'A Zwift workout (.zwo) or a FIT workout file (.fit)');

  const sportName = id('sport');
  const sportRun = radio(sportName, 'run', 'Run', sport === 'run');
  const sportRide = radio(sportName, 'ride', 'Ride', sport === 'ride');
  for (const r of [sportRun, sportRide]) r.input.addEventListener('change', () => {
    sport = r.input.value;
    save('predict-sport', sport);
    recordsRow.hidden = sport !== 'run';
    reparse();
    loadFits();
  });

  const gutter = h('div', { class: 'pred-gutter', 'aria-hidden': 'true' });
  const editor = h('textarea', { class: 'pred-text', spellcheck: false, autocomplete: 'off', wrap: 'off', rows: 10,
    'aria-label': 'Workout steps, one per line' });
  editor.value = load('predict-text', START[sport]);
  editor.addEventListener('input', () => {
    save('predict-text', editor.value);
    renderGutter([]);
    clear(warningList);
    reparse();
  });
  editor.addEventListener('scroll', () => (gutter.scrollTop = editor.scrollTop));
  editor.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Tab') return; // indent instead of leaving the box, so repeat blocks are easy to type
    ev.preventDefault();
    const { selectionStart: a, selectionEnd: b, value } = editor;
    editor.value = value.slice(0, a) + '  ' + value.slice(b);
    editor.selectionStart = editor.selectionEnd = a + 2;
    editor.dispatchEvent(new Event('input'));
  });
  const errorList = h('ul', { class: 'pred-errors' });
  const warningList = h('ul', { class: 'pred-warnings' });
  // the Best efforts curve a run workout's records are checked against; without the fit's Tap the server uses GAP
  let recordsIn = load('predict-records-in', 'gap');
  const recordsSwitch = gapTap('Records in', recordsIn, (v) => {
    recordsIn = v;
    save('predict-records-in', v);
    reparse();
    if (lastResult) predict();
  });
  const recordsRow = h('div', { class: 'field-row pred-row pred-records-in', hidden: sport !== 'run' },
    h('span', { class: 'pred-label' }, 'Records in'), recordsSwitch.el);
  const importNotes = h('div', { class: 'pred-notes', hidden: true });
  const previewPlot = h('div', { class: 'pred-preview-plot' });
  const previewHead = h('div', { class: 'strip-head' }, h('span', { class: 'pred-preview-label' }), h('span', { class: 'pred-totals' }));
  const preview = h('div', { class: 'pred-preview' }, previewHead, previewPlot);
  // the workout's best effort by duration against the all-time Best efforts of the chosen fit
  const comparePlot = h('div', { class: 'pred-compare-plot' });
  const compareHead = h('div', { class: 'strip-head' }, h('span', { class: 'pred-compare-title' }), h('span', { class: 'pred-compare-keys' }));
  const compare = h('div', { class: 'pred-compare', hidden: true }, compareHead, comparePlot);
  const syntax = h('details', { class: 'pred-syntax' }, h('summary', {}, 'Syntax'),
    h('table', { class: 'kv' }, h('tbody', {}, SYNTAX.map(([ex, what]) => h('tr', {}, h('th', {}, h('code', {}, ex)), h('td', {}, what))))));

  const workoutBox = h('fieldset', { class: 'pred-workout' }, h('legend', {}, 'Workout'),
    row('Saved', savedSel),
    h('div', { class: 'button-row pred-buttons' }, newBtn, saveBtn, saveAsBtn, delBtn, importBtn),
    h('div', { class: 'field-row pred-row' }, h('span', { class: 'pred-label' }, 'Sport'), sportRun.el, sportRide.el),
    h('div', { class: 'pred-editor' }, gutter, editor),
    errorList, recordsRow, warningList, importNotes, preview, compare, syntax);
  const useBtn = btn('Use on a route…', () => useOnRoute(ctx, editor.value, sport, load('route:' + ctx.pid) || routeSel.value),
    "Hold a route's Pacing Plan to this workout, step by step");
  workoutBox.insertBefore(h('div', { class: 'button-row pred-use' }, useBtn), errorList);

  // ---- route ----
  const routeSel = h('select', { class: 'pred-route' });
  routeSel.addEventListener('change', () => save('predict-route', routeSel.value));
  // a joint road + trail fit has a grade curve and a baseline trend per surface; workouts are road
  const surfaceSel = h('select', { class: 'pred-surface', 'aria-label': 'Surface' }, h('option', { value: 'road' }, 'Road'), h('option', { value: 'trail' }, 'Trail'));
  surfaceSel.addEventListener('change', () => refreshBaseline());
  const surfaceRow = row('Surface', surfaceSel);
  surfaceRow.hidden = true;
  const routeBox = h('fieldset', { class: 'pred-routebox' }, h('legend', {}, 'Route'), row('Route', routeSel), surfaceRow,
    h('p', { class: 'pred-hint' }, 'Paced with the plan settings last saved for the route on the Pacing Plan tab.'));
  let jointFits = new Set();

  // ---- prediction settings ----
  const fitSel = h('select', { class: 'pred-fit' });
  const fitMsg = h('p', { class: 'pred-hint pred-fit-msg' });
  const dateIn = h('input', { type: 'date', class: 'pred-date' });
  const baseName = id('base');
  const baseForecast = radio(baseName, 'forecast', 'Trend forecast', true);
  const baseManual = radio(baseName, 'manual', 'Manual', false);
  const baseValue = h('span', { class: 'pred-base-value' });
  const baseDetail = h('p', { class: 'pred-hint' });
  const manualIn = h('input', { type: 'number', min: 30, max: 200, step: 1, class: 'pred-num', 'aria-label': 'Baseline, bpm' });
  const outerCb = h('input', { type: 'checkbox', id: id('outer'), checked: load('predict-outer', false) });
  const predictBtn = h('button', { type: 'button', class: 'default pred-go' }, 'Predict');
  predictBtn.addEventListener('click', () => predict());
  fitSel.addEventListener('change', () => {
    refreshBaseline();
    reparse(); // the workout's records are checked against this fit's Best efforts
  });
  const surface = () => (source === 'route' && jointFits.has(fitSel.value) ? surfaceSel.value : 'road');
  dateIn.addEventListener('change', () => refreshBaseline());
  baseManual.input.addEventListener('change', () => manualIn.focus());
  manualIn.addEventListener('input', () => (baseManual.input.checked = true));
  outerCb.addEventListener('change', () => {
    save('predict-outer', outerCb.checked);
    if (lastResult) predict();
  });

  const predBox = h('fieldset', {}, h('legend', {}, 'Prediction'),
    row('Fit', fitSel), fitMsg,
    row('Date', dateIn),
    h('div', { class: 'field-row pred-row' }, h('span', { class: 'pred-label' }, 'Baseline'), baseForecast.el, baseValue),
    baseDetail,
    h('div', { class: 'field-row pred-row' }, h('span', { class: 'pred-label' }), baseManual.el, manualIn, h('span', {}, 'bpm')),
    h('div', { class: 'field-row' }, outerCb, h('label', { for: outerCb.id }, 'Outer band: add the fit’s held-out scatter')),
    h('div', { class: 'button-row pred-go-row' }, predictBtn));

  // ---- athlete settings ----
  const easyIn = h('input', { type: 'text', class: 'pred-pace', name: 'easy_pace', size: 6 });
  const recoveryIn = h('input', { type: 'text', class: 'pred-pace', name: 'recovery_pace', size: 6 });
  const thrIn = h('input', { type: 'text', class: 'pred-pace', name: 'threshold_pace', size: 6 });
  // empty: the server's default, shown as the placeholder
  const raceIns = RACES.map((k) => h('input', { type: 'text', class: 'pred-pace', name: `pace_${k}`, size: 6 }));
  const ftpIn = h('input', { type: 'number', class: 'pred-num', name: 'ftp_w', min: 50, max: 2000, step: 1 });
  const cadIn = h('input', { type: 'number', class: 'pred-num', name: 'cadence_rpm', min: 30, max: 200, step: 1 });
  const paceUnits = Array.from({ length: 3 + RACES.length }, () => h('span', { class: 'pred-unit' }));
  const settingsNote = h('p', { class: 'pred-hint' });
  const settingsErr = h('div', { class: 'error-text' });
  for (const input of [easyIn, recoveryIn, thrIn, ...raceIns, ftpIn, cadIn]) input.addEventListener('change', () => saveSettings());
  const settingsBox = h('fieldset', {}, h('legend', {}, 'Efforts'),
    row('Easy pace', easyIn, paceUnits[0]), row('Recovery pace', recoveryIn, paceUnits[1]), row('Threshold pace', thrIn, paceUnits[2]),
    RACES.map((k, i) => row(`${k} pace`, raceIns[i], paceUnits[3 + i])),
    row('FTP', ftpIn, h('span', { class: 'pred-unit' }, 'W')), row('Cadence', cadIn, h('span', { class: 'pred-unit' }, 'rpm')),
    settingsNote, settingsErr);

  // ---- result ----
  const resultHead = h('div', { class: 'pred-result-head' });
  const intensityHead = h('div', { class: 'strip-head' }, h('span', { class: 'pred-int-label' }));
  const intensityPlot = h('div', { class: 'pred-intensity-plot' });
  const hrHead = h('div', { class: 'strip-head' }, h('span', {}, 'Heart rate (bpm)'), h('span', { class: 'pred-keys' }));
  const hrPlot = h('div', { class: 'pred-hr-plot' });
  const recordKey = h('p', { class: 'pred-record-key', hidden: true }, h('span', { class: 'pred-key hatch' }, h('i')),
    'Hatched: windows that would break a record, listed under the workout. The tooltip names the record.');
  const excluded = h('p', { class: 'pred-excluded' });
  const thresholdIn = h('input', { type: 'number', class: 'pred-num', min: 60, max: 230, step: 1, value: load('predict-threshold', '') });
  const thresholdOut = h('span', { class: 'pred-threshold-out' });
  thresholdIn.addEventListener('change', () => {
    save('predict-threshold', thresholdIn.value);
    if (lastResult) predict();
  });
  const wholeOut = h('span', { class: 'pred-whole' });
  const notesEl = h('ul', { class: 'pred-result-notes' });
  const stepsEl = h('div', { class: 'pred-steps' });
  const resultError = h('div', { class: 'pred-result-error', hidden: true });
  const resultBody = h('div', { class: 'pred-result-body', hidden: true },
    resultHead,
    h('div', { class: 'strip pred-intensity' }, intensityHead, intensityPlot),
    h('div', { class: 'strip pred-hr' }, hrHead, hrPlot, recordKey),
    excluded,
    h('div', { class: 'field-row pred-row pred-threshold' }, h('label', { for: (thresholdIn.id = id('thr')) }, 'Time above'),
      thresholdIn, h('span', {}, 'bpm:'), thresholdOut, wholeOut),
    stepsEl, notesEl);
  const resultEmpty = h('div', { class: 'sunken-panel placeholder pred-empty' }, 'Choose a workout or a route, then Predict.');
  const result = h('div', { class: 'pred-result' }, resultError, resultEmpty, resultBody);

  const side = h('div', { class: 'pred-side' },
    h('fieldset', {}, h('legend', {}, 'Source'), h('div', { class: 'field-row' }, srcWorkout.el, srcRoute.el)),
    workoutBox, routeBox, predBox, settingsBox);
  const root = h('div', { class: 'predict' }, side, result);
  clear(el, root);

  // ---- behaviour ----
  function currentSport() {
    return source === 'route' ? 'run' : sport;
  }

  function setSource(s) {
    source = s;
    save('predict-source', s);
    workoutBox.hidden = s !== 'workout';
    routeBox.hidden = s !== 'route';
    loadFits();
    if (s === 'workout') reparse();
  }

  const recordsText = (records) => records.map((r) => r.text).join('; ');

  // errors in maroon, marked '!'; warnings (records the workout would break) in olive, marked '*' on every line
  // their windows cover
  function renderGutter(errors, warnings = []) {
    const n = Math.max(1, editor.value.split('\n').length);
    const bad = new Map(errors.map((e) => [e.line, e.message]));
    const warn = new Map();
    for (const w of warnings) for (const k of w.lines) warn.set(k, [...(warn.get(k) || []), w.text]);
    clear(gutter, Array.from({ length: n }, (_, i) => {
      const k = i + 1;
      if (bad.has(k)) return h('div', { class: 'bad', title: bad.get(k) }, '!' + k);
      if (warn.has(k)) return h('div', { class: 'warn', title: warn.get(k).join('\n') }, '*' + k);
      return h('div', {}, String(k));
    }));
    gutter.scrollTop = editor.scrollTop;
  }

  const reparse = debounce(async () => {
    if (source !== 'workout') return;
    const my = ++parseSeq;
    const fit = fitSel.dataset.sport === sport ? fitSel.value || null : null;
    let r;
    try {
      r = await ctx.api.post(ctx.p('/workouts/parse'), { sport, text: editor.value, fit, records_in: recordsIn }, { quiet: true });
    } catch (e) {
      if (my === parseSeq) {
        clear(errorList, h('li', {}, e.message));
        clear(warningList);
      }
      return;
    }
    if (my !== parseSeq) return;
    renderGutter(r.errors, r.warnings);
    clear(errorList, r.errors.map((e) => h('li', {}, e.line ? h('b', {}, `Line ${e.line}: `) : null, e.message)));
    clear(warningList, r.warnings.map((w) => h('li', {}, h('b', {}, '*'), ' ', w.text)));
    warningList.title = r.records_note || '';
    if (r.records_in) recordsSwitch.set(r.records_in, r.records_tap_why);
    editor.classList.toggle('has-errors', !r.ok);
    previewChart?.destroy();
    previewChart = null;
    preview.hidden = !r.ok;
    drawCompare(r.ok ? r.compared : null);
    if (!r.ok) return;
    previewHead.firstChild.textContent = r.intensity.label;
    previewHead.lastChild.textContent = `${r.totals.duration_str}${r.totals.distance_str ? ' · ' + r.totals.distance_str : ''} · ${r.steps.length} steps`;
    previewChart = chart(previewPlot, {
      height: ctx.phone ? 64 : 70,
      zoom: true,
      series: [{ label: r.intensity.label, color: VGA.maroon, step: 'after', notes: recordNotes(r.intensity.t, r.warnings) }],
      spans: recordSpans(r.warnings),
      x: { label: '', format: r.intensity.x_format },
      y: { invert: r.intensity.invert, ticks: r.intensity.ticks || undefined, format: r.intensity.y_format },
      data: [r.intensity.t, r.intensity.y],
    });
  }, 250);

  const COMPARE_COLORS = [VGA.maroon, VGA.navy];

  function drawCompare(c) {
    compareChart?.destroy();
    compareChart = null;
    compare.hidden = !c;
    if (!c) return;
    compareHead.firstChild.textContent = c.title;
    compareHead.title = c.about || '';
    clear(compareHead.lastChild, c.lines.map((ln, i) => h('span', { class: 'pred-key', style: `--key: ${COMPARE_COLORS[i]}` }, ln.label)),
      c.note ? h('span', { class: 'muted' }, c.note) : null);
    compareChart = chart(comparePlot, {
      height: ctx.phone ? 110 : 120,
      series: c.lines.map((ln, i) => ({ label: ln.label, color: COMPARE_COLORS[i], width: i ? 1 : 2 })),
      x: { label: '', log: true, ticks: c.x_ticks, range: c.x_range || undefined, format: c.x_format },
      y: { invert: c.y_invert, ticks: c.y_ticks || undefined, range: c.y_range || undefined, format: c.y_format },
      data: [c.x, ...c.lines.map((ln) => ln.y)],
    });
  }

  async function loadSaved(select = wid) {
    const r = await ctx.api.get(ctx.p('/workouts'));
    clear(savedSel, h('option', { value: '' }, '(unsaved)'),
      r.workouts.map((w) => h('option', { value: w.id }, `${w.name} (${w.sport})`)));
    savedSel.value = select || '';
    wid = savedSel.value || null;
    delBtn.disabled = !wid;
  }

  function setSport(s) {
    sport = s;
    save('predict-sport', s);
    recordsRow.hidden = s !== 'run';
    sportRun.input.checked = s === 'run';
    sportRide.input.checked = s === 'ride';
  }

  function setText(text) {
    editor.value = text;
    save('predict-text', text);
    renderGutter([]);
    clear(warningList);
    reparse();
  }

  async function openWorkout(id) {
    importNotes.hidden = true;
    if (!id) {
      wid = null;
      delBtn.disabled = true;
      return;
    }
    const w = await ctx.api.get(ctx.p(`/workouts/${id}`));
    wid = id;
    delBtn.disabled = false;
    setSport(w.sport);
    setText(w.text);
    loadFits();
  }

  function newWorkout() {
    wid = null;
    savedSel.value = '';
    delBtn.disabled = true;
    importNotes.hidden = true;
    setText('');
    editor.focus();
  }

  async function saveWorkout(asNew) {
    let name = null;
    if (asNew || !wid) {
      const cur = savedSel.selectedOptions[0];
      name = await promptBox('Name for the workout:', { title: 'Save workout', value: wid && cur ? cur.textContent.replace(/ \((run|ride)\)$/, '') : '' });
      if (!name) return;
    }
    const body = { name: name ?? savedSel.selectedOptions[0].textContent.replace(/ \((run|ride)\)$/, ''), sport, text: editor.value };
    const w = asNew || !wid ? await ctx.api.post(ctx.p('/workouts'), body) : await ctx.api.put(ctx.p(`/workouts/${wid}`), body);
    setText(w.text);
    await loadSaved(w.id);
    ctx.status(`Saved workout ${w.name}`);
  }

  async function deleteWorkout() {
    if (!wid) return;
    const name = savedSel.selectedOptions[0]?.textContent;
    if (!(await confirmBox(`Delete the workout ${name}?`, { title: 'Delete workout' }))) return;
    await ctx.api.del(ctx.p(`/workouts/${wid}`));
    wid = null;
    await loadSaved(null);
  }

  async function importWorkout() {
    const file = h('input', { type: 'file', accept: '.zwo,.fit' });
    const err = h('div', { class: 'error-text' });
    let got = null;
    const v = await dialog({
      title: 'Import workout',
      body: h('div', {}, h('div', { class: 'field-row-stacked' }, h('label', {}, 'Zwift workout (.zwo) or FIT workout (.fit):'), file), err),
      buttons: [{ label: 'Import', value: true, default: true }, { label: 'Cancel', value: false }],
      onButton: async (val) => {
        if (!val) return true;
        if (!file.files[0]) {
          err.textContent = 'Choose a file.';
          return false;
        }
        try {
          got = await ctx.api.upload(ctx.p('/workouts/import'), { file: file.files[0] }, { quiet: true });
        } catch (e) {
          err.textContent = e.message;
          return false;
        }
        return true;
      },
    }).result;
    if (v !== true || !got) return;
    wid = null;
    savedSel.value = '';
    delBtn.disabled = true;
    setSport(got.sport);
    setText(got.text);
    loadFits();
    clear(importNotes, h('b', {}, `Imported ${got.name}.`),
      got.notes.length ? [' Not carried over:', h('ul', {}, got.notes.map((n) => h('li', {}, n)))] : ' Everything was carried over.');
    importNotes.hidden = false;
  }

  async function loadRoutes() {
    const r = await ctx.api.get(ctx.p('/routes'));
    const want = routeSel.value || load('predict-route', null);
    clear(routeSel, r.routes.length ? r.routes.map((x) => h('option', { value: x.id }, `${x.name} · ${x.distance_str}`))
      : h('option', { value: '' }, '(no routes: import one on Routes and Planning)'));
    if (want && r.routes.some((x) => x.id === want)) routeSel.value = want;
  }

  async function loadFits() {
    const sp = currentSport();
    const r = await ctx.api.get(ctx.p(`/predict/fits?sport=${sp}`));
    const keep = fitSel.dataset.sport === sp ? fitSel.value : null;
    fitSel.dataset.sport = sp;
    clear(fitSel, r.fits.map((f) => h('option', { value: f.id }, (f.current ? '★ ' : '') + f.label)));
    jointFits = new Set(r.fits.filter((f) => f.joint).map((f) => f.id));
    fitSel.disabled = !r.fits.length;
    if (keep && r.fits.some((f) => f.id === keep)) fitSel.value = keep;
    else if (r.current) fitSel.value = r.current;
    fitMsg.textContent = r.message || '';
    fitMsg.hidden = !r.message;
    refreshBaseline();
    reparse();
  }

  async function refreshBaseline() {
    baseValue.textContent = '';
    baseDetail.textContent = '';
    surfaceRow.hidden = !jointFits.has(fitSel.value);
    if (!fitSel.value) return;
    const q = new URLSearchParams({ sport: currentSport(), fit: fitSel.value, surface: surface() });
    if (dateIn.value) q.set('date', dateIn.value);
    try {
      const b = await ctx.api.get(ctx.p(`/predict/baseline?${q}`), { quiet: true });
      baseValue.textContent = b.str;
      baseDetail.textContent = b.detail;
      if (!manualIn.value) manualIn.placeholder = String(Math.round(b.mean));
    } catch (e) {
      baseDetail.textContent = e.message;
    }
  }

  function fillSettings(s) {
    settings = s;
    easyIn.value = s.easy_pace;
    recoveryIn.value = s.recovery_pace;
    recoveryIn.placeholder = s.recovery_pace_derived;
    recoveryIn.title = `Default ${s.recovery_pace_derived} /${s.pace_unit}: easy pace`;
    thrIn.value = s.threshold_pace;
    RACES.forEach((k, i) => {
      raceIns[i].value = s[`pace_${k}`];
      raceIns[i].placeholder = s[`pace_${k}_derived`];
      raceIns[i].title = `Default ${s[`pace_${k}_derived`]} /${s.pace_unit}: ${s[`pace_${k}_source`]}`;
    });
    ftpIn.value = s.ftp_w;
    cadIn.value = s.cadence_rpm;
    for (const u of paceUnits) u.textContent = `/${s.pace_unit}`;
    settingsNote.textContent = `Named efforts and % use these. An empty recovery or race pace takes the grey default; its tooltip says where that comes from. ${s.easy_ride_str}.`;
    if (!dateIn.value) dateIn.value = s.today;
  }

  async function saveSettings() {
    try {
      fillSettings(await ctx.api.put(ctx.p('/predict/settings'), {
        easy_pace: easyIn.value, recovery_pace: recoveryIn.value, threshold_pace: thrIn.value, ftp_w: Number(ftpIn.value), cadence_rpm: Number(cadIn.value),
        ...Object.fromEntries(RACES.map((k, i) => [`pace_${k}`, raceIns[i].value])),
      }, { quiet: true }));
      settingsErr.textContent = '';
    } catch (e) {
      settingsErr.textContent = e.message;
      return;
    }
    reparse();
    if (lastResult) predict();
  }

  // ---- prediction ----
  async function predict() {
    const my = ++predictSeq;
    const src = source === 'route' ? { kind: 'route', rid: routeSel.value || null, surface: surface() } : { kind: 'workout', sport, text: editor.value };
    const manual = baseManual.input.checked;
    const body = {
      source: src,
      fit: fitSel.value || null,
      date: dateIn.value || null,
      baseline: manual ? { mode: 'manual', bpm: manualIn.value === '' ? null : Number(manualIn.value) } : { mode: 'forecast' },
      threshold_bpm: thresholdIn.value === '' ? null : Number(thresholdIn.value),
      outer: outerCb.checked,
      records_in: recordsIn,
    };
    predictBtn.disabled = true;
    root.classList.add('busy');
    let r;
    try {
      r = await ctx.api.post(ctx.p('/predict'), body, { quiet: true });
    } catch (e) {
      if (my === predictSeq) {
        resultError.textContent = e.message;
        resultError.hidden = false;
      }
      return;
    } finally {
      if (my === predictSeq) {
        predictBtn.disabled = false;
        root.classList.remove('busy');
      }
    }
    if (my !== predictSeq) return;
    resultError.hidden = true;
    lastResult = r;
    renderResult(r);
  }

  function key(cls, label, style) {
    return h('span', { class: 'pred-key ' + cls }, h('i', { style }), label);
  }

  function renderResult(r) {
    resultEmpty.hidden = true;
    resultBody.hidden = false;
    while (resultCharts.length) resultCharts.pop().destroy();
    clear(resultHead,
      h('div', { class: 'pred-title' }, h('b', {}, r.title), ` · ${r.totals.duration_str}`, r.totals.distance_str ? ` · ${r.totals.distance_str}` : '',
        r.totals.graded_str ? h('span', { class: 'pred-graded', title: 'The distance on the flat at the same effort, under the fit’s grade factor' }, ` · ${r.totals.graded_str} grade-adjusted · average GAP ${r.totals.gap_str}`) : ''),
      h('table', { class: 'kv pred-facts' }, h('tbody', {},
        h('tr', {}, h('th', {}, 'Fit'), h('td', {}, `${r.fit.label} · ${r.fit.n_draws} ${r.fit.method} draws · held-out error ${r.fit.heldout_str}`)),
        h('tr', {}, h('th', {}, 'Baseline'), h('td', {}, h('b', {}, r.baseline.str), ` ${r.baseline.detail}`)))));

    const it = r.intensity;
    intensityHead.firstChild.textContent = it.label;
    const group = 'predict';
    const xLabel = 'Elapsed (min)';
    const warnings = r.warnings || [];
    resultCharts.push(chart(intensityPlot, {
      height: ctx.phone ? 60 : 72, group, zoom: true, spans: recordSpans(warnings),
      series: [{ label: it.label, color: VGA.maroon, step: 'after', notes: recordNotes(it.t, warnings) }],
      x: { label: '', format: it.x_format }, y: { invert: it.invert, ticks: it.ticks || undefined, format: it.y_format },
      data: [it.t, it.y],
    }));

    const c = r.chart;
    const series = [{ label: 'Median', color: VGA.navy, width: 2, notes: recordNotes(c.t, warnings) }];
    const data = [c.t, c.median];
    const bands = [];
    const keys = [key('line', 'median', { background: VGA.navy })];
    for (const lv of r.levels) {
      series.push({ label: `${lv} % low`, line: false }, { label: `${lv} % high`, line: false });
      data.push(c.bands[lv][0], c.bands[lv][1]);
      bands.push({ lower: data.length - 2, upper: data.length - 1, level: lv, color: VGA.navy, of: 1 });
      keys.push(key(`band stipple-${lv}`, `${lv} %`));
    }
    if (c.outer) {
      const lv = r.levels[r.levels.length - 1];
      series.push({ label: 'outer low', color: VGA.maroon, dash: [2, 2] }, { label: 'outer high', color: VGA.maroon, dash: [2, 2] });
      data.push(c.outer[lv][0], c.outer[lv][1]);
      keys.push(key('dash', `${lv} % with scatter`));
    }
    clear(hrHead.lastChild, keys);
    resultCharts.push(chart(hrPlot, { group, zoom: true, series, bands, data, spans: recordSpans(warnings), x: { label: xLabel, format: c.x_format }, y: { format: c.y_format } }));
    recordKey.hidden = !warnings.some((w) => w.spans.length);

    excluded.textContent = r.excluded;
    thresholdOut.textContent = r.threshold ? r.threshold.str : '—';
    wholeOut.textContent = `Whole session: mean ${r.whole.mean_str}, peak ${r.whole.peak_str} bpm`;
    clear(notesEl, r.notes.filter((n) => n !== r.excluded).map((n) => h('li', {}, n)));

    const route = r.source === 'route';
    const cols = [
      { key: 'n', title: '#', align: 'right', width: ctx.phone ? '24px' : '28px' },
      { key: 'label', title: route ? 'Split' : 'Step', width: route ? '90px' : ctx.phone ? null : '30%', tip: (s) => s.label },
      ...(r.steps.some((s) => s.rep) ? [{ key: 'rep', title: 'Rep', width: ctx.phone ? '34px' : '40px', render: (s) => s.rep || '' }] : []),
      { key: 'duration_str', title: 'Time', align: 'right', width: ctx.phone ? '46px' : '60px' },
      // on a phone the step text already says what the target is
      ...(ctx.phone && !route ? [] : [{ key: 'target_str', title: route ? 'Pace' : 'Target', tip: (s) => s.target_str }]),
      { key: 'mean_str', title: 'Mean HR', align: 'right', width: ctx.phone ? '98px' : '92px' },
      { key: 'peak_str', title: 'Peak HR', align: 'right', width: ctx.phone ? '98px' : '92px' },
    ].map((c) => ({ ...c, tip: (s) => (s.records?.length ? `${s.label}: ${recordsText(s.records)}` : c.tip?.(s) ?? null) }));
    const table = renderTable(cols, r.steps, {
      key: 'n',
      rowClass: (s) => (s.records?.length ? 'record' : null),
      onSelect: (s) => {
        for (const ch of resultCharts) ch.setCursor(s.start_min + Math.min(s.duration_s / 120, 0.25));
      },
    });
    clear(stepsEl, table.el);
  }

  ctx.bus.on('route-list-changed', () => loadRoutes());
  ctx.bus.on('layout', () => lastResult && renderResult(lastResult));
  // the race paces' defaults follow the current run fit
  const reloadSettings = () => ctx.api.get(ctx.p('/predict/settings')).then(fillSettings).then(() => reparse());
  ctx.bus.on('job-finished', (job) => {
    if (!/fit/.test(job.kind)) return;
    loadFits();
    reloadSettings();
  });
  ctx.bus.on('fits-changed', () => {
    loadFits(); // a fit renamed
    reloadSettings();
  });

  // ---- start ----
  setSource(source);
  renderGutter([]);
  Promise.all([
    ctx.api.get(ctx.p('/predict/settings')).then(fillSettings),
    loadSaved(null),
    loadRoutes(),
  ]).then(() => {
    loadFits();
    reparse();
  });
}

// The windows that would break a record, hatched in olive on a chart against elapsed minutes; the cursor's tooltip
// names the records there. A sample at x stands for the second ending at x.
const recordSpans = (warnings) => warnings.flatMap((w) => w.spans.map(([a, b]) => [a, b, VGA.olive]));
function recordNotes(xs, warnings) {
  const ws = warnings.filter((w) => w.spans.length);
  if (!ws.length) return undefined;
  return Array.from(xs, (x) => ws.filter((w) => w.spans.some(([a, b]) => x > a && x <= b)).map((w) => w.name).join('; ') || null);
}

const HOLD_AS = [['pace', 'Pace'], ['gap', 'GAP'], ['tap', 'TAP']];

// Use on a route…: a route's saved plan settings take a copy of the workout and the hold to read its paces as, the
// target cleared; then the route's Pacing Plan is shown.
async function useOnRoute(ctx, text, sport, rid0) {
  const { routes } = await ctx.api.get(ctx.p('/routes'));
  const sel = h('select', { class: 'pred-use-route' }, routes.length ? routes.map((r) => h('option', { value: r.id }, `${r.name} · ${r.distance_str}`))
    : h('option', { value: '' }, '(no routes: import one on Routes and Planning)'));
  if (routes.some((r) => r.id === rid0)) sel.value = rid0;
  const name = id('hold');
  const holds = HOLD_AS.map(([v, label]) => radio(name, v, label, v === 'gap'));
  const tap = holds[2];
  const errors = h('ul', { class: 'pred-use-errors' });
  const say = (list) => clear(errors, list.map((e) => h('li', {}, e.line ? h('b', {}, `Line ${e.line}: `) : null, e.message)));
  let check = null;
  async function refresh() {
    check = null;
    const rid = sel.value;
    if (sport !== 'run') return say([{ message: 'A ride workout cannot pace a route: its steps are power, not pace.' }]);
    if (!rid) return say([]);
    let r;
    try {
      r = await ctx.api.post(ctx.p(`/routes/${rid}/plan/workout`), { text }, { quiet: true });
    } catch (e) {
      if (sel.value === rid) say([{ message: e.message }]);
      return;
    }
    if (sel.value !== rid) return;
    check = r;
    tap.input.disabled = !!r.tap_why;
    tap.el[1].title = r.tap_why || 'Terrain-adjusted pace: trail slower by δ, so that its heart rate matches flat road';
    if (r.tap_why && tap.input.checked) holds[1].input.checked = true;
    say(r.errors);
  }
  let ready = refresh();
  sel.addEventListener('change', () => (ready = refresh()));
  await dialog({
    title: 'Use on a route',
    width: 380,
    body: h('div', { class: 'pred-use-dialog' },
      row('Route', sel),
      h('div', { class: 'field-row pred-row' }, h('span', { class: 'pred-label' }, 'Hold its paces as'), holds.map((x) => x.el)),
      errors,
      h('p', { class: 'pred-hint' }, "The route's Pacing Plan keeps a copy of the workout, so later edits here do not change it.")),
    buttons: [{ label: 'OK', value: true, default: true }, { label: 'Cancel', value: false }],
    onButton: async (ok) => {
      if (!ok) return true;
      await ready;
      if (!check?.ok) return false; // the reasons are listed
      const rid = sel.value;
      const hold = holds.find((x) => x.input.checked).input.value;
      try {
        const saved = (await ctx.api.get(ctx.p(`/routes/${rid}/plan/settings`), { quiet: true })).settings;
        await ctx.api.put(ctx.p(`/routes/${rid}/plan/settings`), { ...(saved || {}), workout: text, hold, target: null }, { quiet: true });
      } catch (e) {
        say([{ message: e.message }]);
        return false;
      }
      openRoute(ctx, rid, `The Pacing Plan holds the workout's paces as ${HOLD_AS.find(([k]) => k === hold)[1]}.`, 'plan');
      return true;
    },
  }).result;
}
