// Where activities start, named by the server's place_lookup job (OpenStreetMap Nominatim). Nothing is looked up
// until the user agrees once; that agreement also has new activities looked up after each sync or import, which
// the Garmin menu can turn off again.

import { confirmBox, messageBox } from './ui.js';

const TITLE = 'Look up places';
const followed = new Set();
const handled = new Set(); // lookup jobs whose end has been dealt with, seen by follow() or the status bar

// Show a lookup job in the status bar and, once it ends, redraw what shows places. A short lookup can end between
// two polls of the status bar, so its end is watched here too.
export function follow(ctx, job) {
  if (!job || followed.has(job.id)) return;
  followed.add(job.id);
  ctx.jobs.refresh();
  // the status bar reports a failure of a job it has seen running; one it never saw is reported here
  ctx.jobs.follow(job.id, { onDone: (j) => ended(ctx, j, !ctx.jobs.active().some((a) => a.id === j.id)) });
}

// The profile's agreement (true, false, or null when never asked), kept for the Garmin menu's tick.
export async function loadConsent(ctx) {
  try {
    ctx.placeConsent = (await ctx.api.get(ctx.p('/places'), { quiet: true })).consent;
  } catch {
    ctx.placeConsent = null;
  }
}

async function agree(ctx) {
  const p = await ctx.api.get(ctx.p('/places'));
  if (p.consent) return true;
  const ok = await confirmBox(`${p.confirm}\n\nOnce you agree, the places of new activities are also looked up after ` +
    'each Garmin sync or FIT import; untick Garmin > Look up places after imports to stop that.', { title: TITLE, ok: 'Look up' });
  if (ok) ctx.placeConsent = (await ctx.api.put(ctx.p('/places/consent'), { allow: true })).consent;
  return ok;
}

// Garmin > Look up places…: asks the first time, then starts the lookup, or shows the one running.
export async function lookUpPlaces(ctx) {
  if (!(await agree(ctx))) return null;
  const r = await ctx.api.post(ctx.p('/places/lookup'), { auto: false });
  if (r.job) follow(ctx, r.job);
  else messageBox('Every activity’s start has been looked up already.', { title: TITLE });
  return r.job;
}

// Garmin > Look up places after imports: off stops the automatic lookups; on is a first lookup, asking as it does.
export async function toggleAuto(ctx) {
  if (!ctx.placeConsent) return lookUpPlaces(ctx);
  ctx.placeConsent = (await ctx.api.put(ctx.p('/places/consent'), { allow: false })).consent;
  ctx.status('Places of new activities will not be looked up');
}

// A sync looks up the places of what it brought (the server does nothing unless the user agreed; an import's
// upload starts its own); a finished lookup has the tables that show places redrawn.
export async function finished(ctx, job) {
  if (job.kind === 'garmin_sync' && ctx.placeConsent) {
    try {
      follow(ctx, (await ctx.api.post(ctx.p('/places/lookup'), { auto: true }, { quiet: true })).job);
    } catch {
      /* places stay blank until the next lookup */
    }
  }
  if (job.kind === 'place_lookup') ended(ctx, job);
}

async function ended(ctx, job, report = false) {
  if (handled.has(job.id)) return;
  handled.add(job.id);
  if (report && job.status === 'failed') messageBox(job.error || 'The lookup failed.', { title: TITLE, icon: 'error' });
  if (job.status === 'done' || job.status === 'stopped') {
    try {
      ctx.status((await ctx.api.get(ctx.p(`/jobs/${job.id}/result`), { quiet: true })).summary);
    } catch {
      /* no result: the status bar keeps the job's state */
    }
  }
  ctx.bus.emit('places-changed');
}
