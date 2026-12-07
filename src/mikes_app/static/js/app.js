// Application shell: profile choice, menu bar, top-level tabs, status bar with the running job.

import { api } from './api.js';
import { h, clear, load, save, tabs, menuBar, messageBox, promptBox, dialog, holdButton } from './ui.js';
import * as routes from './routes.js';
import * as model from './model.js';
import * as predict from './predict.js';
import * as garmin from './garmin.js';
import * as places from './places.js';
import * as surfaces from './surfaces.js';
import { curvesDialog } from './curves.js';

const PANELS = [
  { id: 'routes', label: 'Routes and Planning', mod: routes },
  { id: 'model', label: 'Data and Modeling', mod: model },
  { id: 'predict', label: 'Predict', mod: predict },
];

const LIVE = new Set(['queued', 'running']);

const DOCS_URL = 'https://mikes-app.readthedocs.io/';

function makeBus() {
  const subs = new Map();
  return {
    on(type, fn) {
      if (!subs.has(type)) subs.set(type, new Set());
      subs.get(type).add(fn);
      return () => subs.get(type).delete(fn);
    },
    emit(type, detail) {
      for (const fn of [...(subs.get(type) || [])]) {
        try {
          fn(detail);
        } catch (e) {
          console.error(`handler for ${type} failed`, e);
        }
      }
    },
  };
}

async function main() {
  const app = document.getElementById('app');
  const statusMsg = document.getElementById('status-msg');
  const meta = await api.get('/meta');

  let profiles = meta.profiles;
  if (!profiles.length) {
    if (!meta.local_mode) return messageBox('This server has no profiles.', { icon: 'error' });
    const name = (await promptBox('Name for the first profile:', { title: 'Welcome', value: 'Me' })) || 'Me';
    profiles = [await api.post('/profiles', { name })];
  }
  const profile = profiles.find((p) => p.id === load('pid')) || profiles[0];
  save('pid', profile.id);
  document.getElementById('title').textContent = `Mike's App - ${profile.name}`;

  const phoneQuery = matchMedia('(max-width: 760px), (pointer: coarse)');
  const bus = makeBus();
  const ctx = {
    api,
    meta,
    pid: profile.id,
    profile,
    units: profile.units,
    bus,
    phone: phoneQuery.matches,
    p: (path) => `/p/${profile.id}${path}`,
    status: (msg) => (statusMsg.textContent = msg || ''),
    jobs: null,
    showTab: null,
    settings: null, // the profile's settings (Profile → Settings…); 'settings-changed' on the bus when they change
    placeConsent: null, // whether the user agreed to look up places (places.js)
    mapConsent: null, // whether the user agreed to download map tiles (surfaces.js)
  };
  try {
    ctx.settings = (await api.get(ctx.p('/settings'), { quiet: true })).settings;
  } catch {
    /* the panels fall back to the server's own defaults */
  }
  const setPhone = () => {
    ctx.phone = phoneQuery.matches;
    document.body.classList.toggle('phone', ctx.phone);
  };
  setPhone();
  phoneQuery.addEventListener('change', () => {
    setPhone();
    bus.emit('layout', { phone: ctx.phone });
  });

  ctx.jobs = jobController(ctx, document.getElementById('status-job'));
  bus.on('job-finished', (job) => garmin.finished(ctx, job));
  bus.on('job-finished', (job) => places.finished(ctx, job));
  places.loadConsent(ctx); // for the Garmin menu's tick
  bus.on('job-finished', (job) => surfaces.finished(ctx, job));
  surfaces.load(ctx); // the tick, and labels for runs and routes from map data already here

  // Panels mount the first time they are shown.
  const mounted = new Set();
  const top = tabs(PANELS.map(({ id, label }) => ({ id, label })), {
    cls: 'top-tabs',
    onChange: (id) => {
      save('tab', id);
      if (mounted.has(id)) return;
      mounted.add(id);
      const panel = PANELS.find((p) => p.id === id);
      Promise.resolve()
        .then(() => panel.mod.mount(top.panels[id], ctx))
        .catch((e) => {
          console.error(e);
          top.panels[id].append(h('p', { class: 'error-text' }, `${panel.label} failed to load: ${e.message}`));
        });
    },
  });
  ctx.showTab = (id) => top.select(id);
  window.mikesApp = ctx; // for poking at from the browser console
  document.getElementById('workspace').replaceWith(top.el);

  menuBar(document.getElementById('menubar'), [
    {
      label: 'File',
      items: () => [
        { label: 'Import route…', onClick: () => { top.select('routes'); bus.emit('import-route'); } },
        // once the Routes panel has mounted
        ...(ctx.exportItems ? [{ separator: true }, ...ctx.exportItems('Export route: ')] : []),
      ],
    },
    {
      label: 'Garmin',
      items: () => [
        { label: 'Sync…', onClick: () => garmin.garminSync(ctx) },
        { separator: true },
        { label: 'Look up places…', onClick: () => places.lookUpPlaces(ctx) },
        { label: 'Look up places after imports', checked: !!ctx.placeConsent, onClick: () => places.toggleAuto(ctx) },
        { separator: true },
        { label: 'Look up trail maps…', onClick: () => surfaces.lookUp(ctx) },
        { label: 'Look up trail maps after imports', checked: !!ctx.mapConsent, onClick: () => surfaces.toggleAuto(ctx) },
      ],
    },
    {
      label: 'View',
      items: () => [
        { label: 'Imperial units', checked: ctx.units === 'imperial', onClick: () => setUnits(ctx, 'imperial') },
        { label: 'Metric units', checked: ctx.units === 'metric', onClick: () => setUnits(ctx, 'metric') },
      ],
    },
    {
      label: 'Profile',
      items: () => [
        ...profiles.map((p) => ({ label: p.name, checked: p.id === ctx.pid, onClick: () => switchProfile(p.id) })),
        { separator: true },
        { label: 'Settings…', onClick: () => settingsDialog(ctx, profile.name) },
        { label: 'Grade adjustments…', onClick: () => curvesDialog(ctx) },
        { label: 'New…', disabled: !meta.local_mode, onClick: () => newProfile() },
        { separator: true },
        { label: 'Delete all fits…', onClick: () => deleteAllFits(ctx, profile.name) },
      ],
    },
    {
      label: 'Help',
      items: [
        { label: 'Documentation', onClick: () => openLink(DOCS_URL) },
        { separator: true },
        { label: 'About Mike’s App…', onClick: () => about(ctx) },
      ],
    },
  ]);

  top.select(load('tab', 'routes'));
  app.hidden = false;
  ctx.status('Ready');
}

