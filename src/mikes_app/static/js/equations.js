// The Equations panel of the Parameters view: the fit's model equations beside each parameter's symbol, fitted
// value, 68 % interval and unit, rendered with KaTeX. The server sends the LaTeX and every string; each parameter's
// symbol comes in its colour, tagged data-param="<name>".

import { h } from './ui.js';

let katex = null;
// KaTeX is a UMD script that sets self.katex; it loads the first time a panel draws.
const loadKatex = () => (katex ??= import('../vendor/katex/katex.min.js').then(() => self.katex));
const OPTS = {
  throwOnError: false,
  trust: (c) => c.command === '\\htmlData',
  strict: (code) => (code === 'htmlExtension' ? 'ignore' : 'warn'),
};

// eq: the summary's `equations`. Folded, only the heading shows; onToggle flips it.
export function equationsPanel(eq, { open, onToggle }) {
  const fold = h('button', { type: 'button', class: 'm-fold', title: open ? 'Hide the equations' : 'Show the equations', onclick: onToggle },
    open ? '▼' : '▶');
  const head = h('div', { class: 'm-plothead m-h4 m-eqhead' }, h('span', { class: 'm-plottitle' }, fold, ' Model equations'));
  if (!open) return head;
  const math = h('div', { class: 'm-eqmath' });
  const syms = [];
  const rows = eq.params.map((p) => {
    const sym = h('td', { class: 'm-eqsym' });
    syms.push([sym, p.tex]);
    return h('tr', { class: p.held ? 'm-eqheld' : null, title: p.tip }, sym,
      h('td', { class: 'num' }, p.value_str), h('td', { class: 'num' }, p.held ? p.note : p.interval_str), h('td', {}, p.unit));
  });
  const list = h('table', { class: 'm-eqlist' },
    h('thead', {}, h('tr', {}, h('th', {}), h('th', { class: 'num' }, 'fitted'), h('th', { class: 'num' }, eq.interval || ''), h('th', {}, 'unit'))),
    h('tbody', {}, rows));
  const box = h('div', { class: 'm-eqbox' }, h('div', { class: 'm-eqleft' }, math, h('div', { class: 'm-eqnotes' }, eq.notes.map((n) => h('p', {}, n)))), list);
  loadKatex().then((k) => {
    k.render(eq.latex, math, { ...OPTS, displayMode: true });
    for (const [el, tex] of syms) k.render(tex, el, OPTS);
    // a symbol in the equations names its parameter on hover
    const tips = Object.fromEntries(eq.params.map((p) => [p.name, p.tip]));
    for (const el of math.querySelectorAll('[data-param]')) el.title = tips[el.dataset.param] || '';
  });
  return h('div', { class: 'm-eq' }, head, box);
}
