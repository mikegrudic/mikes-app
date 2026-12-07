// Pacing Plan panel: pacing settings in the side tab; metrics, strips and splits in the centre under the profile.
// Every number shown comes from POST /routes/{rid}/plan; the panel only sends settings and draws the reply.

import { h, clear, load, save, saveBlob, dialog, messageBox, confirmBox, promptBox, renderTable, scrollHint, fullscreenButton } from './ui.js';
import { chart, VGA } from './chart.js';

const DEFAULTS = {
  target: null, hold: 'gap', fatigue_pct: 0, split_pct: 0, units: null, fit: null, curve: null, bias: 0, technical: '',
  technical_unit: null, technical_reversed: null, as_searched: false, reverse: false, split_mode: 'distance',
  level: 68, step_averages: false, overlay: false, colour: 'none',
};

const STRIPS = [
  { key: 'grade', label: 'Grade' },
  { key: 'effort', label: 'Effort' },
  { key: 'pace', label: 'Pace' },
  { key: 'elapsed', label: 'Elapsed' },
  { key: 'vspeed', label: 'Vert. speed' },
  { key: 'gap', label: 'GAP' },
  { key: 'hr', label: 'Heart rate' }, // fetched on its own, only while shown
];
// Settings that change only the display, not the plan, so not the heart-rate forecast either.
const DISPLAY_ONLY = ['colour', 'overlay', 'step_averages'];

const KINDS = { builtin: 'Built-in', imported: 'Imported', fitted: 'Fitted' };
const SURFACES = ['road', 'trail'];

const TARGETS = [
  { field: 'time', label: 'Total time', unit: 'h:mm:ss' },
  { field: 'gap', label: 'Average GAP', unit: '/mi' },
  { field: 'pace', label: 'Average pace', unit: '/mi' },
  { field: 'tap', label: 'Average TAP', unit: '/mi' },
];
const TAP_TIP = 'Terrain-adjusted pace, flat-road-equivalent: trail counts as slower by δ, so that its steady heart rate, '
  + 'the trail offset included, is that of flat road at this pace. As a target, the time an even TAP at it takes.';
// What the plan keeps even; the target sets only the level.
const HOLDS = [
  { value: 'pace', label: 'Pace', tip: 'Even pace: time in proportion to distance, technical sections included; climbs and descents at the same pace' },
  { value: 'gap', label: 'GAP', tip: 'Even grade-adjusted pace: each stretch in proportion to its effort by the grade adjustment' },
  { value: 'tap', label: 'TAP', tip: 'Even terrain-adjusted pace: even GAP, with trail slower by δ so that its heart rate matches flat road' },
];
// A strip's lines in order: the plan, the recording, the recording's TAP
const LINES = [VGA.navy, VGA.red, VGA.green];

let uid = 0;
const id = (s) => `plan-${s}-${++uid}`;

function check(label, attrs = {}, cls = '') {
  const input = h('input', { type: 'checkbox', id: id('cb'), ...attrs });
  return { input, el: h('div', { class: ('field-row ' + cls).trim() }, input, h('label', { for: input.id }, label)) };
}

function labelled(label, input, suffix = null) {
  input.id = input.id || id('in');
  return h('div', { class: 'field-row plan-row' }, h('label', { for: input.id, class: 'plan-label' }, label), input, suffix);
}

// Fetch a profile path and save the response as the file its Content-Disposition names; errors in a message box.
export async function downloadFile(ctx, path, init = {}) {
  let r;
  try {
    r = await fetch(ctx.api.url(ctx.p(path)), init);
  } catch {
    return messageBox("Cannot reach the Mike's App server.", { title: 'Download', icon: 'error' });
  }
  if (!r.ok) {
    const j = await r.json().catch(() => ({}));
    return messageBox(j.error || `${r.status} ${r.statusText}`, { title: 'Download', icon: 'error' });
  }
  const cd = r.headers.get('Content-Disposition') || '';
  const m = /filename\*=utf-8''([^;]+)/i.exec(cd);
  const plain = /filename="([^"]+)"/i.exec(cd);
  const name = m ? decodeURIComponent(m[1]) : plain ? plain[1] : path.split('/').pop();
  saveBlob(await r.blob(), name);
}

