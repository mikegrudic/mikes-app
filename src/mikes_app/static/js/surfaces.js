// Where trail runs and routes are on road and where on trail, labelled by the server's surface_labels job from
// OpenStreetMap. Map data already on this computer is used as it is; map tiles are downloaded from Overpass only
// once the user agrees, which also has them downloaded after each sync or import until the Garmin menu turns it off.

import { h, clear, confirmBox, messageBox } from './ui.js';

const TITLE = 'Look up trail maps';
const QUESTION = 'Find where your trail runs are on road and where on trail? This downloads OpenStreetMap’s roads ' +
  'and trails around them from Overpass (overpass-api.de), in map tiles about 4 km square. Nothing about the runs is sent.';
let asked = false; // the question shows at most once per page load
const followed = new Set();
const handled = new Set();

export function follow(ctx, job) {
  if (!job || followed.has(job.id)) return;
  followed.add(job.id);
  ctx.jobs.refresh();
  ctx.jobs.follow(job.id, { onDone: (j) => ended(ctx, j, !ctx.jobs.active().some((a) => a.id === j.id)) });
}

// The profile's agreement (true, false, or null when never asked), kept for the Garmin menu's tick; then labels
// anything not labelled yet from the map data on this computer.
export async function load(ctx) {
  try {
    const r = await ctx.api.post(ctx.p('/surfaces/label'), { fetch: false }, { quiet: true });
    ctx.mapConsent = r.consent;
    follow(ctx, r.job);
  } catch {
    ctx.mapConsent = null;
  }
}

async function agree(ctx) {
  const s = await ctx.api.get(ctx.p('/surfaces'));
  if (s.consent) return true;
  const ok = await confirmBox(`${s.confirm}\n\nOnce you agree, tiles are also downloaded after each Garmin sync or FIT ` +
    'import; untick Garmin > Look up trail maps after imports to stop that.', { title: TITLE, ok: 'Look up' });
  if (ok) ctx.mapConsent = (await ctx.api.put(ctx.p('/surfaces/consent'), { allow: true })).consent;
  return ok;
}

async function start(ctx, quiet = false) {
  const r = await ctx.api.post(ctx.p('/surfaces/label'), { fetch: true, ask: true }, { quiet });
  follow(ctx, r.job);
  return r.job;
}

// Garmin > Look up trail maps…: asks the first time, then labels and downloads, or shows the job running.
export async function lookUp(ctx) {
  if (!(await agree(ctx))) return null;
  const job = await start(ctx);
  if (!job) messageBox('Every trail run and route is already labelled and has the map data it needs.', { title: TITLE });
  return job;
}

// The one-time question in the message reporting a sync's or an import's new activities, when the server says to
// ask; null otherwise. "Look up" agrees and starts; "Not now" records the decline; closing answers nothing.
export function question(ctx, ask) {
  if (!ask || asked || ctx.mapConsent != null) return null;
  asked = true;
  const answer = async (allow) => {
    try {
      ctx.mapConsent = (await ctx.api.put(ctx.p('/surfaces/consent'), { allow }, { quiet: true })).consent;
      let done = 'No map tiles will be downloaded. Garmin > Look up trail maps… can still do it.';
      if (allow) {
        await start(ctx, true);
        done = 'Looking up trail maps; the labels show in Data and Modeling as they arrive.';
      }
      clear(box, h('p', {}, done));
    } catch (e) {
      clear(box, h('p', { class: 'error-text' }, e.message));
    }
  };
  const box = h('div', { class: 'message-ask' }, h('p', {}, QUESTION), h('div', { class: 'message-ask-buttons' },
    h('button', { type: 'button', onclick: () => answer(true) }, 'Look up'),
    h('button', { type: 'button', onclick: () => answer(false) }, 'Not now')));
  return box;
}

// Garmin > Look up trail maps after imports: off stops the downloads; on is a first lookup, asking as it does.
export async function toggleAuto(ctx) {
  if (!ctx.mapConsent) return lookUp(ctx);
  ctx.mapConsent = (await ctx.api.put(ctx.p('/surfaces/consent'), { allow: false })).consent;
  ctx.status('Map tiles will not be downloaded after imports');
}

// A sync labels what it brought (downloading tiles only with the agreement); an upload starts its own.
export async function finished(ctx, job) {
  if (job.kind === 'garmin_sync') {
    try {
      follow(ctx, (await ctx.api.post(ctx.p('/surfaces/label'), { fetch: true }, { quiet: true })).job);
    } catch {
      /* labelled on the next page load */
    }
  }
  if (job.kind === 'surface_labels') ended(ctx, job);
}

async function ended(ctx, job, report = false) {
  if (handled.has(job.id)) return;
  handled.add(job.id);
  if (report && job.status === 'failed') messageBox(job.error || 'Labelling failed.', { title: TITLE, icon: 'error' });
  if (job.status === 'done' || job.status === 'stopped') {
    try {
      const r = await ctx.api.get(ctx.p(`/jobs/${job.id}/result`), { quiet: true });
      if (r.runs || r.routes || r.tiles) ctx.status(r.summary);
    } catch {
      /* the status bar keeps the job's state */
    }
  }
  ctx.bus.emit('surfaces-changed');
}
