// The offer made when an import or a sync brings new sessions: to fit the current fits again with them.

// {text, ok} for the fit requests `refit` ({sport: request}): the question and its button. `grow` ({sport: fit name})
// names the current fits made from ticked sessions; the new sessions are added to those in place.
export function refitQuestion(refit, grow) {
  const sports = Object.keys(refit || {});
  const added = sports.filter((s) => grow?.[s]);
  const again = sports.filter((s) => !grow?.[s]);
  const text = [];
  if (again.length) {
    text.push(`Refit the newest window of the current ${again.join(' and ')} fit with the new sessions? ` +
      '(Warm start; the bands come from the jackknife, centred on the estimate.)');
  }
  if (added.length) {
    text.push(`Add the new sessions to ${added.map((s) => `“${grow[s]}”`).join(' and ')}? ` +
      '(Made again with its own settings and checks; it keeps its name and takes the place of the stored fit.)');
  }
  return { text: text.join('\n\n'), ok: again.length ? 'Refit' : 'Add' };
}

// The requests of two batches of one import: the later batch's, except that a request adding sessions to the fit
// the earlier one added to keeps the earlier sessions too.
export function mergeRefits(a, b) {
  const out = { ...(a || {}) };
  for (const [sport, p] of Object.entries(b || {})) {
    const prev = out[sport];
    const same = prev?.replaces && prev.replaces === p.replaces;
    out[sport] = same ? { ...p, ids: [...new Set([...prev.ids, ...p.ids])] } : p;
  }
  return out;
}