// Units and profile changes alter every display string, so the page reloads and every panel starts fresh.
async function setUnits(ctx, units) {
  if (units === ctx.units) return;
  await ctx.api.patch(ctx.p(''), { units });
  location.reload();
}

function switchProfile(pid) {
  save('pid', pid);
  location.reload();
}

async function newProfile() {
  const name = await promptBox('Name for the new profile:', { title: 'New profile' });
  if (!name) return;
  const p = await api.post('/profiles', { name });
  switchProfile(p.id);
}

// Every fit of the profile, after the button is held down: one press cannot do it by accident.
async function deleteAllFits(ctx, profileName) {
  const fits = (await ctx.api.get(ctx.p('/fits'))).fits;
  if (!fits.length) return messageBox(`${profileName} has no fits.`, { title: 'Delete all fits' });
  const by = {};
  for (const f of fits) by[f.sport] = (by[f.sport] || 0) + 1;
  const kinds = Object.entries(by).map(([s, n]) => `${n} ${s}`).join(', ');
  const err = h('div', { class: 'error-text' });
  const d = dialog({
    title: 'Delete all fits',
    body: h('div', {},
      h('p', {}, `Delete all ${fits.length} fits of ${profileName} (${kinds}): their parameters, checks, draws and `
        + 'baselines. Published grade adjustments are kept. Plans and searches tied to a fit go back to the current one, '
        + 'and there will be none until the next fit. This cannot be undone.'),
      h('div', { class: 'button-row' }, holdButton('Hold to delete all fits', async () => {
        try {
          const r = await ctx.api.del(ctx.p('/fits'));
          d.close(true);
          ctx.bus.emit('fits-changed');
          ctx.status(`Deleted ${r.deleted} fits.`);
        } catch (e) {
          err.textContent = e.message;
        }
      })),
      err),
    buttons: [{ label: 'Cancel', value: false, default: true }],
    width: 400,
  });
}

