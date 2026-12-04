// Placeholder for the Model panel.

import { h } from './ui.js';

export function mount(el, ctx) {
  el.append(h('div', { class: 'sunken-panel placeholder' }, 'Model: not built yet.'));
}
