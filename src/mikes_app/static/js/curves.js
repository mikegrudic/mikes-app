// The grade-adjustment library: every curve, importing and deleting, and which are current for roads and trails.
// Opened from the Pacing Plan, the Vertmaxxer side tab and the Profile menu, with or without a route.

import { h, clear, dialog, messageBox, confirmBox, renderTable } from './ui.js';

export const KINDS = { builtin: 'Built-in', imported: 'Imported', fitted: 'Fitted' };
const SURFACES = ['road', 'trail'];

// "road", "trail" or "road, trail" for the slots a curve is current in
export const currentIn = (cur, c) => SURFACES.filter((k) => cur[k] === c.id).join(', ');

export async function curvesDialog(ctx) {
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
      { key: 'used_str', title: 'Used by', width: '110px', tip: (c) => (c.searches ? 'Planning a route as searched needs the grade adjustments its search used' : '') },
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
    const c = await importCurve(ctx);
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

// Resolves to the imported curve, or null.
export async function importCurve(ctx) {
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
        ctx.bus.emit('curves-changed');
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