// The profile's settings, each with the server's one-line explanation: a number of metres, or a choice.
async function settingsDialog(ctx, profileName) {
  const r = await ctx.api.get(ctx.p('/settings'));
  const err = h('div', { class: 'error-text' });
  const inputs = {};
  const choice = (f) => f.kind === 'choice';
  const rows = r.fields.map((f) => {
    const id = `set-${f.key}`;
    inputs[f.key] = choice(f)
      ? h('select', { id, name: f.key, value: r.settings[f.key], class: 'settings-choice' }, f.options.map((o) => h('option', { value: o.value }, o.label)))
      : h('input', { type: 'number', id, name: f.key, min: f.min, max: f.max, step: 'any', value: r.settings[f.key], class: 'settings-num' });
    return h('div', { class: 'settings-row' },
      h('div', { class: 'field-row' }, h('label', { for: id, class: 'settings-label' }, f.label), inputs[f.key], choice(f) ? null : h('span', {}, f.unit),
        h('span', { class: 'muted settings-default' }, `default ${f.default_str}`)),
      h('p', { class: 'settings-help' }, f.help));
  });
  await dialog({
    title: `Settings – ${profileName}`,
    width: 460,
    body: [h('p', {}, 'Settings for this profile; lengths are in metres.'), ...rows, err],
    buttons: [{ label: 'OK', value: true, default: true }, { label: 'Cancel', value: false }, { label: 'Defaults', value: 'reset' }],
    onButton: async (v) => {
      if (v === 'reset') {
        for (const f of r.fields) inputs[f.key].value = f.default;
        return false;
      }
      if (!v) return true;
      const body = {};
      for (const f of r.fields) {
        if (choice(f)) {
          body[f.key] = inputs[f.key].value;
          continue;
        }
        const x = Number(inputs[f.key].value);
        if (inputs[f.key].value === '' || !Number.isFinite(x)) {
          err.textContent = `${f.label}: enter a number of metres.`;
          return false;
        }
        body[f.key] = x;
      }
      try {
        const out = await ctx.api.put(ctx.p('/settings'), body, { quiet: true });
        const changed = r.fields.some((f) => out.settings[f.key] !== ctx.settings?.[f.key]);
        ctx.settings = out.settings;
        if (changed) ctx.bus.emit('settings-changed', ctx.settings);
        ctx.status('Settings saved');
        return true;
      } catch (e) {
        err.textContent = e.message;
        return false;
      }
    },
  }).result;
}

// Open href as a clicked link: a browser opens a new tab, and the desktop window passes it to the system browser,
// which it does for a clicked target=_blank link but not for window.open.
function openLink(href) {
  const a = h('a', { href, target: '_blank', rel: 'noopener' });
  document.body.append(a);
  a.click();
  a.remove();
}