export function mount(el, ctx) {
  let rid = null;
  let settings = { ...DEFAULTS };
  let rangeX = null;
  let last = null;
  let seq = 0;
  let curves = [];
  let currentCurves = {};
  let fits = []; // run fits, newest first
  let shownStrips = load('plan-strips', { pace: true, elapsed: true });
  const charts = [];
  // Heart-rate strip: the forecast for plan `key`, null until it arrives; seq drops superseded answers.
  const hr = { key: null, res: null, seq: 0, el: null, chart: null };

  // ---- controls ----
  const error = h('div', { class: 'error-text plan-error' });

  const targetIn = {}, targetCi = {}, targetUnit = {}, targetRow = {};
  const targetRows = TARGETS.map((t) => {
    const input = h('input', { type: 'text', size: 8, class: 'plan-target', name: t.field, autocomplete: 'off', spellcheck: false });
    input.addEventListener('change', () => {
      settings.target = { field: t.field, text: input.value };
      run();
    });
    targetIn[t.field] = input;
    targetCi[t.field] = h('span', { class: 'plan-ci' });
    targetUnit[t.field] = h('span', { class: 'plan-unit' }, t.unit);
    return (targetRow[t.field] = h('div', {}, labelled(t.label, input, targetUnit[t.field]), h('div', { class: 'plan-ci-row' }, targetCi[t.field])));
  });
  const defaultBtn = h('button', { type: 'button', title: "The GPX's elapsed time, for a route recorded with times; otherwise twice the world-record time for its flat-equivalent distance" }, 'Default');
  defaultBtn.addEventListener('click', () => {
    settings.target = null;
    run();
  });
  const driverNote = h('span', { class: 'muted plan-driver' });
  const holdName = id('hold');
  const holdIn = {}, holdLabel = {};
  const holdRow = h('div', { class: 'field-row plan-hold' }, h('span', { class: 'plan-label' }, 'Hold constant'),
    HOLDS.map((o) => {
      const r = h('input', { type: 'radio', name: holdName, id: id('hold'), value: o.value });
      r.addEventListener('change', () => {
        settings.hold = o.value; // the target field and its text stay: they now set this hold's level
        run();
      });
      holdIn[o.value] = r;
      holdLabel[o.value] = h('label', { for: r.id, title: o.tip }, o.label);
      return [r, holdLabel[o.value]];
    }));

  const num = (name, attrs) => {
    const input = h('input', { type: 'number', name, ...attrs });
    input.addEventListener('change', () => {
      const v = Number(input.value);
      if (input.value === '' || !Number.isFinite(v)) return showError(`Enter a number for ${name.replace('_', ' ')}.`);
      settings[name] = v;
      run();
    });
    return input;
  };
  const fatigue = num('fatigue_pct', { min: 0, max: 50, step: 0.5, class: 'plan-num' });
  const splitPct = num('split_pct', { min: -50, max: 100, step: 1, class: 'plan-num' });

  const slider = (name, attrs, fmt) => {
    const input = h('input', { type: 'range', name, ...attrs });
    const val = h('span', { class: 'plan-slider-val' });
    const show = () => (val.textContent = fmt(Number(input.value)));
    input.addEventListener('input', show);
    input.addEventListener('change', () => {
      settings[name] = Number(input.value);
      run();
    });
    return { input, val, show };
  };
  const bias = slider('bias', { min: -0.05, max: 0.05, step: 0.001 }, (v) => (v > 0 ? '+' : '') + v.toFixed(3));
  const biasRow = labelled('Up/down bias', bias.input, bias.val);
  const BIAS_TIP = 'Shifts effort between climbs and descents: + runs the climbs easier and the descents harder, − the reverse '
    + '(added to the grade factor per % grade when allocating time). GAP figures stay in the unbiased grade adjustment, '
    + 'so the GAP strip and split GAPs show the shift.';
  biasRow.title = BIAS_TIP;
  const biasNote = h('p', { class: 'plan-note plan-bias-note' });

  // Smoothing is the profile's route setting (also under Settings…), not this plan's; moving it here also
  // plans this route ordinarily.
  const smooth = { input: h('input', { type: 'range', name: 'smoothing_m', min: 0, max: 1000, step: 10 }), val: h('span', { class: 'plan-slider-val' }) };
  smooth.show = () => (smooth.val.textContent = `${smooth.input.value} m`);
  smooth.input.addEventListener('input', smooth.show);
  smooth.input.addEventListener('change', async () => {
    settings.as_searched = false;
    settings.level = 68;
    try {
      const r = await ctx.api.put(ctx.p('/settings'), { route_smooth_m: Number(smooth.input.value) });
      ctx.settings = r.settings;
    } catch {
      return; // the message box has the reason
    }
    ctx.bus.emit('settings-changed', ctx.settings); // redraws this plan and the route list
  });

  // The plan's model, a run fit (by default the current one, ★): it gives TAP, the heart-rate strip and, unless
  // the grade adjustment is chosen, the GAP.
  const modelSel = h('select', { name: 'fit', class: 'plan-model' });
  modelSel.addEventListener('change', () => {
    settings.fit = modelSel.value || null;
    settings.level = 68;
    run();
  });
  const modelNote = h('p', { class: 'plan-note plan-model-note' });

  // The first option is the default: the model's own curves, or as searched the search's.
  const curveSel = h('select', { name: 'curve', class: 'plan-curve' });
  const modelOpt = h('option', { value: '' }, "The model's");
  const searchedOpt = h('option', { value: '' }, 'Road and trail grade adjustments of the search');
  curveSel.addEventListener('change', () => {
    if (curveSel.selectedOptions[0] === searchedOpt) return;
    settings.curve = curveSel.value || null;
    settings.as_searched = false;
    settings.level = 68;
    run();
  });

  // As searched (the search's elevation and road/trail curves) or ordinary; offered only for a found route.
  const searchedNote = h('p', { class: 'plan-note plan-searched-note' });
  const searchedBtn = h('button', { type: 'button', class: 'plan-searched-btn' });
  searchedBtn.addEventListener('click', () => {
    settings.as_searched = !last?.as_searched;
    if (!settings.as_searched) settings.curve = null; // the default
    settings.level = 68;
    run();
  });
  const searchedBox = h('fieldset', { class: 'plan-searched', hidden: true }, h('legend', {}, 'Elevation and grade adjustments'), searchedNote, h('div', { class: 'button-row' }, searchedBtn));
  const importBtn = h('button', { type: 'button' }, 'Import…');
  importBtn.addEventListener('click', () => importCurve(true));
  const curvesBtn = h('button', { type: 'button', title: 'Every grade adjustment, and which are current for roads and trails' }, 'Manage…');
  curvesBtn.addEventListener('click', () => curvesDialog());
  const levelName = id('level');
  const levelIn = {};
  const levelRow = h('div', { class: 'field-row plan-levels' }, h('span', { class: 'plan-label' }, 'Intervals'),
    [68, 95].map((lv) => {
      const r = h('input', { type: 'radio', name: levelName, id: id('lv'), value: String(lv) });
      r.addEventListener('change', () => {
        settings.level = lv;
        run();
      });
      levelIn[lv] = r;
      return [r, h('label', { for: r.id }, `${lv} %`)];
    }));
  const supportNote = h('p', { class: 'plan-note' });
  const uncNote = h('p', { class: 'plan-note' });

  const reverse = check('Reverse route');
  reverse.input.addEventListener('change', () => {
    settings.reverse = reverse.input.checked;
    run();
  });
  const technical = h('textarea', { rows: 3, name: 'technical', placeholder: '3.2-4.5 20', spellcheck: false, class: 'plan-technical' });
  technical.id = id('tech');
  const techHint = h('div', { class: 'muted plan-hint' });
  technical.addEventListener('change', () => {
    settings.technical = technical.value;
    run();
  });

  const select = (name, options) => {
    const s = h('select', { name }, options.map(([v, t]) => h('option', { value: v }, t)));
    s.addEventListener('change', () => {
      settings[name] = s.value;
      run();
    });
    return s;
  };
  const splitMode = select('split_mode', [['distance', 'Distance only'], ['distance-waypoints', 'Distance + waypoints'], ['waypoints', 'Waypoints only']]);
  const units = select('units', [['imperial', 'Imperial (mi, ft)'], ['metric', 'Metric (km, m)']]);
  const colour = select('colour', [['none', 'None'], ['grade', 'Grade'], ['pace', 'Planned pace']]);
  const colourLegend = h('div', { class: 'plan-legend' });

  const steps = check('Per-unit step averages');
  steps.input.addEventListener('change', () => {
    settings.step_averages = steps.input.checked;
    run();
  });
  // Beside the plots' own boxes, and only for a route recorded with times.
  const overlay = check('Actual (GPX times)', { name: 'overlay' }, 'plan-show');
  overlay.el.title = "Draw the pace this route was recorded at over the plan's, and add its times to the splits";
  overlay.el.hidden = true;
  overlay.input.addEventListener('change', () => {
    settings.overlay = overlay.input.checked;
    run();
  });

  const stripChecks = STRIPS.map((s) => {
    const c = check(s.label, { checked: !!shownStrips[s.key], name: 'show-' + s.key }, 'plan-show');
    c.input.addEventListener('change', () => {
      shownStrips = { ...shownStrips, [s.key]: c.input.checked };
      save('plan-strips', shownStrips);
      if (last) renderStrips(last);
    });
    return c.el;
  });

  ctx.slots.show.querySelectorAll('.plan-show').forEach((n) => n.remove());
  ctx.slots.show.append(...stripChecks, overlay.el);

  const segBox = h('fieldset', { class: 'plan-segment', hidden: true });

  const fitBtn = h('button', { type: 'button' }, 'Download course (.fit)');
  fitBtn.addEventListener('click', () => download('course.fit'));
  const gpxBtn = h('button', { type: 'button', title: 'The route as planned: its direction, with points timed by the plan' }, 'Download GPX');
  gpxBtn.addEventListener('click', () => download('plan.gpx'));

  const form = h('div', { class: 'plan-form' },
    error,
    searchedBox,
    h('fieldset', {}, h('legend', {}, 'Target'), targetRows, holdRow, h('div', { class: 'field-row' }, defaultBtn, driverNote)),
    h('fieldset', {}, h('legend', {}, 'Effort'),
      labelled('Fatigue', fatigue, h('span', { class: 'plan-unit' }, '% / h')),
      labelled('Split', splitPct, h('span', { class: 'plan-unit' }, '% (overrides fatigue)')),
      biasRow, biasNote),
    h('fieldset', {}, h('legend', {}, 'Model and grade adjustment'),
      labelled('Model', modelSel),
      h('div', { class: 'field-row plan-row' }, curveSel, importBtn, curvesBtn),
      levelRow, modelNote, supportNote, uncNote),
    h('fieldset', {}, h('legend', {}, 'Course'),
      labelled('Smoothing', smooth.input, smooth.val),
      reverse.el,
      h('div', { class: 'field-row-stacked' }, h('label', { for: technical.id }, 'Technical sections'), technical, techHint)),
    h('fieldset', {}, h('legend', {}, 'Splits and display'),
      labelled('Splits', splitMode),
      labelled('Units', units),
      steps.el,
      labelled('Colour route', colour), colourLegend),
    segBox,
    h('div', { class: 'button-row plan-downloads' }, fitBtn, gpxBtn));
  const empty = h('div', { class: 'sunken-panel placeholder' }, 'Select or import a route to plan it.');
  clear(el, empty);

  // Centre outputs live in their own children so other panels can share the containers.
  const metricsEl = h('div', { class: 'plan-metrics' });
  const recordedEl = h('div', { class: 'plan-recorded' }); // the GPX's own figures, for a route recorded with times
  const stripsEl = h('div', { class: 'plan-strips' });
  const splitsEl = h('div', { class: 'plan-splits' });
  const splitsHead = h('div', { class: 'plan-splits-head' });
  const splitsBox = scrollHint(h('div', { class: 'sunken-panel plan-splits-table' }));
  const saveSplits = h('button', { type: 'button', class: 'plan-splits-save', title: 'The split table as a CSV file, for a spreadsheet' }, 'Save as CSV');
  saveSplits.addEventListener('click', () => download('splits.csv'));
  splitsEl.append(splitsHead, splitsBox);
  let splitSort = null; // { key, dir }: a column and 1 (ascending) or -1; null is the order along the route
  let splitAt = null; // x of the row last clicked

  // ---- server round trips ----
  function showError(msg) {
    error.textContent = msg || '';
  }

  // Resolves to true when the plan was drawn, false when it was refused, null when a newer request superseded it.
  async function run() {
    if (!rid) return false;
    const my = ++seq;
    const body = { ...settings, range: rangeX };
    let res;
    el.classList.add('busy');
    try {
      res = await ctx.api.post(ctx.p(`/routes/${rid}/plan`), body, { quiet: true });
    } catch (e) {
      if (my !== seq) return null;
      if (el.firstChild !== form) clear(el, form);
      // Back to the last good settings, so the rejected value is not sent again with the next change; the
      // technical-sections text stays as typed so it can be corrected.
      const typed = technical.value;
      if (last) settings = { ...last.settings };
      fillForm();
      technical.value = typed;
      showError(e.message);
      return false;
    } finally {
      if (my === seq) el.classList.remove('busy');
    }
    if (my !== seq) return null;
    showError('');
    last = res;
    settings = { ...res.settings };
    if (res.settings.technical !== body.technical) technical.value = res.settings.technical;
    render(res);
    ctx.api.put(ctx.p(`/routes/${rid}/plan/settings`), res.settings, { quiet: true }).catch(() => {});
    return true;
  }

  function download(kind) {
    if (!rid) return;
    return downloadFile(ctx, `/routes/${rid}/${kind}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(settings),
    });
  }

  // "road", "trail" or "road, trail" for the slots a curve is current in
  const currentIn = (cur, c) => SURFACES.filter((k) => cur[k] === c.id).join(', ');

  async function loadCurves() {
    const r = await ctx.api.get(ctx.p('/curves'), { quiet: true });
    curves = r.curves;
    currentCurves = r.current;
    clear(curveSel, curves.map((c) => {
      const cur = currentIn(r.current, c);
      return h('option', { value: c.id, title: `${c.support_str}${c.n_draws ? `, ${c.n_draws} draws` : ''}` },
        (c.kind === 'builtin' ? c.name : `${c.name}${c.n_draws ? ` (${c.n_draws} draws)` : ''}`) + (cur ? ` · current ${cur}` : ''));
    }));
    showCurve();
  }
  const curvesReady = loadCurves().catch((e) => showError('Could not list grade adjustments: ' + e.message));

  async function loadFits() {
    fits = (await ctx.api.get(ctx.p('/predict/fits?sport=run'), { quiet: true })).fits;
    const cur = fits.find((f) => f.current);
    clear(modelSel, fits.length
      ? [h('option', { value: '' }, cur ? `Current: ${cur.name} ★` : 'Current: none'), ...fits.map((f) => h('option', { value: f.id }, f.name))]
      : h('option', { value: '' }, 'No run fit'));
    modelSel.disabled = !fits.length;
    showModel();
  }
  const fitsReady = loadFits().catch((e) => showError('Could not list run fits: ' + e.message));

  // The curve library: every curve, importing and deleting, and the current road and trail curves.
  async function curvesDialog() {
    let picked = null;
    let list = [];
    let cur = {};
    const box = h('div', { class: 'plan-curves' });
    const btn = (label, onclick) => h('button', { type: 'button', onclick }, label);
    const plansNote = (n) => (n ? ` ${n} saved plan${n === 1 ? '' : 's'} chose it and will go back to the model's curves.` : '');
    const delBtn = btn('Delete', async () => {
      const c = list.find((x) => x.id === picked);
      if (!c || !(await confirmBox(`Delete the grade adjustment “${c.name}”?${plansNote(c.plans)}`, { title: 'Delete grade adjustment', icon: 'warning' }))) return;
      await ctx.api.del(ctx.p(`/curves/${c.id}`));
      picked = null;
      changed();
    });
    // Stored curves that nothing needs: not current, and no search scored with them. Fitted ones are ticked.
    const unusedBtn = btn('Delete unused…', async () => {
      const unused = list.filter((c) => c.kind !== 'builtin' && !currentIn(cur, c) && !c.searches);
      if (!unused.length) return messageBox('Every stored grade adjustment is current or was used by a search.', { title: 'Delete unused' });
      const ticks = unused.map((c) => h('input', { type: 'checkbox', id: `unused-${c.id}`, checked: c.kind === 'fitted' }));
      const rows = unused.map((c, i) => h('div', { class: 'field-row' }, ticks[i],
        h('label', { for: `unused-${c.id}` }, `${c.name} (${KINDS[c.kind] || c.kind}${c.plans ? `; ${c.used_str}` : ''})`)));
      const ok = await dialog({
        title: 'Delete unused grade adjustments',
        width: 520,
        body: [h('p', {}, 'Not current, and no search scored a route with them. Saved plans that chose one go back to the '
          + "model's curves."), h('div', { class: 'plan-unused' }, rows)],
        buttons: [{ label: 'Delete ticked', value: true }, { label: 'Cancel', value: false, default: true }],
      }).result;
      if (!ok) return;
      for (const [i, c] of unused.entries()) if (ticks[i].checked) await ctx.api.del(ctx.p(`/curves/${c.id}`));
      picked = null;
      changed();
    });
    const curBtn = (surface) => btn(`Set as current ${surface}`, async () => {
      await ctx.api.put(ctx.p('/curves/current'), { [surface]: picked });
      changed();
    });
    const roadBtn = curBtn('road');
    const trailBtn = curBtn('trail');
    const changed = async () => {
      ctx.bus.emit('curves-changed');
      await show();
    };
    async function show() {
      const r = await ctx.api.get(ctx.p('/curves'));
      list = r.curves;
      cur = r.current;
      const cols = [
        { key: 'name', title: 'Name', tip: (c) => c.name },
        { key: 'kind', title: 'Kind', width: '62px', render: (c) => KINDS[c.kind] || c.kind },
        { key: 'surface', title: 'Surface', width: '52px', render: (c) => c.surface || '' },
        { key: 'support_str', title: 'Support', width: '96px' },
        { key: 'n_draws', title: 'Draws', align: 'right', width: '46px', render: (c) => (c.n_draws ? String(c.n_draws) : '') },
        { key: 'current', title: 'Current for', width: '76px', render: (c) => currentIn(r.current, c) },
        { key: 'used_str', title: 'Used by', width: '110px', tip: (c) => (c.searches ? 'Planning as searched needs the grade adjustments its search used' : '') },
      ];
      const sync = () => {
        const c = list.find((x) => x.id === picked);
        delBtn.disabled = !c || c.kind === 'builtin' || c.searches > 0;
        delBtn.title = c?.kind === 'builtin' ? 'Built-in grade adjustments cannot be deleted'
          : c?.searches ? 'A search scored routes with it, and planning them as searched needs it: delete those routes first' : '';
        roadBtn.disabled = !c || r.current.road === c.id;
        trailBtn.disabled = !c || r.current.trail === c.id;
      };
      clear(box, renderTable(cols, r.curves, { selected: picked, onSelect: (c) => { picked = c.id; sync(); } }).el);
      sync();
    }
    const imp = btn('Import…', async () => {
      const c = await importCurve(false);
      if (c) {
        picked = c.id;
        await show();
      }
    });
    await show();
    await dialog({
      title: 'Grade adjustments',
      width: 680,
      body: [box, h('div', { class: 'button-row plan-curves-buttons' }, imp, delBtn, unusedBtn, roadBtn, trailBtn)],
      buttons: [{ label: 'Close', value: true, default: true }],
    }).result;
  }

  ctx.bus.on('curves-changed', async () => {
    await loadCurves().catch((e) => showError('Could not list grade adjustments: ' + e.message));
    if (!rid || !last) return;
    // a deleted curve: plan with the default instead
    if (settings.curve && !curves.some((c) => c.id === settings.curve)) {
      settings.curve = null;
      settings.level = 68;
      run();
    } else if (!settings.curve && !last.model && !settings.as_searched) run(); // the default is the current road one
  });

  // Resolves to the imported curve, or null. use: plan with it straight away.
  async function importCurve(use) {
    const file = h('input', { type: 'file', name: 'file', accept: '.dat,.txt,.csv,.tsv,text/plain' });
    const name = h('input', { type: 'text', name: 'name', placeholder: 'from the file', class: 'wide' });
    const surface = h('select', { name: 'surface' }, h('option', { value: '' }, '(either)'), h('option', { value: 'road' }, 'Road'), h('option', { value: 'trail' }, 'Trail'));
    const err = h('div', { class: 'error-text' });
    let imported = null;
    const d = dialog({
      title: 'Import grade adjustment',
      width: 400,
      body: [
        h('p', {}, 'A table of grade (%) and factor columns: a plain two-column table, an older personal table, or a grade adjustment saved by this app.'),
        h('div', { class: 'field-row-stacked' }, h('label', {}, 'Table file'), file),
        h('div', { class: 'field-row-stacked' }, h('label', {}, 'Name (optional)'), name),
        h('div', { class: 'field-row-stacked' }, h('label', {}, 'Surface'), surface),
        err,
      ],
      buttons: [{ label: 'Import', value: true, default: true }, { label: 'Cancel', value: false }],
      onButton: async (v) => {
        if (!v) return true;
        if (!file.files[0]) {
          err.textContent = 'Choose a table file first.';
          return false;
        }
        try {
          imported = await ctx.api.upload(ctx.p('/curves'), { file: file.files[0], name: name.value.trim() || null, surface: surface.value || null }, { quiet: true });
          ctx.status(`Imported grade adjustment ${imported.name}`);
          if (use) {
            settings.curve = imported.id;
            settings.level = 68;
          }
          ctx.bus.emit('curves-changed');
          if (use) run();
          return true;
        } catch (e) {
          err.textContent = e.message;
          return false;
        }
      },
    });
    await d.result;
    return imported;
  }

  // ---- drawing ----
  function showModel() {
    modelSel.value = settings.fit && fits.some((f) => f.id === settings.fit) ? settings.fit : '';
  }

  function showCurve() {
    const first = last?.as_searched ? searchedOpt : modelOpt;
    (first === modelOpt ? searchedOpt : modelOpt).remove();
    if (curveSel.firstChild !== first) curveSel.prepend(first);
    // without a run fit the default is the current road grade adjustment
    const road = curves.find((c) => c.id === currentCurves.road)?.name;
    modelOpt.textContent = last && !last.model ? `Current road (${road})`
      : last?.model?.joint ? "The model's: road and trail curves by stretch" : "The model's";
    const own = !last?.as_searched && settings.curve && curves.some((c) => c.id === settings.curve);
    curveSel.value = own ? settings.curve : '';
  }

  function fillForm() {
    const s = settings;
    for (const t of TARGETS) {
      const tt = last?.targets?.[t.field];
      if (document.activeElement !== targetIn[t.field] || !tt) targetIn[t.field].value = tt ? tt.text : '';
      targetCi[t.field].textContent = tt?.interval ? `(${tt.interval})` : '';
      targetIn[t.field].classList.toggle('driver', last?.targets?.driver === t.field);
    }
    // Average TAP needs a run fit with road and trail curves; without one it says why.
    const tap = last?.targets?.tap;
    targetIn.tap.disabled = !!tap && !tap.available;
    targetRow.tap.title = tap && !tap.available ? tap.why : TAP_TIP;
    // Holding TAP needs the same; holding pace leaves the bias nothing to act on.
    const hold = last?.targets?.hold;
    for (const o of HOLDS) holdIn[o.value].checked = s.hold === o.value;
    holdIn.tap.disabled = !!hold?.tap_why;
    holdLabel.tap.title = hold?.tap_why || HOLDS[2].tip;
    bias.input.disabled = s.hold === 'pace';
    biasRow.title = s.hold === 'pace' && hold?.bias_why ? hold.bias_why : BIAS_TIP;
    fatigue.value = String(s.fatigue_pct);
    splitPct.value = String(s.split_pct);
    bias.input.value = String(s.bias);
    bias.show();
    smooth.input.value = String(last?.smoothing_m ?? ctx.settings?.route_smooth_m ?? 30);
    smooth.show();
    showModel();
    showCurve();
    reverse.input.checked = !!s.reverse;
    technical.value = s.technical || '';
    splitMode.value = s.split_mode;
    units.value = s.units || last?.units || ctx.units;
    colour.value = s.colour;
    steps.input.checked = !!s.step_averages;
    overlay.input.checked = !!s.overlay;
  }

  function render(res) {
    if (el.firstChild !== form) clear(el, form);
    fillForm();
    const u = res.dist_unit;
    for (const k of ['gap', 'pace', 'tap']) targetUnit[k].textContent = `/${u}`;
    const as = res.as_searched;
    searchedBox.hidden = !as && !res.searchable;
    searchedNote.textContent = as ? as.note
      : `Planned ordinarily: this route's elevation smoothed over ${res.smoothing_str} (the route setting) and the grade adjustment below.`;
    searchedBtn.textContent = as ? 'Plan ordinarily' : 'Plan as searched';
    searchedBtn.title = as ? `Use the route smoothing (${res.smoothing_str}) and the grade adjustment below instead` : "Use the search's own elevation and its road and trail grade adjustments";
    el.classList.toggle('as-searched', !!as);
    driverNote.textContent = res.targets.note;
    techHint.textContent = `One per line: start-end % extra effort, in ${u} along the route as shown.`;

    for (const lv of [68, 95]) {
      levelIn[lv].disabled = !res.levels.includes(lv);
      levelIn[lv].checked = res.levels.length > 0 && res.level === lv;
    }
    levelRow.title = res.levels.includes(95) ? '' : res.levels.length ? '95 % needs at least 200 grade-adjustment draws' : 'This grade adjustment has no draws';
    modelNote.textContent = res.notes.model || '';
    biasNote.textContent = res.notes.bias || '';
    supportNote.textContent = res.notes.support;
    uncNote.textContent = res.notes.uncertainty;
    overlay.el.hidden = !res.has_times;

    clear(colourLegend, res.map_colour ? res.map_colour.legend.map((l) =>
      h('span', { class: 'plan-swatch' }, h('i', { style: { background: l.color } }), l.label)) : null);

    ctx.showTrack?.(res.track, res.map_colour, res.surface);
    renderMetrics(res);
    renderStrips(res);
    renderSplits(res);
    renderSegment(res);
  }

  function renderMetrics(res) {
    clear(metricsEl, res.metrics.map((m) =>
      h('div', { class: 'plan-metric', 'data-key': m.key, title: m.tip || null }, h('span', { class: 'plan-metric-label' }, m.label), h('span', { class: 'plan-metric-value' }, m.str))));
    if (!ctx.slots.metrics.contains(metricsEl)) ctx.slots.metrics.append(metricsEl);
    renderRecorded(res.recorded);
  }

  // A row of headings, then one per time: elapsed and moving.
  function renderRecorded(r) {
    if (!r) return recordedEl.remove();
    const head = h('tr', {}, h('th', { class: 'plan-recorded-title' }, r.title),
      r.columns.map((c) => h('th', { 'data-key': c.key, title: c.tip || null }, c.title)));
    const rows = r.rows.map((row) => h('tr', { 'data-key': row.key },
      h('th', { title: row.tip }, row.label),
      r.columns.map((c) => h('td', { 'data-key': c.key, title: row[c.key].tip || null }, row[c.key].str))));
    clear(recordedEl, h('table', {}, h('tbody', {}, head, rows)), h('div', { class: 'plan-recorded-caption' }, r.caption));
    recordedEl.title = r.tip;
    if (!ctx.slots.metrics.contains(recordedEl)) ctx.slots.metrics.append(recordedEl);
  }

  function renderStrips(res) {
    while (charts.length) charts.pop().destroy();
    hr.chart?.destroy();
    hr.chart = hr.el = null;
    const nodes = [];
    for (const s of res.strips) {
      if (!shownStrips[s.key]) continue;
      // Every series has a value wherever it covers the route, so an empty point is a real gap (a stop, a pace past
      // the slowest drawn) and the line breaks there.
      const series = s.series.map((ser, i) => ({ label: ser.label, color: LINES[i], step: ser.step ? 'after' : false }));
      const y = { ...s.y, format: s.y_format };
      const data = [s.x, ...s.series.map((ser) => ser.y)];
      const bands = [];
      if (s.band) {
        series.push({ label: 'low', line: false }, { label: 'high', line: false });
        data.push(s.band.lo, s.band.hi);
        bands.push({ lower: data.length - 2, upper: data.length - 1, level: s.band.level, color: VGA.navy, of: 1 });
      }
      const legend = [
        s.series.length > 1 ? s.series.map((ser, i) => h('span', { class: 'plan-key' }, h('i', { style: { background: LINES[i] } }), ser.label)) : null,
        s.band ? h('span', { class: 'plan-key band' }, h('i', { class: `stipple-${s.band.level}` }), s.band.label) : null,
      ];
      const plot = h('div', { class: 'plan-strip-plot' });
      const strip = h('div', { class: 'strip', 'data-strip': s.key });
      // the button sits by the label, where the panel's scrollbar cannot cover it
      strip.append(h('div', { class: 'strip-head' }, h('span', {}, s.label, fullscreenButton(strip)), h('span', { class: 'plan-keys' }, legend)), plot);
      nodes.push(strip);
      charts.push({ plot, opts: { group: ctx.chartGroup, zoom: true, series, bands, x: { format: s.x_format }, y, data } });
    }
    if (shownStrips.hr) nodes.push((hr.el = h('div', { class: 'strip', 'data-strip': 'hr' })));
    clear(stripsEl, nodes);
    if (!ctx.slots.strips.contains(stripsEl)) ctx.slots.strips.append(stripsEl);
    // uPlot measures its container, so build the charts once they are in the document.
    for (let i = 0; i < charts.length; i++) charts[i] = chart(charts[i].plot, charts[i].opts);
    if (hr.el) {
      const key = hrKey(res);
      if (key !== hr.key) requestHr(key, res.settings);
      drawHr();
    }
  }

  function hrKey(res) {
    const s = { ...res.settings };
    for (const k of DISPLAY_ONLY) delete s[k];
    return JSON.stringify([rid, res.smoothing_m, s]);
  }

  async function requestHr(key, body) {
    const my = ++hr.seq;
    hr.key = key;
    hr.res = null;
    let r;
    try {
      r = await ctx.api.post(ctx.p(`/routes/${rid}/plan/hr`), body, { quiet: true });
    } catch (e) {
      r = { ok: false, message: e.message };
      if (my === hr.seq) hr.key = null; // ask again next time
    }
    if (my !== hr.seq) return;
    hr.res = r;
    if (hr.el) drawHr();
  }

  // The forecast as a strip with its bands, or one line saying why there is none (or that it is on its way).
  function drawHr() {
    hr.chart?.destroy();
    hr.chart = null;
    const r = hr.res;
    const plot = h('div', { class: 'plan-strip-plot' });
    const keys = [];
    const tip = r?.ok ? r.notes.join('\n') : null;
    if (r?.ok) {
      keys.push(h('span', { class: 'plan-key' }, h('i', { style: { background: VGA.navy } }), 'median'));
      for (const lv of r.levels) keys.push(h('span', { class: 'plan-key band' }, h('i', { class: `stipple-${lv}` }), `${lv} %`));
    } else {
      plot.classList.add('plan-hr-msg');
      plot.textContent = r ? r.message : 'Forecasting heart rate…';
    }
    clear(hr.el,
      h('div', { class: 'strip-head', title: tip }, h('span', {}, r?.label || 'Heart rate (bpm)', fullscreenButton(hr.el)), h('span', { class: 'plan-keys' }, keys)),
      plot,
      r?.ok ? h('div', { class: 'plan-hr-note muted', title: tip }, r.notes.join(' ')) : null);
    if (!r?.ok) return;
    const series = [{ label: 'Median', color: VGA.navy }];
    const data = [r.x, r.median];
    const bands = [];
    for (const lv of r.levels) {
      series.push({ label: `${lv} % low`, line: false }, { label: `${lv} % high`, line: false });
      data.push(r.bands[lv][0], r.bands[lv][1]);
      bands.push({ lower: data.length - 2, upper: data.length - 1, level: lv, color: VGA.navy, of: 1 });
    }
    hr.chart = chart(plot, { group: ctx.chartGroup, zoom: true, series, bands, x: { format: r.x_format }, y: { format: r.y_format }, data });
  }

  // A header click sorts by that column: ascending, then descending, then back to the order along the route.
  function renderSplits(res) {
    const sp = res.splits;
    const cols = sp.columns;
    if (splitSort && !cols.some((c) => c.key === splitSort.key)) splitSort = null;
    let rows = sp.rows;
    if (splitSort) {
      const { key, dir } = splitSort;
      const missing = (r) => r.num[key] == null;
      rows = [...rows].sort((a, b) => missing(a) - missing(b) || dir * (a.num[key] - b.num[key]));
    }
    const head = h('tr', {}, cols.map((c) => {
      const on = splitSort?.key === c.key ? splitSort.dir : 0;
      return h('th', {
        class: c.align === 'right' ? 'num' : null, 'data-key': c.key, title: 'Sort by this column',
        'aria-sort': on > 0 ? 'ascending' : on < 0 ? 'descending' : 'none',
        onclick: () => {
          splitSort = on > 0 ? { key: c.key, dir: -1 } : on < 0 ? null : { key: c.key, dir: 1 };
          renderSplits(res);
        },
      }, c.title, on > 0 ? ' ▲' : on < 0 ? ' ▼' : null);
    }));
    const body = h('tbody', {}, rows.map((r) => {
      const cls = [r.kind === 'distance' ? null : 'split-waypoint', r.x === splitAt ? 'highlighted' : null].filter(Boolean).join(' ');
      const tr = h('tr', { class: cls || null, title: 'Show on the profile and map' },
        cols.map((c) => h('td', { class: c.align === 'right' ? 'num' : null }, r[c.key])));
      tr.addEventListener('click', () => {
        splitAt = r.x;
        body.querySelector('tr.highlighted')?.classList.remove('highlighted');
        tr.classList.add('highlighted');
        ctx.cursorTo?.(r.x);
      });
      return tr;
    }));
    clear(splitsHead,
      h('span', { class: 'plan-splits-title' }, h('b', {}, sp.title), res.interval_label ? h('span', { class: 'muted' }, ` Intervals ${res.level} %, ${res.interval_label}`) : null),
      saveSplits);
    clear(splitsBox, h('table', {}, h('thead', {}, head), body));
    if (!ctx.slots.splits.contains(splitsEl)) ctx.slots.splits.append(splitsEl);
  }

  function renderSegment(res) {
    const seg = res.segment;
    segBox.hidden = !seg;
    if (!seg) return;
    const zoomBtn = h('button', { type: 'button', title: 'The profile and strips show only this stretch; double-click a chart for the whole route' }, 'Zoom to selection');
    zoomBtn.addEventListener('click', () => ctx.profile?.zoomTo(seg.x0, seg.x1));
    const add = h('button', { type: 'button' }, 'Add as technical section');
    add.addEventListener('click', async () => {
      const pct = await promptBox(`Extra effort (%) on ${seg.technical_range} ${res.dist_unit}:`, { title: 'Technical section', value: '20' });
      if (pct == null) return;
      const text = technical.value.trimEnd();
      technical.value = (text ? text + '\n' : '') + `${seg.technical_range} ${pct}`;
      settings.technical = technical.value;
      run();
    });
    clear(segBox, h('legend', {}, 'Selection'),
      h('table', { class: 'kv' }, h('tbody', {}, seg.rows.map((r) => h('tr', {}, h('th', {}, r.label), h('td', {}, r.value))))),
      h('div', { class: 'button-row' }, zoomBtn, add));
  }

  function clearOutputs() {
    last = null;
    while (charts.length) charts.pop().destroy();
    hr.chart?.destroy();
    hr.chart = hr.el = null;
    metricsEl.remove();
    recordedEl.remove();
    stripsEl.remove();
    splitsEl.remove();
    overlay.el.hidden = true;
    clear(el, empty);
  }

  // ---- events ----
  ctx.bus.on('route-selected', async (det) => {
    seq++;
    rid = det ? det.id : null;
    rangeX = null;
    last = null;
    splitSort = splitAt = null;
    showError('');
    if (!rid) return clearOutputs();
    const want = rid;
    let saved = null;
    try {
      saved = (await ctx.api.get(ctx.p(`/routes/${rid}/plan/settings`), { quiet: true })).settings;
    } catch {
      /* no saved settings: start from the defaults */
    }
    await Promise.all([curvesReady, fitsReady]);
    if (want !== rid) return;
    settings = { ...DEFAULTS, ...(saved || {}) };
    // Saved settings can go stale (a deleted curve): fall back to the defaults rather than show nothing.
    // (Not when a newer request superseded this one, as selecting the route again does.)
    if ((await run()) === false && saved && want === rid && !last) {
      const why = error.textContent;
      settings = { ...DEFAULTS };
      if (await run()) showError(`The saved settings were not usable (${why}); showing the defaults.`);
    }
  });
  ctx.bus.on('settings-changed', () => {
    if (rid && last) run();
  });
  ctx.bus.on('route-surfaces-changed', (r) => {
    if (r === rid && last) run(); // its map labels arrived: the model's curves, TAP and the HR strip read them
  });
  // A new, renamed, deleted or newly current fit can change the plan: its model, TAP, GAP and forecast.
  const fitsChanged = async () => {
    hr.key = null;
    await loadFits().catch((e) => showError('Could not list run fits: ' + e.message));
    if (!rid || !last) return;
    if (settings.fit && !fits.some((f) => f.id === settings.fit)) { // a deleted fit: the current one instead
      settings.fit = null;
      settings.level = 68;
    }
    run();
  };
  ctx.bus.on('fits-changed', fitsChanged);
  ctx.bus.on('job-finished', (job) => /fit/.test(job.kind) && fitsChanged());
  ctx.bus.on('range-selected', (r) => {
    rangeX = r ? [r.x0, r.x1] : null;
    if (rid && last) run();
  });
}
