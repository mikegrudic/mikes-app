// DOM helpers and Windows 95 widgets shared by every panel.

const PROPS = new Set(['value', 'checked', 'disabled', 'selected', 'hidden', 'multiple', 'readOnly', 'indeterminate']);

// h('button', {class: 'x', onclick: fn}, 'Label', child, [more children])
export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  append(el, children); // before attrs, so a <select>'s value can pick one of its options
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
    else if (PROPS.has(k)) el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  return el;
}

export function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

export function clear(el, ...children) {
  el.replaceChildren();
  return append(el, children);
}

// Per-browser preferences. Storage can be missing or throw (private mode, blocked cookies).
export function load(key, fallback = null) {
  try {
    const s = localStorage.getItem('mikes-app:' + key);
    return s == null ? fallback : JSON.parse(s);
  } catch {
    return fallback;
  }
}

export function save(key, value) {
  try {
    localStorage.setItem('mikes-app:' + key, JSON.stringify(value));
  } catch {
    /* preferences are a convenience */
  }
}

// Save a blob under a file name: a Save dialog in the desktop window, the browser's download otherwise.
export function saveBlob(blob, name) {
  const a = h('a', { href: URL.createObjectURL(blob), download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
}

export function debounce(fn, ms) {
  let t = null;
  const d = (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), ms);
  };
  d.flush = (...args) => {
    clearTimeout(t);
    fn(...args);
  };
  return d;
}

// ---- forms ---------------------------------------------------------------

// Values of a form's named controls: checkboxes give booleans, number inputs give numbers (empty -> null),
// radio groups give the checked value.
export function formValues(form) {
  const out = {};
  for (const el of form.elements) {
    if (!el.name || el.disabled) continue;
    if (el.type === 'checkbox') out[el.name] = el.checked;
    else if (el.type === 'radio') {
      if (el.checked) out[el.name] = el.value;
      else if (!(el.name in out)) out[el.name] = null;
    } else if (el.type === 'number' || el.type === 'range') out[el.name] = el.value === '' ? null : Number(el.value);
    else if (el.type !== 'file' && el.tagName !== 'BUTTON') out[el.name] = el.value;
  }
  return out;
}

// Calls onChange(values, event) after the user pauses editing. Returns {values(), flush()}.
export function bindForm(form, onChange, delay = 300) {
  const fire = debounce((ev) => onChange(formValues(form), ev), delay);
  form.addEventListener('input', fire);
  form.addEventListener('change', fire);
  form.addEventListener('submit', (ev) => {
    ev.preventDefault();
    fire.flush(ev);
  });
  return { values: () => formValues(form), flush: () => fire.flush(null) };
}