const KIND = { uv_tool: 'Installed with uv tool', editable: 'Development checkout', other: 'Installed another way' };
const short = (sha) => (sha ? sha.slice(0, 7) : '');
const day = (iso) => (iso ? new Date(iso).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' }) : '');
const named = (v) => (v.commit ? `commit ${short(v.commit)}` : `version ${v.version}`);

// Help > About: the version and how it is installed; a check of GitHub for newer commits (only when asked), the
// update of a uv tool install as a job, and a restart onto the update.
async function about(ctx) {
  const info = await ctx.api.get('/about');
  const date = h('span', { class: 'about-date' }, info.date ? `, ${day(info.date)}` : '');
  const out = h('div', { class: 'about-out' });
  const err = h('div', { class: 'error-text' });
  const checkBtn = h('button', { type: 'button' }, 'Check for updates');
  const updateBtn = h('button', { type: 'button', hidden: !info.can_update }, 'Update');
  const restartBtn = h('button', { type: 'button', hidden: true }, 'Restart now');
  const offerRestart = (text) => {
    clear(out, h('p', {}, info.can_restart ? text : `${text} Restart the app to use it.`));
    restartBtn.hidden = !info.can_restart;
  };
  let stopFollowing = null;

  checkBtn.onclick = async () => {
    checkBtn.disabled = true;
    err.textContent = '';
    clear(out, h('p', {}, 'Checking GitHub…'));
    try {
      showCheck(await ctx.api.post('/updates/check', {}, { quiet: true }));
    } catch (e) {
      clear(out);
      err.textContent = e.message;
    } finally {
      checkBtn.disabled = false;
    }
  };
  function showCheck(r) {
    if (r.date && !info.date) date.textContent = `, ${day(r.date)}`;
    const note = r.note ? h('p', { class: 'muted' }, r.note) : null;
    if (r.up_to_date) return clear(out, h('p', {}, 'Up to date with GitHub.'), note);
    if (r.behind_by == null) {
      return clear(out, h('p', {}, `GitHub’s main is at ${short(r.head)}; this copy is at ${short(r.commit)}.`), note);
    }
    const more = r.behind_by - r.commits.length;
    clear(out,
      h('p', {}, `${r.behind_by} new commit${r.behind_by === 1 ? '' : 's'} on GitHub:`),
      h('ul', { class: 'about-commits' }, r.commits.map((c) =>
        h('li', {}, h('code', {}, short(c.sha)), ' ', c.subject, ' ', h('span', { class: 'muted' }, day(c.date))))),
      more > 0 ? h('p', { class: 'muted' }, `and ${more} older`) : null,
      note);
  }

  updateBtn.onclick = async () => {
    err.textContent = '';
    let job;
    try {
      job = await ctx.api.post(ctx.p('/update'), {}, { quiet: true });
    } catch (e) {
      err.textContent = e.message;
      return;
    }
    updateBtn.disabled = checkBtn.disabled = true;
    ctx.jobs.refresh();
    clear(out, h('p', {}, 'Updating with uv tool upgrade…'));
    stopFollowing = ctx.jobs.follow(job.id, {
      onDone: async (j) => {
        updateBtn.disabled = checkBtn.disabled = false;
        if (j.status !== 'done') {
          clear(out);
          err.textContent = `The update ${j.status}${j.error ? `: ${j.error}` : ''}. uv’s output is in the job’s log.txt.`;
          return;
        }
        const r = await ctx.jobs.result(j.id);
        if (r.updated) offerRestart(`Updated to ${named(r.after)}.`);
        else clear(out, h('p', {}, `Already up to date (${named(r.after)}).`));
      },
    });
  };

  restartBtn.onclick = async () => {
    err.textContent = '';
    let r;
    try {
      r = await ctx.api.post('/restart', {}, { quiet: true });
    } catch (e) {
      err.textContent = e.message;
      return;
    }
    d.close(null);
    restarting(ctx, r.instance);
  };

  const d = dialog({
    title: "About Mike's App",
    width: 440,
    body: [
      h('p', {}, h('b', {}, "Mike's App"), ` version ${info.version ?? 'unknown'}`),
      h('p', { class: 'about-commit' }, info.commit ? ['Commit ', h('code', {}, short(info.commit)), date] : 'Commit unknown'),
      h('p', { class: 'about-kind' }, KIND[info.kind] || KIND.other, info.source ? h('span', { class: 'muted' }, ` (${info.source})`) : null),
      h('p', {}, 'Heart-rate models, pacing plans and max-gain route finding.'),
      h('p', {}, 'Maps: MapLibre GL JS. Charts: uPlot. Look: 98.css. Basemaps from the USGS, OpenTopoMap and ' +
        'OpenStreetMap; hillshade from Mapzen Terrain Tiles. Attributions are shown on the map.'),
      h('fieldset', { class: 'about-updates' }, h('legend', {}, 'Updates'),
        info.howto ? h('p', {}, info.howto) : null,
        h('div', { class: 'button-row' }, checkBtn, updateBtn, restartBtn),
        out, err),
    ],
  });
  if (info.pending) offerRestart(`Installed since the app started: ${named(info.pending)}.`);
  d.result.then(() => stopFollowing?.());
}

// After a restart was accepted: wait for a new server to answer, then load the app from it. The desktop window
// closes before this matters; a browser tab waits here.
async function restarting(ctx, old) {
  ctx.status('Restarting…');
  const note = h('p', {}, 'Restarting Mike’s App…');
  dialog({ title: 'Restarting', body: note, buttons: [] });
  const t0 = Date.now();
  while (Date.now() - t0 < 90000) {
    await new Promise((r) => setTimeout(r, 500));
    try {
      const m = await ctx.api.get('/meta', { quiet: true });
      if (m.instance !== old) return location.reload();
    } catch {
      /* not back yet */
    }
  }
  note.textContent = 'The app has not come back. Its output is in restart.log in the data folder.';
}

// Status-bar job display and the helpers panels use to run jobs. Polls the active-job list: every second while
// something runs, every few seconds otherwise.
function jobController(ctx, field) {
  const label = h('span', { class: 'job-label' });
  const bar = h('span', { class: 'progress-indicator-bar' });
  const elapsed = h('span', { class: 'job-elapsed' });
  const stopBtn = h('button', { type: 'button', class: 'job-stop' }, 'Stop');
  clear(field, label, h('div', { class: 'progress-indicator segmented job-progress' }, bar), elapsed, stopBtn);

  let active = [];
  let timer = null;
  const stopping = new Set();

  stopBtn.addEventListener('click', async () => {
    const j = active[0];
    if (!j) return;
    if (stopping.has(j.id)) {
      await ctx.api.post(ctx.p(`/jobs/${j.id}/kill`));
    } else {
      stopping.add(j.id);
      await ctx.api.post(ctx.p(`/jobs/${j.id}/stop`));
    }
    render();
  });

  function render() {
    const j = active[0];
    field.hidden = !j;
    if (!j) return;
    const more = active.length > 1 ? ` (+${active.length - 1} queued)` : '';
    label.textContent = label.title = `${j.kind}: ${j.progress?.message || j.status}${more}`;
    const f = j.progress?.fraction;
    bar.style.width = f == null ? '0%' : `${Math.round(Math.max(0, Math.min(1, f)) * 100)}%`;
    const t0 = Date.parse(j.started || j.created);
    const s = Number.isFinite(t0) ? Math.max(0, Math.floor((Date.now() - t0) / 1000)) : 0;
    elapsed.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
    stopBtn.textContent = stopping.has(j.id) ? 'Kill' : 'Stop';
    stopBtn.title = stopping.has(j.id) ? 'Stop requested; Kill ends the process now' : 'Stop and keep the best result so far';
  }

  async function finished(jid) {
    stopping.delete(jid);
    let job;
    try {
      job = await ctx.api.get(ctx.p('/jobs/' + jid), { quiet: true });
    } catch {
      return;
    }
    ctx.status(`${job.kind} ${job.status}${job.error ? ': ' + job.error : ''}`);
    if (job.status === 'failed') messageBox(`${job.kind} failed: ${job.error || 'no details'}`, { title: 'Job failed', icon: 'error' });
    ctx.bus.emit('job-finished', job);
  }

  async function poll() {
    clearTimeout(timer);
    let next = 3000;
    try {
      const r = await ctx.api.get(ctx.p('/jobs?active=1'), { quiet: true });
      const prev = active;
      active = r.jobs.filter((j) => LIVE.has(j.status));
      for (const j of prev) if (!active.some((a) => a.id === j.id)) finished(j.id);
      if (active.length) next = 1000;
    } catch {
      /* server unreachable: keep the last state and retry */
    }
    render();
    timer = setTimeout(poll, next);
  }
  poll();

  return {
    // Start a job; the status bar picks it up at once. Resolves to the Job.
    async start(kind, params = {}) {
      const job = await ctx.api.post(ctx.p('/jobs'), { kind, params });
      ctx.bus.emit('job-started', job);
      poll();
      return job;
    },
    // Stream a job's events: onEvent(event) for each, then onDone(job) once it has ended. Returns a cancel function.
    follow(jid, { onEvent, onDone } = {}) {
      let alive = true;
      let after = 0;
      const tick = async () => {
        if (!alive) return;
        try {
          const r = await ctx.api.get(ctx.p(`/jobs/${jid}/events?after=${after}`), { quiet: true });
          after = r.next;
          for (const ev of r.events) onEvent?.(ev);
          if (!LIVE.has(r.status)) {
            alive = false;
            onDone?.(await ctx.api.get(ctx.p('/jobs/' + jid), { quiet: true }));
            return;
          }
        } catch {
          /* retry on the next tick */
        }
        setTimeout(tick, 1000);
      };
      tick();
      return () => (alive = false);
    },
    // Look for jobs now, e.g. after a panel submitted one through its own endpoint.
    refresh: () => poll(),
    result: (jid) => ctx.api.get(ctx.p(`/jobs/${jid}/result`)),
    stop: (jid) => ctx.api.post(ctx.p(`/jobs/${jid}/stop`)),
    kill: (jid) => ctx.api.post(ctx.p(`/jobs/${jid}/kill`)),
    active: () => active,
  };
}

// Five clicks on the title bar's icon within two seconds open a game of solitaire, loaded only then.
function solitaireTrigger(icon) {
  let clicks = [];
  icon.addEventListener('mousedown', (ev) => ev.detail > 1 && ev.preventDefault()); // no text selection
  icon.addEventListener('click', () => {
    const now = performance.now();
    clicks = [...clicks.filter((t) => now - t < 2000), now];
    if (clicks.length < 5) return;
    clicks = [];
    import('./solitaire/ui.js').then((m) => m.open()).catch((e) => console.error(e));
  });
}

solitaireTrigger(document.querySelector('.title-bar .app-icon'));

main().catch((e) => {
  console.error(e);
  document.getElementById('app').hidden = false;
  document.getElementById('status-msg').textContent = 'Failed to start: ' + e.message;
});
