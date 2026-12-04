// Placeholder for the Predict panel.

import { h } from './ui.js';

export function mount(el, ctx) {
  el.append(h('div', { class: 'sunken-panel placeholder' }, 'Predict: not built yet.'));
}
