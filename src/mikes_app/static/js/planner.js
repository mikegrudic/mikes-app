// Placeholder for the Plan panel.

import { h } from './ui.js';

export function mount(el, ctx) {
  el.append(h('div', { class: 'sunken-panel placeholder' }, 'Plan: not built yet.'));
}
