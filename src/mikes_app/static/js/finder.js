// Placeholder for the Find panel.

import { h } from './ui.js';

export function mount(el, ctx) {
  el.append(h('div', { class: 'sunken-panel placeholder' }, 'Find: not built yet.'));
}