// Property sheet generated from a flat JSON Schema (as emitted by pydantic). Handles boolean, number, integer,
// string and enum properties, nullable ones (anyOf [..., {type: null}]) and local $refs to enum definitions.
// Returns {el, values()}; values() coerces back to the schema's types, with empty nullable fields as null.
export function schemaForm(schema, values = {}) {
  const resolve = (s) => {
    if (s.$ref) return { ...lookupRef(schema, s.$ref), ...s, $ref: undefined };
    if (s.anyOf) {
      const real = s.anyOf.filter((x) => x.type !== 'null');
      if (real.length === 1) return { ...resolve(real[0]), ...s, anyOf: undefined, nullable: true };
    }
    return s;
  };
  const help = h('div', { class: 'sheet-help' }, ' ');
  const rows = [];
  const fields = [];
  for (const [key, raw] of Object.entries(schema.properties || {})) {
    const p = resolve(raw);
    const v = key in values ? values[key] : p.default;
    const id = 'sf-' + key + '-' + Math.random().toString(36).slice(2, 7);
    let input;
    if (p.enum) {
      input = h('select', { id, name: key }, p.enum.map((e) => h('option', { value: String(e) }, String(e))));
      if (p.nullable) input.prepend(h('option', { value: '' }, '(none)'));
      input.value = v == null ? '' : String(v);
    } else if (p.type === 'boolean') {
      input = h('input', { id, name: key, type: 'checkbox', checked: !!v });
    } else if (p.type === 'number' || p.type === 'integer') {
      input = h('input', {
        id, name: key, type: 'number',
        min: p.minimum ?? p.exclusiveMinimum, max: p.maximum ?? p.exclusiveMaximum,
        step: p.multipleOf ?? (p.type === 'integer' ? 1 : 'any'),
        value: v == null ? '' : String(v),
      });
    } else {
      input = h('input', { id, name: key, type: 'text', value: v == null ? '' : String(v) });
    }
    const label = h('label', { for: id }, p.title || key);
    const showHelp = () => (help.textContent = p.description || p.title || key);
    input.addEventListener('focus', showHelp);
    label.addEventListener('mouseenter', showHelp);
    if (p.description) label.title = p.description;
    // 98.css draws checkboxes on the label that follows the input
    const cell = p.type === 'boolean' ? h('td', {}, input, h('label', { for: id }, ' ')) : h('td', {}, input);
    rows.push(h('tr', {}, h('th', {}, label), cell));
    fields.push([key, p, input]);
  }
  const el = h('form', { class: 'property-sheet' },
    h('div', { class: 'sunken-panel sheet-scroll' }, h('table', {}, h('tbody', {}, rows))), help);
  el.addEventListener('submit', (ev) => ev.preventDefault());
  const read = () => {
    const out = {};
    for (const [key, p, input] of fields) {
      if (p.type === 'boolean') out[key] = input.checked;
      else if (input.value === '') out[key] = p.nullable ? null : p.type === 'string' ? '' : (p.default ?? null);
      else if (p.enum) out[key] = p.enum.find((e) => String(e) === input.value);
      else if (p.type === 'number' || p.type === 'integer') out[key] = Number(input.value);
      else out[key] = input.value;
    }
    return out;
  };
  return { el, values: read };
}

