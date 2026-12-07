// Garmin sync, the same from the Garmin menu and the Model tab: a dialog that gets the profile a key when it has
// none (pasted, or this machine's own key copied by the server) or lets the stored one be replaced or removed,
// then starts the sync job, as far back as chosen. The key goes to the server and never comes back.

import { h, dialog, messageBox, confirmBox } from './ui.js';
import { question as placesQuestion } from './places.js';
import { question as surfacesQuestion } from './surfaces.js';

// Show the dialog; resolves to the started job, or null when nothing was started.
export async function garminSync(ctx) {
  const g = await ctx.api.get(ctx.p('/garmin'));
  if (g.unavailable) {
    await messageBox(g.unavailable, { title: 'Garmin sync', icon: 'error' });
    return null;
  }
  const keyIn = h('input', { type: 'password', class: 'wide', autocomplete: 'off', 'aria-label': 'Personal API key',
    placeholder: g.has_key ? 'paste a new key to replace the stored one' : 'paste the key here' });
  const err = h('div', { class: 'error-text' });
  const where = h('a', { href: g.key_page, target: '_blank', rel: 'noopener' }, 'Garmin Connect > Settings > Personal API token');
  const body = g.has_key
    ? [h('p', {}, 'Downloads new runs and virtual rides from Garmin Connect. This profile has a Garmin key stored.'),
      h('div', { class: 'field-row-stacked' }, h('label', {}, 'To replace it, paste a new key from ', where, ':'), keyIn)]
    : [h('p', {}, 'Downloads new runs and virtual rides from Garmin Connect. This profile has no Garmin key yet.'),
      h('div', { class: 'field-row-stacked' }, h('label', {}, 'Create one under ', where, ' and paste it here:'), keyIn),
      g.local_key ? h('p', {}, `This computer already has a Garmin key, in ${g.local_key.where}. “Use this computer’s key” copies it into the profile.`) : null];
  const back = sinceControl();
  const buttons = g.has_key
    ? [{ label: 'Sync', value: 'sync', default: true }, { label: 'Remove key', value: 'remove' }, { label: 'Cancel', value: false }]
    : [{ label: 'Save and sync', value: 'sync', default: true },
      ...(g.local_key ? [{ label: 'Use this computer’s key', value: 'local' }] : []),
      { label: 'Cancel', value: false }];

  const v = await dialog({
    title: 'Garmin sync',
    width: 460,
    body: [...body, back.el, err],
    buttons,
    onButton: async (v) => {
      err.textContent = '';
      try {
        if ((v === 'sync' || v === 'local') && (err.textContent = back.problem())) return false;
        if (v === 'sync') {
          const key = keyIn.value.trim();
          if (!key && !g.has_key) {
            err.textContent = 'Paste a key first.';
            return false;
          }
          if (key) await ctx.api.put(ctx.p('/garmin/key'), { key }, { quiet: true });
        } else if (v === 'local') {
          await ctx.api.post(ctx.p('/garmin/key/local'), { source: g.local_key.source }, { quiet: true });
        } else if (v === 'remove') {
          if (!(await confirmBox('Remove the Garmin key stored for this profile?', { title: 'Garmin sync', ok: 'Remove' }))) return false;
          await ctx.api.del(ctx.p('/garmin/key'), { quiet: true });
        }
      } catch (e) {
        err.textContent = e.message;
        return false;
      }
      return true;
    },
  }).result;
  keyIn.value = '';
  if (v === 'remove') {
    ctx.status('Garmin key removed');
    return null;
  }
  if (v !== 'sync' && v !== 'local') return null;
  return ctx.jobs.start('garmin_sync', back.params());
}

// "How far back": new since the latest activity (the job's default), since a date, or everything.
function sinceControl() {
  const uid = Math.random().toString(36).slice(2, 7);
  const today = new Date().toLocaleDateString('en-CA'); // YYYY-MM-DD, local
  const radios = {};
  const option = (value, label, ...extra) => {
    const id = `g-since-${value}-${uid}`;
    radios[value] = h('input', { type: 'radio', name: `g-since-${uid}`, id, value, checked: value === 'latest' });
    return h('div', { class: 'field-row' }, radios[value], h('label', { for: id }, label), ...extra);
  };
  const dateIn = h('input', { type: 'date', max: today, 'aria-label': 'Start date', oninput: () => (radios.date.checked = true) });
  const el = h('fieldset', {}, h('legend', {}, 'How far back'),
    option('latest', 'New since my latest activity'),
    option('date', 'Since a date', dateIn),
    option('all', 'Everything'),
    h('p', { class: 'muted' }, 'Going far back downloads each missing run or ride one at a time, about a second apiece; ' +
      'activities already in the library are skipped. Stop keeps what has arrived, and syncing again with the same ' +
      'choice carries on.'));
  const chosen = () => Object.keys(radios).find((k) => radios[k].checked);
  return {
    el,
    problem: () => (chosen() !== 'date' ? '' : !dateIn.value ? 'Choose a start date.' : dateIn.value > today ? 'The start date is in the future.' : ''),
    params: () => ({ latest: {}, date: { since: dateIn.value }, all: { since: 'all' } })[chosen()],
  };
}

// A finished sync job, wherever it was started: its summary in the status bar and in one box, which also carries
// the job's suggestion to fit the model and the offer to refit current fits with the new sessions, when there are.
export async function finished(ctx, job) {
  if (job.kind !== 'garmin_sync' || (job.status !== 'done' && job.status !== 'stopped')) return;
  let res;
  try {
    res = await ctx.jobs.result(job.id);
  } catch {
    return;
  }
  if (!res?.summary) return;
  ctx.status(res.summary);
  const refits = Object.entries(res.refit || {});
  const lines = [res.summary, res.fit_note];
  if (refits.length) {
    lines.push(`Refit the newest window of the current ${refits.map(([sport]) => sport).join(' and ')} fit with the ` +
      'new sessions? (Warm start; the bands come from the jackknife, centred on the estimate.)');
  }
  const buttons = refits.length
    ? [{ label: 'Refit', value: 'refit', default: true }]
    : [{ label: 'OK', value: false, default: true }];
  if (res.fit_note) buttons.push({ label: 'Open Data and Modeling', value: 'open' });
  if (refits.length) buttons.push({ label: 'Not now', value: false });
  // with, the first time new activities have GPS starts, the question whether to look up their places, and the first
  // time trail runs arrive, whether to download map tiles for their surfaces
  const asks = [placesQuestion(ctx, res.ask_places), surfacesQuestion(ctx, res.ask_surfaces)];
  const v = await messageBox([lines.filter(Boolean).join('\n\n'), ...asks], { title: 'Garmin sync', buttons });
  if (v === 'refit') for (const [, params] of refits) await ctx.jobs.start('fit', params);
  if (v === 'refit' || v === 'open') ctx.showTab('model');
}