function lookupRef(schema, ref) {
  let node = schema;
  for (const part of ref.replace(/^#\//, '').split('/')) node = node?.[part];
  return node || {};
}

// ---- table ---------------------------------------------------------------

// columns: [{key, title, align, width, cls, tip(row), render(row) -> string | Node, sort, desc}]; cls is a class for the
// column's cells. Returns {el, select(key)}; rows are keyed by row[keyField]. Arrow keys move the selection when the
// table has focus. rowClass(row) gives a row's class.
// Sorting: a column with sort (true to sort on row[key], or a function of the row giving the value) sorts on a header
// click, first descending if desc; a second click reverses. The option sort: {key, dir} (1 ascending, -1 descending)
// orders the rows, those without a value last and ties as given; onSort({key, dir}) gets the clicks, to keep the
// choice and draw the table again.
const cellClass = (c) => [c.align === 'right' ? 'num' : null, c.cls].filter(Boolean).join(' ') || null;

function sortRows(rows, col, dir) {
  const v = typeof col.sort === 'function' ? col.sort : (r) => r[col.key];
  const none = (x) => x == null || x === '' || Number.isNaN(x);
  const cmp = (x, y) => (typeof x === 'string' ? x.localeCompare(y) : x < y ? -1 : x > y ? 1 : 0);
  return rows.map((r) => [v(r), r])
    .sort(([x], [y]) => (none(x) || none(y) ? none(x) - none(y) : dir * cmp(x, y)))
    .map(([, r]) => r);
}

export function renderTable(columns, rows, { key = 'id', selected = null, onSelect, onActivate, onDelete, empty = '', sort, onSort, rowClass } = {}) {
  const sortCol = sort && columns.find((c) => c.sort && c.key === sort.key);
  if (sortCol) rows = sortRows(rows, sortCol, sort.dir);
  const trs = new Map();
  const body = h('tbody');
  for (const row of rows) {
    const tr = h('tr', { class: rowClass?.(row) || null }, columns.map((c) =>
      h('td', { class: cellClass(c), title: c.tip ? c.tip(row) : null },
        c.render ? c.render(row) : row[c.key])));
    tr.addEventListener('click', () => pick(row[key], true));
    if (onActivate) tr.addEventListener('dblclick', () => onActivate(row));
    trs.set(row[key], [tr, row]);
    body.append(tr);
  }
  if (!rows.length && empty) body.append(h('tr', { class: 'empty' }, h('td', { colspan: columns.length }, empty)));
  const th = (c) => {
    const on = c === sortCol ? sort.dir : 0;
    return h('th', {
      class: [cellClass(c), c.sort ? 'sortable' : null].filter(Boolean).join(' ') || null,
      style: c.width ? { width: c.width } : null,
      'aria-sort': on > 0 ? 'ascending' : on < 0 ? 'descending' : null,
      onclick: c.sort && onSort ? () => onSort({ key: c.key, dir: on ? -on : c.desc ? -1 : 1 }) : null,
    }, c.title, on > 0 ? ' ▲' : on < 0 ? ' ▼' : null);
  };
  const table = h('table', { class: 'interactive', tabindex: 0 }, h('thead', {}, h('tr', {}, columns.map(th))), body);
  let current = null;
  function pick(k, fire) {
    if (current != null) trs.get(current)?.[0].classList.remove('highlighted');
    current = trs.has(k) ? k : null;
    if (current == null) return;
    const [tr, row] = trs.get(current);
    tr.classList.add('highlighted');
    tr.scrollIntoView({ block: 'nearest' });
    if (fire && onSelect) onSelect(row);
  }
  table.addEventListener('keydown', (ev) => {
    const row = current != null ? trs.get(current)[1] : null;
    if (row && onDelete && (ev.key === 'Delete' || ev.key === 'Backspace')) {
      ev.preventDefault();
      onDelete(row);
      return;
    }
    if (row && onActivate && ev.key === 'Enter') {
      ev.preventDefault();
      onActivate(row);
      return;
    }
    if (ev.key !== 'ArrowDown' && ev.key !== 'ArrowUp') return;
    ev.preventDefault();
    const keys = [...trs.keys()];
    const i = keys.indexOf(current);
    const j = Math.max(0, Math.min(keys.length - 1, i + (ev.key === 'ArrowDown' ? 1 : -1)));
    if (keys.length) pick(keys[j], true);
  });
  if (selected != null) pick(selected, false);
  return { el: h('div', { class: 'sunken-panel table-scroll' }, table), select: (k) => pick(k, false), focus: () => table.focus() };
}

// ---- tabs ----------------------------------------------------------------

// Win95 tab control. items: [{id, label}]. Returns {el, panels: {id: el}, select(id), current()}.
export function tabs(items, { onChange, cls = '' } = {}) {
  const list = h('menu', { role: 'tablist' });
  const panels = {};
  const lis = {};
  const box = h('div', { class: 'window tab-body', role: 'tabpanel' });
  for (const it of items) {
    lis[it.id] = h('li', { role: 'tab' }, h('a', { href: '#', onclick: (ev) => { ev.preventDefault(); select(it.id); } }, it.label));
    list.append(lis[it.id]);
    panels[it.id] = h('div', { class: 'tab-panel', hidden: true, 'data-tab': it.id });
    box.append(panels[it.id]);
  }
  let cur = null;
  function select(id) {
    if (!(id in panels) || id === cur) return;
    if (cur) {
      lis[cur].setAttribute('aria-selected', 'false');
      panels[cur].hidden = true;
    }
    cur = id;
    lis[id].setAttribute('aria-selected', 'true');
    panels[id].hidden = false;
    onChange?.(id);
  }
  const el = h('div', { class: ('tabs ' + cls).trim() }, list, box);
  select(items[0].id);
  return { el, panels, select, current: () => cur };
}

// Marks a scrolling element while content lies below its visible part; the stylesheet then says so at its
// bottom edge. The marker is laid out as the element's last child, so use it on plain blocks and columns only.
export function scrollHint(el) {
  el.classList.add('scroll-hint');
  let queued = false;
  const update = () => {
    queued = false;
    const scrolls = /auto|scroll/.test(getComputedStyle(el).overflowY);
    el.classList.toggle('more-below', scrolls && el.scrollHeight - el.scrollTop - el.clientHeight > 4);
  };
  const later = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(update);
  };
  el.addEventListener('scroll', later, { passive: true });
  new ResizeObserver(later).observe(el);
  new MutationObserver(later).observe(el, { childList: true, subtree: true, attributes: true, attributeFilter: ['hidden'] });
  return el;
}

// A button that fills the screen with ``target`` (Esc, or the button again, returns); null where the browser
// has no fullscreen.
export function fullscreenButton(target) {
  if (!document.fullscreenEnabled) return null;
  return h('button', {
    type: 'button', class: 'fs-button', title: 'Fill the screen with this plot; Esc returns',
    onclick: () => (document.fullscreenElement === target ? document.exitFullscreen() : target.requestFullscreen()),
  }, '□');
}

// ---- menus ---------------------------------------------------------------

let openMenu = null;

// Pop-up menu at viewport position (x, y). items: [{label, onClick, disabled, checked} | {separator: true}].
// Returns a function that closes it.
export function popupMenu(x, y, items, { onClose } = {}) {
  closeMenu();
  const ul = h('ul', { class: 'popup-menu', role: 'menu' });
  for (const it of items) {
    if (it.separator) {
      ul.append(h('li', { class: 'sep', role: 'separator' }));
      continue;
    }
    const li = h('li', { role: 'menuitem', class: it.disabled ? 'disabled' : null, 'aria-disabled': it.disabled ? 'true' : null },
      h('span', { class: 'check' }, it.checked ? '✓' : ''), h('span', { class: 'label' }, it.label));
    if (!it.disabled) {
      li.addEventListener('click', (ev) => {
        ev.stopPropagation();
        closeMenu();
        it.onClick?.();
      });
    }
    ul.append(li);
  }
  document.body.append(ul);
  const r = ul.getBoundingClientRect();
  ul.style.left = Math.max(0, Math.min(x, innerWidth - r.width)) + 'px';
  ul.style.top = Math.max(0, Math.min(y, innerHeight - r.height)) + 'px';
  const outside = (ev) => {
    if (!ul.contains(ev.target)) closeMenu();
  };
  const esc = (ev) => ev.key === 'Escape' && closeMenu();
  setTimeout(() => document.addEventListener('pointerdown', outside, true), 0);
  document.addEventListener('keydown', esc);
  openMenu = () => {
    ul.remove();
    document.removeEventListener('pointerdown', outside, true);
    document.removeEventListener('keydown', esc);
    openMenu = null;
    onClose?.();
  };
  return closeMenu;
}

export function closeMenu() {
  openMenu?.();
}

// Menu bar. menus: [{label, items: [...] | () => [...]}]; items as for popupMenu.
export function menuBar(el, menus) {
  let active = null;
  const btns = menus.map((m) => {
    const b = h('button', { class: 'menu-title', type: 'button' }, m.label);
    const open = () => {
      const r = b.getBoundingClientRect();
      active = b;
      b.classList.add('open');
      popupMenu(r.left, r.bottom, typeof m.items === 'function' ? m.items() : m.items, {
        onClose: () => {
          b.classList.remove('open');
          if (active === b) active = null;
        },
      });
    };
    b.addEventListener('pointerdown', (ev) => {
      ev.preventDefault();
      if (active === b) closeMenu();
      else open();
    });
    // moving across the bar while a menu is open switches menus, as in Windows
    b.addEventListener('pointerenter', () => active && active !== b && open());
    return b;
  });
  clear(el, btns);
}

// ---- dialogs -------------------------------------------------------------

const ICONS = {
  info: '<svg viewBox="0 0 32 32" width="32" height="32" shape-rendering="crispEdges"><rect x="9" y="3" width="14" height="26" fill="#fff" stroke="#000"/><rect x="14" y="7" width="4" height="4" fill="#000080"/><rect x="14" y="13" width="4" height="12" fill="#000080"/></svg>',
  error: '<svg viewBox="0 0 32 32" width="32" height="32" shape-rendering="crispEdges"><rect x="4" y="4" width="24" height="24" fill="#ff0000" stroke="#000"/><path d="M10 10h3v3h-3zM13 13h3v3h-3zM16 16h3v3h-3zM19 19h3v3h-3zM19 10h3v3h-3zM16 13h3v3h-3zM13 16h3v3h-3zM10 19h3v3h-3z" fill="#fff"/></svg>',
  warning: '<svg viewBox="0 0 32 32" width="32" height="32" shape-rendering="crispEdges"><path d="M16 3L2 29h28z" fill="#ffff00" stroke="#000"/><rect x="14" y="11" width="4" height="10" fill="#000"/><rect x="14" y="23" width="4" height="3" fill="#000"/></svg>',
  question: '<svg viewBox="0 0 32 32" width="32" height="32" shape-rendering="crispEdges"><rect x="4" y="4" width="24" height="24" fill="#fff" stroke="#000"/><path d="M11 9h10v3h-10zM18 12h3v5h-3zM14 17h4v3h-4zM14 22h4v3h-4zM11 11h3v2h-3z" fill="#000080"/></svg>',
};

// Generic modal window. buttons: [{label, value, default}]. onButton(value) may return (or resolve to) false to
// keep the window open, e.g. while showing a validation error. Escape and the close box give value null.
// Returns {win, body, close(value), result: Promise<value>}.
export function dialog({ title, body, buttons = [{ label: 'OK', value: true, default: true }], width = 360, onButton } = {}) {
  let resolve;
  const result = new Promise((r) => (resolve = r));
  const content = h('div', { class: 'window-body dialog-body' }, body);
  const btnRow = h('div', { class: 'dialog-buttons' });
  const win = h('div', { class: 'window dialog', role: 'dialog', 'aria-modal': 'true', style: { width: width + 'px' } },
    h('div', { class: 'title-bar' },
      h('div', { class: 'title-bar-text' }, title || "Mike's App"),
      h('div', { class: 'title-bar-controls' }, h('button', { 'aria-label': 'Close', type: 'button', onclick: () => attempt(null) }))),
    content, btnRow);
  const layer = h('div', { class: 'modal-layer' }, win);
  let busy = false;
  async function attempt(value) {
    if (busy) return;
    busy = true;
    try {
      if (onButton && value !== null && (await onButton(value)) === false) return;
      close(value);
    } finally {
      busy = false;
    }
  }
  function close(value) {
    layer.remove();
    document.removeEventListener('keydown', keys, true);
    resolve(value);
  }
  let def = null;
  for (const b of buttons) {
    const btn = h('button', { type: 'button', class: b.default ? 'default' : null, onclick: () => attempt(b.value) }, b.label);
    if (b.default) def = btn;
    btnRow.append(btn);
  }
  function keys(ev) {
    if (layer !== [...document.querySelectorAll('.modal-layer')].pop()) return; // only the topmost dialog
    if (ev.key === 'Escape' && openMenu) return; // closes a menu open over the dialog, not the dialog
    if (ev.key === 'Escape') {
      ev.stopPropagation();
      attempt(null);
    } else if (ev.key === 'Enter' && def && ev.target.tagName !== 'TEXTAREA' && ev.target.tagName !== 'BUTTON') {
      ev.preventDefault();
      def.click();
    }
  }
  document.addEventListener('keydown', keys, true);
  document.body.append(layer);
  (content.querySelector('input:not([type=hidden]),select,textarea') || def || btnRow.firstChild)?.focus();
  return { win, body: content, close, result };
}

// A button that acts only once held down (mouse, touch, or Space / Enter) for `ms`, a bar along its bottom filling
// meanwhile; letting go sooner does nothing. For actions that cannot be undone.
export function holdButton(label, onDone, { ms = 2000 } = {}) {
  const b = h('button', { type: 'button', class: 'hold-button', title: `Hold for ${ms / 1000} s` }, label);
  let t0 = null, frame = null;
  const stop = () => {
    t0 = null;
    cancelAnimationFrame(frame);
    b.style.setProperty('--p', 0);
  };
  const tick = (now) => {
    if (t0 === null) return;
    const p = Math.min(1, (now - t0) / ms);
    b.style.setProperty('--p', p);
    if (p < 1) frame = requestAnimationFrame(tick);
    else {
      stop();
      onDone();
    }
  };
  const start = () => {
    if (t0 !== null || b.disabled) return;
    t0 = performance.now();
    frame = requestAnimationFrame(tick);
  };
  b.addEventListener('pointerdown', (ev) => { if (ev.button === 0) start(); });
  for (const e of ['pointerup', 'pointerleave', 'pointercancel', 'blur']) b.addEventListener(e, stop);
  b.addEventListener('keydown', (ev) => {
    if (ev.key !== ' ' && ev.key !== 'Enter') return;
    ev.preventDefault();
    ev.stopPropagation();
    if (!ev.repeat) start();
  });
  b.addEventListener('keyup', (ev) => { if (ev.key === ' ' || ev.key === 'Enter') stop(); });
  return b;
}

export function messageBox(text, { title, icon = 'info', buttons } = {}) {
  return dialog({
    title,
    body: h('div', { class: 'message' }, iconEl(icon), h('div', { class: 'message-text' }, text)),
    buttons,
  }).result;
}

export async function confirmBox(text, { title, ok = 'OK', cancel = 'Cancel', icon = 'question' } = {}) {
  const v = await dialog({
    title,
    body: h('div', { class: 'message' }, iconEl(icon), h('div', { class: 'message-text' }, text)),
    buttons: [{ label: ok, value: true, default: true }, { label: cancel, value: false }],
  }).result;
  return v === true;
}

// Single-line text prompt. Resolves to the trimmed text, or null when cancelled or left empty.
// The trimmed text on OK; null on Cancel, and on an empty OK unless allowEmpty (then '').
export async function promptBox(text, { title, value = '', ok = 'OK', allowEmpty = false } = {}) {
  const input = h('input', { type: 'text', value, class: 'wide' });
  const v = await dialog({
    title,
    body: h('div', { class: 'field-row-stacked' }, h('label', {}, text), input),
    buttons: [{ label: ok, value: true, default: true }, { label: 'Cancel', value: false }],
  }).result;
  if (v !== true) return null;
  return input.value.trim() || (allowEmpty ? '' : null);
}

function iconEl(name) {
  const d = h('div', { class: 'message-icon' });
  d.innerHTML = ICONS[name] || ICONS.info;
  return d;
}

export const TAP_TIP = 'TAP: trail at the flat-road pace with the same steady heart rate, road at its GAP. A steady '
  + 'heart-rate equivalence, so for short all-out efforts it can overstate trail ability.';
let gapTapN = 0;

// A GAP | TAP pair of radios for best efforts. set(mode, why) checks mode (when given) and greys TAP with why.
export function gapTap(label, value, onChange) {
  const name = `gaptap-${++gapTapN}`;
  const inputs = {}, labels = {};
  const parts = [['gap', 'GAP', 'Grade-adjusted pace, by the fit’s grade factor'], ['tap', 'TAP', TAP_TIP]].flatMap(([v, text, tip]) => {
    inputs[v] = h('input', { type: 'radio', name, value: v, id: `${name}-${v}`, checked: v === value });
    inputs[v].addEventListener('change', () => onChange(v));
    labels[v] = h('label', { for: inputs[v].id, title: tip }, text);
    return [inputs[v], labels[v]];
  });
  const el = h('span', { class: 'gap-tap', role: 'radiogroup', 'aria-label': label }, parts);
  return {
    el, inputs, labels,
    set(mode, why) {
      inputs.tap.disabled = !!why;
      labels.tap.title = why || TAP_TIP;
      if (mode) inputs[mode].checked = true;
    },
  };
}
